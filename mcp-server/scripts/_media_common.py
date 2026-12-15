"""Shared standard-library helpers for the LearningOS media CLIs."""

import argparse
import base64
import http.client
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
import wave
from abc import ABC, abstractmethod
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_KEYS = ("LEARNING_ASR_API_BASE", "LEARNING_ASR_API_KEY", "LEARNING_ASR_MODEL")


class MediaError(ValueError):
    def __init__(self, message, code="media_error"):
        super().__init__(message)
        self.code = code


class NoASRRedirect(HTTPRedirectHandler):
    def http_response(self, request, response):
        if 300 <= response.code < 400:
            response.close()
            raise MediaError("ASR service returned an HTTP redirect", "http_redirect")
        return response

    https_response = http_response


@dataclass(frozen=True)
class SubtitleCue:
    start: float
    end: float
    text: str


def parse_timestamp(value):
    parts = value.strip().split(":")
    if (len(parts) not in (1, 2, 3) or not re.fullmatch(r"\d+(?:[.,]\d{1,3})?", parts[-1])
            or any(not re.fullmatch(r"\d+", part) for part in parts[:-1])):
        raise MediaError("Use seconds, mm:ss, or hh:mm:ss for timestamps", "invalid_timestamp")
    numbers = [float(part.replace(",", ".")) for part in parts]
    if any(part >= 60 for part in numbers[1:]) or not all(map(math.isfinite, numbers)):
        raise MediaError("Timestamp minutes and seconds after a colon must be below 60", "invalid_timestamp")
    seconds = 0
    for part in numbers:
        seconds = seconds * 60 + part
    if not math.isfinite(seconds):
        raise MediaError("Timestamp is too large", "invalid_timestamp")
    return seconds


def validate_cookies_file(value, repo_root=REPO_ROOT):
    if value is None:
        return None
    original = Path(value).expanduser().absolute()
    resolved = original.resolve()
    root = Path(repo_root).resolve()
    for path in (original, resolved):
        if path.is_relative_to(root) or any((parent / ".git").exists() for parent in path.parents):
            raise MediaError("Keep the cookies file outside Git repositories", "unsafe_cookies_file")
    if not resolved.is_file():
        raise MediaError("The cookies file must be an existing regular file", "invalid_cookies_file")
    return resolved


def _download(request, description, *, limit=20 * 1024**2, timeout=30, opener=None):
    try:
        open_request = urlopen if opener is None else opener.open
        with open_request(request, timeout=timeout) as response:
            data = response.read(limit + 1)
    except HTTPError as exc:
        exc.close()
        raise MediaError(f"{description} failed with HTTP {exc.code}", "http_error") from None
    except (URLError, TimeoutError, http.client.IncompleteRead):
        raise MediaError(f"{description} could not be reached or ended unexpectedly", "network_error") from None
    if len(data) > limit:
        raise MediaError(f"{description} exceeded the response size limit")
    return data


def _output_directory(out_dir):
    if out_dir is None:
        return Path(tempfile.mkdtemp(prefix="learningos-media-"))
    target = Path(out_dir).expanduser().resolve()
    target.mkdir(parents=True, exist_ok=True)
    return target


@contextmanager
def image_output(out_dir, *, pattern="*.jpg"):
    target = _output_directory(out_dir)
    if out_dir is None:
        try:
            yield target, target
        except BaseException:
            shutil.rmtree(target, ignore_errors=True)
            raise
        return

    # Stage the whole batch before replacing files in the caller's directory.
    with tempfile.TemporaryDirectory(prefix=".learningos-media-", dir=target) as temporary:
        staging = Path(temporary)
        yield staging, target
        with ExitStack() as rollback:
            for image in sorted(staging.glob(pattern)):
                output = target / image.name
                if output.is_dir():
                    raise IsADirectoryError(f"Media output path is a directory: {output}")
                existed = output.exists() or output.is_symlink()
                if existed:
                    backup = image.with_suffix(".previous")
                    output.replace(backup)
                    rollback.callback(backup.replace, output)
                image.replace(output)
                if not existed:
                    rollback.callback(output.unlink, missing_ok=True)
            rollback.pop_all()


def run_command(command, description, *, timeout, env=None, return_stderr=False):
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=timeout, env=env, check=False)
    except FileNotFoundError:
        raise MediaError(f"Install {description} and add it to PATH", "missing_dependency") from None
    except subprocess.TimeoutExpired:
        raise MediaError(f"{description} timed out", "process_timeout") from None
    if result.returncode:
        raise MediaError(f"{description} failed with exit code {result.returncode}", "process_failed")
    return result.stderr if return_stderr else result.stdout


def yt_dlp(args, *, timeout=120, run_fn=None):
    if executable := shutil.which("yt-dlp"):
        launcher, env = [executable], None
    elif executable := shutil.which("uvx"):
        launcher, env = [executable, "yt-dlp"], {**os.environ, "UV_NO_SYNC": "true"}
    else:
        raise MediaError("Install yt-dlp or uvx and add it to PATH", "missing_dependency")
    return (run_fn or run_command)([*launcher, "--ignore-config", *args], "yt-dlp", timeout=timeout, env=env)


def yt_dlp_stream_url(url, selector, cookies_file=None, *, run_fn=None):
    cookie_arg = ["--cookies", str(cookies_file)] if cookies_file is not None else []
    output = yt_dlp(["--no-playlist", "--no-warnings", "-g", "-f", selector, *cookie_arg, url], run_fn=run_fn)
    urls = [line.strip() for line in output.splitlines() if line.strip()]
    if len(urls) != 1 or urlsplit(urls[0]).scheme not in ("http", "https"):
        raise MediaError("yt-dlp did not return one usable stream URL", "stream_unavailable")
    return urls[0]


def run_ffmpeg(args, *, timeout, run_fn=None):
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise MediaError("Install ffmpeg and add it to PATH", "missing_dependency")
    showinfo = "-vf" in args and "showinfo" in args[args.index("-vf") + 1]
    command = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "info" if showinfo else "error", "-y", *args]
    runner = run_fn or run_command
    if showinfo:
        return runner(command, "ffmpeg", timeout=timeout, return_stderr=True)
    return runner(command, "ffmpeg", timeout=timeout)


def _headers(headers):
    return ["-headers", headers] if headers else []


def capture_frames(stream_url, prefix, seconds, *, headers=None, out_dir=None, run_ffmpeg_fn=None):
    ffmpeg = run_ffmpeg_fn or run_ffmpeg
    paths = []
    with image_output(out_dir) as (staging, target):
        for i, sec in enumerate(seconds):
            if i:
                time.sleep(0.75)
            output = staging / f"{prefix}-{int(round(sec * 1000)):010d}ms-{i + 1:02d}.jpg"
            ffmpeg(["-ss", f"{sec:.3f}", *_headers(headers), "-i", stream_url, "-frames:v", "1",
                     "-q:v", "2", str(output)], timeout=120)
            if not output.is_file() or not output.stat().st_size:
                raise MediaError(f"No frame was returned at {sec:g} seconds", "frame_unavailable")
            paths.append(str(target / output.name))
    return {"image_paths": paths, "seconds": seconds}


def validate_scene_options(start, end, threshold, max_frames, min_gap):
    if not 0 < threshold < 1 or type(max_frames) is not int or not 1 <= max_frames <= 30:
        raise MediaError("Use 0 < threshold < 1 and 1 to 30 frames", "invalid_scene_options")
    if not 0 <= min_gap < math.inf:
        raise MediaError("Minimum gap must be finite and nonnegative", "invalid_scene_options")
    if start is not None and not 0 <= start < math.inf:
        raise MediaError("Start must be finite and nonnegative", "invalid_scene_options")
    if end is not None and not (start or 0) < end < math.inf:
        raise MediaError("End must be later than start", "invalid_scene_options")


def capture_scenes(stream_url, prefix, *, start=None, end=None, threshold=0.25, max_frames=12,
                   min_gap=5.0, headers=None, out_dir=None, run_ffmpeg_fn=None):
    validate_scene_options(start, end, threshold, max_frames, min_gap)
    offset = start or 0
    seek = ["-ss", str(start)] if start is not None else []
    duration = ["-t", str(end - offset)] if end is not None else []
    # FFmpeg rebases timestamps after input seeking. Read one extra transition
    # so that exactly max_frames results need not be marked truncated.
    filters = f"select='not(n)+gt(scene,{threshold})*gte(t-prev_selected_t,{min_gap})',showinfo"
    ffmpeg = run_ffmpeg_fn or run_ffmpeg
    paths, seconds = [], []
    with image_output(out_dir) as (staging, target):
        pattern = staging / f"{prefix}-scene-%03d.jpg"
        log = ffmpeg([*seek, *duration, *_headers(headers), "-i", stream_url, "-an", "-vf", filters,
                      "-fps_mode", "passthrough", "-frames:v", str(max_frames + 1),
                      "-q:v", "2", str(pattern)], timeout=1800)
        times = re.findall(r"\bpts_time:\s*([-+.\deE]+)", log or "")
        if not times:
            raise MediaError("No scene frames were returned", "frame_unavailable")
        if len(list(staging.glob("*.jpg"))) != min(len(times), max_frames + 1):
            raise MediaError("Missing scene frame or timestamp", "frame_unavailable")
        truncated = False
        for index, stamp in enumerate(times[:max_frames + 1], 1):
            frame = staging / (pattern.name % index)
            if not frame.is_file() or not frame.stat().st_size:
                raise MediaError("Missing scene frame", "frame_unavailable")
            second = offset + float(stamp)
            if not 0 <= second < math.inf:
                raise MediaError("Invalid scene timestamp")
            if len(paths) == max_frames:
                truncated = True
                frame.unlink()
            else:
                seconds.append(second)
                paths.append(str(target / frame.name))
    return {"image_paths": paths, "seconds": seconds, "threshold": threshold, "truncated": truncated}


def _srt_clock(seconds):
    millis = round(seconds * 1000)
    hours, millis = divmod(millis, 3_600_000)
    minutes, millis = divmod(millis, 60_000)
    seconds, millis = divmod(millis, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def render_srt(cues):
    blocks = []
    for cue in sorted(cues, key=lambda item: (item.start, item.end)):
        content = "\n".join(line.strip() for line in cue.text.splitlines() if line.strip())
        if content:
            blocks.append(f"{len(blocks) + 1}\n{_srt_clock(cue.start)} --> {_srt_clock(cue.end)}\n{content}")
    return "\n\n".join(blocks) + "\n" if blocks else ""


def _wave_seconds(path):
    with wave.open(str(path), "rb") as sound:
        return sound.getnframes() / sound.getframerate()


def _response_cues(payload, duration):
    if not isinstance(payload, dict):
        raise MediaError("ASR service returned an invalid response", "invalid_asr_response")
    segments = payload.get("segments") or []
    cues = []
    for segment in segments:
        if not isinstance(segment, dict) or not isinstance(segment.get("text"), str):
            raise MediaError("ASR service returned an invalid segment", "invalid_asr_response")
        start, end = segment.get("start"), segment.get("end")
        if ((type(start) not in (int, float) or type(end) not in (int, float))
                or not 0 <= start <= end < math.inf):
            raise MediaError("ASR service returned invalid timestamps", "invalid_asr_response")
        cues.append(SubtitleCue(min(start, duration), min(end, duration), segment["text"]))
    if cues:
        return cues
    if isinstance(payload.get("text"), str):
        return [SubtitleCue(0, duration, payload["text"])]
    raise MediaError("ASR service returned neither text nor timed segments", "invalid_asr_response")


class CloudASRProvider(ABC):
    @abstractmethod
    def transcribe(self, audio_path: Path) -> list[SubtitleCue]:
        """Transcribe one 16 kHz mono WAV clip, with cue times relative to the clip."""


class OpenAICompatibleASRProvider(CloudASRProvider):
    def __init__(self, api_base, api_key, model, *, timed_segments=True, download=None):
        parts = urlsplit(api_base)
        host = (parts.hostname or "").lower()
        is_loopback = host in ("127.0.0.1", "localhost", "::1")
        if (parts.scheme not in ("https", "http") or not host
                or parts.username is not None or parts.password is not None or parts.query or parts.fragment
                or (parts.scheme == "http" and not is_loopback)):
            raise MediaError(
                "LEARNING_ASR_API_BASE must use https:// (http:// is only allowed for loopback hosts)",
                "invalid_asr_configuration",
            )
        self.download = download or _download
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timed_segments = timed_segments

    def _post(self, endpoint, body, content_type):
        request = Request(self.api_base + endpoint, body, headers={
            "Authorization": f"Bearer {self.api_key}", "Content-Type": content_type,
        })
        opener = build_opener(NoASRRedirect())
        return json.loads(self.download(request, "ASR service", timeout=180, opener=opener))

    def transcribe(self, audio_path):
        boundary = uuid4().hex
        fields = {"model": self.model}
        if self.timed_segments:
            fields["response_format"] = "verbose_json"
        body = [
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
            for name, value in fields.items()
        ]
        body.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
                    'Content-Type: audio/wav\r\n\r\n'.encode())
        body.extend((audio_path.read_bytes(), f"\r\n--{boundary}--\r\n".encode()))
        payload = self._post("/audio/transcriptions", b"".join(body), f"multipart/form-data; boundary={boundary}")
        return _response_cues(payload, _wave_seconds(audio_path))


class AliyunASRProvider(OpenAICompatibleASRProvider):
    def transcribe(self, audio_path):
        audio = "data:audio/wav;base64," + base64.b64encode(audio_path.read_bytes()).decode("ascii")
        request = {"model": self.model, "messages": [
            {"role": "user", "content": [{"type": "input_audio", "input_audio": {"data": audio}}]},
        ], "stream": False}
        payload = self._post("/chat/completions", json.dumps(request).encode(), "application/json")
        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise MediaError("Aliyun ASR service returned no transcript", "invalid_asr_response") from None
        return _response_cues({"text": content}, _wave_seconds(audio_path))


def configured_provider(name, *, download=None):
    values = [os.environ.get(key, "").strip() for key in ENV_KEYS]
    defaults = {
        "siliconflow": ("https://api.siliconflow.cn/v1", "FunAudioLLM/SenseVoiceSmall"),
        "aliyun": ("", "qwen3-asr-flash"),
        "openai_compat": ("", ""),
    }
    if name not in defaults:
        raise MediaError("Unknown ASR provider", "invalid_asr_configuration")
    base, model = defaults[name]
    values[0], values[2] = values[0] or base, values[2] or model
    missing = [key for key, value in zip(ENV_KEYS, values) if not value]
    if missing:
        raise MediaError("Configure " + ", ".join(missing) + " in your local environment, then retry",
                         "asr_not_configured")
    if name == "aliyun":
        return AliyunASRProvider(*values, download=download)
    return OpenAICompatibleASRProvider(*values, download=download, timed_segments=name == "openai_compat")


def transcribe(video, prefix, provider, *, stream_url_fn, cookies=None, out=None, headers=None, run_ffmpeg_fn=None):
    ffmpeg = run_ffmpeg_fn or run_ffmpeg
    target = None if out is None else Path(out).expanduser().resolve()
    if target is not None and target.suffix.lower() != ".srt":
        raise MediaError("The ASR output filename must end in .srt")
    stream_url = stream_url_fn(video, "bestaudio/best", cookies)
    cues = []
    with tempfile.TemporaryDirectory(prefix="learningos-media-asr-") as temporary:
        directory = Path(temporary)
        ffmpeg([*_headers(headers), "-i", stream_url, "-map", "0:a:0", "-vn", "-ar", "16000", "-ac", "1",
                 "-c:a", "pcm_s16le", "-f", "segment", "-segment_time", "60", "-reset_timestamps", "1",
                 str(directory / "audio-%04d.wav")], timeout=900)
        offset = 0.0
        for clip in sorted(directory.glob("audio-*.wav")):
            duration = _wave_seconds(clip)
            if duration:
                cues.extend(SubtitleCue(offset + cue.start, offset + cue.end, cue.text)
                            for cue in provider.transcribe(clip) if cue.text.strip())
            offset += duration
    text = render_srt(cues)
    if not text:
        raise MediaError("No speech transcript was returned", "empty_transcript")
    if target is None:
        target = _output_directory(None) / f"{prefix}.srt"
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=target.parent, prefix=".learningos-media-", suffix=".tmp", delete=False,
    ) as handle:
        temporary_out = Path(handle.name)
    try:
        temporary_out.write_text(text, encoding="utf-8", newline="\n")
        os.replace(temporary_out, target)
    except BaseException:
        temporary_out.unlink(missing_ok=True)
        raise
    return {"srt_path": str(target), "cue_count": len(cues)}


class JSONArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise MediaError(message, "invalid_arguments")

    def print_help(self, file=None):
        print(json.dumps({"ok": True, "help": self.format_help()}), file=file)


def video_selector(quality):
    if quality < 1:
        raise MediaError("Quality must be a positive height")
    return f"bestvideo[height<={quality}]/best[height<={quality}]"


def scene_options(start, end, threshold, max_frames, min_gap):
    start = parse_timestamp(start) if isinstance(start, str) else start
    end = parse_timestamp(end) if isinstance(end, str) else end
    validate_scene_options(start, end, threshold, max_frames, min_gap)
    return dict(start=start, end=end, threshold=threshold, max_frames=max_frames, min_gap=min_gap)


def add_media_options(command, name):
    command.add_argument("--cookies-file", type=Path)
    if name == "asr":
        command.add_argument("--provider", choices=("openai_compat", "siliconflow", "aliyun"), default="openai_compat")
        command.add_argument("--out", type=Path)
        return
    command.add_argument("--out-dir", type=Path)
    command.add_argument("--quality", type=int, default=720)
    if name == "frames":
        command.add_argument("--at", required=True, help="Comma-separated timestamps")
    else:
        command.add_argument("--start")
        command.add_argument("--end")
        command.add_argument("--threshold", type=float, default=0.25)
        command.add_argument("--max-frames", type=int, default=12)
        command.add_argument("--min-gap", type=float, default=5.0)


def run_cli(parser, argv, dispatch):
    try:
        args = parser.parse_args(argv)
        result = dispatch(args)
        output = json.dumps({"ok": True, "command": args.command, **result}, allow_nan=False)
    except MediaError as exc:
        print(json.dumps({"ok": False, "error": {"code": exc.code, "message": str(exc)}}))
        return 2
    except (OSError, ValueError, LookupError, TypeError, AttributeError, ArithmeticError, EOFError, wave.Error):
        print(json.dumps({"ok": False, "error": {"code": "media_error",
                                                "message": "Could not process the media response or output file"}}))
        return 2
    print(output)
    return 0
