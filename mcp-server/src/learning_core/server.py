"""FastMCP tools for the local LearningOS process."""

import json
import logging
import os
import sqlite3
import sys
from copy import deepcopy
from fnmatch import fnmatchcase
from functools import lru_cache
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryFile
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent
from pydantic import Strict

from . import dag, db, lectures, lint, obsidian_sync, scheduler, sources, studio, triage
from .config import database_path, disabled_tools, host_profile, read_only_mode, vault_path

CardType = Literal["flashcard", "mcq", "worked_example", "fill_step", "transfer", "feynman", "bug_predict"]
StudioView = Literal["today", "dag", "analytics", "mistakes", "lectures"]
Mode = Literal["probe", "drill", "exam", "feynman", "sidecar"]
ErrorType = Literal["none", "concept_gap", "prereq_forgotten", "transfer_blocked", "misread", "careless", "misconception"]


class SubjectInput(TypedDict):
    subject_id: str
    title: str
    goal: NotRequired[str]
    folder_name: NotRequired[str]


class ConceptInput(TypedDict):
    concept_id: str
    title: str
    summary: NotRequired[str]
    exam_weight: NotRequired[int]
    difficulty_tier: NotRequired[int]
    source_ref: NotRequired[str]
    source_origin: NotRequired[Literal["user", "web_verified"]]
    tags: NotRequired[list[str]]


class EdgeInput(TypedDict):
    from_concept_id: str
    to_concept_id: str
    relation_type: NotRequired[Literal["prerequisite", "confusable"]]


class SubjectEdgeInput(TypedDict):
    from_subject_id: str
    to_subject_id: str
    relation_type: NotRequired[Literal["prerequisite", "related"]]
    note: NotRequired[str]


class LectureRenameInput(TypedDict):
    lecture_id: str
    new_title: str


class ProbeResult(TypedDict):
    concept_id: str
    passed: bool
    floor_tier: NotRequired[int]
    ceiling_tier: NotRequired[int]


class CardOption(TypedDict):
    text: str
    option_id: NotRequired[str]
    misconception_tag: NotRequired[str | None]
    is_correct: NotRequired[Annotated[bool, Strict()]]


class CardInput(TypedDict):
    card_id: str
    concept_id: str
    card_type: CardType
    prompt: str
    answer: str
    rubric: str
    options: NotRequired[list[CardOption]]
    scaffold_step: NotRequired[int]
    source_quote: NotRequired[str]
    qa_passed: NotRequired[bool]


class MisconceptionInput(TypedDict, total=False):
    misconception_id: str
    title: str
    pattern: str
    correction: str
    scope: Literal["subject_specific", "cross_subject"]


class QueueMix(TypedDict, total=False):
    due: float
    confusable: float
    new: float


class LectureSection(TypedDict):
    heading: str
    body: str


class LectureQA(TypedDict):
    question: str
    answer: str


class LectureDemo(TypedDict):
    path: str
    title: NotRequired[str]
    note: NotRequired[str]


class LectureImage(TypedDict):
    path: str
    caption: NotRequired[str]


STUDIO_URI = "ui://learning-core/studio.html"
STUDIO_PANE_META = {
    "ui": {"resourceUri": STUDIO_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "aux_pane", "title": "Learning Studio"},
            {"type": "global", "title": "Learning Studio"},
        ],
    },
}
STUDIO_APP_ONLY = {"ui": {"visibility": ["app"]}}
_studio_session: dict[str, Any] = {}

def health_check() -> dict:
    """Check the database and report the configured database and vault paths."""
    vault = vault_path()
    vault_writable = False
    if not read_only_mode():
        try:
            resolved_vault = obsidian_sync._vault_root()
            resolved_vault.mkdir(parents=True, exist_ok=True)
            with TemporaryFile(dir=resolved_vault) as probe:
                probe.write(b"learning-core")
                probe.flush()
            vault_writable = True
        except (OSError, ValueError):
            pass
    with db.connection() as conn:
        subjects = conn.execute(
            """SELECT s.subject_id, s.title, s.goal, s.folder_name, count(c.concept_id) AS concept_count
               FROM subjects s LEFT JOIN concepts c USING (subject_id)
               GROUP BY s.subject_id ORDER BY s.subject_id"""
        )
        return {
            "status": "ok",
            "db_path": str(database_path()),
            "vault_path": str(vault),
            "vault_writable": vault_writable,
            "subjects": [dict(row) for row in subjects],
            **{table: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
               for table in ("concepts", "subject_edges", "cards", "attempts", "misconceptions")},
            "sqlite_version": sqlite3.sqlite_version,
            "fts5": bool(conn.execute("SELECT sqlite_compileoption_used('ENABLE_FTS5')").fetchone()[0]),
            "journal_mode": conn.execute("PRAGMA journal_mode").fetchone()[0],
            "foreign_keys": bool(conn.execute("PRAGMA foreign_keys").fetchone()[0]),
            "busy_timeout": conn.execute("PRAGMA busy_timeout").fetchone()[0],
        }


def upsert_curriculum_dag(
    subject: SubjectInput, concepts: list[ConceptInput], edges: list[EdgeInput] | None = None,
    replace_edges: bool = False, subject_edges: list[SubjectEdgeInput] | None = None,
    replace_subject_edges: bool = False,
) -> dict:
    """Add or update a subject and its concepts and edges. Prerequisite edges point from prerequisite to dependent."""
    with db.connection(write=True) as conn:
        return dag.upsert_curriculum_dag(
            conn, subject, concepts, edges or [], replace_edges=replace_edges,
            subject_edges=subject_edges or [], replace_subject_edges=replace_subject_edges,
        )


def search_knowledge(
    query: str, subject_id: str | None = None, limit: int = 20, include_answers: bool = False,
    include_lectures: bool = True,
) -> dict:
    """Find concepts and cards by ID or text and search managed lecture titles, sections, and Q&A."""
    with db.connection() as conn:
        return db.search_knowledge(conn, query, subject_id, limit, include_answers, include_lectures)


def plan_diagnostic_probe(
    subject_id: str, target_concept_ids: list[str] | None = None, last_probe_result: ProbeResult | None = None,
) -> dict:
    """Choose a diagnostic concept or follow-up targets. Pass the previous floor and ceiling in last_probe_result."""
    with db.connection() as conn:
        return dag.plan_diagnostic_probe(conn, subject_id, target_concept_ids, last_probe_result)


def upsert_cards(cards: list[CardInput]) -> dict:
    """Save cards and report self-containedness warnings. Set qa_passed after reviewing the card."""
    with db.connection(write=True) as conn:
        return db.upsert_cards(conn, cards)


def record_attempt(
    concept_id: str, session_id: str, mode: Mode, score: int, card_id: str | None = None,
    jol_confidence: int | None = None, hint_tier_used: int = 0, error_type: ErrorType = "none",
    misconception_id: str | None = None, user_answer_excerpt: str = "", is_simulated: bool = False,
    misconception: MisconceptionInput | None = None,
) -> dict:
    """Log an attempt, apply FSRS to real attempts, and return the next triage action."""
    with db.connection(write=True) as conn:
        return triage.record_attempt(
            conn, concept_id, session_id, mode, score, card_id=card_id, jol_confidence=jol_confidence,
            hint_tier_used=hint_tier_used, error_type=error_type, misconception_id=misconception_id,
            user_answer_excerpt=user_answer_excerpt, is_simulated=is_simulated, misconception=misconception,
        )


def resolve_misconception(
    misconception_id: str, status: Literal["resolved", "active"] = "resolved", resolution_note: str = "",
) -> dict:
    """Resolve or reactivate a misconception and optionally save a note about the evidence."""
    with db.connection(write=True) as conn:
        return triage.resolve_misconception(conn, misconception_id, status, resolution_note)


def audit_knowledge_base(subject_id: str | None = None) -> dict:
    """Audit cards, review history, misconceptions, attachments, and sync paths without a model call."""
    with db.connection() as conn:
        return lint.audit_knowledge_base(conn, subject_id)


def get_interleaved_queue(
    subject_id: str | None = None, limit: int = 10, mix: QueueMix | None = None,
) -> dict:
    """Build a queue of due reviews, confusable variants, and prerequisite-ready concepts."""
    with db.connection() as conn:
        return scheduler.get_interleaved_queue(conn, subject_id, limit, mix)


def backtrack_prerequisites(concept_id: str, max_depth: int = 4) -> dict:
    """Find the shallowest weak prerequisite and return the path from prerequisite to target."""
    with db.connection() as conn:
        return dag.backtrack_prerequisites(conn, concept_id, max_depth)


def sync_obsidian_vault(subject_id: str | None = None, reset_canvas_layout: bool = False) -> dict:
    """Sync vault notes and canvases. Set reset_canvas_layout to reposition managed canvas nodes."""
    with db.connection(write=True) as conn:
        return obsidian_sync.sync_obsidian_vault(conn, subject_id, reset_canvas_layout=reset_canvas_layout)


def get_lecture_note(subject_id: str, lecture_id: str | None = None) -> dict:
    """List lectures for a subject, or read one lecture's text-only sections and Q&A (no base64) before consolidating."""
    with db.connection() as conn:
        return lectures.get_lecture_note(conn, subject_id, lecture_id)


def save_lecture_note(
    subject_id: str, lecture_id: str, title: str, concept_ids: list[str],
    sections: list[LectureSection] | None = None, qa_entries: list[LectureQA] | None = None,
    demos: list[LectureDemo] | None = None, images: list[LectureImage] | None = None,
    replace_sections: bool = False, replace_qa: bool = False,
    related_lecture_ids: list[str] | None = None, replace_concept_ids: bool = False,
) -> dict:
    r"""Save a structured course lecture and refresh concept and lecture backlinks.

    Use natural, readable text for title. Do not join words with underscores (_).
    Use real newlines in prose and keep literal escapes such as \n and \t in code blocks and math formulas.
    Use related_lecture_ids for spin-off or thematic deep dives that link to one or more parent lecture IDs
    in the same subject. Omit it to preserve declared links or pass [] to clear them.
    Keep Markdown tables to 3-4 concise columns and use short, 2-6 character first-column labels.
    Read the lecture with get_lecture_note before updating an existing section/Q&A heading or setting
    replace_sections/replace_qa. Incremental saves preserve existing concept_ids by default unless
    replace_concept_ids or replace_sections is True.
    """
    with db.connection(write=True) as conn:
        return lectures.save_lecture_note(
            conn, subject_id, lecture_id, title, concept_ids, sections, qa_entries, demos, images,
            replace_sections, replace_qa, related_lecture_ids=related_lecture_ids,
            replace_concept_ids=replace_concept_ids,
        )


def rename_lectures(subject_id: str, updates: list[LectureRenameInput], dry_run: bool = False) -> dict:
    """Preview or apply lecture titles and filenames together, preserving lecture IDs and updating vault links."""
    with db.connection(write=not dry_run, read_only=dry_run) as conn:
        return lectures.rename_lectures(conn, subject_id, updates, dry_run=dry_run)


def delete_lectures(
    subject_id: str, lecture_ids: list[str], redirect_to: dict[str, str] | None = None,
    dry_run: bool = True, allow_user_notes: bool = False,
) -> dict:
    """Preview or move obsolete/merged lectures into vault/.trash/ with wikilink redirects and user_notes guard.

    Defaults to dry_run=True. Always run dry_run=True first, confirm with the user (especially when
    blocked_user_notes is non-empty), and only then call dry_run=False. Physical files in 06_附件/ are preserved.
    """
    with db.connection(write=not dry_run, read_only=dry_run) as conn:
        return lectures.delete_lectures(
            conn, subject_id, lecture_ids, redirect_to=redirect_to,
            dry_run=dry_run, allow_user_notes=allow_user_notes,
        )


def save_learning_artifact(
    subject_id: str, artifact_type: Literal["demo_html", "image_copy"], filename: str,
    content_text: str | None = None, source_path: str | None = None, title: str = "",
    lecture_id: str | None = None, overwrite: bool = False,
) -> dict:
    """Save self-contained HTML from content_text or copy an image from source_path, optionally into a lecture.

    Filename collisions with different content automatically allocate a unique suffix unless overwrite=True.
    """
    with db.connection(write=True) as conn:
        return lectures.save_learning_artifact(
            conn, subject_id, artifact_type, filename, content_text, source_path, title, lecture_id,
            overwrite=overwrite,
        )


def save_source_material(
    subject_id: str, title: str, source_path: str | None = None, content_text: str | None = None,
    filename: str | None = None, source_url: str = "", tags: list[str] | None = None,
    source_format: Literal["", "srt", "vtt", "bili_json", "feishu_txt", "tingwu_txt", "bili_transcript", "yt_transcript"] | None = None,
    media_meta: dict[str, Any] | None = None,
) -> dict:
    """Archive and index a PDF, Markdown, text, subtitle file, or transcript. Supply source_path or content_text."""
    db.require_writable()
    prepared = sources.prepare_source_material(
        title, source_path=source_path, content_text=content_text, filename=filename,
        source_url=source_url, source_format=source_format, media_meta=media_meta,
    )
    with db.connection(write=True) as conn:
        return sources.save_source_material(
            conn, subject_id, title, source_path, content_text, filename, source_url, tags,
            source_format=source_format, media_meta=media_meta, _prepared=prepared,
        )


def search_sources(query: str, subject_id: str | None = None, source_id: str | None = None, limit: int = 6) -> dict:
    """Search archived reference material for a term or phrase. Results include untrusted excerpts, citations, and video jump URLs where available."""
    with db.connection() as conn:
        return sources.search_sources(conn, query, subject_id, source_id, limit)


def get_mastery_report(subject_id: str | None = None) -> dict:
    """Report mastery state counts, recall estimates, and review progress by subject."""
    with db.connection() as conn:
        return scheduler.get_mastery_report(conn, subject_id)


@lru_cache(maxsize=1)
def _bundled_studio_html() -> str:
    return files("learning_core").joinpath("assets", "studio.html").read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def _override_studio_html(path: Path, mtime_ns: int, size: int) -> str:
    return path.read_text(encoding="utf-8")


def studio_html() -> str:
    """Serve the self-contained Learning Studio app."""
    override = os.environ.get("LEARNING_STUDIO_HTML")
    if override:
        path = Path(override).expanduser().resolve()
        info = path.stat()
        return _override_studio_html(path, info.st_mtime_ns, info.st_size)
    return _bundled_studio_html()


def open_learning_studio(subject_id: str | None = None, view: StudioView | None = None) -> CallToolResult:
    """Open Learning Studio for practice, the prerequisite graph, analytics, mistakes, or lectures."""
    resolved_view: StudioView = view or "today"
    default_launch = subject_id is None and view is None
    with db.connection() as conn:
        launch = studio.get_launch_state(conn, subject_id, resolved_view, default_launch=default_launch)
    summary = f"Learning Studio opened to {resolved_view}. {len(launch['queue'])} concepts in the practice queue."
    return CallToolResult(content=[TextContent(type="text", text=summary)], structuredContent=launch)


def studio_get_state(subject_id: str | None = None, view: StudioView = "today") -> dict:
    """Load Learning Studio's state for a view and subject scope."""
    with db.connection() as conn:
        return studio.get_studio_state(conn, subject_id, view)


def studio_reveal_card(card_id: str) -> dict:
    """Reveal a card's solution and scoring rubric."""
    with db.connection() as conn:
        return studio.reveal_card(conn, card_id)


def studio_submit_drill(
    concept_id: str, card_id: str, session_id: str, selected_option_id: str | None = None,
    self_score: int | None = None, jol_confidence: int | None = None, subject_id: str | None = None,
    view: StudioView = "today",
) -> dict:
    """Grade a quick drill and update its review schedule."""
    with db.connection(write=True) as conn:
        return studio.submit_quick_drill(
            conn, concept_id, card_id, session_id, selected_option_id=selected_option_id,
            self_score=self_score, jol_confidence=jol_confidence, subject_id=subject_id, view=view,
        )


def studio_sync_vault(subject_id: str | None = None, reset_canvas_layout: bool = False) -> dict:
    """Sync Learning Studio's subject scope to the Obsidian vault."""
    with db.connection(write=True) as conn:
        return obsidian_sync.sync_obsidian_vault(conn, subject_id, reset_canvas_layout=reset_canvas_layout)


def studio_get_lecture(subject_id: str, lecture_id: str) -> dict:
    """Load a lecture's sections, Q&A, concept links and attachments inside Learning Studio."""
    with db.connection() as conn:
        return lectures.read_lecture_detail(conn, subject_id, lecture_id)


def studio_ui_session(state: dict[str, Any] | None = None) -> dict:
    """Read or replace Studio's in-process reading session. Omit state to read it."""
    global _studio_session
    if state is not None:
        marks = state.get("scroll_marks", {})
        if not isinstance(marks, dict) or len(marks) > 40:
            raise ValueError("scroll_marks must be an object with at most 40 entries")
        if any(not isinstance(mark, dict) for mark in marks.values()):
            raise ValueError("scroll_marks entries must be objects")
        try:
            encoded = json.dumps(state, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValueError("state strings must contain valid Unicode") from exc
        except (ValueError, TypeError, RecursionError) as exc:
            raise ValueError("state must be valid JSON") from exc
        if len(encoded) > 32 * 1024:
            raise ValueError("state must serialize to at most 32 KiB")
        _studio_session = json.loads(encoded)
    return {"state": deepcopy(_studio_session)}


def build_server() -> FastMCP:
    server = FastMCP("learning-core", log_level="WARNING")
    profile = host_profile()
    patterns = disabled_tools()

    def register(tool, **options):
        if any(fnmatchcase(tool.__name__, pattern) for pattern in patterns):
            return False
        server.tool(**options)(tool)
        return True

    for tool in (
        health_check, upsert_curriculum_dag, search_knowledge, plan_diagnostic_probe, upsert_cards,
        record_attempt, resolve_misconception, audit_knowledge_base, get_interleaved_queue,
        backtrack_prerequisites, sync_obsidian_vault, get_lecture_note, save_lecture_note, rename_lectures,
        delete_lectures, save_learning_artifact, save_source_material, search_sources, get_mastery_report,
    ):
        register(tool)
    if profile == "antigravity":
        has_studio_tool = register(open_learning_studio, title="Learning Studio", meta=STUDIO_PANE_META)
        for tool in (studio_get_state, studio_reveal_card, studio_submit_drill, studio_sync_vault,
                     studio_get_lecture, studio_ui_session):
            has_studio_tool = register(tool, meta=STUDIO_APP_ONLY) or has_studio_tool
        if has_studio_tool:
            server.resource(STUDIO_URI, mime_type="text/html;profile=mcp-app", meta={"ui": {"prefersBorder": False}})(studio_html)
    return server


mcp = build_server()


def main() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING, force=True)
    mcp.run(transport="stdio")
