import { responseData } from "./host";
import { draftState, MAX_QUOTE_DRAFTS, renderQuoteDock } from "./quote_dock";
import { readStorage, writeStorage } from "./reading_preferences";
import { app, content, layout, lectureKey, lectureState, root, runtime, sameLecture, scope, setStatus } from "./state";
import {
  type Launch,
  type MaskSession,
  type QuoteAnchor,
  type QuoteDraftItem,
  type ScrollMark,
  type Session,
  type Step,
  views,
} from "./types";

export const readingSession = {
  launchAsOf: undefined as string | undefined,
  pendingLaunch: undefined as Launch | undefined,
  sessionReady: false,
  savedSession: undefined as Session | undefined,
  scrollMarks: {} as Session["scroll_marks"],
  stepMode: {} as Session["step_mode"],
  maskMode: {} as Record<string, MaskSession>,
  pendingVisibleRestore: false,
};
let sessionTimer: number | undefined;
let mirrorWrite = Promise.resolve();
let lastSaved = "";
let lastMirrorQueued = "";
let mirrorTrimNotified = false;
const SESSION_KEY = "learning-studio:reading-session";

export function readingKey() {
  if (!runtime.state) return undefined;
  if (runtime.state.view === "lectures" && lectureState.lectureSelection) {
    return sameLecture(lectureState.lectureSelection, lectureState.lectureDetail) ? lectureKey(lectureState.lectureSelection) : undefined;
  }
  return JSON.stringify([runtime.state.view, runtime.state.active_subject_id]);
}

export function readingLine() {
  return (content.querySelector<HTMLElement>(".lecture-sticky-bar")?.offsetHeight ?? 0) + 14;
}

export function visibleSection(line = readingLine()) {
  return Array.from(content.querySelectorAll<HTMLElement>(".lecture-section:not([hidden])"))
    .find((section) => {
      const rect = section.getBoundingClientRect();
      return rect.top <= line && rect.bottom > line;
    });
}

function newest<T extends { updated_at: number }>(items: Record<string, T>, limit = 40): Record<string, T> {
  return Object.fromEntries(Object.entries(items).sort(([, a], [, b]) => b.updated_at - a.updated_at).slice(0, limit));
}

function savedEntries<T>(value: unknown, valid: (item: Record<string, unknown>) => boolean): Record<string, T> {
  if (!value || typeof value !== "object" || Array.isArray(value)) return {};
  return Object.fromEntries(Object.entries(value).filter(([, item]) =>
    item && typeof item === "object" && !Array.isArray(item) && Number.isFinite(item.updated_at) && valid(item)));
}

let frameIntersecting = true;

export function viewportVisible() {
  return !document.hidden &&
    frameIntersecting &&
    document.documentElement.clientWidth >= 120 &&
    document.documentElement.clientHeight >= 60 &&
    root.getBoundingClientRect().height >= 60;
}

export function captureScroll() {
  if (!layout.renderedKey || !layout.layoutReady || !viewportVisible()) return;
  if (document.documentElement.scrollHeight <= document.documentElement.clientHeight + 2) return;
  const top = Math.round(window.scrollY);
  const line = readingLine();
  const section = visibleSection(line);
  const section_id = section?.id ?? null;
  const section_offset = section ? Math.round(line - section.getBoundingClientRect().top) : 0;
  const previous = readingSession.scrollMarks[layout.renderedKey];
  if (previous?.top === top && previous.section_id === section_id && previous.section_offset === section_offset) return;
  readingSession.scrollMarks = newest({ ...readingSession.scrollMarks, [layout.renderedKey]: { top, section_id, section_offset, updated_at: Date.now() } });
}

export function computeMarkTop(mark?: ScrollMark) {
  if (!mark) return 0;
  const section = mark.section_id ? document.getElementById(mark.section_id) : null;
  if (section && !section.hidden) {
    return Math.max(0, window.scrollY + section.getBoundingClientRect().top + (mark.section_offset ?? 0) - readingLine());
  }
  return Math.max(0, mark.top ?? 0);
}
let lastViewportVisible = viewportVisible();

function restoreFromSavedMark(force = false) {
  if (!layout.renderedKey || !viewportVisible() || lectureState.jumpTarget || runtime.tornDown) return;
  const mark = readingSession.scrollMarks[layout.renderedKey];
  if (!mark) {
    if (readingSession.pendingVisibleRestore) {
      readingSession.pendingVisibleRestore = false;
      layout.layoutReady = true;
    }
    return;
  }
  const targetTop = computeMarkTop(mark);
  if (force || (targetTop > 4 && window.scrollY < 4)) {
    window.scrollTo({ top: targetTop, behavior: "instant" });
  }
  if (readingSession.pendingVisibleRestore) {
    readingSession.pendingVisibleRestore = false;
    requestAnimationFrame(() => {
      if (runtime.tornDown || !viewportVisible()) return;
      const settledTop = computeMarkTop(readingSession.scrollMarks[layout.renderedKey ?? ""]);
      if (settledTop > 4 && Math.abs(window.scrollY - settledTop) > 4) {
        window.scrollTo({ top: settledTop, behavior: "instant" });
      }
      layout.layoutReady = true;
      scheduleSession();
    });
  }
}

function sanitizeAnchor(value: unknown): QuoteAnchor | undefined {
  if (!value || typeof value !== "object" || Array.isArray(value)) return undefined;
  const a = value as Record<string, unknown>;
  const lec = a.lecture as Record<string, unknown> | undefined;
  if (!lec || typeof lec !== "object" || typeof lec.subject_id !== "string" || typeof lec.lecture_id !== "string") return undefined;
  if (typeof a.section_id !== "string" || !Number.isFinite(a.section_offset) ||
      !Number.isFinite(a.block_index) || !Number.isFinite(a.block_offset)) return undefined;
  return {
    lecture: { subject_id: lec.subject_id, lecture_id: lec.lecture_id },
    section_id: a.section_id,
    section_offset: Number(a.section_offset),
    block_index: Number(a.block_index),
    block_offset: Number(a.block_offset),
    section_heading: typeof a.section_heading === "string" ? a.section_heading : undefined,
    text_snippet: typeof a.text_snippet === "string" ? a.text_snippet : undefined,
  };
}

function sanitizeDraftItem(value: unknown, fallbackId: string): QuoteDraftItem | undefined {
  if (!value || typeof value !== "object" || Array.isArray(value)) return undefined;
  const item = value as Record<string, unknown>;
  if (typeof item.source !== "string" || typeof item.quote !== "string") return undefined;
  const id = typeof item.id === "string" && item.id.trim() ? item.id : fallbackId;
  const section = typeof item.section === "string" ? item.section : undefined;
  const note = typeof item.note === "string" ? item.note : "";
  const anchor = sanitizeAnchor(item.anchor);
  return { id, source: item.source, section, quote: item.quote, anchor, note };
}

function readSession(value: unknown): Session | undefined {
  if (!value || typeof value !== "object") return undefined;
  const stored = value as Session;
  if (typeof stored.launch_as_of !== "string" || !Number.isFinite(stored.updated_at) ||
      !views.some(([view]) => view === stored.view) ||
      (stored.subject_id !== null && typeof stored.subject_id !== "string")) return undefined;
  const rawList = Array.isArray(stored.quote_drafts)
    ? stored.quote_drafts
    : (stored.quote_draft ? [stored.quote_draft] : []);
  const drafts: QuoteDraftItem[] = [];
  const seenIds = new Set<string>();
  for (let i = 0; i < rawList.length && drafts.length < MAX_QUOTE_DRAFTS; i += 1) {
    const clean = sanitizeDraftItem(rawList[i], `qd-restored-${i + 1}`);
    if (clean && !seenIds.has(clean.id)) {
      seenIds.add(clean.id);
      drafts.push(clean);
    }
  }
  const activeId = typeof stored.active_quote_draft_id === "string" && drafts.some((d) => d.id === stored.active_quote_draft_id)
    ? stored.active_quote_draft_id
    : (drafts.at(-1)?.id ?? null);
  const collapsed = typeof stored.quote_dock_collapsed === "boolean"
    ? stored.quote_dock_collapsed
    : Boolean(stored.quote_draft?.collapsed);
  return {
    ...stored,
    quote_drafts: drafts,
    active_quote_draft_id: activeId,
    quote_dock_collapsed: collapsed,
    scroll_marks: savedEntries<ScrollMark>(stored.scroll_marks, (item) => Number.isFinite(item.top) &&
      Number.isFinite(item.section_offset) && (item.section_id === null || typeof item.section_id === "string")),
    step_mode: savedEntries<Step>(stored.step_mode, (item) => typeof item.enabled === "boolean" &&
      typeof item.section_id === "string" && /^lec-sec-\d+$/.test(item.section_id)),
    mask_mode: savedEntries<MaskSession>(stored.mask_mode, (item) =>
      (item.mode === "" || item.mode === "word" || item.mode === "sentence") &&
      typeof item.signature === "number" && Number.isFinite(item.signature) &&
      Array.isArray(item.revealed) && item.revealed.every((idx) => typeof idx === "number" && Number.isInteger(idx) && idx >= 0)),
  };
}

function fromBrowser(store: "localStorage" | "sessionStorage") {
  try {
    return readSession(JSON.parse(readStorage(SESSION_KEY, store) ?? "null"));
  } catch {
    return undefined;
  }
}

export async function initSession() {
  const candidates = [fromBrowser("sessionStorage"), fromBrowser("localStorage")];
  try {
    const data = responseData<{ state: unknown }>(await app.callServerTool({ name: "studio_ui_session", arguments: {} }, { timeout: 1200 }));
    candidates.push(readSession(data.state));
  } catch {
    // Browser storage and in-frame memory also work without the host mirror.
  }
  if (runtime.tornDown) return;
  readingSession.savedSession = candidates.filter((item): item is Session => Boolean(item)).sort((a, b) => b.updated_at - a.updated_at)[0];
  if (readingSession.savedSession) {
    readingSession.scrollMarks = newest(readingSession.savedSession.scroll_marks ?? {});
    readingSession.stepMode = readingSession.savedSession.step_mode ?? {};
    readingSession.maskMode = readingSession.savedSession.mask_mode ?? {};
    draftState.quoteDrafts = readingSession.savedSession.quote_drafts ? readingSession.savedSession.quote_drafts.map((d) => ({ ...d })) : [];
    draftState.activeQuoteDraftId = readingSession.savedSession.active_quote_draft_id ?? draftState.quoteDrafts.at(-1)?.id ?? null;
    draftState.quoteDockCollapsed = Boolean(readingSession.savedSession.quote_dock_collapsed);
    renderQuoteDock();
  }
  readingSession.sessionReady = true;
}

export function scheduleSession() {
  window.clearTimeout(sessionTimer);
  if (readingSession.sessionReady && readingSession.launchAsOf !== undefined && !runtime.tornDown) {
    sessionTimer = window.setTimeout(() => void flushSession(), 120);
  }
}

export function flushSession() {
  window.clearTimeout(sessionTimer);
  if (!readingSession.sessionReady || readingSession.launchAsOf === undefined || runtime.tornDown) return mirrorWrite;
  captureScroll();
  const snapshot: Session = {
    ...scope(), launch_as_of: readingSession.launchAsOf,
    lecture_id: lectureState.lectureSelection?.lecture_id ?? null, lecture_subject_id: lectureState.lectureSelection?.subject_id ?? null,
    scroll_marks: readingSession.scrollMarks,
    quote_drafts: draftState.quoteDrafts.map((d) => ({ ...d })),
    active_quote_draft_id: draftState.activeQuoteDraftId,
    quote_dock_collapsed: draftState.quoteDockCollapsed,
    step_mode: readingSession.stepMode,
    mask_mode: readingSession.maskMode,
    updated_at: 0,
  };
  const signature = JSON.stringify(snapshot);
  if (signature !== lastSaved) {
    lastSaved = signature;
    snapshot.updated_at = Date.now();
    readingSession.savedSession = snapshot;
    const encoded = JSON.stringify(snapshot);
    writeStorage(SESSION_KEY, encoded, "sessionStorage");
    writeStorage(SESSION_KEY, encoded);
  }
  const encoder = new TextEncoder();
  const mirrorSnapshot: Session = {
    ...readingSession.savedSession!,
    scroll_marks: { ...readingSession.scrollMarks },
    step_mode: { ...readingSession.stepMode },
    mask_mode: { ...readingSession.maskMode },
    quote_drafts: draftState.quoteDrafts.map((d) => ({ ...d })),
  };
  let marks = Object.keys(mirrorSnapshot.scroll_marks).length;
  let steps = Object.keys(mirrorSnapshot.step_mode).length;
  let masks = Object.keys(mirrorSnapshot.mask_mode ?? {}).length;
  let trimmed = false;
  while (encoder.encode(JSON.stringify(mirrorSnapshot)).length > 32 * 1024 - 32 && (marks || steps || masks)) {
    trimmed = true;
    if (marks >= steps && marks >= masks) mirrorSnapshot.scroll_marks = newest(readingSession.scrollMarks, --marks);
    else if (steps >= masks) mirrorSnapshot.step_mode = newest(readingSession.stepMode, --steps);
    else mirrorSnapshot.mask_mode = newest(readingSession.maskMode, --masks);
  }
  while (encoder.encode(JSON.stringify(mirrorSnapshot)).length > 32 * 1024 - 32 && (mirrorSnapshot.quote_drafts?.length ?? 0) > 1) {
    trimmed = true;
    const dropIdx = mirrorSnapshot.quote_drafts!.findIndex((d) => d.id !== mirrorSnapshot.active_quote_draft_id);
    mirrorSnapshot.quote_drafts!.splice(dropIdx >= 0 ? dropIdx : 0, 1);
  }
  if (trimmed && !mirrorTrimNotified) {
    mirrorTrimNotified = true;
    setStatus("暂存内容较多，已完整保存在本地浏览器，服务端镜像仅同步最新部分。", "info");
  } else if (!trimmed) {
    mirrorTrimNotified = false;
  }
  const mirrorSignature = JSON.stringify({ ...mirrorSnapshot, updated_at: 0 });
  if (mirrorSignature === lastMirrorQueued) return mirrorWrite;
  lastMirrorQueued = mirrorSignature;
  mirrorWrite = mirrorWrite.then(async () => {
    try {
      const result = await app.callServerTool({ name: "studio_ui_session", arguments: { state: mirrorSnapshot } }, { timeout: 1200 });
      if (!result.isError) return;
    } catch {
      // The browser copies stay available when the host mirror cannot be reached.
    }
    if (lastMirrorQueued === mirrorSignature) lastMirrorQueued = "";
  });
  return mirrorWrite;
}

window.addEventListener("scroll", () => {
  if (layout.layoutReady && viewportVisible()) {
    captureScroll();
    scheduleSession();
  }
}, { passive: true });
window.addEventListener("pagehide", () => void flushSession());
window.addEventListener("pageshow", () => {
  requestAnimationFrame(() => restoreFromSavedMark(readingSession.pendingVisibleRestore));
});
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "hidden") void flushSession();
  else requestAnimationFrame(() => restoreFromSavedMark(readingSession.pendingVisibleRestore));
});
export const visibilityObserver = new IntersectionObserver((entries) => {
  const visibleNow = entries.at(-1)?.isIntersecting ?? true;
  const becameVisible = !frameIntersecting && visibleNow;
  frameIntersecting = visibleNow;
  if (!visibleNow) {
    void flushSession();
  } else if ((becameVisible || readingSession.pendingVisibleRestore) && viewportVisible()) {
    requestAnimationFrame(() => restoreFromSavedMark(true));
  }
});
visibilityObserver.observe(document.documentElement);
export const viewportObserver = new ResizeObserver(() => {
  const visible = viewportVisible();
  const becameVisible = !lastViewportVisible && visible;
  lastViewportVisible = visible;
  if ((becameVisible || readingSession.pendingVisibleRestore) && visible) {
    requestAnimationFrame(() => restoreFromSavedMark(true));
  }
});
viewportObserver.observe(document.documentElement);
