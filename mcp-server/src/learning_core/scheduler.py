"""FSRS-6 review state, overnight mastery, and session queues."""

import json
import math
from collections import defaultdict, deque
from datetime import datetime, timedelta

from fsrs import Card, Rating, Scheduler, State

from .db import json_text, utc_now

SCHEDULER = Scheduler()
SCORE_CONFIDENCE = (1.0, 2.3, 3.7, 5.0)
DEFAULT_MIX = {"due": 0.5, "confusable": 0.3, "new": 0.2}


def new_card_snapshot(now):
    return json_text(Card(due=now).to_dict())


def retrievability(concept, *, now=None):
    card = Card.from_dict(json.loads(concept["fsrs_card_json"]))
    return SCHEDULER.get_card_retrievability(card, current_datetime=utc_now(now))


def rating_for_attempt(score, hint_tier_used):
    if not 0 <= score <= 3 or not 0 <= hint_tier_used <= 3:
        raise ValueError("score and hint_tier_used must be between 0 and 3")
    if hint_tier_used >= 2 or score == 0:
        return Rating.Again
    if hint_tier_used == 1:
        return Rating.Hard
    return Rating(score + 1)


def review_concept(conn, concept, score, hint_tier_used, jol_confidence, *, now=None):
    now = utc_now(now)
    timestamp = now.isoformat()
    concept_id = concept["concept_id"]
    rating = rating_for_attempt(score, hint_tier_used)
    card = Card.from_dict(json.loads(concept["fsrs_card_json"]))
    lapsed = card.state == State.Review and rating == Rating.Again
    card, review_log = SCHEDULER.review_card(card, rating, review_datetime=now)
    reps = concept["reps"] + 1
    lapses = concept["lapses"] + int(lapsed)
    unassisted_pass = score >= 2 and hint_tier_used == 0
    first_pass_at = concept["first_pass_at"]
    if unassisted_pass and first_pass_at is None:
        first_pass_at = timestamp
    mastered = (
        unassisted_pass and rating != Rating.Again and reps >= 2 and
        now - datetime.fromisoformat(first_pass_at) >= timedelta(hours=12)
    )
    failed = score <= 1 or rating == Rating.Again
    recent = conn.execute(
        """SELECT score, hint_tier_used FROM attempts WHERE concept_id = ? AND is_simulated = 0
           ORDER BY attempt_id DESC LIMIT 2""",
        (concept_id,),
    )
    recent_failure = failed and any(row["score"] <= 1 or row["hint_tier_used"] >= 2 for row in recent)
    if mastered or (not failed and concept["mastery_state"] == "mastered"):
        mastery = "mastered"
    elif failed and (concept["mastery_state"] == "mastered" or lapsed or recent_failure):
        mastery = "fragile"
    else:
        mastery = "learning"

    ema = concept["jol_bias_ema"]
    if jol_confidence is not None:
        if not 1 <= jol_confidence <= 5:
            raise ValueError("jol_confidence must be between 1 and 5")
        delta = jol_confidence - SCORE_CONFIDENCE[score]
        has_jol = conn.execute(
            """SELECT 1 FROM attempts WHERE concept_id = ? AND is_simulated = 0
               AND jol_confidence IS NOT NULL LIMIT 1""",
            (concept_id,),
        ).fetchone()
        ema = 0.7 * ema + 0.3 * delta if has_jol else delta

    due = card.due.isoformat()
    conn.execute(
        """UPDATE concepts SET fsrs_card_json = ?, fsrs_state = ?, fsrs_stability = ?,
               fsrs_difficulty = ?, fsrs_due = ?, fsrs_last_review = ?, reps = ?, lapses = ?,
               mastery_state = ?, first_pass_at = ?, jol_bias_ema = ?, updated_at = ?
           WHERE concept_id = ?""",
        (json_text(card.to_dict()), int(card.state), card.stability or 0.0, card.difficulty or 0.0,
         due, card.last_review.isoformat(), reps, lapses, mastery, first_pass_at, ema, timestamp,
         concept_id),
    )
    return {
        "rating": int(rating), "rating_name": rating.name, "reps": reps, "lapses": lapses,
        "mastery_state": mastery, "first_pass_at": first_pass_at, "jol_bias_ema": ema,
        "fsrs_due": due, "review_log_json": json_text(review_log.to_dict()),
        "retrievability": SCHEDULER.get_card_retrievability(card, current_datetime=now),
    }


def _card_preview(row):
    options = [
        {name: option[name] for name in ("option_id", "text") if name in option}
        for option in json.loads(row["options_json"]) if isinstance(option, dict)
    ]
    return {
        "card_id": row["card_id"], "card_type": row["card_type"], "scaffold_step": row["scaffold_step"],
        "prompt": row["prompt"], "options": options,
    }


def _select_card(concept, choices, last_card_id, *, card_last_attempts=None, avoid_card_type=None):
    steps = {
        "fragile": (1, 2, 3, 4),
        "new": (2, 1, 3, 4),
        "learning": (3, 4, 2, 1),
        "mastered": (3, 4, 2, 1),
    }[concept["mastery_state"]]
    attempts = card_last_attempts or {}
    return min(choices, key=lambda card: (
        card["card_id"] == last_card_id, card["card_type"] == avoid_card_type,
        steps.index(card["scaffold_step"]), attempts.get(card["card_id"], 0), card["card_id"],
    ), default=None)


def get_interleaved_queue(conn, subject_id=None, limit=10, mix=None, *, now=None):
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    now = utc_now(now)
    weights = DEFAULT_MIX.copy() if mix is None else {key: mix.get(key, 0.0) for key in DEFAULT_MIX}
    if any(not math.isfinite(weight) or not 0 <= weight <= 1 for weight in weights.values()) or not any(weights.values()):
        raise ValueError("mix weights must be between 0 and 1 with at least one positive weight")

    concepts = {row["concept_id"]: row for row in conn.execute(
        "SELECT c.* FROM concepts c JOIN subjects s USING (subject_id) ORDER BY c.concept_id"
    )}
    recalls = {key: retrievability(row, now=now) for key, row in concepts.items()}
    prereqs, confusables = defaultdict(list), defaultdict(set)
    for edge in conn.execute("SELECT * FROM concept_edges"):
        source, target = edge["from_concept_id"], edge["to_concept_id"]
        if source not in concepts or target not in concepts:
            continue
        if edge["relation_type"] == "prerequisite":
            prereqs[target].append(source)
        elif source != target:
            confusables[source].add(target)
            confusables[target].add(source)

    def priority(key):
        return (-concepts[key]["exam_weight"], recalls[key], concepts[key]["fsrs_due"], key)

    in_scope = [key for key, row in concepts.items() if subject_id is None or row["subject_id"] == subject_id]
    ready_new = [
        key for key in in_scope if concepts[key]["mastery_state"] == "new" and
        all(concepts[parent]["mastery_state"] not in ("new", "fragile") and recalls[parent] >= 0.80
            for parent in prereqs[key])
    ]
    reviewed = [key for key in in_scope if concepts[key]["mastery_state"] != "new"]
    due = sorted(
        (key for key in reviewed if datetime.fromisoformat(concepts[key]["fsrs_due"]) <= now or recalls[key] < 0.85),
        key=priority,
    )
    eligible = set(reviewed) | set(ready_new)
    # Prefer contrasts with today's reviews, then pairs among other eligible concepts.
    variants = {}
    for anchor in dict.fromkeys([*due, *sorted(eligible, key=priority)]):
        for neighbor in sorted(confusables[anchor] & eligible, key=priority):
            variants.setdefault(neighbor, anchor)
    shared = set(due) | set(ready_new)
    variant_order = sorted(variants, key=lambda key: key in shared)

    last_attempts: dict[str, dict[str, int]] = defaultdict(dict)
    for row in conn.execute(
        """SELECT a.concept_id, a.card_id, MAX(a.attempt_id) AS last_attempt_id
           FROM attempts a JOIN concepts c USING (concept_id)
           WHERE a.is_simulated = 0 AND a.card_id IS NOT NULL"""
        + (" AND c.subject_id = ?" if subject_id is not None else "")
        + " GROUP BY a.concept_id, a.card_id",
        () if subject_id is None else (subject_id,),
    ):
        last_attempts[row["concept_id"]][row["card_id"]] = row["last_attempt_id"]
    last_cards = {
        cid: max(card_map, key=card_map.__getitem__)
        for cid, card_map in last_attempts.items()
    }
    cards = defaultdict(list)
    for row in conn.execute("SELECT * FROM cards WHERE qa_passed = 1"):
        if row["concept_id"] in eligible:
            cards[row["concept_id"]].append(row)
    pools = {
        "due": deque(due), "confusable": deque(variant_order), "new": deque(sorted(ready_new, key=priority)),
    }
    credits = dict.fromkeys(weights, 0.0)
    used, items, selected = set(), [], {}
    while len(items) < limit:
        active = []
        for category, pool in pools.items():
            while pool and pool[0] in used:
                pool.popleft()
            if pool and weights[category] > 0:
                active.append(category)
                credits[category] += weights[category]
        if not active:
            break
        category = max(active, key=credits.__getitem__)
        credits[category] -= sum(weights[key] for key in active)
        concept_id = pools[category].popleft()
        used.add(concept_id)
        concept = concepts[concept_id]
        avoid_type = None
        item = {
            "concept_id": concept_id, "subject_id": concept["subject_id"], "title": concept["title"],
            "category": category, "exam_weight": concept["exam_weight"], "retrievability": recalls[concept_id],
        }
        if category == "confusable":
            anchor = variants[concept_id]
            item["confusable_with"] = anchor
            anchor_card = selected[anchor] if anchor in selected else _select_card(
                concepts[anchor], cards[anchor], last_cards.get(anchor),
                card_last_attempts=last_attempts.get(anchor),
            )
            if anchor_card is not None:
                avoid_type = anchor_card["card_type"]
        card = _select_card(
            concept, cards[concept_id], last_cards.get(concept_id),
            card_last_attempts=last_attempts.get(concept_id), avoid_card_type=avoid_type,
        )
        selected[concept_id] = card
        item["card"] = _card_preview(card) if card is not None else None
        items.append(item)
    return {"items": items, "mix": weights}


def get_mastery_report(conn, subject_id=None, *, now=None):
    now = utc_now(now)
    scope = "" if subject_id is None else " WHERE subject_id = ?"
    args = () if subject_id is None else (subject_id,)
    subjects = [dict(row) for row in conn.execute(
        f"SELECT subject_id, title, goal FROM subjects{scope} ORDER BY subject_id", args,
    )]
    concepts = conn.execute(f"SELECT * FROM concepts{scope} ORDER BY subject_id, concept_id", args)
    groups = {row["subject_id"]: {**row, "counts": dict.fromkeys(("new", "learning", "mastered", "fragile"), 0),
                                 "concepts": []} for row in subjects}
    jol_alerts, overnight_pending = [], []
    for row in concepts:
        group = groups.get(row["subject_id"])
        if group is None:
            continue
        group["counts"][row["mastery_state"]] += 1
        detail = {
            **{key: row[key] for key in ("concept_id", "title", "mastery_state", "exam_weight", "difficulty_tier",
                                        "first_pass_at", "fsrs_due", "reps", "lapses", "jol_bias_ema")},
            "retrievability": retrievability(row, now=now),
        }
        group["concepts"].append(detail)
        if row["jol_bias_ema"] >= 1.0:
            jol_alerts.append({"subject_id": row["subject_id"], **detail})
        if row["mastery_state"] == "learning" and row["first_pass_at"] is not None:
            overnight_pending.append({
                "subject_id": row["subject_id"], **detail,
                "earliest_retest_at": (datetime.fromisoformat(row["first_pass_at"]) + timedelta(hours=12)).isoformat(),
            })
    ledger_scope = "" if subject_id is None else """
        AND EXISTS (SELECT 1 FROM attempts a JOIN concepts c USING (concept_id)
                    WHERE a.misconception_id = m.misconception_id AND a.is_simulated = 0 AND c.subject_id = ?)
    """
    ledger = conn.execute(
        f"""SELECT m.* FROM misconceptions m WHERE m.status = 'active' {ledger_scope}
            ORDER BY m.occurrence_count DESC, m.last_seen_at DESC, m.misconception_id LIMIT 10""",
        args,
    )
    return {
        "subjects": list(groups.values()), "as_of": now.isoformat(),
        "top_misconceptions": [dict(row) for row in ledger],
        "jol_overconfidence_alerts": jol_alerts, "overnight_pending_concepts": overnight_pending,
    }
