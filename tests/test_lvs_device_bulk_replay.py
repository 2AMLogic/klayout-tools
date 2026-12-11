"""``reference.device_bulk`` through the report and ``--check --rerun``
(issue #9362).

``tests/test_lvs.py`` pins the reconciliation itself (issue #506: the
reference class gains the layout side's terminal and the run discloses it as
``device.bulk_reconciled``). This module follows the option the rest of the
way, the way ``tests/test_lvs_source_cards_report.py`` does for
``reference.source_cards``: the report echoes the map under
``reference_conversion.device_bulk`` -- on any reference form, and as the one
reason a ``plain-element`` report carries that block at all -- so ``klt lvs
--check --rerun`` rebuilds the same reconciled compare instead of reporting
its own reconciliation as drift; and a report committed before the echo
existed is refused rather than replayed as a different compare.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import lvs_tmp_repo
import test_lvs as base
from klayout_tools import lvs
from klayout_tools.cli import main
from klayout_tools.lvs import LvsError, rerun_lvs_report, run_lvs
from klayout_tools.lvs_base import CATEGORY_DEVICE_BULK_RECONCILED

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name

#: The #504 minimal repro's bulk net: the layout-side `res_x` class's third
#: terminal carries `BULK`, which the two-terminal reference does not model.
_BULK = {"res_x": "BULK"}


def _reconciled(report: dict) -> list[dict]:
    return [
        m
        for m in report["mismatches"]
        if m["category"] == CATEGORY_DEVICE_BULK_RECONCILED
    ]


def _request(
    tmp_path: Path,
    directory: str = ".",
    device_bulk: dict[str, str] | None = _BULK,
    reference: dict | None = None,
    **request_extra,
) -> str:
    """A request over the #504 minimal repro (a three-terminal `res_x` on the
    pre-extracted layout side, a two-terminal one on the reference side) with
    ``reference.device_bulk``, the extra ``reference`` keys and the extra
    top-level request keys the caller passes."""
    directory = tmp_path / directory
    directory.mkdir(exist_ok=True)
    reference_spec = {
        "netlist": base._write(
            directory / "ref.spice", base._RES_PLAIN_REFERENCE_SPICE
        ),
        "top": "top",
        **(reference or {}),
    }
    if device_bulk is not None:
        reference_spec["device_bulk"] = device_bulk
    request = {
        "layout": {
            "netlist": base._write(
                directory / "layout.spice", base._RES_BULK_LAYOUT_SPICE
            ),
            "top": "top",
        },
        "reference": reference_spec,
        **request_extra,
    }
    return base._write_request(directory / "request.json", request)


def _commit(tmp_path: Path, report: dict, name: str = "committed.json") -> str:
    return base._write(tmp_path / name, json.dumps(report))


# --------------------------------------------------------------------------- #
# The report's echo
# --------------------------------------------------------------------------- #


def test_plain_element_report_carries_the_block_for_device_bulk_alone(tmp_path):
    """The echo: a `plain-element` reference has no `reference_conversion`
    block of its own, so `device_bulk` is the one thing that puts one there,
    exactly as a `source_cards` policy does -- carrying the form and the map,
    which round-trips into the reconstructed request verbatim."""
    report = run_lvs(_request(tmp_path))

    base._assert_lvs_report_conforms(report)
    assert report["status"] == "match"
    assert len(_reconciled(report)) == 1
    assert report["reference_conversion"] == {
        "form": "plain-element",
        "device_bulk": _BULK,
    }
    reference = lvs._reconstruct_lvs_request(report)["reference"]
    assert reference["device_bulk"] == _BULK
    assert "source_cards" not in reference


def test_report_without_device_bulk_carries_no_block(tmp_path):
    """Opt-in only: a request that reconciles nothing is byte-identical to
    before the echo existed -- no `reference_conversion` block, and nothing
    reconstructed."""
    report = run_lvs(_request(tmp_path, device_bulk=None))

    assert report["status"] == "mismatch"
    assert _reconciled(report) == []
    assert "reference_conversion" not in report
    assert "device_bulk" not in lvs._reconstruct_lvs_request(report)["reference"]


def test_device_bulk_rides_the_subckt_call_block(tmp_path):
    """The map applies to any reference form: where a form already has a
    block, the map rides it beside that form's own keys, and a request of
    that form that sets none adds no `null` -- the `source_cards` discipline,
    so every earlier report stays byte-identical."""
    report = run_lvs(_request(tmp_path, reference={"form": "subckt-call"}))

    assert report["status"] == "match"
    assert report["reference_conversion"] == {
        "form": "subckt-call",
        "deck": None,
        "device_map": None,
        "device_bulk": _BULK,
    }
    assert lvs._reconstruct_lvs_request(report)["reference"]["device_bulk"] == _BULK

    bare = run_lvs(
        _request(
            tmp_path,
            "bare",
            device_bulk=None,
            reference={"form": "subckt-call"},
        )
    )
    assert bare["reference_conversion"] == {
        "form": "subckt-call",
        "deck": None,
        "device_map": None,
    }


# --------------------------------------------------------------------------- #
# --check and --check --rerun
# --------------------------------------------------------------------------- #


def test_check_and_rerun_replay_the_reconciliation(tmp_path, capsys):
    """The issue's three steps: a reconciled report verifies with cheap
    `--check`, and `--check --rerun` rebuilds the same compare from the
    report's own echo -- one `device.bulk_reconciled` entry, no drift --
    where before the echo the rerun left the reference class two-terminal
    and reported the unpaired compare as drift."""
    report_path = tmp_path / "report.json"
    request_path = _request(tmp_path)
    assert main(["lvs", request_path, "--format", "json", "-o", str(report_path)]) == 0
    committed = json.loads(report_path.read_text())
    capsys.readouterr()

    assert main(["lvs", "--check", str(report_path), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"

    assert (
        main(["lvs", "--check", str(report_path), "--rerun", "--format", "json"]) == 0
    )
    rerun = json.loads(capsys.readouterr().out)
    assert rerun["status"] == "match", rerun["drift"]
    assert rerun["drift"] == []
    assert rerun["fresh"]["reference_conversion"]["device_bulk"] == _BULK
    assert len(_reconciled(rerun["fresh"])) == 1
    assert rerun["fresh"]["counts"]["devices"] == committed["counts"]["devices"]

    # The echo is what makes the replay: the same reconstructed request
    # without the map leaves the reference class two-terminal and nothing
    # pairs -- the different compare the rerun used to report as drift.
    request = lvs._reconstruct_lvs_request(committed, report_path=str(report_path))
    del request["reference"]["device_bulk"]
    without = run_lvs(json.dumps(request))
    assert without["status"] == "mismatch"
    assert _reconciled(without) == []
    assert rerun_lvs_report(str(report_path))["status"] == "match"


def test_subckt_call_report_reruns_clean_too(tmp_path):
    """The same replay through a form that already carries a block."""
    report = run_lvs(_request(tmp_path, reference={"form": "subckt-call"}))

    result = rerun_lvs_report(_commit(tmp_path, report))

    assert result["status"] == "match", result["drift"]
    assert result["drift"] == []
    assert len(_reconciled(result["fresh"])) == 1


def test_gate_level_replay_keeps_an_echoed_device_bulk():
    """The one branch that builds its spec elsewhere: the map is not
    restricted by form, so it rides a `gate-level-verilog` echo beside that
    form's own keys, and the replay must re-assert it *after*
    `_replay_gate_level_conversion` -- a `return` there rebuilds the request
    without the map, and the rerun compares without the reconciliation and
    reports that different compare as drift. Pinned echo to replay at the
    helper level: a `run_lvs` gate-level fixture with a reconcilable device
    class is out of proportion with the one thing worth pinning (#9377)."""
    echo = lvs._reference_conversion_echo(
        "gate-level-verilog",
        {"library": "lib.v", "device_bulk": _BULK},
        pin_order_files=None,
    )
    assert echo == {
        "reference_conversion": {
            "form": "gate-level-verilog",
            "library": "lib.v",
            "pdk": None,
            "pdk_root": None,
            "pin_order_files": None,
            "device_bulk": _BULK,
        }
    }

    assert lvs._reference_conversion_replay(echo) == {
        "form": "gate-level-verilog",
        "library": "lib.v",
        "device_bulk": _BULK,
    }


@pytest.mark.parametrize("form", ["plain-element", "subckt-call"])
def test_rerun_refuses_a_report_that_reconciled_before_the_echo_existed(
    tmp_path, capsys, form
):
    """A report committed before the echo carries the disclosure but not the
    map, so the rerun cannot rebuild the compare: it fails, naming the missing
    field, instead of silently comparing without the reconciliation -- on
    either the block-less `plain-element` shape or a `subckt-call` block that
    predates the key. Cheap `--check` still verifies it."""
    report = run_lvs(_request(tmp_path, reference={"form": form}))
    if form == "plain-element":
        del report["reference_conversion"]
    else:
        del report["reference_conversion"]["device_bulk"]
    report_path = _commit(tmp_path, report)
    capsys.readouterr()

    with pytest.raises(LvsError, match="reference_conversion.device_bulk"):
        rerun_lvs_report(report_path)

    assert main(["lvs", "--check", report_path, "--rerun", "--format", "json"]) == 1
    err = json.loads(capsys.readouterr().err)
    message = err["error"]["message"]
    assert "reference_conversion.device_bulk" in message
    assert CATEGORY_DEVICE_BULK_RECONCILED in message
    assert "klt lvs --check" in message

    assert main(["lvs", "--check", report_path, "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"


def test_rerun_refusal_reads_the_tally_not_the_blanked_entries(tmp_path):
    """`--omit-mismatches` blanks `mismatches[]` but keeps every summary
    field, so the refusal must not depend on reading the entries: a compacted
    legacy report is refused the same way."""
    report = run_lvs(_request(tmp_path, omit_mismatches=True))
    assert report["mismatches"] == []
    assert report["mismatches_omitted"] is True
    del report["reference_conversion"]

    with pytest.raises(LvsError, match="reference_conversion.device_bulk"):
        rerun_lvs_report(_commit(tmp_path, report))


def test_rerun_refuses_a_malformed_echo_rather_than_dropping_it(tmp_path):
    """The replay only re-asserts an object; anything else in the echoed
    field would be dropped silently, so it is refused like a missing one."""
    report = run_lvs(_request(tmp_path))
    report["reference_conversion"]["device_bulk"] = "res_x=BULK"

    with pytest.raises(LvsError, match="reference_conversion.device_bulk"):
        rerun_lvs_report(_commit(tmp_path, report))


def test_rerun_keeps_replaying_a_legacy_report_that_reconciled_nothing(tmp_path):
    """The refusal is scoped to a report that actually reconciled: one with
    no `device.bulk_reconciled` entry and no echo reruns exactly as before."""
    report = run_lvs(_request(tmp_path, device_bulk=None))
    assert "reference_conversion" not in report

    result = rerun_lvs_report(_commit(tmp_path, report))

    assert result["status"] == "match", result["drift"]
    assert result["drift"] == []
