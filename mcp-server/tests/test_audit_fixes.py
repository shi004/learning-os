"""Regression tests for full-codebase audit fixes (F-01..F-08, F-12, Q-01..Q-04, Q-06, Q-11)."""

import http.client
import importlib.util
import json
import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.request import Request

import pytest

from learning_core import dag, db, lectures, lint, obsidian_sync, scheduler, server, sources, triage

NOW = datetime(2026, 12, 8, 12, tzinfo=UTC)
BILI_MEDIA_PATH = Path(__file__).resolve().parents[1] / "scripts" / "bili_media.py"


def _load_bili_media():
    spec = importlib.util.spec_from_file_location("bili_media_audit", BILI_MEDIA_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    root = tmp_path / "vault"
    monkeypatch.setenv("LEARNING_DB_PATH", str(tmp_path / "data" / "state.db"))
    monkeypatch.setenv("LEARNING_VAULT_PATH", str(root))
    monkeypatch.delenv("LEARNING_READ_ONLY", raising=False)
    return root


def test_f01_incremental_lecture_save_preserves_concept_ids_and_warns_on_overwrite(isolated):
    server.upsert_curriculum_dag(
        {"subject_id": "net", "title": "Networking"},
        [{"concept_id": "tcp", "title": "TCP"}, {"concept_id": "syn", "title": "SYN"}],
    )
    server.save_lecture_note(
        "net", "L1", "01 TCP", ["tcp", "syn"],
        sections=[{"heading": "Handshake", "body": "Original body"}],
        qa_entries=[{"question": "Why 3-way?", "answer": "Original answer"}],
    )
    updated = server.save_lecture_note(
        "net", "L1", "01 TCP", ["tcp"],
        sections=[{"heading": "Handshake", "body": "Merged body"}],
    )
    assert updated["concept_ids"] == ["tcp", "syn"]
    assert any("Replaced existing section" in w["message"] for w in updated["warnings"])


def test_f02_directory_scan_failure_preserves_canvas_and_concept_backlinks(isolated, monkeypatch):
    root = isolated
    server.upsert_curriculum_dag(
        {"subject_id": "ds", "title": "DS"},
        [{"concept_id": "a", "title": "Stack"}],
    )
    server.save_lecture_note("ds", "L1", "01 Stack", ["a"], sections=[{"heading": "Intro", "body": "Body"}])
    server.sync_obsidian_vault()
    canvas_path = root / "Projects/DS/00_知识地图.canvas"
    concept_path = root / "Projects/DS/03_概念卡/Stack.md"
    board = json.loads(canvas_path.read_bytes())
    board["nodes"].append({"id": "user-note", "type": "text", "text": "Memo", "x": 10, "y": 10, "width": 100, "height": 60})
    board["edges"].append({"id": "user-edge", "fromNode": "user-note", "toNode": "lc:lecture:L1", "label": "Keep"})
    canvas_path.write_text(json.dumps(board, ensure_ascii=False, indent=2), encoding="utf-8")
    before_canvas = canvas_path.read_bytes()
    assert "## 关联讲义" in concept_path.read_text(encoding="utf-8")

    real_iterdir = Path.iterdir
    lecture_dir = (root / "Projects/DS/02_课程讲义").resolve()

    def broken_iterdir(self):
        if self.resolve() == lecture_dir:
            raise PermissionError("Simulated unreadable lecture directory")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", broken_iterdir)
    res = server.sync_obsidian_vault()
    assert any("Lecture scan skipped" in w["message"] for w in res["warnings"])
    assert any("Canvas skipped" in w["message"] for w in res["warnings"])
    assert canvas_path.read_bytes() == before_canvas
    assert "## 关联讲义" in concept_path.read_text(encoding="utf-8")


def test_f03_artifact_collision_across_lectures_and_invalid_lecture_id(isolated):
    root = isolated
    server.upsert_curriculum_dag({"subject_id": "ds", "title": "DS"}, [{"concept_id": "a", "title": "A"}])
    server.save_lecture_note("ds", "L1", "01 One", ["a"])
    server.save_lecture_note("ds", "L2", "02 Two", ["a"])

    with pytest.raises(ValueError, match="Unknown lecture_id"):
        server.save_learning_artifact("ds", "demo_html", "demo.html", content_text="<p>X</p>", lecture_id="nope")
    assert not (root / "Projects/DS/06_附件/demos/demo.html").exists()

    first = server.save_learning_artifact("ds", "demo_html", "demo.html", content_text="<p>One</p>", lecture_id="L1")
    second = server.save_learning_artifact("ds", "demo_html", "demo.html", content_text="<p>Two</p>", lecture_id="L2")
    assert first["vault_relative_path"].endswith("demo.html")
    assert second["vault_relative_path"].endswith("demo-2.html")
    assert Path(first["absolute_path"]).read_text(encoding="utf-8") == "<p>One</p>"
    assert Path(second["absolute_path"]).read_text(encoding="utf-8") == "<p>Two</p>"


def test_f04_unclosed_markdown_fence_auto_closed_without_duplicating_blocks(isolated):
    root = isolated
    server.upsert_curriculum_dag(
        {"subject_id": "ds", "title": "DS"},
        [{"concept_id": "a", "title": "Stack", "summary": "Broken:\n```python\nx = 1"}],
    )
    first = server.sync_obsidian_vault()
    assert any("Auto-closed unclosed Markdown code fence" in w["message"] for w in first["warnings"])
    note_path = root / "Projects/DS/03_概念卡/Stack.md"
    content1 = note_path.read_text(encoding="utf-8")
    assert content1.count(obsidian_sync.START) == 1
    assert content1.count(obsidian_sync.END) == 1

    server.sync_obsidian_vault()
    content2 = note_path.read_text(encoding="utf-8")
    assert content2 == content1


def test_f05_and_q01_resource_disambiguation_custom_edge_props_and_extra_canvases(isolated):
    root = isolated
    server.upsert_curriculum_dag(
        {"subject_id": "ds", "title": "DS"},
        [{"concept_id": "a", "title": "A"}, {"concept_id": "b", "title": "B"}],
        [{"from_concept_id": "a", "to_concept_id": "b", "relation_type": "prerequisite"}],
    )
    lec = server.save_lecture_note("ds", "L1", "SharedName", ["a"])
    server.sync_obsidian_vault()

    # F-05 part 2: managed edge preserves user label & color across sync
    canvas_path = root / "Projects/DS/00_知识地图.canvas"
    board = json.loads(canvas_path.read_bytes())
    for edge in board["edges"]:
        if edge["id"].startswith("lc:edge:"):
            edge["label"] = "Custom Label"
            edge["color"] = "6"
    canvas_path.write_text(json.dumps(board, ensure_ascii=False, indent=2), encoding="utf-8")
    server.sync_obsidian_vault()
    board_after = json.loads(canvas_path.read_bytes())
    managed_edge = next(e for e in board_after["edges"] if e["id"].startswith("lc:edge:"))
    assert managed_edge["label"] == "Custom Label" and managed_edge["color"] == "6"

    # F-05 part 1: file in 01_资料索引 with same stem makes bare [[SharedName]] ambiguous
    res_file = root / "Projects/DS/01_资料索引/SharedName.md"
    res_file.write_text("Archive referencing [[SharedName]]", encoding="utf-8")
    note_file = root / "Elsewhere/ref.md"
    note_file.parent.mkdir(parents=True, exist_ok=True)
    note_file.write_text("Bare [[SharedName]] and full [[Projects/DS/02_课程讲义/SharedName]]", encoding="utf-8")

    # Q-01: custom canvas referencing lecture path is updated by rename_lectures
    custom_canvas = root / "Elsewhere/Board.canvas"
    custom_canvas.write_text(json.dumps({
        "nodes": [{"id": "n1", "type": "file", "file": lec["vault_relative_path"], "x": 0, "y": 0, "width": 200, "height": 100}],
        "edges": [],
    }), encoding="utf-8")

    preview = server.rename_lectures("ds", [{"lecture_id": "L1", "new_title": "01 Renamed"}], dry_run=True)
    assert "Elsewhere/Board.canvas" in preview["rewritten_files"]
    renamed = server.rename_lectures("ds", [{"lecture_id": "L1", "new_title": "01 Renamed"}], dry_run=False)
    new_path = renamed["renamed"][0]["new_path"]
    assert res_file.read_text(encoding="utf-8") == "Archive referencing [[SharedName]]"
    ref_text = note_file.read_text(encoding="utf-8")
    assert "Bare [[SharedName]]" in ref_text
    assert f"[[{new_path[:-3]}]]" in ref_text
    assert json.loads(custom_canvas.read_bytes())["nodes"][0]["file"] == new_path


def test_f06_three_equal_tier_cards_rotate_without_starvation(isolated):
    with db.connection(write=True) as conn:
        dag.upsert_curriculum_dag(conn, {"subject_id": "ds", "title": "DS"}, [{"concept_id": "a", "title": "A"}], [], now=NOW)
        db.upsert_cards(conn, [
            {"card_id": cid, "concept_id": "a", "card_type": "flashcard", "scaffold_step": 3,
             "prompt": f"P {cid}", "answer": "Ans", "rubric": "Rub", "qa_passed": True}
            for cid in ("card-a", "card-b", "card-c")
        ], now=NOW)
        picked = []
        current_time = NOW
        for _ in range(6):
            q = scheduler.get_interleaved_queue(conn, "ds", now=current_time)
            cid = q["items"][0]["card"]["card_id"]
            picked.append(cid)
            res = triage.record_attempt(conn, "a", "s", "drill", 2, card_id=cid, now=current_time)
            current_time = datetime.fromisoformat(res["fsrs_due"]) + timedelta(minutes=1)
        assert picked == ["card-a", "card-b", "card-c", "card-a", "card-b", "card-c"]


def test_f07_strong_hint_high_score_does_not_reset_circuit_breaker_or_advance(isolated):
    with db.connection(write=True) as conn:
        dag.upsert_curriculum_dag(conn, {"subject_id": "ds", "title": "DS"}, [{"concept_id": "a", "title": "A"}], [], now=NOW)
        r1 = triage.record_attempt(conn, "a", "s1", "drill", 3, hint_tier_used=2, now=NOW)
        assert r1["round_in_question"] == 1
        assert r1["triage_action"] == "VERIFY_WITH_VARIANT"
        r2 = triage.record_attempt(conn, "a", "s1", "drill", 2, hint_tier_used=3, now=NOW + timedelta(minutes=1))
        assert r2["round_in_question"] == 2
        assert r2["triage_action"] == "VERIFY_WITH_VARIANT"
        r3 = triage.record_attempt(conn, "a", "s1", "drill", 3, hint_tier_used=2, now=NOW + timedelta(minutes=2))
        assert r3["round_in_question"] == 3
        assert r3["triage_action"] == "CIRCUIT_BREAK_SCAFFOLD"


def test_f08_two_hop_cross_subject_probe_accepts_own_recommendation(isolated):
    with db.connection(write=True) as conn:
        dag.upsert_curriculum_dag(conn, {"subject_id": "s1", "title": "S1"}, [{"concept_id": "c", "title": "C"}], [], now=NOW)
        dag.upsert_curriculum_dag(conn, {"subject_id": "s2", "title": "S2"}, [{"concept_id": "b", "title": "B"}],
                                  [{"from_concept_id": "c", "to_concept_id": "b", "relation_type": "prerequisite"}], now=NOW)
        dag.upsert_curriculum_dag(conn, {"subject_id": "s3", "title": "S3"}, [{"concept_id": "a", "title": "A"}],
                                  [{"from_concept_id": "b", "to_concept_id": "a", "relation_type": "prerequisite"}], now=NOW)
        p1 = dag.plan_diagnostic_probe(conn, "s3", last_probe_result={"concept_id": "a", "passed": False})
        assert p1["targets"][0]["concept_id"] == "b"
        p2 = dag.plan_diagnostic_probe(conn, "s3", last_probe_result={"concept_id": "b", "passed": False})
        assert p2["targets"][0]["concept_id"] == "c"
        p3 = dag.plan_diagnostic_probe(conn, "s3", last_probe_result={"concept_id": "c", "passed": True})
        assert p3["subject_id"] == "s3"


def test_f12_and_q11_vault_ancestor_symlink_and_readonly_direct_guards(isolated, tmp_path, monkeypatch):
    root = isolated
    server.upsert_curriculum_dag({"subject_id": "ds", "title": "DS"}, [{"concept_id": "a", "title": "A"}])

    # Q-11: direct Python call with read_only connection is blocked BEFORE touching filesystem
    with db.connection(read_only=True) as ro_conn:
        with pytest.raises(ValueError, match="read-only"):
            lectures.save_learning_artifact(ro_conn, "ds", "demo_html", "blocked.html", content_text="<p>No</p>")
        with pytest.raises(ValueError, match="read-only"):
            obsidian_sync.sync_obsidian_vault(ro_conn)
    assert not (root / "Projects/DS/06_附件/demos/blocked.html").exists()

    # F-12: vault ancestor symlink/junction rejected by _vault_root and health_check
    real_parent = tmp_path / "real_parent"
    real_parent.mkdir()
    link_parent = tmp_path / "link_parent"
    try:
        link_parent.symlink_to(real_parent, target_is_directory=True)
    except OSError as exc:
        if os.name == "nt":
            import subprocess
            res = subprocess.run(["cmd", "/c", "mklink", "/J", str(link_parent), str(real_parent)],
                                 capture_output=True, text=True, check=False)
            if res.returncode != 0:
                pytest.skip(f"symlinks/junctions unavailable: {exc}")
        else:
            pytest.skip(f"symlinks unavailable: {exc}")
    monkeypatch.setenv("LEARNING_VAULT_PATH", str(link_parent / "vault"))
    with pytest.raises(ValueError, match="symlink|junction"):
        obsidian_sync._vault_root()
    health = server.health_check()
    assert health["vault_writable"] is False
    assert not (real_parent / "vault").exists()


def test_f12_bili_media_https_incomplete_read_and_atomic_asr_write(tmp_path, monkeypatch):
    bm = _load_bili_media()
    with pytest.raises(bm.MediaError, match="https://"):
        bm.OpenAICompatibleASRProvider("http://example.com/v1", "key", "whisper")
    local = bm.OpenAICompatibleASRProvider("http://127.0.0.1:8000/v1", "key", "whisper")
    assert local.api_base == "http://127.0.0.1:8000/v1"

    class BrokenResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, n):
            raise http.client.IncompleteRead(b"partial")

    class BrokenOpener:
        def open(self, req, timeout=30):
            return BrokenResponse()

    with pytest.raises(bm.MediaError) as exc_info:
        bm._download(Request("https://example.com/x"), "Test", opener=BrokenOpener())
    assert exc_info.value.code == "network_error"

    redirect = bm.TrustedCDNRedirect()
    with pytest.raises(bm.MediaError, match="invalid sprite URL"):
        redirect.redirect_request(Request("https://i0.hdslb.com/a.jpg"), None, 302, "Found", {}, "https://evil.example/x.jpg")

    # Atomic ASR write preserves existing .srt if os.replace fails
    out = tmp_path / "existing.srt"
    out.write_text("OLD SRT", encoding="utf-8")
    monkeypatch.setattr(bm, "_stream_url", lambda *a, **k: "https://example.com/stream")

    def fake_ffmpeg(cmd, timeout=900):
        import wave
        wav = Path(cmd[-1].replace("%04d", "0000"))
        with wave.open(str(wav), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x00" * 16000)

    class DummyProvider(bm.CloudASRProvider):
        def transcribe(self, audio_path):
            return [bm.SubtitleCue(0, 1, "Hello")]

    monkeypatch.setattr(bm, "_ffmpeg", fake_ffmpeg)
    monkeypatch.setattr(os, "replace", lambda src, dst: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        bm.asr(bm.VideoRef("BV1xx411c7mD", 1), DummyProvider(), out=out)
    assert out.read_text(encoding="utf-8") == "OLD SRT"
    assert not list(tmp_path.glob(".learningos-bili-*.tmp"))


def test_q02_empty_windows_plain_md_no_jump_url_and_malformed_srt_warning(isolated):
    server.upsert_curriculum_dag({"subject_id": "net", "title": "Net"}, [])
    bili = "https://www.bilibili.com/video/BV1xx411c7mD?p=1"

    # Long whitespace in paragraph produces no empty chunks
    spaced = "A" + (" " * (sources.CHUNK_SIZE + 50)) + "B"
    chunks = list(sources._windows(spaced))
    assert chunks == ["A", "B"]

    # Plain Markdown with time-looking heading does NOT get a jump_url
    plain = server.save_source_material(
        "net", "Plain Notes", filename="notes.md", source_url=bili,
        content_text="## 05:12-08:40\n\nOrdinary markdown note about routers.",
    )
    assert plain["source_format"] == ""
    hit, = server.search_sources("routers", subject_id="net")["results"]
    assert "jump_url" not in hit

    # SRT with malformed block logs warning while keeping valid cues
    srt = "1\n00:00:01,000 --> 00:00:02,000\nValid cue\n\n2\nBAD TIMING\nLost text\n"
    saved = server.save_source_material("net", "Sub", filename="sub.srt", content_text=srt)
    assert any("Skipped 1 malformed subtitle block" in w for w in saved["warnings"])


def test_q03_v4_partial_schema_repair_and_per_subject_backfill_retry(isolated, monkeypatch):
    root = isolated
    db_path = Path(os.environ["LEARNING_DB_PATH"])
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as raw, raw:
        for schema in (db.SCHEMA, db.SOURCE_SCHEMA, db.SUBJECT_EDGE_SCHEMA, db.LECTURE_SCHEMA):
            raw.executescript(schema)
        # Deliberately omit V4_COLUMNS while user_version=4 and both lecture tables exist
        assert raw.execute("PRAGMA user_version").fetchone()[0] == 4

    with db.connection() as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(sources)")}
        assert {"source_format", "media_meta_json"} <= cols

    # Per-subject backfill retry after one subject directory recovers
    server.upsert_curriculum_dag({"subject_id": "s1", "title": "S1"}, [{"concept_id": "c1", "title": "C1"}])
    server.upsert_curriculum_dag({"subject_id": "s2", "title": "S2"}, [{"concept_id": "c2", "title": "C2"}])
    server.save_lecture_note("s1", "L1", "01 Alpha", ["c1"], sections=[{"heading": "H1", "body": "AlphaOnlyToken"}])
    server.save_lecture_note("s2", "L2", "01 Beta", ["c2"], sections=[{"heading": "H2", "body": "BetaOnlyToken"}])
    with db.connection(write=True) as conn:
        conn.execute("DELETE FROM lectures_index")

    real_iterdir = Path.iterdir
    s2_dir = (root / "Projects/S2/02_课程讲义").resolve()
    blocked = True

    def flaky_iterdir(self):
        if blocked and self.resolve() == s2_dir:
            raise PermissionError("s2 unavailable")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", flaky_iterdir)
    assert server.search_knowledge("AlphaOnlyToken")["results"][0]["lecture_id"] == "L1"
    assert server.search_knowledge("BetaOnlyToken")["results"] == []
    blocked = False
    assert server.search_knowledge("BetaOnlyToken")["results"][0]["lecture_id"] == "L2"


def test_q04_lint_ignores_fenced_attachments_and_reports_unreadable_lectures(isolated, monkeypatch):
    root = isolated
    server.upsert_curriculum_dag({"subject_id": "net", "title": "Net"}, [{"concept_id": "a", "title": "A"}])
    server.save_lecture_note(
        "net", "L1", "01 Fence Test", ["a"],
        sections=[{
            "heading": "Examples",
            "body": "```md\n![[06_附件/images/example-only.png]]\n```\nInline `[[06_附件/demos/inline.html]]`.",
        }],
    )
    report = server.audit_knowledge_base("net")
    assert report["broken_lecture_attachments"] == []
    assert report["unreadable_lectures"] == []

    bad = root / "Projects/Net/02_课程讲义/broken.md"
    bad.write_text("---\ntype: lecture\nlecture_id: [broken\n---\nbody", encoding="utf-8")
    report2 = server.audit_knowledge_base("net")
    assert len(report2["unreadable_lectures"]) == 1
    assert report2["unreadable_lectures"][0]["path"].endswith("broken.md")


def test_q06_prepare_source_material_runs_before_write_connection(isolated, monkeypatch):
    server.upsert_curriculum_dag({"subject_id": "net", "title": "Net"}, [])
    events = []
    real_prepare = sources.prepare_source_material
    real_conn = db.connection

    def tracked_prepare(*args, **kwargs):
        events.append("prepare")
        return real_prepare(*args, **kwargs)

    def tracked_conn(*args, **kwargs):
        if kwargs.get("write"):
            events.append("write_conn")
        return real_conn(*args, **kwargs)

    monkeypatch.setattr(sources, "prepare_source_material", tracked_prepare)
    monkeypatch.setattr(db, "connection", tracked_conn)
    server.save_source_material("net", "Guide", content_text="Packet flow notes", filename="guide.txt")
    assert events == ["prepare", "write_conn"]
