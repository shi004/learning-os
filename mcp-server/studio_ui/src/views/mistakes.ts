import { ERROR_TYPE_LABEL } from "../labels";
import { renderMarkdown } from "../markdown";
import { chatBtn } from "../quote_dock";
import { content, studioActions } from "../state";
import type { Mistake, StudioState } from "../types";
import { btn, dateLabel, el, kvBlock, panel, pill } from "../ui";

export const mistakeState = {
  mistakeConceptFilter: "",
};
export const collapsedMistakes = new Set<string>();

/* ==================== View 4: Two-Column Mistakes & Misconceptions ==================== */

function mistakeKey(item: Mistake, idx: number) {
  return item.attempt_id !== undefined
    ? "a:" + item.attempt_id
    : item.concept_id + "|" + item.created_at + "|" + idx;
}

export function renderMistakes(snapshot: StudioState) {
  const layout = el("div", undefined, "stack");

  const { section: mPanel, head: mHead } = panel("双栏错题本", "左错右正 · 含 L2+ 重提示过关");
  if (!snapshot.mistakes.length) {
    mPanel.append(el("div", "暂无错题或 L2+ 重提示记录，继续保持！", "empty-note"));
  } else {
    // Build concept filter counts
    const conceptCounts = new Map<string, { title: string; count: number }>();
    for (const item of snapshot.mistakes) {
      const prev = conceptCounts.get(item.concept_id);
      if (prev) prev.count += 1;
      else conceptCounts.set(item.concept_id, { title: item.concept_title, count: 1 });
    }
    if (mistakeState.mistakeConceptFilter && !conceptCounts.has(mistakeState.mistakeConceptFilter)) {
      mistakeState.mistakeConceptFilter = "";
    }

    const filtered = snapshot.mistakes
      .map((item, idx) => ({ item, key: mistakeKey(item, idx) }))
      .filter(({ item }) => !mistakeState.mistakeConceptFilter || item.concept_id === mistakeState.mistakeConceptFilter);

    const allCollapsed = filtered.length > 0 && filtered.every(({ key }) => collapsedMistakes.has(key));
    const controls = el("div", undefined, "mistake-controls");

    if (conceptCounts.size > 1) {
      const filterSelect = el("select", undefined, "mistake-filter");
      filterSelect.setAttribute("aria-label", "按概念筛选错题");
      filterSelect.append(new Option("全部概念（" + snapshot.mistakes.length + "）", ""));
      for (const [cid, info] of conceptCounts) {
        filterSelect.append(new Option(info.title + "（" + info.count + "）", cid));
      }
      filterSelect.value = mistakeState.mistakeConceptFilter;
      filterSelect.addEventListener("change", () => {
        mistakeState.mistakeConceptFilter = filterSelect.value;
        studioActions.render();
      });
      controls.append(filterSelect);
    }

    const toggleAllBtn = btn(
      allCollapsed ? "全部展开" : "全部折叠",
      () => {
        if (allCollapsed) {
          for (const { key } of filtered) collapsedMistakes.delete(key);
        } else {
          for (const { key } of filtered) collapsedMistakes.add(key);
        }
        studioActions.render();
        content.querySelector<HTMLButtonElement>("[data-mistake-toggle-all='true']")?.focus({ preventScroll: true });
      },
      "btn btn-ghost btn-sm",
    );
    toggleAllBtn.dataset.mistakeToggleAll = "true";
    controls.append(toggleAllBtn);
    mHead.append(controls);

    const list = el("div", undefined, "ledger-list");
    for (const { item, key } of filtered) {
      const isCollapsed = collapsedMistakes.has(key);
      const card = el("article", undefined, "ledger-card" + (isCollapsed ? " is-collapsed" : ""));
      card.dataset.quotable = "true";
      card.dataset.quoteSource = "双栏错题本「" + item.concept_title + "」(" + item.concept_id + ")";
      const head = el("div", undefined, "ledger-head");
      const meta = el("div", undefined, "drill-meta-row");
      meta.append(
        pill(ERROR_TYPE_LABEL[item.error_type] ?? item.error_type, "state-fragile"),
        pill("得分 " + item.score + "/3", "pill-neutral"),
        pill("提示 L" + item.hint_tier_used, item.hint_tier_used >= 2 ? "state-confusable" : "pill-neutral"),
      );
      if (item.jol_confidence !== null) meta.append(pill("JOL " + item.jol_confidence, "pill-neutral"));

      const titleWrap = el("div", undefined, "drill-title-group");
      titleWrap.append(el("h3", item.concept_title, "ledger-title"), meta);

      const headRight = el("div", undefined, "ledger-head-right");
      headRight.append(el("span", dateLabel(item.created_at), "ledger-time"));
      const toggleBtn = btn(
        isCollapsed ? "展开 ▾" : "收起 ▴",
        () => {
          if (collapsedMistakes.has(key)) collapsedMistakes.delete(key);
          else collapsedMistakes.add(key);
          studioActions.render();
          content.querySelector<HTMLButtonElement>(`[data-mistake-toggle="${CSS.escape(key)}"]`)?.focus({ preventScroll: true });
        },
        "btn btn-ghost btn-sm ledger-toggle",
      );
      toggleBtn.dataset.mistakeToggle = key;
      toggleBtn.setAttribute("aria-expanded", String(!isCollapsed));
      headRight.append(toggleBtn);
      head.append(titleWrap, headRight);
      card.append(head);

      if (!isCollapsed) {
        if (item.prompt) {
          const promptEl = el("div", undefined, "ledger-prompt md-rich");
          promptEl.append(renderMarkdown(item.prompt, { preserveBreaks: true }));
          card.append(promptEl);
        }

        const cols = el("div", undefined, "two-col");
        const wrongCol = el("div", undefined, "col-wrong");
        const wrongBody = el("div", undefined, "col-body md-rich");
        wrongBody.append(renderMarkdown(item.user_answer_excerpt || "（未记录文字作答）", { preserveBreaks: true }));
        wrongCol.append(el("span", "误区 / 当时作答", "col-label"), wrongBody);

        const rightCol = el("div", undefined, "col-right");
        const rightBody = el("div", undefined, "col-body md-rich");
        rightBody.append(renderMarkdown(item.correction || item.answer || "（待补充解析）", { preserveBreaks: true }));
        rightCol.append(el("span", "正解与防复发要点", "col-label"), rightBody);
        if (item.answer && item.answer !== item.correction) {
          const ans = kvBlock("参考答案", item.answer);
          if (ans) rightCol.append(ans);
        }
        if (item.prerequisites.length) {
          const prereqWrap = el("div", undefined, "chip-wrap");
          for (const p of item.prerequisites) prereqWrap.append(pill("先修：" + p.title, "pill-neutral"));
          rightCol.append(prereqWrap);
        }
        cols.append(wrongCol, rightCol);
        card.append(cols);

        const retry = chatBtn(
          "发到对话重练这题 ↗",
          "请帮我重练错题「" + item.concept_title + "」(" + item.concept_id + ")，并针对我的错因出 1 道变式题。" +
            (item.prompt ? "\n原题：" + item.prompt : "") +
            (item.user_answer_excerpt ? "\n当时作答：" + item.user_answer_excerpt : ""),
        );
        if (retry) {
          const foot = el("div", undefined, "action-row");
          foot.append(retry);
          card.append(foot);
        }
      }
      list.append(card);
    }
    mPanel.append(list);
  }

  const { section: miscPanel } = panel("跨科目高频误解账本", "持续追踪重复踩坑模式");
  if (!snapshot.misconceptions.length) {
    miscPanel.append(el("div", "当前暂无活跃的高频误解记录。", "empty-note"));
  } else {
    const list = el("div", undefined, "ledger-list");
    for (const item of snapshot.misconceptions) {
      const card = el("article", undefined, "ledger-card");
      const head = el("div", undefined, "ledger-head");
      const badges = el("div", undefined, "drill-meta-row");
      badges.append(
        pill("出现 " + item.occurrence_count + " 次", "state-fragile"),
        pill(item.scope === "cross_subject" ? "跨科目" : "本科目", "state-confusable"),
      );
      head.append(el("h3", item.title, "ledger-title"), badges);
      card.append(head);

      const cols = el("div", undefined, "two-col");
      const pat = el("div", undefined, "col-wrong");
      const patBody = el("div", undefined, "col-body md-rich");
      patBody.append(renderMarkdown(item.pattern || "—", { preserveBreaks: true }));
      pat.append(el("span", "典型错误模式", "col-label"), patBody);

      const cor = el("div", undefined, "col-right");
      const corBody = el("div", undefined, "col-body md-rich");
      corBody.append(renderMarkdown(item.correction || "—", { preserveBreaks: true }));
      cor.append(el("span", "纠偏与辨析要点", "col-label"), corBody);
      cols.append(pat, cor);
      card.append(cols);

      const fix = chatBtn(
        "发到对话专项纠偏 ↗",
        "请帮我专项纠正这个高频误解：「" + item.title + "」\n典型错误模式：" + item.pattern,
      );
      if (fix) {
        const foot = el("div", undefined, "action-row");
        foot.append(fix);
        card.append(foot);
      }
      list.append(card);
    }
    miscPanel.append(list);
  }

  layout.append(mPanel, miscPanel);
  return layout;
}
