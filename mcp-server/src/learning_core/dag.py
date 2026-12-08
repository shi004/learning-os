"""Curriculum updates and deterministic prerequisite and diagnostic planning."""

from collections import defaultdict, deque
from heapq import heapify, heappop, heappush

from .db import json_text, utc_now
from .graph_layout import _adjacency, _sccs
from .scheduler import new_card_snapshot, retrievability


def validate_dag_acyclic(concept_ids, prerequisite_edges):
    """Return topological order or report an actual directed cycle."""
    incoming = {concept_id: set() for concept_id in concept_ids}
    outgoing = defaultdict(set)
    for source, target in prerequisite_edges:
        incoming[target].add(source)
        outgoing[source].add(target)
    ready = [concept_id for concept_id, parents in incoming.items() if not parents]
    heapify(ready)
    order = []
    while ready:
        source = heappop(ready)
        order.append(source)
        for target in outgoing[source]:
            incoming[target].remove(source)
            if not incoming[target]:
                heappush(ready, target)
    if len(order) != len(incoming):
        node = min(node for node, parents in incoming.items() if parents)
        walked, positions = [], {}
        while node not in positions:
            positions[node] = len(walked)
            walked.append(node)
            node = min(incoming[node])
        cycle = [node, *reversed(walked[positions[node] + 1:]), node]
        raise ValueError("Prerequisite cycle: " + " -> ".join(cycle))
    return order


def prerequisite_edges(conn):
    return [
        (row["from_concept_id"], row["to_concept_id"])
        for row in conn.execute(
            """SELECT from_concept_id, to_concept_id FROM concept_edges
               WHERE relation_type = 'prerequisite' ORDER BY from_concept_id, to_concept_id"""
        )
    ]


def _upsert_subject_edges(conn, subject_id, edges, replace, timestamp):
    subjects = {row[0] for row in conn.execute("SELECT subject_id FROM subjects")}
    if replace:
        conn.execute("DELETE FROM subject_edges WHERE from_subject_id = ? OR to_subject_id = ?",
                     (subject_id, subject_id))
    for edge in edges:
        source, target = edge["from_subject_id"], edge["to_subject_id"]
        relation = edge.get("relation_type", "prerequisite")
        note = edge.get("note", "")
        if source not in subjects or target not in subjects:
            raise ValueError(f"Unknown subject in edge {source!r} -> {target!r}")
        if source == target:
            raise ValueError("Subject edge endpoints must differ")
        if relation not in ("prerequisite", "related"):
            raise ValueError(f"Invalid subject relation_type {relation!r}")
        if not isinstance(note, str):
            raise ValueError("Subject edge note must be a string")
        if relation == "related":
            source, target = sorted((source, target))
        pair = conn.execute(
            """SELECT from_subject_id, to_subject_id, relation_type, note
               FROM subject_edges
               WHERE (from_subject_id, to_subject_id) IN ((?, ?), (?, ?))
               ORDER BY relation_type = 'prerequisite' DESC, from_subject_id, to_subject_id""",
            (source, target, target, source),
        ).fetchall()
        for old_source, old_target, old_relation, _ in pair:
            if (old_source, old_target, old_relation) != (source, target, relation):
                conn.execute(
                    "DELETE FROM subject_edges WHERE (from_subject_id, to_subject_id, relation_type) = (?, ?, ?)",
                    (old_source, old_target, old_relation),
                )
        if "note" not in edge:
            note = next((row["note"] for row in pair if tuple(row[:3]) == (source, target, relation)),
                        pair[0]["note"] if pair else "")
        conn.execute(
            """INSERT INTO subject_edges
                   (from_subject_id, to_subject_id, relation_type, note, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT DO UPDATE SET note = excluded.note, updated_at = excluded.updated_at""",
            (source, target, relation, note.strip(), timestamp, timestamp),
        )
    validate_dag_acyclic(subjects, conn.execute(
        "SELECT from_subject_id, to_subject_id FROM subject_edges WHERE relation_type = 'prerequisite'"
    ))


def subject_relations(conn) -> list[dict]:
    """Combine explicit subject relations with evidence from cross-subject concept edges."""
    explicit, links, directions = defaultdict(list), defaultdict(list), defaultdict(set)
    for source, target, relation, note in conn.execute(
        """SELECT e.from_subject_id, e.to_subject_id, e.relation_type, e.note FROM subject_edges e
           JOIN subjects s1 ON s1.subject_id = e.from_subject_id
           JOIN subjects s2 ON s2.subject_id = e.to_subject_id
           ORDER BY e.relation_type = 'prerequisite' DESC, e.from_subject_id, e.to_subject_id"""
    ):
        explicit[tuple(sorted((source, target)))].append((source, target, relation, note))
    confusable_pairs = set()
    for row in conn.execute(
        """SELECT c1.subject_id, c2.subject_id, e.from_concept_id, c1.title AS from_title,
                  e.to_concept_id, c2.title AS to_title, e.relation_type
           FROM concept_edges e JOIN concepts c1 ON c1.concept_id = e.from_concept_id
           JOIN concepts c2 ON c2.concept_id = e.to_concept_id
           JOIN subjects s1 ON s1.subject_id = c1.subject_id
           JOIN subjects s2 ON s2.subject_id = c2.subject_id
           WHERE c1.subject_id <> c2.subject_id
           ORDER BY e.from_concept_id, e.to_concept_id, e.relation_type"""
    ):
        source, target = row[:2]
        pair = tuple(sorted((source, target)))
        if row["relation_type"] == "prerequisite":
            directions[pair].add((source, target))
        else:
            concept_pair = tuple(sorted((row["from_concept_id"], row["to_concept_id"])))
            if concept_pair in confusable_pairs:
                continue
            confusable_pairs.add(concept_pair)
        links[pair].append({key: row[key] for key in row.keys()[2:]})

    relations = []
    for pair in explicit.keys() | links.keys():
        if edges := explicit.get(pair):
            source, target, relation, _ = edges[0]
            note = " · ".join(dict.fromkeys(edge[3].strip() for edge in edges if edge[3].strip()))
        elif len(directions[pair]) == 1:
            source, target = next(iter(directions[pair]))
            relation, note = "prerequisite", ""
        else:
            source, target = pair
            relation, note = "related", ""
        if relation == "related":
            source, target = pair
        relations.append({
            "from_subject_id": source, "to_subject_id": target, "relation_type": relation,
            "note": note, "is_explicit": pair in explicit,
            "concept_link_count": len(links[pair]), "concept_links": links[pair],
        })
    # Every inferred edge whose endpoints share an SCC participates in a cycle.
    subjects = {key for pair in explicit.keys() | links.keys() for key in pair}
    pairs = [(edge["from_subject_id"], edge["to_subject_id"]) for edge in relations
             if edge["relation_type"] == "prerequisite"]
    components, _ = _sccs(*_adjacency(subjects, pairs))
    for edge in relations:
        if edge["relation_type"] == "prerequisite" and not edge["is_explicit"]:
            source, target = edge["from_subject_id"], edge["to_subject_id"]
            if components[source] == components[target]:
                edge["from_subject_id"], edge["to_subject_id"] = sorted((source, target))
                edge["relation_type"] = "related"
    return sorted(relations, key=lambda edge: (edge["from_subject_id"], edge["to_subject_id"], edge["relation_type"]))


def upsert_curriculum_dag(
    conn, subject, concepts, edges=(), replace_edges=False, subject_edges=(), replace_subject_edges=False, *, now=None,
):
    now = utc_now(now)
    timestamp = now.isoformat()
    subject_id = subject["subject_id"]
    if not subject_id.strip() or not subject["title"].strip():
        raise ValueError("subject_id and subject title must be nonempty")
    previous = conn.execute("SELECT * FROM subjects WHERE subject_id = ?", (subject_id,)).fetchone()
    subject_values = {
        "title": subject["title"],
        "goal": subject.get("goal", previous["goal"] if previous else ""),
        "folder_name": subject.get("folder_name", previous["folder_name"] if previous else subject["title"]),
    }
    if not subject_values["folder_name"].strip():
        raise ValueError("folder_name must be nonempty")
    conn.execute(
        """INSERT INTO subjects (subject_id, title, goal, folder_name, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(subject_id) DO UPDATE SET title = excluded.title, goal = excluded.goal,
               folder_name = excluded.folder_name, updated_at = excluded.updated_at
           WHERE (subjects.title, subjects.goal, subjects.folder_name)
              IS NOT (excluded.title, excluded.goal, excluded.folder_name)""",
        (subject_id, *subject_values.values(), timestamp, timestamp),
    )

    defaults = {
        "summary": "", "exam_weight": 3, "difficulty_tier": 2,
        "source_ref": "", "source_origin": "user", "tags_json": "[]",
    }
    for concept in concepts:
        concept_id = concept["concept_id"]
        if not concept_id.strip() or not concept["title"].strip():
            raise ValueError("concept_id and concept title must be nonempty")
        previous = conn.execute("SELECT * FROM concepts WHERE concept_id = ?", (concept_id,)).fetchone()
        if previous and previous["subject_id"] != subject_id:
            raise ValueError(f"Concept {concept_id!r} already belongs to subject {previous['subject_id']!r}")
        metadata = {"title": concept["title"]}
        for name, default in defaults.items():
            metadata[name] = concept.get(name, previous[name] if previous else default)
        if "tags" in concept:
            metadata["tags_json"] = json_text(concept["tags"])
        values = tuple(metadata.values())
        if previous is None:
            conn.execute(
                """INSERT INTO concepts (concept_id, subject_id, title, summary, exam_weight,
                       difficulty_tier, source_ref, source_origin, tags_json, fsrs_card_json,
                       fsrs_due, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (concept_id, subject_id, *values, new_card_snapshot(now), timestamp, timestamp, timestamp),
            )
        elif any(previous[key] != value for key, value in metadata.items()):
            conn.execute(
                """UPDATE concepts SET title = ?, summary = ?, exam_weight = ?, difficulty_tier = ?,
                       source_ref = ?, source_origin = ?, tags_json = ?, updated_at = ?
                   WHERE concept_id = ?""",
                (*values, timestamp, concept_id),
            )

    owners = dict(conn.execute("SELECT concept_id, subject_id FROM concepts").fetchall())
    if replace_edges:
        conn.execute(
            """DELETE FROM concept_edges
               WHERE from_concept_id IN (SELECT concept_id FROM concepts WHERE subject_id = ?)
                  OR to_concept_id IN (SELECT concept_id FROM concepts WHERE subject_id = ?)""",
            (subject_id, subject_id),
        )
    for edge in edges:
        source, target = edge["from_concept_id"], edge["to_concept_id"]
        if source not in owners or target not in owners:
            raise ValueError(f"Unknown concept in edge {source!r} -> {target!r}")
        conn.execute(
            """INSERT INTO concept_edges (from_concept_id, to_concept_id, relation_type)
               VALUES (?, ?, ?) ON CONFLICT DO NOTHING""",
            (source, target, edge.get("relation_type", "prerequisite")),
        )
    order = validate_dag_acyclic(owners, prerequisite_edges(conn))
    _upsert_subject_edges(conn, subject_id, subject_edges, replace_subject_edges, timestamp)
    return {
        "subject_id": subject_id,
        "concepts_upserted": len(concepts),
        "edges_upserted": len(edges),
        "subject_edges_upserted": len(subject_edges),
        "topological_order": [concept_id for concept_id in order if owners[concept_id] == subject_id],
    }


def backtrack_prerequisites(conn, concept_id, max_depth=4, *, now=None):
    if max_depth < 0:
        raise ValueError("max_depth must be nonnegative")
    if not conn.execute("SELECT 1 FROM concepts WHERE concept_id = ?", (concept_id,)).fetchone():
        raise ValueError(f"Unknown concept_id {concept_id!r}")
    now = utc_now(now)
    frontier = deque([(concept_id, [concept_id])])
    seen = {concept_id}
    while frontier:
        current, path = frontier.popleft()
        if len(path) > max_depth:
            continue
        rows = conn.execute(
            """SELECT c.* FROM concept_edges e JOIN concepts c ON c.concept_id = e.from_concept_id
               WHERE e.to_concept_id = ? AND e.relation_type = 'prerequisite' ORDER BY c.concept_id""",
            (current,),
        )
        for row in rows:
            parent = row["concept_id"]
            if parent in seen:
                continue
            seen.add(parent)
            parent_path = [parent, *path]
            recall = retrievability(row, now=now)
            if row["mastery_state"] in ("new", "fragile") or recall < 0.80:
                return {
                    "concept_id": concept_id, "weak_prerequisite_id": parent,
                    "path": parent_path, "depth": len(path), "retrievability": recall,
                }
            frontier.append((parent, parent_path))
    return {"concept_id": concept_id, "weak_prerequisite_id": None, "path": [], "depth": None}


def plan_diagnostic_probe(conn, subject_id, target_concept_ids=None, last_probe_result=None):
    if not conn.execute("SELECT 1 FROM subjects WHERE subject_id = ?", (subject_id,)).fetchone():
        raise ValueError(f"Unknown subject_id {subject_id!r}")
    all_concepts = {row["concept_id"]: row for row in conn.execute("SELECT * FROM concepts")}
    subject_ids = {key for key, row in all_concepts.items() if row["subject_id"] == subject_id}
    target_ids = subject_ids if target_concept_ids is None else set(target_concept_ids)
    if unknown := target_ids - subject_ids:
        raise ValueError(f"Unknown target concepts for subject {subject_id!r}: {', '.join(sorted(unknown))}")
    order = validate_dag_acyclic(all_concepts, prerequisite_edges(conn))
    difficulty_order = sorted(
        (key for key in order if key in target_ids), key=lambda key: all_concepts[key]["difficulty_tier"]
    )

    def target(key, purpose):
        row = all_concepts[key]
        return {
            "concept_id": key, "title": row["title"], "difficulty_tier": row["difficulty_tier"],
            "purpose": purpose,
        }

    floor, ceiling = 0, 5
    if last_probe_result:
        last_id = last_probe_result["concept_id"]
        floor = last_probe_result.get("floor_tier", floor)
        ceiling = last_probe_result.get("ceiling_tier", ceiling)
        if not 0 <= floor <= ceiling <= 5:
            raise ValueError("Probe bounds must satisfy 0 <= floor_tier <= ceiling_tier <= 5")
        if last_id not in all_concepts:
            raise ValueError(f"Unknown last probe concept_id {last_id!r}")
        if last_id not in subject_ids:
            adjacency = defaultdict(set)
            for row in conn.execute("SELECT from_concept_id, to_concept_id FROM concept_edges"):
                adjacency[row["from_concept_id"]].add(row["to_concept_id"])
                adjacency[row["to_concept_id"]].add(row["from_concept_id"])
            reachable = set(subject_ids)
            queue = deque(subject_ids)
            while queue and last_id not in reachable:
                current = queue.popleft()
                for neighbor in adjacency[current]:
                    if neighbor not in reachable:
                        reachable.add(neighbor)
                        queue.append(neighbor)
            if last_id not in reachable:
                raise ValueError(f"Last probe concept {last_id!r} is unrelated to subject {subject_id!r}")
        tier = all_concepts[last_id]["difficulty_tier"]
        # A follow-up outside the current search interval does not move its bounds.
        if not last_probe_result["passed"] and tier <= floor:
            floor = max(0, tier - 1)
            ceiling = min(ceiling, tier - 1)
        elif last_id in target_ids and floor < tier <= ceiling:
            if last_probe_result["passed"]:
                floor = tier
            else:
                ceiling = tier - 1

        if not last_probe_result["passed"]:
            neighbors = conn.execute(
                """SELECT from_concept_id AS neighbor, 'check_prerequisite_gap' AS purpose, 0 AS priority
                   FROM concept_edges WHERE to_concept_id = ? AND relation_type = 'prerequisite'
                   UNION ALL
                   SELECT CASE WHEN from_concept_id = ? THEN to_concept_id ELSE from_concept_id END,
                          'check_misconception', 1
                   FROM concept_edges WHERE relation_type = 'confusable'
                       AND (from_concept_id = ? OR to_concept_id = ?)
                   UNION ALL
                   SELECT to_concept_id, 'check_slip_with_neighbor', 2
                   FROM concept_edges WHERE from_concept_id = ? AND relation_type = 'prerequisite'
                   ORDER BY priority, neighbor""",
                (last_id, last_id, last_id, last_id, last_id),
            )
            adjacent = {}
            for row in neighbors:
                if row["neighbor"] != last_id:
                    adjacent.setdefault(row["neighbor"], row["purpose"])
            nearby = sorted(
                subject_ids, key=lambda key: (abs(all_concepts[key]["difficulty_tier"] - tier), key)
            )
            for key in nearby:
                if key != last_id:
                    adjacent.setdefault(key, "check_slip_with_neighbor")
            return {
                "subject_id": subject_id, "strategy": "diagnose_failure", "floor_tier": floor,
                "ceiling_tier": ceiling, "failed_concept_id": last_id,
                "targets": [target(key, purpose) for key, purpose in list(adjacent.items())[:2]],
            }

    candidates = [key for key in difficulty_order if floor < all_concepts[key]["difficulty_tier"] <= ceiling]
    if last_probe_result:
        tiers = sorted({all_concepts[key]["difficulty_tier"] for key in candidates})
        if tiers:
            mid_tier = tiers[(len(tiers) - 1) // 2]
            candidates = [key for key in candidates if all_concepts[key]["difficulty_tier"] == mid_tier]
    return {
        "subject_id": subject_id,
        "strategy": ("initial_median" if last_probe_result is None else "probe_ceiling")
                    if candidates else "boundary_reached",
        "floor_tier": floor, "ceiling_tier": ceiling,
        "targets": [target(candidates[len(candidates) // 2], "find_boundary")] if candidates else [],
    }
