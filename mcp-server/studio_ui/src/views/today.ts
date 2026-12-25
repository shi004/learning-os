import { operate, setState } from "../controller";
import { call, canMessageChat, postChatMessage } from "../host";
import { CARD_TYPE_LABEL, CATEGORY_LABEL, JOL_STEPS, MASTERY_LABEL } from "../labels";
import { renderInlineMarkdown, renderMarkdown } from "../markdown";
import { chatBtn } from "../quote_dock";
import { runtime, scope, sessionId, setStatus, studioActions } from "../state";
import type { Answer, Feedback, QueueItem, StudioState } from "../types";
import { btn, dateLabel, el, kvBlock, panel, pct, pill } from "../ui";

let restUntil = 0;

export const practice = {
  drill: undefined as {
    item: QueueItem; jol: number | null; reveal?: Answer; feedback?: Feedback; writtenAnswer?: string; sentToTutor?: boolean;
  } | undefined,
};

export function ensureDefaultDrill(next: StudioState) {
  if (next.view !== "today") return;
  if (practice.drill?.feedback) return;
  if (practice.drill) {
    const matched = next.queue.find((item) =>
      item.concept_id === practice.drill!.item.concept_id && item.card?.card_id === practice.drill!.item.card?.card_id);
    if (matched) {
      practice.drill = { ...practice.drill, item: matched };
      return;
    }
  }
  practice.drill = next.queue.length ? { item: next.queue[0], jol: null } : undefined;
}

export function renderRestBanner() {
  const banner = el("div", undefined, "rest-banner");
  banner.id = "micro-rest";
  banner.hidden = true;
  banner.setAttribute("role", "timer");
  const row = el("div", undefined, "rest-row");
  const title = el("div", undefined, "rest-title");
  title.append(el("span", undefined, "rest-pulse"), el("span", "", "rest-text"));
  const skip = btn("跳过", () => {
    restUntil = 0;
    updateRest();
  }, "btn btn-ghost btn-sm");
  row.append(title, skip);
  const track = el("div", undefined, "rest-track");
  track.append(el("div", undefined, "rest-fill"));
  banner.append(row, track);
  return banner;
}

export function updateRest() {
  const banner = document.querySelector<HTMLElement>("#micro-rest");
  if (!banner) return;
  const remainingMs = Math.max(0, restUntil - Date.now());
  const seconds = Math.ceil(remainingMs / 1000);
  banner.hidden = seconds === 0;
  const text = banner.querySelector<HTMLElement>(".rest-text");
  const fill = banner.querySelector<HTMLElement>(".rest-fill");
  if (text) text.textContent = "醒脑微休 · " + seconds + "s（闭眼远眺，让工作记忆巩固一下）";
  if (fill) fill.style.width = Math.min(100, Math.max(0, (remainingMs / 15_000) * 100)) + "%";
}

/* ==================== View 1: Today Queue & Quick Drill ==================== */

export function renderToday(queue: QueueItem[]) {
  const layout = el("div", undefined, "today-grid");
  const { section: listPanel } = panel("今日穿插队列", queue.length ? "共 " + queue.length + " 项" : "已清空");
  if (!queue.length) {
    listPanel.append(el("div", "当前范围暂无待练概念，可切换「全部科目」或在对话中拆解新概念。", "empty-note"));
  } else {
    const ul = el("ul", undefined, "queue-list");
    for (const item of queue) {
      const li = el("li");
      const cardBtn = el("button", undefined, "queue-card state-" + item.mastery_state);
      cardBtn.type = "button";
      cardBtn.disabled = runtime.busy;
      if (practice.drill?.item.concept_id === item.concept_id) cardBtn.setAttribute("aria-pressed", "true");
      cardBtn.addEventListener("click", () => {
        practice.drill = { item, jol: null };
        studioActions.render();
        document.querySelector<HTMLElement>("#quick-drill")?.focus();
      });

      const top = el("div", undefined, "queue-card-top");
      top.append(el("span", item.title, "queue-card-title"));
      const recall = el("span", "R " + pct(item.retrievability), "queue-card-recall" + (item.retrievability < 0.85 ? " low" : ""));
      top.append(recall);

      const meta = el("div", undefined, "queue-card-meta");
      const cat = CATEGORY_LABEL[item.category] ?? { text: item.category, tone: "pill-neutral" };
      meta.append(
        pill(cat.text, cat.tone),
        pill(MASTERY_LABEL[item.mastery_state], "state-" + item.mastery_state),
        pill(item.card ? (CARD_TYPE_LABEL[item.card.card_type] ?? item.card.card_type) : "无题卡", "pill-neutral"),
      );
      cardBtn.append(top, meta);
      li.append(cardBtn);
      ul.append(li);
    }
    listPanel.append(ul);
  }
  layout.append(listPanel, renderDrill());
  return layout;
}

function advanceQueue() {
  if (!runtime.state) return;
  const currentId = practice.drill?.item.concept_id;
  const nextItem = runtime.state.queue.find((item) => item.concept_id !== currentId) ?? runtime.state.queue[0];
  practice.drill = nextItem ? { item: nextItem, jol: null } : undefined;
  studioActions.render();
}

function renderDrill() {
  const { section, head } = panel("快速轻刷卡", "0-token 本地判分");
  section.id = "quick-drill";
  section.tabIndex = -1;
  if (!practice.drill) {
    section.append(el("div", "从左侧队列任选一个概念开始刷卡或翻转自评。", "empty-note"));
    return section;
  }

  const active = practice.drill;
  const { item, feedback, reveal } = active;
  const card = item.card;

  const deepDive = chatBtn(
    "发到对话深挖 ↗",
    "请围绕概念「" + item.title + "」(" + item.concept_id + ") 帮我做苏格拉底式追问与变式训练。" +
      (card ? "\n当前题卡：" + card.prompt : ""),
  );
  if (deepDive) head.append(deepDive);

  const drillHead = el("div", undefined, "drill-head");
  const titleGroup = el("div", undefined, "drill-title-group");
  const metaRow = el("div", undefined, "drill-meta-row");
  metaRow.append(
    pill(MASTERY_LABEL[item.mastery_state], "state-" + item.mastery_state),
    pill("可回忆度 " + pct(item.retrievability), item.retrievability < 0.85 ? "state-fragile" : "pill-neutral"),
  );
  if (card) metaRow.append(pill(CARD_TYPE_LABEL[card.card_type] ?? card.card_type, "pill-neutral"));
  titleGroup.append(el("h3", item.title, "drill-title"), metaRow);
  drillHead.append(titleGroup);
  section.append(drillHead);

  if (!card) {
    section.append(el("div", item.summary || "该概念尚未生成通过质检的题卡，可点击上方发到对话让导师即时出题。", "empty-note"));
    return section;
  }

  const promptBox = el("div", undefined, "prompt-box md-rich");
  promptBox.append(renderMarkdown(card.prompt, { preserveBreaks: true }));
  section.append(promptBox);

  if (card.card_type !== "mcq" && !feedback && canMessageChat()) {
    const tutor = el("div", undefined, "tutor-answer");
    const input = el("textarea", undefined, "tutor-answer-input");
    input.rows = 2;
    input.value = active.writtenAnswer ?? "";
    input.placeholder = "写下你的作答…";
    input.setAttribute("aria-label", "开放题作答");
    input.readOnly = runtime.busy || Boolean(active.sentToTutor);
    const send = btn(active.sentToTutor ? "已交导师批改 ✓" : "发给导师批改 ↗", () => {
      const answer = active.writtenAnswer?.trim();
      if (!answer || active.sentToTutor) return;
      void operate(async () => {
        const rubric = active.reveal?.rubric ?? (await call<Answer>("studio_reveal_card", { card_id: card.card_id })).rubric;
        const lines = [
          "请按评分要点批改我在 Learning Studio 的作答，指出心智模型的缺口，并用真实评分更新 FSRS。",
          "concept_id: " + item.concept_id,
          "card_id: " + card.card_id,
        ];
        if (active.jol !== null) lines.push("作答前把握度（JOL）：" + active.jol + "/5");
        lines.push(
          "题干：" + card.prompt,
          "评分要点：" + rubric,
          "我的作答：" + answer,
        );
        await postChatMessage(lines.join("\n"));
        active.sentToTutor = true;
        setStatus("已交导师批改，等待导师更新 FSRS。", "success");
      }, "正在发送作答…");
    }, "btn btn-chat btn-sm", runtime.busy || Boolean(active.sentToTutor) || !input.value.trim());
    input.addEventListener("input", () => {
      active.writtenAnswer = input.value;
      send.disabled = Boolean(active.sentToTutor) || !input.value.trim();
    });
    tutor.append(input, send);
    section.append(tutor);
  }

  // JOL Picker (active before submit & before flashcard reveal & before tutor handoff)
  if (!feedback) {
    const jolBox = el("fieldset", undefined, "jol-box");
    const legend = el("legend", undefined, "jol-legend");
    legend.append(
      document.createTextNode("作答前把握度（JOL 1–5，可选）"),
      el("span", active.jol ? "已选 " + active.jol + " 分" : "用于校准过度自信", "muted"),
    );
    const scale = el("div", undefined, "jol-scale");
    for (const [level, tag] of JOL_STEPS) {
      const pick = el("button", undefined, "jol-btn");
      pick.type = "button";
      pick.id = "jol-" + level;
      pick.disabled = runtime.busy || Boolean(reveal) || Boolean(active.sentToTutor);
      pick.setAttribute("aria-pressed", String(active.jol === level));
      pick.append(el("strong", String(level)), el("span", tag));
      pick.addEventListener("click", () => {
        active.jol = active.jol === level ? null : level;
        studioActions.render();
        document.querySelector<HTMLElement>("#jol-" + level)?.focus();
      });
      scale.append(pick);
    }
    jolBox.append(legend, scale);
    section.append(jolBox);
  }

  // MCQ Mode (keep options visible after feedback for clear comparison!)
  if (card.card_type === "mcq") {
    const optList = el("div", undefined, "option-list");
    card.options.forEach((option, idx) => {
      const letter = String.fromCharCode(65 + idx);
      let cls = "option-btn";
      if (feedback) {
        if (option.option_id === feedback.correct_option_id) cls += " is-correct";
        else if (option.option_id === feedback.selected_option_id && !feedback.is_correct) cls += " is-wrong";
        else cls += " is-muted";
      }
      const optionBtn = el("button", undefined, cls);
      optionBtn.type = "button";
      optionBtn.disabled = runtime.busy || Boolean(feedback);
      const optionText = el("span", undefined, "option-text");
      optionText.append(renderInlineMarkdown(option.text, false, false));
      optionBtn.append(el("span", letter, "option-key"), optionText);
      optionBtn.addEventListener("click", () => void submit({ selected_option_id: option.option_id }));
      optList.append(optionBtn);
    });
    section.append(optList);
  } else if (!feedback && !reveal) {
    const actions = el("div", undefined, "action-row");
    actions.append(btn(active.sentToTutor ? "翻转看参考答案（只读）" : "翻转看解析", () => void operate(async () => {
      active.reveal = await call<Answer>("studio_reveal_card", { card_id: card.card_id });
    }, "正在翻转题卡…"), "btn btn-primary", runtime.busy));
    if (active.sentToTutor) {
      actions.append(btn("切换下一题 →", advanceQueue, "btn btn-ghost", runtime.busy));
    }
    section.append(actions);
    if (active.sentToTutor) {
      section.append(el("div", "已交导师批改，等待导师在对话中评分并更新 FSRS（为避免重复记账，面板自评已锁定）。", "empty-note"));
    }
  } else if (!feedback && reveal) {
    const revealCard = el("div", undefined, "reveal-card");
    const a = kvBlock("参考答案", reveal.answer);
    const r = kvBlock("评分要点", reveal.rubric);
    const q = kvBlock("出处摘录", reveal.source_quote);
    if (a) revealCard.append(a);
    if (r) revealCard.append(r);
    if (q) revealCard.append(q);
    section.append(revealCard);

    if (active.sentToTutor) {
      const notice = el("div", "已交导师批改，等待导师更新 FSRS（面板自评已锁定，避免重复记账）。", "empty-note");
      const actions = el("div", undefined, "action-row");
      actions.append(btn("切换下一题 →", advanceQueue, "btn btn-primary", runtime.busy));
      section.append(notice, actions);
    } else {
      const scoreWrap = el("fieldset", undefined, "jol-box");
      scoreWrap.append(el("legend", "自评回忆质量（点击即写入 FSRS）", "jol-legend"));
      const grid = el("div", undefined, "score-grid");
      const scores: [number, string, string][] = [
        [0, "没想起", "state-fragile"],
        [1, "模糊", "state-confusable"],
        [2, "想起来了", "state-learning"],
        [3, "秒答", "state-mastered"],
      ];
      for (const [val, lbl, tone] of scores) {
        const sBtn = el("button", undefined, "score-btn " + tone);
        sBtn.type = "button";
        sBtn.disabled = runtime.busy;
        sBtn.append(el("strong", String(val)), el("span", lbl));
        sBtn.addEventListener("click", () => void submit({ self_score: val }));
        grid.append(sBtn);
      }
      scoreWrap.append(grid);
      section.append(scoreWrap);
    }
  }

  // Diagnosis Feedback Card after submission
  if (feedback) {
    const tone = feedback.is_correct ? "state-mastered" : "state-fragile";
    const resultCard = el("div", undefined, "result-card " + tone);
    const rHead = el("div", undefined, "result-head");
    const headline = feedback.mode === "mcq"
      ? (feedback.is_correct ? "回答正确 · FSRS 已更新" : "回答有误 · 已记录误解诊断")
      : (feedback.is_correct ? "自评通过 · FSRS 已更新" : "已记入薄弱/错题 · FSRS 已安排重测");
    rHead.append(el("span", headline, "result-title"));
    if (feedback.attempt.fsrs_due) {
      rHead.append(pill("下次复习 " + dateLabel(feedback.attempt.fsrs_due), "pill-neutral"));
    }
    resultCard.append(rHead);

    if (feedback.misconception_tag) {
      const tagRow = el("div", undefined, "action-row");
      tagRow.append(pill("误解标签：" + feedback.misconception_tag, "state-confusable"));
      resultCard.append(tagRow);
    }
    const a = kvBlock("标准解析", feedback.answer);
    const r = kvBlock("评分要点", feedback.rubric);
    const q = kvBlock("出处摘录", feedback.source_quote);
    if (a) resultCard.append(a);
    if (r) resultCard.append(r);
    if (q) resultCard.append(q);

    const footer = el("div", undefined, "action-row");
    if (runtime.state && runtime.state.queue.length > 0) {
      footer.append(btn("下一题 →", advanceQueue, "btn btn-primary btn-sm"));
    }
    if (!feedback.is_correct) {
      const ask = chatBtn(
        "发到对话追问这道错题 ↗",
        "我刚在 Learning Studio 刷「" + item.title + "」(" + item.concept_id + ") 时答错了" +
          (feedback.misconception_tag ? "（触发误解标签：" + feedback.misconception_tag + "）" : "") +
          "，请用苏格拉底方式带我定位原因并出 1 道变式题。",
      );
      if (ask) footer.append(ask);
    }
    resultCard.append(footer);
    section.append(resultCard);
  }

  return section;
}

function submit(grade: { selected_option_id: string } | { self_score: number }) {
  const active = practice.drill;
  if (!active?.item.card || active.feedback || active.sentToTutor) return;
  const revision = runtime.hostRevision;
  return operate(async () => {
    const result = await call<Feedback>("studio_submit_drill", {
      ...scope(),
      ...grade,
      session_id: sessionId,
      jol_confidence: active.jol,
      concept_id: active.item.concept_id,
      card_id: active.item.card!.card_id,
    });
    if (runtime.hostRevision !== revision || practice.drill !== active) return;
    if (result.attempt.suggest_micro_rest) restUntil = Date.now() + 15_000;
    active.feedback = result;
    runtime.hostRevision += 1;
    setState(result.studio_state);
  }, "正在记录作答并更新 FSRS…");
}
