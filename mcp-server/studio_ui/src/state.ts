import { App } from "@modelcontextprotocol/ext-apps/app-with-deps";
import type { LectureDetail, LectureJump, LectureKey, Scope, StudioState } from "./types";
import { el } from "./ui";

export const app = new App({ name: "Learning Studio", version: "0.2.0" });
export const sessionId = Array.from(crypto.getRandomValues(new Uint32Array(4)), (part) => part.toString(16)).join("-");
export const root = document.querySelector<HTMLElement>("#studio")!;
export const chrome = el("header", undefined, "studio-header");
export const statusBar = el("div", "", "status-bar");
statusBar.setAttribute("role", "status");
export const content = el("section", undefined, "studio-content");
root.append(chrome, statusBar, content);

export const runtime = {
  state: undefined as StudioState | undefined,
  launch: { subject_id: null, view: "today" } as Scope,
  connected: false,
  tornDown: false,
  busy: false,
  hostRevision: 0,
  statusTone: "info" as "info" | "success" | "error",
};

export const lectureState = {
  lectureSelection: undefined as LectureKey | undefined,
  lectureDetail: undefined as LectureDetail | undefined,
  roadmapSubjectId: undefined as string | undefined,
  lectureSidebarCollapsed: false,
  jumpTarget: undefined as LectureJump | undefined,
  stepExtra: undefined as { lecture: LectureKey; section_id: string } | undefined,
};

export const layout = {
  renderedRevision: 0,
  renderedKey: undefined as string | undefined,
  layoutReady: false,
  resetViewScroll: false,
};

export function setStatus(message: string, tone: "info" | "success" | "error" = "info") {
  runtime.statusTone = tone;
  statusBar.dataset.tone = tone;
  statusBar.textContent = message;
}

export function scope(): Scope {
  return runtime.state ? { subject_id: runtime.state.active_subject_id, view: runtime.state.view } : runtime.launch;
}

export function lectureKey(lecture: LectureKey) {
  return JSON.stringify(["lecture", lecture.subject_id, lecture.lecture_id]);
}

export function sameLecture(left?: LectureKey, right?: LectureKey) {
  return Boolean(left && right && left.lecture_id === right.lecture_id && left.subject_id === right.subject_id);
}

export const studioActions = {
  render: (): void => { throw new Error("Studio render handler is not initialized"); },
};
