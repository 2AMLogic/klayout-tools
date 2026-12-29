"""A both-named ``device.unmatched`` entry end to end on gf180mcu (issue #11889).

Two NMOS gates each head a series chain of two ``ppolyf_u_1k_6p0`` bodies,
a compact stand-in for the issue's fixture, and the reference miswires chain
0: ``endpoint`` moves its head from the gate to the drain, ``bulk`` its bulk
to the source. The entry names the terminal, folded or not, the verdict is
unchanged, and ``--check --rerun`` reads reports from before the evidence.
The unit tests are ``tests/test_lvs_unmatched_terminals.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.lvs import rerun_lvs_report, run_lvs
from klayout_tools.lvs_unmatched_terminals import unmatched_terminal_rerun_excludes

_DBU_UM = 0.001
_RES = "ppolyf_u_1k_6p0"
_NO_COUNTERPART = "device has no counterpart on the other side"
_LINEAGE_KEYS = ("constituents", "combined_parameters")
_EVIDENCE_KEYS = ("terminal_nets", "differing_terminals")

# --------------------------------------------------------------------------- #
# gf180mcu fixture: two NMOS gates heading a chain of two resistors each
# --------------------------------------------------------------------------- #


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    (tmp_path / ".git").mkdir()
    return tmp_path


def _rect(cell: kdb.Cell, layer: tuple, *um: float) -> None:
    cell.shapes(cell.layout().layer(*layer)).insert(
        kdb.Box(*(round(v / _DBU_UM) for v in um))
    )


def _label(cell: kdb.Cell, text: str, x: float, y: float) -> None:
    cell.shapes(cell.layout().layer(34, 10)).insert(
        kdb.Text(text, kdb.Trans(round(x / _DBU_UM), round(y / _DBU_UM)))
    )


def _metal(cell: kdb.Cell, x0: float, y0: float, x1: float, y1: float) -> None:
    _rect(cell, (34, 0), x0 - 0.2, y0 - 0.2, x1 + 0.2, y1 + 0.2)


def _nmos(cell: kdb.Cell, x: float, left: str, right: str) -> None:
    _rect(cell, (32, 0), x - 0.5, -0.5, x + 2.5, 1.5)
    _rect(cell, (22, 0), x, 0.0, x + 2.0, 1.0)
    _rect(cell, (30, 0), x + 0.8, -0.2, x + 1.2, 1.2)
    for offset, name in ((0.0, left), (1.6, right)):
        _rect(cell, (33, 0), x + offset + 0.1, 0.3, x + offset + 0.3, 0.7)
        _rect(cell, (34, 0), x + offset, 0.2, x + offset + 0.4, 0.8)
        _label(cell, name, x + offset + 0.2, 0.5)
    _rect(cell, (33, 0), x + 0.9, 1.0, x + 1.1, 1.2)
    _rect(cell, (34, 0), x + 0.85, 0.95, x + 1.15, 1.25)


def _write_gds(path: Path) -> str:
    """Two chains of two 4 x 4 um bodies whose far ends share ``OUT``; each
    chain's head is the gate of its own NMOS."""
    layout = kdb.Layout()
    layout.dbu = _DBU_UM
    top = layout.create_cell("TOP")
    body = layout.create_cell("RES")
    _rect(body, (30, 0), 0.0, 0.0, 12.0, 4.0)
    _rect(body, (110, 5), 4.0, 0.0, 8.0, 4.0)
    for layer in ((49, 0), (62, 0), (55, 0)):
        _rect(body, layer, 3.8, -0.2, 8.2, 4.2)
    for x in (1.0, 11.0):
        _rect(body, (33, 0), x - 0.11, 1.89, x + 0.11, 2.11)
        _rect(body, (34, 0), x - 0.4, 1.6, x + 0.4, 2.4)
    far_ends = []
    for k in range(2):
        x = 20.0 * k
        rows = (10.0, 18.0)
        for y in rows:
            top.insert(
                kdb.CellInstArray(
                    body.cell_index(),
                    kdb.Trans(round(x / _DBU_UM), round((y - 2.0) / _DBU_UM)),
                )
            )
        _metal(top, x + 11.0, rows[0], x + 11.0, rows[1])
        _metal(top, x + 1.0, rows[1], x + 1.0, 30.0)
        _metal(top, x + 1.0, 1.1, x + 1.0, rows[0])
        _nmos(top, x, f"S{k}", f"D{k}")
        far_ends.append(x + 1.0)
    _metal(top, min(far_ends), 30.0, max(far_ends), 30.0)
    _label(top, "OUT", min(far_ends), 30.0)
    layout.write(str(path))
    return str(path)


def _reference(miswire: str | None = None) -> str:
    """The schematic; ``endpoint`` moves chain 0's head to the drain,
    ``bulk`` moves its bulk to the source."""
    cards = []
    for k in range(2):
        nodes, bulk = [f"g{k}", f"j{k}", "OUT"], "vsubs"
        if k == 0 and miswire == "endpoint":
            nodes[0] = "D0"
        if k == 0 and miswire == "bulk":
            bulk = "S0"
        cards.append(f"XM{k} D{k} g{k} S{k} vsubs nfet_03v3 W=1u L=0.4u")
        cards += [
            f"XR{k}_{i} {nodes[i]} {nodes[i + 1]} {bulk} {_RES} r_width=4u r_length=4u"
            for i in range(2)
        ]
    return ".subckt TOP D0 S0 D1 S1 OUT vsubs\n" + "\n".join(cards) + "\n.ends\n"


def _lvs(tmp_path: Path, miswire: str | None, *, combine: bool) -> dict:
    tmp_path.mkdir(exist_ok=True)
    gds = _write_gds(tmp_path / "chains.gds")
    (tmp_path / "ref.spice").write_text(_reference(miswire))
    request = {
        "layout": {"file": gds, "deck": "gf180mcu"},
        "reference": {
            "netlist": str(tmp_path / "ref.spice"),
            "top": "TOP",
            "form": "subckt-call",
            "deck": "gf180mcu",
        },
        "options": {
            "flatten_layout": True,
            "flatten_reference": True,
            "combine_devices": combine,
        },
    }
    return run_lvs(json.dumps(request))


def _unmatched(report: dict) -> list[dict]:
    return [m for m in report["mismatches"] if m["category"] == "device.unmatched"]


def _both_named(entry: dict) -> bool:
    device = entry.get("device") or {}
    return None not in (device.get("layout"), device.get("reference"))


@pytest.mark.parametrize("combine", [True, False], ids=["folded", "unfolded"])
def test_endpoint_miswire_names_terminal_a(tmp_path: Path, combine: bool):
    report = _lvs(tmp_path, "endpoint", combine=combine)

    assert (report["status"], report["error_count"]) == ("mismatch", 3)
    (entry,) = _unmatched(report)
    assert (entry["severity"], entry["side"]) == ("error", "reference")
    assert entry["device"] == {"layout": "\\$3", "reference": "0_0", "class": _RES}
    assert entry["description"] == (
        "the comparer did not pair these devices: terminal A is on nets that do not "
        "correspond (layout \\$5, reference D0) -- see details.differing_terminals"
    )
    details = entry["details"]
    assert details["differing_terminals"] == ["A"]
    assert details["terminal_nets"] == {
        "layout": {"A": "\\$5", "B": "OUT" if combine else "\\$7", "W": "vsubs"},
        "reference": {"A": "D0", "B": "OUT" if combine else "J0", "W": "VSUBS"},
    }
    if combine:
        assert [m["device"] for m in details["constituents"]["layout"]] == [
            "\\$3",
            "\\$5",
        ]
        assert details["combined_parameters"]["layout"]["l_um"] == 8.0
    else:
        assert set(details) == set(_EVIDENCE_KEYS)
    # `vsubs` / `VSUBS` was paired despite its names and is not the differing
    # terminal; the entry is still an error and the verdict is unchanged.
    assert report["category_counts"]["topology"] == 4


@pytest.mark.parametrize("combine", [True, False], ids=["folded", "unfolded"])
def test_bulk_miswire_names_the_bulk_terminal(tmp_path: Path, combine: bool):
    report = _lvs(tmp_path, "bulk", combine=combine)

    assert report["status"] == "mismatch"
    entries = _unmatched(report)
    # Unfolded, the comparer also names `$5` against `0_1`, a swap partner:
    # A/B read swapped, and the bulk is still what differs.
    assert len(entries) == (1 if combine else 2)
    assert [e["details"]["differing_terminals"] for e in entries] == [["W"]] * len(
        entries
    )
    assert {e["details"]["terminal_nets"]["layout"]["W"] for e in entries} == {"vsubs"}
    assert {e["details"]["terminal_nets"]["reference"]["W"] for e in entries} == {"S0"}


@pytest.mark.parametrize("combine", [True, False], ids=["folded", "unfolded"])
def test_matching_chains_report_no_device_unmatched(tmp_path: Path, combine: bool):
    report = _lvs(tmp_path, None, combine=combine)

    assert (report["status"], report["error_count"]) == ("match", 0)
    assert _unmatched(report) == []


# --------------------------------------------------------------------------- #
# --check --rerun
# --------------------------------------------------------------------------- #


def _committed(tmp_path: Path, report: dict) -> str:
    path = tmp_path / "lvs.json"
    path.write_text(json.dumps(report))
    return str(path)


def _legacy(tmp_path: Path, *, strip_lineage: bool) -> str:
    """A report as a build before issue #11889 wrote it (``strip_lineage``:
    before issue #9208 too)."""
    report = _lvs(tmp_path, "endpoint", combine=True)
    for entry in report["mismatches"]:
        if entry["category"] != "device.unmatched" or not _both_named(entry):
            continue
        entry["description"] = _NO_COUNTERPART
        keys = _EVIDENCE_KEYS + (_LINEAGE_KEYS if strip_lineage else ())
        details = entry.get("details") or {}
        entry["details"] = {k: v for k, v in details.items() if k not in keys} or None
    return _committed(tmp_path, report)


def _unmatched_index(report: dict) -> int:
    return next(
        i
        for i, m in enumerate(report["mismatches"])
        if m["category"] == "device.unmatched"
    )


@pytest.mark.parametrize("strip_lineage", [False, True], ids=["post-9208", "pre-9208"])
def test_rerun_tolerates_a_report_committed_before_the_evidence(
    tmp_path: Path, capsys, strip_lineage: bool
):
    report_path = _legacy(tmp_path, strip_lineage=strip_lineage)

    assert main(["lvs", "--check", report_path, "--rerun", "--format", "json"]) == 0, (
        capsys.readouterr().out
    )
    payload = json.loads(capsys.readouterr().out)
    assert (payload["status"], payload["drift"]) == ("match", [])
    fresh = payload["fresh"]["mismatches"][_unmatched_index(payload["fresh"])]
    assert fresh["details"]["differing_terminals"] == ["A"]


def test_rerun_still_sees_a_changed_terminal_net(tmp_path: Path):
    report = _lvs(tmp_path, "endpoint", combine=True)
    index = _unmatched_index(report)
    details = report["mismatches"][index]["details"]
    details["terminal_nets"]["layout"]["A"] = "\\$99"
    details["differing_terminals"] = ["W"]
    report_path = _committed(tmp_path, report)

    result = rerun_lvs_report(report_path)

    assert result["status"] == "drifted"
    fields = [d["field"] for d in result["drift"]]
    assert f"mismatches.{index}.details.terminal_nets.layout.A" in fields
    assert f"mismatches.{index}.details.differing_terminals.0" in fields
    assert f"mismatches.{index}.description" not in fields


def test_rerun_excludes_are_per_concrete_entry():
    legacy = {
        "category": "device.unmatched",
        "description": _NO_COUNTERPART,
        "device": {"layout": "\\$3", "reference": "0_0", "class": _RES},
        "details": None,
    }
    nets = {"terminal_nets": {"layout": {}, "reference": {}}}

    def fresh(details: dict | None) -> dict:
        return {
            **legacy,
            "description": "the comparer did not pair these devices: ...",
            "details": details,
        }

    # A legacy entry with no `details` at all: the whole object is skipped.
    assert unmatched_terminal_rerun_excludes(
        {"mismatches": [legacy]}, {"mismatches": [fresh(nets)]}
    ) == {
        ("mismatches", "0", "description"),
        ("mismatches", "0", "details"),
    }
    # Beside the fold lineage a post-#9208 report already carried: each new
    # key, so the lineage it carries is still compared.
    with_lineage = {"constituents": {}, **nets, "differing_terminals": ["A"]}
    assert unmatched_terminal_rerun_excludes(
        {"mismatches": [{**legacy, "details": {"constituents": {}}}]},
        {"mismatches": [fresh(with_lineage)]},
    ) == {
        ("mismatches", "0", "description"),
        ("mismatches", "0", "details", "terminal_nets"),
        ("mismatches", "0", "details", "differing_terminals"),
    }
    # A report predating both issues has `null` there: the whole object,
    # since a diff stopped at a `null` parent never reaches a key to skip.
    assert unmatched_terminal_rerun_excludes(
        {"mismatches": [legacy]}, {"mismatches": [fresh(with_lineage)]}
    ) == {("mismatches", "0", "description"), ("mismatches", "0", "details")}
    # A report carrying the evidence compares like any other field.
    assert (
        unmatched_terminal_rerun_excludes(
            {"mismatches": [fresh(with_lineage)]}, {"mismatches": [fresh(with_lineage)]}
        )
        == set()
    )
    # One-sided entries, a fresh entry with no evidence and a list that cannot
    # be read index by index exclude nothing.
    one_sided = {
        **legacy,
        "device": {"layout": None, "reference": "0_0", "class": _RES},
    }
    assert (
        unmatched_terminal_rerun_excludes(
            {"mismatches": [one_sided]}, {"mismatches": [fresh(nets)]}
        )
        == set()
    )
    assert unmatched_terminal_rerun_excludes(
        {"mismatches": [legacy]}, {"mismatches": [fresh(None)]}
    ) == {("mismatches", "0", "description")}
    assert (
        unmatched_terminal_rerun_excludes(
            {"mismatches": [legacy, legacy]}, {"mismatches": [fresh(nets)]}
        )
        == set()
    )
    assert unmatched_terminal_rerun_excludes({}, {}) == set()
