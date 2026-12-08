import hashlib
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

from learning_core import dag, db, lectures, lint, obsidian_sync, triage

NOW = datetime(2026, 1, 2, tzinfo=UTC)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("LEARNING_DB_PATH", str(tmp_path / "state.db"))
    monkeypatch.setenv("LEARNING_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.delenv("LEARNING_READ_ONLY", raising=False)


def seed(conn, subject="net", concepts=("window",)):
    dag.upsert_curriculum_dag(conn, {"subject_id": subject, "title": subject.title()}, [
        {"concept_id": key, "title": key.title()} for key in concepts
    ], [], now=NOW)


def test_v3_migration_preserves_foreign_keys_sources_and_attempts(tmp_path):
    path = tmp_path / "state.db"
    with closing(sqlite3.connect(path)) as old, old:
        old.row_factory = sqlite3.Row
        old.execute("PRAGMA foreign_keys=ON")
        for schema in (db.SCHEMA, db.SOURCE_SCHEMA, db.SUBJECT_EDGE_SCHEMA):
            old.executescript(schema)
        assert old.execute("PRAGMA user_version").fetchone()[0] == 3
        seed(old)
        old.execute(
            """INSERT INTO sources (source_id, subject_id, title, source_type, original_filename, vault_relative_path,
                                    sha256, page_count, chunk_count, byte_size, created_at, updated_at)
               VALUES ('source', 'net', 'Packet guide', 'txt', 'guide.txt', 'guide.txt', 'digest', 0, 1, 7, ?, ?)""",
            (NOW.isoformat(), NOW.isoformat()),
        )
        old.execute("""INSERT INTO source_chunks (chunk_id, source_id, subject_id, chunk_index, content, char_count)
                       VALUES ('chunk', 'source', 'net', 0, 'payload', 7)""")
        old.execute("""INSERT INTO misconceptions (misconception_id, title, pattern, correction, last_seen_at, created_at)
                       VALUES ('m', 'Mistake', 'Guess', 'Check', ?, ?)""", (NOW.isoformat(), NOW.isoformat()))
        old.execute(
            """INSERT INTO attempts (concept_id, session_id, mode, score, misconception_id, triage_action, created_at)
               VALUES ('window', 's', 'drill', 0, 'm', 'TARGET_MISCONCEPTION', ?)""", (NOW.isoformat(),),
        )
        old.execute("ALTER TABLE attempts ADD COLUMN review_log_json TEXT")
        old.execute("UPDATE attempts SET review_log_json = 'existing'")
        tables = ("subjects", "concepts", "sources", "source_chunks", "attempts", "misconceptions", "source_chunks_fts")
        previous = {table: dict(old.execute(f"SELECT * FROM {table}").fetchone()) for table in tables}

    with db.connection() as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        for table, before in previous.items():
            row = conn.execute(f"SELECT * FROM {table}").fetchone()
            assert {column: row[column] for column in before} == before
        assert tuple(conn.execute("SELECT source_format, media_meta_json FROM sources").fetchone()) == ("", "{}")
        assert tuple(conn.execute("SELECT resolution_note, resolved_at FROM misconceptions").fetchone()) == ("", None)
        assert conn.execute("SELECT content FROM source_chunks_fts WHERE source_chunks_fts MATCH 'payload'").fetchone()[0] == "payload"


def save(conn):
    return lectures.save_lecture_note(
        conn, "net", "first", "Queue theory", ["window"],
        sections=[{"heading": "Techniques", "body": "A **sliding window** handles congestion. 流控分段。"}],
        qa_entries=[{"question": "How can the sender recover?", "answer": "Use selective acknowledgments."}],
        now=NOW,
    )


def test_lecture_index_search_and_incremental_save_rename_delete(tmp_path, monkeypatch):
    root = tmp_path / "vault"
    with db.connection(write=True) as conn:
        seed(conn)
        saved = save(conn)
        file = root / saved["vault_relative_path"]
        indexed = dict(conn.execute("SELECT * FROM lectures_index").fetchone())
        assert indexed["file_sha256"] == hashlib.sha256(file.read_bytes()).hexdigest()
        assert "**" not in indexed["sections_text"]
        for query in ("sliding window", "selective acknowledgments", "sender recover", "流控"):
            result = db.search_knowledge(conn, query, "net")
            hit, = result["results"]
            assert hit["kind"] == "lecture" and hit["lecture_id"] == "first"
            assert query.casefold() in hit["snippet"].casefold()
            assert result["match_type"] == ("like" if len(query) < 3 else "fts")
        assert not db.search_knowledge(conn, "sliding window", include_lectures=False)["results"]
        assert not db.search_knowledge(conn, "sliding window", "absent")["results"]

        def unexpected_parse(*args, **kwargs):
            pytest.fail("An unchanged indexed lecture was parsed again")

        with monkeypatch.context() as scoped:
            scoped.setattr(lectures, "_read_note", unexpected_parse)
            assert lectures.sync_lecture_index(conn, subject_id="net", now=NOW + timedelta(days=1))["unchanged"] == 1
        assert dict(conn.execute("SELECT * FROM lectures_index").fetchone()) == indexed
        renamed = lectures.rename_lectures(conn, "net", [{"lecture_id": "first", "new_title": "Flow control"}], now=NOW)
        new_path = renamed["renamed"][0]["new_path"]
        assert new_path != saved["vault_relative_path"]
        assert db.search_knowledge(conn, "Flow control")["results"][0]["vault_relative_path"] == new_path
        assert not db.search_knowledge(conn, "Queue theory")["results"]
        (root / new_path).unlink()
        obsidian_sync.sync_obsidian_vault(conn, now=NOW)
        assert not db.search_knowledge(conn, "selective acknowledgments")["results"]
        assert conn.execute("SELECT count(*) FROM lectures_fts").fetchone()[0] == 0


def test_empty_lecture_index_backfills_only_on_writable_search(tmp_path, monkeypatch):
    with db.connection(write=True) as conn:
        seed(conn)
        save(conn)
        conn.execute("DELETE FROM lectures_index")
    with db.connection(read_only=True) as conn:
        assert not db.search_knowledge(conn, "sliding window")["results"]
    uri = (tmp_path / "state.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        assert not db.search_knowledge(conn, "sliding window")["results"]
        assert conn.execute("SELECT count(*) FROM lectures_index").fetchone()[0] == 0
    with db.connection(write=True) as conn:
        with monkeypatch.context() as scoped:
            scoped.setenv("LEARNING_READ_ONLY", "1")
            assert not db.search_knowledge(conn, "sliding window")["results"]
        assert db.search_knowledge(conn, "sliding window")["results"][0]["lecture_id"] == "first"


@pytest.mark.parametrize("missing_table", ["lectures_index", "lectures_fts"])
def test_v4_repairs_missing_lecture_tables(missing_table):
    with db.connection(write=True) as conn:
        seed(conn)
        save(conn)
        conn.execute(f"DROP TABLE {missing_table}")

    with db.connection(read_only=True) as conn:
        assert db.search_knowledge(conn, "wind")["results"][0]["id"] == "window"
        assert db.search_knowledge(conn, "sliding window")["results"] == []

    with db.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
        assert db.search_knowledge(conn, "sliding window")["results"][0]["lecture_id"] == "first"
        assert conn.execute("SELECT count(*) FROM lectures_fts").fetchone()[0] == 1


def test_exact_concept_and_card_search_skip_lecture_index(monkeypatch):
    def unexpected_backfill(conn):
        pytest.fail("Exact database IDs should bypass the lecture index")

    monkeypatch.setattr(db, "_ensure_lecture_index", unexpected_backfill)
    with db.connection(write=True) as conn:
        seed(conn)
        db.upsert_cards(conn, [{"card_id": "window-card", "concept_id": "window", "card_type": "flashcard",
                                "prompt": "Explain the window", "answer": "Limit", "rubric": "Name the limit"}])
        for identifier, kind in (("window", "concept"), ("window-card", "card")):
            result = db.search_knowledge(conn, identifier, "net")
            hit, = result["results"]
            assert (result["match_type"], hit["id"], hit["kind"]) == ("exact", identifier, kind)


@pytest.mark.parametrize("failure", [
    OSError, ValueError, sqlite3.SQLITE_READONLY, sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED,
    sqlite3.SQLITE_BUSY_SNAPSHOT,
])
def test_search_rolls_back_failed_lecture_backfill(monkeypatch, failure):
    def failed_backfill(conn):
        conn.execute("""INSERT INTO lectures_index VALUES
                     ('net', 'partial', 'Window lecture', 'partial.md', 'digest', '', '', 'now')""")
        if isinstance(failure, int):
            error = sqlite3.OperationalError("SQLite backfill blocked")
            error.sqlite_errorcode = failure
            raise error
        raise failure("Vault unavailable")

    monkeypatch.setattr(lectures, "sync_lecture_index", failed_backfill)
    with db.connection(write=True) as conn:
        seed(conn)
        db.upsert_cards(conn, [{"card_id": "quiz", "concept_id": "window", "card_type": "flashcard",
                                "prompt": "Explain the window", "answer": "Limit", "rubric": "Name the limit"}])
        hits = db.search_knowledge(conn, "wind")["results"]
        assert {(hit["kind"], hit["id"]) for hit in hits} == {("concept", "window"), ("card", "quiz")}
        assert not conn.execute("SELECT 1 FROM lectures_index").fetchone()
        assert not conn.execute("SELECT 1 FROM lectures_fts").fetchone()
        with pytest.raises(sqlite3.OperationalError, match="no such savepoint"):
            conn.execute("RELEASE lecture_backfill")


def test_attachment_audit_accepts_markdown_titles_and_checks_backslash_paths(tmp_path):
    with db.connection(write=True) as conn:
        seed(conn)
        lecture = lectures.save_lecture_note(conn, "net", "first", "Queue theory", ["window"], sections=[{
            "heading": "Attachments",
            "body": '[Demo](06_附件/demos/demo.html "Example (caption)")\n'
                    "![Diagram](<06_附件/images/queue diagram.png> 'Queue caption')\n"
                    r"[[06_附件\images\missing.png]]",
        }], now=NOW)
        project = (tmp_path / "vault" / lecture["vault_relative_path"]).parent.parent
        for file in (project / "06_附件/demos/demo.html", project / "06_附件/images/queue diagram.png"):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()

        hit, = lint.audit_knowledge_base(conn, "net", now=NOW)["broken_lecture_attachments"]
        assert hit["attachment_path"] == (project.relative_to(tmp_path / "vault") / "06_附件/images/missing.png").as_posix()


def test_scoped_audit_checks_cross_subject_misconception_evidence():
    with db.connection(write=True) as conn:
        seed(conn)
        seed(conn, "other", ("outside",))
        for concept_id in ("window", "outside"):
            triage.record_attempt(conn, concept_id, "s", "drill", 0, error_type="misconception",
                                  misconception_id="cross-subject", now=NOW)

        for concept_id in ("window", "outside"):
            for minutes in (1, 2):
                triage.record_attempt(conn, concept_id, "s", "drill", 2, now=NOW + timedelta(minutes=minutes))
            resolutions = lint.audit_knowledge_base(conn, "net", now=NOW)["resolvable_misconceptions"]
            if concept_id == "window":
                assert resolutions == []
            else:
                assert resolutions == [{"misconception_id": "cross-subject", "reason": "clean_retests"}]


def test_zero_token_audit_finds_six_categories_and_respects_scope(tmp_path):
    with db.connection(write=True) as conn:
        seed(conn, concepts=("orphan", "leech", "repair", "pending"))
        seed(conn, "other", ("outside",))
        db.upsert_cards(conn, [{
            "card_id": f"card-{key}", "concept_id": key, "card_type": "flashcard",
            "prompt": "Explain flow control.", "answer": "It limits sending", "rubric": "Name the limit",
            "qa_passed": key != "orphan",
        } for key in ("orphan", "leech", "repair", "pending")], now=NOW)
        for i in range(3):
            triage.record_attempt(conn, "leech", "l", "drill", 1, now=NOW + timedelta(hours=i))
        triage.record_attempt(conn, "leech", "l", "drill", 3, is_simulated=True, now=NOW)
        for key in ("repair", "pending"):
            triage.record_attempt(conn, key, key, "drill", 0, error_type="misconception",
                                  misconception_id=f"m-{key}", now=NOW)
            for i in range(2):
                triage.record_attempt(conn, key, key, "drill", 2, hint_tier_used=int(key == "pending"),
                                      now=NOW + timedelta(minutes=i + 1))
        lecture = lectures.save_lecture_note(conn, "net", "first", "Queue theory", ["repair"], demos=[
            {"path": "06_附件/demos/missing.html"},
        ], sections=[{"heading": "Diagram", "body": "![[06_附件/images/absent.png]]"}], now=NOW)
        obsidian_sync.sync_obsidian_vault(conn, now=NOW)
        missing = conn.execute("SELECT file_path FROM sync_state WHERE entity_key='concept:repair'").fetchone()[0]
        (tmp_path / "vault" / missing).unlink()
        report = lint.audit_knowledge_base(conn, "net", now=NOW)
        assert lint.audit_knowledge_base(conn, "net", now=NOW) == report
        assert report["summary"] == {
            "orphan_concepts": 1, "leech_concepts": 1, "stalled_draft_cards": 1,
            "resolvable_misconceptions": 1, "broken_lecture_attachments": 2, "stale_sync_entries": 1,
        }
        assert report["orphan_concepts"][0]["concept_id"] == "orphan"
        assert report["leech_concepts"][0]["concept_id"] == "leech"
        assert report["stalled_draft_cards"][0]["card_id"] == "card-orphan"
        assert report["resolvable_misconceptions"] == [{"misconception_id": "m-repair", "reason": "clean_retests"}]
        assert report["broken_lecture_attachments"][0]["vault_relative_path"] == lecture["vault_relative_path"]
        assert report["stale_sync_entries"][0]["entity_key"] == "concept:repair"
        assert len(report["recommended_actions"]) == 6
