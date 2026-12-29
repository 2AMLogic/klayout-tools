"""Executing-host filesource links and ngspice measurements (#11656).

ngspice opens the data beside its top-level deck. klt sim writes that deck
in the corner directory, so each corner needs a link to the record beside
the request's netlist.
"""

from __future__ import annotations

import json
import os
from unittest.mock import Mock

import pytest

from helpers.sim_filesource import DATA, MODEL, _deck, _write
from helpers.tool_probes import SKIP_NO_NGSPICE as needs_ngspice
from klayout_tools import sim
from klayout_tools import sim_staging as st
from klayout_tools import sim_staging_data as sd
from klayout_tools.sim import SimError


def test_link_data_files_links_relative_references_into_the_corner_dir(tmp_path):
    """A relative name is linked under the name it is written with, parents
    created; an absolute name is left to the engine; the same file twice
    is linked once."""
    outside = _write(tmp_path, "elsewhere/abs.dat", DATA)
    _write(tmp_path, "data/noise.dat", DATA)
    _write(tmp_path, "sub/stim.inc", MODEL.format(file='"data/noise.dat"'))
    netlist = _write(
        tmp_path,
        "tb.cir",
        '* tb\n.include "sub/stim.inc"\n'
        f'.model abs filesource (file="{outside}" amploffset=[0] amplscale=[1])\n',
    )
    corner = tmp_path / "corner"

    linked = sd.link_data_files(str(netlist), str(corner))

    assert linked == ("data/noise.dat",)
    assert os.path.isfile(corner / "data" / "noise.dat")
    assert not os.path.lexists(corner / "elsewhere")
    assert sd.link_data_files(str(netlist), str(corner)) == linked


def test_link_data_files_refuses_a_dangling_link_in_a_retained_corner(tmp_path):
    netlist = _deck(tmp_path)
    corner = tmp_path / "corner"
    corner.mkdir()
    destination = corner / "noise.dat"
    destination.symlink_to(tmp_path / "removed.dat")

    with pytest.raises(SimError, match="would overwrite .*noise.dat"):
        sd.link_data_files(str(netlist), str(corner))

    assert destination.readlink() == tmp_path / "removed.dat"


def test_link_data_files_copies_when_a_symlink_cannot_be_made(tmp_path, monkeypatch):
    netlist = _deck(tmp_path)

    def refuse(*_args, **_kwargs):
        raise OSError("no symlinks here")

    monkeypatch.setattr(os, "symlink", refuse)
    sd.link_data_files(str(netlist), str(tmp_path / "corner"))

    assert (tmp_path / "corner" / "noise.dat").read_bytes() == DATA.encode("utf-8")


def test_link_data_files_names_a_missing_file_before_the_launch(tmp_path):
    netlist = _deck(tmp_path)
    (tmp_path / "noise.dat").unlink()

    with pytest.raises(SimError) as excinfo:
        sd.link_data_files(str(netlist), str(tmp_path / "corner"))

    message = str(excinfo.value)
    assert "data file 'noise.dat' not found" in message
    assert "stimulus" not in message
    assert "beside the request's netlist" in message


def test_link_data_files_names_a_missing_file_carried_by_an_include(tmp_path):
    """The linker's walk tolerates the missing file so that it -- not a
    closure error, and not the engine -- names it with the resolution rule."""
    _write(tmp_path, "sub/stim.inc", MODEL.format(file='"noise.dat"'))
    netlist = _write(tmp_path, "tb.cir", '* tb\n.include "sub/stim.inc"\n')

    with pytest.raises(SimError) as excinfo:
        sd.link_data_files(str(netlist), str(tmp_path / "corner"))

    assert "stim.inc' line 1" in str(excinfo.value)


def test_link_data_files_refuses_a_name_that_escapes_the_corner_dir(tmp_path):
    """A local run keeps the name as written, so ``..`` would resolve outside
    the corner directory: refused, with the off-host remedy named."""
    _write(tmp_path, "noise.dat", DATA)
    netlist = _deck(tmp_path)
    moved = _write(
        tmp_path, "sub/tb.cir", netlist.read_text().replace("noise", "../noise")
    )

    with pytest.raises(SimError) as excinfo:
        sd.link_data_files(str(moved), str(tmp_path / "corner"))

    assert "outside the corner directory" in str(excinfo.value)
    assert "flattens" in str(excinfo.value)


# --------------------------------------------------------------------------- #
# The engine, when ngspice is installed: same rule, same meaning
# --------------------------------------------------------------------------- #


@needs_ngspice
@pytest.mark.parametrize("parallel", [False, True])
def test_sweep_discovers_included_data_files_once(tmp_path, monkeypatch, parallel):
    """A filesource only in an include must reach every corner. Count the
    closure walks during dispatch, apart from provenance and resume reads."""
    _write(tmp_path, "noise.dat", DATA)
    _write(tmp_path, "sub/stim.inc", MODEL.format(file='"noise.dat"'))
    netlist = _write(tmp_path, "tb.cir", '* tb\n.include "sub/stim.inc"\n.end\n')
    walk = Mock(wraps=st._stage_netlist_with)
    monkeypatch.setattr(st, "_stage_netlist_with", walk)

    corners, _, _ = sim._run_local(
        parallel=parallel,
        corner_points=[sim.CornerPoint(None, {}, temp) for temp in (10, 20, 30)],
        netlist_path=str(netlist),
        models_lib=None,
        analysis={"kind": "tran", "args": "0.1u 40u"},
        measurements_spec=[{"name": "vmax", "spice": ".meas tran vmax MAX v(n)"}],
        timeout_s=30,
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(tmp_path / "out"),
        max_workers=2,
        request={},
    )

    assert [corner["status"] for corner in corners] == ["pass"] * 3
    assert walk.call_count == 1


def _run(tmp_path, netlist):
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "engine": "ngspice",
                "netlist": str(netlist),
                "analysis": {"kind": "tran", "args": "0.1u 40u"},
                "measurements": [{"name": "vmax", "spice": ".meas tran vmax MAX v(n)"}],
            }
        )
    )
    outdir = str(tmp_path / "out")
    return sim.run_sim(str(request), artifacts_dir=outdir, backend="local")


@needs_ngspice
def test_local_run_resolves_a_relative_file_beside_the_netlist(tmp_path):
    """The acceptance for the local backend: a relative ``file=`` runs with
    the meaning it has off-host. Before #11656 this ended ``ngspice_fatal``
    (``cannot open file``), because the engine read the deck klt writes into
    the corner directory."""
    netlist = _deck(tmp_path)

    report = _run(tmp_path, netlist)

    assert report["status"] == "pass"
    corner = report["corners"][0]
    assert corner["status"] == "pass"
    assert corner["measurements"][0]["value"] == pytest.approx(0.999, abs=0.01)
    closure = report["environment"]["netlist_closure"]
    assert len(closure) == 2
    assert closure[1]["sha256"] != closure[0]["sha256"]


@needs_ngspice
def test_local_run_fails_naming_a_missing_data_file(tmp_path):
    netlist = _deck(tmp_path)
    (tmp_path / "noise.dat").unlink()

    with pytest.raises(SimError) as excinfo:
        _run(tmp_path, netlist)

    assert "data file 'noise.dat' not found" in str(excinfo.value)
