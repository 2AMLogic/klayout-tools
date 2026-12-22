"""Pinned file references that an off-host job would not receive (review of
PR #10215, issue #10175).

:func:`klayout_tools.sim_mismatch_closure.flatten` pins a spliced fragment's
file references to this host's absolute paths. The stager ships a pinned
``.include`` with nothing after its target and nothing else, so every other pin
is refused before an upload.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import sim
from test_sim_mismatch_gate_offhost import (
    DUT,
    FAMILIES,
    NETLIST,
    ROWS,
    _batch_request,
    _batch_transport,
    _capture_worker_decks,
    _remote_request,
    _remote_transport,
    _rows,
    _write_fixture,
    _write_request,
)

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

#: Cards a fragment can carry whose pinned target would reach the job as this
#: host's absolute path, each with the refused card's line within those cards.
UNSHIPPABLE = {
    "lib": (".lib params.lib tt\n", 1),
    "lib-comment": ('.LIB "params.lib" tt ; c\n', 1),
    "lib-file-continued": (".lib\n+ params.lib tt\n", 1),
    "lib-section-continued": (".lib params.lib\n+ tt\n", 1),
    "source": (".control\nsource params.lib\n.endc\n", 2),
    "kept-include-comment": (".subckt s a\n.include params.lib $ c\n.ends\n", 2),
}


def _add_cards(tmp_path: Path, cards: str) -> Path:
    """Append ``cards`` to the fragment, beside the file they name."""
    (tmp_path / "params.lib").write_text(".lib tt\n.param rload=250\n.endl tt\n")
    fragment = tmp_path / "dut.spice"
    fragment.write_text(fragment.read_text() + cards)
    return fragment


@pytest.mark.parametrize("form", UNSHIPPABLE)
@pytest.mark.parametrize("backend", ["batch", "remote"])
def test_a_pin_the_stager_cannot_ship_is_refused_before_upload(
    tmp_path, monkeypatch, backend, form
):
    family = FAMILIES[0]
    _write_fixture(tmp_path, family)
    cards, offset = UNSHIPPABLE[form]
    fragment = _add_cards(tmp_path, cards)
    line = len(DUT.splitlines()) + offset
    _capture_worker_decks(monkeypatch)
    if backend == "batch":
        sent = _batch_transport(tmp_path, monkeypatch)
        request = _batch_request(tmp_path, family)
    else:
        sent = _remote_transport(tmp_path, monkeypatch)
        request = _remote_request(family)
    path = _write_request(tmp_path, request)

    for dry_run in (True, False):
        with pytest.raises(sim.SimError) as refusal:
            sim.run_sim(str(path), dry_run=dry_run)
        assert f"'{fragment}' line {line}:" in str(refusal.value)
        assert "--backend local" in str(refusal.value)
    assert not sent


def test_a_kept_include_the_stager_ships_is_not_refused(tmp_path, monkeypatch):
    family = FAMILIES[0]
    _write_fixture(tmp_path, family)
    _add_cards(tmp_path, ".subckt s a\n.include params.lib\n.ends\n")
    _capture_worker_decks(monkeypatch)
    uploads = _batch_transport(tmp_path, monkeypatch)
    path = _write_request(tmp_path, _batch_request(tmp_path, family))

    sim.run_sim(str(path))

    ((_worker_request, inputs),) = uploads.values()
    assert '.include "params.lib"' in inputs[NETLIST].decode()
    assert str(tmp_path) not in inputs[NETLIST].decode()


def test_a_single_unit_host_default_run_keeps_its_pins(tmp_path, monkeypatch):
    """One sample under ``$KLT_SIM_BACKEND=batch`` stays on this host, so
    nothing is uploaded and the pinned path is valid."""
    family = FAMILIES[0]
    _write_fixture(tmp_path, family)
    _add_cards(tmp_path, ".lib params.lib tt\n")
    decks = _capture_worker_decks(monkeypatch)
    uploads = _batch_transport(tmp_path, monkeypatch)
    request = _batch_request(tmp_path, family, samples=1)
    del request["backend"]
    monkeypatch.setenv(sim.BACKEND_ENV, "batch")
    path = _write_request(tmp_path, request)

    report = sim.run_sim(str(path))

    assert report["environment"]["backend"]["resolved"] != "batch"
    assert _rows(report) == ROWS
    assert len(decks) == 1
    assert not uploads
