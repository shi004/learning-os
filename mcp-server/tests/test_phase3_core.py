import asyncio
import json
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fsrs import Rating, ReviewLog

from learning_core import config, dag, db, obsidian_sync, scheduler, server, studio, triage

NOW = datetime(2026, 1, 2, 12, tzinfo=UTC)


@pytest.fixture
def vault(tmp_path, monkeypatch):
    root = tmp_path / "vault"
    monkeypatch.setenv("LEARNING_DB_PATH", str(tmp_path / "state.db"))
    monkeypatch.setenv("LEARNING_VAULT_PATH", str(root))
    for key in ("LEARNING_READ_ONLY", "LEARNING_HOST_PROFILE", "LEARNING_DISABLED_TOOLS"):
        monkeypatch.delenv(key, raising=False)
    return root


def seed(conn):
    dag.upsert_curriculum_dag(conn, {"subject_id": "net", "title": "Network"}, [
        {"concept_id": "window", "title": "Send window"},
    ], [], now=NOW)


def test_default_paths_and_environment_precedence(monkeypatch, tmp_path):
    monkeypatch.setattr(config.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("LEARNING_DB_PATH", raising=False)
    monkeypatch.delenv("LEARNING_VAULT_PATH", raising=False)
    assert config.database_path() == tmp_path / "LearningOS/data/state.db"
    assert config.vault_path() == tmp_path / "LearningOS/vault"
    monkeypatch.setenv("LEARNING_DB_PATH", "~/custom.db")
    monkeypatch.setenv("LEARNING_VAULT_PATH", str(tmp_path / "custom-vault"))
    assert config.database_path() == config.Path("~/custom.db").expanduser()
    monkeypatch.setenv("LEARNING_DB_PATH", str(tmp_path / "override.db"))
    assert config.database_path() == tmp_path / "override.db"
    assert config.vault_path() == tmp_path / "custom-vault"


def test_host_profiles_and_disabled_tool_patterns(vault, monkeypatch):
    async def inspect():
        instance = server.build_server()
        return {tool.name for tool in await instance.list_tools()}, await instance.list_resources()

    default, resources = asyncio.run(inspect())
    assert len(default) == 26
    assert {str(resource.uri) for resource in resources} == {server.STUDIO_URI}
    monkeypatch.setenv("LEARNING_HOST_PROFILE", "headless")
    headless, resources = asyncio.run(inspect())
    assert len(headless) == 19 and not resources
    assert headless == {tool for tool in default if not tool.startswith("studio_")} - {"open_learning_studio"}
    monkeypatch.setenv("LEARNING_HOST_PROFILE", "antigravity")
    monkeypatch.setenv("LEARNING_DISABLED_TOOLS", " studio_*, search_?, record_attempt, audit_* ,")
    assert config.disabled_tools() == ("studio_*", "search_?", "record_attempt", "audit_*")
    filtered, resources = asyncio.run(inspect())
    assert filtered == default - {"record_attempt", "audit_knowledge_base"} - {
        tool for tool in default if tool.startswith("studio_")
    }
    assert {str(resource.uri) for resource in resources} == {server.STUDIO_URI}
    monkeypatch.setenv("LEARNING_DISABLED_TOOLS", "open_learning_studio")
    filtered, resources = asyncio.run(inspect())
    assert filtered == default - {"open_learning_studio"}
    assert {str(resource.uri) for resource in resources} == {server.STUDIO_URI}
    monkeypatch.setenv("LEARNING_DISABLED_TOOLS", "open_learning_studio, studio_*")
    filtered, resources = asyncio.run(inspect())
    assert filtered == headless and not resources
    monkeypatch.setenv("LEARNING_HOST_PROFILE", "unknown")
    with pytest.raises(ValueError, match="Unknown LEARNING_HOST_PROFILE"):
        server.build_server()


@pytest.mark.parametrize("setting", ["1", "TRUE", "Yes"])
def test_read_only_blocks_all_write_tools(vault, monkeypatch, setting):
    with db.connection(write=True) as conn:
        seed(conn)
    monkeypatch.setenv("LEARNING_READ_ONLY", setting)
    for tool, args in (
        (server.upsert_curriculum_dag, ({}, [])), (server.upsert_cards, ([],)),
        (server.record_attempt, ("window", "s", "drill", 0)), (server.resolve_misconception, ("window",)),
        (server.sync_obsidian_vault, ()), (server.save_lecture_note, ("net", "first", "First", ["window"])),
        (server.rename_lectures, ("net", [], False)), (server.delete_lectures, ("net", ["first"], None, False)),
        (server.save_learning_artifact, ("net", "demo_html", "demo.html")),
        (server.save_source_material, ("net", "Source")), (server.studio_submit_drill, ("window", "card", "s")),
        (server.studio_sync_vault, ()),
    ):
        with pytest.raises(ValueError, match=r"Server is running in read-only mode \(LEARNING_READ_ONLY=1\)"):
            tool(*args)
    assert server.search_knowledge("window")["match_type"] == "exact"
    assert not server.health_check()["vault_writable"] and not vault.exists()


def test_read_only_allows_rename_preview(vault, monkeypatch):
    with db.connection(write=True) as conn:
        seed(conn)
    saved = server.save_lecture_note("net", "first", "First", ["window"])
    original = vault / saved["vault_relative_path"]
    original_bytes = original.read_bytes()
    updates = [{"lecture_id": "first", "new_title": "Revised"}]
    monkeypatch.setenv("LEARNING_READ_ONLY", "1")

    preview = server.rename_lectures("net", updates, dry_run=True)
    rename, = preview["renamed"]
    assert preview["dry_run"] and rename["old_title"] == "First" and rename["new_title"] == "Revised"
    assert original == vault / rename["old_path"]
    with pytest.raises(ValueError, match="read-only mode"):
        server.rename_lectures("net", updates, dry_run=False)
    assert original.read_bytes() == original_bytes
    assert not (vault / rename["new_path"]).exists()


def test_bundled_studio_render_handler_reports_uninitialized_calls():
    assert 'throw new Error("Studio render handler is not initialized")' in server._bundled_studio_html()


def test_learning_coach_documents_host_and_managed_frontmatter_contracts():
    skill_dir = Path(__file__).resolve().parents[1] / "skills" / "learning-coach"
    refs = skill_dir / "references"
    skill = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    contracts = (refs / "mcp-contracts.md").read_text(encoding="utf-8")
    schema = (refs / "obsidian-schema.md").read_text(encoding="utf-8")
    course = (refs / "bilibili-course.md").read_text(encoding="utf-8")

    assert "Antigravity 20 / Headless 19" in skill
    assert "| `open_learning_studio` | 仅限 Antigravity" in skill
    for guide in (skill, contracts):
        assert "`LEARNING_HOST_PROFILE=headless`" in guide
        assert "严禁直接调用任何 `studio_*` 工具" in guide
    for guide in (contracts, course):
        assert "`https://www.bilibili.com/video/BV...?p=X`" in guide and "`b23.tv`" in guide
    assert "`--page P`" in course
    assert "在所有科目中关联的全部概念" in contracts
    managed = re.search(r"系统托管键（([^）]+)）", schema)[1]
    assert set(re.findall(r"`([^`]+)`", managed)) == obsidian_sync.SYSTEM_KEYS


def test_studio_html_caches_bundled_and_invalidates_override(vault, tmp_path, monkeypatch):
    calls = []

    class Resource:
        def joinpath(self, *parts):
            assert parts == ("assets", "studio.html")
            return self

        def read_text(self, *, encoding):
            calls.append("bundled")
            return "built"

    server._bundled_studio_html.cache_clear()
    server._override_studio_html.cache_clear()
    monkeypatch.delenv("LEARNING_STUDIO_HTML", raising=False)
    monkeypatch.setattr(server, "files", lambda package: Resource())
    try:
        assert server.studio_html() == server.studio_html() == "built"
        assert calls == ["bundled"]
        override = tmp_path / "studio.html"
        override.write_text("one", encoding="utf-8")
        monkeypatch.setenv("LEARNING_STUDIO_HTML", str(override))
        original = override.stat()
        assert server.studio_html() == server.studio_html() == "one"
        assert server._override_studio_html.cache_info().hits == 1
        override.write_text("two", encoding="utf-8")
        os.utime(override, ns=(original.st_atime_ns, original.st_mtime_ns + 2_000_000_000))
        assert server.studio_html() == "two"
        override.write_text("size change", encoding="utf-8")
        os.utime(override, ns=(original.st_atime_ns, original.st_mtime_ns + 2_000_000_000))
        assert server.studio_html() == "size change"
    finally:
        server._bundled_studio_html.cache_clear()
        server._override_studio_html.cache_clear()


def test_dynamic_cards_rotate_and_only_real_attempts_store_review_log(vault):
    with db.connection(write=True) as conn:
        seed(conn)
        db.upsert_cards(conn, [{
            "card_id": f"card-{step}", "concept_id": "window", "scaffold_step": step, "card_type": kind,
            "prompt": "Explain a send window.", "answer": "Outstanding packets", "rubric": "Name the sender limit",
            "qa_passed": True,
        } for step, kind in enumerate(("worked_example", "fill_step", "flashcard", "transfer"), 1)])

        def selected():
            at = NOW + timedelta(hours=3)
            return scheduler.get_interleaved_queue(conn, "net", now=at)["items"][0]["card"]["card_id"]

        assert selected() == "card-2"
        real = triage.record_attempt(conn, "window", "s", "drill", 2, card_id="card-3", now=NOW)
        triage.record_attempt(conn, "window", "s", "drill", 0, card_id="card-4", is_simulated=True, now=NOW)
        triage.record_attempt(conn, "window", "s", "drill", 2, now=NOW + timedelta(minutes=1))
        log, simulated, _ = [row[0] for row in conn.execute("SELECT review_log_json FROM attempts ORDER BY attempt_id")]
        assert simulated is None
        assert log == real["review_log_json"]
        review = ReviewLog.from_dict(json.loads(log))
        assert review.rating is Rating.Good and review.review_datetime == NOW
        for state, card_id in (("new", "card-2"), ("fragile", "card-1"), ("learning", "card-4"), ("mastered", "card-4")):
            conn.execute("UPDATE concepts SET mastery_state = ?, fsrs_due = ?", (state, NOW.isoformat()))
            assert selected() == card_id


def test_misconception_resolution_and_real_reactivation(vault):
    with db.connection(write=True) as conn:
        seed(conn)

        def miss(key, title, *, simulated=False):
            return triage.record_attempt(conn, "window", "s", "drill", 0, error_type="misconception",
                                         misconception_id=key, misconception={"title": title},
                                         is_simulated=simulated, now=NOW)

        for _ in range(3):
            miss("resolved", "Window paradox")
        miss("active", "Other misconception")
        done = triage.resolve_misconception(conn, "resolved", resolution_note="Two clean retests", now=NOW)
        assert done["resolved_at"] == done["last_seen_at"] == NOW.isoformat()
        assert done["resolution_note"] == "Two clean retests" and done["status"] == "resolved"
        miss("resolved", "Window paradox", simulated=True)
        assert [m["misconception_id"] for m in scheduler.get_mastery_report(conn, "net")["top_misconceptions"]] == ["active"]
        assert [m["misconception_id"] for m in studio.get_studio_state(conn, "net", "mistakes")["misconceptions"]] == ["active"]
        obsidian_sync.sync_obsidian_vault(conn, now=NOW)
        ledger = (vault / "01_Misconceptions.md").read_text(encoding="utf-8")
        assert ledger.index("Other misconception") < ledger.index("Window paradox")
        reopened = triage.resolve_misconception(conn, "resolved", status="active", now=NOW)
        assert reopened["resolved_at"] is None and reopened["resolution_note"] == done["resolution_note"]
        triage.resolve_misconception(conn, "resolved", now=NOW)
        miss("resolved", "Window paradox")
        row = dict(conn.execute("SELECT * FROM misconceptions WHERE misconception_id = 'resolved'").fetchone())
        assert row["status"] == "active" and row["resolved_at"] is None and row["occurrence_count"] == 4
        with pytest.raises(ValueError, match="Unknown misconception_id"):
            triage.resolve_misconception(conn, "missing")
        with pytest.raises(ValueError, match="status"):
            triage.resolve_misconception(conn, "resolved", "archived")
