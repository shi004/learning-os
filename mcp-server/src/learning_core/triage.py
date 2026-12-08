"""Store attempts and select the next action from the fixed triage rules."""

from .dag import backtrack_prerequisites
from .db import utc_now
from .scheduler import rating_for_attempt, review_concept


def _is_independent_pass(score, hint_tier_used):
    return score >= 2 and hint_tier_used < 2


def _next_action(conn, concept_id, score, error_type, round_in_question, ema, now, suggest_micro_rest, hint_tier_used=0):
    independent_pass = _is_independent_pass(score, hint_tier_used)
    fallback = "DIAGNOSE_CONCEPT_GAP" if error_type == "concept_gap" else "RETRY_WITH_HINT"
    if not independent_pass and round_in_question >= 3:
        scaffolds = conn.execute(
            """SELECT card_id, scaffold_step FROM cards WHERE concept_id = ? AND qa_passed = 1
               AND ((card_type = 'worked_example' AND scaffold_step = 1)
                    OR (card_type = 'fill_step' AND scaffold_step = 2))
               ORDER BY scaffold_step, card_id""",
            (concept_id,),
        )
        choices = {}
        for row in scaffolds:
            choices.setdefault(row["scaffold_step"], row["card_id"])
        return "CIRCUIT_BREAK_SCAFFOLD", {
            "steps": [
                {"scaffold_step": 1, "card_type": "worked_example", "card_id": choices.get(1)},
                {"scaffold_step": 2, "card_type": "fill_step", "card_id": choices.get(2)},
            ],
        }

    recent = conn.execute(
        """SELECT score FROM attempts WHERE concept_id = ? AND is_simulated = 0
           ORDER BY attempt_id DESC LIMIT 2""",
        (concept_id,),
    )
    if error_type == "prereq_forgotten" or int(score <= 1) + sum(row["score"] <= 1 for row in recent) >= 2:
        backtrack = backtrack_prerequisites(conn, concept_id, now=now)
        return ("BACKTRACK_PREREQ", backtrack) if backtrack["weak_prerequisite_id"] is not None else (fallback, {})
    if error_type == "misconception":
        return "TARGET_MISCONCEPTION", {}
    if error_type == "transfer_blocked":
        return "FADING_STEP_2_FILL", {}
    if error_type in ("careless", "misread"):
        return "VERIFY_WITH_VARIANT", {}
    if independent_pass and ema >= 1.2:
        return "CALIBRATE_JOL_PROBE", {"jol_bias_ema": ema}

    if score < 2:
        return fallback, {}
    if not independent_pass:
        return "VERIFY_WITH_VARIANT", {}
    return "ADVANCE_OR_SPACE", {"suggest_micro_rest": suggest_micro_rest}


def _misconception_link(conn, concept, card, error_type, details, misconception_id, excerpt, simulated, timestamp):
    details = details or {}
    details_id = details.get("misconception_id")
    if details_id and misconception_id and details_id != misconception_id:
        raise ValueError("misconception IDs must agree")
    misconception_id = misconception_id or details_id

    if error_type == "misconception" and not simulated:
        explicit_id = bool(misconception_id)
        misconception_id = misconception_id or f"concept:{concept['concept_id']}"
        conn.execute(
            """INSERT INTO misconceptions (misconception_id, title, pattern, correction, scope,
                                           last_seen_at, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(misconception_id) DO UPDATE SET occurrence_count = occurrence_count + 1,
                   last_seen_at = excluded.last_seen_at, status = 'active', resolved_at = NULL""",
            (misconception_id, details.get("title") or concept["title"], details.get("pattern") or excerpt,
             details.get("correction") or (card["answer"] if card else concept["summary"]),
             details.get("scope") or ("cross_subject" if explicit_id else "subject_specific"),
             timestamp, timestamp),
        )
        return misconception_id
    if misconception_id and conn.execute(
        "SELECT 1 FROM misconceptions WHERE misconception_id = ?", (misconception_id,)
    ).fetchone():
        return misconception_id
    return None


def record_attempt(
    conn, concept_id, session_id, mode, score, card_id=None, jol_confidence=None,
    hint_tier_used=0, error_type="none", misconception_id=None, user_answer_excerpt="",
    is_simulated=False, misconception=None, *, now=None,
):
    session_id = session_id.strip()
    if not session_id:
        raise ValueError("session_id must be nonempty")
    if jol_confidence is not None and not 1 <= jol_confidence <= 5:
        raise ValueError("jol_confidence must be between 1 and 5")
    now = utc_now(now)
    timestamp = now.isoformat()
    rating_for_attempt(score, hint_tier_used)
    concept = conn.execute("SELECT * FROM concepts WHERE concept_id = ?", (concept_id,)).fetchone()
    if concept is None:
        raise ValueError(f"Unknown concept_id {concept_id!r}")
    card = None
    if card_id:
        card = conn.execute("SELECT * FROM cards WHERE card_id = ?", (card_id,)).fetchone()
        if card is None or card["concept_id"] != concept_id:
            raise ValueError(f"Card {card_id!r} does not belong to concept {concept_id!r}")
    else:
        card_id = None

    round_in_question = 1
    suggest_micro_rest = False
    review = {}
    if is_simulated:
        action, payload = "SIMULATION_LOGGED", {}
    else:
        recent = conn.execute(
            """SELECT score, hint_tier_used FROM attempts WHERE session_id = ? AND is_simulated = 0
               AND concept_id = ? AND card_id IS ? ORDER BY attempt_id DESC""",
            (session_id, concept_id, card_id),
        )
        for row in recent:
            if _is_independent_pass(row["score"], row["hint_tier_used"]):
                break
            round_in_question += 1
        review = review_concept(conn, concept, score, hint_tier_used, jol_confidence, now=now)
        count = conn.execute(
            "SELECT count(*) FROM attempts WHERE session_id = ? AND is_simulated = 0", (session_id,)
        ).fetchone()[0] + 1
        suggest_micro_rest = count % 5 == 0
        action, payload = _next_action(
            conn, concept_id, score, error_type, round_in_question, review["jol_bias_ema"], now, suggest_micro_rest,
            hint_tier_used=hint_tier_used,
        )

    linked_id = _misconception_link(
        conn, concept, card, error_type, misconception, misconception_id,
        user_answer_excerpt, is_simulated, timestamp,
    )
    if action == "TARGET_MISCONCEPTION":
        payload["misconception_id"] = linked_id
    attempt = conn.execute(
        """INSERT INTO attempts (concept_id, card_id, session_id, mode, score, jol_confidence,
               hint_tier_used, error_type, misconception_id, user_answer_excerpt, is_simulated,
               round_in_question, triage_action, created_at, review_log_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (concept_id, card_id, session_id, mode, score, jol_confidence, hint_tier_used, error_type,
         linked_id, user_answer_excerpt, int(is_simulated), round_in_question, action, timestamp, review.get("review_log_json")),
    )
    return {
        "attempt_id": attempt.lastrowid, "concept_id": concept_id, "is_simulated": is_simulated,
        "round_in_question": round_in_question, "triage_action": action, "payload": payload,
        "misconception_id": linked_id, "suggest_micro_rest": suggest_micro_rest, **review,
    }


def resolve_misconception(conn, misconception_id, status="resolved", resolution_note="", *, now=None) -> dict:
    if status not in ("resolved", "active"):
        raise ValueError("status must be 'resolved' or 'active'")
    timestamp = utc_now(now).isoformat()
    row = conn.execute(
        """UPDATE misconceptions SET status = ?, last_seen_at = ?, resolved_at = ?,
               resolution_note = COALESCE(NULLIF(?, ''), resolution_note)
           WHERE misconception_id = ? RETURNING *""",
        (status, timestamp, timestamp if status == "resolved" else None, resolution_note, misconception_id),
    ).fetchone()
    if row is None:
        raise ValueError(f"Unknown misconception_id {misconception_id!r}")
    return dict(row)
