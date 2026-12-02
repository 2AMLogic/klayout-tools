"""Library include pinning and preparation-disclosure tests for the Netgen
source-reading route of ``layout.form: "subckt-call"`` (issue #8306).

Split out of ``test_lvs_layout_form_netgen.py`` (500-line ceiling); the
fixtures are that module's.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest

from klayout_tools import lvs_netgen
from klayout_tools.cli import main
from klayout_tools.lvs import check_lvs_report, rerun_lvs_report, run_lvs
from test_lvs_layout_form_netgen import (
    BUF_LAYOUT,
    BUF_LIBRARY,
    BUF_VERILOG,
    MINI_NETGEN_SETUP,
    _buf_gate_request,
    _write,
    netgen_info,
    validate_schema,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    (tmp_path / ".git").mkdir()
    return tmp_path


def _include_library_request(tmp_path: Path, *, engine: str):
    """``BUF_LIBRARY`` split at its subcircuit boundary: header and ``.ends`` in
    the pin-order library, the four X cards in a file it ``.include``s."""
    header, body = BUF_LIBRARY.split("\n", 1)
    body = body.rsplit(".ends", 1)[0]
    inc_path = tmp_path / "device-model.spice"
    _write(inc_path, body)
    lib_text = f"{header}\n.include {inc_path}\n.ends\n"
    setup = MINI_NETGEN_SETUP if engine == "netgen" else None
    req, lib_path = _buf_gate_request(
        tmp_path, engine=engine, lib_text=lib_text, setup=setup
    )
    return req, inc_path, body


@pytest.mark.parametrize("engine", ["klayout", "netgen"])
def test_pin_order_library_includes_are_pinned_and_checked(tmp_path, capsys, engine):
    if engine == "netgen" and netgen_info()[0] is None:
        pytest.skip("netgen is not installed on this machine")
    req, inc_path, body = _include_library_request(tmp_path, engine=engine)
    req_path = _write(tmp_path / "req.json", json.dumps(req))
    report = run_lvs(json.dumps(req))
    validate_schema(report)
    (source,) = report["provenance"]["pin_order_sources"]
    digest = hashlib.sha256(inc_path.read_bytes()).hexdigest()
    assert source["includes"] == [{"path": str(inc_path), "sha256": digest}]
    saved = Path(_write(tmp_path / "saved.json", json.dumps(report)))

    def check(fmt: str = "json") -> tuple[int, str]:
        code = main(["lvs", "--check", str(saved), "--format", fmt])
        return code, capsys.readouterr().out

    assert check()[0] == 0
    # An edit inside the included file: drifted (3), naming the included file.
    inc_path.write_text(body.replace("w=520000u", "w=1040000u", 1), encoding="utf-8")
    code, out = check()
    assert code == 3
    (bad,) = [c for c in json.loads(out)["checks"] if not c["match"]]
    assert bad["field"] == "provenance.pin_order_sources[0].includes[0].sha256"
    assert bad["file"] == str(inc_path)
    assert str(inc_path) in check("text")[1]
    if engine == "netgen":  # Netgen reads the include, so the fresh compare agrees.
        assert main(["lvs", req_path, "--format", "json"]) == 3
        capsys.readouterr()
    # A deleted include: unverifiable (4); restored: match (0).
    inc_path.unlink()
    code, out = check()
    assert code == 4 and json.loads(out)["status"] == "unverifiable"
    inc_path.write_text(body, encoding="utf-8")
    assert check()[0] == 0

    # A report written before the includes key replays unchanged.
    legacy = json.loads(saved.read_text(encoding="utf-8"))
    (entry,) = legacy["provenance"]["pin_order_sources"]
    for key in ("sha256", "includes"):
        del entry[key]
    legacy_path = _write(tmp_path / "legacy.json", json.dumps(legacy))
    assert check_lvs_report(legacy_path)["status"] == "match"
    assert rerun_lvs_report(legacy_path)["drift"] == []


@pytest.mark.parametrize(
    ("include_line", "key"),
    [
        (".include $KLT_8306_LIBS/extra.spice", "includes"),
        (".include missing-extra.spice", "includes_error"),
    ],
)
def test_pin_order_library_unpinned_includes_are_listed_as_skipped(
    tmp_path, monkeypatch, include_line, key
):
    monkeypatch.setenv("KLT_8306_LIBS", str(tmp_path / "libs"))
    lib_text = BUF_LIBRARY.replace(".ends", f"{include_line}\n.ends")
    req, _ = _buf_gate_request(tmp_path, lib_text=lib_text)
    report = run_lvs(json.dumps(req))
    validate_schema(report)
    (source,) = report["provenance"]["pin_order_sources"]
    assert source["sha256"] and key in source
    if key == "includes":
        (unhashed,) = source["includes"]
        assert unhashed["sha256"] is None and unhashed["unhashed_reason"] == "env_var"
    else:
        assert source[key].startswith("include closure not recorded")
    result = check_lvs_report(_write(tmp_path / "saved.json", json.dumps(report)))
    # The unpinned include never moves the verdict, but is never silent either.
    assert result["status"] == "match"
    (skip,) = result["skipped"]
    assert skip["field"].startswith("provenance.pin_order_sources[0].includes")


def _preparation_request(tmp_path: Path, *, engine: str = "netgen") -> dict:
    """A power-only ``filler`` circuit on the layout alone and an ``assign``
    port alias in the reference: the two in-memory preparations of the
    gate-level path that disclose themselves."""
    layout = ".subckt filler VPB VNB\nR0 VPB VNB 10k\n.ends\n" + BUF_LAYOUT.replace(
        "sky130_fd_sc_hd__buf_1\n.ends\n",
        "sky130_fd_sc_hd__buf_1\nXfill VPWR VGND filler\n.ends\n",
    ).replace(".subckt top A X VPWR VGND", ".subckt top A X Y VPWR VGND")
    req, _ = _buf_gate_request(
        tmp_path,
        engine=engine,
        layout_text=layout,
        setup=MINI_NETGEN_SETUP if engine == "netgen" else None,
    )
    verilog = (
        BUF_VERILOG.replace("(A, X, VPWR, VGND)", "(A, X, Y, VPWR, VGND)")
        .replace("output X;", "output X, Y;\n  assign Y = X;")
        .replace(".VNB(VGND), .VPB(VPWR), ", "")
    )
    _write(tmp_path / "ref.v", verilog)
    return req


PREPARATION_DISCLOSURES = {
    "topology.power_only_pruned",
    "topology.reference_port_alias_joined",
}


def test_netgen_source_route_does_not_disclose_preparation_it_never_applied(
    tmp_path, monkeypatch
):
    seen: list[tuple[str, str]] = []
    real_run = subprocess.run
    monkeypatch.setattr(lvs_netgen.shutil, "which", lambda c: "/opt/netgen")

    def fake_run(cmd, *args, **kwargs):
        if cmd[0] != "/opt/netgen":
            return real_run(cmd, *args, **kwargs)
        direct = cmd[2] == "source"
        script = Path(cmd[-1]).read_text(encoding="utf-8") if direct else ""
        layout = (
            re.search(r"readnet spice (\S*layout\.spice)", script) if direct else None
        )
        layout_path = layout.group(1) if layout else cmd[3].split()[0]
        seen.append((cmd[2], Path(layout_path).read_text(encoding="utf-8")))
        log = re.search(r"(\S+comp\.out)", script).group(1) if direct else cmd[-1]
        Path(log).write_text(
            "Final result: Circuits match uniquely.\n", encoding="utf-8"
        )
        return subprocess.CompletedProcess(cmd, 0, "Netgen 1.5.316 compiled\n", "")

    monkeypatch.setattr(lvs_netgen.subprocess, "run", fake_run)

    def categories(options: dict) -> set[str]:
        req = _preparation_request(tmp_path)
        req["options"] = {**req.get("options", {}), **options}
        report = run_lvs(json.dumps(req))
        return {m["category"] for m in report["mismatches"]}

    # Netgen reads the original files: the filler is in what it compared, so no
    # prune or alias join may be claimed.
    assert not categories({}) & PREPARATION_DISCLOSURES
    assert seen[-1][0] == "source" and "filler" in seen[-1][1].lower()
    # A requested KLayout-side transform hands Netgen the transformed netlists,
    # which carry (and so disclose) the preparation.
    assert categories({"flatten_reference": True}) >= PREPARATION_DISCLOSURES
    assert seen[-1][0] == "lvs" and "filler" not in seen[-1][1].lower()


@pytest.mark.parametrize(
    ("option", "direct"),
    [
        (None, True),
        ("flatten_layout", False),
        ("flatten_reference", False),
        ("combine_devices_enabled", False),
        ("normalize_stacks", False),
    ],
)
def test_netgen_source_route_is_only_taken_without_a_requested_transform(
    option, direct
):
    """Every KLayout-side transform ``options`` can request keeps the
    serialized-SPICE route, so its disclosure describes what Netgen compared."""
    from types import SimpleNamespace

    from klayout_tools.lvs_netgen_sources import netgen_source_inputs

    opts = SimpleNamespace(
        flatten_layout=False,
        flatten_reference=False,
        combine_devices_enabled=False,
        combine_devices_per_circuit=None,
        normalize_stacks=False,
    )
    if option:
        setattr(opts, option, True)
    stage = SimpleNamespace(
        reference_form="gate-level-verilog",
        reference_pin_order_sources=[{"path": "lib.spice"}],
        reference_netlist_path="ref.v",
    )
    inputs = netgen_source_inputs(
        request={"layout": {"form": "subckt-call", "top": "top"}, "reference": {}},
        opts=opts,
        layout_hash_source="layout.spice",
        layout_circuit=SimpleNamespace(name="top"),
        ref_stage=stage,
        reference_circuit=SimpleNamespace(name="top"),
    )
    assert (inputs is not None) is direct


def test_netgen_source_route_reports_the_filler_netgen_compared(tmp_path):
    if netgen_info()[0] is None:
        pytest.skip("netgen is not installed on this machine")
    report = run_lvs(json.dumps(_preparation_request(tmp_path)))
    categories = {m["category"] for m in report["mismatches"]}
    assert report["status"] == "mismatch" and "device.unmatched" in categories
    assert not categories & PREPARATION_DISCLOSURES
