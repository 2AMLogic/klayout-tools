"""``klt lvs --backend batch``: a collected report must echo the whole request
it answers (issue #10076, review of PR #10080 at ``d2f1feaf6``).

The digests bind the bytes; two requests over the same bytes differ only in
what the report echoes of the request. Before this, only the abstraction and
DEF echoes were compared, so the reviewer's two substitutions were written as
verdicts and passed a cheap ``--check``:

* ``pads`` with ``options.flatten_layout: true`` (local ``mismatch``, exit 3)
  answered with the plain request's ``match`` report;
* ``pads-cut-vpb2`` (local power ``mismatch``) answered with the report of the
  same request under ``options.power_connectivity: false`` (power
  ``unchecked``).

Shares the executing ``repo`` / ``fake`` fixtures of ``tests/test_lvs_batch.py``.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import lvs_batch as lb
from lvs_batch_support import git
from test_lvs_batch import _batch, _matches_local, _run
from test_lvs_batch import fake as fake
from test_lvs_batch import repo as repo
from test_lvs_batch_binding import _answer_with
from test_lvs_batch_inputs import _tamper
from test_lvs_batch_refusals import _batch_inline, _doc_with, _variant
from test_lvs_same_nets_position_selector import (
    _AREAS,
    _four_instance_gds,
    _reference_spice,
)


def _genuine_report_of(repo, fake, capsys, doc: str) -> str:
    """The runner's own report text for the request document ``doc``."""
    rc, _ = _run(capsys, _batch_inline(doc))
    assert rc in (0, 3), rc
    return fake.outputs["report.json"]


def _assert_refused(capsys, repo, doc: str, problem: str) -> None:
    """The batch route refuses the substituted report, writes nothing, and so
    leaves no report for ``--check`` to pass."""
    out = repo / "lvs-report.json"
    rc, error = _run(capsys, _batch_inline(doc, "-o", str(out)))
    assert rc == 1, error
    assert error["error"]["code"] == lb.BATCH_REPORT_INPUT_MISMATCH_CODE
    assert problem in error["error"]["input_mismatches"]
    assert "no local fallback" in error["error"]["message"]
    assert not out.exists()
    check_rc = _run(capsys, ["lvs", "--check", str(out), "--format", "json"])[0]
    assert check_rc != 0


def test_report_of_the_unflattened_request_is_refused(repo, fake, capsys) -> None:
    """Row 1 of the review: a local ``mismatch`` must not become a ``match``."""
    plain = _genuine_report_of(repo, fake, capsys, str(repo / "lvs-pads.json"))

    flattened = _variant(repo, options={"flatten_layout": True})
    local_rc, local = _run(capsys, ["lvs", flattened, "--format", "json"])
    assert local_rc == 3 and local["status"] == "mismatch"

    _answer_with(fake, plain)
    _assert_refused(
        capsys,
        repo,
        flattened,
        "options.flatten_layout is False, not the staged request's True",
    )


def test_report_without_the_power_check_is_refused(repo, fake, capsys) -> None:
    """Row 2 of the review: a power finding must not become ``unchecked``."""
    cut = repo / "lvs-pads-cut-vpb2.json"
    local_rc, local = _run(capsys, ["lvs", str(cut), "--format", "json"])
    assert local_rc == 0
    assert local["power_connectivity"]["status"] == "mismatch"

    no_power = repo / "lvs-no-power.json"
    no_power.write_text(
        _doc_with(
            repo,
            layout={"file": "layout/pads-cut-vpb2.gds"},
            options={"power_connectivity": False},
        )
    )
    unchecked = _genuine_report_of(repo, fake, capsys, str(no_power))
    assert '"unchecked"' in unchecked

    _answer_with(fake, unchecked)
    _assert_refused(
        capsys,
        repo,
        str(cut),
        "options.power_connectivity is False, not the staged request's None",
    )


#: A request setting several options, none of them their default.
_SEVERAL = {
    "flatten_layout": True,
    "combine_devices": True,
    "strict_top_level_pin_count": True,
    "parameter_tolerance": 0.05,
    "power_connectivity": False,
    "supply_nets": ["VPWR", "VGND"],
}


def test_genuine_report_of_a_several_option_request_collects(
    repo, fake, capsys
) -> None:
    """The control: the expected echo is the one a genuine report carries, so
    the report collects, equals the local one and passes ``--check``."""
    doc = _variant(repo, options=_SEVERAL, layout={"deck_options": {}})
    local_rc, local = _run(capsys, ["lvs", doc, "--format", "json"])
    assert local_rc in (0, 3), local

    out = repo / "lvs-report.json"
    rc, batch = _run(capsys, _batch_inline(doc, "-o", str(out)))

    assert rc == local_rc, batch
    assert _matches_local(batch, local)
    assert _run(capsys, ["lvs", "--check", str(out), "--format", "json"])[0] == 0


@pytest.mark.parametrize(
    ("edit", "problem"),
    [
        (
            lambda r: r["options"].update(flatten_reference=True),
            "options.flatten_reference is True, not the staged request's False",
        ),
        (
            lambda r: r["options"].update(combine_devices_max_attempts=3),
            "options.combine_devices_max_attempts is 3, not the staged request's 25",
        ),
        (
            lambda r: r["options"].update(unknown_option=1),
            "options.unknown_option is 1, not the staged request's None",
        ),
        (
            lambda r: r.update(parameter_tolerance=0.1),
            "parameter_tolerance is 0.1, not the staged request's None",
        ),
        (
            lambda r: r.update(top="mylib__pad"),
            "top is 'mylib__pad', not the staged request's 'top'",
        ),
        (
            lambda r: r.update(reference_top="OTHER"),
            "reference_top is 'OTHER', not the staged request's 'top'",
        ),
        (
            lambda r: r["reference_conversion"].update(library="other_lib"),
            "reference_conversion.library is 'other_lib', not the staged "
            "request's None",
        ),
        (
            lambda r: r.update(mismatches_omitted=True),
            "mismatches_omitted is True, not the staged request's False",
        ),
        (
            lambda r: r.update(net_correspondence_omitted=True),
            "net_correspondence_omitted is True, not the staged request's False",
        ),
        (
            lambda r: r.update(declared_pins=["a0"]),
            "declared_pins is ['a0'], not the staged request's None",
        ),
        (
            lambda r: r["provenance"]["deck"].update(
                options={"x": "1"}, options_explicit={"x": True}
            ),
            "provenance.deck.options (as passed) is {'x': '1'}, not the staged "
            "request's None",
        ),
    ],
    ids=[
        "flatten-reference",
        "retry-budget",
        "unrequested-option",
        "tolerance",
        "top",
        "reference-top",
        "library",
        "omit-mismatches",
        "omit-net-correspondence",
        "declared-pins",
        "deck-options",
    ],
)
def test_any_request_echo_of_another_request_is_refused(
    repo, fake, capsys, edit, problem
) -> None:
    """Every request-side echo is bound, not a chosen subset."""
    out = repo / "lvs-report.json"
    _tamper(fake, edit)
    rc, error = _run(capsys, _batch(repo, "-o", str(out)))
    assert rc == 1, error
    assert error["error"]["code"] == lb.BATCH_REPORT_INPUT_MISMATCH_CODE
    assert error["error"]["input_mismatches"] == [problem]
    assert not out.exists()


def _pre_11147(report: dict) -> None:
    """The report of a runner that predates ``--omit-net-correspondence``:
    the full list, with neither of the two response fields."""
    del report["net_correspondence_omitted"], report["net_correspondence_count"]


def test_older_runner_report_collects_when_compaction_was_not_requested(
    repo, fake, capsys
) -> None:
    """The fleet admits an older build of the same minor. Its full report
    answers an unflagged request, and gains the current response fields."""
    _tamper(fake, _pre_11147)
    rc, report = _run(capsys, _batch(repo))
    assert rc == 0, report
    assert report["net_correspondence"]
    assert report["net_correspondence_omitted"] is False
    assert report["net_correspondence_count"] == len(report["net_correspondence"])


@pytest.mark.parametrize(
    ("extra", "edit", "wanted"),
    [
        (["--omit-net-correspondence"], _pre_11147, True),
        ([], lambda r: (_pre_11147(r), r.update(net_correspondence=None)), False),
        ([], lambda r: (_pre_11147(r), r.update(net_correspondence=[{}])), False),
        ([], lambda r: r.pop("net_correspondence_omitted"), False),
    ],
    ids=["compaction-requested", "no-list", "not-rows", "count-without-echo"],
)
def test_report_without_the_compaction_echo_is_refused(
    repo, fake, capsys, extra, edit, wanted
) -> None:
    """Only a wholly legacy, well-formed full report is upgraded."""
    out = repo / "lvs-report.json"
    _tamper(fake, edit)
    rc, error = _run(capsys, _batch(repo, *extra, "-o", str(out)))
    assert rc == 1, error
    assert error["error"]["code"] == lb.BATCH_REPORT_INPUT_MISMATCH_CODE
    assert (
        f"net_correspondence_omitted is None, not the staged request's {wanted}"
        in error["error"]["input_mismatches"]
    )
    assert not out.exists()


def _colliding_names_request(repo) -> str:
    """Two repeated layout labels ``D[0]`` paired with reference nets ``D.0``
    and ``D_0``, which both print as ``D_0``: two pairings, one row."""
    _four_instance_gds(repo / "layout" / "four.gds")
    pins = {("D", 0): "D.0", ("D", 1): "D_0"}
    (repo / "four.spice").write_text(
        _reference_spice(pins=pins, areas=_AREAS, extra="Xdig D2 digital")
    )
    (repo / "digital.v").write_text("module digital(a); input a; endmodule\n")
    document = {
        "layout": {"file": "layout/four.gds", "deck": "sky130", "top": "TOP"},
        "reference": {
            "netlist": "four.spice",
            "top": "TOP",
            "gate_level_verilog": ["digital.v"],
            "pin_order_files": ["mylib.spice"],
        },
    }
    path = repo / "lvs-four.json"
    path.write_text(json.dumps(document))
    git(repo, "add", "-A", "layout/four.gds", "four.spice", "digital.v", path.name)
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "four")
    return str(path)


@pytest.mark.parametrize(
    ("extra", "edit"),
    [([], None), (["--omit-net-correspondence"], None), ([], _pre_11147)],
    ids=["full", "compact", "older-runner"],
)
def test_pairings_sharing_one_row_collect(repo, fake, capsys, extra, edit) -> None:
    """The matched tally counts pairings, the list one row per printed name
    pair, so a genuine report's count can be below ``counts.nets.matched``."""
    doc = _colliding_names_request(repo)
    local_rc, local = _run(capsys, ["lvs", doc, "--format", "json", *extra])
    assert local_rc == 0, local
    matched = local["counts"]["nets"]["matched"]
    assert local["net_correspondence_count"] == matched - 1

    if edit is not None:
        _tamper(fake, edit)
    rc, report = _run(capsys, _batch_inline(doc, *extra))

    assert rc == 0, report
    assert report["counts"]["nets"]["matched"] == matched
    assert report["net_correspondence_count"] == matched - 1
    assert len(report["net_correspondence"]) == (0 if extra else matched - 1)


@pytest.mark.parametrize("extra", [[], ["--omit-net-correspondence"]])
@pytest.mark.parametrize(
    ("edit", "field"),
    [
        (lambda r: r.pop("net_correspondence_count"), "net_correspondence_count"),
        (lambda r: r.update(net_correspondence_count=None), "net_correspondence_count"),
        (lambda r: r.update(net_correspondence_count=-1), "net_correspondence_count"),
        (lambda r: r.update(net_correspondence_count=True), "net_correspondence_count"),
        (lambda r: r.update(net_correspondence_count=1.5), "net_correspondence_count"),
        (lambda r: r.update(net_correspondence_count="3"), "net_correspondence_count"),
        (
            lambda r: r.update(
                net_correspondence_omitted=int(r["net_correspondence_omitted"])
            ),
            "net_correspondence_omitted",
        ),
    ],
    ids=[
        "missing-count",
        "null-count",
        "negative-count",
        "bool-count",
        "float-count",
        "string-count",
        "numeric-marker",
    ],
)
def test_malformed_compaction_metadata_is_refused(
    repo, fake, capsys, extra, edit, field
):
    """Current-format metadata must carry both required fields with valid types."""
    out = repo / "lvs-report.json"
    _tamper(fake, edit)
    rc, error = _run(capsys, _batch(repo, *extra, "-o", str(out)))
    assert rc == 1, error
    assert error["error"]["code"] == lb.BATCH_REPORT_INPUT_MISMATCH_CODE
    assert any(
        problem.startswith(field) for problem in error["error"]["input_mismatches"]
    )
    assert not out.exists()


@pytest.mark.parametrize(
    ("extra", "edit", "problem"),
    [
        ([], lambda r: r.update(net_correspondence=[]), "but there are 0 rows"),
        (
            [],
            lambda r: r.update(net_correspondence=[], net_correspondence_count=0),
            "but counts.nets.matched is",
        ),
        (
            [],
            lambda r: (_pre_11147(r), r.update(net_correspondence=[])),
            "but counts.nets.matched is",
        ),
        ([], lambda r: r.pop("net_correspondence"), "must be an array"),
        ([], lambda r: r.update(net_correspondence={}), "must be an array"),
        ([], lambda r: r["net_correspondence"][0].update(pin=1), "must be an array"),
        (
            ["--omit-net-correspondence"],
            lambda r: r.update(
                net_correspondence=[{"layout": "a", "reference": "a", "pin": True}]
            ),
            "must be empty when compaction was requested",
        ),
        (
            ["--omit-net-correspondence"],
            lambda r: r.update(net_correspondence_count=0),
            "but counts.nets.matched is",
        ),
        (
            ["--omit-net-correspondence"],
            lambda r: r.update(
                net_correspondence_count=r["counts"]["nets"]["matched"] + 1
            ),
            "but counts.nets.matched is",
        ),
        (
            [],
            lambda r: (
                r["net_correspondence"].append(r["net_correspondence"][0]),
                r.update(net_correspondence_count=len(r["net_correspondence"])),
            ),
            "but counts.nets.matched is",
        ),
        (
            ["--omit-net-correspondence"],
            lambda r: r["counts"]["nets"].pop("matched"),
            "but counts.nets.matched is None",
        ),
    ],
    ids=[
        "full-missing-rows",
        "full-false-zero-count",
        "legacy-missing-rows",
        "missing-array",
        "non-array",
        "malformed-row",
        "compact-with-rows",
        "compact-false-zero-count",
        "compact-count-above-matched",
        "full-rows-above-matched",
        "missing-matched-tally",
    ],
)
def test_inconsistent_correspondence_is_refused(
    repo, fake, capsys, extra, edit, problem
):
    out = repo / "lvs-report.json"
    _tamper(fake, edit)
    rc, error = _run(capsys, _batch(repo, *extra, "-o", str(out)))
    assert rc == 1, error
    assert error["error"]["code"] == lb.BATCH_REPORT_INPUT_MISMATCH_CODE
    assert any(problem in p for p in error["error"]["input_mismatches"])
    assert not out.exists()


@pytest.mark.parametrize(
    ("changes", "named"),
    [
        ({"hints": {"same_nets": [["a0", "a0"]]}}, "hints.same_nets"),
        ({"hints": {"constant_nets": {"__CONST0__": "VGND"}}}, "hints.constant_nets"),
        ({"layout": {"top": None}}, "a missing layout.top"),
        ({"reference": {"top": None}}, "a missing reference.top"),
    ],
    ids=["same-nets", "constant-nets", "no-layout-top", "no-reference-top"],
)
def test_request_a_report_cannot_be_bound_to_is_refused_before_submission(
    repo, fake, capsys, changes, named
) -> None:
    """A field the report does not echo as requested is refused on this host,
    before any upload or worker launch."""
    rc, error = _run(capsys, _batch_inline(_variant(repo, **changes)))
    assert rc == 1, error
    assert named in error["error"]["message"]
    assert "cannot apply to --backend batch" in error["error"]["message"]
    assert fake.calls == []
    assert fake.uploads == {}
