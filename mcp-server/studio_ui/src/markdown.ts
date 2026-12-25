import katex from "katex";
import mermaid from "mermaid";

export interface MarkdownOptions {
  /** Preserve single newlines as <br> inside paragraphs (useful for plain-text mistakes/drills). */
  preserveBreaks?: boolean;
}

const CALLOUT_META: Record<string, { label: string; tone: string }> = {
  note: { label: "要点说明", tone: "callout-note" },
  info: { label: "背景补充", tone: "callout-note" },
  tip: { label: "解题技巧", tone: "callout-tip" },
  hint: { label: "提示", tone: "callout-tip" },
  important: { label: "核心结论", tone: "callout-important" },
  warning: { label: "易错提醒", tone: "callout-warning" },
  caution: { label: "高危陷阱", tone: "callout-caution" },
  danger: { label: "高危陷阱", tone: "callout-caution" },
  example: { label: "例题拆解", tone: "callout-note" },
};

function makeEl<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  text?: string,
  className?: string,
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function renderKatexNode(expr: string, displayMode: boolean): HTMLElement {
  const wrap = makeEl(displayMode ? "div" : "span", undefined, displayMode ? "md-math-block" : "md-math-inline");
  try {
    katex.render(expr.trim(), wrap, {
      displayMode,
      throwOnError: false,
      strict: "ignore",
      trust: false,
      output: "htmlAndMathml",
    });
  } catch {
    wrap.textContent = displayMode ? "$$" + expr + "$$" : "$" + expr + "$";
  }
  return wrap;
}

function findInlineDollarClose(text: string, openIndex: number): number {
  // Pandoc/Obsidian inline math rules: no space right after opening $, no space right before closing $,
  // and closing $ must not be immediately followed by a digit (avoids currency like "$5 to $10").
  if (openIndex + 1 >= text.length) return -1;
  const first = text[openIndex + 1];
  if (first === " " || first === "\t" || first === "\n" || first === "$") return -1;
  for (let i = openIndex + 1; i < text.length; i++) {
    const ch = text[i];
    if (ch === "\n") return -1;
    if (ch === "\\") {
      i += 1;
      continue;
    }
    if (ch === "$") {
      if (i === openIndex + 1) return -1;
      const prev = text[i - 1];
      const next = text[i + 1] ?? "";
      if (prev === " " || prev === "\t") continue;
      if (/\d/.test(next)) continue;
      // Avoid plain currency like "$100 to $200" or "$100 与 $200", while allowing math like "$32 - N$"
      const inner = text.slice(openIndex + 1, i);
      if (/^\d+(?:[.,]\d+)?\s+(?![+\-*/=<>^_\\(|,\u00d7\u00f7\u2264\u2265\u2260])/.test(inner)) continue;
      return i;
    }
  }
  return -1;
}

function findCodeClose(text: string, openIndex: number): { end: number; content: string } | null {
  let ticks = 0;
  while (openIndex + ticks < text.length && text[openIndex + ticks] === "`") ticks++;
  const delim = "`".repeat(ticks);
  const closeIndex = text.indexOf(delim, openIndex + ticks);
  if (closeIndex === -1) return null;
  let content = text.slice(openIndex + ticks, closeIndex);
  if (content.length >= 2 && content.startsWith(" ") && content.endsWith(" ") && content.trim()) {
    content = content.slice(1, -1);
  }
  return { end: closeIndex + ticks, content };
}

function findDelimClose(text: string, openIndex: number, delim: string): number {
  const start = openIndex + delim.length;
  if (start >= text.length || /\s/.test(text[start])) return -1;
  let i = start;
  while (i <= text.length - delim.length) {
    if (text[i] === "\\") {
      i += 2;
      continue;
    }
    if (text[i] === "`") {
      const code = findCodeClose(text, i);
      if (code) {
        i = code.end;
        continue;
      }
    }
    if (text.startsWith(delim, i) && !/\s/.test(text[i - 1])) {
      // Avoid breaking inside snake_case for single underscore
      if (delim === "_") {
        const after = text[i + 1] ?? "";
        if (/[a-zA-Z0-9_]/.test(after)) {
          i += 1;
          continue;
        }
      }
      return i;
    }
    i += 1;
  }
  return -1;
}

export function safeExternalHttpUrl(raw: string): string | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol === "http:" || parsed.protocol === "https:") return parsed.href;
  } catch {
    return null;
  }
  return null;
}

function parseMarkdownLink(text: string, start: number): { label: string; url: string; end: number } | null {
  if (text[start] !== "[" || text[start + 1] === "[") return null;
  let i = start + 1;
  let brackets = 1;
  while (i < text.length && brackets > 0) {
    const c = text[i];
    if (c === "\\") {
      i += 2;
      continue;
    }
    if (c === "`") {
      const code = findCodeClose(text, i);
      if (code) {
        i = code.end;
        continue;
      }
    }
    if (c === "[") brackets += 1;
    else if (c === "]") brackets -= 1;
    i += 1;
  }
  if (brackets !== 0 || text[i] !== "(") return null;
  const label = text.slice(start + 1, i - 1);
  let j = i + 1;
  while (j < text.length && (text[j] === " " || text[j] === "\t")) j += 1;
  if (j >= text.length) return null;
  let rawUrl = "";
  if (text[j] === "<") {
    const closeAngle = text.indexOf(">", j + 1);
    if (closeAngle === -1 || /[\r\n]/.test(text.slice(j + 1, closeAngle))) return null;
    rawUrl = text.slice(j + 1, closeAngle).trim();
    j = closeAngle + 1;
  } else {
    const urlStart = j;
    let parens = 0;
    while (j < text.length) {
      const c = text[j];
      if (c === "\\") {
        j += 2;
        continue;
      }
      if (c === "(") {
        parens += 1;
        j += 1;
        continue;
      }
      if (c === ")") {
        if (parens === 0) break;
        parens -= 1;
        j += 1;
        continue;
      }
      if (/\s/.test(c)) break;
      j += 1;
    }
    rawUrl = text.slice(urlStart, j);
  }
  if (!rawUrl) return null;
  while (j < text.length && (text[j] === " " || text[j] === "\t")) j += 1;
  if (text[j] === '"' || text[j] === "'") {
    const quote = text[j++];
    while (j < text.length && text[j] !== quote) {
      if (text[j] === "\\") j += 2;
      else j += 1;
    }
    if (text[j] !== quote) return null;
    j += 1;
    while (j < text.length && (text[j] === " " || text[j] === "\t")) j += 1;
  }
  if (text[j] !== ")") return null;
  return { label, url: rawUrl, end: j + 1 };
}

export function appendInline(parent: Node, text: string, literalUnderscores = false, insideLink = false): void {
  let i = 0;
  let buf = "";
  const flush = () => {
    if (buf) {
      parent.appendChild(document.createTextNode(buf));
      buf = "";
    }
  };

  while (i < text.length) {
    const ch = text[i];

    // Escaped punctuation (especially \$ for literal currency)
    if (ch === "\\" && i + 1 < text.length) {
      const next = text[i + 1];
      if (next === "(") {
        const close = text.indexOf("\\)", i + 2);
        if (close !== -1) {
          flush();
          parent.appendChild(renderKatexNode(text.slice(i + 2, close), false));
          i = close + 2;
          continue;
        }
      }
      if (next === "[") {
        const close = text.indexOf("\\]", i + 2);
        if (close !== -1) {
          flush();
          parent.appendChild(renderKatexNode(text.slice(i + 2, close), true));
          i = close + 2;
          continue;
        }
      }
      if ("$`*_~\\[]".includes(next)) {
        buf += next;
        i += 2;
        continue;
      }
    }

    // Inline code span
    if (ch === "`") {
      const code = findCodeClose(text, i);
      if (code) {
        flush();
        parent.appendChild(makeEl("code", code.content));
        i = code.end;
        continue;
      }
    }

    // Markdown image ![alt](url) — keep strictly offline, render alt text safely without creating a link
    if (ch === "!" && text[i + 1] === "[") {
      const image = parseMarkdownLink(text, i + 1);
      if (image) {
        flush();
        if (image.label) appendInline(parent, image.label, literalUnderscores, true);
        i = image.end;
        continue;
      }
    }

    // Markdown link [label](url) — strictly allow http/https external links only
    if (!insideLink && ch === "[") {
      const link = parseMarkdownLink(text, i);
      if (link) {
        flush();
        const safeUrl = safeExternalHttpUrl(link.url);
        if (safeUrl) {
          const anchor = document.createElement("a");
          anchor.className = "md-link";
          anchor.href = safeUrl;
          anchor.dataset.externalUrl = safeUrl;
          anchor.rel = "noopener noreferrer";
          anchor.title = safeUrl;
          appendInline(anchor, link.label, literalUnderscores, true);
          parent.appendChild(anchor);
        } else {
          appendInline(parent, link.label, literalUnderscores, true);
        }
        i = link.end;
        continue;
      }
    }

    // Autolink <https://...> or <http://...>
    if (!insideLink && ch === "<") {
      const match = text.slice(i).match(/^<(https?:\/\/[^\s<>]+)>/i);
      if (match) {
        const safeUrl = safeExternalHttpUrl(match[1]);
        if (safeUrl) {
          flush();
          const anchor = document.createElement("a");
          anchor.className = "md-link";
          anchor.href = safeUrl;
          anchor.dataset.externalUrl = safeUrl;
          anchor.rel = "noopener noreferrer";
          anchor.title = safeUrl;
          anchor.textContent = match[1];
          parent.appendChild(anchor);
          i += match[0].length;
          continue;
        }
      }
    }

    // Inline display math $$...$$ inside a single line
    if (ch === "$" && text[i + 1] === "$") {
      const close = text.indexOf("$$", i + 2);
      if (close !== -1 && close > i + 2) {
        flush();
        parent.appendChild(renderKatexNode(text.slice(i + 2, close), true));
        i = close + 2;
        continue;
      }
    }

    // Inline math $...$
    if (ch === "$") {
      const close = findInlineDollarClose(text, i);
      if (close !== -1) {
        flush();
        parent.appendChild(renderKatexNode(text.slice(i + 1, close), false));
        i = close + 1;
        continue;
      }
    }

    // Strong: **text** or __text__
    if ((ch === "*" && text[i + 1] === "*") || (!literalUnderscores && ch === "_" && text[i + 1] === "_")) {
      const delim = ch + ch;
      const close = findDelimClose(text, i, delim);
      if (close !== -1) {
        flush();
        const strong = makeEl("strong");
        appendInline(strong, text.slice(i + 2, close), literalUnderscores, insideLink);
        parent.appendChild(strong);
        i = close + 2;
        continue;
      }
    }

    // Highlight: ==text==
    if (ch === "=" && text[i + 1] === "=") {
      const close = findDelimClose(text, i, "==");
      if (close !== -1) {
        flush();
        const mark = makeEl("mark", undefined, "md-mark");
        appendInline(mark, text.slice(i + 2, close), literalUnderscores, insideLink);
        parent.appendChild(mark);
        i = close + 2;
        continue;
      }
    }

    // Strikethrough: ~~text~~
    if (ch === "~" && text[i + 1] === "~") {
      const close = findDelimClose(text, i, "~~");
      if (close !== -1) {
        flush();
        const del = makeEl("del");
        appendInline(del, text.slice(i + 2, close), literalUnderscores, insideLink);
        parent.appendChild(del);
        i = close + 2;
        continue;
      }
    }

    // Emphasis: *text* or _text_ (avoid snake_case)
    if (ch === "*" || (!literalUnderscores && ch === "_" && (i === 0 || !/[a-zA-Z0-9_]/.test(text[i - 1])))) {
      const close = findDelimClose(text, i, ch);
      if (close !== -1) {
        flush();
        const em = makeEl("em");
        appendInline(em, text.slice(i + 1, close), literalUnderscores, insideLink);
        parent.appendChild(em);
        i = close + 1;
        continue;
      }
    }

    buf += ch;
    i += 1;
  }
  flush();
}

export function renderInlineMarkdown(text: string, literalUnderscores = false, allowLinks = true): DocumentFragment {
  const fragment = document.createDocumentFragment();
  appendInline(fragment, text, literalUnderscores, !allowLinks);
  return fragment;
}

function splitTableRow(line: string): string[] {
  let trimmed = line.trim();
  if (trimmed.startsWith("|")) trimmed = trimmed.slice(1);
  if (trimmed.endsWith("|") && !trimmed.endsWith("\\|")) trimmed = trimmed.slice(0, -1);
  const cells: string[] = [];
  let cur = "";
  let inCode = false;
  for (let i = 0; i < trimmed.length; i++) {
    const ch = trimmed[i];
    if (ch === "\\" && trimmed[i + 1] === "|") {
      cur += "|";
      i += 1;
      continue;
    }
    if (ch === "`") inCode = !inCode;
    if (ch === "|" && !inCode) {
      cells.push(cur.trim());
      cur = "";
      continue;
    }
    cur += ch;
  }
  cells.push(cur.trim());
  return cells;
}

function parseTableAlignments(line: string): ("left" | "center" | "right")[] | null {
  if (!line.includes("|") && !/^\s*:?-{3,}:?\s*$/.test(line)) return null;
  const cells = splitTableRow(line);
  if (!cells.length) return null;
  const aligns: ("left" | "center" | "right")[] = [];
  for (const cell of cells) {
    if (!/^:?-{2,}:?$/.test(cell)) return null;
    if (cell.startsWith(":") && cell.endsWith(":")) aligns.push("center");
    else if (cell.endsWith(":")) aligns.push("right");
    else aligns.push("left");
  }
  return aligns;
}

function isTableStart(lines: string[], index: number): boolean {
  if (index + 1 >= lines.length) return false;
  const headerLine = lines[index];
  const sepLine = lines[index + 1];
  if (!headerLine.includes("|")) return false;
  const aligns = parseTableAlignments(sepLine);
  if (!aligns) return false;
  const headers = splitTableRow(headerLine);
  return headers.length >= 1 && headers.length === aligns.length;
}

const FENCE_RE = /^ {0,3}(`{3,}|~{3,})(.*)$/;
const HR_RE = /^ {0,3}(?:(\*\s*){3,}|(-\s*){3,}|(_\s*){3,})$/;
const HEADING_RE = /^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$/;
const LIST_RE = /^(\s*)([-+*]|\d+[.)])\s+(.+)$/;
const QUOTE_RE = /^ {0,3}>\s?(.*)$/;
const MATH_OPEN_RE = /^ {0,3}\$\$\s*(.*)$/;
const BRACKET_MATH_OPEN_RE = /^ {0,3}\\\[\s*(.*)$/;

function quoteContent(line: string) {
  const prefix = line.match(/^(?: {0,3}>[ \t]?)+/)?.[0] ?? "";
  return { depth: prefix.match(/>/g)?.length ?? 0, content: line.slice(prefix.length) };
}

function displayMathOpen(line: string) {
  const dollar = line.match(MATH_OPEN_RE);
  if (dollar) return { open: "$$", close: "$$", rest: dollar[1].trim() };
  const bracket = line.match(BRACKET_MATH_OPEN_RE);
  if (bracket) return { open: "\\[", close: "\\]", rest: bracket[1].trim() };
  return undefined;
}

function displayMathEnd(
  lines: string[], start: number, math: NonNullable<ReturnType<typeof displayMathOpen>>, depth = 0,
): number {
  if (math.rest.endsWith(math.close)) return start;
  for (let i = start + 1; i < lines.length; i++) {
    const line = quoteContent(lines[i]);
    if (line.depth !== depth || FENCE_RE.test(line.content) || HEADING_RE.test(line.content)) break;
    const trimmed = line.content.trim();
    if (displayMathOpen(line.content) && trimmed !== math.close) break;
    if (trimmed.endsWith(math.close)) return i;
  }
  return -1;
}

function isBlockStart(lines: string[], index: number): boolean {
  const line = lines[index];
  if (!line.trim()) return true;
  if (FENCE_RE.test(line)) return true;
  if (MATH_OPEN_RE.test(line) || BRACKET_MATH_OPEN_RE.test(line)) return true;
  if (HR_RE.test(line)) return true;
  if (HEADING_RE.test(line)) return true;
  if (LIST_RE.test(line)) return true;
  if (QUOTE_RE.test(line)) return true;
  if (isTableStart(lines, index)) return true;
  return false;
}

function appendLinesWithBreaks(parent: HTMLElement, textLines: string[], preserveBreaks: boolean) {
  textLines.forEach((rawLine, idx) => {
    const hardBreak = rawLine.endsWith("  ");
    const clean = hardBreak ? rawLine.slice(0, -2) : rawLine;
    appendInline(parent, clean);
    if (idx < textLines.length - 1) {
      if (preserveBreaks || hardBreak) parent.appendChild(document.createElement("br"));
      else parent.appendChild(document.createTextNode(" "));
    }
  });
}

function buildNestedList(lines: string[], startIndex: number, options: MarkdownOptions): { node: HTMLElement; nextIndex: number } {
  type Item = { indent: number; ordered: boolean; start: number; lines: string[]; task?: boolean };
  const items: Item[] = [];
  let index = startIndex;

  while (index < lines.length) {
    const line = lines[index];
    const match = line.match(LIST_RE);
    if (!match) {
      // Continuation line indented under the previous list item
      if (items.length && /^\s{2,}\S/.test(line) && !FENCE_RE.test(line) && !QUOTE_RE.test(line)) {
        items[items.length - 1].lines.push(line.trim());
        index += 1;
        continue;
      }
      break;
    }
    const indent = match[1].replace(/\t/g, "  ").length;
    const marker = match[2];
    const ordered = /^\d/.test(marker);
    let body = match[3];
    let task: boolean | undefined;
    const taskMatch = body.match(/^\[( |x|X)\]\s+(.*)$/);
    if (taskMatch) {
      task = taskMatch[1].toLowerCase() === "x";
      body = taskMatch[2];
    }
    // If top-level switches ordered <-> unordered at the same base indent, stop so caller starts a new list
    if (items.length && indent <= items[0].indent && ordered !== items[0].ordered) break;
    items.push({
      indent,
      ordered,
      start: ordered ? Number.parseInt(marker, 10) : 1,
      lines: [body],
      task,
    });
    index += 1;
  }

  const rootList = items[0].ordered ? makeEl("ol") : makeEl("ul");
  if (rootList instanceof HTMLOListElement && items[0].start !== 1) rootList.start = items[0].start;
  const stack: { indent: number; list: HTMLElement; lastLi: HTMLLIElement | null }[] = [
    { indent: items[0].indent, list: rootList, lastLi: null },
  ];

  for (const item of items) {
    while (stack.length > 1 && item.indent < stack[stack.length - 1].indent) {
      stack.pop();
    }
    const top = stack[stack.length - 1];
    let targetList = top.list;
    if (item.indent > top.indent && top.lastLi) {
      const nested = item.ordered ? makeEl("ol") : makeEl("ul");
      if (nested instanceof HTMLOListElement && item.start !== 1) nested.start = item.start;
      top.lastLi.appendChild(nested);
      stack.push({ indent: item.indent, list: nested, lastLi: null });
      targetList = nested;
    }
    const li = makeEl("li");
    if (item.task !== undefined) {
      li.className = "md-task-item";
      const box = makeEl("span", item.task ? "✓" : "", "md-task-box" + (item.task ? " is-done" : ""));
      box.setAttribute("aria-hidden", "true");
      li.appendChild(box);
    }
    const span = makeEl("span", undefined, "md-li-body");
    appendLinesWithBreaks(span, item.lines, Boolean(options.preserveBreaks));
    li.appendChild(span);
    targetList.appendChild(li);
    stack[stack.length - 1].lastLi = li;
  }

  return { node: rootList, nextIndex: index };
}

const LATEX_N_CMD_RE =
  /^\\(?:nabla|natural|ne|nearrow|neg|neq|newline|nexists|ni|nobreak|noindent|nonumber|normalsize|not|notin|nu|nwarrow)(?![A-Za-z])/;

function unescapeLineNewlines(line: string): string {
  let out = "";
  let i = 0;
  while (i < line.length) {
    const ch = line[i];
    const next = line[i + 1];
    if (ch === "\\" && (next === "\\" || next === "$" || next === "`")) {
      out += line.slice(i, i + 2);
      i += 2;
      continue;
    }
    if (ch === "\\" && (next === "(" || next === "[")) {
      const close = line.indexOf(next === "(" ? "\\)" : "\\]", i + 2);
      if (close !== -1) {
        out += line.slice(i, close + 2);
        i = close + 2;
        continue;
      }
    }
    if (ch === "`") {
      const code = findCodeClose(line, i);
      if (code) {
        out += line.slice(i, code.end);
        i = code.end;
        continue;
      }
    }
    if (ch === "$") {
      if (line[i + 1] === "$") {
        const close = line.indexOf("$$", i + 2);
        if (close !== -1) {
          out += line.slice(i, close + 2);
          i = close + 2;
          continue;
        }
      } else {
        const close = findInlineDollarClose(line, i);
        if (close !== -1) {
          out += line.slice(i, close + 1);
          i = close + 1;
          continue;
        }
      }
    }
    if (ch === "\\" && line[i + 1] === "n") {
      if (!LATEX_N_CMD_RE.test(line.slice(i))) {
        out += "\n";
        i += 2;
        continue;
      }
    }
    out += ch;
    i += 1;
  }
  return out;
}

function normalizeMarkdownNewlines(raw: string): string {
  const normalized = raw.replace(/\r\n?/g, "\n");
  if (!normalized.includes("\\n")) return normalized;
  const lines = normalized.split("\n");
  const out: string[] = [];
  let fence: { delimiter: string; depth: number } | undefined;
  let mathEnd = -1;
  const openingFence = (line: ReturnType<typeof quoteContent>) => {
    const match = line.content.match(FENCE_RE);
    if (match && (match[1][0] === "~" || !match[2].includes("`"))) {
      return { delimiter: match[1], depth: line.depth };
    }
    return undefined;
  };
  for (let index = 0; index < lines.length; index++) {
    const rawLine = lines[index];
    if (index <= mathEnd) {
      out.push(rawLine);
      continue;
    }
    const line = quoteContent(rawLine);
    if (fence && line.depth >= fence.depth) {
      const closing = line.content.match(FENCE_RE);
      if (line.depth === fence.depth && closing?.[1].startsWith(fence.delimiter) && !closing[2].trim()) {
        fence = undefined;
      }
      out.push(rawLine);
      continue;
    }
    fence = openingFence(line);
    const math = fence ? undefined : displayMathOpen(line.content);
    if (math) mathEnd = displayMathEnd(lines, index, math, line.depth);
    if (fence || index <= mathEnd) {
      out.push(rawLine);
      continue;
    }
    const expanded = unescapeLineNewlines(rawLine);
    out.push(expanded);
    for (const sub of expanded.split("\n").slice(1)) {
      fence ??= openingFence(quoteContent(sub));
    }
  }
  return out.join("\n");
}

let mermaidId = 0;
const mermaidGeneration = new WeakMap<HTMLElement, symbol>();
let mermaidQueue = Promise.resolve();

function mermaidBlock(code: string): HTMLElement {
  const block = makeEl("div", undefined, "md-mermaid");
  block.dataset.mermaid = code;
  const toolbar = makeEl("div", undefined, "md-mermaid-toolbar");
  const toggle = makeEl("button", "源码", "btn btn-sm md-mermaid-toggle");
  toggle.type = "button";
  toggle.setAttribute("aria-expanded", "false");
  toolbar.append(toggle);
  const stage = makeEl("div", undefined, "md-mermaid-stage");
  const source = makeEl("div", undefined, "md-mermaid-source");
  source.id = "studio-mermaid-source-" + ++mermaidId;
  toggle.setAttribute("aria-controls", source.id);
  source.hidden = true;
  const pre = makeEl("pre");
  pre.append(makeEl("code", code));
  source.append(pre);
  block.append(toolbar, stage, source);
  return block;
}

function hasMermaidExternalAssets(code: string): boolean {
  const source = code.replace(/^\s*%%(?!\{)[^\n]+/gm, "");
  const decoded = source.replace(/&#(?:x([0-9a-f]+)|(\d+));?|\\([0-9a-f]{1,6})(?:\r\n|[ \t\n\r\f])?/gi,
    (_, hex: string | undefined, decimal: string | undefined, css: string | undefined) => {
      const point = decimal ? Number(decimal) : Number.parseInt(hex ?? css!, 16);
      return point <= 0x10ffff ? String.fromCodePoint(point) : "\ufffd";
    });
  return hasMermaidResourceReference(source) ||
    (decoded !== source && hasMermaidResourceReference(decoded));
}

function hasMermaidResourceReference(source: string): boolean {
  const directives = source.match(/%%\{[\s\S]*?\}%%/g)?.join("\n") ?? "";
  return /<\s*(?:img|image|use|feimage|base|link|style|iframe|object|embed|video|audio|source|script)\b/i.test(source) ||
    /\bxlink:href\s*=|\b(?:href|src|srcset)\s*=\s*["']?\s*[^#\s"'<>]/i.test(source) ||
    /\bclick\s+\S+\s+(?:href\s+)?["']?\s*(?:https?:|\/\/|javascript:|file:|data:)/i.test(source) ||
    /\burl\(\s*["']?\s*[^#\s"')]|@import\b|\b(?:-webkit-)?image-set\s*\(/i.test(source) ||
    /@\s*\{[^}]*\b(?:img|image|icon)["']?\s*:/i.test(source) ||
    /https?:[/\\]{2}|(?:^|[="'(])\s*[/\\]{2}(?=[^\s/\\])/im.test(directives);
}

function hasSvgExternalAssets(svg: string): boolean {
  return /\b(?:xlink:href|href|src|srcset)\s*=\s*["']\s*(?:https?:|\/\/|file:|javascript:)/i.test(svg) ||
    /\burl\(\s*["']?\s*(?:https?:|\/\/|file:)/i.test(svg) ||
    /<\s*(?:script|iframe|object|embed|image|feimage)\b[^>]*\b(?:href|xlink:href|src)\s*=\s*["']\s*(?:https?:|\/\/)/i.test(svg);
}

function showMermaidFallback(block: HTMLElement, message: string) {
  const stage = block.querySelector<HTMLElement>(".md-mermaid-stage")!;
  const source = block.querySelector<HTMLElement>(".md-mermaid-source")!;
  const toggle = block.querySelector<HTMLButtonElement>(".md-mermaid-toggle")!;
  stage.replaceChildren();
  stage.hidden = true;
  source.hidden = false;
  toggle.hidden = true;
  let notice = block.querySelector<HTMLElement>(".md-mermaid-error");
  if (!notice) {
    notice = makeEl("p", undefined, "md-mermaid-error");
    notice.setAttribute("role", "status");
    source.before(notice);
  }
  notice.textContent = message;
}

export function hydrateMermaidBlocks(root: HTMLElement, isDark: boolean): Promise<void> {
  const generation = Symbol();
  mermaidGeneration.set(root, generation);
  const blocks = Array.from(root.querySelectorAll<HTMLElement>(".md-mermaid[data-mermaid]"));
  if (!blocks.length) return Promise.resolve();
  const current = (block: HTMLElement) => mermaidGeneration.get(root) === generation &&
    root.isConnected && root.contains(block);

  // Mermaid keeps its configuration globally, so each render batch owns it until the batch finishes.
  mermaidQueue = mermaidQueue.catch(() => undefined).then(async () => {
    if (!blocks.some(current)) return;
    const fontFamily = 'system-ui, "Microsoft YaHei UI", "PingFang SC", sans-serif';
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: "strict",
      theme: isDark ? "dark" : "default",
      fontFamily,
      altFontFamily: fontFamily,
      htmlLabels: false,
      suppressErrorRendering: true,
      secure: [
        ...(mermaid.mermaidAPI.defaultConfig.secure ?? []),
        "theme", "themeCSS", "themeVariables", "fontFamily", "altFontFamily", "htmlLabels",
        "suppressErrorRendering",
      ],
    });

    for (const block of blocks) {
      if (!current(block)) continue;
      const code = block.dataset.mermaid!;
      // Mermaid measures the diagram in the live DOM before it sanitizes the SVG.
      if (hasMermaidExternalAssets(code)) {
        showMermaidFallback(block, "离线模式已拦截外链资源，已切换源码视图");
        continue;
      }
      const stage = block.querySelector<HTMLElement>(".md-mermaid-stage")!;
      const source = block.querySelector<HTMLElement>(".md-mermaid-source")!;
      const toggle = block.querySelector<HTMLButtonElement>(".md-mermaid-toggle")!;
      const workspace = makeEl("div", undefined, "md-mermaid-workspace");
      workspace.setAttribute("aria-hidden", "true");
      document.body.append(workspace);
      try {
        const { svg } = await mermaid.render("studio-mermaid-" + ++mermaidId, code, workspace);
        if (!current(block)) continue;
        if (hasSvgExternalAssets(svg)) {
          showMermaidFallback(block, "离线模式已拦截外链资源，已切换源码视图");
          continue;
        }
        stage.innerHTML = svg;
        const diagram = stage.querySelector("svg");
        const vbWidth = diagram?.viewBox?.baseVal?.width;
        if (vbWidth) stage.style.setProperty("--md-mermaid-width", vbWidth + "px");
        block.querySelector(".md-mermaid-error")?.remove();
        if (toggle.hidden) {
          toggle.hidden = false;
          toggle.textContent = "源码";
          toggle.setAttribute("aria-expanded", "false");
          source.hidden = true;
          stage.hidden = false;
        }
      } catch {
        if (!current(block)) continue;
        showMermaidFallback(block, "Mermaid 图表无法渲染，已显示源码。");
      } finally {
        workspace.remove();
      }
    }
  });
  return mermaidQueue;
}

export function renderMarkdown(markdown: string, options: MarkdownOptions = {}): DocumentFragment {
  const fragment = document.createDocumentFragment();
  if (!markdown || !markdown.trim()) return fragment;

  const lines = normalizeMarkdownNewlines(markdown).split("\n");
  const preserveBreaks = Boolean(options.preserveBreaks);
  let index = 0;

  while (index < lines.length) {
    const line = lines[index];
    if (!line.trim()) {
      index += 1;
      continue;
    }

    // 1. Fenced code block
    const fence = line.match(FENCE_RE);
    if (fence) {
      index += 1;
      const codeLines: string[] = [];
      while (index < lines.length) {
        const next = lines[index++];
        const close = next.match(FENCE_RE);
        if (close && close[1][0] === fence[1][0] && close[1].length >= fence[1].length && !close[2].trim()) break;
        codeLines.push(next);
      }
      const language = fence[2].trim().split(/\s+/)[0];
      const code = codeLines.join("\n");
      if (language.toLowerCase() === "mermaid") {
        fragment.appendChild(mermaidBlock(code));
        continue;
      }
      const block = makeEl("div", undefined, "lecture-code");
      if (language) block.appendChild(makeEl("span", language, "lecture-code-label"));
      const pre = makeEl("pre");
      pre.appendChild(makeEl("code", code));
      block.appendChild(pre);
      fragment.appendChild(block);
      continue;
    }

    const math = displayMathOpen(line);
    if (math) {
      const end = displayMathEnd(lines, index, math);
      if (end === -1) {
        const paragraph = makeEl("p", math.open);
        if (math.rest) {
          paragraph.append(" ");
          appendInline(paragraph, math.rest);
        }
        fragment.appendChild(paragraph);
      } else if (end === index) {
        fragment.appendChild(renderKatexNode(math.rest.slice(0, -math.close.length), true));
      } else {
        const tail = lines[end].trim().slice(0, -math.close.length);
        const mathLines = [math.rest, ...lines.slice(index + 1, end), tail];
        fragment.appendChild(renderKatexNode(mathLines.join("\n"), true));
      }
      index = end === -1 ? index + 1 : end + 1;
      continue;
    }

    // 3. Horizontal rule
    if (HR_RE.test(line)) {
      fragment.appendChild(makeEl("hr", undefined, "md-hr"));
      index += 1;
      continue;
    }

    // 4. Headings (# .. ######)
    const heading = line.match(HEADING_RE);
    if (heading) {
      const level = heading[1].length;
      const tag = level <= 3 ? "h4" : "h5";
      const h = makeEl(tag, undefined, "md-heading md-h" + Math.min(level, 5));
      appendInline(h, heading[2]);
      fragment.appendChild(h);
      index += 1;
      continue;
    }

    // 5. GFM Pipe Table
    if (isTableStart(lines, index)) {
      const headers = splitTableRow(lines[index]);
      const aligns = parseTableAlignments(lines[index + 1])!;
      index += 2;
      const rows: string[][] = [];
      while (index < lines.length && lines[index].trim() && lines[index].includes("|") && !FENCE_RE.test(lines[index])) {
        rows.push(splitTableRow(lines[index]));
        index += 1;
      }
      const wrap = makeEl("div", undefined, "md-table-wrap");
      const table = makeEl("table", undefined, "md-table");
      const thead = makeEl("thead");
      const trHead = makeEl("tr");
      headers.forEach((cell, cIdx) => {
        const th = makeEl("th");
        th.style.textAlign = aligns[cIdx] ?? "left";
        appendInline(th, cell);
        trHead.appendChild(th);
      });
      thead.appendChild(trHead);
      table.appendChild(thead);

      if (rows.length) {
        const tbody = makeEl("tbody");
        for (const row of rows) {
          const tr = makeEl("tr");
          for (let cIdx = 0; cIdx < headers.length; cIdx++) {
            const td = makeEl("td");
            td.style.textAlign = aligns[cIdx] ?? "left";
            appendInline(td, row[cIdx] ?? "");
            tr.appendChild(td);
          }
          tbody.appendChild(tr);
        }
        table.appendChild(tbody);
      }
      wrap.appendChild(table);
      fragment.appendChild(wrap);
      continue;
    }

    // 6. Blockquote & Obsidian/GitHub Callout
    if (QUOTE_RE.test(line)) {
      const quoteLines: string[] = [];
      while (index < lines.length && QUOTE_RE.test(lines[index])) {
        quoteLines.push(lines[index].match(QUOTE_RE)![1]);
        index += 1;
      }
      const firstLine = quoteLines[0]?.trim() ?? "";
      const calloutMatch = firstLine.match(/^\[!([a-zA-Z]+)\](?:[+-])?\s*(.*)$/);
      if (calloutMatch) {
        const kind = calloutMatch[1].toLowerCase();
        const meta = CALLOUT_META[kind] ?? { label: calloutMatch[1].toUpperCase(), tone: "callout-note" };
        const box = makeEl("aside", undefined, "md-callout " + meta.tone);
        const title = makeEl("div", undefined, "md-callout-title");
        appendInline(title, calloutMatch[2].trim() || meta.label);
        box.appendChild(title);
        const bodyMd = quoteLines.slice(1).join("\n").trim();
        if (bodyMd) {
          const body = makeEl("div", undefined, "md-callout-body");
          body.appendChild(renderMarkdown(bodyMd, options));
          box.appendChild(body);
        }
        fragment.appendChild(box);
      } else {
        const bq = makeEl("blockquote", undefined, "md-quote");
        bq.appendChild(renderMarkdown(quoteLines.join("\n"), options));
        fragment.appendChild(bq);
      }
      continue;
    }

    // 7. Nested Ordered / Unordered List
    if (LIST_RE.test(line)) {
      const { node, nextIndex } = buildNestedList(lines, index, options);
      fragment.appendChild(node);
      index = nextIndex;
      continue;
    }

    // 8. Paragraph
    const prose: string[] = [line.trim()];
    index += 1;
    while (index < lines.length && !isBlockStart(lines, index)) {
      prose.push(lines[index].trim());
      index += 1;
    }
    const p = makeEl("p");
    appendLinesWithBreaks(p, prose, preserveBreaks);
    fragment.appendChild(p);
  }

  return fragment;
}
