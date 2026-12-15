import importlib.util
import json
import sys
import wave
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "yt_media.py"
SPEC = importlib.util.spec_from_file_location("learningos_yt_media", SCRIPT)
media = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = media
SPEC.loader.exec_module(media)

ID = "aB3dEf_8-01"
URL = f"https://www.youtube.com/watch?v={ID}"
PLAYLIST = "https://www.youtube.com/playlist?list=PL_123-a"
TRACK = {"ext": "vtt", "url": "https://example.test/caption?lang=en"}
TRANSLATED = {**TRACK, "url": TRACK["url"] + "&tlang=fr"}
VTT = b"WEBVTT\n\n00:00.000 --> 00:01.000\nOffline\n"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(media.shutil, "which", lambda name: name)
    monkeypatch.setattr(media, "_run", lambda *a, **kw: pytest.fail(f"unexpected process {a}"))


def invoke(capsys, *args, success=True):
    assert media.main(list(args)) == (0 if success else 2)
    captured = capsys.readouterr()
    assert not captured.err
    result = json.loads(captured.out)
    assert result["ok"] is success
    return result if success else result["error"]


@pytest.mark.parametrize("value", [
    ID, URL, URL + "&pp=x&si=123&list=PL_123-a&index=3&t=12s", f"m.youtube.com/watch?v={ID}",
    f"http://youtube.com/live/{ID}/", f"https://youtu.be/{ID}?feature=share", f"youtube.com/shorts/{ID}",
])
def test_video_refs(value):
    ref = media.parse_video_ref(value)
    assert ref.video_id == ID and ref.url == URL


@pytest.mark.parametrize("value", [
    ID[:-1], ID + "0", URL + "&v=" + ID, URL.replace("www.", "evil@"), URL.replace("www.", "@"),
    URL.replace(".com", ".com.example.test"), URL.replace("www.", "other."),
    "https://youtu.be/" + ID + "/other", URL.replace("https", "ftp"), "https://[invalid",
])
def test_invalid_video_ref_is_json_error(value, capsys):
    assert invoke(capsys, "meta", value, success=False)["code"] == "invalid_video"


@pytest.mark.parametrize("value", [
    URL, PLAYLIST + "&list=extra", PLAYLIST.replace("www.", "bad@"),
    PLAYLIST.replace("youtube.com", "youtube.com.example.test"), PLAYLIST + "%26t=0",
])
def test_bad_playlist_ref(value):
    with pytest.raises(media.MediaError):
        media.parse_playlist_ref(value)


def mock_metadata(monkeypatch, data):
    calls = []

    def run(args, name, **kwargs):
        assert args[:2] == ["yt-dlp", "--ignore-config"] and name == "yt-dlp"
        assert "--cookies" not in args and "--no-warnings" in args and "--dump-single-json" in args
        calls.append(args)
        return json.dumps(data)

    monkeypatch.setattr(media, "_run", run)
    return calls


def test_playlist_watch_url_flat_entries(monkeypatch, capsys):
    calls = mock_metadata(monkeypatch, {"title": "Series", "id": "PL_123-a", "entries": [
        None, {"id": ID, "title": "Session 1", "duration": 30}, {"id": "bad"},
    ]})
    result = invoke(capsys, "meta", URL + "&list=PL_123-a&index=4", "--playlist")
    command, = calls
    assert "--flat-playlist" in command and command[-1] == PLAYLIST
    assert result["count"] == 1 and result["id"] == "PL_123-a" and result["title"] == "Series"
    assert result["entries"] == [{"video_id": ID, "title": "Session 1", "duration": 30, "canonical_url": URL}]


def test_dash_prefixed_video_id(monkeypatch, capsys):
    calls = mock_metadata(monkeypatch, {})
    video_id = "-" + ID[1:]
    assert invoke(capsys, "meta", video_id)["video_id"] == video_id
    assert calls[0][-1] == f"https://www.youtube.com/watch?v={video_id}"


@pytest.mark.parametrize("options", [
    ["--sleep-min", "0", "--sleep-max", "0"],
    ["--sleep-max", "0"],
    ["--sleep-min=0", "--out-dir", "captions"],
])
@pytest.mark.parametrize("video_id", [ID, "-wtIMTCHWuI"])
def test_subs_options_before_id(monkeypatch, capsys, options, video_id):
    monkeypatch.setattr(media, "subs", lambda video, **kwargs: {"video_id": video.video_id})
    assert invoke(capsys, "subs", *options, video_id)["video_id"] == video_id


def test_scenes_threshold_requires_value(capsys):
    error = invoke(capsys, "scenes", "--threshold", success=False)
    assert error["code"] == "invalid_arguments" and "--threshold" in error["message"]


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_and_bad_arguments_are_json(capsys, flag):
    with pytest.raises(SystemExit) as exc:
        media.main(["subs", flag])
    captured = capsys.readouterr()
    assert exc.value.code == 0 and "--lang" in json.loads(captured.out)["help"] and not captured.err
    assert invoke(capsys, "frames", ID, success=False)["code"] == "invalid_arguments"
    assert invoke(capsys, "subs", URL + "&tlang=fr", success=False)["code"] == "invalid_subtitle_lang"


def test_metadata_verifies_description_over_generated_chapters(monkeypatch, capsys):
    description = "Course\n00:00 Intro\n- 01:00 – Flow\n[1:02:03] Review"
    calls = mock_metadata(monkeypatch, {
        "title": "TCP", "channel": "Teacher", "duration": 3800, "description": description,
        "chapters": [{"start_time": 0, "title": "Auto"}, {"start_time": 100, "title": "Incorrect"}],
        "subtitles": {"zh-Hans": []}, "automatic_captions": {"en": []},
        "comments": [{"author": "A", "like_count": 42, "text": "Read 1:02:03!"},
                     {"author": "B", "text": "Thanks"}, {"text": "hidden"}],
    })
    result = invoke(capsys, "meta", ID, "--comments", "2")
    command, = calls
    assert command[-1] == URL and "--skip-download" in command and "--write-comments" in command
    assert command[command.index("--extractor-args") + 1] == "youtube:comment_sort=top;max_comments=2,all,0,0"
    assert result["video_id"] == ID and result["canonical_url"] == URL and result["description"] == description
    assert result["manual_subs"] == ["zh-Hans"] and result["auto_subs"] == ["en"]
    assert result["chapters_source"] == "author_verified"
    assert result["chapters"] == [
        {"start_time": 0, "title": "Intro", "end_time": 60},
        {"start_time": 60, "title": "Flow", "end_time": 3723},
        {"start_time": 3723, "title": "Review", "end_time": 3800},
    ]
    assert result["comments"] == [
        {"author": "A", "likes": 42, "text": "Read 1:02:03!", "has_timestamp": True},
        {"author": "B", "likes": 0, "text": "Thanks", "has_timestamp": False},
    ]


@pytest.mark.parametrize("description,chapters,source", [
    ("0:00 Intro\n0:45 Part", [], "author_verified"),
    ("1:00 Middle\n3:00 End", [{"start_time": 0}], "auto_unverified"),
    ("00:00 Intro\n01:00 Flow\n00:30 Skip", [{"start_time": 0}], "auto_unverified"),
    ("Watch at 0:00\n0:10 One", [], "none"), ("", [], "none"),
])
def test_chapter_classification(monkeypatch, capsys, description, chapters, source):
    calls = mock_metadata(monkeypatch, {"description": description, "chapters": chapters})
    result = invoke(capsys, "meta", URL)
    assert result["chapters_source"] == source
    assert "comments" not in result and "--write-comments" not in calls[0]


@pytest.mark.parametrize("args", [["--comments", "0"], ["--comments", "31"], ["--playlist", "--comments", "1"]])
def test_comments_bounds(capsys, args):
    error = invoke(capsys, "meta", PLAYLIST if "--playlist" in args else ID, *args, success=False)
    assert error["code"] == "invalid_comments"


@pytest.mark.parametrize("lang", ["all", "ALL", "en,zh", "en.*", "*", "en&tlang=fr", "tlang", "en-tlang", "../en", ""])
def test_hard_language_guard_before_any_process(capsys, lang):
    assert invoke(capsys, "subs", ID, "--lang", lang, success=False)["code"] == "invalid_subtitle_lang"


@pytest.mark.parametrize("low,high", [("-1", "0"), ("5", "4"), ("1", "301"), ("nan", "10"), ("1", "inf")])
def test_invalid_sleep(capsys, low, high):
    assert invoke(capsys, "subs", ID, "--sleep-min", low, "--sleep-max", high, success=False)["code"] == "invalid_sleep"


def subtitle_runner(monkeypatch, info, *, chrome=True, failure=None):
    calls = []

    def run(command, name, **kwargs):
        assert command[:2] == ["yt-dlp", "--ignore-config"] and "--cookies" not in command
        calls.append(command)
        if "--list-impersonate-targets" in command:
            if chrome is None:
                raise media.MediaError("no option", "process_failed")
            return "Chrome-131 Windows-10 curl_cffi" if chrome else "Chrome (unavailable)"
        assert ("--impersonate" in command) == bool(chrome)
        if "--dump-single-json" in command:
            assert command[-1] == URL
            return json.dumps(info)
        assert "--load-info-json" in command and "--skip-download" in command
        assert command[command.index("--sub-format") + 1] == "vtt"
        data = json.loads(Path(command[command.index("--load-info-json") + 1]).read_text(encoding="utf-8"))
        code = command[command.index("--sub-langs") + 1]
        assert data.get("automatic_captions", data.get("subtitles")) == {code: [TRACK]}
        assert ("--write-auto-subs" in command) == ("automatic_captions" in data)
        assert ("--write-subs" in command) == ("subtitles" in data)
        out_dir = Path(command[command.index("-o") + 1]).parent
        (out_dir / f"captions.{code}.vtt").write_bytes(VTT if failure != "empty" else b"")
        if failure == "extra":
            (out_dir / "other.vtt").write_bytes(VTT)
        if failure == "process":
            (out_dir / "other.part").touch()
            raise media.MediaError("interrupted", "process_failed")
        return ""

    monkeypatch.setattr(media, "_run", run)
    return calls


@pytest.mark.parametrize("manual,auto,language,lang,expected,kind,chrome", [
    (["en", "de"], ["de-orig"], "de", None, "de", "manual", True),
    (["en", "de"], ["de-orig"], "de-DE", None, "de", "manual", True),
    (["en", "de"], ["de"], None, None, "de", "manual", False),
    (["de", "zh-Hans"], ["ja-orig"], "ja", None, "zh-Hans", "manual", False),
    (["de", "en-US"], ["ja-orig"], "ja", None, "en-US", "manual", None),
    (["de"], ["en-orig"], "en", None, "en-orig", "auto", True),
    ([], ["en-orig"], None, "en", "en-orig", "auto", False),
    (["de", "en"], ["en"], "en", "de", "de", "manual", True),
    ([], ["en"], "en", None, "en", "auto", True),
])
def test_subs_single_native_track_and_jitter(monkeypatch, capsys, tmp_path, manual, auto, language,
                                            lang, expected, kind, chrome):
    info = {"language": language, "subtitles": {k: [TRACK] for k in manual},
            "automatic_captions": {"fr": [TRANSLATED], **{k: [TRANSLATED, TRACK] for k in auto}}}
    calls = subtitle_runner(monkeypatch, info, chrome=chrome)
    pauses = []
    monkeypatch.setattr(media.random, "uniform", lambda low, high: (low + high) / 2)
    monkeypatch.setattr(media.time, "sleep", pauses.append)
    result = invoke(capsys, "subs", ID, "--sleep-min", "1", "--sleep-max", "2", "--out-dir", str(tmp_path),
                    *(["--lang", lang] if lang else []))
    assert pauses == [1.5] and len(calls) == 3
    assert result["lang"] == expected and result["subtitle_type"] == kind and result["canonical_url"] == URL
    assert result["impersonated"] is bool(chrome) and bool(result["warnings"]) != bool(chrome)
    assert list(tmp_path.iterdir()) == [Path(result["vtt_path"])]
    assert Path(result["vtt_path"]).read_bytes() == VTT


@pytest.mark.parametrize("args,code", [([], "no_subtitles"), (["--lang", "fr"], "invalid_subtitle_lang")])
def test_translated_auto_never_downloaded(monkeypatch, capsys, args, code):
    calls = subtitle_runner(monkeypatch, {"language": "en", "automatic_captions": {"fr": [TRANSLATED]}})
    assert invoke(capsys, "subs", ID, *args, success=False)["code"] == code
    assert len(calls) == 2


def test_translation_guard_also_checks_manual_track_urls(monkeypatch, capsys):
    calls = subtitle_runner(monkeypatch, {"subtitles": {"fr": [TRANSLATED]}})
    assert invoke(capsys, "subs", ID, "--lang", "fr", success=False)["code"] == "invalid_subtitle_lang"
    assert len(calls) == 2


@pytest.mark.parametrize("failure", ["extra", "process", "empty"])
def test_subtitle_stage_cleanup_preserves_existing(monkeypatch, capsys, tmp_path, failure):
    original = tmp_path / f"{ID}.en.vtt"
    original.write_bytes(b"keep")
    calls = subtitle_runner(monkeypatch, {"subtitles": {"en": [TRACK]}}, failure=failure)
    invoke(capsys, "subs", ID, "--out-dir", str(tmp_path), success=False)
    assert len(calls) == 3 and list(tmp_path.iterdir()) == [original] and original.read_bytes() == b"keep"


@pytest.mark.parametrize("command", ["scenes", "frames"])
def test_direct_video_stream_forwards_yt_dlp_headers(monkeypatch, capsys, tmp_path, command):
    def run(args, name, **kwargs):
        if name == "yt-dlp":
            assert "--ignore-config" in args and "-j" in args and args[-1] == URL
            assert "--cookies" not in args and "height<=720" in args[args.index("-f") + 1]
            return json.dumps({
                "url": "https://video.example.test/dash",
                "http_headers": {
                    "User-Agent": "Mozilla/5.0 TestBrowser",
                    "Bad\r\nHeader": "ignored",
                    "Accept": "text/html",
                },
            })
        assert name == "ffmpeg" and "-headers" in args
        hdrs = args[args.index("-headers") + 1]
        assert "User-Agent: Mozilla/5.0 TestBrowser\r\n" in hdrs
        assert "Accept: text/html\r\n" in hdrs and "Bad" not in hdrs
        assert args[args.index("-i") + 1] == "https://video.example.test/dash"
        if command == "scenes":
            Path(args[-1] % 1).write_bytes(b"frame")
            return "pts_time:0"
        Path(args[-1]).write_bytes(b"frame")
        return ""

    monkeypatch.setattr(media, "_run", run)
    monkeypatch.setattr(media.time, "sleep", lambda n: None)
    extra = ["--at", "0,1:02"] if command == "frames" else ["--max-frames", "1"]
    result = invoke(capsys, command, ID, "--out-dir", str(tmp_path), *extra)
    assert result["seconds"] == ([0, 62] if command == "frames" else [0])
    assert not result.get("truncated") and result["video_id"] == ID
    assert all(Path(path).read_bytes() == b"frame" for path in result["image_paths"])


def test_asr_explicit_cookies_and_timed_output(tmp_path, monkeypatch, capsys):
    cookies = tmp_path / "cookies.txt"
    cookies.touch()

    def run(args, name, **kwargs):
        if name == "yt-dlp":
            assert "--ignore-config" in args and "-j" in args and "bestaudio/best" in args and args[-1] == URL
            assert args[args.index("--cookies") + 1] == str(cookies)
            return json.dumps({
                "url": "https://video.example.test/audio",
                "http_headers": {"User-Agent": "Mozilla/5.0 AudioAgent"},
            })
        assert name == "ffmpeg" and "-headers" in args
        assert "User-Agent: Mozilla/5.0 AudioAgent\r\n" in args[args.index("-headers") + 1]
        with wave.open(args[-1] % 0, "wb") as clip:
            clip.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            clip.writeframes(b"\0\0" * 16000)

    class Provider(media.CloudASRProvider):
        def transcribe(self, audio_path):
            return [media.SubtitleCue(0, 1, "Speech")]

    monkeypatch.setattr(media, "_run", run)
    monkeypatch.setattr(media, "configured_provider", lambda name: Provider())
    out = tmp_path / "result.srt"
    result = invoke(capsys, "asr", ID, "--cookies-file", str(cookies), "--out", str(out))
    assert result["cue_count"] == 1 and result["srt_path"] == str(out)
    assert out.read_text(encoding="utf-8") == "1\n00:00:00,000 --> 00:00:01,000\nSpeech\n"
