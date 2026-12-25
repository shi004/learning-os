import { App } from "@modelcontextprotocol/ext-apps/app-with-deps";
import { openLecture, operate, refresh } from "../controller";
import { call, canMessageChat, openExternalLink, safeExternalUrl, sendChatMessage } from "../host";
import { renderInlineMarkdown, renderMarkdown } from "../markdown";
import { buildDetourPrompt, chatBtn } from "../quote_dock";
import { toggleLectureFocus } from "../reading_preferences";
import { readingSession, scheduleSession, visibleSection } from "../session";
import { app, content, lectureKey, lectureState, runtime, sameLecture, scope, setStatus, studioActions } from "../state";
import type { LectureDetail, LectureKey, LectureSummary, RoadmapItem } from "../types";
import { btn, el, errorMessage, panel, pill, truncateVisual } from "../ui";
import { boolean, number, object, optional, string } from "zod/v4-mini";

let filePaneSupported = true;
const filePaneErrors = new Map<string, string>();
const sourceDrawerOpen = new Set<string>();
const collapsedLectureSubjects = new Set<string>();
const openQaByLecture = new Map<string, Set<string>>();

function hydrateMaskState(detail: LectureDetail): MaskState | undefined {
  const key = lectureKey(detail);
  const signature = lectureContentSignature(detail);
  let study = lectureMasks.get(key);
  if (!study) {
    const saved = readingSession.maskMode[key];
    if (saved) {
      study = {
        mode: saved.mode,
        signature,
        revealed: saved.signature === signature ? new Set(saved.revealed) : new Set(),
      };
      lectureMasks.set(key, study);
    }
  } else if (study.signature !== signature) {
    study.signature = signature;
    study.revealed.clear();
  }
  return study;
}

function persistMaskState(key: string, study: MaskState) {
  if (!study.mode) {
    delete readingSession.maskMode[key];
  } else {
    readingSession.maskMode[key] = {
      mode: study.mode,
      signature: study.signature,
      revealed: Array.from(study.revealed).sort((a, b) => a - b),
      updated_at: Date.now(),
    };
  }
  scheduleSession();
}

export async function loadLecture(lecture: LectureKey, revision = runtime.hostRevision) {
  lectureState.lectureSelection = lecture;
  if (!sameLecture(lectureState.lectureDetail, lecture)) lectureState.lectureDetail = undefined;
  const detail = await call<LectureDetail>("studio_get_lecture", {
    subject_id: lecture.subject_id, lecture_id: lecture.lecture_id,
  });
  if (runtime.hostRevision !== revision) return;
  lectureState.lectureDetail = detail;
  hydrateMaskState(detail);
}

/* ==================== SEP-1865 Host Lifecycle ==================== */

const filePaneResult = object({ isError: optional(boolean()), code: optional(number()), message: optional(string()) });

function openLectureFile(uri: string) {
  return operate(async () => {
    const request = {
      method: "com.google.antigravity/toggle-aux-pane",
      params: { tabType: "fileView", uri },
    } as unknown as Parameters<App["request"]>[0];
    let failure: { code?: number; message: string };
    try {
      const result = await app.request(request, filePaneResult, { timeout: 5000 });
      if (!result.isError) {
        filePaneErrors.delete(uri);
        return;
      }
      failure = { code: result.code, message: result.message ?? "请检查文件是否仍在原来的位置。" };
    } catch (error) {
      const code = error && typeof error === "object" && "code" in error ? Number(error.code) : undefined;
      failure = { code, message: errorMessage(error) };
    }
    if (failure.code === -32601 || /\b(?:method not found|unsupported method|unknown method|method (?:is )?not supported)\b/i.test(failure.message)) {
      filePaneSupported = false;
    }
    filePaneErrors.set(uri, "无法打开原文件。" + failure.message);
    setStatus("无法打开原文件。", "error");
  }, "正在打开原文件…");
}

function isTopic(lecture: LectureSummary) {
  return /^专题|\s专题(?=$|[\s：:、])/.test(lecture.title);
}

function lectureNumber(lecture: LectureSummary) {
  const pattern = /^([0-9]+(?:-[0-9]+)?)(?![0-9]|-[0-9])([A-Z][A-Z0-9]*)?(?=$|[\s:.\-]|[^\x00-\x7f])/i;
  return lecture.title.replace(/^专题\s*/, "").match(pattern) ?? lecture.lecture_id.match(pattern);
}

function numberingParent(parent: LectureSummary, child: LectureSummary) {
  const a = lectureNumber(parent), b = lectureNumber(child);
  const suffix = (a?.[2] ?? "").toUpperCase(), longer = (b?.[2] ?? "").toUpperCase();
  const base = (number: string) => number.split("-").map(Number).join("-");
  return Boolean(a && b && base(a[1]) === base(b[1]) && suffix !== longer && longer.startsWith(suffix));
}

function lectureTree(lectures: LectureSummary[], showSubjectBadge = false) {
  const list = el("nav", undefined, "lecture-list");
  list.setAttribute("aria-label", "讲义列表");
  const compareTitle = new Intl.Collator("zh-Hans", { numeric: true, sensitivity: "base" }).compare;
  const compare = (a: LectureSummary, b: LectureSummary) => {
    const topicDiff = Number(isTopic(a)) - Number(isTopic(b));
    if (topicDiff) return topicDiff;
    const left = lectureNumber(a), right = lectureNumber(b);
    const hasNumberDiff = Number(!left) - Number(!right);
    if (hasNumberDiff) return hasNumberDiff;
    if (left && right) {
      const [aMajor, aMinor = -1] = left[1].split("-").map(Number);
      const [bMajor, bMinor = -1] = right[1].split("-").map(Number);
      const numbering = aMajor - bMajor || aMinor - bMinor || compareTitle(left[2] ?? "", right[2] ?? "");
      if (numbering) return numbering;
    }
    return compareTitle(a.title, b.title) || compareTitle(a.subject_id, b.subject_id) ||
      compareTitle(a.lecture_id, b.lecture_id);
  };
  const ordered = [...lectures].sort(compare);
  const byKey = new Map(lectures.map((lecture) => [lectureKey(lecture), lecture]));
  const sources = new Map(ordered.map((lecture) => [lecture, new Set<LectureSummary>()]));
  for (const lecture of ordered) {
    for (const id of lecture.related_lecture_ids ?? []) {
      const related = byKey.get(lectureKey({ subject_id: lecture.subject_id, lecture_id: id }));
      if (!related || related === lecture) continue;
      if (isTopic(lecture) !== isTopic(related)) {
        const [topic, parent] = isTopic(lecture) ? [lecture, related] : [related, lecture];
        // An explicitly numbered topic child keeps its numbered hierarchy.
        const baseNumber = lectureNumber(parent);
        if (numberingParent(topic, parent) || (lecture === parent && (!baseNumber || baseNumber[2]))) {
          sources.get(parent)!.add(topic);
        } else sources.get(topic)!.add(parent);
      } else if (numberingParent(lecture, related)) sources.get(related)!.add(lecture);
      else if (numberingParent(related, lecture)) sources.get(lecture)!.add(related);
      else if (!lectureNumber(lecture) || !lectureNumber(related)) sources.get(lecture)!.add(related);
    }
  }
  const sourcesFor = (lecture: LectureSummary) => [...sources.get(lecture)!].sort(compare);
  const hierarchy = new Map<LectureSummary, LectureSummary>();
  const topicBranch = new Set<LectureSummary>();
  for (const lecture of ordered) {
    const links = sourcesFor(lecture);
    const numbered = ordered.filter((parent) => parent.subject_id === lecture.subject_id &&
      numberingParent(parent, lecture) && (isTopic(parent) === isTopic(lecture) || links.includes(parent)));
    const closestNumber = numbered.sort((a, b) => (lectureNumber(b)?.[0].length ?? 0) - (lectureNumber(a)?.[0].length ?? 0))[0];
    if (isTopic(lecture) || links.length > 1) topicBranch.add(lecture);
    const parent = isTopic(lecture)
      ? links.find(isTopic) ?? numbered.find(isTopic)
      : links.find(isTopic) ?? closestNumber ?? (links.length === 1 ? links[0] : undefined);
    if (!parent) continue;
    let ancestor: LectureSummary | undefined = parent;
    while (ancestor && ancestor !== lecture) ancestor = hierarchy.get(ancestor);
    if (!ancestor) hierarchy.set(lecture, parent);
  }

  const children = new Map<LectureSummary, LectureSummary[]>();
  const roots: LectureSummary[] = [];
  for (const lecture of ordered) {
    const parent = hierarchy.get(lecture);
    if (parent) children.set(parent, [...(children.get(parent) ?? []), lecture]);
    else roots.push(lecture);
  }
  function entry(lecture: LectureSummary, depth: number) {
    const card = el("button", undefined, "lecture-list-card" + (depth ? " lecture-list-child" : ""));
    if (depth) card.style.setProperty("--lecture-tree-depth", String(Math.min(depth, 4)));
    card.type = "button";
    card.disabled = runtime.busy;
    if (!lectureState.roadmapSubjectId && sameLecture(lectureState.lectureSelection, lecture)) {
      card.setAttribute("aria-current", "page");
    }
    card.addEventListener("click", () => void openLecture(lecture));
    card.append(el("strong", lecture.title));
    if (showSubjectBadge && !depth) card.append(el("span", lecture.subject_name, "muted"));
    const parents = topicBranch.has(lecture) ? sourcesFor(lecture) : [];
    if (parents.length) {
      const tags = el("div", undefined, "chip-wrap lecture-parent-tags");
      tags.setAttribute("aria-label", "来源讲义");
      for (const source of parents) {
        const tag = pill(lectureNumber(source)?.[0] ?? truncateVisual(source.title, 12));
        tag.title = source.title;
        tags.append(tag);
      }
      card.append(tags);
    }
    return card;
  }
  roots.sort((a, b) => Number(topicBranch.has(a)) - Number(topicBranch.has(b)) || compare(a, b));
  const pending = roots.reverse().map((lecture) => ({ lecture, depth: 0 }));
  while (pending.length) {
    const { lecture, depth } = pending.pop()!;
    list.append(entry(lecture, depth));
    for (const child of (children.get(lecture) ?? []).slice().reverse()) pending.push({ lecture: child, depth: depth + 1 });
  }
  return list;
}

function groupedLectureList(lectures: LectureSummary[]) {
  const container = el("div", undefined, "lecture-groups");
  const subjectOrder = new Map((runtime.state?.subjects ?? []).map((subject, idx) => [subject.subject_id, idx]));
  const bySubject = new Map<string, { subject_id: string; subject_name: string; items: LectureSummary[] }>();
  for (const lecture of lectures) {
    let bucket = bySubject.get(lecture.subject_id);
    if (!bucket) {
      bucket = { subject_id: lecture.subject_id, subject_name: lecture.subject_name, items: [] };
      bySubject.set(lecture.subject_id, bucket);
    }
    bucket.items.push(lecture);
  }
  const groups = Array.from(bySubject.values()).sort((a, b) => {
    const ia = subjectOrder.get(a.subject_id) ?? Number.MAX_SAFE_INTEGER;
    const ib = subjectOrder.get(b.subject_id) ?? Number.MAX_SAFE_INTEGER;
    return ia - ib || a.subject_id.localeCompare(b.subject_id);
  });
  for (const group of groups) {
    const details = el("details", undefined, "lecture-subject-group");
    details.dataset.subjectId = group.subject_id;
    details.open = !collapsedLectureSubjects.has(group.subject_id);
    details.addEventListener("toggle", () => {
      if (!details.isConnected) return;
      if (details.open) collapsedLectureSubjects.delete(group.subject_id);
      else collapsedLectureSubjects.add(group.subject_id);
    });
    const summary = el("summary", undefined, "lecture-subject-summary");
    summary.append(el("span", group.subject_name, "lecture-subject-title"), el("span", `${group.items.length} 讲`, "muted"));
    details.append(summary, lectureTree(group.items, false));
    container.append(details);
  }
  return container;
}

function lectureLibrary(lectures: LectureSummary[], detail?: LectureDetail) {
  const { section: library, head } = panel("课程讲义", "共 " + lectures.length + " 讲");
  library.classList.add("lecture-library");
  if (lectures.length) {
    library.append(scope().subject_id === null ? groupedLectureList(lectures) : lectureTree(lectures, false));
  } else {
    library.append(el("p", "当前范围暂无课程讲义。", "empty-note"));
  }
  const owner = scope().subject_id ?? lectureState.roadmapSubjectId ?? detail?.subject_id;
  const renumberLectures = owner ? lectures.filter((lecture) => lecture.subject_id === owner) : [];
  if (renumberLectures.length && canMessageChat()) {
    const lectureList = renumberLectures.map(({ lecture_id, title }) => ({ lecture_id, title }));
    const subjectTitle = runtime.state?.subjects.find((subject) => subject.subject_id === owner)?.title ?? renumberLectures[0].subject_name;
    const actionsWrap = el("div", undefined, "lecture-head-actions");
    const renumberPrompt = [
      "请帮我整理课程讲义编号。科目 ID 为 " + owner + "。",
      "现有讲义（lecture_id 和 title）",
      JSON.stringify(lectureList, null, 2),
      "请先用 rename_lectures 的 dry_run 核验，再给出旧编号与标题 → 新编号与标题的预览表，保留每篇讲义的 lecture_id。等我明确确认后，再调用 rename_lectures 一次性应用。",
    ].join("\n");
    const renumber = chatBtn("整理编号 ↗", renumberPrompt, true, "lecture-renumber");
    if (renumber) {
      renumber.title = "整理「" + subjectTitle + "」的讲义编号";
      actionsWrap.append(renumber);
    }
    if (renumberLectures.length >= 2) {
      const mergePrompt = [
        "请帮我盘点并整理该课程的多篇讲义，检查重叠内容并给出跨讲义去重合并方案。科目 ID 为 " + owner + "。",
        "现有讲义（lecture_id 和 title）",
        JSON.stringify(lectureList, null, 2),
        "请先用 get_lecture_note 读取各讲义正文，给出保留/合并方案预览表（明确增量小节、追问、附件、concept_ids 迁入与旧讲义是否含个人手写笔记 user_notes）。等我明确确认后，再执行 save_lecture_note 合并内容、delete_lectures(dry_run=true→确认→dry_run=false) 将多余旧讲义移入回收站并重定向双链、按需 rename_lectures 顺排编号，最后 sync_obsidian_vault。",
      ].join("\n");
      const merge = chatBtn("合并去重 ↗", mergePrompt, true, "lecture-merge");
      if (merge) {
        merge.title = "盘点并合并去重「" + subjectTitle + "」的多篇讲义";
        actionsWrap.append(merge);
      }
    }
    if (actionsWrap.childElementCount) head.append(actionsWrap);
  }
  const drawerKey = JSON.stringify(owner ?? null);
  const allRoadmaps = runtime.state?.roadmaps ?? [];
  const roadmaps = scope().subject_id === null ? allRoadmaps : allRoadmaps.filter((item) => item.subject_id === scope().subject_id);
  const sources = (runtime.state?.sources ?? []).filter((source) => scope().subject_id === null || scope().subject_id === source.subject_id);
  const drawer = el("details", undefined, "lecture-sources");
  drawer.open = sourceDrawerOpen.has(drawerKey) || Boolean(lectureState.roadmapSubjectId);
  drawer.addEventListener("toggle", () => {
    if (!drawer.isConnected) return;
    if (drawer.open) sourceDrawerOpen.add(drawerKey);
    else sourceDrawerOpen.delete(drawerKey);
  });
  drawer.append(el("summary", `参考资料库 (${roadmaps.length + sources.length} 份)`));
  for (const roadmap of roadmaps) {
    const label = scope().subject_id === null ? `${roadmap.subject_name} · 路线与必读清单` : "路线与必读清单";
    const item = btn(label, () => {
      lectureState.roadmapSubjectId = roadmap.subject_id;
      studioActions.render();
    }, "btn btn-sm lecture-roadmap-btn", runtime.busy);
    item.title = roadmap.title;
    if (lectureState.roadmapSubjectId === roadmap.subject_id) item.setAttribute("aria-current", "page");
    item.append(el("span", "路线", "muted"));
    drawer.append(item);
  }
  for (const source of sources) {
    const meta = source.source_type.toUpperCase() + (source.source_type === "pdf" ? ` · ${source.page_count} 页` : "");
    const row = el("div", undefined, "lecture-source-row");
    const file = btn(source.title, () => void openLectureFile(source.file_uri), "btn btn-sm lecture-source-file",
      runtime.busy || !filePaneSupported || !source.file_uri.startsWith("file://"));
    file.append(el("span", meta, "muted"));
    row.append(file);
    const extUrl = source.source_url ? safeExternalUrl(source.source_url) : null;
    if (extUrl) {
      const extBtn = btn("原址 ↗", () => void openExternalLink(extUrl), "btn btn-sm btn-ghost lecture-source-ext", runtime.busy);
      extBtn.title = extUrl;
      row.append(extBtn);
    }
    drawer.append(row);
    const notice = filePaneErrors.get(source.file_uri);
    if (notice) drawer.append(el("p", notice, "lecture-file-error"));
  }
  if (!roadmaps.length && !sources.length) drawer.append(el("p", "暂无路线清单或已归档资料。", "muted"));
  library.append(drawer);
  return library;
}

export function setStep(lecture: LectureKey, enabled: boolean, sectionId: string) {
  const key = lectureKey(lecture);
  const previous = readingSession.stepMode[key];
  const section_id = sectionId.startsWith("lec-sec-") ? sectionId : (previous?.section_id ?? "lec-sec-0");
  if (previous?.enabled === enabled && previous.section_id === section_id) return;
  readingSession.stepMode = { ...readingSession.stepMode, [key]: { enabled, section_id, updated_at: Date.now() } };
  scheduleSession();
}

function stepIndex(detail: LectureDetail) {
  const id = readingSession.stepMode[lectureKey(detail)]?.section_id;
  const index = Number(id?.slice("lec-sec-".length) ?? 0);
  return Math.max(0, Math.min(detail.sections.length - 1, Number.isInteger(index) ? index : 0));
}

function goToSection(detail: LectureDetail, section_id: string) {
  lectureState.jumpTarget = { lecture: detail, section_id, smooth: !readingSession.stepMode[lectureKey(detail)]?.enabled };
  studioActions.render();
}

function changeStep(detail: LectureDetail, index: number) {
  if (index >= 0 && index < detail.sections.length) goToSection(detail, "lec-sec-" + index);
}

document.addEventListener("keydown", (event) => {
  if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
  if (event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
      (event.target instanceof Element && event.target.closest(
        "input, textarea, select, [contenteditable], [role=slider], button, summary, a, [role=button], [tabindex]",
      ))) return;
  if (runtime.busy || scope().view !== "lectures" || !lectureState.lectureDetail || !readingSession.stepMode[lectureKey(lectureState.lectureDetail)]?.enabled) return;
  event.preventDefault();
  changeStep(lectureState.lectureDetail, stepIndex(lectureState.lectureDetail) + (event.key === "ArrowRight" ? 1 : -1));
});

type MaskMode = "" | "word" | "sentence";
type MaskState = { mode: MaskMode; signature: number; revealed: Set<number> };
const lectureMasks = new Map<string, MaskState>();

function lectureContentSignature(detail: LectureDetail) {
  const content = JSON.stringify([detail.sections, detail.qa_entries]);
  let hash = 2166136261;
  for (let i = 0; i < content.length; i++) hash = Math.imul(hash ^ content.charCodeAt(i), 16777619);
  return hash;
}

function rangeLines(range: Range) {
  const fragment = range.cloneContents();
  for (const br of fragment.querySelectorAll("br")) br.replaceWith("\n");
  return (fragment.textContent ?? "").split("\n");
}

function isPromptLabel(label: Element) {
  const block = label.closest(".md-li-body, .md-callout-title, p, td, th, blockquote, h1, h2, h3, h4, h5, h6");
  if (!block) return false;
  const before = document.createRange();
  before.setStart(block, 0);
  before.setEndBefore(label);
  if (rangeLines(before).at(-1)?.trim()) return false;
  const after = document.createRange();
  after.setStartAfter(label);
  after.setEnd(block, block.childNodes.length);
  return /[:：]\s*$/.test(label.textContent ?? "") || /^\s*[:：]/.test(rangeLines(after)[0]);
}

function sentenceDelimiter(line: Node[]) {
  const textNodes: Text[] = [];
  for (const element of line) {
    if (element instanceof Text) textNodes.push(element);
    else {
      const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
      while (walker.nextNode()) textNodes.push(walker.currentNode as Text);
    }
  }
  const text = textNodes.map((node) => node.data).join("");
  let position = 0;
  let prose: { node: Text; offset: number; label?: Element } | undefined;
  for (const node of textNodes) {
    const parent = node.parentElement;
    const excluded = parent?.closest("pre, a, .katex");
    const code = parent?.closest("code");
    const leading = parent?.closest("strong, code");
    for (const match of node.data.matchAll(/[:：]/g)) {
      if (excluded) break;
      const index = position + match.index;
      if (text.slice(index + 1, index + 3) === "//" ||
          (/\d/.test(text[index - 1] ?? "") && /\d/.test(text[index + 1] ?? ""))) continue;
      if (leading && (!code || code === leading)) {
        const after = document.createRange();
        after.setStart(node, match.index + 1);
        after.setEnd(leading, leading.childNodes.length);
        if (!after.toString().trim() && isPromptLabel(leading)) return { node, offset: match.index + 1, label: leading };
      }
      if (!code && !prose) prose = { node, offset: match.index + 1 };
    }
    position += node.length;
  }
  return prose;
}

function sentenceStart(body: Element, parent: Element, after: ChildNode | null): ChildNode | null {
  // Lift the boundary out of inline formatting so wrapping the answer cannot style the prompt or its following text.
  while (parent !== body) {
    if (!after) after = parent.nextSibling;
    else if (after === parent.firstChild) after = parent;
    else {
      const tail = parent.cloneNode(false) as Element;
      while (after) {
        const next: ChildNode | null = after.nextSibling;
        tail.append(after);
        after = next;
      }
      parent.after(tail);
      after = tail;
    }
    parent = parent.parentElement!;
  }
  return after;
}

function maskLecture(article: HTMLElement, study: MaskState, all: HTMLButtonElement, key: string) {
  const masks: HTMLElement[] = [];
  const sync = (persist = false) => {
    masks.forEach((mask, index) => {
      const revealed = study.revealed.has(index);
      mask.classList.toggle("is-masked", !revealed);
      mask.setAttribute("aria-pressed", String(revealed));
      mask.setAttribute("aria-label", revealed ? "重新遮住答案" : "显示答案");
      const contents = mask.firstElementChild as HTMLElement;
      contents.inert = !revealed;
    });
    all.textContent = masks.length && masks.every((_, index) => study.revealed.has(index)) ? "全遮" : "全显";
    all.disabled = runtime.busy || !masks.length;
    if (persist) persistMaskState(key, study);
  };
  function mask(nodes: Range, block = false) {
    if (!nodes.toString().trim()) return;
    const tag = block ? "div" : "span";
    const wrapper: HTMLElement = el(tag, undefined, "study-mask" + (block ? " study-mask-block" : ""));
    const contents = el(tag, undefined, "study-mask-content");
    contents.append(nodes.extractContents());
    wrapper.append(contents);
    nodes.insertNode(wrapper);
    wrapper.tabIndex = 0;
    wrapper.setAttribute("role", "button");
    const index = masks.push(wrapper) - 1;
    function toggle(event: Event) {
      event.preventDefault();
      event.stopPropagation();
      if (study.revealed.has(index)) study.revealed.delete(index);
      else study.revealed.add(index);
      sync(true);
    }
    wrapper.addEventListener("click", toggle);
    wrapper.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") toggle(event);
    });
  }
  if (study.mode === "word") {
    const selector = "mark, strong, code, .katex";
    const labels = new Set(Array.from(article.querySelectorAll(".lecture-prose strong")).filter(isPromptLabel));
    const labelAncestors = new Set<Element>();
    const promptPunctuation = new Set<Text>();
    for (const label of labels) {
      for (let parent = label.parentElement; parent && parent !== article; parent = parent.parentElement) labelAncestors.add(parent);
      const next = label.nextSibling;
      if (next instanceof Text && label.parentElement?.closest(selector) && !/[:：]\s*$/.test(label.textContent ?? "")) {
        const colon = next.data.match(/^\s*[:：]/)?.[0];
        if (colon) {
          if (colon.length < next.length) next.splitText(colon.length);
          promptPunctuation.add(next);
        }
      }
    }
    function visit(parent: Element, inherited = false) {
      let run: ChildNode[] = [];
      function finishRun() {
        if (!run.length) return;
        const range = document.createRange();
        range.setStartBefore(run[0]);
        range.setEndAfter(run.at(-1)!);
        mask(range);
        run = [];
      }
      for (const child of Array.from(parent.childNodes)) {
        if ((child instanceof Text && promptPunctuation.has(child)) ||
            (child instanceof Element && (labels.has(child) || child.matches("br, pre, .katex-display")))) finishRun();
        else if (child instanceof Element && labelAncestors.has(child)) {
          finishRun();
          visit(child, inherited || child.matches(selector));
        } else if (inherited) run.push(child);
        else if (child instanceof Element) {
          if (child.matches(selector)) {
            run.push(child);
            finishRun();
          } else visit(child);
        }
      }
      finishRun();
    }
    for (const prose of article.querySelectorAll(".lecture-prose")) visit(prose);
  } else if (study.mode === "sentence") {
    for (const body of article.querySelectorAll(".lecture-prose li > .md-li-body")) {
      if (body.closest("td:not(:first-child), .study-mask-content")) continue;
      let hasDelimiter = false;
      let line: Node[] = [];
      for (const boundary of [...Array.from(body.childNodes), null]) {
        if (boundary && !(boundary instanceof HTMLBRElement)) {
          line.push(boundary);
          continue;
        }
        const delimiter = sentenceDelimiter(line);
        line = [];
        if (!delimiter) continue;
        hasDelimiter = true;
        const { node, offset, label } = delimiter;
        const range = document.createRange();
        range.setStart(node, offset);
        if (boundary) range.setEndBefore(boundary);
        else range.setEnd(body, body.childNodes.length);
        if (!range.toString().trim()) continue;
        const after = label ? label.nextSibling : (offset === node.length ? node.nextSibling : node.splitText(offset));
        const start = sentenceStart(body, (label ?? node).parentElement!, after);
        if (!start) continue;
        range.setStartBefore(start);
        if (boundary) range.setEndBefore(boundary);
        else range.setEnd(body, body.childNodes.length);
        mask(range);
      }
      if (hasDelimiter && body.nextSibling) {
        const range = document.createRange();
        range.setStartAfter(body);
        range.setEnd(body.parentNode!, body.parentNode!.childNodes.length);
        mask(range, true);
      }
    }
    for (const cell of article.querySelectorAll(".lecture-prose tr > td:not(:first-child)")) {
      const range = document.createRange();
      range.selectNodeContents(cell);
      mask(range);
    }
  }
  all.addEventListener("click", () => {
    if (masks.every((_, index) => study.revealed.has(index))) study.revealed.clear();
    else masks.forEach((_, index) => study.revealed.add(index));
    sync(true);
  });
  sync(false);
}

function renderRoadmapReader(roadmap: RoadmapItem, hasLectures: boolean) {
  const reader = el("article", undefined, "panel lecture-reader");
  const article = el("div", undefined, "lecture-article lecture-roadmap-article");
  const header = el("header", undefined, "lecture-header");
  const titleRow = el("div", undefined, "lecture-title-row");
  titleRow.append(el("h2", roadmap.title, "lecture-title"), pill(roadmap.subject_name, "state-learning"));
  header.append(titleRow);

  const actions = el("div", undefined, "action-row lecture-actions");
  if (hasLectures) {
    actions.append(btn("← 返回讲义", () => {
      lectureState.roadmapSubjectId = undefined;
      studioActions.render();
    }, "btn btn-sm", runtime.busy));
  }
  if (filePaneSupported && roadmap.file_uri.startsWith("file://")) {
    actions.append(btn("打开原文件", () => void openLectureFile(roadmap.file_uri), "btn btn-sm", runtime.busy));
  }
  if (actions.childElementCount) header.append(actions);
  const fileError = filePaneErrors.get(roadmap.file_uri);
  if (fileError) header.append(el("p", fileError, "lecture-file-error"));
  article.append(header);

  const prose = el("div", undefined, "lecture-copy lecture-prose md-rich");
  prose.append(renderMarkdown(roadmap.content));
  article.append(prose);
  if (roadmap.truncated) {
    article.append(el("p", "路线清单较长已截断预览，可点击「打开原文件」查看完整内容。", "muted"));
  }
  reader.append(article);
  return reader;
}

export function renderLectures(lectures: LectureSummary[]) {
  const allRoadmaps = runtime.state?.roadmaps ?? [];
  const activeRoadmap = lectureState.roadmapSubjectId
    ? allRoadmaps.find((item) => item.subject_id === lectureState.roadmapSubjectId)
    : undefined;
  if (!lectures.length && !activeRoadmap) {
    return lectureLibrary(lectures);
  }
  const detail = !activeRoadmap && lectureState.lectureDetail && sameLecture(lectureState.lectureDetail, lectureState.lectureSelection)
    ? lectureState.lectureDetail : undefined;
  const collapsed = lectureState.lectureSidebarCollapsed && Boolean(detail || activeRoadmap);
  const stage = el("div", undefined, "lecture-stage");

  if (activeRoadmap) {
    const bar = el("div", undefined, "lecture-sticky-bar");
    bar.setAttribute("role", "region");
    bar.setAttribute("aria-label", "路线清单阅读控制栏");
    const dirBtn = btn(
      collapsed ? "☰ 展开目录 (" + lectures.length + ")" : "☰ 收起目录",
      toggleLectureFocus,
      "btn btn-sm" + (collapsed ? "" : " btn-ghost"),
    );
    dirBtn.setAttribute("aria-pressed", String(collapsed));
    const barTitle = el("span", activeRoadmap.title, "lecture-sticky-title");
    barTitle.title = activeRoadmap.title;
    const barRight = el("div", undefined, "lecture-sticky-right");
    const topBtn = btn("↑ 顶部", () => {
      window.scrollTo({ top: 0, behavior: "smooth" });
    }, "btn btn-ghost btn-sm");
    topBtn.title = "回到页面顶部";
    barRight.append(topBtn);
    bar.append(dirBtn, barTitle, barRight);
    stage.append(bar);

    const layout = el("div", undefined, "lecture-layout" + (collapsed ? " is-focused" : ""));
    if (!collapsed) layout.append(lectureLibrary(lectures, detail));
    layout.append(renderRoadmapReader(activeRoadmap, lectures.length > 0));
    stage.append(layout);
    return stage;
  }
  const step = detail && readingSession.stepMode[lectureKey(detail)];
  const stepping = Boolean(step?.enabled && detail?.sections.length);
  const currentStep = detail ? stepIndex(detail) : 0;
  const extra = stepping && lectureState.stepExtra && sameLecture(detail, lectureState.stepExtra.lecture) ? lectureState.stepExtra.section_id : undefined;
  const study = detail ? hydrateMaskState(detail) : undefined;
  let allMasks: HTMLButtonElement | undefined;

  // Precompute jumpable sections so both the sticky bar dropdown and top outline share targets
  const tocItems: { id: string; label: string }[] = detail
    ? [
        ...detail.sections.map((sec, i) => ({ id: "lec-sec-" + i, label: sec.heading })),
        ...(detail.qa_entries.length ? [{ id: "lec-qa", label: "追问深挖 (" + detail.qa_entries.length + ")" }] : []),
        ...(detail.demos.length ? [{ id: "lec-demos", label: "离线演示 (" + detail.demos.length + ")" }] : []),
      ]
    : [];

  // Sticky floating bar across the lecture workspace (fixed toggle position while scrolling)
  if (detail) {
    const bar = el("div", undefined, "lecture-sticky-bar");
    bar.setAttribute("role", "region");
    bar.setAttribute("aria-label", "讲义阅读控制栏");

    const dirBtn = btn(
      collapsed ? "☰ 展开目录 (" + lectures.length + ")" : "☰ 收起目录",
      toggleLectureFocus,
      "btn btn-sm" + (collapsed ? "" : " btn-ghost"),
    );
    dirBtn.setAttribute("aria-pressed", String(collapsed));

    const barTitle = el("span", detail.title, "lecture-sticky-title");
    barTitle.title = detail.title;

    const barRight = el("div", undefined, "lecture-sticky-right");
    const readControls = el("div", undefined, "lecture-read-controls");
    const stepToggle = btn("分步", () => {
      const selectedId = step?.section_id ?? visibleSection()?.id ?? "lec-sec-0";
      const id = selectedId.startsWith("lec-sec-") ? selectedId : "lec-sec-0";
      setStep(detail, !stepping, id);
      lectureState.stepExtra = undefined;
      lectureState.jumpTarget = { lecture: detail, section_id: id };
      studioActions.render();
    }, "btn btn-ghost btn-sm", runtime.busy || !detail.sections.length);
    stepToggle.setAttribute("aria-pressed", String(stepping));
    readControls.append(stepToggle);
    const maskMode = el("select", undefined, "lecture-jump-select lecture-mask-select");
    maskMode.setAttribute("aria-label", "遮罩自测");
    maskMode.append(new Option("遮罩", ""), new Option("词", "word"), new Option("句", "sentence"));
    maskMode.value = study?.mode ?? "";
    maskMode.disabled = runtime.busy;
    maskMode.addEventListener("change", () => {
      const key = lectureKey(detail);
      const nextStudy: MaskState = {
        mode: maskMode.value as MaskMode,
        signature: study?.signature ?? lectureContentSignature(detail),
        revealed: new Set(),
      };
      lectureMasks.set(key, nextStudy);
      persistMaskState(key, nextStudy);
      studioActions.render();
      content.querySelector<HTMLSelectElement>(".lecture-mask-select")?.focus({ preventScroll: true });
    });
    readControls.append(maskMode);
    if (study?.mode) {
      allMasks = el("button", "全显", "btn btn-ghost btn-sm");
      allMasks.type = "button";
      readControls.append(allMasks);
    }
    barRight.append(readControls);
    if (tocItems.length >= 2) {
      const jump = el("select", undefined, "lecture-jump-select");
      jump.setAttribute("aria-label", "章节快速跳转");
      jump.append(new Option("跳到章节…", ""));
      for (const item of tocItems) {
        jump.append(new Option(truncateVisual(item.label, 22), item.id));
      }
      jump.addEventListener("change", () => {
        if (jump.value) goToSection(detail, jump.value);
        jump.value = "";
      });
      barRight.append(jump);
    }
    const topBtn = btn("↑ 顶部", () => {
      window.scrollTo({ top: 0, behavior: "smooth" });
    }, "btn btn-ghost btn-sm");
    topBtn.title = "回到页面顶部";
    barRight.append(topBtn);

    bar.append(dirBtn, barTitle, barRight);
    stage.append(bar);
  }

  const layout = el("div", undefined, "lecture-layout" + (collapsed ? " is-focused" : ""));

  if (!collapsed) layout.append(lectureLibrary(lectures, detail));

  if (!detail) {
    stage.append(layout);
    return stage;
  }

  const reader = el("article", undefined, "panel lecture-reader");
  const article = el("div", undefined, "lecture-article");
  article.dataset.quotable = "true";
  article.dataset.quoteSource = "课程讲义《" + detail.title + "》（subject_id=" + detail.subject_id + ", lecture_id=" + detail.lecture_id + ", path=" + detail.vault_relative_path + "）";

  const header = el("header", undefined, "lecture-header");
  header.id = "lec-header";
  const titleRow = el("div", undefined, "lecture-title-row");
  const titleEl = el("h2", undefined, "lecture-title");
  titleEl.append(renderInlineMarkdown(detail.title, true));
  titleRow.append(titleEl);
  header.append(titleRow);

  if (detail.concepts.length) {
    const concepts = el("div", undefined, "chip-wrap");
    concepts.setAttribute("aria-label", "关联概念卡");
    for (const concept of detail.concepts) {
      concepts.append(btn(concept.title, () => {
        const current = scope().subject_id;
        const visible = current === null || runtime.state?.dag.nodes.some((node) => node.concept_id === concept.concept_id);
        void refresh({ subject_id: visible ? current : concept.subject_id, view: "dag" }, { concept: concept.concept_id });
      }, "btn btn-sm lecture-concept state-" + concept.mastery_state, runtime.busy));
    }
    header.append(concepts);
  }

  if (detail.related_lectures?.length) {
    const related = el("nav", undefined, "chip-wrap lecture-related");
    related.setAttribute("aria-label", "关联讲义");
    related.append(el("span", "关联讲义", "lecture-related-label"));
    for (const lecture of detail.related_lectures) {
      related.append(btn(lecture.title, () => void openLecture(lecture), "btn btn-sm lecture-jump-pill", runtime.busy));
    }
    header.append(related);
  }

  const actions = el("div", undefined, "action-row lecture-actions");
  if (filePaneSupported && detail.file_uri.startsWith("file://")) {
    actions.append(btn("侧边栏打开原文件", () => void openLectureFile(detail.file_uri), "btn btn-sm", runtime.busy));
  }
  const discussion = chatBtn("发到对话继续深挖 ↗",
    "请依据课程讲义《" + detail.title + "》（" + detail.vault_relative_path + "）和我继续深挖其中的概念。");
  if (discussion) actions.append(discussion);
  if (actions.childElementCount) header.append(actions);
  const fileError = filePaneErrors.get(detail.file_uri);
  if (fileError) header.append(el("p", fileError, "lecture-file-error"));
  article.append(header);

  let tocNav: HTMLElement | undefined;
  if (tocItems.length >= 2) {
    tocNav = el("nav", undefined, "lecture-toc");
    tocNav.setAttribute("aria-label", "本讲大纲");
    tocNav.append(el("span", "本讲大纲", "lecture-toc-label"));
    article.append(tocNav);
  }

  detail.sections.forEach((section, idx) => {
    const entry = el("section", undefined, "lecture-copy lecture-section md-rich");
    entry.id = "lec-sec-" + idx;
    entry.hidden = stepping && idx !== currentStep;
    entry.dataset.quoteSection = section.heading;
    const secHead = el("div", undefined, "lecture-section-head");
    const h3 = el("h3", undefined, "lecture-section-title");
    h3.append(renderInlineMarkdown(section.heading));
    secHead.append(h3);
    if (canMessageChat()) {
      const askSection = btn(
        "问这节 ↗",
        () => void sendChatMessage(
          buildDetourPrompt({
            source: "课程讲义《" + detail.title + "》（subject_id=" + detail.subject_id + ", lecture_id=" + detail.lecture_id + ", path=" + detail.vault_relative_path + "）",
            section: section.heading,
          }),
          "已按挂起主线流程将本节发送到对话窗口。",
        ),
        "btn btn-ghost btn-sm lecture-section-ask",
        runtime.busy,
      );
      askSection.title = "挂起主线，针对这一小节向导师提问";
      secHead.append(askSection);
    }
    const prose = el("div", undefined, "lecture-prose");
    prose.append(renderMarkdown(section.body));
    entry.append(secHead, prose);
    article.append(entry);
  });

  if (stepping) {
    const navigation = el("nav", undefined, "lecture-step-nav");
    navigation.setAttribute("aria-label", "分步阅读进度");
    const progress = el("div", undefined, "lecture-step-progress");
    const total = detail.sections.length;
    const position = `${currentStep + 1}/${total}`;
    progress.append(el("span", position));
    const track = el("progress");
    track.max = total;
    track.value = currentStep + 1;
    track.setAttribute("aria-label", "当前进度 " + position);
    progress.append(track);
    navigation.append(
      btn("← 上一节", () => changeStep(detail, currentStep - 1), "btn btn-sm", currentStep === 0 || runtime.busy),
      progress,
      btn("下一节 →", () => changeStep(detail, currentStep + 1), "btn btn-sm", currentStep === total - 1 || runtime.busy),
    );
    article.append(navigation);
  }

  for (const image of detail.images) {
    const figure = el("figure", undefined, "lecture-figure");
    figure.hidden = stepping;
    if (image.data_url && /^data:image\/(?:png|jpeg|webp|svg\+xml|gif);base64,[a-z\d+/]+=*$/i.test(image.data_url)) {
      const img = el("img");
      img.alt = image.caption;
      img.loading = "lazy";
      img.src = image.data_url;
      figure.append(img);
    } else {
      figure.append(el("p", image.too_large ? "图片较大，请在原文件中查看。" : "图片文件不可用。", "muted"));
    }
    if (image.caption) figure.append(el("figcaption", image.caption, "muted"));
    article.append(figure);
  }

  if (detail.qa_entries.length) {
    const questions = el("section", undefined, "lecture-copy lecture-section md-rich");
    questions.id = "lec-qa";
    questions.hidden = stepping && extra !== questions.id;
    questions.dataset.quoteSection = "追问深挖";
    questions.append(el("h3", "追问深挖", "lecture-section-title"));
    const qaKey = lectureKey(detail);
    let openSet = openQaByLecture.get(qaKey);
    if (!openSet) {
      openSet = new Set();
      openQaByLecture.set(qaKey, openSet);
    }
    detail.qa_entries.forEach((entry, idx) => {
      const disclosure = el("details", undefined, "lecture-qa");
      const entryId = `${idx}:${entry.question}`;
      disclosure.open = openSet!.has(entryId);
      disclosure.addEventListener("toggle", () => {
        if (disclosure.open) openSet!.add(entryId);
        else openSet!.delete(entryId);
      });
      const summary = el("summary");
      summary.append(renderInlineMarkdown(entry.question));
      const answer = el("div", undefined, "lecture-copy lecture-qa-answer lecture-prose md-rich");
      answer.append(renderMarkdown(entry.answer));
      disclosure.append(summary, answer);
      questions.append(disclosure);
    });
    article.append(questions);
  }

  if (detail.demos.length) {
    const demos = el("section", undefined, "lecture-copy lecture-section md-rich");
    demos.id = "lec-demos";
    demos.hidden = stepping && extra !== demos.id;
    demos.dataset.quoteSection = "离线交互演示";
    demos.append(el("h3", "离线交互演示", "lecture-section-title"));
    for (const demo of detail.demos) {
      const card = el("div", undefined, "lecture-demo");
      const head = el("div", undefined, "lecture-demo-head");
      head.append(el("h4", demo.title || demo.vault_relative_path.split("/").at(-1)), pill("离线 HTML 交互", "state-learning"));
      card.append(head);
      if (demo.note) card.append(el("p", demo.note, "muted"));
      card.append(el("code", demo.vault_relative_path, "lecture-demo-path"));
      if (!demo.exists) card.append(el("p", "演示文件不可用。", "muted"));
      else {
        const replay = chatBtn("在对话中重播此交互演示 ↗",
          "请重播《" + detail.title + "》中的离线演示（" + demo.vault_relative_path + "）。");
        if (replay) card.append(replay);
      }
      demos.append(card);
    }
    article.append(demos);
  }

  if (tocNav) {
    const chips = el("div", undefined, "lecture-toc-chips");
    for (const item of tocItems) {
      const chip = btn(truncateVisual(item.label, 24), () => {
        goToSection(detail, item.id);
      }, "lecture-toc-chip");
      chip.title = item.label;
      chips.append(chip);
    }
    tocNav.append(chips);
  }

  if (study && allMasks) maskLecture(article, study, allMasks, lectureKey(detail));
  reader.append(article);
  layout.append(reader);
  stage.append(layout);
  return stage;
}
