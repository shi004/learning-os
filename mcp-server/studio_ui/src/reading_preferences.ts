import { lectureState, studioActions } from "./state";

const READ_SCALE_KEY = "learning-studio:read-scale";
const LECTURE_FOCUS_KEY = "learning-studio:lecture-focus";
export const READ_SCALE_MIN = 0.85;
export const READ_SCALE_MAX = 1.45;
export const READ_SCALE_STEP = 0.1;

export function readStorage(key: string, store: "localStorage" | "sessionStorage" = "localStorage"): string | null {
  try {
    return window[store].getItem(key);
  } catch {
    return null;
  }
}

export function writeStorage(key: string, value: string, store: "localStorage" | "sessionStorage" = "localStorage"): void {
  try {
    window[store].setItem(key, value);
  } catch {
    // Ignore storage errors inside sandboxed iframes
  }
}

function clampScale(value: number): number {
  const rounded = Math.round(value * 100) / 100;
  return Math.max(READ_SCALE_MIN, Math.min(READ_SCALE_MAX, rounded));
}

export let readScale = (() => {
  const saved = Number.parseFloat(readStorage(READ_SCALE_KEY) ?? "");
  return Number.isFinite(saved) ? clampScale(saved) : 1;
})();
lectureState.lectureSidebarCollapsed = readStorage(LECTURE_FOCUS_KEY) === "1";

export function applyReadScale(next: number) {
  readScale = clampScale(next);
  document.documentElement.style.setProperty("--read-scale", String(readScale));
  writeStorage(READ_SCALE_KEY, String(readScale));
}

applyReadScale(readScale);

export function toggleLectureFocus() {
  lectureState.lectureSidebarCollapsed = !lectureState.lectureSidebarCollapsed;
  writeStorage(LECTURE_FOCUS_KEY, lectureState.lectureSidebarCollapsed ? "1" : "0");
  studioActions.render();
}
