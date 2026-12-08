import base64
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from learning_core import dag, db, lectures, obsidian_sync

NOW = datetime(2026, 2, 1, tzinfo=UTC)
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jh9sAAAAASUVORK5CYII=")


@pytest.fixture
def vault(tmp_path, monkeypatch):
    root = tmp_path / "vault"
    monkeypatch.setenv("LEARNING_DB_PATH", str(tmp_path / "data" / "state.db"))
    monkeypatch.setenv("LEARNING_VAULT_PATH", str(root))
    with db.connection(write=True) as conn:
        dag.upsert_curriculum_dag(
            conn, {"subject_id": "ds", "title": "数据结构"},
            [{"concept_id": "a", "title": "栈"}, {"concept_id": "b", "title": "队列"}], [], now=NOW,
        )
        yield conn, root


def test_lecture_merge_replacement_and_backlinks_preserve_handwritten_bytes(vault):
    conn, root = vault
    obsidian_sync.sync_obsidian_vault(conn, now=NOW)
    project = root / "Projects/数据结构"
    canvas = project / "00_知识地图.canvas"
    canvas_before = canvas.read_bytes()
    private = b"\r\n\r\nHandwritten  \r\n> Keep this\nno final newline"
    note = project / "03_概念卡/栈.md"
    note.write_bytes(note.read_bytes() + private)
    code = chr(96) * 3
    body = f"First paragraph.\n\n## Nested heading\n\n{code}md\n## Fenced heading\n{code}"
    save = lectures.save_lecture_note(
        conn, "ds", "week-01", "栈与队列", ["a", "a"],
        [{"heading": "Overview", "body": "Old"}, {"heading": "Details", "body": body}],
        [{"question": "Why FIFO?", "answer": "First line\n\nSecond line"}], now=NOW,
    )
    path = root / save["vault_relative_path"]
    assert path.name == "栈与队列.md"
    original = path.read_bytes().replace(b"\n", b"\r\n")
    path.write_bytes(original.rstrip(b"\r\n") + private)
    assert note.read_bytes().endswith(private)
    assert "## 关联讲义" in note.read_text(encoding="utf-8")

    next_save = lectures.save_lecture_note(
        conn, "ds", "week-01", "更名后的讲义", ["b"],
        [{"heading": "ＯＶＥＲＶＩＥＷ", "body": "Updated"}, {"heading": "Examples", "body": "- One"}],
        [{"question": "why  fifo?", "answer": "Replacement\nSecond line"},
         {"question": "What next?", "answer": "Practice"}],
        replace_concept_ids=True, now=NOW + timedelta(days=1),
    )
    assert any("Replaced existing section" in w["message"] for w in next_save["warnings"])
    assert any("Replaced existing Q&A" in w["message"] for w in next_save["warnings"])
    assert next_save["vault_relative_path"] == save["vault_relative_path"]
    assert path.read_bytes().endswith(obsidian_sync.END.encode() + private)
    frontmatter = yaml.safe_load(path.read_text(encoding="utf-8").split("---", 2)[1])
    assert frontmatter["type"] == "lecture" and frontmatter["subject_id"] == "ds"
    assert frontmatter["title"] == "更名后的讲义" and frontmatter["concept_ids"] == ["b"]
    assert "[[Projects/数据结构/03_概念卡/队列|队列]]" in path.read_text(encoding="utf-8")
    assert "> [!question]- 追问深挖：why  fifo?\n> Replacement\n> Second line" in path.read_text(encoding="utf-8")

    detail = lectures.read_lecture_detail(conn, "ds", "week-01")
    assert detail["user_notes_present"] and detail["file_uri"] == path.as_uri()
    assert detail["sections"] == [
        {"heading": "ＯＶＥＲＶＩＥＷ", "body": "Updated"}, {"heading": "Details", "body": body},
        {"heading": "Examples", "body": "- One"},
    ]
    assert detail["qa_entries"] == [{"question": "why  fifo?", "answer": "Replacement\nSecond line"},
                                    {"question": "What next?", "answer": "Practice"}]
    assert detail["concepts"][0]["mastery_state"] == "new"
    assert "## 关联讲义" not in note.read_text(encoding="utf-8")
    assert note.read_bytes().endswith(private) and canvas.read_bytes() == canvas_before
    assert "## 关联讲义" in (project / "03_概念卡/队列.md").read_text(encoding="utf-8")

    lectures.save_lecture_note(conn, "ds", "week-01", "更名后的讲义", ["b"], replace_sections=True, now=NOW)
    summary, = lectures.list_lectures(conn, "ds")
    assert summary["section_count"] == 0 and summary["qa_count"] == 2 and summary["subject_name"] == "数据结构"
    assert not {"sections", "qa_entries", "images"} & summary.keys()


def test_title_normalization_and_filename_collision(vault):
    conn, root = vault
    title = r"01_IP地址_子网掩码与TCPIP分层基础 `snake_case` foo_bar escaped\_name _literal_"
    expected = r"01 IP地址 子网掩码与TCPIP分层基础 `snake_case` foo_bar escaped\_name _literal_"
    first = lectures.save_lecture_note(conn, "ds", "first", title, ["a"], now=NOW)
    second = lectures.save_lecture_note(conn, "ds", "second", title, ["a"], now=NOW)
    assert first["title"] == second["title"] == expected
    path = root / first["vault_relative_path"]
    assert path.name == obsidian_sync.safe_filename(expected, 72) + ".md"
    assert (root / second["vault_relative_path"]).stem.startswith(path.stem + "-")
    assert (r"# 01 IP地址 子网掩码与TCPIP分层基础 `snake_case` foo\_bar escaped\_name \_literal\_" + "\n"
            in path.read_text(encoding="utf-8"))
    assert lectures.get_lecture_note(conn, "ds", "first")["title"] == expected

    updated = lectures.save_lecture_note(conn, "ds", "second", "新标题", ["a"], now=NOW)
    fallback = lectures.save_lecture_note(conn, "ds", "fallback", "[]", ["a"], now=NOW)
    assert updated["vault_relative_path"] == second["vault_relative_path"]
    assert Path(fallback["vault_relative_path"]).name == "fallback.md"


def test_existing_frontmatter_is_found_in_place_and_manual_markdown_is_parsed(vault):
    conn, root = vault
    path = root / "Projects/数据结构/02_课程讲义/手动命名.md"
    path.parent.mkdir(parents=True)
    path.write_text(
        "---\ntype: lecture\nlecture_id: old\nsubject_id: ds\ntitle: Original\nconcept_ids: [a]\ncustom: kept\n---\n"
        f"{obsidian_sync.START}\n## 关联概念卡\n\n## Lesson\n\nText\n\n## 追问深挖\n\n"
        f"> [!question]- 追问深挖：Question\n> Answer\n{obsidian_sync.END}\nPersonal note",
        encoding="utf-8",
    )
    saved = lectures.save_lecture_note(conn, "ds", "old", "Renamed", ["a"], now=NOW)
    assert root / saved["vault_relative_path"] == path
    assert "custom: kept" in path.read_text(encoding="utf-8")
    assert path.read_text(encoding="utf-8").endswith("Personal note")
    detail = lectures.read_lecture_detail(conn, "ds", "old")
    assert detail["sections"] == [{"heading": "Lesson", "body": "Text"}]
    assert detail["qa_entries"] == [{"question": "Question", "answer": "Answer"}]


def test_lecture_save_upgrades_a_legacy_concept_card_before_linking(vault):
    conn, root = vault
    relative = "Projects/数据结构/20_概念卡/栈.md"
    prior = root / relative
    prior.parent.mkdir(parents=True)
    prior.write_bytes(b"Personal draft\r\n")
    conn.execute("INSERT INTO sync_state VALUES (?, ?, ?, ?)", ("concept:a", relative, "", ""))
    result = lectures.save_lecture_note(conn, "ds", "L1", "Lesson", ["a"], now=NOW)
    note = (root / result["vault_relative_path"]).read_text(encoding="utf-8")
    assert "03_概念卡/栈|栈" in note and not prior.exists()
    card = root / "Projects/数据结构/03_概念卡/栈.md"
    assert card.read_bytes().endswith(b"Personal draft\r\n")
    assert "## 关联讲义" in card.read_text(encoding="utf-8")


def test_artifacts_register_deduplicate_and_report_inline_missing_and_large(vault, tmp_path):
    conn, root = vault
    lectures.save_lecture_note(conn, "ds", "L1", "Lesson", ["a"], now=NOW)
    html = "<!doctype html><title>Demo</title><p>Offline</p>"
    demo = lectures.save_learning_artifact(conn, "ds", "demo_html", "stack.html", html, title="Stack demo", lecture_id="L1")
    assert demo["lecture_updated"] and demo["size_bytes"] == len(html)
    assert demo["vault_relative_path"] == "Projects/数据结构/06_附件/demos/stack.html"
    assert Path(demo["absolute_path"]).read_text(encoding="utf-8") == html
    source = tmp_path / "small.png"
    source.write_bytes(PNG)
    image = lectures.save_learning_artifact(conn, "ds", "image_copy", "small.png", source_path=source, lecture_id="L1")
    assert image["embed_markdown"].startswith("![[Projects/") and Path(image["absolute_path"]).read_bytes() == PNG
    large = tmp_path / "large.png"
    large.write_bytes(PNG.ljust(lectures.INLINE_LIMIT + 1, b"\0"))
    lectures.save_learning_artifact(conn, "ds", "image_copy", "large.png", source_path=large, lecture_id="L1")
    lectures.save_lecture_note(conn, "ds", "L1", "Lesson", ["a"],
                               demos=[{"path": "demos/stack.html", "title": "Updated", "note": "Observe LIFO"}],
                               images=[{"path": "images/small.png", "caption": "Figure"},
                                       {"path": "06_附件/images/missing.png", "caption": "Missing"}], now=NOW)
    detail = lectures.read_lecture_detail(conn, "ds", "L1")
    entry, = detail["demos"]
    assert entry["exists"] and entry["title"] == "Updated" and entry["note"] == "Observe LIFO"
    lectures.save_learning_artifact(conn, "ds", "demo_html", "stack.html", html, lecture_id="L1")
    assert lectures.read_lecture_detail(conn, "ds", "L1")["demos"] == [entry]
    small, too_large, missing = detail["images"]
    assert small["caption"] == "Figure" and small["data_url"].startswith("data:image/png;base64,")
    assert base64.b64decode(small["data_url"].split(",")[1]) == PNG
    assert too_large["too_large"] and missing["missing"]
    with pytest.raises(ValueError, match="Unknown lecture_id"):
        lectures.save_learning_artifact(conn, "ds", "demo_html", "loose", html, lecture_id="absent")
    assert not (root / "Projects/数据结构/06_附件/demos/loose.html").exists()
    assert not lectures.save_learning_artifact(conn, "ds", "demo_html", "loose", html)["lecture_updated"]
    (root / demo["vault_relative_path"]).unlink()
    assert not lectures.read_lecture_detail(conn, "ds", "L1")["demos"][0]["exists"]


@pytest.mark.parametrize("legacy", [False, True])
def test_attachment_properties_and_managed_body_round_trip(vault, legacy):
    conn, root = vault
    saved = lectures.save_lecture_note(conn, "ds", "L1", "Lesson", ["a"], now=NOW)
    path = root / saved["vault_relative_path"]
    base = path.parent.parent.relative_to(root).as_posix() + "/06_附件"
    demos = [
        {"path": f"{base}/demos/example.html", "title": " | [A] &amp; \\|\nB ",
         "note": "\n首行 | [例] &lt;tag&gt;\r\n\n> 末行  \t\n"},
        {"path": f"{base}/demos/plain.html", "title": "", "note": ""},
    ]
    images = [
        {"path": f"{base}/images/diagram.png", "caption": "\r\n说明 | ] &amp; <tag>\n\n第二段  \n"},
        {"path": f"{base}/images/plain.png", "caption": ""},
    ]
    if legacy:
        raw = path.read_text(encoding="utf-8")
        _, yaml_text, body = raw.split("---", 2)
        properties = {**yaml.safe_load(yaml_text), "demos": demos, "images": images}
        path.write_text("---\n" + yaml.safe_dump(properties, allow_unicode=True) + "---" + body, encoding="utf-8")
    else:
        lectures.save_lecture_note(conn, "ds", "L1", "Lesson", ["a"], demos=demos, images=images, now=NOW)

    detail = lectures.get_lecture_note(conn, "ds", "L1")
    assert detail["demos"] == demos and detail["images"] == images
    artifact = lectures.save_learning_artifact(conn, "ds", "demo_html", "example.html", "<p>Example</p>", lecture_id="L1")
    assert artifact["lecture_updated"]
    lectures.save_lecture_note(conn, "ds", "L1", "Lesson updated", ["b"], now=NOW)
    raw = path.read_text(encoding="utf-8")
    properties = yaml.safe_load(raw.split("---", 2)[1])
    assert properties["demos"] == [item["path"] for item in demos]
    assert properties["images"] == [item["path"] for item in images]
    assert f"{lectures.ATTACHMENT_MARKER}\n## 演示与插图" in raw
    assert rf"- [[{demos[0]['path']}| \| &#91;A&#93; &amp;amp; &#92;\|&#10;B&#32;]]" in raw
    assert "  > 首行 | [例] &amp;lt;tag&amp;gt;&#13;" in raw
    assert f"- [[{demos[1]['path']}]]\n\n" in raw
    assert f"![[{images[0]['path']}]]\n> &#13;\n> 说明" in raw
    assert f"![[{images[1]['path']}]]\n{obsidian_sync.END}" in raw
    detail = lectures.get_lecture_note(conn, "ds", "L1")
    assert detail["demos"] == demos and detail["images"] == images


@pytest.mark.parametrize("subject,lecture,concepts", [
    ("unknown", "L1", ["a"]), ("ds", "L1", []), ("ds", "L1", ["missing"]),
    ("ds", "", ["a"]), ("ds", "../escape", ["a"]), ("ds", r"x\escape", ["a"]),
])
def test_lecture_validation(vault, subject, lecture, concepts):
    conn, root = vault
    with pytest.raises(ValueError):
        lectures.save_lecture_note(conn, subject, lecture, "Lesson", concepts)
    assert not root.exists()


def test_artifact_limits_traversal_and_file_type(vault, tmp_path):
    conn, root = vault
    for name, content in (("../escape", "<p>demo"), ("", "abc"), ("file.html", " "), ("big", "a" * lectures.DEMO_LIMIT)):
        with pytest.raises(ValueError):
            lectures.save_learning_artifact(conn, "ds", "demo_html", name, content)
    for source in (tmp_path / "missing.png", tmp_path / "text.txt", tmp_path / "directory.png", tmp_path / "huge.png"):
        if source.name == "directory.png":
            source.mkdir()
        elif source.name == "text.txt":
            source.write_bytes(PNG)
        elif source.name == "huge.png":
            source.write_bytes(PNG.ljust(lectures.IMAGE_LIMIT, b"\0"))
        with pytest.raises(ValueError):
            lectures.save_learning_artifact(conn, "ds", "image_copy", "file.png", source_path=source)
    with pytest.raises(ValueError):
        lectures.save_lecture_note(conn, "ds", "L1", "Lesson", ["a"],
                                   images=[{"path": "images/../escape.png"}])
    assert not root.exists()


def test_symlinked_sources_and_vault_ancestors_are_rejected(vault, tmp_path):
    conn, root = vault
    outside = tmp_path / "outside"
    outside.mkdir()
    source = outside / "image.png"
    source.write_bytes(PNG)
    root.mkdir()
    try:
        for link in (tmp_path / "alias", root / "Projects"):
            if os.name == "nt":
                from _winapi import CreateJunction

                CreateJunction(str(outside), str(link))
            else:
                link.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")
    with pytest.raises(ValueError, match="symlink"):
        lectures.save_learning_artifact(conn, "ds", "image_copy", "image.png", source_path=tmp_path / "alias/image.png")
    with pytest.raises(ValueError, match="symlink"):
        lectures.save_learning_artifact(conn, "ds", "demo_html", "demo", "<p>Offline")
    with pytest.raises(ValueError, match="symlink"):
        lectures.save_lecture_note(conn, "ds", "L1", "Lesson", ["a"])
    assert list(outside.iterdir()) == [source]


def test_zero_indent_yaml_list_and_top_user_notes_and_pipe_alias(vault):
    conn, root = vault
    saved = lectures.save_lecture_note(conn, "ds", "L1", "Lesson", ["a"])
    path = root / saved["vault_relative_path"]
    # Rewrite frontmatter to zero-indent block sequence (PyYAML default style) + top handwritten intro
    raw = path.read_text(encoding="utf-8")
    assert 'concept_ids: ["a"]' in raw
    raw = raw.replace('concept_ids: ["a"]', "concept_ids:\n- a", 1)
    assert "concept_ids:\n- a" in raw
    raw = raw.replace("<!-- learning-core:auto:start -->", "个人前言手写笔记\n\n<!-- learning-core:auto:start -->")
    path.write_text(raw, encoding="utf-8")

    # Updating concept_ids must succeed without ScannerError and preserve top notes
    lectures.save_lecture_note(conn, "ds", "L1", "Lesson", ["a", "b"])
    detail = lectures.read_lecture_detail(conn, "ds", "L1")
    assert detail["concept_ids"] == ["a", "b"]
    assert detail["user_notes_present"] is True

    # Pipe character in demo title must be escaped; different-content collision allocates suffix by default,
    # and explicit overwrite=True replaces in place with warning.
    art1 = lectures.save_learning_artifact(conn, "ds", "demo_html", "demo.html", "<p>v1</p>", title="A | B", lecture_id="L1")
    assert r"A \| B" in art1["embed_markdown"]
    assert art1["overwritten"] is False
    art2 = lectures.save_learning_artifact(conn, "ds", "demo_html", "demo.html", "<p>v2</p>", title="A | B", lecture_id="L1")
    assert art2["overwritten"] is False and art2["vault_relative_path"].endswith("demo-2.html") and art2["warnings"]
    assert Path(art1["absolute_path"]).read_text(encoding="utf-8") == "<p>v1</p>"
    art3 = lectures.save_learning_artifact(
        conn, "ds", "demo_html", "demo.html", "<p>v3</p>", title="A | B", lecture_id="L1", overwrite=True,
    )
    assert art3["overwritten"] is True and art3["vault_relative_path"] == art1["vault_relative_path"] and art3["warnings"]
    assert Path(art1["absolute_path"]).read_text(encoding="utf-8") == "<p>v3</p>"


def test_duplicate_lecture_id_rejected_and_total_inline_image_budget(vault, tmp_path):
    conn, root = vault
    saved = lectures.save_lecture_note(conn, "ds", "L1", "Lesson", ["a"])
    original = root / saved["vault_relative_path"]
    duplicate = original.parent / "L1_duplicate.md"
    duplicate.write_bytes(original.read_bytes())
    with pytest.raises(ValueError, match="Duplicate lecture_id"):
        lectures.save_lecture_note(conn, "ds", "L1", "Lesson Updated", ["a"])
    duplicate.unlink()

    # Create 6 images of 400 KiB each (> 2 MiB total budget while each is < 512 KiB single cap)
    chunk = PNG.ljust(400 * 1024, b"\0")
    img_paths = []
    for i in range(6):
        src = tmp_path / f"pic_{i}.png"
        src.write_bytes(chunk)
        art = lectures.save_learning_artifact(conn, "ds", "image_copy", f"pic_{i}.png", source_path=src)
        img_paths.append({"path": art["vault_relative_path"], "caption": f"P{i}"})
    lectures.save_lecture_note(conn, "ds", "L1", "Lesson", ["a"], images=img_paths)
    detail = lectures.read_lecture_detail(conn, "ds", "L1")
    inlined = [img for img in detail["images"] if "data_url" in img]
    capped = [img for img in detail["images"] if img.get("too_large")]
    assert len(inlined) == 5 and len(capped) == 1


def test_get_lecture_note_text_only_and_replace_qa_consolidation(vault, tmp_path):
    conn, root = vault
    src = tmp_path / "diag.png"
    src.write_bytes(PNG)
    img = lectures.save_learning_artifact(conn, "ds", "image_copy", "diag.png", source_path=src)
    lectures.save_lecture_note(
        conn, "ds", "L1", "CIDR 精讲", ["a"],
        sections=[{"heading": "1. 基础", "body": "原始正文"}],
        qa_entries=[
            {"question": "掩码为什么连续 1？", "answer": "方便最长前缀匹配"},
            {"question": "全 0 全 1 为什么不能用？", "answer": "分别是网络号与广播地址"},
        ],
        images=[{"path": img["vault_relative_path"], "caption": "示意图"}],
    )

    # Directory mode: omits lecture_id
    listing = lectures.get_lecture_note(conn, "ds")
    assert listing["subject_id"] == "ds" and len(listing["lectures"]) == 1
    assert listing["lectures"][0]["lecture_id"] == "L1" and listing["lectures"][0]["qa_count"] == 2

    # Detail mode: returns text-only sections/qa_entries and NEVER includes base64 data_url
    loaded = lectures.get_lecture_note(conn, "ds", "L1")
    assert loaded["sections"] == [{"heading": "1. 基础", "body": "原始正文"}]
    assert len(loaded["qa_entries"]) == 2
    assert loaded["images"] == [{"path": img["vault_relative_path"], "caption": "示意图"}]
    assert "data_url" not in loaded["images"][0] and "file_uri" not in loaded

    # Consolidate: promote Q1 into section body & merge remaining into 1 thematic Q&A via replace_sections + replace_qa
    lectures.save_lecture_note(
        conn, "ds", "L1", "CIDR 精讲", ["a"],
        sections=[{"heading": "1. 基础", "body": "原始正文\n\n核心规律：掩码连续 1 支撑最长前缀匹配。"}],
        qa_entries=[{"question": "子网边界特例汇总（全 0/全 1 与 /31）", "answer": "综合串联说明"}],
        replace_sections=True, replace_qa=True,
    )
    consolidated = lectures.get_lecture_note(conn, "ds", "L1")
    assert len(consolidated["qa_entries"]) == 1
    assert consolidated["qa_entries"][0]["question"] == "子网边界特例汇总（全 0/全 1 与 /31）"
    assert "核心规律" in consolidated["sections"][0]["body"]
    # Clearing Q&A completely when all insights have been promoted into body works with replace_qa=True and qa_entries=[]
    lectures.save_lecture_note(conn, "ds", "L1", "CIDR 精讲", ["a"], qa_entries=[], replace_qa=True)
    assert lectures.get_lecture_note(conn, "ds", "L1")["qa_entries"] == []


def test_unescape_literal_newlines_preserves_code_and_math(vault):
    conn, _ = vault
    lectures.save_lecture_note(
        conn,
        "ds",
        "L-esc",
        "Escape Check",
        ["a"],
        sections=[{
            "heading": "Rules",
            "body": "1. First\\n2. Second with $a \\neq b$ and `print('x\\n2')`\\n```python\nprint('raw\\n3')\n```",
        }],
        qa_entries=[{
            "question": "Why?",
            "answer": "Step A\\n1. Detail one\\n2. Detail two with $\\nabla f$",
        }],
        now=NOW,
    )
    note = lectures.get_lecture_note(conn, "ds", "L-esc")
    body = note["sections"][0]["body"]
    assert "1. First\n2. Second" in body
    assert "$a \\neq b$" in body
    assert "`print('x\\n2')`" in body
    assert "print('raw\\n3')" in body
    answer = note["qa_entries"][0]["answer"]
    assert answer == "Step A\n1. Detail one\n2. Detail two with $\\nabla f$"


def test_multi_parent_related_lectures_refresh_only_managed_links(vault):
    conn, root = vault

    def save(lecture_id, title, **kwargs):
        result = lectures.save_lecture_note(conn, "ds", lecture_id, title, ["a"], now=NOW, **kwargs)
        assert not result["warnings"]
        return root / result["vault_relative_path"]

    def frontmatter(path):
        return yaml.safe_load(path.read_text(encoding="utf-8").split("---", 2)[1])

    def wiki(path, title):
        relative = path.relative_to(root).with_suffix("").as_posix()
        return f"- [[{relative}|{title}]]"

    def assert_related(lecture_id, *expected):
        for read in (lectures.read_lecture_detail, lectures.get_lecture_note):
            detail = read(conn, "ds", lecture_id)
            assert detail["related_lecture_ids"] == [peer_id for peer_id, _ in expected]
            assert detail["related_lectures"] == [
                {"lecture_id": peer_id, "subject_id": "ds", "title": title} for peer_id, title in expected
            ]

    first = save(
        "01", "01 栈",
        sections=[{"heading": "原理", "body": "Keep this section\n\n## Nested heading"}],
        qa_entries=[{"question": "Q?", "answer": "Keep this answer"}],
        demos=[{"path": "demos/stack.html", "title": "Demo", "note": "Keep the demo note"}],
        images=[{"path": "images/stack.png", "caption": "Keep the caption"}],
    )
    second = save("02", "02 队列")
    first.write_bytes(
        b"\xef\xbb\xbf"
        + first.read_bytes().replace(b"concept_ids:", b"custom: keep # comment\nconcept_ids:").replace(b"\n", b"\r\n")
        + b"\r\nPersonal notes  \r\n> Mixed newlines\n"
    )
    original_first, original_second = first.read_bytes(), second.read_bytes()
    child = save(
        "topic", "专题 01", sections=[{"heading": "实例", "body": "Child details"}],
        related_lecture_ids=[" 02 ", "", "01", "topic", "02", "dangling", "cross"],
    )
    dag.upsert_curriculum_dag(conn, {"subject_id": "other", "title": "另一科目"},
                              [{"concept_id": "cross-a", "title": "另一概念"}], [], now=NOW)
    other = lectures.save_lecture_note(
        conn, "other", "cross", "跨科目", ["cross-a"], related_lecture_ids=["topic"], now=NOW,
    )
    assert "## 关联讲义" not in (root / other["vault_relative_path"]).read_text(encoding="utf-8")
    assert frontmatter(child)["related_lecture_ids"] == ["02", "01", "dangling", "cross"]
    assert 'related_lecture_ids: ["02", "01", "dangling", "cross"]' in child.read_text(encoding="utf-8")
    for parent in (first, second):
        contents = parent.read_text(encoding="utf-8")
        assert frontmatter(parent)["related_lecture_ids"] == []
        assert "## 关联讲义" in contents and wiki(child, "专题 01") in contents
    child_body = child.read_text(encoding="utf-8")
    assert child_body.index("## 关联概念卡") < child_body.index("## 关联讲义") < child_body.index("## 实例")
    assert child_body.index(wiki(second, "02 队列")) < child_body.index(wiki(first, "01 栈"))
    assert_related("topic", ("02", "02 队列"), ("01", "01 栈"))
    assert_related("01", ("topic", "专题 01"))
    assert_related("02", ("topic", "专题 01"))

    save("01", "01 栈", related_lecture_ids=["topic"])
    assert_related("01", ("topic", "专题 01"))
    assert first.read_text(encoding="utf-8").count(wiki(child, "专题 01")) == 1
    first.write_bytes(original_first)
    save("topic", "专题 01·修订", related_lecture_ids=None)
    assert frontmatter(child)["related_lecture_ids"] == ["02", "01", "dangling", "cross"]
    assert wiki(child, "专题 01·修订") in first.read_text(encoding="utf-8")

    demo = lectures.save_learning_artifact(conn, "ds", "demo_html", "topic.html",
                                            content_text="<p>Demo</p>", lecture_id="topic")
    assert demo["lecture_updated"] and wiki(second, "02 队列") in child.read_text(encoding="utf-8")
    assert frontmatter(child)["related_lecture_ids"] == ["02", "01", "dangling", "cross"]

    renamed = child.with_name("重命名讲义.md")
    child.write_bytes(child.read_bytes().replace("专题 01·修订".encode(), "专题 01·同步".encode()))
    child.rename(renamed)
    synced = obsidian_sync.sync_obsidian_vault(conn, "ds", now=NOW)
    assert not synced["warnings"]
    assert first.relative_to(root).as_posix() in synced["written"]
    assert not obsidian_sync.sync_obsidian_vault(conn, "ds", now=NOW)["written"]
    for parent in (first, second):
        contents = parent.read_text(encoding="utf-8")
        assert wiki(renamed, "专题 01·同步") in contents
        assert wiki(child, "专题 01·修订") not in contents
    assert_related("01", ("topic", "专题 01·同步"))

    assert save("topic", "专题 01·同步", related_lecture_ids=[]) == renamed
    assert first.read_bytes() == original_first and second.read_bytes() == original_second
    assert "## 关联讲义" not in renamed.read_text(encoding="utf-8")
    assert_related("01")
    assert_related("02")
    assert_related("topic")


def test_related_incoming_order_and_legacy_note(vault):
    conn, root = vault
    parent = root / "Projects/数据结构/02_课程讲义/Legacy.md"
    parent.parent.mkdir(parents=True)
    handwritten = b"Keep unmanaged body.\r\n"
    parent.write_bytes(b"---\r\nlecture_id: parent\r\nconcept_ids: [a]\r\n---\r\n" + handwritten)
    for lecture_id, title, declared in (
        ("z", "ZZ Child", ["parent"]),
        ("a", "AA Child", ["parent"]),
    ):
        lectures.save_lecture_note(conn, "ds", lecture_id, title, ["a"], related_lecture_ids=declared, now=NOW)
    assert parent.read_bytes().endswith(handwritten)
    assert parent.read_bytes().count("## 关联讲义".encode()) == 1
    detail = lectures.get_lecture_note(conn, "ds", "parent")
    assert detail["sections"] == []
    assert detail["related_lecture_ids"] == ["a", "z"]

    parent_saved = lectures.save_lecture_note(conn, "ds", "parent", "Legacy", ["a"], now=NOW)
    assert parent_saved["related_lecture_ids"] == []
    assert lectures.get_lecture_note(conn, "ds", "parent")["related_lecture_ids"] == ["a", "z"]


@pytest.mark.parametrize("invalid", ["parent", [1], ["../parent"]])
def test_related_lecture_ids_validation(vault, invalid):
    conn, root = vault
    with pytest.raises(ValueError):
        lectures.save_lecture_note(conn, "ds", "topic", "Topic", ["a"], related_lecture_ids=invalid)
    assert not list(root.rglob("*.md"))


def test_unescape_newlines_preserves_quoted_fences_and_display_math():
    fenced = "\n".join([
        r"> ```python", r"> print('left\n2\tend')", "> ```",
        ">> ~~~", r">> echo a\n3\tb", ">> ~~~",
    ])
    dollars = "\n".join(["$$", r"\begin{matrix} x \\n_2 \t \\ y\n3 \end{matrix}", "$$"])
    bracketed = "\n".join([r"> \[", r"> \begin{matrix} x \\n_2 \t \\ y\n3 \end{matrix}", r"> \]"])
    escaped = r"Windows \\new\\n_2 and matrix x \\n_2"
    assert lectures._unescape_newlines("$$\n## After unmatched opener\n" + r"One\n2." + "\n" + dollars) == (
        "$$\n## After unmatched opener\nOne\n2.\n" + dollars
    )
    before = r"Opening\n1. First"
    after = r"After\n2. Second"
    assert lectures._unescape_newlines("\n".join([before, fenced, dollars, bracketed, escaped, after])) == (
        "\n".join(["Opening\n1. First", fenced, dollars, bracketed, escaped, "After\n2. Second"])
    )


@pytest.mark.parametrize(("title", "expected"), [
    ("01_IP_基础", "01 IP 基础"),
    ("02A_Intro", "02A Intro"),
    ("01_TLS_1_3", "01 TLS_1_3"),
    ("IRQ_2", "IRQ_2"),
    ("HTTP_2", "HTTP_2"),
    ("TLS_1_3", "TLS_1_3"),
])
def test_clean_title_preserves_ascii_technical_identifiers(title, expected):
    assert lectures._clean_title(title) == expected


def test_atomic_create_only_preserves_existing_file(tmp_path):
    path = tmp_path / "lectures" / "test.md"
    lectures._atomic_write(path, b"first writer", None, create_only=True)
    with pytest.raises(FileExistsError):
        lectures._atomic_write(path, b"second writer", None, create_only=True)
    assert path.read_bytes() == b"first writer"
    assert list(path.parent.iterdir()) == [path]


def test_new_lecture_retries_allocation_after_destination_race(vault, monkeypatch):
    conn, root = vault
    original_write = lectures._atomic_write
    attempts = []

    def racing_write(path, content, original, *, create_only=False):
        assert create_only and original is None
        attempts.append(path)
        if len(attempts) == 1:
            path.parent.mkdir(parents=True)
            path.write_bytes(b"Concurrent user note")
        original_write(path, content, original, create_only=create_only)

    monkeypatch.setattr(lectures, "_atomic_write", racing_write)
    lecture = lectures.save_lecture_note(conn, "ds", "race", "Race", ["a"], now=NOW)
    assert len(attempts) == 2
    assert attempts[0].name == "Race.md" and attempts[0].read_bytes() == b"Concurrent user note"
    assert attempts[1] == root / lecture["vault_relative_path"]
    assert attempts[1] != attempts[0] and attempts[1].is_file()
    assert lectures.get_lecture_note(conn, "ds", "race")["title"] == "Race"


def test_unescape_newlines_handles_english_prose_while_protecting_latex_commands():
    text = r"Line1\nSecond line\nStep A\nNext with \neq and \nabla f and $a \neq b$"
    assert lectures._unescape_newlines(text) == "Line1\nSecond line\nStep A\nNext with \\neq and \\nabla f and $a \\neq b$"


def test_related_lecture_ids_declared_field_and_obsidian_single_string_tolerance(vault):
    conn, root = vault
    parent = lectures.save_lecture_note(conn, "ds", "01", "01 栈", ["a"], now=NOW)
    child = lectures.save_lecture_note(
        conn, "ds", "01A", "01A 栈帧", ["a"], related_lecture_ids=["01", "dangling"], now=NOW
    )
    assert child["related_lecture_ids"] == ["01", "dangling"]
    detail = lectures.get_lecture_note(conn, "ds", "01A")
    assert detail["related_lecture_ids"] == ["01"]
    assert detail["declared_related_lecture_ids"] == ["01", "dangling"]
    parent_detail = lectures.read_lecture_detail(conn, "ds", "01")
    assert parent_detail["related_lecture_ids"] == ["01A"]
    assert parent_detail["declared_related_lecture_ids"] == []
    # Simulate Obsidian Text property edited to a single scalar string
    child_path = root / child["vault_relative_path"]
    child_path.write_text(
        child_path.read_text(encoding="utf-8").replace(
            'related_lecture_ids: ["01", "dangling"]', 'related_lecture_ids: "01"'
        ),
        encoding="utf-8",
    )
    reloaded = lectures.get_lecture_note(conn, "ds", "01A")
    assert reloaded["declared_related_lecture_ids"] == ["01"]
    assert reloaded["related_lecture_ids"] == ["01"]
    assert parent["vault_relative_path"]


def test_get_lecture_note_exposes_user_notes_and_confusion_markers(vault):
    conn, root = vault
    saved = lectures.save_lecture_note(
        conn,
        "ds",
        "02",
        "02 拥塞控制",
        ["a"],
        sections=[
            {
                "heading": "快恢复",
                "body": "核心规则。\n?? 为什么快恢复不把 cwnd 降到 1？\n```js\n?? not a marker\nconst x = a ?? b;\n```",
            }
        ],
        now=NOW,
    )
    empty_notes = lectures.get_lecture_note(conn, "ds", "02")
    assert empty_notes["user_notes_present"] is False
    assert empty_notes["user_notes"] == ""
    assert empty_notes["confusion_markers"] == [
        {"location": "快恢复", "question": "为什么快恢复不把 cwnd 降到 1？"}
    ]

    note_path = root / saved["vault_relative_path"]
    note_path.write_text(
        note_path.read_text(encoding="utf-8")
        + "\n## 我的笔记\n- ?? 超时和冗余 ACK 的本质区别是什么\n？？ 中文问号也能识别\n??   \n```python\n?? ignored inside fence\n```\n",
        encoding="utf-8",
    )
    loaded = lectures.get_lecture_note(conn, "ds", "02")
    assert loaded["user_notes_present"] is True
    assert "## 我的笔记" in loaded["user_notes"]
    assert loaded["confusion_markers"] == [
        {"location": "user_notes", "question": "超时和冗余 ACK 的本质区别是什么"},
        {"location": "user_notes", "question": "中文问号也能识别"},
        {"location": "快恢复", "question": "为什么快恢复不把 cwnd 降到 1？"},
    ]
