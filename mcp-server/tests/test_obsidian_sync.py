import hashlib
import json
import os
from pathlib import Path

import pytest
import yaml

from learning_core import db, server
from learning_core.obsidian_sync import END, READER_SNIPPET_NAME, START, safe_filename


@pytest.fixture(autouse=True)
def isolated_paths(monkeypatch, tmp_path):
    monkeypatch.setenv("LEARNING_DB_PATH", str(tmp_path / "data" / "test.db"))
    monkeypatch.setenv("LEARNING_VAULT_PATH", str(tmp_path / "vault"))


def seed():
    server.upsert_curriculum_dag(
        {"subject_id": "ds", "title": "Data", "folder_name": "数据结构"},
        [{"concept_id": "stack", "title": "栈", "summary": "Last in, first out"},
         {"concept_id": "queue", "title": '队列 "FIFO" [示例]\\路径', "summary": "First in, first out"}],
        [{"from_concept_id": "stack", "to_concept_id": "queue"}],
    )
    return Path(os.environ["LEARNING_VAULT_PATH"])


def concept_note(root):
    return root / "Projects" / "数据结构" / "03_概念卡" / "栈.md"


def test_sync_generates_queue_map_cards_and_real_mistake_ledger():
    root = seed()
    server.upsert_cards([{"card_id": "q", "concept_id": "queue", "card_type": "flashcard",
                          "prompt": "Which item comes out first?", "answer": "The first item", "rubric": "FIFO",
                          "qa_passed": True}])
    args = {"concept_id": "queue", "session_id": "test", "mode": "drill", "score": 0, "card_id": "q",
            "error_type": "misconception", "misconception_id": "fifo-lifo"}
    server.record_attempt(**args, user_answer_excerpt="The last | item", jol_confidence=4)
    server.record_attempt(**args, user_answer_excerpt="SIMULATED ONLY", is_simulated=True)
    server.record_attempt(**{**args, "score": 3, "error_type": "none"}, hint_tier_used=2,
                          jol_confidence=2, user_answer_excerpt="Guided answer")
    result = server.sync_obsidian_vault()
    assert len(result["written"]) == 7
    assert result["warnings"] == []
    dashboard = (root / "00_Dashboard.md").read_text(encoding="utf-8")
    assert "今日穿插队列" in dashboard and "薄弱先修" in dashboard and "JOL" in dashboard
    ledger = (root / "01_Misconceptions.md").read_text(encoding="utf-8")
    assert "The last \\| item" in ledger and "The first item" in ledger
    project = root / "Projects" / "数据结构"
    chart = (project / "00_知识地图 - Data.md").read_text(encoding="utf-8")
    assert "[概念卡](03_概念卡/)" not in chart
    assert 'stack["栈"]' in chart and 'queue["队列 #quot;FIFO#quot; [示例]\\\\路径"]' in chart
    assert chart.index("| 概念 | 考试权重 | 掌握状态 |") < chart.index("flowchart TD")
    assert "flowchart TD" in chart and "stack --> queue" in chart
    mistake = next((project / "04_错题本").glob("队列*")).read_text(encoding="utf-8")
    assert "| 错误作答 | 正确解法 |" in mistake
    assert "The last \\| item #error/misconception · JOL 4 · L0 | The first item" in mistake
    assert "Guided answer #error/none · JOL 2 · L2 | The first item" in mistake
    assert r"The first item <br> [[Projects/数据结构/03_概念卡/栈\|栈]]" in mistake
    assert "SIMULATED ONLY" not in mistake
    again = server.sync_obsidian_vault()
    assert len(again["unchanged"]) == 7
    assert again["written"] == []
    with db.connection() as conn:
        assert conn.execute("SELECT count(*) FROM sync_state").fetchone()[0] == 7


def test_reader_snippet_is_created_enabled_and_preserves_user_settings():
    root = seed()
    config = root / ".obsidian"
    config.mkdir(parents=True)
    appearance = config / "appearance.json"
    appearance.write_text('{"cssTheme": "User theme", "enabledCssSnippets": ["my-snippet"]}', encoding="utf-8")
    app = config / "app.json"
    original_app = b'{"propertiesInDocument":"visible"}\r\n'
    app.write_bytes(original_app)

    assert not server.sync_obsidian_vault()["warnings"]
    snippet = config / "snippets" / f"{READER_SNIPPET_NAME}.css"
    css = snippet.read_text(encoding="utf-8")
    assert "--file-line-width: 920px;" in css and "word-break: keep-all;" in css
    assert ".inline-title" not in css and ".metadata-container" in css
    assert json.loads(appearance.read_bytes()) == {
        "cssTheme": "User theme", "enabledCssSnippets": ["my-snippet", READER_SNIPPET_NAME],
    }
    assert json.loads(app.read_bytes()) == {
        "propertiesInDocument": "visible", "showInlineTitle": False,
    }

    custom_css = b"/* Customized by the reader */\r\n"
    snippet.write_bytes(custom_css)
    custom_app = b'{"propertiesInDocument":"visible","showInlineTitle":true}\r\n'
    app.write_bytes(custom_app)
    appearance.write_bytes(b'{"cssTheme":"User theme","enabledCssSnippets":["my-snippet"]}\r\n')
    previous = appearance.read_bytes(), appearance.stat().st_mtime_ns
    assert not server.sync_obsidian_vault()["warnings"]
    assert snippet.read_bytes() == custom_css and app.read_bytes() == custom_app
    assert (appearance.read_bytes(), appearance.stat().st_mtime_ns) == previous


@pytest.mark.parametrize("original", [b"{broken", b"[]", b'{"enabledCssSnippets":"custom"}'])
def test_reader_snippet_keeps_unsupported_appearance_file(original):
    root = seed()
    config = root / ".obsidian"
    config.mkdir(parents=True)
    appearance = config / "appearance.json"
    appearance.write_bytes(original)

    assert not server.sync_obsidian_vault()["warnings"]
    assert (config / "snippets" / f"{READER_SNIPPET_NAME}.css").is_file()
    assert appearance.read_bytes() == original
    assert json.loads((config / "app.json").read_bytes()) == {"showInlineTitle": False}


def test_reader_snippet_enables_with_malformed_app_settings():
    root = seed()
    config = root / ".obsidian"
    config.mkdir(parents=True)
    app = config / "app.json"
    app.write_bytes(b"{broken")

    assert not server.sync_obsidian_vault()["warnings"]
    assert app.read_bytes() == b"{broken"
    assert json.loads((config / "appearance.json").read_bytes()) == {"enabledCssSnippets": [READER_SNIPPET_NAME]}


def test_existing_empty_mistake_note_is_synced_without_creating_others():
    root = seed()
    note = root / "Projects" / "数据结构" / "04_错题本" / "栈_错题本.md"
    note.parent.mkdir(parents=True)
    note.write_bytes(b"Personal notes")
    server.sync_obsidian_vault()
    assert list(note.parent.glob("*.md")) == [note]
    assert note.read_bytes().endswith(b"Personal notes")


@pytest.mark.parametrize("fence", [chr(96) * 3, "~~~~"])
def test_fenced_markers_and_mixed_body_eol_are_preserved(fence):
    root = seed()
    note = concept_note(root)
    note.parent.mkdir(parents=True)
    header = b"---\ntags: [kept]\n---\n"
    authored = f"{fence}md\r\n{START}\r\nExample\r\n{END}\r\n{fence}\r\nHandwritten tail".encode()
    note.write_bytes(header + authored)
    result = server.sync_obsidian_vault()
    assert any("no paired markers" in warning["message"] for warning in result["warnings"])
    updated = note.read_bytes()
    assert updated.endswith(authored)
    assert (START + "\r\n# 栈\r\n").encode() in updated
    assert b"tags: [kept]\n---\n" + START.encode() in updated
    assert server.sync_obsidian_vault()["warnings"] == []
    assert note.read_bytes() == updated


def test_sync_preserves_bytes_outside_markers_and_merges_user_yaml():
    root = seed()
    server.sync_obsidian_vault()
    note = concept_note(root)
    original = note.read_bytes().replace(b"\n", b"\r\n")
    custom_yaml = b"tags: ['my-tag', custom] # keep this style\r\ncustom:\r\n  note: 'text'\r\n"
    prefix = "\r\n<!-- handwritten before -->\r\n前缀  \r\n".encode()
    suffix = "\r\n\r\n手写内容  \r\n\r\nno final newline".encode()
    original = original.replace(b"---\r\n", b"---\r\n" + custom_yaml, 1)
    original = original.replace(START.encode(), prefix + START.encode(), 1)
    original = original[:original.index(END.encode()) + len(END)] + suffix
    note.write_bytes(b"\xef\xbb\xbf" + original)
    server.record_attempt("stack", "test", "drill", 2)
    assert server.sync_obsidian_vault()["warnings"] == []
    updated = note.read_bytes()
    assert updated.startswith(b"\xef\xbb\xbf---\r\n" + custom_yaml)
    assert prefix + START.encode() in updated
    assert updated.endswith(END.encode() + suffix)
    metadata = yaml.safe_load(updated.decode("utf-8-sig").split("---", 2)[1])
    assert metadata["mastery_state"] == "learning"
    assert metadata["tags"] == ["my-tag", "custom"]
    assert metadata["custom"] == {"note": "text"}


@pytest.mark.parametrize("header", [b"", b"---\r\ntags: [handwritten]\r\n---\r\n", b"---\r\n# keep me\r\n---\r\n"])
def test_existing_unmarked_file_preserves_original_body_and_warns(header):
    root = seed()
    note = concept_note(root)
    note.parent.mkdir(parents=True)
    original_body = "\r\n原有内容\t \r\n\r\n> quotation\nlast line".encode()
    note.write_bytes(header + original_body)
    result = server.sync_obsidian_vault()
    assert result["warnings"][0]["path"].endswith("/栈.md")
    assert "no paired markers" in result["warnings"][0]["message"]
    updated = note.read_bytes()
    assert updated.endswith(original_body)
    assert END.encode() in updated
    assert server.sync_obsidian_vault()["warnings"] == []
    assert note.read_bytes() == updated


def test_existing_block_prerequisites_yaml_is_updated_with_comments_preserved():
    root = seed()
    note = concept_note(root)
    note.parent.mkdir(parents=True)
    note.write_bytes(b"---\nprerequisites:\n  - obsolete\n# user comment\ntags: [kept]\n---\nUser")
    result = server.sync_obsidian_vault()
    assert not any("skipped" in warning["message"] for warning in result["warnings"])
    updated = note.read_bytes()
    assert b"# user comment\ntags: [kept]" in updated
    assert yaml.safe_load(updated.decode().split("---", 2)[1])["prerequisites"] == []


def test_windows_names_and_collisions_are_safe_and_stable():
    root = Path(os.environ["LEARNING_VAULT_PATH"])
    for subject_id, folder in [("one", "CON"), ("two", "con")]:
        server.upsert_curriculum_dag(
            {"subject_id": subject_id, "title": subject_id, "folder_name": folder},
            [{"concept_id": subject_id + "-1", "title": "A:/B"},
             {"concept_id": subject_id + "-2", "title": "ab"}],
        )
    result = server.sync_obsidian_vault()
    assert result["warnings"] == []
    projects = list((root / "Projects").iterdir())
    assert len(projects) == 2
    assert all(folder.name.casefold().startswith("_con") for folder in projects)
    assert all(len(list((folder / "03_概念卡").glob("*.md"))) == 2 for folder in projects)
    assert safe_filename("A<>:\"/\\|?*\x00B.") == "AB"
    assert len(safe_filename("长" * 400)) == 80
    assert len(safe_filename("🚀" * 400)) == 40
    assert not list(root.rglob("*.tmp"))
    server.upsert_curriculum_dag({"subject_id": "one", "title": "one"},
                                 [{"concept_id": "one-1", "title": "renamed"}])
    server.sync_obsidian_vault()
    assert len(list((root / "Projects").glob("*/03_概念卡/*.md"))) == 4



def test_canvas_layout_colors_edges_and_sync_state():
    root = seed()
    server.upsert_curriculum_dag(
        {"subject_id": "math", "title": "Math"},
        [{"concept_id": "foundation", "title": "Foundations"}],
        [{"from_concept_id": "foundation", "to_concept_id": "stack"}],
    )
    server.upsert_curriculum_dag(
        {"subject_id": "ds", "title": "Data"},
        [{"concept_id": "spare", "title": "Spare"}],
        [{"from_concept_id": "stack", "to_concept_id": "queue", "relation_type": "confusable"},
         {"from_concept_id": "queue", "to_concept_id": "stack", "relation_type": "confusable"}],
    )
    with db.connection(write=True) as conn:
        conn.executemany("UPDATE concepts SET mastery_state = ? WHERE concept_id = ?", [
            ("learning", "stack"), ("mastered", "queue"), ("fragile", "foundation"),
        ])
    result = server.sync_obsidian_vault("ds")
    relative = "Projects/数据结构/00_知识地图.canvas"
    assert relative in result["written"] and result["warnings"] == []
    raw = (root / relative).read_bytes()
    board = json.loads(raw)
    assert raw == (json.dumps(board, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    nodes = {node["id"]: node for node in board["nodes"]}
    assert nodes["lc:concept:stack"] == {
        "id": "lc:concept:stack", "type": "file", "file": "Projects/数据结构/03_概念卡/栈.md",
        "x": 440, "y": 0, "width": 300, "height": 176, "color": "5",
    }
    assert nodes["lc:concept:queue"]["x"] == 880 and nodes["lc:concept:queue"]["color"] == "4"
    assert nodes["lc:concept:foundation"]["x"] == 0 and nodes["lc:concept:foundation"]["color"] == "1"
    for node in board["nodes"]:
        if node.get("type") == "file":
            assert (root / node["file"]).is_file(), f"Broken canvas file reference: {node['file']}"
    assert nodes["lc:concept:spare"]["y"] == 240 and "color" not in nodes["lc:concept:spare"]
    edges = {edge["id"]: edge for edge in board["edges"]}
    assert edges["lc:edge:foundation:stack:prerequisite"] == {
        "id": "lc:edge:foundation:stack:prerequisite", "fromNode": "lc:concept:foundation",
        "toNode": "lc:concept:stack", "fromSide": "right", "toSide": "left", "toEnd": "arrow",
    }
    assert set(edges) == {"lc:edge:foundation:stack:prerequisite", "lc:edge:stack:queue:prerequisite"}
    with db.connection() as conn:
        assert tuple(conn.execute(
            "SELECT file_path, last_synced_hash FROM sync_state WHERE entity_key = 'canvas:ds'"
        ).fetchone()) == (relative, hashlib.sha256(raw).hexdigest())


def test_canvas_resync_preserves_manual_layout_and_custom_entries():
    root = seed()
    server.record_attempt("stack", "test", "drill", 2)
    server.sync_obsidian_vault()
    relative = "Projects/数据结构/00_知识地图.canvas"
    canvas = root / relative
    board = json.loads(canvas.read_bytes())
    stack = next(node for node in board["nodes"] if node["id"] == "lc:concept:stack")
    layout = {"x": 27, "y": -321, "width": 477, "height": 262, "pluginData": {"keep": True}}
    stack.update(layout, type="text", file="obsolete.md")
    custom_node = {"id": "my-note", "type": "text", "text": "手写", "x": 42, "y": 73, "width": 65, "height": 72}
    custom_edge = {"id": "my-link", "fromNode": "my-note", "toNode": "lc:concept:stack", "label": "手写连线"}
    board["nodes"].append(custom_node)
    board["edges"].append(custom_edge)
    board["metadata"] = {"plugin": ["keep"]}
    canvas.write_text(json.dumps(board, ensure_ascii=False), encoding="utf-8")

    with db.connection(write=True) as conn:
        conn.execute("UPDATE concepts SET mastery_state = 'mastered' WHERE concept_id = 'stack'")
        conn.execute("DELETE FROM concepts WHERE concept_id = 'queue'")
    result = server.sync_obsidian_vault()
    assert relative in result["written"] and result["warnings"] == []
    merged = json.loads(canvas.read_bytes())
    stack, user = merged["nodes"]
    assert stack == {
        "id": "lc:concept:stack", "type": "file", "file": "Projects/数据结构/03_概念卡/栈.md",
        "color": "4", **layout,
    }
    assert user == custom_node and merged["edges"] == [custom_edge]
    assert merged["metadata"] == board["metadata"]
    with db.connection(write=True) as conn:
        conn.execute("UPDATE concepts SET mastery_state = 'new' WHERE concept_id = 'stack'")
    server.sync_obsidian_vault()
    assert "color" not in json.loads(canvas.read_bytes())["nodes"][0]
    assert relative in server.sync_obsidian_vault()["unchanged"]


@pytest.mark.parametrize("malformed", [
    b"{broken", b"[]", b'{"nodes":{}}', b'{"edges":[1]}', b'{"nodes":[],"extra":NaN}',
])
def test_canvas_invalid_file_is_left_untouched(malformed):
    root = seed()
    server.sync_obsidian_vault()
    relative = "Projects/数据结构/00_知识地图.canvas"
    canvas = root / relative
    original_hash = hashlib.sha256(canvas.read_bytes()).hexdigest()
    canvas.write_bytes(malformed)
    result = server.sync_obsidian_vault()
    assert canvas.read_bytes() == malformed
    assert relative not in result["written"] + result["unchanged"]
    warning, = result["warnings"]
    assert warning["path"] == relative and "Canvas skipped" in warning["message"]
    with db.connection() as conn:
        assert conn.execute("SELECT last_synced_hash FROM sync_state WHERE entity_key = 'canvas:ds'").fetchone()[0] == original_hash


def test_canvas_cleans_dangling_custom_edges_and_avoids_colon_edge_collisions():
    root = seed()
    server.upsert_curriculum_dag(
        {"subject_id": "ds", "title": "Data"},
        [{"concept_id": "a:b", "title": "AB"}, {"concept_id": "c", "title": "C"},
         {"concept_id": "a", "title": "A"}, {"concept_id": "b:c", "title": "BC"}],
        [{"from_concept_id": "a:b", "to_concept_id": "c"}, {"from_concept_id": "a", "to_concept_id": "b:c"}],
    )
    server.sync_obsidian_vault("ds")
    canvas = root / "Projects/数据结构/00_知识地图.canvas"
    board = json.loads(canvas.read_bytes())
    colon_edges = [edge for edge in board["edges"] if edge["fromNode"] in ("lc:concept:a:b", "lc:concept:a")]
    assert len(colon_edges) == 2 and len({edge["id"] for edge in colon_edges}) == 2

    board["nodes"].append({"id": "user-note", "type": "text", "text": "note", "x": 10, "y": 10, "width": 100, "height": 80})
    board["edges"].append({"id": "dangling-link", "fromNode": "user-note", "toNode": "lc:concept:queue"})
    board["edges"].append({"id": "valid-link", "fromNode": "user-note", "toNode": "lc:concept:stack"})
    canvas.write_text(json.dumps(board, ensure_ascii=False), encoding="utf-8")

    with db.connection(write=True) as conn:
        conn.execute("DELETE FROM concepts WHERE concept_id = 'queue'")
    result = server.sync_obsidian_vault("ds")
    merged = json.loads(canvas.read_bytes())
    edge_ids = {edge["id"] for edge in merged["edges"]}
    assert "valid-link" in edge_ids and "dangling-link" not in edge_ids
    assert any("Removed 1 custom edge" in w["message"] for w in result["warnings"])


def test_migration_moves_tracked_files_and_remaps_canvas_without_replacing_conflicts():
    root = seed()
    project = root / "Projects" / "数据结构"
    original = b"Handwritten legacy notes\r\n"
    project.mkdir(parents=True)
    for directory, name in [("10_资料索引", "reference.md"), ("20_概念卡", "栈.md"),
                            ("30_错题本", "old.md"), ("40_训练日志", "session.md")]:
        (project / directory).mkdir()
        (project / directory / name).write_bytes(original)
    (project / "05_训练日志").mkdir()
    (project / "05_训练日志" / "session.md").write_bytes(b"Existing destination")
    with db.connection(write=True) as conn:
        conn.execute("INSERT INTO sync_state VALUES (?, ?, ?, ?)",
                     ("concept:stack", "Projects/数据结构/20_概念卡/栈.md", "", ""))
        conn.execute("INSERT INTO sync_state VALUES (?, ?, ?, ?)",
                     ("resource:a", "Projects/数据结构/10_资料索引/reference.md", "hash", "date"))
    board = {"nodes": [{"id": "user", "type": "file", "file": "Projects/数据结构/10_资料索引/reference.md",
                       "x": 12, "y": 34}], "edges": [], "custom": True}
    canvas = project / "Board.canvas"
    canvas.write_text(json.dumps(board), encoding="utf-8")
    result = server.sync_obsidian_vault("ds")
    assert any("session.md" in warning["message"] and "migration skipped" in warning["message"] for warning in result["warnings"])
    assert [(project / name).exists() for name in ("10_资料索引", "20_概念卡", "30_错题本")] == [False] * 3
    assert (project / "04_错题本/old.md").read_bytes() == original
    assert (project / "03_概念卡/栈.md").read_bytes().endswith(original)
    assert (project / "40_训练日志/session.md").read_bytes() == original
    assert (project / "05_训练日志/session.md").read_bytes() == b"Existing destination"
    board["nodes"][0]["file"] = "Projects/数据结构/01_资料索引/reference.md"
    assert json.loads(canvas.read_bytes()) == board
    with db.connection() as conn:
        assert tuple(conn.execute(
            "SELECT file_path, last_synced_hash, last_synced_at FROM sync_state WHERE entity_key = 'resource:a'"
        ).fetchone()) == ("Projects/数据结构/01_资料索引/reference.md", "hash", "date")
        assert conn.execute("SELECT file_path FROM sync_state WHERE entity_key = 'concept:stack'").fetchone()[0].endswith(
            "03_概念卡/栈.md"
        )
    assert not server.sync_obsidian_vault("ds")["written"]


def test_full_sync_remaps_canvas_nodes_linked_to_other_migrated_projects():
    root = seed()
    server.upsert_curriculum_dag({"subject_id": "web", "title": "Web"}, [])
    canvas = root / "Projects/数据结构/Cross-subject.canvas"
    canvas.parent.mkdir(parents=True)
    old = "Projects/Web/10_资料索引/notes.md"
    (root / old).parent.mkdir(parents=True)
    (root / old).write_bytes(b"Reference")
    canvas.write_text(json.dumps({"nodes": [{"id": "reference", "type": "file", "file": old}], "edges": []}), encoding="utf-8")
    assert not server.sync_obsidian_vault()["warnings"]
    assert json.loads(canvas.read_bytes())["nodes"][0]["file"] == "Projects/Web/01_资料索引/notes.md"


def test_canvas_lecture_group_reduction_and_reset_preserve_user_entries():
    root = seed()
    server.upsert_curriculum_dag(
        {"subject_id": "ds", "title": "Data"}, [{"concept_id": "leaf", "title": "Leaf"}],
        [{"from_concept_id": "queue", "to_concept_id": "leaf"}, {"from_concept_id": "stack", "to_concept_id": "leaf"}],
    )
    first = server.save_lecture_note("ds", "L1", "First", ["stack"])
    second = server.save_lecture_note("ds", "L2", "Second", ["leaf"])
    server.sync_obsidian_vault("ds")
    project = root / "Projects" / "数据结构"
    canvas = project / "00_知识地图.canvas"
    chart = (project / "00_知识地图 - Data.md").read_text(encoding="utf-8")
    assert "[概念卡](03_概念卡/)" not in chart and "03_概念卡/" in chart and "stack --> leaf" not in chart and "queue --> leaf" in chart
    with db.connection() as conn:
        assert conn.execute("SELECT count(*) FROM concept_edges").fetchone()[0] == 3
    board = json.loads(canvas.read_bytes())
    managed = {node["id"]: node.copy() for node in board["nodes"]}
    group = managed["lc:group:lectures"]
    assert group["type"] == "group" and group["label"] == "课程讲义" and group["y"] == -260
    a, b = managed["lc:lecture:L1"], managed["lc:lecture:L2"]
    assert a["file"] == first["vault_relative_path"] and b["file"] == second["vault_relative_path"]
    assert a["x"] + a["width"] < b["x"] and a["y"] == b["y"]
    assert "lc:edge:stack:leaf:prerequisite" not in {edge["id"] for edge in board["edges"]}
    assert not any("lc:lecture:" in edge["fromNode"] + edge["toNode"] for edge in board["edges"])
    for node in board["nodes"]:
        node.update(x=999, y=123, width=115, height=116, pluginData=True)
    custom = {"id": "note", "type": "text", "x": 19, "y": 24, "text": "handwritten", "pluginData": {"keep": []}}
    edge = {"id": "line", "fromNode": "note", "toNode": "lc:lecture:L1", "label": "personal"}
    board["nodes"].append(custom)
    board["edges"].append(edge)
    canvas.write_text(json.dumps(board), encoding="utf-8")
    server.sync_obsidian_vault("ds")
    merged = json.loads(canvas.read_bytes())
    assert all(node["x"] == 999 for node in merged["nodes"] if node["id"].startswith("lc:"))
    for lecture in (first, second):
        (root / lecture["vault_relative_path"]).unlink()
    server.studio_sync_vault("ds", reset_canvas_layout=True)
    merged = json.loads(canvas.read_bytes())
    assert merged["nodes"][-1] == custom and merged["edges"][-1] == edge
    for node in merged["nodes"][:-1]:
        assert node == {**managed[node["id"]], "pluginData": True}
        assert node["id"].startswith("lc:concept:")
    assert "## 关联讲义" not in (project / "03_概念卡/栈.md").read_text(encoding="utf-8")


def test_canvas_manages_same_subject_spinoff_edges_across_sync_and_reset():
    root = seed()
    server.upsert_curriculum_dag(
        {"subject_id": "other", "title": "Other"}, [{"concept_id": "remote", "title": "Remote"}],
    )
    server.save_lecture_note("other", "outside", "01 Other", ["remote"])
    server.save_lecture_note("ds", "main", "01 Stack", ["stack"])
    server.save_lecture_note("ds", "second", "02 Queue", ["queue"])
    server.save_lecture_note("ds", "child", "01A Stack Extension", ["stack"],
                             related_lecture_ids=["main", "outside", "unavailable"])
    server.save_lecture_note("ds", "topic", "专题 01", ["stack", "queue"], related_lecture_ids=["main", "second"])
    server.sync_obsidian_vault()
    canvas = root / "Projects" / "数据结构" / "00_知识地图.canvas"
    original = json.loads(canvas.read_bytes())
    lecture_edges = [edge for edge in original["edges"] if edge["id"].startswith("lc:edge:lecture:")]
    assert {(edge["id"], edge["fromNode"], edge["toNode"], edge["toEnd"]) for edge in lecture_edges} == {
        (f"lc:edge:lecture:{parent}->{child}", f"lc:lecture:{parent}", f"lc:lecture:{child}", "arrow")
        for parent, child in [("main", "child"), ("main", "topic"), ("second", "topic")]
    }
    assert all(edge["fromNode"].split(":")[1] == edge["toNode"].split(":")[1] for edge in original["edges"])
    parent = next(node for node in original["nodes"] if node["id"] == "lc:lecture:main")
    original_position = (parent["x"], parent["y"])
    parent.update(x=311, y=-170)
    handwritten = {"id": "sketch", "type": "text", "x": -100, "y": -300, "text": "Keep me"}
    custom = {"id": "custom-edge", "fromNode": "sketch", "toNode": "lc:lecture:child", "label": "My link"}
    original["nodes"].append(handwritten)
    original["edges"].append(custom)
    canvas.write_text(json.dumps(original), encoding="utf-8")
    server.save_lecture_note("ds", "child", "01A Stack Extension", ["stack"], related_lecture_ids=[])
    server.studio_sync_vault("ds")
    updated = json.loads(canvas.read_bytes())
    parent = next(node for node in updated["nodes"] if node["id"] == "lc:lecture:main")
    assert (parent["x"], parent["y"]) == (311, -170)
    assert "lc:edge:lecture:main->child" not in {edge["id"] for edge in updated["edges"]}
    assert custom in updated["edges"] and handwritten in updated["nodes"]
    server.studio_sync_vault("ds", reset_canvas_layout=True)
    reset = json.loads(canvas.read_bytes())
    parent = next(node for node in reset["nodes"] if node["id"] == "lc:lecture:main")
    assert (parent["x"], parent["y"]) == original_position
    assert custom in reset["edges"] and handwritten in reset["nodes"]
    assert {edge["id"] for edge in reset["edges"] if edge["id"].startswith("lc:edge:lecture:")} == {
        "lc:edge:lecture:main->topic", "lc:edge:lecture:second->topic",
    }


def test_canvas_orients_numbered_hierarchy_and_faces_dragged_lecture_nodes():
    root = seed()
    server.upsert_curriculum_dag(
        {"subject_id": "other", "title": "Foreign"}, [{"concept_id": "foreign", "title": "Foreign"}],
    )
    server.save_lecture_note("other", "foreign-only", "01AA Foreign", ["foreign"], related_lecture_ids=["base"])
    server.save_lecture_note("ds", "base", "01 Stack", ["stack"], related_lecture_ids=["a", "foreign-only"])
    server.save_lecture_note("ds", "a", "01A Example", ["stack"], related_lecture_ids=["b", "nested"])
    server.save_lecture_note("ds", "b", "01B Another Example", ["stack"], related_lecture_ids=["base", "a"])
    server.save_lecture_note("ds", "nested", "01A1 Detail", ["stack"])
    server.sync_obsidian_vault()
    canvas = root / "Projects" / "数据结构" / "00_知识地图.canvas"
    board = json.loads(canvas.read_bytes())

    def edges(document):
        return {edge["id"]: edge for edge in document["edges"] if edge["id"].startswith("lc:edge:lecture:")}

    expected = {"lc:edge:lecture:base->a", "lc:edge:lecture:base->b", "lc:edge:lecture:a->nested"}
    assert set(edges(board)) == expected
    assert {edge[endpoint] for edge in edges(board).values() for endpoint in ("fromNode", "toNode")} == {
        "lc:lecture:base", "lc:lecture:a", "lc:lecture:b", "lc:lecture:nested",
    }
    foreign = json.loads((root / "Projects" / "Foreign" / "00_知识地图.canvas").read_bytes())
    assert not edges(foreign)

    child = next(node for node in board["nodes"] if node["id"] == "lc:lecture:a")
    child["x"] = -950
    canvas.write_text(json.dumps(board), encoding="utf-8")
    server.sync_obsidian_vault("ds")
    updated = json.loads(canvas.read_bytes())
    assert set(edges(updated)) == expected
    edge = edges(updated)["lc:edge:lecture:base->a"]
    assert (edge["fromSide"], edge["toSide"]) == ("left", "right")
    assert next(node for node in updated["nodes"] if node["id"] == "lc:lecture:a")["x"] == -950


def test_canvas_uses_numbered_ids_when_titles_are_unnumbered():
    root = seed()
    server.save_lecture_note("ds", "03", "Network basics", ["stack"], related_lecture_ids=["03A"])
    server.save_lecture_note("ds", "03A", "Addressing", ["stack"], related_lecture_ids=["03B"])
    server.save_lecture_note("ds", "03B", "Forwarding", ["stack"], related_lecture_ids=["03A", "03"])
    server.sync_obsidian_vault("ds")
    board = json.loads((root / "Projects" / "数据结构" / "00_知识地图.canvas").read_bytes())
    assert {edge["id"] for edge in board["edges"] if edge["id"].startswith("lc:edge:lecture:")} == {
        "lc:edge:lecture:03->03A", "lc:edge:lecture:03->03B",
    }


def test_corrupt_lecture_preserves_canvas_node_and_incremental_lecture_expands_group():
    root = seed()
    project = root / "Projects" / "数据结构"
    # First sync with lecture B only
    lec_b = server.save_lecture_note("ds", "L_B", "Lecture B", ["stack"])
    server.sync_obsidian_vault("ds")
    canvas = project / "00_知识地图.canvas"
    board = json.loads(canvas.read_bytes())
    # User links a handwritten card to L_B
    board["nodes"].append({"id": "user-note", "type": "text", "x": 0, "y": -420, "width": 200, "height": 80, "text": "my note"})
    board["edges"].append({"id": "user-edge", "fromNode": "user-note", "toNode": "lc:lecture:L_B"})
    canvas.write_text(json.dumps(board), encoding="utf-8")

    # Add lecture A (sorts before L_B): must NOT overlap L_B and must widen lc:group:lectures
    server.save_lecture_note("ds", "L_A", "Lecture A", ["queue"])
    server.sync_obsidian_vault("ds")
    after_add = json.loads(canvas.read_bytes())
    nodes = {n["id"]: n for n in after_add["nodes"]}
    la, lb, grp = nodes["lc:lecture:L_A"], nodes["lc:lecture:L_B"], nodes["lc:group:lectures"]
    assert la["x"] >= lb["x"] + lb["width"]  # placed to the right without overlapping existing L_B
    assert grp["x"] + grp["width"] >= la["x"] + la["width"] + 20

    # Temporarily corrupt L_B YAML: L_B node and user-edge MUST be preserved with a warning
    (root / lec_b["vault_relative_path"]).write_text("---\nbad: [yaml\n---\nbody", encoding="utf-8")
    res = server.sync_obsidian_vault("ds")
    assert any("preserved on canvas" in w["message"] for w in res["warnings"])
    after_corrupt = json.loads(canvas.read_bytes())
    assert any(n["id"] == "lc:lecture:L_B" for n in after_corrupt["nodes"])
    assert any(e["id"] == "user-edge" for e in after_corrupt["edges"])


def test_migration_warns_about_legacy_links_in_user_notes():
    root = seed()
    project = root / "Projects" / "数据结构"
    (project / "10_资料索引").mkdir(parents=True, exist_ok=True)
    (project / "10_资料索引/00_路线与必读清单.md").write_text("参考 [[Projects/数据结构/20_概念卡/栈]]", encoding="utf-8")
    res = server.sync_obsidian_vault("ds")
    assert any("legacy folder links" in w["message"] for w in res["warnings"])
    assert (project / "01_资料索引/00_路线与必读清单.md").is_file()
