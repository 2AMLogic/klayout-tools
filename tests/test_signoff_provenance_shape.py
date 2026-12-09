"""Issue #9553: a cited envelope whose ``provenance`` block -- or its
``input`` -- is present but is not an object is a malformed envelope. It
grades ``unmet``/``unrecognized_envelope`` like any other, never a traceback.

Lives beside ``tests/test_signoff.py`` (that file sits at its size-ratchet
ceiling), reusing its fixtures, exactly like ``test_signoff_disclosed_evidence``.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import signoff as signoff_module
from klayout_tools.signoff import SignoffError, build_tier_report
from klayout_tools.signoff_evidence_pin import (
    generic_artifact_binding,
    provenance_input_block,
)
from test_signoff import (
    _MISSING_REQUIRED_FIELD_CASES,
    DRC_CLEAN_ENVELOPE,
    DRC_ERROR_ENVELOPE,
    GENERIC_PASS_ENVELOPE,
    GENERIC_PASS_ENVELOPE_WITH_PROVENANCE,
    LVS_MATCH_ENVELOPE,
    SIM_PASS_ENVELOPE,
    _anchored_generic,
    _item,
    _manifest,
    _write,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: ``(item id, a passing envelope of the kind that item accepts, the
#: ``content_hash`` its ``met`` citation carries)`` -- the issue's ``drc``
#: and ``lvs`` kinds, the self-declared ``generic`` one, and ``sim``: a
#: pinned ``sim`` citation is the one path that reads the block again
#: outside ``_resolve_evidence`` (the unverifiable-pin note).
_CITED_KINDS = [
    ("3", DRC_CLEAN_ENVELOPE, "sha256:layoutA"),
    ("4", LVS_MATCH_ENVELOPE, "sha256:layoutA"),
    ("5", SIM_PASS_ENVELOPE, "sha256:netlistA"),
    ("8", GENERIC_PASS_ENVELOPE_WITH_PROVENANCE, "sha256:characterization-input"),
]
_KIND_IDS = ["drc", "lvs", "sim", "generic"]

#: A ``provenance`` that is present but not an object, and an object
#: ``provenance`` whose ``input`` is present but not an object.
_NON_OBJECT_PROVENANCE = [
    pytest.param("str", id="provenance-str"),
    pytest.param([], id="provenance-list"),
    pytest.param(1, id="provenance-int"),
    pytest.param({"input": "str"}, id="input-str"),
    pytest.param({"input": ["sha256:layoutA"]}, id="input-list"),
    pytest.param({"input": 1}, id="input-int"),
]

_ABSENT = object()


def _with_provenance(envelope: dict, provenance: object) -> dict:
    """``envelope`` carrying ``provenance`` -- or carrying no ``provenance``
    key at all for ``_ABSENT``."""
    if provenance is _ABSENT:
        return {key: value for key, value in envelope.items() if key != "provenance"}
    return {**envelope, "provenance": provenance}


def _grade(tmp_path, item_id: str, envelope: dict, pinned: str | None = None) -> dict:
    path = _write(tmp_path, "evidence.json", envelope)
    entry: dict = {"file": path}
    if pinned is not None:
        entry["content_hash"] = pinned
    return _item(build_tier_report(_manifest(evidence={item_id: entry})), int(item_id))


@pytest.mark.parametrize(("item_id", "envelope", "pinned"), _CITED_KINDS, ids=_KIND_IDS)
@pytest.mark.parametrize("provenance", _NON_OBJECT_PROVENANCE)
def test_non_object_provenance_grades_unmet_unrecognized(
    tmp_path, item_id, envelope, pinned, provenance
):
    """The issue's reproduction: ``.get`` on the block raised
    ``AttributeError`` -- exit ``1``, nothing on stdout, a traceback on
    stderr. It is now the structured refusal a truncated envelope gets."""
    item = _grade(tmp_path, item_id, {**envelope, "provenance": provenance}, pinned)

    assert (item["status"], item["reason"]) == ("unmet", "unrecognized_envelope")
    assert item["citation"] is None


@pytest.mark.parametrize(("item_id", "envelope", "pinned"), _CITED_KINDS, ids=_KIND_IDS)
def test_the_same_citation_with_its_provenance_intact_still_grades_met(
    tmp_path, item_id, envelope, pinned
):
    """Control for the test above: the refusal is the provenance shape's
    doing alone -- the untouched envelope and pin grade ``met``."""
    item = _grade(tmp_path, item_id, envelope, pinned)

    assert item["status"] == "met"
    assert item["citation"]["content_hash"] == pinned


@pytest.mark.parametrize(
    ("kind", "envelope"),
    [(kind, envelope) for kind, envelope, _ in _MISSING_REQUIRED_FIELD_CASES],
)
@pytest.mark.parametrize(
    "provenance",
    [
        pytest.param("str", id="provenance-str"),
        pytest.param({"input": "str"}, id="input-str"),
    ],
)
def test_every_recognized_kind_is_refused_before_any_grading(
    tmp_path, kind, envelope, provenance
):
    """Any kind reaching ``_resolve_evidence``: the refusal precedes the kind
    gate, so an envelope cited for an item that would render ``wrong_kind``
    still reports the malformed envelope."""
    path = _write(tmp_path, "evidence.json", {**envelope, "provenance": provenance})

    item = _item(build_tier_report(_manifest(evidence={"3": path})), 3)

    assert (item["status"], item["reason"]) == ("unmet", "unrecognized_envelope")


@pytest.mark.parametrize("provenance", ["str", {"input": "str"}])
def test_error_envelope_with_a_non_object_provenance_is_refused_too(
    tmp_path, provenance
):
    """``_resolve_evidence`` deliberately leaves an ``error`` kind to its
    caller; a malformed block on it is still a malformed envelope -- it
    never reaches the ``check_errored`` grade, where it used to raise."""
    item = _grade(tmp_path, "3", {**DRC_ERROR_ENVELOPE, "provenance": provenance})

    assert (item["status"], item["reason"]) == ("unmet", "unrecognized_envelope")


def test_command_backed_citation_with_a_non_object_provenance(monkeypatch, tmp_path):
    """A command's stdout envelope takes the same read as a file's."""
    monkeypatch.setattr(
        signoff_module.subprocess,
        "run",
        lambda command, **kwargs: fake_completed(
            returncode=0, stdout=json.dumps(DRC_CLEAN_ENVELOPE | {"provenance": "str"})
        ),
    )

    result = build_tier_report(
        _manifest(evidence={"3": {"command": ["klt", "drc", "design.gds"]}})
    )

    assert _item(result, 3)["reason"] == "unrecognized_envelope"


@pytest.mark.parametrize("provenance", _NON_OBJECT_PROVENANCE)
def test_generic_artifact_binding_refuses_rather_than_raises(provenance):
    """The disclosure's own read (the second site) is guarded alike, so no
    caller can reach it with a malformed block and get ``AttributeError``."""
    envelope = {**GENERIC_PASS_ENVELOPE, "t1_item": 1, "provenance": provenance}

    with pytest.raises(SignoffError, match="'provenance(\\.input)?' is"):
        generic_artifact_binding(envelope, {"content_hash": None, "file": "item1.json"})


def test_generic_artifact_binding_echoes_a_well_formed_binding():
    """The disclosure itself is unchanged by the guard: an anchored envelope's
    ``t1_item`` and ``provenance.input.path`` are echoed as before."""
    envelope = {
        **GENERIC_PASS_ENVELOPE,
        "t1_item": 1,
        "provenance": {
            "input": {"path": "design-sources.txt", "content_hash": "sha256:a"}
        },
    }

    binding = generic_artifact_binding(
        envelope, {"content_hash": "sha256:a", "input_verified": True}
    )

    assert binding == {
        "t1_item": 1,
        "path": "design-sources.txt",
        "content_hash": "sha256:a",
        "input_verified": True,
        "summary": GENERIC_PASS_ENVELOPE["summary"],
        "source": GENERIC_PASS_ENVELOPE["source"],
    }


@pytest.mark.parametrize(
    ("provenance", "expected"),
    [
        pytest.param(_ABSENT, ({}, {}), id="absent"),
        pytest.param(None, ({}, {}), id="null"),
        pytest.param({}, ({}, {}), id="empty-block"),
        pytest.param(
            {"klt_version": "0.2.0"}, ({"klt_version": "0.2.0"}, {}), id="no-input"
        ),
        pytest.param({"input": None}, ({"input": None}, {}), id="null-input"),
        pytest.param(
            {"input": {"content_hash": "sha256:a"}},
            ({"input": {"content_hash": "sha256:a"}}, {"content_hash": "sha256:a"}),
            id="object-input",
        ),
    ],
)
def test_provenance_input_block_reads_an_absent_or_object_block(provenance, expected):
    """The reader's contract: each block ``{}`` when absent or ``null``, and
    the object itself otherwise -- a ``null`` ``input`` kept on the outer
    block, which ``rehash_evidence_file`` tells apart from an absent one."""
    assert (
        provenance_input_block("drc", _with_provenance({}, provenance), "drc.json")
        == expected
    )


@pytest.mark.parametrize(
    ("provenance", "label", "type_name"),
    [
        ("str", "provenance", "str"),
        ([], "provenance", "list"),
        (1, "provenance", "int"),
        ({"input": "str"}, "provenance.input", "str"),
    ],
)
def test_provenance_input_block_names_the_field_and_type(provenance, label, type_name):
    """The refusal reads like envelope validation's own: it names the kind
    recognised, the malformed field, and what was found there."""
    with pytest.raises(SignoffError) as excinfo:
        provenance_input_block("lvs", {"provenance": provenance}, "lvs.json")

    message = str(excinfo.value)
    assert "envelope 'lvs.json' matches the klt lvs shape" in message
    assert f"'{label}' is {type_name}, expected an object or null" in message


@pytest.mark.parametrize("provenance", ["str", {"input": "str"}])
def test_anchored_generic_citation_with_a_non_object_provenance(tmp_path, provenance):
    """The artifact-binding path end to end: an item-1 attestation that grades
    ``met`` as written is refused at resolution once its block is malformed,
    before the binding ever reads it."""
    envelope_path, digest = _anchored_generic(tmp_path, 1)
    envelope = json.loads(Path(envelope_path).read_text())
    assert _grade(tmp_path, "1", envelope, digest)["status"] == "met"

    item = _grade(tmp_path, "1", envelope | {"provenance": provenance}, digest)

    assert (item["status"], item["reason"]) == ("unmet", "unrecognized_envelope")
    assert item["citation"] is None


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_cli_prints_a_report_and_exits_3_in_either_format(tmp_path, fmt):
    """A real ``klt signoff --manifest`` process: the report itself comes out
    (exit ``3``, an unmet T1 item) and stderr carries no traceback -- for
    ``--format text`` exactly as for ``--format json``. The issue's
    reproduction exited ``1`` with nothing on stdout."""
    drc_path = _write(tmp_path, "drc.json", DRC_CLEAN_ENVELOPE | {"provenance": "str"})
    lvs_path = _write(
        tmp_path,
        "lvs.json",
        LVS_MATCH_ENVELOPE | {"provenance": {"input": "str"}},
    )
    manifest_path = _write(
        tmp_path, "manifest.json", _manifest(evidence={"3": drc_path, "4": lvs_path})
    )

    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "klayout_tools.cli",
            "signoff",
            "--manifest",
            manifest_path,
            "--format",
            fmt,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert "Traceback" not in completed.stderr
    assert "AttributeError" not in completed.stderr
    assert completed.returncode == 3
    if fmt == "json":
        report = json.loads(completed.stdout)
        assert report["tier"] is None
        assert report["unmet_reason_counts"]["unrecognized_envelope"] == 2
        for item_id in (3, 4):
            assert _item(report, item_id)["reason"] == "unrecognized_envelope"
    else:
        assert completed.stdout.count("unrecognized_envelope") == 2


@pytest.mark.parametrize("provenance", [None, pytest.param(_ABSENT, id="absent")])
def test_absent_or_null_provenance_keeps_todays_grading(tmp_path, provenance):
    """No regression: no block, or a ``null`` one, still reads as ``{}`` --
    an ``error`` envelope stays ``check_errored`` (never refused as
    malformed), and an unprovenanced ``generic`` one still grades ``met``
    with no content hash."""
    error_item = _grade(tmp_path, "3", _with_provenance(DRC_ERROR_ENVELOPE, provenance))
    assert (error_item["status"], error_item["reason"]) == ("unmet", "check_errored")

    generic_item = _grade(
        tmp_path, "8", _with_provenance(GENERIC_PASS_ENVELOPE, provenance)
    )
    assert generic_item["status"] == "met"
    assert generic_item["citation"]["content_hash"] is None


@pytest.mark.parametrize(
    "provenance",
    [
        pytest.param({}, id="empty-block"),
        pytest.param(
            {**DRC_CLEAN_ENVELOPE["provenance"], "input": None}, id="null-input"
        ),
    ],
)
def test_an_empty_block_or_a_null_input_reads_as_no_input(tmp_path, provenance):
    """``provenance.input`` is ``null`` by design on some reports, and an
    empty block pins nothing: both still grade, with no input hash."""
    item = _grade(tmp_path, "3", DRC_CLEAN_ENVELOPE | {"provenance": provenance})

    assert item["status"] == "met"
    assert item["citation"]["content_hash"] is None
