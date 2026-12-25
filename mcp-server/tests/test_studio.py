import json
from datetime import UTC, datetime, timedelta

import pytest

from learning_core import dag, db, lectures, server, sources, studio, triage

NOW = datetime(2026, 1, 2, 9, tzinfo=UTC)


@pytest.fixture
def conn(monkeypatch, tmp_path):
    monkeypatch.setenv("LEARNING_DB_PATH", str(tmp_path / "data" / "test.db"))
    monkeypatch.setenv("LEARNING_VAULT_PATH", str(tmp_path / "vault"))
    with db.connection(write=True) as connection:
        yield connection


def add_subject(conn, subject_id, *concept_ids, edges=()):
    dag.upsert_curriculum_dag(
        conn, {"subject_id": subject_id, "title": subject_id.title()},
        [{"concept_id": key, "title": key.title(), "summary": f"Summary for {key}"} for key in concept_ids],
        edges, now=NOW,
    )


def edge(source, target, relation_type="prerequisite"):
    return {"from_concept_id": source, "to_concept_id": target, "relation_type": relation_type}


def add_cards(conn):
    add_subject(conn, "ds", "queue", "stack")
    result = db.upsert_cards(conn, [
        {"card_id": "fifo", "concept_id": "queue", "card_type": "mcq", "qa_passed": True,
         "prompt": "Which item comes out first?", "answer": "The oldest item comes out first.",
         "rubric": "Identify FIFO.", "source_quote": "Remove from the head.",
         "options": [
             {"text": "Oldest", "is_correct": True},
             {"option_id": "latest", "text": "Newest", "is_correct": False, "misconception_tag": " fifo-lifo "},
         ]},
        {"card_id": "lifo", "concept_id": "stack", "card_type": "flashcard", "qa_passed": True,
         "prompt": "What is removed first from a stack?", "answer": "The most recent item.",
         "rubric": "Identify LIFO."},
    ], now=NOW)
    assert not result["warnings"]


def test_empty_studio_state_and_scope_validation(conn):
    assert studio.get_studio_state(conn, now=NOW) == {
        "active_subject_id": None, "view": "today", "as_of": NOW.isoformat(),
        "subjects": [], "queue": [], "dag": {"nodes": [], "edges": []}, "subject_graph": {"nodes": [], "edges": []},
        "mistakes": [], "misconceptions": [], "lectures": [], "roadmaps": [],
        "sources": [],
        "analytics": {"as_of": NOW.isoformat(),
                      "totals": {"new": 0, "learning": 0, "mastered": 0, "fragile": 0, "total": 0},
                      "at_risk": [], "jol_alerts": [], "jol_series": [], "overnight_pending": [],
                      "subjects_breakdown": []},
    }
    with pytest.raises(ValueError, match="view"):
        studio.get_studio_state(conn, view="invalid", now=NOW)
    with pytest.raises(ValueError, match="subject_id"):
        studio.get_studio_state(conn, subject_id="missing", now=NOW)


def test_queue_hides_solutions_and_reveal_returns_them(conn):
    add_cards(conn)
    state = studio.get_studio_state(conn, "ds", now=NOW)
    card = next(item for item in state["queue"] if item["concept_id"] == "queue")["card"]
    assert card["options"] == [
        {"option_id": "opt_0", "text": "Oldest"}, {"option_id": "latest", "text": "Newest"},
    ]
    serialized = json.dumps(state)
    for key in ("answer", "rubric", "source_quote", "is_correct", "misconception_tag"):
        assert f'"{key}"' not in serialized
    assert "fifo-lifo" not in serialized
    assert state["subjects"][0]["counts"]["new"] == 2
    assert state["subjects"][0]["due_count"] == 0
    assert studio.reveal_card(conn, "fifo") == {
        "card_id": "fifo", "concept_id": "queue", "card_type": "mcq", "prompt": card["prompt"],
        "answer": "The oldest item comes out first.", "rubric": "Identify FIFO.",
        "source_quote": "Remove from the head.", "options_count": 2,
    }
    with pytest.raises(ValueError, match="card_id"):
        studio.reveal_card(conn, "missing")


def test_mcq_grading_and_misconception_ledger(conn):
    add_cards(conn)
    correct = studio.submit_quick_drill(
        conn, "queue", "fifo", "session", selected_option_id="opt_0", jol_confidence=4,
        subject_id="ds", view="mistakes", now=NOW,
    )
    assert correct["mode"] == "mcq" and correct["is_correct"] is True
    assert correct["selected_option_id"] == correct["correct_option_id"] == "opt_0"
    assert correct["correct_option_text"] == "Oldest"
    assert correct["misconception_tag"] is None
    assert correct["attempt"]["reps"] == 1
    assert correct["studio_state"]["view"] == "mistakes"
    assert correct["studio_state"]["mistakes"] == []

    wrong = studio.submit_quick_drill(
        conn, "queue", "fifo", "session", selected_option_id="latest", jol_confidence=5,
        subject_id="ds", now=NOW + timedelta(minutes=2),
    )
    assert wrong["is_correct"] is False and wrong["correct_option_id"] == "opt_0"
    assert wrong["attempt"]["misconception_id"] == wrong["misconception_tag"] == "fifo-lifo"
    ledger, = wrong["studio_state"]["misconceptions"]
    assert (ledger["title"], ledger["pattern"], ledger["correction"], ledger["scope"]) == (
        "fifo-lifo", "Newest", wrong["answer"], "cross_subject",
    )
    mistake, = wrong["studio_state"]["mistakes"]
    assert mistake["answer"] == mistake["correction"] == wrong["answer"]
    assert mistake["attempt_id"] == wrong["attempt"]["attempt_id"]
    assert (mistake["user_answer_excerpt"], mistake["score"], mistake["error_type"]) == ("Newest", 0, "misconception")
    attempts = conn.execute("SELECT score, error_type, jol_confidence, user_answer_excerpt FROM attempts")
    assert [tuple(row) for row in attempts] == [(2, "none", 4, "Oldest"), (0, "misconception", 5, "Newest")]


@pytest.mark.parametrize(("concept", "card", "arguments"), [
    ("stack", "fifo", {"selected_option_id": "opt_0"}),
    ("queue", "fifo", {}),
    ("queue", "fifo", {"selected_option_id": "missing"}),
    ("queue", "fifo", {"selected_option_id": "opt_0", "self_score": 2}),
    ("queue", "fifo", {"self_score": 2}),
    ("stack", "lifo", {"selected_option_id": "opt_0"}),
    ("stack", "lifo", {"self_score": -1}),
    ("stack", "lifo", {"self_score": 4}),
    ("stack", "lifo", {"self_score": 1.5}),
    ("stack", "lifo", {"self_score": 3, "subject_id": "missing"}),
    ("stack", "lifo", {"self_score": 3, "view": "missing"}),
])
def test_invalid_drills_do_not_record_attempts(conn, concept, card, arguments):
    add_cards(conn)
    with pytest.raises(ValueError):
        studio.submit_quick_drill(conn, concept, card, "session", now=NOW, **arguments)
    assert conn.execute("SELECT count(*) FROM attempts").fetchone()[0] == 0


def test_flashcard_scores_and_fifth_attempt_rest(conn):
    add_cards(conn)
    for index, score in enumerate([0, 1, 2, 3, 2]):
        result = studio.submit_quick_drill(
            conn, "stack", "lifo", "flash", self_score=score, jol_confidence=3,
            now=NOW + timedelta(minutes=index),
        )
        assert result["mode"] == "self_score" and result["is_correct"] is (score >= 2)
        assert result["selected_option_id"] is result["correct_option_id"] is None
        assert result["attempt"]["suggest_micro_rest"] is (index == 4)
    attempts = list(conn.execute("SELECT score, error_type FROM attempts ORDER BY attempt_id"))
    assert [tuple(row) for row in attempts] == [
        (0, "concept_gap"), (1, "concept_gap"), (2, "none"), (3, "none"), (2, "none"),
    ]


def test_induced_dag_layers_and_external_prerequisites(conn):
    add_subject(conn, "foundations", "a", "b", "other", edges=[edge("a", "b"), edge("other", "a")])
    add_subject(conn, "ds", "root", "mid", "leaf", edges=[
        edge("a", "root"), edge("b", "mid"), edge("root", "mid"), edge("mid", "leaf"), edge("root", "leaf"),
        edge("root", "leaf", "confusable"), edge("leaf", "root", "confusable"),
    ])
    state = studio.get_studio_state(conn, "ds", "dag", now=NOW)
    nodes = {node["concept_id"]: node for node in state["dag"]["nodes"]}
    assert {key: node["layer"] for key, node in nodes.items()} == {"a": 0, "b": 1, "root": 1, "mid": 2, "leaf": 3}
    assert {key for key, node in nodes.items() if node["is_external"]} == {"a", "b"}
    assert nodes["leaf"]["prerequisites"] == ["mid", "root"]
    assert nodes["root"]["dependents"] == ["leaf", "mid"]
    assert nodes["root"]["confusables"] == ["leaf"]
    assert [edge for edge in state["dag"]["edges"] if edge["relation_type"] == "confusable"] == [
        {"from": "leaf", "to": "root", "relation_type": "confusable", "is_transitive": False},
    ]
    assert [(item["from"], item["to"]) for item in state["dag"]["edges"] if item["is_transitive"]] == [("root", "leaf")]
    assert sorted(node["row"] for node in nodes.values() if node["layer"] == 1) == [0, 1]


def test_lecture_state_is_compact_scoped_and_cross_subject_links_are_resolvable(conn):
    add_subject(conn, "base", "intro")
    add_subject(conn, "ds", "stack", edges=[edge("intro", "stack")])
    lectures.save_lecture_note(conn, "ds", "L1", "Stacks", ["stack"], [{"heading": "LIFO", "body": "PRIVATE BODY"}],
                               [{"question": "Why?", "answer": "PRIVATE QA"}], now=NOW)
    lectures.save_lecture_note(conn, "base", "L1", "Introduction", ["intro"], now=NOW)
    state = studio.get_studio_state(conn, "ds", "lectures", now=NOW)
    lecture, = state["lectures"]
    assert lecture["title"] == "Stacks" and lecture["section_count"] == lecture["qa_count"] == 1
    serialized = json.dumps(state)
    assert all(secret not in serialized for secret in ("PRIVATE BODY", "PRIVATE QA", "base64", "qa_entries"))
    nodes = {node["concept_id"]: node for node in state["dag"]["nodes"]}
    assert nodes["stack"]["lecture_ids"] == ["L1"]
    assert nodes["intro"]["lecture_refs"] == [{"lecture_id": "L1", "subject_id": "base", "title": "Introduction"}]
    launch = studio.get_launch_state(conn, "ds", "lectures", now=NOW)
    assert launch["view"] == "lectures" and launch["launch_only"]
    assert "lectures" not in launch and "dag" not in launch


def test_lecture_tree_declared_links_and_lightweight_sources(conn):
    add_subject(conn, "net", "frame")
    add_subject(conn, "other", "stack")
    lectures.save_lecture_note(conn, "net", "root", "01 网络", ["frame"], now=NOW)
    lectures.save_lecture_note(conn, "net", "child", "01A 帧", ["frame"], related_lecture_ids=["root"], now=NOW)
    saved = sources.save_source_material(conn, "net", "Network guide", content_text="Private source body", now=NOW)
    sources.save_source_material(conn, "other", "Stack guide", content_text="Another private source", now=NOW)
    state = studio.get_studio_state(conn, "net", "lectures", now=NOW)
    notes = {row["lecture_id"]: row for row in state["lectures"]}
    assert notes["child"]["related_lecture_ids"] == ["root"]
    assert notes["root"]["related_lecture_ids"] == []
    assert state["sources"] == [{key: saved[key] for key in (
        "source_id", "subject_id", "title", "source_type", "source_url", "chunk_count", "page_count",
        "vault_relative_path", "file_uri",
    )}]
    assert "Private source body" not in json.dumps(state)
    assert len(studio.get_studio_state(conn, now=NOW)["sources"]) == 2
    assert "sources" not in studio.get_launch_state(conn, "net", "lectures", now=NOW)


def test_ui_session_is_ram_only_and_preserves_last_valid_state(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "_studio_session", {})
    monkeypatch.setenv("LEARNING_DB_PATH", str(tmp_path / "state.db"))
    monkeypatch.setenv("LEARNING_VAULT_PATH", str(tmp_path / "vault"))
    assert server.studio_ui_session() == {"state": {}}
    state = {
        "launch_as_of": NOW.isoformat(), "view": "lectures", "subject_id": "net", "lecture_id": "intro",
        "scroll_marks": {str(i): {"top": 144, "section_id": "lec-sec-0", "section_offset": 2} for i in range(40)},
        "quote_draft": {"note": "草稿"}, "step_mode": {"intro": {"enabled": True, "section_id": "lec-sec-0"}},
    }
    returned = server.studio_ui_session(state)["state"]
    assert returned == state
    returned["scroll_marks"].clear()
    with pytest.raises(ValueError, match="40 entries"):
        server.studio_ui_session({"scroll_marks": {str(i): 1 for i in range(41)}})
    with pytest.raises(ValueError, match="40 entries"):
        server.studio_ui_session({"scroll_marks": []})
    with pytest.raises(ValueError, match="32 KiB"):
        server.studio_ui_session({"draft": "草" * 11_000})
    with pytest.raises(ValueError, match="valid JSON"):
        server.studio_ui_session({"top": float("inf")})
    assert server.studio_ui_session()["state"] == state
    assert server.studio_ui_session({}) == {"state": {}}
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("entry", [None, 1, [], "mark", False])
def test_ui_session_rejects_non_object_scroll_marks(monkeypatch, entry):
    monkeypatch.setattr(server, "_studio_session", {})
    with pytest.raises(ValueError, match="scroll_marks entries must be objects"):
        server.studio_ui_session({"scroll_marks": {"a": entry}})
    assert server.studio_ui_session() == {"state": {}}


def test_ui_session_round_trips_astral_quote_and_rejects_lone_surrogate(monkeypatch):
    monkeypatch.setattr(server, "_studio_session", {})
    state = {"quote_draft": {"quote": "a" * 599 + "🚀…", "note": "𠮷"}}
    assert server.studio_ui_session(state) == {"state": state}
    with pytest.raises(ValueError, match="valid Unicode"):
        server.studio_ui_session({"quote_draft": {"quote": "\ud83d"}})
    assert server.studio_ui_session() == {"state": state}


def test_analytics_recall_risk_jol_and_overnight_countdown(conn):
    add_cards(conn)
    for concept, card, score, jol in [("queue", "fifo", 2, 5), ("stack", "lifo", 3, 5)]:
        triage.record_attempt(conn, concept, "session", "drill", score, card_id=card, jol_confidence=jol, now=NOW)
    four_hours = studio.get_studio_state(conn, "ds", "analytics", now=NOW + timedelta(hours=4))["analytics"]
    assert four_hours["totals"] == {"new": 0, "learning": 2, "mastered": 0, "fragile": 0, "total": 2}
    assert len(four_hours["overnight_pending"]) == 2
    for pending in four_hours["overnight_pending"]:
        assert pending["hours_remaining"] == 8.0 and pending["ready_for_retest"] is False
    assert [item["concept_id"] for item in four_hours["jol_alerts"]] == ["queue"]
    assert [item["concept_id"] for item in four_hours["jol_series"]] == ["queue", "stack"]

    much_later = studio.get_studio_state(conn, "ds", "analytics", now=NOW + timedelta(days=365))
    assert much_later["subjects"][0]["due_count"] == 2
    analytics = much_later["analytics"]
    risk = [item["retrievability"] for item in analytics["at_risk"]]
    assert len(risk) == 2 and risk == sorted(risk) and risk[-1] < 0.85
    assert {row["concept_id"] for row in analytics["overnight_pending"]} == {"queue", "stack"}
    assert all(row["hours_remaining"] == 0 and row["ready_for_retest"] for row in analytics["overnight_pending"])


def test_mistakes_exclude_simulations_and_include_high_hint_passes(conn):
    add_cards(conn)
    add_subject(conn, "prereqs", "basics", edges=[edge("basics", "stack")])
    triage.record_attempt(conn, "stack", "practice", "drill", 3, card_id="lifo", hint_tier_used=2, now=NOW)
    triage.record_attempt(conn, "stack", "practice", "drill", 0, card_id="lifo", is_simulated=True, now=NOW)
    triage.record_attempt(conn, "basics", "practice", "drill", 0, now=NOW)
    state = studio.get_studio_state(conn, "ds", "mistakes", now=NOW)
    mistake, = state["mistakes"]
    assert mistake["score"] == 3 and mistake["hint_tier_used"] == 2
    assert mistake["prerequisites"] == [{"concept_id": "basics", "title": "Basics"}]


def test_launch_state_redacts_solutions_even_with_mistakes(conn):
    add_cards(conn)
    studio.submit_quick_drill(
        conn, "queue", "fifo", "s1", selected_option_id="latest", jol_confidence=5, now=NOW,
    )
    launch = studio.get_launch_state(conn, "ds", "mistakes", now=NOW)
    assert launch["launch_only"] is True
    assert launch["active_subject_id"] == "ds" and launch["view"] == "mistakes"
    assert launch["totals"]["total"] == 2
    assert "mistakes" not in launch and "misconceptions" not in launch
    serialized = json.dumps(launch)
    for key in ("answer", "correction", "rubric", "source_quote", "is_correct", "misconception_tag"):
        assert f'"{key}"' not in serialized
    assert "fifo-lifo" not in serialized
    assert "The oldest item comes out first." not in serialized


def test_mcq_option_id_collision_is_disambiguated(conn):
    add_subject(conn, "ds", "collide")
    db.upsert_cards(conn, [{
        "card_id": "c-collide", "concept_id": "collide", "card_type": "mcq", "qa_passed": True,
        "prompt": "Pick the right one", "answer": "Right", "rubric": "Check collision",
        "options": [
            {"text": "Right", "is_correct": True},
            {"option_id": "opt_0", "text": "Wrong", "is_correct": False, "misconception_tag": "collide-trap"},
        ],
    }], now=NOW)
    state = studio.get_studio_state(conn, "ds", now=NOW)
    opts = state["queue"][0]["card"]["options"]
    assert len({opt["option_id"] for opt in opts}) == 2
    wrong_id = next(opt["option_id"] for opt in opts if opt["text"] == "Wrong")
    assert wrong_id == "opt_0"
    res = studio.submit_quick_drill(conn, "collide", "c-collide", "s1", selected_option_id=wrong_id, now=NOW)
    assert res["is_correct"] is False
    assert res["misconception_tag"] == "collide-trap"
    assert res["correct_option_text"] == "Right"
