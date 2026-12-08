import json
from pathlib import Path

import pytest

from learning_core import dag, db, sources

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
