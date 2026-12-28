"""Reroute-and-verify compaction on the shared composition path (#11307).

The search loop is exercised against a compose-report stand-in so each
outcome is reached deterministically: a candidate that verifies, a candidate
the verification rejects, a back-off that finds the smallest accepted channel,
a baseline that is already tight, and a baseline that does not verify. The
real-deck acceptance (a padded SKY130 block, both entry points) lives in
``tests/test_layout_plan_mixed_sky130_block.py``.
"""

import gzip
import json
from importlib.util import find_spec
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import verified_compaction as vc
from klayout_tools.gen_compose import GenComposeError
from klayout_tools.placement_compaction import Abutment, Containment
from klayout_tools.verified_compaction import (
    MAX_SEARCH_STEPS,
    REJECTED,
    compact_composition,
)
from klayout_tools.verified_compaction_problem import (
    CompactionInputs,
    SolverInputs,
)

requires_optimizer = pytest.mark.skipif(
    find_spec("z3") is None, reason="placement optimizer needs the compaction extra"
)

_DBU = 0.001
_MATCH = {"status": "match", "body_verification": {"status": "verified"}}
_CLEAN = {"status": "clean", "violation_count": 0, "coverage": {"skipped": []}}


class Composer:
    """A compose-report stand-in: three 2um x 2um blocks ``a``, ``b``, ``c``
    placed at the request's explicit origins, each trial's geometry written to
    its own output. ``lvs`` accepts a stream only when it is at least
    ``width_floor_um`` wide."""

    def __init__(self, width_floor_um: float = 0.0) -> None:
        self.width_floor_um = width_floor_um
        self.streams: list[bytes] = []
        self.route_width = 0.0
        self.trials: list[dict[str, dict[str, float]]] = []

    def __call__(self, request: dict, request_dir=None) -> dict:
        origins = request["placement"].get("origins_um") or {
            block["id"]: {"x": 0.0, "y": 0.0} for block in request["blocks"]
        }
        output = request["options"]["output"]
        layout = kdb.Layout()
        layout.dbu = _DBU
        cell = layout.create_cell(request["options"]["cell_name"])
        for origin in origins.values():
            x, y = origin["x"], origin["y"]
            cell.shapes(layout.layer(1, 0)).insert(kdb.DBox(x, y, x + 2, y + 2))
        if self.trials and self.route_width:
            cell.shapes(layout.layer(2, 0)).insert(
                kdb.DBox(0, 0, self.route_width, 0.2)
            )
        layout.write(output)
        self.streams.append(Path(output).read_bytes())
        self.trials.append(origins)
        blocks = [
            {
                "id": name,
                "offset_um": dict(origin),
                "bbox_um": {
                    "x0": origin["x"],
                    "y0": origin["y"],
                    "x1": origin["x"] + 2.0,
                    "y1": origin["y"] + 2.0,
                },
            }
            for name, origin in origins.items()
        ]
        boxes = [block["bbox_um"] for block in blocks]
        return {
            "cell_name": request["options"]["cell_name"],
            "gds_path": output,
            "pdk": {"variant": "sky130A"},
            "dbu_um": _DBU,
            "bbox_um": {
                "x0": min(b["x0"] for b in boxes),
                "y0": min(b["y0"] for b in boxes),
                "x1": max(b["x1"] for b in boxes),
                "y1": max(b["y1"] for b in boxes),
            },
            "blocks": blocks,
            "unrouted_nets": [],
        }

    @staticmethod
    def width(gds_path: str) -> float:
        layout = kdb.Layout()
        layout.read(gds_path)
        return layout.top_cell().bbox().width() * layout.dbu

    def lvs(self, payload: str) -> dict:
        layout = json.loads(payload)["layout"]["file"]
        accepted = self.width(layout) >= self.width_floor_um
        return {**_MATCH, "status": "match" if accepted else "mismatch"}


def _request(output: str, gap: float = 3.0) -> dict:
    """``a``, ``b``, ``c`` in a row of 2um blocks separated by ``gap``."""
    return {
        "blocks": [
            {"id": name, "cell": {"gds_path": f"{name}.gds", "cell_name": name}}
            for name in "abc"
        ],
        "placement": {
            "strategy": "explicit",
            "order": ["a", "b", "c"],
            "origins_um": {
                name: {"x": (2.0 + gap) * i, "y": 0.0} for i, name in enumerate("abc")
            },
        },
        "connectivity": [
            {
                "net": "n1",
                "pins": [{"block": "a", "port": "p"}, {"block": "b", "port": "p"}],
            },
            {
                "net": "n2",
                "pins": [{"block": "b", "port": "q"}, {"block": "c", "port": "q"}],
            },
        ],
        "routing": {"layer_role": "metal", "width_um": 0.17},
        "options": {"cell_name": "block_0", "output": output},
    }


def _inputs() -> CompactionInputs:
    return CompactionInputs(clearance_um=dict.fromkeys("abc", 0.4))


@pytest.fixture()
def engines(monkeypatch):
    """Curated-deck and economy stand-ins; LVS is each test's own verdict."""
    decks = []

    def drc(gds_path, deck):
        decks.append(deck)
        return dict(_CLEAN)

    monkeypatch.setattr(vc, "run_drc", drc)
    monkeypatch.setattr(
        vc,
        "economy_report",
        lambda path, top=None, critical_paths=False: {
            "critical_paths": {
                "critical_path_x": {"span_um": 1.0},
                "critical_path_y": None,
            }
        },
    )
    return decks


def _compact(
    tmp_path, monkeypatch, composer, filename="block_0.gds", **request_options
):
    request = _request(str(tmp_path / filename), **request_options)
    monkeypatch.setattr(vc, "run_lvs", composer.lvs)
    report = compact_composition(
        request,
        str(tmp_path),
        composer,
        inputs=_inputs(),
        reference={"netlist": "ref.spice"},
        error=GenComposeError,
    )
    return request, report


@requires_optimizer
def test_smallest_verified_candidate_is_published(tmp_path, engines, monkeypatch):
    composer = Composer()
    request, report = _compact(tmp_path, monkeypatch, composer)
    block = report["compaction"]
    assert block["status"] == "compacted"
    assert (block["candidates_considered"], block["candidates_rejected"]) == (1, 0)
    assert block["search_steps"] == 1
    # a-b-c at the 0.4um clearance: 2 + 0.4 + 2 + 0.4 + 2 = 6.8um wide.
    assert block["area_before_um2"] == pytest.approx(12.0 * 2.0)
    assert block["area_after_um2"] == pytest.approx(6.8 * 2.0)
    assert block["area_reduction_fraction"] == pytest.approx(1.0 - 6.8 / 12.0)
    assert report["bbox_um"]["x1"] - report["bbox_um"]["x0"] == pytest.approx(6.8)
    assert report["gds_path"] == request["options"]["output"]
    assert Composer.width(report["gds_path"]) == pytest.approx(6.8)
    assert block["critical_path_x"] == {"span_um": 1.0}
    assert block["critical_path_y"] is None
    # the baseline and the candidate are each verified against the curated deck
    assert engines == ["sky130", "sky130"]


@requires_optimizer
def test_rejected_minimum_floors_back_off_by_bisection(tmp_path, engines, monkeypatch):
    # Channels under 10um wide fail verification: the minimum floors (6.8um)
    # and half-way back (9.4um) are rejected, three quarters (10.7um) verifies
    # and the last step bisects to 10.05um, the smallest width accepted.
    composer = Composer(width_floor_um=10.0)
    request, report = _compact(tmp_path, monkeypatch, composer)
    block = report["compaction"]
    assert block["status"] == "compacted"
    assert block["search_steps"] == MAX_SEARCH_STEPS
    assert Composer.width(report["gds_path"]) == pytest.approx(10.05)
    widths = [
        max(o["x"] for o in t.values()) + 2.0 - min(o["x"] for o in t.values())
        for t in composer.trials
    ]
    assert widths == pytest.approx([12.0, 6.8, 9.4, 10.7, 10.05])
    assert block["candidates_rejected"] == 2
    assert [r.split(":")[0] for r in block["rejections"]] == [
        "candidate 1 at back-off 0",
        "candidate 2 at back-off 0.5",
    ]
    assert all(
        r.endswith("LVS status is mismatch, not match") for r in block["rejections"]
    )


@requires_optimizer
def test_every_candidate_rejected_publishes_the_verified_baseline(
    tmp_path, engines, monkeypatch
):
    composer = Composer(width_floor_um=12.0)
    request, report = _compact(tmp_path, monkeypatch, composer, "candidate_1.gds")
    block = report["compaction"]
    assert (block["status"], block["reason"]) == ("no_candidate", REJECTED)
    assert block["area_reduction_fraction"] == 0.0
    assert block["area_before_um2"] == block["area_after_um2"] == pytest.approx(24.0)
    assert block["candidates_considered"] == block["candidates_rejected"] == 4
    assert block["search_steps"] == MAX_SEARCH_STEPS
    assert len(block["rejections"]) == 4
    # The baseline's own stream, byte for byte, is what got published.
    assert Path(request["options"]["output"]).read_bytes() == composer.streams[0]
    assert report["bbox_um"]["x1"] == pytest.approx(12.0)


@requires_optimizer
def test_already_tight_baseline_is_published_unchanged(tmp_path, engines, monkeypatch):
    composer = Composer()
    request, report = _compact(tmp_path, monkeypatch, composer, gap=0.4)
    block = report["compaction"]
    assert (block["status"], block["reason"]) == ("no_candidate", "already_tight")
    assert block["area_reduction_fraction"] == 0.0
    assert (block["candidates_considered"], block["search_steps"]) == (0, 1)
    assert len(composer.trials) == 1
    assert Path(request["options"]["output"]).read_bytes() == composer.streams[0]


@requires_optimizer
def test_array_placement_keeps_its_pitch(tmp_path, engines, monkeypatch):
    composer = Composer()
    request = _request(str(tmp_path / "block_0.gds"))
    request["blocks"] = request["blocks"][:1]
    request["placement"] = {
        "strategy": "array",
        "order": ["a"],
        "rows": 2,
        "cols": 2,
        "row_pitch_um": 2.4,
        "col_pitch_um": 2.4,
    }
    monkeypatch.setattr(vc, "run_lvs", composer.lvs)
    report = compact_composition(
        request,
        str(tmp_path),
        composer,
        inputs=_inputs(),
        reference={},
        error=GenComposeError,
    )
    assert (report["compaction"]["status"], report["compaction"]["reason"]) == (
        "no_candidate",
        "already_tight",
    )
    assert report["compaction"]["candidates_considered"] == 0
    assert len(composer.trials) == 1


def test_unrouted_baseline_is_an_error_before_any_search(
    tmp_path, engines, monkeypatch
):
    def unrouted(request, request_dir=None):
        return {**Composer()(request, request_dir), "unrouted_nets": ["VDD33", "GND"]}

    request = _request(str(tmp_path / "block_0.gds"))
    request.pop("routing")
    with pytest.raises(
        GenComposeError,
        match="2 unrouted net\\(s\\): 'VDD33', 'GND'.*nothing was routed",
    ):
        compact_composition(
            request,
            str(tmp_path),
            unrouted,
            inputs=_inputs(),
            reference={},
            error=GenComposeError,
        )
    assert not Path(request["options"]["output"]).exists()


def test_failed_baseline_verification_is_an_error(tmp_path, engines, monkeypatch):
    monkeypatch.setattr(vc, "run_lvs", lambda payload: {"status": "mismatch"})
    request = _request(str(tmp_path / "block_0.gds"))
    with pytest.raises(
        GenComposeError,
        match="no smaller candidate can be accepted -- LVS status is mismatch",
    ):
        compact_composition(
            request,
            str(tmp_path),
            Composer(),
            inputs=_inputs(),
            reference={},
            error=GenComposeError,
        )
    assert not Path(request["options"]["output"]).exists()


@requires_optimizer
def test_solver_refusal_is_the_callers_error(tmp_path, engines, monkeypatch):
    composer = Composer()
    monkeypatch.setattr(vc, "run_lvs", composer.lvs)
    request = _request(str(tmp_path / "block_0.gds"))
    inputs = CompactionInputs(
        dict.fromkeys("abc", 0.4), containments=(Containment("a", "c"),)
    )
    with pytest.raises(
        GenComposeError,
        match="options.compact: containments\\[0\\].*'c' must be inside 'a'",
    ):
        compact_composition(
            request,
            str(tmp_path),
            composer,
            inputs=inputs,
            reference={},
            error=GenComposeError,
        )
    assert not Path(request["options"]["output"]).exists()


@requires_optimizer
def test_missing_optimizer_is_a_structured_error(tmp_path, engines, monkeypatch):
    def missing(*args, **kwargs):
        raise RuntimeError("Placement compaction requires klayout-tools[compaction]")

    monkeypatch.setattr(
        "klayout_tools.verified_compaction_problem.solve_compaction", missing
    )
    composer = Composer()
    monkeypatch.setattr(vc, "run_lvs", composer.lvs)
    request = _request(str(tmp_path / "block_0.gds"))
    with pytest.raises(
        GenComposeError,
        match="options.compact: Placement compaction requires klayout-tools",
    ):
        compact_composition(
            request,
            str(tmp_path),
            composer,
            inputs=_inputs(),
            reference={},
            error=GenComposeError,
        )


def test_output_naming_a_block_stream_is_refused_before_any_trial(tmp_path, engines):
    request = _request(str(tmp_path / "a.gds"))
    with pytest.raises(
        GenComposeError, match="must differ from the gds_path of block 'a'"
    ):
        compact_composition(
            request,
            str(tmp_path),
            Composer(),
            inputs=_inputs(),
            reference={},
            error=GenComposeError,
        )
    assert not Path(request["options"]["output"]).exists()


@requires_optimizer
@pytest.mark.parametrize("width", [12.0, 13.0])
def test_route_overhang_keeps_baseline_on_tie_or_growth(
    tmp_path, engines, monkeypatch, width
):
    composer = Composer()
    composer.route_width = width
    _, report = _compact(tmp_path, monkeypatch, composer)
    assert len(composer.trials) > 1
    assert report["compaction"]["area_after_um2"] == pytest.approx(24.0)
    assert report["compaction"]["reason"] == REJECTED
    assert "routed area did not decrease" in report["compaction"]["rejections"][0]
    assert Path(report["gds_path"]).read_bytes() == composer.streams[0]


@requires_optimizer
def test_winner_preserves_compound_extension(tmp_path, engines, monkeypatch):
    composer = Composer()
    _, report = _compact(tmp_path, monkeypatch, composer, "out.oas.gz")
    assert report["compaction"]["status"] == "compacted"

    with gzip.open(report["gds_path"]) as stream:
        assert stream.read(13) == b"%SEMI-OASIS\r\n"


def test_reference_alias_refused_before_composition(tmp_path):
    ref = tmp_path / "ref.spice"
    ref.write_text("reference")
    output = tmp_path / "alias.gds"
    output.hardlink_to(ref)
    composer = Composer()
    with pytest.raises(GenComposeError, match="reference netlist"):
        compact_composition(
            _request(str(output)),
            str(tmp_path),
            composer,
            inputs=_inputs(),
            reference={"netlist": str(ref)},
            error=GenComposeError,
        )
    assert not composer.trials
    assert ref.read_text() == "reference"


@requires_optimizer
def test_publish_error_preserves_existing_stream(tmp_path, engines, monkeypatch):
    output = tmp_path / "block_0.gds"
    output.write_bytes(b"old")

    def fail(source, target):
        raise OSError("rename failed")

    monkeypatch.setattr(vc.os, "replace", fail)
    with pytest.raises(GenComposeError, match="cannot publish.*rename failed"):
        _compact(tmp_path, monkeypatch, Composer())
    assert output.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [output]


@pytest.mark.parametrize("constraint", ["nested", "declared", "abutment", "rigid"])
def test_connected_held_pair_has_no_floor(tmp_path, constraint):
    request = _request(str(tmp_path / "test.gds"))
    baseline = Composer()(request)
    inputs = CompactionInputs(clearance_um={})
    if constraint in ("nested", "declared"):
        baseline["blocks"][1]["bbox_um"] = {
            "x0": -1.0,
            "y0": -1.0,
            "x1": 8.0,
            "y1": 3.0,
        }
        if constraint == "declared":
            inputs = CompactionInputs({}, containments=(Containment("b", "a"),))
    elif constraint == "abutment":
        inputs = CompactionInputs({}, abutments=(Abutment("b", "a", "left", 0),))
    else:
        inputs = CompactionInputs({}, rigid_pairs=(("b", "a"),))
    problem = SolverInputs(request, baseline, inputs)
    assert ("a", "b") not in {(floor.a, floor.b) for floor in problem.channel_floors}
    assert ("b", "c") in problem.ranges
    if find_spec("z3") is not None:
        assert problem.solve(0).status == "compacted"
