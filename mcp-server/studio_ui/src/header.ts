import { refresh, syncVault } from "./controller";
import { repositionQuotePopover } from "./quote_dock";
import { applyReadScale, READ_SCALE_MAX, READ_SCALE_MIN, READ_SCALE_STEP, readScale } from "./reading_preferences";
import { chrome, runtime, scope } from "./state";
import { type View, views } from "./types";
import { btn, el, svg } from "./ui";

function brandLogo() {
  const wrap = el("div", undefined, "brand-mark");
  const icon = svg("svg", { viewBox: "0 0 20 20", fill: "none", "aria-hidden": "true" });
  icon.append(
    svg("path", { d: "M5 6.5 L14.5 10 L5 14", stroke: "currentColor", "stroke-width": 1.6, "stroke-linecap": "round" }),
    svg("circle", { cx: 5, cy: 6.5, r: 2.3, fill: "currentColor" }),
    svg("circle", { cx: 14.5, cy: 10, r: 2.5, fill: "currentColor" }),
    svg("circle", { cx: 5, cy: 14, r: 2.1, fill: "currentColor", opacity: 0.7 }),
  );
  wrap.append(icon);
  return wrap;
}

export function renderHeader() {
  const topbar = el("div", undefined, "topbar");
  const brand = el("div", undefined, "brand");
  const brandText = el("div", undefined, "brand-text");
  const activeSubject = runtime.state?.subjects.find((s) => s.subject_id === runtime.state?.active_subject_id);
  const subText = !runtime.state
    ? "本地 FSRS-6 认知工作台"
    : activeSubject
      ? activeSubject.title + " · " + activeSubject.concept_count + " 个概念"
      : "全部科目 · 共 " + runtime.state.analytics.totals.total + " 个概念";
  brandText.append(el("h1", "Learning Studio", "brand-title"), el("span", subText, "brand-sub"));
  brand.append(brandLogo(), brandText);

  const toolbar = el("div", undefined, "toolbar");
  const select = el("select", undefined, "subject-select");
  select.setAttribute("aria-label", "选择科目");
  select.append(new Option("全部科目", ""));
  for (const subject of runtime.state?.subjects ?? []) {
    const suffix = subject.due_count > 0 ? "（" + subject.due_count + " 到期）" : "（" + subject.concept_count + "）";
    select.append(new Option(subject.title + suffix, subject.subject_id));
  }
  select.value = scope().subject_id ?? "";
  select.disabled = runtime.busy || !runtime.connected || !runtime.state?.subjects.length;
  select.addEventListener("change", () => void refresh({ ...scope(), subject_id: select.value || null }));

  const scaleGroup = el("div", undefined, "scale-group");
  scaleGroup.setAttribute("role", "group");
  scaleGroup.setAttribute("aria-label", "阅读字号调节");
  function updateScaleControls() {
    const percent = Math.round(readScale * 100) + "%";
    zoomOut.disabled = readScale <= READ_SCALE_MIN;
    zoomIn.disabled = readScale >= READ_SCALE_MAX;
    zoomReset.disabled = readScale === 1;
    zoomReset.textContent = percent;
    zoomReset.setAttribute("aria-label", "当前阅读字号 " + percent + "，点击复位");
    repositionQuotePopover();
  }

  const changeScale = (next: number) => {
    applyReadScale(next);
    updateScaleControls();
  };
  const zoomOut = btn("A−", () => changeScale(readScale - READ_SCALE_STEP), "scale-btn");
  zoomOut.title = "缩小阅读字号";
  zoomOut.setAttribute("aria-label", "缩小阅读字号");

  const zoomReset = btn("", () => changeScale(1), "scale-readout");
  zoomReset.title = "点击恢复默认 100% 字号";

  const zoomIn = btn("A+", () => changeScale(readScale + READ_SCALE_STEP), "scale-btn");
  zoomIn.title = "放大阅读字号";
  zoomIn.setAttribute("aria-label", "放大阅读字号");
  updateScaleControls();
  scaleGroup.append(zoomOut, zoomReset, zoomIn);

  toolbar.append(
    select,
    scaleGroup,
    btn("刷新", () => void refresh(), "btn btn-ghost", runtime.busy || !runtime.connected),
    btn("同步 Obsidian", () => void syncVault(), "btn", runtime.busy || !runtime.connected),
  );
  topbar.append(brand, toolbar);

  const children: HTMLElement[] = [topbar];

  if (runtime.state && runtime.state.subjects.length > 0) {
    const kpi = el("div", undefined, "kpi-strip");
    const totals = runtime.state.analytics.totals;
    const masteredPct = totals.total ? Math.round((totals.mastered / totals.total) * 100) : 0;
    const chips: [string, string, string, string, View][] = [
      ["今日待练", String(runtime.state.queue.length), "穿插队列", "state-accent", "today"],
      ["已掌握", totals.mastered + "/" + totals.total, "掌握率 " + masteredPct + "%", "state-mastered", "dag"],
      [
        "遗忘预警",
        String(runtime.state.analytics.at_risk.length),
        runtime.state.analytics.at_risk.length ? "R < 85% 需巩固" : "记忆稳定",
        runtime.state.analytics.at_risk.length ? "state-fragile" : "state-mastered",
        "analytics",
      ],
      [
        "跨夜复测",
        String(runtime.state.analytics.overnight_pending.length),
        "12h 认证待解锁",
        "state-learning",
        "analytics",
      ],
    ];
    for (const [label, value, sub, tone, targetView] of chips) {
      const chip = el("button", undefined, "kpi-chip " + tone);
      chip.type = "button";
      const lbl = el("span", undefined, "kpi-label");
      lbl.append(el("span", undefined, "kpi-dot"), document.createTextNode(label));
      chip.append(lbl, el("strong", value, "kpi-value"), el("span", sub, "kpi-sub"));
      chip.addEventListener("click", () => {
        if (scope().view !== targetView) void refresh({ ...scope(), view: targetView });
      });
      kpi.append(chip);
    }
    children.push(kpi);
  }

  const tabs = el("nav", undefined, "tabs");
  tabs.setAttribute("aria-label", "工作台视图");
  const counts: Record<View, number | null> = {
    today: runtime.state ? runtime.state.queue.length : null,
    dag: runtime.state ? runtime.state.dag.nodes.length : null,
    analytics: runtime.state ? runtime.state.analytics.at_risk.length + runtime.state.analytics.jol_alerts.length : null,
    mistakes: runtime.state ? runtime.state.mistakes.length : null,
    lectures: runtime.state ? runtime.state.lectures.length : null,
  };
  for (const [view, label] of views) {
    const tab = el("button", undefined, "tab-btn");
    tab.type = "button";
    tab.disabled = runtime.busy || !runtime.connected;
    tab.append(document.createTextNode(label));
    const badgeVal = counts[view];
    if (badgeVal !== null && badgeVal > 0) tab.append(el("span", String(badgeVal), "tab-count"));
    if (scope().view === view) tab.setAttribute("aria-current", "page");
    tab.addEventListener("click", () => {
      if (scope().view !== view) void refresh({ ...scope(), view });
    });
    tabs.append(tab);
  }
  children.push(tabs);
  chrome.replaceChildren(...children);
}
