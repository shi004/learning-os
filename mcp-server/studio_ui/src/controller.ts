import { call } from "./host";
import { readingSession } from "./session";
import { layout, lectureState, runtime, sameLecture, scope, setStatus, statusBar, studioActions } from "./state";
import type { LectureJump, LectureKey, Session, StudioState } from "./types";
import { errorMessage } from "./ui";
import { camera, graphState } from "./views/dag";
import { loadLecture } from "./views/lectures";
import { collapsedMistakes, mistakeState } from "./views/mistakes";
import { ensureDefaultDrill, practice } from "./views/today";

export function setState(next: StudioState) {
  if (runtime.state?.view !== next.view || runtime.state?.active_subject_id !== next.active_subject_id) clearLectureJump();
  if (runtime.state?.active_subject_id !== next.active_subject_id) {
    practice.drill = undefined;
    lectureState.lectureSelection = undefined;
    lectureState.lectureDetail = undefined;
    lectureState.roadmapSubjectId = undefined;
    graphState.graphSelection = undefined;
    graphState.graphFocus = undefined;
    graphState.graphNeedsFit = true;
    graphState.allGraphView = "subjects";
    graphState.subjectGraphSelection = undefined;
    graphState.subjectGraphNeedsFit = true;
    mistakeState.mistakeConceptFilter = "";
    collapsedMistakes.clear();
    Object.assign(camera, { x: 24, y: 24, scale: 1 });
  } else if (
    lectureState.lectureSelection &&
    !next.lectures.some((lecture) => sameLecture(lecture, lectureState.lectureSelection))
  ) {
    lectureState.lectureSelection = undefined;
    lectureState.lectureDetail = undefined;
  }
  if (next.view !== "lectures") {
    lectureState.roadmapSubjectId = undefined;
  } else if (
    lectureState.roadmapSubjectId &&
    !(next.roadmaps ?? []).some((item) => item.subject_id === lectureState.roadmapSubjectId)
  ) {
    lectureState.roadmapSubjectId = undefined;
  }
  runtime.state = next;
  ensureDefaultDrill(next);
}

export async function operate(task: () => Promise<void>, message = "处理中…") {
  if (runtime.busy || !runtime.connected) return;
  runtime.busy = true;
  setStatus(message, "info");
  studioActions.render();
  try {
    await task();
    if (statusBar.textContent === message && runtime.statusTone === "info") setStatus("", "info");
  } catch (error) {
    setStatus(errorMessage(error), "error");
  } finally {
    runtime.busy = false;
    studioActions.render();
    void applyPendingLaunch();
  }
}

function clearLectureJump() {
  lectureState.jumpTarget = lectureState.stepExtra = undefined;
}

export function openLecture(lecture: LectureKey, jump?: LectureJump) {
  lectureState.roadmapSubjectId = undefined;
  const current = scope();
  const subject_id = current.subject_id === null ? null : lecture.subject_id;
  if (current.view === "lectures" && subject_id === current.subject_id) {
    if (runtime.busy || !runtime.connected) return;
    clearLectureJump();
    const revision = runtime.hostRevision;
    return operate(async () => {
      await loadLecture(lecture, revision);
      if (runtime.hostRevision === revision) lectureState.jumpTarget = jump;
    }, "正在加载课程讲义…");
  }
  return refresh({ subject_id, view: "lectures" }, { lecture, jump });
}

export function refresh(next = scope(), target: {
  lecture?: LectureKey; concept?: string; resetLecture?: boolean; resetScroll?: boolean; jump?: LectureJump;
} = {}) {
  if (runtime.busy || !runtime.connected) return;
  clearLectureJump();
  const revision = runtime.hostRevision;
  return operate(async () => {
    const updated = await call<StudioState>("studio_get_state", next);
    if (runtime.hostRevision !== revision) return;
    setState(updated);
    layout.resetViewScroll = target.resetScroll ?? false;
    if (target.concept) {
      graphState.graphSelection = graphState.graphFocus = target.concept;
      if (next.subject_id === null) graphState.allGraphView = "concepts";
    }
    if (next.view === "lectures") {
      if (target.lecture) lectureState.roadmapSubjectId = undefined;
      const selected = updated.lectures.find((lecture) => sameLecture(lecture, target.lecture ?? (target.resetLecture ? undefined : lectureState.lectureSelection)))
        ?? updated.lectures[0];
      if (selected) {
        await loadLecture(selected, revision);
        if (runtime.hostRevision === revision && sameLecture(selected, target.jump?.lecture)) lectureState.jumpTarget = target.jump;
      }
      else lectureState.lectureSelection = lectureState.lectureDetail = undefined;
    }
  }, "正在加载学习状态…");
}

export function applyPendingLaunch() {
  if (!readingSession.sessionReady || !runtime.connected || runtime.busy || runtime.tornDown || !readingSession.pendingLaunch) return;
  const requested = readingSession.pendingLaunch;
  readingSession.pendingLaunch = undefined;
  if (readingSession.launchAsOf === requested.as_of && runtime.state) return;
  const replay = readingSession.savedSession && (readingSession.savedSession.launch_as_of === requested.as_of || requested.default_launch)
    ? readingSession.savedSession
    : undefined;
  readingSession.launchAsOf = requested.as_of;
  if (replay) {
    const validSubject = replay.subject_id === null || !requested.subjects || requested.subjects.includes(replay.subject_id);
    const subjectId = validSubject ? replay.subject_id : null;
    const savedLec = savedLecture(replay);
    const validLecture = savedLec && (subjectId === null || savedLec.subject_id === subjectId) &&
      (!requested.subjects || requested.subjects.includes(savedLec.subject_id))
      ? savedLec
      : undefined;
    runtime.launch = { view: replay.view, subject_id: subjectId };
    return refresh(runtime.launch, { lecture: validLecture, resetLecture: true, resetScroll: false });
  }
  runtime.launch = { view: requested.view, subject_id: requested.subject_id };
  return refresh(runtime.launch, { lecture: undefined, resetLecture: true, resetScroll: runtime.launch.view !== "lectures" });
}

export function savedLecture(saved?: Session): LectureKey | undefined {
  if (saved?.lecture_id && typeof saved.lecture_subject_id === "string") {
    return { lecture_id: saved.lecture_id, subject_id: saved.lecture_subject_id };
  }
}

export function syncVault(resetCanvasLayout = false) {
  return operate(async () => {
    const result = await call<{ written: string[]; unchanged: string[]; warnings: { path: string; message: string }[] }>(
      "studio_sync_vault", { subject_id: scope().subject_id, reset_canvas_layout: resetCanvasLayout },
    );
    let summary = "Obsidian 同步完成：写入 " + result.written.length + " 份，未变更 " +
      result.unchanged.length + " 份" + (result.warnings.length ? "，告警 " + result.warnings.length + " 条。" : "。");
    if (result.warnings.length) {
      const first = result.warnings[0];
      summary += " " + first.path + " — " + first.message;
    }
    setStatus(summary, result.warnings.length ? "error" : "success");
  }, "正在同步 Obsidian Vault 与 .canvas 白板…");
}
