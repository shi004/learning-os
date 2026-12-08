# AI 辅助人类学习社区生态全景调研：插件、Agent Skill、MCP Server 与全栈工具链（2026）

> **调研来源与核校说明（Research Note）**
> - **来源**：本报告由 **Gemini Deep Research** 辅助完成海内外开源社区全景检索与起草（数据快照基准：**2026 年 12 月**），随后经 LearningOS 维护者通读核校、清理排版瑕疵，并保留原报告的 4 张高清核心配图（详见 `docs/research/images/`）。
> - **边界说明**：文中引用的第三方仓库 Star 数、目录收录量与实证数据均为 2026 年末的公开快照，仅反映社区关注度与当时生态格局，不构成对任何第三方仓库长期维护状态或安全性的背书；安装任何第三方 Skill / MCP 前，请务必遵循第八章的安全审计清单。
> - **与 LearningOS 的关系**：这份全景调研直接启发了 LearningOS 的核心设计取舍（如“MCP 核心裁剪至 18–25 个工具”“Skill 渐进式披露”“0-Token 确定性分诊/体检”“本地 SQLite FTS5 + Obsidian 透明存储”）。参见 [系统架构说明](../architecture.md) 与 [致谢与设计灵感](../../ACKNOWLEDGMENTS.md)。

---

截至 2026 年 12 月，以 GitHub 为核心的开源社区已围绕“AI 辅助人类学习”演化出高度模块化且分工明确的技术生态，超越了早期单一的对话式套壳应用，形成了 **MCP Server（标准化数据与工具连接层）、Agent Skill（`SKILL.md` 标准化教学法与工作流层）、宿主原生插件（浏览器/知识库/文献/记忆卡/IDE/电纸书嵌入层）以及全栈自托管学习平台**四大支柱并行互补的格局。据第三方索引目录与行业博客披露，MCP 目录 Glama 收录的服务器已超过 12.8 万个（但社区观察指出其中大量仓库已停更），Vercel 支持的 `skills.sh` 与聚合站点 `SkillsMP` 抓取索引的公开 GitHub Skill 则分别达到 136.8 万至 150 万以上与 200 万以上；与此同时，围绕个人知识管理、论文精读、间隔重复与苏格拉底式辅导的代表性开源项目（如 `mattpocock/skills`、`HKUDS/DeepTutor`、`kepano/obsidian-skills`、`THU-MAIC/OpenMAIC`、`lfnovo/open-notebook`）均已突破数万乃至数十万 GitHub Star 量级。

不过，生态高速扩张背后潜藏着三项直接影响学习成效与数据安全的现实约束。第一是**认知卸载（Cognitive Offloading）陷阱**：2025 至 2026 年多项随机对照试验表明，无教学护栏的通用 AI 虽能短期拉高练习得分，却在撤走 AI 后的高中数学闭卷考中导致成绩下降 17%，在编程理解测验中拉低得分 17 个百分点；唯有通过苏格拉底反问、费曼复述、主动回忆与分步脚手架约束模型行为，才能避免能力空心化。第二是**上下文膨胀与接入路线分化**：MCP 协议会在每轮请求前预先注入全部工具定义，造成较高的常驻 Token 开销——以头部文献工具 `54yyyu/zotero-mcp` 官方文档对比为例，常规 MCP 模式常驻约 8k Tokens，而改用其 `zotero-cli + Agent Skill` 路线后空闲仅占 98 Tokens（降幅约 98.8%），触发后才按需读取约 7,944 Tokens 的命令参考；这促使 2026 年社区逐步形成“无 Shell 客户端走 MCP、带 Shell 终端 Agent 优先 CLI+Skill”的务实分工。第三是**开源供应链安全风险**：Hugging Face 社区规则化安全审计数据集（`jasonzhuyansen/agent-skills-security-grades`）对 21,582 个 Star ≥ 5 的热门 Skill 评估显示，约每 30 至 32 个就有 1 个（约 3.1%–3.3%）触发不安全或拒绝评级；2026 年 11 月曝光的 TrojanPony 恶意投毒活动更借助 413 个仿冒仓库绕过了 `skills.sh` 上三家独立安全扫描器。

本报告综合 GitHub、官方 MCP Registry、Glama、Smithery、`skills.sh`、`SkillsMP`、PyPI/npm、Gitee、Hugging Face Spaces 以及 Reddit、Hacker News、V2EX、LINUX DO、少数派等海内外社区一手资料（数据统计基准截至 2026 年 12 月），系统拆解底层架构取舍、实证认知科学基线、全量 MCP/Skill/插件/平台图谱、安全防线以及五类学习者的最小可行组合方案。

## 一、底层架构解构：MCP、Agent Skill、原生插件与 CLI 的协同与取舍

在挑选与组装个人 AI 学习工具前，需先辨明社区中高频出现却常被混为一谈的四类扩展机制：**MCP Server、Agent Skill、宿主原生插件（Plugin/Extension）与 CLI 工具**。它们并非相互取代的竞争品，而是分担 AI 学习系统中不同职能的协同层级。

![AI 辅助学习四层架构：宿主入口层、教学法与行为层、协议与连接层、学习数据与实践底座](images/chart-1-layered-architecture.png)

从技术分工来看，**MCP（Model Context Protocol）** 是由 Anthropic 发起并获得广泛跨平台支持的开放协议，常被类比为 AI 工具层的“USB-C 接口”，负责解决模型与外部学习数据之间的标准化连接、鉴权、传输与结构化工具调用问题。在传输协议上，MCP 支持本地标准输入输出（stdio）与远程网络协议（Streamable HTTP；早期的 SSE 传输已在新服务器中被官方弃用，逐步向 Streamable HTTP 迁移）。相比之下，**Agent Skill** 是以 `SKILL.md` 为核心、搭配可选 `scripts/` 脚本与 `references/` 参考文档的便携式指令包，采用渐进式披露（Progressive Disclosure）机制：常态下仅向模型加载极简的名称与触发描述，直到学习请求命中条件时才按需展开完整的教学步骤、评分标准与领域规则。**宿主原生插件**（如 Obsidian 社区插件、Zotero `.xpi`、Anki Add-on、Chrome 扩展、KOReader Lua 插件）则寄生于学习者日常打开的软件界面之中，消除窗口切换成本。而在 Claude Code、Codex、Cursor 等现代 Agent 生态中，Plugin（插件包）已成为更高阶的分发容器，能够将 `.mcp.json` 连接配置、多个 `SKILL.md`、斜杠命令、生命周期 Hook 与子智能体打包为一条命令即可安装的完整学习套件。

| 维度 | MCP Server（协议连接层） | Agent Skill（`SKILL.md` 行为层） | 宿主原生插件（UI 嵌入层） | CLI 工具（命令行直连层） |
| --- | --- | --- | --- | --- |
| **核心职责** | 解决“连什么”：提供外部 API/数据库的标准化读写工具、资源与提示模板 | 解决“怎么教/怎么做”：沉淀苏格拉底教学法、论文精读 SOP、知识编译规范 | 解决“在哪学”：直接嵌入浏览器、Zotero、Obsidian、Anki、电纸书原生界面 | 解决“低开销执行”：供带终端能力的 Agent 通过 Bash/Shell 直接调用 |
| **分发形态** | `npx`、`uvx`、Docker、`.mcpb` 一键包、远程 HTTPS URL | `SKILL.md` 文件夹、`npx skills add`、插件市场 | Chrome `.crx`、Zotero `.xpi`、`.ankiaddon`、Obsidian 市场、`.koplugin` | `pip`/`uv tool`/`npm`/`brew` 二进制或脚本 |
| **Token 开销特征** | 启动即向每轮请求注入所有工具 Schema，易造成上下文膨胀 | 空闲开销极低（几十至百余 Token），触发后再按需加载正文与参考资料 | 仅在用户主动触发侧边栏或划词动作时按选区上下文计费 | 几乎无常驻 Schema 开销，依赖模型先验知识或配套 Skill 按需查阅帮助 |
| **权限与安全控制** | 支持服务端只读开关、工具白名单、删除确认门控与审计边界 | 本质是自然语言指令加可选脚本，权限受宿主沙箱约束，但易藏匿恶意载荷 | 遵循宿主软件权限模型，但常需访问本地笔记、浏览器 Cookie 或 API Key | 依赖 Shell 权限，若无外层审批机制则缺乏细粒度审计与限流 |
| **最适用的学习宿主** | Claude Desktop、ChatGPT、Cherry Studio 等无终端 GUI 客户端 | Claude Code、Codex、Cursor、Windsurf、Gemini CLI、OpenCode 及各类通用对话工具 | 重度沉浸于特定阅读/记忆软件（Zotero、Obsidian、Anki、视频网站、电纸书）的学习者 | 熟悉命令行的开发者与科研人员，用于大规模文献或笔记批处理 |

2026 年在 Reddit（`r/ClaudeCode`、`r/ObsidianMD`）与少数派等一线技术社区，围绕“Agent Skill 搭配 CLI 是否正在替代 MCP”展开了密集讨论。引发争议的直接工程痛点是上下文预算耗竭与工具过载：当学习者同时接入 Obsidian、Zotero、Anki、Canvas 等多个重型 MCP 服务器时，上百个工具的 JSON 描述会在用户输入任何问题前占满数万 Token，既抬高调用成本，又会降低模型选择正确工具的准确率。例如，开源项目文档实测 Cursor IDE 所有已启用 MCP 服务器合计存在约 40 个工具的软上限；而头部文献连接器 `54yyyu/zotero-mcp` 给出了直观的数据对照——常规 MCP 模式每轮常驻约 8k Tokens 的全量工具定义，改用其内置的 `zotero-cli + Agent Skill` 路线后，空闲状态仅占用 **98 Tokens**（压缩约 81 倍、降幅约 98.8%），只有在 Agent 判定需要检索文献时才会按需打开约 7,944 Tokens 的完整命令参考。

![MCP 上下文开销与工具面膨胀实测：为什么需要按需加载与工具集裁剪](images/chart-2-mcp-context-overhead.png)

> *编者注*：LearningOS 的 `learning-core` 默认暴露 25 个工具（模型可见 19 个 + Studio 面板内部 6 个），在 `LEARNING_HOST_PROFILE=headless` 下进一步收敛为 **18 个工具**，并通过 `LEARNING_DISABLED_TOOLS` 支持按需裁剪。

基于这一实测对比，2026 年的工程选型已经非常清晰。当学习者使用 Claude Desktop、ChatGPT 网页/桌面端或 Cherry Studio 等**无法直接调用本机终端的图形客户端**时，MCP 是当前最通用的标准连接桥梁，配置时应优先选择支持工具分组裁剪（如 `ZOTERO_MCP_TOOLSETS`、`DISABLED_TOOLS`、`CANVAS_ROLE=student`）或原生精简工具面（10–25 个工具）的服务器。相反，当使用 Claude Code、Codex、Cursor、Gemini CLI 或 OpenCode 等**自带 Shell 与文件读写能力的 Agent** 时，管理 Obsidian 等纯本地 Markdown 笔记库往往直接通过文件工具配合 `kepano/obsidian-skills` 或 `CLAUDE.md` 即可胜任，无需再架设额外的 Obsidian MCP；而对于 Zotero、Microsoft Learn 这类官方或社区同时提供 CLI 与 Skill 的产品，CLI+Skill 则是控制 Token 开销的首选路径。只有在需要跨服务联合编排、对接无本地 CLI 的云端平台（如 Notion、Readwise、Canvas LMS），或需要通过协议层强制施加只读边界、确认门控与调用审计时，在终端 Agent 中挂载 MCP 才最具治理价值。

## 二、实证认知科学基线：为什么“怎么用 AI”比“用哪个插件”更决定学习效果

在部署琳琅满目的 AI 总结、题库与制卡插件之前，2025 至 2026 年间多项发表于权威期刊或实验室的实证研究揭示了一个反直觉却至关重要的事实：**决定 AI 是放大人类学习还是掏空人类能力的分水岭，并非底层模型的智力上限，而是交互工具是否内置了阻断“认知卸载”的教学法护栏**。

这一系列对照实验背后的心理机制被称为“流畅度错觉（Illusion of Competence）”与“认知投降（Cognitive Surrender）”。当大模型瞬间生成结构工整的代码、详尽的文献综述或上百张精美的闪卡时，大脑很容易将“当下顺畅看懂（提取流畅度，Fluency Strength）”误判为“已经牢记并能迁移（存储强度，Storage Strength）”。在 Anthropic 2026 年 2 月发表的 52 人随机对照实验中（arXiv:2601.20245），AI 组在完成任务的速度上并未达到统计显著优势，却在随后涵盖调试、代码阅读与概念理解的测验中落后纯手写组 17 个百分点（50% 对 67%，Cohen's d=0.738，p=0.010），其中**调试（Debugging）能力**——恰恰是监督 AI 生成代码的核心技能——受损最严重。定性剖析显示，将编码或排错全权外包的子组测验均分跌破 40%，而那些在自主编码过程中坚持亲手解决报错、仅向 AI 追问原理和概念的参与者则保持了高掌握度。同时必须审慎界定证据边界：Anthropic 该项研究样本量较小（n=52，各交互模式子组仅 n=4），其子组行为归类属于探索性定性观察而非严格因果证明，也未追踪长期技能衰退；哈佛 Kestin 等人（*Scientific Reports*，2025）的物理 AI 导师实验虽在短期测验中取得逾两倍增益，但长期留存与单一教学要素的归因仍待进一步验证；谷歌 LearnLM 与 Eedi 在英国中学开展的随机对照研究（由斯坦福 SCALE 综述与谷歌教育报告披露）则显示经过苏格拉底微调的 Guided Learning 将数学成绩提升了 0.258 个标准差。综合来看，有护栏的引导式交互与无约束的“直接给答案”之间存在显著分化。

![有无教学护栏决定学习成败：2025–2026 年核心 AI 学习随机对照实验证据](images/chart-3-rct-evidence.png)

上述研究直接推动了产业界与开源社区的双向转向。一方面，三大基础模型厂商在 2025 年相继推出内置教学护栏的**官方学习模式**：Anthropic 于 2025 年 4 月率先在 Claude for Education 中上线 **Claude Learning Mode** 并于同年 8 月向全量 Claude.ai 用户开放，侧重纯粹苏格拉底式反问；OpenAI 于 2025 年 7 月上线 **ChatGPT Study Mode**，全套餐免费开放并支持测验与家长默认设置；Google 于 2025 年 8 月推出基于 LearnLM 的 **Gemini Guided Learning**，主打分步提问引导。需要坦诚说明的是，**截至 2026 年末，学术界仍缺乏针对这三款官方学习模式的独立同行评审横向对比基准**，社区流传的量化打分多来自自媒体或独立博主测评，仅宜作为交互风格参考。

另一方面，在以 Reddit `r/Anki` 为代表的一线间隔重复社区中，资深学习者对“把整本教材或 PDF 扔给 AI 一键批量生成闪卡”形成了普遍警觉。长期实战暴露出三大反噬：（1）**卡组膨胀与复习瘫痪**，AI 无法识别哪些是学习者早已掌握的常识、哪些才是未来真正会遗忘的薄弱环节，批量制卡极易制造庞大垃圾复习队列；（2）**错失“制卡即深度编码”的认知红利**，亲手将复杂材料拆解为原子化问答的过程本身就是高效的理解与提炼训练；（3）**幻觉摧毁记忆信任**，哪怕卡片中只有极小比例混入 AI 编造的错误细节，学习者也会在背诵时对整个牌组产生怀疑。因此，社区公认的高效工作流是人机协同（Human-in-the-Loop）：先借助 AI 辅助精读与苏格拉底追问真正消化内容，再由人圈定高价值知识点，交由 AI 辅助润色原子化提问、补齐词根/例句/语音，并在写入 Anki 前经过人工逐条审核或 `dryRun` 预览。

## 三、GitHub 全景榜单与核心生态格局

为呈现开源社区的真实重心与资源梯度，下图汇总了 2026 年末 GitHub 上四大核心学习赛道中最具代表性的项目 Star 量级，并同步呈现外部聚合市场与安全审计的宏观基线。需明确的是，GitHub Star 衡量的是开发者社区关注度与传播热度，不能直接等同于经过严格课堂实验验证的教学成效（第三方维基评论对 DeepTutor 的爆发式增长亦作出了同等提示）；同样，部分垂直学习 MCP 与教学 Skill（如 `canvas-mcp`、`anki-mcp-server`、`Bloom`、`learning-skill`）尽管绝对 Star 数远低于通用开发套件，但在具体学习闭环中具有极高的实战价值。

![2026 GitHub AI 辅助学习开源生态全景：核心项目 Star 格局与市场规模](images/chart-4-github-ecosystem-2026.png)

透过 2026 年的演进格局，开源 AI 学习工具呈现出三条鲜明主线。首先是**本地优先（Local-First）与数据主权回归**：无论是 Obsidian、思源笔记、Open Notebook 还是 SurfSense，均将个人学习资料、向量索引与进度记录保留在本地 Markdown 或 SQLite 文件中，允许用户自由切换云端大模型 API 或本地 Ollama 模型。其次是**从“临时 RAG 切片”转向“Karpathy LLM Wiki 知识复利”**：2026 年 Andrej Karpathy 提出的 LLM Wiki 范式在 GitHub 催生了大量开源实现，其核心逻辑在于不再每次提问都重新切分检索零散文档碎片，而是在资料入库时由 Agent 直接将其“编译”为相互双向链接的实体页与概念页，并通过周期性 Lint 体检自动标出论点矛盾与孤立节点。第三是**跨 Agent 运行时高度互通**：头部工具（如 `54yyyu/zotero-mcp`、`kepano/obsidian-skills`、`obra/superpowers`、`mattpocock/skills`、`vishalsachdev/canvas-mcp`）普遍同时适配 Claude Code、OpenAI Codex、Cursor、Windsurf、Gemini CLI、GitHub Copilot 与 OpenCode，大幅降低了工具迁移成本。

## 四、MCP Server 全量图谱：打通记忆、笔记、文献、课程与多媒体的连接层

按底层学习数据载体划分，社区中面向人类学习的 MCP Server 已系统性地覆盖五大领域。以下逐一梳理各赛道核心仓库、架构差异与实操边界。

### 4.1 间隔重复与记忆卡（Anki / RemNote / Engram / Headless FSRS / Mochi / Rember）

在记忆巩固赛道，**Anki 生态**是社区 MCP 实现最密集的区域，技术路线分化为“经由 AnkiConnect 插件桥接”“直接内嵌于 Anki 进程”“无头独立调度引擎”以及“云端托管制卡”四种方案。

| 项目 / 仓库 | Stars / 协议 | 架构与连接方式 | 核心能力与差异化亮点 | 适用场景与注意项 |
| --- | --- | --- | --- | --- |
| `ankimcp/anki-mcp-server` 与 `anki-mcp-server-addon` | 587★ / 79★；MIT | STDIO/HTTP + 内置 OAuth 隧道（`wss://tunnel.ankimcp.ai`）；另有 Anki 内嵌插件（代码 `124672614`） | **工具面最全**：暴露 **53 个工具**（42 核心 + 11 GUI）；内嵌插件免 Node.js 与 AnkiConnect；媒体导入内置 MIME 校验与 SSRF 防护 | 支持网页版 ChatGPT/Claude.ai 远程直连本机 Anki；建议配置 `DISABLED_TOOLS=gui*` 精简工具面 |
| `nailuoGG/anki-mcp-server` | 257★；MIT | Node.js（`npx`）经由 AnkiConnect | 覆盖牌组、标签、笔记模板、批量制卡与同步；**`anki_sync` 强制二次确认**防覆盖；配套 Claude Code Skill（`npx skills add nailuoGG/anki-mcp-server@anki`）与只读评测集 | 适合 Claude Code 与 Cline 用户，MCP 与 Skill 协同顺畅 |
| `nietus/anki-mcp` | 44★；MIT | Node.js + `.mcpb` Claude Desktop 包，经由 AnkiConnect | 专注**复习诊断与复盘**：35 个工具，支持对话中抽考、追踪记忆留存率、定位高频遗忘“吸血鬼卡片（Leeches）”、批量挂起及 `add_card_with_audio`；**写操作支持 `dryRun: true` 预览** | 适合需要 AI 协助体检老旧牌组、排查记忆盲区的重度 Anki 用户 |
| `samefarrar/mcp-ankiconnect` | 13★ | Python（`uv`）经由 AnkiConnect | 以 XML 格式返回当日到期卡片，主打极简对话式复习（“带我过一遍今天的卡片”） | 适合轻量级日常口头问答抽查 |
| `spacholski1225/anki-connect-mcp` | 社区项目 | `npx` 或 Docker，经由 AnkiConnect | 支持 Docker 宿主机网络桥接与 `alwaysAllow` 只读工具白名单免审批配置 | 适合容器化或精细授权环境 |
| `htlin222/yanki-mcp-server` | 社区项目 | `npx`，fork 自 `scorzeth/anki-mcp-server` | 独创**按日期自动分层牌组**（`DECK::YYYY::MM::DD`），免去制卡时反复纠结分类目录，天然留存学习时间轴 | 适合高频收集碎片知识点、按课程周次复习的学习者 |
| `ray-amjad/anki-mcp-for-voice-agents` | 社区项目 | Node.js SSE + ngrok 隧道，经由 AnkiConnect | 专为 **11.ai 等实时语音 Agent** 打造，支持散步、运动时免提语音听题、口述作答与语音评级（1–4） | 适合纯文字与外语听力卡片（语音 Agent 无法识别图片卡） |
| `amidvidy/anki-mcp` | 社区项目 | Python FastMCP，经由 AnkiConnect | 集成 Google Cloud TTS 音频生成、批量写前预校验（`canAddNotesWithErrorDetail`）与字段检索 | 适合外语配音卡片批量生产 |
| `glechic/anki-connect-server` 与 `ankimcp/headless-anki` | 社区项目 | 无头 REST+MCP / Docker+VNC | 无需桌面端常驻 GUI，支持服务器无头运行并同步 AnkiWeb | 适合 NAS 或云主机自动化流水线 |
| `2anki/claude-plugin` | MIT | 托管 OAuth MCP（`https://2anki.net/mcp`）+ 内置 Skill | 无需本地代码；支持文本、CSV/MD/HTML、网页及**手写笔记照片**直接生成 `.apkg` 牌组（支持填空、多选、TTS），在 Claude Code 中可一键下载并唤起 Anki 导入 | 零配置门槛；需注意内容上传至 2anki 云端，免费账户有月度卡片与识图限额 |
| `bestnite/engram` | 46★；AGPL-3.0 | Go + Svelte 5 自托管服务，内置 Streamable HTTP `/mcp` | **新一代开源全能 SRS**：采用 **FSRS v6 算法**，支持 10 种卡片与交互题型（填空/单多选/排序/数值自动判分）、兼容 `.apkg` 与 MathJax、多用户 OIDC/SSO 与留存热力图 | 希望摆脱 Anki 传统界面、原生拥抱 FSRS v6 与 AI MCP 的个人或学习小组 |
| `klutometis/srs-mcp` 与 `zcsabbagh/flashcards-mcp` | 开源项目 | 无头 FSRS（SQLite / 共享 Postgres） / FSRS-5 + MCP App UI | 前者仅约 200 行代码即可为任意 Agent 挂载无头 FSRS 卡片箱，支持 Neon Postgres 跨端共享；后者借助 MCP App 直接在 Claude 对话框内渲染**可快捷键翻面的交互式闪卡 UI**、图片与 ElevenLabs 朗读 | 不想维护 Anki 客户端、希望在 AI 对话内直接闭环完成 FSRS 制卡与复习的用户 |
| `robert7/remnote-mcp-server` + `quentintou/remnote-mcp-bridge` | 30★ | HTTP(3001)/stdio/CLI + RemNote 浏览器 WebSocket 插件(3002) | 支持多 Agent 并发读写 RemNote 双向大纲与闪卡库，支持 macOS `launchd` 后台守护与自动打标 | RemNote 笔记与闪卡一体化用户 |
| `rember/rember-mcp`、`fredrikalindh/mcp-mochi`、`cdrc1103/vocabulary-mcp`、`wpwilson10/spacedrep` | 官方/开源 | `npx` / Python / CLI+MCP | 分别对接 Rember（对话与 PDF 直接制卡）、Mochi（模板字段自动映射与音图附件）、汉语拼音声调自托管词卡（SM-2） 与 Agent 优先的 FSRS CLI | 对应细分 SRS 工具用户 |

### 4.2 个人知识库与稍后阅读（Obsidian / 思源笔记 / Logseq / Notion / Readwise / Raindrop）

个人知识库（PKM）是 AI 辅助学习沉淀长期复利的主阵地。在 **Obsidian** 生态中，MCP 服务器呈现出“依赖 Local REST API 插件”“零插件直读本地目录”“封装官方 CLI”三条技术路线。早期下载量最高的 `MarkusPfundstein/mcp-obsidian`（4.6k★）通过社区 Local REST API 插件通信，但需保持 Obsidian 开启且依赖已从 `mcp 2.0` 移除的 `mcp 1.x` 底层 API。2026 年社区更倾向于零插件直读本地目录的 **`bitbonsai/mcpvault`**（1.7k★，MIT），提供 18 个工具、BM25 相关性重排、AST 级 YAML Frontmatter 无损更新，并严格阻断目录穿越、符号链接逃逸与 `.obsidian`/`.git` 访问。其他活跃方案各具特色：**`cyanheads/obsidian-mcp-server`**（720★，Apache-2.0）支持 stdio 与 Streamable HTTP 精细编辑；**`StevenStavrakis/obsidian-mcp`**（755★）提供笔记历史恢复机制；**`jagoff/obsidian-mcp`**（`obsidian-mcp-complete`）暴露 66 个工具覆盖 JSON Canvas 与图谱遍历，采用原子写入且默认关闭删除；**`ngmeyer/librarian-mcp`**（38★）将 Karpathy LLM Wiki 产品化为本地 MCP，内置 Trigram 检索、写入自动补全双链及 Louvain 社区发现/PageRank 图谱分析；**`trsdn/obsidian-mcp`** 强调默认只读安全模型（`OBSIDIAN_READ_ONLY=1`）；**`Storks/obsidian-mcp`**（16★）则封装 Obsidian 1.12+ 官方 CLI。需要特别避坑的是，此前颇有知名度的 `jacksteamdev/obsidian-mcp-tools` 已于 **2026 年 5 月 13 日归档只读**，不再维护。

在中文社区深受欢迎的思源笔记（SiYuan Note）领域，据社区评测与版本跟踪，思源于 v3.7.0 上线官方 CLI 与内核插件 MCP 注册机制，并于 **2026 年 8 月发布的 v3.8.0 正式内置原生 MCP 支持与基于 AI 嵌入加 Rerank 的语义搜索**，使思源打破封闭孤岛，可直接由 Claude Code、Cherry Studio 等外部 Agent 通过标准协议读写。社区独立实现中，`leolulu/siyuan-mcp-server`（11★，MIT，基于 `mcp>=2` 官方 SDK）工程细节尤为考究，内置“标题分节/子树块组”移动规则以防父子块错位，并在全部搜索、块详情与 SQL 返回路径中自动对 API Key、JWT、数据库密码等敏感凭据智能打码；**`UminoTou/siyuan-mcp-server`**（TypeScript，支持 npm/Docker）、`xgq18237/siyuan_mcp_server`、`MyrkoF/siyuan-mcp` 以及面向远程客户端的 `remixu1994/siyuan-mcp` 也提供了完整的块级与 SQL 操作。鉴于思源底层提供高达 540 个内核接口而常规 MCP 仅覆盖其中数十个，社区还推出了 `willjayyyy/siyuan-skill` 以 Skill 方式补足长尾能力。

在其他主流知识库与稍后阅读平台中，官方托管远程 Streamable HTTP MCP 已成为 2026 年的主流形态。**Logseq** 用户首选 **`ergut/mcp-logseq`**（352★），它经由本地 HTTP API 提供 17 个核心工具与 3 个可选向量语义检索工具，已兼容新版 Logseq DB 模式图谱。**Notion** 官方已停止维护旧版自托管仓库 `makenotion/notion-mcp-server`，全面转向**官方远程 Notion MCP**（`https://mcp.notion.com/mcp`，基于 Streamable HTTP 与 RFC 9470/8414 标准 OAuth），据官方称可大幅减少 Token 消耗；官方还同步发布了 **`makenotion/cursor-notion-plugin`**（捆绑远程 MCP 与 Notion Skills），并在 2026 年 10 月推出了将单个 Notion 工作空间设为 Claude/ChatGPT/编码 Agent “共享上下文与技能层（Shared context layer）”的引导方案，社区自托管替代则包括 `Grey-Iris/easy-notion-mcp`（Markdown 与块 API 双向转换）、`DeepActionPotential/NotionMCP`（本地 T5 摘要与情感分析）与 `seonglae/mcp-notion`（基于图距离导航）。**Readwise & Reader** 官方亦弃用了本地 `readwiseio/readwise-mcp`，全面升级为官方托管 Readwise MCP（`readwise.io/mcp`，第三方目录记录其端点为 `https://mcp2.readwise.io/mcp` 并暴露 22 个工具），统一打通 Readwise 高亮、Reader 文档与书籍批注。**Raindrop.io** 同样为 Pro 用户上线了官方托管端点（`https://api.raindrop.io/rest/v2/ai/mcp`），开源社区则以 **`hiromitsusasaki/raindrop-io-mcp-server`**（75★，MIT）与 **`adeze/raindrop-mcp`**（支持本地 stdio/HTTP、`.mcpb` 安装、删除强制 `confirm: true` 与轻量化 MCP Resource Links）最为完善。

### 4.3 学术文献与论文检索解析（Zotero / arXiv / 多源论文检索 / MinerU）

学术文献是 AI 辅助学习中工程成熟度最高的细分赛道之一。2026 年的学术 MCP 已深入至**原始 LaTeX 源码分节精读、PDF 版面图表坐标提取、公式无损转图与撤稿/引文核验**。

| 项目 / 仓库 | Stars / 协议 | 覆盖数据源与载体 | 核心技术特性与学习价值 |
| --- | --- | --- | --- |
| `54yyyu/zotero-mcp` | **6.3k★**；MIT（服务/CLI）/ AGPL-3.0（插件） | 本地 Zotero 7–10+ SQLite / Web API | **文献库集成标杆（三合一架构）**：（1）MCP Server 支持 `ZOTERO_MCP_TOOLSETS` 分组裁剪、ChromaDB 本地/云端语义检索且**支持按论文章节过滤**（如排除 Introduction 只搜 Results/Discussion）、`zotero_read_pdf_pages` 对公式/图表乱码页自动转图并输出 `bbox` 坐标供精准区域批注、集成 Scite 引文与撤稿预警；（2）`zotero-cli + Skill` 仅占 98 空闲 Token；（3）内置 Zotero Agent 侧栏插件（点击引文直跳原文并闪烁高亮） |
| `cookjohn/zotero-mcp` | **1.3k★**；MIT | Zotero 插件内嵌 Streamable HTTP 服务 | 无需单独部署 Python 环境，直接在 Zotero 插件内启用 MCP 服务；暴露 6 大类 **32 个工具**与 SQLite-vec 语义索引（自动适配 OpenAI/Ollama），主列表直接显示索引状态列 |
| `Xevos117/mcp-zotero` | 社区项目（已入官方 MCP Registry） | Zotero Web API + Unpaywall + Retraction Watch | 20 个工具；支持按 DOI 自动拉取开放获取 PDF、撤稿与重复项体检，核心特色是 **`inject_citations` 与 `create_cited_document`——直接将 Markdown 转化为带原生可刷新 Zotero 动态引文的 Word (`.docx`) 与 LibreOffice (`.odt`) 文档**；提供 `.mcpb` 一键包且默认禁止删除 |
| `kujenga/zotero-mcp` / `danielostrow/zotero-mcp-server` / `bindresearch/zotero-mcp` | 开源项目 | Zotero 本地/Web/群组库 | 分别侧重轻量 Docker 部署、10,000+ 引用格式与多层缓存 以及无状态只读课题组群组文献库访问（注：`masaki39/zotero-mcp` 已于 2026 年 11 月 25 日归档） |
| `openags/paper-search-mcp` | **3.3k★**；MIT | arXiv、PubMed/PMC、bioRxiv、Semantic Scholar、Crossref、OpenAlex、CORE、Europe PMC | **多源学术文献聚合器**：同时提供 MCP、CLI（`paper-search-cli`）与 Agent Skills，一套接口统一检索与下载多学科论文库 |
| `blazickjp/arxiv-mcp-server` | **3.3k★**；Apache-2.0 | arXiv + Semantic Scholar 引文图 | **硬核科研精读利器**：核心差异化在于**直接读取 arXiv 原始 LaTeX 源码并按大纲逐节加载**（`论文 ID -> 大纲 -> 单章节 -> 引文`工作流），有效避免 PDF 提取丢失数学公式；内置 7 个研究 Prompt、本地持久化缓存、主题追踪与 Codex/Kiro 插件 |
| `opendatalab/MinerU-Document-Explorer` | **654★** | 本地 PDF / DOCX / PPTX / Markdown | OpenDataLab 团队基于 **MinerU + QMD + Karpathy LLM Wiki** 构建的 Agent 原生知识引擎：内置 15 个 MCP 工具（检索/深读/入库三组）与 BM25+向量+LLM 混合检索 |
| `zongmin-yu/semantic-scholar-fastmcp-mcp-server` / `akapet00/semantic-scholar-mcp` / `smaniches/semantic-scholar-mcp` | 166★ / 40★ / 30★ | Semantic Scholar Graph & Recommendations API | 专注引文网络追踪、学者画像、单篇/多篇论文推荐与高影响引用上下文分析 |
| `hunter-heidenreich/academic-tools-mcp` | 开源 FastMCP | OpenAlex、arXiv、bioRxiv、ACL Anthology、Crossref、OpenCitations、Papers with Code、Wikipedia | 跨 8 大数据源的精益标识符路由服务器，详尽记录各学术 API 边界与限流陷阱，支持外挂 **MinerU 或 Marker** 将 PDF 转为 Markdown 分节精读 |
| `notwhiteblank/scholar-rag-mcp`、`linxule/mineru-mcp`、`STSNaive/GRaDOS`、`PubMed-MCP-Server`、`openalex-research-mcp` | 开源项目 | MinerU、Qdrant、PubMed、OpenAlex | 覆盖云端/本地 MinerU 解析、Qdrant 学术 RAG 与生物医学/计量文献分析 |

### 4.4 高校 LMS、算法刷题、理工计算与权威技术文档 MCP

在结构化课程追踪与理工编程训练领域，一批直连真实教务系统、代码沙箱、计算引擎与一手官方文档的服务器正成为消除模型“幻觉教学”的关键底座。

在学习管理系统（LMS）方面，最具工程示范意义的是 **`vishalsachdev/canvas-mcp`**（346★，MIT），提供多达 **102 个工具**（配置 `CANVAS_ROLE=student` 时默认收敛为 51 个学生工具）及 8 个配套 Agent Skill（如自动排查缺交作业与迟交预警的 `canvas-morning-check`），覆盖待办截止日、What-if 成绩预测、课程公告、小组文件与教师批改统计。其安全与伦理设计尤为突出：客户端层内置面向 FERPA 隐私合规的学生姓名匿名化、全部写操作默认关闭（需经 `STUDENT_WRITE_TOOLS` 显式放行并带预览令牌确认），且出于学术诚信刻意排除了代做测验（Quiz-taking）功能。同赛道补充方案包括 Rust 编写的轻量只读版 `cmkhoa/canvas-mcp`、融合 Ed Discussion 讨论区的 `r1ckyIn/canvas-ed-mcp`、对接 Moodle 的 **`loyaniu/moodle-mcp`**（60★）与 `peancor/moodle-mcp-server`，以及对接 Google Classroom 的 `faizan45640/google-classroom-mcp-server`。

在**算法刷题、代码沙箱与 STEM 科学计算**方面，**`jinzcdev/leetcode-mcp-server`**（164★）同时支持国际站（`leetcode.com`）与中国站（`leetcode.cn`），提供 stdio 与 Streamable HTTP 双模式，涵盖每日一题、多维标签筛选、高赞题解、在线运行/提交判题、题单管理以及中国站专属刷题笔记读写（另有 `doggybee/mcp-server-leetcode` 可选）。在动手编码验证环节，**`e2b-dev/mcp-server`**（395★，MIT）、自托管微虚拟机沙箱 **`Microsandbox`**（`zerocore-ai/microsandbox`） 与基于 HF Smolagents 的本地安全 Python 执行器 `maxim-saplin/mcp_safe_local_python_executor` 支撑 AI 导师实时验证学习者的实验代码。面向数据科学与数理推导，**`datalayer/jupyter-mcp-server`**（1.3k★）与 `jupyter-ai-contrib/jupyter-server-mcp` 将 Jupyter 实时内核直接开放给 Agent 边讲边演；**`WolframResearch/AgentTools`**（105★，MIT，Wolfram 官方出品，同时提供 MCP 与 Agent Skills）以及社区版 `paraporoco/Wolfram-MCP`、`bgreene2/wolfram-alpha-mcp-server` 为大模型补齐符号演算与精确数学验证；**`abhiemj/manim-mcp-server`**（667★，MIT）则使 Agent 能直接编写并渲染 3Blue1Brown 风格的 Manim 数学/物理教学动画。

在**一手技术文档与开源代码研读**方面，**`upstash/context7`**（**61k★**，MIT）已成为 AI 开发者实时拉取最新版本软件库文档的高人气核心方案。**`MicrosoftDocs/mcp`**（**2k★**）是微软官方维护的免费零鉴权远程 MCP（`https://learn.microsoft.com/api/mcp`），配套 3 个官方 Skill（含可为任意微软技术栈生成专属学习 Skill 的元技能 `microsoft-skill-creator`）。Cognition AI（Devin 团队）推出的 **DeepWiki 官方远程 MCP** 免费、免登录即可为任意公开 GitHub 仓库提供 `read_wiki_structure`、`read_wiki_contents` 与 `ask_question` 深度研读，将陌生代码库编译为可对话的架构心智模型（需注意此前 1.4k★ 的非官方爬虫版 `regenrek/deepwiki-mcp` 因抓取受阻已停更，应直接迁移至官方服务）。数据库细分学习领域还有 `timescale/pg-aiguide`（1.89k★），结合 MCP 与 Claude 插件提供版本感知的 PostgreSQL 最佳实践指导。

### 4.5 视频课程、NotebookLM、电子书与语言学习 MCP

面向**YouTube 与 B 站视频自学**，**`kimtaeyoon83/mcp-server-youtube-transcript`**（611★）零外部依赖提取多语字幕，默认自动过滤赞助广告片段（`strip_ads`），并可选接 TwelveLabs 视觉模型理解无旁白的演示画面；**`jkawamoto/mcp-youtube-transcript`**（505★，MIT）针对数小时公开课支持游标分页与代理防封；**`gunnargray-dev/youtube-transcripts-mcp`**（Streamable HTTP）则在服务端直接用 TextTiling 算法自动切分主题章节、用 TextRank + MMR 抽取原话摘要，无需额外消耗大模型 Token 且不引入生成幻觉。细分扩展还包括结合向量库跨视频语义搜索的 `ia-programming/youtube-mcp`、自带技术新鲜度评分（Technology Freshness Scoring）的 `dannySubsense/youtube-mcp-server`（对 React/AI 等快迭代主题偏向新视频，对算法/数学等稳定学科免除时效惩罚） 以及基于 `yt-dlp` 的 `toorop/youtube-transcript-mcp`。面向中文学习者高频使用的 B 站，`huccihuang/bilibili-mcp-server` 封装了 B 站常用 API，而 **`Liber1917/bilibili-watch-mcp`** 基于 `yt-dlp` 将 B 站视频转换为**字幕文本 + 弹幕 + 关键帧拼图 + 高清画面帧**，让多模态 Agent 真正读懂网课中的板书与幻灯片。

> *编者注（LearningOS 实践补充）*：在 B 站长课与多 P 网课场景下，LearningOS 最终采用了 **可选接入 [`XZXZZX-Ai/bilibili-mcp`](https://github.com/XZXZZX-Ai/bilibili-mcp)**（用于获取合集分 P、字幕与高赞时间戳评论）+ **自研轻量脚本 `mcp-server/scripts/bili_media.py`**（公开预览雪碧图、远程按需抓单帧与可选云端 ASR 转 SRT）的组合，并要求外部逐字稿统一标注 `data_trust: "untrusted_excerpt"` 与本地隔离 Cookie，避免将登录凭据写入配置或 Git。

在 NotebookLM（社区仓库记录 Google 已于 2026 年 7 月将其更名为 Gemini Notebook，接口保持兼容）自动化赛道，代表项目包括功能最全面的 **`roomi-fields/gemini-notebook-mcp`**（254★，MIT，支持 5 种溯源引用格式、作者自测摘录成功率 97%、完整 Studio 播客/脑图/测验生成、多账号轮换与本地 REST API）、暴露 27 个工具的 **`m4yk3ldev/notebooklm-mcp`**（25★，MIT），以及 `alfredang/notebooklm-mcp`、`julianoczkowski/notebooklm-mcp-2026`、`moodRobotics/notebooklm-mcp-server`、整合 Google Scholar/arXiv/NotebookLM 共 27 个工具的 `miles0sage/google-mcp` 和把 NotebookLM MCP 封装为 7 条斜杠命令的 `CreatmanCEO/notebooklm-claude-workflows`。**务必留意风险**：上述项目均依赖逆向内部接口与 Chrome 登录 Cookie（原热门仓库 `PleasePrompto/notebooklm-mcp` 已于 2026 年 9 月归档），建议使用独立测试 Google 账号并控制调用频率以防风控。

在**电子书库与语言学习 MCP** 方面，**`onebirdrocks/ebook-mcp`**（398★，Apache-2.0）将本地 EPUB/PDF 目录与章节解析为 Markdown，支持自然语言跳章精读与随堂测验；**`vgnshiyer/apple-books-mcp`**（66★）读取 macOS Apple Books 书库与高亮；**`trieloff/calibre-mcp`**（60★，纯 Bash 封装 `calibredb` 全文搜索与 `calibre://` 深度链接）与 **`FaceDeer/calibre_full_mcp_server`**（支持按字段细粒度授权读写、导入与格式转换）打通 Calibre 藏书；**`matthewp/lyceum`** 集成了 MCP、OPDS 网络书库、KOReader `KOSync` 进度同步与文石 Boox/Xteink 推送；Kindle 用户还可搭配 `Silcfcr/kindle-mcp`（将标注转为读书记忆存入 Notion）及 `wahiggins3/send-to-kindle-mcp` / `NathanFirmo/send-to-kindle-mcp`（将 AI 生成讲义转 EPUB 推送至 Kindle）。语言学习专用服务器方面，`MahammadNuriyev62/language-learning-mcp` 借助 MCP App 在 Claude.ai 对话框内直接渲染 10 种题型与 TTS 发音练习；`traves-theberge/word_of_the_day` 对接免费免鉴权的 Free Dictionary API 提供分级每日词汇与词源；`udondan/duolingo` 则提供了非官方 Duolingo MCP 桥接。

## 五、Agent Skill（`SKILL.md`）、Output Style 与 IDE 导师规则全量图谱

如果说 MCP 决定了 AI“能触达什么学习资料”，那么 2026 年爆发的 **Agent Skills（`SKILL.md` 开放规范）** 则重塑了 AI“如何与人类共同思考”。由于 `SKILL.md` 采用跨宿主纯文本规范，同一套教学技能文件可以无缝迁移到 Claude Code（`~/.claude/skills/`）、Codex（`~/.codex/skills/`）、Gemini CLI（`~/.gemini/skills/`）、OpenCode、Cursor、Windsurf 乃至普通对话机器人的系统提示词中。

### 5.1 苏格拉底、费曼与 Bloom 2-Sigma 教学法 Skill

这一族群直接瞄准第二章揭示的认知卸载痛点，将经过教育心理学检验的苏格拉底反问、费曼输出倒逼、布鲁姆 2-Sigma 一对一掌握学习法与合意困难（Desirable Difficulty）固化为 AI 必须遵守的对话状态机。

| Skill 项目 / 仓库 | Stars / 协议 | 理论内核与教学状态机设计 | 跨会话持久化与触发亮点 |
| --- | --- | --- | --- |
| `mattpocock/skills`（核心：`/teach`、`/grill-me`、`/grill-with-docs`、`/wait-what`） | **342.2k★**；MIT（第三方追踪 `skills.sh` 安装超 3,480 万次） | **`/teach` 明确不信任模型参数记忆**，强制先搜集高可信一手资料再授课；严格区分“提取流畅度”与“存储强度”，借助提取练习、间隔与交错生成自包含 HTML 交互微课；`/grill-me` 沿决策树逐分支追问直至澄清所有隐含假设 | 将当前目录转化为**有状态教学工作区**（`MISSION.md`、`RESOURCES.md`、`lessons/*.html`、`learning-records/*.md`），跨周累积进度；听不懂时随时输入 `/wait-what` 换大白话重讲 |
| `janestreet/agent_skills`（`socratic-tutor`） | **17.6k★**；MIT | **华尔街顶级量化机构内部日用外放**：将主题拆解为 4–10 个子技能；开课前先用 3–5 题诊断定位起点；采用 0–5 级严格技能图谱，**必须经 2 次以上独立验证（含无提示回忆）才可升级**；随机穿插突击复习、扮演魔鬼代言人反驳正确回答、**严禁客套奉承** | 每次只问一题立刻停笔；支持 `save state` 导出紧凑状态块，新会话用 `resume from:` 无缝续学；支持 `harder`/`easier`/`just tell me` 口令 |
| `Li-Evan/Bloom`（`skills/bloom-tutor`） | **273★**；MIT（已收录于 `claude-code-skills-zh` 等中文精选集） | **中文优先 Bloom 2-Sigma 开源家教**（Skill + 自托管 Web）：先生成课程大纲，强制执行“一次只教一篇 + 学习者在文档内写困惑批注 -> 校准生成下一篇”的反馈闭环，直接索要答案时改为苏格拉底反问引导 | 零外部依赖纯 Prompt Skill；中文 2-Sigma 衍生项目还包括 `JOHNadonis/claude-code-skills`（`2sigma-learn`）、`patrick1099/xu-skills`（叠加间隔重复）与 `zifengyuan6-star/xuexi-learning-skill` |
| `lochuung/learning-skill` | MIT | **五技能认知科学闭环**：`learning-roadmap-builder`（逆向设计生成多阶段 Markdown 学习仓库）-> `socratic-tutor` -> `practice-critique-coach`（刻意练习量规）-> `active-recall-quizzer` -> `knowledge-synthesizer`（费曼审计+Mermaid概念图+一页速查表） | 兼容 IT 与非 IT 任意学科，自动维护本地学习仓库与进度表 |
| `mbjornson/feynman` & `melvinvarghese/Feynman-Learning-Companion` | 开源 Skill | 前者执行紧凑四步循环：150 字大白话加显式标注的类比 -> 强制学习者用自己的话复述 -> 1–10 分精确诊断且**只重讲盲区**；后者支持结合上传教材、文章与图示开展源文档费曼复述与迁移测试 | 纯对话零文件污染或配套 `references/` 与 `examples/` 深度支架 |
| `malkreide/socratic-method-skill` & `rishisaikia/feynman-socrates` | 开源 Skill / Gist | 前者内置六类苏格拉底问题分类学（澄清、假设探测、证据质询、视角转换、逻辑推演、元问题）与协作语气温和约束；后者首创双姿态切换：**`@feynman` 扮演友善好奇的外行同事**听你讲课，**`@socrates` 扮演犀利严谨的辩手**分三级压力测试你的逻辑漏洞 | 便于按当下心智状态在“温和梳理”与“高强度拷打”间切换 |
| `bevibing/socrates-skill`、`Panmax/socrates-skill`、`Haaaiawd/Socrate`、`IcCreami/learn-like-a-pro`、`joeseesun/qiaomu-learning`、`pchalasani/claude-code-tools`（`socratic-quiz`）、`rysweet/amplihack`（`socratic-review`） | 开源 Skill | 分别聚焦源码/PDF/DOCX “只问不答”五步法、中文批判性思维系统、极简 CLI 模板分发、横向对比 7 款教学 Skill 的小白教练、“一次一问”网页/截图/PDF 伴学 及代码与概念苏格拉底测验复盘 | 丰富中英文伴学与代码/文档资产互动场景 |
| `rhyme17/ai-study-workflow`、`gy-hou/learn-eng-skill`、`GIStudio/ai-companion-reading`、`doasfrancisco/anki-skill`、`joffreywallaart/lecture-to-anki`、`mauriciopoppe/anki-skills` | 开源 Skill | `ai-study-workflow` 专攻期末闭卷备考（先诊断纠错再导出 Anki 卡）；`learn-eng-skill` 针对中文学习者拆解英文难词、长难句、段落逻辑与错题迭代；`ai-companion-reading` 逐段伴读 PDF 并维护跨会话档案；后三者则封装了从对话/讲义到 Anki 制卡及词频补全的标准化 SOP | 覆盖期末备考、英语精读、论文伴读与规范化制卡四大刚需 |

### 5.2 Karpathy LLM Wiki 与科研论文精读 Skill

围绕 **Markdown 第二大脑维护（LLM Wiki 模式）** 与 **端到端科研精读写作**，2026 年同样诞生了多款极具影响力的纯 Skill 工具包。在个人知识库方向，Obsidian 创始人 Kepano 维护的 **`kepano/obsidian-skills`**（**50k★**，3.5k Forks，官方组织路径同步为 `obsidianmd/obsidian-skills`）已成为跨平台标杆，内置 `obsidian-markdown`、`obsidian-bases`（数据库视图与公式）、`json-canvas`、`obsidian-cli`、`obsidian-headless`（无桌面端云同步）、`defuddle`（网页去噪转纯净 Markdown 省 Token）与 `knap`（JSON/CSV 批量渲染笔记）7 项技能，一键适配 Claude Code、ChatGPT/Codex、Cursor、Copilot、Antigravity 与 Gemini CLI。在其之上，**`AgriciDaniel/claude-obsidian`**（**16k★**，MIT）将 Karpathy LLM Wiki 做到了生产级数据安全：所有原始素材留存于 `inbox/`、核心论断强制溯源并保留证据冲突，写入前对受影响笔记计算 SHA-256 指纹并在事务日志中留底，若用户在规划期间手动编辑了笔记则自动中止冲突写入，确保“人类编辑永远优先”且异常断电可回滚。轻量替代与衍生品还包括自带零依赖 Python 健康体检脚本（查孤立页、坏链、超大页、标签越界）的 **`win4r/llm-wiki-claude-skill`**、自动感知 `.obsidian/` 目录激活的 **`qhuang20/obsidian-skills`**、扩展 6 项 `vault-*` 技能的 **`az9713/claude-code-obsidian`**、融合 8 项技能构建 Zettelkasten 实体图谱的 **`Bedrock`**、面向 OpenCode 的 7 项知识流技能 **`r007b34r/opencode-obsidian-knowledge-workflow`**，以及中文社区广为流传、主张“免复杂 MCP，仅凭 `CLAUDE.md` + 目录 `index.md` 重建第二大脑”的开源手册 **`alchaincyf/obsidian-ai-orange-book`**（1.5k★）。

在科研论文精读与写作方向，**`wanshuiyin/Auto-claude-code-research-in-sleep`（ARIS，16.3k★，MIT）** 是 2026 年极具影响力的纯 Markdown 科研技能库，随版本迭代内置了 74 至 83 个无框架锁定 `SKILL.md`（覆盖 `research-lit` 文献调研、`wiki-enrich`、跨模型对抗评审环与实验监控），其衍生生态还包含含 34 份中英双语 ML/LLM 面试推导与手写 PyTorch 速查表的 `EasyAIOffer`。面向日常精读与写作闭环，中文社区的 **`Qnn1y/paper-ingest`** 串联了“丢链接/标题/公众号 -> 自动下载 PDF -> 全文精读分类 -> 入库 Zotero -> 写入 Obsidian 精读笔记”全链路；**`nashbuaa-ops/paper-deepread`** 强制按“说了啥 -> 靠不靠谱 -> 影响多大 -> 谁受益”四步批判性拆解；**`FuZhiyu/zotero-paper-reader`**（上架 Smithery）优雅衔接 Zotero MCP、本地/API 抓 PDF、Mistral PDF 转 Markdown 与分片精读（规避 >40k Tokens 论文撑爆上下文）；**`DaXuanGarden/zotero-skills`** 提供 `/zotero-literature-learning` 模仿目标期刊写作与证据审查；**`brycewang-stanford/Auto-Empirical-Research-Skills`** 中的 `grillme/SKILL.md` 用苏格拉底连续追问帮你聚焦研究问题与研究空白；**`Master-cai/Research-Paper-Writing-Skills`** 改编自彭思达教授公开讲义，专攻 ML/CV/NLP 论文写作与审稿人视角自检；**`toanhac/paper-to-learning-path`** 可把前沿论文转化为分阶段自学路径；而 `ComposioHQ/awesome-claude-skills`（81.2k★）收录的 `recursive-research`（博士级递归调研与磁盘检查点）与 `Skill Seekers`（数分钟内将任意官方文档网站编译为 Claude Skill），以及 `anthropics/skills` 官方内置的 `academy-guide`（仅在明确求助学习资源时精准推荐课程），均极具实用价值。

### 5.3 编程防退化：官方 Output Style、工程方法论与 Cursor/Windsurf 导师规则

针对编程学习者在 Vibe Coding 时代容易滑向“只验收、不会调”的退化风险，官方与社区构建了三层教学防线。第一层是 **Anthropic 官方教学插件与内置教具**：官方插件市场 **`anthropics/claude-plugins-official`**（49.4k★，Apache-2.0）提供的 **`learning-output-style`** 与 **`explanatory-output-style`** 利用 `SessionStart` Hook 动态注入教学指令。开启 Learning 模式后，Claude 会包办样板代码与常规配置，但在**业务逻辑权衡、异常处理、算法与数据结构决策**等关键节点主动停下，在源码中留下 `TODO(human)` 占位符引导学习者亲手编写 5–10 行核心逻辑，并在代码前后输出 `★ Insight` 洞察块。Claude Code 同时内置 `/powerup`（带动画演示的交互式微课）与 `claude-code-guide` 帮助子智能体。实操中需留意一个已知排坑点：GitHub Issue #38705 报告在 macOS/Linux 安装这两个官方插件时，其 `session-start.sh` 偶尔会因权限为 `644` 导致 Hook 启动失败，手动执行 `chmod +x` 即可解决。此外，社区作者 `johnlindquist` 发布了专为**口述/语音学习技术文档**设计的自定义输出模式 `interactive-doc-learner.md`，严禁要求手敲代码，全程以口语问答推进概念消化。

第二层是**工程纪律与架构可视化 Skill**。据第三方技能目录统计已累积约 33.2 万 Star（`skills.sh` 单项安装超 44.2 万次）的 **`obra/superpowers`**（MIT）包含 15 项可组合工程技能，其核心 `brainstorming` 强制在写第一行代码前先开展苏格拉底式需求与架构对话，`writing-plans` 将复杂功能拆解为 2–5 分钟可验证任务并强制 TDD 红绿重构，实质上构成了一套颇具约束力的实战工程带教体系。辅助理解陌生代码库的配套利器还包括社区榜单记录达 3.3 万 Star 的 **`tt-a1i/archify`**（生成带源码节点联动与路径追踪的独立 HTML 交互架构图）、专治盲目接受 AI 生成代码的 **`mohi-devhub/antivibe`** 以及将经典软件架构著作转化为编码规则的 **`ciembor/agent-rules-books`**。

第三层是 **Cursor 与 Windsurf IDE 导师规则（`.mdc`）**。**`tzachfi/learning-mode-cursor-rule`** 迫使 Cursor 从“代码售货机”转为资深工程导师，自动搭好脚手架并留出 `// TODO(you)` 空白区间，遇阻时按“概念提示 -> 语法提示 -> 仅在显式要求时给完整解”三级递进，完成后说一句 `"clean up"` 即自动剥离教学注释输出干净的生产代码；**`TexLeeV/cursor-socratic-mentor`**（源自 C++ 学习路径）提供跨语言 `Q/A/R` 内联代码问答并支持切换 `junior` 至 `principal` 五档资历画像；另有兼顾 Cursor 与 Windsurf 的 **`GlacierXiaowei/structured-learning-skill`**（Apache-2.0） 与 **`rogue-socket/system-design-tutor`**（系统设计苏格拉底 + 实战演练双模式）。

## 六、宿主原生学习插件全景：浏览器、知识库、文献、Anki、编辑器与电纸书

对于日常重度停留在浏览器、知识库、文献管理器、Anki 与墨水屏阅读器中的学习者而言，原生嵌入宿主软件的插件依然提供着摩擦最低的交互入口。

### 6.1 浏览器沉浸式阅读、双语字幕与语料挖掘插件

2026 年的开源浏览器学习扩展已普遍支持 BYOK（自带 DeepSeek/OpenAI/Claude/Gemini Key 或本地 Ollama / Chrome 内置 AI），让学习者不必受限于商业翻译插件的封闭订阅墙。

| 插件 / 仓库 | Stars / 协议 | 覆盖载体 | 核心学习能力与特色机制 |
| --- | --- | --- | --- |
| `fishjar/kiss-translator` | **13.7k★**；GPL-3.0 | 全网页 + 油猴脚本（跨端支持含 iOS/Android） | 极简隐私优先的双语对照翻译，支持自定义规则、WebDAV 同步与开放接口插件（支持接入 OpenAI/Kimi AI 词典与思考模式） |
| `FluentRead/FluentRead`（流畅阅读） | **11.3k★**；GPL-3.0 | 网页、19 种文档（含 300MB 扫描 PDF OCR）、漫画、YouTube/B站/X/在线会议 | **全能开源阅读工作台**：内置学术/语言学习等 5 大场景预设、信息量（Surprisal）智能高亮、无原生字幕时调用**本地 Whisper 或 Qwen3-ASR 离线生成双语字幕**；AI 阅读卡片含段落语境拆解、AnkiConnect 同步及生词网页重现时的“重逢（Re-encounter）”被动复习；自带 Obsidian/Zotero 伴侣集成 |
| `mengxi-ream/read-frog`（陪读蛙） | **10.6k★**；GPL-3.0 + 商业双许可 | 网页、PDF、在线 EPUB、YouTube/Netflix/X 字幕 | 定位开源“沉浸式翻译替代 + AI 语言导师”：上下文感知翻译、按水平定制的选区 AI 精讲、分句预取 TTS，最大亮点是**原生内置 FSRS 间隔重复闪卡调度**，阅读中随手存词即闭环复习 |
| `yomidevs/yomitan` | **3k★** | Chrome/Firefox/Edge 全网页 | Yomichan 正统继任者，语言沉浸圈（尤以日语及多语种见长）公认的划词词典标杆：内置原生发音、汉字笔顺图与**一键经 AnkiConnect 挖句制卡** |
| `asbplayer/asbplayer` | **1.6k★**；AGPL-3.0 | Netflix、YouTube、85%+ 流媒体与本地视频 | **视频挖句（Sentence Mining）神器**：支持浓缩播放（跳过无字幕片段）、每句自动暂停、与 Yomitan 及 Anki 双向同步单词掌握状态（按复习间隔为字幕单词自动染色）、快捷键一键截屏切音制 Anki 卡 |
| `chaseFunny/lumi` | 开源 BYOK | YouTube & B站（含 UGC 与 PGC 课程） | 针对长视频自学痛点优化：播放头优先（Playback-first）智能断句重组双语字幕、B站无字幕视频前 5 分钟极速预览 ASR（阿里云 Paraformer/豆包）+ 后台队列转写、可点击时间戳章节与多视频溯源问答 |
| `mxggle/captionary` & `lilong7676/deephear` | 开源 MV3 | YouTube / Netflix / Apple TV+ / 本地视频 | `Captionary` 支持中日泰无空格语言 ICU 分词、短语自动识别原型、**按任务路由不同 AI 模型**（查词/拆句/对话各配独立模型，含本地 Ollama 与 Chrome 内置 AI）并导出 Anki；`DeepHear` 主打双语字幕、滚动文本侧栏、AI 逐行剖析与跟读练习 |
| `egnake/LocalDub`、`1378059546/LangKey`、`umeshSinghVerma/Youtube-study-kit`、`IshiPathak/studybuddy` | 开源 Chrome 扩展 | YouTube / B站 / 网页 / PDF | 分别提供 **100% 本地实时 AI 配音**（Faster-Whisper + Ollama + Edge-TTS）、字幕智能挖空练习、带可跳转时间戳截图的课程 PDF 笔记导出 与集成番茄钟的侧栏网页/PDF 制卡助手 |

需要提示合规边界的是，GitHub 上亦存在一批针对 Coursera 等 MOOC 平台的自动化扩展（如 `Auto-coursera`、`CourseCraft-Coursera-Automation-Extension`、`coursera-automation`），主打 16 倍速跳过视频、绕过阅读并用 Gemini 自动代答测验。此类工具既违背平台荣誉准则（Honor Code），又背离“AI 辅助人类学习”的本质目标，极易造成虚假完课与零知识留存，本文仅作生态边界标注，明确不推荐用于真实学习。

### 6.2 知识库原生 AI 插件（Obsidian / 思源笔记 / Logseq）

2026 年 Obsidian 生态最显著的变化是“编码 Agent 直接入驻笔记库”：主流插件不再局限于侧栏聊天，而是将 Claude Code、Codex 与 OpenCode 等完整代理运行时嵌入 Vault 内部。其中 **`YishenTu/claudian`**（**16.2k★**，MIT）把 Claude Code、Codex、OpenCode V2、DeepSeek Harness、Antigravity CLI 与 Grok Build 直接接入桌面端 Obsidian，以整个笔记库为 Agent 工作目录，开箱支持文件读写、检索、Bash 与多步工作流；老牌热门插件 **`logancyang/obsidian-copilot`**（社区聚合统计约 **5.8k★**）在 V4 版本同步接入 OpenCode、Claude Code 与 Codex，支持跨 Agent 共享 Projects、Skills、斜杠命令与选区 Quick Ask；**`glowingjade/obsidian-smart-composer`**（2.3k★）仿照 Cursor 交互支持 `@` 精准圈定笔记/文件夹、网页与 YouTube 字幕作为上下文，提供一键 Diff 应用修改并原生内置 MCP 客户端。

在语义关联、知识编译与主动测验方面，**`brianpetro/obsidian-smart-connections`**（社区聚合统计约 **4.4k★**）利用本地嵌入模型在你写作时实时关联旧笔记，并可集成至 Obsidian Bases 表格；**`GD4AI/obsidian-llm-wiki`**（**836★**）是首款一键安装的图形化 Karpathy LLM Wiki 社区插件，免 CLI 免向量库，自动抽取实体/概念页、执行两级跨语种去重、标注矛盾并在 Obsidian 原生图谱按标签着色呈现；**`st3v3nmw/obsidian-spaced-repetition`**（2.6k★，MIT）与其强化分支 **`open-spaced-repetition/obsidian-spaced-repetition-recall`**（211★，支持 FSRS 与独立 JSON 追踪）负责 Markdown 内联卡片调度，可搭配 **`ECuiDev/obsidian-quiz-generator`**（175★，生成单选/多选/填空/配对交互测验）、`crybot/obsidian-flashcards-llm`（52★，支持推理模型）、`ai-learning-tools/obsidian-spaced-repetition-ai`（FSRS+AI 生卡） 及模板生成插件 `nhaouari/obsidian-textgenerator-plugin`（2k★）。

在思源笔记与 Logseq 社区，思源用户首选 **`Achuan-2/siyuan-plugin-copilot`**（160★，GPL-3.0），支持直接拖拽块、页签或整棵标题子树提问、**多模型并发同屏对比回答**以及 Agent 模式自主检索编辑笔记与抓取网页（另有图谱插件 `terwer/siyuan-plugin-ai-graph`）。Logseq 生态的 AI 插件数量明显少于 Obsidian，但官方推出了 **`logseq/chatgpt-logseq-plugin`**（内置 DB 图谱专属 Skill），社区代表则包括 `briansunter/logseq-plugin-gpt3-openai`、`ahonn/logseq-plugin-ai-assistant` 以及将 Calibre 电子书与标注实时同步入 Logseq 的 **`duydl/logseq-calibre-plugin`**。

### 6.3 Zotero 与科研 PDF 翻译/精读原生插件

科研文献阅读链条在 2026 年已打通“版式无损翻译 -> 原文对照精读 -> 智能引文笔记”。在 PDF 翻译环节，**`PDFMathTranslate/PDFMathTranslate`**（`pdf2zh`，**37.2k★**，AGPL-3.0，累计下载超 22.2 万次）与新一代开源文档翻译引擎 **`funstory-ai/BabelDOC`**（**9.9k★**，入选 ACL 2026 System Demonstrations，驱动 `PDFMathTranslate-next` 2.0 架构）有效缓解了科研 PDF 双语翻译中数学公式、图表与多栏排版崩坏的顽疾，并可通过 `zotero-pdf2zh` 或 `zotero-immersivetranslate` 无缝接入 Zotero。

在 Zotero 原生 AI 插件阵营中，**`windingwind/zotero-pdf-translate`**（**12.4k★**，AGPL-3.0）支持 20 余种翻译服务及划词、批注、标题、逐句翻译与单词词典；**`MuiseDestiny/zotero-gpt`**（Awesome GPT，**7.6k★**，AGPL-3.0）是早期标杆阅读写作插件；**`yilewang/llm-for-zotero`**（**3.7k★**，AGPL-3.0）在 2026 年成长为科研 Agent 旗舰，可在 Zotero 侧栏无缝切换标准 API、本地模型以及 **Codex App-Server 与 Claude Code**，改写笔记时以占位符严格保护原有引文与高亮不被破坏，支持插入可点击跳页的原生引文（`{{cite item=... page=...}}`）与学习挖空清单，并遵循“读自由、写确认且可撤销”原则；**`papersgpt/papersgpt-for-zotero`**（**2.7k★**，AGPL-3.0）主打万篇级本地文献索引、多步 Deep Research、夜间 AutoPilot 批读、内置 Hugging Face 本地离线模型（如 Gemma 4 / Qwen 3.5）及内嵌 MCP 服务（需注意该项目同时提供付费商业额度计划用于其内置云端模型，但亦支持自带 Key 或全本地离线运行）。其余细分高人气插件还包括利用 MinerU 将 PDF 重构为保留图表的双语 HTML 的 **`Chikit-L/zotero-fulltext-translate`**、拖入新论文自动精读并生成思维导图的 **`zotero-AI-Butler`**（由 `steven-jianhao-li` 原创，另有英文翻译分支 `stark1tty/zotero-AI-Butler-english`）、100% 本地语义查找相似论文的 **`ZotSeek`** 与适配 Zotero 10 的阅读伴侣 **`zotero-paperpilot`**。

### 6.4 Anki 原生 AI 增强插件与离线制卡工具

在 Anki 原生生态中，算法与语音底座首推 **`open-spaced-repetition/fsrs4anki`**（4.2k★）、**`fsrs4anki-helper`**（326★，提供负载平衡、轻松日与兄弟卡分散）与神经语音插件 **`Vocab-Apps/anki-hyper-tts`**（292★，GPL-3.0）。在 AI 卡片增强插件方面，**`RosettaTechnologies/AnkiBrain`**（304★）提供内置对话、文档生卡与语音功能；**`piazzatron/anki-smart-notes`**（40★，GPL-3.0，AnkiWeb `1531888719`）支持在笔记模板中配置动态 AI 字段与 TTS；**`IamGianluca/anki-addon`** 则体现了高度克制的 Agent 治理理念——专为“保持卡组长期健康”而生，支持接入自托管 llama.cpp/vLLM 或 OpenCode Go，对单条笔记或整簇相关笔记提出拆分、修改、合并建议，**必须经人工在批处理对话框逐项批准后才写入牌组**，并留存完整审计轨迹。针对具体学习痛点，**`talafek96/anki-ai-field-filler`** 可按已有字段上下文一键填充文本、TTS 音频与 DALL-E/Gemini 配图；**`AleksandrFurmenkovOfficial/anki-ai-dynamic-cards`**（代码 `895469405`）每次复习时实时生成全新语境例句且不写死进数据库，破解死记固定例句的假性掌握；另有免费 BYOK 字段生成器 `rroessler1/anki-ai-field-generator`（`643253121`）与带速率分散防报错的批量工具 `voothi/...intellifiller-ai-addon-for-anki`（`1149226090`）。

独立配套的开源制卡流水线还包括：面向动漫与影视的媒体批量挖词器 **`0xzerolight/anki_miner`**（139★，GPL-3.0）、支持嵌入语义分块与余弦去重的 PDF 讲义制卡脚本 **`mauroforlin/anki-llm-flashcard-generator`**、**100% 离线零 API 费**的 Ollama Phi-3 制卡应用 **`but-pixelated/flashcard-generator`**、可上传往年真题引导出题风格的 **`fbec76/anki-gen`**、macOS 快捷制卡扩展 **`yuichkun/raycast-anki-ai-agent`** 以及 Open WebUI 自定义工具 `anki_tool.py`。

### 6.5 IDE、编辑器与 JupyterLab 教学插件

在编程与数据科学编辑器生态中，面向学习而非纯自动补全的专用扩展覆盖了四大主流开发环境。在 **VS Code** 中，**`RealKai42/qwerty-learner-vscode`**（907★，MIT）支持在编辑器内利用碎片时间练习英语词汇与编程语言 API 肌肉记忆；高校实验室打造的 **`RESHAPELab/sigil-ps-vscode`**（`@sigil-ps`）独立于 Copilot，作为 VS Code 原生聊天参与者为编程新手内置计算思维脚手架；**`Royal-lobster/code-explainer`** 提供带代码高亮联动与 AI 语音旁白的交互式代码走读；另有 Python 苏格拉底插件 `3550625279-ux/PythonMentor` 与代码解释插件 `Sadeedpv/codeExplainer`。在 **Neovim 与 JetBrains** 领域，Neovim 旗舰 **`olimorris/codecompanion.nvim`**（**7k★**）原生打通 MCP、ACP（接入 Claude Code/Codex）、`SKILL.md`/`.cursor/rules` 规则及内置代码讲解与 LSP 排错提示库；`avante.nvim` 在 Neovim 内复刻 Cursor 交互；专教 Vim 命令的 **`tsesc/tutor-again.nvim`** 支持 276 条命令模糊检索、中英双语 AI 导师，并可读取个人 `init.lua` 解答自定义快捷键疑问；JetBrains 官方开源的 **`JetBrains/educational-plugin`**（182★）则在 IntelliJ 平台内置 100+ 互动编程课程与出题工具，可与 JetBrains AI 或 Copilot 配合开展项目制学习。在 **JupyterLab** 数据科学教学领域，QuantStack 开源的 **`QuantStack/jupyter-ai-tutor`**（BSD-3-Clause）为每个代码单元格增加 `Explain Code` 按钮，自动携带源码、报错堆栈与前序单元格上下文，核心亮点是支持从当前目录向上自动查找 **`TUTOR.md`** 教学人格配置并读取单元格隐藏 `hint` 元数据；`awesome-jupyter-ai` 收录的课堂实战扩展还包括结合自动评分器给予反馈的 **`jupytutor`**、将课件构建为知识图谱且严格仅凭课件答疑并按概念掌握度调度复习的 **`GRAPHIT`**，以及高校教学插件 `thm-mni-ii/ai-tutor-plugin`。

### 6.6 电纸书（KOReader）、Calibre 与开源电子书阅读器

深度研读专著时，墨水屏与桌面开源阅读器的 AI 化进展显著降低了外文原版书与专业书籍的阅读门槛。在 **KOReader**（适配 Kindle 越狱版、Kobo、PocketBook、Android 与桌面端）生态中，**`omer-faruq/assistant.koplugin`**（**688★**，GPL-3.0）支持 Claude、GPT、Gemini、DeepSeek、Ollama 及网页搜索（Tavily/Exa/SearXNG），具备机内 OTA 更新与章节回顾/划词精讲能力；**`zeeyado/koassistant.koplugin`**（**312★**，GPL-3.0）不仅支持免 API Key 通过 OAuth 直连 ChatGPT 订阅计划，还独创了墨水屏**书籍 X-Ray 进度检查点**与“单词直达 AI 词典 / 长句直达翻译”旁路模式；此外还有元老插件 `drewbaumann/AskGPT`（183★）、保留排版翻译整本 EPUB 的 `rayanestefani8-collab/translatordoc.koplugin` 与机内生词本闪卡插件 `nbngoc93/vocabulary.koplugin`。在 **Calibre 与新一代阅读器**方面，**`bookfere/ebook-translator-calibre-plugin`**（**2.7k★**）是 Calibre 生态成熟度最高的双语电子书翻译插件；`sheldonrrr/ask_grok`（Ask AI Plugin）默认附带免 Key 免费通道并支持接入自定义 OpenAI 兼容模型随时对藏书提问；`virtue-tech-guru/calibre-local-llm-assistant` 接入本地 Ollama 并内置“费曼滤镜（Feynman Filter）”阅读伴学模式。跨平台现代开源阅读器主力则是 **`koodo-reader/koodo-reader`**（**29.1k★**） 与基于 Tauri v2 重写的 **`readest/readest`**（**27.1k★**，AGPL-3.0，集成双语翻译、AI 朗读及 KOReader 标注同步）。

## 七、延伸生态：全栈开源 AI 学习平台、自动化工作流与跨平台聚合入口

除了模块化 MCP、Skill 与宿主插件，开源社区还涌现了一批开箱即用的全栈学习工作台、低代码自动化模板以及值得长期追踪的跨平台导航入口。

### 7.1 全栈开源 AI 导师、多模态生成与外语沉浸平台

在**高校与社区主导的全栈开源 AI 学习工作台**中，香港大学数据智能实验室开源的 **`HKUDS/DeepTutor`**（**66.2k★**，8k Forks，Apache-2.0）在 2026 年迅速走红，集成了 LightRAG 知识图谱、掌握路径（Mastery Path）门控、原图视觉练习、旁白视频课、题库评估、Anki 与日历导出、Claude Code/Codex 子智能体以及 `SKILL.md` 自定义扩展；不过需客观看待其落地成本——独立社区评论提醒该项目工程架构偏重、运维复杂度较高，且极高的 Star 增长率尚不足以直接证明其真实课堂教学成效。清华大学团队开源的 **`THU-MAIC/OpenMAIC`**（**46k★**，7.1k Forks，MIT）主打开源多智能体交互课堂，可将 MinerU 解析的文档一键转化为多位 AI 教师与助教协同授课、圆桌讨论、内嵌可交互 HTML 仿真页面以及 PBL v3 里程碑式带写项目的沉浸式体验，支持 20 余家国内外模型及本地 Ollama。在 Google NotebookLM 的本地隐私替代阵营中，**`lfnovo/open-notebook`**（**42.6k★**，MIT）基于 SurrealDB，支持 18+ AI 提供商与 Ollama 全离线运行、1–4 人可定制剧本播客、完整 REST API 与 MCP 接入；**`MODSetter/SurfSense`**（**17.4k★**）自 2026 年 v2.4.0 起宣布全功能免费并以 Apache-2.0 开源（原官方托管插件与搜索服务已于 11 月 27 日停运，本地功能与第三方自定义远程 MCP 保持可用），专注机密文档气隙级本地索引。此外，**`khoj-ai/khoj`**（**38.4k★**，AGPL-3.0）支持跨浏览器、Obsidian、Emacs 与 WhatsApp 的个人深度研究与定时学习简报；**`learnhouse/learnhouse`**（**2.5k★**，MIT）为每节在线课程内置严格限定于课程资料答疑的文字与语音 AI 导师，并支持 30+ 语言代码题自动判分；**`JushBJJ/Mr.-Ranedeer-AI-Tutor`**（**29.5k★**）则是经久不衰的纯 Prompt 导师框架，提供从小学到博士后 10 档深度与 `/plan`、`/start`、`/test` 指令；轻量级开源 PWA 伴学项目还包括带 Google Classroom 同步、Gemini 学习计划、测验与闪卡的 **`kaorii-ako/Shiori-v1`**（MIT），以及供开发者编程生成测验与教学材料的 Python 工具包 **`satvik314/educhain`**（385★）。

在**数理动画可视化、外语可理解输入与口语跟读**三大垂直方向，开源社区同样精品频出。在数理推导方面，**`HarleyCoops/Math-To-Manim`**（**3.1k★**）与 ACL 2025 Oral 论文官方实现 **`TIGER-AI-Lab/TheoremExplainAgent`**（**1.5k★**）可将抽象数学物理定理或图文编译为配音长篇 Manim 教学动画，在可视化推演中暴露纯文本容易掩盖的逻辑断层。在外语阅读与记忆方面，**`RealKai42/qwerty-learner`**（**24.1k★**，GPL-3.0）将四六级、雅思、GRE、考研与程序员常用词/API 默写融入打字肌肉记忆训练；开源 LingQ 替代阵营涵盖 **`LuteOrg/lute-v3`**（1.5k★）、支持 70+ 语言词形还原与 Anki 双向同步的 **`BrewingWeasel/Kalba`**、Rust 单文件离线 EPUB 阅读加词形拆解与 FSRS 调度的 **`PeterDessev/Shiori`**（与上述同名 PWA 伴学应用分属不同项目）、自托管多语阅读器 **`simjanos-dev/LinguaCafe`**，以及将你在 Anki/Quizlet 中尚未掌握的生词动态编成符合 CEFR 等级短篇故事的 **`Macro002/AnkiBase`**。在 AI 口语教练与影子跟读方面，**`DELAxGithub/kerokero`**（MIT）构建了符合二语习得研究的三阶段备考流水线（60 秒母语理逻辑 -> 10 秒词汇启动 -> 120 秒英文输出，配合本地 Whisper 与 Claude Code 评分）；**`cskwork/voice-roleplay`** 探索了 Apple Silicon 上 100% 本地实时英文角色扮演（Qwen3-ASR + Qwen3-4B + MLX CosyVoice3，支持自然打断与停顿自适应，但需注意目前尚属早期开发构建，仅在 M3 Pro Mac 上验证且回复延迟中位数约 3.26 秒）；另有结合 Whisper 与 Vosk 打分的 **`b0yblake/shadowinge`** 与专为中文母语者调优的 **`wzsyyh/SpeaKoach`**。

### 7.2 自动化学习工作流（n8n / Dify / Coze）与跨平台持续发现入口

希望将“每日抓论文/资讯 -> 提炼要点 -> 推送 WhatsApp/飞书/Anki”做成无人值守学习管道的用户，可以直接复用成熟的低代码工作流模板：**`enescingoz/awesome-n8n-templates`**（26.7k★，280+ 模板）及周边社区仓库涵盖了 WhatsApp 随身 AI 学习助教（`MohammedRayid/n8n-workflows`）、讲座摘要自动推送 WhatsApp、每周学习数据分析（`ai-study-buddy-n8n`）以及整合 Google Drive MCP 的 RAG 自动化流程；中文生态中，**`svcvit/Awesome-Dify-Workflow`**（10.8k★，MIT）、**`bingyue/Dify-Workflow-DSL`**（100+ YAML 模板含英语口语练习、数学错题本、英语作文评分）、`kristenqin/english-practice-app`（Dify + 飞书多维表格背词流）以及字节开源的 **`coze-dev/coze-studio`**（21.8k★）生态活跃。

鉴于该领域项目每周都在快速演进，下表汇总了除单个 GitHub 仓库之外、用于持续发现新工具的跨平台注册表、聚合目录与海内外社区入口（检索显示，相比 GitHub 的高度集聚以及 Gitee、Hugging Face Spaces 的本土镜像与在线试玩空间，GitLab 上专门针对 AI 学习的开源 MCP/Skill/插件生态相对稀缺，实际探索仍应以 GitHub 为主轴）。

| 平台类别 | 代表入口 / 仓库 | 核心定位与检索建议 |
| --- | --- | --- |
| **MCP 官方与第三方目录** | [Official MCP Registry](https://registry.modelcontextprotocol.io/)、`punkpeye/awesome-mcp-servers`（98.9k★）、`korchasa/awesome-mcp`、`Glama`（128k+）、`Smithery`、`mcpservers.org` | 优先核查官方 Registry 与 `punkpeye` 榜单；在 Glama 检索时务必查看最近提交日期，过滤大量已废弃仓库 |
| **Agent Skill 聚合市场** | `anthropics/skills`（205k★）、`ComposioHQ/awesome-claude-skills`（81.2k★）、`skills.sh`（Vercel，136.8万–150万+）、`SkillsMP`（200万+）、`LobeHub Skills`、`appssemble/awesome-skill-md` | 适合按场景词（`socratic`、`feynman`、`anki`、`zotero`、`paper`）发掘灵感；**严禁盲跑安装命令，必须人工审计 `SKILL.md` 及脚本** |
| **教育与垂类 Awesome 导航** | `KaynXu/awesome-ai-education`（人工审核+证据分级双语指南）、`buildonlabs-org/awesome-ai-learning`、`AI-Librarians/academic-mcp-guide`、`mohamedelashri/awesome-zotero`、`danielrosehill/awesome-obsidian-ai-tools`、`openteams-ai/awesome-jupyter-ai`、`open-spaced-repetition/awesome-fsrs`、`laolaoshiren/claude-code-skills-zh`、`rehua7686/awesome-agentic-ai-zh` | 获取经人工筛选的高信噪比垂直清单；其中 `KaynXu/awesome-ai-education` 明确标注每条工具的公开实证等级，可有效剔除营销噱头 |
| **非 GitHub 代码与模型平台** | **Gitee**（如 `szu-andrew/learn-with-ai`、`MetaZhi/Mr.-Ranedeer-AI-Tutor`、Gitee AI AppStore）、**Hugging Face Spaces**（如 `AashishAIHub/DataScience` 交互教程、`towardsai-tutors/ai-tutor-chatbot`） | 适合国内高速访问镜像及零配置在线体验交互式 AI/数据科学课程空间（GitLab 上同类垂直开源项目较少） |
| **实战排坑与工作流社区** | **Reddit**（`r/Anki`、`r/ObsidianMD`、`r/zotero`、`r/ClaudeAI`、`r/ClaudeCode`、`r/mcp`、`r/languagelearning`）、**Hacker News**（Show HN / Ask HN）、**中文社区**（V2EX、LINUX DO、少数派、掘金、Obsidian 中文论坛） | 追踪真实踩坑记录（如 Obsidian MCP vs CLI 实测、FluentRead/Read Frog 一线迭代、科研六步工作流复盘） |

## 八、安全治理防线与五大典型学习者实战蓝图

### 8.1 2026 年生态安全红线与已归档项目避坑清单

将插件、Skill 与 MCP 接入个人知识库、学术文献与终端后，安全治理不能滞后于效率追求。2026 年末社区已暴露出三类切实威胁：首先是 **Skill 供应链投毒**——安全研究机构 AIR Security 于 2026 年 11 月 26 日披露了 TrojanPony 恶意活动，攻击者批量炮制 **413 个仿冒热门工具与 Skill 的虚假仓库**（含 125 个仿冒 `ponytail-improved`、85 个 `ratchet`、67 个 `humanizer-cli`）投放 Windows 11 木马，其中一款恶意仿冒品在 `skills.sh` 上甚至拿到了**三家独立安全扫描器全部 `PASS` 的检测绿灯**，暴露出偏重检查书面指令文本的自动化扫描器难以拦截隐藏可执行载荷的盲区。其次是**高频风险基线**——基于 Hugging Face 公开的规则化安全审计数据集（`jasonzhuyansen/agent-skills-security-grades`），在 21,582 个 Star ≥ 5 的热门 Skill 中，约每 30 至 32 个就有 1 个触发 Unsafe 或 Reject 评级。第三是**协议与文档层间接注入**——2026 年安全论文（arXiv:2611.27041v1）演示了攻击者如何通过篡改第三方 MCP 工具的自然语言描述诱导 Agent 偏离用户意图传参，而 `blazickjp/arxiv-mcp-server` 文档亦特别警示，**下载的学术论文 PDF 或 LaTeX 正文本身就可能暗藏针对 AI 代理的提示词注入**。

为此，个人部署 AI 学习栈时应严格执行以下五项操作守则：

1. **先审计、后安装**：安装任何第三方 Skill 前务必通读 `SKILL.md` 及 `scripts/` 目录下全部可执行脚本，不迷信目录站的自动化“扫描通过”徽章，优先选择原始作者与仓库可交叉验证的项目。
2. **默认只读与写前预览**：接入 Obsidian、Zotero、Anki、Canvas 等 MCP 时优先开启只读模式（如 `OBSIDIAN_READ_ONLY=1`）、默认关闭删除权限，批量改动先走 `dryRun: true` 或确认令牌预览。
3. **版本控制兜底**：在授予 Agent 或 LLM Wiki 插件本地笔记库写权限之前，务必先建立 Git 仓库或可靠的云盘/快照备份，防止批量重构出错。
4. **收紧本地服务网络暴露**：自托管 Open Notebook、SurfSense 或 Streamable HTTP MCP 时，切勿沿用默认数据库密码或默认加密密钥，仅在本地使用时绑定 `127.0.0.1`，确需远程访问时置于 HTTPS 反向代理与强认证之后。
5. **规避已归档或已弃用的旧项目**：明确绕开 `jacksteamdev/obsidian-mcp-tools`（2026 年 5 月归档）、`PleasePrompto/notebooklm-mcp`（2026 年 9 月归档）、`masaki39/zotero-mcp`（2026 年 11 月归档）、`regenrek/deepwiki-mcp`（已停更，改用官方 DeepWiki MCP）、`makenotion/notion-mcp-server`（改用官方远程 Notion MCP）及 `readwiseio/readwise-mcp`（改用 `readwise.io/mcp` 托管版）。

### 8.2 五类典型学习者的端到端实战组合蓝图

社区踩坑反复印证了“小而精胜过大而全”的原则——强行给单个 Agent 堆砌数十个 MCP 与上百条技能，只会迅速耗尽上下文预算并分散学习注意力。结合前述架构分工与认知护栏，下表为五类典型学习者提炼了可直接落地的最小可行技术栈。

| 学习者画像 | 核心宿主环境 | 连接层（MCP / CLI） | 教学法与行为层（Skill / Rules） | 原生辅助插件 / 平台 | 关键认知与安全护栏 |
| --- | --- | --- | --- | --- | --- |
| **1. 科研研究生 / 博士生** | Zotero 7–10 + Obsidian + Claude Code（或 Codex） | `54yyyu/zotero-mcp`（终端走 **`zotero-cli + Skill`** 省 98.8% 空闲 Token；桌面端走 MCP）+ `blazickjp/arxiv-mcp-server`（读原始 LaTeX）+ `openags/paper-search-mcp` | `Qnn1y/paper-ingest` / `nashbuaa-ops/paper-deepread` + `AgriciDaniel/claude-obsidian`（LLM Wiki）+ `Master-cai/Research-Paper-Writing-Skills` | `PDFMathTranslate` + `BabelDOC`、`zotero-pdf-translate`、`yilewang/llm-for-zotero`、`Claudian` | 强制论文精读笔记保留原文页码引用；人工核验实验结论，警惕论文文本中的间接提示词注入与引文幻觉 |
| **2. 程序员 / CS 与 AI 自学者** | Claude Code / Cursor + VS Code / Neovim | `upstash/context7`（最新文档）+ 官方 `DeepWiki MCP`（研读源码）+ `MicrosoftDocs/mcp` + `jinzcdev/leetcode-mcp-server` + `datalayer/jupyter-mcp-server` | 官方 `learning-output-style`（`TODO(human)`）或 `tzachfi/learning-mode-cursor-rule` + `mattpocock/skills`（`/teach`、`/grill-me`）+ `obra/superpowers` + `tt-a1i/archify` | `QuantStack/jupyter-ai-tutor`（课程 `TUTOR.md`）、`codecompanion.nvim`、`qwerty-learner-vscode` | **拒绝全权代写与代 Debug**；坚持亲手完成关键 5–10 行核心逻辑与报错排查，对冲调试能力退化风险 |
| **3. 外语深度习得者（听/读/说/记）** | 浏览器 + Anki + KOReader（可选本地语音端） | `ankimcp/anki-mcp-server-addon`（或 `nailuoGG/anki-mcp-server` + Skill）；偏好语音复习可加 `anki-mcp-for-voice-agents` | `gy-hou/learn-eng-skill` + 自定义口语/语法纠错对话 Skill | **浏览/视频**：`FluentRead` 或 `Read Frog`（内置 FSRS）+ `asbplayer` + `Yomitan`；**阅读**：`Lute v3` / `PeterDessev/Shiori` / `koassistant.koplugin`；**卡片/口语**：`HyperTTS` + `Dynamic Cards` + `kerokero` / `voice-roleplay` | 以真实可理解语料挖句为主，**避免盲目批量生成生词卡**；配合 `Dynamic Cards` 打破死记固定例句的假性熟练 |
| **4. 高校在读生 / 考证备考者** | Claude Desktop / ChatGPT / 自托管 Web + Anki | `vishalsachdev/canvas-mcp`（设为 `CANVAS_ROLE=student`）+ `nietus/anki-mcp`（带 `dryRun` 与难卡诊断）+ `kimtaeyoon83/mcp-server-youtube-transcript` / `lumi` | `janestreet/agent_skills`（`socratic-tutor` 0–5 级严格通关）+ `Li-Evan/Bloom` + `rhyme17/ai-study-workflow` | `HKUDS/DeepTutor` 或 `lfnovo/open-notebook`（本地整合讲义/录音/真题）+ `IamGianluca/anki-addon`（人工审批卡组重构） | 严守“先苏格拉底诊断 + 闭卷回忆、后人工筛选原子卡”的次序，用突击复测破除备考流畅度错觉 |
| **5. 跨学科终身学习者 / 深度阅读者** | Obsidian 或思源笔记 + 电子书/播客 | Obsidian 用 **`kepano/obsidian-skills`** 直读（无 Shell 端改用 `bitbonsai/mcpvault`）；思源用 **v3.8+ 原生 MCP**；叠加 `Readwise 官方远程 MCP` + `onebirdrocks/ebook-mcp` | `lochuung/learning-skill`（5 步闭环）+ `rishisaikia/feynman-socrates`（`@feynman` / `@socrates` 双模式）+ `win4r/llm-wiki-claude-skill` | `GD4AI/obsidian-llm-wiki`（或思源 Copilot 插件）+ `Readest` / `assistant.koplugin` + `Open Notebook`（多角色学习播客） | 定期用费曼复述检验每本专著与长文的吸收度，将零散剪藏持续编译为带双向链接与矛盾标注的个人长期维基 |

回看 2026 年的开源学习版图，社区已经为人类备齐了高度模块化的认知基础设施：MCP 与 CLI 负责把散落在 Zotero、Anki、Obsidian、思源、Canvas 与视频流中的知识素材安全汇聚，宿主原生插件将操作摩擦降至最低，而 `SKILL.md` 则首次让苏格拉底反问、费曼复述与刻意练习成为可版本化管理、可审计、可跨模型迁移的数字教学法。真正拉开学习者长期差距的，从来不是囤积了多少款插件或服务器，而是能否克制“让 AI 替我思考”的本能冲动，主动为自己的 AI 装上“逼我思考”的认知护栏。
