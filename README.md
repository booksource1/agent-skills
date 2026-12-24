# Agent Skills (`agent-skills`)

Reusable skills for AI coding agents (Google Antigravity, Codex CLI, Claude Code, Cursor).

## Included Skills

### [`codex-subagent`](./codex-subagent/SKILL.md)

Delegates concrete coding, debugging, refactoring, or experiment tasks—with explicit goals and verifiable acceptance criteria—to **OpenAI Codex CLI** (`codex exec` / `codex exec resume`) operating as an isolated subagent.

- **Default Runtime**: YOLO mode (`--dangerously-bypass-approvals-and-sandbox`), `gpt-6.3-astra` with `model_reasoning_effort="low"`, research/experiment speed-first prompt posture (minimal direct changes, no over-engineering or excessive defensive boilerplate), invoked through `/bin/zsh` so `.zshenv` proxy wrappers load automatically.
- **Structured Handoff Contract**: Enforces [`handoff_result.schema.json`](./codex-subagent/schemas/handoff_result.schema.json) via `--output-schema`, returning modified files, key metrics, `codex_session_id`, and command-level evidence for every acceptance criterion.
- **Detached Long-Running Experiment Handoff**: Uses [`launch_detached.py`](./codex-subagent/scripts/launch_detached.py) (`start_new_session=True`) to launch multi-hour training/benchmark jobs without hanging or dying on CLI teardown, verify warmup health, record heartbeat/exit codes in `manifest.json`, estimate completion time (ETA), and hand back immediately for scheduled zero-token status checks.

### [`ssh-bastion-sync`](./ssh-bastion-sync/SKILL.md)

Uses the local machine as an SSH bastion to stream-upload and stream-download projects, models, and datasets directly between a network-restricted remote server and GitHub or Hugging Face—with **zero local disk staging** and **no private keys written to the remote host**.

- **SSH Agent Forwarding (`-A`)**: Forwards local SSH keys temporarily so the remote server can push/pull directly over `git@github.com` and `git@hf.co`.
- **SSH Reverse Proxy Forwarding (`-R`)**: Exposes the local HTTP/SOCKS proxy on the remote host's loopback interface so `hf download` / `hf upload` / `datasets` / `curl` stream directly to and from remote disk.
- **Private & Sanitized by Default**: Enforces private repositories by default and avoids persisting tokens or private keys on remote machines.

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
