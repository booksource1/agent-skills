# Agent Skills (`agent-skills`)

Reusable skills for AI coding agents (Google Antigravity, Codex CLI, Claude Code, Cursor).

## Included Skills

### [`codex-subagent`](./codex-subagent/SKILL.md)

Delegates concrete coding, debugging, refactoring, or experiment tasks—with explicit goals and verifiable acceptance criteria—to **OpenAI Codex CLI** (`codex exec` / `codex exec resume`) operating as an isolated subagent.

- **Default Runtime**: YOLO mode (`--dangerously-bypass-approvals-and-sandbox`), `gpt-6.3-astra` with `model_reasoning_effort="ultra"`, research/experiment speed-first prompt posture (minimal direct changes, no over-engineering or excessive defensive boilerplate), invoked through `/bin/zsh` so `.zshenv` proxy wrappers load automatically.
- **Structured Handoff Contract**: Enforces [`handoff_result.schema.json`](./codex-subagent/schemas/handoff_result.schema.json) via `--output-schema`, returning modified files, key metrics, `codex_session_id`, and command-level evidence for every acceptance criterion.
- **Detached Long-Running Experiment Handoff**: Uses [`launch_detached.py`](./codex-subagent/scripts/launch_detached.py) (`start_new_session=True`) to launch multi-hour training/benchmark jobs without hanging or dying on CLI teardown, verify warmup health, record heartbeat/exit codes in `manifest.json`, estimate completion time (ETA), and hand back immediately for scheduled zero-token status checks.

---

## Installation

1. Clone into `~/.agents/skills`:

   ```bash
   git clone https://github.com/booksource1/agent-skills.git ~/.agents/skills
   ```

2. *(For Google Antigravity)* Register `~/.agents/skills` globally in `~/.gemini/config/skills.json`:

   ```json
   {
     "entries": [
       {
         "path": "~/.agents/skills"
       }
     ]
   }
   ```

## Prerequisites

- Python 3.10+ (standard library only, zero third-party pip dependencies)
- [OpenAI Codex CLI](https://github.com/openai/codex) (`codex` on `PATH` / `~/.zshenv`)
