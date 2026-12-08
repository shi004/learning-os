"""Fetch Bilibili preview images, capture frames, or transcribe a video's audio."""

import argparse
import base64
import http.client
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import wave
from abc import ABC, abstractmethod
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen
from uuid import uuid4

BVID = r"BV[0-9A-Za-z]{10}"
REFERER = "https://www.bilibili.com/"
REFERER_HEADER = f"Referer: {REFERER}\r\n"
API = "https://api.bilibili.com"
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


class TrustedCDNRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _cdn_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


@dataclass(frozen=True)
class VideoRef:
    bvid: str
    page: int

    @property
    def url(self):
        return f"{REFERER}video/{self.bvid}?p={self.page}"


@dataclass(frozen=True)
class SubtitleCue:
    start: float
    end: float
    text: str


def parse_video_ref(value, page=None):
    value = value.strip()
    if re.fullmatch(BVID, value):
        bvid, url_page = value, "1"
    else:
        if re.match(r"(?:[a-z]+\.)?bilibili\.com/", value, re.IGNORECASE):
            value = "https://" + value
        parts = urlsplit(value)
        host = parts.hostname or ""
        match = re.fullmatch(rf"/video/({BVID})/?", parts.path)
        if (parts.scheme not in ("https", "http") or parts.username is not None or not match
                or not (host == "bilibili.com" or host.endswith(".bilibili.com"))):
            raise MediaError("Use a Bilibili /video/BV… URL or a BV ID", "invalid_video")
        bvid = match[1]
        url_page = parse_qs(parts.query, keep_blank_values=True).get("p", ["1"])[0]
    selected = page if page is not None else url_page
    if not re.fullmatch(r"[0-9]+", str(selected)) or int(selected) < 1:
        raise MediaError("Page must be a positive integer", "invalid_page")
    return VideoRef(bvid, int(selected))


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


def sprite_cell_seconds(index, columns, rows, image_count):
    """Map zero-based row-major cells across all sheets to seconds."""
    if min(columns, rows, image_count) < 1:
        raise MediaError("Bilibili returned an invalid sprite grid")
    # A leading sentinel, followed by the actual first frame at second zero.
    timestamps = index[1:] if list(index[:2]) == [0, 0] else index
    if any(type(sec) not in (int, float) or not (0 <= sec < math.inf) for sec in timestamps):
        raise MediaError("Bilibili returned invalid sprite timestamps")
    return dict(enumerate(timestamps[:columns * rows * image_count]))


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


def _public_request(url, description):
    opener = build_opener(TrustedCDNRedirect())
    return _download(Request(url, headers={
        "Referer": REFERER,
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36",
    }), description, opener=opener)


def _api_data(endpoint, **params):
    payload = json.loads(_public_request(f"{API}{endpoint}?{urlencode(params)}", "Bilibili API"))
    if not isinstance(payload, dict) or type(payload.get("code")) is not int:
        raise MediaError("Bilibili returned an invalid API response")
    if payload["code"] != 0 or not isinstance(payload.get("data"), dict):
        raise MediaError(f"Bilibili video metadata unavailable (code {payload['code']})", "bilibili_api_error")
    return payload["data"]


def _cdn_url(url):
    if isinstance(url, str):
        absolute = "https:" + url if url.startswith("//") else url
        parts = urlsplit(absolute)
        host = parts.hostname or ""
        if (parts.scheme == "https" and parts.username is None
                and (host == "hdslb.com" or host.endswith((".hdslb.com", ".bilibili.com")))):
            return absolute
    raise MediaError("Bilibili returned an invalid sprite URL")


def _output_directory(out_dir):
    if out_dir is None:
        return Path(tempfile.mkdtemp(prefix="learningos-bili-"))
    target = Path(out_dir).expanduser().resolve()
    target.mkdir(parents=True, exist_ok=True)
    return target


@contextmanager
def _image_output(out_dir):
    target = _output_directory(out_dir)
    if out_dir is None:
        try:
            yield target, target
        except BaseException:
            shutil.rmtree(target, ignore_errors=True)
            raise
        return

    # Stage the whole batch before replacing files in the caller's directory.
    with tempfile.TemporaryDirectory(prefix=".learningos-bili-", dir=target) as temporary:
        staging = Path(temporary)
        yield staging, target
        with ExitStack() as rollback:
            for image in sorted(staging.glob("*.jpg")):
                output = target / image.name
                if output.is_dir():
                    raise IsADirectoryError(f"Image output path is a directory: {output}")
                existed = output.exists() or output.is_symlink()
                if existed:
                    backup = image.with_suffix(".previous")
                    output.replace(backup)
                    rollback.callback(backup.replace, output)
                image.replace(output)
                if not existed:
                    rollback.callback(output.unlink, missing_ok=True)
            rollback.pop_all()


def sprite(video, *, out_dir=None):
    view = _api_data("/x/web-interface/view", bvid=video.bvid)
    page = next((part for part in view.get("pages") or []
                 if isinstance(part, dict) and part.get("page") == video.page), None)
    if page is None or not page.get("cid"):
        raise MediaError(f"Video has no P{video.page}", "invalid_page")
    cid = page["cid"]
    shots = _api_data("/x/player/videoshot", bvid=video.bvid, cid=cid, index=1)
    urls = shots.get("image") or []
    if not urls:
        raise MediaError("Bilibili has no preview sprites for this page", "no_sprites")
    index = shots.get("index") or []
    if not index and shots.get("pvdata"):
        raw = _public_request(_cdn_url(shots["pvdata"]), "Bilibili sprite timestamps")
        if len(raw) % 2:
            raise MediaError("Bilibili returned a truncated sprite timestamp table")
        index = [sec for (sec,) in struct.iter_unpack(">H", raw)]
    if not index:
        raise MediaError("Bilibili did not return sprite timestamps", "no_sprites")
    columns, rows = int(shots.get("img_x_len", 0)), int(shots.get("img_y_len", 0))
    mapping = sprite_cell_seconds(index, columns, rows, len(urls))
    images = []
    with _image_output(out_dir) as (staging, target):
        for i, url in enumerate(urls):
            name = f"{video.bvid}-p{video.page}-sprite-{i + 1:03d}.jpg"
            image = _public_request(_cdn_url(url), "Bilibili preview sprite")
            if not image.startswith(b"\xff\xd8"):
                raise MediaError("Bilibili returned a preview that is not JPEG")
            (staging / name).write_bytes(image)
            images.append(str(target / name))
    return {"bvid": video.bvid, "page": video.page, "cid": cid, "image_paths": images,
            "grid": {"columns": columns, "rows": rows, "cell_width": shots.get("img_x_size"),
                     "cell_height": shots.get("img_y_size")}, "cell_seconds": mapping}


def _run(command, description, *, timeout, env=None):
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=timeout, env=env, check=False)
    except FileNotFoundError:
        raise MediaError(f"Install {description} and add it to PATH", "missing_dependency") from None
    except subprocess.TimeoutExpired:
        raise MediaError(f"{description} timed out", "process_timeout") from None
    if result.returncode:
        raise MediaError(f"{description} failed with exit code {result.returncode}", "process_failed")
    return result.stdout


def _stream_url(video, selector, cookies_file):
    if executable := shutil.which("yt-dlp"):
        launcher, env = [executable], None
    elif executable := shutil.which("uvx"):
        launcher, env = [executable, "yt-dlp"], {**os.environ, "UV_NO_SYNC": "true"}
    else:
        raise MediaError("Install yt-dlp or uvx and add it to PATH", "missing_dependency")
    cookie_arg = ["--cookies", str(cookies_file)] if cookies_file is not None else []
    output = _run(
        [*launcher, "--ignore-config", "--no-playlist", "--no-warnings", "-g",
         "-f", selector, *cookie_arg, video.url],
        "yt-dlp", timeout=120, env=env,
    )
    urls = [line.strip() for line in output.splitlines() if line.strip()]
    if len(urls) != 1 or urlsplit(urls[0]).scheme not in ("http", "https"):
        raise MediaError("yt-dlp did not return one usable stream URL", "stream_unavailable")
    return urls[0]


def _ffmpeg(args, *, timeout):
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise MediaError("Install ffmpeg and add it to PATH", "missing_dependency")
    _run([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *args], "ffmpeg", timeout=timeout)


def frames(video, at, *, quality=720, cookies_file=None, out_dir=None):
    if quality < 1:
        raise MediaError("Quality must be a positive height")
    seconds = [parse_timestamp(value) for value in at.split(",")]
    cookies = validate_cookies_file(cookies_file)
    url = _stream_url(video, f"bestvideo[height<={quality}]/best[height<={quality}]", cookies)
    paths = []
    with _image_output(out_dir) as (staging, target):
        for i, sec in enumerate(seconds):
            if i:
                time.sleep(0.75)
            output = staging / f"{video.bvid}-p{video.page}-{int(round(sec * 1000)):010d}ms-{i + 1:02d}.jpg"
            _ffmpeg(["-ss", f"{sec:.3f}", "-headers", REFERER_HEADER, "-i", url, "-frames:v", "1",
                     "-q:v", "2", str(output)], timeout=120)
            if not output.is_file() or not output.stat().st_size:
                raise MediaError(f"No frame was returned at {sec:g} seconds", "frame_unavailable")
            paths.append(str(target / output.name))
    return {"bvid": video.bvid, "page": video.page, "image_paths": paths, "seconds": seconds}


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
    def __init__(self, api_base, api_key, model, *, timed_segments=True):
        parts = urlsplit(api_base)
        host = (parts.hostname or "").lower()
        is_loopback = host in ("127.0.0.1", "localhost", "::1")
        if (parts.scheme not in ("https", "http") or not host or parts.username or parts.query or parts.fragment
                or (parts.scheme == "http" and not is_loopback)):
            raise MediaError(
                "LEARNING_ASR_API_BASE must use https:// (http:// is only allowed for loopback hosts)",
                "invalid_asr_configuration",
            )
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timed_segments = timed_segments

    def _post(self, endpoint, body, content_type):
        request = Request(self.api_base + endpoint, body, headers={
            "Authorization": f"Bearer {self.api_key}", "Content-Type": content_type,
        })
        opener = build_opener(NoASRRedirect())
        return json.loads(_download(request, "ASR service", timeout=180, opener=opener))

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


def configured_provider(name):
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
        return AliyunASRProvider(*values)
    return OpenAICompatibleASRProvider(*values, timed_segments=name == "openai_compat")


def asr(video, provider: CloudASRProvider, *, cookies_file=None, out=None):
    target = None if out is None else Path(out).expanduser().resolve()
    if target is not None and target.suffix.lower() != ".srt":
        raise MediaError("The ASR output filename must end in .srt")
    cookies = validate_cookies_file(cookies_file)
    url = _stream_url(video, "bestaudio/best", cookies)
    cues = []
    with tempfile.TemporaryDirectory(prefix="learningos-bili-asr-") as temporary:
        directory = Path(temporary)
        _ffmpeg(["-headers", REFERER_HEADER, "-i", url, "-map", "0:a:0", "-vn", "-ar", "16000", "-ac", "1",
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
        target = _output_directory(None) / f"{video.bvid}-p{video.page}.srt"
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=target.parent, prefix=".learningos-bili-", suffix=".tmp", delete=False,
    ) as handle:
        temporary_out = Path(handle.name)
    try:
        temporary_out.write_text(text, encoding="utf-8", newline="\n")
        os.replace(temporary_out, target)
    except BaseException:
        temporary_out.unlink(missing_ok=True)
        raise
    return {"bvid": video.bvid, "page": video.page, "srt_path": str(target), "cue_count": len(cues)}


class JSONArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise MediaError(message, "invalid_arguments")


def main(argv=None):
    parser = JSONArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("sprite", "frames", "asr"):
        command = commands.add_parser(name)
        command.add_argument("url_or_bvid")
        command.add_argument("--page", type=int)
        if name != "asr":
            command.add_argument("--out-dir", type=Path)
        if name != "sprite":
            command.add_argument("--cookies-file", type=Path)
        if name == "frames":
            command.add_argument("--at", required=True, help="Comma-separated timestamps")
            command.add_argument("--quality", type=int, default=720)
        if name == "asr":
            command.add_argument("--provider", choices=("openai_compat", "siliconflow", "aliyun"), default="openai_compat")
            command.add_argument("--out", type=Path)
    try:
        args = parser.parse_args(argv)
        video = parse_video_ref(args.url_or_bvid, args.page)
        if args.command == "sprite":
            result = sprite(video, out_dir=args.out_dir)
        elif args.command == "frames":
            result = frames(video, args.at, quality=args.quality, cookies_file=args.cookies_file, out_dir=args.out_dir)
        else:
            result = asr(video, configured_provider(args.provider), cookies_file=args.cookies_file, out=args.out)
    except MediaError as exc:
        print(json.dumps({"ok": False, "error": {"code": exc.code, "message": str(exc)}}))
        return 2
    except (OSError, ValueError, KeyError, TypeError, AttributeError, wave.Error):
        print(json.dumps({"ok": False, "error": {"code": "media_error",
                                                "message": "Could not process the media response or output file"}}))
        return 2
    print(json.dumps({"ok": True, "command": args.command, **result}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
