"""Deterministic state, card reveals, and quick drills for Learning Studio."""

import json
from collections import defaultdict
from datetime import datetime

from . import dag, scheduler, triage
from .db import utc_now
from .graph_layout import order_layers_barycenter, topological_layers, transitive_reduction
from .lectures import _scan_lectures, _subjects as _lecture_subjects
from .obsidian_sync import RESOURCE_DIR, _project_maps, _tracked_paths, _vault_root, _vault_target
from .sources import list_sources

VIEWS = ("today", "dag", "analytics", "mistakes", "lectures")
MASTERY_STATES = ("new", "learning", "mastered", "fragile")
ROADMAP_NAME = "00_路线与必读清单.md"
ROADMAP_LIMIT = 64 * 1024


def _validate_scope(conn, subject_id, view):
    if view not in VIEWS:
        raise ValueError(f"Unknown Studio view {view!r}")
    if subject_id is not None and not conn.execute(
        "SELECT 1 FROM subjects WHERE subject_id = ?", (subject_id,),
    ).fetchone():
        raise ValueError(f"Unknown subject_id {subject_id!r}")


def _card(conn, card_id):
    card = conn.execute("SELECT * FROM cards WHERE card_id = ?", (card_id,)).fetchone()
    if card is None:
        raise ValueError(f"Unknown card_id {card_id!r}")
    return card


def _solution(card):
    return {key: card[key] for key in ("answer", "rubric", "source_quote")}


def _options(options_json):
    raw_items = [option for option in json.loads(options_json) if isinstance(option, dict)]
    explicit = {
        str(option["option_id"]).strip()
        for option in raw_items
        if option.get("option_id") is not None and str(option["option_id"]).strip()
    }
    used = set()
    for idx, option in enumerate(raw_items):
        raw_id = str(option.get("option_id") or "").strip()
        if raw_id:
            candidate = raw_id
            suffix = 1
            while candidate in used:
                candidate = f"{raw_id}_{suffix}"
                suffix += 1
        else:
            candidate = f"opt_{idx}"
            suffix = 1
            while candidate in used or candidate in explicit:
                candidate = f"opt_{idx}_{suffix}"
                suffix += 1
        used.add(candidate)
        yield {"option_id": candidate, "text": str(option.get("text") or "")}, option


def _subjects(conn, concepts, recalls, now):
    groups = {
        row["subject_id"]: {**dict(row), "concept_count": 0, "due_count": 0,
                            "counts": dict.fromkeys(MASTERY_STATES, 0)}
        for row in conn.execute("SELECT subject_id, title, goal, folder_name FROM subjects ORDER BY subject_id")
    }
    for key, concept in concepts.items():
        group = groups.get(concept["subject_id"])
        if group is None:
            continue
        state = concept["mastery_state"]
        group["concept_count"] += 1
        group["counts"][state] += 1
        if state != "new" and (datetime.fromisoformat(concept["fsrs_due"]) <= now or recalls[key] < 0.85):
            group["due_count"] += 1
    return list(groups.values())


def _queue(conn, subject_id, concepts, now):
    items = scheduler.get_interleaved_queue(conn, subject_id=subject_id, limit=20, now=now)["items"]
    for item in items:
        concept = concepts[item["concept_id"]]
        item.update({key: concept[key] for key in ("mastery_state", "fsrs_due", "jol_bias_ema", "summary")})
        if card := item["card"]:
            row = _card(conn, card["card_id"])
            item["card"] = {
                **{key: card[key] for key in ("card_id", "card_type", "scaffold_step", "prompt")},
                "options": [preview for preview, _ in _options(row["options_json"])],
            }
    return items


def _subject_graph(conn, subjects_list):
    subjects = {subject["subject_id"]: subject for subject in subjects_list}
    concept_ids = {row[0] for row in conn.execute("SELECT concept_id FROM concepts")}
    neighbors = {key: {"prerequisites": [], "dependents": [], "related": []} for key in subjects}
    prerequisite_edges, edges = [], []
    for relation in dag.subject_relations(conn):
        source, target = relation["from_subject_id"], relation["to_subject_id"]
        if source not in subjects or target not in subjects:
            continue
        links = [link for link in relation["concept_links"]
                 if link["from_concept_id"] in concept_ids and link["to_concept_id"] in concept_ids]
        if not links and not relation["is_explicit"]:
            continue
        fields = ("relation_type", "note", "is_explicit")
        edges.append({"from": source, "to": target, **{key: relation[key] for key in fields},
                      "concept_link_count": len(links), "concept_links": links})
        if relation["relation_type"] == "prerequisite":
            prerequisite_edges.append((source, target))
            neighbors[source]["dependents"].append(target)
            neighbors[target]["prerequisites"].append(source)
        else:
            neighbors[source]["related"].append(target)
            neighbors[target]["related"].append(source)
    layers = topological_layers(subjects, prerequisite_edges)
    rows = order_layers_barycenter(subjects, layers, prerequisite_edges)
    fields = ("subject_id", "title", "goal", "concept_count", "due_count", "counts")
    return {
        "nodes": [
            {**{field: subjects[key][field] for field in fields}, **neighbors[key],
             "layer": layers[key], "row": rows[key]}
            for key in sorted(subjects, key=lambda key: (layers[key], rows[key]))
        ],
        "edges": edges,
    }


def _graph(conn, subject_id, concepts, recalls, prerequisite_edges, lectures, subject_titles):
    valid = {key for key, row in concepts.items() if row["subject_id"] in subject_titles}
    scope = {key for key in valid if subject_id is None or concepts[key]["subject_id"] == subject_id}
    prerequisite_edges = [(source, target) for source, target in prerequisite_edges if source in valid and target in valid]
    confusable_edges = [(source, target) for source, target in conn.execute(
        """SELECT DISTINCT min(from_concept_id, to_concept_id), max(from_concept_id, to_concept_id)
           FROM concept_edges WHERE relation_type = 'confusable' AND from_concept_id <> to_concept_id
           ORDER BY 1, 2"""
    ) if source in valid and target in valid]
    external = {}
    if subject_id is not None:
        for source, target in confusable_edges:
            if source in scope and target not in scope:
                external[target] = "confusable"
            elif target in scope and source not in scope:
                external[source] = "confusable"
        external.update((target, "dependent") for source, target in prerequisite_edges
                        if source in scope and target not in scope)
        external.update((source, "prereq") for source, target in prerequisite_edges
                        if target in scope and source not in scope)
    graph_ids = scope | external.keys()
    layers = topological_layers(graph_ids, prerequisite_edges)
    reduced, transitive = transitive_reduction(graph_ids, prerequisite_edges)
    rows = order_layers_barycenter(graph_ids, layers, reduced)
    lecture_refs = defaultdict(list)
    for lecture in lectures:
        reference = {key: lecture[key] for key in ("lecture_id", "subject_id", "title")}
        for key in lecture["concept_ids"]:
            lecture_refs[key].append(reference)
    parents, dependents, confusables = defaultdict(list), defaultdict(list), defaultdict(list)
    edges = []
    for source, target in prerequisite_edges:
        if source in graph_ids and target in graph_ids:
            parents[target].append(source)
            dependents[source].append(target)
            edges.append({"from": source, "to": target, "relation_type": "prerequisite",
                          "is_transitive": (source, target) in transitive})

    for source, target in confusable_edges:
        if source in graph_ids and target in graph_ids:
            confusables[source].append(target)
            confusables[target].append(source)
            edges.append({"from": source, "to": target, "relation_type": "confusable", "is_transitive": False})

    card_counts, primary_cards = defaultdict(int), {}
    for concept_id, card_id, qa_passed in conn.execute(
        "SELECT concept_id, card_id, qa_passed FROM cards ORDER BY scaffold_step DESC, card_id"
    ):
        card_counts[concept_id] += 1
        if qa_passed:
            primary_cards.setdefault(concept_id, card_id)

    fields = ("concept_id", "subject_id", "title", "summary", "mastery_state", "exam_weight",
              "difficulty_tier", "fsrs_due", "jol_bias_ema", "reps", "lapses")
    return {
        "nodes": [
            {**{field: concepts[key][field] for field in fields},
             "subject_title": subject_titles[concepts[key]["subject_id"]], "external_role": external.get(key),
             "retrievability": recalls[key], "layer": layers[key], "row": rows[key], "is_external": key not in scope,
             "lecture_ids": list(dict.fromkeys(lecture["lecture_id"] for lecture in lecture_refs[key])),
             "lecture_refs": lecture_refs[key],
             "prerequisites": parents[key], "dependents": dependents[key], "confusables": confusables[key],
             "card_count": card_counts[key], "primary_card_id": primary_cards.get(key)}
            for key in sorted(graph_ids, key=lambda key: (layers[key], rows[key]))
        ],
        "edges": edges,
    }


def _insight(row):
    return {field: row[field] for field in (
        "concept_id", "subject_id", "title", "retrievability", "jol_bias_ema", "fsrs_due",
    )}


def _analytics(conn, report, now):
    groups = report["subjects"]
    totals = {state: sum(group["counts"][state] for group in groups) for state in MASTERY_STATES}
    reviewed = [
        {"subject_id": group["subject_id"], **row}
        for group in groups for row in group["concepts"] if row["reps"] > 0
    ]
    recorded_jol = {row[0] for row in conn.execute(
        """SELECT DISTINCT concept_id FROM attempts WHERE is_simulated = 0 AND jol_confidence IS NOT NULL"""
    )}
    jol_series = [row for row in reviewed if row["jol_bias_ema"] != 0 or row["concept_id"] in recorded_jol]
    return {
        "as_of": report["as_of"],
        "totals": {**totals, "total": sum(totals.values())},
        "at_risk": [_insight(row) for row in sorted(reviewed, key=lambda row: row["retrievability"])
                    if row["retrievability"] < 0.85],
        "jol_alerts": [_insight(row) for row in report["jol_overconfidence_alerts"]],
        "jol_series": [_insight(row) for row in sorted(jol_series, key=lambda row: -abs(row["jol_bias_ema"]))[:15]],
        "overnight_pending": [
            {**_insight(row), "earliest_retest_at": row["earliest_retest_at"],
             "hours_remaining": round(max(0, (retest - now).total_seconds()) / 3600, 1),
             "ready_for_retest": retest <= now}
            for row in report["overnight_pending_concepts"]
            for retest in (datetime.fromisoformat(row["earliest_retest_at"]),)
        ],
        "subjects_breakdown": [
            {key: group[key] for key in ("subject_id", "title", "counts")} for group in groups
        ],
    }


def _mistakes(conn, subject_id, concepts, prerequisite_edges):
    parents = defaultdict(list)
    for source, target in prerequisite_edges:
        if source in concepts and target in concepts:
            parents[target].append({"concept_id": source, "title": concepts[source]["title"]})
    scope = "" if subject_id is None else "AND c.subject_id = ?"
    attempts = conn.execute(
        f"""SELECT a.attempt_id, a.concept_id, c.title AS concept_title, c.subject_id, a.card_id,
                   k.prompt, a.user_answer_excerpt, a.error_type, a.jol_confidence, a.hint_tier_used,
                   a.score, coalesce(nullif(m.correction, ''), nullif(k.answer, ''), c.summary) AS correction,
                   k.answer, a.created_at
            FROM attempts a JOIN concepts c USING (concept_id) LEFT JOIN cards k USING (card_id)
            LEFT JOIN misconceptions m USING (misconception_id)
            WHERE a.is_simulated = 0 AND (a.score < 2 OR a.hint_tier_used >= 2) {scope}
            ORDER BY a.attempt_id DESC LIMIT 30""",
        () if subject_id is None else (subject_id,),
    )
    return [{**dict(row), "prerequisites": parents[row["concept_id"]]} for row in attempts]


def _misconceptions(conn, subject_id):
    scope = "" if subject_id is None else """
        AND EXISTS (SELECT 1 FROM attempts a JOIN concepts c USING (concept_id)
                    WHERE a.misconception_id = m.misconception_id AND a.is_simulated = 0 AND c.subject_id = ?)
    """
    return [dict(row) for row in conn.execute(
        f"""SELECT misconception_id, title, pattern, correction, scope, occurrence_count, last_seen_at
            FROM misconceptions m WHERE m.status = 'active' {scope}
            ORDER BY occurrence_count DESC, last_seen_at DESC, misconception_id LIMIT 15""",
        () if subject_id is None else (subject_id,),
    )]


def get_launch_state(conn, subject_id=None, view="today", *, default_launch=False, now=None) -> dict:
    """Compact, solution-free launch payload safe for model-visible open_learning_studio."""
    _validate_scope(conn, subject_id, view)
    now = utc_now(now)
    report = scheduler.get_mastery_report(conn, subject_id=subject_id, now=now)
    concepts = {row["concept_id"]: row for row in conn.execute(
        """SELECT concept_id, subject_id, title, summary, mastery_state, exam_weight, difficulty_tier,
                  fsrs_card_json, fsrs_due, jol_bias_ema, reps, lapses FROM concepts ORDER BY concept_id"""
    )}
    recalls = {row["concept_id"]: row["retrievability"] for group in report["subjects"] for row in group["concepts"]}
    for key in concepts.keys() - recalls.keys():
        recalls[key] = scheduler.retrievability(concepts[key], now=now)
    totals = {
        state: sum(group["counts"][state] for group in report["subjects"])
        for state in MASTERY_STATES
    }
    return {
        "launch_only": True,
        "default_launch": bool(default_launch),
        "active_subject_id": subject_id,
        "view": view,
        "as_of": report["as_of"],
        "subjects": _subjects(conn, concepts, recalls, now),
        "queue": _queue(conn, subject_id, concepts, now),
        "totals": {**totals, "total": sum(totals.values())},
    }


def _roadmaps(root, subjects_list, maps, subject_id=None):
    items = []
    for subject in subjects_list:
        owner = subject["subject_id"]
        if subject_id is not None and owner != subject_id:
            continue
        project_map = maps.get(owner)
        if project_map is None:
            continue
        relative = project_map.parent / RESOURCE_DIR / ROADMAP_NAME
        try:
            path = _vault_target(root, relative)
            if not path.is_file():
                continue
            with path.open("rb") as file:
                raw = file.read(ROADMAP_LIMIT + 1)
        except (OSError, ValueError):
            continue
        truncated = len(raw) > ROADMAP_LIMIT
        if truncated:
            cut = ROADMAP_LIMIT
            # Trim back over any trailing UTF-8 continuation bytes so multibyte chars are never split.
            while cut > 0 and (raw[cut] & 0xC0) == 0x80:
                cut -= 1
            raw = raw[:cut]
        text = raw.decode("utf-8-sig", errors="replace")
        title = "路线与必读清单"
        lines = text.splitlines()
        start_idx = 0
        if lines and lines[0].strip() == "---":
            for idx in range(1, len(lines)):
                if lines[idx].strip() in ("---", "..."):
                    start_idx = idx + 1
                    break
        in_fence = None
        for line in lines[start_idx:]:
            stripped = line.strip()
            if stripped.startswith(("```", "~~~")):
                marker = stripped[:3]
                if in_fence is None:
                    in_fence = marker
                elif in_fence == marker:
                    in_fence = None
                continue
            if in_fence is None and stripped.startswith("# "):
                heading = stripped[2:].strip()
                if heading:
                    title = heading
                break
        items.append({
            "subject_id": owner,
            "subject_name": subject["title"],
            "title": title,
            "vault_relative_path": relative.as_posix(),
            "file_uri": path.as_uri(),
            "content": text,
            "truncated": truncated,
        })
    return items


def get_studio_state(conn, subject_id=None, view="today", *, now=None) -> dict:
    _validate_scope(conn, subject_id, view)
    now = utc_now(now)
    report = scheduler.get_mastery_report(conn, subject_id=subject_id, now=now)
    concepts = {row["concept_id"]: row for row in conn.execute(
        """SELECT concept_id, subject_id, title, summary, mastery_state, exam_weight, difficulty_tier,
                  fsrs_card_json, fsrs_due, jol_bias_ema, reps, lapses FROM concepts ORDER BY concept_id"""
    )}
    recalls = {row["concept_id"]: row["retrievability"] for group in report["subjects"] for row in group["concepts"]}
    for key in concepts.keys() - recalls.keys():
        recalls[key] = scheduler.retrievability(concepts[key], now=now)
    prerequisite_edges = dag.prerequisite_edges(conn)
    subjects = _lecture_subjects(conn)
    maps = _project_maps(subjects, _tracked_paths(conn))
    root = _vault_root()
    lectures = [
        {**lecture.summary, "related_lecture_ids": lecture.declared_related_ids}
        for lecture in _scan_lectures(root, subjects, maps)
    ]
    subjects_list = _subjects(conn, concepts, recalls, now)
    return {
        "active_subject_id": subject_id, "view": view, "as_of": report["as_of"],
        "subjects": subjects_list,
        "queue": _queue(conn, subject_id, concepts, now),
        "dag": _graph(conn, subject_id, concepts, recalls, prerequisite_edges, lectures,
                      {subject["subject_id"]: subject["title"] for subject in subjects_list}),
        "subject_graph": _subject_graph(conn, subjects_list),
        "lectures": [lecture for lecture in lectures if subject_id is None or lecture["subject_id"] == subject_id],
        "roadmaps": _roadmaps(root, subjects_list, maps, subject_id),
        "sources": list_sources(conn, subject_id),
        "analytics": _analytics(conn, report, now),
        "mistakes": _mistakes(conn, subject_id, concepts, prerequisite_edges),
        "misconceptions": _misconceptions(conn, subject_id),
    }


def reveal_card(conn, card_id) -> dict:
    card = _card(conn, card_id)
    return {
        **{key: card[key] for key in ("card_id", "concept_id", "card_type", "prompt")},
        **_solution(card), "options_count": len(json.loads(card["options_json"])),
    }


def submit_quick_drill(
    conn, concept_id, card_id, session_id, selected_option_id=None, self_score=None,
    jol_confidence=None, subject_id=None, view="today", *, now=None,
) -> dict:
    _validate_scope(conn, subject_id, view)
    card = _card(conn, card_id)
    if card["concept_id"] != concept_id:
        raise ValueError(f"Card {card_id!r} does not belong to concept {concept_id!r}")
    if (selected_option_id is None) == (self_score is None):
        raise ValueError("Provide exactly one of selected_option_id or self_score")
    now = utc_now(now)
    correct_option = None
    misconception_tag = None
    details = {}

    if selected_option_id is not None:
        if card["card_type"] != "mcq":
            raise ValueError("Only MCQ cards accept selected_option_id")
        mode = "mcq"
        options = list(_options(card["options_json"]))
        choice = next(((preview, raw) for preview, raw in options if preview["option_id"] == selected_option_id), None)
        if choice is None:
            raise ValueError(f"Unknown selected_option_id {selected_option_id!r}")
        correct_option = next((preview for preview, raw in options if raw.get("is_correct") is True), None)
        if correct_option is None:
            raise ValueError(f"MCQ card {card_id!r} has no correct option")
        selected, raw = choice
        is_correct = raw.get("is_correct") is True
        score, error_type = (2, "none") if is_correct else (0, "misconception")
        details["user_answer_excerpt"] = selected["text"]
        if not is_correct and (tag := (raw.get("misconception_tag") or "").strip()):
            misconception_tag = tag
            details.update(
                misconception_id=tag,
                misconception={"misconception_id": tag, "title": tag, "pattern": selected["text"],
                               "correction": card["answer"] or correct_option["text"], "scope": "cross_subject"},
            )
    else:
        if card["card_type"] == "mcq":
            raise ValueError("MCQ cards require selected_option_id")
        if type(self_score) is not int or not 0 <= self_score <= 3:
            raise ValueError("self_score must be an integer from 0 to 3")
        mode = "self_score"
        score = self_score
        is_correct = score >= 2
        error_type = "none" if is_correct else "concept_gap"

    attempt = triage.record_attempt(
        conn, concept_id, session_id, mode="drill", score=score, card_id=card_id,
        jol_confidence=jol_confidence, error_type=error_type, now=now, **details,
    )
    return {
        "mode": mode, "is_correct": is_correct, "selected_option_id": selected_option_id,
        "correct_option_id": correct_option["option_id"] if correct_option else None,
        "correct_option_text": correct_option["text"] if correct_option else None,
        "misconception_tag": misconception_tag, **_solution(card), "attempt": attempt,
        "studio_state": get_studio_state(conn, subject_id=subject_id, view=view, now=now),
    }
