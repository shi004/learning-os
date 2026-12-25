"""Store structured lectures and their attachments in the Obsidian vault."""

import base64
import hashlib
import os
import re
import stat
import unicodedata
from collections import Counter, defaultdict
from contextlib import nullcontext
from dataclasses import dataclass, field
from html import escape, unescape
from pathlib import Path, PurePosixPath

import yaml

from .config import read_only_mode
from .db import require_writable, utc_now
from .lecture_rename_journal import lecture_rename_transaction, recover_lecture_rename
from .obsidian_sync import (
    ATTACHMENT_DIR, END, FENCE, FRONTMATTER, INVALID_NAME, LECTURE_DIR, LECTURE_NUMBER, LECTURE_TOPIC,
    LEGACY_DIRS, RESOURCE_DIR, START,
    _allocate_path, _atomic_write, _body_markers, _concept_paths, _is_link, _link,
    _canvas_bytes, _load_canvas, _merge_note, _merge_yaml, _migrate_legacy_project_dirs, _migration_destination, _project_maps,
    _refresh_concept_notes, _safe_filename, _track_file, _tracked_paths, _vault_root, _vault_target, _wiki_link,
)

SECTION_MARKER = "<!-- learning-core:lecture:section -->"
QA_MARKER = "<!-- learning-core:lecture:qa -->"
ATTACHMENT_MARKER = "<!-- learning-core:lecture:attachments -->"
RELATED_MARKER = "<!-- learning-core:lecture:related -->"
CONCEPT_INTRO = re.compile(
    r"(?:[ \t]*\r?\n)*(?:# [^\r\n]*\r?\n(?:[ \t]*\r?\n)*)?"
    r"## 关联概念卡[ \t]*\r?\n(?:[ \t]*\r?\n|- \[\[[^\r\n]*\r?\n)*"
)
RELATED_BLOCK = re.compile(
    re.escape(RELATED_MARKER) + r"\r?\n## 关联讲义\r?\n"
    r"(?:\r?\n)?(?:- \[\[[^\r\n]*\]\]\r?\n)+(?:\r?\n)?"
)
QUOTE_PREFIX = re.compile(r"^(?: {0,3}>[ \t]?)+")
DISPLAY_MATH = re.compile(r"^ {0,3}(\$\$|\\\[)(.*)$")
LATEX_N_CMD = re.compile(
    r"\\(?:nabla|natural|ne|nearrow|neg|neq|newline|nexists|ni|nobreak|noindent|nonumber|normalsize|not|notin|nu|nwarrow)(?![A-Za-z])"
)
QA_PREFIX = "> [!question]- 追问深挖："
# Match escaped punctuation and exact-length backtick spans before title separators.
TITLE_LITERAL = r"\\.|(?<!\x60)(\x60+)(?!\x60).+?(?<!\x60)\1(?!\x60)"
TITLE_SEPARATORS = re.compile(TITLE_LITERAL + r"|(?P<joined>[^\W_]+(?:(?:\\_|_+)[^\W_]+)+)")
CJK = re.compile(r"[\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\U00020000-\U000323af]")
ATTACHMENT_LINK = re.compile(r"(?P<prefix>- |!)\[\[(?P<path>[^|\]]+)(?:\|(?P<alias>.*))?\]\]")
CONFUSION_LINE = re.compile(r"^[ \t]*(?:(?:[-*+]|\d+[.)])[ \t]+)?(?:>[ \t]*)*(?:\?\?|？？)[ \t]*(\S.*)$")
IMAGE_TYPES = {
    ".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".webp": "webp", ".svg": "svg+xml", ".gif": "gif",
}
DEMO_LIMIT = 2 * 1024**2
IMAGE_LIMIT = 5 * 1024**2
INLINE_LIMIT = 512 * 1024
TOTAL_INLINE_LIMIT = 2 * 1024**2


@dataclass
class _Lecture:
    summary: dict
    sections: list[dict]
    qa_entries: list[dict]
    demos: list[dict]
    images: list[dict]
    original: bytes
    user_notes_present: bool
    declared_related_ids: list[str]
    user_notes: str = ""
    confusion_markers: list[dict] = field(default_factory=list)


class _InvalidManagedLecture(ValueError):
    pass


def _normal_key(value):
    return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()


def _line(value):
    return " ".join(value.splitlines()).strip()


def _clean_title(value):
    def normalize(match):
        joined = match["joined"]
        if joined and "\\" not in joined:
            if CJK.search(joined):
                return re.sub(r"_+", " ", joined)
            if match.start() == 0:
                return re.sub(r"^([0-9]+[A-Za-z]?)_+", r"\1 ", joined)
        return match[0]

    return TITLE_SEPARATORS.sub(normalize, _line(value))


def _text(value):
    return value.replace("\r\n", "\n").replace("\r", "\n").strip("\n")


def _id(value):
    if not value or value != value.strip(" .") or INVALID_NAME.search(value):
        raise ValueError("lecture_id must be a non-empty, safe filename component")
    return value


def _related_ids(values, lecture_id, *, strict=False):
    if not strict and isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        if strict:
            raise ValueError("related_lecture_ids must be a list of strings")
        return []
    result = {}
    for value in values:
        if not isinstance(value, str):
            if strict:
                raise ValueError("related_lecture_ids must be a list of strings")
            continue
        value = value.strip()
        if value and value != lecture_id:
            try:
                result[_id(value)] = None
            except ValueError:
                if strict:
                    raise
    return list(result)


def _merge_entries(previous, updates, key):
    merged = {key(item): item for item in previous}
    merged.update((key(item), item) for item in updates)
    return list(merged.values())


def _unescape_line_newlines(line):
    """Restore accidental literal '\\n' in prose while preserving inline code and LaTeX math."""
    out = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\" and i + 1 < n:
            following = line[i + 1]
            if following in "\\$`":
                out.append(line[i:i + 2])
                i += 2
                continue
            if following in "([":
                delimiter = "\\)" if following == "(" else "\\]"
                close = line.find(delimiter, i + 2)
                if close != -1:
                    out.append(line[i:close + 2])
                    i = close + 2
                    continue
        # Preserve inline code spans (`...`)
        if ch == "`":
            ticks = 0
            while i + ticks < n and line[i + ticks] == "`":
                ticks += 1
            delim = "`" * ticks
            close = line.find(delim, i + ticks)
            if close != -1:
                out.append(line[i:close + ticks])
                i = close + ticks
                continue
        # Preserve inline / single-line display math ($...$ / $$...$$)
        if ch == "$":
            if i + 1 < n and line[i + 1] == "$":
                close = line.find("$$", i + 2)
                if close != -1:
                    out.append(line[i:close + 2])
                    i = close + 2
                    continue
            elif i + 1 < n and line[i + 1] not in (" ", "\t", "$"):
                j = i + 1
                while j < n:
                    if line[j] == "\\":
                        j += 2
                        continue
                    if line[j] == "$" and j > i + 1 and line[j - 1] not in (" ", "\t"):
                        out.append(line[i:j + 1])
                        i = j + 1
                        break
                    j += 1
                else:
                    out.append(ch)
                    i += 1
                continue
        # Restore literal \n unless it begins a known bare LaTeX command (e.g. \neq, \nabla, \nu, \newline)
        if ch == "\\" and i + 1 < n and line[i + 1] == "n":
            if not LATEX_N_CMD.match(line, i):
                out.append("\n")
                i += 2
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _quote_content(line):
    prefix = QUOTE_PREFIX.match(line)
    return (prefix[0].count(">"), line[prefix.end():]) if prefix else (0, line)


def _display_math_end(lines, index, depth, opener):
    delimiter = "$$" if opener[1] == "$$" else r"\]"
    rest = opener[2].strip()
    if rest.endswith(delimiter):
        return index
    for i in range(index + 1, len(lines)):
        quote_depth, content = _quote_content(lines[i])
        if quote_depth != depth or FENCE.match(content) or re.match(r"^ {0,3}#{1,6}[ \t]+\S", content):
            break
        trimmed = content.strip()
        if DISPLAY_MATH.match(content) and trimmed != delimiter:
            break
        if trimmed.endswith(delimiter):
            return i
    return None


def _unescape_newlines(value):
    text = _text(value)
    if "\\n" not in text:
        return text
    lines = text.split("\n")
    result = []
    fence = None
    fence_depth = 0
    math_end = -1
    for index, line in enumerate(lines):
        if index <= math_end:
            result.append(line)
            continue
        depth, content = _quote_content(line)
        if fence and depth >= fence_depth:
            result.append(line)
            if depth == fence_depth:
                fence = _fence_step(fence, content)
            continue
        fence = _fence_step(None, content)
        fence_depth = depth
        if fence:
            result.append(line)
            continue
        if opener := DISPLAY_MATH.match(content):
            closing = _display_math_end(lines, index, depth, opener)
            if closing is not None:
                math_end = closing
                result.append(line)
                continue
        expanded = _unescape_line_newlines(line)
        result.append(expanded)
        for subline in expanded.split("\n")[1:]:
            fence_depth, subline = _quote_content(subline)
            fence = _fence_step(fence, subline)
    return "\n".join(result).strip("\n")


def _entries(items, label, key, body, *, strict=False):
    entries = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and isinstance(item.get(key), str) and _normal_key(item[key]) and isinstance(item.get(body), str):
            entries.append({key: _line(item[key]), body: _unescape_newlines(item[body])})
        elif strict:
            raise ValueError(f"{label} entries require a non-empty {key} and a text {body}")
    return entries


def _fence_step(fence, line):
    candidate = FENCE.match(line)
    if candidate:
        if fence and candidate[1].startswith(fence) and not candidate[2].strip():
            return None
        if not fence and (candidate[1][0] == "~" or "`" not in candidate[2]):
            return candidate[1]
    return fence


def _extract_confusion_markers(user_notes, sections):
    markers = []
    sources = [("user_notes", user_notes)] if user_notes else []
    sources.extend((item["heading"], item["body"]) for item in sections if item.get("body"))
    for location, text in sources:
        fence = None
        for line in text.splitlines():
            next_fence = _fence_step(fence, line)
            if next_fence != fence:
                fence = next_fence
                continue
            if fence:
                continue
            matched = CONFUSION_LINE.match(line)
            if matched:
                markers.append({"location": location, "question": matched.group(1).strip()})
    return markers


def _managed_parts(block):
    """Read our section separators, or standard Markdown headings in older notes."""
    lines = block.split("\n")
    structural = {SECTION_MARKER, QA_MARKER, ATTACHMENT_MARKER}
    fence = None
    boundaries = {}
    for index, line in enumerate(lines):
        if not fence:
            if line in structural:
                boundaries[index] = line
            elif line.startswith("## "):
                boundaries[index] = line[3:].strip()
        fence = _fence_step(fence, line)

    explicit = any(value in structural for value in boundaries.values())
    if explicit:
        boundaries = {idx: value for idx, value in boundaries.items() if value in structural}
    parts = list(boundaries.items()) if explicit else [(-1, ""), *boundaries.items()]
    sections, qa_entries, attachments = [], [], {}
    for part, (start, heading) in enumerate(parts):
        end = parts[part + 1][0] if part + 1 < len(parts) else len(lines)
        body = lines[start + 1:end]
        if heading == SECTION_MARKER and body and body[0].startswith("## "):
            heading, body = body[0][3:].strip(), body[1:]
            if heading:
                sections.append({"heading": heading, "body": "\n".join(body).strip("\n")})
        elif heading == ATTACHMENT_MARKER:
            attachments.update(_attachment_metadata(body))
        elif heading == QA_MARKER or not explicit:
            questions = []
            fence = None
            for idx, line in enumerate(body):
                if not fence and line.startswith(QA_PREFIX):
                    questions.append((idx, line.removeprefix(QA_PREFIX).strip()))
                fence = _fence_step(fence, line)
            for idx, question in questions:
                answer = []
                for line in body[idx + 1:]:
                    if line.startswith(QA_PREFIX) or not line.startswith(">"):
                        break
                    answer.append(line[1:].removeprefix(" "))
                if question:
                    qa_entries.append({"question": question, "answer": "\n".join(answer).rstrip("\n")})
            related_block = heading == "关联讲义" and start > 0 and lines[start - 1] == RELATED_MARKER
            if not explicit and not related_block and heading and heading not in {
                "关联概念卡", "追问深挖", "演示", "插图", "附件", "演示与插图",
            }:
                content = body[:questions[0][0]] if questions else body
                sections.append({"heading": heading, "body": "\n".join(content).strip("\n")})
    return sections, qa_entries, attachments


def _attachment_metadata(lines):
    metadata = {}
    for index, line in enumerate(lines):
        match = ATTACHMENT_LINK.fullmatch(line)
        if not match:
            continue
        demo = match["prefix"] == "- "
        prefix = "  >" if demo else ">"
        quoted = []
        for following in lines[index + 1:]:
            if not following.startswith(prefix):
                break
            quoted.append(unescape(following[len(prefix):].removeprefix(" ")))
        text = "\n".join(quoted)
        if demo:
            alias = (match["alias"] or "").replace(r"\|", "|")
            metadata["demos", match["path"]] = {"title": unescape(alias), "note": text}
        else:
            metadata["images", match["path"]] = {"caption": text}
    return metadata


def _read_note(original, relative, subject, wanted_id=None, *, strict=False):
    raw = original.decode("utf-8-sig")
    match = FRONTMATTER.match(raw)
    if not match:
        if strict and raw.startswith("---") and re.search(r"(?m)^(?:lecture_id:|type:\s*lecture\b)", raw):
            raise _InvalidManagedLecture("Unclosed lecture frontmatter")
        return None
    meta = yaml.safe_load(match[2])
    owner = subject["subject_id"]
    if not isinstance(meta, dict):
        return None
    if (meta.get("subject_id", owner) != owner or meta.get("type", "lecture") != "lecture"
            or not isinstance(meta.get("lecture_id"), str)):
        if strict and (meta.get("type") == "lecture" or "lecture_id" in meta):
            raise _InvalidManagedLecture("Invalid lecture ID, subject, or type")
        return None
    lecture_id = _id(meta["lecture_id"])
    if wanted_id is not None and lecture_id != wanted_id:
        return None
    body = raw[match.end():]
    opening = opening_start = block = None
    user_notes = body.strip()
    user_notes_present = bool(user_notes)
    for marker in _body_markers(body):
        if marker[1] == START:
            if strict and opening is not None:
                raise _InvalidManagedLecture("Unpaired lecture marker")
            opening = marker.end()
            opening_start = marker.start()
        elif opening is not None:
            if block is not None:
                raise _InvalidManagedLecture(f"{relative}: multiple managed marker pairs")
            block = body[opening:marker.start()]
            opening = None
            before = body[:opening_start].strip()
            after = body[marker.end():].strip()
            user_notes = "\n\n".join(part for part in (before, after) if part)
            user_notes_present = bool(user_notes)
        elif strict:
            raise _InvalidManagedLecture("Unpaired lecture marker")
    if strict and opening is not None:
        raise _InvalidManagedLecture("Unpaired lecture marker")
    sections, qa_entries, attachments = _managed_parts(_text(block)) if block is not None else ([], [], {})
    confusion_markers = _extract_confusion_markers(user_notes, sections)
    concept_ids = meta.get("concept_ids")
    concept_ids = list(dict.fromkeys(key for key in concept_ids if isinstance(key, str))) if isinstance(concept_ids, list) else []
    demos = _attachments(meta.get("demos"), "demos", metadata=attachments)
    images = _attachments(meta.get("images"), "images", metadata=attachments)
    summary = {
        "lecture_id": lecture_id, "subject_id": owner, "subject_name": subject["title"],
        "title": _clean_title(str(meta.get("title") or relative.stem)), "concept_ids": concept_ids,
        "section_count": len(sections), "qa_count": len(qa_entries),
        "demo_count": len(demos), "image_count": len(images),
        "updated_at": str(meta.get("updated_at") or ""), "vault_relative_path": relative.as_posix(),
    }
    declared_related_ids = _related_ids(meta.get("related_lecture_ids"), lecture_id)
    return _Lecture(
        summary, sections, qa_entries, demos, images, original,
        user_notes_present, declared_related_ids, user_notes, confusion_markers,
    )


def _lecture_sort_key(note):
    title, lecture_id = note.summary["title"], note.summary["lecture_id"]
    is_topic = bool(LECTURE_TOPIC.search(title))
    number = LECTURE_NUMBER.match(title.removeprefix("专题").lstrip()) or LECTURE_NUMBER.match(lecture_id)
    if number:
        main, *sub = map(int, number[1].split("-"))
        parts = re.split(r"([0-9]+)", (number[2] or "").casefold())
        suffix = tuple(int(part) if i % 2 else part for i, part in enumerate(parts))
    else:
        main, sub, suffix = 0, [], ()
    return is_topic, number is None, main, sub[0] if sub else -1, suffix, title.casefold(), lecture_id


def _scan_lectures(
    root, subjects, maps, lecture_id=None, *, warnings=None, failed_files=None, failed_dirs=None, strict_subject=None,
    read_only=None, read_note=_read_note, renaming_subject=None,
):
    strict_read = read_only is True and failed_files is None
    if read_only is None:
        read_only = read_only_mode()
    for subject in subjects:
        owner = subject["subject_id"]
        directory = maps[owner].parent / LECTURE_DIR
        strict = owner == strict_subject
        try:
            if owner != renaming_subject:
                recover_lecture_rename(root, directory, read_only=read_only)
            folder = _vault_target(root, directory)
            try:
                notes = sorted((path for path in folder.iterdir() if path.suffix.casefold() == ".md"),
                               key=lambda path: (path.name.casefold(), path.name))
            except FileNotFoundError:
                continue
        except (OSError, ValueError, KeyError, TypeError) as exc:
            if strict or strict_read:
                raise ValueError(f"Cannot scan lectures in {directory}: {exc}") from exc
            if failed_files is not None:
                failed_files.setdefault(owner, set()).add(directory.as_posix())
            if failed_dirs is not None:
                failed_dirs.add(owner)
            if warnings is not None:
                warnings.append({"path": directory.as_posix(), "message": f"Lecture scan skipped: {exc}"})
            continue
        seen: dict[str, str] = {}
        found = []
        for path in notes:
            relative = directory / path.name
            rel_posix = relative.as_posix()
            try:
                note = read_note(_vault_target(root, relative).read_bytes(), relative, subject, lecture_id, strict=strict)
            except _InvalidManagedLecture as exc:
                if failed_files is not None:
                    failed_files.setdefault(owner, set()).add(rel_posix)
                if warnings is not None:
                    warnings.append({"path": rel_posix, "message": f"Lecture skipped (preserved on canvas): {exc}"})
                if lecture_id is not None or strict:
                    raise
                continue
            except (OSError, ValueError, yaml.YAMLError, RecursionError) as exc:
                if strict:
                    raise ValueError(f"Cannot read peer lecture {relative}: {exc}") from exc
                if failed_files is not None:
                    failed_files.setdefault(owner, set()).add(rel_posix)
                if warnings is not None:
                    warnings.append({"path": rel_posix, "message": f"Lecture skipped (preserved on canvas): {exc}"})
                continue
            if not note:
                continue
            lid = note.summary["lecture_id"]
            if lid in seen:
                if warnings is not None:
                    warnings.append({
                        "path": rel_posix,
                        "message": f"Duplicate lecture_id {lid!r} ignored (already defined in {seen[lid]})",
                    })
                if lecture_id is not None or strict:
                    raise ValueError(f"Duplicate lecture_id {lid!r} in {seen[lid]} and {rel_posix}")
                continue
            seen[lid] = rel_posix
            found.append(note)
        yield from sorted(found, key=_lecture_sort_key)


def _subjects(conn, subject_id=None):
    subjects = list(conn.execute("SELECT * FROM subjects ORDER BY subject_id"))
    if subject_id is not None and all(row["subject_id"] != subject_id for row in subjects):
        raise ValueError(f"Unknown subject_id {subject_id!r}")
    return subjects


def _lecture_plain_text(text):
    text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    text = re.sub(r"!?(?<!\[)\[([^\]\n]+)\]\([^\)\n]*\)", r"\1", text)
    text = re.sub(r"!?\[\[([^|\]\n]+)(?:\|([^\]\n]+))?\]\]", lambda m: m[2] or m[1], text)
    text = re.sub(r"(?m)^ {0,3}(?:#{1,6}\s+|> ?|(?:`{3,}|~{3,})[^\n]*$)", "", text)
    text = re.sub(r"(?<!\w)(\*\*|__|\*|_|`)([^\n]+?)\1(?!\w)", r"\2", text)
    return unescape(text).strip()


def sync_lecture_index(conn, root=None, subjects=None, maps=None, *, subject_id=None, now=None) -> dict:
    """Refresh the derived search index from managed Markdown."""
    return _sync_lecture_index(conn, root, subjects, maps, subject_id=subject_id, now=now)


def _sync_lecture_index(conn, root=None, subjects=None, maps=None, *, subject_id=None, now=None,
                        renaming_subject=None):
    root = _vault_root() if root is None else root
    subjects = _subjects(conn, subject_id) if subjects is None else subjects
    maps = _project_maps(subjects, _tracked_paths(conn)) if maps is None else maps
    owners = [row for row in subjects if subject_id is None or row["subject_id"] == subject_id]
    scope = " WHERE subject_id = ?" if subject_id is not None else ""
    args = (subject_id,) if subject_id is not None else ()
    previous = {
        (row["subject_id"], row["lecture_id"]): row
        for row in conn.execute(f"SELECT * FROM lectures_index{scope}", args)
    }
    by_path = {(row["subject_id"], row["vault_relative_path"]): row for row in previous.values()}
    digests, warnings, failed, failed_dirs = {}, [], {}, set()

    def read_indexed_note(raw, relative, subject, wanted_id, *, strict):
        key = subject["subject_id"], relative.as_posix()
        digest = hashlib.sha256(raw).hexdigest()
        digests[key] = digest
        cached = by_path.get(key)
        if cached is not None and cached["file_sha256"] == digest:
            summary = {field: cached[field] for field in ("lecture_id", "subject_id", "title", "vault_relative_path")}
            return _Lecture(summary, [], [], [], [], b"", False, [])
        return _read_note(raw, relative, subject, wanted_id, strict=strict)

    timestamp = utc_now(now).isoformat()
    updated = unchanged = removed = 0
    seen = set()
    for note in _scan_lectures(
        root, owners, maps, warnings=warnings, failed_files=failed, failed_dirs=failed_dirs, read_only=True,
        read_note=read_indexed_note, renaming_subject=renaming_subject,
    ):
        summary = note.summary
        owner, lecture_id, path = (summary[key] for key in ("subject_id", "lecture_id", "vault_relative_path"))
        key = owner, lecture_id
        seen.add(key)
        digest = digests[owner, path]
        old = previous.get(key)
        if old is not None and old["file_sha256"] == digest and old["vault_relative_path"] == path:
            unchanged += 1
            continue
        sections = "\n\n".join(
            _lecture_plain_text(item["heading"] + "\n" + item["body"]) for item in note.sections
        )
        qa = "\n\n".join(
            _lecture_plain_text(item["question"] + "\n" + item["answer"]) for item in note.qa_entries
        )
        conn.execute(
            """INSERT INTO lectures_index (subject_id, lecture_id, title, vault_relative_path,
                                           file_sha256, sections_text, qa_text, indexed_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(subject_id, lecture_id) DO UPDATE SET title=excluded.title,
                   vault_relative_path=excluded.vault_relative_path, file_sha256=excluded.file_sha256,
                   sections_text=excluded.sections_text, qa_text=excluded.qa_text, indexed_at=excluded.indexed_at""",
            (owner, lecture_id, summary["title"], path, digest, sections, qa, timestamp),
        )
        updated += 1
    for owner, lecture_id in sorted(previous.keys() - seen):
        path = PurePosixPath(previous[owner, lecture_id]["vault_relative_path"])
        if {path.as_posix(), path.parent.as_posix()} & failed.get(owner, set()):
            continue
        conn.execute("DELETE FROM lectures_index WHERE subject_id = ? AND lecture_id = ?", (owner, lecture_id))
        removed += 1
    return {
        "updated": updated, "unchanged": unchanged, "removed": removed, "warnings": warnings,
        "failed_subjects": sorted(failed_dirs | {owner for owner, paths in failed.items() if paths}),
    }


def _reserve_project(conn, subject_id, relative, now):
    conn.execute(
        "INSERT OR IGNORE INTO sync_state (entity_key, file_path, last_synced_hash, last_synced_at) VALUES (?, ?, '', ?)",
        (f"project:{subject_id}", relative.as_posix(), now.isoformat()),
    )


def _attachment_path(root, project, group, value):
    relative = PurePosixPath(value)
    base = project / ATTACHMENT_DIR / group
    if relative.parts[:1] == (ATTACHMENT_DIR,):
        relative = project / relative
    elif relative.parts[:1] == (group,):
        relative = project / ATTACHMENT_DIR / relative
    extensions = (".html",) if group == "demos" else IMAGE_TYPES
    if relative.parent != base or INVALID_NAME.search(relative.name) or relative.suffix.lower() not in extensions:
        raise ValueError(f"attachment path must point to {base.as_posix()}")
    return relative, _vault_target(root, relative)


def _attachments(items, group, *, root=None, project=None, metadata=None):
    fields = ("title", "note") if group == "demos" else ("caption",)
    entries = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, str) and root is None:
            item = {"path": item, **(metadata or {}).get((group, item), {})}
        if not isinstance(item, dict) or not isinstance(item.get("path"), str) or not item["path"].strip():
            if root is not None:
                raise ValueError("attachment entries require a path")
            continue
        path = item["path"]
        if root is not None:
            path = _attachment_path(root, project, group, path)[0].as_posix()
        entries.append({"path": path, **{name: str(item.get(name) or "") for name in fields}})
    return entries


def _merge_attachments(root, project, group, previous, updates):
    normalized = []
    for item in previous:
        try:
            relative, _ = _attachment_path(root, project, group, item["path"])
            normalized.append({**item, "path": relative.as_posix()})
        except (OSError, ValueError):
            normalized.append(item)
    return _merge_entries(normalized, updates, lambda item: item["path"])


def _find_lecture(root, subjects, maps, lecture_id):
    matches = list(_scan_lectures(root, subjects, maps, lecture_id))
    return matches[0] if matches else None


def _attachment_text(value):
    escaped = escape(value, quote=False).replace("\r", "&#13;")
    # Keep trailing whitespace through managed-block trimming and Markdown parsing.
    return re.sub(r"[ \t]+$", lambda match: "".join(f"&#{ord(char)};" for char in match[0]), escaped)


def _wiki_alias(value):
    return _attachment_text(value).translate(str.maketrans({
        "\\": "&#92;", "[": "&#91;", "]": "&#93;", "|": r"\|", "\n": "&#10;",
    }))


def _quoted_attachment(link, text, prefix):
    if not text:
        return link
    quote = "\n".join(prefix + (" " + _attachment_text(line) if line else "") for line in text.split("\n"))
    return f"{link}\n{quote}"


def _related_lectures(lecture_id, declared, peers):
    # The scan orders each project's notes by path, which also orders incoming links.
    incoming = (key for key, note in peers.items() if lecture_id in note.declared_related_ids)
    ids = dict.fromkeys([*declared, *incoming])
    return [peers[key].summary for key in ids if key != lecture_id and key in peers]


def _related_section(related):
    if not related:
        return ""
    links = [f"- {_wiki_link(PurePosixPath(note['vault_relative_path']), note['title'])}" for note in related]
    return "\n".join([RELATED_MARKER, "## 关联讲义", "", *links])


def _replace_related_section(original, generated):
    if not generated and RELATED_MARKER.encode("utf-8") not in original:
        return original
    raw = original.decode("utf-8")
    header = FRONTMATTER.match(raw.removeprefix("\ufeff"))
    body_start = header.end() + int(raw.startswith("\ufeff"))
    body = raw[body_start:]
    eol = (re.search(r"\r?\n", body) or re.search(r"\r?\n", raw))[0]
    opening = None
    for marker in _body_markers(body):
        if marker[1] == START:
            opening = marker.end()
        elif opening is not None:
            end = marker.start()
            block = body[opening:end]
            intro = CONCEPT_INTRO.match(block) or re.match(r"(?:[ \t]*\r?\n)*", block)
            slot = intro.end()
            previous = RELATED_BLOCK.match(block, slot)
            remainder = previous.end() if previous else slot
            section = generated.replace("\n", eol) + eol if generated else ""
            if section and remainder < len(block):
                section += eol
            body = body[:opening + slot] + section + body[opening + remainder:]
            return (raw[:body_start] + body).encode("utf-8")

    if not generated:
        return original
    if opening is not None:
        raise ValueError("lecture has an unpaired managed marker")
    header_separator = "" if raw[:body_start].endswith("\n") else eol
    block = eol.join((START, generated.replace("\n", eol), END, "", ""))
    return (raw[:body_start] + header_separator + block + body).encode("utf-8")


def refresh_related_lecture_links(root, notes, subject_id=None, *, write=None, strict=False):
    """Refresh just the related lecture section using the current vault scan."""
    by_subject = defaultdict(dict)
    for note in notes:
        owner, lecture_id = note.summary["subject_id"], note.summary["lecture_id"]
        if subject_id is None or subject_id == owner:
            by_subject[owner][lecture_id] = note

    written, warnings = [], []
    for peers in by_subject.values():
        for lecture_id, note in peers.items():
            relative = note.summary["vault_relative_path"]
            related = _related_lectures(lecture_id, note.declared_related_ids, peers)
            try:
                updated = _replace_related_section(note.original, _related_section(related))
                if updated != note.original:
                    (write or _atomic_write)(_vault_target(root, relative), updated, note.original)
                    written.append(relative)
            except (OSError, ValueError) as exc:
                if strict:
                    raise
                warnings.append({"path": relative, "message": f"Related lecture links skipped: {exc}"})
    return written, warnings


def _subject_peers(root, subjects, maps):
    return {note.summary["lecture_id"]: note for note in _scan_lectures(root, subjects, maps)}


def _lecture_heading(title):
    return "# " + re.sub(TITLE_LITERAL + r"|_", lambda match: r"\_" if match[0] == "_" else match[0], title)


def _lecture_stem(title, lecture_id):
    return _safe_filename(title, 72, fallback="") or _safe_filename(lecture_id, 32)


def _managed_note(title, concept_ids, sections, qa_entries, demos, images, concepts, paths, related):
    parts = [_lecture_heading(title), "## 关联概念卡"]
    parts.extend(f"- {_link(paths, key, concepts[key]['title'])}" for key in concept_ids if key in paths)
    if related:
        parts.append(_related_section(related))
    for section in sections:
        body = section["body"]
        fence = None
        for line in body.split("\n"):
            fence = _fence_step(fence, line)
        if fence:
            body += "\n" + fence
        for marker in (SECTION_MARKER, QA_MARKER, ATTACHMENT_MARKER, RELATED_MARKER):
            body = body.replace(marker, marker.replace("<", "&lt;", 1))
        parts.append(f"{SECTION_MARKER}\n## {section['heading']}\n\n{body}".rstrip())
    if qa_entries:
        parts.append(f"{QA_MARKER}\n## 追问深挖")
        for entry in qa_entries:
            lines = [QA_PREFIX + entry["question"]]
            lines.extend("> " + line if line else ">" for line in entry["answer"].split("\n"))
            parts.append("\n".join(lines))
    if demos or images:
        parts.append(f"{ATTACHMENT_MARKER}\n## 演示与插图")
        for item in demos:
            alias = f"|{_wiki_alias(item['title'])}" if item["title"] else ""
            parts.append(_quoted_attachment(f"- [[{item['path']}{alias}]]", item["note"], "  >"))
        for item in images:
            parts.append(_quoted_attachment(f"![[{item['path']}]]", item["caption"], ">"))
    return "\n\n".join(parts)


def _store_lecture(root, relative, original, summary, sections, qa_entries, demos, images, concepts, paths, now, related):
    frontmatter = {
        "type": "lecture", **{key: summary[key] for key in ("lecture_id", "subject_id", "title", "concept_ids")},
        "related_lecture_ids": summary["related_lecture_ids"],
        "demos": [item["path"] for item in demos], "images": [item["path"] for item in images],
        "updated_at": now.isoformat(),
    }
    generated = _managed_note(summary["title"], summary["concept_ids"], sections, qa_entries,
                              demos, images, concepts, paths, related)
    content, warning = _merge_note(original, frontmatter, generated)
    path = _vault_target(root, relative)
    if content != original:
        _atomic_write(path, content, original, create_only=original is None)
    return warning


def save_lecture_note(
    conn, subject_id, lecture_id, title, concept_ids, sections=None, qa_entries=None,
    demos=None, images=None, replace_sections=False, replace_qa=False,
    related_lecture_ids: list[str] | None = None, replace_concept_ids: bool = False, *, now=None,
) -> dict:
    require_writable(conn)
    now = utc_now(now)
    _id(lecture_id)
    title = _clean_title(title)
    if not title or not concept_ids:
        raise ValueError("A lecture requires a title and at least one concept_id")
    concept_ids = list(dict.fromkeys(concept_ids))
    subjects = _subjects(conn, subject_id)
    concepts = {row["concept_id"]: row for row in conn.execute("SELECT * FROM concepts ORDER BY concept_id")}
    if unknown := set(concept_ids) - concepts.keys():
        raise ValueError(f"Unknown concept_ids: {', '.join(sorted(unknown))}")
    root, tracked = _vault_root(), _tracked_paths(conn)
    maps = _project_maps(subjects, tracked)
    project = maps[subject_id].parent
    lecture_dir = project / LECTURE_DIR
    target = _vault_target(root, lecture_dir)
    subject_rows = [row for row in subjects if row["subject_id"] == subject_id]
    previous = _find_lecture(root, subject_rows, maps, lecture_id)
    previous_ids = previous.summary["concept_ids"] if previous else []
    if previous and not replace_sections and not replace_concept_ids:
        concept_ids = list(dict.fromkeys([*previous_ids, *concept_ids]))
    if related_lecture_ids is None:
        declared = previous.declared_related_ids if previous else []
    else:
        declared = _related_ids(related_lecture_ids, lecture_id, strict=True)

    incoming_sections = _entries(sections, "section", "heading", "body", strict=True)
    incoming_qa = _entries(qa_entries, "Q&A", "question", "answer", strict=True)
    overwrite_warnings = []
    if previous and not replace_sections:
        prev_sections = {_normal_key(item["heading"]): item for item in previous.sections}
        for item in incoming_sections:
            old = prev_sections.get(_normal_key(item["heading"]))
            if old is not None and old["body"] != item["body"]:
                overwrite_warnings.append(
                    f"Replaced existing section {item['heading']!r}; call get_lecture_note first when appending."
                )
    if previous and not replace_qa:
        prev_qa = {_normal_key(item["question"]): item for item in previous.qa_entries}
        for item in incoming_qa:
            old = prev_qa.get(_normal_key(item["question"]))
            if old is not None and old["answer"] != item["answer"]:
                overwrite_warnings.append(
                    f"Replaced existing Q&A {item['question']!r}; call get_lecture_note first when appending."
                )
    sections = _merge_entries(
        previous.sections if previous and not replace_sections else [],
        incoming_sections, lambda item: _normal_key(item["heading"]),
    )
    qa_entries = _merge_entries(
        previous.qa_entries if previous and not replace_qa else [],
        incoming_qa, lambda item: _normal_key(item["question"]),
    )
    demos = _merge_attachments(root, project, "demos", previous.demos if previous else [],
                               _attachments(demos, "demos", root=root, project=project))
    images = _merge_attachments(root, project, "images", previous.images if previous else [],
                                _attachments(images, "images", root=root, project=project))
    affected = set(previous_ids + concept_ids)
    owners = {subject_id, *(concepts[key]["subject_id"] for key in affected if key in concepts)}
    warnings = []
    for owner in sorted(owners):
        owner_project = maps[owner].parent
        directory = root / owner_project
        if any((directory / legacy).exists() for legacy in LEGACY_DIRS):
            warnings.extend({"path": owner_project.as_posix(), "message": message}
                            for message in _migrate_legacy_project_dirs(conn, root, owner_project))
    paths = _concept_paths(concepts, maps, _tracked_paths(conn))
    summary = {"lecture_id": lecture_id, "subject_id": subject_id, "title": title, "concept_ids": concept_ids,
               "related_lecture_ids": declared}
    related = _related_lectures(lecture_id, declared, _subject_peers(root, subject_rows, maps))

    def store(relative, original):
        return _store_lecture(root, relative, original, summary, sections, qa_entries,
                              demos, images, concepts, paths, now, related)

    if previous:
        relative = PurePosixPath(previous.summary["vault_relative_path"])
        warning = store(relative, previous.original)
    else:
        stem = _lecture_stem(title, lecture_id)
        for attempt in range(8):
            reserved = {(lecture_dir / file.name).as_posix().casefold() for file in target.iterdir()} if target.is_dir() else set()
            relative = _allocate_path(lecture_id, lecture_dir, stem, ".md", {}, reserved)
            try:
                warning = store(relative, None)
                break
            except FileExistsError:
                if attempt == 7:
                    raise
                # Another writer may have published this lecture ID since the initial scan.
                if _find_lecture(root, subject_rows, maps, lecture_id) is not None:
                    raise ValueError(f"Lecture {lecture_id!r} was created concurrently; retry the save") from None

    for owner in sorted(owners):
        _reserve_project(conn, owner, maps[owner], now)
    notes = list(_scan_lectures(root, subjects, maps))
    _, link_warnings = refresh_related_lecture_links(root, notes, subject_id)
    warnings.extend(link_warnings)
    warnings.extend(_refresh_concept_notes(
        conn, root, maps, concepts, paths, affected, [note.summary for note in notes], now,
    ))
    if warning:
        warnings.insert(0, {"path": relative.as_posix(), "message": warning})
    for message in overwrite_warnings:
        warnings.append({"path": relative.as_posix(), "message": message})
    index = sync_lecture_index(conn, root, subjects, maps, now=now)
    warnings.extend(item for item in index["warnings"] if item not in warnings)
    return {**summary, "vault_relative_path": relative.as_posix(), "updated_at": now.isoformat(), "warnings": warnings}


WIKILINK = re.compile(
    r"(?<!\x60)(\x60+)(?!\x60).*?(?<!\x60)\1(?!\x60)"
    r"|<(?P<closing>/)?(?P<html>code|pre)\b(?:[^<>\"'\r\n]|\"[^\"\r\n]*\"|'[^'\r\n]*')*>"
    r"|(?<!\\)\[\[(?P<target>(?:(?!\\\|)[^#|\[\]\r\n])+)(?P<suffix>(?:[#|]|\\\|)[^\]\r\n]*)?\]\]",
    re.IGNORECASE,
)
LIST_ITEM = re.compile(r"^ {0,3}(?:[-+*]|\d{1,9}[.)])[ \t]+")
SYSTEM_SKIP_DIRS = {".obsidian", ".trash", ".git", "node_modules"}
IMMUTABLE_DIRS = {
    RESOURCE_DIR.casefold(), *(old.casefold() for old, new in LEGACY_DIRS.items() if new == RESOURCE_DIR),
    *SYSTEM_SKIP_DIRS,
}


def _vault_files(root, suffix, *, include_resources=False):
    def raise_error(error):
        raise error

    skip_dirs = SYSTEM_SKIP_DIRS if include_resources else IMMUTABLE_DIRS
    for directory, dirs, names in os.walk(root, onerror=raise_error):
        folder = Path(directory)
        dirs[:] = sorted(name for name in dirs if name.casefold() not in skip_dirs and not _is_link(folder / name))
        for name in sorted(names):
            path = folder / name
            if path.suffix.casefold() == suffix and not _is_link(path) and path.is_file():
                yield PurePosixPath(path.relative_to(root).as_posix())


def _vault_markdown(root):
    yield from _vault_files(root, ".md", include_resources=False)


def _rewrite_lecture_wikilinks(original, full_paths, bare_stems):
    if b"[[" not in original:
        return original

    html_code = []

    def replace(match):
        if element := match["html"]:
            element = element.casefold()
            if match["closing"]:
                if html_code and html_code[-1] == element:
                    html_code.pop()
            elif not match[0].endswith("/>"):
                html_code.append(element)
            return match[0]
        target = match["target"]
        if target is None or html_code:
            return match[0]
        extension = target[-3:] if target.casefold().endswith(".md") else ""
        stem = target[:-3] if extension else target
        paths = full_paths if "/" in stem else bare_stems
        if replacement := paths.get(stem.casefold()):
            return f"[[{replacement}{extension}{match['suffix'] or ''}]]"
        if extension and (replacement := paths.get(target.casefold())):
            return f"[[{replacement}{match['suffix'] or ''}]]"
        return match[0]

    lines = original.decode("utf-8", errors="surrogateescape").splitlines(keepends=True)
    fence, quote_depth, list_indent = None, 0, 0
    for index, line in enumerate(lines):
        depth, content = _quote_content(line.removeprefix("\ufeff"))
        if html_code:
            lines[index] = WIKILINK.sub(replace, line)
            continue
        content = content.expandtabs(4)
        indent = len(content) - len(content.lstrip(" "))
        if fence and (depth < quote_depth or (depth == quote_depth and indent < list_indent and content.strip())):
            fence = None
        if fence:
            if depth == quote_depth and indent >= list_indent:
                fence = _fence_step(fence, content[list_indent:])
            continue
        if depth != quote_depth or (content.strip() and indent < list_indent):
            list_indent = 0
        quote_depth = depth
        nested = content[list_indent:]
        if item := LIST_ITEM.match(nested):
            list_indent += item.end()
            nested = nested[item.end():]
        if nested.startswith("    "):
            continue
        fence = _fence_step(None, nested)
        if not fence:
            lines[index] = WIKILINK.sub(replace, line)
    return "".join(lines).encode("utf-8", errors="surrogateescape")


def _retitle_lecture(original, title, timestamp):
    raw = original.decode("utf-8")
    bom = "\ufeff" if raw.startswith("\ufeff") else ""
    raw = raw.removeprefix(bom) if bom else raw
    header = FRONTMATTER.match(raw)
    opening, yaml_source, closing = header.groups()
    eol = "\r\n" if opening.endswith("\r\n") else "\n"
    body = raw[header.end():]
    start = None
    for marker in _body_markers(body):
        if marker[1] == START:
            start = marker.end()
        elif start is not None:
            block = body[start:marker.start()]
            prefix = re.match(r"(?:[ \t]*\r?\n)+", block)
            if prefix:
                position = prefix.end()
                heading = re.match(r"# [^\r\n]*(?=\r?\n)", block[position:])
                end = position + (heading.end() if heading else 0)
                line = _lecture_heading(title)
                block = block[:position] + line + ("" if heading else eol + eol) + block[end:]
                body = body[:start] + block + body[marker.start():]
            break
    else:
        heading = next(_body_markers(body, re.compile(r"^ {0,3}#[ \t]+[^\r\n]*", re.MULTILINE)), None)
        if heading is not None:
            body = body[:heading.start()] + _lecture_heading(title) + body[heading.end():]
    metadata = _merge_yaml(yaml_source, {"title": title, "updated_at": timestamp}, eol)
    return (bom + opening + metadata + closing + body).encode("utf-8")


def _rename_canvas(root, relative, sources, targets, warnings, *, match_node_ids=True):
    try:
        path = _vault_target(root, relative)
        original = path.read_bytes()
        canvas = _load_canvas(original)
        nodes = canvas.get("nodes", [])
        if not isinstance(nodes, list) or any(not isinstance(node, dict) for node in nodes):
            raise ValueError("Canvas nodes must be a list of objects")
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as exc:
        warnings.append({"path": relative.as_posix(), "message": f"Canvas skipped: {exc}"})
        return None
    files = {f"lc:lecture:{lecture_id}": target.as_posix() for lecture_id, target in targets.items()} if match_node_ids else {}
    old_paths = {source.as_posix().casefold(): targets[key].as_posix() for key, source in sources.items()}
    changed = False
    for node in nodes:
        file = node.get("file")
        if node.get("type") != "file" or not isinstance(file, str):
            continue
        node_id = node.get("id")
        target = files.get(node_id) if isinstance(node_id, str) else None
        target = target or old_paths.get(file.casefold())
        if target is not None and file != target:
            node["file"] = target
            changed = True
    if changed:
        try:
            return path, _canvas_bytes(canvas), original
        except (ValueError, RecursionError) as exc:
            warnings.append({"path": relative.as_posix(), "message": f"Canvas skipped: {exc}"})


def _preview_legacy_paths(root, projects, tracked):
    moved = {}
    for project in projects:
        for legacy in LEGACY_DIRS:
            for path in _vault_target(root, project / legacy).rglob("*"):
                relative = PurePosixPath(path.relative_to(root).as_posix())
                try:
                    source = _vault_target(root, relative)
                    target = _migration_destination(project, relative)
                    if source.is_file() and not _vault_target(root, target).exists():
                        moved[relative] = target
                except (OSError, ValueError):
                    continue
    paths = tracked.copy()
    for key, relative in tracked.items():
        for project in projects:
            destination = _migration_destination(project, relative)
            if destination is not None:
                if relative in moved or (not (root / relative).exists() and (root / destination).is_file()):
                    paths[key] = destination
                break
    return paths, moved


def _plan_lecture_links(root, moved, notes, sources, now, migrated):
    all_markdown = [migrated.get(relative, relative) for relative in _vault_files(root, ".md", include_resources=True)] if moved else []
    markdown = {
        migrated.get(relative, relative): relative for relative in _vault_markdown(root)
        if not IMMUTABLE_DIRS.intersection(part.casefold() for part in migrated.get(relative, relative).parts[:-1])
    } if moved else {}
    original_counts = Counter(path.stem.casefold() for path in all_markdown)
    final_counts = original_counts.copy()
    for source, target in moved.items():
        final_counts[source.stem.casefold()] -= 1
        final_counts[target.stem.casefold()] += 1
    full_paths, bare_stems = {}, {}
    for source, target in moved.items():
        full_paths[source.with_suffix("").as_posix().casefold()] = target.with_suffix("").as_posix()
        if original_counts[source.stem.casefold()] == 1:
            bare_stems[source.stem.casefold()] = (
                target.stem if final_counts[target.stem.casefold()] == 1 else target.with_suffix("").as_posix()
            )
    changed = {}
    originals = {sources[key]: note.original for key, (note, _) in notes.items()}
    for relative, disk_path in markdown.items():
        original = originals[relative] if relative in originals else _vault_target(root, disk_path).read_bytes()
        rewritten = _rewrite_lecture_wikilinks(original, full_paths, bare_stems)
        if rewritten != original:
            changed[relative] = (original, rewritten)
    for key, (note, title) in notes.items():
        relative = sources[key]
        original, content = changed.get(relative, (note.original, note.original))
        changed[relative] = (original, _retitle_lecture(content, title, now.isoformat()))
    return changed


def rename_lectures(conn, subject_id: str, updates: list[dict], *, dry_run: bool = False, now=None) -> dict:
    if not dry_run:
        require_writable(conn)
    subjects = _subjects(conn, subject_id)
    if not updates:
        raise ValueError("Lecture rename requires at least one update")
    now = utc_now(now)
    root, tracked = _vault_root(), _tracked_paths(conn)
    maps = _project_maps(subjects, tracked)
    directory = maps[subject_id].parent / LECTURE_DIR
    warnings = []
    lecture_notes = list(_scan_lectures(
        root, subjects, maps, warnings=warnings, strict_subject=subject_id, read_only=dry_run,
    ))
    existing = {note.summary["lecture_id"]: note for note in lecture_notes if note.summary["subject_id"] == subject_id}
    notes = {}
    for update in updates:
        lecture_id = _id(update["lecture_id"])
        title = _clean_title(update["new_title"])
        if lecture_id in notes:
            raise ValueError(f"Duplicate lecture_id {lecture_id!r} in updates")
        if not title:
            raise ValueError(f"Empty new_title for lecture {lecture_id!r}")
        note = existing.get(lecture_id)
        if note is None:
            raise ValueError(f"Unknown lecture_id {lecture_id!r} for subject {subject_id!r}")
        notes[lecture_id] = (note, title)

    sources = {key: PurePosixPath(note.summary["vault_relative_path"]) for key, (note, _) in notes.items()}
    targets = {key: directory / (_lecture_stem(title, key) + ".md") for key, (_, title) in notes.items()}
    source_names = {source.name for source in sources.values()}
    occupied = {path.name.casefold() for path in _vault_target(root, directory).iterdir()
                if path.name not in source_names}
    for target in targets.values():
        if target.name.casefold() in occupied:
            raise ValueError(f"Lecture filename collision: {target.as_posix()}")
        _vault_target(root, target)
        occupied.add(target.name.casefold())

    moved = {source: targets[key] for key, source in sources.items() if source != targets[key]}
    canvas_rel = maps[subject_id].parent / "00_知识地图.canvas"
    canvas_writes: list[tuple[PurePosixPath, tuple[Path, bytes, bytes]]] = []
    if primary_canvas := _rename_canvas(root, canvas_rel, sources, targets, warnings, match_node_ids=True):
        canvas_writes.append((canvas_rel, primary_canvas))
    if moved:
        for other_canvas_rel in _vault_files(root, ".canvas", include_resources=False):
            if other_canvas_rel.as_posix().casefold() == canvas_rel.as_posix().casefold():
                continue
            if other_write := _rename_canvas(root, other_canvas_rel, sources, targets, warnings, match_node_ids=False):
                canvas_writes.append((other_canvas_rel, other_write))
    subject_canvas_by_path = {
        (maps[row["subject_id"]].parent / "00_知识地图.canvas").as_posix().casefold(): row["subject_id"]
        for row in subjects
    }
    concepts = {row["concept_id"]: row for row in conn.execute("SELECT * FROM concepts ORDER BY concept_id")}
    affected = {key for note, _ in notes.values() for key in note.summary["concept_ids"]}
    owners = {subject_id, *(concepts[key]["subject_id"] for key in affected if key in concepts)}
    projects = [maps[owner].parent for owner in sorted(owners)]
    transaction = nullcontext() if dry_run else lecture_rename_transaction(conn, root, directory)
    with transaction as journal:
        migrated = {}
        if journal is None:
            tracked, migrated = _preview_legacy_paths(root, projects, tracked)
        else:
            for project in projects:
                warnings.extend({"path": project.as_posix(), "message": warning}
                                for warning in _migrate_legacy_project_dirs(
                                    conn, root, project, remap_canvas=False, move=journal.move,
                                    remove_empty=journal.remove_empty,
                                ))
            tracked = _tracked_paths(conn)
        paths = _concept_paths(concepts, maps, tracked)
        changed_notes = _plan_lecture_links(root, moved, notes, sources, now, migrated)
        staged = {}
        fallback = {target: source for source, target in migrated.items()}

        def stage(path, content, original):
            relative = PurePosixPath(path.relative_to(root).as_posix())
            first = staged[relative][0] if relative in staged else original
            staged[relative] = (first, content)

        def read(path):
            relative = PurePosixPath(path.relative_to(root).as_posix())
            if relative in staged:
                return staged[relative][1]
            return _vault_target(root, fallback.get(relative, relative)).read_bytes()

        for relative, (original, content) in changed_notes.items():
            target = moved.get(relative, relative)
            stage(_vault_target(root, target), content, None if relative in moved else original)
        updated_notes = []
        by_owner = {row["subject_id"]: row for row in subjects}
        for note in lecture_notes:
            relative = PurePosixPath(note.summary["vault_relative_path"])
            target = moved.get(relative, relative)
            if relative in changed_notes:
                owner = note.summary["subject_id"]
                note = _read_note(staged[target][1], target, by_owner[owner], strict=owner == subject_id)
                if note is None:
                    raise ValueError(f"Renamed lecture could not be read back: {target}")
            updated_notes.append(note)
        updated_notes.sort(key=lambda note: (note.summary["subject_id"], _lecture_sort_key(note)))
        refresh_related_lecture_links(root, updated_notes, subject_id, write=stage, strict=True)
        warnings.extend(_refresh_concept_notes(
            conn, root, maps, concepts, paths, affected, [note.summary for note in updated_notes], now,
            write=stage, read=read, track=not dry_run, strict=True,
        ))
        for _, canvas_write in canvas_writes:
            stage(*canvas_write)
        rewritten = {relative: (original, content) for relative, (original, content) in staged.items() if content != original}
        if journal is not None:
            for relative in moved:
                source = _vault_target(root, relative)
                if journal.move(source).read_bytes() != changed_notes[relative][0]:
                    raise ValueError(f"Lecture changed while renaming: {relative}")
            for relative, (original, content) in rewritten.items():
                journal.write(_vault_target(root, relative), content, original, writer=_atomic_write)
            for c_rel, c_write in canvas_writes:
                if c_owner := subject_canvas_by_path.get(c_rel.as_posix().casefold()):
                    _track_file(conn, f"canvas:{c_owner}", c_rel, c_write[1], now)
            _sync_lecture_index(conn, root, subjects, maps, now=now, renaming_subject=subject_id)
    return {
        "subject_id": subject_id,
        "dry_run": dry_run,
        "renamed": [
            {"lecture_id": key, "old_title": note.summary["title"], "new_title": title,
             "old_path": sources[key].as_posix(), "new_path": targets[key].as_posix()}
            for key, (note, title) in notes.items()
        ],
        "rewritten_files": sorted(relative.as_posix() for relative in rewritten), "warnings": warnings,
    }


USER_NOTES_PREVIEW_LIMIT = 4000


def _update_related_ids_frontmatter(original, related_ids, timestamp):
    raw = original.decode("utf-8")
    bom = "\ufeff" if raw.startswith("\ufeff") else ""
    raw = raw.removeprefix(bom) if bom else raw
    header = FRONTMATTER.match(raw)
    opening, yaml_source, closing = header.groups()
    eol = "\r\n" if opening.endswith("\r\n") else "\n"
    metadata = _merge_yaml(yaml_source, {"related_lecture_ids": list(related_ids), "updated_at": timestamp}, eol)
    return (bom + opening + metadata + closing + raw[header.end():]).encode("utf-8")


def _trash_target(root, source_relative, now, reserved):
    base = PurePosixPath(".trash") / source_relative.name
    candidate = base
    _vault_target(root, candidate)
    if _vault_target(root, candidate).exists() or candidate.as_posix().casefold() in reserved:
        stamp = now.strftime("%Y%m%dT%H%M%SZ")
        stem, suffix = source_relative.stem, source_relative.suffix
        counter = 1
        while True:
            tag = stamp if counter == 1 else f"{stamp}_{counter}"
            candidate = PurePosixPath(".trash") / f"{stem}_{tag}{suffix}"
            if not _vault_target(root, candidate).exists() and candidate.as_posix().casefold() not in reserved:
                break
            counter += 1
        _vault_target(root, candidate)
    reserved.add(candidate.as_posix().casefold())
    return candidate


def _delete_canvas(root, relative, deleted_ids, deleted_paths, redirect_targets, warnings, *, primary=True):
    try:
        path = _vault_target(root, relative)
        original = path.read_bytes()
        canvas = _load_canvas(original)
        nodes = canvas.get("nodes", [])
        edges = canvas.get("edges", [])
        if not isinstance(nodes, list) or any(not isinstance(node, dict) for node in nodes):
            raise ValueError("Canvas nodes must be a list of objects")
        if not isinstance(edges, list) or any(not isinstance(edge, dict) for edge in edges):
            raise ValueError("Canvas edges must be a list of objects")
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as exc:
        warnings.append({"path": relative.as_posix(), "message": f"Canvas skipped: {exc}"})
        return None

    managed_delete_ids = {f"lc:lecture:{lid}" for lid in deleted_ids} if primary else set()
    redirect_by_path = {
        deleted_paths[lid].as_posix().casefold(): target.as_posix()
        for lid, target in redirect_targets.items()
    }
    removed_node_ids = set()
    new_nodes = []
    changed = False
    for node in nodes:
        node_id = node.get("id")
        if isinstance(node_id, str) and node_id in managed_delete_ids:
            removed_node_ids.add(node_id)
            changed = True
            continue
        file = node.get("file")
        if node.get("type") == "file" and isinstance(file, str):
            replacement = redirect_by_path.get(file.casefold())
            if replacement is not None and file != replacement:
                node["file"] = replacement
                changed = True
        new_nodes.append(node)
    if removed_node_ids:
        new_edges = [
            edge for edge in edges
            if edge.get("fromNode") not in removed_node_ids and edge.get("toNode") not in removed_node_ids
        ]
        if len(new_edges) != len(edges):
            changed = True
        canvas["edges"] = new_edges
    if changed:
        canvas["nodes"] = new_nodes
        try:
            return path, _canvas_bytes(canvas), original
        except (ValueError, RecursionError) as exc:
            warnings.append({"path": relative.as_posix(), "message": f"Canvas skipped: {exc}"})
    return None


def _find_dangling_backlinks(content, full_paths, bare_stems):
    if b"[[" not in content or (not full_paths and not bare_stems):
        return set()
    hits = set()
    html_code = []

    def inspect(match):
        if element := match["html"]:
            element = element.casefold()
            if match["closing"]:
                if html_code and html_code[-1] == element:
                    html_code.pop()
            elif not match[0].endswith("/>"):
                html_code.append(element)
            return match[0]
        target = match["target"]
        if target is None or html_code:
            return match[0]
        extension = target[-3:] if target.casefold().endswith(".md") else ""
        stem = target[:-3] if extension else target
        lookup = full_paths if "/" in stem else bare_stems
        if lid := lookup.get(stem.casefold()):
            hits.add(lid)
        elif extension and (lid := lookup.get(target.casefold())):
            hits.add(lid)
        return match[0]

    lines = content.decode("utf-8", errors="surrogateescape").splitlines(keepends=True)
    fence, quote_depth, list_indent = None, 0, 0
    for line in lines:
        depth, text = _quote_content(line.removeprefix("\ufeff"))
        if html_code:
            WIKILINK.sub(inspect, line)
            continue
        text = text.expandtabs(4)
        indent = len(text) - len(text.lstrip(" "))
        if fence and (depth < quote_depth or (depth == quote_depth and indent < list_indent and text.strip())):
            fence = None
        if fence:
            if depth == quote_depth and indent >= list_indent:
                fence = _fence_step(fence, text[list_indent:])
            continue
        if depth != quote_depth or (text.strip() and indent < list_indent):
            list_indent = 0
        quote_depth = depth
        nested = text[list_indent:]
        if item := LIST_ITEM.match(nested):
            list_indent += item.end()
            nested = nested[item.end():]
        if nested.startswith("    "):
            continue
        fence = _fence_step(None, nested)
        if not fence:
            WIKILINK.sub(inspect, line)
    return hits


def delete_lectures(
    conn, subject_id: str, lecture_ids: list[str], *, redirect_to: dict[str, str] | None = None,
    dry_run: bool = True, allow_user_notes: bool = False, now=None,
) -> dict:
    """Safely move lectures to vault/.trash/ with dry-run preview, user_notes guard, and wikilink redirects."""
    if not dry_run:
        require_writable(conn)
    subjects = _subjects(conn, subject_id)
    if not lecture_ids:
        raise ValueError("Lecture deletion requires at least one lecture_id")
    ordered_ids: list[str] = []
    seen_ids: set[str] = set()
    for raw_id in lecture_ids:
        lid = _id(raw_id)
        if lid in seen_ids:
            raise ValueError(f"Duplicate lecture_id {lid!r} in lecture_ids")
        seen_ids.add(lid)
        ordered_ids.append(lid)

    now = utc_now(now)
    root, tracked = _vault_root(), _tracked_paths(conn)
    maps = _project_maps(subjects, tracked)
    directory = maps[subject_id].parent / LECTURE_DIR
    warnings = []
    lecture_notes = list(_scan_lectures(
        root, subjects, maps, warnings=warnings, strict_subject=subject_id, read_only=dry_run,
    ))
    existing = {note.summary["lecture_id"]: note for note in lecture_notes if note.summary["subject_id"] == subject_id}

    delete_notes = {}
    for lid in ordered_ids:
        note = existing.get(lid)
        if note is None:
            raise ValueError(f"Unknown lecture_id {lid!r} for subject {subject_id!r}")
        delete_notes[lid] = note

    redirect_map: dict[str, str] = {}
    for src_raw, dst_raw in (redirect_to or {}).items():
        src_id = _id(src_raw)
        dst_id = _id(dst_raw)
        if src_id not in delete_notes:
            raise ValueError(f"redirect_to key {src_id!r} must be included in lecture_ids")
        if dst_id in delete_notes:
            raise ValueError(f"redirect_to target {dst_id!r} cannot also be deleted")
        if dst_id not in existing:
            raise ValueError(f"Unknown redirect_to target lecture_id {dst_id!r} for subject {subject_id!r}")
        redirect_map[src_id] = dst_id

    blocked_user_notes = []
    for lid in ordered_ids:
        note = delete_notes[lid]
        if note.user_notes_present:
            blocked_user_notes.append({
                "lecture_id": lid,
                "title": note.summary["title"],
                "vault_relative_path": note.summary["vault_relative_path"],
                "user_notes": note.user_notes[:USER_NOTES_PREVIEW_LIMIT],
                "truncated": len(note.user_notes) > USER_NOTES_PREVIEW_LIMIT,
            })
    if not dry_run and blocked_user_notes and not allow_user_notes:
        flagged = ", ".join(item["lecture_id"] for item in blocked_user_notes)
        raise ValueError(
            f"Deletion blocked because lectures contain personal user_notes ({flagged}). "
            "Review user_notes with dry_run=True and confirm with allow_user_notes=True to proceed."
        )

    deleted_paths = {lid: PurePosixPath(delete_notes[lid].summary["vault_relative_path"]) for lid in ordered_ids}
    redirect_targets = {
        src_id: PurePosixPath(existing[dst_id].summary["vault_relative_path"])
        for src_id, dst_id in redirect_map.items()
    }
    reserved_trash: set[str] = set()
    trash_paths = {lid: _trash_target(root, deleted_paths[lid], now, reserved_trash) for lid in ordered_ids}

    canvas_rel = maps[subject_id].parent / "00_知识地图.canvas"
    canvas_writes: list[tuple[PurePosixPath, tuple[Path, bytes, bytes]]] = []
    if primary_canvas := _delete_canvas(
        root, canvas_rel, seen_ids, deleted_paths, redirect_targets, warnings, primary=True,
    ):
        canvas_writes.append((canvas_rel, primary_canvas))
    if redirect_targets:
        for other_canvas_rel in _vault_files(root, ".canvas", include_resources=False):
            if other_canvas_rel.as_posix().casefold() == canvas_rel.as_posix().casefold():
                continue
            if other_write := _delete_canvas(
                root, other_canvas_rel, seen_ids, deleted_paths, redirect_targets, warnings, primary=False,
            ):
                canvas_writes.append((other_canvas_rel, other_write))
    subject_canvas_by_path = {
        (maps[row["subject_id"]].parent / "00_知识地图.canvas").as_posix().casefold(): row["subject_id"]
        for row in subjects
    }

    concepts = {row["concept_id"]: row for row in conn.execute("SELECT * FROM concepts ORDER BY concept_id")}
    affected = {key for note in delete_notes.values() for key in note.summary["concept_ids"]}
    affected.update(key for dst_id in redirect_map.values() for key in existing[dst_id].summary["concept_ids"])
    owners = {subject_id, *(concepts[key]["subject_id"] for key in affected if key in concepts)}
    projects = [maps[owner].parent for owner in sorted(owners)]

    transaction = nullcontext() if dry_run else lecture_rename_transaction(conn, root, directory)
    with transaction as journal:
        migrated = {}
        if journal is None:
            tracked, migrated = _preview_legacy_paths(root, projects, tracked)
        else:
            for project in projects:
                warnings.extend({"path": project.as_posix(), "message": warning}
                                for warning in _migrate_legacy_project_dirs(
                                    conn, root, project, remap_canvas=False, move=journal.move,
                                    remove_empty=journal.remove_empty,
                                ))
            tracked = _tracked_paths(conn)
        paths = _concept_paths(concepts, maps, tracked)

        deleted_rel_set = {rel.as_posix().casefold() for rel in deleted_paths.values()}
        all_markdown = [migrated.get(relative, relative) for relative in _vault_files(root, ".md", include_resources=True)]
        markdown = {
            migrated.get(relative, relative): relative for relative in _vault_markdown(root)
            if not IMMUTABLE_DIRS.intersection(part.casefold() for part in migrated.get(relative, relative).parts[:-1])
            and migrated.get(relative, relative).as_posix().casefold() not in deleted_rel_set
        }
        original_counts = Counter(path.stem.casefold() for path in all_markdown)
        final_counts = original_counts.copy()
        for source in deleted_paths.values():
            final_counts[source.stem.casefold()] -= 1

        full_paths, bare_stems = {}, {}
        for src_id, target in redirect_targets.items():
            source = deleted_paths[src_id]
            full_paths[source.with_suffix("").as_posix().casefold()] = target.with_suffix("").as_posix()
            if original_counts[source.stem.casefold()] == 1:
                bare_stems[source.stem.casefold()] = (
                    target.stem if final_counts[target.stem.casefold()] == 1 else target.with_suffix("").as_posix()
                )

        changed_notes: dict[PurePosixPath, tuple[bytes, bytes]] = {}
        if full_paths or bare_stems:
            for relative, disk_path in markdown.items():
                original = _vault_target(root, disk_path).read_bytes()
                rewritten_bytes = _rewrite_lecture_wikilinks(original, full_paths, bare_stems)
                if rewritten_bytes != original:
                    changed_notes[relative] = (original, rewritten_bytes)

        for lid, note in existing.items():
            if lid in seen_ids:
                continue
            if any(ref in seen_ids for ref in note.declared_related_ids):
                new_related = []
                for ref in note.declared_related_ids:
                    mapped = redirect_map.get(ref) if ref in seen_ids else ref
                    if mapped and mapped != lid and mapped not in new_related:
                        new_related.append(mapped)
                relative = PurePosixPath(note.summary["vault_relative_path"])
                original, current = changed_notes.get(relative, (note.original, note.original))
                changed_notes[relative] = (
                    original, _update_related_ids_frontmatter(current, new_related, now.isoformat()),
                )

        staged: dict[PurePosixPath, tuple[bytes | None, bytes]] = {}
        fallback = {target: source for source, target in migrated.items()}

        def stage(path, content, original):
            relative = PurePosixPath(path.relative_to(root).as_posix())
            first = staged[relative][0] if relative in staged else original
            staged[relative] = (first, content)

        def read(path):
            relative = PurePosixPath(path.relative_to(root).as_posix())
            if relative in staged:
                return staged[relative][1]
            return _vault_target(root, fallback.get(relative, relative)).read_bytes()

        for relative, (original, content) in changed_notes.items():
            stage(_vault_target(root, relative), content, original)

        remaining_notes = []
        by_owner = {row["subject_id"]: row for row in subjects}
        for note in lecture_notes:
            if note.summary["subject_id"] == subject_id and note.summary["lecture_id"] in seen_ids:
                continue
            relative = PurePosixPath(note.summary["vault_relative_path"])
            if relative in staged:
                owner = note.summary["subject_id"]
                note = _read_note(staged[relative][1], relative, by_owner[owner], strict=owner == subject_id)
                if note is None:
                    raise ValueError(f"Updated lecture could not be read back: {relative}")
            remaining_notes.append(note)
        remaining_notes.sort(key=lambda note: (note.summary["subject_id"], _lecture_sort_key(note)))
        refresh_related_lecture_links(root, remaining_notes, subject_id, write=stage, strict=True)
        warnings.extend(_refresh_concept_notes(
            conn, root, maps, concepts, paths, affected, [note.summary for note in remaining_notes], now,
            write=stage, read=read, track=not dry_run, strict=True,
        ))
        for _, canvas_write in canvas_writes:
            stage(*canvas_write)

        unredirected_full, unredirected_bare = {}, {}
        for lid in ordered_ids:
            if lid in redirect_map:
                continue
            source = deleted_paths[lid]
            unredirected_full[source.with_suffix("").as_posix().casefold()] = lid
            if original_counts[source.stem.casefold()] == 1:
                unredirected_bare[source.stem.casefold()] = lid
        dangling_backlinks = []
        dangling_seen: set[tuple[str, str]] = set()
        if unredirected_full or unredirected_bare:
            all_readable_md = {
                migrated.get(relative, relative): relative
                for relative in _vault_files(root, ".md", include_resources=True)
                if migrated.get(relative, relative).as_posix().casefold() not in deleted_rel_set
            }
            for relative, disk_path in sorted(all_readable_md.items()):
                final_bytes = staged[relative][1] if relative in staged else _vault_target(root, disk_path).read_bytes()
                for hit_id in sorted(_find_dangling_backlinks(final_bytes, unredirected_full, unredirected_bare)):
                    key = (relative.as_posix(), hit_id)
                    if key not in dangling_seen:
                        dangling_seen.add(key)
                        dangling_backlinks.append({"path": relative.as_posix(), "lecture_id": hit_id})
            unredirected_canvas_paths = {
                deleted_paths[lid].as_posix().casefold(): lid
                for lid in ordered_ids if lid not in redirect_map
            }
            for c_rel in _vault_files(root, ".canvas", include_resources=False):
                try:
                    c_bytes = staged[c_rel][1] if c_rel in staged else _vault_target(root, c_rel).read_bytes()
                    c_obj = _load_canvas(c_bytes)
                    nodes = c_obj.get("nodes", [])
                    if not isinstance(nodes, list):
                        continue
                except (OSError, ValueError, RecursionError):
                    continue
                for node in nodes:
                    if not isinstance(node, dict) or node.get("type") != "file":
                        continue
                    file_val = node.get("file")
                    if isinstance(file_val, str) and (hit_id := unredirected_canvas_paths.get(file_val.casefold())):
                        key = (c_rel.as_posix(), hit_id)
                        if key not in dangling_seen:
                            dangling_seen.add(key)
                            dangling_backlinks.append({"path": c_rel.as_posix(), "lecture_id": hit_id})

        rewritten = {relative: (original, content) for relative, (original, content) in staged.items() if content != original}
        if journal is not None:
            for lid in ordered_ids:
                source = _vault_target(root, deleted_paths[lid])
                if source.read_bytes() != delete_notes[lid].original:
                    raise ValueError(f"Lecture changed while deleting: {deleted_paths[lid]}")
                journal.move(source, _vault_target(root, trash_paths[lid]))
            for relative, (original, content) in rewritten.items():
                journal.write(_vault_target(root, relative), content, original, writer=_atomic_write)
            for c_rel, c_write in canvas_writes:
                if c_owner := subject_canvas_by_path.get(c_rel.as_posix().casefold()):
                    _track_file(conn, f"canvas:{c_owner}", c_rel, c_write[1], now)
            _sync_lecture_index(conn, root, subjects, maps, now=now, renaming_subject=subject_id)

    return {
        "subject_id": subject_id,
        "dry_run": dry_run,
        "deleted": [
            {
                "lecture_id": lid,
                "title": delete_notes[lid].summary["title"],
                "old_path": deleted_paths[lid].as_posix(),
                "trash_path": trash_paths[lid].as_posix(),
                "redirect_to": redirect_map.get(lid),
                "demos_count": delete_notes[lid].summary["demo_count"],
                "images_count": delete_notes[lid].summary["image_count"],
                "user_notes_present": delete_notes[lid].user_notes_present,
            }
            for lid in ordered_ids
        ],
        "blocked_user_notes": blocked_user_notes,
        "rewritten_files": sorted(relative.as_posix() for relative in rewritten),
        "dangling_backlinks": dangling_backlinks,
        "warnings": warnings,
    }


def _read_image_source(source_path):
    if not source_path:
        raise ValueError("image_copy requires source_path")
    source = Path(source_path).expanduser().absolute()
    if ".." in source.parts or any(_is_link(path) for path in (source, *source.parents)):
        raise ValueError("image source must not traverse parent directories or symlinks")
    if source.suffix.lower() not in IMAGE_TYPES or not source.is_file():
        raise ValueError("image source must be a regular image file with a supported extension")
    with source.open("rb") as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise ValueError("image source must be a regular file")
        content = file.read(IMAGE_LIMIT)
    if not content or len(content) >= IMAGE_LIMIT:
        raise ValueError("image must be non-empty and smaller than 5 MiB")
    return source, content


def save_learning_artifact(
    conn, subject_id, artifact_type, filename, content_text=None, source_path=None, title="", lecture_id=None,
    *, overwrite: bool = False,
) -> dict:
    require_writable(conn)
    subjects = _subjects(conn, subject_id)
    if lecture_id is not None:
        _id(lecture_id)
    if not filename or filename != filename.strip(" .") or any(char in filename for char in "/\\:\x00"):
        raise ValueError("filename must be a non-empty, safe filename component")

    if artifact_type == "demo_html":
        if not content_text or not content_text.strip():
            raise ValueError("demo_html requires non-empty HTML")
        content = content_text.encode("utf-8")
        if len(content) >= DEMO_LIMIT:
            raise ValueError("demo_html must be smaller than 2 MiB")
        group, suffix = "demos", ".html"
        base_stem = _safe_filename(Path(filename).stem)
        name = base_stem + suffix
    elif artifact_type == "image_copy":
        source, content = _read_image_source(source_path)
        suffix = Path(filename).suffix.lower() or source.suffix.lower()
        if suffix != source.suffix.lower() and {suffix, source.suffix.lower()} != {".jpeg", ".jpg"}:
            raise ValueError("image destination extension must match the source")
        group = "images"
        base_stem = _safe_filename(Path(filename).stem, 80 - len(suffix))
        name = base_stem + suffix
    else:
        raise ValueError(f"Unknown artifact_type {artifact_type!r}")

    root, tracked = _vault_root(), _tracked_paths(conn)
    maps = _project_maps(subjects, tracked)
    project = maps[subject_id].parent
    subject_rows = [subject for subject in subjects if subject["subject_id"] == subject_id]
    lecture = _find_lecture(root, subject_rows, maps, lecture_id) if lecture_id is not None else None
    if lecture_id is not None and lecture is None:
        raise ValueError(f"Unknown lecture_id {lecture_id!r} for subject {subject_id!r}")

    relative, path = _attachment_path(root, project, group, (project / ATTACHMENT_DIR / group / name).as_posix())
    try:
        original = path.read_bytes()
    except FileNotFoundError:
        original = None
    warnings = []
    if original is not None and original != content and not overwrite:
        for index in range(2, 10000):
            tail = f"-{index}"
            candidate_stem = _safe_filename(base_stem, 80 - len(suffix) - len(tail))
            candidate_name = f"{candidate_stem}{tail}{suffix}"
            candidate_rel, candidate_path = _attachment_path(
                root, project, group, (project / ATTACHMENT_DIR / group / candidate_name).as_posix(),
            )
            try:
                existing_bytes = candidate_path.read_bytes()
            except FileNotFoundError:
                existing_bytes = None
            if existing_bytes is None or existing_bytes == content:
                warnings.append({
                    "path": candidate_rel.as_posix(),
                    "message": f"Artifact filename collided with {relative.as_posix()}; saved as {candidate_name}.",
                })
                relative, path, name, original = candidate_rel, candidate_path, candidate_name, existing_bytes
                break
        else:
            raise ValueError(f"Could not allocate a unique artifact filename for {name!r}")
    overwritten = original is not None and original != content
    if original != content:
        _atomic_write(path, content, original)
        if overwritten:
            warnings.append({"path": relative.as_posix(), "message": "Overwrote existing artifact with updated content."})
    now = utc_now()
    _reserve_project(conn, subject_id, maps[subject_id], now)

    vault_path = relative.as_posix()
    display_title = _line(title) or Path(name).stem
    if lecture:
        concepts = {row["concept_id"]: row for row in conn.execute("SELECT * FROM concepts ORDER BY concept_id")}
        paths = _concept_paths(concepts, maps, tracked)
        previous = lecture.demos if group == "demos" else lecture.images
        entries = _merge_attachments(root, project, group, previous, [])
        entry = next((item.copy() for item in entries if item["path"] == vault_path), {"path": vault_path})
        field = "title" if group == "demos" else "caption"
        if title.strip() or not entry.get(field):
            entry[field] = display_title
        if group == "demos":
            entry.setdefault("note", "")
        entries = _merge_entries(entries, [entry], lambda item: item["path"])
        lecture_rel = PurePosixPath(lecture.summary["vault_relative_path"])
        related = _related_lectures(lecture_id, lecture.declared_related_ids, _subject_peers(root, subject_rows, maps))
        lecture_warning = _store_lecture(
            root, lecture_rel, lecture.original,
            {**lecture.summary, "related_lecture_ids": lecture.declared_related_ids}, lecture.sections, lecture.qa_entries,
            entries if group == "demos" else lecture.demos,
            entries if group == "images" else lecture.images, concepts, paths, now, related,
        )
        if lecture_warning:
            warnings.append({"path": lecture_rel.as_posix(), "message": lecture_warning})

    embed = f"![[{vault_path}]]" if group == "images" else f"[[{vault_path}|{_wiki_alias(display_title)}]]"
    return {
        "subject_id": subject_id, "artifact_type": artifact_type, "vault_relative_path": vault_path,
        "absolute_path": str(path), "embed_markdown": embed, "size_bytes": len(content),
        "lecture_updated": lecture is not None, "overwritten": overwritten, "warnings": warnings,
    }


def list_lectures(conn, subject_id=None) -> list[dict]:
    subjects = _subjects(conn, subject_id)
    maps = _project_maps(subjects, _tracked_paths(conn))
    return [note.summary for note in _scan_lectures(
        _vault_root(), (row for row in subjects if subject_id is None or row["subject_id"] == subject_id), maps,
    )]


def _attachment_detail(root, project, group, item, inline_budget=None):
    detail = {**item, "vault_relative_path": item["path"]}
    try:
        relative, path = _attachment_path(root, project, group, item["path"])
        detail["vault_relative_path"] = relative.as_posix()
        if not path.is_file():
            raise FileNotFoundError(path)
        if group == "demos":
            return {**detail, "exists": True}
        with path.open("rb") as file:
            payload = file.read(INLINE_LIMIT + 1)
        if len(payload) > INLINE_LIMIT:
            return {**detail, "too_large": True}
        if inline_budget is not None:
            if inline_budget[0] < len(payload):
                return {**detail, "too_large": True}
            inline_budget[0] -= len(payload)
        return {**detail, "data_url": f"data:image/{IMAGE_TYPES[path.suffix.lower()]};base64,{base64.b64encode(payload).decode('ascii')}"}
    except (OSError, ValueError):
        return {**detail, **({"exists": False} if group == "demos" else {"missing": True})}


def _related_detail(root, subject_rows, maps, lecture):
    related = _related_lectures(lecture.summary["lecture_id"], lecture.declared_related_ids,
                                _subject_peers(root, subject_rows, maps))
    return {
        "related_lectures": [{key: note[key] for key in ("lecture_id", "subject_id", "title")} for note in related],
        "related_lecture_ids": [note["lecture_id"] for note in related],
        "declared_related_lecture_ids": list(lecture.declared_related_ids),
    }


def read_lecture_detail(conn, subject_id, lecture_id) -> dict:
    _id(lecture_id)
    subjects = _subjects(conn, subject_id)
    maps = _project_maps(subjects, _tracked_paths(conn))
    root = _vault_root()
    subject_rows = [row for row in subjects if row["subject_id"] == subject_id]
    lecture = _find_lecture(root, subject_rows, maps, lecture_id)
    if lecture is None:
        raise ValueError(f"Unknown lecture_id {lecture_id!r} for subject {subject_id!r}")
    summary = lecture.summary
    project = maps[subject_id].parent
    concepts = {row["concept_id"]: dict(row) for row in conn.execute(
        "SELECT concept_id, subject_id, title, mastery_state FROM concepts"
    )}
    inline_budget = [TOTAL_INLINE_LIMIT]
    return {
        **summary, **_related_detail(root, subject_rows, maps, lecture), "concepts": [concepts[key] for key in summary["concept_ids"] if key in concepts],
        "sections": lecture.sections, "qa_entries": lecture.qa_entries,
        "demos": [_attachment_detail(root, project, "demos", item) for item in lecture.demos],
        "images": [_attachment_detail(root, project, "images", item, inline_budget) for item in lecture.images],
        "user_notes_present": lecture.user_notes_present,
        "file_uri": _vault_target(root, summary["vault_relative_path"]).as_uri(),
    }


def get_lecture_note(conn, subject_id, lecture_id=None) -> dict:
    """Return a compact text-only lecture directory or full lecture body (no base64 images) for model consolidation."""
    subjects = _subjects(conn, subject_id)
    if lecture_id is None:
        return {"subject_id": subject_id, "lectures": list_lectures(conn, subject_id)}
    _id(lecture_id)
    maps = _project_maps(subjects, _tracked_paths(conn))
    root = _vault_root()
    subject_rows = [row for row in subjects if row["subject_id"] == subject_id]
    lecture = _find_lecture(root, subject_rows, maps, lecture_id)
    if lecture is None:
        raise ValueError(f"Unknown lecture_id {lecture_id!r} for subject {subject_id!r}")
    summary = lecture.summary
    concepts = {row["concept_id"]: dict(row) for row in conn.execute(
        "SELECT concept_id, subject_id, title, mastery_state FROM concepts"
    )}
    return {
        **summary,
        **_related_detail(root, subject_rows, maps, lecture),
        "concepts": [concepts[key] for key in summary["concept_ids"] if key in concepts],
        "sections": lecture.sections,
        "qa_entries": lecture.qa_entries,
        "demos": lecture.demos,
        "images": lecture.images,
        "user_notes_present": lecture.user_notes_present,
        "user_notes": lecture.user_notes,
        "confusion_markers": lecture.confusion_markers,
    }
