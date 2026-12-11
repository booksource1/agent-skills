#!/usr/bin/env python3
"""Detached experiment launcher and status tracker for codex-subagent.

Spawns long-running experiments in an isolated session (start_new_session=True,
close_fds=True, stdin=DEVNULL) so exiting `codex exec` or Antigravity's
`run_command` never hangs on open pipes and never kills the running job.

Tracks state, PID, exit code, timestamps, heartbeat, and ETA metadata in
`<run_dir>/manifest.json` (and `<run_dir>/eta.json`), enabling zero-token status
checks even from sandboxed environments where `kill -0` returns EPERM.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from typing import Any


HEARTBEAT_INTERVAL_SEC = 10.0
STALE_HEARTBEAT_SEC = 45.0


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    tmp_path = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp_path, path)


def read_json_if_exists(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def tail_lines(path: Path, max_lines: int) -> list[str]:
    if max_lines <= 0 or not path.exists():
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    lines = text.splitlines()
    return lines[-max_lines:]


def probe_pid(pid: int | None) -> str:
    """Return 'alive', 'dead', or 'eperm' (alive in another security domain)."""
    if not pid or pid <= 0:
        return "dead"
    try:
        os.kill(pid, 0)
        return "alive"
    except ProcessLookupError:
        return "dead"
    except PermissionError:
        return "eperm"
    except OSError:
        return "dead"


def compute_eta_fields(eta_seconds: int | None, eta_basis: str | None) -> dict[str, Any]:
    if eta_seconds is None:
        return {}
    now = datetime.now().astimezone()
    finish_at = (now + timedelta(seconds=max(0, eta_seconds))).isoformat(timespec="seconds")
    return {
        "eta_recorded_at": now.isoformat(timespec="seconds"),
        "estimated_remaining_seconds_at_record": max(0, int(eta_seconds)),
        "estimated_finish_at": finish_at,
        "eta_basis": eta_basis or "",
    }


def build_status_snapshot(run_dir: Path, max_tail_lines: int) -> dict[str, Any]:
    manifest_path = run_dir / "manifest.json"
    eta_path = run_dir / "eta.json"
    manifest = read_json_if_exists(manifest_path)
    if manifest is None:
        return {
            "ok": False,
            "error": f"manifest.json not found in {run_dir}",
            "run_dir": str(run_dir),
        }

    eta_info = read_json_if_exists(eta_path) or {}
    merged = dict(manifest)
    merged.update(eta_info)

    pid = merged.get("pid")
    pid_probe = probe_pid(pid)
    state = merged.get("state", "unknown")

    now = datetime.now().astimezone()
    started_at_str = merged.get("started_at")
    elapsed_seconds: float | None = None
    if started_at_str:
        try:
            started_dt = datetime.fromisoformat(started_at_str)
            if merged.get("finished_at"):
                end_dt = datetime.fromisoformat(merged["finished_at"])
                elapsed_seconds = round((end_dt - started_dt).total_seconds(), 1)
            else:
                elapsed_seconds = round((now - started_dt).total_seconds(), 1)
        except ValueError:
            elapsed_seconds = merged.get("elapsed_seconds")

    if state == "running":
        if pid_probe == "dead":
            state = "terminated_unexpectedly"
        elif pid_probe == "eperm":
            hb_str = merged.get("last_heartbeat_at")
            if hb_str:
                try:
                    hb_age = (now - datetime.fromisoformat(hb_str)).total_seconds()
                    if hb_age > STALE_HEARTBEAT_SEC:
                        state = "heartbeat_stale"
                except ValueError:
                    pass

    remaining_eta_seconds: int | None = None
    est_finish_str = merged.get("estimated_finish_at")
    if est_finish_str and state == "running":
        try:
            est_finish_dt = datetime.fromisoformat(est_finish_str)
            remaining_eta_seconds = max(0, int((est_finish_dt - now).total_seconds()))
        except ValueError:
            remaining_eta_seconds = None
    elif state in ("completed", "failed", "stopped", "terminated_unexpectedly"):
        remaining_eta_seconds = 0

    log_path = Path(merged.get("log_path", run_dir / "experiment.log"))
    log_size_bytes = log_path.stat().st_size if log_path.exists() else 0

    return {
        "ok": True,
        "name": merged.get("name"),
        "state": state,
        "pid": pid,
        "pid_probe": pid_probe,
        "supervisor_pid": merged.get("supervisor_pid"),
        "pgid": merged.get("pgid"),
        "exit_code": merged.get("exit_code"),
        "command": merged.get("command"),
        "cwd": merged.get("cwd"),
        "run_dir": str(run_dir),
        "manifest_path": str(manifest_path),
        "log_path": str(log_path),
        "log_size_bytes": log_size_bytes,
        "started_at": started_at_str,
        "last_heartbeat_at": merged.get("last_heartbeat_at"),
        "finished_at": merged.get("finished_at"),
        "elapsed_seconds": elapsed_seconds,
        "estimated_finish_at": est_finish_str,
        "remaining_eta_seconds": remaining_eta_seconds,
        "eta_basis": merged.get("eta_basis"),
        "checked_at": now.isoformat(timespec="seconds"),
        "log_tail": tail_lines(log_path, max_tail_lines),
    }


def cmd_supervise(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    manifest_path = run_dir / "manifest.json"
    log_path = run_dir / "experiment.log"
    cwd = Path(args.cwd).resolve()
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]

    started_dt = datetime.now().astimezone()
    started_iso = started_dt.isoformat(timespec="seconds")
    pgid = os.getpgrp()

    with log_path.open("a", encoding="utf-8", buffering=1) as log_fh:
        log_fh.write(
            f"[launch_detached] started_at={started_iso} name={args.name} cwd={cwd}\n"
            f"[launch_detached] command={json.dumps(command, ensure_ascii=False)}\n"
        )
        log_fh.flush()

        try:
            proc = subprocess.Popen(
                command,
                cwd=str(cwd),
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                close_fds=True,
                start_new_session=False,
            )
        except Exception as exc:  # noqa: BLE001
            err_iso = now_iso()
            log_fh.write(f"[launch_detached] spawn_error={exc!r}\n")
            atomic_write_json(
                manifest_path,
                {
                    "name": args.name,
                    "state": "failed",
                    "supervisor_pid": os.getpid(),
                    "pid": None,
                    "pgid": pgid,
                    "command": command,
                    "cwd": str(cwd),
                    "run_dir": str(run_dir),
                    "log_path": str(log_path),
                    "started_at": started_iso,
                    "last_heartbeat_at": err_iso,
                    "finished_at": err_iso,
                    "elapsed_seconds": 0.0,
                    "exit_code": 127,
                    "spawn_error": str(exc),
                },
            )
            return 127

        manifest: dict[str, Any] = {
            "name": args.name,
            "state": "running",
            "supervisor_pid": os.getpid(),
            "pid": proc.pid,
            "pgid": pgid,
            "command": command,
            "cwd": str(cwd),
            "run_dir": str(run_dir),
            "log_path": str(log_path),
            "started_at": started_iso,
            "last_heartbeat_at": started_iso,
            "finished_at": None,
            "elapsed_seconds": 0.0,
            "exit_code": None,
        }
        atomic_write_json(manifest_path, manifest)

        def handle_term(signum: int, _frame: Any) -> None:
            try:
                proc.terminate()
            except OSError:
                pass

        signal.signal(signal.SIGTERM, handle_term)

        while True:
            try:
                exit_code = proc.wait(timeout=HEARTBEAT_INTERVAL_SEC)
                break
            except subprocess.TimeoutExpired:
                hb_dt = datetime.now().astimezone()
                manifest["last_heartbeat_at"] = hb_dt.isoformat(timespec="seconds")
                manifest["elapsed_seconds"] = round(
                    (hb_dt - started_dt).total_seconds(), 1
                )
                atomic_write_json(manifest_path, manifest)

        end_dt = datetime.now().astimezone()
        end_iso = end_dt.isoformat(timespec="seconds")
        elapsed = round((end_dt - started_dt).total_seconds(), 1)
        manifest["last_heartbeat_at"] = end_iso
        manifest["finished_at"] = end_iso
        manifest["elapsed_seconds"] = elapsed
        manifest["exit_code"] = exit_code
        manifest["state"] = "completed" if exit_code == 0 else "failed"
        atomic_write_json(manifest_path, manifest)
        log_fh.write(
            f"\n[launch_detached] finished_at={end_iso} exit_code={exit_code} elapsed_seconds={elapsed}\n"
        )
        log_fh.flush()
    return exit_code


def cmd_start(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    cwd = Path(args.cwd).resolve() if args.cwd else Path.cwd().resolve()

    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        print(json.dumps({"ok": False, "error": "No command specified after --"}), file=sys.stderr)
        return 2

    manifest_path = run_dir / "manifest.json"
    if manifest_path.exists():
        existing = build_status_snapshot(run_dir, max_tail_lines=10)
        if existing.get("state") == "running":
            print(
                json.dumps(
                    {
                        "ok": False,
                        "error": f"An active experiment is already running in {run_dir} (pid={existing.get('pid')}). Choose a fresh --run-dir or stop it first.",
                        "existing": existing,
                    },
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return 1
        manifest_path.unlink(missing_ok=True)

    if args.eta_seconds is not None:
        atomic_write_json(
            run_dir / "eta.json",
            compute_eta_fields(args.eta_seconds, args.eta_basis),
        )

    sup_cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        "_supervise",
        "--run-dir",
        str(run_dir),
        "--name",
        args.name,
        "--cwd",
        str(cwd),
        "--",
        *command,
    ]
    subprocess.Popen(
        sup_cmd,
        cwd=str(cwd),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        start_new_session=True,
    )

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and not manifest_path.exists():
        time.sleep(0.1)

    if not manifest_path.exists():
        print(
            json.dumps(
                {"ok": False, "error": f"Timed out waiting for manifest creation in {run_dir}"},
                indent=2,
            )
        )
        return 1

    warmup = max(0.0, float(args.warmup_seconds))
    warmup_end = time.monotonic() + warmup
    while time.monotonic() < warmup_end:
        snap = read_json_if_exists(manifest_path)
        if snap and snap.get("state") in ("completed", "failed"):
            break
        time.sleep(min(0.5, max(0.05, warmup_end - time.monotonic())))

    snapshot = build_status_snapshot(run_dir, max_tail_lines=args.tail)
    snapshot["check_command"] = (
        f"python3 {Path(__file__).resolve()} status --run-dir {run_dir} --tail 60"
    )
    print(json.dumps(snapshot, indent=2, ensure_ascii=False))
    return 0 if snapshot.get("state") in ("running", "completed") else 1


def cmd_update_eta(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    if not (run_dir / "manifest.json").exists():
        print(
            json.dumps({"ok": False, "error": f"manifest.json not found in {run_dir}"}),
            file=sys.stderr,
        )
        return 1
    eta_payload = compute_eta_fields(args.eta_seconds, args.eta_basis)
    atomic_write_json(run_dir / "eta.json", eta_payload)
    snapshot = build_status_snapshot(run_dir, max_tail_lines=args.tail)
    print(json.dumps(snapshot, indent=2, ensure_ascii=False))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    snapshot = build_status_snapshot(run_dir, max_tail_lines=args.tail)
    print(json.dumps(snapshot, indent=2, ensure_ascii=False))
    return 0 if snapshot.get("ok") else 1


def cmd_stop(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    snapshot = build_status_snapshot(run_dir, max_tail_lines=20)
    if not snapshot.get("ok"):
        print(json.dumps(snapshot, indent=2, ensure_ascii=False))
        return 1
    pgid = snapshot.get("pgid")
    pid = snapshot.get("pid")
    stopped_error: str | None = None
    try:
        if pgid:
            os.killpg(int(pgid), signal.SIGTERM)
        elif pid:
            os.kill(int(pid), signal.SIGTERM)
    except OSError as exc:
        stopped_error = str(exc)

    time.sleep(1.0)
    after = build_status_snapshot(run_dir, max_tail_lines=20)
    if stopped_error:
        after["stop_warning"] = stopped_error
    print(json.dumps(after, indent=2, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Detached long-running experiment launcher and status inspector."
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_start = sub.add_parser("start", help="Launch a detached experiment and observe warmup.")
    p_start.add_argument("--run-dir", required=True, help="Directory to store manifest.json and experiment.log")
    p_start.add_argument("--name", required=True, help="Short experiment identifier")
    p_start.add_argument("--cwd", default=None, help="Working directory for the experiment command")
    p_start.add_argument(
        "--warmup-seconds",
        type=float,
        default=10.0,
        help="Seconds to observe startup before returning handoff status (default: 10)",
    )
    p_start.add_argument("--eta-seconds", type=int, default=None, help="Initial estimated duration in seconds")
    p_start.add_argument("--eta-basis", default=None, help="Explanation of how ETA was estimated")
    p_start.add_argument("--tail", type=int, default=40, help="Number of log lines to include in output")
    p_start.add_argument("command", nargs=argparse.REMAINDER, help="Command after --")
    p_start.set_defaults(func=cmd_start)

    p_eta = sub.add_parser("update-eta", help="Record or update ETA metadata after measuring throughput.")
    p_eta.add_argument("--run-dir", required=True)
    p_eta.add_argument("--eta-seconds", type=int, required=True, help="Estimated remaining seconds from now")
    p_eta.add_argument("--eta-basis", required=True, help="How the ETA was calculated")
    p_eta.add_argument("--tail", type=int, default=20)
    p_eta.set_defaults(func=cmd_update_eta)

    p_status = sub.add_parser("status", help="Inspect running/completed state, ETA, and tail logs.")
    p_status.add_argument("--run-dir", required=True)
    p_status.add_argument("--tail", type=int, default=60)
    p_status.set_defaults(func=cmd_status)

    p_stop = sub.add_parser("stop", help="Send SIGTERM to a running detached experiment.")
    p_stop.add_argument("--run-dir", required=True)
    p_stop.set_defaults(func=cmd_stop)

    p_sup = sub.add_parser("_supervise")
    p_sup.add_argument("--run-dir", required=True)
    p_sup.add_argument("--name", required=True)
    p_sup.add_argument("--cwd", required=True)
    p_sup.add_argument("command", nargs=argparse.REMAINDER)
    p_sup.set_defaults(func=cmd_supervise)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
