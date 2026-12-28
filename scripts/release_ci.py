#!/usr/bin/env python3
"""Release-workflow helper: the failed-bump reporter (#6911).

``.github/workflows/release.yml`` calls this so the behaviour that decides
whether a failed automated release is *noticed* is tested code, not inline
shell::

    release_ci.py report-failure --repo OWNER/NAME --run-id N [--run-url URL]

``report-failure`` is the reporter for a failed ``bump`` or ``publish-bump``
job. It reads the failed run's jobs and log with the workflow's own token (so it
works whatever credential the failed job lacked) and creates or refreshes the
one open "Automated release blocked" issue with the failed step, the diagnostic
and the run URL.

The ``tag`` job does not use this: it reports in its own last step, which is the
only place that knows whether the tag was already pushed when the publish
dispatch failed. Both reporters match the open issue by the shared title prefix
(``BLOCKED``), so whichever failure comes second refreshes the first one's issue.

Exit codes: 0 ok; 1 the step's own failure; 2 bad usage.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_forge import ForgeError, GhForge

BLOCKED = "Automated release blocked"
# The title the tag job's own reporter files when the klt-*-native pin is not
# published. Kept here so a bump failure refreshes that tracker, not a stray one.
NATIVE_TITLE = f"{BLOCKED}: klt-*-native pin not published"
# Job display names in release.yml (tests/test_release_ci.py keeps them in sync).
JOB_KINDS = {
    "Compute the version bump (at most once per release interval)": "bump",
    "Publish the bump through fleet-publish (never a direct push)": "publish-bump",
}
GUIDANCE = {
    "bump": (
        "Nothing was published and no version file changed. Fix the cause above "
        "(an unreadable history or a bad `RELEASE_MIN_INTERVAL` repository "
        "variable fails here on purpose rather than bumping blindly), then "
        "re-run the failed job; the next push to `src/**` and the hourly "
        "schedule also re-evaluate the gate. See RELEASING.md, "
        '"When the automated release fails".'
    ),
    "publish-bump": (
        "The fleet publisher did not commit the bump; its refusal code and "
        "request id are in the diagnostic above and the job summary. Re-run the "
        "failed job: it re-checks the gate on the current tip, then either "
        "publishes or stops because the bump already landed. Do not push a "
        "version bump by hand (there is no fallback by design). See "
        'RELEASING.md, "When the automated release fails".'
    ),
    "release": "Fix the cause above, then re-run the Release workflow.",
}

_FAILED_JOB = {"failure", "timed_out"}
_FAILED_STEP = {"failure", "timed_out", "cancelled"}
_TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T[\d:.]+Z ?")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")


def _line(text: str) -> str:
    return " ".join(str(text).split())


def _annotate(level: str, message: str) -> None:
    print(f"::{level}::{_line(message)}", flush=True)


# --- report-failure --------------------------------------------------------


def extract_diagnostic(log: str, *, tail: int = 40, limit: int = 6000) -> str:
    """The failing step's last output plus the first error annotations of a job log.

    Workflow logs are timestamped, may carry terminal escapes, and put each
    step's command text between ``##[group]`` and ``##[endgroup]``; the real
    error is the output just before the first ``##[error]`` line.
    """
    lines: list[str] = []
    in_group = False
    for raw in log.lstrip("﻿").splitlines():
        text = _TIMESTAMP_RE.sub("", _ANSI_RE.sub("", raw)).rstrip()
        if text.startswith("##[group]"):
            in_group = True
        elif text.startswith("##[endgroup]"):
            in_group = False
        elif not in_group:
            lines.append(text)
    first = next((i for i, t in enumerate(lines) if t.startswith("##[error]")), None)
    if first is None:
        picked = lines[-tail:]
    else:
        errors = [t for t in lines[first:] if t.startswith("##[error]")][:10]
        picked = lines[max(0, first - tail) : first] + errors
    text = "\n".join(t.replace("##[error]", "error: ", 1) for t in picked)
    return text[-limit:].replace("```", "'''").strip()


def _first_failed(forge, run_id: str) -> tuple[dict, dict] | None:
    jobs = [j for j in forge.run_jobs(run_id) if j.get("conclusion") in _FAILED_JOB]
    if not jobs:
        return None
    steps = jobs[0].get("steps") or []
    step = next((s for s in steps if s.get("conclusion") in _FAILED_STEP), {})
    return jobs[0], step


def _diagnostic(forge, job: dict) -> str:
    try:
        text = extract_diagnostic(forge.job_log(job["id"]))
    except (ForgeError, KeyError) as exc:
        return f"(the job log could not be read: {exc})"
    return text or "(the job log held no error output)"


def render_issue(
    *, job_name: str, step: str, run_url: str, job_url: str, diagnostic: str
) -> tuple[str, str]:
    """The (title, body) of the tracker for one failed job."""
    kind = JOB_KINDS.get(job_name, "release")
    title = f'{BLOCKED}: "{step}" failed'
    body = (
        f"The release workflow stopped in the `{job_name}` job.\n\n"
        f"- **Failed step:** {step}\n"
        f"- **Run:** {run_url}\n"
        f"- **Job:** {job_url}\n\n"
        f"```\n{diagnostic}\n```\n\n"
        f"{GUIDANCE[kind]}\n\n"
        "This issue is refreshed in place by the next failure, not re-filed. "
        "Close it once the release has gone out."
    )
    return title, body


def upsert_issue(forge, title: str, body: str) -> tuple[int, str]:
    """Refresh the one open tracker (native-pin tracker first), or create it."""
    open_trackers = [
        i for i in forge.open_issues() if str(i.get("title", "")).startswith(BLOCKED)
    ]
    open_trackers.sort(key=lambda i: (i["title"] != NATIVE_TITLE, i["number"]))
    if open_trackers:
        number = open_trackers[0]["number"]
        forge.update_issue(number, title, body)
        return number, "updated"
    return forge.create_issue(title, body)["number"], "created"


def report_failure(forge, *, run_id: str, run_url: str) -> tuple[int, str]:
    """File or refresh the tracking issue for the failed run's first failed step."""
    job: dict = {"name": "unknown", "html_url": run_url}
    step: dict = {}
    diagnostic = "(the failed job could not be identified from the run)"
    try:
        found = _first_failed(forge, run_id)
    except ForgeError as exc:
        diagnostic = f"(the run's jobs could not be read: {exc})"
        found = None
    if found:
        job, step = found
        diagnostic = _diagnostic(forge, job)
    title, body = render_issue(
        job_name=job.get("name", "unknown"),
        step=step.get("name", "unknown"),
        run_url=run_url,
        job_url=job.get("html_url", run_url),
        diagnostic=diagnostic,
    )
    return upsert_issue(forge, title, body)


def cmd_report_failure(args, forge) -> int:
    run_url = (
        args.run_url or f"https://github.com/{args.repo}/actions/runs/{args.run_id}"
    )
    try:
        number, action = report_failure(forge, run_id=args.run_id, run_url=run_url)
    except ForgeError as exc:
        _annotate(
            "error", f"Could not file or refresh the blocked-release issue: {exc}"
        )
        return 1
    print(f"{action.capitalize()} issue #{number} for run {args.run_id}.", flush=True)
    return 0


# --- CLI -------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    rep = sub.add_parser("report-failure", help="file/refresh the blocked issue")
    rep.add_argument("--repo", required=True)
    rep.add_argument("--run-id", required=True)
    rep.add_argument("--run-url", default="")
    rep.set_defaults(handler=cmd_report_failure)
    return parser


def main(
    argv: list[str] | None = None,
    forge_factory: Callable[[str], object] = GhForge,
) -> int:
    args = _parser().parse_args(argv)
    return args.handler(args, forge_factory(args.repo))


if __name__ == "__main__":
    sys.exit(main())
