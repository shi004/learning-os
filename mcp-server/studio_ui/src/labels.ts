import type { Mastery } from "./types";

export const MASTERY_LABEL: Record<Mastery, string> = {
  new: "未开始",
  learning: "学习中",
  mastered: "已掌握",
  fragile: "薄弱",
};
export const CATEGORY_LABEL: Record<string, { text: string; tone: string }> = {
  due: { text: "到期复习", tone: "state-fragile" },
  confusable: { text: "易混变式", tone: "state-confusable" },
  new: { text: "新学概念", tone: "state-learning" },
};
export const CARD_TYPE_LABEL: Record<string, string> = {
  mcq: "选择题",
  flashcard: "闪卡",
  worked_example: "例题",
  fill_step: "填空步",
  transfer: "迁移题",
  feynman: "费曼考核",
  bug_predict: "排错预测",
};
export const ERROR_TYPE_LABEL: Record<string, string> = {
  none: "重提示过关",
  concept_gap: "概念缺口",
  prereq_forgotten: "先修遗忘",
  transfer_blocked: "迁移受阻",
  misread: "审题失误",
  careless: "粗心失误",
  misconception: "误解陷阱",
};
export const JOL_STEPS = [
  [1, "全靠猜"],
  [2, "很悬"],
  [3, "半模糊"],
  [4, "较稳"],
  [5, "很笃定"],
] as const;
