# Agent Workflow & Standing Rules

## Collaboration Workflow
- **GitHub Issues** are used for tasks, progress updates, and results. Each job is one issue.
- **Pull Requests** are used for all code and documentation changes. Never merge a PR without explicit user approval.
- **Google Drive** (`AstroCanvas data`) holds large files, raw data, renders, and videos. Only Drive links—never large binaries—go into GitHub issues or PRs.
- **Public repository hygiene:** Never write local folder paths, server hostnames/addresses, usernames, credentials, or unpublished results into `AGENTS.md`, code, PRs, or GitHub issues.

## Engineering & Rendering Rules
- Always `git pull` the latest `main` before starting work.
- Use **Blender 5.2+** for rendering and Blender smoke tests.
- Report **only** what you actually ran and measured. Mark anything not run as `"not tested"`.
- Keep the pipeline declarative (driven by `pipeline.json`, `blender.json`, and optional `view.json`), with strict separation between `load` (`yt`), `calculate` (arrays/stats), and `export` (writers only).
- No backward-compatibility shims: keep the codebase simple and update examples/tests directly.
- Never comment on or open PRs on external repositories (such as `yt-project/yt`) on the user's behalf.
