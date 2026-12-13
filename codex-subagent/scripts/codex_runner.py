#!/usr/bin/env python3
"""Codex CLI subagent runner for Antigravity (`codex-subagent` skill).

Runs `codex exec` or `codex exec resume` in YOLO mode with:
- Default model: `gpt-6.3-astra`
- Default reasoning effort: `ultra` (`model_reasoning_effort="ultra"`)
- `/bin/zsh` invocation so `~/.zshenv` shell functions (e.g. local proxy settings)
  are inherited automatically
- Strict JSON output schema (`schemas/handoff_result.schema.json`) covering both
  completed tasks and detached long-running experiment handoffs with ETA
- Post-exit verification that any handed-off detached experiment survived Codex shutdown
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any


SKILL_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = SKILL_ROOT / "schemas" / "handoff_result.schema.json"
DETACHED_LAUNCHER_PATH = SKILL_ROOT / "scripts" / "launch_detached.py"

DEFAULT_MODEL = "gpt-6.3-astra"
DEFAULT_REASONING_EFFORT = "ultra"

RESEARCH_VELOCITY_POSTURE = """## Default Engineering Posture: Research & Experiment Velocity First

- **Experimental Project Context**: Treat this as a research / experimental codebase unless the task specification explicitly states otherwise. Your top priority is **achieving the concrete goal and passing the acceptance criteria as fast and directly as possible**.
- **Avoid Over-Engineering & Excessive Defensive Coding**:
  - Choose the shortest, simplest implementation that works cleanly. Do **not** introduce speculative abstractions, generic frameworks, config layers, or extra indirection not required by the goal.
  - Do **not** add excessive defensive programming (redundant validation for trusted internal inputs, broad `try/except` wrappers, silent fallbacks, or legacy compatibility shims). Let unexpected errors fail fast and visibly.
  - Keep exploration focused—read only the files needed to execute accurately, make minimal direct changes, verify the acceptance criteria, and deliver immediately.
"""


def build_subagent_prompt(
    spec_markdown: str,
    workdir: Path,
    output_dir: Path,
    strict_engineering: bool = False,
) -> str:
    now_str = datetime.now().astimezone().isoformat(timespec="seconds")
    default_exp_root = output_dir / "detached_runs"
    posture_block = "" if strict_engineering else f"\n{RESEARCH_VELOCITY_POSTURE}"
    return f"""You are operating as an autonomous Codex coding & experiment subagent delegated by a parent coordinator agent.

Current local timestamp: {now_str}
Target working directory: {workdir}
{posture_block}
## Execution Protocol

1. **Concrete Delivery & Verification (`outcome = "completed"`)**:
   - For standard coding, debugging, refactoring, analysis, or short experiments (expected runtime <= ~5-8 minutes), complete the work end-to-end.
   - Run real commands/tests to verify **every** Acceptance Criterion in the Task Specification below. Never mark a criterion `passed` without concrete command output evidence.

2. **Long-Running Experiment Handoff (`outcome = "experiment_started"`)**:
   - If the task launches a long-running experiment (e.g. model training, large benchmark sweep, heavy data processing expected to take longer than ~5-8 minutes, or explicitly flagged as a long experiment):
     a. Do **NOT** sit in a long loop polling or waiting for completion.
     b. First validate configuration/code (e.g. dry-run, syntax/import check, or 1-2 step smoke check if appropriate).
     c. Launch the experiment in a detached session using the bundled launcher so it survives after your process exits and tracks PID, heartbeat, and exit code:
        ```bash
        python3 {DETACHED_LAUNCHER_PATH} start \\
          --run-dir <RUN_DIR> \\
          --name <SHORT_EXP_NAME> \\
          --cwd {workdir} \\
          --warmup-seconds 15 \\
          -- <COMMAND_AND_ARGS...>
        ```
        (Use a `<RUN_DIR>` inside the project's designated experiment/log folder if specified, otherwise under `{default_exp_root}/<SHORT_EXP_NAME>`.)
     d. Inspect `<RUN_DIR>/experiment.log` (and warmup output) to verify healthy startup: process state is `"running"`, no traceback/OOM/NaN, resources allocated, and output/checkpoint paths writable.
     e. Measure or calculate a realistic **Estimated Time to Completion (ETA)** (`estimated_remaining_seconds` and ISO-8601 `estimated_finish_at` with timezone offset) based on observed step/iteration speed, dataset/epoch count, or prior benchmark throughput. Persist it to the run directory:
        ```bash
        python3 {DETACHED_LAUNCHER_PATH} update-eta \\
          --run-dir <RUN_DIR> \\
          --eta-seconds <ESTIMATED_REMAINING_SECONDS> \\
          --eta-basis "<CONCRETE_CALCULATION>"
        ```
     f. Mark startup-level criteria as `passed` and post-completion criteria as `deferred_until_experiment_finishes`, populate the `experiment` object completely (including `check_command`: `python3 {DETACHED_LAUNCHER_PATH} status --run-dir <RUN_DIR> --tail 60`), and exit immediately.

3. **Blocked or Failed (`outcome = "blocked"` or `"failed"`)**:
   - Only return `blocked` or `failed` after exhausting autonomous fixes within scope, and provide exact diagnostics and unblock steps in `summary` and `next_action`.

---

## Delegated Task Specification

{spec_markdown.strip()}
"""


def extract_session_id(event: dict[str, Any]) -> str | None:
    for key in ("thread_id", "session_id", "conversation_id"):
        val = event.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    thread_obj = event.get("thread")
    if isinstance(thread_obj, dict):
        tid = thread_obj.get("id")
        if isinstance(tid, str) and tid.strip():
            return tid.strip()
    return None


def verify_detached_experiment(experiment_obj: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(experiment_obj, dict):
        return None
    run_dir_str = experiment_obj.get("run_dir")
    if not run_dir_str:
        manifest_str = experiment_obj.get("manifest_path")
        if manifest_str:
            run_dir_str = str(Path(manifest_str).parent)
    if not run_dir_str:
        return None
    run_dir = Path(run_dir_str)
    if not (run_dir / "manifest.json").exists():
        return {
            "ok": False,
            "error": f"manifest.json missing at {run_dir / 'manifest.json'} after Codex exited",
        }
    res = subprocess.run(
        [
            sys.executable,
            str(DETACHED_LAUNCHER_PATH),
            "status",
            "--run-dir",
            str(run_dir),
            "--tail",
            "25",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        return json.loads(res.stdout)
    except json.JSONDecodeError:
        return {
            "ok": False,
            "returncode": res.returncode,
            "stdout": res.stdout[-1000:],
            "stderr": res.stderr[-1000:],
        }


def run_codex(args: argparse.Namespace) -> int:
    workdir = Path(args.workdir).resolve()
    if not workdir.exists():
        print(
            json.dumps({"ok": False, "error": f"workdir does not exist: {workdir}"}),
            file=sys.stderr,
        )
        return 2

    spec_file = Path(args.spec_file).resolve()
    if not spec_file.exists():
        print(
            json.dumps({"ok": False, "error": f"spec_file does not exist: {spec_file}"}),
            file=sys.stderr,
        )
        return 2

    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    spec_text = spec_file.read_text(encoding="utf-8")
    full_prompt = build_subagent_prompt(
        spec_text,
        workdir=workdir,
        output_dir=output_dir,
        strict_engineering=args.strict_engineering,
    )

    prompt_record_path = output_dir / "dispatched_prompt.md"
    events_log_path = output_dir / "codex_events.jsonl"
    stderr_log_path = output_dir / "codex_stderr.log"
    last_message_path = output_dir / "codex_last_message.json"
    envelope_path = output_dir / "handoff_envelope.json"

    prompt_record_path.write_text(full_prompt, encoding="utf-8")
    last_message_path.unlink(missing_ok=True)

    is_resume = args.subcommand == "resume"
    codex_args: list[str] = ["exec"]
    if is_resume:
        codex_args.append("resume")
        codex_args.append("--all")

    codex_args.extend(
        [
            "-m",
            args.model,
            "-c",
            f'model_reasoning_effort="{args.reasoning_effort}"',
            "--skip-git-repo-check",
            "--json",
            "--output-schema",
            str(SCHEMA_PATH),
            "-o",
            str(last_message_path),
        ]
    )

    if not args.no_yolo:
        codex_args.append("--dangerously-bypass-approvals-and-sandbox")

    if not is_resume:
        codex_args.extend(["-C", str(workdir)])
        for extra_dir in args.add_dir:
            codex_args.extend(["--add-dir", str(Path(extra_dir).resolve())])
    else:
        codex_args.append(args.session_id)

    for img in args.image:
        codex_args.extend(["-i", str(Path(img).resolve())])

    # Read prompt from stdin (`-`).
    codex_args.append("-")

    # Invoke via /bin/zsh so ~/.zshenv (including user proxy wrapper functions for `codex`) loads automatically.
    zsh_bin = "/bin/zsh" if Path("/bin/zsh").exists() else "zsh"
    cmd = [zsh_bin, "-c", 'codex "$@"', "codex", *codex_args]

    started_at = datetime.now().astimezone().isoformat(timespec="seconds")
    t0 = time.monotonic()
    codex_session_id: str | None = args.session_id if is_resume else None
    event_count = 0

    with (
        events_log_path.open("w", encoding="utf-8") as events_fh,
        stderr_log_path.open("w", encoding="utf-8") as stderr_fh,
    ):
        proc = subprocess.Popen(
            cmd,
            cwd=str(workdir),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr_fh,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert proc.stdin is not None
        assert proc.stdout is not None
        proc.stdin.write(full_prompt)
        proc.stdin.close()

        for line in proc.stdout:
            events_fh.write(line)
            events_fh.flush()
            stripped = line.strip()
            if not stripped:
                continue
            event_count += 1
            try:
                evt = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if isinstance(evt, dict) and codex_session_id is None:
                codex_session_id = extract_session_id(evt)

        returncode = proc.wait()

    elapsed_seconds = round(time.monotonic() - t0, 2)
    finished_at = datetime.now().astimezone().isoformat(timespec="seconds")

    parsed_result: dict[str, Any] | None = None
    raw_last_message: str | None = None
    if last_message_path.exists():
        raw_last_message = last_message_path.read_text(encoding="utf-8", errors="replace").strip()
        if raw_last_message:
            try:
                parsed_result = json.loads(raw_last_message)
            except json.JSONDecodeError:
                parsed_result = None

    stderr_tail = ""
    if stderr_log_path.exists():
        stderr_lines = stderr_log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        stderr_tail = "\n".join(stderr_lines[-30:])

    post_exit_experiment_check: dict[str, Any] | None = None
    if isinstance(parsed_result, dict) and parsed_result.get("outcome") == "experiment_started":
        # Brief pause to confirm detached child survives codex exec process teardown.
        time.sleep(1.0)
        post_exit_experiment_check = verify_detached_experiment(parsed_result.get("experiment"))

    envelope: dict[str, Any] = {
        "ok": returncode == 0 and parsed_result is not None,
        "codex_exit_code": returncode,
        "codex_session_id": codex_session_id,
        "runner_metadata": {
            "mode": "resume" if is_resume else "run",
            "model": args.model,
            "reasoning_effort": args.reasoning_effort,
            "yolo": not args.no_yolo,
            "workdir": str(workdir),
            "spec_file": str(spec_file),
            "output_dir": str(output_dir),
            "events_log_path": str(events_log_path),
            "stderr_log_path": str(stderr_log_path),
            "last_message_path": str(last_message_path),
            "envelope_path": str(envelope_path),
            "event_count": event_count,
            "started_at": started_at,
            "finished_at": finished_at,
            "elapsed_seconds": elapsed_seconds,
        },
        "result": parsed_result,
    }

    if post_exit_experiment_check is not None:
        envelope["post_exit_experiment_status"] = post_exit_experiment_check
        exp_state = post_exit_experiment_check.get("state")
        if exp_state not in ("running", "completed"):
            envelope["ok"] = False
            envelope["post_exit_warning"] = (
                f"Codex reported experiment_started, but post-exit detached check found state={exp_state!r}."
            )

    if not envelope["ok"] and stderr_tail:
        envelope["stderr_tail"] = stderr_tail
    if parsed_result is None and raw_last_message:
        envelope["raw_last_message"] = raw_last_message

    envelope_path.write_text(
        json.dumps(envelope, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(envelope, indent=2, ensure_ascii=False))
    return 0 if envelope["ok"] else (returncode or 1)


def add_shared_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("--workdir", required=True, help="Target working directory for Codex")
    p.add_argument("--spec-file", required=True, help="Path to Markdown task specification file")
    p.add_argument(
        "--output-dir",
        required=True,
        help="Directory to save codex_events.jsonl, codex_last_message.json, and handoff_envelope.json",
    )
    p.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"Codex model slug (default: {DEFAULT_MODEL})",
    )
    p.add_argument(
        "--reasoning-effort",
        default=DEFAULT_REASONING_EFFORT,
        choices=["low", "medium", "high", "xhigh", "max", "ultra", "persistent"],
        help=f"Model reasoning effort level (default: {DEFAULT_REASONING_EFFORT})",
    )
    p.add_argument(
        "--no-yolo",
        action="store_true",
        help="Disable --dangerously-bypass-approvals-and-sandbox",
    )
    p.add_argument(
        "--strict-engineering",
        action="store_true",
        help="Disable the default research/experiment speed-first posture for production hardening tasks",
    )
    p.add_argument(
        "--image",
        action="append",
        default=[],
        help="Optional image file(s) to attach (repeatable)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run or resume Codex CLI as a structured subagent."
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_run = sub.add_parser("run", help="Start a fresh Codex subagent task")
    add_shared_options(p_run)
    p_run.add_argument(
        "--add-dir",
        action="append",
        default=[],
        help="Additional writable directory (repeatable)",
    )
    p_run.set_defaults(func=run_codex)

    p_resume = sub.add_parser("resume", help="Resume an existing Codex session by ID")
    p_resume.add_argument("--session-id", required=True, help="Codex session/thread UUID to resume")
    add_shared_options(p_resume)
    p_resume.set_defaults(func=run_codex)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
