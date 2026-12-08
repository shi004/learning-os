import { openLecture, refresh, syncVault } from "../controller";
import { mermaidIsDark } from "../host";
import { MASTERY_LABEL } from "../labels";
import { hydrateMermaidBlocks, renderMarkdown } from "../markdown";
import { chatBtn } from "../quote_dock";
import { runtime, scope, studioActions } from "../state";
import type { ConceptLink, Graph, GraphNode, StudioState, SubjectGraph } from "../types";
import { btn, dateLabel, el, kvBlock, panel, pct, pill, signed, svg, truncateVisual } from "../ui";
import { practice } from "./today";

export const graphState = {
  graphSelection: undefined as string | undefined,
  graphFocus: undefined as string | undefined,
  graphNeedsFit: true,
  allGraphView: "subjects" as "subjects" | "concepts",
  subjectGraphSelection: undefined as string | undefined,
  subjectGraphNeedsFit: true,
  activeResizeObserver: undefined as ResizeObserver | undefined,
};
let showConfusable = false;
let showTransitive = false;
export const camera = { x: 24, y: 24, scale: 1 };
const subjectCamera = { x: 24, y: 24, scale: 1 };
const MIN_ZOOM = 0.1;

/* ==================== View 2: Interactive SVG Knowledge DAG ==================== */

function graphViewport(label: string, viewCamera: typeof camera, fit: () => void) {
  const zoomReadout = el("span", "", "zoom-readout");
  const viewport = svg("svg", { class: "graph-svg", "aria-label": label, tabindex: 0 });
  const pattern = svg("pattern", { id: "dag-dots", width: 20, height: 20, patternUnits: "userSpaceOnUse" });
  pattern.append(svg("circle", { cx: 2, cy: 2, r: 1, class: "grid-dot" }));
  const defs = svg("defs");
  defs.append(pattern);
  for (const [id, cls] of [["arrow-default", "arrow-head"], ["arrow-active", "arrow-head-active"]]) {
    const arrow = svg("marker", {
      id, viewBox: "0 0 10 10", refX: 8.5, refY: 5, markerWidth: 6.5, markerHeight: 6.5, orient: "auto",
    });
    arrow.append(svg("path", { d: "M 1 1.5 L 9 5 L 1 8.5 z", class: cls }));
    defs.append(arrow);
  }
  const world = svg("g", { class: "graph-world" });
  const edgeLayer = svg("g");
  const nodeLayer = svg("g");
  world.append(edgeLayer, nodeLayer);
  viewport.append(defs, svg("rect", { width: "100%", height: "100%", fill: "url(#dag-dots)" }), world);
  const applyCamera = () => {
    world.setAttribute("transform", "translate(" + viewCamera.x + " " + viewCamera.y + ") scale(" + viewCamera.scale + ")");
    zoomReadout.textContent = Math.round(viewCamera.scale * 100) + "%";
  };
  const zoom = (factor: number, x = (viewport.clientWidth || 600) / 2, y = (viewport.clientHeight || 360) / 2) => {
    const floor = factor < 1 ? Math.min(MIN_ZOOM, viewCamera.scale) : MIN_ZOOM;
    const scale = Math.max(floor, Math.min(2.4, viewCamera.scale * factor));
    if (scale === viewCamera.scale) return;
    viewCamera.x = x - ((x - viewCamera.x) * scale) / viewCamera.scale;
    viewCamera.y = y - ((y - viewCamera.y) * scale) / viewCamera.scale;
    viewCamera.scale = scale;
    applyCamera();
  };
  const zoomControls = el("div", undefined, "zoom-group");
  zoomControls.append(
    btn("−", () => zoom(0.82), "btn btn-sm"),
    zoomReadout,
    btn("+", () => zoom(1.22), "btn btn-sm"),
    btn("适应视图", fit, "btn btn-ghost btn-sm"),
  );
  viewport.addEventListener("wheel", (event) => {
    if (!event.ctrlKey && !event.metaKey) return;
    event.preventDefault();
    const bounds = viewport.getBoundingClientRect();
    zoom(event.deltaY < 0 ? 1.14 : 1 / 1.14, event.clientX - bounds.left, event.clientY - bounds.top);
  }, { passive: false });
  let drag: { id: number; x: number; y: number } | undefined;
  viewport.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || (event.target as Element).closest(".graph-node")) return;
    drag = { id: event.pointerId, x: event.clientX - viewCamera.x, y: event.clientY - viewCamera.y };
    viewport.setPointerCapture(event.pointerId);
  });
  viewport.addEventListener("pointermove", (event) => {
    if (drag?.id !== event.pointerId) return;
    viewCamera.x = event.clientX - drag.x;
    viewCamera.y = event.clientY - drag.y;
    applyCamera();
  });
  viewport.addEventListener("lostpointercapture", () => { drag = undefined; });
  viewport.addEventListener("keydown", (event) => {
    if (event.target !== viewport) return;
    const moves: Record<string, [number, number]> = {
      ArrowLeft: [48, 0], ArrowRight: [-48, 0], ArrowUp: [0, 48], ArrowDown: [0, -48],
    };
    const move = moves[event.key];
    if (!move) return;
    event.preventDefault();
    viewCamera.x += move[0];
    viewCamera.y += move[1];
    applyCamera();
  });
  applyCamera();
  return { viewport, world, edgeLayer, nodeLayer, zoomControls, applyCamera };
}

function whenGraphVisible(viewport: SVGSVGElement, callback: () => void) {
  const run = () => {
    if (!viewport.isConnected || viewport.clientWidth < 40) return false;
    callback();
    return true;
  };
  window.requestAnimationFrame(() => {
    if (!viewport.isConnected || run() || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      if (run()) {
        observer.disconnect();
        if (graphState.activeResizeObserver === observer) graphState.activeResizeObserver = undefined;
      }
    });
    graphState.activeResizeObserver = observer;
    observer.observe(viewport);
  });
}

export function renderKnowledgeGraph(current: StudioState) {
  if (current.active_subject_id !== null) return renderGraph(current.dag, false);
  const shell = el("div", undefined, "dag-shell");
  const toggle = el("div", undefined, "graph-segments");
  toggle.setAttribute("role", "group");
  toggle.setAttribute("aria-label", "图谱范围");
  for (const [value, label] of [["subjects", "科目关系"], ["concepts", "全部概念"]] as const) {
    const button = btn(label, () => {
      graphState.allGraphView = value;
      studioActions.render();
    }, "btn btn-sm", runtime.busy);
    button.setAttribute("aria-pressed", String(graphState.allGraphView === value));
    toggle.append(button);
  }
  shell.append(toggle, graphState.allGraphView === "subjects"
    ? renderSubjectGraph(current.subject_graph, current.dag.nodes)
    : renderGraph(current.dag, true));
  return shell;
}

const EXTERNAL_ROLE = { prereq: "跨科先修", dependent: "跨科延伸", confusable: "跨科易混" };

function renderSubjectGraph(graph: SubjectGraph, concepts: GraphNode[]) {
  const { section } = panel("科目关系网", graph.nodes.length + " 个科目");
  if (!graph.nodes.length) {
    section.append(el("div", "暂无科目。", "empty-note"));
    return section;
  }
  const nodeW = 218, nodeH = 82, colGap = 408, rowGap = 128;
  const positions = new Map(graph.nodes.map((node) => [
    node.subject_id, { x: node.layer * colGap + 24, y: node.row * rowGap + 24, layer: node.layer },
  ]));
  const subjects = new Map(graph.nodes.map((node) => [node.subject_id, node]));
  const owners = new Map(concepts.map((node) => [node.concept_id, node.subject_id]));
  const cards = new Map<string, SVGGElement>();
  const stage = el("div", undefined, "dag-stage subject-stage");
  const drawer = el("aside", undefined, "graph-drawer subject-drawer");
  drawer.setAttribute("aria-label", "科目详情");
  const { viewport, world, edgeLayer, nodeLayer, zoomControls, applyCamera } =
    graphViewport("科目关系图", subjectCamera, () => fit());
  viewport.classList.add("subject-graph-svg");

  function fit() {
    const box = world.getBBox();
    const width = viewport.clientWidth, height = viewport.clientHeight;
    const rawScale = Math.min(1.15, (width - 36) / Math.max(1, box.width), (height - 36) / Math.max(1, box.height));
    const scale = Math.max(0.02, Number.isFinite(rawScale) ? rawScale : 1);
    Object.assign(subjectCamera, {
      scale, x: (width - box.width * scale) / 2 - box.x * scale,
      y: (height - box.height * scale) / 2 - box.y * scale,
    });
    applyCamera();
  }

  const laneByColumn = new Map<number, number>();
  let topLanes = 0;
  const edges = graph.edges.map((edge) => {
    const start = positions.get(edge.from)!;
    const end = positions.get(edge.to)!;
    const related = edge.relation_type === "related";
    const y1 = start.y + nodeH / 2 + (related ? 12 : 0);
    const y2 = end.y + nodeH / 2 + (related ? 12 : 0);
    let d: string, labelX: number, labelY: number;
    if (start.layer === end.layer) {
      const side = start.x + nodeW;
      const lane = laneByColumn.get(start.layer) ?? 0;
      laneByColumn.set(start.layer, lane + 1);
      const bend = side + 56 + (lane % 5) * 16;
      d = `M ${side} ${y1} C ${bend + 20} ${y1}, ${bend + 20} ${y2}, ${side} ${y2}`;
      labelX = bend;
      labelY = (y1 + y2) / 2 - 5;
    } else {
      const dir = Math.sign(end.layer - start.layer);
      const x1 = start.x + (dir > 0 ? nodeW : 0);
      const x2 = end.x + (dir < 0 ? nodeW : 0);
      labelX = (x1 + x2) / 2;
      if (Math.abs(end.layer - start.layer) > 1) {
        const lane = -18 - topLanes++ * 25;
        const bend1 = x1 + dir * (related ? 52 : 36), bend2 = x2 - dir * (related ? 52 : 36);
        d = `M ${x1} ${y1} H ${bend1} V ${lane} H ${bend2} V ${y2} H ${x2}`;
        labelY = lane - 7;
      } else {
        const dx = (x2 - x1) * 0.45;
        d = `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
        labelY = (y1 + y2) / 2 + (related ? 13 : -8);
      }
    }
    const group = svg("g", { class: "subject-edge" });
    const path = svg("path", { d, class: related ? "edge-related" : "edge-prereq" });
    if (!related) path.setAttribute("marker-end", "url(#arrow-default)");
    group.append(path);
    const label = [edge.concept_link_count ? edge.concept_link_count + " 概念" : "", edge.note].filter(Boolean).join(" · ");
    if (label) {
      const title = svg("title");
      title.textContent = label;
      const text = svg("text", { x: labelX, y: labelY, "text-anchor": "middle", class: "subject-edge-label" });
      text.textContent = truncateVisual(label.replace(/\s+/g, " "), 22);
      group.append(title, text);
    }
    edgeLayer.append(group);
    return { edge, group, path };
  });

  function selectSubject(id?: string) {
    const subject = id ? subjects.get(id) : undefined;
    graphState.subjectGraphSelection = subject?.subject_id;
    drawer.hidden = !subject;
    drawer.replaceChildren();
    stage.classList.toggle("has-selection", Boolean(subject));
    const neighbors = new Set([id]);
    for (const { edge, group, path } of edges) {
      const active = edge.from === id || edge.to === id;
      if (active) {
        neighbors.add(edge.from);
        neighbors.add(edge.to);
      }
      group.classList.toggle("edge-dim", Boolean(subject) && !active);
      path.classList.toggle("edge-active", active);
      if (edge.relation_type === "prerequisite") {
        path.setAttribute("marker-end", active ? "url(#arrow-active)" : "url(#arrow-default)");
      }
    }
    for (const [key, shape] of cards) {
      shape.setAttribute("aria-pressed", String(key === id));
      shape.classList.toggle("node-dim", Boolean(subject) && !neighbors.has(key));
    }
    if (!subject) return;
    const head = el("div", undefined, "drawer-head");
    head.append(el("h3", subject.title, "drawer-title"), btn("关闭", () => selectSubject(), "btn btn-ghost btn-sm"));
    drawer.append(head);
    const goal = kvBlock("学习目标", subject.goal);
    if (goal) drawer.append(goal);
    const stats = el("div", undefined, "mini-stats");
    for (const [label, value] of [
      ["已掌握", subject.counts.mastered + "/" + subject.concept_count], ["待练", String(subject.due_count)],
      ["学习中", String(subject.counts.learning)], ["薄弱", String(subject.counts.fragile)],
    ]) {
      const cell = el("div", undefined, "mini-stat");
      cell.append(el("span", label), el("strong", value));
      stats.append(cell);
    }
    drawer.append(stats);
    for (const [label, ids] of [
      ["先修科目", subject.prerequisites], ["后续延伸", subject.dependents], ["平行关联", subject.related],
    ] as const) {
      if (!ids.length) continue;
      const group = el("div", undefined, "rel-group");
      const chips = el("div", undefined, "chip-wrap");
      for (const key of ids) chips.append(btn(subjects.get(key)?.title ?? key, () => selectSubject(key), "btn btn-sm"));
      group.append(el("span", label, "rel-label"), chips);
      drawer.append(group);
    }
    const links = new Map<string, ConceptLink>();
    for (const { edge } of edges) {
      if (edge.from !== id && edge.to !== id) continue;
      for (const link of edge.concept_links) {
        links.set(JSON.stringify([link.from_concept_id, link.to_concept_id, link.relation_type]), link);
      }
    }
    if (links.size) {
      const group = el("div", undefined, "rel-group subject-concept-links");
      group.append(el("span", "跨科概念关联", "rel-label"));
      for (const link of links.values()) {
        const pair = el("div", undefined, "chip-wrap subject-concept-pair");
        for (const [key, title] of [[link.from_concept_id, link.from_title], [link.to_concept_id, link.to_title]]) {
          if (pair.childElementCount) pair.append(el("span", link.relation_type === "prerequisite" ? "→" : "↔", "muted"));
          const owner = owners.get(key);
          pair.append(btn(title, () => {
            if (owner) void refresh({ subject_id: owner, view: "dag" }, { concept: key });
          }, "btn btn-sm", runtime.busy || !owner));
        }
        group.append(pair);
      }
      drawer.append(group);
    }
    drawer.append(btn("进入该科目概念图谱 →", () => void refresh(
      { subject_id: subject.subject_id, view: "dag" },
    ), "btn btn-primary subject-enter", runtime.busy));
    void hydrateMermaidBlocks(drawer, mermaidIsDark());
    window.requestAnimationFrame(() => {
      if (!viewport.isConnected || graphState.subjectGraphSelection !== subject.subject_id) return;
      const { x, y } = positions.get(subject.subject_id)!;
      const scale = subjectCamera.scale;
      if (x * scale + subjectCamera.x < 8 || (x + nodeW) * scale + subjectCamera.x > viewport.clientWidth - 8 ||
          y * scale + subjectCamera.y < 8 || (y + nodeH) * scale + subjectCamera.y > viewport.clientHeight - 8) {
        subjectCamera.x = (viewport.clientWidth - nodeW * scale) / 2 - x * scale;
        subjectCamera.y = (viewport.clientHeight - nodeH * scale) / 2 - y * scale;
        applyCamera();
      }
    });
  }

  for (const node of graph.nodes) {
    const { x, y } = positions.get(node.subject_id)!;
    const mastery = "已掌握 " + node.counts.mastered + "/" + node.concept_count;
    const due = "待练 " + node.due_count;
    const shape = svg("g", {
      transform: "translate(" + x + " " + y + ")", class: "graph-node subject-node", role: "button", tabindex: 0,
      "aria-label": [node.title, mastery, due].join("，"),
    });
    const text = (textValue: string, attrs: Record<string, string | number>) => {
      const element = svg("text", attrs);
      element.textContent = textValue;
      return element;
    };
    const width = nodeW - 28;
    const progress = node.concept_count ? node.counts.mastered / node.concept_count : 0;
    shape.append(
      svg("rect", { width: nodeW, height: nodeH, rx: 10, class: "node-card" }),
      text(truncateVisual(node.title, 21), { x: 14, y: 26, class: "node-title" }),
      svg("rect", { x: 14, y: 37, width, height: 6, rx: 3, class: "subject-progress-track" }),
      svg("rect", { x: 14, y: 37, width: width * progress, height: 6, rx: 3, class: "subject-progress" }),
      text(mastery, { x: 14, y: 63, class: "node-meta" }),
      text(due, { x: nodeW - 14, y: 63, "text-anchor": "end", class: "node-meta" }),
    );
    shape.addEventListener("click", () => selectSubject(node.subject_id));
    shape.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        selectSubject(node.subject_id);
      }
    });
    cards.set(node.subject_id, shape);
    nodeLayer.append(shape);
  }
  const toolbar = el("div", undefined, "dag-toolbar");
  const legend = el("div", undefined, "legend-row");
  legend.append(pill("实线=先修"), pill("虚线=平行关联"));
  toolbar.append(legend, zoomControls);
  stage.append(viewport, drawer);
  section.append(toolbar, stage);
  selectSubject(graphState.subjectGraphSelection);
  if (graphState.subjectGraphNeedsFit) whenGraphVisible(viewport, () => {
    graphState.subjectGraphNeedsFit = false;
    fit();
  });
  return section;
}

function conceptSubjectBadge(node: GraphNode, allSubjects: boolean) {
  if (!node.external_role && !allSubjects) return "";
  const title = node.subject_title || node.subject_id;
  return node.external_role ? title + " · " + EXTERNAL_ROLE[node.external_role] : title;
}

function renderGraph(graph: Graph, allSubjects: boolean) {
  let corePrereq = 0;
  let transitiveCount = 0;
  let confusableCount = 0;
  for (const edge of graph.edges) {
    if (edge.relation_type === "confusable") confusableCount += 1;
    else if (edge.is_transitive) transitiveCount += 1;
    else corePrereq += 1;
  }
  const hiddenParts: string[] = [];
  if (transitiveCount) hiddenParts.push(transitiveCount + " 冗余");
  if (confusableCount) hiddenParts.push(confusableCount + " 易混");
  const graphSub = graph.nodes.length + " 个概念 · " + corePrereq + " 条主干先修" +
    (hiddenParts.length ? "（默认折叠 " + hiddenParts.join(" / ") + "）" : "");
  const { section } = panel("知识依赖图（DAG）", graphSub);
  if (!graph.nodes.length) {
    section.append(el("div", "当前范围暂无概念节点。", "empty-note"));
    return section;
  }

  const nodeW = 196;
  const nodeH = allSubjects || graph.nodes.some((node) => node.is_external) ? 84 : 66;
  const colGap = 272;
  const rowGap = nodeH + 30;

  const columnBottom = new Map<number, number>();
  const positions = new Map<string, { x: number; y: number; layer: number }>();
  for (const node of graph.nodes) {
    const y = node.row * rowGap + 24;
    columnBottom.set(node.layer, Math.max(columnBottom.get(node.layer) ?? 0, y + nodeH));
    positions.set(node.concept_id, { x: node.layer * colGap + 24, y, layer: node.layer });
  }

  const toolbar = el("div", undefined, "dag-toolbar");
  const legend = el("div", undefined, "legend-row");
  legend.append(
    pill("未开始", "state-new"),
    pill("学习中", "state-learning"),
    pill("已掌握", "state-mastered"),
    pill("薄弱", "state-fragile"),
    pill("实线=先修", "pill-neutral"),
  );

  const { viewport, edgeLayer, nodeLayer, zoomControls, applyCamera } =
    graphViewport("知识先修依赖图", camera, () => fit());

  const edgeEls: { el: SVGPathElement; edge: Graph["edges"][number]; laneY?: number }[] = [];
  const laneCounts = { top: 0, bottom: 0 };
  const prereqPairs = new Set(
    graph.edges
      .filter((e) => e.relation_type === "prerequisite")
      .map((e) => e.from + "\0" + e.to),
  );
  for (const edge of graph.edges) {
    const start = positions.get(edge.from);
    const end = positions.get(edge.to);
    if (!start || !end) continue;
    let d: string, laneY: number | undefined;
    const isPrereq = edge.relation_type === "prerequisite";
    const y1 = start.y + nodeH / 2;
    const y2 = end.y + nodeH / 2;
    if (start.layer === end.layer) {
      const x = start.x + nodeW;
      const arch = isPrereq ? 48 : 62;
      d = `M ${x} ${y1} C ${x + arch} ${y1}, ${x + arch} ${y2}, ${x} ${y2}`;
    } else {
      const direction = Math.sign(end.layer - start.layer);
      const x1 = start.x + (direction > 0 ? nodeW : 0);
      const x2 = end.x + (direction < 0 ? nodeW : 0);
      const first = Math.min(start.layer, end.layer);
      const last = Math.max(start.layer, end.layer);
      let middleBottom = 0;
      for (let layer = first + 1; layer < last; layer++) {
        middleBottom = Math.max(middleBottom, columnBottom.get(layer) ?? 0);
      }
      if (middleBottom) {
        const top = -16 - laneCounts.top * 14;
        const bottom = Math.max(middleBottom, start.y + nodeH, end.y + nodeH) + 30 + laneCounts.bottom * 14;
        const side = y1 + y2 - 2 * top <= 2 * bottom - y1 - y2 ? "top" : "bottom";
        const laneIdx = laneCounts[side]++;
        laneY = side === "top" ? top : bottom;
        const stagger = ((laneIdx % 3) - 1) * 7;
        const bend1 = x1 + direction * ((colGap - nodeW) / 2 + stagger);
        const bend2 = x2 - direction * ((colGap - nodeW) / 2 - stagger);
        const dx = direction * 12;
        const dy1 = Math.sign(laneY - y1) * 12;
        const dy2 = Math.sign(laneY - y2) * 12;
        d = `M ${x1} ${y1} H ${bend1 - dx} Q ${bend1} ${y1} ${bend1} ${y1 + dy1}
          V ${laneY - dy1} Q ${bend1} ${laneY} ${bend1 + dx} ${laneY}
          H ${bend2 - dx} Q ${bend2} ${laneY} ${bend2} ${laneY - dy2}
          V ${y2 + dy2} Q ${bend2} ${y2} ${bend2 + dx} ${y2} H ${x2}`;
      } else if (!isPrereq && (prereqPairs.has(edge.from + "\0" + edge.to) || prereqPairs.has(edge.to + "\0" + edge.from))) {
        // Offset confusable edge into a clean gentle arch so it never overlaps a shared prerequisite line
        const midX = (x1 + x2) / 2;
        const archOffset = Math.abs(y1 - y2) < 8 ? -26 : (y1 < y2 ? -24 : 24);
        const ctrlY = (y1 + y2) / 2 + archOffset;
        d = `M ${x1} ${y1} Q ${midX} ${ctrlY}, ${x2} ${y2}`;
      } else {
        const dx = (x2 - x1) * 0.45;
        d = `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
      }
    }
    const path = svg("path", { d, class: isPrereq ? (edge.is_transitive ? "edge-prereq edge-transitive" : "edge-prereq") : "edge-confusable" });
    if (isPrereq) path.setAttribute("marker-end", "url(#arrow-default)");
    edgeLayer.append(path);
    edgeEls.push({ el: path, edge, laneY });
  }

  const stage = el("div", undefined, "dag-stage");
  const drawer = el("aside", undefined, "graph-drawer");
  drawer.setAttribute("aria-label", "概念详情");
  drawer.hidden = true;

  const nodeMap = new Map(graph.nodes.map((node) => [node.concept_id, node]));
  const shapeMap = new Map<string, SVGGElement>();

  const updateHighlights = (selectedId: string | undefined) => {
    const neighbors = new Set<string>();
    if (selectedId) neighbors.add(selectedId);
    for (const { el: path, edge } of edgeEls) {
      const isConfusable = edge.relation_type === "confusable";
      const active = Boolean(selectedId && (edge.from === selectedId || edge.to === selectedId));
      if (active) {
        neighbors.add(edge.from);
        neighbors.add(edge.to);
      }
      const enabled = isConfusable ? showConfusable : !edge.is_transitive || showTransitive;
      path.classList.toggle("edge-hidden", !active && !enabled);
      path.classList.toggle("edge-active", active);
      path.classList.toggle("edge-dim", Boolean(selectedId) && !active);
      if (!isConfusable) {
        path.setAttribute("marker-end", active ? "url(#arrow-active)" : "url(#arrow-default)");
      }
    }
    for (const [id, shape] of shapeMap) {
      shape.setAttribute("aria-pressed", String(id === selectedId));
      shape.classList.toggle("node-dim", Boolean(selectedId) && !neighbors.has(id));
    }
  };

  const selectNode = (key: string | undefined, center = false) => {
    graphState.graphSelection = key && nodeMap.has(key) ? key : undefined;
    const node = graphState.graphSelection ? nodeMap.get(graphState.graphSelection) : undefined;
    updateHighlights(graphState.graphSelection);
    stage.classList.toggle("has-selection", Boolean(node));
    drawer.hidden = !node;
    drawer.replaceChildren();
    if (!node) return;

    const ensureNodeVisible = () => {
      const loc = positions.get(node.concept_id);
      if (!loc || !viewport.isConnected || viewport.clientWidth < 40) return;
      const vw = viewport.clientWidth;
      const vh = viewport.clientHeight || 360;
      if (center) {
        camera.x = vw / 2 - (loc.x + nodeW / 2) * camera.scale;
        camera.y = vh / 2 - (loc.y + nodeH / 2) * camera.scale;
        applyCamera();
        shapeMap.get(node.concept_id)?.focus();
        return;
      }
      const left = loc.x * camera.scale + camera.x;
      const right = (loc.x + nodeW) * camera.scale + camera.x;
      const top = loc.y * camera.scale + camera.y;
      const bottom = (loc.y + nodeH) * camera.scale + camera.y;
      let moved = false;
      if (right > vw - 20) { camera.x -= right - (vw - 24); moved = true; }
      else if (left < 16) { camera.x += 20 - left; moved = true; }
      if (bottom > vh - 20) { camera.y -= bottom - (vh - 24); moved = true; }
      else if (top < 16) { camera.y += 20 - top; moved = true; }
      if (moved) applyCamera();
    };
    window.requestAnimationFrame(ensureNodeVisible);

    const dHead = el("div", undefined, "drawer-head");
    const dTitleWrap = el("div", undefined, "drill-title-group");
    const dPills = el("div", undefined, "drill-meta-row");
    dPills.append(pill(MASTERY_LABEL[node.mastery_state], "state-" + node.mastery_state));
    const subjectBadge = conceptSubjectBadge(node, allSubjects);
    if (subjectBadge) dPills.append(pill(subjectBadge, "pill-neutral"));
    dTitleWrap.append(el("h3", node.title, "drawer-title"), dPills);
    dHead.append(dTitleWrap, btn("关闭", () => selectNode(undefined), "btn btn-ghost btn-sm"));
    drawer.append(dHead);

    if (node.summary) {
      const summary = el("div", undefined, "drawer-summary md-rich");
      summary.append(renderMarkdown(node.summary, { preserveBreaks: true }));
      drawer.append(summary);
    }

    const stats = el("div", undefined, "mini-stats");
    const statPairs: [string, string][] = [
      ["可回忆度 R", pct(node.retrievability)],
      ["JOL 偏差", signed(node.jol_bias_ema)],
      ["权重 / 难度", "权 " + node.exam_weight + " · T" + node.difficulty_tier],
      ["复习 / 遗忘 / 卡", node.reps + " / " + node.lapses + " / " + node.card_count],
    ];
    for (const [k, v] of statPairs) {
      const cell = el("div", undefined, "mini-stat");
      cell.append(el("span", k), el("strong", v));
      stats.append(cell);
    }
    drawer.append(stats);
    drawer.append(el("span", "下次复习：" + dateLabel(node.fsrs_due), "muted"));

    const rels: [string, string[]][] = [
      ["先修概念", node.prerequisites],
      ["后续依赖", node.dependents],
      ["易混概念", node.confusables],
    ];
    for (const [label, ids] of rels) {
      if (!ids.length) continue;
      const grp = el("div", undefined, "rel-group");
      grp.append(el("span", label, "rel-label"));
      const chips = el("div", undefined, "chip-wrap");
      for (const id of ids) {
        chips.append(btn(nodeMap.get(id)?.title ?? id, () => selectNode(id, true), "btn btn-sm"));
      }
      grp.append(chips);
      drawer.append(grp);
    }

    if (node.lecture_refs.length) {
      const related = el("div", undefined, "rel-group");
      related.append(el("span", "关联讲义", "rel-label"));
      for (const lecture of node.lecture_refs) {
        related.append(btn(lecture.title, () => void openLecture(lecture), "btn lecture-link", runtime.busy));
      }
      drawer.append(related);
    }

    const actions = el("div", undefined, "action-row");
    if (node.is_external || allSubjects) {
      const text = node.is_external ? "切到「" + node.subject_title + "」查看 →" : "进入该科目概念图谱 →";
      actions.append(btn(text, () => void refresh(
        { subject_id: node.subject_id, view: "dag" }, { concept: node.concept_id },
      ), "btn btn-primary btn-sm", runtime.busy));
    }
    const inQueue = runtime.state?.queue.find((q) => q.concept_id === node.concept_id);
    if (inQueue) {
      actions.append(btn("去今日刷卡", () => {
        practice.drill = { item: inQueue, jol: null };
        void refresh({ ...scope(), view: "today" });
      }, "btn btn-primary btn-sm"));
    }
    const probe = chatBtn(
      "发到对话摸底 ↗",
      "请对概念「" + node.title + "」(" + node.concept_id + ") 进行 1 轮诊断摸底测试。",
    );
    const feynman = chatBtn(
      "发起费曼考核 ↗",
      "我想对概念「" + node.title + "」(" + node.concept_id + ") 做一次费曼复述考核，请先出情景题。",
    );
    if (probe) actions.append(probe);
    if (feynman) actions.append(feynman);
    if (actions.childElementCount) drawer.append(actions);
    void hydrateMermaidBlocks(drawer, mermaidIsDark());
  };

  for (const node of graph.nodes) {
    const pos = positions.get(node.concept_id)!;
    const shape = svg("g", {
      transform: "translate(" + pos.x + " " + pos.y + ")",
      class: "graph-node state-" + node.mastery_state + (node.is_external ? " external" : ""),
      role: "button",
      tabindex: 0,
      "aria-label": [node.title, MASTERY_LABEL[node.mastery_state], conceptSubjectBadge(node, allSubjects)].filter(Boolean).join("，"),
      "aria-pressed": "false",
    });
    const tip = svg("title");
    tip.textContent = node.title + " · " + MASTERY_LABEL[node.mastery_state] + " · R " + pct(node.retrievability);
    const rect = svg("rect", { width: nodeW, height: nodeH, rx: 10, class: "node-card" });
    const accent = svg("rect", { x: 0, y: 10, width: 4, height: nodeH - 20, rx: 2, class: "node-accent" });
    const titleEl = svg("text", { x: 14, y: 27, class: "node-title" });
    titleEl.textContent = truncateVisual(node.title, 19);
    const stateEl = svg("text", { x: 14, y: 48, class: "node-state-label" });
    stateEl.textContent = MASTERY_LABEL[node.mastery_state];
    const metaEl = svg("text", { x: nodeW - 12, y: 48, "text-anchor": "end", class: "node-meta" });
    metaEl.textContent = "R " + pct(node.retrievability) + " · 权" + node.exam_weight;

    shape.append(tip, rect, accent, titleEl, stateEl, metaEl);
    const badge = conceptSubjectBadge(node, allSubjects);
    if (badge) {
      const badgeEl = svg("text", { x: 14, y: 68, class: "node-subject-badge" });
      badgeEl.textContent = node.external_role
        ? truncateVisual(node.subject_title || node.subject_id, 11) + " · " + EXTERNAL_ROLE[node.external_role]
        : truncateVisual(badge, 18);
      shape.append(badgeEl);
    }
    shape.addEventListener("click", () => selectNode(node.concept_id));
    shape.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        selectNode(node.concept_id);
      }
    });
    shapeMap.set(node.concept_id, shape);
    nodeLayer.append(shape);
  }

  const fit = () => {
    let maxX = nodeW + 24;
    let maxY = nodeH + 24;
    let minY = 0;
    for (const { x, y } of positions.values()) {
      maxX = Math.max(maxX, x + nodeW + 72);
      maxY = Math.max(maxY, y + nodeH + 28);
    }
    for (const { el: path, laneY } of edgeEls) {
      if (laneY === undefined || path.classList.contains("edge-hidden")) continue;
      minY = Math.min(minY, laneY - 14);
      maxY = Math.max(maxY, laneY + 14);
    }
    const vw = viewport.clientWidth || 640;
    const vh = viewport.clientHeight || 360;
    const rawScale = Math.min(1.05, (vw - 24) / Math.max(1, maxX), (vh - 24) / Math.max(1, maxY - minY));
    camera.scale = Math.max(0.02, Number.isFinite(rawScale) ? rawScale : 1);
    camera.x = Math.max(12, (vw - maxX * camera.scale) / 2);
    camera.y = Math.max(12, (vh - (maxY - minY) * camera.scale) / 2) - minY * camera.scale;
    applyCamera();
  };

  const edgeToggle = (label: string, read: () => boolean, toggle: () => void) => {
    const button = btn(label, () => {
      toggle();
      button.setAttribute("aria-pressed", String(read()));
      updateHighlights(graphState.graphSelection);
      fit();
    }, "btn btn-sm edge-toggle");
    button.setAttribute("aria-pressed", String(read()));
    return button;
  };
  legend.append(
    edgeToggle("显示易混线", () => showConfusable, () => { showConfusable = !showConfusable; }),
    edgeToggle("显示冗余先修", () => showTransitive, () => { showTransitive = !showTransitive; }),
  );
  zoomControls.append(btn("重排白板", () => void syncVault(true), "btn btn-ghost btn-sm", runtime.busy || !runtime.connected));
  toolbar.append(legend, zoomControls);

  stage.append(viewport, drawer);
  section.append(toolbar, stage);
  applyCamera();
  selectNode(graphState.graphSelection);
  if (graphState.graphFocus || graphState.graphNeedsFit) {
    whenGraphVisible(viewport, () => {
      if (graphState.graphNeedsFit) {
        graphState.graphNeedsFit = false;
        fit();
      }
      if (graphState.graphFocus) {
        selectNode(graphState.graphFocus, true);
        graphState.graphFocus = undefined;
      }
    });
  }
  return section;
}
