// Run after building Studio: node tests/test_studio_ui.mjs
// Requires Node 22+ and Chrome or Chromium (set CHROME_BIN to override discovery).
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { existsSync } from "node:fs";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";

const studio = await readFile(new URL("../src/learning_core/assets/studio.html", import.meta.url));
const chrome = process.env.CHROME_BIN ?? [
  "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
  "/usr/bin/google-chrome", "/usr/bin/chromium", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
].find(existsSync);
assert(chrome, "Set CHROME_BIN to a Chrome or Chromium executable");

function fixture() {
  const frame = document.querySelector("iframe");
  const lectures = [
    ["ten", "10 复习", []], ["topic-child", "对比练习", ["topic"]],
    ["b", "01B 转发", ["a", "base"]], ["base", "01数据结构", ["a"]],
    ["intro-detail", "00-1A补充", ["prelude", "intro", "base"]],
    ["intro-ten", "00-10 总结", []], ["intro-two", "00-2 课程安排", []], ["intro", "00-1导论", []],
    ["intro-suffix", "00-1A（补充）", []], ["intro-spaced", "00-1A · 细节", []], ["prelude", "00 概览", []],
    ["dated", "2026-01-01", ["base"]],
    ["a", "01A 地址", ["b", "applied"]], ["applied", "01A1 地址应用", []],
    ["second", "02 路由", []], ["topic", "专题 01 对比", ["base", "second"]],
  ].map(([lecture_id, title, related_lecture_ids]) => ({ lecture_id, title, related_lecture_ids, subject_id: "net", subject_name: "网络" }));
  lectures.push(
    { lecture_id: "app-02", title: "02 HTTP 客户端", related_lecture_ids: [], subject_id: "app", subject_name: "应用" },
    { lecture_id: "app-01", title: "01 套接字基础", related_lecture_ids: [], subject_id: "app", subject_name: "应用" },
  );
  const maskExamples = [
    "==**转发判定：** 依据 MAC 表转发==",
    "- 第一行内容  \n  **下一行题干：** **下一行答案**",
    "==**单独冒号**：标点后答案==",
    "### **标题题干：** **标题答案**",
    "> [!NOTE] **提示题干：** **提示答案**",
    "- **嵌套题干：**\n  - 条件 A\n  - 条件 B",
    "- 观察 `https://example.com` 的响应头：HTTP/2",
    "- 观察 https://example.com 在 12:30 的响应头：HTTP/3",
    "- **粗体题干：** 普通字重答案",
    "- `端口：` 443",
    "- **第一题：** 答案一  \n  **第二题：** 答案二",
    "- 提示 12:30 和 https://example.com",
  ].join("\n\n");
  let first = maskExamples;
  const emojiQuote = "a".repeat(599) + "🚀 followed by more text";
  const sections = () => [
    { heading: "第一节", body: first },
    { heading: "第二节", body: ["重新选择这段引文、保留此前草稿。", emojiQuote, "```mermaid\ngraph TD\nA --> B\n```"].join("\n\n") },
  ];
  const subjects = [
    ["basic", "计算基础", "掌握二进制", 0, 0, 1, 0],
    ["signal", "信号", "理解调制", 0, 1, 1, 0],
    ["isolated", "独立科目", "", 0, 2, 0, 0],
    ["net", "网络", "能解释分层协议", 1, 0, 2, 3],
    ["app", "应用", "理解套接字", 2, 0, 1, 0],
  ].map(([subject_id, title, goal, layer, row, concept_count, due_count]) => ({
    subject_id, title, goal, layer, row, concept_count, due_count,
    counts: { mastered: subject_id === "net" ? 1 : 0, learning: 1, fragile: 0, new: 0 },
  }));
  const graphEdges = [
    ["basic", "net", "prerequisite", "理解报文", "binary", "packet"],
    ["net", "app", "prerequisite", "", "packet", "socket"],
    ["net", "signal", "related", "术语对照", "frame", "signal"],
  ];
  const concepts = [
    ["binary", "二进制", "basic", 0, 0], ["packet", "报文", "net", 1, 0],
    ["frame", "帧", "net", 1, 1], ["socket", "套接字", "app", 2, 0],
    ["signal", "信号帧", "signal", 0, 1],
  ].map(([concept_id, title, subject_id, layer, row]) => ({
    concept_id, title, subject_id, layer, row, subject_title: subjects.find((subject) => subject.subject_id === subject_id).title,
    mastery_state: "mastered", summary: "概念说明", lecture_ids: [], lecture_refs: [], retrievability: 0.9,
    exam_weight: 3, difficulty_tier: 2, fsrs_due: "2026-12-08T00:00:00Z", jol_bias_ema: 0, reps: 1,
    lapses: 0, prerequisites: [], dependents: [], confusables: [], card_count: 0, primary_card_id: null,
  }));
  const conceptTitle = (id) => concepts.find((node) => node.concept_id === id).title;
  const subjectEdges = graphEdges.map(([from, to, relation_type, note, source, target]) => ({
    from, to, relation_type, note, is_explicit: true, concept_link_count: 1,
    concept_links: [{
      from_concept_id: source, from_title: conceptTitle(source), to_concept_id: target, to_title: conceptTitle(target),
      relation_type: relation_type === "related" ? "confusable" : "prerequisite",
    }],
  }));
  const subject_graph = { edges: subjectEdges, nodes: subjects.map((subject) => {
    const id = subject.subject_id;
    return { ...subject,
      prerequisites: subjectEdges.filter((edge) => edge.relation_type === "prerequisite" && edge.to === id).map((edge) => edge.from),
      dependents: subjectEdges.filter((edge) => edge.relation_type === "prerequisite" && edge.from === id).map((edge) => edge.to),
      related: subjectEdges.filter((edge) => edge.relation_type === "related" && (edge.from === id || edge.to === id))
        .map((edge) => edge.from === id ? edge.to : edge.from),
    };
  }) };
  function dag(subject_id) {
    const scope = new Set(concepts.filter((node) => !subject_id || node.subject_id === subject_id).map((node) => node.concept_id));
    const roles = new Map();
    const edges = [];
    for (const [, , kind, , from, to] of graphEdges) {
      if (!scope.has(from) && !scope.has(to)) continue;
      const confusable = kind === "related";
      if (!scope.has(from)) roles.set(from, confusable ? "confusable" : "prereq");
      if (!scope.has(to)) roles.set(to, confusable ? "confusable" : "dependent");
      edges.push({ from, to, relation_type: confusable ? "confusable" : "prerequisite", is_transitive: false });
    }
    return { nodes: concepts.filter((node) => scope.has(node.concept_id) || roles.has(node.concept_id))
      .map((node) => ({ ...node, is_external: roles.has(node.concept_id), external_role: roles.get(node.concept_id) ?? null })), edges };
  }
  const launch = { launch_only: true, as_of: "review", view: "lectures", active_subject_id: "net", subjects, queue: [] };
  let session = {
    launch_as_of: "review", view: "lectures", subject_id: "net", lecture_id: "base", lecture_subject_id: "net", updated_at: 1,
    scroll_marks: { bad: null, wrong: { top: {}, updated_at: 1 }, good: { top: 0, section_id: null, section_offset: 0, updated_at: 1 } },
    step_mode: { bad: null },
  };
  const sources = ["missing", "error", "present"].map((name) => ({
    source_id: name, subject_id: "net", title: name, source_type: "pdf",
    source_url: name === "present" ? "https://example.org/source-guide" : "",
    page_count: 1, file_uri: `file:///fixture/${name}.pdf`,
  }));
  const roadmaps = [
    {
      subject_id: "net",
      subject_name: "网络",
      title: "网络课程路线与必读清单",
      vault_relative_path: "Projects/网络/01_资料索引/00_路线与必读清单.md",
      file_uri: "file:///fixture/roadmap-net.md",
      content: [
        "# 网络课程路线与必读清单",
        "",
        "- **官方主页**：[Course Website](https://example.org/course/net)",
        "- **视频合集**：**[YouTube Playlist](https://www.youtube.com/playlist?list=PLTEST123)**",
        "- 自动链接：<https://example.org/rfc>",
        "- 危险协议拦截：[点不动](javascript:alert(1))",
        "- 离线不渲染外链图片：![示意配图](https://example.org/pic.png)",
      ].join("\n"),
      truncated: false,
    },
  ];
  const fileRequests = [];
  const openedLinks = [];
  const messages = [];
  let unsupported = false;
  let rejectLecture = false;
  let chatEnabled = true;
  let currentLaunch = launch;
  let currentToolArgs = { view: "lectures", subject_id: "net" };
  let frameEl = frame;
  let drillCount = 0;
  let delayNextDrill = false;
  let pendingDrillReply = null;
  let lectureQuoteBody = "原始引文段落，用于验证指纹定位。";
  const queueItems = [
    {
      concept_id: "tcp", title: "TCP 传输", category: "due", mastery_state: "learning", retrievability: 0.78,
      summary: "可靠传输协议",
      card: {
        card_id: "tcp-mcq", card_type: "mcq", prompt: "TCP 依靠什么保证可靠性？",
        options: [{ option_id: "ack", text: "确认与重传（见 [RFC](https://example.org/rfc9293)）" }, { option_id: "udp", text: "无连接广播" }],
      },
    },
    {
      concept_id: "ip", title: "IP 路由", category: "new", mastery_state: "new", retrievability: 0.9,
      summary: "网络层寻址",
      card: { card_id: "ip-open", card_type: "flashcard", prompt: "解释最长前缀匹配。", options: [] },
    },
  ];
  const sampleMistakes = [
    {
      attempt_id: 101, concept_id: "tcp", concept_title: "TCP 传输", prompt: "TCP 依靠什么保证可靠性？",
      user_answer_excerpt: "误选无连接广播", error_type: "misconception", jol_confidence: 4, hint_tier_used: 0,
      score: 0, correction: "TCP 使用确认应答、序列号与超时重传。", answer: "确认与重传",
      prerequisites: [{ concept_id: "bits", title: "二进制" }], created_at: "2026-12-08T10:00:00+00:00",
    },
  ];
  const sampleAnalytics = {
    totals: { new: 2, learning: 1, mastered: 1, fragile: 1, total: 5 },
    at_risk: [{ concept_id: "tcp", title: "TCP 传输", retrievability: 0.72, jol_bias_ema: 0.6 }],
    jol_alerts: [{ concept_id: "tcp", title: "TCP 传输", retrievability: 0.72, jol_bias_ema: 1.4 }],
    jol_series: [
      { concept_id: "tcp", title: "TCP 传输", retrievability: 0.72, jol_bias_ema: 1.4 },
      { concept_id: "ip", title: "IP 路由", retrievability: 0.91, jol_bias_ema: -0.2 },
    ],
    overnight_pending: [
      { concept_id: "tcp", title: "TCP 传输", earliest_retest_at: "2026-12-09T10:00:00+00:00", hours_remaining: 4.5, ready_for_retest: false },
    ],
    subjects_breakdown: subjects.map((s) => ({ subject_id: s.subject_id, title: s.title, counts: s.counts })),
  };
  const buildState = (subject_id, view) => ({
    active_subject_id: subject_id, view, subjects, sources,
    roadmaps: roadmaps.filter((item) => !subject_id || subject_id === item.subject_id),
    queue: !subject_id || subject_id === "net" ? queueItems : [],
    lectures: lectures.filter((lecture) => !subject_id || subject_id === lecture.subject_id),
    dag: dag(subject_id), subject_graph,
    mistakes: !subject_id || subject_id === "net" ? sampleMistakes : [],
    misconceptions: [],
    analytics: sampleAnalytics,
  });
  const send = (message) => frameEl.contentWindow.postMessage({ jsonrpc: "2.0", ...message }, "*");
  addEventListener("message", ({ source, data }) => {
    if (source !== frameEl.contentWindow || !data || typeof data !== "object") return;
    const { id, method, params } = data;
    const reply = (result) => send({ id, result });
    const tool = (structuredContent) => reply({ content: [], structuredContent });
    const fail = (code, message) => send({ id, error: { code, message } });
    if (method === "ui/initialize") reply({
      protocolVersion: params.protocolVersion, hostInfo: { name: "Studio regression host", version: "1" },
      hostCapabilities: { serverTools: {}, openLinks: {}, ...(chatEnabled ? { message: { text: {} } } : {}) },
      hostContext: { theme: "light" },
    });
    if (method === "ui/notifications/initialized") {
      send({ method: "ui/notifications/tool-input", params: { arguments: currentToolArgs } });
      send({ method: "ui/notifications/tool-result", params: { content: [], structuredContent: currentLaunch } });
    }
    if (method === "tools/call") {
      const args = params.arguments ?? {};
      if (params.name === "studio_ui_session") {
        if (args.state) session = args.state;
        tool({ state: session });
      } else if (params.name === "studio_get_state") {
        if (args.subject_id && !subjects.some((s) => s.subject_id === args.subject_id)) {
          fail(-32000, `Unknown subject_id ${args.subject_id}`);
          return;
        }
        tool(buildState(args.subject_id ?? null, args.view ?? "today"));
      } else if (params.name === "studio_reveal_card") {
        tool({ answer: "按最长匹配掩码选择下一跳。", rubric: "答出前缀长度优先即可满分。", source_quote: "RFC 4632" });
      } else if (params.name === "studio_submit_drill") {
        drillCount += 1;
        const payload = {
          is_correct: args.selected_option_id === "ack" || (args.self_score ?? 0) >= 2,
          mode: args.selected_option_id ? "mcq" : "self_score",
          selected_option_id: args.selected_option_id ?? null,
          correct_option_id: args.selected_option_id ? "ack" : null,
          correct_option_text: args.selected_option_id ? "确认与重传" : null,
          misconception_tag: null,
          answer: "确认与重传", rubric: "理解可靠传输机制", source_quote: "",
          attempt: { suggest_micro_rest: false, triage_action: "ADVANCE_OR_SPACE", fsrs_due: "2026-12-10T00:00:00+00:00", mastery_state: "learning" },
          studio_state: buildState(args.subject_id ?? null, args.view ?? "today"),
        };
        if (delayNextDrill) {
          delayNextDrill = false;
          pendingDrillReply = () => tool(payload);
          return;
        }
        tool(payload);
      } else if (params.name === "studio_get_lecture") {
        if (rejectLecture) {
          rejectLecture = false;
          fail(-32000, "Lecture detail unavailable");
          return;
        }
        const secs = sections();
        secs.push({
          heading: "网络协议示例",
          body: `${lectureQuoteBody}\n\n\`\`\`mermaid\ngraph LR\n  A["GET https://example.com/api"] --> B[Server]\n\`\`\``,
        });
        tool({ ...lectures.find((lecture) => lecture.lecture_id === args.lecture_id), sections: secs, concepts: [], images: [],
          qa_entries: [{ question: "往期问答", answer: "历史回答的引用内容。" }],
          demos: [{ title: "演示文件", vault_relative_path: "fixture/demo.html", exists: true }],
          file_uri: "file:///fixture/lecture.md", vault_relative_path: "fixture/lecture.md" });
      }
    }
    if (method === "ui/message") {
      messages.push(params?.content?.[0]?.text ?? "");
      reply({});
    }
    if (method === "ui/open-link") {
      openedLinks.push(params?.url ?? "");
      reply({});
    }
    if (method === "com.google.antigravity/toggle-aux-pane") {
      fileRequests.push(params.uri);
      if (unsupported) fail(-32601, "Method not found");
      else if (params.uri.endsWith("missing.pdf")) reply({ isError: true, message: "File not found" });
      else if (params.uri.endsWith("error.pdf")) fail(-32000, "File permission error");
      else reply({});
    }
  });
  window.fixture = {
    get session() { return session; }, get drillCount() { return drillCount; }, fileRequests, openedLinks, messages,
    changeContent() { first = "**新增遮罩**\n\n" + maskExamples; },
    editQuoteParagraph() { lectureQuoteBody = "完全重写后的新段落，旧引文已不存在。"; },
    disableFilePane() { unsupported = true; },
    enableChat() { chatEnabled = true; },
    rejectNextLecture() { rejectLecture = true; },
    disableChat() { chatEnabled = false; },
    setTheme(theme) { send({ method: "ui/notifications/host-context-changed", params: { theme } }); },
    hidePane(hidden) { frameEl.style.display = hidden ? "none" : "block"; },
    delayNextDrill() { delayNextDrill = true; },
    flushDelayedDrill() { const fn = pendingDrillReply; pendingDrillReply = null; if (fn) fn(); },
    pushFullState(subject_id, view) {
      send({ method: "ui/notifications/tool-result", params: { content: [], structuredContent: buildState(subject_id, view) } });
    },
    setStaleSavedSubject(subject_id) {
      session = { ...(session ?? {}), subject_id, view: "today", launch_as_of: "stale", updated_at: Date.now() + 99999, scroll_marks: {}, step_mode: {} };
    },
    reopenDefault() {
      currentToolArgs = {};
      currentLaunch = { launch_only: true, default_launch: true, as_of: "fresh-reopen-" + Date.now(), view: "today", active_subject_id: null, subjects, queue: [] };
      const next = document.createElement("iframe");
      next.title = "Studio";
      frameEl.replaceWith(next);
      frameEl = next;
      frameEl.src = "/studio";
    },
  };
  frame.src = "/studio";
}

const html = `<!doctype html><style>body{margin:0}iframe{border:0;width:100vw;height:100vh;display:block}</style>
<iframe title="Studio"></iframe><script>(${fixture.toString()})()</script>`;
const server = createServer((req, res) => {
  res.setHeader("Content-Type", "text/html; charset=utf-8");
  if (req.url === "/studio") res.end(studio);
  else if (req.url === "/") res.end(html);
  else if (req.url === "/favicon.ico") { res.statusCode = 204; res.end(); }
  else { res.statusCode = 404; res.end(); }
});

async function until(label, read) {
  const end = Date.now() + 10000;
  let error;
  while (Date.now() < end) {
    try { if (await read()) return; } catch (caught) { error = caught; }
    await delay(40);
  }
  throw new Error(`Timed out waiting for ${label}`, { cause: error });
}

async function connect(url) {
  const socket = new WebSocket(url);
  await Promise.race([once(socket, "open"), delay(5000).then(() => assert.fail("DevTools connection timed out"))]);
  const pending = new Map();
  const requests = [];
  const failedResponses = [];
  let id = 0;
  socket.addEventListener("message", ({ data }) => {
    const reply = JSON.parse(data);
    if (reply.method === "Network.requestWillBeSent") requests.push(reply.params.request.url);
    if (reply.method === "Network.responseReceived" && reply.params.response.status >= 400) {
      failedResponses.push({ url: reply.params.response.url, status: reply.params.response.status });
    }
    if (reply.method === "Network.loadingFailed") {
      failedResponses.push({ url: reply.params.errorText, status: 0 });
    }
    const resolver = pending.get(reply.id);
    if (resolver) {
      pending.delete(reply.id);
      if (reply.error) resolver.reject(new Error(reply.error.message));
      else resolver.resolve(reply.result);
    }
  });
  return {
    requests, failedResponses, close: () => socket.close(),
    call(method, params = {}) {
      const serial = ++id;
      return new Promise((resolve, reject) => {
        pending.set(serial, { resolve, reject });
        socket.send(JSON.stringify({ id: serial, method, params }));
      });
    },
  };
}

async function regressions(browser, base) {
  await browser.call("Network.enable");
  await browser.call("Page.navigate", { url: base });
  async function evaluate(expression, host = false) {
    const result = await browser.call("Runtime.evaluate", {
      expression: host ? expression : `document.querySelector('iframe').contentWindow.eval(${JSON.stringify(expression)})`,
      returnByValue: true,
    });
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description ?? result.exceptionDetails.text);
    return result.result.value;
  }
  const wait = (label, expression, host = false) => until(label, () => evaluate(expression, host));
  const click = (selector) => evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`);
  const clickText = (name) => evaluate(`[...document.querySelectorAll('button')].find(e => !e.closest('[hidden]') && e.textContent.trim() === ${JSON.stringify(name)}).click()`);
  const openView = (name) => evaluate(`[...document.querySelectorAll('.tab-btn')].find(
    tab => tab.firstChild.textContent === ${JSON.stringify(name)}
  ).click()`);
  const menu = (selector, value) => evaluate(`(() => {
    const menu = document.querySelector(${JSON.stringify(selector)});
    menu.value = ${JSON.stringify(value)};
    menu.dispatchEvent(new Event('change'));
  })()`);
  const mode = (value) => menu(".lecture-mask-select", value);
  const jump = (value) => menu(".lecture-jump-select:not(.lecture-mask-select)", value);

  await wait("lecture after loading malformed session", "document.querySelector('.lecture-title')?.textContent === '01数据结构'");
  await wait("clean session mirror", "fixture.session.updated_at > 1 && fixture.session.scroll_marks.good && !('bad' in fixture.session.scroll_marks) && !('wrong' in fixture.session.scroll_marks)", true);
  const tree = await evaluate(`[...document.querySelectorAll('.lecture-list-card')].map(card => [
    card.querySelector('strong').textContent, card.style.getPropertyValue('--lecture-tree-depth') || '0'
  ])`);
  assert.deepEqual(tree.filter(([title]) => !title.startsWith("00-1A")), [
    ["00 概览", "0"], ["00-1导论", "0"], ["00-2 课程安排", "0"], ["00-10 总结", "0"],
    ["01数据结构", "0"], ["01A 地址", "1"], ["01A1 地址应用", "2"], ["01B 转发", "1"], ["2026-01-01", "1"],
    ["02 路由", "0"], ["10 复习", "0"], ["专题 01 对比", "0"], ["对比练习", "1"],
  ]);
  assert.deepEqual(tree.slice(2, 5).map(([, depth]) => depth), ["1", "1", "1"]);
  assert.deepEqual(tree.slice(2, 5).map(([title]) => title).sort(),
    ["00-1A补充", "00-1A（补充）", "00-1A · 细节"].sort());

  await mode("word");
  assert(await evaluate(`(() => {
    const mark = document.querySelector('mark');
    const punctuation = [...document.querySelectorAll('mark')].find(e => e.textContent.includes('单独冒号'));
    return mark.firstElementChild.textContent === '转发判定：' && !mark.firstElementChild.closest('.study-mask') &&
      mark.querySelector('.study-mask.is-masked').textContent.trim() === '依据 MAC 表转发' &&
      punctuation.firstElementChild.nextSibling.textContent === '：' &&
      punctuation.querySelector('.study-mask').textContent === '标点后答案';
  })()`));
  assert.deepEqual(await evaluate(`[...document.querySelectorAll('.lecture-prose strong')]
    .filter(e => ['下一行题干：', '标题题干：', '提示题干：'].includes(e.textContent))
    .map(e => [e.textContent, !!e.closest('.study-mask')])`), [["下一行题干：", false], ["标题题干：", false], ["提示题干：", false]]);
  await click(".study-mask");
  assert(await evaluate("document.querySelector('.study-mask').getAttribute('aria-pressed') === 'true'"));
  await evaluate("fixture.changeContent()", true);
  await clickText("刷新");
  await wait("lecture content reload", "document.querySelector('.study-mask')?.textContent === '新增遮罩'");
  assert(await evaluate("[...document.querySelectorAll('.study-mask')].every(e => e.classList.contains('is-masked'))"));

  await mode("sentence");
  assert.deepEqual(await evaluate(`[...document.querySelectorAll('#lec-sec-0 li > .md-li-body')].map(body => ({
    masks: [...body.querySelectorAll('.study-mask')].map(e => e.textContent.trim()),
    codes: [...body.querySelectorAll('code')].map(e => e.textContent),
  }))`), [
    { masks: ["下一行答案"], codes: [] },
    { masks: [], codes: [] }, { masks: [], codes: [] }, { masks: [], codes: [] },
    { masks: ["HTTP/2"], codes: ["https://example.com"] }, { masks: ["HTTP/3"], codes: [] },
    { masks: ["普通字重答案"], codes: [] }, { masks: ["443"], codes: ["端口："] },
    { masks: ["答案一", "答案二"], codes: [] }, { masks: [], codes: [] },
  ]);
  assert(await evaluate(`(() => {
    const block = document.querySelector('.md-li-body + .study-mask-block.is-masked');
    const strong = [...document.querySelectorAll('strong')].find(e => e.textContent === '粗体题干：');
    const multiline = [...document.querySelectorAll('strong')].filter(e => /第[一二]题：/.test(e.textContent));
    return block?.querySelector('ul')?.textContent === '条件 A条件 B' &&
      getComputedStyle(block.querySelector('ul')).visibility === 'hidden' &&
      strong.nextElementSibling?.matches('.study-mask') && multiline.length === 2 &&
      multiline.every(e => !e.closest('.study-mask') && e.nextElementSibling?.matches('.study-mask'));
  })()`));
  await click(".study-mask-block");
  assert(await evaluate("getComputedStyle(document.querySelector('.study-mask-block ul')).visibility === 'visible'"));

  await clickText("分步");
  const pressRight = (selector) => evaluate(`(() => {
    const target = document.querySelector(${JSON.stringify(selector)});
    target.focus();
    target.dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowRight', bubbles:true, cancelable:true}));
  })()`);
  await pressRight(".study-mask");
  assert(await evaluate("!document.querySelector('#lec-sec-0').hidden && document.querySelector('#lec-sec-1').hidden"));
  await jump("lec-qa");
  await wait("Q&A transient reveal", "!document.querySelector('#lec-qa').hidden");
  await pressRight(".lecture-qa summary");
  assert(await evaluate("document.querySelector('#lec-sec-1').hidden && !document.querySelector('#lec-qa').hidden"));
  await jump("lec-demos");
  assert(await evaluate("!document.querySelector('#lec-demos').hidden && document.querySelector('#lec-qa').hidden"));
  await wait("step mode remains saved", "Object.values(fixture.session.step_mode).some(x => x.enabled && x.section_id === 'lec-sec-0')", true);

  const select = (selector, text) => evaluate(`(() => {
    const element = [...document.querySelectorAll(${JSON.stringify(selector)})].find(e => e.textContent.includes(${JSON.stringify(text)}));
    element.scrollIntoView({block:'center',behavior:'instant'});
    const range = document.createRange();
    range.selectNodeContents(element);
    getSelection().removeAllRanges(); getSelection().addRange(range);
    document.dispatchEvent(new MouseEvent('mouseup', {bubbles:true}));
  })()`);
  const quote = async (selector, text) => {
    await select(selector, text);
    await wait("selection popover", "!document.querySelector('.quote-popover').hidden");
    await clickText("✎ 补充疑问");
  };
  await jump("lec-qa");
  await click(".lecture-qa summary");
  await quote(".lecture-qa-answer p", "历史回答");
  await evaluate(`(() => {
    const input = document.querySelector('.quote-dock-input');
    input.value = '保留我的草稿';
    input.dispatchEvent(new Event('input'));
  })()`);
  await jump("lec-sec-1");
  await quote("#lec-sec-1 p", "🚀");
  await wait("two independent drafts saved with astral quote intact", "fixture.session.quote_drafts?.length === 2 && fixture.session.quote_drafts[0].note === '保留我的草稿' && fixture.session.quote_drafts[1].quote === 'a'.repeat(599) + '🚀…' && fixture.session.quote_drafts[1].note === '' && fixture.session.quote_drafts[1].anchor.section_id === 'lec-sec-1'", true);
  await evaluate(`(() => {
    const input = document.querySelector('.quote-dock-input');
    input.value = '第二条独立疑问';
    input.dispatchEvent(new Event('input'));
  })()`);
  await click(".quote-dock-tab:nth-of-type(1)");
  assert.equal(await evaluate("document.querySelector('.quote-dock-input').value"), "保留我的草稿");
  await jump("lec-sec-0");
  await clickText("定位原文");
  await wait("quote locates inside Q&A with step mode intact", "!document.querySelector('#lec-qa').hidden && document.querySelector('.quote-location-flash')?.textContent === '历史回答的引用内容。' && document.querySelector('.lecture-read-controls button').getAttribute('aria-pressed') === 'true'");

  // Hold the post-hydration frame so a view change can deterministically supersede the jump.
  await evaluate(`(() => {
    const nativeFrame = requestAnimationFrame;
    const queued = [];
    window.requestAnimationFrame = callback => (queued.push(callback), queued.length);
    window.releaseFrames = () => {
      window.requestAnimationFrame = nativeFrame;
      queued.forEach(callback => nativeFrame(callback));
    };
  })()`);
  await clickText("定位原文");
  await click(".tabs .tab-btn:first-child");
  await wait("view switched before the jump frame", "document.querySelector('.tabs .tab-btn:first-child').getAttribute('aria-current') === 'page'");
  await evaluate("releaseFrames()");
  await click(".tabs .tab-btn:last-child");
  await wait("lecture reopened without the stale quote jump", "document.querySelector('#lec-qa')?.hidden && !document.querySelector('.quote-location-flash')");
  await quote("#lec-header h2", "01数据结构");
  await clickText("定位原文");
  await wait("header quote locates without leaving step mode", "document.querySelector('#lec-header .quote-location-flash') && document.querySelector('.lecture-read-controls button').getAttribute('aria-pressed') === 'true'");
  await clickText("发本条 ↗");
  await wait("single send removes only current draft", "fixture.messages.length === 1 && fixture.session.quote_drafts?.length === 2", true);
  await clickText("全部发送 (2) ↗");
  await wait("batch send dispatches remaining drafts and clears dock", "fixture.messages.length === 2 && fixture.messages[1].includes('追问 1') && fixture.messages[1].includes('保留我的草稿') && fixture.messages[1].includes('追问 2') && fixture.messages[1].includes('第二条独立疑问') && fixture.session.quote_drafts?.length === 0", true);

  await click(".lecture-sources summary");
  await click(".lecture-source-row:nth-of-type(1) .lecture-source-file");
  await wait("individual missing file error", "document.querySelector('.lecture-file-error')?.textContent.includes('File not found')");
  await click(".lecture-source-row:nth-of-type(2) .lecture-source-file");
  await wait("individual transport error", "[...document.querySelectorAll('.lecture-file-error')].some(e => e.textContent.includes('File permission error'))");
  assert(await evaluate("[...document.querySelectorAll('.lecture-source-file')].every(e => !e.disabled)"));
  await click(".lecture-source-row:nth-of-type(3) .lecture-source-file");
  await wait("successful open after previous failures", "fixture.fileRequests.at(-1).endsWith('present.pdf')", true);
  await wait("file drawer idle", "[...document.querySelectorAll('.lecture-source-file')].every(e => !e.disabled)");
  await evaluate("fixture.disableFilePane()", true);
  await click(".lecture-source-row:nth-of-type(3) .lecture-source-file");
  await wait("unsupported method disables file pane", "[...document.querySelectorAll('.lecture-source-file')].every(e => e.disabled) && !document.querySelector('.status-bar').textContent.includes('正在打开')");

  // Side-pane hide/reopen scroll memory: kept-alive display:none AND fresh default_launch remount.
  await clickText("分步");
  await wait("full lecture view restored", "!document.querySelector('#lec-sec-1').hidden");
  await evaluate(`(() => {
    const spacer = document.createElement('div');
    spacer.style.height = '1800px';
    document.querySelector('#lec-sec-1').append(spacer);
    window.scrollTo({ top: 520, behavior: 'instant' });
    window.dispatchEvent(new Event('scroll'));
  })()`);
  await wait("scroll saved to RAM session", "Object.values(fixture.session.scroll_marks).some(m => m.top >= 450)", true);
  await evaluate("fixture.hidePane(true)", true);
  await delay(120);
  await evaluate("fixture.hidePane(false)", true);
  await wait("scroll restored after kept-alive pane unhide", "window.scrollY >= 400");
  await evaluate("fixture.reopenDefault()", true);
  await wait("fresh default_launch remount restores lectures view and scroll", "document.querySelector('.lecture-title')?.textContent === '01数据结构' && window.scrollY >= 200");

  await click(".lecture-renumber");
  await wait("renumbering sends the active subject's lecture IDs and titles for confirmation",
    "fixture.messages.length === 3 && /net/.test(fixture.messages.at(-1)) && /旧编号.*→.*新编号/.test(fixture.messages.at(-1)) && /确认后，再调用 rename_lectures/.test(fixture.messages.at(-1)) && /dry_run/.test(fixture.messages.at(-1)) && /\"lecture_id\": \"intro-detail\"/.test(fixture.messages.at(-1)) && /\"title\": \"00-1A补充\"/.test(fixture.messages.at(-1))", true);

  await wait("renumber message acknowledged", "document.querySelector('.lecture-renumber:not(:disabled)')");
  await openView("知识图谱");
  await wait("single-subject concept graph", "document.querySelectorAll('.graph-node.external').length === 3");
  assert.deepEqual(await evaluate("[...document.querySelectorAll('.node-subject-badge')].map(node => node.textContent)"),
    ["计算基础 · 跨科先修", "应用 · 跨科延伸", "信号 · 跨科易混"]);
  const selectGraphNode = (name) => evaluate(`[...document.querySelectorAll('.graph-node')].find(
    node => node.getAttribute('aria-label').startsWith(${JSON.stringify(name + "，")})
  ).dispatchEvent(new MouseEvent('click', { bubbles: true }))`);
  for (const [concept, title, owner] of [["套接字", "应用", "app"], ["信号帧", "信号", "signal"]]) {
    await selectGraphNode(concept);
    await clickText("切到「" + title + "」查看 →");
    await wait("external concept jumps to " + title, `document.querySelector('.subject-select').value === ${JSON.stringify(owner)} &&
      document.querySelector('.drawer-title')?.textContent === ${JSON.stringify(concept)}`);
    await menu(".subject-select", "net");
    await wait("returned to network", "document.querySelector('.subject-select').value === 'net' && document.querySelectorAll('.graph-node.external').length === 3");
  }
  await selectGraphNode("二进制");
  await clickText("切到「计算基础」查看 →");
  await wait("external concept jumps to owner and retains focus",
    "document.querySelector('.subject-select').value === 'basic' && document.querySelector('.drawer-title')?.textContent === '二进制' && document.activeElement?.getAttribute('aria-pressed') === 'true'");

  await menu(".subject-select", "");
  await wait("all subjects defaults to the subject graph",
    "document.querySelector('.graph-segments button[aria-pressed=true]')?.textContent === '科目关系' && document.querySelectorAll('.subject-node').length === 5");
  assert(await evaluate(`(() => {
    const svg = document.querySelector('.subject-graph-svg');
    const net = [...svg.querySelectorAll('.subject-node')].find(node => node.getAttribute('aria-label').startsWith('网络，'));
    return svg.querySelectorAll('.edge-prereq[marker-end]').length === 2 &&
      getComputedStyle(svg.querySelector('.edge-related')).strokeDasharray !== 'none' &&
      svg.querySelector('.subject-edge-label').textContent === '1 概念 · 理解报文' &&
      net.textContent.includes('已掌握 1/2待练 3') &&
      Number(net.querySelector('.subject-progress').getAttribute('width')) === 95;
  })()`));
  const position = () => evaluate("document.querySelector('.graph-world').getAttribute('transform')");
  await wait("subject graph auto-fitted", "document.querySelector('.graph-world').getAttribute('transform') !== 'translate(24 24) scale(1)'");
  const zoomToFloor = () => evaluate(`(() => {
    const out = document.querySelector('.zoom-group button');
    for (let i = 0; i < 30; i++) out.click();
    return document.querySelector('.zoom-readout').textContent;
  })()`);
  const fitted = await position();
  await clickText("+");
  assert.notEqual(await position(), fitted);
  const zoomed = await position();
  await evaluate("document.querySelector('.subject-graph-svg').dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))");
  assert.notEqual(await position(), zoomed);
  await clickText("适应视图");
  assert.equal(await position(), fitted);
  assert.equal(await zoomToFloor(), "10%");
  const floor = await position();
  await clickText("−");
  assert.equal(await position(), floor);
  await clickText("适应视图");
  const light = await evaluate("getComputedStyle(document.querySelector('.subject-node .node-card')).fill");
  await evaluate("fixture.setTheme('dark')", true);
  await wait("dark subject graph", `document.documentElement.dataset.theme === 'dark' &&
    getComputedStyle(document.querySelector('.subject-node .node-card')).fill !== ${JSON.stringify(light)}`);
  await evaluate("fixture.setTheme('light')", true);
  await wait("light subject graph", "document.documentElement.dataset.theme === 'light'");
  await selectGraphNode("网络");
  assert(await evaluate(`(() => {
    const drawer = document.querySelector('.subject-drawer');
    return ['能解释分层协议', '先修科目', '后续延伸', '平行关联', '待练', '1/2'].every(text => drawer.textContent.includes(text)) &&
      drawer.querySelectorAll('.subject-concept-pair').length === 3;
  })()`));
  await clickText("计算基础");
  assert.equal(await evaluate("document.querySelector('.drawer-title').textContent"), "计算基础");
  await selectGraphNode("网络");
  await clickText("套接字");
  await wait("subject drawer concept pair opens the other subject and focuses its concept",
    "document.querySelector('.subject-select').value === 'app' && document.querySelector('.drawer-title')?.textContent === '套接字'");
  await menu(".subject-select", "");
  await wait("back to subject graph", "document.querySelector('.subject-node')");
  await selectGraphNode("独立科目");
  assert.equal(await evaluate("document.querySelector('.subject-drawer .subject-concept-links') === null"), true);
  await clickText("进入该科目概念图谱 →");
  await wait("isolated subject primary navigation",
    "document.querySelector('.subject-select').value === 'isolated' && document.querySelector('.empty-note')?.textContent.includes('暂无概念')");

  await menu(".subject-select", "");
  await wait("all scope before concept toggle", "document.querySelector('.subject-node')");
  await clickText("全部概念");
  await wait("all-concepts toggle and subject badges",
    "document.querySelector('.graph-segments button[aria-pressed=true]')?.textContent === '全部概念' && document.querySelectorAll('.node-subject-badge').length === 5");
  assert.equal(await evaluate("document.querySelectorAll('.graph-node.external').length"), 0);
  assert.equal(await zoomToFloor(), "10%");
  await selectGraphNode("信号帧");
  await clickText("进入该科目概念图谱 →");
  await wait("all-concepts drawer can enter owning subject",
    "document.querySelector('.subject-select').value === 'signal' && document.querySelector('.drawer-title')?.textContent === '信号帧'");
  await openView("课程讲义");
  await wait("empty lecture library omits renumbering",
    "document.querySelector('.lecture-library .empty-note') && !document.querySelector('.lecture-renumber')");
  await evaluate("fixture.rejectNextLecture()", true);
  await menu(".subject-select", "");
  await wait("all subjects with lectures but no owner omits renumbering",
    "document.querySelector('.subject-select').value === '' && document.querySelector('.lecture-list-card:not(:disabled)') && !document.querySelector('.lecture-renumber')");
  await click(".lecture-list-card");
  await wait("all subjects with selected lecture names its renumber target",
    "document.querySelector('.subject-select').value === '' && document.querySelector('.lecture-renumber:not(:disabled)')?.title === '整理「网络」的讲义编号'");
  await menu(".subject-select", "net");
  await wait("network lecture library returned", "document.querySelector('.lecture-renumber')");
  await wait("network lecture session persisted", "fixture.session?.view === 'lectures' && fixture.session?.subject_id === 'net'", true);
  await evaluate("fixture.disableChat(); fixture.reopenDefault()", true);
  await wait("host without chat omits renumbering", "document.querySelector('.lecture-list-card') && !document.querySelector('.lecture-renumber')");

  // --- Audit regressions (Q-07, Q-08, Q-10, Q-12, F-09, F-10, F-11) ---
  await evaluate("fixture.enableChat(); fixture.reopenDefault()", true);
  await wait("reopened with chat enabled", "document.querySelector('.lecture-article')");

  // Q-08: Mermaid plain-text URL label renders as SVG instead of falling back to source
  await wait("mermaid plain-text URL label renders SVG",
    "document.querySelector('.md-mermaid-stage svg') && !document.querySelector('.md-mermaid-error')");

  // Q-10: Lecture Q&A <details> open state preserved across re-render
  await evaluate("document.querySelector('.lecture-qa summary').click()");
  await wait("qa opened", "document.querySelector('.lecture-qa')?.open === true");
  await click(".lecture-sticky-bar button");
  await wait("qa stays open after sidebar toggle", "document.querySelector('.lecture-qa')?.open === true");
  await click(".lecture-sticky-bar button");

  // Q-12: Mask mode & revealed progress persist across reopenDefault
  await menu(".lecture-mask-select", "word");
  await wait("word mask enabled", "document.querySelectorAll('.study-mask.is-masked').length > 0");
  await click(".study-mask");
  await wait("first mask revealed and saved", "fixture.session?.mask_mode && Object.values(fixture.session.mask_mode).some(m => m.mode === 'word' && m.revealed.includes(0))", true);
  await evaluate("fixture.reopenDefault()", true);
  await wait("mask mode and revealed state restored", "document.querySelector('.lecture-mask-select')?.value === 'word' && document.querySelectorAll('.study-mask[aria-pressed=true]').length >= 1");

  // Q-07: Analytics full 5-view render (subjects_breakdown + jol_series)
  await openView("FSRS 洞察");
  await wait("analytics view renders cleanly with jol_series & breakdown",
    "document.querySelector('.panel') && document.body.textContent.includes('TCP 传输')");

  // Q-10: Mistakes view toggle preserves keyboard focus
  await openView("双栏错题本");
  await wait("mistakes view rendered", "document.querySelector('[data-mistake-toggle]')");
  await click("[data-mistake-toggle]");
  await wait("mistake card collapsed and focus restored",
    "document.activeElement?.hasAttribute('data-mistake-toggle') && document.activeElement.getAttribute('aria-expanded') === 'false'");

  // Q-07 + F-11: Today view MCQ submit + open-ended tutor handoff (includes JOL + locks self-score)
  await openView("今日刷卡");
  await wait("today queue loaded", "document.querySelectorAll('.queue-card').length === 2");
  assert.equal(await evaluate("document.querySelectorAll('.option-btn a').length"), 0);
  await click(".option-btn");
  await wait("mcq feedback shown", "document.querySelector('.result-card')");
  await evaluate("document.querySelectorAll('.queue-card')[1].click()");
  await wait("open-ended card selected", "document.querySelector('.tutor-answer-input')");
  await click("#jol-4");
  await evaluate(`(() => { const el = document.querySelector('.tutor-answer-input'); el.value = '按最长掩码匹配'; el.dispatchEvent(new Event('input')); })()`);
  await click(".tutor-answer .btn-chat");
  await wait("open-ended handed off to tutor with JOL and self-score locked",
    "document.querySelector('.tutor-answer .btn-chat')?.textContent.includes('已交导师批改') && !document.querySelector('.score-grid')");
  assert(await evaluate("fixture.messages.at(-1).includes('JOL') && fixture.messages.at(-1).includes('4/5')", true));
  await clickText("翻转看参考答案（只读）");
  await wait("read-only reveal shown without self-score buttons",
    "document.querySelector('.reveal-card') && !document.querySelector('.score-grid')");

  // F-09: Stale drill response does not overwrite newer pushed subject/view
  await evaluate("document.querySelectorAll('.queue-card')[0].click()");
  await wait("mcq card ready for race test", "document.querySelector('.option-btn')");
  await evaluate("fixture.delayNextDrill()", true);
  await click(".option-btn");
  await evaluate("fixture.pushFullState('app', 'analytics')", true);
  await wait("host switched to app analytics", "document.querySelector('.subject-select').value === 'app' && document.querySelector('.tab-btn[aria-current=page]')?.textContent.includes('FSRS')");
  await evaluate("fixture.flushDelayedDrill()", true);
  await delay(150);
  assert.equal(await evaluate("document.querySelector('.subject-select').value"), "app");

  // F-10: Stale saved subject_id falls back cleanly to global scope on default reopen
  await evaluate("fixture.setStaleSavedSubject('deleted-subject'); fixture.reopenDefault()", true);
  await wait("stale subject fell back to global scope cleanly",
    "document.querySelector('.subject-select:not(:disabled)') && document.querySelector('.subject-select').value === ''");

  // --- New regressions: All-courses collapsible grouping, clickable external links, roadmaps drawer, dual buttons ---
  await openView("课程讲义");
  await wait("all-courses grouped lectures rendered in dropdown order",
    "Array.from(document.querySelectorAll('.lecture-subject-group')).map(el => el.dataset.subjectId).join(',') === 'net,app'");
  assert.deepEqual(
    await evaluate("Array.from(document.querySelectorAll('.lecture-subject-group[data-subject-id=app] .lecture-list-card strong')).map(el => el.textContent)"),
    ["01 套接字基础", "02 HTTP 客户端"],
  );
  // Collapsing a subject group persists across re-renders
  await evaluate("document.querySelector('.lecture-subject-group[data-subject-id=app] summary').click()");
  await wait("app group collapsed", "document.querySelector('.lecture-subject-group[data-subject-id=app]')?.open === false");
  await click(".lecture-subject-group[data-subject-id=net] .lecture-list-card");
  await wait("net lecture selected with dual buttons",
    "document.querySelector('.lecture-renumber') && document.querySelector('.lecture-merge')");
  assert.equal(await evaluate("document.querySelector('.lecture-subject-group[data-subject-id=app]')?.open"), false);
  await click(".lecture-merge");
  await wait("merge prompt sent to chat", "fixture.messages.at(-1)?.includes('delete_lectures')", true);

  // Reference library drawer: roadmap opens in main reader with clickable http(s) links and javascript: blocked
  await menu(".subject-select", "net");
  await wait("single subject net lectures rendered", "!document.querySelector('.lecture-subject-group') && document.querySelector('.lecture-sources summary')");
  await evaluate("const d = document.querySelector('.lecture-sources'); if (!d.open) d.querySelector('summary').click();");
  await wait("roadmap item visible in reference library", "document.querySelector('.lecture-roadmap-btn') && document.querySelector('.lecture-source-ext')");
  await click(".lecture-source-ext");
  await wait("source external URL opened via ui/open-link", "fixture.openedLinks.includes('https://example.org/source-guide')", true);
  await click(".lecture-roadmap-btn");
  await wait("roadmap rendered in main reader", "document.querySelector('.lecture-roadmap-article') && document.querySelectorAll('.lecture-roadmap-article a.md-link').length === 3");
  assert.equal(await evaluate("document.querySelectorAll('.lecture-roadmap-article a[href^=\"javascript:\"]').length"), 0);
  assert.equal(await evaluate("document.querySelectorAll('.lecture-roadmap-article img').length"), 0);
  assert(await evaluate("document.querySelector('.lecture-roadmap-article').textContent.includes('示意配图') && !document.querySelector('.lecture-roadmap-article').textContent.includes('!示意配图')"));
  await evaluate("document.querySelector('.lecture-roadmap-article a.md-link').click()");
  await wait("roadmap markdown link opened via ui/open-link", "fixture.openedLinks.includes('https://example.org/course/net')", true);
  // Switching away to another view and returning clears roadmapSubjectId so lecture reader is visible
  await openView("今日刷卡");
  await wait("switched to today view", "document.querySelector('.queue-card')");
  await openView("课程讲义");
  await wait("returning to lectures clears roadmap view", "document.querySelector('.lecture-article') && !document.querySelector('.lecture-roadmap-article')");

  // Q-07: Strict offline + same-origin network whitelist (zero 404s or external URLs)
  const allowedUrls = new Set([base, `${base}studio`, `${base}favicon.ico`]);
  assert.deepEqual(browser.requests.filter((url) => !allowedUrls.has(url) && !/^(data|blob):/.test(url)), []);
  assert.deepEqual(browser.failedResponses, []);
  console.log("Studio UI regressions passed in Chrome. External network requests: 0.");
}

await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
const base = `http://127.0.0.1:${server.address().port}/`;
const profile = await mkdtemp(join(tmpdir(), "learning-studio-regressions-"));
const child = spawn(chrome, [
  "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--no-proxy-server",
  "--disable-background-networking", "--disable-component-update", "--disable-extensions",
  "--host-resolver-rules=EXCLUDE 127.0.0.1, MAP * ~NOTFOUND", "--remote-debugging-port=0", `--user-data-dir=${profile}`, "about:blank",
], { stdio: "ignore", windowsHide: true });
try {
  let port;
  await until("Chrome DevTools port", async () => {
    port = (await readFile(join(profile, "DevToolsActivePort"), "utf-8")).split("\n")[0];
    return port;
  });
  const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  const browser = await connect(targets.find((target) => target.type === "page").webSocketDebuggerUrl);
  try { await regressions(browser, base); } finally { browser.close(); }
} finally {
  if (child.exitCode === null) {
    const exit = once(child, "exit");
    child.kill();
    await Promise.race([exit, delay(1000)]);
  }
  server.close();
  await rm(profile, { recursive: true, force: true, maxRetries: 3 }).catch(() => {});
}
