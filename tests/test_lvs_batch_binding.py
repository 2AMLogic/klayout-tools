"""``klt lvs --backend batch``: the collected report is the submitted request's,
and a request the local parser refuses never reaches a worker (issue #10076,
review of PR #10080).

Split from ``tests/test_lvs_batch_inputs.py`` (the 500-line ratchet), whose
executing ``repo`` / ``fake`` fixtures this shares:

* **Report binding.** The digests bind the bytes a report was computed over;
  they cannot tell two requests over the *same* bytes apart. The pads stream
  compares ``match`` under ``abstract_cells: ["mylib__pad*"]`` and
  ``mismatch`` under ``["different__*"]``, so the first run's report, returned
  for the second request, must be refused rather than written as its verdict.
* **Preflight.** Request options the local parser refuses (an option a deck or
  reference form cannot take, a LEF without a cell pattern) are the local
  diagnostic on this host, before any S3 write or worker launch.
"""

from __future__ import annotations

import pytest

from klayout_tools import lvs_batch as lb
from test_lvs_batch import _batch, _matches_local, _run
from test_lvs_batch import fake as fake
from test_lvs_batch import repo as repo
from test_lvs_batch_inputs import _design_request, _tamper
from test_lvs_batch_refusals import _batch_inline, _variant

# --------------------------------------------------------------------------- #
# A report of another request is not this request's verdict
# --------------------------------------------------------------------------- #


def _answer_with(fake, report: str) -> None:
    """Have the runner run the submitted request and then answer with
    ``report`` -- the text of some other run's report."""
    real_execute = fake._execute

    def _swapped() -> None:
        real_execute()
        fake.outputs["report.json"] = report

    fake._execute = _swapped


def test_report_of_another_request_is_refused(repo, fake, capsys) -> None:
    """The reviewer's repro: two genuine reports over one stream, reference,
    deck, LEF and pin-order file that differ only in ``abstract_cells``. The
    ``match`` one supplied for the ``mismatch`` request used to be written,
    exit 0, and pass a cheap ``--check``."""
    rc, genuine = _run(capsys, _batch(repo))
    assert rc == 0 and genuine["status"] == "match"
    match_report = fake.outputs["report.json"]

    other = _variant(repo, layout={"abstract_cells": ["different__*"]})
    local_rc, local = _run(capsys, ["lvs", other, "--format", "json"])
    assert local_rc == 3 and local["status"] == "mismatch"

    out = repo / "lvs-report.json"
    _answer_with(fake, match_report)
    rc, error = _run(capsys, _batch_inline(other, "-o", str(out)))

    assert rc == 1
    assert error["error"]["code"] == lb.BATCH_REPORT_INPUT_MISMATCH_CODE
    assert error["error"]["input_mismatches"] == [
        "abstract_cells is ['mylib__pad*'], not the staged request's ['different__*']"
    ]
    assert "no local fallback" in error["error"]["message"]
    assert not out.exists()


@pytest.mark.parametrize(
    ("edit", "problem"),
    [
        (
            lambda report: report.update(abstract_cell_lef=["other.lef"]),
            "abstract_cell_lef is ['other.lef'], not the staged request's "
            "['mylib.lef']",
        ),
        (
            lambda report: report.pop("abstract_cells"),
            "abstract_cells is None, not the staged request's ['mylib__pad*']",
        ),
        (
            lambda report: report.update(def_pins="other.def"),
            "def_pins is 'other.def', not the staged request's None",
        ),
        (
            lambda report: report.update(
                abstract_cell_pins={"mylib__pad": {"A": [[67, 5, 1, 1]]}}
            ),
            "abstract_cell_pins is {'mylib__pad': {'A': [[67, 5, 1, 1]]}}, "
            "not the staged request's None",
        ),
    ],
    ids=["other-lef", "no-cell-patterns", "unrequested-def", "unrequested-pins"],
)
def test_echo_of_another_request_is_refused(repo, fake, capsys, edit, problem) -> None:
    """Each echoed abstraction input is compared with the staged request, an
    echo the request never gave included."""
    out = repo / "lvs-report.json"
    _tamper(fake, edit)
    rc, error = _run(capsys, _batch(repo, "-o", str(out)))
    assert rc == 1
    assert error["error"]["code"] == lb.BATCH_REPORT_INPUT_MISMATCH_CODE
    assert error["error"]["input_mismatches"] == [problem]
    assert not out.exists()


@pytest.mark.parametrize("echo", [1, False, None])
def test_contact_check_echo_must_be_the_staged_true(repo, fake, capsys, echo) -> None:
    """``1 == True`` in Python, but the report schema takes only a boolean."""
    variant = _variant(repo, layout={"abstract_cell_contact_check": True})
    _tamper(fake, lambda report: report.update(abstract_cell_contact_check=echo))
    rc, error = _run(capsys, _batch_inline(variant))
    assert rc == 1
    assert error["error"]["input_mismatches"] == [
        f"abstract_cell_contact_check is {echo}, not the staged request's True"
    ]


@pytest.mark.parametrize(
    ("edit", "problem"),
    [
        (
            lambda report: report.pop("def_pins"),
            "def_pins is None, not the staged request's 'design/top.def'",
        ),
        (
            lambda report: report.update(def_pins="design/other.def"),
            "def_pins is 'design/other.def', not the staged request's 'design/top.def'",
        ),
    ],
    ids=["dropped", "other-def"],
)
def test_def_pins_echo_is_bound_to_the_staged_path(
    repo, fake, capsys, edit, problem
) -> None:
    """The comparison is against the staged (root-relative) DEF the runner
    was given, not the caller's request-relative spelling."""
    doc = _design_request(repo)
    _tamper(fake, edit)
    rc, error = _run(
        capsys, ["lvs", str(doc), "--backend", "batch", "--format", "json"]
    )
    assert rc == 1
    assert error["error"]["input_mismatches"] == [problem]


def test_declared_abstract_cell_pins_are_a_genuine_report(repo, fake, capsys) -> None:
    """The expected echo is the one a local run writes: pins declared out of
    order come back sorted, as lists, and a genuine report passes."""
    pins = {"mylib__pad": {"Y": [[67, 5, 1000, 4500]], "A": [[67, 5, 1000, 500]]}}
    variant = _variant(repo, layout={"abstract_cell_pins": pins})
    local_rc, local = _run(capsys, ["lvs", variant, "--format", "json"])
    assert local_rc == 0, local
    assert list(local["abstract_cell_pins"]["mylib__pad"]) == ["A", "Y"]

    rc, batch = _run(capsys, _batch_inline(variant))

    assert rc == 0, batch
    assert _matches_local(batch, local)


# --------------------------------------------------------------------------- #
# What the local parser refuses never reaches a worker
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "changes",
    [
        {"reference": {"source_cards": {"I": "open"}}},
        {"options": {"compare_mos_flavour": True}},
        {"options": {"normalize_stacks": True}},
        {"options": {"finfet_bulk": {"nmos": "VSS"}}},
        {"layout": {"abstract_cells": []}},
    ],
    ids=[
        "source-cards",
        "mos-flavour",
        "normalize-stacks",
        "finfet-bulk",
        "lef-without-cells",
    ],
)
def test_request_the_local_parser_refuses_never_reaches_a_worker(
    repo, fake, capsys, changes
) -> None:
    """The local diagnostic, from this host: no ``tree.tar.gz`` or ``job.json``
    upload, no worker launch and so no ``batch_job_failed``."""
    variant = _variant(repo, **changes)
    local_rc, local = _run(capsys, ["lvs", variant, "--format", "json"])
    assert local_rc == 1

    rc, error = _run(capsys, _batch_inline(variant))

    assert rc == 1
    assert error["error"]["message"] == local["error"]["message"]
    assert "no local fallback" not in error["error"]["message"]
    assert "code" not in error["error"] or error["error"]["code"] != "batch_job_failed"
    assert fake.calls == []
    assert fake.uploads == {}
    assert fake.runner_requests == []
