"""Archive local reference materials and search their page and section text."""

import hashlib
import html
import json
import math
import os
import re
import stat
from io import BytesIO
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from .config import vault_path
from .db import json_text, require_writable, utc_now
from .lectures import _reserve_project, _subjects
from .obsidian_sync import (
    FENCE, FRONTMATTER, RESOURCE_DIR, _atomic_write, _body_markers, _is_link,
    _project_maps, _tracked_paths, _vault_root, _vault_target, safe_filename,
)

MIB = 1024 * 1024
LIMITS = {"pdf": 30 * MIB, "md": 5 * MIB, "txt": 5 * MIB}
TRANSCRIPT_SUFFIXES = {".srt": "srt", ".vtt": "vtt", ".json": "bili_json"}
SUFFIXES = {".pdf": "pdf", ".md": "md", ".markdown": "md", ".txt": "txt", ".text": "txt",
            **dict.fromkeys(TRANSCRIPT_SUFFIXES, "txt")}
FORMAT_LABELS = {
    "srt": "SRT", "vtt": "VTT", "bili_json": "B站字幕", "feishu_txt": "飞书妙记",
    "tingwu_txt": "通义听悟", "bili_transcript": "B站逐字稿", "yt_transcript": "YouTube逐字稿",
}
CHUNK_SIZE = 1800
HEADING = re.compile(r"^ {0,3}#{1,3}[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
START = "<!-- LEARNING_CORE:START -->"
END = "<!-- LEARNING_CORE:END -->"
MARKERS = re.compile(r"^(" + re.escape(START) + "|" + re.escape(END) + r")[ \t]*(?=\r?$)", re.MULTILINE)
METADATA = "source_id, subject_id, title, source_type, source_url, chunk_count, page_count, vault_relative_path"
CLOCK = r"(?:\d+:)?\d{1,3}:[0-5]\d"
TRANSCRIPT_CLOCK = rf"{CLOCK}(?:[.,]\d{{1,3}})?"
SUB_CLOCK = r"\d+(?::\d{2})?:[0-5]\d[.,]\d{3}"
CUE_TIMING = re.compile(rf"^\s*({SUB_CLOCK})\s*-->\s*({SUB_CLOCK})(?:\s+.*)?$")
VTT_METADATA = re.compile(r"^(?:NOTE|STYLE|REGION)(?:[ \t]|$)")
TIME_LINE = re.compile(
    rf"^\s*(?:[-*+]\s+)?(?:(?P<speaker>(?:说话人|发言人|Speaker)\s*[\w\u4e00-\u9fff]*)[：:\s]+)?"
    rf"(?:\*\*)?(?:\[(?P<bracket>{TRANSCRIPT_CLOCK})(?:\s*(?:-->|[-–—])\s*(?P<end>{TRANSCRIPT_CLOCK}))?\]"
    rf"|(?P<bare>{TRANSCRIPT_CLOCK})(?=[：:\s]|$))(?:\*\*)?[：:\s]*(?P<text>.*)$",
    re.IGNORECASE,
)
COMMENT_TIME = re.compile(rf"\[(?P<start>{CLOCK})\]")
CHAPTER = re.compile(r"^\s*(?:#{1,6}\s+(?P<heading>.+?)\s*#*|"
                     r"(?P<chapter>第\s*[\d一二三四五六七八九十百]+\s*[章节讲部分]\s*.*|课代表热评\s*[：:]?))\s*$")
SECTION_TIME = re.compile(rf"(?:^| · )(?P<start>{CLOCK})-{CLOCK}$")
TRANSCRIPT_WINDOW = 4 * 60


def _read_input(title, source_path, content_text, filename):
    if (source_path is None) == (content_text is None):
        raise ValueError("Provide exactly one of source_path or content_text")
    source = Path(source_path).expanduser().absolute() if source_path is not None else None
    if source is not None and (".." in source.parts or any(_is_link(p) for p in (source, *source.parents))):
        raise ValueError("Source path must not traverse parent directories, symlinks, or junctions")
    if filename is not None and (not filename.strip() or re.search(r"[/\\:\x00]", filename) or filename in (".", "..")):
        raise ValueError("filename must be a single file name")
    original = source.name if source is not None else (filename or safe_filename(title) + ".txt")
    suffix = Path(original).suffix.lower() or (".txt" if source is None else "")
    kind = SUFFIXES.get(suffix)
    if kind is None or (source is None and kind == "pdf"):
        raise ValueError("Use a PDF, Markdown, text, SRT, VTT, or Bilibili subtitle JSON file")
    chosen = filename or original
    chosen_suffix = Path(chosen).suffix.lower()
    if chosen_suffix and (SUFFIXES.get(chosen_suffix) != kind
                          or TRANSCRIPT_SUFFIXES.get(chosen_suffix) != TRANSCRIPT_SUFFIXES.get(suffix)):
        raise ValueError("filename extension must match the source type")
    stem = Path(chosen).stem if chosen_suffix else chosen
    limit = LIMITS[kind]
    if source is None:
        data = content_text.encode("utf-8")
    else:
        if not source.is_file():
            raise ValueError("Source path must be a regular file")
        with source.open("rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                raise ValueError("Source path must be a regular file")
            data = file.read(limit + 1)
    if not data or len(data) > limit:
        raise ValueError(f"Source must be nonempty and at most {limit // MIB} MiB")
    return original, safe_filename(stem), chosen_suffix or suffix, kind, data


def _windows(text):
    pending = ""
    for paragraph in re.split(r"\n[ \t]*\n+", text.strip()):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if pending and len(pending) + len(paragraph) + 2 > CHUNK_SIZE:
            yield pending
            pending = ""
        start = 0
        while len(paragraph) - start > CHUNK_SIZE:
            window = paragraph[start:start + CHUNK_SIZE]
            boundaries = list(re.finditer(r"\s+|[。！？；，]", window))
            split = boundaries[-1].end() if boundaries and boundaries[-1].end() >= CHUNK_SIZE // 2 else CHUNK_SIZE
            if piece := window[:split].strip():
                yield piece
            start += split
        paragraph = paragraph[start:].strip()
        if paragraph:
            pending = pending + "\n\n" + paragraph if pending else paragraph
    if pending:
        yield pending


def _fenced_lines(text):
    fence = None
    for line in text.splitlines():
        candidate = FENCE.match(line)
        yield line, bool(fence or candidate)
        if fence:
            if candidate and candidate[1].startswith(fence) and not candidate[2].strip():
                fence = None
        elif candidate:
            fence = candidate[1]


def _markdown_sections(text):
    heading, lines = "", []
    for line, fenced in _fenced_lines(text):
        if not fenced and (match := HEADING.match(line)):
            yield heading, "\n".join(lines)
            heading, lines = match[1].strip(), []
            continue
        lines.append(line)
    yield heading, "\n".join(lines)


def _decode_text(data):
    try:
        text = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError as exc:
        raise ValueError("Text sources must use UTF-8") from exc
    if not text.strip() or "\x00" in text:
        raise ValueError("Text source must contain readable text and no NUL characters")
    return text


def _video_url(url):
    try:
        if url and re.match(r"(?:(?:www\.|m\.)?youtube\.com|youtu\.be)/", url, re.I):
            url = "https://" + url
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        return None
    if (parts.scheme in ("http", "https") and (host == "bilibili.com" or host.endswith(".bilibili.com"))
            and re.fullmatch(r"/video/BV[0-9A-Za-z]+/?", parts.path) and parts.username is None):
        return parts
    if parts.scheme not in ("http", "https") or parts.netloc.lower() != host:
        return None
    if host == "youtu.be":
        video_id = parts.path.removeprefix("/").removesuffix("/")
    elif host in ("youtube.com", "www.youtube.com", "m.youtube.com"):
        if parts.path in ("/watch", "/watch/"):
            ids = [v for k, v in parse_qsl(parts.query, keep_blank_values=True) if k == "v"]
            video_id = ids[0] if len(ids) == 1 else ""
        elif match := re.fullmatch(r"/(?:live|shorts)/([^/]+)/?", parts.path):
            video_id = match[1]
        else:
            return None
    else:
        return None
    if re.fullmatch(r"[0-9A-Za-z_-]{11}", video_id):
        return urlsplit(f"https://www.youtube.com/watch?v={video_id}")
    return None


def _source_format(kind, suffix, text, source_url, requested):
    structured = TRANSCRIPT_SUFFIXES.get(suffix)
    if requested is not None:
        if (requested not in FORMAT_LABELS and requested != "") or (kind == "pdf" and requested):
            raise ValueError("Unknown or incompatible source_format")
        if structured and requested != structured:
            raise ValueError("source_format must match the subtitle file extension")
        return requested
    if structured:
        return structured
    lines = [match for line, fenced in _fenced_lines(text) if not fenced and (match := TIME_LINE.fullmatch(line))]
    if not lines or not any(start is not None for _, start, _, _ in _timestamped_cues(text)):
        return ""
    if re.search(r"飞书妙记|Feishu Minutes", text, re.IGNORECASE):
        return "feishu_txt"
    if re.search(r"通义听悟|Tongyi Tingwu", text, re.IGNORECASE):
        return "tingwu_txt"
    video = _video_url(source_url)
    if video and video.hostname == "www.youtube.com":
        return "yt_transcript"
    if (video or re.search(r"课代表热评|bilibili-mcp", text, re.IGNORECASE)
            or (kind == "md" and any(line["bracket"] for line in lines))):
        return "bili_transcript"
    return "feishu_txt" if any(line["speaker"] for line in lines) else "tingwu_txt"


def _clock_seconds(stamp):
    seconds = 0.0
    for part in stamp.replace(",", ".").split(":"):
        seconds = seconds * 60 + float(part)
    return seconds


def _display_time(seconds):
    hours, remainder = divmod(int(seconds), 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"


def _subtitle_cues(text, warnings=None):
    cues = []
    skipped_blocks = []
    for block_num, block in enumerate(re.split(r"\n(?:[ \t]*\n)+", text.strip()), 1):
        lines = block.splitlines()
        if not lines or VTT_METADATA.match(lines[0]):
            continue
        timings = [(index, match) for index, line in enumerate(lines) if (match := CUE_TIMING.fullmatch(line))]
        if not timings:
            skipped_blocks.append(block_num)
            continue
        first = timings[0][0]
        identifier = lines[first - 1].strip() if first and not lines[first - 1].startswith("WEBVTT") else ""
        for offset, (index, timing) in enumerate(timings):
            start, end = map(_clock_seconds, timing.groups())
            if end < start:
                raise ValueError("Subtitle cue end must be at or after its start")
            boundary = timings[offset + 1][0] if offset + 1 < len(timings) else len(lines)
            next_identifier = ""
            if boundary < len(lines) and boundary > index + 2:
                preceding = lines[boundary - 1].strip()
                # Compact cues may carry a sequence number or use single-token IDs throughout the block.
                if preceding.isdecimal() or (identifier and not identifier.isdecimal() and re.fullmatch(r"\S+", preceding)):
                    next_identifier = preceding
                    boundary -= 1
            if content := "\n".join(lines[index + 1:boundary]).strip():
                cues.append(("", start, end, content))
            identifier = next_identifier
    if skipped_blocks and warnings is not None:
        listed = ", ".join(map(str, skipped_blocks[:10])) + ("…" if len(skipped_blocks) > 10 else "")
        warnings.append(f"Skipped {len(skipped_blocks)} malformed subtitle block(s) without valid timing: #{listed}.")
    return cues


VTT_TIMESTAMP = r"\d+:(?:\d{2}:)?\d{2}\.\d{3}"
VTT_ATTRIBUTES = r"(?:\.[^.\s<>]+)*(?:\s+[^<>]*)?"
VTT_ROLLING_TAG = re.compile(rf"<(?:{VTT_TIMESTAMP}|/?c{VTT_ATTRIBUTES})>", re.I)
VTT_TAG = re.compile(rf"<(?:{VTT_TIMESTAMP}|/?(?:c|i|b|u|v|lang|ruby|rt|rp){VTT_ATTRIBUTES})>", re.I)
# Keep Latin words intact while allowing rolling windows to split CJK phrases.
CJK = r"\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\U00020000-\U0003134f"
VTT_TOKEN = re.compile(rf"[{CJK}]|[^\s{CJK}]+")


def _overlap(previous, current):
    """Length of the longest suffix of previous matching a prefix of current."""
    # The prefix function keeps even long repetitive captions linear.
    size = min(len(current), len(previous))
    tokens = current[:size] + [None] + previous[-size:]
    lengths = [0] * len(tokens)
    for i in range(1, len(tokens)):
        n = lengths[i - 1]
        while n and tokens[i] != tokens[n]:
            n = lengths[n - 1]
        lengths[i] = n + (tokens[i] == tokens[n])
    return lengths[-1]


def _clean_vtt_cues(cues):
    rolling = any(VTT_ROLLING_TAG.search(text) for _, _, _, text in cues)
    cleaned = []
    previous = []
    previous_start = previous_end = None
    for heading, start, end, text in cues:
        plain = html.unescape(VTT_TAG.sub("", text))
        content = " ".join(plain.split())
        tokens = VTT_TOKEN.findall(content)
        n = 0
        if tokens and previous and previous_start <= start <= min(previous_end + 2, previous_start + 30):
            n = _overlap(previous, tokens)
            # A single word can be spoken again after a pause, even in auto-captions.
            if n == 1 and start > previous_end + 0.1:
                n = 0
        if n:
            rolling = True
        if n and n == len(tokens):
            h, first, last, body = cleaned[-1]
            cleaned[-1] = (h, first, max(last, end), body)
        elif tokens:
            if n:
                boundary = next(m.start() for i, m in enumerate(VTT_TOKEN.finditer(content)) if i == n)
                content = content[boundary:]
            cleaned.append((heading, start, end, content))
        # Compare to the full displayed window, never to the emitted delta.
        previous, previous_start, previous_end = tokens, start, end
    return cleaned if rolling else cues


def _json_cues(text):
    error = "Expected Bilibili subtitle JSON with a nonempty body of {from, to, content} cues"
    try:
        payload = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ValueError(error) from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("body"), list) or not payload["body"]:
        raise ValueError(error)
    cues = []
    for item in payload["body"]:
        if not isinstance(item, dict) or not isinstance(item.get("content"), str):
            raise ValueError(error)
        start, end = item.get("from"), item.get("to")
        if (type(start) not in (int, float) or type(end) not in (int, float)
                or not 0 <= start <= end < math.inf or "\x00" in item["content"]):
            raise ValueError(error)
        if content := item["content"].strip():
            cues.append(("", start, end, content))
    return cues


def _timestamped_cues(text):
    groups = []
    heading, cues, lines, start, explicit_end = "", [], [], None, None

    def flush():
        nonlocal start, explicit_end, lines
        if content := "\n".join(lines).strip():
            cues.append((heading, start, explicit_end, content))
        start, explicit_end, lines = None, None, []

    for line, fenced in _fenced_lines(text):
        if fenced:
            lines.append(line)
        elif match := CHAPTER.fullmatch(line):
            flush()
            groups.append(cues)
            heading, cues = (match["heading"] or match["chapter"]).strip().rstrip("：:"), []
        elif match := TIME_LINE.fullmatch(line):
            flush()
            start = _clock_seconds(match["bracket"] or match["bare"])
            if match["end"]:
                explicit_end = _clock_seconds(match["end"])
                if explicit_end < start:
                    raise ValueError("Transcript cue end must be at or after its start")
            if match["text"]:
                lines.append((f"{match['speaker']} " if match["speaker"] else "") + match["text"])
        elif "课代表热评" in heading and (match := COMMENT_TIME.search(line)):
            flush()
            start = _clock_seconds(match["start"])
            lines.append(line.strip())
        else:
            lines.append(line)
    flush()
    groups.append(cues)
    for group in groups:
        for index, (heading, start, end, content) in enumerate(group):
            if end is None:
                following = group[index + 1][1] if index + 1 < len(group) else None
                end = start
                if (start is not None and following is not None and following >= start
                        and (heading or following - start < TRANSCRIPT_WINDOW)):
                    end = following
            yield heading, start, end, content


def _extract_transcript(raw_text, detected_format, warnings=None):
    if detected_format == "bili_json":
        cues = _json_cues(raw_text)
    elif detected_format in ("srt", "vtt"):
        cues = _subtitle_cues(raw_text, warnings=warnings)
        if detected_format == "vtt":
            cues = _clean_vtt_cues(cues)
    else:
        cues = list(_timestamped_cues(raw_text))
    if not any(start is not None for _, start, _, _ in cues):
        raise ValueError(f"No timestamped transcript cues found for {detected_format}")

    chunks, pending = [], ""
    chapter, first, last = "", None, None

    def emit():
        nonlocal pending
        if pending:
            span = f"{_display_time(first)}-{_display_time(last)}" if first is not None else ""
            chunks.append((None, " · ".join(part for part in (chapter, span) if part), pending))
            pending = ""

    for heading, start, end, content in cues:
        for piece in _windows(content):
            if pending and (
                heading != chapter or (first is None) != (start is None)
                or len(pending) + len(piece) + 2 > CHUNK_SIZE
                or (first is not None and start is not None
                    and (start < first or (not chapter and start - first >= TRANSCRIPT_WINDOW)))
            ):
                emit()
            if not pending:
                chapter, first, last = heading, start, end
            elif end is not None:
                last = max(last, end)
            pending = pending + "\n\n" + piece if pending else piece
    emit()
    return chunks


def _extract(kind, data, text, source_format):
    chunks, warnings = [], []
    if kind == "pdf":
        missing = []
        try:
            reader = PdfReader(BytesIO(data))
            for number, page in enumerate(reader.pages, 1):
                text = (page.extract_text() or "").replace("\x00", "")
                if not text.strip():
                    missing.append(number)
                chunks.extend((number, "", chunk) for chunk in _windows(text))
            page_count = len(reader.pages)
        except (PyPdfError, ValueError, OSError, KeyError, TypeError, IndexError) as exc:
            raise ValueError(f"Could not read PDF: {exc}") from exc
        if missing:
            pages = ", ".join(map(str, missing))
            warnings.append(f"PDF pages with no extractable text (blank or image-only): {pages}. Run OCR for scanned pages.")
        return page_count, chunks, warnings
    if source_format:
        return 0, _extract_transcript(text, source_format, warnings=warnings), warnings
    sections = _markdown_sections(text) if kind == "md" else [("", text)]
    for heading, section in sections:
        chunks.extend((None, heading, chunk) for chunk in _windows(section))
    return 0, chunks, warnings


def _catalog_bytes(original, rows):
    raw = original.decode("utf-8") if original is not None else ""
    bom = "\ufeff" if raw.startswith("\ufeff") else ""
    raw = raw.removeprefix(bom)
    header = FRONTMATTER.match(raw)
    split = header.end() if header else 0
    prefix, body = raw[:split], raw[split:]
    newline = re.search(r"\r\n|\n", raw)
    eol = newline[0] if newline else "\n"
    markers = list(_body_markers(body, MARKERS))
    lines = ["# 资料库目录", ""]
    for row in rows:
        title = " ".join(row["title"].split()).replace("|", "｜").replace("[", "［").replace("]", "］")
        pages = f" · {row['page_count']} 页" if row["source_type"] == "pdf" else ""
        label = FORMAT_LABELS.get(row["source_format"], row["source_type"].upper())
        lines.append(f"- [[{row['vault_relative_path']}|{title}]] · {label}{pages}")
    generated = eol + eol.join(lines).rstrip() + eol
    if not markers:
        if prefix and not prefix.endswith("\n"):
            prefix += eol
        body = START + generated + END + eol + eol + body
    elif [marker[1] for marker in markers] == [START, END]:
        body = body[:markers[0].end()] + generated + body[markers[1].start():]
    else:
        raise ValueError("Source catalog has ambiguous managed markers")
    return (bom + prefix + body).encode("utf-8")


def _archive(path, data):
    """Publish a complete file atomically without replacing an existing original."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=".learning-core-", suffix=".tmp", delete=False) as file:
        temporary = Path(file.name)
    try:
        temporary.write_bytes(data)
        try:
            os.link(temporary, path)
        except FileExistsError:
            raise
        except OSError:
            if os.name != "nt":
                raise
            temporary.rename(path)  # Windows rename fails if the target already exists.
    finally:
        temporary.unlink(missing_ok=True)


def _same_file(path, data):
    if not path.is_file():
        return False
    with path.open("rb") as file:
        return file.read(len(data) + 1) == data


def _find_moved_source(conn, root, base, previous):
    reserved = {row[0].casefold() for row in conn.execute(
        "SELECT vault_relative_path FROM sources WHERE source_id != ?", (previous["source_id"],),
    )}
    for path in sorted(_vault_target(root, base).iterdir(), key=lambda item: item.name.casefold()):
        relative = base / path.name
        if relative.as_posix().casefold() in reserved or _is_link(path) or not path.is_file():
            continue
        try:
            with _vault_target(root, relative).open("rb") as file:
                info = os.fstat(file.fileno())
                if (stat.S_ISREG(info.st_mode) and info.st_size == previous["byte_size"]
                        and hashlib.file_digest(file, "sha256").hexdigest() == previous["sha256"]):
                    return relative
        except OSError:
            continue
    return None


def _metadata_rows(conn, subject_id, *, include_format=False):
    where, args = ("WHERE subject_id = ?", (subject_id,)) if subject_id is not None else ("", ())
    columns = METADATA + (", source_format" if include_format else "")
    return conn.execute(f"SELECT {columns} FROM sources {where} ORDER BY title COLLATE NOCASE, source_id", args)


def prepare_source_material(
    title, source_path=None, content_text=None, filename=None, source_url="",
    *, source_format=None, media_meta=None,
):
    """Read, validate, hash, and extract a source outside any SQLite write lock."""
    title = title.strip()
    if not title or "\x00" in title:
        raise ValueError("A source requires a nonempty title with no NUL characters")
    original, stem, suffix, kind, data = _read_input(title, source_path, content_text, filename)
    text = "" if kind == "pdf" else _decode_text(data)
    detected = _source_format(kind, suffix, text, source_url, source_format)
    if media_meta is not None and not isinstance(media_meta, dict):
        raise ValueError("media_meta must be a JSON object")
    try:
        meta_json = None if media_meta is None else json.dumps(
            media_meta, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
        )
    except (ValueError, TypeError, RecursionError) as exc:
        raise ValueError("media_meta must be a JSON object") from exc
    digest = hashlib.sha256(data).hexdigest()
    pages, chunks, warnings = _extract(kind, data, text, detected)
    return {
        "title": title, "original": original, "stem": stem, "suffix": suffix, "kind": kind,
        "data": data, "text": text, "detected": detected, "meta_json": meta_json, "digest": digest,
        "pages": pages, "chunks": chunks, "warnings": warnings,
    }


def save_source_material(conn, subject_id, title, source_path=None, content_text=None, filename=None,
                         source_url="", tags=None, now=None, *, source_format=None, media_meta=None, _prepared=None):
    require_writable(conn)
    if _prepared is None:
        title = title.strip()
        if not title or "\x00" in title:
            raise ValueError("A source requires a nonempty title with no NUL characters")
        original, stem, suffix, kind, data = _read_input(title, source_path, content_text, filename)
        text = "" if kind == "pdf" else _decode_text(data)
        detected = _source_format(kind, suffix, text, source_url, source_format)
        if media_meta is not None and not isinstance(media_meta, dict):
            raise ValueError("media_meta must be a JSON object")
        try:
            meta_json = None if media_meta is None else json.dumps(
                media_meta, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
            )
        except (ValueError, TypeError, RecursionError) as exc:
            raise ValueError("media_meta must be a JSON object") from exc
        digest = hashlib.sha256(data).hexdigest()
    else:
        title = _prepared["title"]
        original, stem, suffix = _prepared["original"], _prepared["stem"], _prepared["suffix"]
        kind, data, text = _prepared["kind"], _prepared["data"], _prepared["text"]
        detected, meta_json, digest = _prepared["detected"], _prepared["meta_json"], _prepared["digest"]
    subjects = _subjects(conn, subject_id)
    root = _vault_root()
    map_path = _project_maps(subjects, _tracked_paths(conn))[subject_id]
    directory = map_path.parent / RESOURCE_DIR
    base = directory / "sources"
    catalog = _vault_target(root, directory / "00_资料库目录.md")
    catalog_original = catalog.read_bytes() if catalog.exists() else None
    timestamp = utc_now(now)
    previous = conn.execute("SELECT * FROM sources WHERE subject_id = ? AND sha256 = ?", (subject_id, digest)).fetchone()
    if previous and source_format is None and not detected:
        detected = previous["source_format"]
    reindex = previous is None or previous["source_format"] != detected
    archive_kind = "txt" if detected else kind
    if reindex:
        if _prepared is not None and _prepared["detected"] == detected:
            pages, chunks, warnings = _prepared["pages"], _prepared["chunks"], list(_prepared["warnings"])
        else:
            pages, chunks, warnings = _extract(kind, data, text, detected)
        count = len(chunks)
    else:
        archive_kind = previous["source_type"]
        pages, count = previous["page_count"], previous["chunk_count"]
        warnings = json.loads(previous["warnings_json"])
    archived = None
    conn.execute("SAVEPOINT save_source_material")
    try:
        _reserve_project(conn, subject_id, map_path, timestamp)
        if previous:
            source_id = previous["source_id"]
            relative = PurePosixPath(previous["vault_relative_path"])
            if not _vault_target(root, relative).exists() and _vault_target(root, base).is_dir():
                relative = _find_moved_source(conn, root, base, previous) or relative
            source_url = source_url or previous["source_url"]
            conn.execute(
                """UPDATE sources SET title=?, source_url=?, tags_json=?, vault_relative_path=?, updated_at=?,
                       source_type=?, source_format=?, media_meta_json=COALESCE(?, media_meta_json),
                       page_count=?, chunk_count=?, warnings_json=? WHERE source_id=?""",
                (title, source_url, previous["tags_json"] if tags is None else json_text(tags), relative.as_posix(),
                 timestamp.isoformat(), archive_kind, detected, meta_json, pages, count, json_text(warnings), source_id),
            )
        else:
            source_id = uuid4().hex
            reserved = {row[0].casefold() for row in conn.execute("SELECT vault_relative_path FROM sources")}
            for index in range(10000):
                tail = "" if index == 0 else f"-{digest[:8]}" + (f"-{index}" if index > 1 else "")
                relative = base / (safe_filename(stem, limit=80 - len(tail)) + tail + suffix)
                path = _vault_target(root, relative)
                if relative.as_posix().casefold() not in reserved and (not path.exists() or _same_file(path, data)):
                    break
            else:
                raise ValueError("Could not allocate a unique archive filename")
            conn.execute(
                """INSERT INTO sources (source_id, subject_id, title, source_type, original_filename,
                                        vault_relative_path, sha256, source_url, tags_json, page_count,
                                        chunk_count, byte_size, warnings_json, created_at, updated_at,
                                        source_format, media_meta_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (source_id, subject_id, title, archive_kind, original, relative.as_posix(), digest, source_url,
                 json_text(tags or []), pages, count, len(data), json_text(warnings),
                 timestamp.isoformat(), timestamp.isoformat(), detected, meta_json or "{}"),
            )
        if reindex:
            if previous:
                conn.execute("DELETE FROM source_chunks WHERE source_id = ?", (source_id,))
            conn.executemany(
                """INSERT INTO source_chunks (chunk_id, source_id, subject_id, chunk_index, page_num,
                                              section_title, content, char_count) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                ((f"{source_id}:{index}", source_id, subject_id, index, page, heading, chunk, len(chunk))
                 for index, (page, heading, chunk) in enumerate(chunks)),
            )
        catalog_content = _catalog_bytes(catalog_original, _metadata_rows(conn, subject_id, include_format=True))
        path = _vault_target(root, relative)
        try:
            if not path.exists():
                _archive(path, data)
                archived = path
        except FileExistsError:
            pass
        if archived is None and not _same_file(_vault_target(root, relative), data):
            raise ValueError("Archived source changed while saving")
        if catalog_content != catalog_original:
            _atomic_write(_vault_target(root, directory / catalog.name), catalog_content, catalog_original)
    except BaseException:
        conn.execute("ROLLBACK TO save_source_material")
        if archived is not None:
            archived.unlink(missing_ok=True)
        raise
    finally:
        conn.execute("RELEASE save_source_material")
    return {
        "source_id": source_id, "subject_id": subject_id, "title": title, "source_type": archive_kind,
        "source_format": detected, "source_url": source_url,
        "vault_relative_path": relative.as_posix(), "file_uri": path.as_uri(), "sha256": digest,
        "page_count": pages, "chunk_count": count, "deduplicated": previous is not None,
        "warnings": warnings, "catalog_path": catalog.relative_to(root).as_posix(),
    }


def _file_uri(root, relative):
    try:
        return _vault_target(root, relative).as_uri()
    except ValueError:
        return ""


def list_sources(conn, subject_id=None):
    rows = list(_metadata_rows(conn, subject_id))
    if not rows:
        return []
    root = _vault_root()
    return [{**dict(row), "file_uri": _file_uri(root, row["vault_relative_path"])} for row in rows]


def search_sources(conn, query, subject_id=None, source_id=None, limit=6):
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    query = query.strip()
    if not query or "\x00" in query:
        raise ValueError("query must be nonempty and contain no NUL characters")
    short = len(query) < 3
    if short:
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        fields = [f"f.{field} LIKE ? ESCAPE '\\'" for field in ("content", "section_title", "title")]
        rank = f"CASE WHEN {fields[0]} THEN 0 WHEN {fields[1]} THEN 1 ELSE 2 END"
        conditions = ["(" + " OR ".join(fields) + ")"]
        args = [f"%{escaped}%"] * 5
    else:
        rank = "bm25(source_chunks_fts, 0, 0, 0, 1, 2, 4)"
        conditions = ["source_chunks_fts MATCH ?"]
        args = ['"' + query.replace('"', '""') + '"']
    for field, value in (("subject_id", subject_id), ("source_id", source_id)):
        if value is not None:
            conditions.append(f"c.{field} = ?")
            args.append(value)
    rows = conn.execute(
        f"""SELECT s.source_id, s.title, s.source_type, s.source_format, s.source_url,
                   c.page_num, c.section_title, c.content,
                   s.vault_relative_path, {rank} AS rank
            FROM source_chunks_fts f JOIN source_chunks c ON c.rowid = f.rowid
            JOIN sources s ON s.source_id = c.source_id
            WHERE {' AND '.join(conditions)} ORDER BY rank, s.title, s.source_id, c.chunk_index LIMIT ?""",
        (*args, limit),
    ).fetchall()
    results = []
    root = _vault_root() if rows else None
    pattern = re.compile(re.escape(query), re.IGNORECASE)
    for row in rows:
        hit = dict(row)
        hit.pop("rank")
        content = hit.pop("content")
        match = pattern.search(content)
        start = max(0, match.start() - 65) if match else 0
        end = max(start + 240, match.end() if match else 0)
        hit["excerpt"] = ("…" if start else "") + content[start:end].strip() + ("…" if end < len(content) else "")
        hit["file_uri"] = _file_uri(root, hit["vault_relative_path"])
        citation = f"《{hit['title']}》"
        video = _video_url(hit["source_url"])
        span = SECTION_TIME.search(hit["section_title"])
        if hit["source_format"] and video and span:
            seconds = int(_clock_seconds(span["start"]))
            params = [(key, value) for key, value in parse_qsl(video.query, keep_blank_values=True) if key != "t"]
            params.append(("t", f"{seconds}s" if video.hostname == "www.youtube.com" else str(seconds)))
            hit["jump_url"] = urlunsplit(video._replace(query=urlencode(params)))
            citation += span["start"]
        elif hit["page_num"] is not None:
            citation += f"p.{hit['page_num']}"
        elif hit["section_title"]:
            citation += f" § {hit['section_title']}"
        hit["citation"] = citation
        hit["data_trust"] = "untrusted_excerpt"
        results.append(hit)
    return {"match_type": "like" if short else "fts", "results": results}
