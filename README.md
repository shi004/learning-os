<div align="center">

# LearningOS

**Local-first AI learning operating system combining a deterministic FSRS-6 & DAG MCP core, Obsidian Markdown/Canvas knowledge vault, offline interactive Learning Studio, and modular pedagogical Skills.**

*本地优先的 AI 辅助学习操作系统：FSRS-6 间隔重复与先修知识图谱 MCP 内核 + Obsidian 讲义/双栏错题本同步 + 离线 Learning Studio + 苏格拉底与 B 站/YouTube 网课伴学 Skill。*

**English** | [简体中文](README.zh-CN.md)

[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](LICENSE)
[![Python 3.12–3.13](https://img.shields.io/badge/Python-3.12%20%7C%203.13-3776AB.svg)](mcp-server/pyproject.toml)
[![MCP Compatible](https://img.shields.io/badge/Protocol-MCP_stdio-00A86B.svg)](docs/architecture.md)
[![Local First](https://img.shields.io/badge/Storage-SQLite_FTS5_%2B_Obsidian-7C3AED.svg)](docs/architecture.md)

</div>

---

## Why LearningOS?

Empirical studies show that unconstrained AI tutors can raise practice scores while **hurting closed-book retention and debugging skills** through cognitive offloading. Meanwhile, open-source AI learning tools often force an uncomfortable trade-off:
- **Heavy full-stack platforms** duplicate note-taking and vector databases outside your existing workflow.
- **Host-coupled plugins** lock your progress inside a single client UI.
- **Stateless prompt skills** lose FSRS scheduling, prerequisite tracking, and mistake history across sessions.

**LearningOS** takes a decoupled, local-first middle path:
- **Pedagogy lives in modular Skills (`learning-coach`)**: Socratic inquiry, binary-search diagnostic probing, 4-step fading worked examples, Feynman teach-back, and an opt-in non-blocking coding companion.
- **Deterministic cognitive state lives in a compact Python MCP server (`learning-core`)**: FSRS-6 scheduling, prerequisite DAG backtracking, 0-token misconception triage, 3-round stuck fuse, 12-hour independent retest gating, and 0-token knowledge-base auditing—without burning LLM tokens on bookkeeping.
- **Human-readable notes live in Obsidian**: Course lectures, concept notes, two-column mistake logs, and `.canvas` maps stay transparent Markdown/JSON files you own forever.
- **Interactive UI is optional and 100% offline**: `Learning Studio` compiles into a single self-contained HTML MCP App (zero external requests) for MCP-Apps-capable hosts, while `headless` mode exposes only the 19 core tools for terminal/CLI workflows or whenever you want a leaner tool surface.

```mermaid
flowchart LR
    Host["MCP Host (Antigravity / DeepSeek Harness / Claude Code / Codex / Claude Desktop)"]
    Skill["learning-coach Skill (SKILL.md + references/)"]
    MCP["learning-core MCP (26 tools default / 19 headless)"]
    Studio["Learning Studio (Offline Single-File HTML)"]
    DB[("SQLite v4 + FTS5 trigram")]
    Vault[("Obsidian Vault (Markdown + .canvas)")]
    Media["Optional: bilibili-mcp, bili_media.py & yt_media.py"]

    Host --- Skill
    Host <--> MCP
    Host -. "MCP App host" .- Studio
    Studio <--> MCP
    MCP <--> DB
    MCP <--> Vault
    Media -. "Transcripts / Frames / Scenes / SRT" .-> MCP
```

---

## Learning Studio Preview

Learning Studio runs completely offline inside MCP-App-capable hosts (precompiled `studio.html` is included—**no Node.js required** for regular users). All screenshots below use synthetic English demo data (*note: the Learning Studio interface labels are currently in Chinese*):

| Today's Interleaved Queue & JOL | Knowledge Graph (Subjects & Prerequisite DAG) |
| :---: | :---: |
| ![Learning Studio Today View](docs/images/en/studio-today.png) | ![Learning Studio Knowledge Graph](docs/images/en/studio-graph.png) |
| **FSRS-6 Insights & 12h Retest Gate** | **Two-Column Mistake & Misconception Ledger** |
| ![Learning Studio FSRS Analytics](docs/images/en/studio-analytics.png) | ![Learning Studio Mistake Ledger](docs/images/en/studio-mistakes.png) |

<details>
<summary><strong>Course Lectures View (Step Mode, Cloze Masking, KaTeX/Mermaid, Quote-to-Tutor Dock)</strong></summary>
<br />

![Learning Studio Course Lectures](docs/images/en/studio-lectures.png)

</details>

---

## Core Capabilities

- **FSRS-6 Scheduling & Truth Hygiene**: Dynamic scaffolding selection (`worked → faded → variant → mixed`), LRU rotation of recently attempted cards, `review_log_json` persistence, `is_simulated` separation so demonstrations never pollute real mastery, heavy-hint lapse handling (`hint_tier_used >= 2`), JOL confidence calibration, 3-round stuck fuse, and a minimum 12-hour independent retest gate before mastery unlock.
- **SQLite + FTS5 Trigram Search**: Automatic idempotent schema management, exact-ID-first knowledge lookup, and full-text trigram search across concepts, cards, lecture headings/bodies/Q&A, and source materials (works reliably for short CJK and English queries without fragile free-text deck names).
- **Cross-Subject Misconceptions & 0-Token Linting**: `audit_knowledge_base` inspects uncovered concepts, repeated lapses, unreviewed cards, resolvable misconceptions, broken lecture attachments, and stale sync paths. Verified fixes close via `resolve_misconception` and automatically reopen on real recurrence.
- **Lossless Obsidian Sync & Course Lectures**: Syncs dashboards, active-first misconception ledgers, concept notes (preserving user text outside auto-block markers), two-column mistake logs, and `.canvas` graphs (preserving user-drawn nodes, edges, and labels). Supports SHA-256 incremental lecture indexing, attachments, journaled batch renumbering (`rename_lectures`), safe multi-lecture consolidation & trash removal (`delete_lectures` to `vault/.trash/` with `dry_run=True`, `user_notes` guard, and `redirect_to` wikilink rewriting), and in-Studio roadmap & clickable external link reading.
- **Multi-Format Source & Course Transcript Ingestion**: Ingests PDF, Markdown, TXT, `.srt`, `.vtt` (with adjacent-overlap deduplication for rolling YouTube auto-captions), Bilibili subtitle JSON, Feishu/Tingwu exports, and Bilibili/YouTube transcripts & comments with `data_trust: "untrusted_excerpt"` tagging and canonical timestamp jump URLs (`?p=X&t=SEC` / `&t=SECs`).
- **Modular `learning-coach` Skill**: Compact router (`SKILL.md`) with on-demand reference guides for curriculum decomposition, Socratic training loops (with post-settlement adaptive model answers for non-MCQ questions), 6-dimension question QA, lecture workflows, Bilibili & YouTube long-course pacing, Obsidian schema, and an opt-in non-blocking coding sidecar.

---

## Quick Start

### 1. Prerequisites
- Python **3.12** or **3.13** and [`uv`](https://docs.astral.sh/uv/)
- [Obsidian](https://obsidian.md/) (recommended for reading/editing your local vault)
- An MCP-compatible AI host (Antigravity, DeepSeek Harness, Claude Code, Codex, Claude Desktop, Cherry Studio, etc.)
- *Optional*: Node.js 20+ (only if modifying `studio_ui/`, or Node.js 22+ / Deno 2.3+ for `yt-dlp-ejs`), `defuddle` CLI (`npm install -g defuddle`, for clean web-article Markdown extraction), `FFmpeg` + `yt-dlp[default,curl-cffi]` (for `scripts/yt_media.py` and `scripts/bili_media.py` `frames` / `scenes` / `asr`)

### 2. Install the MCP Server

```bash
git clone https://github.com/shi004/learning-os.git
cd learning-os
uv --directory mcp-server sync --frozen
```

*(Prebuilt `mcp-server/src/learning_core/assets/studio.html` is bundled, so you do not need Node.js to use Learning Studio.)*

### 3. Register `learning-core` in Your MCP Host

Copy and adapt [mcp-server/configs/learning-core.mcp.example.json](mcp-server/configs/learning-core.mcp.example.json):

- **macOS / Linux executable**: `/path/to/learning-os/mcp-server/.venv/bin/learning-core-mcp`
- **Windows executable**: `C:\path\to\learning-os\mcp-server\.venv\Scripts\learning-core-mcp.exe`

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

> **Host profiles**:
> - `antigravity` *(default)*: Exposes **26 tools** (**20 model-visible** + **6 panel-only** for Learning Studio) and the offline Studio HTML MCP App resource (`ui://`). Use this on hosts that render MCP Apps (such as Antigravity or other MCP-Apps-capable clients).
> - `headless`: Exposes **19 model-visible tools** (omits Studio tools and HTML resource) for CLI-first workflows, hosts without MCP App rendering, or whenever you want a leaner tool surface.

### 4. Enable the `learning-coach` Skill & Open Vault
1. Copy or symlink [mcp-server/skills/learning-coach/](mcp-server/skills/learning-coach/) into your host's skills directory (e.g., `~/.gemini/config/skills/learning-coach`, `~/.dsh/skills/learning-coach`, `~/.claude/skills/learning-coach`, or `~/.codex/skills/learning-coach`).
2. Open `~/LearningOS/vault` (or your custom `LEARNING_VAULT_PATH`) as a local vault in Obsidian.

### Environment Variables

| Variable | Behavior |
| --- | --- |
| `LEARNING_DB_PATH` | SQLite database path (default: `~/LearningOS/data/state.db`) |
| `LEARNING_VAULT_PATH` | Obsidian Vault path (default: `~/LearningOS/vault`) |
| `LEARNING_HOST_PROFILE` | `antigravity` (default, 26 tools) or `headless` (19 tools, no Studio UI) |
| `LEARNING_DISABLED_TOOLS` | Comma-separated tool names or globs, e.g. `studio_*,open_learning_studio` |
| `LEARNING_READ_ONLY` | `1`, `true`, or `yes` enables read-only mode (initialize/migrate DB with writable mode first) |
| `LEARNING_STUDIO_HTML` | Optional override path to a custom local `studio.html` (reloads on file change) |

---

## Optional: Bilibili & YouTube Courses + Local Media Helpers

LearningOS keeps the core MCP tool surface lean (+0 extra MCP tools for YouTube) by pairing with optional local media scripts (`_media_common.py`, `bili_media.py`, `yt_media.py`):

- **Bilibili courses**: Optionally pairs with [`@xzxzzx/bilibili-mcp`](https://github.com/XZXZZX-Ai/bilibili-mcp) (see [bilibili-mcp.example.json](mcp-server/configs/bilibili-mcp.example.json) and [bilibili-course.md](mcp-server/skills/learning-coach/references/bilibili-course.md)) for multi-part outlines, subtitles, and timestamped learner comments. Run `get_credential_setup_instructions` on first setup and enter cookies only in the local terminal hidden prompt—**never place cookies in chat, config files, or Git**.
- **YouTube courses**: Runs login-free on residential networks via `mcp-server/scripts/yt_media.py` (see [youtube-course.md](mcp-server/skills/learning-coach/references/youtube-course.md)), supporting playlists, author-verified vs. auto-generated chapter detection, top comments, single original-language VTT download (blocking translated `tlang` tracks to avoid HTTP 429), targeted `frames`, and FFmpeg slide-change `scenes` capture—without feeding daily browser cookies to `yt-dlp`.

```bash
# Bilibili visual / ASR helpers (sprite is login-free; frames/scenes/asr use FFmpeg + yt-dlp)
python mcp-server/scripts/bili_media.py sprite BV1xx411c7mD --page 3
python mcp-server/scripts/bili_media.py frames "https://www.bilibili.com/video/BV1xx411c7mD?p=3" --at 05:20,12:45
python mcp-server/scripts/bili_media.py scenes BV1xx411c7mD --page 3 --start 05:00 --end 15:00 --max-frames 12
python mcp-server/scripts/bili_media.py asr BV1xx411c7mD --page 3 --provider openai_compat

# YouTube login-free CLI (meta / playlist / single-lang subs / frames / scenes / asr)
python mcp-server/scripts/yt_media.py meta 8VYT9TcUmKs --comments 10
python mcp-server/scripts/yt_media.py subs 8VYT9TcUmKs
python mcp-server/scripts/yt_media.py scenes 8VYT9TcUmKs --start 07:55 --end 09:15 --max-frames 8
```

Cloud ASR reads `LEARNING_ASR_API_BASE`, `LEARNING_ASR_API_KEY`, and `LEARNING_ASR_MODEL` from your local environment (`openai_compat`, `siliconflow`, `aliyun` presets supported; HTTPS enforced for non-loopback hosts). See [SECURITY.md](SECURITY.md) for credential isolation guarantees.

---

## Documentation & Ecosystem Research

- **[System Architecture (`docs/architecture.md`)](docs/architecture.md)** — Module map, SQLite v4 schema, Obsidian `00`–`06` vault layout, Studio build model, and security boundaries.
- **[2026 AI Learning Ecosystem Landscape Research (`docs/research/ai-learning-ecosystem-research.md`, in Chinese)](docs/research/ai-learning-ecosystem-research.md)** — A comprehensive community research report (assisted by Gemini Deep Research, curated with 4 high-resolution charts) covering empirical cognitive science RCTs, MCP vs. CLI+Skill token overhead, Agent Skills, Obsidian/Zotero/Anki/LMS/browser plugins, security threats, and 5 practical learner stacks.
- **[Acknowledgments & Design Inspirations (`ACKNOWLEDGMENTS.md`)](ACKNOWLEDGMENTS.md)** — Transparent attribution of every community project and pedagogical principle that inspired LearningOS.
- **[Contributing (`CONTRIBUTING.md`)](CONTRIBUTING.md)** & **[Security Policy (`SECURITY.md`)](SECURITY.md)**.

---

## Development, Build & Testing

All tests run against isolated temporary databases and vaults without touching personal data.

```bash
# Python test suite & real stdio MCP smoke tests
uv --directory mcp-server run pytest -q
uv --directory mcp-server run python scripts/smoke_stdio.py
LEARNING_HOST_PROFILE=headless uv --directory mcp-server run python scripts/smoke_stdio.py

# Rebuild Learning Studio bundle & run offline Chromium UI tests (requires Node.js + Chromium)
npm --prefix mcp-server/studio_ui ci
node mcp-server/studio_ui/build.mjs
node mcp-server/tests/test_studio_ui.mjs
```

> **Windows PowerShell note**: Set `$env:UV_NO_SYNC = "true"` before running `uv run` if your MCP host currently holds `.venv` open.

---

## Repository Layout

```text
learning-os/
├── README.md / README.zh-CN.md
├── LICENSE / THIRD_PARTY_NOTICES.md / ACKNOWLEDGMENTS.md
├── CONTRIBUTING.md / SECURITY.md
├── docs/
│   ├── architecture.md
│   ├── images/                            # Sanitized demo screenshots of Learning Studio
│   └── research/
│       └── ai-learning-ecosystem-research.md
└── mcp-server/
    ├── configs/                           # Portable learning-core & optional Bilibili MCP templates
    ├── pyproject.toml / uv.lock
    ├── scripts/                           # _media_common.py, bili_media.py, yt_media.py & smoke_stdio.py
    ├── skills/learning-coach/             # Compact SKILL.md router + on-demand references/
    ├── src/learning_core/
    │   ├── config.py / server.py / db.py
    │   ├── dag.py / scheduler.py / triage.py / lint.py
    │   ├── lectures.py / lecture_rename_journal.py / sources.py / obsidian_sync.py
    │   ├── studio.py / graph_layout.py
    │   └── assets/studio.html             # Prebuilt offline Learning Studio bundle
    ├── studio_ui/                         # Modular TypeScript app & esbuild script
    └── tests/                             # pytest, real stdio smoke, and Chromium UI tests
```

---

## Acknowledgments

LearningOS is an independent, clean-room implementation inspired by ideas from the open-source AI learning and spaced-repetition community, including:

| Inspiration | Area |
| --- | --- |
| [`open-spaced-repetition/py-fsrs`](https://github.com/open-spaced-repetition/py-fsrs) | FSRS-6 spaced-repetition scheduling core |
| [`klutometis/srs-mcp`](https://github.com/klutometis/srs-mcp) | "Search, not Decks" FTS recall principle |
| [`yoli-mi/good-learning`](https://github.com/yoli-mi/good-learning) | 4-step fading worked-example ladder & `is_simulated` truth hygiene |
| [`EricWang1358/dsh-web-studyhub`](https://github.com/EricWang1358/dsh-web-studyhub) | 0-token deterministic triage, 3-round stuck fuse & 6-dimension question QA |
| [`RCliang/dsh-learning-space`](https://github.com/RCliang/dsh-learning-space) | Binary-search boundary probing, unconditional truths & misconception distractors |
| [`Miaotofu01/Study-Mate`](https://github.com/Miaotofu01/Study-Mate) | Cross-subject misconception ledger & source/reference separation |
| [`lfnovo/open-cognition`](https://github.com/lfnovo/open-cognition) | Tutor vs. manager persona separation & `1 card = 1 concept` atomicity |
| [`rudrasatani13/vibe-learn`](https://github.com/rudrasatani13/vibe-learn) | Non-blocking coding sidecar at natural pause points |
| [`zhang1024899756/dsh-bili-learner`](https://github.com/zhang1024899756/dsh-bili-learner) | Single-pass transcript reading & remote Range frame seeking |
| [`HKUDS/DeepTutor`](https://github.com/HKUDS/DeepTutor) & [`d-wwei/learn-anything`](https://github.com/d-wwei/learn-anything) | Inspectable learner state, `health_check` diagnostics & multi-angle concept dissection |
| [`XZXZZX-Ai/bilibili-mcp`](https://github.com/XZXZZX-Ai/bilibili-mcp) | Optional external Bilibili MCP integration |

See [ACKNOWLEDGMENTS.md](ACKNOWLEDGMENTS.md) for full details and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for dependency licenses.

---

## License

Copyright (c) 2026 LearningOS Contributors.

This project is licensed under the **GNU Affero General Public License v3.0 (AGPL-3.0)** — see [LICENSE](LICENSE) for full terms. You are free to use, study, modify, and share this software for personal or open-source projects, provided any modified versions (including network/SaaS deployments) are also released under AGPL-3.0.
