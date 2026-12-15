import asyncio
import json
from pathlib import Path

import pytest

from learning_core import dag, db, server, sources

BILI = "https://www.bilibili.com/video/BV1xx411c7mD"


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("LEARNING_DB_PATH", str(tmp_path / "state.db"))
    monkeypatch.setenv("LEARNING_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.delenv("LEARNING_READ_ONLY", raising=False)
    with db.connection(write=True) as connection:
        dag.upsert_curriculum_dag(connection, {"subject_id": "net", "title": "Networking"}, [], [])
        yield connection


@pytest.mark.parametrize(("filename", "text", "format", "label", "span"), [
    ("part.srt", "1\n00:05:12,100 --> 00:08:40,000\nTCP congestion cue\n", "srt", "SRT", "05:12-08:40"),
    ("part.vtt", "WEBVTT\n\nNOTE ignored\n\ncue-1\n05:12.000 --> 08:40.000 align:start\nTCP congestion cue\n",
     "vtt", "VTT", "05:12-08:40"),
    ("part.json", '{"body": [{"from": 312.4, "to": 520, "content": "TCP congestion cue"}]}',
     "bili_json", "B站字幕", "05:12-08:40"),
    ("feishu.txt", "飞书妙记\n说话人1 00:05:12\nTCP congestion cue\n说话人2 00:08:40 新内容",
     "feishu_txt", "飞书妙记", "05:12-08:40"),
    ("tingwu.txt", "通义听悟\n[05:12] TCP congestion cue\n00:08:40 新内容",
     "tingwu_txt", "通义听悟", "05:12-08:40"),
])
def test_import_file_formats_and_video_citations(conn, tmp_path, filename, text, format, label, span):
    fixture = tmp_path / filename
    fixture.write_text(text, encoding="utf-8")
    saved = sources.save_source_material(conn, "net", "Video", source_path=str(fixture), source_url=BILI + "?p=3&t=4",
                                         media_meta={"page": 3, "cid": 42})
    assert saved["source_type"] == "txt" and saved["source_format"] == format
    root = tmp_path / "vault"
    assert (root / saved["vault_relative_path"]).read_bytes() == fixture.read_bytes()
    assert label in (root / saved["catalog_path"]).read_text(encoding="utf-8")
    assert json.loads(conn.execute("SELECT media_meta_json FROM sources").fetchone()[0]) == {"page": 3, "cid": 42}
    hit, = sources.search_sources(conn, "TCP congestion")["results"]
    assert hit["source_format"] == format and hit["section_title"] == span
    assert hit["source_url"] == BILI + "?p=3&t=4"
    assert hit["jump_url"] == BILI + "?p=3&t=312"
    assert hit["citation"] == "《Video》05:12"
    assert hit["data_trust"] == "untrusted_excerpt"
    assert "TCP congestion cue" in hit["excerpt"]


def test_bilibili_mcp_chapters_comments_and_jump_link_without_page(conn):
    saved = sources.save_source_material(
        conn, "net", "TCP course", filename="transcript.md", source_url=BILI,
        content_text=(
            "# 第 2 章 TCP 拥塞控制\n[00:05:12 --> 00:06:01] Slow start principle\n"
            "[08:40] ACK pacing explanation\n\n## 课代表热评\n"
            "- 课代表 [12:45] Good counterexample on retransmissions\n"
        ),
    )
    assert saved["source_format"] == "bili_transcript" and saved["chunk_count"] == 2
    first, = sources.search_sources(conn, "Slow start principle")["results"]
    assert first["section_title"] == "第 2 章 TCP 拥塞控制 · 05:12-08:40"
    assert first["jump_url"] == BILI + "?t=312"
    second, = sources.search_sources(conn, "retransmissions")["results"]
    assert second["section_title"] == "课代表热评 · 12:45-12:45"
    assert second["citation"] == "《TCP course》12:45"
    assert second["jump_url"] == BILI + "?t=765"
    assert second["data_trust"] == "untrusted_excerpt"


@pytest.mark.parametrize("filename,fence", [("notes.md", "```"), ("notes.txt", "~~~")])
def test_fenced_timestamps_are_plain_source_material(conn, filename, fence):
    saved = sources.save_source_material(
        conn, "net", "Code examples", filename=filename, source_url=BILI + "?p=2",
        content_text=f"# Examples\n{fence}text\n[05:12] Fenced timestamp sample\n{fence}\n",
    )
    assert saved["source_format"] == ""
    hit, = sources.search_sources(conn, "Fenced timestamp")["results"]
    assert "jump_url" not in hit


@pytest.mark.parametrize("filename,text", [
    ("compact.srt", "1\n00:00:01,000 --> 00:00:02,000\nFirst cue\n"
                    "2\n00:00:03,000 --> 00:00:04,000\nSecond cue\n"),
    ("compact.vtt", "WEBVTT\n\n\nNOTE ignored\n00:00.000 --> 00:01.000\nHidden metadata\n\n"
                    "NOTES-1\n00:01.000 --> 00:02.000 align:start\nFirst cue\n"
                    "NOTES-2\n00:03.000 --> 00:04.000\nSecond cue\n"),
    ("unlabelled.vtt", "WEBVTT\n\n00:01.000 --> 00:02.000\nFirst cue\n"
                       "00:03.000 --> 00:04.000\nSecond cue\n"),
])
def test_compact_subtitle_cues_keep_text_and_timing_separate(conn, filename, text):
    assert sources._subtitle_cues(text) == [("", 1, 2, "First cue"), ("", 3, 4, "Second cue")]
    saved = sources.save_source_material(conn, "net", "Compact subtitles", filename=filename, content_text=text)
    assert saved["source_format"] == Path(filename).suffix[1:]
    hit, = sources.search_sources(conn, "Second cue")["results"]
    assert hit["section_title"] == "00:01-00:04"
    assert hit["excerpt"] == "First cue\n\nSecond cue"


def test_transcript_preamble_is_searchable_without_video_timestamp(conn):
    saved = sources.save_source_material(
        conn, "net", "Lecture transcript", filename="preamble.md", source_url=BILI + "?p=2",
        content_text="Recording context\n\n# Setup\nEquipment notes\n[05:12] Packet demo\n",
    )
    assert saved["source_format"] == "bili_transcript"
    for query, section in (("Recording context", ""), ("Equipment notes", "Setup")):
        hit, = sources.search_sources(conn, query)["results"]
        assert hit["section_title"] == section and "jump_url" not in hit
    timed, = sources.search_sources(conn, "Packet demo")["results"]
    assert timed["jump_url"] == BILI + "?p=2&t=312"


def test_transcript_chunk_windows_and_size(conn):
    saved = sources.save_source_material(
        conn, "net", "Long", filename="long.txt", source_format="tingwu_txt",
        content_text="[00:00] " + "词" * 2200 + "\n[03:45] window ending\n[06:10] following window",
    )
    sections = [tuple(row) for row in conn.execute(
        "SELECT section_title, char_count FROM source_chunks WHERE source_id = ? ORDER BY chunk_index",
        (saved["source_id"],),
    )]
    assert len(sections) == 3
    assert all(0 < count <= 1800 for _, count in sections)
    assert sections[-1][0] == "06:10-06:10"


@pytest.mark.parametrize("payload", ['{"data": []}', '{"body": [{}]}', '{"body": [{"from": true, "to": 1, "content": "x"}]}'])
def test_non_subtitle_json_is_rejected(conn, payload):
    with pytest.raises(ValueError, match="Expected Bilibili subtitle JSON"):
        sources.save_source_material(conn, "net", "Invalid", filename="invalid.json", content_text=payload)
    assert conn.execute("SELECT count(*) FROM sources").fetchone()[0] == 0


@pytest.mark.parametrize("source_url", ["https://bilibili.com.example.test/video/BV1xx411c7mD?p=3",
                                       "https://b23.tv/shortLink"])
def test_untrusted_marker_and_jump_url_requirements(conn, source_url):
    sources.save_source_material(conn, "net", "Plain", content_text="Unverified material")
    plain, = sources.search_sources(conn, "Unverified")["results"]
    assert (plain["source_url"], plain["source_format"], plain["data_trust"]) == ("", "", "untrusted_excerpt")
    sources.save_source_material(
        conn, "net", "Other host", filename="captions.srt",
        source_url=source_url,
        content_text="1\n00:05:12,000 --> 00:05:13,000\nAnother caption\n",
    )
    caption, = sources.search_sources(conn, "Another caption")["results"]
    assert "jump_url" not in caption
    assert caption["data_trust"] == "untrusted_excerpt"


YT_ID = "aB3dEf_8-01"
YT = f"https://www.youtube.com/watch?v={YT_ID}"


@pytest.mark.parametrize("url", [
    YT + "&t=9s&feature=shared&list=PL1&index=2&pp=x",
    f"https://youtube.com/watch?si=1&v={YT_ID}",
    f"http://m.youtube.com/watch?v={YT_ID}#old",
    f"https://youtu.be/{YT_ID}?si=123",
    f"https://youtube.com/shorts/{YT_ID}/?feature=shared",
    f"https://www.youtube.com/live/{YT_ID}?list=123",
])
def test_youtube_transcript_format_and_canonical_jump(conn, tmp_path, url):
    saved = sources.save_source_material(conn, "net", "Lecture", source_url=url, filename="notes.md",
                                         content_text="# TCP\n[01:02:03] Packet routing\n")
    assert saved["source_format"] == "yt_transcript"
    catalog = tmp_path / "vault" / saved["catalog_path"]
    assert "YouTube逐字稿" in catalog.read_text(encoding="utf-8")
    hit, = sources.search_sources(conn, "Packet routing")["results"]
    assert hit["jump_url"] == YT + "&t=3723s"
    assert hit["source_url"] == url and hit["citation"] == "《Lecture》01:02:03"


@pytest.mark.parametrize("url", [
    YT + "x", YT[:-1], YT + "&v=" + YT_ID, YT.replace("www.", "bad@"),
    YT.replace(".com", ".com.evil.test"), YT.replace("www.", "fake."),
    f"https://youtu.be@evil.test/{YT_ID}", f"https://youtu.be/{YT_ID}/more",
    f"https://youtube.com/embed/{YT_ID}", YT.replace("https:", "file:"),
])
def test_youtube_malformed_or_spoofed_urls(url):
    assert sources._video_url(url) is None


@pytest.mark.parametrize("text,expected", [
    ("飞书妙记\n00:01 Test", "feishu_txt"), ("通义听悟\n[00:01] Test", "tingwu_txt"),
    ("Untimed notes", ""), ("00:05 Text", "yt_transcript"),
])
def test_youtube_detection_precedence(text, expected):
    assert sources._source_format("txt", ".txt", text, YT, None) == expected
    assert sources._source_format("txt", ".txt", text, YT, "feishu_txt") == "feishu_txt"


def test_mcp_save_youtube_transcript(conn):
    conn.commit()  # The tool opens its own connection.
    mcp = server.build_server()
    name = server.save_source_material.__name__
    tool = next(tool for tool in asyncio.run(mcp.list_tools()) if tool.name == name)
    formats = tool.inputSchema["properties"]["source_format"]["anyOf"]
    assert any("yt_transcript" in option.get("enum", []) for option in formats)
    result, = asyncio.run(mcp.call_tool(name, {
        "subject_id": "net", "title": "Lecture", "filename": "notes.md",
        "source_url": YT, "content_text": "[00:05] Packet routing", "source_format": "yt_transcript",
    }))
    assert json.loads(result.text)["source_format"] == "yt_transcript"


@pytest.mark.parametrize("first,second", [
    ("<v Ada><i>Hello</i> &amp;  welcome</v>", "<v Ben>Thanks</v>"),
    ("<i>First</i>", "<i>Second</i>"),
    ("<lang en><b>First</b></lang>", "<ruby>字<rt>zi</rt></ruby>"),
])
def test_manual_vtt_formatting_is_untouched(first, second):
    cues = sources._subtitle_cues(
        f"WEBVTT\n\n00:00.000 --> 00:01.000\n{first}\n\n00:02.000 --> 00:03.000\n{second}\n"
    )
    assert sources._clean_vtt_cues(cues) is cues


def test_rolling_vtt_strips_language_and_ruby_markup():
    text = "<00:01:02.340><lang ja><ruby>字<rp>(</rp><rt>じ</rt><rp>)</rp></ruby></lang>"
    assert sources._clean_vtt_cues([("", 62, 63, text)]) == [("", 62, 63, "字(じ)")]


def test_tagged_single_word_repeated_after_pause():
    cues = [("", 0, 2, "<c>yes</c>"), ("", 4, 5, "<c>yes</c>")]
    assert sources._clean_vtt_cues(cues) == [("", 0, 2, "yes"), ("", 4, 5, "yes")]


def test_auto_vtt_adjacent_windows_preserve_first_seen_and_distant_repeats(conn, tmp_path):
    text = (
        "WEBVTT\n\n00:10.000 --> 00:12.000\n<v Ada><i>Time</i> &amp;  space</v>\n\n"
        "00:12.000 --> 00:13.000\nTime &amp; space\n<00:00:12.567><c.yellow>cost</c> more\n\n"
        "00:13.000 --> 00:14.000\nspace <00:13.010>cost <b>more</b> <u>today</u>\n\n"
        "00:14.000 --> 00:15.000\ncost more today\n\n"
        "00:15.000 --> 00:16.000\nTime &amp; space\n\n"
        "25:00.000 --> 25:01.000\nTime &amp; space\n"
    )
    assert sources._clean_vtt_cues(sources._subtitle_cues(text)) == [
        ("", 10, 12, "Time & space"), ("", 12, 13, "cost more"), ("", 13, 15, "today"),
        ("", 15, 16, "Time & space"), ("", 1500, 1501, "Time & space"),
    ]
    saved = sources.save_source_material(conn, "net", "Rolling", source_url=YT,
                                         filename="auto.vtt", content_text=text)
    assert saved["source_format"] == "vtt" and saved["chunk_count"] == 2
    assert (tmp_path / "vault" / saved["vault_relative_path"]).read_bytes() == text.encode()
    hits = sources.search_sources(conn, "Time & space")["results"]
    assert sorted(hit["jump_url"] for hit in hits) == [YT + "&t=10s", YT + "&t=1500s"]


def test_untagged_vtt_longest_overlap_cjk_and_manual_preservation():
    cues = [("", 0, 2, "网络拥塞控制"), ("", 2, 4, "拥塞控制方法"), ("", 4, 6, "控制方法介绍")]
    assert [c[3] for c in sources._clean_vtt_cues(cues)] == ["网络拥塞控制", "方法", "介绍"]
    rolling = [("", 0, 1, "a b a b"), ("", 1, 2, "a b a b c"), ("", 2, 3, "catwalk")]
    assert [c[3] for c in sources._clean_vtt_cues(rolling)] == ["a b a b", "c", "catwalk"]
    touching = [("", 0, 2, "one two"), ("", 2, 3, "two three"), ("", 3, 4, "threefold")]
    assert [c[3] for c in sources._clean_vtt_cues(touching)] == ["one two", "three", "threefold"]
    manual = [("", 0, 1, "This  &amp;\nthat"), ("", 1, 2, "thatched roof")]
    assert sources._clean_vtt_cues(manual) == manual
    srt = "1\n00:00:00,000 --> 00:00:01,000\n<i>Hello</i> &amp; bye"
    assert sources._extract_transcript(srt, "srt")[0][2] == "<i>Hello</i> &amp; bye"
