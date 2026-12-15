"""Inspect YouTube courses, save a single subtitle track, capture slides, or transcribe audio."""

import importlib.util
import json
import random
import re
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

# Load the sibling by path even under spec_from_file_location, without
# changing the process import path or trusting a same-named installed module.
_spec = importlib.util.spec_from_file_location("_media_common", Path(__file__).with_name("_media_common.py"))
_common = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_common)

MediaError = _common.MediaError
JSONArgumentParser = _common.JSONArgumentParser
parse_timestamp = _common.parse_timestamp
validate_cookies_file = _common.validate_cookies_file
CloudASRProvider = _common.CloudASRProvider
SubtitleCue = _common.SubtitleCue
_run = _common.run_command
_download = _common._download


def configured_provider(name):
    return _common.configured_provider(name, download=_download)


def _format_headers(raw_headers):
    if not isinstance(raw_headers, dict):
        return None
    lines = []
    for key, value in raw_headers.items():
        if not isinstance(key, str) or not isinstance(value, str):
            continue
        if any(ch in key or ch in value for ch in ("\r", "\n", "\x00")) or ":" in key:
            continue
        if key.strip() and value.strip():
            lines.append(f"{key.strip()}: {value.strip()}\r\n")
    return "".join(lines) or None


def _stream_target(video, selector, cookies_file):
    cookie_arg = ["--cookies", str(cookies_file)] if cookies_file is not None else []
    payload = json.loads(_yt_dlp(["--no-playlist", "--no-warnings", "-j", "-f", selector, *cookie_arg, video.url]))
    url = payload.get("url") if isinstance(payload, dict) else None
    if not isinstance(url, str) or urlsplit(url).scheme not in ("http", "https"):
        raise MediaError("yt-dlp did not return one usable stream URL", "stream_unavailable")
    return url, _format_headers(payload.get("http_headers"))


def _stream_url(video, selector, cookies_file):
    return _stream_target(video, selector, cookies_file)[0]


def _ffmpeg(args, *, timeout):
    return _common.run_ffmpeg(args, timeout=timeout, run_fn=_run)


VIDEO_ID = r"[0-9A-Za-z_-]{11}"
HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com")
CLOCK = r"(?:\d+:[0-5]\d|\d+):[0-5]\d"
CHAPTER_LINE = re.compile(rf"^\s*(?:[-*•]\s*)?[\[(]?({CLOCK})(?![\d:])[\])]?\s*[-–—:：|]?\s*(.*)$")
COMMENT_TIME = re.compile(rf"(?<![\d:]){CLOCK}(?![\d:])")
LANG = re.compile(r"[A-Za-z]{2,3}(?:-[0-9A-Za-z]{1,8})*")


@dataclass(frozen=True)
class VideoRef:
    video_id: str

    @property
    def url(self):
        return f"https://www.youtube.com/watch?v={self.video_id}"


@dataclass(frozen=True)
class PlaylistRef:
    playlist_id: str

    @property
    def url(self):
        return f"https://www.youtube.com/playlist?list={self.playlist_id}"


def _split(value, kind):
    if re.match(r"(?:(?:www\.|m\.)?youtube\.com|youtu\.be)/", value, re.I):
        value = "https://" + value
    try:
        parts = urlsplit(value)
        if parts.scheme in ("https", "http") and parts.netloc.lower() in (*HOSTS, "youtu.be"):
            return parts, parse_qs(parts.query, keep_blank_values=True)
    except ValueError:
        pass
    raise MediaError(f"Invalid YouTube {kind} URL", f"invalid_{kind}")


def parse_video_ref(value):
    value = value.strip()
    if re.fullmatch(VIDEO_ID, value):
        return VideoRef(value)
    parts, query = _split(value, "video")
    video_id = ""
    if parts.hostname == "youtu.be":
        video_id = parts.path.removeprefix("/").removesuffix("/")
    elif parts.path in ("/watch", "/watch/") and len(query.get("v", [])) == 1:
        video_id = query["v"][0]
    elif match := re.fullmatch(r"/(?:shorts|live)/([^/]+)/?", parts.path):
        video_id = match[1]
    if not re.fullmatch(VIDEO_ID, video_id):
        raise MediaError("Use a YouTube video URL or 11-character ID", "invalid_video")
    return VideoRef(video_id)


def parse_playlist_ref(value):
    parts, query = _split(value.strip(), "playlist")
    ids = query.get("list", [])
    if (parts.hostname not in HOSTS or parts.path not in ("/playlist", "/playlist/", "/watch", "/watch/")
            or len(ids) != 1 or not re.fullmatch(r"[0-9A-Za-z_-]+", ids[0])):
        raise MediaError("Use a YouTube playlist or watch URL with list=", "invalid_playlist")
    if parts.path.startswith("/watch"):
        parse_video_ref(value)
    return PlaylistRef(ids[0])


def _yt_dlp(args):
    return _common.yt_dlp(args, run_fn=_run)


def _info(ref, *, comments=None, impersonate=False):
    args = ["--dump-single-json", "--skip-download", "--no-warnings", "--no-playlist"]
    if isinstance(ref, PlaylistRef):
        args = ["--flat-playlist", "--dump-single-json", "--no-warnings"]
    if comments is not None:
        if isinstance(ref, PlaylistRef) or not 1 <= comments <= 30:
            raise MediaError("Request 1 to 30 comments on a single video", "invalid_comments")
        args.extend(["--write-comments", "--extractor-args", f"youtube:comment_sort=top;max_comments={comments},all,0,0"])
    if impersonate:
        args.extend(["--impersonate", "chrome"])
    info = json.loads(_yt_dlp([*args, ref.url]))
    if not isinstance(info, dict):
        raise MediaError("Invalid YouTube metadata", "invalid_metadata")
    return info


def _chapters(info):
    chapters = info.get("chapters") or []
    author = []
    for line in (info.get("description") or "").splitlines():
        if match := CHAPTER_LINE.match(line):
            start = parse_timestamp(match[1])
            author.append({"start_time": start, "title": match[2].strip()})
    duration = info.get("duration")
    if (len(author) < 2 or author[0]["start_time"] > 2
            or any(a["start_time"] >= b["start_time"] for a, b in zip(author, author[1:]))
            or (duration and author[-1]["start_time"] >= duration)):
        return chapters, "auto_unverified" if chapters else "none"

    # Keep extractor titles only as a fallback at corroborated boundaries.
    titles = {c.get("start_time"): c.get("title") for c in chapters if isinstance(c, dict)}
    for index, chapter in enumerate(author):
        if not chapter["title"]:
            chapter["title"] = titles.get(chapter["start_time"]) or ""
        chapter["end_time"] = author[index + 1]["start_time"] if index + 1 < len(author) else duration
    return author, "author_verified"


def _identity(video):
    return {"video_id": video.video_id, "canonical_url": video.url}


def meta(ref, *, comments=None):
    info = _info(ref, comments=comments)
    if isinstance(ref, PlaylistRef):
        entries = []
        for entry in info.get("entries") or []:
            if isinstance(entry, dict) and re.fullmatch(VIDEO_ID, entry.get("id") or ""):
                entries.append({**_identity(VideoRef(entry["id"])), "title": entry.get("title"),
                                "duration": entry.get("duration")})
        return {"id": ref.playlist_id, "title": info.get("title"), "count": len(entries), "entries": entries}

    chapters, source = _chapters(info)
    result = {**_identity(ref), "title": info.get("title"), "channel": info.get("channel") or info.get("uploader"),
              "duration": info.get("duration"), "description": info.get("description") or "",
              "chapters": chapters, "chapters_source": source,
              "manual_subs": sorted(info.get("subtitles") or {}),
              "auto_subs": sorted(info.get("automatic_captions") or {})}
    if comments is not None:
        result["comments"] = [
            {"author": row.get("author"), "likes": row.get("like_count") or 0, "text": row.get("text") or "",
             "has_timestamp": bool(COMMENT_TIME.search(row.get("text") or ""))}
            for row in (info.get("comments") or [])[:comments] if isinstance(row, dict)
        ]
    return result


def _chrome_available():
    try:
        targets = _yt_dlp(["--list-impersonate-targets", "--no-warnings"])
    except MediaError as exc:
        if exc.code != "process_failed":
            raise
        return False
    return any(re.match(r"^\s*chrome(?:-|\s|$)", line, re.I) and "unavailable" not in line.lower()
               for line in targets.splitlines())


def _valid_lang(lang):
    return LANG.fullmatch(lang) and lang.lower() != "all" and "tlang" not in lang.lower()


def _native_tracks(tracks):
    native = {}
    for code, formats in (tracks or {}).items():
        if not _valid_lang(code):
            continue
        for fmt in formats:
            if not isinstance(fmt, dict) or fmt.get("ext", "vtt") != "vtt":
                continue
            query = parse_qs(urlsplit(fmt.get("url") or "").query, keep_blank_values=True)
            if any(key.lower() == "tlang" for key in query) or "tlang" in fmt or fmt.get("is_translated"):
                continue
            native[code] = fmt
            break
    return native


def _choose_track(info, lang):
    manual = _native_tracks(info.get("subtitles"))
    auto = _native_tracks(info.get("automatic_captions"))
    original = info.get("language") or next((k[:-5] for k in auto if k.endswith("-orig")), "")
    if not original and len(auto) == 1:
        original = next(iter(auto))

    def matches_original(code):
        return code.split("-")[0].lower() == original.split("-")[0].lower()

    if lang is None:
        if original in manual:
            return original, "manual", manual[original]
        for code in manual:
            if matches_original(code):
                return code, "manual", manual[code]
        for code in manual:
            if code.split("-")[0] in ("en", "zh"):
                return code, "manual", manual[code]
    elif lang in manual:
        return lang, "manual", manual[lang]

    # YouTube exposes the original ASR track as e.g. en-orig alongside translations.
    for code in sorted(auto, key=lambda k: (not k.endswith("-orig"), k != original)):
        if lang and code not in (lang, f"{lang}-orig"):
            continue
        if matches_original(code):
            return code, "auto", auto[code]
    if lang and any(lang in (info.get(field) or {}) for field in ("automatic_captions", "subtitles")):
        raise MediaError("Translated captions are disabled", "invalid_subtitle_lang")
    raise MediaError("No suitable original VTT subtitle track", "no_subtitles")


def subs(video, *, lang=None, out_dir=None, sleep_min=0, sleep_max=0):
    if lang is not None and not _valid_lang(lang):
        raise MediaError("Request one language code without translation", "invalid_subtitle_lang")
    if not 0 <= sleep_min <= sleep_max <= 300:
        raise MediaError("Use 0 <= sleep-min <= sleep-max <= 300", "invalid_sleep")
    impersonated = _chrome_available()
    info = _info(video, impersonate=impersonated)
    code, kind, track = _choose_track(info, lang)
    if sleep_max:
        time.sleep(random.uniform(sleep_min, sleep_max))

    # Reuse the single metadata lookup. Give the downloader just one native
    # format, so it cannot select a translation or fall back to another language.
    field = "subtitles" if kind == "manual" else "automatic_captions"
    selected = {key: info[key] for key in ("id", "title", "extractor", "extractor_key", "webpage_url",
                                            "formats", "duration", "http_headers") if key in info}
    selected[field] = {code: [track]}
    with _common.image_output(out_dir, pattern="*.vtt") as (staging, target):
        with tempfile.TemporaryDirectory(prefix=".learningos-yt-", dir=staging) as temporary:
            download = Path(temporary)
            metadata = download / "selected.json"
            metadata.write_text(json.dumps(selected), encoding="utf-8")
            args = ["--skip-download", "--no-warnings", "--no-playlist", "--retries", "0",
                    "--write-subs" if kind == "manual" else "--write-auto-subs", "--sub-langs", code,
                    "--sub-format", "vtt", "--load-info-json", str(metadata),
                    "-o", str(download / "captions.%(ext)s")]
            if impersonated:
                args.extend(["--impersonate", "chrome"])
            _yt_dlp(args)
            files = list(download.glob("*.vtt"))
            if len(files) != 1 or not files[0].read_text(encoding="utf-8-sig").lstrip().startswith("WEBVTT"):
                raise MediaError("Expected a single WebVTT subtitle file", "subtitle_unavailable")
            name = f"{video.video_id}.{code}.vtt"
            files[0].replace(staging / name)
    return {**_identity(video), "lang": code, "subtitle_type": kind, "impersonated": impersonated,
            "vtt_path": str(target / name),
            "warnings": [] if impersonated else ["Chrome impersonation unavailable, used standard requests."]}


def frames(video, at, *, quality=720, cookies_file=None, out_dir=None):
    seconds = [parse_timestamp(value) for value in at.split(",")]
    url, headers = _stream_target(video, _common.video_selector(quality), validate_cookies_file(cookies_file))
    result = _common.capture_frames(url, video.video_id, seconds,
                                    headers=headers, out_dir=out_dir, run_ffmpeg_fn=_ffmpeg)
    return {**_identity(video), **result}


def scenes(video, *, start=None, end=None, threshold=0.25, max_frames=12, min_gap=5.0,
           quality=720, cookies_file=None, out_dir=None):
    options = _common.scene_options(start, end, threshold, max_frames, min_gap)
    url, headers = _stream_target(video, _common.video_selector(quality), validate_cookies_file(cookies_file))
    result = _common.capture_scenes(url, video.video_id,
                                    headers=headers, out_dir=out_dir, run_ffmpeg_fn=_ffmpeg, **options)
    return {**_identity(video), **result}


def asr(video, provider: CloudASRProvider, *, cookies_file=None, out=None):
    cookies = validate_cookies_file(cookies_file)
    url, headers = _stream_target(video, "bestaudio/best", cookies)
    result = _common.transcribe(video, video.video_id, provider,
                                stream_url_fn=lambda *_: url, run_ffmpeg_fn=_ffmpeg,
                                cookies=cookies, headers=headers, out=out)
    return {**_identity(video), **result}


def _dispatch(args):
    options = vars(args).copy()
    command = options.pop("command")
    value = options.pop("url_or_id")
    ref = parse_playlist_ref(value) if options.pop("playlist", False) else parse_video_ref(value)
    if command == "subs" and any(k.lower() == "tlang" for k in parse_qs(urlsplit(value).query, keep_blank_values=True)):
        raise MediaError("Translated captions are disabled", "invalid_subtitle_lang")
    if command == "asr":
        options["provider"] = configured_provider(args.provider)
    actions = {"meta": meta, "subs": subs, "frames": frames, "scenes": scenes, "asr": asr}
    return actions[command](ref, **options)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = JSONArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("meta", "subs", "frames", "scenes", "asr"):
        command = commands.add_parser(name)
        command.add_argument("url_or_id")
        if name == "meta":
            command.add_argument("--playlist", action="store_true")
            command.add_argument("--comments", type=int)
        elif name == "subs":
            command.add_argument("--lang")
            command.add_argument("--out-dir", type=Path)
            command.add_argument("--sleep-min", type=float, default=0)
            command.add_argument("--sleep-max", type=float, default=0)
        else:
            _common.add_media_options(command, name)

    # Skip leading options and their values. Only url_or_id can be a dash-prefixed ID.
    if argv and argv[0] in commands.choices:
        options = commands.choices[argv[0]]._option_string_actions
        index = 1
        while index < len(argv):
            token = argv[index]
            flag, equals, _ = token.partition("=")
            action = options.get(flag)
            if action is None:
                if token.startswith("-") and re.fullmatch(VIDEO_ID, token):
                    argv[index] = VideoRef(token).url
                break
            # All media options are switches or take one value.
            index += 1 if equals or action.nargs == 0 else 2
    return _common.run_cli(parser, argv, _dispatch)


if __name__ == "__main__":
    sys.exit(main())
