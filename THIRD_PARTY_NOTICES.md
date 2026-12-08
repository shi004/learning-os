# Third-Party Notices

LearningOS is licensed under the GNU Affero General Public License v3.0 (see [LICENSE](LICENSE)).

This repository includes third-party open-source packages via Python (`uv.lock`) and Node.js (`mcp-server/studio_ui/package-lock.json`), and distributes a prebuilt offline HTML bundle at `mcp-server/src/learning_core/assets/studio.html` so Python-only users can launch Learning Studio without installing Node.js.

## Direct Runtime & Bundled Dependencies

### Bundled inside `mcp-server/src/learning_core/assets/studio.html`

| Package | Version (Lockfile) | License | Upstream |
| --- | --- | --- | --- |
| `@modelcontextprotocol/ext-apps` | 1.7.5 | MIT | https://github.com/modelcontextprotocol/ext-apps |
| `katex` (including bundled KaTeX fonts & CSS) | ^0.19.1 | MIT | https://github.com/KaTeX/KaTeX |
| `mermaid` | 11.17.2 | MIT | https://github.com/mermaid-js/mermaid |
| `zod` | ^4.0.0 | MIT | https://github.com/colinhacks/zod |

Build-time only (not bundled into runtime): `esbuild` (MIT), `@types/katex` (MIT).

### Python Runtime Dependencies (`mcp-server/pyproject.toml`)

| Package | Requirement | License | Upstream |
| --- | --- | --- | --- |
| `fsrs` | >=6.0.0 | MIT | https://github.com/open-spaced-repetition/py-fsrs |
| `mcp` | >=1.30.0,<2.0.0 | MIT | https://github.com/modelcontextprotocol/python-sdk |
| `pypdf` | >=5.0.0 | BSD-3-Clause | https://github.com/py-pdf/pypdf |
| `pyyaml` | >=6.0.2 | MIT | https://github.com/yaml/pyyaml |

### Optional External Tools (Not Bundled)

- **`@xzxzzx/bilibili-mcp`** — Optional external MCP server for Bilibili course metadata, subtitles, and comment ingestion (`https://github.com/XZXZZX-Ai/bilibili-mcp`). Configured separately by the user when needed.
- **`yt-dlp`** & **`FFmpeg`** — Optional local CLI tools used only when invoking `mcp-server/scripts/bili_media.py frames` or `asr`.

Full transitive dependency trees and exact resolved versions are recorded in `mcp-server/uv.lock` and `mcp-server/studio_ui/package-lock.json`. All third-party copyrights belong to their respective authors.
