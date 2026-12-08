import json
from datetime import UTC, datetime, timedelta

import pytest
from fsrs import Card, Rating

from learning_core import db, scheduler, server, triage

NOW = datetime(2026, 12, 5, 10, tzinfo=UTC)


@pytest.fixture(autouse=True)
def isolated_paths(monkeypatch, tmp_path):
    monkeypatch.setenv("LEARNING_DB_PATH", str(tmp_path / "data" / "test.db"))
    monkeypatch.setenv("LEARNING_VAULT_PATH", str(tmp_path / "vault"))


def seed(*keys, edges=()):
    server.upsert_curriculum_dag(
        {"subject_id": "ds", "title": "Data structures"},
        [{"concept_id": key, "title": key} for key in keys],
        [{"from_concept_id": source, "to_concept_id": target, "relation_type": relation}
         for source, target, relation in edges],
    )


def attempt(conn, key="a", score=2, *, now=NOW, session="s", **kwargs):
    return triage.record_attempt(conn, key, session, "drill", score, now=now, **kwargs)


@pytest.mark.parametrize(("hint_tier", "ratings"), [
    (0, [1, 2, 3, 4]), (1, [1, 2, 2, 2]), (2, [1] * 4), (3, [1] * 4),
])
def test_hint_tier_rating_mapping(hint_tier, ratings):
    assert [scheduler.rating_for_attempt(score, hint_tier) for score in range(4)] == ratings


def test_overnight_gate_first_pass_reps_and_demotion():
    seed("a")
    with db.connection(write=True) as conn:
        assisted = attempt(conn, hint_tier_used=1)
        assert assisted["first_pass_at"] is None
        assert assisted["rating"] == Rating.Hard
        first = attempt(conn, now=NOW + timedelta(hours=1))
        assert first["mastery_state"] == "learning"
        assert first["first_pass_at"] == (NOW + timedelta(hours=1)).isoformat()
        assert attempt(conn, now=NOW + timedelta(hours=12, minutes=59))["mastery_state"] == "learning"
        late_assisted = attempt(conn, now=NOW + timedelta(hours=13), hint_tier_used=1)
        assert late_assisted["mastery_state"] == "learning"
        mastered = attempt(conn, now=NOW + timedelta(hours=13))
        assert mastered["reps"] == 5
        assert mastered["mastery_state"] == "mastered"
        supported = attempt(conn, score=3, hint_tier_used=1, now=NOW + timedelta(hours=13, minutes=30))
        assert supported["mastery_state"] == "mastered"
        assert supported["rating"] == Rating.Hard
        demoted = attempt(conn, score=3, hint_tier_used=2, now=NOW + timedelta(hours=14))
        assert demoted["mastery_state"] == "fragile"
        assert demoted["rating"] == Rating.Again
        row = conn.execute("SELECT * FROM concepts").fetchone()
        card = Card.from_dict(json.loads(row["fsrs_card_json"]))
        assert card.due.isoformat() == row["fsrs_due"]
        assert card.last_review.isoformat() == row["fsrs_last_review"]


def test_simulated_attempt_is_logged_without_state_pollution():
    seed("a")
    with db.connection(write=True) as conn:
        real = attempt(conn, score=1, error_type="misconception", misconception_id="m", jol_confidence=5)
        assert real["triage_action"] == "TARGET_MISCONCEPTION"
        before = {table: tuple(conn.execute(f"SELECT * FROM {table}").fetchone())
                  for table in ("misconceptions", "concepts")}
        for key in ("m", "unknown"):
            simulated = attempt(conn, score=0, is_simulated=True, error_type="misconception",
                                misconception_id=key, jol_confidence=1)
            assert simulated["triage_action"] == "SIMULATION_LOGGED"
        assert {table: tuple(conn.execute(f"SELECT * FROM {table}").fetchone())
                for table in before} == before
        assert conn.execute("SELECT count(*) FROM attempts WHERE is_simulated = 1").fetchone()[0] == 2
        assert conn.execute("SELECT count(*) FROM misconceptions").fetchone()[0] == 1


def test_jol_ema_including_zero_first_observation():
    seed("a", "b")
    with db.connection(write=True) as conn:
        assert attempt(conn, score=3, jol_confidence=5)["jol_bias_ema"] == 0
        second = attempt(conn, score=0, jol_confidence=5, now=NOW + timedelta(minutes=1))
        assert second["jol_bias_ema"] == pytest.approx(1.2)
        high = attempt(conn, "b", score=2, jol_confidence=5)
        assert high["jol_bias_ema"] == pytest.approx(1.3)
        assert high["triage_action"] == "CALIBRATE_JOL_PROBE"
        without = attempt(conn, "b", score=2, now=NOW + timedelta(minutes=1))
        assert without["jol_bias_ema"] == high["jol_bias_ema"]


def test_consecutive_rounds_reset_and_ignore_simulations_and_other_questions():
    seed("a", "b", edges=[("a", "b", "prerequisite")])
    server.upsert_cards([
        {"card_id": card_id, "concept_id": "b", "card_type": card_type, "scaffold_step": step,
         "prompt": "Explain the rule", "answer": "An answer", "rubric": "Criteria", "qa_passed": True}
        for card_id, card_type, step in [("variant", "flashcard", 3), ("example", "worked_example", 1),
                                          ("fill", "fill_step", 2)]
    ])
    with db.connection(write=True) as conn:
        assert attempt(conn, "b", 0)["round_in_question"] == 1
        assert attempt(conn, "b", 0, is_simulated=True)["triage_action"] == "SIMULATION_LOGGED"
        assert attempt(conn, "b", 0, card_id="variant")["round_in_question"] == 1
        assert attempt(conn, "b", 0, session="elsewhere")["round_in_question"] == 1
        second = attempt(conn, "b", 0, error_type="misconception")
        assert second["round_in_question"] == 2
        assert second["triage_action"] == "BACKTRACK_PREREQ"
        assert second["payload"]["path"] == ["a", "b"]
        third = attempt(conn, "b", 1, error_type="prereq_forgotten")
        assert third["triage_action"] == "CIRCUIT_BREAK_SCAFFOLD"
        assert [step["card_id"] for step in third["payload"]["steps"]] == ["example", "fill"]
        attempt(conn, "b", 2)
        assert attempt(conn, "b", 0)["round_in_question"] == 1


def test_triage_error_priorities_and_fifth_real_attempt_rest():
    seed("a", "b", "c")
    with db.connection(write=True) as conn:
        assert attempt(conn, "a", 0, error_type="transfer_blocked")["triage_action"] == "FADING_STEP_2_FILL"
        assert attempt(conn, "b", 0, error_type="careless")["triage_action"] == "VERIFY_WITH_VARIANT"
        assert attempt(conn, "c", 0, error_type="misread")["triage_action"] == "VERIFY_WITH_VARIANT"
        attempt(conn, "a", is_simulated=True)
        fourth = attempt(conn, "a")
        assert fourth["payload"]["suggest_micro_rest"] is False
        fifth = attempt(conn, "a")
        assert fifth["triage_action"] == "ADVANCE_OR_SPACE"
        assert fifth["payload"]["suggest_micro_rest"] is True
        assert fifth["suggest_micro_rest"] is True


def test_queue_weights_due_items_and_only_includes_ready_new_concepts():
    seed("a", "b", "c", "d", "blocked", edges=[("a", "b", "confusable"), ("d", "blocked", "prerequisite")])
    with db.connection(write=True) as conn:
        conn.execute("UPDATE concepts SET exam_weight = 5 WHERE concept_id = 'b'")
        for key in "ab":
            attempt(conn, key, score=0)
        queue = scheduler.get_interleaved_queue(conn, "ds", now=NOW + timedelta(hours=2))
        ids = [item["concept_id"] for item in queue["items"]]
        assert set(ids) == set("abcd")
        assert len(ids) == len(set(ids))
        assert queue["items"][0]["concept_id"] == "b"
        assert queue["items"][0]["category"] == "due"
        assert queue["items"][1]["concept_id"] == "a"
        assert queue["items"][1]["category"] == "confusable"
        assert queue["items"][1]["confusable_with"] == "b"
        assert [item["category"] for item in queue["items"][2:]] == ["new", "new"]


def test_failed_fallbacks_empty_backtrack_and_rest_across_normalized_session():
    seed("a", "b", "c", "d")
    with db.connection(write=True) as conn:
        assert attempt(conn, "a", 0)["triage_action"] == "RETRY_WITH_HINT"
        assert attempt(conn, "a", 0, error_type="concept_gap")["triage_action"] == "DIAGNOSE_CONCEPT_GAP"
        assert attempt(conn, "b", 1, error_type="concept_gap")["triage_action"] == "DIAGNOSE_CONCEPT_GAP"
        assert attempt(conn, "c", 0, error_type="prereq_forgotten")["triage_action"] == "RETRY_WITH_HINT"
        simulated = attempt(conn, "d", 0, session=" s ", is_simulated=True)
        assert simulated["suggest_micro_rest"] is False
        fifth = attempt(conn, "a", 0, session=" s ")
        assert fifth["triage_action"] == "CIRCUIT_BREAK_SCAFFOLD"
        assert fifth["suggest_micro_rest"] is True
        assert conn.execute("SELECT DISTINCT session_id FROM attempts").fetchall()[0][0] == "s"
        with pytest.raises(ValueError, match="jol_confidence"):
            attempt(conn, "d", 0, is_simulated=True, jol_confidence=0)
        assert conn.execute("SELECT count(*) FROM attempts").fetchone()[0] == 6
        attempt(conn, "d", 0, error_type="misconception", misconception_id="m", misconception={"scope": ""})
        assert conn.execute("SELECT scope FROM misconceptions").fetchone()[0] == "cross_subject"


def test_learning_prerequisite_unlocks_ready_concept_until_recall_is_low():
    seed("a", "b", edges=[("a", "b", "prerequisite")])
    with db.connection(write=True) as conn:
        assert scheduler.get_interleaved_queue(conn, now=NOW)["items"][0]["concept_id"] == "a"
        assert attempt(conn, "a", 3)["mastery_state"] == "learning"
        new_mix = {"new": 1}
        ready = scheduler.get_interleaved_queue(conn, mix=new_mix, now=NOW)
        assert [item["concept_id"] for item in ready["items"]] == ["b"]
        later = scheduler.get_interleaved_queue(conn, mix=new_mix, now=NOW + timedelta(days=3650))
        assert later["items"] == []


def test_mastery_report_includes_ranked_active_ledger_alerts_and_pending_retest():
    seed("a", "b", "c")
    with db.connection(write=True) as conn:
        attempt(conn, "a", 2, jol_confidence=5)
        conn.execute("UPDATE concepts SET jol_bias_ema = 1.0 WHERE concept_id = 'a'")
        attempt(conn, "b", 0, error_type="misconception", misconception_id="common")
        attempt(conn, "b", 0, error_type="misconception", misconception_id="common")
        attempt(conn, "c", 0, error_type="misconception", misconception_id="rare")
        attempt(conn, "c", 0, error_type="misconception", misconception_id="resolved")
        conn.execute("UPDATE misconceptions SET status = 'resolved' WHERE misconception_id = 'resolved'")
        report = scheduler.get_mastery_report(conn, "ds", now=NOW + timedelta(hours=24))
        assert [row["misconception_id"] for row in report["top_misconceptions"]] == ["common", "rare"]
        assert [row["concept_id"] for row in report["jol_overconfidence_alerts"]] == ["a"]
        pending, = report["overnight_pending_concepts"]
        assert pending["concept_id"] == "a" and pending["reps"] == 1
        assert pending["earliest_retest_at"] == (NOW + timedelta(hours=12)).isoformat()
        attempt(conn, "a", 3, now=NOW + timedelta(hours=24))
        assert scheduler.get_mastery_report(conn, "ds", now=NOW + timedelta(hours=24))["overnight_pending_concepts"] == []
