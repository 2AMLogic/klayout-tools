"""Per-instance mismatch gating for ``monte_carlo.instances`` (issue #2995)."""

import pytest

from klayout_tools import sim
from klayout_tools import sim_mismatch_gate as gate

NETLIST = (
    ".param vdd=1.8\n"
    "Vdd vdd 0 DC {vdd}\n"
    "XM1 d g s b sky130_fd_pr__nfet_01v8 L=0.15 W=1\n"
    "+ m=4\n"
    "XM2 d2 g s b sky130_fd_pr__nfet_01v8 L=0.15 W=1 m=2\n"
    "R1 vdd d 1k\n"
    ".end\n"
)


def test_exclude_wraps_instance_and_keeps_m_inside_wrapper():
    text, rows = gate.gate_netlist(NETLIST, [], ["xm1"], "mc_mm_switch")

    assert {r["instance"]: r["randomised"] for r in rows} == {"XM1": False, "XM2": True}
    assert "XM1 d g s b klt_mmoff_XM1" in text
    assert ".param mc_mm_switch=0" in text
    # every parameter, including the continuation-line `m=4`, moved inside
    assert "L=0.15 W=1 m=4" in text
    assert ".subckt klt_mmoff_XM1 p0 p1 p2 p3" in text
    assert text.rstrip().endswith(".end")
    # the untouched instance is byte-identical
    assert "XM2 d2 g s b sky130_fd_pr__nfet_01v8 L=0.15 W=1 m=2" in text


def test_include_randomises_only_matches():
    _, rows = gate.gate_netlist(NETLIST, ["xm2"], [], "mc_mm_switch")

    assert {r["instance"]: r["randomised"] for r in rows} == {"XM1": False, "XM2": True}


def test_exclude_overrides_include_overlap():
    _, rows = gate.gate_netlist(NETLIST, ["xm*"], ["xm2"], "mc_mm_switch")

    assert {r["instance"]: r["randomised"] for r in rows} == {"XM1": True, "XM2": False}


def test_all_excluded_wraps_everything():
    text, rows = gate.gate_netlist(NETLIST, [], ["x*"], "sw_stat_mismatch")

    assert not any(r["randomised"] for r in rows)
    assert text.count(".param sw_stat_mismatch=0") == 2


def test_spaced_parameter_assignment_does_not_eat_the_subckt_name():
    """Issue #5461: ngspice accepts ``w = 1`` for ``w=1``. Before the card
    tokenizers converged, the spaced spelling left bare ``w``/``=``/``1``
    tokens, so the "first token containing ``=``" scan for where parameters
    start ran past the subcircuit name -- the model was read as ``w`` and the
    subcircuit name was counted as one more node, giving the wrapper an extra
    pin."""
    netlist = (
        "XM1 d g s b sky130_fd_pr__nfet_01v8 L = 0.15 W = 1\n"
        "XM2 d2 g s b sky130_fd_pr__nfet_01v8 L=0.15 W=1\n"
        ".end\n"
    )
    text, rows = gate.gate_netlist(netlist, [], ["xm1"], "mc_mm_switch")

    assert {r["instance"]: r["model"] for r in rows} == {
        "XM1": "sky130_fd_pr__nfet_01v8",
        "XM2": "sky130_fd_pr__nfet_01v8",
    }
    # four nodes -> a four-pin wrapper, same as the unspaced spelling
    assert ".subckt klt_mmoff_XM1 p0 p1 p2 p3" in text
    assert "XM1 d g s b klt_mmoff_XM1" in text
    # re-emitted in the canonical unspaced spelling (equivalent to ngspice)
    assert "L=0.15 W=1" in text


def test_parenthesised_parameter_expression_stays_one_token():
    """Issue #5461: a parenthesised value expression spans spaces exactly as
    the already-handled ``{...}``/``'...'`` forms do.

    Unspaced (``W=(2 * 1u)``) this path happened to survive the old
    tokenizer -- the first token containing ``=`` was still ``W=(2`` -- so
    that half is a non-regression guard on the tokenizer swap: the wrapper
    must keep the same pin count and re-emit the expression verbatim.
    Spaced (``W = (2 * 1u)``) it did not survive, and ``W`` was read as the
    subcircuit name.
    """
    for card in (
        "XM1 d g s b sky130_fd_pr__nfet_01v8 W=(2 * 1u) L=0.15\n",
        "XM1 d g s b sky130_fd_pr__nfet_01v8 W = (2 * 1u) L = 0.15\n",
    ):
        netlist = card + "XM2 d2 g s b sky130_fd_pr__nfet_01v8 L=0.15 W=1\n.end\n"
        text, rows = gate.gate_netlist(netlist, [], ["xm1"], "mc_mm_switch")

        assert rows[0] == {
            "instance": "XM1",
            "model": "sky130_fd_pr__nfet_01v8",
            "randomised": False,
        }, card
        assert ".subckt klt_mmoff_XM1 p0 p1 p2 p3" in text, card
        assert "W=(2 * 1u)" in text, card


def test_glob_matching_nothing_is_an_error():
    with pytest.raises(gate.GateError, match="matches no top-level X instance"):
        gate.gate_netlist(NETLIST, ["xq*"], [], "mc_mm_switch")


def test_glob_matching_non_subckt_element_is_an_error():
    with pytest.raises(gate.GateError, match="non-subcircuit"):
        gate.gate_netlist(NETLIST, [], ["r1"], "mc_mm_switch")


@pytest.mark.parametrize(
    "spec",
    [
        [],
        {},
        {"include": []},
        {"include": "xm1"},
        {"include": [""]},
        {"include": ["x1.xm1"]},
        {"bogus": ["xm1"]},
    ],
)
def test_invalid_specs_are_rejected(spec):
    with pytest.raises(gate.GateError):
        gate.validate_instances_spec(spec)


@pytest.mark.parametrize(
    ("pdk", "expected"),
    [
        ("sky130A", ("mc_mm_switch", None)),
        ("gf180mcuD", ("sw_stat_mismatch", None)),
        ("ihp-sg13g2", (None, "mm_ok")),
    ],
)
def test_resolve_gate_names_the_familys_mechanism(pdk, expected):
    """Wrapper mode is gated on the orchestrating host for every backend
    (#10175); instance-parameter mode stays local-only."""
    offhost = pdk != "ihp-sg13g2"
    assert (
        gate.resolve_gate(
            pdk,
            backend="batch" if offhost else "local",
            offhost=offhost,
            explicit_points=False,
        )
        == expected
    )


def test_resolve_gate_keeps_the_instance_parameter_mode_local():
    with pytest.raises(gate.GateError, match="only supported on local backends"):
        gate.resolve_gate(
            "ihp-sg13g2", backend="remote", offhost=True, explicit_points=False
        )


@pytest.mark.parametrize("pdk", [None, "not_a_real_pdk"])
def test_resolve_gate_refuses_a_pdk_without_a_gate(pdk):
    with pytest.raises(gate.GateError, match="known mismatch switch"):
        gate.resolve_gate(pdk, backend="local", offhost=False, explicit_points=False)


def test_resolve_gate_refuses_a_shard_request_carrying_a_selection():
    with pytest.raises(gate.GateError, match="only supported on local backends"):
        gate.resolve_gate(
            "sky130A", backend="local-parallel", offhost=False, explicit_points=True
        )


def test_worker_request_drops_only_the_selection():
    request = {
        "netlist": "body.spice",
        "monte_carlo": {"n": 2, "vary": "mismatch", "instances": {"include": ["xm1"]}},
    }

    worker = gate.worker_request(request)

    assert worker["monte_carlo"] == {"n": 2, "vary": "mismatch"}
    assert worker["netlist"] == "body.spice"
    assert "instances" in request["monte_carlo"]  # the caller's request is untouched


@pytest.mark.parametrize(
    "document",
    [{"netlist": "b.spice"}, {"monte_carlo": {"n": 2}}, {"monte_carlo": None}],
)
def test_worker_request_is_the_request_itself_without_a_selection(document):
    assert gate.worker_request(document) is document


def _request(tmp_path, **mc_extra):
    import json

    (tmp_path / "body.spice").write_text(NETLIST)
    mc = {"n": 2, "seed": 1, "vary": "mismatch", **mc_extra}
    path = tmp_path / "request.json"
    path.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "models": {"pdk": "sky130A"},
                "monte_carlo": mc,
                "analysis": {"kind": "tran", "args": "1n 1u"},
            }
        )
    )
    return path


def test_run_sim_rejects_unknown_pdk(tmp_path):
    request = _request(tmp_path, instances={"exclude": ["xm1"]})
    import json

    doc = json.loads(request.read_text())
    doc["models"] = {"pdk": "not_a_real_pdk"}
    request.write_text(json.dumps(doc))

    with pytest.raises(sim.SimError, match="known mismatch switch"):
        sim.run_sim(str(request))


def test_run_sim_rejects_process_only_vary(tmp_path):
    request = _request(tmp_path, vary="process", instances={"exclude": ["xm1"]})

    with pytest.raises(sim.SimError, match="requires monte_carlo.vary"):
        sim.run_sim(str(request))


def test_run_sim_no_longer_refuses_the_offhost_backends(tmp_path):
    """Issue #10175: wrapper mode (sky130, gf180mcu) gates on the
    orchestrating host and ships the gated closure, so the off-host backends
    are no longer refused up front. The instance-parameter mode (sg13g2)
    keeps its refusal, see ``test_sim_mismatch_gate_sg13g2``."""
    request = _request(tmp_path, instances={"exclude": ["xm1"]})

    for backend in ("batch", "remote"):
        report = sim.run_sim(str(request), backend=backend, dry_run=True)

        assert report["backend"] == backend
        # the dry run, like the report, names the request's own netlist
        assert report["netlist"] == str(tmp_path / "body.spice")
        gating = report["monte_carlo"]["instance_mismatch"]
        assert {r["instance"]: r["randomised"] for r in gating["instances"]} == {
            "XM1": False,
            "XM2": True,
        }


def _capture_included(monkeypatch) -> list[str]:
    """Stub ngspice, recording the text of the netlist each deck includes."""
    import re
    import subprocess

    included: list[str] = []
    real_run = subprocess.run

    def fake_run(cmd, capture_output, text, timeout, cwd=None, **kw):
        if "-o" not in cmd:
            # `**kw` forwards `pdk._git_run`'s `check=False` (issue #5512).
            return real_run(
                cmd,
                capture_output=capture_output,
                text=text,
                timeout=timeout,
                cwd=cwd,
                **kw,
            )
        with open(cmd[cmd.index("-o") + 1], "w", encoding="utf-8") as handle:
            handle.write("")
        deck = next(c for c in cmd if str(c).endswith(".cir"))
        match = re.search(r"^\.include (\S+)", open(deck).read(), re.MULTILINE)
        included.append(open(match.group(1)).read())
        return subprocess.CompletedProcess(cmd, 0, "** ngspice-99\n", "")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)
    return included


def _included_request(tmp_path, entry: str, fragment: str, **mc_extra):
    import json

    (tmp_path / "body.spice").write_text(entry)
    (tmp_path / "dut.spice").write_text(fragment)
    mc = {"n": 2, "seed": 1, "vary": "mismatch", **mc_extra}
    path = tmp_path / "request.json"
    path.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "models": {"pdk": "sky130A"},
                "monte_carlo": mc,
                "analysis": {"kind": "tran", "args": "1n 1u"},
            }
        )
    )
    return path


#: A circuit body that keeps its DUT in a flat, design-owned include
#: (issue #10175): the "circuit body" convention of docs/cli/sim.md.
FLAT_ENTRY = '.param vdd=1.8\n.include "dut.spice"\nVdd vdd 0 DC {vdd}\n'
FLAT_DUT = (
    "XM1 d g s b sky130_fd_pr__nfet_01v8 L=0.15 W=1\n"
    "+ m=4\n"
    "XM2 d2 g s b sky130_fd_pr__nfet_01v8 L=0.15 W=1\n"
)


def test_run_sim_gates_an_instance_that_lives_in_a_flat_include(tmp_path, monkeypatch):
    included = _capture_included(monkeypatch)
    request = _included_request(
        tmp_path, FLAT_ENTRY, FLAT_DUT, instances={"include": ["xm1"]}
    )

    report = sim.run_sim(str(request))

    gating = report["environment"]["monte_carlo"]["instance_mismatch"]
    assert {r["instance"]: r["randomised"] for r in gating["instances"]} == {
        "XM1": True,
        "XM2": False,
    }
    assert gating["negative_control"] is False
    (text,) = set(included)
    # the kept instance, its `+` continuation included, is byte-identical
    assert "XM1 d g s b sky130_fd_pr__nfet_01v8 L=0.15 W=1\n+ m=4" in text
    assert text.count(".param mc_mm_switch=0") == 1
    assert "XM2 d2 g s b klt_mmoff_XM2" in text
    # the sources are never modified: a gated copy runs
    assert (tmp_path / "dut.spice").read_text() == FLAT_DUT
    assert (tmp_path / "body.spice").read_text() == FLAT_ENTRY


def test_run_sim_hands_the_gate_the_resolved_pdk_root(tmp_path, monkeypatch):
    """Issue #10629: the request names ``models.pdk`` and this process has
    another ``$PDK_ROOT``. The corner runs with the resolved install, so the
    gate follows a fragment's ``$PDK_ROOT/frag.cir`` there, and pins what it
    includes to the file the netlist loads: the one beside the netlist."""
    import re
    from pathlib import Path

    from helpers.sim_include_search_fixtures import _write
    from test_sim import _isolate_pdk_search, _make_pdk_store

    pdk = _make_pdk_store(tmp_path, "pdk", stamp="open_pdks aaaa111")
    _isolate_pdk_search(monkeypatch, [pdk])
    _write(pdk, "frag.cir", ".include nested.cir\n")
    _write(pdk, "nested.cir", ".param RVAL=2k\n")
    _write(tmp_path / "other", "frag.cir", ".param RVAL=3k\n")
    _write(tmp_path, "nested.cir", ".param RVAL=1k\n")
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "other"))
    included = _capture_included(monkeypatch)
    request = _included_request(
        tmp_path,
        FLAT_ENTRY,
        ".include $PDK_ROOT/frag.cir\n" + FLAT_DUT,
        instances={"include": ["xm1"]},
    )

    sim.run_sim(str(request))

    (gated,) = set(included)
    copy = Path(re.search(r"^\.include (\S+)", gated, re.MULTILINE).group(1))
    assert copy.parent != pdk and copy.parent != tmp_path
    assert f".include {tmp_path / 'nested.cir'}" in copy.read_text()


def test_run_sim_globs_reach_both_the_entry_and_the_flat_include(tmp_path, monkeypatch):
    """One selection, applied case-insensitively across the closure."""
    included = _capture_included(monkeypatch)
    entry = "XM0 d0 g s b sky130_fd_pr__nfet_01v8 L=0.15 W=1\n" + FLAT_ENTRY
    request = _included_request(
        tmp_path, entry, FLAT_DUT, instances={"include": ["XM*[12]"]}
    )

    report = sim.run_sim(str(request))

    gating = report["environment"]["monte_carlo"]["instance_mismatch"]
    assert {r["instance"]: r["randomised"] for r in gating["instances"]} == {
        "XM0": False,
        "XM1": True,
        "XM2": True,
    }
    (text,) = set(included)
    assert "XM0 d0 g s b klt_mmoff_XM0" in text
    assert "XM1 d g s b sky130_fd_pr__nfet_01v8 L=0.15 W=1\n+ m=4" in text
    assert "XM2 d2 g s b sky130_fd_pr__nfet_01v8 L=0.15 W=1" in text


def test_run_sim_still_refuses_a_glob_matching_nothing_in_the_closure(tmp_path):
    request = _included_request(
        tmp_path, FLAT_ENTRY, FLAT_DUT, instances={"include": ["xq*"]}
    )

    with pytest.raises(sim.SimError, match="matches no top-level X instance"):
        sim.run_sim(str(request))


def test_run_sim_leaves_subckt_internals_of_a_fragment_alone(tmp_path, monkeypatch):
    """Only top-level instances are gated: an ``X`` inside a ``.subckt``
    body -- here one defined by the fragment -- stays as written."""
    included = _capture_included(monkeypatch)
    fragment = FLAT_DUT + (
        ".subckt pair a b\n"
        "XM3 a b s b sky130_fd_pr__nfet_01v8 L=0.15 W=1\n"
        ".ends pair\n"
        "XU1 d g pair\n"
    )
    request = _included_request(
        tmp_path, FLAT_ENTRY, fragment, instances={"include": ["xm1"]}
    )

    report = sim.run_sim(str(request))

    gating = report["environment"]["monte_carlo"]["instance_mismatch"]
    assert {r["instance"]: r["randomised"] for r in gating["instances"]} == {
        "XM1": True,
        "XM2": False,
        "XU1": False,
    }
    (text,) = set(included)
    assert "XM3 a b s b sky130_fd_pr__nfet_01v8 L=0.15 W=1" in text
    assert "klt_mmoff_XM3" not in text
    assert "XU1 d g klt_mmoff_XU1" in text


def test_run_sim_reports_instances_and_runs_gated_netlist(tmp_path, monkeypatch):
    import re
    import subprocess

    included: list[str] = []

    real_run = subprocess.run

    def fake_run(cmd, capture_output, text, timeout, cwd=None, **kw):
        if "-o" not in cmd:
            # `**kw` forwards `pdk._git_run`'s `check=False` (issue #5512).
            return real_run(
                cmd,
                capture_output=capture_output,
                text=text,
                timeout=timeout,
                cwd=cwd,
                **kw,
            )
        with open(cmd[cmd.index("-o") + 1], "w", encoding="utf-8") as handle:
            handle.write("")
        deck = next(c for c in cmd if str(c).endswith(".cir"))
        match = re.search(r"^\.include (\S+)", open(deck).read(), re.MULTILINE)
        included.append(open(match.group(1)).read())
        return subprocess.CompletedProcess(cmd, 0, "** ngspice-99\n", "")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)
    request = _request(tmp_path, instances={"exclude": ["xm1"]})

    report = sim.run_sim(str(request))

    gating = report["environment"]["monte_carlo"]["instance_mismatch"]
    assert gating["switch"] == "mc_mm_switch"
    assert gating["negative_control"] is False
    assert {r["instance"]: r["randomised"] for r in gating["instances"]} == {
        "XM1": False,
        "XM2": True,
    }
    assert included and all(".param mc_mm_switch=0" in t for t in included)
    # the reported netlist is still the user's own file
    assert report["environment"]["netlist_sha256"] != ""
