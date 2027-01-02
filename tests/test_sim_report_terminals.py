"""Request, worker and flattened-card contracts for options.report_terminals."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from klayout_tools import cli, sim
from klayout_tools import sim_batch as batch
from klayout_tools import sim_expanded_listing as listing
from klayout_tools import sim_report_terminals as terminals

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_OPTION = {"report_terminals": ["X1"]}
_CORNER = {"netlist": "body.cir", "analysis": {"kind": "op"}}


@pytest.mark.parametrize("value", [None, False, "X1", {}, [], ["X1", 1], ["  "]])
def test_bad_selection_exits_one_before_launch(tmp_path, monkeypatch, capsys, value):
    (tmp_path / "body.cir").write_text("R1 n 0 1k\n")
    path = tmp_path / "request.json"
    path.write_text(json.dumps({**_CORNER, "options": {"report_terminals": value}}))
    monkeypatch.setattr(
        sim, "_resolve_ngspice_binary", lambda *_: pytest.fail("resolved ngspice")
    )
    assert cli.main(["sim", str(path), "--backend", "local", "--format", "json"]) == 1
    assert (
        "options.report_terminals"
        in json.loads(capsys.readouterr().err)["error"]["message"]
    )


@pytest.mark.parametrize(
    ("shape", "refused"),
    [
        ({"decks": [{"id": "one", "deck": "body.cir"}]}, "decks"),
        ({"commands": [{"id": "one", "command": "true"}]}, "commands"),
        ({**_CORNER, "engine": "xyce"}, "xyce"),
        ({"netlist": "body.cir", "analysis_steps": [{}]}, "analysis_steps"),
        (
            {**_CORNER, "analysis": {"kind": "ac", "args": "", "passes": [{}]}},
            "analysis.passes",
        ),
        ({**_CORNER, "analysis": {"kind": "twoport"}}, "twoport"),
        ({**_CORNER, "analysis": "tran"}, "analysis"),
    ],
)
def test_incompatible_request_refused_by_name(tmp_path, shape, refused):
    (tmp_path / "body.cir").write_text("R1 n 0 1k\n")
    path = tmp_path / "request.json"
    path.write_text(json.dumps({**shape, "options": _OPTION}))
    with pytest.raises(sim.SimError, match=rf"options.report_terminals.*{refused}"):
        sim.run_sim(str(path), backend="local", dry_run=True)


def _extract(tmp_path, names, text):
    path = tmp_path / listing.FILENAME
    if text is not None:
        path.write_bytes(text)
    expanded = terminals.capture(names, str(tmp_path))
    assert not path.exists()
    diagnostics = []
    fields = terminals.corner_fields(names, expanded, diagnostics)
    return fields["report_terminals"], diagnostics


def test_osdi_wrapper_lists_every_node_in_card_order(tmp_path):
    text = b"""\
     * klt sim -- generated corner deck
     3 : .model x1.xr:res_rppd r3_cmc
    19 : n.x1.xr.nr1 n1 x1.sub! n2 x1.xr.dt x1.xr:res_rppd l= 1e-5 w= 1e-6
    20 : r.x1.xr.rth x1.xr.dt 0 1e-3
    21 : n.x1.xr2.nr1 n1 sub! n2 x1.xr2.dt other
    22 : r.x10.xr.rl n1 0 1k
    23 : .end
"""
    entries, diagnostics = _extract(tmp_path, ("X1.XR", "x1.xr.nr1", "X1"), text)
    assert not diagnostics
    wrapper, direct, parent = entries
    assert wrapper["instance"] == "X1.XR"
    assert wrapper["status"] == "matched"
    osdi, thermal = wrapper["elements"]
    assert osdi == {
        "kind": "n",
        "path": "x1.xr.nr1",
        "model": "x1.xr:res_rppd",
        "terminals": [
            {"position": 1, "node": "n1"},
            {"position": 2, "node": "x1.sub!"},
            {"position": 3, "node": "n2"},
            {"position": 4, "node": "x1.xr.dt"},
        ],
    }
    assert thermal["path"] == "x1.xr.rth"
    assert direct["elements"] == [osdi]
    assert [e["path"] for e in parent["elements"]] == [
        "x1.xr.nr1",
        "x1.xr.rth",
        "x1.xr2.nr1",
    ]


def test_polynomial_sources_retain_their_paths_and_only_node_ports(tmp_path):
    # ngspice-47 converts these controlled sources to XSPICE code models.
    text = b"""\
     7 : a$poly$e.x1.e1 %vd [ n1 0 n2 0 ] %vd ( x1.eout 0 ) a$poly$e.x1.e1
     7 : .model a$poly$e.x1.e1 spice2poly coef = [ 1 1 1 ]
     8 : a$poly$f.x1.f1 %vnam [ v.x1.vref ] %id ( x1.fout 0 ) a$poly$f.x1.f1
     8 : .model a$poly$f.x1.f1 spice2poly coef = [ 1 2 ]
    15 : a$poly$e2 %vd [ n1 0 n2 0 ] %vd ( out 0 ) a$poly$e2
    16 : .end
"""
    (cell, top), diagnostics = _extract(tmp_path, ("x1", "e2"), text)
    assert not diagnostics
    voltage, current = cell["elements"]
    assert voltage["path"] == "x1.e1"
    assert voltage["model"] == "a$poly$e.x1.e1"
    assert [t["node"] for t in voltage["terminals"]] == [
        "n1",
        "0",
        "n2",
        "0",
        "x1.eout",
        "0",
    ]
    assert current["path"] == "x1.f1"
    assert [t["node"] for t in current["terminals"]] == ["x1.fout", "0"]
    assert top["elements"][0]["path"] == "e2"


def test_models_values_control_sources_and_extra_nodes(tmp_path):
    text = b"""\
    2 : d.x.d1 a 0 dmod 2
    3 : q.x.q1 c b e np 2 off
    4 : q.x.q2 c b e sub np area=1
    5 : m.x.m1 d g 0 sub temp nm w=1u
    6 : e.x.e1 a b c d 4
    7 : r.x.r1 a b 10k x:rmod
    8 : w.x.w1 a b v.x.v1 sw off
    9 : f.x.f1 n 0 v.x.v1 2
   10 : a.x.a1 %vd [ b 0 c 0 ] %vd ( out 0 ) poly
   11 : .model np npn
   11 : .model dmod d ( is=1e-14 )
   12 : .model x:rmod r rsh=1
   13 : .model nm nmos(level=14)
   14 : m.x.m2 d g 0 sub binned off w=1u
   15 : .model binned.12 pmos level=   5.400000000000000e+01
   16 : m.x.m3 d g 0 np.1 unlisted
   17 : q.x.q3 c b np np
   18 : .end
"""
    (entry,), diagnostics = _extract(tmp_path, ("X",), text)
    assert not diagnostics
    elements = entry["elements"]
    assert [(e["model"], [t["node"] for t in e["terminals"]]) for e in elements] == [
        ("dmod", ["a", "0"]),
        ("np", ["c", "b", "e"]),
        ("np", ["c", "b", "e", "sub"]),
        ("nm", ["d", "g", "0", "sub", "temp"]),
        (None, ["a", "b", "c", "d"]),
        ("x:rmod", ["a", "b"]),
        ("sw", ["a", "b"]),
        (None, ["n", "0"]),
        ("poly", ["b", "0", "c", "0", "out", "0"]),
        ("binned", ["d", "g", "0", "sub"]),
        ("unlisted", ["d", "g", "0", "np.1"]),
        ("np", ["c", "b", "np"]),
    ]
    assert elements[9]["terminals"][3] == {"position": 4, "node": "sub", "name": "bulk"}
    # Nothing in the listing says what this fourth node is.
    assert elements[10]["terminals"][3] == {"position": 4, "node": "np.1"}
    assert [t["name"] for t in elements[0]["terminals"]] == ["anode", "cathode"]
    assert [t["name"] for t in elements[2]["terminals"]] == [
        "collector",
        "base",
        "emitter",
        "substrate",
    ]
    assert elements[3]["terminals"][4] == {"position": 5, "node": "temp"}


def test_net_named_after_a_model_stays_a_net(tmp_path):
    # From ngspice-47. The drain net `d` is also a diode model, and the MOS
    # names the family of its one bin.
    text = b"""\
     3 : .model nm.1 nmos level=54 lmin=0.1u lmax=2u wmin=0.1u wmax=2u
     4 : .model d d
     5 : v1 d 0 1
     6 : v2 g 0 1
     8 : m.x1.m1 d g 0 x1.sub! nm w=1u l=1u
     9 : d.x1.d1 0 d d
    12 : .end
"""
    (cell,), diagnostics = _extract(tmp_path, ("X1",), text)
    assert not diagnostics
    assert [
        (e["path"], e["model"], [(t["node"], t["name"]) for t in e["terminals"]])
        for e in cell["elements"]
    ] == [
        (
            "x1.m1",
            "nm",
            [("d", "drain"), ("g", "gate"), ("0", "source"), ("x1.sub!", "bulk")],
        ),
        ("x1.d1", "d", [("0", "anode"), ("d", "cathode")]),
    ]


def test_three_node_vdmos_can_have_a_trailing_flag(tmp_path):
    text = b"""\
     5 : .model pm  vdmosp ( )
     6 : m1 in in 0 pm off
     8 : .end
"""
    (entry,), diagnostics = _extract(tmp_path, ("M1",), text)
    assert not diagnostics
    (mos,) = entry["elements"]
    assert mos["model"] == "pm"
    assert [t["node"] for t in mos["terminals"]] == ["in", "in", "0"]


@pytest.mark.parametrize("kind", ["R", "C", "L"])
def test_listing_with_only_an_ignored_passive_is_still_readable(tmp_path, kind):
    text = f"1 : {kind}1 in 0\n2 : .end\n"
    (entry,), (warning,) = _extract(tmp_path, (kind + "1",), text.encode())
    assert entry["status"] == "unmatched"
    assert warning["code"] == "terminal_instance_unmatched"


def test_dots_in_a_primitive_never_start_a_subtree(tmp_path):
    text = b"""\
    1 : r.foo in 0 1k
    2 : r.x1.x2.r1.x3.r4 in 0 2k
    3 : .end
"""
    names = ("R", "R.foo", "X1", "X1.X2", "X1.X2.R1", "X1.X2.R1.X3", "X1.X2.R1.X3.R4")
    entries, diagnostics = _extract(tmp_path, names, text)
    assert [
        entry["instance"] for entry in entries if entry["status"] == "unmatched"
    ] == ["R", "X1.X2.R1", "X1.X2.R1.X3"]
    assert len(diagnostics) == 3
    assert entries[2]["elements"] == entries[3]["elements"] == entries[6]["elements"]


@pytest.mark.parametrize(
    ("params", "role"),
    [
        ("", "bulk"),
        ("(level 1)", "bulk"),
        ("level = +10", None),
        ("level=unknown", None),
        ("level=1+9", None),
        ("level=", None),
    ],
)
def test_only_a_known_planar_level_names_the_bulk(tmp_path, params, role):
    text = f"1 : .model nm nmos {params}\n2 : m1 d g s b nm\n3 : .end\n"
    (entry,), diagnostics = _extract(tmp_path, ("M1",), text.encode())
    assert not diagnostics
    fourth = entry["elements"][0]["terminals"][3]
    assert fourth["node"] == "b"
    assert fourth.get("name") == role


@pytest.mark.parametrize(
    "text",
    [
        None,
        b"",
        b"bad data",
        b"1 : ,\n2 : .end\n",
        b"3 : .end\n",
        b"1 : r1 a b 1k\n\xff\n3 : .end\n",
        # A short write may leave a complete match before the cutoff.
        b"1 : r1 a b 1k\n2 : r.x2.",
        b"1 : r1 a b 1k\n2 : .ends\n",
        b"1 : r1 a b 1k\n.end\n",
    ],
)
def test_unavailable_is_distinct_from_no_match(tmp_path, text):
    entries, diagnostics = _extract(tmp_path, ("R1", "X2"), text)
    assert entries == [
        {"instance": name, "status": "listing_unavailable", "elements": None}
        for name in ("R1", "X2")
    ]
    (diag,) = diagnostics
    assert diag["code"] == "terminal_listing_unavailable"
    assert diag["severity"] == "warning"


def test_reused_directory_and_disabled_deck(tmp_path):
    path = tmp_path / listing.FILENAME
    path.write_text("1 : r.x1.r1 a b 1k\n")
    terminals.clear_stale((), str(tmp_path))
    assert path.is_file()
    terminals.clear_stale(("X1",), str(tmp_path))
    assert not path.exists()
    lines = sim._corner_deck_control_lines(
        point=sim.CornerPoint(None, {}, 27),
        analysis={"kind": "dc", "args": "v1 0 1 0.1"},
        measurements_spec=[],
        raw_path=None,
        osdi_preload=(),
    )
    assert lines == [".control", "dc v1 0 1 0.1", "quit", ".endc"]


def test_rerun_removes_stale_listing_and_event_window_before_launch(tmp_path):
    """Both features keep a sidecar in a retained corner directory. Neither may
    survive into a run whose engine stops before its control block."""
    engine = tmp_path / "ngspice"
    # The version probe also runs this stub, outside any corner directory.
    engine.write_text("#!/bin/sh\n[ -f corner.cir ] && ls > seen.txt\nexit 1\n")
    engine.chmod(0o755)
    (tmp_path / "body.cir").write_text("V1 out 0 1\nR1 out 0 1k\n")
    window = {"of": "v(out)", "reduce": "max", "from": "1n"}
    window["to"] = {"when": "v(out)", "crosses": 0.5, "edge": "rise"}
    request = {
        "netlist": "body.cir",
        "analysis": {"kind": "tran", "args": "1n 10n"},
        "measurements": [{"name": "peak", "windowed": window}],
        "options": {
            "report_terminals": ["R1"],
            "keep_artifacts": True,
            "ngspice_binary": str(engine),
        },
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))

    def run():
        report = sim.run_sim(
            str(path), backend="local", artifacts_dir=str(tmp_path / "out")
        )
        return report["corners"][0]

    corner_dir = Path(run()["artifacts"]["deck"]).parent
    stale = {listing.FILENAME, "windowed_0.raw"}
    (corner_dir / listing.FILENAME).write_text("1 : r1 out 0 1k\n")
    (corner_dir / "windowed_0.raw").write_text("previous run")
    corner = run()
    assert stale.isdisjoint((corner_dir / "seen.txt").read_text().split())
    assert corner["report_terminals"] == [
        {"instance": "R1", "status": "listing_unavailable", "elements": None}
    ]


@pytest.mark.parametrize("version", ["0.10.18", "0.10.19.dev1"])
def test_old_workers_cannot_silently_ignore_the_option(tmp_path, version):
    request = {"options": _OPTION}
    features = batch._request_features(request)
    assert features == ["options.report_terminals"]
    assert batch._missing_runner_features(features, "0.10.18") == features
    assert batch._missing_runner_features(features, "0.10.19") == []
    worker = tmp_path / "klt"
    worker.write_text(
        f'#!/bin/sh\nif [ "$1" = --version ]; then echo "klt {version}"; '
        'else echo "dry run ok"; fi\n'
    )
    worker.chmod(0o755)
    for prefix in (
        batch.remote_feature_preflight(request),
        batch.runner_preflight_script(
            "0.10.19", enforce=False, required_features=tuple(features)
        ),
    ):
        result = subprocess.run(
            ["bash", "-c", prefix + "echo launched"],
            env={
                **os.environ,
                "PATH": f"{tmp_path}:{os.environ['PATH']}",
                "EDA_OUTPUT_DIR": str(tmp_path),
            },
            capture_output=True,
            text=True,
        )
        assert result.returncode == 87
        assert "options.report_terminals" in result.stderr
        assert "launched" not in result.stdout


def test_current_worker_passes_capability_probe():
    subprocess.run(
        ["bash", "-c", f"probe() {terminals.WORKER_PROBE}; probe"],
        env={
            **os.environ,
            "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}",
        },
        check=True,
    )
