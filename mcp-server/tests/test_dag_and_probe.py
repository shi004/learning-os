from datetime import UTC, datetime, timedelta

import pytest

from learning_core import dag, db, server, triage

NOW = datetime(2026, 12, 5, 10, tzinfo=UTC)
SUBJECT = {"subject_id": "ds", "title": "数据结构"}


@pytest.fixture(autouse=True)
def isolated_paths(monkeypatch, tmp_path):
    monkeypatch.setenv("LEARNING_DB_PATH", str(tmp_path / "data" / "test.db"))
    monkeypatch.setenv("LEARNING_VAULT_PATH", str(tmp_path / "vault"))


def edge(source, target, relation="prerequisite"):
    return {"from_concept_id": source, "to_concept_id": target, "relation_type": relation}


def seed():
    return server.upsert_curriculum_dag(
        SUBJECT, [{"concept_id": key, "title": key, "difficulty_tier": tier} for tier, key in enumerate("abcde", 1)],
        [edge("a", "b"), edge("b", "c"), edge("c", "d"), edge("d", "e"), edge("c", "e", "confusable")],
    )


def test_cycle_path_and_transaction_rollback():
    assert seed()["topological_order"] == list("abcde")
    with pytest.raises(ValueError, match="a -> b -> c -> d -> e -> a"):
        server.upsert_curriculum_dag({**SUBJECT, "title": "mutated"}, [], [edge("e", "a")])
    assert server.get_mastery_report()["subjects"][0]["title"] == SUBJECT["title"]
    assert seed()["topological_order"] == list("abcde")
    server.upsert_curriculum_dag(SUBJECT, [], [edge("e", "c", "confusable")])
    with pytest.raises(ValueError, match="b -> b"):
        server.upsert_curriculum_dag(SUBJECT, [], [edge("b", "b")])


def test_idempotent_metadata_upsert_preserves_progress():
    seed()
    with db.connection(write=True) as conn:
        triage.record_attempt(conn, "c", "s", "drill", 2, jol_confidence=5, now=NOW)
        triage.record_attempt(conn, "c", "s", "drill", 3, now=NOW + timedelta(hours=13))
        before = dict(conn.execute("SELECT * FROM concepts WHERE concept_id = 'c'").fetchone())
    assert seed()["topological_order"] == list("abcde")
    with db.connection() as conn:
        assert dict(conn.execute("SELECT * FROM concepts WHERE concept_id = 'c'").fetchone()) == before
    server.upsert_curriculum_dag(SUBJECT, [{"concept_id": "c", "title": "New title", "tags": ["新标签"]}])
    with db.connection() as conn:
        updated = dict(conn.execute("SELECT * FROM concepts WHERE concept_id = 'c'").fetchone())
        assert updated["title"] == "New title"
        assert {key for key in before if before[key] != updated[key]} == {"title", "tags_json", "updated_at"}


def test_backtrack_prefers_shallower_weak_prerequisite():
    seed()
    server.upsert_curriculum_dag(SUBJECT, [], [edge("a", "e"), edge("b", "e", "confusable")])
    with db.connection(write=True) as conn:
        triage.record_attempt(conn, "a", "s", "drill", 3, now=NOW)
        triage.record_attempt(conn, "a", "s", "drill", 3, now=NOW + timedelta(hours=13))
        assert dag.backtrack_prerequisites(conn, "e", now=NOW + timedelta(hours=13))["path"] == ["d", "e"]
        triage.record_attempt(conn, "d", "s", "drill", 3, now=NOW)
        triage.record_attempt(conn, "d", "s", "drill", 3, now=NOW + timedelta(hours=13))
        assert dag.backtrack_prerequisites(conn, "e", max_depth=1, now=NOW + timedelta(hours=13))["path"] == []
        assert dag.backtrack_prerequisites(conn, "e", now=NOW + timedelta(hours=13))["path"] == ["c", "d", "e"]
        assert dag.backtrack_prerequisites(conn, "e", now=NOW + timedelta(days=3650))["path"] == ["a", "e"]


def test_diagnostic_probe_steps_up_and_diagnoses_failure():
    seed()
    initial = server.plan_diagnostic_probe("ds")
    assert initial["targets"][0]["concept_id"] == "c"
    advanced = server.plan_diagnostic_probe("ds", last_probe_result={"concept_id": "c", "passed": True})
    assert advanced["floor_tier"] == 3
    assert advanced["targets"][0]["difficulty_tier"] == 4
    diagnostic = server.plan_diagnostic_probe("ds", last_probe_result={"concept_id": "c", "passed": False})
    assert diagnostic["ceiling_tier"] == 2
    assert [target["concept_id"] for target in diagnostic["targets"]] == ["b", "e"]
    end = server.plan_diagnostic_probe("ds", last_probe_result={
        "concept_id": "b", "passed": True, "floor_tier": 0, "ceiling_tier": diagnostic["ceiling_tier"],
    })
    assert end["strategy"] == "boundary_reached"
    assert end["floor_tier"] == end["ceiling_tier"] == 2


def test_edge_replacement_reverses_edges_changes_relation_and_rolls_back():
    seed()
    other = {"subject_id": "other", "title": "Other"}
    server.upsert_curriculum_dag(other, [{"concept_id": key, "title": key} for key in ("x", "y")],
                                 [edge("x", "y"), edge("x", "a"), edge("e", "y")])
    reversed_dag = server.upsert_curriculum_dag(SUBJECT, [], [edge("b", "a")], replace_edges=True)
    assert reversed_dag["topological_order"].index("b") < reversed_dag["topological_order"].index("a")
    with pytest.raises(ValueError, match="b -> b"):
        server.upsert_curriculum_dag(SUBJECT, [], [edge("b", "b")], replace_edges=True)
    with db.connection() as conn:
        assert dag.prerequisite_edges(conn) == [("b", "a"), ("x", "y")]
    server.upsert_curriculum_dag(SUBJECT, [], [edge("b", "a", "confusable")], replace_edges=True)
    with db.connection() as conn:
        assert {tuple(row) for row in conn.execute("SELECT * FROM concept_edges")} == {
            ("b", "a", "confusable"), ("x", "y", "prerequisite"),
        }
    server.upsert_curriculum_dag(SUBJECT, [], replace_edges=True)
    with db.connection() as conn:
        assert dag.prerequisite_edges(conn) == [("x", "y")]


@pytest.mark.parametrize("floor", [3, 4])
def test_failure_at_or_below_floor_narrows_both_bounds(floor):
    seed()
    failed = server.plan_diagnostic_probe("ds", last_probe_result={
        "concept_id": "c", "passed": False, "floor_tier": floor, "ceiling_tier": 5,
    })
    assert failed["floor_tier"] == failed["ceiling_tier"] == 2
    assert failed["strategy"] == "diagnose_failure"
