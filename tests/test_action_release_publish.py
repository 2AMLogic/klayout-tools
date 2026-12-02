"""The opt-in rolling-release publish of the ``klt verify`` composite action
(issue #8580): ``publish-release-tag`` (empty = off) makes the ``render``
verb's ``overview.png`` the ``overview.png`` asset of one fixed-tag release
in the calling repo, replaced in place on every run, with notes naming the
commit, the layout path, the layout's SHA-256 and the DRC verdict.

Two signals are deliberately *not* trusted, and both are pinned here:

* **The verdict comes from ``drc.json``, never the action's aggregate
  ``status``** (``overall-status`` is ``1`` whenever *any* verb failed, DRC
  clean or not); ``drc`` absent from ``verbs`` reads "not run", never clean.
* **The image comes from this run's ``render.json``, never from
  ``overview.png`` merely existing.** ``klt render`` writes its error
  envelope to stderr and nothing to stdout, so a failed render leaves
  ``render.json`` empty and the previous run's PNG on disk.

The manifest is checked as plain text through one findings function with
mutation controls (as ``test_action_upload_retry.py`` does); the step's
behaviour is *executed* under GitHub's ``shell: bash`` invocation with a
stub ``gh`` (``_release_publish_stub.py``).
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

from _release_publish_stub import (
    ACTION,
    CLEAN,
    COMMITTED,
    LAYOUT,
    MODIFIED,
    OUTPUT_DIR,
    PNG,
    STALE_PNG,
    TAG,
    UPLOAD,
    URL,
    asset,
    drc_line,
    publish,
)
from test_action_upload_retry import _runs_steps, _scalar

INPUT = "publish-release-tag"
STEP_ID = "publish-release"
STEP_NAME = "Publish layout overview to rolling release"
EVALUATE = "Evaluate klt results"
#: Run after any earlier failure (a violating run still publishes), never
#: once the job is cancelled, and only when the caller opted in.
GATE = (
    "always() && !cancelled() && steps.run-verbs.outcome == 'success' "
    f"&& inputs.{INPUT} != ''"
)
TITLE = "Rolling layout overview"
PERMISSION_HINT = "permissions: contents: write"


# --------------------------------------------------------------------------
# Plain-text manifest readers
# --------------------------------------------------------------------------


def _mapping(block: str, key: str) -> dict[str, str]:
    """The step-level ``key:`` mapping (``env:``) as ``{name: value}``."""
    match = re.search(rf"(?m)^      {key}:\n((?:        .*\n?|\n)*)", block)
    if match is None:
        return {}
    entries: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if line.startswith("        "):
            name, _, value = line.strip().partition(":")
            entries[name] = value.strip()
    return entries


def _run_block(step: str) -> str:
    """The step's ``run: |`` body -- shell text only, empty for a ``uses:``
    step, so a comment above ``run:`` mentioning ``gh release`` can neither
    satisfy nor trip an assertion about the commands."""
    match = re.search(r"(?m)^      run: \|\n((?:        .*\n?|\n)*)", step)
    if match is None:
        return ""
    return "".join(
        line[8:] if line.strip() else "\n"
        for line in match.group(1).splitlines(keepends=True)
    )


def _input_default(text: str, name: str) -> str | None:
    section = re.split(r"(?m)^inputs:\n", text, maxsplit=1)[1]
    section = re.split(r"(?m)^outputs:\n", section, maxsplit=1)[0]
    for block in re.split(r"(?m)^  (?=[a-z][a-z0-9-]*:$)", section)[1:]:
        if block.split(":", 1)[0] == name:
            match = re.search(r"(?m)^    default: (.*)$", block)
            return None if match is None else match.group(1)
    return None


# --------------------------------------------------------------------------
# The contract
# --------------------------------------------------------------------------


def release_publish_findings(text: str) -> list[str]:
    """Every way an action manifest departs from the publish contract."""
    steps = _runs_steps(text)
    names = [(_scalar(step, "name") or "") for step in steps]
    findings: list[str] = []

    default = _input_default(text, INPUT)
    if default != '""':
        findings.append(
            f'input `{INPUT}`: `default:` must be `""` (off), found {default}'
        )

    publishers = [
        name
        for name, step in zip(names, steps, strict=True)
        if "gh release" in _run_block(step)
    ]
    if publishers != [STEP_NAME]:
        findings.append(
            f"`gh release` must appear in exactly the `{STEP_NAME}` step's run "
            f"block, found in {publishers}"
        )
    if STEP_NAME not in names:
        return findings + [f"{STEP_NAME}: step not found"]
    where = names.index(STEP_NAME)
    return findings + _step_findings(steps[where], names, where)


def _step_findings(step: str, names: list[str], where: int) -> list[str]:
    """The publish step's own clauses: its id, gate and shell, no swallowed
    failure, the token it is handed, and its place before ``Evaluate``."""
    scalars = {"id": STEP_ID, "if": GATE, "shell": "bash"}
    findings = [
        f"{STEP_NAME}: `{key}:` must be exactly `{value}`"
        for key, value in scalars.items()
        if _scalar(step, key) != value
    ]
    if _scalar(step, "continue-on-error") is not None:
        findings.append(f"{STEP_NAME}: must not carry `continue-on-error`")
    env = _mapping(step, "env")
    for name, value in (
        ("LAYOUT_SHA256", "${{ steps.run-verbs.outputs.layout-sha256 }}"),
        ("GH_TOKEN", "${{ github.token }}"),
        ("VERBS", "${{ inputs.verbs }}"),
    ):
        if env.get(name) != value:
            findings.append(f"{STEP_NAME}: env must set `{name}: {value}`")
    if EVALUATE not in names or where > names.index(EVALUATE):
        findings.append(f"{STEP_NAME}: must run before `{EVALUATE}`")
    return findings


def _action_text() -> str:
    return ACTION.read_text()


def test_action_yml_follows_the_release_publish_contract() -> None:
    findings = release_publish_findings(_action_text())
    assert not findings, "action.yml broke the publish contract:\n" + "\n".join(
        findings
    )


# --------------------------------------------------------------------------
# Negative controls: each clause catches the mutation it forbids
# --------------------------------------------------------------------------


def _findings(old: str, new: str) -> list[str]:
    """Findings for the manifest with its one ``old`` rewritten to ``new``."""
    text = _action_text()
    assert text.count(old) == 1, f"expected exactly one {old!r} to rewrite"
    return release_publish_findings(text.replace(old, new))


@pytest.mark.parametrize(
    ("new", "expected"),
    [
        # The rejected default: publishing on every run of every caller.
        ("      if: always()\n", "`if:` must be exactly"),
        (
            "      if: always() && inputs.publish-release-tag != ''\n",
            "`if:` must be exactly",
        ),
        (
            f"      if: always() && !cancelled() && inputs.{INPUT} != ''\n",
            "`if:` must be exactly",
        ),
        # A swallowed failure leaves a README pointing at a stale image with
        # no red step to say so.
        (f"      if: {GATE}\n      continue-on-error: true\n", "must not carry"),
    ],
)
def test_a_gate_that_publishes_too_often_or_too_quietly_is_flagged(
    new: str, expected: str
) -> None:
    assert any(expected in f for f in _findings(f"      if: {GATE}\n", new))


def test_an_input_defaulting_on_is_flagged() -> None:
    off = 'github-action.md.\n    required: false\n    default: ""\n'
    on = off.replace('default: ""', 'default: "layout-latest"')
    assert any("`default:` must be" in f for f in _findings(off, on))


@pytest.mark.parametrize(
    ("clause", "expected"),
    [
        (f"      id: {STEP_ID}\n", "`id:` must be exactly"),
        ("      shell: bash\n", "`shell:` must be exactly"),
        ("        GH_TOKEN: ${{ github.token }}\n", "env must set `GH_TOKEN"),
        ("        VERBS: ${{ inputs.verbs }}\n", "env must set `VERBS"),
    ],
)
def test_a_missing_step_clause_is_flagged(clause: str, expected: str) -> None:
    """Each step-level clause, dropped from the publish step alone (the
    same lines recur in other steps, so the step block is mutated by itself)."""
    names = [(_scalar(step, "name") or "") for step in _runs_steps(_action_text())]
    step = _runs_steps(_action_text())[names.index(STEP_NAME)]
    assert step.count(clause) == 1
    findings = _step_findings(step.replace(clause, ""), names, names.index(STEP_NAME))
    assert any(expected in f for f in findings), findings


def test_gh_release_outside_the_publish_step_is_flagged() -> None:
    installed = (
        '        echo "klt installed: $(klt --version 2>/dev/null || echo unknown)"\n'
    )
    leaked = installed + "        gh release list >/dev/null\n"
    assert any("must appear in exactly" in f for f in _findings(installed, leaked))


def test_a_publish_after_evaluate_is_flagged() -> None:
    """``Evaluate`` must stay last: its exit is the action's, and the publish
    must get its chance to run before it."""
    text = _action_text()
    start = text.index(f"    - name: {STEP_NAME}\n")
    end = text.index(f"    - name: {EVALUATE}\n")
    publish_block, evaluate = text[start:end], text[end:]
    swapped = (
        text[:start]
        + evaluate.rstrip("\n")
        + "\n\n"
        + publish_block.rstrip("\n")
        + "\n"
    )
    assert any("must run before" in f for f in release_publish_findings(swapped))


# --------------------------------------------------------------------------
# Executing the step
# --------------------------------------------------------------------------


def test_first_run_creates_the_release_and_publishes_the_notes(tmp_path: Path) -> None:
    run = publish(tmp_path)
    assert run.code == 0, run.err
    assert run.calls == [
        f"release view {TAG}",
        f"release create {TAG} --target {run.sha} --title {TITLE} "
        f"--notes-file {OUTPUT_DIR}/release-notes.md --latest=false",
        UPLOAD,
        f"release edit {TAG} --notes-file {OUTPUT_DIR}/release-notes.md",
    ]
    assert run.assets == ["overview.png"] and asset(tmp_path) == PNG
    assert run.summary == (
        f"- Published the layout overview to the rolling release: [{TAG}]({URL})\n"
    )


def test_later_run_replaces_the_asset_instead_of_adding_one(tmp_path: Path) -> None:
    run = publish(tmp_path, release_exists=True)
    assert run.code == 0, run.err
    assert not any(c.startswith("release create") for c in run.calls)
    assert UPLOAD in run.calls
    assert run.assets == ["overview.png"] and asset(tmp_path) == PNG


def test_notes_name_the_commit_the_layout_and_its_digest(tmp_path: Path) -> None:
    run = publish(tmp_path)
    digest = "sha256:" + hashlib.sha256(COMMITTED).hexdigest()
    assert f"![layout overview]({URL})" in run.notes
    assert f"- **Layout:** `{LAYOUT}`" in run.notes
    assert (
        f"- **Commit:** `{run.sha}` (`push`); "
        "the rendered layout matches this commit" in run.notes
    )
    assert f"- **Layout SHA-256:** `{digest}`" in run.notes
    assert drc_line(run.notes) == "- **DRC:** clean (gf180mcu)"
    assert "- **LVS:** not run" in run.notes


def test_violations_come_from_drc_json_and_still_publish(tmp_path: Path) -> None:
    """A violating run publishes (the issue requires it); "Evaluate klt
    results" is what fails the action afterwards."""
    run = publish(tmp_path, drc={**CLEAN, "status": "violations", "violation_count": 5})
    assert run.code == 0, run.err
    assert drc_line(run.notes) == "- **DRC:** **5 violations** (gf180mcu)"


@pytest.mark.parametrize(
    ("requested", "status", "count", "verdict"),
    [
        ("all", "violations", 3, "**3 violations**"),
        ("all,-cup", "violations", 3, "**3 violations**"),
        (
            "density",
            "clean_partial",
            0,
            "partial coverage -- clean on the rules that ran, but some rules that "
            "could have found something did not run",
        ),
        (None, "coverage_unknown", 0, "`coverage_unknown` (violation_count=0)"),
    ],
)
def test_native_drc_verdict_names_the_reported_deck_selection(
    tmp_path: Path, requested: str | None, status: str, count: int, verdict: str
) -> None:
    report = {
        "status": status,
        "violation_count": count,
        "deck": "gf180mcu.drc",
        "native_deck": {"deck_selection": {"requested": requested}},
        "provenance": {
            "input": {"content_hash": "sha256:" + hashlib.sha256(COMMITTED).hexdigest()}
        },
    }
    run = publish(tmp_path, drc=report)
    assert run.code == 0, run.err
    selection = (
        f"`decks={requested}`" if requested is not None else "PDK default selection"
    )
    assert drc_line(run.notes) == f"- **DRC:** {verdict} (gf180mcu.drc), {selection}"


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"verbs": "render"}, "- **DRC:** not run"),
        # An empty drc.json is what a failed `klt drc` leaves behind.
        ({"drc": ""}, "- **DRC:** **failed to run**"),
        # `clean_partial` is "a real result, but not an unconditional pass"
        # and `coverage_unknown` is inconclusive (docs/cli/drc.md).
        (
            {"drc": {**CLEAN, "status": "clean_partial"}},
            "- **DRC:** partial coverage -- clean on the rules that ran, but some "
            "rules that could have found something did not run",
        ),
        (
            {"drc": {**CLEAN, "status": "coverage_unknown"}},
            "- **DRC:** `coverage_unknown` (violation_count=0)",
        ),
    ],
)
def test_only_a_valid_clean_report_reads_clean(
    tmp_path: Path, kwargs: dict[str, object], expected: str
) -> None:
    run = publish(tmp_path, **kwargs)  # type: ignore[arg-type]
    assert run.code == 0, run.err
    assert drc_line(run.notes).startswith(expected)
    assert not drc_line(run.notes).startswith("- **DRC:** clean (")


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        # The auditor's reproduction: the reused output dir still holds the
        # previous run's valid-looking PNG after this run's render failed.
        ({"render": ""}, "render.json"),
        ({"render": {"error": {"command": "render"}}}, "names no `overview`"),
        ({"verbs": "drc", "render": None}, "`render` is not in `verbs`"),
    ],
)
def test_nothing_fresh_to_publish_refuses_and_publishes_nothing(
    tmp_path: Path, kwargs: dict[str, object], message: str
) -> None:
    run = publish(tmp_path, **kwargs)  # type: ignore[arg-type]
    assert run.code != 0
    assert "::error::" in run.err and message in run.err
    assert run.calls == [] and asset(tmp_path) == STALE_PNG


@pytest.mark.parametrize(
    ("kwargs", "wording", "rendered"),
    [
        # The auditor's first control: the commit and the path can name
        # different bytes, so the notes must not claim the commit for them.
        (
            {"modify": True},
            "**the rendered layout differs from this commit**",
            MODIFIED,
        ),
        ({"track": False}, "not tracked at this commit", COMMITTED),
    ],
)
def test_layout_bytes_the_commit_does_not_vouch_for_are_disclosed(
    tmp_path: Path, kwargs: dict[str, object], wording: str, rendered: bytes
) -> None:
    run = publish(tmp_path, **kwargs)  # type: ignore[arg-type]
    assert run.code == 0, run.err
    assert wording in run.notes and "matches this commit" not in run.notes
    assert "sha256:" + hashlib.sha256(rendered).hexdigest() in run.notes


@pytest.mark.parametrize("representation", ["lfs", "symlink"])
def test_commit_identifies_rendered_content_through_git_representation(
    tmp_path, representation
):
    run = publish(tmp_path, representation=representation)
    assert run.code == 0, run.err
    assert "the rendered layout matches this commit" in run.notes
    assert hashlib.sha256(COMMITTED).hexdigest() in run.notes


def test_tag_is_encoded_in_both_asset_links(tmp_path):
    run = publish(tmp_path, tag="layout#latest")
    assert run.code == 0, run.err
    url = URL.replace(TAG, "layout%23latest")
    assert f"![layout overview]({url})" in run.notes
    assert f"[layout#latest]({url})" in run.summary


def test_replacing_the_layout_after_the_verbs_preserves_the_rendered_digest(
    tmp_path: Path,
) -> None:
    run = publish(tmp_path, change_after_verbs=True)
    assert run.code == 0, run.err
    assert hashlib.sha256(COMMITTED).hexdigest() in run.notes
    assert hashlib.sha256(MODIFIED).hexdigest() not in run.notes
    assert "the rendered layout matches this commit" in run.notes


def test_stale_outputs_without_a_producer_digest_cannot_publish(tmp_path: Path) -> None:
    run = publish(tmp_path, producer_digest=False)
    assert run.code != 0 and "stable layout SHA-256" in run.err
    assert run.calls == [] and asset(tmp_path) == STALE_PNG


def test_a_drc_verdict_for_another_layout_cannot_publish(tmp_path: Path) -> None:
    other = {
        "input": {"content_hash": "sha256:" + hashlib.sha256(MODIFIED).hexdigest()}
    }
    run = publish(tmp_path, drc={**CLEAN, "provenance": other})
    assert run.code != 0 and "different layout bytes" in run.err
    assert run.calls == [] and asset(tmp_path) == STALE_PNG


def test_a_pull_request_names_its_merge_commit(tmp_path: Path) -> None:
    run = publish(tmp_path, event="pull_request")
    assert (
        "(`pull_request`, the merge commit); the rendered layout matches" in run.notes
    )


def test_a_fork_pull_request_skips_with_a_notice(tmp_path: Path) -> None:
    run = publish(tmp_path, fork_pr="true", event="pull_request")
    assert run.code == 0, run.err
    assert "::notice::" in run.out and "read-only GITHUB_TOKEN" in run.out
    assert run.calls == [] and asset(tmp_path) == STALE_PNG


@pytest.mark.parametrize(
    ("kwargs", "never_called"),
    [
        ({"fail_create": "1"}, "release upload"),
        ({"release_exists": True, "fail_upload": "1"}, "release edit"),
    ],
)
def test_a_permission_failure_fails_the_step_and_names_the_fix(
    tmp_path: Path, kwargs: dict[str, object], never_called: str
) -> None:
    run = publish(tmp_path, **kwargs)  # type: ignore[arg-type]
    assert run.code != 0 and PERMISSION_HINT in run.err
    assert not any(c.startswith(never_called) for c in run.calls)


def test_losing_the_create_race_still_replaces_in_place(tmp_path: Path) -> None:
    """Two first runs at once: the peer that created the release must not
    turn this one red -- last writer wins."""
    run = publish(tmp_path, race="1")
    assert run.code == 0, run.err
    assert [c.split(" ")[1] for c in run.calls] == [
        "view",
        "create",
        "view",
        "upload",
        "edit",
    ]
    assert asset(tmp_path) == PNG
