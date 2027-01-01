"""Static regression tests for the artifact-upload retry in `action.yml`
(issues #7678 and #8147).

Both `actions/upload-artifact@v7` steps of the `klt verify` composite action
used to make a single, unretried upload attempt. When GitHub's artifact
service transiently reset the connection (``Failed to CreateArtifact: Unable
to make request: ECONNRESET``) the upload step failed, which failed the whole
composite step -- so the caller's follow-on steps were skipped even though
every `klt` verb had already run. That happened twice in six days in this
repo's own ``klt verify Action smoke test`` job.

The fix is a bounded single retry per upload: the initial attempt carries
``continue-on-error: true``, and a backoff step plus a retry step, both gated
on ``always() && !cancelled() && steps.<id>.outcome == 'failure'``, run only
when the initial attempt failed. The retry deliberately does NOT carry
``continue-on-error``, so a persistent artifact-delivery failure still fails
the action instead of silently dropping the artifacts a downstream consumer
expects.

The manifest is read as plain text, the way ``test_ci_pdk_provisioning.py``
reads the PDK action (the dev extra has no YAML library, and none is needed
here). Every check goes through one pure function, ``upload_retry_findings``,
so each clause of the contract is also shown to catch the exact mutation it
forbids: a pin that cannot fail is not a pin.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent
ACTION = REPO_ROOT / "action.yml"

UPLOAD_ACTION = "actions/upload-artifact@v7"

#: The gate both the backoff and the retry step carry: run after any earlier
#: failure, never once the workflow has been cancelled, and only when the
#: initial attempt actually failed. It reads ``outcome``, not ``conclusion``
#: -- ``continue-on-error: true`` rewrites the conclusion to success.
RETRY_GATE = "always() && !cancelled() && steps.{id}.outcome == 'failure'"

BACKOFF_SECONDS = 5


@dataclass(frozen=True)
class UploadGroup:
    """One artifact upload: the initial step's name and id, plus the names
    the backoff and retry steps carry."""

    name: str
    id: str
    backoff_name: str
    retry_name: str


UPLOAD_GROUPS = (
    UploadGroup(
        name="Upload klt JSON outputs",
        id="upload-json",
        backoff_name="Back off before retrying klt JSON outputs upload",
        retry_name="Retry uploading klt JSON outputs",
    ),
    UploadGroup(
        name="Upload klt render PNGs",
        id="upload-renders",
        backoff_name="Back off before retrying klt render PNGs upload",
        retry_name="Retry uploading klt render PNGs",
    ),
)


# --------------------------------------------------------------------------
# Plain-text manifest readers
# --------------------------------------------------------------------------


def _runs_steps(text: str) -> list[str]:
    """Every entry under ``runs.steps`` as its own text block, with the
    leading ``- `` folded onto the key column so every step key sits at six
    spaces."""
    runs = re.split(r"(?m)^runs:\n", text, maxsplit=1)
    assert len(runs) == 2, "action.yml has no top-level `runs:` mapping"
    blocks = re.split(r"(?m)^    - ", runs[1])[1:]
    return ["      " + block.rstrip() for block in blocks]


def _scalar(block: str, key: str) -> str | None:
    """The step-level ``key: value`` line, or None when the step lacks it."""
    match = re.search(rf"^      {re.escape(key)}:(.*)$", block, re.MULTILINE)
    return None if match is None else match.group(1).strip()


def _with_inputs(block: str) -> dict[str, str]:
    """The step's ``with:`` mapping as ``{key: value}``, a block-scalar value
    (``path: |``) folded onto one line so two mappings compare equal however
    the value was laid out."""
    match = re.search(r"(?m)^      with:\n((?:        .*\n?|\n)*)", block)
    if match is None:
        return {}
    inputs: dict[str, str] = {}
    key: str | None = None
    for line in match.group(1).splitlines():
        if not line.strip():
            continue
        if line.startswith("          "):
            if key is not None:
                inputs[key] = f"{inputs[key]} {line.strip()}".strip()
        else:
            key, _, value = line.strip().partition(":")
            inputs[key] = value.strip()
    return inputs


# --------------------------------------------------------------------------
# The contract
# --------------------------------------------------------------------------


def _initial_findings(initial: str, group: UploadGroup) -> list[str]:
    findings = []
    if _scalar(initial, "uses") != UPLOAD_ACTION:
        findings.append(f"{group.name}: does not use {UPLOAD_ACTION}")
    if _scalar(initial, "id") != group.id:
        findings.append(
            f"{group.name}: missing `id: {group.id}` -- the retry gate reads "
            f"steps.{group.id}.outcome"
        )
    if _scalar(initial, "continue-on-error") != "true":
        findings.append(
            f"{group.name}: missing `continue-on-error: true` -- the first "
            "transient failure must not abort the action before the retry"
        )
    return findings


def _backoff_findings(backoff: str, group: UploadGroup) -> list[str]:
    gate = RETRY_GATE.format(id=group.id)
    findings = []
    if _scalar(backoff, "name") != group.backoff_name:
        findings.append(f"{group.name}: no backoff step directly after it")
    if _scalar(backoff, "if") != gate:
        findings.append(f"{group.backoff_name}: `if:` must be exactly `{gate}`")
    if _scalar(backoff, "run") != f"sleep {BACKOFF_SECONDS}":
        findings.append(
            f"{group.backoff_name}: `run:` must be `sleep {BACKOFF_SECONDS}`"
        )
    return findings


def _retry_findings(retry: str, initial: str, group: UploadGroup) -> list[str]:
    gate = RETRY_GATE.format(id=group.id)
    findings = []
    if _scalar(retry, "name") != group.retry_name:
        findings.append(f"{group.name}: no retry step after its backoff step")
    if _scalar(retry, "uses") != UPLOAD_ACTION:
        findings.append(f"{group.retry_name}: does not use {UPLOAD_ACTION}")
    if _scalar(retry, "if") != gate:
        findings.append(f"{group.retry_name}: `if:` must be exactly `{gate}`")
    if _scalar(retry, "continue-on-error") is not None:
        findings.append(
            f"{group.retry_name}: must not carry `continue-on-error` -- a "
            "persistent artifact-delivery failure has to fail the action"
        )
    if _with_inputs(retry) != {**_with_inputs(initial), "overwrite": "true"}:
        findings.append(
            f"{group.retry_name}: `with:` must repeat the initial upload's "
            "inputs exactly, plus `overwrite: true`"
        )
    return findings


def _group_findings(
    steps: list[str], names: list[str], group: UploadGroup
) -> list[str]:
    if group.name not in names:
        return [f"{group.name}: step not found"]
    where = names.index(group.name)
    trailing = steps[where + 1 : where + 3]
    backoff = trailing[0] if len(trailing) > 0 else ""
    retry = trailing[1] if len(trailing) > 1 else ""
    return [
        *_initial_findings(steps[where], group),
        *_backoff_findings(backoff, group),
        *_retry_findings(retry, steps[where], group),
    ]


def _upload_count_findings(steps: list[str]) -> list[str]:
    """Exactly one initial attempt and one retry per group: a third attempt,
    or a new upload without its retry pair, is caught here rather than
    slipping past the per-group checks."""
    uploads = [step for step in steps if _scalar(step, "uses") == UPLOAD_ACTION]
    expected = 2 * len(UPLOAD_GROUPS)
    if len(uploads) != expected:
        return [
            f"expected exactly {expected} {UPLOAD_ACTION} steps (one initial "
            f"attempt + one retry per upload), found {len(uploads)}"
        ]
    return []


def upload_retry_findings(text: str) -> list[str]:
    """Every way an action manifest departs from the upload-retry contract."""
    steps = _runs_steps(text)
    names = [(_scalar(step, "name") or "") for step in steps]
    findings: list[str] = []
    for group in UPLOAD_GROUPS:
        findings += _group_findings(steps, names, group)
    return findings + _upload_count_findings(steps)


# --------------------------------------------------------------------------
# The committed manifest
# --------------------------------------------------------------------------


def _action_text() -> str:
    return ACTION.read_text()


def test_action_yml_upload_steps_follow_the_retry_contract() -> None:
    findings = upload_retry_findings(_action_text())
    assert not findings, "action.yml broke the upload-retry contract:\n" + "\n".join(
        findings
    )


def test_evaluate_step_still_closes_the_action() -> None:
    """The retries sit between the uploads and ``Evaluate klt results``; the
    evaluate step keeps its id, its ``always()`` gate, and its final position
    (its ``status`` output is what the caller's follow-on steps read)."""
    last = _runs_steps(_action_text())[-1]
    assert _scalar(last, "name") == "Evaluate klt results"
    assert _scalar(last, "id") == "evaluate"
    assert _scalar(last, "if") == "always()"


def test_action_adds_no_retry_configuration_input() -> None:
    """The retry is bounded, not a knob: no input may expose it."""
    text = _action_text()
    inputs = re.split(r"(?m)^inputs:\n", text, maxsplit=1)[1]
    inputs = re.split(r"(?m)^outputs:\n", inputs, maxsplit=1)[0]
    keys = re.findall(r"(?m)^  ([a-z][a-z0-9-]*):$", inputs)
    assert keys, "no inputs parsed from action.yml"
    knobs = [key for key in keys if re.search(r"retry|attempt|backoff|upload", key)]
    assert not knobs, f"action.yml grew a retry/upload knob: {knobs}"


# --------------------------------------------------------------------------
# Negative controls: each clause catches the mutation it forbids
# --------------------------------------------------------------------------

_JSON_INITIAL = (
    "      continue-on-error: true\n"
    "      uses: actions/upload-artifact@v7\n"
    "      with:\n"
    "        name: ${{ inputs.json-artifact-name }}\n"
)
_JSON_GATE = (
    "      if: always() && !cancelled() && steps.upload-json.outcome == 'failure'\n"
    "      uses: actions/upload-artifact@v7\n"
)
_JSON_RETRY_WITH = "        if-no-files-found: warn\n        overwrite: true\n"
_JSON_RETRY_BLOCK = (
    "    - name: Retry uploading klt JSON outputs\n"
    "      if: always() && !cancelled() && steps.upload-json.outcome == 'failure'\n"
    "      uses: actions/upload-artifact@v7\n"
    "      with:\n"
    "        name: ${{ inputs.json-artifact-name }}\n"
    "        path: |\n"
    "          ${{ steps.run-verbs.outputs.json-files }}\n"
    "          ${{ steps.report.outputs.summary-path }}\n"
    "        if-no-files-found: warn\n"
    "        overwrite: true\n"
)
_JSON_BACKOFF_BLOCK = (
    "    - name: Back off before retrying klt JSON outputs upload\n"
    "      if: always() && !cancelled() && steps.upload-json.outcome == 'failure'\n"
    "      shell: bash\n"
    "      run: sleep 5\n"
    "\n"
)


def _rewritten(text: str, old: str, new: str) -> str:
    """``text`` with its one occurrence of ``old`` replaced by ``new``, so a
    mutation test cannot silently mutate nothing."""
    assert text.count(old) == 1, f"expected exactly one {old!r} to rewrite"
    return text.replace(old, new)


def test_an_unretried_upload_failure_is_flagged() -> None:
    """The pre-fix shape: no ``continue-on-error`` on the initial upload, so
    one transient failure aborts the composite before any retry can run."""
    text = _rewritten(
        _action_text(),
        _JSON_INITIAL,
        _JSON_INITIAL.replace("      continue-on-error: true\n", ""),
    )
    assert any("continue-on-error: true" in f for f in upload_retry_findings(text))


def test_an_upload_without_a_step_id_is_flagged() -> None:
    """Without the id the gate's ``steps.upload-json.outcome`` resolves to
    nothing and the retry can never fire."""
    text = _rewritten(_action_text(), "      id: upload-json\n", "")
    assert any("missing `id: upload-json`" in f for f in upload_retry_findings(text))


def test_a_retry_that_continues_on_error_is_flagged() -> None:
    """The rejected alternative from the issue: a retry that also continues
    on error would mask a persistent artifact-delivery failure."""
    text = _rewritten(
        _action_text(), _JSON_GATE, "      continue-on-error: true\n" + _JSON_GATE
    )
    assert any(
        "must not carry `continue-on-error`" in f for f in upload_retry_findings(text)
    )


def test_an_unconditional_retry_is_flagged() -> None:
    """A retry that runs even when the first attempt succeeded re-uploads
    every artifact on every run."""
    text = _rewritten(
        _action_text(),
        _JSON_GATE,
        "      if: always()\n      uses: actions/upload-artifact@v7\n",
    )
    assert any(
        "Retry uploading klt JSON outputs: `if:`" in f
        for f in upload_retry_findings(text)
    )


def test_a_retry_that_ignores_cancellation_is_flagged() -> None:
    text = _rewritten(
        _action_text(),
        _JSON_GATE,
        "      if: always() && steps.upload-json.outcome == 'failure'\n"
        "      uses: actions/upload-artifact@v7\n",
    )
    assert any(
        "Retry uploading klt JSON outputs: `if:`" in f
        for f in upload_retry_findings(text)
    )


def test_a_gate_on_conclusion_is_flagged() -> None:
    """``continue-on-error`` turns the failed attempt's *conclusion* into
    success and leaves the failure in its *outcome*; a gate on the conclusion
    would never fire."""
    text = _action_text()
    old = "steps.upload-json.outcome == 'failure'"
    assert text.count(old) == 2, "expected the backoff and retry gates to rewrite"
    text = text.replace(old, "steps.upload-json.conclusion == 'failure'")
    assert sum("`if:` must be exactly" in f for f in upload_retry_findings(text)) == 2


def test_a_retry_with_drifting_inputs_is_flagged() -> None:
    text = _rewritten(
        _action_text(),
        _JSON_RETRY_WITH,
        "        if-no-files-found: ignore\n        overwrite: true\n",
    )
    assert any("`with:` must repeat" in f for f in upload_retry_findings(text))


def test_a_retry_without_overwrite_is_flagged() -> None:
    """Without ``overwrite`` a retry against an artifact the first attempt
    registered before the reset fails with a 409 instead of healing."""
    text = _rewritten(
        _action_text(), _JSON_RETRY_WITH, "        if-no-files-found: warn\n"
    )
    assert any("`with:` must repeat" in f for f in upload_retry_findings(text))


def test_a_missing_backoff_is_flagged() -> None:
    text = _rewritten(_action_text(), _JSON_BACKOFF_BLOCK, "")
    findings = upload_retry_findings(text)
    assert any("no backoff step directly after it" in f for f in findings), findings
    assert any("no retry step after its backoff step" in f for f in findings), findings


def test_a_third_upload_attempt_is_flagged() -> None:
    """The retry is bounded to one: another attempt appended after it is
    caught by the count, not by the per-group checks."""
    text = _rewritten(
        _action_text(), _JSON_RETRY_BLOCK, _JSON_RETRY_BLOCK + "\n" + _JSON_RETRY_BLOCK
    )
    assert any("found 5" in f for f in upload_retry_findings(text))
