import hashlib
import json
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from learning_core import dag, db, server, sources


@pytest.fixture(autouse=True)
def isolated_paths(monkeypatch, tmp_path):
    monkeypatch.setenv("LEARNING_DB_PATH", str(tmp_path / "data" / "state.db"))
    monkeypatch.setenv("LEARNING_VAULT_PATH", str(tmp_path / "vault"))


def seed(conn):
    for key, folder in [("net", "计算机网络"), ("other", "另一个科目")]:
        dag.upsert_curriculum_dag(conn, {"subject_id": key, "title": key, "folder_name": folder}, [
            {"concept_id": f"{key}-concept", "title": "Network layers"},
        ])


def project_root(tmp_path):
    return tmp_path / "vault" / "Projects" / "计算机网络" / "01_资料索引"


def write_pdf(path):
    writer = PdfWriter()
    for text in ("An Ethernet frame crosses a bridge.", None, "Routers forward IP packets."):
        page = writer.add_blank_page(width=300, height=300)
        if text is None:
            continue
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            })}),
        })
        content = DecodedStreamObject()
        content.set_data(f"BT /F1 12 Tf 10 50 Td ({text}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(content)
    writer.write(path)


def test_pdf_original_page_citations_and_ocr_warning(tmp_path):
    path = tmp_path / "网络.pdf"
    write_pdf(path)
    with db.connection(write=True) as conn:
        seed(conn)
        result = sources.save_source_material(conn, "net", "计算机网络", source_path=str(path))
        assert result["page_count"] == 3 and result["chunk_count"] == 2
        assert "2" in result["warnings"][0] and "OCR" in result["warnings"][0]
        archived = tmp_path / "vault" / result["vault_relative_path"]
        assert archived.read_bytes() == path.read_bytes()
        assert result["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert result["file_uri"] == archived.as_uri()
        assert "3 页" in (tmp_path / "vault" / result["catalog_path"]).read_text(encoding="utf-8")
        frame, = sources.search_sources(conn, "ethernet frame")["results"]
        assert frame["page_num"] == 1 and frame["citation"] == "《计算机网络》p.1"
        query = sources.search_sources(conn, "IP", subject_id="net", source_id=result["source_id"])
        ip, = query["results"]
        assert query["match_type"] == "like"
        assert ip["page_num"] == 3 and ip["citation"] == "《计算机网络》p.3"
        assert ip["file_uri"] == result["file_uri"] and "IP packets" in ip["excerpt"]
        assert not sources.search_sources(conn, "ethernet", "other")["results"]
        assert not sources.search_sources(conn, "ethernet", source_id="other")["results"]


def test_save_source_for_subject_stub():
    server.upsert_curriculum_dag({"subject_id": "stub", "title": "New subject"}, concepts=[])
    saved = server.save_source_material("stub", "Notes", content_text="Read these notes before planning.")
    with db.connection() as conn:
        assert not conn.execute("SELECT 1 FROM concepts WHERE subject_id = 'stub'").fetchone()
        hit, = sources.search_sources(conn, "before planning", subject_id="stub")["results"]
    assert hit["source_id"] == saved["source_id"]


@pytest.mark.parametrize("renamed", [False, True], ids=["deleted", "renamed"])
def test_dedup_recovers_missing_archive_path(tmp_path, renamed):
    content = "A unique archived source."
    with db.connection(write=True) as conn:
        seed(conn)
        saved = sources.save_source_material(conn, "net", "Original", content_text=content, filename="original.txt")
        vault = tmp_path / "vault"
        original = vault / saved["vault_relative_path"]
        expected = original.with_name("moved.txt") if renamed else original
        if renamed:
            original.rename(expected)
            # This file sorts first and has the right size, but a different digest.
            original.with_name("a-decoy.txt").write_text("X" * len(content), encoding="utf-8")
        else:
            original.unlink()
        recovered = sources.save_source_material(conn, "net", "Updated", content_text=content, filename="new.txt")
        relative = expected.relative_to(vault).as_posix()
        assert recovered["deduplicated"] and recovered["source_id"] == saved["source_id"]
        assert recovered["vault_relative_path"] == relative and recovered["file_uri"] == expected.as_uri()
        assert expected.read_text(encoding="utf-8") == content
        assert original.exists() == (not renamed)
        assert not original.with_name("new.txt").exists()
        catalog = (vault / recovered["catalog_path"]).read_text(encoding="utf-8")
        assert f"[[{relative}|Updated]]" in catalog
        if renamed:
            assert "original.txt" not in catalog
        hit, = sources.search_sources(conn, "archived source")["results"]
        assert hit["vault_relative_path"] == relative
        assert len(sources.list_sources(conn, "net")) == 1


@pytest.mark.parametrize("error", [None, KeyError, TypeError, IndexError])
def test_malformed_pdf_reports_value_error_without_archiving(tmp_path, monkeypatch, error):
    path = tmp_path / "malformed.pdf"
    path.write_bytes(b"%PDF-1.7\nmissing xref and trailer\n")
    if error:
        class MalformedPage:
            def extract_text(self):
                raise error("malformed page resources")

        monkeypatch.setattr(sources, "PdfReader", lambda _stream: SimpleNamespace(pages=[MalformedPage()]))
    with db.connection(write=True) as conn:
        seed(conn)
        with pytest.raises(ValueError, match="^Could not read PDF:"):
            sources.save_source_material(conn, "net", "Malformed", source_path=str(path))
        assert not sources.list_sources(conn, "net")
        assert not project_root(tmp_path).exists()


def test_markdown_dedup_catalog_preservation_and_fts_refresh(tmp_path):
    directory = project_root(tmp_path)
    directory.mkdir(parents=True)
    catalog = directory / "00_资料库目录.md"
    before = b"\xef\xbb\xbf---\r\ntags: [personal]\r\n---\r\nHandwritten\r\n```md\r\n<!-- LEARNING_CORE:START -->\r\n```\r\n"
    after = b"\r\nKeep this footer\n"
    catalog.write_bytes(before + sources.START.encode() + b"\r\nold\r\n" + sources.END.encode() + after)
    roadmap = directory / "00_路线与必读清单.md"
    roadmap.write_bytes(b"Untouched\r\n")
    markdown = '# 帧转发\n\n以太网帧转发使用 MAC。\n\n## 栈结构\n\n用栈处理数据与 "push" 操作。\n\n```md\n## fenced\n```'
    with db.connection(write=True) as conn:
        seed(conn)
        saved = sources.save_source_material(conn, "net", "Old networking title", content_text=markdown,
                                             filename="guide.md", tags=["old"])
        chunks = conn.execute("SELECT * FROM source_chunks ORDER BY chunk_index").fetchall()
        assert [(row["section_title"], row["page_num"]) for row in chunks] == [("帧转发", None), ("栈结构", None)]
        assert "## fenced" in chunks[1]["content"]
        assert all(row["char_count"] == len(row["content"]) for row in chunks)
        for term, section in [("帧转发", "帧转发"), ("帧", "帧转发"), ("栈", "栈结构"), ('"push"', "栈结构")]:
            hit, = sources.search_sources(conn, term)["results"]
            assert hit["section_title"] == section
            assert hit["citation"] == f"《Old networking title》 § {section}"
        for literal in ("_", "%", '" OR content:*'):
            assert not sources.search_sources(conn, literal)["results"]
        duplicate = sources.save_source_material(conn, "net", "New guide title", content_text=markdown,
                                                  filename="renamed.md", tags=["new"], source_url="https://example.test/")
        assert duplicate["deduplicated"] and duplicate["source_id"] == saved["source_id"]
        assert duplicate["vault_relative_path"] == saved["vault_relative_path"]
        assert len(list((directory / "sources").iterdir())) == 1
        assert conn.execute("SELECT count(*) FROM source_chunks_fts").fetchone()[0] == 2
        row = conn.execute("SELECT tags_json, original_filename, source_url FROM sources").fetchone()
        assert (json.loads(row[0]), row[1], row[2]) == (["new"], "guide.md", "https://example.test/")
        assert not sources.search_sources(conn, "Old networking title")["results"]
        assert sources.search_sources(conn, "New guide title", limit=1)["results"][0]["title"] == "New guide title"
        separate = sources.save_source_material(conn, "other", "Same bytes", content_text=markdown, filename="guide.md")
        assert separate["sha256"] == saved["sha256"] and separate["source_id"] != saved["source_id"]
        assert len(sources.list_sources(conn)) == 2
        assert sources.list_sources(conn, "net")[0]["file_uri"] == saved["file_uri"]
    assert catalog.read_bytes().startswith(before + sources.START.encode() + b"\r\n")
    assert catalog.read_bytes().endswith(sources.END.encode() + after)
    assert b"renamed.md" not in catalog.read_bytes() and b"New guide title" in catalog.read_bytes()
    assert roadmap.read_bytes() == b"Untouched\r\n"


def test_text_windows_filename_collision_and_fts_cascade(tmp_path):
    text = "Short opening paragraph.\n\n" + "A long paragraph of words. " * 150 + "\n\nTrailing Unix% note."
    with db.connection(write=True) as conn:
        seed(conn)
        original = sources.save_source_material(conn, "net", "Text", content_text=text, filename="CON.txt")
        twin = sources.save_source_material(conn, "net", "Second", content_text="other bytes", filename="CON.txt")
        assert original["vault_relative_path"].endswith("/_CON.txt") and twin["vault_relative_path"] != original["vault_relative_path"]
        rows = conn.execute("SELECT * FROM source_chunks WHERE source_id = ? ORDER BY chunk_index", (original["source_id"],)).fetchall()
        assert len(rows) > 2 and rows[0]["content"] == "Short opening paragraph."
        assert all(row["char_count"] <= sources.CHUNK_SIZE and row["page_num"] is None for row in rows)
        assert sources.search_sources(conn, "%")["results"][0]["source_id"] == original["source_id"]
        conn.execute("UPDATE source_chunks SET content = 'Replacement passage' WHERE chunk_id = ?", (rows[0]["chunk_id"],))
        assert sources.search_sources(conn, "Replacement passage")["results"]
        conn.execute("DELETE FROM sources WHERE source_id = ?", (original["source_id"],))
        assert conn.execute("SELECT count(*) FROM source_chunks_fts WHERE source_id = ?", (original["source_id"],)).fetchone()[0] == 0
        assert (tmp_path / "vault" / twin["vault_relative_path"]).read_bytes() == b"other bytes"


def test_rejects_traversal_invalid_sources_and_size_limits(tmp_path):
    text = tmp_path / "sample.txt"
    text.write_text("Readable text", encoding="utf-8")
    large_pdf = tmp_path / "large.pdf"
    with large_pdf.open("wb") as file:
        file.truncate(30 * sources.MIB + 1)
    with db.connection(write=True) as conn:
        seed(conn)
        cases = [
            ({}, "exactly one"),
            ({"source_path": str(text), "content_text": "both"}, "exactly one"),
            ({"source_path": str(tmp_path / "sub" / ".." / text.name)}, "parent directories"),
            ({"content_text": "data", "filename": "../escape.txt"}, "single file name"),
            ({"content_text": "data", "filename": "C:escape.txt"}, "single file name"),
            ({"content_text": "\x00"}, "readable text"),
            ({"content_text": "x" * (5 * sources.MIB + 1)}, "5 MiB"),
            ({"source_path": str(large_pdf)}, "30 MiB"),
        ]
        for arguments, match in cases:
            with pytest.raises(ValueError, match=match):
                sources.save_source_material(conn, "net", "Bad input", **arguments)
        assert not sources.list_sources(conn)
        assert not project_root(tmp_path).exists()


def test_source_and_archive_symlinks_are_rejected(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    real = outside / "data.txt"
    real.write_bytes(b"keep me")
    link = tmp_path / "alias"
    directory = project_root(tmp_path)
    directory.mkdir(parents=True)
    try:
        if os.name == "nt":
            from _winapi import CreateJunction

            CreateJunction(str(outside), str(link))
            CreateJunction(str(outside), str(directory / "sources"))
        else:
            link.symlink_to(outside, target_is_directory=True)
            (directory / "sources").symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Symlinks unavailable: {exc}")
    with db.connection(write=True) as conn:
        seed(conn)
        with pytest.raises(ValueError, match="symlinks"):
            sources.save_source_material(conn, "net", "Bad", source_path=str(link / real.name))
        with pytest.raises(ValueError, match="symlinks"):
            sources.save_source_material(conn, "net", "Bad", content_text="escape", filename="data.txt")
        assert not sources.list_sources(conn)
    assert real.read_bytes() == b"keep me"


def test_catalog_conflict_rolls_back_archive_and_index(tmp_path):
    directory = project_root(tmp_path)
    directory.mkdir(parents=True)
    catalog = directory / "00_资料库目录.md"
    original = (sources.START + "\nHandwritten with an unclosed marker\n").encode()
    catalog.write_bytes(original)
    with db.connection(write=True) as conn:
        seed(conn)
        with pytest.raises(ValueError, match="ambiguous managed markers"):
            sources.save_source_material(conn, "net", "Test", content_text="Unique passage")
        assert not sources.list_sources(conn)
        assert not sources.search_sources(conn, "Unique passage")["results"]
    assert catalog.read_bytes() == original and not (directory / "sources").exists()


def test_concurrent_resaves_create_one_archive(tmp_path):
    with db.connection(write=True) as conn:
        seed(conn)

    def save(index):
        return server.save_source_material("net", f"Concurrent title {index}", content_text="Shared source")

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(save, range(4)))
    assert len({row["source_id"] for row in results}) == 1
    assert sum(not row["deduplicated"] for row in results) == 1
    assert len(list((project_root(tmp_path) / "sources").iterdir())) == 1


def test_additive_migration_preserves_existing_learning_data(tmp_path):
    path = tmp_path / "data" / "state.db"
    path.parent.mkdir()
    with sqlite3.connect(path) as v1:
        v1.row_factory = sqlite3.Row
        v1.executescript(db.SCHEMA)
        assert v1.execute("PRAGMA user_version").fetchone()[0] == 1
        v1.executescript(db.SUBJECT_EDGE_SCHEMA)
        seed(v1)
        db.upsert_cards(v1, [{"card_id": "q", "concept_id": "net-concept", "card_type": "flashcard",
                              "prompt": "How do routers work?", "answer": "Forward packets", "rubric": "Name IP"}])
        v1.execute(
            """INSERT INTO attempts (concept_id, card_id, session_id, mode, score, triage_action, created_at)
               VALUES ('net-concept', 'q', 'migration', 'drill', 2, 'ADVANCE_OR_SPACE', '2025-01-01T00:00:00+00:00')"""
        )
        v1.execute(
            """INSERT INTO sync_state (entity_key, file_path, last_synced_hash, last_synced_at)
               VALUES ('project:net', 'Projects/计算机网络/00_知识地图 - net.md', '', '2025-01-01T00:00:00+00:00')"""
        )
        history = {table: [dict(row) for row in v1.execute(f"SELECT * FROM {table}")]
                   for table in ("subjects", "concepts", "cards", "attempts", "sync_state", "concepts_fts", "cards_fts")}
        v1.execute("DROP TABLE subject_edges")
        v1.execute("PRAGMA user_version=1")
    lecture = tmp_path / "vault/Projects/计算机网络/02_课程讲义/Introduction.md"
    lecture.parent.mkdir(parents=True)
    original_lecture = (
        b"---\ntype: lecture\nsubject_id: net\nlecture_id: intro\ntitle: Introduction\n"
        b"concept_ids: [net-concept]\n---\n\n<!-- learning-core:auto:start -->\n"
        b"## Networking\n\nPacket forwarding and recursive routing.\n<!-- learning-core:auto:end -->\n"
    )
    lecture.write_bytes(original_lecture)
    with db.connection(write=True) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
        for table, rows in history.items():
            migrated = conn.execute(f"SELECT * FROM {table}").fetchall()
            assert [{key: row[key] for key in before} for row, before in zip(migrated, rows, strict=True)] == rows
        assert not sources.list_sources(conn)
        sources.save_source_material(conn, "net", "After migration", content_text="Packets are forwarded")
    with db.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
        assert len(sources.list_sources(conn)) == 1
        assert db.search_knowledge(conn, "recursive routing")["results"][0]["lecture_id"] == "intro"
    assert lecture.read_bytes() == original_lecture
