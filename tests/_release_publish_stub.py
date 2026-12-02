"""Execution harness for the ``klt verify`` rolling-release publish step
tests (issue #8580).

``publish()`` extracts the step's ``run:`` body from ``action.yml`` and runs
it under the shell GitHub picks for ``shell: bash``, with a stub ``gh`` on
``PATH`` that models the release API over a directory -- the same technique
as ``test_kb_drift_canary_pipefail.py``, so the orchestration and the notes
the step writes are observed rather than inferred from the YAML text.

The workspace is deliberately a *reused* output directory: it already holds
a previous run's valid ``render.json``, clean ``drc.json`` and
``overview.png``, which is how a stale image would sneak into a release.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ACTION = REPO_ROOT / "action.yml"

STEP_NAME = "Publish layout overview to rolling release"

#: How GitHub invokes a composite step that declares ``shell: bash``.
SHELL = ["bash", "--noprofile", "--norc", "-eo", "pipefail"]

LAYOUT = "layout/chip.gds"
OUTPUT_DIR = "klt-action-output"
TAG = "layout-latest"
REPO = "chip-owner/chip"
URL = f"https://github.com/{REPO}/releases/download/{TAG}/overview.png"
UPLOAD = f"release upload {TAG} {OUTPUT_DIR}/renders/overview.png --clobber"
PNG = b"\x89PNG\r\n\x1a\n<this run's render>"
STALE_PNG = b"previous run's render"
COMMITTED = b"\x00\x06\x00\x02committed layout bytes"
MODIFIED = b"\x00\x06\x00\x02modified layout bytes"

#: The stub models GitHub's release API inside ``GH_STUB_DIR``: ``state``
#: existing means "the release exists", ``assets/`` is its asset list and
#: ``notes`` is the last notes it was given. ``GH_STUB_RACE`` makes ``create``
#: lose to a peer that created the release first; ``GH_STUB_FAIL_CREATE`` /
#: ``GH_STUB_FAIL_UPLOAD`` are 403s (a token without ``contents: write``).
GH_STUB = r"""#!/usr/bin/env bash
set -uo pipefail
printf '%s\n' "$*" >>"$GH_STUB_DIR/log"
sub="$1 $2"; shift 2; arg1="$1"; arg2="$2"; notes=""
while [[ $# -gt 0 ]]; do [[ "$1" == "--notes-file" ]] && notes="$2"; shift; done
forbid() { echo "HTTP 403: Resource not accessible by integration" >&2; exit 1; }
case "$sub" in
  "release view") [[ -f "$GH_STUB_DIR/state" ]] && exit 0; exit 1 ;;
  "release create")
    [[ -n "${GH_STUB_FAIL_CREATE:-}" ]] && forbid
    : >"$GH_STUB_DIR/state"
    [[ -n "${GH_STUB_RACE:-}" ]] && { echo "HTTP 422: tag exists" >&2; exit 1; } ;;
  "release upload")
    [[ -n "${GH_STUB_FAIL_UPLOAD:-}" ]] && forbid
    cp "$arg2" "$GH_STUB_DIR/assets/$(basename "$arg2")" ;;
  "release edit") ;;
  *) echo "stub gh: unexpected '$sub'" >&2; exit 99 ;;
esac
[[ -n "$notes" ]] && cp "$notes" "$GH_STUB_DIR/notes"
exit 0
"""

RENDERED = {"overview": f"{OUTPUT_DIR}/renders/overview.png", "file": LAYOUT}
CLEAN = {"status": "clean", "violation_count": 0, "deck": "gf180mcu"}
_GIT_ID = ["-c", "user.name=t", "-c", "user.email=t@invalid"]


@dataclass
class Published:
    """What one execution of the step did."""

    code: int
    sha: str
    out: str
    err: str
    #: Every ``gh`` invocation, with ``--repo <repo>`` elided.
    calls: list[str]
    assets: list[str]
    notes: str
    summary: str


def _run_block(step: str) -> str:
    """The dedented body of the step's ``run: |`` block -- shell text only,
    exactly as the runner hands it to bash."""
    match = re.search(r"(?m)^      run: \|\n((?:        .*\n?|\n)*)", step)
    assert match is not None, f"the {STEP_NAME} step has no `run: |` block"
    return "".join(
        line[8:] if line.strip() else "\n"
        for line in match.group(1).splitlines(keepends=True)
    )


def step_body() -> str:
    lines = ACTION.read_text().splitlines()
    start = next(
        i for i, line in enumerate(lines) if line.strip() == f"- name: {STEP_NAME}"
    )
    end = next(
        i for i in range(start + 1, len(lines)) if re.match(r"^    - ", lines[i])
    )
    return _run_block("      " + "\n".join(lines[start:end]))


def _commit_layout_fixture(work: Path, *, track: bool, representation: str) -> str:
    """Set up the checkout and return the commit used for layout attribution."""
    layout = work / LAYOUT
    layout.parent.mkdir(parents=True)
    layout.write_bytes(COMMITTED)
    (work / "README.md").write_text("placeholder\n")

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", work, *_GIT_ID, *args], text=True
        ).strip()

    git("init", "-q")
    if representation == "lfs":
        oid = hashlib.sha256(COMMITTED).hexdigest()
        layout.write_text(
            "version https://git-lfs.github.com/spec/v1\n"
            f"oid sha256:{oid}\nsize {len(COMMITTED)}\n"
        )
    elif representation == "symlink":
        target = layout.with_suffix(".tracked")
        layout.rename(target)
        layout.symlink_to(target.name)
        git("add", str(target.relative_to(work)))
    git("add", LAYOUT if track else "README.md")
    git("commit", "-qm", "base")
    if representation == "lfs":
        layout.write_bytes(COMMITTED)
    return git("rev-parse", "HEAD")


def publish(
    tmp_path: Path,
    *,
    verbs: str = "drc,render",
    render: object = RENDERED,
    drc: object = CLEAN,
    track: bool = True,
    representation: str = "file",
    tag: str = TAG,
    modify: bool = False,
    change_after_verbs: bool = False,
    producer_digest: bool = True,
    fork_pr: str = "false",
    event: str = "push",
    release_exists: bool = False,
    **stub_flags: str,
) -> Published:
    """Run the step's body in a reused output directory under a fresh
    checkout.

    ``render`` / ``drc`` are what this run's verbs wrote over the previous
    run's files: a dict is serialised, ``""`` leaves the file empty (what a
    failed verb leaves behind), ``None`` leaves the stale file in place.
    ``track`` commits the layout; ``modify`` edits it after committing.
    """
    work, stub = tmp_path / "work", tmp_path / "stub"
    out = work / OUTPUT_DIR / "renders"
    out.mkdir(parents=True)
    (out / "overview.png").write_bytes(PNG)
    for name, payload in (("render", render), ("drc", drc)):
        if payload is not None:
            text = payload if isinstance(payload, str) else json.dumps(payload)
            (out.parent / f"{name}.json").write_text(text)
    sha = _commit_layout_fixture(work, track=track, representation=representation)
    if modify:
        (work / LAYOUT).write_bytes(MODIFIED)

    measured = hashlib.sha256((work / LAYOUT).read_bytes()).hexdigest()
    if change_after_verbs:
        (work / LAYOUT).write_bytes(MODIFIED)

    (stub / "assets").mkdir(parents=True)
    (stub / "assets" / "overview.png").write_bytes(STALE_PNG)
    if release_exists:
        (stub / "state").touch()
    (tmp_path / "bin").mkdir()
    gh = tmp_path / "bin" / "gh"
    gh.write_text(GH_STUB)
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    script = tmp_path / "step.sh"
    script.write_text(step_body())
    env = {
        **os.environ,
        "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}",
        "GH_TOKEN": "stub-token",
        "TAG": tag,
        "LAYOUT_SHA256": measured if producer_digest else "",
        "RENDER_EXIT_CODE": "0",
        "DRC_REPORT_CURRENT": "true",
        "REPO": REPO,
        "SHA": sha,
        "EVENT_NAME": event,
        "FORK_PR": fork_pr,
        "SERVER_URL": "https://github.com",
        "RUN_URL": f"https://github.com/{REPO}/actions/runs/1",
        "LAYOUT": LAYOUT,
        "VERBS": verbs,
        "OUTPUT_DIR": OUTPUT_DIR,
        "GITHUB_STEP_SUMMARY": str(work / "summary.md"),
        "GH_STUB_DIR": str(stub),
        **{f"GH_STUB_{k.upper()}": v for k, v in stub_flags.items()},
    }
    proc = subprocess.run(
        [*SHELL, str(script)],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )

    def read(path: Path) -> str:
        return path.read_text() if path.exists() else ""

    return Published(
        code=proc.returncode,
        sha=sha,
        out=proc.stdout,
        err=proc.stderr,
        calls=[re.sub(r" --repo \S+", "", c) for c in read(stub / "log").splitlines()],
        assets=sorted(p.name for p in (stub / "assets").iterdir()),
        notes=read(stub / "notes"),
        summary=read(work / "summary.md"),
    )


def drc_line(notes: str) -> str:
    return next(line for line in notes.splitlines() if line.startswith("- **DRC:**"))


def asset(tmp_path: Path) -> bytes:
    """What the release's ``overview.png`` asset holds after the run."""
    return (tmp_path / "stub" / "assets" / "overview.png").read_bytes()
