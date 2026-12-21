"""PDK-ambiguity reporting in ``klt sim`` across alias spellings (issue #10153).

A ``$PDK_ROOT`` naming the symlink-resolved revision dir of the store install
a search root reaches anyway used to raise the #2564 warning on every run from
such a client -- and the remedy that warning names on ``backend: batch``,
"set $PDK_ROOT", is exactly what the caller had done -- stamping every report
with ``provenance.pdk.ambiguous_sources``. The resolver now identifies an
install by its variant directory's realpath, so the warning and the
provenance key appear only for a genuinely separate install.

Split out of ``test_sim.py`` (file-size ratchet); shares its PDK-store helpers.
"""

from __future__ import annotations

import json
import os

import pytest

from klayout_tools import pdk, sim
from klayout_tools.cli import main
from test_sim import (
    _isolate_pdk_search,
    _make_pdk_store,
    _pdk_request,
    _stub_subprocess_run,
    _write_body,
)

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_STAMP = "open_pdks aaaa111"


def _symlinked_store(base, name, *, stamp=_STAMP):
    """``_make_pdk_store`` behind the PDK-manager symlink layout: the store
    root's ``<variant>`` links into ``<family>/versions/<rev>/<variant>``.

    Returns ``(store_root, revision_dir)``.
    """
    store = base / name
    revision = _make_pdk_store(store / "sky130" / "versions", "abc123", stamp=stamp)
    os.symlink(revision / "sky130A", store / "sky130A")
    return store, revision


def _alias_request(tmp_path, monkeypatch, stores):
    """A sky130A request whose ``$PDK_ROOT`` names the revision dir of the
    first (symlinked) store; the search space is ``stores`` and nothing else."""
    _write_body(tmp_path)
    _isolate_pdk_search(monkeypatch, stores)
    _stub_subprocess_run(monkeypatch, log_text="clean run\n")
    return _pdk_request(tmp_path)


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_cli_symlink_alias_of_the_selected_install_is_not_ambiguity(
    tmp_path, monkeypatch, capsys, fmt
):
    store, revision = _symlinked_store(tmp_path, "volare")
    request = _alias_request(tmp_path, monkeypatch, [store])
    monkeypatch.setenv("PDK_ROOT", str(revision))
    args = ["sim", str(request)] + (["--format", "json"] if fmt == "json" else [])

    main(args)

    captured = capsys.readouterr()
    assert "installs provide PDK variant" not in captured.err
    assert "pdk: WARNING" not in captured.out
    if fmt == "json":
        block = json.loads(captured.out)["provenance"]["pdk"]
        assert block["source"] == "PDK_ROOT environment variable"
        assert block["version"] == _STAMP
        assert "ambiguous_sources" not in block


def test_cli_batch_dry_run_with_symlink_alias_emits_no_warning(
    tmp_path, monkeypatch, capsys
):
    """The issue's reproduction: ``klt sim --dry-run --backend batch`` under
    the revision-dir spelling. Nothing is submitted on a dry run."""
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)
    store, revision = _symlinked_store(tmp_path, "volare")
    request = _alias_request(tmp_path, monkeypatch, [store])
    monkeypatch.setenv("PDK_ROOT", str(revision))

    main(["sim", str(request), "--backend", "batch", "--dry-run"])

    captured = capsys.readouterr()
    assert "installs provide PDK variant" not in captured.err
    assert f"skipped {store}" not in captured.err


def test_cli_keeps_a_real_competitor_and_drops_the_alias(tmp_path, monkeypatch, capsys):
    """A separate physical install still produces the #2564 evidence -- with
    the store alias gone from it, so the evidence names one competitor."""
    store, revision = _symlinked_store(tmp_path, "volare")
    ciel = _make_pdk_store(tmp_path, "ciel", stamp="open_pdks bbbb222")
    request = _alias_request(tmp_path, monkeypatch, [store, ciel])
    monkeypatch.setenv("PDK_ROOT", str(revision))

    main(["sim", str(request), "--format", "json"])

    captured = capsys.readouterr()
    block = json.loads(captured.out)["provenance"]["pdk"]
    assert block["ambiguous_sources"] == [f"search root: {ciel}"]
    assert "klt: warning: 2 installs provide PDK variant 'sky130A'" in captured.err
    assert f"skipped {ciel}" in captured.err
    assert f"skipped {store}" not in captured.err


def test_isolated_alias_search_matches_the_resolver(tmp_path, monkeypatch):
    """The CLI fixtures and the resolver agree on the alias: one install."""
    store, revision = _symlinked_store(tmp_path, "volare")
    _isolate_pdk_search(monkeypatch, [store])
    monkeypatch.setenv("PDK_ROOT", str(revision))

    report = pdk.find_pdk(variant="sky130A")

    assert report["resolved_via"] == "PDK_ROOT environment variable"
    assert report["ambiguous_roots"] == []
