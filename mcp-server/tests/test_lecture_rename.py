import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath

import pytest

from learning_core import db, lectures, server
from learning_core.lecture_rename_journal import JOURNAL_NAME

NOW = datetime(2026, 12, 8, tzinfo=UTC)


@pytest.fixture
def vault(tmp_path, monkeypatch):
    root = tmp_path / "vault"
    monkeypatch.setenv("LEARNING_DB_PATH", str(tmp_path / "state.db"))
    monkeypatch.setenv("LEARNING_VAULT_PATH", str(root))
    server.upsert_curriculum_dag({"subject_id": "core", "title": "Core"}, [
        {"concept_id": "a", "title": "Basics"}, {"concept_id": "b", "title": "Counterparts"},
    ])
    server.upsert_curriculum_dag({"subject_id": "peer", "title": "Peer"}, [{"concept_id": "p", "title": "Peer concept"}])
    return root


def add(lecture_id, title, concepts=("a",), related=(), **kwargs):
    return server.save_lecture_note("core", lecture_id, title, list(concepts),
                                    related_lecture_ids=list(related), **kwargs)


def rename(lecture_id, title):
    return {"lecture_id": lecture_id, "new_title": title}


def snapshot(root):
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def test_renumber_shift_preserves_note_bytes_and_rewrites_vault_links(vault, tmp_path):
    first = add("intro", "00-1 Basics", ("a", "p"), ("one",),
                sections=[{"heading": "Intro", "body": "A section\n\n> With formatting"}],
                qa_entries=[{"question": "Why?", "answer": "Because it works."}])
    one = add("one", "01 Basics", related=("two",), sections=[{"heading": "One", "body": "one"}])
    two = add("two", "02 Basics", ("b",), sections=[{"heading": "Two", "body": "two"}])
    add("peer-note", "专题 01 Overview", related=("intro",))
    server.save_learning_artifact(
        "core", "demo_html", "sample.html", content_text="<h1>Demo</h1>", title="Demo", lecture_id="intro",
    )
    image = tmp_path / "sample.png"
    image.write_bytes(bytes.fromhex("89504e470d0a1a0a"))
    server.save_learning_artifact(
        "core", "image_copy", "sample.png", source_path=str(image), title="Caption", lecture_id="intro",
    )
    server.sync_obsidian_vault()
    original = vault / first["vault_relative_path"]
    suffix = "\r\n\r\n私有笔记  \r\n> Keep this\nno final newline"
    old_body = original.read_text(encoding="utf-8").replace("\n", "\r\n")
    old_body = "\ufeff" + old_body.replace("title:", "extra: untouched # comment\r\ntitle:", 1) + suffix
    original.write_bytes(old_body.encode("utf-8"))

    original_link = PurePosixPath(first["vault_relative_path"]).with_suffix("").as_posix()
    ticks = chr(96) * 3
    before_aux = (
        f"[[{original_link}.md#Proof|Old alias]]\r\n"
        f"![[{original_link}#^block]]\r\n"
        "[[00-1 Basics|Short alias]]\r\n"
        "[[01 Basics#Ambiguous]]\r\n"
        "[[02 Basics.md|Unique]]\r\n"
        f"{ticks}{chr(96)}md\r\n[[00-1 Basics]]\r\n{ticks}\r\n[[02 Basics]]\r\n{ticks}{chr(96)}\r\n"
        "~~~\r\n[[02 Basics]]\r\n~~~\r\n"
        f"> {ticks}md\r\n> [[00-1 Basics]]\r\n> {ticks}\r\n"
        f"- {ticks}md\r\n  [[00-1 Basics]]\r\n  {ticks}\r\n"
        "\x60[[00-1 Basics]]\x60 and \\[[02 Basics]]\r\n"
        "[[Another/" + original_link + "]]\r\n"
    )
    manual = vault / "Elsewhere" / "handwritten.md"
    manual.parent.mkdir()
    manual.write_bytes(before_aux.encode("utf-8"))
    (manual.parent / "01 Basics.md").write_bytes(b"This duplicate makes the bare link ambiguous.")
    config = vault / ".obsidian/ignore.md"
    config.write_bytes(b"[[00-1 Basics]]")
    canvas = vault / "Projects/Core/00_知识地图.canvas"
    original_canvas = json.loads(canvas.read_bytes())
    original_canvas["nodes"].append({"id": "handmade", "type": "text", "text": "My annotation",
                                     "x": 28, "y": 3, "width": 8, "height": 9})
    original_canvas["edges"].append({"id": "custom", "fromNode": "handmade", "toNode": "lc:lecture:intro"})
    for node in original_canvas["nodes"]:
        if node["id"] == "lc:lecture:intro":
            node.update(x=2049, y=-1290, width=567, height=312, custom="value")
    canvas.write_text(json.dumps(original_canvas), encoding="utf-8")

    before = server.studio_get_lecture("core", "intro")
    with db.connection(write=True) as conn:
        result = lectures.rename_lectures(conn, "core", [
            rename("intro", " 01 Basics "), rename("one", "02 Basics"), rename("two", "03 Basics"),
        ], now=NOW)
    assert not result["warnings"]
    assert [item["old_path"] for item in result["renamed"]] == [
        first["vault_relative_path"], one["vault_relative_path"], two["vault_relative_path"],
    ]
    assert [PurePosixPath(item["new_path"]).name for item in result["renamed"]] == [
        "01 Basics.md", "02 Basics.md", "03 Basics.md",
    ]
    assert not original.exists() and not list(vault.rglob(".lc-rename-*.tmp"))
    by_id = {item["lecture_id"]: item for item in result["renamed"]}
    data = (vault / by_id["intro"]["new_path"]).read_bytes()
    assert data.startswith(b"\xef\xbb\xbf") and data.endswith(suffix.encode("utf-8"))
    assert b"extra: untouched # comment\r\n" in data and b"\r\n# 01 Basics\r\n" in data
    assert NOW.isoformat().encode() in data
    after = server.studio_get_lecture("core", "intro")
    for key in ("sections", "qa_entries", "demos", "images", "concept_ids", "user_notes_present"):
        assert before[key] == after[key]
    assert after["lecture_id"] == "intro" and after["title"] == "01 Basics"
    for key, title in (("one", "02 Basics"), ("two", "03 Basics")):
        detail = server.studio_get_lecture("core", key)
        assert detail["title"] == title and detail["sections"][0]["body"] == key

    new_link = PurePosixPath(by_id["intro"]["new_path"]).with_suffix("").as_posix()
    expected = before_aux.replace(f"[[{original_link}.md#", f"[[{new_link}.md#").replace(
        f"[[{original_link}#^", f"[[{new_link}#^",
    ).replace("[[00-1 Basics|Short alias]]", f"[[{new_link}|Short alias]]").replace(
        "[[02 Basics.md|Unique]]", "[[03 Basics.md|Unique]]",
    )
    assert manual.read_bytes() == expected.encode("utf-8")
    assert config.read_bytes() == b"[[00-1 Basics]]"
    assert "Elsewhere/handwritten.md" in result["rewritten_files"]
    for path in ("Projects/Core/03_概念卡/Basics.md", "Projects/Peer/03_概念卡/Peer concept.md",
                 "Projects/Core/02_课程讲义/专题 01 Overview.md"):
        assert f"[[{new_link}|01 Basics]]" in (vault / path).read_text(encoding="utf-8")
        assert path in result["rewritten_files"]
    for node in original_canvas["nodes"]:
        lecture_id = node["id"].removeprefix("lc:lecture:")
        if node["id"].startswith("lc:lecture:") and lecture_id in by_id:
            node["file"] = by_id[lecture_id]["new_path"]
    assert json.loads(canvas.read_bytes()) == original_canvas


def test_rename_rejects_invalid_inputs_and_case_insensitive_collisions(vault):
    first = add("a", "Start")
    add("b", "Middle")
    server.save_lecture_note("peer", "peer", "Elsewhere", ["p"])
    directory = (vault / first["vault_relative_path"]).parent
    (directory / "Private.md").write_bytes(b"Preserve this file.")
    original = snapshot(vault)
    for updates, message in [
        ([], "at least one"), ([rename("a", "X"), rename("a", "Y")], "Duplicate lecture_id"),
        ([rename("a", " ")], "Empty new_title"), ([rename("peer", "New")], "Unknown lecture_id"),
        ([rename("a", "middle")], "collision"), ([rename("a", "PRIVATE")], "collision"),
        ([rename("a", "duplicate"), rename("b", "DUPLICATE")], "collision"),
    ]:
        with pytest.raises(ValueError, match=message):
            server.rename_lectures("core", updates)
        assert snapshot(vault) == original
    with pytest.raises(ValueError, match="Unknown subject"):
        server.rename_lectures("missing", [rename("a", "New")])
    data = server.rename_lectures("core", [rename("a", "start")])
    result, = data["renamed"]
    assert result["new_path"].endswith("/start.md") and result["old_path"].endswith("/Start.md")
    assert "start.md" in {path.name for path in directory.iterdir()}
    assert server.get_lecture_note("core", "a")["title"] == "start"


@pytest.mark.parametrize("failure", ["publish", "concept", "canvas"])
def test_failed_renumber_rolls_back_swaps_links_canvas_and_tracking(vault, monkeypatch, failure):
    add("a", "01 Alpha", related=("b",))
    add("b", "02 Beta", ("b",))
    server.sync_obsidian_vault()
    (vault / "Personal.md").write_bytes(b"[[01 Alpha]] and [[02 Beta#Section]]")
    original = snapshot(vault)
    write = lectures._atomic_write

    def fail_once(path, content, previous, **kwargs):
        if (
            failure == "publish" and path.name == "02 Beta.md" and previous is None
            or failure == "concept" and path.name == "Basics.md" and b"|02 Beta]]" in content
            or failure == "canvas" and path.suffix == ".canvas"
        ):
            raise OSError(f"simulated {failure} failure")
        return write(path, content, previous, **kwargs)

    def rows(conn):
        return [tuple(row) for row in conn.execute("SELECT * FROM sync_state ORDER BY entity_key")]

    with db.connection(write=True) as conn:
        tracked = rows(conn)
        monkeypatch.setattr(lectures, "_atomic_write", fail_once)
        with pytest.raises(OSError, match=f"simulated {failure} failure"):
            lectures.rename_lectures(conn, "core", [rename("a", "02 Beta"), rename("b", "01 Alpha")],
                                     now=NOW + timedelta(days=1))
        assert rows(conn) == tracked
    assert snapshot(vault) == original


def test_renaming_excludes_archived_and_user_owned_notes(vault):
    first = add("a", "00-1 Basics")
    old_link = PurePosixPath(first["vault_relative_path"]).with_suffix("").as_posix()
    data = f"## Source content\n\n[[{old_link}]] and [[00-1 Basics]].\n"
    source = server.save_source_material("core", "Original notes", content_text=data, filename="original.md")
    protected = [vault / source["vault_relative_path"], vault / "Projects/Core/01_资料索引/00_路线与必读清单.md"]
    for name in (".obsidian", ".trash", ".git", "node_modules"):
        protected.append(vault / name / "Keep.md")
    for path in protected[1:]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.encode("utf-8"))
    originals = {path: path.read_bytes() for path in protected}
    server.rename_lectures("core", [rename("a", "01 Basics")])
    assert {path: path.read_bytes() for path in protected} == originals
    repeated = server.save_source_material("core", "Original notes", content_text=data, filename="original.md")
    assert repeated["deduplicated"] and repeated["source_id"] == source["source_id"]
    assert not repeated["warnings"]


def test_dry_run_previews_casefolded_paths_canvas_and_link_code_exclusions(vault, tmp_path):
    first = add("a", "00-1 Basics")
    server.sync_obsidian_vault()
    full_variant = "projects/core/02_课程讲义/00-1 basics"
    new = "Projects/Core/02_课程讲义/01 Basics"
    old = "[[00-1 Basics]]"
    text = (
        f"[[{full_variant}.md#Heading|Alias]]\r\n"
        f"| [[{full_variant}\\|Alias]] | [[00-1 Basics#Proof\\|Alias]] |\r\n"
        f"\r\n    {old}\r\n\t{old}\r\n\r\n"
        f"<code class='inline'>{old}</code> {old}\r\n"
        f"<PRE>\r\n{old}\r\n</PRE> {old}\r\n"
        f"- Example\r\n    {old}\r\n"
    )
    expected = (
        f"[[{new}.md#Heading|Alias]]\r\n"
        f"| [[{new}\\|Alias]] | [[01 Basics#Proof\\|Alias]] |\r\n"
        f"\r\n    {old}\r\n\t{old}\r\n\r\n"
        f"<code class='inline'>{old}</code> [[01 Basics]]\r\n"
        f"<PRE>\r\n{old}\r\n</PRE> [[01 Basics]]\r\n"
        "- Example\r\n    [[01 Basics]]\r\n"
    )
    manual = vault / "Personal.md"
    manual.write_bytes(text.encode("utf-8"))
    canvas = vault / "Projects/Core/00_知识地图.canvas"
    board = json.loads(canvas.read_bytes())
    board["nodes"].append({"id": "custom", "type": "file", "file": full_variant + ".md",
                           "x": 41, "y": 19, "width": 300, "height": 180})
    canvas.write_text(json.dumps(board), encoding="utf-8")
    (vault / first["vault_relative_path"]).with_name("Clash.md").write_text("Private", encoding="utf-8")
    original, sqlite_bytes = snapshot(vault), (tmp_path / "state.db").read_bytes()
    updates = [rename("a", "01 Basics")]
    preview = server.rename_lectures("core", updates, dry_run=True)
    assert preview["dry_run"] and not preview["warnings"]
    assert {"Personal.md", "Projects/Core/00_知识地图.canvas", new + ".md"} <= set(preview["rewritten_files"])
    assert snapshot(vault) == original and (tmp_path / "state.db").read_bytes() == sqlite_bytes
    assert (vault / first["vault_relative_path"]).exists() and not (vault / (new + ".md")).exists()
    with pytest.raises(ValueError, match="collision"):
        server.rename_lectures("core", [rename("a", "clash")], dry_run=True)
    result = server.rename_lectures("core", updates)
    assert result == {**preview, "dry_run": False}
    assert manual.read_bytes() == expected.encode("utf-8")
    assert json.loads(canvas.read_bytes())["nodes"][-1] == {**board["nodes"][-1], "file": new + ".md"}
    assert not list(vault.rglob(".lc-rename-*"))


@pytest.mark.parametrize("failed_file", ["02 Beta.md", "00_知识地图.canvas"])
def test_scan_recovers_after_process_exit_during_rename(vault, failed_file):
    first = add("a", "01 Alpha", related=("b",))
    add("b", "02 Beta", ("b",))
    server.sync_obsidian_vault()
    (vault / "Personal.md").write_bytes(b"[[01 Alpha]] and [[02 Beta]]")
    original = snapshot(vault)
    source = vault / first["vault_relative_path"]
    child = subprocess.run([sys.executable, "-c", f"""
import os
from learning_core import lectures, server
write = lectures._atomic_write
def interrupted(path, content, previous, **kwargs):
    if path.name == {failed_file!r} and path.suffix == ".md":
        os._exit(73)
    write(path, content, previous, **kwargs)
    if path.name == {failed_file!r} and path.suffix == ".canvas":
        os._exit(73)
lectures._atomic_write = interrupted
server.rename_lectures("core", [
    {{"lecture_id": "a", "new_title": "02 Beta"}}, {{"lecture_id": "b", "new_title": "03 Gamma"}},
])
"""], check=False, timeout=20)
    assert child.returncode == 73
    assert (source.parent / JOURNAL_NAME).is_file() and list(source.parent.glob(".lc-rename-*.tmp"))
    assert not source.exists()
    after_crash = snapshot(vault)
    with pytest.raises(ValueError, match="recovery is pending"):
        server.rename_lectures("core", [rename("a", "New Title")], dry_run=True)
    assert snapshot(vault) == after_crash
    assert server.get_lecture_note("core", "a")["title"] == "01 Alpha"
    assert snapshot(vault) == original


@pytest.mark.parametrize("corrupt", [b"\xff\xfe", b"---\nlecture_id: [\n---\n", b"---\ntype: lecture\nlecture_id: peer\n"])
def test_unreadable_or_malformed_peer_aborts_without_writing(vault, corrupt):
    first = add("a", "01 Alpha")
    (vault / first["vault_relative_path"]).with_name("02 Broken.md").write_bytes(corrupt)
    original = snapshot(vault)
    for dry_run in (True, False):
        with pytest.raises(ValueError, match="peer lecture|Unclosed lecture"):
            server.rename_lectures("core", [rename("a", "01 New")], dry_run=dry_run)
        assert snapshot(vault) == original


@pytest.mark.parametrize("corrupt", [b"{no JSON", b'{"nodes":{}}', b'{"nodes":[42]}'])
def test_legacy_heading_and_concept_migration_with_corrupt_canvas(vault, corrupt):
    legacy = add("a", "Old", ("a", "p"))
    (vault / legacy["vault_relative_path"]).write_bytes(
        b"---\r\nlecture_id: a\r\nsubject_id: core\r\ntitle: Old\r\nconcept_ids: [a, p]\r\n"
        b"---\r\n\r\n\x60\x60\x60md\r\n# literal\r\n\x60\x60\x60\r\n\r\n# Old\r\n\r\nMy writing"
    )
    server.sync_obsidian_vault()
    canvas = vault / "Projects/Core/00_知识地图.canvas"
    canvas.write_bytes(corrupt)
    concept = PurePosixPath("Projects/Peer/03_概念卡/Peer concept.md")
    legacy_concept = PurePosixPath("Projects/Peer/20_概念卡/Peer concept.md")
    (vault / legacy_concept.parent).mkdir()
    (vault / concept).rename(vault / legacy_concept)
    with db.connection(write=True) as conn:
        conn.execute("UPDATE sync_state SET file_path = ? WHERE entity_key = 'concept:p'", (legacy_concept.as_posix(),))
    preview = server.rename_lectures("core", [rename("a", "New")], dry_run=True)
    assert (vault / legacy_concept).is_file() and not (vault / concept).exists()
    result = server.rename_lectures("core", [rename("a", "New")])
    assert preview["rewritten_files"] == result["rewritten_files"]
    assert result["warnings"] == preview["warnings"]
    assert len(result["warnings"]) == 1 and result["warnings"][0]["message"].startswith("Canvas skipped:")
    assert canvas.read_bytes() == corrupt
    text = (vault / result["renamed"][0]["new_path"]).read_bytes()
    assert b"\r\n# literal\r\n" in text and b"\r\n# New\r\n\r\nMy writing" in text
    assert not (vault / legacy_concept).exists()
    assert b"|New]]" in (vault / concept).read_bytes()
    assert not list(vault.rglob(".lc-rename-*"))


def test_lecture_scan_sorts_numbers_and_cjk_suffixes(vault):
    titles = ["00-1导论", "00-1A补充", "00-1A2（补充）", "00-1A10 · 细节", "00-2 课程", "00-10 总结",
              "01数据结构", "01A 线性表", "01A2 练习", "01A10 小测", "02 习题", "2026-01-01", "专题 01 补充"]
    for index in reversed(range(len(titles))):
        add(f"lecture-{index}", titles[index])
    assert [lecture["title"] for lecture in server.get_lecture_note("core")["lectures"]] == titles
