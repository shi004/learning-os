"""Tests for safe lecture deletion (vault/.trash/), wikilink redirects, and Studio roadmaps."""

import json
from datetime import datetime, timezone

import pytest

from learning_core import dag, db, lectures, obsidian_sync, server, sources, studio

NOW = datetime(2026, 12, 25, 14, 0, tzinfo=timezone.utc)


@pytest.fixture
def vault(tmp_path, monkeypatch):
    root = tmp_path / "vault"
    monkeypatch.setenv("LEARNING_DB_PATH", str(tmp_path / "state.db"))
    monkeypatch.setenv("LEARNING_VAULT_PATH", str(root))
    for key in ("LEARNING_READ_ONLY", "LEARNING_HOST_PROFILE", "LEARNING_DISABLED_TOOLS"):
        monkeypatch.delenv(key, raising=False)
    return root


def _seed(conn):
    dag.upsert_curriculum_dag(
        conn,
        {"subject_id": "net", "title": "计算机网络", "goal": "掌握网络协议"},
        [
            {"concept_id": "tcp", "title": "TCP 可靠传输", "difficulty_tier": 2},
            {"concept_id": "tls", "title": "TLS 握手", "difficulty_tier": 3},
            {"concept_id": "http", "title": "HTTP 协议", "difficulty_tier": 1},
        ],
        [{"from_concept_id": "tcp", "to_concept_id": "tls"}],
        now=NOW,
    )


def _make_lectures(conn):
    l1 = lectures.save_lecture_note(
        conn, "net", "lec-01", "01 传输层与 TCP", ["tcp"],
        sections=[{"heading": "TCP", "body": "三次握手与流量控制。"}],
        now=NOW,
    )
    l2 = lectures.save_lecture_note(
        conn, "net", "lec-dup", "02 重复的 TCP 补课", ["tcp", "tls"],
        sections=[{"heading": "重复内容", "body": "独一无二的待删关键词 ZZZZZ_DELETE_ME。"}],
        related_lecture_ids=["lec-01"],
        now=NOW,
    )
    l3 = lectures.save_lecture_note(
        conn, "net", "lec-03", "03 HTTP 与 TLS", ["tls", "http"],
        sections=[{"heading": "引用", "body": "参见前面补课笔记。"}],
        related_lecture_ids=["lec-dup"],
        now=NOW,
    )
    return l1, l2, l3


def test_delete_lectures_dry_run_default_and_trash_redirect(vault, tmp_path):
    with db.connection(write=True) as conn:
        _seed(conn)
        l1, l2, l3 = _make_lectures(conn)
        demo = lectures.save_learning_artifact(
            conn, "net", "demo_html", "handshake.html",
            content_text="<!doctype html><title>Handshake</title>",
            lecture_id="lec-dup",
        )
        obsidian_sync.sync_obsidian_vault(conn, "net", now=NOW)

    project = vault / "Projects" / "计算机网络"
    old_file = vault / l2["vault_relative_path"]
    target_file = vault / l1["vault_relative_path"]
    peer_file = vault / l3["vault_relative_path"]
    canvas_file = project / "00_知识地图.canvas"
    demo_file = vault / demo["vault_relative_path"]

    # Add wikilinks across normal note, table pipe alias, code block, and immutable 01_资料索引
    user_doc = vault / "Notes.md"
    old_stem = old_file.stem
    old_rel_no_ext = l2["vault_relative_path"][:-3]
    user_doc.write_text(
        "\n".join([
            f"正文引用 [[{old_rel_no_ext}|旧讲义别名]] 与 [[{old_stem}]]。",
            f"| 项 | [[{old_rel_no_ext}\\|表格别名]] |",
            f"行内代码 `[[{old_rel_no_ext}]]` 与 <code>[[{old_stem}]]</code> 不改。",
            "```markdown",
            f"[[{old_rel_no_ext}]]",
            "```",
        ]) + "\n",
        encoding="utf-8",
    )
    resource_dir = project / "01_资料索引"
    resource_dir.mkdir(parents=True, exist_ok=True)
    immutable_doc = resource_dir / "raw.md"
    immutable_doc.write_text(f"保留原件 [[{old_rel_no_ext}]]\n", encoding="utf-8")

    # Add a secondary custom canvas referencing the deleted lecture
    custom_canvas = vault / "Custom.canvas"
    custom_canvas.write_text(
        json.dumps({"nodes": [{"id": "n1", "type": "file", "file": l2["vault_relative_path"]}], "edges": []}),
        encoding="utf-8",
    )

    before_canvas = canvas_file.read_bytes()
    before_notes = user_doc.read_bytes()
    with db.connection() as conn:
        before_fts = conn.execute("SELECT lecture_id, title FROM lectures_index ORDER BY lecture_id").fetchall()

    # Default dry_run=True performs zero disk/DB changes
    preview = server.delete_lectures("net", ["lec-dup"], redirect_to={"lec-dup": "lec-01"})
    assert preview["dry_run"] is True
    assert preview["blocked_user_notes"] == []
    assert preview["dangling_backlinks"] == []
    assert old_file.is_file()
    assert not (vault / ".trash").exists()
    assert canvas_file.read_bytes() == before_canvas
    assert user_doc.read_bytes() == before_notes
    with db.connection() as conn:
        after_fts = conn.execute("SELECT lecture_id, title FROM lectures_index ORDER BY lecture_id").fetchall()
    assert after_fts == before_fts
    deleted_item, = preview["deleted"]
    assert deleted_item["lecture_id"] == "lec-dup"
    assert deleted_item["trash_path"] == f".trash/{old_file.name}"
    assert deleted_item["redirect_to"] == "lec-01"
    assert deleted_item["demos_count"] == 1

    # Apply deletion (dry_run=False)
    applied = server.delete_lectures("net", ["lec-dup"], redirect_to={"lec-dup": "lec-01"}, dry_run=False)
    assert applied["dry_run"] is False
    assert not old_file.exists()
    trashed = vault / applied["deleted"][0]["trash_path"]
    assert trashed.is_file()
    assert "ZZZZZ_DELETE_ME" in trashed.read_text(encoding="utf-8")
    # Physical 06_附件 demo preserved
    assert demo_file.is_file()

    # Wikilinks rewritten safely outside code/immutable dirs
    target_rel_no_ext = l1["vault_relative_path"][:-3]
    rewritten_doc = user_doc.read_text(encoding="utf-8")
    assert f"[[{target_rel_no_ext}|旧讲义别名]]" in rewritten_doc
    assert f"[[{target_file.stem}]]" in rewritten_doc
    assert f"[[{target_rel_no_ext}\\|表格别名]]" in rewritten_doc
    assert f"`[[{old_rel_no_ext}]]`" in rewritten_doc
    assert f"<code>[[{old_stem}]]</code>" in rewritten_doc
    assert f"```markdown\n[[{old_rel_no_ext}]]\n```" in rewritten_doc
    assert f"[[{old_rel_no_ext}]]" in immutable_doc.read_text(encoding="utf-8")

    # Peer lecture related_lecture_ids remapped to lec-01
    peer_view = server.get_lecture_note("net", "lec-03")
    assert peer_view["declared_related_lecture_ids"] == ["lec-01"]
    assert f"|01 传输层与 TCP]]" in peer_file.read_text(encoding="utf-8")

    # Concept card refreshed (no stale link to deleted lecture)
    tls_card = (project / "03_概念卡" / "TLS 握手.md").read_text(encoding="utf-8")
    assert old_stem not in tls_card

    # Primary canvas removed lc:lecture:lec-dup and its edges; custom canvas redirected
    primary_board = json.loads(canvas_file.read_text(encoding="utf-8"))
    assert all(node.get("id") != "lc:lecture:lec-dup" for node in primary_board["nodes"])
    assert all(
        edge.get("fromNode") != "lc:lecture:lec-dup" and edge.get("toNode") != "lc:lecture:lec-dup"
        for edge in primary_board["edges"]
    )
    custom_board = json.loads(custom_canvas.read_text(encoding="utf-8"))
    assert custom_board["nodes"][0]["file"] == l1["vault_relative_path"]

    # FTS5 index immediately drops deleted lecture content
    hits = server.search_knowledge("ZZZZZ_DELETE_ME")
    assert hits["results"] == []


def test_delete_lectures_blocks_user_notes_until_confirmed(vault):
    with db.connection(write=True) as conn:
        _seed(conn)
        l1, l2, _ = _make_lectures(conn)

    old_file = vault / l2["vault_relative_path"]
    old_file.write_text(
        old_file.read_text(encoding="utf-8") + "\n\n个人手写总结：这里有个特别容易考的坑。\n",
        encoding="utf-8",
    )

    preview = server.delete_lectures("net", ["lec-dup"], dry_run=True)
    assert len(preview["blocked_user_notes"]) == 1
    assert "个人手写总结" in preview["blocked_user_notes"][0]["user_notes"]
    assert preview["blocked_user_notes"][0]["truncated"] is False

    # Hard block when allow_user_notes=False
    with pytest.raises(ValueError, match="user_notes"):
        server.delete_lectures("net", ["lec-dup"], dry_run=False)
    assert old_file.is_file()

    # Proceeds when explicitly allowed
    applied = server.delete_lectures("net", ["lec-dup"], dry_run=False, allow_user_notes=True)
    assert not old_file.exists()
    assert (vault / applied["deleted"][0]["trash_path"]).is_file()


def test_delete_lectures_trash_collision_and_dangling_backlinks(vault):
    with db.connection(write=True) as conn:
        _seed(conn)
        _, l2, _ = _make_lectures(conn)

    old_file = vault / l2["vault_relative_path"]
    trash_dir = vault / ".trash"
    trash_dir.mkdir(parents=True)
    existing_trash = trash_dir / old_file.name
    existing_trash.write_text("older trashed copy", encoding="utf-8")

    # Unredirected dangling links in a standalone note, immutable 01_资料索引, and a custom canvas
    stray = vault / "Stray.md"
    stray.write_text(f"还引用着 [[{old_file.stem}]]\n", encoding="utf-8")
    resource_doc = vault / "Projects" / "计算机网络" / "01_资料索引" / "00_路线与必读清单.md"
    resource_doc.parent.mkdir(parents=True, exist_ok=True)
    resource_doc.write_text(f"路线参考 [[{old_file.stem}]]\n", encoding="utf-8")
    extra_canvas = vault / "Extra.canvas"
    extra_canvas.write_text(
        json.dumps({"nodes": [{"id": "c1", "type": "file", "file": l2["vault_relative_path"]}], "edges": []}),
        encoding="utf-8",
    )

    result = server.delete_lectures("net", ["lec-dup"], dry_run=False)
    trash_rel = result["deleted"][0]["trash_path"]
    assert trash_rel != f".trash/{old_file.name}"
    assert trash_rel.startswith(f".trash/{old_file.stem}_")
    assert existing_trash.read_text(encoding="utf-8") == "older trashed copy"
    assert (vault / trash_rel).is_file()
    # Immutable 01_资料索引 untouched on disk, but reported in dangling_backlinks along with Stray.md and Extra.canvas
    assert f"[[{old_file.stem}]]" in resource_doc.read_text(encoding="utf-8")
    reported_paths = {item["path"] for item in result["dangling_backlinks"]}
    assert reported_paths == {
        "Stray.md",
        "Projects/计算机网络/01_资料索引/00_路线与必读清单.md",
        "Extra.canvas",
    }


def test_delete_lectures_rolls_back_on_mid_write_failure(vault, monkeypatch):
    with db.connection(write=True) as conn:
        _seed(conn)
        _, l2, l3 = _make_lectures(conn)

    old_file = vault / l2["vault_relative_path"]
    peer_file = vault / l3["vault_relative_path"]
    original_old = old_file.read_bytes()
    original_peer = peer_file.read_bytes()

    real_atomic_write = lectures._atomic_write

    def boom(path, content, original, **kwargs):
        if path == peer_file:
            raise OSError("Simulated disk failure mid-delete")
        return real_atomic_write(path, content, original, **kwargs)

    monkeypatch.setattr(lectures, "_atomic_write", boom)
    with pytest.raises(OSError, match="Simulated disk failure"):
        server.delete_lectures("net", ["lec-dup"], redirect_to={"lec-dup": "lec-01"}, dry_run=False)

    # Trashed file rolled back to original path, peer note untouched, FTS still indexes lec-dup
    assert old_file.read_bytes() == original_old
    assert peer_file.read_bytes() == original_peer
    assert not any((vault / ".trash").glob("*")) if (vault / ".trash").exists() else True
    assert server.search_knowledge("ZZZZZ_DELETE_ME")["results"]


def test_delete_lectures_validation_and_read_only(vault, monkeypatch):
    with db.connection(write=True) as conn:
        _seed(conn)
        _make_lectures(conn)

    with pytest.raises(ValueError, match="at least one"):
        server.delete_lectures("net", [])
    with pytest.raises(ValueError, match="Duplicate"):
        server.delete_lectures("net", ["lec-dup", "lec-dup"])
    with pytest.raises(ValueError, match="Unknown lecture_id"):
        server.delete_lectures("net", ["missing"])
    with pytest.raises(ValueError, match="must be included"):
        server.delete_lectures("net", ["lec-dup"], redirect_to={"lec-01": "lec-03"})
    with pytest.raises(ValueError, match="cannot also be deleted"):
        server.delete_lectures("net", ["lec-dup", "lec-03"], redirect_to={"lec-dup": "lec-03"})
    with pytest.raises(ValueError, match="Unknown redirect_to target"):
        server.delete_lectures("net", ["lec-dup"], redirect_to={"lec-dup": "ghost"})

    monkeypatch.setenv("LEARNING_READ_ONLY", "1")
    preview = server.delete_lectures("net", ["lec-dup"], dry_run=True)
    assert preview["dry_run"] is True
    with pytest.raises(ValueError, match="read-only mode"):
        server.delete_lectures("net", ["lec-dup"], dry_run=False)


def test_studio_state_includes_roadmaps_and_source_url(vault):
    with db.connection(write=True) as conn:
        _seed(conn)
        dag.upsert_curriculum_dag(
            conn,
            {"subject_id": "py", "title": "Python 入门", "goal": "掌握 Python"},
            [{"concept_id": "py_vars", "title": "变量", "difficulty_tier": 1}],
            [],
            now=NOW,
        )
        obsidian_sync.sync_obsidian_vault(conn, now=NOW)
        sources.save_source_material(
            conn, "py", "CS50P Notes 0", filename="notes0.md",
            content_text="# Notes 0\n\nVariables and functions.",
            source_url="https://cs50.harvard.edu/python/2022/notes/0/",
            now=NOW,
        )

    py_roadmap = vault / "Projects" / "Python 入门" / "01_资料索引" / "00_路线与必读清单.md"
    py_roadmap.parent.mkdir(parents=True, exist_ok=True)
    py_roadmap.write_text(
        "# Python 速成路线\n\n- [CS50P 官网](https://cs50.harvard.edu/python/2022/)\n",
        encoding="utf-8",
    )

    net_roadmap = vault / "Projects" / "计算机网络" / "01_资料索引" / "00_路线与必读清单.md"
    net_roadmap.parent.mkdir(parents=True, exist_ok=True)
    net_roadmap.write_text(
        "---\ntitle: ignored\n---\n```bash\n# not-a-heading\n```\n# 计网大纲\n\n" + ("中" * (24 * 1024)),
        encoding="utf-8",
    )

    with db.connection() as conn:
        all_state = studio.get_studio_state(conn, subject_id=None, view="lectures", now=NOW)
        py_state = studio.get_studio_state(conn, subject_id="py", view="lectures", now=NOW)

    assert [item["subject_id"] for item in all_state["roadmaps"]] == ["net", "py"]
    by_sub = {item["subject_id"]: item for item in all_state["roadmaps"]}
    assert by_sub["py"]["title"] == "Python 速成路线"
    assert "cs50.harvard.edu" in by_sub["py"]["content"]
    assert by_sub["py"]["truncated"] is False
    assert by_sub["py"]["file_uri"].startswith("file:")
    assert by_sub["net"]["title"] == "计网大纲"
    assert by_sub["net"]["truncated"] is True
    assert "\ufffd" not in by_sub["net"]["content"]
    assert len(py_state["roadmaps"]) == 1 and py_state["roadmaps"][0]["subject_id"] == "py"
    assert py_state["sources"][0]["source_url"] == "https://cs50.harvard.edu/python/2022/notes/0/"
