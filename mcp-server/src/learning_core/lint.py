"""Run deterministic checks on learning state and managed vault files."""

import re
from pathlib import PurePosixPath
from urllib.parse import unquote

from .db import utc_now
from .lectures import _attachment_path, _scan_lectures, _subjects
from .obsidian_sync import ATTACHMENT_DIR, FENCE, _project_maps, _tracked_paths, _vault_root, _vault_target

INLINE_CODE = re.compile(r"(?<!\x60)(\x60+)(?!\x60).*?(?<!\x60)\1(?!\x60)")
ATTACHMENT_TARGET = re.compile(
    r"""!?\[\[([^\]\n|]+)(?:\|[^\]\n]*)?\]\]|\]\([ \t]*(<[^>\n]+>|[^)\n]+?)"""
    r"""(?:[ \t]+(?:"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'))?[ \t]*\)"""
)
ACTIONS = {
    "orphan_concepts": "Add a QA-passed card to each orphan concept.",
    "leech_concepts": "Inspect repeated misses and revisit prerequisites or scaffolds.",
    "stalled_draft_cards": "Review draft cards and mark those that pass QA.",
    "resolvable_misconceptions": "Verify the evidence and resolve misconceptions that no longer recur.",
    "broken_lecture_attachments": "Restore missing attachments or repair the lecture links.",
    "stale_sync_entries": "Review the missing paths and resync the affected notes.",
}


def _resolvable(conn, subject_id):
    rows = conn.execute("""
        WITH linked AS (
            SELECT DISTINCT a.misconception_id, c.concept_id, c.subject_id, c.mastery_state
            FROM attempts a JOIN concepts c USING (concept_id) JOIN misconceptions m USING (misconception_id)
            WHERE a.is_simulated = 0 AND m.status = 'active'
        ), recent AS (
            SELECT a.concept_id, a.score, a.hint_tier_used, a.misconception_id, a.error_type,
                   row_number() OVER (PARTITION BY a.concept_id ORDER BY a.attempt_id DESC) AS n
            FROM attempts a
            WHERE a.is_simulated = 0 AND a.concept_id IN (SELECT concept_id FROM linked)
        ), evidence AS (
            SELECT l.misconception_id, l.concept_id, l.subject_id, l.mastery_state,
                   sum(CASE WHEN r.score >= 2 AND r.hint_tier_used = 0
                            AND NOT (r.misconception_id IS l.misconception_id AND r.error_type = 'misconception')
                            THEN 1 ELSE 0 END) AS clean_passes
            FROM linked l LEFT JOIN recent r ON r.concept_id = l.concept_id AND r.n <= 2
            GROUP BY l.misconception_id, l.concept_id
        )
        SELECT misconception_id,
               CASE WHEN min(mastery_state = 'mastered') THEN 'mastered' ELSE 'clean_retests' END AS reason
        FROM evidence GROUP BY misconception_id
        HAVING (? IS NULL OR max(subject_id = ?))
           AND (min(mastery_state = 'mastered') OR min(clean_passes = 2))
        ORDER BY misconception_id
    """, (subject_id, subject_id))
    return [dict(row) for row in rows]


def _strip_code_spans_and_fences(text):
    kept = []
    fence = None
    for line in text.splitlines(keepends=True):
        candidate = FENCE.match(line)
        if fence is not None:
            if candidate and candidate[1].startswith(fence) and not candidate[2].strip():
                fence = None
            continue
        if candidate and (candidate[1][0] == "~" or "\x60" not in candidate[2]):
            fence = candidate[1]
            continue
        kept.append(INLINE_CODE.sub("", line))
    return "".join(kept)


def _broken_attachments(root, subjects, maps):
    broken = []
    failed_files: dict[str, set[str]] = {}
    scan_warnings: list[dict] = []
    for note in _scan_lectures(root, subjects, maps, warnings=scan_warnings, failed_files=failed_files, read_only=True):
        summary = note.summary
        project = maps[summary["subject_id"]].parent
        references = [(group, item["path"]) for group, items in (("demos", note.demos), ("images", note.images))
                      for item in items]
        for item in [*note.sections, *note.qa_entries]:
            cleaned = _strip_code_spans_and_fences(item.get("body", item.get("answer", "")))
            for wiki, markdown in ATTACHMENT_TARGET.findall(cleaned):
                target = unquote((wiki or markdown).strip().strip("<>").split("#", 1)[0]).replace("\\", "/")
                parts = PurePosixPath(target).parts
                for group in ("demos", "images"):
                    if parts[:2] == (ATTACHMENT_DIR, group) or parts[:len(project.parts) + 2] == (*project.parts, ATTACHMENT_DIR, group):
                        references.append((group, target))
        missing = set()
        for group, target in references:
            try:
                relative, path = _attachment_path(root, project, group, target)
                if path.is_file():
                    continue
                target = relative.as_posix()
            except (OSError, ValueError):
                # A managed reference that cannot be resolved safely is also broken.
                pass
            missing.add(target)
        broken.extend({"subject_id": summary["subject_id"], "lecture_id": summary["lecture_id"],
                       "vault_relative_path": summary["vault_relative_path"], "attachment_path": path}
                      for path in sorted(missing))
    warning_by_path = {item["path"]: item["message"] for item in scan_warnings}
    unreadable = [
        {"subject_id": owner, "path": path, "message": warning_by_path.get(path, "Lecture could not be scanned.")}
        for owner in sorted(failed_files) for path in sorted(failed_files[owner])
    ]
    return broken, unreadable


def _stale_entries(conn, root, subject_id, maps):
    concept_keys = set()
    if subject_id is not None:
        concept_keys = {f"{prefix}:{row[0]}" for row in conn.execute(
            "SELECT concept_id FROM concepts WHERE subject_id = ?", (subject_id,),
        ) for prefix in ("concept", "mistakes")}
        concept_keys.update((f"project:{subject_id}", f"canvas:{subject_id}"))
    missing = []
    for row in conn.execute("SELECT * FROM sync_state ORDER BY entity_key"):
        relative = PurePosixPath(row["file_path"])
        if (subject_id is not None and row["entity_key"] not in concept_keys
                and not relative.is_relative_to(maps[subject_id].parent)):
            continue
        try:
            if _vault_target(root, relative).is_file():
                continue
        except (OSError, ValueError):
            pass
        missing.append(dict(row))
    return missing


def audit_knowledge_base(conn, subject_id=None, *, now=None) -> dict:
    """Find gaps, review problems, and missing files using SQL and Markdown."""
    subjects = _subjects(conn, subject_id)
    maps = _project_maps(subjects, _tracked_paths(conn))
    root = _vault_root()
    scope = "c.subject_id = ?" if subject_id is not None else "1"
    args = (subject_id,) if subject_id is not None else ()

    orphan = conn.execute(f"""
        SELECT c.concept_id, c.subject_id, c.title FROM concepts c
        WHERE {scope} AND NOT EXISTS (
            SELECT 1 FROM cards k WHERE k.concept_id = c.concept_id AND k.qa_passed = 1
        ) ORDER BY c.concept_id
    """, args)
    leeches = conn.execute(f"""
        SELECT c.concept_id, c.subject_id, c.title, c.lapses FROM concepts c
        WHERE {scope} AND (c.lapses >= 3 OR 3 = (
            SELECT count(*) FROM (
                SELECT score FROM attempts a WHERE a.concept_id = c.concept_id AND a.is_simulated = 0
                ORDER BY a.attempt_id DESC LIMIT 3
            ) WHERE score <= 1
        )) ORDER BY c.concept_id
    """, args)
    drafts = conn.execute(f"""
        SELECT k.card_id, k.concept_id, c.subject_id, k.card_type
        FROM cards k JOIN concepts c USING (concept_id)
        WHERE {scope} AND k.qa_passed = 0 ORDER BY k.card_id
    """, args)
    broken_attachments, unreadable_lectures = _broken_attachments(
        root, (row for row in subjects if subject_id is None or row["subject_id"] == subject_id), maps,
    )
    findings = {
        "orphan_concepts": [dict(row) for row in orphan],
        "leech_concepts": [dict(row) for row in leeches],
        "stalled_draft_cards": [dict(row) for row in drafts],
        "resolvable_misconceptions": _resolvable(conn, subject_id),
        "broken_lecture_attachments": broken_attachments,
        "stale_sync_entries": _stale_entries(conn, root, subject_id, maps),
    }
    recommended = [ACTIONS[category] for category, rows in findings.items() if rows]
    if unreadable_lectures:
        recommended.append("Inspect unreadable lecture files or directories that were skipped during audit.")
    return {
        "as_of": utc_now(now).isoformat(), **findings,
        "unreadable_lectures": unreadable_lectures,
        "summary": {category: len(rows) for category, rows in findings.items()},
        "recommended_actions": recommended,
    }
