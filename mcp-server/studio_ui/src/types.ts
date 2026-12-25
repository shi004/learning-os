

export const views = [
  ["today", "今日刷卡"],
  ["dag", "知识图谱"],
  ["analytics", "FSRS 洞察"],
  ["mistakes", "双栏错题本"],
  ["lectures", "课程讲义"],
] as const;
export type View = (typeof views)[number][0];

export const masteryOrder = ["mastered", "learning", "fragile", "new"] as const;
export type Mastery = (typeof masteryOrder)[number];
type Counts = Record<Mastery, number>;
export type Scope = { subject_id: string | null; view: View };
type Concept = { concept_id: string; title: string };
type Subject = { subject_id: string; title: string; goal: string; concept_count: number; due_count: number; counts: Counts };
type Card = {
  card_id: string;
  card_type: string;
  prompt: string;
  options: { option_id: string; text: string }[];
};
export type QueueItem = Concept & {
  category: string;
  mastery_state: Mastery;
  retrievability: number;
  summary: string;
  card: Card | null;
};
export type Answer = { answer: string; rubric: string; source_quote: string };
export type Feedback = Answer & {
  is_correct: boolean;
  mode: "mcq" | "self_score";
  selected_option_id: string | null;
  correct_option_id: string | null;
  correct_option_text: string | null;
  misconception_tag: string | null;
  attempt: {
    suggest_micro_rest: boolean;
    triage_action?: string;
    fsrs_due?: string;
    mastery_state?: Mastery;
  };
  studio_state: StudioState;
};
export type GraphNode = Concept & {
  subject_id: string;
  subject_title: string;
  external_role: "prereq" | "dependent" | "confusable" | null;
  mastery_state: Mastery;
  summary: string;
  layer: number;
  row: number;
  lecture_ids: string[];
  lecture_refs: LectureRef[];
  is_external: boolean;
  retrievability: number;
  exam_weight: number;
  difficulty_tier: number;
  fsrs_due: string;
  jol_bias_ema: number;
  reps: number;
  lapses: number;
  prerequisites: string[];
  dependents: string[];
  confusables: string[];
  card_count: number;
  primary_card_id: string | null;
};
export type Graph = {
  nodes: GraphNode[];
  edges: { from: string; to: string; relation_type: "prerequisite" | "confusable"; is_transitive: boolean }[];
};
type SubjectGraphNode = Subject & {
  layer: number;
  row: number;
  prerequisites: string[];
  dependents: string[];
  related: string[];
};
export type ConceptLink = {
  from_concept_id: string;
  from_title: string;
  to_concept_id: string;
  to_title: string;
  relation_type: "prerequisite" | "confusable";
};
export type SubjectGraph = {
  nodes: SubjectGraphNode[];
  edges: {
    from: string; to: string; relation_type: "prerequisite" | "related"; note: string;
    is_explicit: boolean; concept_link_count: number; concept_links: ConceptLink[];
  }[];
};
export type LectureKey = { lecture_id: string; subject_id: string };
type LectureRef = LectureKey & { title: string };
export type LectureSummary = LectureRef & {
  subject_name: string;
  concept_ids: string[];
  section_count: number;
  qa_count: number;
  demo_count: number;
  related_lecture_ids?: string[];
};
export type LectureDetail = LectureSummary & {
  related_lectures?: LectureRef[];
  concepts: (Concept & { subject_id: string; mastery_state: Mastery })[];
  sections: { heading: string; body: string }[];
  qa_entries: { question: string; answer: string }[];
  demos: { title: string; note: string; exists: boolean; vault_relative_path: string }[];
  images: { caption: string; data_url?: string; too_large?: boolean; missing?: boolean }[];
  file_uri: string;
  vault_relative_path: string;
};
type Insight = Concept & { retrievability: number; jol_bias_ema: number };
export type Analytics = {
  totals: Counts & { total: number };
  at_risk: Insight[];
  jol_alerts: Insight[];
  jol_series: Insight[];
  overnight_pending: (Concept & { earliest_retest_at: string; hours_remaining: number; ready_for_retest: boolean })[];
  subjects_breakdown: { subject_id: string; title: string; counts: Counts }[];
};
export type Mistake = {
  attempt_id?: number;
  concept_id: string;
  concept_title: string;
  prompt: string | null;
  user_answer_excerpt: string;
  error_type: string;
  jol_confidence: number | null;
  hint_tier_used: number;
  score: number;
  correction: string;
  answer: string | null;
  prerequisites: Concept[];
  created_at: string;
};
type Misconception = {
  misconception_id?: string;
  title: string;
  pattern: string;
  correction: string;
  scope?: string;
  occurrence_count: number;
};
export type RoadmapItem = {
  subject_id: string;
  subject_name: string;
  title: string;
  vault_relative_path: string;
  file_uri: string;
  content: string;
  truncated?: boolean;
};
export type SourceSummary = {
  source_id: string;
  subject_id: string;
  title: string;
  source_type: string;
  source_url?: string;
  page_count: number;
  file_uri: string;
};
export type StudioState = {
  active_subject_id: string | null;
  view: View;
  subjects: Subject[];
  queue: QueueItem[];
  dag: Graph;
  subject_graph: SubjectGraph;
  analytics: Analytics;
  mistakes: Mistake[];
  misconceptions: Misconception[];
  lectures: LectureSummary[];
  roadmaps?: RoadmapItem[];
  sources: SourceSummary[];
};

export type Launch = Scope & { as_of: string; default_launch?: boolean; subjects?: string[] };
export type ScrollMark = { top: number; section_id: string | null; section_offset: number; updated_at: number };
export type Step = { enabled: boolean; section_id: string; updated_at: number };
export type MaskSession = { mode: "" | "word" | "sentence"; signature: number; revealed: number[]; updated_at: number };
export type Session = Scope & {
  launch_as_of: string;
  lecture_id: string | null;
  lecture_subject_id: string | null;
  scroll_marks: Record<string, ScrollMark>;
  quote_draft?: QuoteDraft | null;
  quote_drafts?: QuoteDraftItem[];
  active_quote_draft_id?: string | null;
  quote_dock_collapsed?: boolean;
  step_mode: Record<string, Step>;
  mask_mode?: Record<string, MaskSession>;
  updated_at: number;
};
export type LectureJump = { lecture: LectureKey; section_id: string; quote?: QuoteAnchor; smooth?: boolean };

/* ==================== Floating Selection Quote-to-AI Popover ==================== */

export type QuoteAnchor = {
  lecture: LectureKey;
  section_id: string;
  section_offset: number;
  block_index: number;
  block_offset: number;
  section_heading?: string;
  text_snippet?: string;
};
export type QuoteContext = { source: string; section?: string; quote: string; anchor?: QuoteAnchor };
type QuoteDraft = QuoteContext & { note: string; collapsed: boolean };
export type QuoteDraftItem = QuoteContext & { id: string; note: string };
