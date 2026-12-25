import {
  applyDocumentTheme,
  applyHostStyleVariables,
  type McpUiHostContext,
} from "@modelcontextprotocol/ext-apps/app-with-deps";
import { applyPendingLaunch, refresh, savedLecture, setState } from "./controller";
import { renderHeader } from "./header";
import { mermaidIsDark, openExternalLink, responseData } from "./host";
import { hydrateMermaidBlocks } from "./markdown";
import { chatBtn, hideQuotePopover, quoteBlocks, quoteResize, renderQuoteDock } from "./quote_dock";
import {
  captureScroll,
  computeMarkTop,
  flushSession,
  initSession,
  readingKey,
  readingLine,
  readingSession,
  scheduleSession,
  viewportObserver,
  viewportVisible,
  visibilityObserver,
} from "./session";
import {
  app,
  content,
  layout,
  lectureKey,
  lectureState,
  runtime,
  sameLecture,
  setStatus,
  studioActions,
} from "./state";
import { type StudioState, type View, views } from "./types";
import { el, errorMessage } from "./ui";
import { renderAnalytics, updateRetests } from "./views/analytics";
import { graphState, renderKnowledgeGraph } from "./views/dag";
import { loadLecture, renderLectures, setStep } from "./views/lectures";
import { renderMistakes } from "./views/mistakes";
import { renderRestBanner, renderToday, updateRest } from "./views/today";

content.addEventListener("click", (event) => {
  if (!(event.target instanceof Element)) return;
  const extLink = event.target.closest<HTMLAnchorElement>("a.md-link[data-external-url]");
  if (!extLink?.dataset.externalUrl) return;
  if (extLink.closest(".study-mask.is-masked")) return;
  event.preventDefault();
  event.stopPropagation();
  void openExternalLink(extLink.dataset.externalUrl);
}, true);

content.addEventListener("click", (event) => {
  const toggle = event.target instanceof Element
    ? event.target.closest<HTMLButtonElement>(".md-mermaid-toggle")
    : null;
  if (!toggle) return;
  const block = toggle.closest(".md-mermaid")!;
  const stage = block.querySelector<HTMLElement>(".md-mermaid-stage")!;
  const source = block.querySelector<HTMLElement>(".md-mermaid-source")!;
  const showSource = source.hidden;
  source.hidden = !showSource;
  stage.hidden = showSource;
  toggle.textContent = showSource ? "图表" : "源码";
  toggle.setAttribute("aria-expanded", String(showSource));
});

function renderOnboarding() {
  const box = el("section", undefined, "onboarding");
  const head = el("div", undefined, "onboarding-head");
  head.append(
    el("h2", "知识库还是空的，准备开启第一个学习项目"),
    el("p", "Learning Studio 与本地 state.db 实时同步，所有刷卡与统计均为 0-token 确定性计算。", "muted"),
  );
  const steps = el("div", undefined, "onboarding-steps");
  const items = [
    ["01 · 拆解建图", "发给导师一份考纲、教材章节或技术主题，自动拆解概念与先修 DAG 依赖。"],
    ["02 · 轻刷卡与摸底", "在这里做 0-token 选择题秒判与闪卡自评；遇到卡壳一键发回对话由 AI 苏格拉底追问。"],
    ["03 · Obsidian 白板", "点右上角「同步 Obsidian」自动生成双栏错题本与保留手拖坐标的 .canvas 知识地图。"],
  ];
  for (const [num, desc] of items) {
    const card = el("div", undefined, "onboarding-step");
    const [badge, title] = num.split(" · ");
    card.append(el("span", badge, "onboarding-num"), el("strong", title), el("p", desc));
    steps.append(card);
  }
  box.append(head, steps);
  const starter1 = chatBtn("在对话中拆解一个新科目 ↗", "我想开启一个新的学习项目，请帮我进入 Mode A 拆解知识图谱。", false);
  const starter2 = chatBtn("查看学习库环境体检 ↗", "请帮我调用 health_check 检查当前 LearningOS 状态。", false);
  if (starter1 || starter2) {
    const actions = el("div", undefined, "onboarding-actions");
    if (starter1) actions.append(starter1);
    if (starter2) actions.append(starter2);
    box.append(actions);
  }
  return box;
}

function render() {
  captureScroll();
  layout.layoutReady = false;
  const revision = ++layout.renderedRevision;
  layout.renderedKey = readingKey();
  const mark = !layout.resetViewScroll && layout.renderedKey ? readingSession.scrollMarks[layout.renderedKey] : undefined;
  const jump = runtime.state?.view === "lectures" && lectureState.jumpTarget && sameLecture(lectureState.lectureDetail, lectureState.jumpTarget.lecture)
    ? lectureState.jumpTarget : undefined;
  if (jump) {
    lectureState.stepExtra = undefined;
    if (readingSession.stepMode[lectureKey(jump.lecture)]?.enabled) {
      if (jump.section_id.startsWith("lec-sec-")) setStep(jump.lecture, true, jump.section_id);
      else lectureState.stepExtra = jump;
    }
  }
  layout.resetViewScroll = false;
  hideQuotePopover();
  renderQuoteDock();
  graphState.activeResizeObserver?.disconnect();
  graphState.activeResizeObserver = undefined;
  renderHeader();
  const rest = renderRestBanner();
  content.replaceChildren(rest);
  updateRest();
  if (!runtime.state) {
    content.append(el("div", runtime.connected ? "暂未加载到学习数据，可点击右上角「刷新」。" : "正在连接 Antigravity 宿主…", "empty-note"));
    return;
  }
  if (!runtime.state.subjects.length) {
    content.append(renderOnboarding());
    layout.layoutReady = true;
    scheduleSession();
    return;
  }
  switch (runtime.state.view) {
    case "today":
      content.append(renderToday(runtime.state.queue));
      break;
    case "dag":
      content.append(renderKnowledgeGraph(runtime.state));
      break;
    case "analytics":
      content.append(renderAnalytics(runtime.state.analytics));
      updateRetests();
      break;
    case "mistakes":
      content.append(renderMistakes(runtime.state));
      break;
    case "lectures":
      content.append(renderLectures(runtime.state.lectures));
      break;
  }
  const hydration = runtime.state.view === "dag" ? Promise.resolve() : hydrateMermaidBlocks(content, mermaidIsDark());
  void hydration.catch(() => undefined).then(() => requestAnimationFrame(() => {
    if (revision !== layout.renderedRevision || runtime.tornDown || (jump && jump !== lectureState.jumpTarget)) return;
    if (!viewportVisible() && !jump) {
      readingSession.pendingVisibleRestore = true;
      return;
    }
    readingSession.pendingVisibleRestore = false;
    const top = computeMarkTop(mark);
    if (jump) {
      lectureState.jumpTarget = undefined;
      const normalizeText = (value: string) => value.replace(/\s+/g, " ").trim();
      const article = content.querySelector<HTMLElement>(".lecture-article");
      let target = document.getElementById(jump.section_id);
      if (jump.quote?.section_heading && article && target?.dataset.quoteSection !== jump.quote.section_heading) {
        const byHeading = Array.from(article.querySelectorAll<HTMLElement>("[id^=lec-]"))
          .find((el) => el.dataset.quoteSection === jump.quote!.section_heading);
        if (byHeading) target = byHeading;
      }
      if (target) {
        let block: HTMLElement | undefined;
        let quoteStale = false;
        if (jump.quote) {
          const blocks = Array.from(target.querySelectorAll<HTMLElement>(quoteBlocks));
          const snippet = jump.quote.text_snippet ? normalizeText(jump.quote.text_snippet) : "";
          const indexed = blocks[jump.quote.block_index];
          if (!snippet) {
            block = indexed;
          } else if (indexed && normalizeText(indexed.textContent ?? "").includes(snippet)) {
            block = indexed;
          } else {
            const inSection = blocks.find((el) => normalizeText(el.textContent ?? "").includes(snippet));
            const inArticle = inSection ?? (article
              ? Array.from(article.querySelectorAll<HTMLElement>(quoteBlocks))
                  .find((el) => normalizeText(el.textContent ?? "").includes(snippet))
              : undefined);
            if (inArticle) block = inArticle;
            else quoteStale = true;
          }
        }
        const flash = block || target;
        const disclosure = flash.closest<HTMLDetailsElement>("details");
        if (disclosure) disclosure.open = true;
        const offset = block ? jump.quote!.block_offset : (quoteStale ? 0 : (jump.quote?.section_offset ?? 0));
        if (jump.quote && !quoteStale) {
          flash.classList.add("quote-location-flash");
          window.setTimeout(() => flash.classList.remove("quote-location-flash"), 1600);
        } else if (quoteStale) {
          setStatus("原文已变更，无法精确定位原引文段落。", "info");
        }
        window.scrollTo({
          top: window.scrollY + flash.getBoundingClientRect().top + offset - readingLine(),
          behavior: jump.smooth && !window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "smooth" : "instant",
        });
      } else window.scrollTo({ top, behavior: "instant" });
      layout.layoutReady = true;
      scheduleSession();
      return;
    }
    window.scrollTo({ top, behavior: "instant" });
    layout.layoutReady = true;
    scheduleSession();
  }));
}

function applyHostContext(context?: McpUiHostContext) {
  const wasDark = mermaidIsDark();
  if (context?.theme) {
    applyDocumentTheme(context.theme);
    document.documentElement.dataset.theme = context.theme;
  }
  if (context?.styles?.variables) applyHostStyleVariables(context.styles.variables);
  const safeBottom = Number(context?.safeAreaInsets?.bottom ?? 0);
  document.documentElement.style.setProperty("--host-safe-bottom", Number.isFinite(safeBottom) && safeBottom > 0 ? `${safeBottom}px` : "0px");
  if (mermaidIsDark() !== wasDark) void hydrateMermaidBlocks(content, mermaidIsDark());
}

function isFullStudioState(value: unknown): value is StudioState {
  if (!value || typeof value !== "object") return false;
  const candidate = value as Record<string, unknown>;
  return (
    Array.isArray(candidate.subjects) &&
    Array.isArray(candidate.queue) &&
    typeof candidate.dag === "object" && candidate.dag !== null &&
    typeof candidate.subject_graph === "object" && candidate.subject_graph !== null &&
    typeof candidate.analytics === "object" && candidate.analytics !== null &&
    Array.isArray(candidate.mistakes) &&
    Array.isArray(candidate.misconceptions) &&
    Array.isArray(candidate.lectures) &&
    (candidate.roadmaps === undefined || Array.isArray(candidate.roadmaps))
  );
}

function isLaunchPayload(value: unknown): value is {
  launch_only: true; active_subject_id: string | null; view: View; as_of: string; default_launch?: boolean;
  subjects: { subject_id: string }[];
} {
  if (!value || typeof value !== "object") return false;
  const candidate = value as Record<string, unknown>;
  return candidate.launch_only === true && typeof candidate.as_of === "string" &&
    Array.isArray(candidate.subjects) && Array.isArray(candidate.queue);
}

let lastToolInputWasDefault: boolean | undefined;

app.ontoolinput = ({ arguments: args }) => {
  lastToolInputWasDefault = !(args && (
    (typeof args.view === "string" && args.view.trim() !== "") ||
    (typeof args.subject_id === "string" && args.subject_id.trim() !== "")
  ));
  if (runtime.state || readingSession.pendingLaunch) return;
  const view = views.find(([value]) => value === args?.view)?.[0] ?? "today";
  runtime.launch = { subject_id: typeof args?.subject_id === "string" ? args.subject_id : null, view };
  render();
};

app.ontoolresult = (result) => {
  try {
    const payload = responseData<unknown>(result);
    if (isFullStudioState(payload)) {
      runtime.hostRevision += 1;
      const revision = runtime.hostRevision;
      if (readingSession.launchAsOf === undefined) {
        readingSession.launchAsOf = readingSession.savedSession?.launch_as_of ?? "";
      }
      setState(payload);
      setStatus("", "info");
      render();
      if (payload.view === "lectures" && payload.lectures.length && !lectureState.lectureSelection && runtime.connected) {
        void loadLecture(payload.lectures[0], revision).then(() => {
          if (runtime.hostRevision === revision) render();
        }).catch(() => undefined);
      }
    } else if (isLaunchPayload(payload)) {
      const view = views.find(([value]) => value === payload.view)?.[0] ?? "today";
      const defaultLaunch = typeof payload.default_launch === "boolean"
        ? payload.default_launch
        : Boolean(lastToolInputWasDefault);
      lastToolInputWasDefault = undefined;
      readingSession.pendingLaunch = {
        subject_id: typeof payload.active_subject_id === "string" ? payload.active_subject_id : null,
        view, as_of: payload.as_of, default_launch: defaultLaunch,
        subjects: payload.subjects.map((subject) => subject.subject_id).filter((id): id is string => typeof id === "string"),
      };
      void applyPendingLaunch();
    }
  } catch (error) {
    if (!runtime.state && runtime.connected) {
      void refresh(runtime.launch);
    } else {
      setStatus(errorMessage(error), "error");
      render();
    }
  }
};

app.onhostcontextchanged = applyHostContext;

let clock: number | undefined;
app.onteardown = async () => {
  const persisted = flushSession();
  runtime.tornDown = true;
  runtime.connected = false;
  quoteResize.disconnect();
  visibilityObserver.disconnect();
  viewportObserver.disconnect();
  graphState.activeResizeObserver?.disconnect();
  graphState.activeResizeObserver = undefined;
  window.clearInterval(clock);
  await persisted;
  return {};
};

async function connect() {
  render();
  try {
    await app.connect();
    if (runtime.tornDown) return;
    runtime.connected = true;
    applyHostContext(app.getHostContext());
    await initSession();
    if (runtime.tornDown) return;
    clock = window.setInterval(() => {
      updateRest();
      updateRetests();
    }, 1000);
    if (readingSession.pendingLaunch) await applyPendingLaunch();
    else if (!runtime.state) {
      readingSession.launchAsOf = readingSession.savedSession?.launch_as_of ?? "";
      if (readingSession.savedSession) runtime.launch = { view: readingSession.savedSession.view, subject_id: readingSession.savedSession.subject_id };
      await refresh(runtime.launch, { lecture: savedLecture(readingSession.savedSession) });
      if (!runtime.state && runtime.launch.subject_id !== null) {
        runtime.launch = { view: runtime.launch.view, subject_id: null };
        await refresh(runtime.launch, { resetLecture: true });
      }
    }
    else render();
  } catch (error) {
    setStatus("无法连接宿主环境：" + errorMessage(error), "error");
  }
}

studioActions.render = render;
void connect();
