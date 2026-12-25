<div align="center">

# LearningOS

**本地优先的 AI 辅助学习操作系统：确定性 FSRS-6 与先修 DAG 内核（MCP） + Obsidian 透明双链/白板知识库 + 离线单文件交互面板（Learning Studio） + 模块化教学法 Skill。**

[English](README.md) | **简体中文**

[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](LICENSE)
[![Python 3.12–3.13](https://img.shields.io/badge/Python-3.12%20%7C%203.13-3776AB.svg)](mcp-server/pyproject.toml)
[![MCP Compatible](https://img.shields.io/badge/Protocol-MCP_stdio-00A86B.svg)](docs/architecture.md)
[![Local First](https://img.shields.io/badge/Storage-SQLite_FTS5_%2B_Obsidian-7C3AED.svg)](docs/architecture.md)

</div>

---

## 为什么做 LearningOS？

多项 2025–2026 年认知科学随机对照实验表明：没有教学法护栏的通用 AI 虽然能短期拉高练习得分，却会因**认知卸载（Cognitive Offloading）**导致撤走 AI 后的闭卷考试成绩和编程调试能力明显退化。与此同时，现有开源 AI 学习工具往往存在三难取舍：
- **重型全栈平台**：需要在你日常笔记与 AI 客户端之外单独维护 Docker、Web 服务和向量库；
- **强绑定单一客户端插件**：核心进度与前端 UI 耦合，换一个 Agent 宿主就无法延续；
- **纯文本 Prompt Skill**：跨会话缺少可靠的 FSRS 遗忘调度、先修依赖追踪与防污染真值记录。

**LearningOS** 采用四层解耦的本地优先架构来打破这个取舍：
- **教学法放在模块化 Skill（`learning-coach`）**：负责苏格拉底追问、二分法撞边界摸底、四步渐进撤除脚手架例题、费曼复述，以及可选的无阻塞编程伴学子模式。
- **确定性认知状态放在轻量 Python MCP 内核（`learning-core`）**：FSRS-6 调度、先修 DAG 回溯、0-Token 错因分诊、单题 3 轮卡壳熔断、12 小时跨夜独立复测门控与 0-Token 知识库体检全部用确定性代码执行，不把 LLM Token 浪费在记账和排程上。
- **可读可改的知识资产放在 Obsidian**：课程讲义、概念卡片、双栏错题本与 `.canvas` 知识白板全部是标准本地 Markdown / JSON 文件，自动同步块之外的手写笔记永远由你掌控。
- **交互面板可选且 100% 离线**：`Learning Studio` 打包为单个离线 HTML MCP App（零外网请求），供支持 MCP Apps 协议的宿主渲染；若你偏好命令行/纯对话工作流、宿主未启用 MCP App 渲染，或希望进一步压缩工具上下文，可随时切换 `headless` 模式（仅暴露 19 个核心工具）。

```mermaid
flowchart LR
    Host["MCP 宿主 (Antigravity / DeepSeek Harness / Claude Code / Codex / Claude Desktop)"]
    Skill["learning-coach Skill (SKILL.md + references/)"]
    MCP["learning-core MCP (默认 26 工具 / headless 19 工具)"]
    Studio["Learning Studio (离线单文件 HTML 面板)"]
    DB[("SQLite v4 + FTS5 trigram")]
    Vault[("Obsidian Vault (Markdown + .canvas)")]
    Media["可选：bilibili-mcp、bili_media.py 与 yt_media.py"]

    Host --- Skill
    Host <--> MCP
    Host -. "支持 MCP App 的宿主" .- Studio
    Studio <--> MCP
    MCP <--> DB
    MCP <--> Vault
    Media -. "逐字稿 / 抽帧 / 换页截屏 / SRT" .-> MCP
```

---

## Learning Studio 界面预览

Learning Studio 在支持 MCP App 的宿主中完全离线运行（仓库已内置预构建 `studio.html`，**普通用户无需安装 Node.js**）。以下截图均基于纯合成演示数据生成：

| 今日穿插刷卡与 JOL 信心校准 | 知识图谱（科目关系与概念先修 DAG） |
| :---: | :---: |
| ![Learning Studio 今日刷卡](docs/images/studio-today.png) | ![Learning Studio 知识图谱](docs/images/studio-graph.png) |
| **FSRS-6 洞察与 12 小时跨夜复测门控** | **双栏错题本与跨科目高频误解账本** |
| ![Learning Studio FSRS 洞察](docs/images/studio-analytics.png) | ![Learning Studio 双栏错题本](docs/images/studio-mistakes.png) |

<details>
<summary><strong>课程讲义视图（分步阅读、遮罩挖空练习、离线 KaTeX/Mermaid、选文发回对话追问）</strong></summary>
<br />

![Learning Studio 课程讲义](docs/images/studio-lectures.png)

</details>

---

## 核心能力

- **FSRS-6 调度与真值卫生**：按掌握状态动态选择脚手架题梯（`worked → faded → variant → mixed`），按最近真实作答 LRU 轮换卡片，持久化完整 `review_log_json`；演示/模拟作答通过 `is_simulated` 严格与真实调度隔离；重度提示（`hint_tier_used >= 2`）触发遗忘回退且阻断虚高晋级；内置 JOL 过度自信校准、3 轮熔断与至少 12 小时跨夜独立复测门控。
- **SQLite 与 FTS5 trigram 全文检索**：内置幂等自动建表与结构演进，知识检索优先精确概念/卡片 ID，FTS5 trigram 覆盖概念、题卡、讲义标题/正文/问答与资料库，短中文关键词同样稳定召回，摆脱自由文本卡组名碎片化。
- **跨科目误解账本与 0-Token 知识库体检**：`audit_knowledge_base` 自动检查无合格卡概念、反复遗忘项、待质检卡、可结案误解、缺失讲义附件与失效同步路径；复核后通过 `resolve_misconception` 结案，真实再犯自动重开。
- **Obsidian 无损同步与课程讲义工作流**：同步知识地图、活跃项置顶的误解账本、概念卡片（自动块标记外手写区完整保留）、双栏错题本与 `.canvas` 知识白板（保留用户手绘节点、连线与标签）。讲义支持 SHA-256 增量索引、离线附件、带崩溃恢复日志的批量重编号（`rename_lectures(dry_run=True)`）、跨讲义去重合并与安全移入 `vault/.trash/` 回收站（`delete_lectures`，默认 `dry_run=True`、手写区 `user_notes` 硬拦截与 `redirect_to` 全库双链重定向），以及 Studio 内路线清单阅读与安全外链打开。
- **多格式资料与网课逐字稿入库**：支持 PDF、Markdown、TXT、`.srt`、`.vtt`（自动剥离 YouTube 滚动自动字幕标签并做相邻重叠去重）、B 站字幕 JSON、飞书妙记、通义听悟与 B 站/YouTube 逐字稿与热评；检索统一标注 `data_trust: "untrusted_excerpt"`，并生成规范秒级跳转链接（B 站 `?p=3&t=312`、YouTube `&t=312s`）。
- **模块化 `learning-coach` Skill**：精简主路由 `SKILL.md` 按场景按需加载课程拆解、苏格拉底训练环（含非选择题结算自适应示范完整作答）、六维出题质检、讲义归档、B 站与 YouTube 长课流程、Obsidian 结构规范与可选无阻塞编程伴学子模式。

---

## 快速开始

### 1. 环境准备
- Python **3.12** 或 **3.13** 以及 [`uv`](https://docs.astral.sh/uv/)
- [Obsidian](https://obsidian.md/)（推荐用于日常浏览与手写批注本地 Vault）
- 任意支持 MCP 的 AI 客户端（Antigravity、DeepSeek Harness、Claude Code、Codex、Claude Desktop、Cherry Studio 等）
- *可选*：Node.js 20+（仅修改 Studio 前端时需要，或 Node.js 22+ / Deno 2.3+ 供 `yt-dlp-ejs` 使用）、`defuddle` CLI（`npm install -g defuddle`，用于公开网页文章去噪转 Markdown 入库）、`FFmpeg` + `yt-dlp[default,curl-cffi]`（用于 `scripts/yt_media.py` 与 `scripts/bili_media.py` 的 `frames` / `scenes` / `asr`）

### 2. 安装本地 MCP 服务

```bash
git clone https://github.com/shi004/learning-os.git
cd learning-os
uv --directory mcp-server sync --frozen
```

*（仓库已内置预构建的 `mcp-server/src/learning_core/assets/studio.html`，不装 Node.js 也能直接打开 Learning Studio。）*

### 3. 在 MCP 宿主中注册 `learning-core`

参考通用脱敏模板 [mcp-server/configs/learning-core.mcp.example.json](mcp-server/configs/learning-core.mcp.example.json) 按本机路径填入：

- **macOS / Linux 入口**：`/path/to/learning-os/mcp-server/.venv/bin/learning-core-mcp`
- **Windows 入口**：`C:\path\to\learning-os\mcp-server\.venv\Scripts\learning-core-mcp.exe`

```json
{
  "mcpServers": {
    "learning-core": {
      "command": "/path/to/learning-os/mcp-server/.venv/bin/learning-core-mcp",
      "args": [],
      "env": {
        "LEARNING_HOST_PROFILE": "antigravity"
      }
    }
  }
}
```

> **宿主配置档位**：
> - `antigravity` *（默认）*：暴露 **26 个工具**（**20 个模型可见** + **6 个仅 Studio 面板内部调用**）及离线 Studio HTML MCP App 资源（`ui://`），适用于 Antigravity 等支持 MCP Apps 渲染的宿主。
> - `headless`：仅暴露 **19 个模型可见工具**（省略 Studio 工具与 HTML 资源），适用于命令行/无面板工作流、未启用 MCP App 渲染的宿主，或希望精简工具上下文的场景。

### 4. 启用 `learning-coach` Skill 并打开 Obsidian Vault
1. 将 [mcp-server/skills/learning-coach/](mcp-server/skills/learning-coach/) 复制或软链到你的宿主 Skills 目录（如 `~/.gemini/config/skills/learning-coach`、`~/.dsh/skills/learning-coach`、`~/.claude/skills/learning-coach` 或 `~/.codex/skills/learning-coach`）。
2. 在 Obsidian 中打开 `~/LearningOS/vault`（或你自定义的 `LEARNING_VAULT_PATH`）。

### 环境变量一览

| 环境变量 | 行为 |
| --- | --- |
| `LEARNING_DB_PATH` | SQLite 数据库路径（默认 `~/LearningOS/data/state.db`） |
| `LEARNING_VAULT_PATH` | Obsidian Vault 路径（默认 `~/LearningOS/vault`） |
| `LEARNING_HOST_PROFILE` | `antigravity`（默认 26 工具）或 `headless`（19 工具，无 Studio） |
| `LEARNING_DISABLED_TOOLS` | 逗号分隔的工具名或 glob，如 `studio_*,open_learning_studio` |
| `LEARNING_READ_ONLY` | `1` / `true` / `yes` 启用只读模式（首次建库或迁移请先以可写模式启动） |
| `LEARNING_STUDIO_HTML` | 可选自定义本地 `studio.html` 路径（文件变更自动刷新缓存） |

---

## 可选能力：B 站与 YouTube 网课 + 本地媒体脚本

LearningOS 坚持不膨胀核心 MCP 工具面（YouTube 接入 **+0 新 MCP 工具**），通过独立本地媒体脚本（`_media_common.py`、`bili_media.py`、`yt_media.py`）与 Skill 配合完成双平台网课闭环：

- **B 站网课**：按需对接外部 [`@xzxzzx/bilibili-mcp`](https://github.com/XZXZZX-Ai/bilibili-mcp)（参见 [bilibili-mcp.example.json](mcp-server/configs/bilibili-mcp.example.json) 与 [bilibili-course.md](mcp-server/skills/learning-coach/references/bilibili-course.md)），用于拉取多 P 目录、字幕与高赞时间戳评论；首次使用调用 `get_credential_setup_instructions`，仅在本机终端隐藏提示中输入 Cookie——**严禁将 Cookie 写入聊天记录、配置文件或 Git**。
- **YouTube 网课**：在本地住宅网络下通过 `mcp-server/scripts/yt_media.py` 免登录运行（参见 [youtube-course.md](mcp-server/skills/learning-coach/references/youtube-course.md)），支持 Playlist 目录、作者手工章节 vs 低质 AI 自动章节甄别、高赞热评、单一原语 VTT 抓取（硬拒 `tlang` 机翻轨道以防 HTTP 429）、定点单帧 `frames` 与 FFmpeg 自动换页 `scenes` 截屏，坚持零主号 Cookie 红线。

```bash
# B 站视觉与云端转写辅件（sprite 免登录；frames / scenes / asr 需 FFmpeg 与 yt-dlp）
python mcp-server/scripts/bili_media.py sprite BV1xx411c7mD --page 3
python mcp-server/scripts/bili_media.py frames "https://www.bilibili.com/video/BV1xx411c7mD?p=3" --at 05:20,12:45
python mcp-server/scripts/bili_media.py scenes BV1xx411c7mD --page 3 --start 05:00 --end 15:00 --max-frames 12
python mcp-server/scripts/bili_media.py asr BV1xx411c7mD --page 3 --provider openai_compat

# YouTube 免登录 CLI（目录 / 单一原语字幕 / 定点截帧 / 自动换页截 PPT / 云端 ASR）
python mcp-server/scripts/yt_media.py meta 8VYT9TcUmKs --comments 10
python mcp-server/scripts/yt_media.py subs 8VYT9TcUmKs
python mcp-server/scripts/yt_media.py scenes 8VYT9TcUmKs --start 07:55 --end 09:15 --max-frames 8
```

云端 ASR 仅从本机环境变量读取 `LEARNING_ASR_API_BASE`、`LEARNING_ASR_API_KEY` 与 `LEARNING_ASR_MODEL`（内置 `openai_compat`、`siliconflow`、`aliyun` 预设，非本机地址强制 HTTPS）。凭据与路径安全边界见 [SECURITY.md](SECURITY.md)。

---

## 架构文档与 2026 AI 学习生态全景调研

- **[系统架构说明（`docs/architecture.md`）](docs/architecture.md)**：模块分工、SQLite v4 表结构、Obsidian `00`–`06` 目录规范、Studio 离线打包机制与安全边界。
- **[2026 AI 辅助人类学习社区生态全景调研（`docs/research/ai-learning-ecosystem-research.md`）](docs/research/ai-learning-ecosystem-research.md)**：由 Gemini Deep Research 辅助调研、经人工核校并保留 4 张高清配图的全景报告，系统梳理认知科学实证 RCT、MCP vs CLI+Skill Token 开销实测、主流 MCP / Agent Skill / 宿主插件 / 全栈平台、供应链安全防线与五类学习者实战组合。
- **[致谢与设计灵感（`ACKNOWLEDGMENTS.md`）](ACKNOWLEDGMENTS.md)**：客观透明地列明启发 LearningOS 的社区项目与教学原理。
- **[贡献指南（`CONTRIBUTING.md`）](CONTRIBUTING.md)** 与 **[安全策略（`SECURITY.md`）](SECURITY.md)**。

---

## 开发、构建与测试

全部单元测试、stdio 冒烟与浏览器回归均运行在隔离临时目录中，不会触碰个人真实数据。

```bash
# Python 单元测试与真实 stdio 协议冒烟
uv --directory mcp-server run pytest -q
uv --directory mcp-server run python scripts/smoke_stdio.py
LEARNING_HOST_PROFILE=headless uv --directory mcp-server run python scripts/smoke_stdio.py

# 重建 Learning Studio 离线包并运行 Chromium 离线 UI 回归（需 Node.js + Chromium）
npm --prefix mcp-server/studio_ui ci
node mcp-server/studio_ui/build.mjs
node mcp-server/tests/test_studio_ui.mjs
```

> **Windows PowerShell 提示**：如果 MCP 宿主正在占用 `.venv`，运行 `uv run` 前先设置 `$env:UV_NO_SYNC = "true"`。

---

## 仓库目录结构

```text
learning-os/
├── README.md / README.zh-CN.md
├── LICENSE / THIRD_PARTY_NOTICES.md / ACKNOWLEDGMENTS.md
├── CONTRIBUTING.md / SECURITY.md
├── docs/
│   ├── architecture.md
│   ├── images/                            # 脱敏演示版 Learning Studio 5 视图截图
│   └── research/
│       └── ai-learning-ecosystem-research.md
└── mcp-server/
    ├── configs/                           # 跨平台 learning-core 与可选 B 站 MCP 模板
    ├── pyproject.toml / uv.lock
    ├── scripts/                           # _media_common.py、bili_media.py、yt_media.py 与 smoke_stdio.py
    ├── skills/learning-coach/             # 精简主路由 SKILL.md 与按需加载参考文档
    ├── src/learning_core/
    │   ├── config.py / server.py / db.py
    │   ├── dag.py / scheduler.py / triage.py / lint.py
    │   ├── lectures.py / lecture_rename_journal.py / sources.py / obsidian_sync.py
    │   ├── studio.py / graph_layout.py
    │   └── assets/studio.html             # 预构建离线 Learning Studio 产物
    ├── studio_ui/                         # 模块化 TypeScript 前端源码与构建脚本
    └── tests/                             # pytest、真实 stdio 冒烟与 Chromium 回归测试
```

---

## 致谢与设计灵感

LearningOS 是 100% 独立重写的 Clean-room 实现，未复制外部项目源码，但深受以下优秀开源项目与公开教学规范的启发：

| 灵感来源 | 启发机理 |
| --- | --- |
| [`open-spaced-repetition/py-fsrs`](https://github.com/open-spaced-repetition/py-fsrs) | FSRS-6 间隔重复调度算法核心 |
| [`klutometis/srs-mcp`](https://github.com/klutometis/srs-mcp) | “Search, not Decks” 全文检索召回原则 |
| [`yoli-mi/good-learning`](https://github.com/yoli-mi/good-learning) | 四步渐进撤除脚手架题梯与 `is_simulated` 防状态污染纪律 |
| [`EricWang1358/dsh-web-studyhub`](https://github.com/EricWang1358/dsh-web-studyhub) | 0-Token 确定性错因分诊、单题 3 轮熔断与六维脱稿出题质检 |
| [`RCliang/dsh-learning-space`](https://github.com/RCliang/dsh-learning-space) | 二分撞边界 Probe 摸底、无条件真理优先与误解变形干扰项 |
| [`Miaotofu01/Study-Mate`](https://github.com/Miaotofu01/Study-Mate) | 跨科目误解账本与原始资料/派生笔记隔离理念 |
| [`lfnovo/open-cognition`](https://github.com/lfnovo/open-cognition) | 教学人格与系统管理人格分离、`1 card = 1 concept` 原子化 |
| [`rudrasatani13/vibe-learn`](https://github.com/rudrasatani13/vibe-learn) | 在编码自然停顿点触发的无阻塞伴学范式 |
| [`zhang1024899756/dsh-bili-learner`](https://github.com/zhang1024899756/dsh-bili-learner) | 全字幕单次直读与远程 HTTP Range 按需抽帧 |
| [`HKUDS/DeepTutor`](https://github.com/HKUDS/DeepTutor) & [`d-wwei/learn-anything`](https://github.com/d-wwei/learn-anything) | 可检查学习者状态、`health_check` 自检与多维度概念解剖 |
| [`XZXZZX-Ai/bilibili-mcp`](https://github.com/XZXZZX-Ai/bilibili-mcp) | 可选外部 B 站课程 MCP 接入方案 |

完整致谢与定位取舍见 [ACKNOWLEDGMENTS.md](ACKNOWLEDGMENTS.md)，第三方依赖协议声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

---

## 开源协议

Copyright (c) 2026 LearningOS Contributors.

本项目采用 **GNU Affero General Public License v3.0 (AGPL-3.0)** 协议开源，完整条款见 [LICENSE](LICENSE)。欢迎用于个人学习与开源二次开发；若对本项目进行修改并分发或提供网络/在线服务，须同样以 AGPL-3.0 协议开源全部修改代码。
