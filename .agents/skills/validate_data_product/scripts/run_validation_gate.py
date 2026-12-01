#!/usr/bin/env python3
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""
run_validation_gate.py
Runs the validate_data_product quality gate (Steps 2-7) and writes the validation ledger.

Run from the project root (the folder that contains config/ and src/):

    uv run python .agents/skills/validate_data_product/scripts/run_validation_gate.py \
        --config <config_path> --module-id <product_module_id> \
        --test-path tests/unit/<custom_namespace>/test_<data_product_name>.py \
        --step1 PASS --step1-evidence "<files checked>" \
        --step8 PASS --step8-evidence "<checks applied>"

Steps 1 and 8 are reviews done by the agent; their results are passed in as flags so the
ledger is always produced by this script. Full command output goes to log files next to the
ledger; stdout shows only the ledger and the tail of the first failing step. This keeps
large build, compile and test logs out of the agent's context.

Exit codes: 0 PASSED, 1 FAILED, 2 BLOCKED, 3 INCOMPLETE (a review step was not recorded).
"""

import argparse
import json
import pathlib
import re
import shutil
import subprocess
import sys
import time

TAIL_LINES = 40
ANNOTATION_WARNINGS = (
    "Failed to load or validate annotations from",
    "Invalid annotation format in",
)
DRY_RUN_FAILURE = "[WARN] BigQuery dry run failed"
NO_GCP_ACCESS = (
    "BigQuery client unavailable",
    "DefaultCredentialsError",
    "Reauthentication is needed",
    "invalid_grant",
    "could not automatically determine credentials",
)
PYTEST_SUMMARY_RE = re.compile(r"\d+ (passed|failed|error|errors|skipped)\b")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
FAILED_LINE_RE = re.compile(r"^(?:FAILED|ERROR)\s+(.+?)(?:\s+-\s+.*)?$")
MAX_WARNINGS_SHOWN = 15


def cli(name):
    """Returns the argv prefix of a cortex-* CLI, preferring the active environment."""
    exe = shutil.which(name)
    return [exe] if exe else ["uv", "run", name]


def run(argv, log_path):
    """Runs a command with all output written to log_path; returns (exit code, log text)."""
    with open(log_path, "w", encoding="utf-8") as log:
        proc = subprocess.run(argv, stdout=log, stderr=subprocess.STDOUT, check=False)
    return proc.returncode, log_path.read_text(encoding="utf-8", errors="replace")


def pytest_summary(text):
    lines = [ln.strip("= ").strip() for ln in text.splitlines() if PYTEST_SUMMARY_RE.search(ln)]
    return lines[-1] if lines else "no pytest summary line"


def step_pytest(argv, log_path):
    code, text = run(argv, log_path)
    return ("PASS" if code == 0 else "FAIL"), pytest_summary(text)


def failed_test_ids(text):
    """Returns the test IDs of the FAILED / ERROR lines in pytest's short test summary."""
    ids = set()
    for line in text.splitlines():
        match = FAILED_LINE_RE.match(ANSI_RE.sub("", line).strip())
        if match:
            ids.add(match.group(1))
    return ids


def step_full_suite(argv, log_path, baseline_log):
    code, text = run(argv, log_path)
    summary = pytest_summary(text)
    if code == 0 or not baseline_log:
        return ("PASS" if code == 0 else "FAIL"), summary
    # A repository can already fail tests before any change; only new failures count then.
    baseline = failed_test_ids(
        pathlib.Path(baseline_log).read_text(encoding="utf-8", errors="replace")
    )
    current = failed_test_ids(text)
    new = sorted(current - baseline)
    if code == 1 and current and not new:
        return "PASS", f"{summary}; all {len(current)} failure(s) pre-existing in {baseline_log}"
    detail = f"; new: {', '.join(new[:5])}" if new else ""
    return "FAIL", f"{summary}; {len(new)} new failure(s) vs {baseline_log}{detail}"


def build_warnings(text):
    """Returns the WARNING log lines of a cortex-build run, without ANSI colour codes."""
    plain = (ANSI_RE.sub("", ln) for ln in text.splitlines())
    return [ln.strip() for ln in plain if " - WARNING - " in ln]


def step_build(argv, log_path):
    code, text = run(argv, log_path)
    bad = [ln.strip() for ln in text.splitlines() if any(w in ln for w in ANNOTATION_WARNINGS)]
    if code != 0:
        return "FAIL", f"exit code {code}"
    if bad:
        # The loader drops the descriptions of an invalid annotation file without failing.
        return "FAIL", f"{len(bad)} annotation file(s) failed validation: {bad[0][:200]}"
    return "PASS", f"exit code 0, no annotation warnings, {len(build_warnings(text))} warning(s)"


def step_compile(argv, log_path):
    code, _ = run(argv, log_path)
    return ("PASS" if code == 0 else "FAIL"), f"exit code {code}"


def step_dry_run(argv, log_path):
    code, text = run(argv, log_path)
    if any(marker in text for marker in NO_GCP_ACCESS):
        return "BLOCKED", "no GCP access (see log)"
    failures = [ln.strip() for ln in text.splitlines() if DRY_RUN_FAILURE in ln]
    if failures and all("Not found: Table" in ln for ln in failures):
        return "BLOCKED", f"missing raw table(s) in BigQuery ({len(failures)}): {failures[0][:160]}"
    if code != 0 or failures:
        first = f": {failures[0][:200]}" if failures else ""
        return "FAIL", f"exit code {code}, {len(failures)} dry-run failure(s){first}"
    return "PASS", "exit code 0, no dry-run failures"


def step_erd(argv, log_path, justification):
    code, text = run(argv, log_path)
    if code != 0:
        return "FAIL", f"exit code {code}"
    payload = None
    decoder = json.JSONDecoder()
    for match in re.finditer(r"^\{", text, re.M):
        try:
            candidate, _ = decoder.raw_decode(text[match.start() :])
        except ValueError:
            continue
        if isinstance(candidate, dict):
            payload = candidate
            break
    if payload is None:
        return "FAIL", "could not parse the erd JSON output"
    warnings = [str(w) for w in payload.get("warnings", [])]
    fanouts = [w for w in warnings if "Possible fan-out" in w]
    other_warnings = [w for w in warnings if "Possible fan-out" not in w]
    if other_warnings:
        return "FAIL", f"{len(other_warnings)} erd warning(s): {other_warnings[0][:200]}"
    if fanouts and not justification:
        return "FAIL", f"{len(fanouts)} possible fan-out warning(s): {fanouts[0][:200]}"
    evidence = f"{len(fanouts)} fan-out warning(s), {len(payload.get('notes', []))} note(s)"
    if fanouts:
        evidence += f"; justified: {justification}"
    return "PASS", evidence


def review_row(status, evidence):
    if not status:
        return "PENDING", "agent review not recorded"
    return status, evidence or "-"


def main():
    parser = argparse.ArgumentParser(description="Run the validate_data_product quality gate.")
    parser.add_argument("--config", help="Active config file (<config_path>).")
    parser.add_argument("--module-id", help="Product module ID (optional with --foundation).")
    parser.add_argument("--test-path", help="Targeted test file for Step 2.")
    parser.add_argument(
        "--foundation", action="store_true", help="Foundation mode (Steps 2 and 7 N/A)."
    )
    parser.add_argument(
        "--step1", choices=["PASS", "FAIL", "BLOCKED"], help="Step 1 review result."
    )
    parser.add_argument("--step1-evidence", default="", help="Step 1 evidence.")
    parser.add_argument(
        "--step8", choices=["PASS", "FAIL", "BLOCKED"], help="Step 8 review result."
    )
    parser.add_argument("--step8-evidence", default="", help="Step 8 evidence.")
    parser.add_argument(
        "--fanout-justification", default="", help="Why the Step 7 fan-out warnings are acceptable."
    )
    parser.add_argument(
        "--baseline-log",
        help="pytest -q log taken before any change; Step 3 then fails only on new failures.",
    )
    parser.add_argument(
        "--write-baseline",
        metavar="PATH",
        help="Run pytest -q, write the full output to PATH, and exit with pytest's exit code.",
    )
    parser.add_argument("--output-dir", default="logs/validation", help="Ledger and log directory.")
    args = parser.parse_args()

    if args.write_baseline:
        baseline_path = pathlib.Path(args.write_baseline)
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        code, text = run([sys.executable, "-m", "pytest", "-q"], baseline_path)
        print(f"Baseline pytest: {pytest_summary(text)} (log: {baseline_path.as_posix()})")
        sys.exit(code)

    if not args.config:
        parser.error("--config is required unless --write-baseline is set")

    if args.baseline_log and not pathlib.Path(args.baseline_log).is_file():
        parser.error(f"--baseline-log file not found: {args.baseline_log}")

    if not args.foundation and not (args.module_id and args.test_path):
        parser.error("--module-id and --test-path are required unless --foundation is set")

    out_dir = pathlib.Path(args.output_dir) / (args.module_id or "foundations")
    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in out_dir.glob("step*.log"):
        stale.unlink(missing_ok=True)
    (out_dir / "validation_ledger.md").unlink(missing_ok=True)
    cfg = ["--config", args.config]
    mod = ["--module-id", args.module_id] if args.module_id else []
    pytest = [sys.executable, "-m", "pytest", "-q"]

    rows = [
        (
            1,
            "Structure & static review",
            "manual review + config check",
            *review_row(args.step1, args.step1_evidence),
        )
    ]
    product_mod = [] if args.foundation else mod
    # (step, check, argv or None for N/A, documented command shown in the ledger, runner)
    steps = [
        (
            2,
            "Targeted unit tests",
            None if args.foundation else pytest + [args.test_path],
            f"uv run pytest -q {args.test_path}",
            step_pytest,
        ),
        (
            3,
            "Full regression suite",
            pytest,
            "uv run pytest -q",
            lambda argv, log: step_full_suite(argv, log, args.baseline_log),
        ),
        (
            4,
            "Distribution build",
            cli("cortex-build") + cfg,
            f"uv run cortex-build --config {args.config}",
            step_build,
        ),
        (
            5,
            "Dataform compilation",
            cli("cortex-compile") + cfg + product_mod,
            " ".join(["uv run cortex-compile --config", args.config] + product_mod),
            step_compile,
        ),
        (
            6,
            "BigQuery dry run",
            cli("cortex-metadata") + ["fetch"] + cfg + product_mod + ["--strict"],
            " ".join(
                ["uv run cortex-metadata fetch --config", args.config] + product_mod + ["--strict"]
            ),
            step_dry_run,
        ),
        (
            7,
            "Unique key & grain",
            None
            if args.foundation
            else cli("cortex-metadata")
            + ["erd"]
            + cfg
            + mod
            + ["--format", "json", "--no-auto-fetch"],
            f"uv run cortex-metadata erd --config {args.config} --module-id {args.module_id} --format json --no-auto-fetch",
            lambda argv, log: step_erd(argv, log, args.fanout_justification),
        ),
    ]

    stopped = None
    failing_log = None
    ran_steps = set()
    for num, check, argv, shown, func in steps:
        if argv is None:
            rows.append((num, check, "-", "N/A", "foundation mode"))
            continue
        if stopped:
            blocked = num == 7 and stopped[1] == "BLOCKED"
            status, evidence = (
                ("BLOCKED", "Step 6 was BLOCKED")
                if blocked
                else ("NOT RUN", f"Step {stopped[0]} did not pass")
            )
            rows.append((num, check, shown, status, evidence))
            continue
        log_path = out_dir / f"step{num}.log"
        started = time.time()
        status, evidence = func(argv, log_path)
        ran_steps.add(num)
        print(f"Step {num} {check}: {status} ({time.time() - started:.0f}s)", flush=True)
        rows.append((num, check, shown, status, f"{evidence} (log: {log_path.as_posix()})"))
        if status != "PASS":
            stopped, failing_log = (num, status), log_path

    rows.append(
        (
            8,
            "Source quirks & audit columns",
            "review against Step 8 checklist",
            *review_row(args.step8, args.step8_evidence),
        )
    )
    rows.sort(key=lambda r: r[0])

    statuses = [r[3] for r in rows]
    if "FAIL" in statuses:
        result, code = "FAILED", 1
    elif "BLOCKED" in statuses:
        result, code = "BLOCKED", 2
    elif "PENDING" in statuses or "NOT RUN" in statuses:
        result, code = "INCOMPLETE", 3
    else:
        result, code = "PASSED", 0

    lines = [
        f"**Gate result:** `{result}` (module `{args.module_id or 'foundations'}`, config `{args.config}`, "
        f"{time.strftime('%Y-%m-%d %H:%M:%S')})",
        "",
        "| Step | Check | Command / Method | Status | Evidence |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    lines += [
        f"| **{n}** | {c} | `{cmd}` | `{s}` | {e.replace('|', '/')} |" for n, c, cmd, s, e in rows
    ]
    ledger_path = out_dir / "validation_ledger.md"
    ledger_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("\n" + "\n".join(lines))
    print(f"\nLedger written to {ledger_path}")
    build_log = out_dir / "step4.log"
    if 4 in ran_steps and build_log.exists():
        # Security propagation and other build warnings feed the Step 1 review.
        warnings = build_warnings(build_log.read_text(encoding="utf-8", errors="replace"))
        if warnings:
            print(f"\ncortex-build warnings to review ({len(warnings)}):")
            print("\n".join(w[:300] for w in warnings[:MAX_WARNINGS_SHOWN]))
    if failing_log and failing_log.exists():
        tail = failing_log.read_text(encoding="utf-8", errors="replace").splitlines()[-TAIL_LINES:]
        print(f"\nLast {TAIL_LINES} lines of {failing_log}:\n" + "\n".join(tail))
    sys.exit(code)


if __name__ == "__main__":
    main()
