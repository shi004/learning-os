"""Render the vault while preserving handwritten notes and Canvas layouts."""

import hashlib
import json
import os
import re
import unicodedata
from collections import defaultdict
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile

import yaml
from yaml.events import (
    DocumentEndEvent, MappingEndEvent, MappingStartEvent, ScalarEvent,
    SequenceEndEvent, SequenceStartEvent,
)

from .config import vault_path
from .dag import prerequisite_edges, subject_relations
from .db import require_writable, utc_now
from .graph_layout import order_layers_barycenter, topological_layers, transitive_reduction
from .scheduler import get_interleaved_queue, get_mastery_report

START = "<!-- learning-core:auto:start -->"
END = "<!-- learning-core:auto:end -->"
MARKERS = re.compile(r"^(" + re.escape(START) + "|" + re.escape(END) + r")[ \t]*(?=\r?$)", re.MULTILINE)
FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})([^\r\n]*)")
FRONTMATTER = re.compile(r"\A(---[ \t]*\r?\n)(.*?)(^---[ \t]*(?:\r?\n|\Z))", re.MULTILINE | re.DOTALL)
SYSTEM_KEYS = {
    "managed_by", "concept_id", "subject", "mastery_state", "exam_weight", "fsrs_stability",
    "fsrs_difficulty", "fsrs_due", "jol_bias", "source_ref", "prerequisites",
    "type", "lecture_id", "subject_id", "title", "concept_ids", "related_lecture_ids", "demos", "images", "updated_at",
}
RESOURCE_DIR = "01_资料索引"
LECTURE_DIR = "02_课程讲义"
CONCEPT_DIR = "03_概念卡"
MISTAKE_DIR = "04_错题本"
TRAINING_DIR = "05_训练日志"
ATTACHMENT_DIR = "06_附件"
LEGACY_DIRS = {
    "10_资料索引": RESOURCE_DIR, "20_概念卡": CONCEPT_DIR,
    "30_错题本": MISTAKE_DIR, "40_训练日志": TRAINING_DIR,
}
INVALID_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f\[\]#^]')
DEVICE_NAME = re.compile(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³]", re.IGNORECASE)

READER_SNIPPET_NAME = "learning-os-reader"
READER_SNIPPET_CSS = """\
body, .markdown-preview-view, .markdown-source-view.mod-cm6 {
  --file-line-width: 920px;
}
.markdown-preview-view, .markdown-source-view.mod-cm6 {
  line-height: 1.78;
}
.markdown-preview-view li {
  margin-block: 0.22em;
}
.markdown-preview-view h2 {
  border-inline-start: 3px solid var(--background-modifier-border);
  padding-inline-start: 0.55em;
}
.markdown-preview-view :not(pre) > code {
  background: var(--code-background);
  border-radius: 4px;
  padding: 0.12em 0.32em;
}
.markdown-preview-view th, .markdown-source-view.mod-cm6 th {
  white-space: nowrap;
}
.markdown-preview-view td, .markdown-source-view.mod-cm6 td {
  min-width: 6em;
}
.markdown-preview-view td:first-child, .markdown-source-view.mod-cm6 td:first-child {
  min-width: 9.5em;
  word-break: keep-all;
  white-space: normal;
}
.markdown-preview-view .mermaid svg {
  max-width: 100%;
  height: auto;
}
.callout[data-callout="question"] {
  --callout-color: 59, 130, 246;
}
.metadata-container {
  background: var(--background-secondary);
  border-radius: 6px;
  font-size: var(--font-smallest);
  padding: 0.45em 0.75em;
}
"""


def safe_filename(title, limit=80, *, fallback="untitled"):
    title = INVALID_NAME.sub("", unicodedata.normalize("NFC", title)).strip(" .")
    if DEVICE_NAME.fullmatch(title.split(".", 1)[0].rstrip()):
        title = "_" + title
    # Windows measures component length in UTF-16 code units.
    title = title.encode("utf-16-le")[:2 * limit].decode("utf-16-le", errors="ignore").rstrip(" .")
    return title or fallback


_safe_filename = safe_filename


def _is_link(path):
    return path.is_symlink() or path.is_junction()


def _vault_root():
    root = vault_path().absolute()
    if ".." in root.parts:
        raise ValueError("vault root must not traverse parent directories")
    if _is_link(root) or any(_is_link(path) for path in root.parents):
        raise ValueError("vault root and its ancestors must not be symlinks or junctions")
    return root.resolve()


def _vault_target(root, relative):
    relative = PurePosixPath(relative)
    if relative.is_absolute() or not relative.parts or any(
        part == ".." or "\\" in part or ":" in part for part in relative.parts
    ):
        raise ValueError("path must be relative to the vault")
    path = root
    for part in relative.parts:
        path /= part
        if _is_link(path):
            raise ValueError("vault path must not contain symlinks or junctions")
    if not path.resolve().is_relative_to(root):
        raise ValueError("path must resolve inside the vault")
    return path


def _yaml_value(value):
    rendered = json.dumps(value, ensure_ascii=False, allow_nan=False)
    return re.sub(r"[\x7f-\x9f\u2028\u2029]", lambda match: f"\\u{ord(match[0]):04x}", rendered)


def _end_of_node(first, events):
    if isinstance(first, (MappingStartEvent, SequenceStartEvent)):
        depth = 1
        for event in events:
            if isinstance(event, (MappingStartEvent, SequenceStartEvent)):
                depth += 1
            elif isinstance(event, (MappingEndEvent, SequenceEndEvent)):
                depth -= 1
                if depth == 0:
                    return event.end_mark.index
    return first.end_mark.index


def _merge_yaml(source, managed, eol):
    existing = yaml.safe_load(source)
    if existing is not None and not isinstance(existing, dict):
        raise ValueError("frontmatter must be a YAML mapping")
    existing = existing or {}
    events = iter(yaml.parse(source))
    root = next(
        (event for event in events if isinstance(event, (MappingStartEvent, ScalarEvent, DocumentEndEvent))), None
    )
    edits = []
    if isinstance(root, MappingStartEvent):
        for key in events:
            if isinstance(key, MappingEndEvent):
                break
            _end_of_node(key, events)
            value = next(events)
            start = value.start_mark.index
            end = _end_of_node(value, events)
            if not isinstance(key, ScalarEvent) or key.value not in managed or existing.get(key.value) == managed[key.value]:
                continue
            # Block values may end at the next key. Keep following blank lines and comments.
            segment = source[start:end]
            if isinstance(value, (SequenceStartEvent, MappingStartEvent)) and not value.flow_style:
                segment = re.sub(r"(?:\r?\n[ \t]*(?:#[^\r\n]*)?)+[ \t]*\Z", "", segment)
            end = start + len(segment.rstrip())
            gap = source[key.end_mark.index:start]
            if "\n" in gap or "\r" in gap:
                colon = source.find(":", key.end_mark.index, start)
                if colon != -1:
                    start = colon + 1
            separator = " " if start and source[start - 1] == ":" else ""
            edits.append((start, end, separator + _yaml_value(managed[key.value])))

    missing = {key: value for key, value in managed.items() if key not in existing}
    if missing:
        if isinstance(root, MappingStartEvent) and root.flow_style:
            position = root.end_mark.index
            entries = ", ".join(f"{key}: {_yaml_value(value)}" for key, value in missing.items())
            edits.append((position, position, entries + (", " if existing else "")))
        else:
            position = root.start_mark.index if isinstance(root, MappingStartEvent) else len(source)
            indent = " " * root.start_mark.column if isinstance(root, MappingStartEvent) else ""
            prefix = eol if position == len(source) and source and not source.endswith(("\n", "\r")) else ""
            entries = (eol + indent).join(f"{key}: {_yaml_value(value)}" for key, value in missing.items())
            edits.append((position, position, prefix + entries + eol + indent))

    merged = source
    for start, end, value in sorted(edits, reverse=True):
        merged = merged[:start] + value + merged[end:]
    loaded = yaml.safe_load(merged) or {}
    expected = {**existing, **managed}
    if not isinstance(loaded, dict) or loaded != expected:
        raise ValueError("frontmatter cannot be updated without changing user values")
    return merged


def _body_markers(body, pattern=MARKERS):
    fence = None
    offset = 0
    for line in body.splitlines(keepends=True):
        candidate = FENCE.match(line)
        if fence is not None:
            if candidate and candidate[1].startswith(fence) and not candidate[2].strip():
                fence = None
        elif candidate and (candidate[1][0] == "~" or "\x60" not in candidate[2]):
            fence = candidate[1]
        elif marker := pattern.match(body, offset):
            yield marker
        offset += len(line)


def _close_unclosed_fence(text):
    fence = None
    for line in text.splitlines(keepends=True):
        candidate = FENCE.match(line)
        if fence is not None:
            if candidate and candidate[1].startswith(fence) and not candidate[2].strip():
                fence = None
        elif candidate and (candidate[1][0] == "~" or "\x60" not in candidate[2]):
            fence = candidate[1]
    if fence is None:
        return text, False
    prefix = "" if not text or text.endswith("\n") else "\n"
    return f"{text}{prefix}{fence}", True


def _merge_note(original, frontmatter, generated):
    if not frontmatter.keys() <= SYSTEM_KEYS:
        raise ValueError("Unexpected managed frontmatter key")
    raw = original.decode("utf-8") if original is not None else ""
    bom = "\ufeff" if raw.startswith("\ufeff") else ""
    raw = raw.removeprefix(bom) if bom else raw
    match = FRONTMATTER.match(raw)
    body = raw[match.end():] if match else raw
    first_newline = re.search(r"\r\n|\n", body)
    header_newline = re.search(r"\r\n|\n", match[0]) if match else None
    eol = (first_newline or header_newline)[0] if first_newline or header_newline else "\n"
    if match:
        opening, yaml_source, closing = match.groups()
        header = opening + _merge_yaml(yaml_source, frontmatter, header_newline[0]) + closing
        if not header.endswith("\n"):
            header += eol
    else:
        entries = "".join(f"{key}: {_yaml_value(value)}{eol}" for key, value in frontmatter.items())
        header, body = f"---{eol}{entries}---{eol}", raw

    generated = generated.replace(START, "&lt;!-- learning-core:auto:start -->")
    generated = generated.replace(END, "&lt;!-- learning-core:auto:end -->")
    generated, fence_closed = _close_unclosed_fence(generated)
    content = eol + generated.rstrip().replace("\n", eol) + eol
    paired = []
    opening_marker = None
    for marker in _body_markers(body):
        if marker[1] == START:
            opening_marker = marker
        elif opening_marker is not None:
            paired.append((opening_marker.end(), marker.start()))
            opening_marker = None
    if len(paired) > 1:
        raise ValueError("multiple managed marker pairs")
    warnings = []
    if paired:
        start, end = paired[0]
        body = body[:start] + content + body[end:]
    else:
        body = START + content + END + eol + eol + body
        if original is not None:
            warnings.append("Existing note had no paired markers. Inserted a managed block before the original body.")
    if fence_closed:
        warnings.append("Auto-closed unclosed Markdown code fence in managed block.")
    verified_pairs = []
    opening_marker = None
    for marker in _body_markers(body):
        if marker[1] == START:
            opening_marker = marker
        elif opening_marker is not None:
            verified_pairs.append((opening_marker.end(), marker.start()))
            opening_marker = None
    if len(verified_pairs) != 1:
        raise ValueError("Managed block markers could not be verified cleanly")
    warning = " ".join(warnings) if warnings else None
    return (bom + header + body).encode("utf-8"), warning


def _atomic_write(path, content, original, *, create_only=False, durable=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=".learning-core-", suffix=".tmp", delete=False) as file:
        temporary = Path(file.name)
    try:
        with temporary.open("wb") as handle:
            handle.write(content)
            if durable:
                handle.flush()
                os.fsync(handle.fileno())
        if create_only:
            if durable and os.name == "nt":
                temporary.rename(path)
                return
            try:
                os.link(temporary, path)
            except FileExistsError:
                raise
            except OSError:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666)
                try:
                    with os.fdopen(fd, "wb") as handle:
                        handle.write(content)
                        if durable:
                            handle.flush()
                            os.fsync(handle.fileno())
                except BaseException:
                    path.unlink()
                    raise
            return
        try:
            current = path.read_bytes()
        except FileNotFoundError:
            current = None
        if current != original:
            raise ValueError("note changed while syncing")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _update_reader_settings(path, update):
    try:
        original = path.read_bytes()
    except FileNotFoundError:
        original, settings = None, {}
    else:
        try:
            settings = json.loads(original)
        except (ValueError, RecursionError):
            return
        if not isinstance(settings, dict):
            return

    if update(settings):
        try:
            content = (json.dumps(settings, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")
        except ValueError:
            return
        _atomic_write(path, content, original)


def _ensure_vault_reader_snippet(root):
    def enable_snippet(settings):
        enabled = settings.get("enabledCssSnippets", [])
        if isinstance(enabled, list) and READER_SNIPPET_NAME not in enabled:
            settings["enabledCssSnippets"] = [*enabled, READER_SNIPPET_NAME]
            return True
        return False

    def set_inline_title_default(settings):
        if "showInlineTitle" in settings:
            return False
        settings["showInlineTitle"] = False
        return True

    snippet = _vault_target(root, f".obsidian/snippets/{READER_SNIPPET_NAME}.css")
    created = False
    if not snippet.exists():
        try:
            _atomic_write(snippet, READER_SNIPPET_CSS.encode("utf-8"), None, create_only=True)
            created = True
        except FileExistsError:
            pass

    if created:
        _update_reader_settings(_vault_target(root, ".obsidian/appearance.json"), enable_snippet)
    _update_reader_settings(_vault_target(root, ".obsidian/app.json"), set_inline_title_default)


def _allocate_path(key, directory, title, suffix, tracked, reserved):
    previous = tracked.get(key)
    if previous is not None:
        return previous
    stem = safe_filename(title)
    candidate = directory / (stem + suffix)
    fingerprint = hashlib.sha256(key.encode()).hexdigest()[:8]
    index = 0
    while candidate.as_posix().casefold() in reserved:
        tail = f"-{fingerprint}" if index == 0 else f"-{fingerprint}-{index}"
        candidate = directory / (safe_filename(stem, limit=80 - len(tail)) + tail + suffix)
        index += 1
    reserved.add(candidate.as_posix().casefold())
    return candidate


def _tracked_paths(conn):
    return {key: PurePosixPath(path) for key, path in conn.execute("SELECT entity_key, file_path FROM sync_state")}


LEGACY_MAP_NAME = "00_知识地图.md"


def _map_filename(title, subject_id=""):
    label = _safe_filename(title, 60, fallback="") or _safe_filename(subject_id, 32)
    return f"00_知识地图 - {label}.md"


def _project_maps(subjects, tracked):
    reserved = {path.parent.as_posix().casefold() for key, path in tracked.items() if key.startswith("project:")}
    maps = {}
    for subject in subjects:
        owner = subject["subject_id"]
        key = f"project:{owner}"
        if key in tracked:
            parent = tracked[key].parent
            maps[owner] = (
                parent / _map_filename(subject["title"], owner)
                if tracked[key].name == LEGACY_MAP_NAME
                else tracked[key]
            )
        else:
            maps[owner] = (
                _allocate_path(key, PurePosixPath("Projects"), subject["folder_name"], "", {}, reserved)
                / _map_filename(subject["title"], owner)
            )
    return maps


def _migrate_legacy_map_file(conn, root, owner, map_path, now):
    legacy_rel = map_path.parent / LEGACY_MAP_NAME
    if legacy_rel == map_path:
        return None
    legacy = _vault_target(root, legacy_rel)
    target = _vault_target(root, map_path)
    if not legacy.is_file() or _is_link(legacy):
        return None
    if target.exists() or _is_link(target):
        return f"Skipped migrating {legacy_rel.as_posix()} because {map_path.as_posix()} already exists"
    target.parent.mkdir(parents=True, exist_ok=True)
    legacy.rename(target)
    conn.execute(
        "UPDATE sync_state SET file_path = ?, last_synced_at = ? WHERE entity_key = ?",
        (map_path.as_posix(), now.isoformat(), f"project:{owner}"),
    )
    return None


def _concept_paths(concepts, maps, tracked):
    reserved = {path.as_posix().casefold() for path in tracked.values()}
    return {
        key: _allocate_path(f"concept:{key}", maps[row["subject_id"]].parent / CONCEPT_DIR,
                            row["title"], ".md", tracked, reserved)
        for key, row in concepts.items()
    }


def _track_file(conn, key, relative, content, now):
    conn.execute(
        """INSERT INTO sync_state (entity_key, file_path, last_synced_hash, last_synced_at)
           VALUES (?, ?, ?, ?) ON CONFLICT(entity_key) DO UPDATE SET file_path = excluded.file_path,
               last_synced_hash = excluded.last_synced_hash, last_synced_at = excluded.last_synced_at
           WHERE (sync_state.file_path, sync_state.last_synced_hash)
              IS NOT (excluded.file_path, excluded.last_synced_hash)""",
        (key, relative.as_posix(), hashlib.sha256(content).hexdigest(), now.isoformat()),
    )


def _migration_destination(project, relative):
    if relative.is_relative_to(project):
        parts = relative.relative_to(project).parts
        if parts and parts[0] in LEGACY_DIRS:
            return project.joinpath(LEGACY_DIRS[parts[0]], *parts[1:])
    return None


def _migrate_legacy_project_dirs(conn, root, project_dir, *, remap_canvas=True, move=None, remove_empty=None) -> list[str]:
    """Move individual files without replacing an existing destination."""
    project_dir = Path(project_dir)
    project = PurePosixPath(project_dir.relative_to(root).as_posix() if project_dir.is_absolute() else project_dir.as_posix())
    _vault_target(root, project)
    warnings = []

    moved_any = False

    def move_files(source):
        nonlocal moved_any
        for path in sorted(source.iterdir()):
            relative = PurePosixPath(path.relative_to(root).as_posix())
            try:
                _vault_target(root, relative)
                if path.is_dir():
                    move_files(path)
                elif path.is_file():
                    destination = _migration_destination(project, relative)
                    target = _vault_target(root, destination)
                    if move is not None:
                        move(path, target)
                    elif os.name == "nt":
                        target.parent.mkdir(parents=True, exist_ok=True)
                        path.rename(target)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        os.link(path, target, follow_symlinks=False)
                        try:
                            path.unlink()
                        except OSError:
                            target.unlink()
                            raise
                    moved_any = True
                    conn.execute("UPDATE sync_state SET file_path = ? WHERE file_path = ?",
                                 (destination.as_posix(), relative.as_posix()))
            except (OSError, ValueError) as exc:
                warnings.append(f"{relative}: migration skipped ({exc})")
        if not any(source.iterdir()):
            (remove_empty or Path.rmdir)(source)

    for old in LEGACY_DIRS:
        try:
            source = _vault_target(root, project / old)
            if source.is_dir():
                move_files(source)
            elif source.exists():
                warnings.append(f"{project / old}: migration skipped (expected a directory)")
        except (OSError, ValueError) as exc:
            warnings.append(f"{project / old}: migration skipped ({exc})")

    # A retry can find completed filesystem moves after a rolled-back transaction.
    for (file_path,) in conn.execute("SELECT DISTINCT file_path FROM sync_state").fetchall():
        relative = PurePosixPath(file_path)
        destination = _migration_destination(project, relative)
        if destination is None:
            continue
        try:
            if not _vault_target(root, relative).exists() and _vault_target(root, destination).is_file():
                conn.execute("UPDATE sync_state SET file_path = ? WHERE file_path = ?",
                             (destination.as_posix(), file_path))
        except (OSError, ValueError):
            continue
    if moved_any:
        legacy_pattern = re.compile("|".join(re.escape(old) + r"/" for old in LEGACY_DIRS))
        for user_folder in (RESOURCE_DIR, TRAINING_DIR):
            try:
                folder_path = _vault_target(root, project / user_folder)
                if not folder_path.is_dir():
                    continue
                for md in sorted(folder_path.rglob("*.md")):
                    if _is_link(md):
                        continue
                    rel_md = PurePosixPath(md.relative_to(root).as_posix())
                    text = md.read_text(encoding="utf-8", errors="ignore")
                    if legacy_pattern.search(text):
                        warnings.append(
                            f"{rel_md}: contains legacy folder links ({', '.join(LEGACY_DIRS)}); update manually if needed."
                        )
            except (OSError, ValueError):
                continue
    if remap_canvas:
        warnings.extend(_remap_legacy_canvas_paths(root, project))
    return warnings


def _remap_legacy_canvas_paths(root, project):
    directory = _vault_target(root, project)
    warnings = []
    for folder, directories, files in os.walk(directory):
        directories[:] = sorted(name for name in directories if not _is_link(Path(folder) / name))
        for name in sorted(files):
            if not name.lower().endswith(".canvas"):
                continue
            relative = PurePosixPath((Path(folder) / name).relative_to(root).as_posix())
            try:
                path = _vault_target(root, relative)
                original = path.read_bytes()
                board = _load_canvas(original)
                changed = False
                nodes = board.get("nodes", [])
                if not isinstance(nodes, list):
                    raise ValueError("Canvas nodes must be a list")
                for node in nodes:
                    if not isinstance(node, dict) or node.get("type") != "file" or not isinstance(node.get("file"), str):
                        continue
                    old = PurePosixPath(node["file"])
                    if len(old.parts) < 4 or old.parts[0] != "Projects":
                        continue
                    new = _migration_destination(PurePosixPath(*old.parts[:2]), old)
                    if new and not _vault_target(root, old).exists() and _vault_target(root, new).is_file():
                        node["file"] = new.as_posix()
                        changed = True
                if changed:
                    _atomic_write(path, _canvas_bytes(board), original)
            except (OSError, ValueError, RecursionError) as exc:
                # Managed canvases have their own validation and warning during sync.
                if name != "00_知识地图.canvas":
                    warnings.append(f"{relative}: canvas path migration skipped ({exc})")
    return warnings


def _has_migration_collision(root, project, relative):
    if not relative.is_relative_to(project):
        return False
    parts = relative.relative_to(project).parts
    if not parts:
        return False
    reverse = {new: old for old, new in LEGACY_DIRS.items()}
    counterpart = LEGACY_DIRS.get(parts[0]) or reverse.get(parts[0])
    if not counterpart:
        return False
    return (_vault_target(root, relative).exists()
            and _vault_target(root, project.joinpath(counterpart, *parts[1:])).exists())


def _markdown(value):
    return " ".join(str(value).splitlines()).replace("|", r"\|")


def _link(paths, key, title):
    return _wiki_link(paths[key], title)


def _wiki_link(path, title):
    return f"[[{path.with_suffix('').as_posix()}|{_markdown(title).replace(']', '&#93;')}]]"


def _table(headings, rows):
    return "\n".join([
        "| " + " | ".join(headings) + " |",
        "| " + " | ".join("---" for _ in headings) + " |",
        *("| " + " | ".join(_markdown(cell) for cell in row) + " |" for row in rows),
    ])


def _mermaid(rows, edges, *, key_field="concept_id", direction="TD", related_edges=()):
    ids = {}
    used = set()
    lines = ["```mermaid", f"flowchart {direction}"]
    for row in rows:
        key = row[key_field]
        node = key
        if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", key) or key.casefold() in {
            "end", "subgraph", "class", "style", "click", "direction", "graph", "flowchart",
            "classdef", "linkstyle", "interpolate", "href", "call",
        } or key in used:
            node = "n_" + hashlib.sha256(key.encode()).hexdigest()[:12]
        while node in used:
            node += "_"
        used.add(node)
        ids[key] = node
        label = " ".join(row["title"].splitlines()).replace("\\", "\\\\")
        for character, escape in (("#", "#35;"), ('"', "#quot;"), ("<", "#60;"), (">", "#62;")):
            label = label.replace(character, escape)
        lines.append(f'    {node}["{label}"]')
    for source, target in edges:
        if source in ids and target in ids:
            lines.append(f"    {ids[source]} --> {ids[target]}")
    for source, target in related_edges:
        if source in ids and target in ids:
            lines.append(f"    {ids[source]} --- {ids[target]}")
    return "\n".join([*lines, "```"])


def _managed_edge_id(source, target, relation_type):
    if ":" not in source and ":" not in target:
        return f"lc:edge:{source}:{target}:{relation_type}"
    digest = hashlib.sha256(json.dumps([source, target, relation_type], ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    return f"lc:edge:h:{digest}"


LECTURE_NUMBER = re.compile(
    r"^([0-9]+(?:-[0-9]+)?)(?![0-9]|-[0-9])([A-Z][A-Z0-9]*)?(?=$|[\s:.\-]|[^\x00-\x7f])",
    re.IGNORECASE | re.ASCII,
)
LECTURE_TOPIC = re.compile(r"^专题|\s专题(?=$|[\s：:、])")


def _lecture_parent_child(lecture, related, reciprocal):
    current, other = lecture["lecture_id"], related["lecture_id"]
    title, other_title = lecture["title"], related["title"]
    topic, other_topic = bool(LECTURE_TOPIC.search(title)), bool(LECTURE_TOPIC.search(other_title))
    if topic != other_topic:
        return (other, current) if topic else (current, other)
    number = LECTURE_NUMBER.match(title.removeprefix("专题").lstrip()) or LECTURE_NUMBER.match(current)
    other_number = LECTURE_NUMBER.match(other_title.removeprefix("专题").lstrip()) or LECTURE_NUMBER.match(other)
    if number and other_number:
        left, right = (number[2] or "").upper(), (other_number[2] or "").upper()
        if tuple(map(int, number[1].split("-"))) == tuple(map(int, other_number[1].split("-"))) and left != right:
            if right.startswith(left):
                return current, other
            if left.startswith(right):
                return other, current
        return None
    for left, right in ((current, other), (title, other_title)):
        if re.match(re.escape(left) + r"[\s._:：、．·—–-]", right, re.IGNORECASE):
            return current, other
        if re.match(re.escape(right) + r"[\s._:：、．·—–-]", left, re.IGNORECASE):
            return other, current
    # Historical unnumbered lectures declare their parent. Reciprocal links give no direction.
    return None if reciprocal else (other, current)


def _lecture_edge_sides(edge, nodes):
    try:
        forward = float(nodes[edge["fromNode"]]["x"]) <= float(nodes[edge["toNode"]]["x"])
    except (KeyError, TypeError, ValueError):
        return
    edge["fromSide"], edge["toSide"] = ("right", "left") if forward else ("left", "right")


def _canvas_layout(rows, paths, prerequisite_edges, lectures):
    concepts = {row["concept_id"]: row for row in rows}
    layers = topological_layers(concepts, prerequisite_edges)
    row_indices = order_layers_barycenter(concepts, layers, prerequisite_edges)
    colors = {"learning": "5", "mastered": "4", "fragile": "1"}
    nodes = {}
    if lectures:
        group = "lc:group:lectures"
        nodes[group] = {
            "id": group, "type": "group", "label": "课程讲义",
            "x": -24, "y": -260, "width": 24 + len(lectures) * 324, "height": 212,
        }
        for index, lecture in enumerate(lectures):
            node_id = f"lc:lecture:{lecture['lecture_id']}"
            nodes[node_id] = {
                "id": node_id, "type": "file", "file": lecture["vault_relative_path"],
                "x": index * 324, "y": -216, "width": 300, "height": 144,
            }
    for key in sorted(concepts, key=lambda key: (layers[key], row_indices[key])):
        layer = layers[key]
        node_id = f"lc:concept:{key}"
        node = {
            "id": node_id, "type": "file", "file": paths[key].as_posix(),
            "x": layer * 440, "y": row_indices[key] * 240, "width": 300, "height": 176,
        }
        if color := colors.get(concepts[key]["mastery_state"]):
            node["color"] = color
        nodes[node_id] = node

    edges = {}
    by_subject_id = {(lecture["subject_id"], lecture["lecture_id"]): lecture for lecture in lectures}
    seen_pairs = set()
    for lecture in lectures:
        owner, current = lecture["subject_id"], lecture["lecture_id"]
        for other in lecture.get("related_lecture_ids", ()):
            related = by_subject_id.get((owner, other))
            pair = owner, frozenset((current, other))
            if related is None or current == other or pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            hierarchy = _lecture_parent_child(lecture, related, current in related.get("related_lecture_ids", ()))
            if hierarchy is None:
                continue
            parent, child = hierarchy
            edge_id = f"lc:edge:lecture:{parent}->{child}"
            edges[edge_id] = {
                "id": edge_id, "fromNode": f"lc:lecture:{parent}", "toNode": f"lc:lecture:{child}",
                "toEnd": "arrow",
            }
            _lecture_edge_sides(edges[edge_id], nodes)
    for source, target in prerequisite_edges:
        edge_id = _managed_edge_id(source, target, "prerequisite")
        edges[edge_id] = {
            "id": edge_id, "fromNode": f"lc:concept:{source}", "toNode": f"lc:concept:{target}",
            "fromSide": "right", "toSide": "left", "toEnd": "arrow",
        }
    return nodes, edges


def _load_canvas(original):
    def reject_constant(value):
        raise ValueError(f"Canvas contains an invalid JSON number: {value}")

    canvas = json.loads(original.decode("utf-8-sig"), parse_constant=reject_constant) if original is not None else {}
    if not isinstance(canvas, dict):
        raise ValueError("Canvas must contain a JSON object")
    return canvas


def _canvas_bytes(canvas):
    return (json.dumps(canvas, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _nodes_overlap(a, b):
    try:
        ax, ay, aw, ah = float(a["x"]), float(a["y"]), float(a["width"]), float(a["height"])
        bx, by, bw, bh = float(b["x"]), float(b["y"]), float(b["width"]), float(b["height"])
    except (KeyError, TypeError, ValueError):
        return False
    return ax < bx + bw and ax + aw > bx and ay < by + bh and ay + ah > by


def _is_protected_lecture_file(file_path, protected):
    if not isinstance(file_path, str):
        return False
    if file_path in protected:
        return True
    return any(file_path.startswith(item.rstrip("/") + "/") for item in protected)


def _merge_canvas(
    original, managed_nodes, managed_edges, reset_layout=False, *, protected_files=None, preserve_all_lectures=False,
):
    canvas = _load_canvas(original)
    protected = set(protected_files or ())
    removed_managed_nodes = set()
    dangling_removed = 0
    for key, prefix, managed in (
        ("nodes", "lc:", managed_nodes.copy()), ("edges", "lc:edge:", managed_edges.copy()),
    ):
        entries = canvas.get(key, [])
        if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
            raise ValueError(f"Canvas {key} must be a list of objects")
        merged = []
        existing_lecture_nodes = []
        for entry in entries:
            entry_id = entry.get("id")
            if not isinstance(entry_id, str) or not entry_id.startswith(prefix):
                if key == "edges" and not reset_layout and any(
                    endpoint in removed_managed_nodes for field in ("fromNode", "toNode")
                    if isinstance(endpoint := entry.get(field), str)
                ):
                    dangling_removed += 1
                    continue
                merged.append(entry)
                continue
            replacement = managed.pop(entry_id, None)
            if replacement is None:
                if key == "nodes" and (
                    (entry_id.startswith("lc:lecture:") and (
                        preserve_all_lectures or _is_protected_lecture_file(entry.get("file"), protected)
                    ))
                    or (entry_id == "lc:group:lectures" and preserve_all_lectures)
                ):
                    merged.append(entry)
                    if entry_id.startswith("lc:lecture:"):
                        existing_lecture_nodes.append(entry)
                    continue
                if key == "edges" and preserve_all_lectures and entry_id.startswith("lc:edge:lecture:"):
                    merged.append(entry)
                    continue
                if key == "nodes":
                    removed_managed_nodes.add(entry_id)
                continue
            if key == "nodes":
                geometry = ("x", "y", "width", "height")
                previous = {name: value for name, value in entry.items()
                            if name not in ("type", "file", "label", "color")
                            and not (reset_layout and name in geometry)}
                replacement = {**replacement, **previous}
                if entry_id.startswith("lc:lecture:"):
                    existing_lecture_nodes.append(replacement)
            elif key == "edges":
                system_fields = ("id", "fromNode", "toNode", "fromSide", "toSide", "toEnd")
                previous = {name: value for name, value in entry.items() if name not in system_fields}
                replacement = {**replacement, **previous}
            merged.append(replacement)

        new_entries = list(managed.values())
        added_lecture_nodes = [n for n in new_entries if str(n.get("id", "")).startswith("lc:lecture:")]
        group_is_new = any(n.get("id") == "lc:group:lectures" for n in new_entries)
        if key == "nodes" and not reset_layout and existing_lecture_nodes and added_lecture_nodes:
            # Place newly added lecture cards after the rightmost existing card whenever a collision occurs.
            occupied = list(existing_lecture_nodes)
            for node in added_lecture_nodes:
                if any(_nodes_overlap(node, other) for other in occupied):
                    max_right = max(float(item.get("x", 0)) + float(item.get("width", 300)) for item in occupied)
                    base_y = min(float(item.get("y", -216)) for item in occupied)
                    node["x"] = int(round(max_right + 24))
                    node["y"] = int(round(base_y))
                occupied.append(node)

        all_entries = [*merged, *new_entries]
        if key == "nodes" and not reset_layout and (added_lecture_nodes or group_is_new):
            lecture_nodes = [n for n in all_entries if isinstance(n.get("id"), str) and n["id"].startswith("lc:lecture:")]
            group_node = next((n for n in all_entries if n.get("id") == "lc:group:lectures"), None)
            if group_node is not None and lecture_nodes:
                pad_x, pad_top, pad_bottom = 24, 44, 24
                min_x = min(float(n.get("x", 0)) for n in lecture_nodes) - pad_x
                min_y = min(float(n.get("y", -216)) for n in lecture_nodes) - pad_top
                max_x = max(float(n.get("x", 0)) + float(n.get("width", 300)) for n in lecture_nodes) + pad_x
                max_y = max(float(n.get("y", -216)) + float(n.get("height", 144)) for n in lecture_nodes) + pad_bottom
                gx = float(group_node.get("x", min_x))
                gy = float(group_node.get("y", min_y))
                gw = float(group_node.get("width", max_x - min_x))
                gh = float(group_node.get("height", max_y - min_y))
                new_left = min(gx, min_x)
                new_top = min(gy, min_y)
                new_right = max(gx + gw, max_x)
                new_bottom = max(gy + gh, max_y)
                group_node["x"] = int(round(new_left))
                group_node["y"] = int(round(new_top))
                group_node["width"] = int(round(new_right - new_left))
                group_node["height"] = int(round(new_bottom - new_top))
        canvas[key] = all_entries
    nodes = {node["id"]: node for node in canvas["nodes"] if isinstance(node.get("id"), str)}
    for edge in canvas["edges"]:
        if str(edge.get("id", "")).startswith("lc:edge:lecture:") and all(
            str(edge.get(endpoint, "")).startswith("lc:lecture:") for endpoint in ("fromNode", "toNode")
        ):
            _lecture_edge_sides(edge, nodes)
    warning = (
        f"Removed {dangling_removed} custom edge(s) referencing deleted managed node(s)."
        if dangling_removed else None
    )
    return _canvas_bytes(canvas), warning


def _write_note(root, relative, merge, *args, write=None, read=None):
    path = _vault_target(root, relative)
    try:
        original = (read or Path.read_bytes)(path)
    except FileNotFoundError:
        original = None
    content, warning = merge(original, *args)
    if content != original:
        (write or _atomic_write)(path, content, original)
    return content, warning, content != original


def _lecture_backlinks(lectures):
    links = defaultdict(list)
    for lecture in lectures:
        relative = PurePosixPath(lecture["vault_relative_path"])
        link = _wiki_link(relative, lecture["title"])
        for key in lecture["concept_ids"]:
            links[key].append(link)
    return links


def _prerequisite_parents(edges):
    parents = defaultdict(list)
    for source, target in edges:
        parents[target].append(source)
    return parents


def _concept_note(row, parents, link, lecture_links):
    key = row["concept_id"]
    prerequisites = [link(parent) for parent in parents[key]]
    metadata = {
        **{field: row[field] for field in (
            "concept_id", "mastery_state", "exam_weight", "fsrs_stability", "fsrs_difficulty",
            "fsrs_due", "source_ref",
        )},
        "subject": row["subject_id"], "jol_bias": row["jol_bias_ema"], "prerequisites": parents[key],
    }
    heading = f"# {row['title']}"
    parts = [heading, row["summary"]]
    for label, links in (("先修概念", prerequisites), ("关联讲义", lecture_links[key])):
        if links:
            parts.append(f"## {label}\n\n" + "\n".join(f"- {item}" for item in links))
    return metadata, "\n\n".join(filter(None, parts)), heading, prerequisites


def _refresh_concept_notes(
    conn, root, maps, concepts, paths, concept_ids, lectures, now, *, write=None, read=None,
    track=True, strict=False,
):
    parents = _prerequisite_parents(prerequisite_edges(conn))
    lecture_links = _lecture_backlinks(lectures)
    warnings = []
    for key in sorted(concepts.keys() & set(concept_ids)):
        row, relative = concepts[key], paths[key]
        try:
            if _has_migration_collision(root, maps[row["subject_id"]].parent, relative):
                raise ValueError("legacy directory migration collision")
            metadata, note, _, _ = _concept_note(
                row, parents, lambda parent: _link(paths, parent, concepts[parent]["title"]), lecture_links,
            )
            content, warning, _ = _write_note(
                root, relative, _merge_note, {"managed_by": "learning-core", **metadata}, note, write=write, read=read,
            )
            if warning:
                warnings.append({"path": relative.as_posix(), "message": warning})
            if track:
                _track_file(conn, f"concept:{key}", relative, content, now)
        except (OSError, ValueError, yaml.YAMLError, RecursionError) as exc:
            if strict:
                raise
            warnings.append({"path": relative.as_posix(), "message": f"Note skipped: {exc}"})
    return warnings


def _subject_relation_sections(relations, subject_link):
    sections = defaultdict(lambda: defaultdict(list))
    for edge in relations:
        source, target = edge["from_subject_id"], edge["to_subject_id"]
        details = []
        if edge["note"]:
            details.append(_markdown(edge["note"]))
        if edge["concept_link_count"]:
            details.append(f"{edge['concept_link_count']} 个跨科概念关联")
        suffix = " · " + " · ".join(details) if details else ""
        outgoing, incoming = ("后续延伸", "先修科目") if edge["relation_type"] == "prerequisite" else ("平行关联",) * 2
        sections[source][outgoing].append(f"- {subject_link(target)}{suffix}")
        sections[target][incoming].append(f"- {subject_link(source)}{suffix}")
    return {
        owner: "\n\n".join(f"### {label}\n\n" + "\n".join(groups[label])
                           for label in ("先修科目", "后续延伸", "平行关联") if groups[label])
        for owner, groups in sections.items()
    }


def _existing_lecture_links(path):
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return []
    match = FRONTMATTER.match(raw)
    body = raw[match.end():] if match else raw
    opening = None
    managed = None
    for marker in _body_markers(body):
        if marker[1] == START:
            opening = marker
        elif opening is not None:
            managed = body[opening.end():marker.start()]
            break
    if not managed:
        return []
    section = re.search(r"(?m)^## 关联讲义[ \t]*\r?\n(.*?)(?=^## |\Z)", managed, flags=re.DOTALL)
    if not section:
        return []
    return [line[2:].strip() for line in section[1].splitlines() if line.startswith("- [[") and line.strip().endswith("]]")]


def _wiki_link_target(link_text):
    match = re.match(r"^\[\[([^\]|#]+)", link_text.strip())
    if not match:
        return ""
    target = match[1].strip()
    return target if target.casefold().endswith(".md") else target + ".md"


def sync_obsidian_vault(conn, subject_id=None, reset_canvas_layout=False, *, now=None):
    from .lectures import _scan_lectures, refresh_related_lecture_links, sync_lecture_index

    require_writable(conn)
    now = utc_now(now)
    root = _vault_root()
    root.mkdir(parents=True, exist_ok=True)
    subjects = list(conn.execute("SELECT * FROM subjects ORDER BY subject_id"))
    if subject_id is not None and not any(row["subject_id"] == subject_id for row in subjects):
        raise ValueError(f"Unknown subject_id {subject_id!r}")
    concepts = {row["concept_id"]: row for row in conn.execute("SELECT * FROM concepts ORDER BY concept_id")}
    maps = _project_maps(subjects, _tracked_paths(conn))
    warnings = []
    try:
        _ensure_vault_reader_snippet(root)
    except (OSError, ValueError) as exc:
        warnings.append({"path": ".obsidian", "message": f"Reader snippet setup skipped: {exc}"})
    projects = [map_path.parent for owner, map_path in maps.items() if subject_id is None or owner == subject_id]
    for project in projects:
        try:
            for warning in _migrate_legacy_project_dirs(conn, root, project, remap_canvas=False):
                warnings.append({"path": project.as_posix(), "message": warning})
            for name in (RESOURCE_DIR, LECTURE_DIR, CONCEPT_DIR, MISTAKE_DIR, TRAINING_DIR, ATTACHMENT_DIR):
                try:
                    _vault_target(root, project / name).mkdir(parents=True, exist_ok=True)
                except (OSError, ValueError) as exc:
                    warnings.append({"path": (project / name).as_posix(), "message": str(exc)})
        except (OSError, ValueError) as exc:
            warnings.append({"path": project.as_posix(), "message": f"Project migration skipped: {exc}"})
    for project in projects:
        try:
            for warning in _remap_legacy_canvas_paths(root, project):
                warnings.append({"path": project.as_posix(), "message": warning})
        except (OSError, ValueError) as exc:
            warnings.append({"path": project.as_posix(), "message": f"Canvas path migration skipped: {exc}"})

    tracked = _tracked_paths(conn)
    paths = _concept_paths(concepts, maps, tracked)
    notes_by_subject, lectures_by_subject = defaultdict(list), defaultdict(list)
    for row in concepts.values():
        notes_by_subject[row["subject_id"]].append(row)
    failed_lecture_files: dict[str, set[str]] = {}
    failed_lecture_dirs: set[str] = set()
    lecture_notes = list(_scan_lectures(
        root, subjects, maps, warnings=warnings, failed_files=failed_lecture_files, failed_dirs=failed_lecture_dirs,
    ))
    written, link_warnings = refresh_related_lecture_links(root, lecture_notes, subject_id)
    warnings.extend(link_warnings)
    lectures = [
        {**lecture.summary, "related_lecture_ids": lecture.declared_related_ids}
        for lecture in lecture_notes
    ]
    for lecture in lectures:
        lectures_by_subject[lecture["subject_id"]].append(lecture)
    lecture_links = _lecture_backlinks(lectures)
    failed_prefixes = tuple(f"{maps[owner].parent.as_posix()}/{LECTURE_DIR}/".casefold() for owner in failed_lecture_dirs)
    failed_exact = {path.casefold() for entries in failed_lecture_files.values() for path in entries}
    unchanged = []

    def save_file(key, relative, label, merge, *args):
        try:
            if len(relative.parts) > 3 and _has_migration_collision(root, PurePosixPath(*relative.parts[:2]), relative):
                return
            content, warning, changed = _write_note(root, relative, merge, *args)
            (written if changed else unchanged).append(relative.as_posix())
            if warning:
                warnings.append({"path": relative.as_posix(), "message": warning})
        except (OSError, ValueError, yaml.YAMLError, RecursionError) as exc:
            warnings.append({"path": relative.as_posix(), "message": f"{label} skipped: {exc}"})
            return
        _track_file(conn, key, relative, content, now)

    def save(key, relative, managed, generated):
        save_file(key, relative, "Note", _merge_note, {"managed_by": "learning-core", **managed}, generated)

    edges = prerequisite_edges(conn)
    subject_rows_by_id = {subject["subject_id"]: subject for subject in subjects}
    relations = subject_relations(conn)

    def subject_link(owner):
        return _wiki_link(maps[owner], subject_rows_by_id[owner]["title"])

    relation_sections = _subject_relation_sections(relations, subject_link)
    map_owners = set(maps)
    if subject_id is not None:
        map_owners = {subject_id}
        peers = set()
        for edge in relations:
            pair = {edge["from_subject_id"], edge["to_subject_id"]}
            if subject_id in pair:
                peers.update(pair - {subject_id})
        targets = [re.escape(maps[subject_id].with_suffix("").as_posix())]
        legacy_target = (maps[subject_id].parent / PurePosixPath(LEGACY_MAP_NAME).stem).as_posix()
        if legacy_target != maps[subject_id].with_suffix("").as_posix():
            targets.append(re.escape(legacy_target))
        old_link = re.compile(r"\[\[(?:" + "|".join(targets) + r")(?:\.md)?(?=[#|\]])", re.IGNORECASE)
        for owner in maps.keys() - map_owners:
            try:
                peer = _vault_target(root, maps[owner])
                legacy_peer = _vault_target(root, maps[owner].parent / LEGACY_MAP_NAME)
                active_peer = peer if peer.is_file() else (legacy_peer if legacy_peer.is_file() else None)
                if active_peer is None:
                    continue
                if owner in peers or old_link.search(active_peer.read_text(encoding="utf-8-sig")):
                    map_owners.add(owner)
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as exc:
                warnings.append({"path": maps[owner].as_posix(), "message": f"Peer map scan skipped: {exc}"})
    for owner in sorted(map_owners):
        try:
            warning = _migrate_legacy_map_file(conn, root, owner, maps[owner], now)
            if warning:
                warnings.append({"path": maps[owner].as_posix(), "message": warning})
        except (OSError, ValueError) as exc:
            warnings.append({"path": maps[owner].as_posix(), "message": f"Legacy map migration skipped: {exc}"})
    parents = _prerequisite_parents(edges)
    report = get_mastery_report(conn, now=now)
    states = {row["concept_id"]: row for subject in report["subjects"] for row in subject["concepts"]}

    def link(key):
        return _link(paths, key, concepts[key]["title"])

    queue = get_interleaved_queue(conn, now=now)["items"]
    dashboard = ["# 学习看板", "## 今日穿插队列"]
    dashboard.extend(f"- {link(item['concept_id'])} · {item['category']}" for item in queue)
    dashboard.append("## 薄弱先修")
    dashboard.extend(
        f"- {link(source)} → {link(target)}" for source, target in edges
        if states[source]["mastery_state"] in ("new", "fragile") or states[source]["retrievability"] < 0.80
    )
    dashboard.append("## JOL 过度自信")
    dashboard.extend(f"- {link(row['concept_id'])} · {row['jol_bias_ema']:+.2f}"
                     for row in report["jol_overconfidence_alerts"])
    dashboard.append("## 学科全景")
    dashboard.extend(
        f"- {subject_link(owner)} · {len(rows)} 个概念 · 已掌握 {sum(row['mastery_state'] == 'mastered' for row in rows)}"
        for owner in maps for rows in [notes_by_subject[owner]]
    )
    if relations or len(subjects) >= 2:
        pairs = defaultdict(list)
        for edge in relations:
            pairs[edge["relation_type"]].append((edge["from_subject_id"], edge["to_subject_id"]))
        dashboard.append(_mermaid(subjects, pairs["prerequisite"], key_field="subject_id",
                                  direction="LR", related_edges=pairs["related"]))
        dashboard.append('在 Obsidian 原生关系图谱筛选框输入 file:"00_知识地图 -" 可查看纯净科目关系网')
    save("dashboard", PurePosixPath("00_Dashboard.md"), {}, "\n\n".join(dashboard))

    ledger = conn.execute(
        """SELECT * FROM misconceptions ORDER BY (status != 'active'), occurrence_count DESC, last_seen_at DESC, misconception_id"""
    )
    ledger_rows = [(row["title"], row["pattern"], row["correction"], row["scope"], row["occurrence_count"], row["status"])
                   for row in ledger]
    save("misconceptions", PurePosixPath("01_Misconceptions.md"), {},
         "# 误解账本\n\n" + _table(("误解", "错误模式", "纠正", "范围", "次数", "状态"), ledger_rows))

    def save_concept_note(row):
        key = row["concept_id"]
        links = lecture_links
        if failed_prefixes or failed_exact:
            try:
                existing_links = _existing_lecture_links(_vault_target(root, paths[key]))
            except ValueError:
                existing_links = []
            preserved = [
                item for item in existing_links
                if (target := _wiki_link_target(item).casefold())
                and (target in failed_exact or target.startswith(failed_prefixes))
            ]
            if preserved:
                links = {**lecture_links, key: list(dict.fromkeys([*lecture_links[key], *preserved]))}
        metadata, note, heading, prerequisites = _concept_note(row, parents, link, links)
        save(f"concept:{key}", paths[key], metadata, note)
        return heading, prerequisites

    for subject in subjects:
        owner = subject["subject_id"]
        if owner not in map_owners:
            continue
        subject_rows = notes_by_subject[owner]
        external_parents = sorted({parent for row in subject_rows for parent in parents[row["concept_id"]]
                                   if concepts[parent]["subject_id"] != owner})
        map_rows = [*subject_rows, *(concepts[parent] for parent in external_parents)]
        reduced_edges, _ = transitive_reduction((row["concept_id"] for row in map_rows), edges)
        topology = _mermaid(map_rows, reduced_edges)
        overview = _table(
            ("概念", "考试权重", "掌握状态"),
            [(link(row["concept_id"]), row["exam_weight"], row["mastery_state"]) for row in subject_rows],
        )
        relation_section = relation_sections.get(owner, "暂无关联科目。")
        save(f"project:{owner}", maps[owner], {"subject": owner},
             f"# {subject['title']}\n\n{overview}\n\n{topology}"
             f"\n\n## 关联科目\n\n{relation_section}")

        if subject_id is not None and owner != subject_id:
            continue

        for parent_id in external_parents:
            if not (root / paths[parent_id]).is_file():
                save_concept_note(concepts[parent_id])

        canvas_rel = maps[owner].parent / "00_知识地图.canvas"
        if owner in failed_lecture_dirs and (root / canvas_rel).is_file():
            warnings.append({
                "path": canvas_rel.as_posix(),
                "message": "Canvas skipped to preserve lecture nodes while lecture directory scan failed.",
            })
        else:
            def merge_subject_canvas(original, owner=owner, map_rows=map_rows):
                nodes, canvas_edges = _canvas_layout(map_rows, paths, reduced_edges, lectures_by_subject[owner])
                return _merge_canvas(
                    original, nodes, canvas_edges, reset_canvas_layout,
                    protected_files=failed_lecture_files.get(owner),
                    preserve_all_lectures=owner in failed_lecture_dirs,
                )
            save_file(f"canvas:{owner}", canvas_rel, "Canvas", merge_subject_canvas)

        for row in subject_rows:
            key = row["concept_id"]
            heading, prerequisites = save_concept_note(row)

            mistakes = conn.execute(
                """SELECT a.user_answer_excerpt, a.error_type, a.jol_confidence, a.hint_tier_used,
                          c.answer, m.correction
                   FROM attempts a LEFT JOIN cards c USING (card_id)
                   LEFT JOIN misconceptions m USING (misconception_id)
                   WHERE a.concept_id = ? AND a.is_simulated = 0 AND (a.score < 2 OR a.hint_tier_used >= 2)
                   ORDER BY a.attempt_id DESC""",
                (key,),
            )
            entries = []
            for attempt in mistakes:
                wrong = (f"{attempt['user_answer_excerpt'] or '（未记录）'} #error/{attempt['error_type']}"
                         f" · JOL {attempt['jol_confidence'] or '—'} · L{attempt['hint_tier_used']}")
                correction = attempt["correction"] or attempt["answer"] or row["summary"] or "（待补充）"
                correct = " <br> ".join([correction, *prerequisites])
                entries.append((wrong, correct))
            notebook_path = tracked.get(f"mistakes:{key}", maps[owner].parent / MISTAKE_DIR / (paths[key].stem + "_错题本.md"))
            if not entries and not (root / notebook_path).is_file():
                continue
            notebook = heading + " · 错题本\n\n" + _table(("错误作答", "正确解法"), entries)
            save(f"mistakes:{key}", notebook_path, {"concept_id": key, "subject": owner}, notebook)
    index = sync_lecture_index(conn, root, subjects, maps, now=now)
    warnings.extend(item for item in index["warnings"] if item not in warnings)
    return {"written": written, "unchanged": unchanged, "warnings": warnings}
