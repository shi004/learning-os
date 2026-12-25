# LearningOS Architecture

> **Scope**: This document describes the current implemented architecture of **LearningOS** (`learning-core` MCP server v0.3 + `learning-coach` Skill + offline Learning Studio + Obsidian Vault).

## 1. Design Philosophy: Why Four Decoupled Layers?

Most AI learning projects run into one of two structural limits:
1. **Heavy monolithic web platforms** duplicate note-taking, databases, and chat UIs outside the user's daily tools.
2. **Host-coupled plugins or pure-prompt skills** either lock state into one client UI or lose durable spaced-repetition state, prerequisite tracking, and deterministic grading across sessions.

LearningOS separates **pedagogy**, **deterministic cognitive state**, **transparent human-readable storage**, and **optional visual interaction** into four loosely coupled layers:

```mermaid
flowchart TD
    Host["MCP Host (Antigravity / DeepSeek Harness / Claude Code / Codex / Claude Desktop)"]
    Skill["learning-coach Skill (SKILL.md + on-demand references/)"]
    MCP["learning-core MCP Server (Python, local stdio)"]
    Studio["Learning Studio (Offline single-file MCP App HTML)"]
    DB[("SQLite v4 + FTS5 trigram (data/state.db)")]
    Vault[("Obsidian Vault (Markdown + YAML + .canvas)")]
    Media["Optional: @xzxzzx/bilibili-mcp, bili_media.py & yt_media.py"]

    Host --> Skill
    Host <--> MCP
    Host -. "antigravity profile" .- Studio
    Studio <-->|"panel-only tools"| MCP
    MCP <--> DB
    MCP <-->|"atomic sync + auto-block markers"| Vault
    Media -. "SRT / VTT / transcripts / frames / scenes" .-> MCP
```

### Core Boundaries
- **Deterministic logic never burns LLM tokens**: FSRS-6 scheduling, prerequisite DAG queries, 0-token misconception triage, 3-round stuck circuit breaker, 12-hour independent retest gating, SHA-256 lecture indexing, and knowledge-base linting (`audit_knowledge_base`) all execute deterministically in Python.
- **LLM focuses on tutoring and authoring**: `learning-coach` guides Socratic inquiry, binary-search diagnostic probing, Feynman teach-back, worked-example scaffolding, and course synthesis.
- **Human-readable source of truth for notes**: Course lectures, attachments, and user annotations live as standard Markdown and JSON Canvas files in Obsidian; SQLite holds scheduling state, attempt telemetry, misconceptions, and derived FTS5 indexes.

---

## 2. Module Map (`mcp-server/src/learning_core/`)

| Module | Responsibility |
| --- | --- |
| `config.py` | Cross-platform default paths (`~/LearningOS/data/state.db`, `~/LearningOS/vault`), host profile resolution (`antigravity` / `headless`), tool disable glob filtering (`LEARNING_DISABLED_TOOLS`), and read-only enforcement (`LEARNING_READ_ONLY`). |
| `server.py` | FastMCP stdio server (`build_server()`). Registers **26 tools** in `antigravity` mode (**20 model-visible** + **6 panel-only** for Learning Studio) and **19 model-visible tools** in `headless` mode (omitting Studio tools and `STUDIO_URI`). Caches `studio.html` with mtime-aware reload. |
| `db.py` | SQLite schema (v4) with automatic idempotent migrations, WAL mode, busy timeout, `BEGIN IMMEDIATE` write transactions, FTS5 trigram tables (`concepts_fts`, `cards_fts`, `lectures_fts`, `sources_fts`), and exact-ID-first `search_knowledge`. |
| `dag.py` | Subject relations, concept prerequisite DAGs, cycle detection, binary-search diagnostic probe planning (`plan_diagnostic_probe`), and multi-hop prerequisite backtracking (`backtrack_prerequisites`). |
| `scheduler.py` | FSRS-6 review scheduling (`py-fsrs`), dynamic scaffolding selection (`worked → faded → variant → mixed`), LRU rotation of recently attempted cards, interleaved queue construction, and `is_simulated` isolation. |
| `triage.py` | 0-token deterministic attempt grading/triage (`record_attempt`), `hint_tier_used >= 2` FSRS lapse handling, 3-round stuck fuse, JOL (Judgment of Learning) calibration, 12-hour overnight retest tracking, and cross-subject misconception lifecycle (`resolve_misconception` + automatic reactivation on real recurrence). |
| `lint.py` | 0-token knowledge-base auditor (`audit_knowledge_base`) checking uncovered concepts, repeated lapses, unreviewed cards, resolvable misconceptions, broken lecture attachments, and stale sync paths (fence-aware Markdown scanning). |
| `lectures.py` & `lecture_rename_journal.py` | Course lecture CRUD (`get_lecture_note`, `save_lecture_note`, `save_learning_artifact`), SHA-256 incremental FTS5 lecture indexing, lossless batch renumbering with dry-run preview and crash-recovery journal (`rename_lectures`), safe multi-lecture consolidation & trash removal (`delete_lectures` to `vault/.trash/` with `dry_run=True`, `user_notes` hard guard, and `redirect_to` wikilink/canvas rewriting), and attachment management. |
| `sources.py` | Source library ingestion & search (`save_source_material`, `search_sources`) supporting PDF, Markdown, TXT, `.srt`, `.vtt` (with adjacent-overlap deduplication for rolling auto-captions), Bilibili subtitle JSON, Feishu/Tingwu exports, and Bilibili/YouTube transcripts & comments. Tags retrieved excerpts with `data_trust: "untrusted_excerpt"` and builds canonical timestamp jump URLs (`?p=X&t=SEC` / `&t=SECs`). |
| `obsidian_sync.py` & `graph_layout.py` | Atomic Obsidian synchronization (`sync_obsidian_vault`): numbered `00`–`06` directory structure, auto-block marker preservation (fence-safe), active-first misconception ledger, layered DAG layout, and non-destructive JSON Canvas merging preserving user nodes/edges/labels. |
| `studio.py` | State serialization and panel actions backing the 5-view offline Learning Studio MCP App. |

---

## 3. SQLite v4 Storage & Truth Hygiene

Key tables in `data/state.db`:
- **Knowledge & Graph**: `subjects`, `subject_relations`, `concepts`, `concept_edges`, `cards`
- **Spaced Repetition & Telemetry**: `review_state` (FSRS-6 stability/difficulty/due/review_log_json), `attempts` (with `is_simulated`, `hint_tier_used`, `jol_score`, `error_type`), `misconceptions` (with `resolved_at` lifecycle)
- **Lectures & Sources**: `lectures_index`, `sources`, `source_chunks`
- **Search Indexes**: FTS5 trigram virtual tables (`concepts_fts`, `cards_fts`, `lectures_fts`, `sources_fts`) enabling reliable short-Chinese and English substring recall without fragile free-text deck names.

**Truth Hygiene Guarantees**:
- Simulated or demonstration attempts (`is_simulated=True`) never mutate real FSRS scheduling, mastery status, or misconception counts.
- Heavy hint usage (`hint_tier_used >= 2`) logs an FSRS lapse and blocks premature advancement even when a final answer is reached.
- Reaching mastered status requires independent retrieval after a minimum 12-hour consolidation interval.

---

## 4. Obsidian Vault Layout (`00`–`06`)

```text
vault/
├── 00_Dashboard/
│   ├── 00_Knowledge_Map.md       # Cross-subject overview & mastery dashboard
│   ├── 01_Misconceptions.md      # Cross-subject misconception ledger (active first)
│   └── 02_Mastery_Report.md      # FSRS retrievability & JOL calibration report
├── 01_资料索引/                   # Archived source materials & transcript indexes
├── 02_课程讲义/                   # Per-subject numbered course lectures + attachments
├── 03_知识卡片/                   # Concept notes (auto-synced block + user freehand zone)
├── 04_错题复盘/                   # Two-column error notebook (mistake vs. correction)
├── 05_知识白板/                   # Obsidian .canvas knowledge maps (non-destructive merge)
└── 06_学习产出/                   # Saved artifacts, Feynman teach-backs, code demos
```

Only content inside explicit `<!-- learning-core:auto:start --> ... <!-- learning-core:auto:end -->` markers is updated on sync; user notes outside the markers are preserved.

---

## 5. Offline Learning Studio (`mcp-server/studio_ui/`)

Learning Studio is written in modular TypeScript (19 source files across `src/` and `src/views/{today,dag,analytics,mistakes,lectures}.ts`) and compiled via `esbuild` into a single offline HTML artifact (`assets/studio.html`) containing all JS, CSS, Mermaid, and KaTeX fonts.

- **Zero external network calls**: Verified by automated Chromium regression tests (`tests/test_studio_ui.mjs`).
- **5 interactive views**: Today's interleaved queue, Knowledge Graph (subject & concept DAG), FSRS Insights (mastery, forgetting warnings, JOL bias, 12h retest queue), Two-Column Mistake Ledger, and Course Lectures (collapsible multi-subject grouping, step mode, cloze/mask mode, quote-to-tutor dock, clickable `app.openLink` external links, in-pane roadmap & reading list viewer, and dual renumber/dedup-merge triggers).
- **Host-agnostic fallback**: For CLI-first workflows, hosts without MCP App rendering, or leaner tool budgets, set `LEARNING_HOST_PROFILE=headless` to expose only the 19 core MCP tools while keeping Obsidian as the visual workspace.

---

## 6. Modular Skill Architecture (`mcp-server/skills/learning-coach/`)

To minimize idle prompt token overhead, `SKILL.md` acts as a compact router (~6 KB) that loads specialized references on demand:
- `references/mcp-contracts.md` — Tool call conventions and session resume rules
- `references/mode-decompose.md` — Curriculum decomposition and cold-start onboarding
- `references/train-loop.md` — Socratic tutoring, binary-search probing, 4-step fading examples, 3-round fuse
- `references/quiz-rules.md` — 6-dimension self-contained question QA and misconception-derived distractors
- `references/lecture-workflow.md` — Lecture note creation, Q&A consolidation, and dual-cadence triage
- `references/bilibili-course.md` — Multi-part Bilibili course workflow, pacing confirmation, `scenes`/`frames`, and ASR fallback ladder
- `references/youtube-course.md` — Login-free YouTube workflow (`yt_media.py`), author vs. auto chapter verification, anti-429 original-language VTT ingest, `frames`/`scenes`, and zero-main-cookie guardrails
- `references/coding-sidecar.md` — Opt-in non-blocking coding companion sub-mode
- `references/obsidian-schema.md` — Vault layout and frontmatter contract

---

## 7. Security & Isolation Model

- **Path containment**: `_vault_root()` and `health_check()` resolve canonical paths and reject ancestor symlinks or traversal outside the configured vault.
- **Read-only guard**: `LEARNING_READ_ONLY=1` blocks write tools while keeping read, search, audit, and `rename_lectures(dry_run=True)` / `delete_lectures(dry_run=True)` functional.
- **Media & credential isolation**: `scripts/_media_common.py`, `scripts/bili_media.py`, and `scripts/yt_media.py` enforce that optional `--cookies-file` paths reside outside any Git repository, pass `--ignore-config` to `yt-dlp`, strip CRLF when forwarding stream headers, require HTTPS for non-loopback cloud ASR endpoints (rejecting URL userinfo/passwords and `Authorization` redirects), and restrict Bilibili sprite downloads to trusted CDN hosts.
