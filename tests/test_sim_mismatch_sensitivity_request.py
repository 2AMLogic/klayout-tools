"""`klt sim` ``mismatch_sensitivity`` (issue #10179): what the request block
accepts and refuses, and how the include closure is rewritten -- all before
any unit is dispatched, so no engine is involved.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers import mismatch_sensitivity_fixture as fx
from helpers import sim_override_layouts as layouts
from helpers.sim_include_search_fixtures import _loaded_closure, _op_current, _write
from helpers.tool_probes import requires_ngspice
from klayout_tools import sim
from klayout_tools import sim_mismatch_sensitivity as ms
from klayout_tools import sim_subckt_override as ovr
from klayout_tools.sim_corners import expand_corners
from klayout_tools.sim_errors import SimError

_BLOCK = {"measurement": "ia", "probes": [{"instance": "xa", "parameter": "delvto"}]}


def _prepare(
    tmp_path,
    block=_BLOCK,
    *,
    backend="local",
    engine="ngspice",
    kind="tran",
    explicit_points=False,
    request=None,
    corners=None,
    **build,
):
    path = fx.build(tmp_path, block=block, **build)
    document = {**json.loads(Path(path).read_text()), **(request or {})}
    points = expand_corners(corners or document["corners"], [])
    library = tmp_path / "pdk/gf180mcuD/libs.tech/ngspice/sm141064.ngspice"
    return ms.prepare(
        document,
        str(tmp_path / "tb.spice"),
        points,
        analysis={"kind": kind},
        engine=engine,
        backend=backend,
        explicit_points=explicit_points,
        measurements_spec=document["measurements"],
        library_context=(points, str(library), lambda ref: ref, None),
        repo_root=None,
    )


def test_absent_block_changes_nothing(tmp_path):
    netlist, points, plan = _prepare(tmp_path, block=None)

    assert netlist == str(tmp_path / "tb.spice")
    assert [point.params for point in points] == [{}, {}]
    assert plan is None
    report: dict = {}
    ms.attach(report, plan, [])
    assert report == {}


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"backend": "batch"}, "only supported on local backends.*--backend local"),
        ({"backend": "remote"}, "only supported on local backends"),
        ({"explicit_points": True}, "only supported on local backends"),
        ({"engine": "xyce"}, "requires engine 'ngspice'"),
        ({"kind": "ac"}, "supports a plain 'tran' analysis"),
        (
            {"request": {"monte_carlo": {"samples": 4}}},
            "cannot be combined with monte_carlo",
        ),
        ({"request": {"_regrade": {}}}, "cannot be combined with _regrade"),
        (
            {"request": {"models": {"pdk": "sky130A"}}},
            "supported PDK family.*gf180mcu.*'sky130A'",
        ),
        ({"request": {"models": {}}}, "supported PDK family"),
    ],
)
def test_unsupported_combinations_are_refused_before_dispatch(
    tmp_path, kwargs, message
):
    with pytest.raises(SimError, match=message):
        _prepare(tmp_path, **kwargs)


def _probe(**changes):
    return {**_BLOCK, "probes": [{**_BLOCK["probes"][0], **changes}]}


@pytest.mark.parametrize(
    ("block", "message"),
    [
        ([], "must be an object"),
        ({**_BLOCK, "sigma": 1}, r"unknown key\(s\) sigma"),
        ({**_BLOCK, "measurement": "nope"}, "must name an entry of request.meas"),
        ({**_BLOCK, "measurement": 3}, "must name an entry of request.meas"),
        ({**_BLOCK, "measurement": "edges"}, "must be a scalar measurement"),
        ({**_BLOCK, "probes": []}, "probes must be a non-empty array"),
        ({**_BLOCK, "probes": {}}, "probes must be a non-empty array"),
        ({**_BLOCK, "probes": ["xa"]}, r"probes\[0\] must be an object"),
        (_probe(sigma=1), r"probes\[0\] must be an object"),
        (_probe(instance="m1"), "must name a top-level X"),
        (_probe(instance="x1.xa"), "must name a top-level X"),
        (_probe(instance=7), "must name a top-level X"),
        (_probe(parameter="vth0"), "parameter must be one of delvto, mulu0"),
        (_probe(step=0), "step must be a positive finite number"),
        (_probe(step=-1e-3), "step must be a positive finite number"),
        (_probe(step="1m"), "step must be a positive finite number"),
        (
            {
                **_BLOCK,
                "probes": [_BLOCK["probes"][0], _probe(instance="XA")["probes"][0]],
            },
            "names the same instance/parameter twice",
        ),
    ],
)
def test_malformed_block_is_refused_with_its_field(tmp_path, block, message):
    measurements = [
        *fx.MEASUREMENTS,
        {"name": "edges", "crossings": {"signal": "v(da)", "level": 1}},
    ]
    with pytest.raises(SimError, match=f"request.mismatch_sensitivity.*{message}"):
        _prepare(tmp_path, block=block, request={"measurements": measurements})


def test_unknown_instance_is_refused(tmp_path):
    with pytest.raises(SimError, match="instance 'xz' is not a top-level X instance"):
        _prepare(tmp_path, block=_probe(instance="xz"))


def test_instance_inside_a_subckt_body_is_not_a_probe_target(tmp_path):
    dut = (
        ".subckt cell d g\nXA d g vdd vdd pfet_06v0 w=10u l=1u\n.ends cell\n"
        "XT da ga cell\n.control\nXA is not an instance here\n.endc\n"
    )
    with pytest.raises(SimError, match="instance 'xa' is not a top-level X instance"):
        _prepare(tmp_path, dut=dut)


def test_ambiguous_instance_is_refused(tmp_path):
    dut = fx.DUT + "xa d2 g2 vdd vdd pfet_06v0 w=20u l=1u\n"
    with pytest.raises(SimError, match="instance 'xa' is defined 2 times"):
        _prepare(tmp_path, dut=dut)


def test_instance_of_something_that_is_not_a_model_wrapper_is_refused(tmp_path):
    dut = fx.DUT + "XD dd gd 0 0 mystery w=1u\n"
    with pytest.raises(SimError, match="'xd' uses 'mystery', which is not a subcirc"):
        _prepare(tmp_path, block=_probe(instance="xd"), dut=dut)


def test_unparseable_instance_is_refused(tmp_path):
    dut = fx.DUT + "XE w=1u\n"
    with pytest.raises(SimError, match="cannot parse instance 'XE'"):
        _prepare(tmp_path, block=_probe(instance="xe"), dut=dut)


def test_wrapper_with_more_than_one_element_is_refused(tmp_path):
    cell = (
        ".subckt pair d g s b w=1u l=1u\n"
        "m0 d g s b pfet_06v0 w=w l=l\nm1 d g s b pfet_06v0 w=w l=l\n.ends pair\n"
    )
    dut = fx.DUT + "XP dp gp vdd vdd pair\n"
    with pytest.raises(SimError, match="'pair' is not a single-MOS device wrapper"):
        _prepare(tmp_path, block=_probe(instance="xp"), dut=dut, extra=cell)


def test_wrapper_defined_differently_by_two_corners_is_refused(tmp_path):
    slow = fx.LIB.replace(".lib typical", ".lib slow").replace(
        ".endl typical", ".endl slow"
    )
    slow = slow.replace("fets_mm", "fets_mm_slow").replace(
        "par_vth=0.012", "par_vth=0.02"
    )
    with pytest.raises(SimError, match="'pfet_06v0' is defined differently"):
        _prepare(
            tmp_path,
            lib=fx.LIB + slow,
            corners={"process": ["typical", "slow"], "temperature_c": [27]},
        )


@pytest.mark.parametrize("name", ["klt_msens_xa_delvto", "SW_STAT_MISMATCH"])
def test_corners_params_may_not_move_a_name_the_request_owns(tmp_path, name):
    corners = {"process": ["typical"], "params": {name: [0, 1]}}
    with pytest.raises(SimError, match=f"corners.params sweeps {name.lower()}"):
        _prepare(tmp_path, corners=corners)


def test_wrapper_from_the_netlist_closure_is_probed_without_a_sigma(tmp_path):
    """A design-owned wrapper is perturbed like a PDK one; with no mismatch
    term of its own its coefficient is reported unavailable."""
    cell = ".subckt mydev d g s b w=1u l=1u\nm0 d g s b pfet_06v0 w=w l=l\n.ends mydev"
    dut = fx.DUT + "XM dm gm vdd vdd mydev w=2u\n"
    netlist, points, plan = _prepare(
        tmp_path, block=_probe(instance="xm"), dut=dut, extra=cell
    )

    assert plan.probes[0]["model"] == "mydev"
    assert plan.probes[0]["sigma_status"] == "unavailable"
    assert "m0 d g s b pfet_06v0 w=w l=l delvto='klt_delvto' mulu0='1+klt_mulu0'" in (
        plan.cards
    )
    assert Path(netlist).name == "netlist.mismatch-sensitivity.cir"
    assert len(points) == 2 * 3


@pytest.mark.parametrize("card", [".lib {lib} tt", ".lib {lib}\n+ tt"])
@pytest.mark.parametrize("override", [False, True])
def test_netlist_may_name_a_library_by_absolute_path(
    tmp_path, monkeypatch, card, override
):
    """Alone and on the copy ``netlist_overrides`` writes (issue #10617)."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    lib = tmp_path / "elsewhere" / "m.lib"
    lib.parent.mkdir()
    lib.write_text(".lib tt\n.param rload=1k\n.endl tt\n")
    (tmp_path / "light.spice").write_text(".subckt load a b\nR9 a b {4*rload}\n.ends\n")
    card = card.format(lib=lib)
    extra = f"{card}\n.subckt load a b\nR1 a b {{rload}}\n.ends\nXL da 0 load"
    replace = {"subckt": [{"name": "load", "replacement": "light.spice"}]}
    request = {"netlist_overrides": replace} if override else {}
    path = fx.build(tmp_path, block=_BLOCK, extra=extra, **request)
    decks: list[dict] = []
    fx.linear_engine(monkeypatch, decks)

    report = sim.run_sim(path, backend="local")

    assert report["status"] == "pass"
    assert len(report["mismatch_sensitivity"]["points"]) == 2
    dispatched = Path(decks[0]["netlist"]).read_text()
    assert f"{card}\n" in dispatched
    assert ("light.spice" in dispatched) is override
    assert ("R1 a b {rload}" in dispatched) is not override


def test_expanded_units_keep_each_base_points_identity(tmp_path):
    _netlist, points, plan = _prepare(tmp_path)

    assert [point.temperature_c for point in points] == [27] * 3 + [85] * 3
    assert [point.params["klt_msens_xa_delvto"] for point in points] == [
        0,
        1e-3,
        -1e-3,
    ] * 2
    assert [base["corner_id"] for base in plan.bases] == [
        "typical/novdd/27C",
        "typical/novdd/85C",
    ]
    assert plan.bases[0]["units"][(None, 0)] == points[0].corner_id
    assert plan.bases[1]["units"][(0, -1)] == points[5].corner_id
    assert len({point.corner_id for point in points}) == len(points)


def test_relative_lib_reference_in_a_copied_file_is_made_absolute(tmp_path):
    """ngspice resolves a relative `.lib <file> <section>` against the
    directories it has read from, so a copy must not keep one."""
    (tmp_path / "local.lib").write_text(".lib extras\n.param k=1\n.endl extras\n")
    dut = fx.DUT + ".lib local.lib extras\n.lib 'missing.lib' extras\n"
    netlist, _points, _plan = _prepare(tmp_path, dut=dut)

    top = Path(netlist).read_text()
    include = next(line for line in top.split("\n") if line.startswith(".include"))
    fragment = (Path(netlist).parent / include.split()[1].strip('"')).read_text()
    assert f'.lib "{tmp_path / "local.lib"}" extras' in fragment
    assert ".lib 'missing.lib' extras" in fragment


def _writer_copy(tmp_path, key):
    """The shared closure writer's copy of a layout: the netlist gains a card,
    as it always does here, and a nested file may be edited too."""
    build, current = layouts.WRITER_LAYOUTS[key]
    root = tmp_path / "design"
    netlist, nested = build(root)
    edits = {str(root / name): text for name, text in nested.items()}
    edits[str(netlist)] = netlist.read_text() + "* generated card\n"
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    copies = ovr.write_closure_copies(
        str(netlist), edits, work_dir=str(scratch), top_name="copy.cir"
    )
    assert set(copies) == {str(netlist), *edits}
    return netlist, copies[str(netlist)], current * 1e-3


@pytest.mark.parametrize("key", layouts.WRITER_LAYOUTS)
def test_the_closure_copy_loads_the_files_the_original_loads(tmp_path, key):
    netlist, deck, _ = _writer_copy(tmp_path, key)
    original, copy = (
        "".join(_loaded_closure(path)).splitlines() for path in (str(netlist), deck)
    )
    edits = {"* generated card", "* edited"}
    kept = [line for line in copy if line not in edits]
    assert kept == [line.replace("r=1k", "r=4k") for line in original]
    assert "* generated card" in copy


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("key", layouts.WRITER_LAYOUTS)
def test_the_engine_reads_the_same_circuit_from_the_closure_copy(tmp_path, key):
    netlist, deck, current = _writer_copy(tmp_path, key)
    plain = _op_current(str(netlist), tmp_path / "plain", 1, source="v1")
    assert plain == pytest.approx(-1e-3)
    copied = _op_current(deck, tmp_path / "copy", 1, source="v1")
    assert copied == pytest.approx(current)


def test_an_instance_found_only_beside_the_netlist_is_rewritten(tmp_path):
    """The probed file is nested in ``sub/`` but lies beside the netlist."""
    _write(tmp_path, "sub/frag.spice", ".include deep/devices.spice\n")
    _write(tmp_path, "deep/devices.spice", fx.DUT)
    tb = fx.TB.replace(".include dut.spice", ".include sub/frag.spice")

    netlist, _points, plan = _prepare(tmp_path, tb=tb)

    loaded = "".join(_loaded_closure(netlist))
    assert plan.probes[0]["instance_line"] in loaded
    assert "XA da ga vdd vdd pfet_06v0 w=10u l=1u" not in loaded


def test_run_sim_copies_the_closure_with_the_requests_pdk_root(tmp_path, monkeypatch):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    seen = []

    def stop(*_args, pdk_root, **_kwargs):
        seen.append(pdk_root)
        raise ovr.OverrideError("stop here")

    monkeypatch.setattr(ovr, "write_closure_copies", stop)
    with pytest.raises(SimError, match="stop here"):
        sim.run_sim(fx.build(tmp_path, block=_BLOCK), backend="local")

    assert seen == [str(tmp_path / "pdk")]


def test_without_a_request_root_the_copies_use_this_hosts_pdk_root(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdk"))
    seen = []

    def stop(*_args, pdk_root, **_kwargs):
        seen.append(pdk_root)
        raise ovr.OverrideError("stop here")

    monkeypatch.setattr(ovr, "write_closure_copies", stop)
    with pytest.raises(SimError, match="stop here"):
        _prepare(tmp_path)

    assert seen == [str(tmp_path / "pdk")]


def test_cards_go_before_a_final_end_card(tmp_path):
    netlist, _points, plan = _prepare(tmp_path, tb=fx.TB + ".end\n")
    lines = Path(netlist).read_text().rstrip().split("\n")

    assert lines[-1] == ".end"
    assert lines[-1 - len(plan.cards) : -1] == plan.cards


def test_block_is_a_known_request_key(tmp_path, monkeypatch):
    """A request carrying the block gets no unknown-key warning (the check
    that would otherwise flag it lives beside the other request keys)."""
    assert ms.REQUEST_KEY in sim._KNOWN_REQUEST_KEYS


def test_off_host_backend_is_refused_through_run_sim(tmp_path):
    path = fx.build(tmp_path, block=_BLOCK)
    with pytest.raises(SimError, match="only supported on local backends"):
        sim.run_sim(path, backend="remote")
