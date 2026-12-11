# Delegated Task Specification Template

Write a concrete task spec file (e.g. `<artifact_dir>/scratch/codex_tasks/<task_slug>/task_spec.md`) using this structure before invoking `codex_runner.py`.

```markdown
# Task: <Short imperative title>

## Goal
<1-3 sentences stating the exact concrete deliverable or experiment to execute.>

## Context & Environment
- **Working Directory**: `<absolute path>`
- **Relevant Files / Entrypoints**:
  - `<path/to/file1>` — <role>
  - `<path/to/file2>` — <role>
- **Runtime / Virtualenv / Toolchain**: `<e.g. uv run / conda env X / python3 / npm>`
- **Constraints**:
  - <What must NOT be modified or broken>
  - <Resource / GPU / port / data path constraints>

## Execution Mode
- `<Choose one:>`
  - **Standard Completion**: Finish implementation and verification end-to-end in this session.
  - **Long-Running Experiment Handoff**: Validate code/startup, launch detached via `launch_detached.py`, measure warmup speed to estimate finish time (ETA), and hand off immediately without waiting for full completion.
  - **Auto**: Finish synchronously if expected runtime <= 5-8 minutes; otherwise launch detached via `launch_detached.py` and hand off with ETA.

## Acceptance Criteria
1. **<Criterion 1>**: <Exact command or observable condition that proves success>
2. **<Criterion 2>**: <Exact test suite, metric threshold, or output file verification>
3. **<If long experiment — Startup Criterion>**: <e.g. Warmup runs >= 15s without error/NaN, GPU memory allocated, log & checkpoint directory active, throughput measured>
4. **<If long experiment — Post-Completion Criterion>**: <e.g. Final checkpoint saved, eval script achieves metric >= X, summary JSON written to Y>
```
