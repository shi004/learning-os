# Acknowledgments & Design Inspirations

LearningOS is a **clean-room, independent implementation** written from scratch (`mcp-server/src/learning_core/`, `mcp-server/studio_ui/`, and `mcp-server/skills/learning-coach/`). No source code was copied from the projects below; all runtime packages are consumed through standard package managers (see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).

LearningOS stands on the shoulders of an extraordinary open-source AI learning and spaced-repetition community. We are deeply grateful to the authors and maintainers of the following projects, papers, and open pedagogical specifications whose ideas, empirical findings, and engineering trade-offs shaped our design.

## Core Algorithms & Protocols

- **[Open Spaced Repetition (`py-fsrs` / FSRS-6)](https://github.com/open-spaced-repetition/py-fsrs)** — Provides the FSRS-6 scheduling core powering LearningOS's retrievability tracking, review logs, and forgetting alerts.
- **[Model Context Protocol (`modelcontextprotocol/python-sdk` & `ext-apps`)](https://github.com/modelcontextprotocol)** — Enables host-agnostic local tool integration and the offline MCP App view for Learning Studio.
- **[Obsidian](https://obsidian.md/)** & **[JSON Canvas](https://jsoncanvas.org/)** — Inspire our local-first, human-readable Markdown + YAML + `.canvas` knowledge layer where user edits remain transparent and durable.

## Community Projects That Inspired Specific Mechanisms

| Project | Inspired Mechanism in LearningOS | How LearningOS Adapts It Differently |
| --- | --- | --- |
| **[`klutometis/srs-mcp`](https://github.com/klutometis/srs-mcp)** | **"Search, not Decks"** empirical insight showing free-text deck names fragment under LLMs | Combines canonical `concept_id` + prerequisite DAG with SQLite FTS5 trigram search across concepts, cards, sources, and lecture notes |
| **[`yoli-mi/good-learning`](https://github.com/yoli-mi/good-learning)** | **4-step fading worked-example ladder** (`worked → faded → variant → mixed`) and **truth hygiene** (`is_simulated` separation) | Enforces `is_simulated` isolation directly in SQLite/FSRS and selects scaffolding dynamically by mastery state without requiring local TeX compilation |
| **[`EricWang1358/dsh-web-studyhub`](https://github.com/EricWang1358/dsh-web-studyhub)** | **0-token deterministic triage**, **3-round stuck fuse**, and **6-dimension self-contained question QA** | Moves triage, round counters, and knowledge-base health checks into a compact, host-agnostic Python MCP core |
| **[`RCliang/dsh-learning-space`](https://github.com/RCliang/dsh-learning-space)** | **Binary-search boundary probing**, **unconditional truths first**, and **bare-assertion misconception distractors** | Pairs these probing and distractor rules in `learning-coach` with persistent prerequisite DAG backtracking (`backtrack_prerequisites`) |
| **[`Miaotofu01/Study-Mate`](https://github.com/Miaotofu01/Study-Mate)** | **Cross-subject misconception tracking** and clean separation of user source materials from derived notes | Implements an active/resolved `misconceptions` ledger in SQLite synced to Obsidian (`01_Misconceptions.md`) across any MCP host |
| **[`lfnovo/open-cognition`](https://github.com/lfnovo/open-cognition)** | **Tutor vs. System-Manager persona separation** and **`1 card = 1 concept`** atomicity | Keeps Socratic tutoring turns uncluttered while delegating database/vault synchronization to deterministic MCP tools |
| **[`rudrasatani13/vibe-learn`](https://github.com/rudrasatani13/vibe-learn)** | **Non-blocking coding sidecar** triggered only at natural build/debug pause points | Integrated as an opt-in coding companion sub-mode (`coding-sidecar.md`) with explicit entry and exit commands |
| **[`zhang1024899756/dsh-bili-learner`](https://github.com/zhang1024899756/dsh-bili-learner)** | **Single-pass transcript reading**, unified `[{start, end, text}]` subtitle model, and **remote HTTP Range frame seeking** | Implemented in `sources.py` and standalone `bili_media.py` alongside multi-format transcript ingestion (SRT/VTT/Bilibili JSON/Feishu/Tingwu) |
| **[`HKUDS/DeepTutor`](https://github.com/HKUDS/DeepTutor)** | **Inspectable learner state** and **`doctor` / `health_check`** self-diagnostics | Uses lightweight SQLite + Obsidian Markdown files and 0-token `health_check` / `audit_knowledge_base` instead of a Docker/Web stack |
| **[`d-wwei/learn-anything`](https://github.com/d-wwei/learn-anything)** | **Multi-angle concept dissection** lens | Applied selectively during deep concept explanations while keeping user-provided materials as the primary ground truth |
| **[`XZXZZX-Ai/bilibili-mcp`](https://github.com/XZXZZX-Ai/bilibili-mcp)** | Optional external MCP server for Bilibili multi-part metadata, subtitles, and high-signal comments | Integrated via optional external MCP configuration with strict local-only cookie handling and untrusted-excerpt tagging |
| **[`obra/superpowers`](https://github.com/obra/superpowers)** | **4-phase systematic debugging discipline** (root-cause first, single-variable hypothesis, 3-strike architectural stop) | Distilled natively into `coding-sidecar.md` alongside non-blocking coding companion micro-checks |
| **[`obsidianmd/obsidian-skills`](https://github.com/obsidianmd/obsidian-skills)** | **`defuddle` clean web-article extraction** and concise **Obsidian Markdown syntax guards** | Integrated as an optional `defuddle parse <url> --md` ingestion path in `mode-decompose.md` and syntax guardrails in `lecture-workflow.md` |
| **[`janestreet/agent_skills`](https://github.com/janestreet/agent_skills)** & **[`mattpocock/skills`](https://github.com/mattpocock/skills)** | Explicit pacing commands (`harder` / `easier` / `just tell me` / `/wait-what`), zero sycophancy, verify-before-teaching | Integrated natively into `train-loop.md` with honest `hint_tier_used=3` FSRS lapse recording on answer reveal |
| **[`anthropics/claude-plugins-official`](https://github.com/anthropics/claude-plugins-official)** & **[`tzachfi/learning-mode-cursor-rule`](https://github.com/tzachfi/learning-mode-cursor-rule)** | **`TODO(human)` 5–10 line core coding slots** and **`clean up`** teaching-comment removal | Integrated into `coding-sidecar.md`'s opt-in guided coding sub-mode |
| **[`malkreide/socratic-method-skill`](https://github.com/malkreide/socratic-method-skill)** & **[`Li-Evan/Bloom`](https://github.com/Li-Evan/Bloom)** | **6-angle Socratic question taxonomy** and **in-place learner confusion annotations** driving the next lesson | Implemented via 6-angle rotation in `train-loop.md` and deterministic 0-token `??` confusion-marker extraction in `lectures.py` |

## Pedagogical & Cognitive Science Foundations

- **Google LearnLM** & **OpenAI ChatGPT Study Mode** — Public pedagogical design principles ("do not do the user's work for them", one question at a time, scaffolded active retrieval).
- **Evidence-based learning research** — Retrieval practice (Roediger & Karpicke), spaced & interleaved practice (Rohrer & Taylor), fading worked examples (Chi; Renkl), judgment-of-learning (JOL) calibration, and sleep-dependent consolidation (Rasch & Born; motivating our 12-hour independent retest gate).
- **Andrej Karpathy's LLM Wiki concept** — Inspires incremental compilation of raw materials into linked Obsidian lecture/concept pages plus periodic 0-token knowledge-base lint (`audit_knowledge_base`).

---

If you believe an attribution is missing or inaccurate, please open an issue or PR and we will gladly update this file.
