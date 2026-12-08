"""SQLite storage, transactional search indexes, and card validation."""

import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from time import monotonic, sleep

from .config import database_path, read_only_mode

SCHEMA = """
CREATE TABLE IF NOT EXISTS subjects (
    subject_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    goal TEXT NOT NULL DEFAULT '',
    folder_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS concepts (
    concept_id TEXT PRIMARY KEY,
    subject_id TEXT NOT NULL REFERENCES subjects(subject_id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    exam_weight INTEGER NOT NULL DEFAULT 3 CHECK (exam_weight BETWEEN 1 AND 5),
    difficulty_tier INTEGER NOT NULL DEFAULT 2 CHECK (difficulty_tier BETWEEN 1 AND 5),
    source_ref TEXT NOT NULL DEFAULT '',
    source_origin TEXT NOT NULL DEFAULT 'user' CHECK (source_origin IN ('user','web_verified')),
    tags_json TEXT NOT NULL DEFAULT '[]',
    mastery_state TEXT NOT NULL DEFAULT 'new' CHECK (mastery_state IN ('new','learning','mastered','fragile')),
    first_pass_at TEXT,
    fsrs_card_json TEXT NOT NULL,
    fsrs_state INTEGER NOT NULL DEFAULT 1,
    fsrs_stability REAL NOT NULL DEFAULT 0.0,
    fsrs_difficulty REAL NOT NULL DEFAULT 0.0,
    fsrs_due TEXT NOT NULL,
    fsrs_last_review TEXT,
    reps INTEGER NOT NULL DEFAULT 0,
    lapses INTEGER NOT NULL DEFAULT 0,
    jol_bias_ema REAL NOT NULL DEFAULT 0.0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS concept_edges (
    from_concept_id TEXT NOT NULL REFERENCES concepts(concept_id) ON DELETE CASCADE,
    to_concept_id TEXT NOT NULL REFERENCES concepts(concept_id) ON DELETE CASCADE,
    relation_type TEXT NOT NULL DEFAULT 'prerequisite' CHECK (relation_type IN ('prerequisite','confusable')),
    PRIMARY KEY (from_concept_id, to_concept_id, relation_type)
);
CREATE TABLE IF NOT EXISTS cards (
    card_id TEXT PRIMARY KEY,
    concept_id TEXT NOT NULL REFERENCES concepts(concept_id) ON DELETE CASCADE,
    card_type TEXT NOT NULL CHECK (card_type IN ('flashcard','mcq','worked_example','fill_step','transfer','feynman','bug_predict')),
    scaffold_step INTEGER NOT NULL DEFAULT 3 CHECK (scaffold_step BETWEEN 1 AND 4),
    prompt TEXT NOT NULL,
    options_json TEXT NOT NULL DEFAULT '[]',
    answer TEXT NOT NULL,
    rubric TEXT NOT NULL,
    source_quote TEXT NOT NULL DEFAULT '',
    qa_passed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS misconceptions (
    misconception_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    pattern TEXT NOT NULL,
    correction TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT 'cross_subject' CHECK (scope IN ('subject_specific','cross_subject')),
    occurrence_count INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','resolved')),
    last_seen_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS attempts (
    attempt_id INTEGER PRIMARY KEY AUTOINCREMENT,
    concept_id TEXT NOT NULL REFERENCES concepts(concept_id) ON DELETE CASCADE,
    card_id TEXT REFERENCES cards(card_id) ON DELETE SET NULL,
    session_id TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('probe','drill','exam','feynman','sidecar')),
    score INTEGER NOT NULL CHECK (score BETWEEN 0 AND 3),
    jol_confidence INTEGER CHECK (jol_confidence BETWEEN 1 AND 5),
    hint_tier_used INTEGER NOT NULL DEFAULT 0 CHECK (hint_tier_used BETWEEN 0 AND 3),
    error_type TEXT NOT NULL DEFAULT 'none' CHECK (error_type IN ('none','concept_gap','prereq_forgotten','transfer_blocked','misread','careless','misconception')),
    misconception_id TEXT REFERENCES misconceptions(misconception_id) ON DELETE SET NULL,
    user_answer_excerpt TEXT NOT NULL DEFAULT '',
    is_simulated INTEGER NOT NULL DEFAULT 0,
    round_in_question INTEGER NOT NULL DEFAULT 1,
    triage_action TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sync_state (
    entity_key TEXT PRIMARY KEY,
    file_path TEXT NOT NULL,
    last_synced_hash TEXT NOT NULL,
    last_synced_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS concepts_subject_due_idx ON concepts(subject_id, mastery_state, fsrs_due);
CREATE INDEX IF NOT EXISTS concept_edges_to_idx ON concept_edges(to_concept_id, relation_type, from_concept_id);
CREATE INDEX IF NOT EXISTS cards_concept_idx ON cards(concept_id, qa_passed);
CREATE INDEX IF NOT EXISTS attempts_concept_idx ON attempts(concept_id, is_simulated, attempt_id DESC);
CREATE INDEX IF NOT EXISTS attempts_session_idx ON attempts(session_id, is_simulated, concept_id, card_id, attempt_id DESC);
CREATE INDEX IF NOT EXISTS attempts_card_idx ON attempts(card_id);
CREATE INDEX IF NOT EXISTS attempts_misconception_idx ON attempts(misconception_id);

CREATE VIRTUAL TABLE IF NOT EXISTS concepts_fts USING fts5(
    concept_id UNINDEXED, subject_id UNINDEXED, title, summary, tags_text, source_ref,
    tokenize = 'trigram'
);
CREATE VIRTUAL TABLE IF NOT EXISTS cards_fts USING fts5(
    card_id UNINDEXED, concept_id UNINDEXED, prompt, rubric, tokenize = 'trigram'
);
CREATE TRIGGER IF NOT EXISTS concepts_fts_insert AFTER INSERT ON concepts BEGIN
    INSERT INTO concepts_fts(concept_id, subject_id, title, summary, tags_text, source_ref)
    VALUES (new.concept_id, new.subject_id, new.title, new.summary,
            (SELECT group_concat(value, ' ') FROM json_each(new.tags_json)), new.source_ref);
END;
CREATE TRIGGER IF NOT EXISTS concepts_fts_update
AFTER UPDATE OF concept_id, subject_id, title, summary, tags_json, source_ref ON concepts
WHEN (new.concept_id, new.subject_id, new.title, new.summary, new.tags_json, new.source_ref)
  IS NOT (old.concept_id, old.subject_id, old.title, old.summary, old.tags_json, old.source_ref)
BEGIN
    DELETE FROM concepts_fts WHERE concept_id = old.concept_id;
    INSERT INTO concepts_fts(concept_id, subject_id, title, summary, tags_text, source_ref)
    VALUES (new.concept_id, new.subject_id, new.title, new.summary,
            (SELECT group_concat(value, ' ') FROM json_each(new.tags_json)), new.source_ref);
END;
CREATE TRIGGER IF NOT EXISTS concepts_fts_delete AFTER DELETE ON concepts BEGIN
    DELETE FROM concepts_fts WHERE concept_id = old.concept_id;
END;
CREATE TRIGGER IF NOT EXISTS cards_fts_insert AFTER INSERT ON cards BEGIN
    INSERT INTO cards_fts(card_id, concept_id, prompt, rubric)
    VALUES (new.card_id, new.concept_id, new.prompt, new.rubric);
END;
CREATE TRIGGER IF NOT EXISTS cards_fts_update
AFTER UPDATE OF card_id, concept_id, prompt, rubric ON cards
WHEN (new.card_id, new.concept_id, new.prompt, new.rubric)
  IS NOT (old.card_id, old.concept_id, old.prompt, old.rubric)
BEGIN
    DELETE FROM cards_fts WHERE card_id = old.card_id;
    INSERT INTO cards_fts(card_id, concept_id, prompt, rubric)
    VALUES (new.card_id, new.concept_id, new.prompt, new.rubric);
END;
CREATE TRIGGER IF NOT EXISTS cards_fts_delete AFTER DELETE ON cards BEGIN
    DELETE FROM cards_fts WHERE card_id = old.card_id;
END;
DELETE FROM concepts_fts;
INSERT INTO concepts_fts(concept_id, subject_id, title, summary, tags_text, source_ref)
SELECT concept_id, subject_id, title, summary,
       (SELECT group_concat(value, ' ') FROM json_each(tags_json)), source_ref FROM concepts;
DELETE FROM cards_fts;
INSERT INTO cards_fts(card_id, concept_id, prompt, rubric)
SELECT card_id, concept_id, prompt, rubric FROM cards;
PRAGMA user_version=1;
"""

SOURCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    source_id TEXT PRIMARY KEY,
    subject_id TEXT NOT NULL REFERENCES subjects(subject_id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    source_type TEXT NOT NULL CHECK (source_type IN ('pdf','md','txt')),
    original_filename TEXT NOT NULL,
    vault_relative_path TEXT NOT NULL COLLATE NOCASE UNIQUE,
    sha256 TEXT NOT NULL,
    source_url TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    page_count INTEGER NOT NULL,
    chunk_count INTEGER NOT NULL,
    byte_size INTEGER NOT NULL,
    warnings_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (subject_id, sha256)
);
CREATE TABLE IF NOT EXISTS source_chunks (
    chunk_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
    subject_id TEXT NOT NULL REFERENCES subjects(subject_id) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL,
    page_num INTEGER,
    section_title TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    char_count INTEGER NOT NULL,
    UNIQUE (source_id, chunk_index)
);
CREATE VIRTUAL TABLE IF NOT EXISTS source_chunks_fts USING fts5(
    chunk_id UNINDEXED, source_id UNINDEXED, subject_id UNINDEXED, title, section_title, content,
    tokenize = 'trigram'
);
CREATE TRIGGER IF NOT EXISTS source_chunks_fts_insert AFTER INSERT ON source_chunks BEGIN
    INSERT INTO source_chunks_fts(rowid, chunk_id, source_id, subject_id, title, section_title, content)
    SELECT new.rowid, new.chunk_id, new.source_id, new.subject_id, title, new.section_title, new.content
    FROM sources WHERE source_id = new.source_id;
END;
CREATE TRIGGER IF NOT EXISTS source_chunks_fts_update
AFTER UPDATE OF rowid, chunk_id, source_id, subject_id, section_title, content ON source_chunks BEGIN
    DELETE FROM source_chunks_fts WHERE rowid = old.rowid;
    INSERT INTO source_chunks_fts(rowid, chunk_id, source_id, subject_id, title, section_title, content)
    SELECT new.rowid, new.chunk_id, new.source_id, new.subject_id, title, new.section_title, new.content
    FROM sources WHERE source_id = new.source_id;
END;
CREATE TRIGGER IF NOT EXISTS source_chunks_fts_delete AFTER DELETE ON source_chunks BEGIN
    DELETE FROM source_chunks_fts WHERE rowid = old.rowid;
END;
CREATE TRIGGER IF NOT EXISTS sources_fts_title AFTER UPDATE OF title ON sources
WHEN new.title IS NOT old.title BEGIN
    UPDATE source_chunks_fts SET title = new.title
    WHERE rowid IN (SELECT rowid FROM source_chunks WHERE source_id = new.source_id);
END;
PRAGMA user_version=2;
"""

SUBJECT_EDGE_SCHEMA = """
CREATE TABLE IF NOT EXISTS subject_edges (
    from_subject_id TEXT NOT NULL REFERENCES subjects(subject_id) ON DELETE CASCADE,
    to_subject_id TEXT NOT NULL REFERENCES subjects(subject_id) ON DELETE CASCADE,
    relation_type TEXT NOT NULL DEFAULT 'prerequisite' CHECK (relation_type IN ('prerequisite','related')),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (from_subject_id <> to_subject_id),
    PRIMARY KEY (from_subject_id, to_subject_id, relation_type)
);
CREATE INDEX IF NOT EXISTS subject_edges_to_idx
    ON subject_edges(to_subject_id, relation_type, from_subject_id);
PRAGMA user_version=3;
"""

LECTURE_SCHEMA = """
CREATE TABLE IF NOT EXISTS lectures_index (
    subject_id TEXT NOT NULL REFERENCES subjects(subject_id) ON DELETE CASCADE,
    lecture_id TEXT NOT NULL,
    title TEXT NOT NULL,
    vault_relative_path TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    sections_text TEXT NOT NULL,
    qa_text TEXT NOT NULL,
    indexed_at TEXT NOT NULL,
    PRIMARY KEY (subject_id, lecture_id)
);
CREATE VIRTUAL TABLE IF NOT EXISTS lectures_fts USING fts5(
    title, sections_text, qa_text, subject_id UNINDEXED, lecture_id UNINDEXED,
    tokenize = 'trigram'
);
CREATE TRIGGER IF NOT EXISTS lectures_fts_insert AFTER INSERT ON lectures_index BEGIN
    INSERT INTO lectures_fts(rowid, title, sections_text, qa_text, subject_id, lecture_id)
    VALUES (new.rowid, new.title, new.sections_text, new.qa_text, new.subject_id, new.lecture_id);
END;
CREATE TRIGGER IF NOT EXISTS lectures_fts_delete AFTER DELETE ON lectures_index BEGIN
    DELETE FROM lectures_fts WHERE rowid = old.rowid;
END;
CREATE TRIGGER IF NOT EXISTS lectures_fts_update
AFTER UPDATE OF rowid, title, sections_text, qa_text, subject_id, lecture_id ON lectures_index BEGIN
    DELETE FROM lectures_fts WHERE rowid = old.rowid;
    INSERT INTO lectures_fts(rowid, title, sections_text, qa_text, subject_id, lecture_id)
    VALUES (new.rowid, new.title, new.sections_text, new.qa_text, new.subject_id, new.lecture_id);
END;
DELETE FROM lectures_fts;
INSERT INTO lectures_fts(rowid, title, sections_text, qa_text, subject_id, lecture_id)
SELECT rowid, title, sections_text, qa_text, subject_id, lecture_id FROM lectures_index;
PRAGMA user_version=4;
"""

SCHEMAS = (SCHEMA, SOURCE_SCHEMA, SUBJECT_EDGE_SCHEMA, LECTURE_SCHEMA)
V4_COLUMNS = {
    "sources": {"source_format": "TEXT NOT NULL DEFAULT ''", "media_meta_json": "TEXT NOT NULL DEFAULT '{}'"},
    "attempts": {"review_log_json": "TEXT"},
    "misconceptions": {"resolution_note": "TEXT NOT NULL DEFAULT ''", "resolved_at": "TEXT"},
}


def utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    if now.utcoffset() is None:
        raise ValueError("now must be a timezone-aware datetime")
    return now.astimezone(UTC)


def json_text(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _enable_wal(conn):
    deadline = monotonic() + 5.0
    while True:
        try:
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            if mode == "wal":
                return
            if conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                raise RuntimeError("SQLite could not enable WAL")
            return
        except sqlite3.OperationalError as exc:
            # SQLite can skip its busy handler during a concurrent journal-mode change.
            code = exc.sqlite_errorcode & 0xFF
            remaining = deadline - monotonic()
            if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or remaining <= 0:
                raise
            sleep(min(0.02, remaining))


V4_TRIGGERS = ("lectures_fts_insert", "lectures_fts_delete", "lectures_fts_update")
_verified_backfill_subjects: dict[str, set[str]] = {}


def _has_lecture_index(conn):
    return conn.execute(
        "SELECT count(*) FROM sqlite_master WHERE type = 'table' AND name IN ('lectures_index', 'lectures_fts')"
    ).fetchone()[0] == 2


def _has_v4_schema(conn):
    if not _has_lecture_index(conn):
        return False
    triggers = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND name IN (?, ?, ?)", V4_TRIGGERS,
        )
    }
    if triggers != set(V4_TRIGGERS):
        return False
    for table, columns in V4_COLUMNS.items():
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if not columns.keys() <= existing:
            return False
    return True


def _initialize(conn):
    def pending_schemas():
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        pending = SCHEMAS[version:]
        if version >= 3 and not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'subject_edges'"
        ).fetchone():
            pending = (SUBJECT_EDGE_SCHEMA, *pending)
        if version >= 4 and not _has_v4_schema(conn):
            pending = (*pending, LECTURE_SCHEMA)
        return pending

    if not pending_schemas():
        return
    conn.execute("BEGIN IMMEDIATE")
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    for schema in pending_schemas():
        if schema == LECTURE_SCHEMA:
            for table, columns in V4_COLUMNS.items():
                existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                for name, definition in columns.items():
                    if name not in existing:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
        # executescript() would release our transaction before executing the DDL.
        statement = ""
        for line in schema.splitlines(keepends=True):
            statement += line
            if sqlite3.complete_statement(statement):
                conn.execute(statement)
                statement = ""
    if version > conn.execute("PRAGMA user_version").fetchone()[0]:
        conn.execute(f"PRAGMA user_version={version}")
    conn.commit()


def require_writable(conn=None):
    if read_only_mode():
        raise ValueError("Server is running in read-only mode (LEARNING_READ_ONLY=1)")
    if conn is not None and conn.execute("PRAGMA query_only").fetchone()[0]:
        raise ValueError("Database connection is read-only")


@contextmanager
def connection(*, write: bool = False, read_only: bool = False):
    if write:
        require_writable()
    read_only = read_only or read_only_mode()
    path = database_path()
    if read_only:
        conn = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, isolation_level=None)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        if read_only:
            conn.execute("PRAGMA query_only=ON")
        else:
            _enable_wal(conn)
            _initialize(conn)
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield conn
        conn.commit()
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise ValueError(f"Invalid data: {exc}") from exc
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


CONCEPT_HIT = """'concept' AS kind, c.concept_id AS id, c.concept_id, c.subject_id,
                 c.title, c.summary, c.source_ref, c.mastery_state, c.fsrs_due"""
CARD_HIT = """'card' AS kind, k.card_id AS id, c.concept_id, c.subject_id,
              c.title, k.prompt, k.card_type, k.qa_passed"""


def _ensure_lecture_index(conn, subject_id=None):
    if not _has_lecture_index(conn):
        return False
    if read_only_mode() or conn.execute("PRAGMA query_only").fetchone()[0]:
        return True
    from .lectures import sync_lecture_index

    db_key = str(database_path().absolute())
    has_rows = bool(conn.execute("SELECT 1 FROM lectures_index LIMIT 1").fetchone())
    verified = _verified_backfill_subjects.setdefault(db_key, set())
    if not has_rows:
        verified.clear()
        # SQLite URI mode=ro connections may still have query_only disabled.
        conn.execute("SAVEPOINT lecture_backfill")
        try:
            result = sync_lecture_index(conn)
        except BaseException as exc:
            conn.execute("ROLLBACK TO lecture_backfill")
            if isinstance(exc, (OSError, ValueError)):
                return False
            if isinstance(exc, sqlite3.OperationalError):
                code = getattr(exc, "sqlite_errorcode", 0) or 0
                if (code & 0xFF) in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    return False
            raise
        finally:
            conn.execute("RELEASE lecture_backfill")
        if isinstance(result, dict):
            failed_subjects = set(result.get("failed_subjects") or ())
            all_subjects = {row[0] for row in conn.execute("SELECT subject_id FROM subjects")}
            verified.update(all_subjects - failed_subjects)
        return True

    indexed_subjects = {row[0] for row in conn.execute("SELECT DISTINCT subject_id FROM lectures_index")}
    if subject_id is not None:
        candidates = [subject_id] if conn.execute(
            "SELECT 1 FROM subjects WHERE subject_id = ?", (subject_id,)
        ).fetchone() else []
    else:
        candidates = [row[0] for row in conn.execute("SELECT subject_id FROM subjects ORDER BY subject_id")]
    pending_subjects = [owner for owner in candidates if owner not in indexed_subjects and owner not in verified]
    for owner in pending_subjects:
        conn.execute("SAVEPOINT lecture_backfill")
        try:
            result = sync_lecture_index(conn, subject_id=owner)
        except BaseException as exc:
            conn.execute("ROLLBACK TO lecture_backfill")
            if isinstance(exc, (OSError, ValueError)):
                continue
            if isinstance(exc, sqlite3.OperationalError):
                code = getattr(exc, "sqlite_errorcode", 0) or 0
                if (code & 0xFF) in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    return True
            raise
        finally:
            conn.execute("RELEASE lecture_backfill")
        if isinstance(result, dict) and owner not in set(result.get("failed_subjects") or ()):
            verified.add(owner)
    return True


def _search_lectures(conn, query, subject_id, limit):
    fields = ("title", "sections_text", "qa_text")
    subject_filter = " AND i.subject_id = ?" if subject_id is not None else ""
    subject_args = (subject_id,) if subject_id is not None else ()
    if len(query) < 3:
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        predicate = " OR ".join(f"f.{field} LIKE ? ESCAPE '\\'" for field in fields)
        rank, args = "0.0", (f"%{escaped}%",) * len(fields)
    else:
        predicate, rank = "lectures_fts MATCH ?", "bm25(lectures_fts, 4, 1, 1)"
        args = ('"' + query.replace('"', '""') + '"',)
    rows = conn.execute(
        f"""SELECT i.lecture_id, i.subject_id, i.title, i.vault_relative_path,
                   f.sections_text, f.qa_text, {rank} AS rank
            FROM lectures_fts f JOIN lectures_index i ON i.rowid = f.rowid
            WHERE ({predicate}){subject_filter} ORDER BY rank, i.lecture_id, i.subject_id LIMIT ?""",
        (*args, *subject_args, limit),
    )
    pattern = re.compile(re.escape(query), re.IGNORECASE)
    for row in rows:
        snippet = row["title"]
        for field in ("sections_text", "qa_text"):
            value = row[field]
            if match := pattern.search(value):
                start, end = max(0, match.start() - 65), max(match.end(), match.start() + 155)
                snippet = ("…" if start else "") + value[start:end].strip() + ("…" if end < len(value) else "")
                break
        yield {
            "kind": "lecture", "id": row["lecture_id"], "lecture_id": row["lecture_id"], "rank": row["rank"],
            "subject_id": row["subject_id"], "title": row["title"],
            "vault_relative_path": row["vault_relative_path"], "snippet": snippet,
        }


def search_knowledge(conn, query, subject_id=None, limit=20, include_answers=False, include_lectures=True):
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    query = query.strip()
    if not query or "\x00" in query:
        raise ValueError("query must be nonempty and contain no NUL characters")
    subject_filter = " AND c.subject_id = ?" if subject_id is not None else ""
    subject_params = (subject_id,) if subject_id is not None else ()
    card_columns = CARD_HIT + (", k.answer, k.rubric" if include_answers else "")
    sources = (
        (CONCEPT_HIT, "concepts AS c", "c.concept_id", "concepts_fts", "concept_id",
         ("title", "summary", "tags_text", "source_ref")),
        (card_columns, "cards AS k JOIN concepts AS c USING (concept_id)", "k.card_id", "cards_fts", "card_id",
         ("prompt", "rubric")),
    )
    exact = []
    for columns, table, identifier, _, _, _ in sources:
        row = conn.execute(
            f"SELECT {columns} FROM {table} WHERE {identifier} = ?{subject_filter}",
            (query, *subject_params),
        ).fetchone()
        if row:
            exact.append(dict(row))
    if exact:
        return {"match_type": "exact", "results": exact[:limit]}

    search_lectures = include_lectures and _ensure_lecture_index(conn)
    short_query = len(query) < 3
    ranked = []
    for columns, table, identifier, index, index_id, fields in sources:
        if short_query:
            escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            predicate = " OR ".join(f"{index}.{field} LIKE ? ESCAPE '\\'" for field in fields)
            rank, args = "0.0", (f"%{escaped}%",) * len(fields)
        else:
            predicate = f"{index} MATCH ?"
            rank, args = f"bm25({index})", ('"' + query.replace('"', '""') + '"',)
        rows = conn.execute(
            f"SELECT {columns}, {rank} AS rank FROM {table}"
            f" JOIN {index} ON {index}.{index_id} = {identifier}"
            f" WHERE ({predicate}){subject_filter} ORDER BY rank, {identifier} LIMIT ?",
            (*args, *subject_params, limit),
        )
        ranked.extend(dict(row) for row in rows)
    if search_lectures:
        ranked.extend(_search_lectures(conn, query, subject_id, limit))
    kind_order = {"concept": 0, "card": 1, "lecture": 2}
    ranked.sort(key=lambda row: (row["rank"], kind_order[row["kind"]], row["id"]))
    results = [{key: value for key, value in row.items() if key != "rank"} for row in ranked[:limit]]
    return {"match_type": "like" if short_query else "fts", "results": results}


EXTERNAL_CONTEXT = re.compile(
    r"如图|见图|本页|下图|上表|结合刚才|上述\s*ppt|as\s+shown\s+in\s+the\s+figure"
    r"|see\s+(?:the\s+)?slide|the\s+figure\s+above",
    re.IGNORECASE,
)


def upsert_cards(conn, cards, *, now=None):
    timestamp = utc_now(now).isoformat()
    warnings = []
    results = []
    for card in cards:
        card_id = card["card_id"]
        concept_id = card["concept_id"]
        if not card_id.strip():
            raise ValueError("card_id must be nonempty")
        if not conn.execute("SELECT 1 FROM concepts WHERE concept_id = ?", (concept_id,)).fetchone():
            raise ValueError(f"Unknown concept_id {concept_id!r} for card {card_id!r}")
        previous = conn.execute("SELECT * FROM cards WHERE card_id = ?", (card_id,)).fetchone()
        if previous and previous["concept_id"] != concept_id:
            raise ValueError(f"Card {card_id!r} already belongs to concept {previous['concept_id']!r}")
        options = card.get("options", [])
        issues = []
        for field in ("prompt", "answer", "rubric"):
            if not card[field].strip():
                issues.append(f"{field} must be nonempty")
        fields = {"prompt": card["prompt"], "rubric": card["rubric"]}
        fields.update({f"options[{index}].text": option["text"] for index, option in enumerate(options)
                       if isinstance(option, dict) and isinstance(option.get("text"), str)})
        for field, value in fields.items():
            if match := EXTERNAL_CONTEXT.search(value):
                issues.append(f"{field} requires external context ({match.group()!r})")
        if card["card_type"] == "mcq":
            if len(options) < 2 or any(
                not isinstance(option, dict) or not isinstance(option.get("text"), str) or not option["text"].strip()
                for option in options
            ):
                issues.append("MCQ requires at least two structured options with text")
            elif any(not isinstance(option.get("is_correct"), bool) for option in options):
                issues.append("Every MCQ option requires an explicit boolean is_correct")
            elif sum(option["is_correct"] for option in options) != 1:
                issues.append("MCQ requires exactly one correct option")
            elif any(not isinstance(option.get("misconception_tag"), str) or not option["misconception_tag"].strip()
                     for option in options if not option["is_correct"]):
                issues.append("Every MCQ distractor requires a nonempty misconception tag")
        step, quote = card.get("scaffold_step", 3), card.get("source_quote", "")
        unchanged = previous is not None and (
            all(previous[field] == card[field] for field in ("card_type", "prompt", "answer", "rubric"))
            and (previous["scaffold_step"], previous["source_quote"]) == (step, quote)
            and json.loads(previous["options_json"]) == options
        )
        qa_passed = int(not issues and card.get("qa_passed", previous["qa_passed"] if unchanged else False))
        warnings.extend({"card_id": card_id, "message": issue} for issue in issues)
        conn.execute(
            """INSERT INTO cards (card_id, concept_id, card_type, scaffold_step, prompt, options_json,
                                  answer, rubric, source_quote, qa_passed, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(card_id) DO UPDATE SET
                   card_type = excluded.card_type, scaffold_step = excluded.scaffold_step,
                   prompt = excluded.prompt, options_json = excluded.options_json,
                   answer = excluded.answer, rubric = excluded.rubric, source_quote = excluded.source_quote,
                   qa_passed = excluded.qa_passed, updated_at = excluded.updated_at""",
            (card_id, concept_id, card["card_type"], step, card["prompt"],
             json_text(options), card["answer"], card["rubric"], quote,
             qa_passed, timestamp, timestamp),
        )
        results.append({"card_id": card_id, "qa_passed": qa_passed})
    return {"upserted": len(results), "cards": results, "warnings": warnings}
