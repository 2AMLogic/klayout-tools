"""``klt place-and-route`` with ``post_route_spef_engine: "openrcx"`` (issue
#12654), on a stubbed engine. The live half is
``tests/test_place_and_route_spef_openrcx_live.py``."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from helpers.openrcx_pnr_fakes import (
    ARTIFACTS,
    NETS,
    openrcx_env,
    pdk_rules,
    write_rules,
)
from klayout_tools import (
    place_and_route,
    place_and_route_base,
    place_and_route_batch,
    place_and_route_search,
)
from klayout_tools._openroad_input_mounts import tcl_words
from klayout_tools.cli import main
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from test_place_and_route import _write_macro_lef

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

STAGES = list(place_and_route.STAGE_ORDER)


def _sha(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _edit(tmp_path: Path, **fields) -> None:
    """Change the request on disk; ``None`` removes a field."""
    path = tmp_path / "request.json"
    request = {**json.loads(path.read_text()), **fields}
    path.write_text(json.dumps({k: v for k, v in request.items() if v is not None}))


def _refused(request_path: str, engine, match: str) -> str:
    """The request fails, and nothing ran: no stage, no extraction."""
    with pytest.raises(PlaceAndRouteError, match=match) as caught:
        run_place_and_route(request_path)
    assert engine.scripts == []
    assert engine.extract_calls == []
    return str(caught.value)


def _script(tmp_path: Path, name: str) -> list[list[str]]:
    lines = (tmp_path / ARTIFACTS / name).read_text(encoding="utf-8").splitlines()
    return [list(tcl_words(line)) for line in lines]


# --- request fields ---------------------------------------------------------


def test_naming_the_default_engine_changes_nothing(tmp_path, monkeypatch):
    request_path, engine = openrcx_env(
        tmp_path, monkeypatch, post_route_spef_engine=None
    )
    omitted = run_place_and_route(request_path)["spef_sta"]
    _edit(tmp_path, post_route_spef_engine="klt")
    named = run_place_and_route(request_path)["spef_sta"]

    assert named == omitted
    assert not {"engine", "rules_path", "rules_content_hash"} & set(omitted)
    assert len(engine.extract_calls) == 2
    assert not any(name.startswith("openrcx_") for name in engine.scripts)


@pytest.mark.parametrize(
    "fields, match",
    [
        ({"post_route_spef_engine": "magic"}, "must be one of: klt, openrcx"),
        ({"post_route_spef_engine": ["openrcx"]}, "must be one of: klt, openrcx"),
        ({"post_route_spef_engine": "magic", "post_route_spef": False}, "one of"),
        ({"post_route_spef_rules": ""}, "must be a non-empty string"),
        (
            {"post_route_spef_rules": "rules.nom", "post_route_spef_engine": None},
            "requires request.post_route_spef_engine: 'openrcx'",
        ),
        ({"post_route_spef": False, "post_route_sdf": True}, "post_route_sdf requires"),
    ],
)
def test_bad_request_fields_are_refused(tmp_path, monkeypatch, fields, match):
    request_path, engine = openrcx_env(tmp_path, monkeypatch, **fields)
    _refused(request_path, engine, match)


def test_spef_stays_opt_in_and_null_before_route(tmp_path, monkeypatch):
    """Selecting the engine requests nothing, so no rules file is needed."""
    request_path, engine = openrcx_env(tmp_path, monkeypatch, post_route_spef=None)
    assert run_place_and_route(request_path)["spef_sta"] is None

    write_rules(pdk_rules(tmp_path, "nom"), 1.0)
    _edit(tmp_path, post_route_spef=True, target_stage="cts")
    assert run_place_and_route(request_path)["spef_sta"] is None
    assert not any(name.startswith("openrcx_") for name in engine.scripts)


# --- which rules file -------------------------------------------------------


@pytest.mark.parametrize(
    "shipped, expected",
    [
        (["nom", "nom.magic"], "nom"),
        (["nom.calibre", "nom.magic", "nom.spef_extractor"], "nom.calibre"),
        (["nom.magic", "nom.spef_extractor", "max.calibre"], "nom.spef_extractor"),
    ],
)
def test_the_pdk_rules_file_is_the_flavour_librelane_selects(
    tmp_path, monkeypatch, shipped, expected
):
    request_path, _ = openrcx_env(tmp_path, monkeypatch)
    for index, name in enumerate(shipped):
        write_rules(pdk_rules(tmp_path, name), index)

    spef_sta = run_place_and_route(request_path)["spef_sta"]

    assert spef_sta["rules_path"] == str(pdk_rules(tmp_path, expected))
    assert spef_sta["rules_content_hash"] == _sha(pdk_rules(tmp_path, expected))


def test_rules_and_tech_lef_follow_the_interconnect_corner(tmp_path, monkeypatch):
    request_path, _ = openrcx_env(
        tmp_path,
        monkeypatch,
        install_kwargs={"tech_lef_corners": ("nom", "max")},
        pdk={
            "cell_library": "sky130_fd_sc_hd",
            "corner": "tt_025C_1v80",
            "interconnect_corner": "max",
        },
    )
    write_rules(pdk_rules(tmp_path, "nom"), 1.0)
    write_rules(pdk_rules(tmp_path, "max"), 2.0)

    spef_sta = run_place_and_route(request_path)["spef_sta"]

    assert spef_sta["rules_path"] == str(pdk_rules(tmp_path, "max"))
    script = _script(tmp_path, "openrcx_gcd_route_max.tcl")
    assert script[0][0] == "read_lef"
    assert script[0][1].endswith("sky130_fd_sc_hd__max.tlef")


@pytest.mark.parametrize("token", ["$PDK_ROOT", "${PDK_ROOT}"])
def test_a_rules_file_can_be_named_under_the_resolved_pdk(tmp_path, monkeypatch, token):
    """A flavour klt does not choose, from the install the run resolved."""
    magic = write_rules(pdk_rules(tmp_path, "nom.magic"), 1.0)
    relative = magic.relative_to(tmp_path / "install")
    request_path, _ = openrcx_env(
        tmp_path, monkeypatch, post_route_spef_rules=f"{token}/{relative}"
    )
    assert run_place_and_route(request_path)["spef_sta"]["rules_path"] == str(magic)


def test_a_variant_without_rules_is_refused_before_routing(tmp_path, monkeypatch):
    request_path, engine = openrcx_env(tmp_path, monkeypatch)
    message = _refused(request_path, engine, "no OpenRCX rules file")
    assert "'sky130A'" in message and "corner 'nom'" in message
    assert str(pdk_rules(tmp_path, "nom")) in message

    # A flavour klt will not pick on its own is named, not used.
    write_rules(pdk_rules(tmp_path, "nom.magic"), 1.0)
    message = _refused(request_path, engine, "no OpenRCX rules file")
    assert "found only rules.openrcx.sky130A.nom.magic" in message


@pytest.mark.parametrize("value", ["gone.rules", "$PDK_ROOT/gone.rules", "."])
def test_a_named_rules_file_that_is_missing_is_refused(tmp_path, monkeypatch, value):
    write_rules(pdk_rules(tmp_path, "nom"), 1.0)  # no fallback to the PDK's own
    request_path, engine = openrcx_env(
        tmp_path, monkeypatch, post_route_spef_rules=value
    )
    message = _refused(request_path, engine, "post_route_spef_rules.*not found")
    assert value.rpartition("/")[2] in message


def test_a_dangling_pdk_link_is_refused_by_name(tmp_path, monkeypatch):
    request_path, engine = openrcx_env(tmp_path, monkeypatch)
    write_rules(pdk_rules(tmp_path, "nom.calibre"), 1.0)
    pdk_rules(tmp_path, "nom").symlink_to("gone")
    message = _refused(request_path, engine, "rules file not found")
    assert str(pdk_rules(tmp_path, "nom")) in message


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_an_unreadable_rules_file_is_refused(tmp_path, monkeypatch):
    rules = write_rules(tmp_path / "rules.nom", 1.0)
    rules.chmod(0)
    request_path, engine = openrcx_env(
        tmp_path, monkeypatch, post_route_spef_rules="rules.nom"
    )
    _refused(request_path, engine, "could not read OpenRCX rules file .*rules.nom")


# --- the pass ---------------------------------------------------------------


def test_openrcx_reads_the_routed_def_and_the_design_lefs(tmp_path, monkeypatch):
    """No `klt extract` deck is known for the library here, and the KLayout
    extraction never runs."""
    write_rules(tmp_path / "rules.nom", 0.25)
    for name in ("analog_block", "sram_8x8"):
        _write_macro_lef(tmp_path / f"{name}.lef", name)
    place = {"x_um": 10.0, "y_um": 20.0}
    request_path, engine = openrcx_env(
        tmp_path,
        monkeypatch,
        post_route_spef_rules="rules.nom",
        macros=[
            {"instance": "u_a", "lef": "analog_block.lef", **place},
            {"instance": "u_b", "lef": "sram_8x8.lef", **place, "x_um": 40.0},
            {"instance": "u_c", "lef": "sram_8x8.lef", **place, "x_um": 70.0},
        ],
    )
    monkeypatch.setattr(place_and_route_base, "_EXTRACT_DECK_FOR_CELL_LIBRARY", {})

    report = run_place_and_route(request_path)

    script = _script(tmp_path, "openrcx_gcd_route_nom.tcl")
    lefs = [os.path.basename(words[1]) for words in script if words[0] == "read_lef"]
    assert lefs[:2] == ["sky130_fd_sc_hd__nom.tlef", "sky130_fd_sc_hd.lef"]
    assert len(lefs) == 4  # each macro LEF once
    (read_def,) = [words[1] for words in script if words[0] == "read_def"]
    assert read_def == os.path.realpath(report["def_path"])
    (extract,) = [words for words in script if words[0] == "extract_parasitics"]
    assert str(tmp_path / "rules.nom") in extract
    assert engine.extract_calls == []


def test_io_lefs_reach_openrcx_and_repeats_are_read_once(tmp_path):
    from klayout_tools.place_and_route_spef_openrcx import validate_spef_engine

    write_rules(tmp_path / "rules", 1.0)
    request = {"post_route_spef_engine": "openrcx", "post_route_spef_rules": "rules"}
    engine = validate_spef_engine(request, str(tmp_path), True, "nom", 1)
    lefs = ["/p/core.lef", "/p/io.lef", "/p/macro.lef", "/p/macro.lef"]
    run = engine.openrcx_pass({"root": "/p", "variant": "v"}, "/p/t.tlef", lefs)
    assert run is not None
    assert run.lefs == ("/p/core.lef", "/p/io.lef", "/p/macro.lef")


def test_the_mapped_spef_is_timed_and_correlated(tmp_path, monkeypatch):
    request_path, _ = openrcx_env(tmp_path, monkeypatch)
    rules = write_rules(pdk_rules(tmp_path, "nom"), 0.25)

    report = run_place_and_route(request_path)

    spef_sta = report["spef_sta"]
    assert spef_sta["engine"] == "openrcx"
    assert spef_sta["rules_content_hash"] == _sha(rules)
    assert spef_sta["sdf_path"] is None
    # The fake session's slack is the capacitance in the SPEF it was given.
    assert spef_sta["worst_slack_ns"] == -0.25 * len(NETS)
    timing = _script(tmp_path, "pnr_gcd_route_spef.tcl")
    assert ["read_spef", spef_sta["spef_path"]] in timing
    assert timing[0] == ["read_db", str(tmp_path / ARTIFACTS / "gcd_route.odb")]
    assert Path(spef_sta["spef_path"]).name == "gcd_route.spef"
    assert (spef_sta["nets_annotated"], spef_sta["nets_total"]) == (3, 3)
    assert spef_sta["design_nets_annotated"] == spef_sta["design_nets_total"] == 3
    assert spef_sta["annotation_complete"] is True
    assert spef_sta["annotation_warning"] is None
    logged = json.dumps(report["engine_logs"])
    assert "openrcx_gcd_route_nom" in logged


def test_a_missing_design_net_warns(tmp_path, monkeypatch):
    request_path, engine = openrcx_env(tmp_path, monkeypatch)
    write_rules(pdk_rules(tmp_path, "nom"), 0.25)
    engine.spef_nets = (*NETS[:2], "only_in_spef")

    spef_sta = run_place_and_route(request_path)["spef_sta"]

    assert (spef_sta["nets_annotated"], spef_sta["nets_total"]) == (2, 3)
    assert spef_sta["design_nets_annotated"] == 2
    assert spef_sta["annotation_complete"] is False
    assert "only 2 of 3 nets" in spef_sta["annotation_warning"]


def test_openrcx_warnings_are_reported(tmp_path, monkeypatch):
    request_path, engine = openrcx_env(tmp_path, monkeypatch)
    write_rules(pdk_rules(tmp_path, "nom"), 0.25)
    engine.spef_nets = NETS[:2]
    warnings = run_place_and_route(request_path)["spef_sta"]["extraction_warnings"]
    assert any("2 nets but the DEF declares 3" in line for line in warnings)


@pytest.mark.parametrize(
    "broken, match",
    [
        ({"fail": True}, "RCX-0487"),
        ({"spef_nets": None}, "wrote no nets"),
        ({"spef_nets": ()}, "wrote no nets"),
    ],
)
def test_a_failed_extraction_never_times_an_older_spef(
    tmp_path, monkeypatch, broken, match
):
    request_path, engine = openrcx_env(tmp_path, monkeypatch)
    write_rules(pdk_rules(tmp_path, "nom"), 0.25)
    run_place_and_route(request_path)
    assert (tmp_path / ARTIFACTS / "gcd_route.spef").is_file()
    engine.scripts.clear()
    for name, value in broken.items():
        setattr(engine, name, value)

    with pytest.raises(PlaceAndRouteError, match=match) as caught:
        run_place_and_route(request_path)

    assert "request.post_route_spef: OpenRCX extraction failed" in str(caught.value)
    assert caught.value.details["step"] == "spef_extraction"
    assert engine.ran("_route_spef.tcl") == 0
    assert engine.extract_calls == []


def test_sdf_comes_from_the_openrcx_session(tmp_path, monkeypatch):
    request_path, _ = openrcx_env(tmp_path, monkeypatch, post_route_sdf=True)
    write_rules(pdk_rules(tmp_path, "nom"), 0.25)

    spef_sta = run_place_and_route(request_path)["spef_sta"]

    script = [w for w in _script(tmp_path, "pnr_gcd_route_spef.tcl") if w]
    verbs = [words[0] for words in script]
    (write_sdf,) = [words for words in script if words[0] == "write_sdf"]
    assert verbs.index("read_spef") < verbs.index("write_sdf")
    assert write_sdf[-1] == spef_sta["sdf_path"]
    assert {"-divider", "-include_typ"} <= set(write_sdf)
    assert os.path.isfile(spef_sta["sdf_path"])


# --- --rerun and --resume ---------------------------------------------------


def _rerun(request_path: str, report_path: Path, capsys) -> tuple[int, dict]:
    capsys.readouterr()
    args = ["--check", str(report_path), "--rerun", "--format", "json"]
    code = main(["place-and-route", request_path, *args])
    return code, json.loads(capsys.readouterr().out)


def test_rerun_replays_openrcx_and_names_a_changed_rules_file(
    tmp_path, monkeypatch, capsys
):
    request_path, engine = openrcx_env(tmp_path, monkeypatch, post_route_sdf=True)
    rules = write_rules(pdk_rules(tmp_path, "nom"), 0.25)
    committed = tmp_path / "gcd.pnr.json"
    report = run_place_and_route(request_path)
    # A committed report can scrub the host's PDK root, as --rerun promises.
    relative = rules.relative_to(tmp_path / "install")
    report["spef_sta"]["rules_path"] = f"$PDK_ROOT/{relative}"
    committed.write_text(json.dumps(report))

    code, result = _rerun(request_path, committed, capsys)
    assert (code, result["status"]) == (0, "match")
    assert engine.ran("openrcx_gcd_route_nom.tcl") == 2
    assert engine.ran("_route_spef.tcl") == 2

    # Another valid model with the same capacitances, so the same timing.
    write_rules(rules, 0.25, note="# revised\n")
    code, result = _rerun(request_path, committed, capsys)
    assert code == 3
    assert [entry["field"] for entry in result["drift"]] == [
        "spef_sta.rules_content_hash"
    ]


def test_resume_reuses_the_route_when_only_the_engine_or_rules_change(
    tmp_path, monkeypatch
):
    request_path, engine = openrcx_env(
        tmp_path, monkeypatch, post_route_spef_engine=None
    )
    assert run_place_and_route(request_path)["spef_sta"]["worst_slack_ns"] == -9.0
    write_rules(pdk_rules(tmp_path, "nom"), 0.25)
    write_rules(tmp_path / "other.rules", 0.5)

    steps = [
        ({"post_route_spef_engine": "openrcx"}, 0.25),
        ({"post_route_spef_rules": "other.rules"}, 0.5),
        ({}, 0.75),
        ({"post_route_spef_engine": "klt", "post_route_spef_rules": None}, 3.0),
    ]
    for fields, capacitance in steps:
        if not fields:  # the same request, other bytes at the same path
            write_rules(tmp_path / "other.rules", capacitance)
        _edit(tmp_path, **fields)
        engine.scripts.clear()
        report = run_place_and_route(request_path, resume=True)

        assert report["resume"]["resumed_stages"] == STAGES
        assert not any(engine.ran(f"pnr_gcd_{stage}.tcl") for stage in STAGES)
        assert engine.ran("_route_spef.tcl") == 1
        assert report["spef_sta"]["worst_slack_ns"] == -capacitance * len(NETS)


# --- other entry points -----------------------------------------------------


def test_batch_ships_the_rules_file(tmp_path):
    tree = tmp_path / "tree"
    write_rules(tree / "tech" / "rules.nom", 1.0)
    (tree / "top.v").write_text("module top; endmodule\n")
    request = {
        "netlist": "top.v",
        "pdk": {},
        "post_route_spef": True,
        "post_route_spef_rules": str(tree / "tech" / "rules.nom"),
    }
    names = {name for _, name in place_and_route_batch.package_tree(request, str(tree))}
    assert "tech/rules.nom" in names
    unit = place_and_route_batch.unit_request(request, None, str(tree))
    assert unit["post_route_spef_rules"] == "tech/rules.nom"

    # The worker places this one under its own PDK.
    request["post_route_spef_rules"] = "$PDK_ROOT/sky130A/rules"
    place_and_route_batch.package_tree(request, str(tree))
    unit = place_and_route_batch.unit_request(request, None, str(tree))
    assert unit["post_route_spef_rules"] == "$PDK_ROOT/sky130A/rules"

    request["post_route_spef_rules"] = str(write_rules(tmp_path / "outside", 1.0))
    with pytest.raises(PlaceAndRouteError) as caught:
        place_and_route_batch.package_tree(request, str(tree))
    assert caught.value.code == "batch_input_outside_tree"


def test_a_search_refuses_missing_rules_before_any_trial(tmp_path, monkeypatch):
    request_path, engine = openrcx_env(
        tmp_path,
        monkeypatch,
        utilization_search={"min_pct": 40, "max_pct": 50, "step_pct": 5},
    )
    monkeypatch.setattr(
        place_and_route_search.outputs,
        "clear_previous_run",
        lambda *args: pytest.fail("the search started"),
    )
    _refused(request_path, engine, "no OpenRCX rules file")
