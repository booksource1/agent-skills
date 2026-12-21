---
name: codex-subagent
description: >-
  Delegates concrete coding, debugging, refactoring, or experiment tasks with explicit
  goals and acceptance criteria to OpenAI Codex CLI as an autonomous subagent (defaulting
  to YOLO mode and GPT-6.3-Astra at low reasoning). Returns verified results directly,
  or—for long-running experiments—validates startup, detaches the job cleanly without
  blocking, estimates completion time (ETA), and pairs with scheduled re-checks. Use when
  the user asks to dispatch work to Codex / a coding subagent, run autonomous implementation
  or experiments via Codex CLI, or re-check a handed-off Codex experiment.
---

# Codex Subagent (`codex-subagent`)

Use Codex CLI (`codex exec` / `codex exec resume`) as an autonomous coding and experiment subagent with a strict contract: **explicit goal + verifiable acceptance criteria -> structured JSON delivery or detached experiment handoff with ETA**.

## Default Runtime Configuration

`scripts/codex_runner.py` enforces these defaults automatically unless the user asks otherwise:
- **CLI**: `codex exec` (via `/bin/zsh` so `~/.zshenv` proxy functions are inherited automatically)
- **Model**: `gpt-6.3-astra` (`-m gpt-6.3-astra`)
- **Reasoning Mode**: `low` (`-c 'model_reasoning_effort="low"'`; override with `--reasoning-effort medium|high|xhigh|max|ultra|persistent` only if requested)
- **Execution Policy**: YOLO mode (`--dangerously-bypass-approvals-and-sandbox` + `--skip-git-repo-check`)
- **Engineering Posture**: Research & experiment speed-first prompt injected by default (prioritizes shortest direct path to goal, forbids speculative abstractions and excessive defensive boilerplate; pass `--strict-engineering` only if production hardening is explicitly requested)
- **Output Contract**: Enforced via `--output-schema` ([handoff_result.schema.json](./schemas/handoff_result.schema.json))

---

## End-to-End Subagent Workflow

### Step 1: Write a Concrete Task Spec

Never send vague prompts to Codex. Write a structured Markdown spec file to `<artifact_dir>/scratch/codex_tasks/<task_slug>/task_spec.md` following [task-spec-template.md](./references/task-spec-template.md). Every spec **must** include:
1. **Goal**: Exact deliverable or experiment objective.
2. **Context & Constraints**: Target `--workdir`, key files, Python/Node/env path, and guardrails.
3. **Acceptance Criteria**: Concrete commands, tests, or metrics Codex must verify before reporting `completed` (plus startup vs. post-completion criteria if launching a long experiment).

### Step 2: Define & Invoke as an Antigravity Subagent

Run Codex inside an isolated Antigravity subagent so verbose CLI execution and retries stay out of the main coordinator context and multiple tasks can run asynchronously in parallel.

1. **Define `codex-worker` once per conversation** via `define_subagent`:
   - `Name`: `"codex-worker"`
   - `Description`: `"Executes a concrete task spec via Codex CLI (gpt-6.3-astra low YOLO) and returns the structured handoff JSON."`
   - `EnableWriteTools`: `true`
   - `EnableMCPTools`: `false`
   - `EnableSubagentTools`: `false`
   - `SystemPrompt`:
     ```text
     You are a thin execution wrapper around the local Codex CLI runner.
     1. Execute the exact `codex_runner.py` command provided in your prompt using `run_command` (WaitMsBeforeAsync: 10000, NotificationTimeoutSeconds: 600).
     2. Wait for the command notification to finish (do not poll).
     3. Read `<output_dir>/handoff_envelope.json` and return a concise structured report containing: `outcome`, `codex_session_id`, `summary`, `acceptance_verification`, `changed_files`, `key_outputs`, and—if `outcome == "experiment_started"`—the full `experiment` block (`pid`, `run_dir`, `manifest_path`, `log_path`, `estimated_remaining_seconds`, `estimated_finish_at`, `eta_basis`, `check_command`) plus `post_exit_experiment_status`.
     ```

2. **Invoke via `invoke_subagent`**:
   Pass a task-specific `Role` (e.g. `"Codex Feature Builder"` or `"Codex Experiment Launcher"`) and give it the exact runner command:
   ```bash
   python3 <skill_dir>/scripts/codex_runner.py run \
     --workdir /abs/path/to/workdir \
     --spec-file /abs/path/to/task_spec.md \
     --output-dir /abs/path/to/scratch/codex_tasks/<task_slug>/run_01
   ```
   *(Replace `<skill_dir>` with the resolved absolute path of this skill directory, e.g. `$HOME/.agents/skills/codex-subagent`, keeping arguments literal with no `$(...)` or `$VAR` expansions so command approvals stay prefix-matchable.)*

### Step 3: Process the Delivery (`completed` vs. `experiment_started`)

#### Case A — `outcome: "completed"`
- Review `acceptance_verification`: confirm every criterion is `passed` with concrete command/output evidence.
- If any criterion is incomplete or needs refinement, resume the **same Codex thread** via `codex_runner.py resume --session-id <codex_session_id> ...` (either by messaging the existing `codex-worker` subagent via `send_message` or invoking it with `resume`).
- Summarize verified results and changed file links to the user.

#### Case B — `outcome: "experiment_started"` (Long-Running Experiment Handoff)
Codex has already validated startup, detached the process in its own session via [launch_detached.py](./scripts/launch_detached.py), verified post-exit liveness (`post_exit_experiment_status.state == "running"`), recorded an ETA, and exited cleanly so **zero tokens are spent monitoring**.

1. **Schedule an automatic wakeup at the estimated completion time** using Antigravity's `schedule` tool:
   - `DurationSeconds`: `experiment.estimated_remaining_seconds`
   - `Prompt`: Include `experiment.name`, `experiment.run_dir`, `codex_session_id`, and `experiment.post_completion_acceptance` so you have full context on wakeup.
2. **Report handoff to the user** concisely:
   - State that the experiment is running detached (`PID`, `log_path`, `manifest_path`), startup sanity checks passed, estimated completion time (`estimated_finish_at`, `eta_basis`), and that a scheduled check is armed for that timestamp.

### Step 4: Re-check at Estimated Completion Time

When the `schedule` timer fires (or when the user asks to check the experiment):

1. **Zero-token status probe first** (works directly via `run_command` even in Standard Sandbox Mode):
   ```bash
   python3 <skill_dir>/scripts/launch_detached.py status \
     --run-dir /abs/path/to/run_dir \
     --tail 60
   ```
2. **Branch on `state`**:
   - **`state == "running"`**: Estimate updated remaining time from `log_tail` progress (update via `launch_detached.py update-eta` if needed) and set a new `schedule` timer for the remaining seconds—no need to wake Codex yet.
   - **`state == "completed"` (`exit_code == 0`)**: Verify trivial output criteria directly, or dispatch `codex-worker` with `codex_runner.py resume --session-id <codex_session_id>` to run post-completion evaluation scripts, check metrics against `post_completion_acceptance`, and summarize final findings.
   - **`state == "failed"` or `"terminated_unexpectedly"`**: Dispatch `codex-worker` with `codex_runner.py resume --session-id <codex_session_id>` passing the failure log tail so Codex diagnoses, fixes, and relaunches.

---

## Script Reference

- **Run / Resume Codex Subagent**: [scripts/codex_runner.py](./scripts/codex_runner.py)
  - `run --workdir <DIR> --spec-file <MD> --output-dir <DIR> [--model gpt-6.3-astra] [--reasoning-effort low] [--strict-engineering]`
  - `resume --session-id <UUID> --workdir <DIR> --spec-file <MD> --output-dir <DIR>`
- **Detached Experiment Supervisor**: [scripts/launch_detached.py](./scripts/launch_detached.py)
  - `start --run-dir <DIR> --name <NAME> --cwd <DIR> [--warmup-seconds 15] -- <CMD...>`
  - `update-eta --run-dir <DIR> --eta-seconds <SEC> --eta-basis "<TEXT>"`
  - `status --run-dir <DIR> --tail 60`
  - `stop --run-dir <DIR>`
