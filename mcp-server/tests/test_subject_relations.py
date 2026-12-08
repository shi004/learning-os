import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from learning_core import dag, db, obsidian_sync, server

NOW = datetime(2026, 12, 8, tzinfo=UTC)


@pytest.fixture(autouse=True)
def isolated_paths(monkeypatch, tmp_path):
    monkeypatch.setenv("LEARNING_DB_PATH", str(tmp_path / "state.db"))
    monkeypatch.setenv("LEARNING_VAULT_PATH", str(tmp_path / "vault"))


def subject(key):
    return {"subject_id": key, "title": f"Subject {key}", "goal": f"Goal {key}", "folder_name": f"Folder {key}"}


def seed(key, *concepts):
    server.upsert_curriculum_dag(subject(key), [{"concept_id": item, "title": item.upper()} for item in concepts])


def subject_edge(source, target, relation="prerequisite", note=""):
    return {"from_subject_id": source, "to_subject_id": target, "relation_type": relation, "note": note}


def concept_edge(source, target, relation="prerequisite"):
    return {"from_concept_id": source, "to_concept_id": target, "relation_type": relation}


def test_migrate_v2_keeps_existing_schema_and_source_index(tmp_path):
    path = tmp_path / "state.db"
    with sqlite3.connect(path) as old:
        old.executescript(db.SCHEMA + db.SOURCE_SCHEMA)
        old.execute("INSERT INTO subjects VALUES ('a', 'Alpha', 'Goal', 'Alpha', 'then', 'then')")
        old.execute(
            """INSERT INTO sources (source_id, subject_id, title, source_type, original_filename,
                   vault_relative_path, sha256, page_count, chunk_count, byte_size, created_at, updated_at)
               VALUES ('s', 'a', 'Study', 'txt', 'notes.txt', 'notes.txt', 'hash', 1, 1, 12, 'then', 'then')"""
        )
        old.execute(
            """INSERT INTO source_chunks (chunk_id, source_id, subject_id, chunk_index, content, char_count)
               VALUES ('c', 's', 'a', 0, 'source notes', 12)"""
        )
        assert old.execute("PRAGMA user_version").fetchone()[0] == 2
    with db.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
        assert conn.execute("SELECT title FROM subjects").fetchone()[0] == "Alpha"
        assert conn.execute("SELECT chunk_id FROM source_chunks_fts WHERE source_chunks_fts MATCH 'notes'").fetchone()[0] == "c"
        assert conn.execute("PRAGMA index_info(subject_edges_to_idx)").fetchall()
        assert dag.subject_relations(conn) == []
    seed("b")
    server.upsert_curriculum_dag(subject("b"), [], subject_edges=[subject_edge("b", "a")])
    with db.connection(write=True) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO subject_edges VALUES ('a', 'a', 'related', '', 'then', 'then')")
        conn.execute("DELETE FROM subjects WHERE subject_id = 'b'")
        assert not dag.subject_relations(conn)


def test_subject_edges_update_replace_validate_and_roll_back():
    for key in "abcd":
        seed(key)
    with db.connection(write=True) as conn:
        dag.upsert_curriculum_dag(conn, subject("a"), [], subject_edges=[
            subject_edge("b", "a", "related", " First "), subject_edge("b", "c"),
            subject_edge("d", "a"), subject_edge("c", "d", "related"),
        ], now=NOW)
        result = dag.upsert_curriculum_dag(conn, subject("a"), [], subject_edges=[
            subject_edge("a", "b", "related", "  Revised  "),
        ], now=NOW + timedelta(days=1))
        assert result["subject_edges_upserted"] == 1
        stored = conn.execute(
            "SELECT * FROM subject_edges WHERE from_subject_id = 'a' AND relation_type = 'related'"
        ).fetchone()
        assert (stored["from_subject_id"], stored["to_subject_id"], stored["note"]) == ("a", "b", "Revised")
        assert stored["created_at"] == NOW.isoformat() and stored["updated_at"] != stored["created_at"]
    server.upsert_curriculum_dag(subject("a"), [], subject_edges=[subject_edge("a", "b")])
    assert server.health_check()["subject_edges"] == 4
    with pytest.raises(ValueError, match=r"a -> b -> c -> a"):
        server.upsert_curriculum_dag({**subject("a"), "goal": "changed"}, [],
                                     subject_edges=[subject_edge("c", "a")])
    assert server.health_check()["subjects"][0]["goal"] == "Goal a"
    for edge, message in [
        (subject_edge("a", "missing"), "Unknown subject"), (subject_edge("a", "a"), "must differ"),
        (subject_edge("a", "b", "confusable"), "relation_type"), (subject_edge("a", "b", note=123), "string"),
    ]:
        with pytest.raises(ValueError, match=message):
            server.upsert_curriculum_dag(subject("a"), [], subject_edges=[edge], replace_subject_edges=True)
    assert server.health_check()["subject_edges"] == 4
    server.upsert_curriculum_dag(subject("a"), [], subject_edges=[subject_edge("a", "d", "related")],
                                 replace_subject_edges=True)
    with db.connection() as conn:
        assert [tuple(row) for row in conn.execute(
            "SELECT from_subject_id, to_subject_id, relation_type FROM subject_edges ORDER BY 1, 2"
        )] == [("a", "d", "related"), ("b", "c", "prerequisite"), ("c", "d", "related")]


def test_inferred_relations_merge_with_explicit_edges_and_feed_studio():
    seed("a", "a1", "a2")
    seed("b", "b1", "b2")
    seed("c", "c1")
    seed("d", "d1")
    seed("e")
    server.upsert_curriculum_dag(subject("a"), [], edges=[
        concept_edge("a1", "b1"), concept_edge("b2", "a2"), concept_edge("b1", "c1"),
        concept_edge("a1", "d1", "confusable"), concept_edge("c1", "a2", "confusable"),
    ], subject_edges=[subject_edge("d", "a", "related", " Parallel "), subject_edge("e", "a")])

    with db.connection() as conn:
        relations = dag.subject_relations(conn)
        assert relations == dag.subject_relations(conn)
    assert [(row["from_subject_id"], row["to_subject_id"], row["relation_type"], row["is_explicit"],
             row["concept_link_count"]) for row in relations] == [
        ("a", "b", "related", False, 2), ("a", "c", "related", False, 1), ("a", "d", "related", True, 1),
        ("b", "c", "prerequisite", False, 1), ("e", "a", "prerequisite", True, 0),
    ]
    assert relations[2]["note"] == "Parallel"
    assert relations[3]["concept_links"] == [{
        "from_concept_id": "b1", "from_title": "B1", "to_concept_id": "c1",
        "to_title": "C1", "relation_type": "prerequisite",
    }]
    state = server.studio_get_state("a", "dag")
    assert next(row for row in state["subjects"] if row["subject_id"] == "a")["goal"] == "Goal a"
    nodes = {row["subject_id"]: row for row in state["subject_graph"]["nodes"]}
    assert nodes["a"]["prerequisites"] == ["e"] and nodes["a"]["related"] == ["b", "c", "d"]
    assert nodes["b"]["dependents"] == ["c"] and nodes["b"]["layer"] < nodes["c"]["layer"]
    assert nodes["d"]["layer"] == 0 and nodes["e"]["concept_count"] == 0
    assert len({(row["layer"], row["row"]) for row in nodes.values()}) == len(nodes)
    assert state["subject_graph"]["edges"][2] == {
        "from": "a", "to": "d", **{key: value for key, value in relations[2].items() if not key.endswith("_subject_id")},
    }
    assert {row["concept_id"]: (row["subject_title"], row["external_role"], row["is_external"])
            for row in state["dag"]["nodes"]} == {
        "a1": ("Subject a", None, False), "a2": ("Subject a", None, False),
        "b1": ("Subject b", "dependent", True), "b2": ("Subject b", "prereq", True),
        "c1": ("Subject c", "confusable", True), "d1": ("Subject d", "confusable", True),
    }
    all_state = server.studio_get_state(None, "dag")
    assert all(row["external_role"] is None and not row["is_external"] for row in all_state["dag"]["nodes"])


def test_single_subject_sync_refreshes_existing_peer_maps_and_removes_stale_links(tmp_path):
    seed("a", "a1")
    seed("b", "b1")
    seed("c", "c1")
    seed("d")
    server.sync_obsidian_vault("b")
    server.upsert_curriculum_dag(subject("a"), [], edges=[concept_edge("a1", "b1")], subject_edges=[
        subject_edge("a", "b", note=" Build on this "), subject_edge("c", "a", "related"),
    ])
    with db.connection(write=True) as conn:
        conn.execute("UPDATE concepts SET mastery_state = 'mastered' WHERE concept_id = 'a1'")
    root = tmp_path / "vault"
    first = server.sync_obsidian_vault("a")
    assert not first["warnings"]
    map_a = root / "Projects/Folder a/00_知识地图 - Subject a.md"
    map_b = root / "Projects/Folder b/00_知识地图 - Subject b.md"
    map_c = root / "Projects/Folder c/00_知识地图 - Subject c.md"
    link_a = "[[Projects/Folder a/00_知识地图 - Subject a|Subject a]]"
    link_b = "[[Projects/Folder b/00_知识地图 - Subject b|Subject b]]"
    link_c = "[[Projects/Folder c/00_知识地图 - Subject c|Subject c]]"
    assert "[概念卡](03_概念卡/)" not in map_a.read_text(encoding="utf-8")
    assert f"### 后续延伸\n\n- {link_b} · Build on this · 1 个跨科概念关联" in map_a.read_text(encoding="utf-8")
    assert f"### 先修科目\n\n- {link_a} · Build on this" in map_b.read_text(encoding="utf-8")
    assert f"### 平行关联\n\n- {link_c}" in map_a.read_text(encoding="utf-8")
    assert not map_c.exists()
    assert not list(root.glob("*.canvas"))
    assert not (map_c.parent / "00_知识地图.canvas").exists()
    server.sync_obsidian_vault("c")
    assert f"### 平行关联\n\n- {link_a}" in map_c.read_text(encoding="utf-8")
    dashboard = (root / "00_Dashboard.md").read_text(encoding="utf-8")
    assert "## 学科全景" in dashboard and f"{link_a} · 1 个概念 · 已掌握 1" in dashboard
    assert "[[Projects/Folder d/00_知识地图 - Subject d|Subject d]] · 0 个概念 · 已掌握 0" in dashboard
    assert "a --> b" in dashboard and "a --- c" in dashboard and 'file:"00_知识地图 -"' in dashboard
    handwritten = b"\n\nMy notes remain."
    map_b.write_bytes(map_b.read_bytes() + handwritten)
    server.upsert_curriculum_dag(subject("a"), [], replace_edges=True, replace_subject_edges=True)
    second = server.sync_obsidian_vault("a")
    assert not second["warnings"]
    assert {"Projects/Folder b/00_知识地图 - Subject b.md", "Projects/Folder c/00_知识地图 - Subject c.md"} <= set(second["written"])
    assert all(link_a not in path.read_text(encoding="utf-8") for path in (map_b, map_c))
    assert map_b.read_bytes().endswith(handwritten)
    dashboard = (root / "00_Dashboard.md").read_text(encoding="utf-8")
    assert "flowchart LR" in dashboard and " --> " not in dashboard and " --- " not in dashboard


def test_canvas_numbering_distinguishes_intro_series_from_regular_lectures():
    parent = {"lecture_id": "intro", "title": "00-1 Context"}
    child = {"lecture_id": "detail", "title": "00-1A Details"}
    assert obsidian_sync._lecture_parent_child(parent, child, True) == ("intro", "detail")
    assert obsidian_sync._lecture_parent_child(child, parent, False) == ("intro", "detail")
    for title in ("00 Main", "01 Main", "00-2 Context"):
        assert obsidian_sync._lecture_parent_child(parent, {"lecture_id": "else", "title": title}, False) is None


@pytest.mark.parametrize(("title", "number", "suffix"), [
    ("00-1导论", "00-1", None), ("00-1A补充", "00-1", "A"), ("00-1A（补充）", "00-1", "A"),
    ("00-1A · 细节", "00-1", "A"), ("01数据结构", "01", None), ("2026-01-01", None, None),
])
def test_lecture_number_matches_compact_cjk_titles_but_not_dates(title, number, suffix):
    match = obsidian_sync.LECTURE_NUMBER.match(title)
    assert (match.groups() if match else (None, None)) == (number, suffix)


def test_single_subject_dashboard_omits_graph_hint_and_mermaid_ignores_missing_endpoints(tmp_path):
    seed("a", "a1")
    server.sync_obsidian_vault("a")
    text = (tmp_path / "vault/00_Dashboard.md").read_text(encoding="utf-8")
    assert "## 学科全景" in text and "file:00_知识地图" not in text
    keywords = ["classdef", "linkStyle", "interpolate", "href", "call"]
    graph = obsidian_sync._mermaid(
        [{"concept_id": key, "title": key} for key in keywords], [("call", "missing")],
        related_edges=[("classdef", "linkStyle"), ("href", "missing")],
    )
    assert all(f'{key}["' not in graph and f'["{key}"]' in graph for key in keywords)
    assert graph.count(" --- ") == 1 and "missing" not in graph and " --> " not in graph


def test_missing_v3_subject_edges_table_is_recreated(tmp_path):
    seed("a", "a1")
    with sqlite3.connect(tmp_path / "state.db") as raw:
        raw.execute("DROP TABLE subject_edges")
        assert raw.execute("PRAGMA user_version").fetchone()[0] == 4
    assert server.health_check()["subject_edges"] == 0
    assert server.search_knowledge("a1")["results"][0]["concept_id"] == "a1"
    with db.connection() as conn:
        assert conn.execute("PRAGMA index_info(subject_edges_to_idx)").fetchall()


def test_relation_transitions_notes_and_legacy_duplicate_collapse(tmp_path):
    seed("a", "a1")
    seed("b", "b1")
    server.upsert_curriculum_dag(subject("a"), [], subject_edges=[subject_edge("a", "b", note="Keep this")])
    for edge, expected in [
        ({"from_subject_id": "a", "to_subject_id": "b"}, ("a", "b", "prerequisite", "Keep this")),
        ({"from_subject_id": "b", "to_subject_id": "a", "relation_type": "related"}, ("a", "b", "related", "Keep this")),
        (subject_edge("a", "b", "related", ""), ("a", "b", "related", "")),
        ({"from_subject_id": "b", "to_subject_id": "a", "relation_type": "related"}, ("a", "b", "related", "")),
        (subject_edge("b", "a", "prerequisite", ""), ("b", "a", "prerequisite", "")),
    ]:
        server.upsert_curriculum_dag(subject("a"), [], subject_edges=[edge])
        with db.connection() as conn:
            assert [tuple(row) for row in conn.execute(
                "SELECT from_subject_id, to_subject_id, relation_type, note FROM subject_edges"
            )] == [expected]
    with db.connection(write=True) as conn:
        conn.execute("UPDATE subject_edges SET note='Prerequisite detail'")
        conn.execute("INSERT INTO subject_edges VALUES ('a', 'b', 'related', 'Related detail', 'then', 'then')")
        relation, = dag.subject_relations(conn)
        assert relation["from_subject_id"] == "b" and relation["relation_type"] == "prerequisite"
        assert relation["note"] == "Prerequisite detail · Related detail"
    server.sync_obsidian_vault()
    root = tmp_path / "vault"
    dashboard = (root / "00_Dashboard.md").read_text(encoding="utf-8")
    assert dashboard.count("b --> a") == 1 and " --- " not in dashboard
    a_map = (root / "Projects/Folder a/00_知识地图 - Subject a.md").read_text(encoding="utf-8")
    assert a_map.count("[[Projects/Folder b/00_知识地图 - Subject b|Subject b]]") == 1
    assert len(server.studio_get_state()["subject_graph"]["edges"]) == 1


def test_legacy_map_migrates_losslessly_and_skips_collision(tmp_path):
    seed("a", "a1")
    seed("b", "b1")
    root = tmp_path / "vault"
    legacy_a = root / "Projects/Folder a/00_知识地图.md"
    legacy_a.parent.mkdir(parents=True, exist_ok=True)
    legacy_a.write_text(
        "---\nmanaged_by: learning-core\ncustom_tag: keep\n---\n"
        "<!-- learning-core:auto:start -->\n# Subject a\n\n[概念卡](03_概念卡/)\n<!-- learning-core:auto:end -->\n\n"
        "## 个人笔记\n保留手写内容。\n",
        encoding="utf-8",
    )
    legacy_b = root / "Projects/Folder b/00_知识地图.md"
    target_b = root / "Projects/Folder b/00_知识地图 - Subject b.md"
    legacy_b.parent.mkdir(parents=True, exist_ok=True)
    legacy_b.write_text("legacy b", encoding="utf-8")
    target_b.write_text("existing b", encoding="utf-8")
    with db.connection(write=True) as conn:
        conn.execute(
            "INSERT INTO sync_state (entity_key, file_path, last_synced_hash, last_synced_at) VALUES (?, ?, '', 'now')",
            ("project:a", "Projects/Folder a/00_知识地图.md"),
        )
        conn.execute(
            "INSERT INTO sync_state (entity_key, file_path, last_synced_hash, last_synced_at) VALUES (?, ?, '', 'now')",
            ("project:b", "Projects/Folder b/00_知识地图.md"),
        )
    result = server.sync_obsidian_vault()
    target_a = root / "Projects/Folder a/00_知识地图 - Subject a.md"
    assert not legacy_a.exists() and target_a.is_file()
    text_a = target_a.read_text(encoding="utf-8")
    assert "custom_tag: keep" in text_a and "保留手写内容。" in text_a and "[概念卡](03_概念卡/)" not in text_a
    assert legacy_b.read_text(encoding="utf-8") == "legacy b"
    assert "existing b" in target_b.read_text(encoding="utf-8")
    assert any("Skipped migrating Projects/Folder b/00_知识地图.md" in w["message"] for w in result["warnings"])


@pytest.mark.parametrize("explicit", [False, True])
def test_inferred_subject_cycle_downgrades_only_inferred_cycle_edges(explicit):
    seed("a", "a1", "a2")
    seed("b", "b1", "b2")
    seed("c", "c1")
    seed("d", "d1")
    server.upsert_curriculum_dag(subject("a"), [], edges=[
        concept_edge("a1", "b1"), concept_edge("b2", "c1"), concept_edge("c1", "a2"),
        concept_edge("c1", "d1"), concept_edge("a1", "b1", "confusable"), concept_edge("b1", "a1", "confusable"),
    ], subject_edges=[subject_edge("a", "b")] if explicit else [])
    with db.connection() as conn:
        relations = dag.subject_relations(conn)
    assert [(edge["from_subject_id"], edge["to_subject_id"], edge["relation_type"]) for edge in relations] == [
        ("a", "b", "prerequisite" if explicit else "related"), ("a", "c", "related"),
        ("b", "c", "related"), ("c", "d", "prerequisite"),
    ]
    assert relations[0]["is_explicit"] is explicit and relations[0]["concept_link_count"] == 2
    confusable, = [link for link in relations[0]["concept_links"] if link["relation_type"] == "confusable"]
    assert (confusable["from_concept_id"], confusable["to_concept_id"]) == ("a1", "b1")


def test_studio_ignores_stale_subject_and_concept_references(tmp_path, monkeypatch):
    seed("a", "a1")
    seed("b", "b1")
    server.upsert_curriculum_dag(subject("a"), [], subject_edges=[subject_edge("b", "a")])
    # Model a database previously edited with foreign key enforcement disabled.
    with sqlite3.connect(tmp_path / "state.db") as raw:
        raw.execute("INSERT INTO subject_edges VALUES ('missing', 'a', 'related', '', 'then', 'then')")
        raw.executemany("INSERT INTO concept_edges VALUES (?, ?, ?)", [
            ("lost-prereq", "a1", "prerequisite"), ("a1", "lost-dependent", "prerequisite"),
            ("lost-confusable", "a1", "confusable"),
        ])
        raw.execute("UPDATE concepts SET subject_id='missing' WHERE concept_id='b1'")
        raw.execute("INSERT INTO concept_edges VALUES ('b1', 'a1', 'confusable')")

    read_relations = dag.subject_relations

    def stale_relations(conn):
        real, = read_relations(conn)
        return [
            {**real, "concept_link_count": 1, "concept_links": [{"from_concept_id": "a1", "to_concept_id": "lost"}]},
            {**real, "to_subject_id": "missing"},
        ]

    monkeypatch.setattr(dag, "subject_relations", stale_relations)
    for scope in ("a", None):
        state = server.studio_get_state(scope, "dag")
        edge, = state["subject_graph"]["edges"]
        assert edge["from"] == "b" and edge["to"] == "a" and edge["concept_link_count"] == 0
        assert edge["concept_links"] == []
        node, = state["dag"]["nodes"]
        assert node["concept_id"] == "a1" and not node["is_external"]
        assert state["dag"]["edges"] == []
