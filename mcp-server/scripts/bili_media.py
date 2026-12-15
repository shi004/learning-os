"""Fetch Bilibili preview images, capture frames or scenes, or transcribe audio."""

import importlib.util
import json
import math
import re
import shutil
import struct
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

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
NoASRRedirect = _common.NoASRRedirect
OpenAICompatibleASRProvider = _common.OpenAICompatibleASRProvider
AliyunASRProvider = _common.AliyunASRProvider
render_srt = _common.render_srt
_wave_seconds = _common._wave_seconds
_image_output = _common.image_output
_run = _common.run_command
_download = _common._download


def configured_provider(name):
    return _common.configured_provider(name, download=_download)


def _stream_url(video, selector, cookies_file):
    return _common.yt_dlp_stream_url(video.url, selector, cookies_file, run_fn=_run)


def _ffmpeg(args, *, timeout):
    return _common.run_ffmpeg(args, timeout=timeout, run_fn=_run)


BVID = r"BV[0-9A-Za-z]{10}"
REFERER = "https://www.bilibili.com/"
REFERER_HEADER = f"Referer: {REFERER}\r\n"
API = "https://api.bilibili.com"
REPO_ROOT = _common.REPO_ROOT
ENV_KEYS = _common.ENV_KEYS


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


def sprite_cell_seconds(index, columns, rows, image_count):
    """Map zero-based row-major cells across all sheets to seconds."""
    if min(columns, rows, image_count) < 1:
        raise MediaError("Bilibili returned an invalid sprite grid")
    # A leading sentinel, followed by the actual first frame at second zero.
    timestamps = index[1:] if list(index[:2]) == [0, 0] else index
    if any(type(sec) not in (int, float) or not (0 <= sec < math.inf) for sec in timestamps):
        raise MediaError("Bilibili returned invalid sprite timestamps")
    return dict(enumerate(timestamps[:columns * rows * image_count]))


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


def frames(video, at, *, quality=720, cookies_file=None, out_dir=None):
    seconds = [parse_timestamp(value) for value in at.split(",")]
    url = _stream_url(video, _common.video_selector(quality), validate_cookies_file(cookies_file))
    result = _common.capture_frames(url, f"{video.bvid}-p{video.page}", seconds, headers=REFERER_HEADER,
                                    out_dir=out_dir, run_ffmpeg_fn=_ffmpeg)
    return {"bvid": video.bvid, "page": video.page, **result}


def scenes(video, *, start=None, end=None, threshold=0.25, max_frames=12, min_gap=5.0,
           quality=720, cookies_file=None, out_dir=None):
    options = _common.scene_options(start, end, threshold, max_frames, min_gap)
    url = _stream_url(video, _common.video_selector(quality), validate_cookies_file(cookies_file))
    result = _common.capture_scenes(url, f"{video.bvid}-p{video.page}", headers=REFERER_HEADER,
                                    out_dir=out_dir, run_ffmpeg_fn=_ffmpeg, **options)
    return {"bvid": video.bvid, "page": video.page, **result}


def asr(video, provider: CloudASRProvider, *, cookies_file=None, out=None):
    result = _common.transcribe(video, f"{video.bvid}-p{video.page}", provider, headers=REFERER_HEADER,
                                stream_url_fn=_stream_url, run_ffmpeg_fn=_ffmpeg,
                                cookies=validate_cookies_file(cookies_file), out=out)
    return {"bvid": video.bvid, "page": video.page, **result}


def _dispatch(args):
    video = parse_video_ref(args.url_or_bvid, args.page)
    options = vars(args).copy()
    for key in ("command", "url_or_bvid", "page"):
        del options[key]
    if args.command == "asr":
        options["provider"] = configured_provider(args.provider)
    commands = {"sprite": sprite, "frames": frames, "scenes": scenes, "asr": asr}
    return commands[args.command](video, **options)


def main(argv=None):
    parser = JSONArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("sprite", "frames", "scenes", "asr"):
        command = commands.add_parser(name)
        command.add_argument("url_or_bvid")
        command.add_argument("--page", type=int)
        if name == "sprite":
            command.add_argument("--out-dir", type=Path)
        else:
            _common.add_media_options(command, name)
    return _common.run_cli(parser, argv, _dispatch)


if __name__ == "__main__":
    sys.exit(main())
