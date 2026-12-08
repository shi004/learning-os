import { MASTERY_LABEL } from "../labels";
import { type Analytics, masteryOrder } from "../types";
import { el, panel, pct, pill, signed, svg } from "../ui";

/* ==================== View 3: FSRS & JOL Analytics ==================== */

export function renderAnalytics(analytics: Analytics) {
  const layout = el("div", undefined, "bento-grid");

  // 1. Mastery Distribution
  const { section: distPanel } = panel("掌握度分布", "共 " + analytics.totals.total + " 个概念");
  const total = analytics.totals.total || 1;
  const stacked = el("div", undefined, "stacked-bar");
  for (const key of masteryOrder) {
    const val = analytics.totals[key];
    if (val <= 0) continue;
    const seg = el("div", undefined, "stacked-seg state-" + key);
    seg.style.width = ((val / total) * 100).toFixed(2) + "%";
    seg.title = MASTERY_LABEL[key] + "：" + val;
    stacked.append(seg);
  }
  distPanel.append(stacked);

  const tiles = el("div", undefined, "stat-tiles");
  for (const key of masteryOrder) {
    const val = analytics.totals[key];
    const tile = el("div", undefined, "stat-tile state-" + key);
    const left = el("span", undefined, "stat-tile-left");
    left.append(el("span", undefined, "kpi-dot"), document.createTextNode(MASTERY_LABEL[key]));
    const ratio = analytics.totals.total ? " (" + Math.round((val / analytics.totals.total) * 100) + "%)" : "";
    tile.append(left, el("strong", val + ratio, "stat-tile-val"));
    tiles.append(tile);
  }
  distPanel.append(tiles);

  if (analytics.subjects_breakdown.length > 1) {
    const sList = el("ul", undefined, "subject-rows");
    for (const s of analytics.subjects_breakdown) {
      const row = el("li", undefined, "insight-row");
      const top = el("div", undefined, "insight-top");
      const sTotal = masteryOrder.reduce((acc, k) => acc + s.counts[k], 0);
      top.append(el("span", s.title, "insight-name"), el("span", "已掌握 " + s.counts.mastered + "/" + sTotal, "muted"));
      row.append(top);
      sList.append(row);
    }
    distPanel.append(sList);
  }

  // 2. Recall Alerts R < 0.85
  const { section: riskPanel } = panel("濒临遗忘预警", "可回忆度 R < 85%");
  if (!analytics.at_risk.length) {
    riskPanel.append(el("div", "当前没有低于 85% 阈值的已复习概念，记忆状态良好。", "empty-note"));
  } else {
    const rList = el("ul", undefined, "insight-list");
    for (const item of analytics.at_risk) {
      const tone = item.retrievability < 0.6 ? "state-fragile" : "state-confusable";
      const li = el("li", undefined, "insight-row " + tone);
      const top = el("div", undefined, "insight-top");
      top.append(el("span", item.title, "insight-name"), el("span", pct(item.retrievability), "insight-num"));
      const track = el("div", undefined, "meter-track");
      const fill = el("div", undefined, "meter-fill");
      fill.style.width = Math.max(4, Math.round(item.retrievability * 100)) + "%";
      track.append(fill);
      li.append(top, track);
      rList.append(li);
    }
    riskPanel.append(rList);
  }

  // 3. JOL Calibration
  const { section: jolPanel } = panel("JOL 信心校准偏差", "+1.0 以上为过度自信");
  if (!analytics.jol_series.length) {
    jolPanel.append(el("div", "暂无 JOL 把握度记录，在刷卡时点选 1–5 即可生成校准曲线。", "empty-note"));
  } else {
    const headTicks = el("div", undefined, "jol-axis-head");
    headTicks.append(el("span", "偏保守 (-4)"), el("span", "校准精准 (0)"), el("span", "过度自信 (+4)"));
    jolPanel.append(headTicks);

    const alertSet = new Set(analytics.jol_alerts.map((item) => item.concept_id));
    for (const item of analytics.jol_series) {
      const isAlert = alertSet.has(item.concept_id);
      const row = el("div", undefined, "jol-row");
      const name = el("span", item.title, "jol-row-name");
      name.title = item.title;
      const clamped = Math.max(-4, Math.min(4, item.jol_bias_ema));
      const w = Math.max(2, Math.abs(clamped) * 12.5);
      const chart = svg("svg", { viewBox: "0 0 100 14", "aria-hidden": "true" });
      chart.append(
        svg("rect", { x: 0, y: 3, width: 100, height: 8, rx: 4, class: "jol-track" }),
        svg("rect", {
          x: clamped < 0 ? 50 - w : 50,
          y: 3,
          width: w,
          height: 8,
          rx: 2,
          class: isAlert ? "jol-alert" : "jol-bias",
        }),
        svg("line", { x1: 50, x2: 50, y1: 1, y2: 13, class: "axis" }),
      );
      row.append(name, chart, el("span", signed(item.jol_bias_ema), "jol-row-val" + (isAlert ? " alert" : "")));
      jolPanel.append(row);
    }
    if (analytics.jol_alerts.length) {
      const alertRow = el("div", undefined, "chip-wrap");
      for (const item of analytics.jol_alerts) {
        alertRow.append(pill("过度自信：" + item.title + " " + signed(item.jol_bias_ema), "state-fragile"));
      }
      jolPanel.append(alertRow);
    }
  }

  // 4. 12-hour Overnight Retest
  const { section: nightPanel } = panel("12h 跨夜复测待认证", "通过后解锁已掌握");
  if (!analytics.overnight_pending.length) {
    nightPanel.append(el("div", "暂无等待跨夜巩固认证的概念。", "empty-note"));
  } else {
    const nList = el("ul", undefined, "insight-list");
    for (const item of analytics.overnight_pending) {
      const tone = item.ready_for_retest ? "state-mastered" : "state-learning";
      const li = el("li", undefined, "insight-row " + tone);
      const top = el("div", undefined, "insight-top");
      const clockEl = el("time", "", "pill " + tone);
      clockEl.dateTime = item.earliest_retest_at;
      clockEl.dataset.retest = "";
      top.append(el("span", item.title, "insight-name"), clockEl);
      const elapsedPct = Math.min(100, Math.max(5, Math.round(((12 - item.hours_remaining) / 12) * 100)));
      const track = el("div", undefined, "meter-track");
      const fill = el("div", undefined, "meter-fill");
      fill.style.width = elapsedPct + "%";
      track.append(fill);
      li.append(top, track);
      nList.append(li);
    }
    nightPanel.append(nList);
  }

  layout.append(distPanel, riskPanel, jolPanel, nightPanel);
  return layout;
}

export function updateRetests() {
  for (const clockEl of document.querySelectorAll<HTMLTimeElement>("[data-retest]")) {
    const remaining = Math.ceil((Date.parse(clockEl.dateTime) - Date.now()) / 1000);
    if (remaining <= 0) {
      clockEl.textContent = "已可复测认证 ✓";
      clockEl.className = "pill state-mastered";
    } else {
      const hours = Math.floor(remaining / 3600);
      const minutes = Math.floor((remaining % 3600) / 60);
      const secs = remaining % 60;
      clockEl.textContent = "还剩 " + hours + "h " + minutes + "m " + secs + "s";
    }
  }
}
