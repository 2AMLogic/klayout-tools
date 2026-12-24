"""Owning circuit and drawn anchor on ``klt lvs`` net rows (issue #9810).

#5833 and #9342 gave every ``mismatches[].net`` and ``net_correspondence[]`` row
an id, but neither says *where* the net is: same-named nets of one circuit share
an ordinal and a pin-only net has no attachment list. Each pair-shaped row now
also carries ``layout_circuit``/``reference_circuit`` (the circuit that side
compared the net in) and ``layout_anchor`` -- the inline extraction's first
drawn conductor shape of that very net (``reference_anchor`` is always ``null``:
the reference input is a netlist).

The six-inverter sibling case is in ``tests/test_extract_lvs_net_names_siblings.py``;
the pure registry/``pair`` pieces and the rerun rule are unit-tested here, the
rest runs real ``klt lvs`` over inline GDS fixtures borrowed from the
``layout_locations`` (#9502) and split-label tests.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import klayout.db as kdb
import pytest

from klayout_tools.cli import lvs_cmd, main
from klayout_tools.extract import run_extract
from klayout_tools.extract_net_locations import LayoutNetLocations
from klayout_tools.lvs import rerun_lvs_report, run_lvs
from klayout_tools.lvs_net_identity import (
    NULL_NET_ANCHORS,
    anchor_of,
    circuit_anchor_rerun_excludes,
    circuit_of,
    new_registry,
    pair,
    record_circuit_nets,
)
from test_extract import _make_inverter_layout, _write_gds
from test_extract_split_labels import _strapped
from test_lvs_net_locations import (
    _CUT_SERIES_REFERENCE,
    _entries,
    _request,
    _write_cut_series_gds,
)

_SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[1] / "docs/schemas/lvs-response.schema.json"
    ).read_text()
)

_NEW_KEYS = tuple(NULL_NET_ANCHORS)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """``tmp_path`` as a repo root, so a report's ``layout`` resolves as
    ``scope: "repo"`` -- the only shape ``--check --rerun`` can locate."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _inverter_request(root: Path, layout: str, reference_from: str) -> str:
    """A request comparing inline inverter layout ``layout`` against the
    netlist ``klt extract`` writes for ``reference_from``'s GDS. The *split*
    layout draws the output as two nets of one name (``Y``); the *strapped*
    one joins them."""
    reference = root / f"{Path(reference_from).stem}.spice"
    run_extract(reference_from, "sky130", output=str(reference))
    request = root / "request.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"file": layout, "deck": "sky130"},
                "reference": {"netlist": str(reference)},
            }
        )
    )
    return str(request)


@pytest.fixture
def inverters(repo: Path) -> dict[str, str]:
    return {
        "split": _write_gds(_make_inverter_layout(), repo / "split.gds"),
        "strapped": _write_gds(_strapped(_make_inverter_layout()), repo / "strap.gds"),
    }


def _net_rows(report: dict[str, Any]) -> list[dict[str, Any]]:
    return [m["net"] for m in report["mismatches"] if m["net"]] + report[
        "net_correspondence"
    ]


# --------------------------------------------------------------------------- #
# End to end: inline extraction
# --------------------------------------------------------------------------- #


def test_unmatched_layout_net_names_its_circuit_and_a_conductor_anchor(repo, inverters):
    """The strapped reference has one ``Y``; the split layout has two, and the
    one with no counterpart is a layout-side ``net.unmatched``. Its row says
    which circuit it is in and where its own drawn conductor is -- the PMOS-side
    drain contact, not the NMOS-side one the comparer did pair."""
    report = run_lvs(_inverter_request(repo, inverters["split"], inverters["strapped"]))

    (entry,) = _entries(report, "net.unmatched")
    net = entry["net"]
    assert (net["layout"], net["reference"]) == ("Y", None)
    assert net["layout_circuit"] == "TOP"
    assert net["reference_circuit"] is None
    assert net["layout_anchor"] == {
        "cell": "TOP",
        "layer": 66,
        "datatype": 44,
        "bbox_um": {"left": 1.7, "bottom": 2.3, "right": 1.9, "top": 2.7},
    }
    assert net["reference_anchor"] is None


def test_correspondence_rows_share_the_circuit_and_anchor_only_drawn_nets(
    repo, inverters
):
    report = run_lvs(_inverter_request(repo, inverters["split"], inverters["strapped"]))

    rows = {row["layout"]: row for row in report["net_correspondence"]}
    assert {(r["layout_circuit"], r["reference_circuit"]) for r in rows.values()} == {
        ("TOP", "TOP")
    }
    assert all(row["reference_anchor"] is None for row in rows.values())
    # A net drawn on a conductor layer is anchored on it ...
    assert rows["VPWR"]["layout_anchor"]["layer"] == 66
    assert rows["VPWR"]["layout_anchor"]["bbox_um"]["bottom"] == 2.3
    # ... the substrate has no conductor shape to point at.
    assert rows["vsubs"]["layout_anchor"] is None


def test_reference_only_row_has_null_layout_fields(repo, inverters):
    """Swapped, the reference has the extra net: its row names the reference
    circuit and nothing on the layout side, and the reference has no anchor."""
    report = run_lvs(_inverter_request(repo, inverters["strapped"], inverters["split"]))

    (entry,) = _entries(report, "net.unmatched")
    net = entry["net"]
    assert (net["layout"], net["reference"]) == (None, "Y$1")
    assert [net[f"layout_{key}"] for key in ("id", "circuit", "anchor")] == [None] * 3
    assert net["reference_circuit"] == "TOP"
    assert net["reference_anchor"] is None


def test_split_entry_anchor_is_its_own_layout_location(repo):
    """The anchor reuses #9502's lookup, so a ``net.split`` row's anchor is
    exactly its own ``layout_locations`` item (``net.split``'s existing
    fields stay as they were), and each matched net is anchored on the first
    drawn shape of *its* terminal head."""
    gds = repo / "cut.gds"
    _write_cut_series_gds(gds)
    report = run_lvs(_request(repo, gds, _CUT_SERIES_REFERENCE))

    (split,) = _entries(report, "net.split")
    own, paired = split["layout_locations"]
    assert split["net"]["layout_anchor"] == {k: v for k, v in own.items() if k != "net"}
    assert split["net"]["layout_anchor"]["bbox_um"] != paired["bbox_um"]
    assert split["net"]["layout_circuit"] == "RES"
    assert split["net"]["reference_circuit"] is None
    heads = {
        row["layout"]: row["layout_anchor"]["bbox_um"]
        for row in report["net_correspondence"]
    }
    assert heads == {
        "RA": {"left": 0.0, "bottom": 0.0, "right": 3.0, "top": 1.0},
        "RB": {"left": 33.0, "bottom": 0.0, "right": 36.0, "top": 1.0},
    }


def test_each_layout_cluster_is_scanned_once_however_many_rows_name_it(
    repo, monkeypatch
):
    """Several rows name one net -- the ``net.split`` entry, its
    ``layout_locations`` item and, for the paired fragment, a correspondence
    row -- yet no cluster is ever asked of the extractor on one layer twice."""
    gds = repo / "cut.gds"
    _write_cut_series_gds(gds)
    scans: list[tuple[int, int]] = []
    requests: list[int] = []
    handles: list[LayoutNetLocations] = []

    class _CountingExtractor:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def shapes_of_net(self, net: Any, layer: int, recursive: bool, shapes: Any):
            scans.append((net.cluster_id, layer))
            return self._inner.shapes_of_net(net, layer, recursive, shapes)

    real_bind, real_locate = LayoutNetLocations.bind, LayoutNetLocations.locate

    def bind(self: LayoutNetLocations, l2n: Any, deck: Any) -> None:
        real_bind(self, l2n, deck)
        self._l2n = _CountingExtractor(l2n)  # type: ignore[assignment]
        handles.append(self)

    def locate(self: LayoutNetLocations, net: Any) -> Any:
        requests.append(net.cluster_id)
        return real_locate(self, net)

    monkeypatch.setattr(LayoutNetLocations, "bind", bind)
    monkeypatch.setattr(LayoutNetLocations, "locate", locate)

    report = run_lvs(_request(repo, gds, _CUT_SERIES_REFERENCE))

    (handle,) = handles
    assert len(requests) > handle.distinct_lookups > 0
    assert len(scans) == len(set(scans)), "a cluster was scanned on a layer twice"
    assert len({cluster for cluster, _ in scans}) == handle.distinct_lookups
    assert report["net_correspondence"], "the report has correspondence to anchor"


# --------------------------------------------------------------------------- #
# End to end: no geometry
# --------------------------------------------------------------------------- #


def test_bare_netlist_layout_has_circuits_and_null_anchors(tmp_path):
    """``layout.netlist`` reads no layout, so every anchor is ``null`` -- while
    the owning circuits, which the compare knows, are still reported."""
    layout = tmp_path / "layout.spice"
    layout.write_text(
        ".subckt buf2 A Y VPWR VGND\n"
        "M1 A A VGND VGND nfet W=0.65U L=0.15U\n"
        "M2 A A VPWR VPWR pfet W=1.0U L=0.15U\n"
        "M3 Y A VGND VGND nfet W=0.65U L=0.15U\n"
        "M4 Y A VPWR VPWR pfet W=1.0U L=0.15U\n"
        ".ends\n"
    )
    reference = tmp_path / "ref.spice"
    reference.write_text(
        ".subckt buf2 A Y VPWR VGND\n"
        "M1 MID A VGND VGND nfet W=0.65U L=0.15U\n"
        "M2 MID A VPWR VPWR pfet W=1.0U L=0.15U\n"
        "M3 Y MID VGND VGND nfet W=0.65U L=0.15U\n"
        "M4 Y MID VPWR VPWR pfet W=1.0U L=0.15U\n"
        ".ends\n"
    )
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"netlist": str(layout), "top": "buf2"},
                "reference": {"netlist": str(reference), "top": "buf2"},
            }
        )
    )

    report = run_lvs(str(request))

    (merged,) = _entries(report, "net.merged")
    assert merged["net"]["layout_circuit"] is None  # no layout net on the row
    assert merged["net"]["reference_circuit"] == "BUF2"
    rows = _net_rows(report)
    assert report["net_correspondence"] and len(rows) > 1
    assert all(row["layout_anchor"] is None for row in rows)
    assert all(row["reference_anchor"] is None for row in rows)
    for row in report["net_correspondence"]:
        assert (row["layout_circuit"], row["reference_circuit"]) == ("BUF2", "BUF2")


# --------------------------------------------------------------------------- #
# Schema and rerun
# --------------------------------------------------------------------------- #


def test_reports_validate_against_the_shipped_schema(repo, inverters):
    jsonschema = pytest.importorskip("jsonschema")
    report = run_lvs(_inverter_request(repo, inverters["split"], inverters["strapped"]))
    assert report["mismatches"] and report["net_correspondence"]

    jsonschema.validate(report, _SCHEMA, cls=jsonschema.Draft202012Validator)
    # The keys are declared, optional, and typed: an anchor that is not an
    # object is rejected, and a row without any of them is still valid.
    rows = _net_rows(report)
    for row in rows:
        assert all(key in row for key in _NEW_KEYS)
    broken = json.loads(json.dumps(report))
    broken["net_correspondence"][0]["layout_anchor"] = "TOP"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(broken, _SCHEMA, cls=jsonschema.Draft202012Validator)
    legacy = json.loads(json.dumps(report))
    for row in _net_rows(legacy):
        for key in _NEW_KEYS:
            row.pop(key)
    jsonschema.validate(legacy, _SCHEMA, cls=jsonschema.Draft202012Validator)


def _commit_report(repo: Path, inverters: dict[str, str]) -> Path:
    request = _inverter_request(repo, inverters["split"], inverters["strapped"])
    report = repo / "report.json"
    assert main(["lvs", request, "-o", str(report)]) == lvs_cmd.EXIT_MISMATCH
    return report


def test_rerun_tolerates_a_version_3_report_without_the_new_keys(
    repo, inverters, capsys
):
    """A report committed before #9810 never carried the keys, so it cannot
    have drifted in them: the rerun still replays it as ``match``."""
    path = _commit_report(repo, inverters)
    capsys.readouterr()
    committed = json.loads(path.read_text())
    for row in _net_rows(committed):
        for key in _NEW_KEYS:
            row.pop(key)
    path.write_text(json.dumps(committed))

    code = main(["lvs", "--check", str(path), "--rerun", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert (payload["status"], payload["drift"]) == ("match", [])
    assert all(key in row for row in _net_rows(payload["fresh"]) for key in _NEW_KEYS)


@pytest.mark.parametrize(
    ("edit", "field"),
    [
        (
            lambda net: net["layout_anchor"]["bbox_um"].__setitem__("left", 9.0),
            "layout_anchor.bbox_um.left",
        ),
        (lambda net: net.__setitem__("layout_circuit", "OTHER"), "layout_circuit"),
    ],
    ids=["anchor", "circuit"],
)
def test_rerun_compares_the_keys_a_report_does_carry(repo, inverters, edit, field):
    path = _commit_report(repo, inverters)
    committed = json.loads(path.read_text())
    index, entry = next(
        (i, m) for i, m in enumerate(committed["mismatches"]) if m["net"]
    )
    edit(entry["net"])
    path.write_text(json.dumps(committed))

    result = rerun_lvs_report(str(path))

    assert result["status"] == "drifted"
    fields = [d["field"] for d in result["drift"]]
    assert fields[0] == f"mismatches.{index}.net.{field}"
    # A row moved to another circuit scopes the anonymous devices it names
    # apart from their other rows, so their canonical names move too (issue
    # #10819); nothing else does.
    assert all(f.endswith("layout_structural_id") for f in fields[1:])


# --------------------------------------------------------------------------- #
# Units: registry, pair, rerun rule
# --------------------------------------------------------------------------- #


class _Named:
    """A stand-in logger net: a name, and optionally a cluster."""

    def __init__(self, name: str, cluster_id: int | None = None) -> None:
        self._name = name
        if cluster_id is not None:
            self.cluster_id = cluster_id

    def expanded_name(self) -> str:
        return self._name


class _Locations:
    """A stand-in ``LayoutNetLocations`` that reports a fixed anchor."""

    def locate(self, net: Any) -> dict[str, Any] | None:
        return {"cell": "TOP", "layer": 67, "datatype": 20, "bbox_um": {"left": 1.0}}


def test_record_circuit_nets_remembers_each_scope_s_circuits_first_name_wins():
    netlist = kdb.Netlist()
    for name in ("LEAF", "TOP"):
        circuit = kdb.Circuit()
        circuit.name = name
        netlist.add(circuit)
    leaf, top = netlist.circuit_by_name("LEAF"), netlist.circuit_by_name("TOP")
    registry, counters = new_registry()

    record_circuit_nets(registry, counters, "layout", 1, leaf)
    record_circuit_nets(registry, counters, "reference", 1, top)
    record_circuit_nets(registry, counters, "layout", 1, top)  # re-entered scope

    assert registry.circuits == {("layout", 1): "LEAF", ("reference", 1): "TOP"}
    assert circuit_of(registry, "layout", (1, "A")) == "LEAF"
    assert circuit_of(registry, "reference", (1, "A")) == "TOP"
    for missing in (None, (2, "A")):
        assert circuit_of(registry, "layout", missing) is None
    assert circuit_of(None, "layout", (1, "A")) is None


def test_pair_reports_circuits_from_the_scope_and_anchors_only_the_layout_net():
    registry, _ = new_registry()
    registry.circuits.update({("layout", 3): "LAYOUT_TOP", ("reference", 3): "REF_TOP"})
    keys = ((3, "A"), (3, "B"))

    row = pair(registry, _Named("A", 7), _Named("B"), keys, _Locations())  # type: ignore[arg-type]

    assert row["layout_circuit"] == "LAYOUT_TOP"
    assert row["reference_circuit"] == "REF_TOP"
    assert row["layout_anchor"]["layer"] == 67
    assert row["reference_anchor"] is None
    # Without a handle the layout side says so with null -- the key stays.
    bare = pair(registry, _Named("A", 7), _Named("B"), keys)
    assert bare["layout_anchor"] is None and "layout_anchor" in bare
    # A one-sided row has nothing to anchor or to place.
    one_sided = pair(registry, None, _Named("B"), (None, (3, "B")), _Locations())  # type: ignore[arg-type]
    assert [one_sided[k] for k in ("layout_circuit", "layout_anchor")] == [None, None]
    assert anchor_of(_Locations(), None) is None  # type: ignore[arg-type]


def test_locate_hands_out_independent_copies_and_a_stand_in_has_no_location():
    handle = LayoutNetLocations()
    assert handle.locate(_Named("A", 7)) is None  # unbound
    handle._l2n = object()  # type: ignore[assignment]  # bound, but nothing to scan
    handle._memo[7] = {"cell": "TOP", "bbox_um": {"left": 1.0}}

    first, second = handle.locate(_Named("A", 7)), handle.locate(_Named("B", 7))

    assert first == second and first is not second
    assert first["bbox_um"] is not second["bbox_um"]  # type: ignore[index]
    assert handle.locate(_Named("A")) is None  # no cluster at all
    assert handle.locate(_Named("A", 0)) is None  # KLayout's "no cluster" sentinel


def _row(**keys: Any) -> dict[str, Any]:
    return {"layout": "A", "reference": "A", **keys}


def test_rerun_excludes_skip_only_keys_the_committed_row_lacks():
    committed = {
        "mismatches": [{"net": _row()}, {"net": _row(layout_circuit="TOP")}, {}],
        "net_correspondence": [_row(), _row(layout_anchor=None)],
    }
    fresh = {
        "mismatches": [
            {"net": _row(**NULL_NET_ANCHORS)},
            {"net": _row(**NULL_NET_ANCHORS)},
            {"net": None},
        ],
        "net_correspondence": [_row(**NULL_NET_ANCHORS), _row(**NULL_NET_ANCHORS)],
    }

    excluded = circuit_anchor_rerun_excludes(committed, fresh)

    assert excluded == {
        *(("mismatches", "0", "net", key) for key in _NEW_KEYS),
        *(
            ("mismatches", "1", "net", key)
            for key in _NEW_KEYS
            if key != "layout_circuit"
        ),
        *(("net_correspondence", "0", key) for key in _NEW_KEYS),
        *(
            ("net_correspondence", "1", key)
            for key in _NEW_KEYS
            if key != "layout_anchor"
        ),
    }


def test_rerun_excludes_leave_a_length_change_to_drift_whole():
    committed = {"mismatches": [{"net": _row()}], "net_correspondence": []}
    fresh = {"mismatches": [{"net": _row(**NULL_NET_ANCHORS)}] * 2}

    assert circuit_anchor_rerun_excludes(committed, fresh) == set()
    assert circuit_anchor_rerun_excludes({}, {}) == set()
