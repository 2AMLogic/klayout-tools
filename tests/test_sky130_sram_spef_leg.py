"""Tests for `scripts/_sky130_sram_spef_leg.py`, the in-venv leg runner of the
sky130 SRAM `post_route_spef` live benchmark (issue #9372).

The leg runs the real ``klt place-and-route`` in process and keeps what the
command drops: the stage timing of the ``post_route_spef`` pass's own
``run_extract`` call. Here the flow runs over the suite's stubbed engine and
a fake PDK (the OpenROAD session is faked, as in ``tests/test_place_and_route.py``),
and the wrapper around ``run_extract`` is exercised both over that stub and
over the real extractor on the macro fixture of
``tests/test_place_and_route_spef_macro_extraction.py``.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from klayout_tools import extract as extract_module
from test_place_and_route import (
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success_with_post_route_spef,
)
from test_place_and_route_spef_macro_extraction import _make_routed_macro_layout

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"


def _load(name: str):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


leg = _load("_sky130_sram_spef_leg")

_TIMING = {
    "stages": {"l2n_extract_netlist": 28.1, "parasitics_compute": 1675.8},
    "total_seconds": 1800.4,
    "unattributed_seconds": 96.5,
}


# -- the wrapper around run_extract --------------------------------------------


def test_the_wrapper_keeps_a_real_extraction_s_timing_and_call(tmp_path):
    """Over the real ``run_extract`` on the macro fixture: the call is made
    with ``progress`` forced on, and the wrapper keeps the ``timing`` object
    and the report fields the pass would otherwise drop."""
    gds = tmp_path / "TOP.gds"
    _make_routed_macro_layout().write(str(gds))
    captured: dict = {}

    with leg.narrated_extraction(captured):
        wrapper = extract_module.run_extract
        report = extract_module.run_extract(
            str(gds), "sky130", parasitics=True, top="TOP", def_net_names=True
        )

    assert captured["call"]["progress"] is True
    assert captured["call"]["parasitics"] is True
    assert captured["call"]["def_net_names"] is True
    assert captured["timing"] == report["timing"]
    assert captured["timing"]["stages"]["parasitics_compute"] > 0
    assert captured["report"] == {
        "status": report["status"],
        "device_count": report["device_count"],
        "net_count": report["net_count"],
        "abstracted_cells": report["abstracted_cells"],
    }
    assert captured["parasitics"] == report["parasitics"]
    assert captured["wall_s"] > 0
    # ...and the name is the extractor's own again afterwards.
    assert extract_module.run_extract is not wrapper


def test_the_wrapper_forces_progress_on_a_call_that_did_not_ask_for_it(
    tmp_path, monkeypatch
):
    seen: dict = {}

    def fake(path, deck_name, **kwargs):
        seen.update(kwargs)
        return {"timing": _TIMING, "device_count": 0}

    monkeypatch.setattr(extract_module, "run_extract", fake)
    captured: dict = {}
    with leg.narrated_extraction(captured):
        extract_module.run_extract("a.gds", "sky130", parasitics=True, progress=False)

    assert seen["progress"] is True
    assert captured["timing"] == _TIMING
    assert extract_module.run_extract is fake


def test_a_failing_extraction_is_noted_and_the_name_restored(monkeypatch):
    def fake(path, deck_name, **kwargs):
        raise extract_module.ExtractError("no devices here")

    monkeypatch.setattr(extract_module, "run_extract", fake)
    captured: dict = {}
    with pytest.raises(extract_module.ExtractError), leg.narrated_extraction(captured):
        extract_module.run_extract("a.gds", "sky130")

    assert captured["error"] == "ExtractError: no devices here"
    assert "timing" not in captured
    assert extract_module.run_extract is fake


def test_the_recorded_call_keeps_flags_and_counts_not_whole_collections():
    call = leg._keep_call(
        {
            "top": "top",
            "parasitics": True,
            "spef_output": "/w/top_route.spef",
            "declared_pins": frozenset({"clk", "rst_n"}),
            "def_net_connections": {"clk": [("u", "CLK")]},
            "abstract_cell_patterns": ("a", "b", "c", "d", "e"),
            "abstract_cell_lef_paths": ("/lef/a", "/lef/b"),
            "pdk_root": None,
            "output": "/w/top_route_parasitics.spice",
        }
    )

    assert call == {
        "progress": True,
        "top": "top",
        "parasitics": True,
        "spef_output": "/w/top_route.spef",
        "declared_pins": {"count": 2, "first": ["clk", "rst_n"]},
        "def_net_connections": {"count": 1, "first": ["clk"]},
        "abstract_cell_patterns": {"count": 5, "first": ["a", "b", "c"]},
        "abstract_cell_lef_paths": ["/lef/a", "/lef/b"],
    }


# -- run_leg over the stubbed flow ---------------------------------------------


def _stub_extraction(monkeypatch, *, seen: list) -> None:
    """The pass's ``run_extract`` over the fake PDK: writes the SPEF the
    stubbed OpenSTA session reads and reports a timing of its own."""

    def fake(path, deck_name, **kwargs):
        seen.append(kwargs)
        Path(kwargs["spef_output"]).write_text("*D_NET A 1.0\n*END\n")
        return {
            "timing": _TIMING,
            "status": "extracted",
            "device_count": 0,
            "net_count": 3,
            "abstracted_cells": [],
            "parasitics": {"nets": [{"net": name} for name in ("A", "B", "CLK")]},
        }

    monkeypatch.setattr(extract_module, "run_extract", fake)


def test_run_leg_keeps_the_pass_s_timing_under_a_completed_flow(tmp_path, monkeypatch):
    request = _setup_success_env(
        tmp_path, monkeypatch, post_route_spef=True, post_route_sdf=True
    )
    _stub_openroad_success_with_post_route_spef(monkeypatch, writes_sdf=True)
    _stub_merge_def_to_gds(monkeypatch)
    seen: list = []
    _stub_extraction(monkeypatch, seen=seen)
    out = tmp_path / "leg"

    result = leg.run_leg(Path(request), out, resume=False)

    assert result["exit_code"] == 0
    assert result["argv"][0] == "place-and-route"
    assert "--resume" not in result["argv"]
    assert result["response"]["status"] == "ok"
    assert result["response"]["stage_reached"] == "route"
    assert result["response"]["spef_sta"]["annotation_complete"] is True
    assert result["error"] is None
    # The pass's call, as the pass made it: one extraction, narrated.
    assert len(seen) == 1
    assert seen[0]["progress"] is True
    assert seen[0]["parasitics"] is True and seen[0]["def_net_names"] is True
    assert result["extraction"]["timing"] == _TIMING
    assert result["extraction"]["report"]["device_count"] == 0
    assert result["klt"]["version"]
    # ...and its documents, for the driver to hash and ship.
    assert json.loads((out / "response.json").read_text())["status"] == "ok"
    assert json.loads((out / "parasitics.json").read_text())["nets"][0] == {"net": "A"}
    assert not (out / "error.json").exists()


def test_run_leg_passes_resume_through_to_the_command(tmp_path, monkeypatch):
    import klayout_tools.cli as cli

    request = _setup_success_env(tmp_path, monkeypatch, post_route_spef=True)
    _stub_openroad_success_with_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    _stub_extraction(monkeypatch, seen=[])
    recorded: list = []
    real_main = cli.main

    def spy(argv):
        recorded.append(argv)
        return real_main(argv)

    monkeypatch.setattr(cli, "main", spy)
    leg.run_leg(Path(request), tmp_path / "leg", resume=True)

    assert recorded[0] == [
        "place-and-route",
        request,
        "--pdk",
        "sky130A",
        "--backend",
        "local",
        "--format",
        "json",
        "--resume",
    ]
    assert recorded[-1][0] == "version"  # the leg's own identity, asked last


def test_run_leg_records_a_refusal_and_its_envelope(tmp_path, monkeypatch):
    """A request the flow refuses before any engine runs: the leg exits as
    the command did and keeps the error envelope, with no extraction timed."""
    request = _setup_success_env(tmp_path, monkeypatch, post_route_spef=True)
    Path(tmp_path, "gcd_synth.v").unlink()
    out = tmp_path / "leg"

    result = leg.run_leg(Path(request), out, resume=False)

    assert result["exit_code"] == 1
    assert result["response"]["status"] is None
    assert result["extraction"]["timing"] is None
    assert "gcd_synth.v" in json.dumps(result["error"])
    assert json.loads((out / "error.json").read_text())["error"] == result["error"]


def test_main_writes_the_leg_document_and_exits_with_the_leg(tmp_path, monkeypatch):
    request = _setup_success_env(tmp_path, monkeypatch, post_route_spef=True)
    _stub_openroad_success_with_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    _stub_extraction(monkeypatch, seen=[])
    out = tmp_path / "leg"

    assert leg.main(["--request", request, "--output-dir", str(out)]) == 0

    saved = json.loads((out / "leg.json").read_text())
    assert saved["exit_code"] == 0
    assert saved["extraction"]["timing"] == _TIMING
