import importlib.util
import json
import struct
import sys
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bili_media.py"
SPEC = importlib.util.spec_from_file_location("learningos_bili_media", SCRIPT)
media = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = media
SPEC.loader.exec_module(media)
BV = "BV1xx411c7mD"
URL = f"https://www.bilibili.com/video/{BV}"


@pytest.mark.parametrize(("value", "page", "expected"), [
    (BV, None, 1), (URL, None, 1), (URL + "?p=3&spm_id_from=1", None, 3),
    (URL + "/?p=9", 2, 2), (f"bilibili.com/video/{BV}", 1, 1),
])
def test_parse_video_id_url_and_page(value, page, expected):
    video = media.parse_video_ref(value, page)
    assert video.bvid == BV and video.page == expected
    assert video.url == URL + f"?p={expected}"
    with pytest.raises(ValueError):
        media.parse_video_ref(f"https://bilibili.com.example.test/video/{BV}")
    with pytest.raises(ValueError, match="positive integer"):
        media.parse_video_ref(URL + "?p=0")


@pytest.mark.parametrize(("value", "seconds"), [("05:20", 320), ("12:45", 765), ("01:02:03.250", 3723.25), ("9.5", 9.5)])
def test_timestamps(value, seconds):
    assert media.parse_timestamp(value) == seconds
    with pytest.raises(ValueError):
        media.parse_timestamp("05:60")


def test_sprite_grid_mapping_page_resolution_and_pvdata(tmp_path, monkeypatch):
    assert media.sprite_cell_seconds([0, 0, 8, 14, 19, 25], 2, 1, 2) == {0: 0, 1: 8, 2: 14, 3: 19}
    api_calls = []

    def api(endpoint, **params):
        api_calls.append((endpoint, params))
        if endpoint == "/x/web-interface/view":
            return {"pages": [{"page": 1, "cid": 10}, {"page": 3, "cid": 30}]}
        return {"image": ["//i0.hdslb.com/preview.jpg"], "pvdata": "//i0.hdslb.com/preview.bin",
                "img_x_len": 2, "img_y_len": 1, "img_x_size": 160, "img_y_size": 90}

    monkeypatch.setattr(media, "_api_data", api)
    monkeypatch.setattr(media, "_public_request", lambda url, _: (
        struct.pack(">HHH", 0, 0, 27) if url.endswith(".bin") else b"\xff\xd8preview"
    ))
    result = media.sprite(media.parse_video_ref(URL + "?p=3"), out_dir=tmp_path)
    assert api_calls == [("/x/web-interface/view", {"bvid": BV}),
                         ("/x/player/videoshot", {"bvid": BV, "cid": 30, "index": 1})]
    assert result["grid"] == {"columns": 2, "rows": 1, "cell_width": 160, "cell_height": 90}
    assert result["cell_seconds"] == {0: 0, 1: 27}
    assert Path(result["image_paths"][0]).read_bytes() == b"\xff\xd8preview"


@pytest.mark.parametrize("view,code", [({"pages": [None, 42, "bad page"]}, "invalid_page"),
                                       ({"pages": 42}, "media_error"), (None, "media_error")])
def test_malformed_sprite_metadata_reports_json_error(monkeypatch, capsys, view, code):
    monkeypatch.setattr(media, "_api_data", lambda *args, **kwargs: view)
    assert media.main(["sprite", BV]) == 2
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert result["ok"] is False and result["error"]["code"] == code
    assert not captured.err


@pytest.mark.parametrize("command", ["sprite", "frames"])
@pytest.mark.parametrize("explicit_output", [False, True])
def test_image_failure_cleans_partial_outputs(tmp_path, monkeypatch, command, explicit_output):
    monkeypatch.setattr(media.tempfile, "tempdir", str(tmp_path))
    existing_name = f"{BV}-p1-" + ("sprite-001.jpg" if command == "sprite" else "0000001000ms-01.jpg")
    out_dir = tmp_path if explicit_output else None
    if explicit_output:
        (tmp_path / existing_name).write_bytes(b"preexisting")
        (tmp_path / "unrelated.txt").write_text("keep", encoding="utf-8")
    initial_files = set(tmp_path.iterdir())

    if command == "sprite":
        def api(endpoint, **params):
            if endpoint == "/x/web-interface/view":
                return {"pages": [{"page": 1, "cid": 10}]}
            return {"image": ["//i0.hdslb.com/first.jpg", "//i0.hdslb.com/second.jpg"],
                    "index": [0, 1], "img_x_len": 1, "img_y_len": 1}

        def request(url, description):
            if url.endswith("second.jpg"):
                assert list(tmp_path.glob(f"*/{existing_name}"))
                raise media.MediaError("Sprite download interrupted")
            return b"\xff\xd8preview"

        monkeypatch.setattr(media, "_api_data", api)
        monkeypatch.setattr(media, "_public_request", request)
    else:
        def ffmpeg(args, **kwargs):
            output = Path(args[-1])
            output.write_bytes(b"frame data")
            if args[1] == "2.000":
                assert (output.parent / existing_name).is_file()
                raise media.MediaError("Frame capture interrupted")

        monkeypatch.setattr(media, "_stream_url", lambda *args: "https://video.example.test/stream")
        monkeypatch.setattr(media.time, "sleep", lambda _: None)
        monkeypatch.setattr(media, "_ffmpeg", ffmpeg)

    video = media.parse_video_ref(BV)
    with pytest.raises(media.MediaError, match="interrupted"):
        if command == "sprite":
            media.sprite(video, out_dir=out_dir)
        else:
            media.frames(video, "1,2", out_dir=out_dir)

    assert set(tmp_path.iterdir()) == initial_files
    if explicit_output:
        assert (tmp_path / existing_name).read_bytes() == b"preexisting"
        assert (tmp_path / "unrelated.txt").read_text(encoding="utf-8") == "keep"


def test_frames_roll_back_files_if_publishing_fails(tmp_path, monkeypatch):
    def ffmpeg(args, **kwargs):
        Path(args[-1]).write_bytes(b"new frame")

    monkeypatch.setattr(media, "_stream_url", lambda *args: "https://video.example.test/stream")
    monkeypatch.setattr(media.time, "sleep", lambda _: None)
    monkeypatch.setattr(media, "_ffmpeg", ffmpeg)
    original = tmp_path / f"{BV}-p1-0000001000ms-01.jpg"
    original.write_bytes(b"old frame")
    collision = tmp_path / f"{BV}-p1-0000003000ms-03.jpg"
    collision.mkdir()

    with pytest.raises(IsADirectoryError):
        media.frames(media.parse_video_ref(BV), "1,2,3", out_dir=tmp_path)

    assert original.read_bytes() == b"old frame"
    assert set(tmp_path.iterdir()) == {original, collision}


def test_cookie_rejection_uses_repo_path(tmp_path):
    repo = tmp_path / "project"
    repo.mkdir()
    internal = repo / "fixture.txt"
    internal.touch()
    external = tmp_path / "fixture.txt"
    external.touch()
    with pytest.raises(ValueError, match="outside Git"):
        media.validate_cookies_file(internal, repo_root=repo)
    assert media.validate_cookies_file(external, repo_root=repo) == external.resolve()
    assert media.validate_cookies_file(None) is None


def test_frames_use_direct_url_referer_timestamps_and_throttle(tmp_path, monkeypatch, capsys):
    commands = []
    pauses = []

    def run(command, name, **kwargs):
        commands.append((command, name, kwargs))
        if name == "yt-dlp":
            return "https://video.example.test/dash\n"
        Path(command[-1]).write_bytes(b"mock-jpeg")
        return ""

    monkeypatch.setattr(media.shutil, "which", lambda name: None if name == "yt-dlp" else name)
    monkeypatch.setattr(media, "_run", run)
    monkeypatch.setattr(media.time, "sleep", pauses.append)
    code = media.main(["frames", URL + "?p=3", "--at", "05:20,12:45", "--out-dir", str(tmp_path)])
    output = json.loads(capsys.readouterr().out)
    assert code == 0 and output["ok"] and output["seconds"] == [320, 765]
    assert all(Path(path).read_bytes() == b"mock-jpeg" for path in output["image_paths"])
    yt_args, _, kwargs = commands[0]
    assert yt_args[:2] == ["uvx", "yt-dlp"]
    assert "-g" in yt_args and "--cookies" not in yt_args and "--ignore-config" in yt_args
    assert yt_args[-1] == URL + "?p=3" and "height<=720" in yt_args[yt_args.index("-f") + 1]
    assert kwargs["env"]["UV_NO_SYNC"] == "true"
    for (args, name, _), stamp in zip(commands[1:], ("320.000", "765.000"), strict=True):
        assert name == "ffmpeg"
        assert args[args.index("-ss"):args.index("-ss") + 9] == [
            "-ss", stamp, "-headers", media.REFERER_HEADER, "-i", "https://video.example.test/dash",
            "-frames:v", "1", "-q:v",
        ]
    assert pauses == [0.75]


def write_wave(path):
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\0\0" * 16000)


def test_asr_provider_writes_timed_srt_and_cleans_temporary_audio(tmp_path, monkeypatch):
    clips = []

    class OfflineProvider(media.CloudASRProvider):
        def transcribe(self, audio_path):
            clips.append(audio_path)
            assert media._wave_seconds(audio_path) == 1
            return [media.SubtitleCue(0.125, 0.75, f"Packet {len(clips)}")]

    def ffmpeg(args, **kwargs):
        assert "16000" in args and "-vn" in args
        assert args[args.index("-ac") + 1] == "1"
        for index in range(2):
            write_wave(Path(args[-1] % index))

    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.setenv("TMP", str(tmp_path))
    monkeypatch.setattr(media.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(media, "_ffmpeg", ffmpeg)
    monkeypatch.setattr(media, "_stream_url", lambda *args: "https://audio.example.test/stream")
    result = media.asr(media.parse_video_ref(BV), OfflineProvider(), out=tmp_path / "captions.srt")
    assert result["cue_count"] == 2
    assert Path(result["srt_path"]).read_text(encoding="utf-8") == (
        "1\n00:00:00,125 --> 00:00:00,750\nPacket 1\n\n"
        "2\n00:00:01,125 --> 00:00:01,750\nPacket 2\n"
    )
    assert all(not clip.parent.exists() for clip in clips)


@pytest.mark.parametrize("status", [302, 307, 308])
def test_asr_rejects_redirect_without_forwarding_credentials_or_body(monkeypatch, status):
    received = []
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")

    class ASREndpoint(BaseHTTPRequestHandler):
        def handle_request(self):
            data = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            received.append((self.path, self.headers.get("Authorization"), data))
            if self.path == "/redirect":
                self.send_response(status)
                self.send_header("Location", f"http://localhost:{self.server.server_port}/destination")
                self.end_headers()
            else:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"text":"accepted"}')

        do_POST = do_GET = handle_request

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), ASREndpoint) as endpoint:
        worker = Thread(target=endpoint.serve_forever)
        worker.start()
        try:
            provider = media.OpenAICompatibleASRProvider(
                f"http://127.0.0.1:{endpoint.server_port}", "offline-token", "model",
            )
            assert provider._post("/local", b"audio", "application/octet-stream") == {"text": "accepted"}
            with pytest.raises(media.MediaError) as error:
                provider._post("/redirect", b"audio", "application/octet-stream")
            assert error.value.code == "http_redirect"
        finally:
            endpoint.shutdown()
            worker.join()
    assert received == [("/local", "Bearer offline-token", b"audio"), ("/redirect", "Bearer offline-token", b"audio")]


def test_cloud_provider_contracts_and_unconfigured_guidance(tmp_path, monkeypatch, capsys):
    for key in media.ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    assert media.main(["asr", BV]) == 2
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == "asr_not_configured" and all(key in error["message"] for key in media.ENV_KEYS)

    wav = tmp_path / "source.wav"
    write_wave(wav)
    monkeypatch.setenv("LEARNING_ASR_API_BASE", "https://api.example.test/v1")
    monkeypatch.setenv("LEARNING_ASR_API_KEY", "offline-token")
    monkeypatch.setenv("LEARNING_ASR_MODEL", "offline-model")

    def response(request, *args, **kwargs):
        if request.full_url.endswith("/chat/completions"):
            payload = json.loads(request.data)
            assert payload["messages"][0]["content"][0]["input_audio"]["data"].startswith("data:audio/wav;base64,")
            return b'{"choices":[{"message":{"content":"Aliyun text"}}]}'
        assert request.full_url.endswith("/audio/transcriptions")
        assert b"offline-model" in request.data
        if b"verbose_json" in request.data:
            return b'{"segments":[{"start":0.1,"end":0.9,"text":"Timed cue"}]}'
        return b'{"text":"SiliconFlow text"}'

    monkeypatch.setattr(media, "_download", response)
    expected = {
        "openai_compat": media.SubtitleCue(0.1, 0.9, "Timed cue"),
        "siliconflow": media.SubtitleCue(0, 1, "SiliconFlow text"),
        "aliyun": media.SubtitleCue(0, 1, "Aliyun text"),
    }
    for name, cue in expected.items():
        assert media.configured_provider(name).transcribe(wav) == [cue]


def test_scene_filter_seeking_referer_and_extra_frame(tmp_path, monkeypatch, capsys):
    def run(command, name, **kwargs):
        if name == "yt-dlp":
            assert command[-1] == URL + "?p=3" and "--ignore-config" in command
            assert "--cookies" not in command and "height<=480" in command[command.index("-f") + 1]
            return "https://video.example.test/dash"
        assert kwargs["return_stderr"]
        assert command[command.index("-ss"):command.index("-i")] == [
            "-ss", "60.0", "-t", "30.0", "-headers", media.REFERER_HEADER,
        ]
        filters = command[command.index("-vf") + 1]
        assert "gt(scene,0.3)" in filters and "showinfo" in filters and "gte(t-prev_selected_t,4.0)" in filters
        assert command[command.index("-frames:v") + 1] == "3"
        for i in range(1, 4):
            Path(command[-1] % i).write_bytes(b"frame")
        return "\n".join(f"[Parsed_showinfo] pts_time:{n} duration:0.1" for n in (0, 4.25, 10))

    monkeypatch.setattr(media.shutil, "which", lambda name: name)
    monkeypatch.setattr(media, "_run", run)
    assert media.main(["scenes", BV, "--page", "3", "--start", "01:00", "--end", "90", "--quality", "480",
                       "--max-frames", "2", "--min-gap", "4", "--threshold", "0.3", "--out-dir", str(tmp_path)]) == 0
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert not captured.err and result["ok"] and result["truncated"] and result["threshold"] == 0.3
    assert result["seconds"] == [60, 64.25] and result["page"] == 3
    assert sorted(tmp_path.iterdir()) == list(map(Path, result["image_paths"]))


@pytest.mark.parametrize("args", [
    ["--threshold", "0"], ["--threshold", "1"], ["--threshold", "nan"], ["--max-frames", "0"],
    ["--max-frames", "31"], ["--min-gap", "-1"], ["--min-gap", "inf"], ["--start", "5", "--end", "5"],
    ["--start", "1:61"], ["--quality", "0"],
])
def test_scene_validation_before_stream_resolution(monkeypatch, capsys, args):
    monkeypatch.setattr(media, "_stream_url", lambda *a: pytest.fail("unexpected network"))
    assert media.main(["scenes", BV, *args]) == 2
    captured = capsys.readouterr()
    assert json.loads(captured.out)["ok"] is False and not captured.err


@pytest.mark.parametrize("failure", ["exception", "missing", "no_log"])
def test_scene_failures_are_atomic(tmp_path, monkeypatch, failure):
    def ffmpeg(args, **kwargs):
        Path(args[-1] % 1).write_bytes(b"new frame")
        if failure == "exception":
            raise media.MediaError("interrupted")
        return "" if failure == "no_log" else "pts_time:0\npts_time:5"

    original = tmp_path / f"{BV}-p1-scene-001.jpg"
    original.write_bytes(b"old frame")
    monkeypatch.setattr(media, "_stream_url", lambda *a: "https://video.example.test")
    monkeypatch.setattr(media, "_ffmpeg", ffmpeg)
    with pytest.raises(media.MediaError):
        media.scenes(media.parse_video_ref(BV), out_dir=tmp_path)
    assert list(tmp_path.iterdir()) == [original] and original.read_bytes() == b"old frame"


@pytest.mark.parametrize("base", ["https://@host", "https://:secret@host"])
def test_asr_rejects_empty_username(base):
    with pytest.raises(media.MediaError) as error:
        media.OpenAICompatibleASRProvider(base, "key", "model")
    assert error.value.code == "invalid_asr_configuration"
