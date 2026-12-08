import { openLecture, operate } from "./controller";
import { canMessageChat, postChatMessage, sendChatMessage } from "./host";
import { scheduleSession } from "./session";
import { lectureState, root, runtime, sameLecture, scope, setStatus, studioActions } from "./state";
import type { QuoteAnchor, QuoteContext, QuoteDraftItem } from "./types";
import { btn, el, truncateVisual } from "./ui";

export function buildDetourPrompt(args: { source: string; section?: string; quote?: string; note?: string }) {
  const lines = ["【Studio 阅读追问 · 挂起主线】", "来源：" + args.source];
  if (args.section) lines.push("所在小节：" + args.section);
  if (args.quote) {
    lines.push("引用片段：");
    for (const line of args.quote.split("\n")) lines.push("> " + line);
  }
  if (args.note) lines.push("", "我的疑问：" + args.note);
  lines.push(
    "",
    "请先挂起当前主线进度（进入临时下钻），针对以上内容给我做针对性拆解与通俗举例；等我确认听懂后，再按四级分流原则决定沉淀回本讲义或单开独立讲义，最后带我回到主线。",
  );
  return lines.join("\n");
}

function buildMultiDetourPrompt(items: QuoteDraftItem[]) {
  if (items.length === 1) {
    const only = items[0];
    return buildDetourPrompt({ ...only, note: only.note.trim() });
  }
  const lines = [`【Studio 批量阅读追问 · 挂起主线】（共 ${items.length} 条）`];
  items.forEach((item, index) => {
    lines.push("", `### 追问 ${index + 1}`, "来源：" + item.source);
    if (item.section) lines.push("所在小节：" + item.section);
    if (item.quote) {
      lines.push("引用片段：");
      for (const line of item.quote.split("\n")) lines.push("> " + line);
    }
    const note = item.note.trim();
    if (note) lines.push("我的疑问：" + note);
  });
  lines.push(
    "",
    "请先挂起当前主线进度（进入临时下钻），按编号逐条针对以上内容给我做针对性拆解与通俗举例；等我确认听懂后，再按四级分流原则决定沉淀回本讲义或单开独立讲义，最后带我回到主线。",
  );
  return lines.join("\n");
}

export function chatBtn(label: string, message: string, small = true, extraClass = "") {
  if (!canMessageChat()) return undefined;
  const cls = (small ? "btn btn-chat btn-sm" : "btn btn-chat") + (extraClass ? " " + extraClass : "");
  return btn(label, () => void sendChatMessage(message), cls, runtime.busy);
}
export const MAX_QUOTE_DRAFTS = 12;
let activeQuote: QuoteContext | undefined;

export const draftState = {
  quoteDrafts: [] as QuoteDraftItem[],
  activeQuoteDraftId: null as string | null,
  quoteDockCollapsed: false,
};
let quoteDraftSeq = 0;

function activeQuoteDraft(): QuoteDraftItem | undefined {
  if (!draftState.quoteDrafts.length) return undefined;
  return draftState.quoteDrafts.find((item) => item.id === draftState.activeQuoteDraftId) ?? draftState.quoteDrafts[draftState.quoteDrafts.length - 1];
}

const quotePopover = el("div", undefined, "quote-popover");
quotePopover.hidden = true;
quotePopover.setAttribute("role", "dialog");
quotePopover.setAttribute("aria-label", "引用选中内容向导师追问");

const quoteBar = el("div", undefined, "quote-popover-bar");

const quoteDirectBtn = btn("💬 引用追问 ↗", () => {
  if (!activeQuote) return;
  const ctx = activeQuote;
  hideQuotePopover(true);
  void sendChatMessage(buildDetourPrompt(ctx), "已按挂起主线流程发送引用片段到对话窗口。");
}, "btn btn-primary btn-sm");

const quoteNoteBtn = btn("✎ 补充疑问", () => {
  if (!activeQuote) return;
  if (draftState.quoteDrafts.length >= MAX_QUOTE_DRAFTS) {
    hideQuotePopover(true);
    draftState.quoteDockCollapsed = false;
    renderQuoteDock();
    setStatus(`最多同时暂存 ${MAX_QUOTE_DRAFTS} 条追问草稿，请先发送或删除旧条。`, "error");
    return;
  }
  const item: QuoteDraftItem = {
    ...activeQuote,
    id: `qd-${Date.now()}-${++quoteDraftSeq}`,
    note: "",
  };
  draftState.quoteDrafts = [...draftState.quoteDrafts, item];
  draftState.activeQuoteDraftId = item.id;
  draftState.quoteDockCollapsed = false;
  hideQuotePopover(true);
  renderQuoteDock();
  scheduleSession();
  quoteInput.focus({ preventScroll: true });
}, "btn btn-ghost btn-sm");

quoteBar.append(quoteDirectBtn, quoteNoteBtn);
quotePopover.append(quoteBar);
document.body.append(quotePopover);
quotePopover.addEventListener("mousedown", (event) => event.preventDefault());

const quoteDock = el("aside", undefined, "quote-dock");
quoteDock.setAttribute("aria-label", "追问草稿");
quoteDock.hidden = true;
const quoteTabs = el("div", undefined, "quote-dock-tabs");
quoteTabs.setAttribute("role", "tablist");
quoteTabs.setAttribute("aria-label", "已暂存的追问草稿");
const quotePreview = el("blockquote", undefined, "quote-dock-preview");
const quoteSection = el("span", undefined, "quote-dock-section");
const quoteForm = el("div", undefined, "quote-dock-form");
const quoteInput = el("textarea", undefined, "quote-dock-input");
quoteInput.rows = 2;
quoteInput.maxLength = 2000;
quoteInput.placeholder = "补充你的具体疑问…";
quoteInput.setAttribute("aria-label", "补充你的具体疑问");
const quoteSendBtn = btn("发送 ↗", sendQuoteDraft, "btn btn-primary btn-sm");
const quoteSendAllBtn = btn("全部合并发送 ↗", sendAllQuoteDrafts, "btn btn-primary btn-sm");
const quoteToggle = btn("收起", () => {
  if (!draftState.quoteDrafts.length) return;
  draftState.quoteDockCollapsed = !draftState.quoteDockCollapsed;
  renderQuoteDock();
  scheduleSession();
}, "btn btn-ghost btn-sm");
const quoteDiscard = btn("✕", () => {
  const current = activeQuoteDraft();
  if (!current) return;
  const idx = draftState.quoteDrafts.findIndex((item) => item.id === current.id);
  draftState.quoteDrafts = draftState.quoteDrafts.filter((item) => item.id !== current.id);
  draftState.activeQuoteDraftId = draftState.quoteDrafts[Math.min(idx, draftState.quoteDrafts.length - 1)]?.id ?? null;
  if (!draftState.quoteDrafts.length) draftState.quoteDockCollapsed = false;
  renderQuoteDock();
  scheduleSession();
}, "btn btn-ghost btn-sm");
quoteDiscard.setAttribute("aria-label", "删除当前追问草稿");
const quoteLocate = btn("定位原文", () => {
  const current = activeQuoteDraft();
  if (!current?.anchor) return;
  const anchor = current.anchor;
  const jump = { lecture: anchor.lecture, section_id: anchor.section_id, quote: anchor, smooth: true };
  if (scope().view === "lectures" && sameLecture(lectureState.lectureDetail, anchor.lecture)) {
    lectureState.jumpTarget = jump;
    studioActions.render();
  } else void openLecture(anchor.lecture, jump);
}, "btn btn-sm");
const quoteDockHead = el("div", undefined, "quote-dock-head");
quoteDockHead.append(quoteSection, quoteToggle, quoteDiscard);
const quoteActions = el("div", undefined, "quote-dock-actions");
quoteActions.append(quoteLocate, quoteSendBtn, quoteSendAllBtn);
quoteForm.append(quoteInput, quoteActions);
quoteDock.append(quoteDockHead, quoteTabs, quotePreview, quoteForm);
document.body.append(quoteDock);
export const quoteResize = new ResizeObserver(() => {
  root.style.setProperty("--quote-clearance", quoteDock.hidden || draftState.quoteDockCollapsed ? "0px" : quoteDock.offsetHeight + 22 + "px");
});
quoteResize.observe(quoteDock);

export function renderQuoteDock() {
  const current = activeQuoteDraft();
  quoteDock.hidden = !current;
  if (!current) {
    quoteInput.value = "";
    quoteTabs.replaceChildren();
    quoteTabs.hidden = true;
    return;
  }
  draftState.activeQuoteDraftId = current.id;
  const total = draftState.quoteDrafts.length;
  const multi = total > 1;
  const activeIdx = draftState.quoteDrafts.findIndex((item) => item.id === current.id);
  const collapsed = draftState.quoteDockCollapsed;
  quoteDock.classList.toggle("is-collapsed", collapsed);
  quoteForm.hidden = quotePreview.hidden = collapsed;
  quoteTabs.hidden = collapsed || !multi;
  if (!quoteTabs.hidden) {
    quoteTabs.replaceChildren(...draftState.quoteDrafts.map((item, idx) => {
      const hasNote = item.note.trim().length > 0;
      const snippet = truncateVisual(item.quote.replace(/\s+/g, " "), 12);
      const tab = btn(
        `#${idx + 1}${hasNote ? "·" : " "}${snippet}`,
        () => {
          draftState.activeQuoteDraftId = item.id;
          renderQuoteDock();
          scheduleSession();
          quoteInput.focus({ preventScroll: true });
        },
        "quote-dock-tab" + (item.id === current.id ? " is-active" : "") + (hasNote ? " has-note" : ""),
        runtime.busy,
      );
      tab.setAttribute("role", "tab");
      tab.setAttribute("aria-selected", String(item.id === current.id));
      tab.title = (item.section ? item.section + " · " : "") + item.quote;
      return tab;
    }));
  }
  quoteToggle.textContent = collapsed ? "展开" : "收起";
  quoteToggle.setAttribute("aria-expanded", String(!collapsed));
  quoteSection.textContent = collapsed
    ? (multi ? `追问草稿 (${total})` : "追问草稿")
    : (multi ? `#${activeIdx + 1}/${total} · ${current.section || "追问草稿"}` : (current.section || "追问草稿"));
  quotePreview.textContent = current.quote;
  if (quoteInput.value !== current.note) quoteInput.value = current.note;
  quoteLocate.hidden = !current.anchor;
  quoteDiscard.hidden = collapsed && multi;
  quoteLocate.disabled = quoteDiscard.disabled = runtime.busy;
  const sendDisabled = runtime.busy || !runtime.connected || !canMessageChat();
  quoteSendBtn.textContent = multi ? "发本条 ↗" : "发送 ↗";
  quoteSendBtn.className = multi ? "btn btn-sm" : "btn btn-primary btn-sm";
  quoteSendBtn.disabled = sendDisabled;
  quoteSendAllBtn.hidden = !multi;
  quoteSendAllBtn.textContent = `全部发送 (${total}) ↗`;
  quoteSendAllBtn.disabled = sendDisabled;
  quoteInput.readOnly = runtime.busy;
}

quoteInput.addEventListener("input", () => {
  const current = activeQuoteDraft();
  if (!current) return;
  draftState.quoteDrafts = draftState.quoteDrafts.map((item) => item.id === current.id ? { ...item, note: quoteInput.value } : item);
  const activeTab = quoteTabs.querySelector<HTMLButtonElement>(".quote-dock-tab.is-active");
  if (activeTab) activeTab.classList.toggle("has-note", quoteInput.value.trim().length > 0);
  scheduleSession();
});
quoteInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey) && !event.isComposing) {
    event.preventDefault();
    sendQuoteDraft();
  }
});

function sendQuoteDraft() {
  const draft = activeQuoteDraft();
  if (!draft || quoteSendBtn.disabled) return;
  void operate(async () => {
    await postChatMessage(buildDetourPrompt({ ...draft, note: draft.note.trim() }));
    const idx = draftState.quoteDrafts.findIndex((item) => item.id === draft.id);
    draftState.quoteDrafts = draftState.quoteDrafts.filter((item) => item.id !== draft.id);
    draftState.activeQuoteDraftId = draftState.quoteDrafts[Math.min(idx, draftState.quoteDrafts.length - 1)]?.id ?? null;
    if (!draftState.quoteDrafts.length) draftState.quoteDockCollapsed = false;
    scheduleSession();
    setStatus(
      draftState.quoteDrafts.length
        ? `已发送本条追问，还有 ${draftState.quoteDrafts.length} 条暂存草稿。`
        : "已按挂起主线流程发送引用与疑问到对话窗口。",
      "success",
    );
  }, "正在发送到对话…");
}

function sendAllQuoteDrafts() {
  if (!draftState.quoteDrafts.length || quoteSendAllBtn.disabled) return;
  const batch = draftState.quoteDrafts.map((item) => ({ ...item }));
  const ids = new Set(batch.map((item) => item.id));
  void operate(async () => {
    await postChatMessage(buildMultiDetourPrompt(batch));
    draftState.quoteDrafts = draftState.quoteDrafts.filter((item) => !ids.has(item.id));
    draftState.activeQuoteDraftId = draftState.quoteDrafts.at(-1)?.id ?? null;
    if (!draftState.quoteDrafts.length) draftState.quoteDockCollapsed = false;
    scheduleSession();
    setStatus(`已合并发送 ${batch.length} 条追问草稿到对话窗口。`, "success");
  }, "正在发送到对话…");
}

let quoteAnchorRange: Range | undefined;
export const quoteBlocks = "p, li, td, th, pre, h2, h3, h4, h5, h6, summary, .katex-display";

function selectionAnchor(range: Range): QuoteAnchor | undefined {
  if (!lectureState.lectureDetail || scope().view !== "lectures") return;
  const start = range.startContainer instanceof Element ? range.startContainer : range.startContainer.parentElement;
  const section = start?.closest<HTMLElement>(".lecture-article [id^=lec-]");
  if (!section) return;
  const block = start?.closest<HTMLElement>(quoteBlocks);
  const top = range.getClientRects()[0]?.top ?? range.getBoundingClientRect().top;
  const snippet = range.toString().replace(/\s+/g, " ").trim().slice(0, 80);
  return {
    lecture: { subject_id: lectureState.lectureDetail.subject_id, lecture_id: lectureState.lectureDetail.lecture_id },
    section_id: section.id, section_offset: top - section.getBoundingClientRect().top,
    block_index: block ? Array.from(section.querySelectorAll(quoteBlocks)).indexOf(block) : -1,
    block_offset: block ? top - block.getBoundingClientRect().top : 0,
    section_heading: section.dataset.quoteSection,
    text_snippet: snippet || undefined,
  };
}

export function repositionQuotePopover() {
  if (quotePopover.hidden) return;
  const range = quoteAnchorRange;
  if (!range || range.collapsed || !range.startContainer.isConnected || !range.endContainer.isConnected) {
    hideQuotePopover();
    return;
  }

  const { clientWidth, clientHeight } = document.documentElement;
  let clipLeft = 0, clipTop = 0, clipRight = clientWidth, clipBottom = clientHeight;
  const ancestor = range.commonAncestorContainer;
  let element = ancestor instanceof Element ? ancestor : ancestor.parentElement;
  for (; element && element !== document.body && element !== document.documentElement; element = element.parentElement) {
    const style = getComputedStyle(element);
    const rect = element.getBoundingClientRect();
    if (style.overflowX !== "visible") {
      clipLeft = Math.max(clipLeft, rect.left + element.clientLeft);
      clipRight = Math.min(clipRight, rect.left + element.clientLeft + element.clientWidth);
    }
    if (style.overflowY !== "visible") {
      clipTop = Math.max(clipTop, rect.top + element.clientTop);
      clipBottom = Math.min(clipBottom, rect.top + element.clientTop + element.clientHeight);
    }
  }

  const anchor = range.getBoundingClientRect();
  const left = Math.max(clipLeft, anchor.left);
  const right = Math.min(clipRight, anchor.right);
  const top = Math.max(clipTop, anchor.top);
  const bottom = Math.min(clipBottom, anchor.bottom);
  if (right <= left || bottom <= top || !Array.from(range.getClientRects()).some((rect) =>
    rect.right > clipLeft && rect.left < clipRight && rect.bottom > clipTop && rect.top < clipBottom
  )) {
    hideQuotePopover();
    return;
  }

  const pad = 10;
  const pop = quotePopover.getBoundingClientRect();
  const clamp = (value: number, limit: number) => Math.min(Math.max(pad, limit - pad), Math.max(pad, value));
  const above = top - pop.height - pad;
  const below = bottom + pad;
  const y = above >= pad || clientHeight - bottom < top ? above : below;
  quotePopover.style.left = clamp((left + right - pop.width) / 2, clientWidth - pop.width) + "px";
  quotePopover.style.top = clamp(y, clientHeight - pop.height) + "px";
}

export function hideQuotePopover(clearSelection = false) {
  quotePopover.hidden = true;
  activeQuote = undefined;
  quoteAnchorRange = undefined;
  if (clearSelection) window.getSelection()?.removeAllRanges();
}

function inspectSelectionForQuote() {
  if (!canMessageChat() || runtime.busy) {
    hideQuotePopover();
    return;
  }
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed || sel.rangeCount === 0) {
    hideQuotePopover();
    return;
  }
  const raw = sel.toString().replace(/\s+\n/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
  if (raw.length < 2) {
    hideQuotePopover();
    return;
  }
  const range = sel.getRangeAt(0);
  const ancestor = range.commonAncestorContainer;
  const hostEl = ancestor instanceof Element ? ancestor : ancestor.parentElement;
  if (!hostEl || quotePopover.contains(hostEl) || quoteDock.contains(hostEl)) return;
  const quotable = hostEl.closest<HTMLElement>('[data-quotable="true"]');
  if (!quotable) {
    hideQuotePopover();
    return;
  }
  const sectionEl = hostEl.closest<HTMLElement>("[data-quote-section]");
  const characters = Array.from(raw);
  const quote = characters.slice(0, 600).join("").replace(/[\uD800-\uDFFF]/gu, "\uFFFD") +
    (characters.length > 600 ? "…" : "");
  activeQuote = {
    source: quotable.dataset.quoteSource || "Learning Studio",
    section: sectionEl?.dataset.quoteSection || undefined,
    quote,
    anchor: selectionAnchor(range),
  };
  quoteAnchorRange = range.cloneRange();
  quotePopover.hidden = false;
  repositionQuotePopover();
}

let selectionDebounce: number | undefined;
document.addEventListener("selectionchange", () => {
  window.clearTimeout(selectionDebounce);
  selectionDebounce = window.setTimeout(inspectSelectionForQuote, 140);
});
document.addEventListener("mouseup", (event) => {
  if (event.target instanceof Node && (quotePopover.contains(event.target) || quoteDock.contains(event.target))) return;
  window.clearTimeout(selectionDebounce);
  window.setTimeout(inspectSelectionForQuote, 10);
});
document.addEventListener("keyup", (event) => {
  if (event.key === "Escape") {
    hideQuotePopover();
    return;
  }
  if (event.shiftKey) window.setTimeout(inspectSelectionForQuote, 10);
});
document.addEventListener("mousedown", (event) => {
  if (event.target instanceof Node && quotePopover.contains(event.target)) return;
  if (!quotePopover.hidden) hideQuotePopover();
});
document.addEventListener("scroll", repositionQuotePopover, { capture: true, passive: true });
window.addEventListener("resize", repositionQuotePopover);
