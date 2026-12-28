"""A local ``--resume`` keys the PDK include the engine is handed (issue
#10556, found reviewing #10544).

The deck writer expands ``$PDK_ROOT`` in an ``.include`` with the install
resolved for ``models.pdk`` / ``models.pdk_root``. The resume key expanded it
from the environment. When the two named different trees, an edit to the
pinned file left the key unchanged: the corner simulated from the old bytes
was reused, and the report's ``runner_sha256`` (issue #10544) gave the digest
of the new bytes for the whole run.

Split from ``test_sim_resume_include_closure.py`` to stay under the per-file
size ratchet; the shared resume helpers are imported from there.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

import pytest

from helpers.subprocess_fakes import _STUB_VERSION_BANNER, fake_completed
from klayout_tools import sim, sim_checkpoint, sim_provenance, sim_resume_engine
from test_sim_resume_include_closure import (
    _interrupt_after_first_record,
    _Interrupted,
    _vout,
    needs_ngspice,
)

INCLUDE = "sky130A/v/r.spice"
TARGET = f"$PDK_ROOT/{INCLUDE}"


def _load(ohms: int) -> str:
    return f"R2 out 0 {ohms}\n"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _tree(root: Path, ohms: int = 1000) -> Path:
    """A PDK root holding the variant ``find_pdk`` looks for and the include."""
    models = root / "sky130A" / "libs.tech" / "ngspice"
    models.mkdir(parents=True)
    (models / "sky130.lib.spice").write_text("* stub\n")
    (root / INCLUDE).parent.mkdir(parents=True)
    (root / INCLUDE).write_text(_load(ohms))
    return root


@pytest.fixture
def trees(tmp_path, monkeypatch):
    """``(pinned, in_environment)``: two PDK trees holding the same include.
    The request pins the first; ``$PDK_ROOT`` names the second."""
    pinned, in_environment = _tree(tmp_path / "P"), _tree(tmp_path / "Q")
    monkeypatch.setenv("PDK_ROOT", str(in_environment))
    (tmp_path / "body.spice").write_text(
        f"* divider\n.param vdd=1.0\nVdd p 0 DC {{vdd}}\nR1 p out 1k\n"
        f".include {TARGET}\nC1 out 0 1n\n"
    )
    return pinned, in_environment


# --------------------------------------------------------------------------- #
# The key.
# --------------------------------------------------------------------------- #


def _key(tmp_path, pin):
    return sim_checkpoint.netlist_closure_key(
        {}, str(tmp_path / "body.spice"), local=True, pdk_root=pin
    )


def test_local_key_reads_the_pinned_tree_not_the_environment_s(tmp_path, trees):
    pinned, in_environment = trees
    key = _key(tmp_path, str(pinned))

    assert [set(entry) for entry in key] == [{"sha256"}]
    # Content digests, no path: where both roots hold the same bytes the key
    # is the one the environment gave, so an existing checkpoint still resumes.
    assert key == _key(tmp_path, None)

    (pinned / INCLUDE).write_text(_load(3000))
    assert _key(tmp_path, str(pinned)) != key
    assert _key(tmp_path, None) == key  # the tree the run never reads

    (pinned / INCLUDE).write_text(_load(1000))
    (in_environment / INCLUDE).write_text(_load(3000))
    assert _key(tmp_path, str(pinned)) == key


def test_local_key_resolves_under_the_pin_with_the_environment_unset(
    tmp_path, trees, monkeypatch
):
    """The deck writer needs no ``$PDK_ROOT`` in the environment once the
    request pins an install, so neither does the key."""
    pinned, _ = trees
    monkeypatch.delenv("PDK_ROOT")

    key = _key(tmp_path, str(pinned))

    assert [set(entry) for entry in key] == [{"sha256"}]
    assert _key(tmp_path, str(pinned)) == key
    assert [set(entry) for entry in _key(tmp_path, None)] == [{"unresolved", "nonce"}]


def test_local_key_never_matches_a_nested_environment_target(tmp_path, trees):
    """The deck writer expands only the netlist body's own targets, so a
    ``$PDK_ROOT`` target the pinned file names in turn is unverifiable
    (#10229): no corner is reused, pin or no pin."""
    pinned, _ = trees
    (pinned / INCLUDE).write_text(".include $PDK_ROOT/sky130A/v/leaf.spice\n")
    (pinned / "sky130A/v/leaf.spice").write_text(_load(1000))
    key = _key(tmp_path, str(pinned))

    assert [set(entry) for entry in key] == [{"unresolved", "nonce"}]
    assert "nested host-resolved include" in key[0]["unresolved"]
    assert _key(tmp_path, str(pinned)) != key


def test_local_key_reads_a_pdk_root_lib_card_from_the_pinned_tree(tmp_path, trees):
    """The inline walk expands a ``.lib`` card's ``$PDK_ROOT`` too (#10229),
    so it takes the pin as well."""
    pinned, in_environment = trees

    def library(root, ohms):
        (root / INCLUDE).write_text(f".lib tt\n{_load(ohms)}.endl tt\n")

    library(pinned, 1000)
    library(in_environment, 1000)
    (tmp_path / "body.spice").write_text(f"* lib\n.lib {TARGET} tt\n")
    key = _key(tmp_path, str(pinned))

    assert [set(entry) for entry in key] == [{"sha256"}]
    library(in_environment, 3000)
    assert _key(tmp_path, str(pinned)) == key
    library(pinned, 3000)
    assert _key(tmp_path, str(pinned)) != key


@pytest.mark.parametrize(
    ("pdk", "engine", "pin"),
    [
        ({"root": "/pdks/pinned"}, "ngspice", "/pdks/pinned"),
        # The docs' claim: an `xyce` run reads `$PDK_ROOT` from the environment.
        ({"root": "/pdks/pinned"}, "xyce", None),
        (None, "ngspice", None),
    ],
)
def test_only_an_ngspice_run_with_a_resolved_install_pins_pdk_root(pdk, engine, pin):
    assert sim_provenance.deck_pdk_root(pdk, engine) == pin


# --------------------------------------------------------------------------- #
# The first row of the #10550 review table, end to end.
# --------------------------------------------------------------------------- #


def _request(tmp_path, pinned) -> Path:
    request = {
        "backend": "local",
        "netlist": "body.spice",
        "models": {"pdk": "sky130A", "pdk_root": str(pinned)},
        "analysis": {"kind": "tran", "args": "1n 5u"},
        "corners": {"supply_v": {"vdd": [1.0, 2.0]}},
        "measurements": [
            {
                "name": "vout",
                "unit": "V",
                "spice": ".meas tran vout FIND v(out) AT=5u",
            }
        ],
        "options": {"timeout_s": 25, "max_workers": 1},
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return path


def _interrupted_after_one_corner(request, artifacts, monkeypatch) -> None:
    """klt dies during the second corner: the checkpoint holds the first."""
    with monkeypatch.context() as patch:
        _interrupt_after_first_record(patch)
        with pytest.raises(_Interrupted):
            sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)
    checkpoint = json.loads((artifacts / "checkpoint.json").read_text())
    assert len(checkpoint["completed"]) == 1


def _runner_sha256(report: dict) -> str | None:
    (entry,) = [e for e in report["environment"]["netlist_closure"] if "target" in e]
    assert entry["target"] == TARGET and entry["sha256"] is None
    return entry["runner_sha256"]


def _stub_engine_reading_its_include(monkeypatch) -> None:
    """Stand in for ngspice with an engine that opens the include the deck
    writer handed it: ``vout`` is that file's divider ratio, so each corner's
    value says which bytes it was simulated from (0.5 at 1k, 0.75 at 3k)."""
    real_run = sim.subprocess.run

    def fake_run(cmd, capture_output, text, timeout, cwd=None, env=None, **kw):
        if "--version" in cmd:
            return fake_completed(_STUB_VERSION_BANNER)
        if "-o" not in cmd:
            kw.update(capture_output=capture_output, text=text, timeout=timeout)
            return real_run(cmd, cwd=cwd, env=env, **kw)
        log_path = cmd[cmd.index("-o") + 1]
        handed = Path(os.path.dirname(log_path), "netlist.expanded.cir").read_text()
        include = re.search(r"^\.include (\S+)$", handed, re.MULTILINE).group(1)
        ohms = float(re.search(r"R2 out 0 (\d+)", Path(include).read_text()).group(1))
        with open(log_path, "w", encoding="utf-8") as handle:
            handle.write(f"vout                =  {ohms / (1000 + ohms):.5e}\n")
        return fake_completed()

    monkeypatch.setattr(sim.subprocess, "run", fake_run)
    monkeypatch.setattr(
        sim_resume_engine,
        "local_engine_identity",
        lambda binary: {
            "ngspice_binary": binary,
            "binary_sha256": "a" * 64,
            "version_banner": _STUB_VERSION_BANNER.strip(),
        },
    )


@pytest.mark.usefixtures("real_build_identity_git", "bare_name_ngspice_resolution")
def test_resume_never_reports_a_digest_a_reused_corner_was_not_simulated_from(
    tmp_path, trees, monkeypatch
):
    """Interrupted after one corner, then the *pinned* include is edited while
    ``$PDK_ROOT`` names another tree. The stored corner came from the old
    bytes, so it is rerun, and the digest the report states is the digest of
    the file every corner in it was simulated from."""
    pinned, _ = trees
    request, artifacts = _request(tmp_path, pinned), tmp_path / "results"
    _stub_engine_reading_its_include(monkeypatch)
    _interrupted_after_one_corner(request, artifacts, monkeypatch)
    (pinned / INCLUDE).write_text(_load(3000))

    resumed = sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)

    assert resumed["environment"]["resume"]["resumed_corners"] == 0
    assert _vout(resumed) == pytest.approx([0.75, 0.75])
    assert _runner_sha256(resumed) == _sha(_load(3000))


@pytest.mark.usefixtures("real_build_identity_git", "bare_name_ngspice_resolution")
def test_resume_still_reuses_a_corner_when_the_pinned_include_is_unchanged(
    tmp_path, trees, monkeypatch
):
    """The other tree changing is not this run's business: the pinned file is
    the one the corner was simulated from, and it still has the same bytes."""
    pinned, in_environment = trees
    request, artifacts = _request(tmp_path, pinned), tmp_path / "results"
    _stub_engine_reading_its_include(monkeypatch)
    _interrupted_after_one_corner(request, artifacts, monkeypatch)
    (in_environment / INCLUDE).write_text(_load(3000))

    resumed = sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)

    assert resumed["environment"]["resume"]["resumed_corners"] == 1
    assert _vout(resumed) == pytest.approx([0.5, 0.5])
    assert _runner_sha256(resumed) == _sha(_load(1000))


@needs_ngspice
def test_first_row_of_the_review_table_with_real_ngspice(tmp_path, trees, monkeypatch):
    """The reviewer's reproduction: 1 V and 2 V corners over a 1k/1k divider,
    killed during the second, the pinned include edited to 3k, then resumed.
    Before the fix this reported ``[0.5, 1.5]`` with one resumed corner."""
    pinned, _ = trees
    request, artifacts = _request(tmp_path, pinned), tmp_path / "results"
    _interrupted_after_one_corner(request, artifacts, monkeypatch)
    (pinned / INCLUDE).write_text(_load(3000))

    resumed = sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)
    fresh = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "fresh"))

    assert resumed["environment"]["resume"]["resumed_corners"] == 0
    assert _vout(resumed) == pytest.approx([0.75, 1.5], abs=1e-5)
    assert _vout(resumed) == _vout(fresh)
    assert _runner_sha256(resumed) == _runner_sha256(fresh) == _sha(_load(3000))
