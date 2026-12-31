# Plugins & MCPs for SDD and development — what we need (and what we don't)

Short answer: **no extra plugin or MCP is required to use OpenSpec SDD.**
Everything SDD needs is now in the repository:

- OpenSpec CLI (`@fission-ai/openspec` 2.5.0) pinned in root `package.json` — `pnpm install` then
  `pnpm run spec:validate`.
- Official OpenSpec skills for Kimi Code in `.agents/skills/` (committed). Kimi Code natively scans
  project `.agents/skills/` and `.kimi-code/skills/` — verified in the
  [Kimi Code Agent Skills documentation](https://www.kimi.com/code/docs/en/kimi-code-cli/customization/skills.html).
- Root `AGENTS.md` rules mandating SDD, and a CI job **`OpenSpec specs`** validating all specs & changes
  strictly on every PR.

## How OpenSpec skills relate to Superpowers skills (already active)

Both are already working together and they do not conflict:

- **OpenSpec skills** (`/skill:openspec-propose`, `/skill:openspec-apply-change`, `/skill:openspec-archive-change`, …) govern **specs and scope**: proposal → delta requirements/scenarios → design → tasks → implementation → sync/archive of main specs.
- **Superpowers skills** (already active in this environment: `brainstorming`, `systematic-debugging`, `test-driven-development`, `writing-plans`, `verification-before-completion`, etc.) govern **engineering discipline** while executing tasks: root-cause debugging before fixes, writing tests, verifying with real command output before claiming success.

Keep both. In OpenSpec's model the flow is "fluid, not rigid" — OpenSpec tracks the behavior contract while Superpowers keeps test and debugging quality high.

## Optional MCPs worth adding (ranked by real value for this repo)

Kimi Code configures MCP servers in `mcp.json` (see [Kimi Code MCP documentation](https://www.kimi.com/code/docs/en/kimi-code-cli/customization/mcp.html)):
- **User level (recommended for personal MCPs):** `~/.kimi-code/mcp.json` (applies to all projects, never committed to git). You can also add servers interactively with **`/mcp-config`** in the TUI and check status with **`/mcp`**.
- **Project level:** `<repo>/.kimi-code/mcp.json`. Note this file is **not** gitignored here — only commit non-secret shared settings if you do, and be aware project-level `stdio` servers execute commands on session start (trusted workspaces only).
- Pass tokens safely via **`bearerTokenEnvVar`** (HTTP servers read the token from an environment variable) or **`env`** for stdio — **never hardcode tokens in committed files**.

### 1. Playwright MCP — recommended for UI SDD & acceptance checks
We currently write ad-hoc Node Playwright scripts in `/tmp` for every UI verification. **Playwright MCP** gives the agent structured browser tools (navigate, click by role/label, read accessibility snapshot, resize phone/laptop viewports, take screenshots) out of the box — ideal for testing UI changes against OpenSpec scenarios on phone and laptop and dark/light themes. Package verified on npm: `@playwright/mcp` (`0.0.88` at time of writing).

```json
{
  "mcpServers": {
    "playwright": {
      "command": "npx",
      "args": ["-y", "@playwright/mcp@latest"]
    }
  }
}
```
- Tools are deferred/load-on-demand by default in Kimi Code, so they cost little context until used.
- By default Playwright MCP may launch headless; for visible review add `"--headed"` to `args` (user preference for UI work has been non-headless Chrome so you can watch).

### 2. Official GitHub MCP server — optional (`gh` CLI already works well)
We already use `gh` via Bash for issues, Project #16 status updates, PRs and CI watching, and that covers almost everything with zero extra setup. Adding **GitHub's official MCP server** (`https://api.githubcopilot.com/mcp/`) can be nicer for structured issue/comment/PR retrieval and cross-referencing.

Only add it if you want that; if you do, use a **fine-grained GitHub Personal Access Token** scoped to `lucianhanga/doktok-ng` with minimal permissions (Issues, Pull requests, Contents read), expose it in your shell env (e.g. `export GITHUB_TOKEN=...` from your profile or keychain), and use `bearerTokenEnvVar` plus an explicit `enabledTools` allowlist (never grant broad `mcp__github__*` permissions blindly):

```json
{
  "mcpServers": {
    "github": {
      "url": "https://api.githubcopilot.com/mcp/",
      "bearerTokenEnvVar": "GITHUB_TOKEN",
      "enabledTools": [
        "get_issue",
        "list_issues",
        "search_issues",
        "get_issue_comments",
        "add_issue_comment",
        "get_pull_request",
        "list_pull_requests",
        "get_pull_request_files"
      ]
    }
  }
}
```
(Tool names depend on the server's current version — run `/mcp` after connecting to list exact exposed tool names and adjust `enabledTools`.) We intentionally did not add a merge tool above: PR merges stay explicit via `gh pr merge` or a human action.

### 3. Context7 MCP — optional (fresh library/framework docs)
Useful during SDD `design.md` work to fetch current docs for fast-moving dependencies (React, TanStack Table, Pydantic AI, FastAPI) instead of relying on training data. Package verified on npm: `@upstash/context7-mcp`. Free unauthenticated usage is rate-limited; an optional API key can be passed via `env`.

```json
{
  "mcpServers": {
    "context7": {
      "command": "npx",
      "args": ["-y", "@upstash/context7-mcp@latest"]
    }
  }
}
```

## What we do NOT need (avoid unnecessary MCP clutter)
- **Filesystem MCP** — redundant: Kimi Code already has built-in `Read`, `Write`, `Edit`, `Glob`, `Grep`.
- **Memory / KV MCP** — redundant: durable decisions belong in `openspec/specs/`, ADRs and `docs/` (reviewed, version-controlled), not opaque memory stores.
- **An OpenSpec MCP server** — OpenSpec itself is spec files + local CLI + skills; skills + `pnpm exec openspec` already cover propose/apply/archive/validate cleanly.
- **Postgres MCP with write access** — dangerous for dev/prod databases. For read-only diagnostics on production we already use controlled SSH + read-only queries; do not expose a general DB MCP to production.
