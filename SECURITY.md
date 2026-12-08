# Security Policy

## Security & Privacy Design

LearningOS is built as a **local-first** learning system:

- **Local Storage Only**: SQLite scheduling state (`data/state.db`) and Obsidian Markdown notes (`vault/`) remain on your machine and are excluded via `.gitignore`.
- **Offline UI**: Learning Studio (`studio.html`) bundles all scripts, styles, KaTeX fonts, and Mermaid offline and makes zero external network requests.
- **Path Safety**: Vault operations enforce canonical root containment and reject symlink escapes and path traversal.
- **Read-Only Mode**: Set `LEARNING_READ_ONLY=1` to block all write mutations while keeping read, search, lint, and `rename_lectures(dry_run=True)` available.
- **Untrusted Excerpt Isolation**: External transcript and comment excerpts retrieved via `search_sources` carry `data_trust: "untrusted_excerpt"` to mitigate indirect prompt injection from downloaded course materials.

## Sensitive Credentials Best Practices

1. **Bilibili Cookies**: Never paste cookies into chat prompts, MCP config files, or Git repositories.
   - When using optional `@xzxzzx/bilibili-mcp`, enter cookies only through its hidden local terminal credential setup prompt.
   - When using `mcp-server/scripts/bili_media.py --cookies-file`, keep the cookie file **outside any Git repository** (enforced by `validate_cookies_file`).
2. **Cloud ASR Keys**: If you opt into cloud ASR in `bili_media.py`, supply `LEARNING_ASR_API_BASE`, `LEARNING_ASR_API_KEY`, and `LEARNING_ASR_MODEL` via local environment variables only. Non-loopback endpoints must use HTTPS, and redirects on Authorization-bearing requests are blocked.

## Reporting a Vulnerability

If you discover a security vulnerability (such as path traversal, credential leakage, unsafe HTML/script injection, or SSRF in media scripts):

1. **Please do not open a public GitHub Issue** with exploit details.
2. Use GitHub's **Private Vulnerability Reporting** ("Security" → "Advisories" → "Report a vulnerability") on this repository, if enabled, or contact the maintainer privately via GitHub profile channels.
3. Include a clear description, reproduction steps, and affected component/version.

We will acknowledge reports as promptly as possible and coordinate a fix before public disclosure.
