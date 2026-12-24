"""A symlinked library's resume key hashes the file ngspice loads (issue #10636).

``lib/models.lib`` is a symlink to ``shared/models.lib``, whose
``.include load.inc`` the engine resolves beside the real file. The local
``--resume`` key walks the same closure as the off-host stager
(:func:`klayout_tools.sim_local_closure.local_closure`), which used to
search the directory of the path as written: it hashed a ``load.inc``
beside the symlink that ngspice never reads, so editing the real one left
a finished corner eligible for resume.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest

from klayout_tools import sim, sim_checkpoint
from test_sim_resume_include_closure import (
    BODY,
    _interrupt_after_first_record,
    _Interrupted,
    _local_request,
    _vout,
    _write_divider,
)

needs_ngspice = pytest.mark.skipif(
    shutil.which("ngspice") is None, reason="ngspice absent"
)


def _symlinked_library(tmp_path) -> tuple[Path, Path]:
    """The divider's library reached through a symlink: the body's ``.lib``
    names ``lib/models.lib``, a symlink to ``shared/models.lib``, whose
    ``.include load.inc`` ngspice resolves beside the real file. A second
    ``load.inc`` beside the symlink is the file the key used to hash.
    Returns ``(the file loaded, the decoy)``."""
    _write_divider(tmp_path)
    shared, lib = tmp_path / "shared", tmp_path / "lib"
    shared.mkdir()
    lib.mkdir()
    (shared / "models.lib").write_text(".lib tt\n.include load.inc\n.endl tt\n")
    (tmp_path / "load.inc").rename(shared / "load.inc")
    (lib / "load.inc").write_text("* beside the symlink, never loaded\nR2 out 0 900\n")
    os.symlink("../shared/models.lib", lib / "models.lib")
    (tmp_path / "body.spice").write_text(
        BODY.replace('.include "parts.inc"', f'.lib "{lib / "models.lib"}" tt')
    )
    return shared / "load.inc", lib / "load.inc"


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _closure_key(tmp_path) -> list[dict]:
    return sim_checkpoint.netlist_closure_key(
        {}, str(tmp_path / "body.spice"), local=True
    )


def test_closure_key_names_the_file_beside_the_real_symlinked_library(tmp_path):
    leaf, decoy = _symlinked_library(tmp_path)

    key = _closure_key(tmp_path)

    assert key == [
        {"sha256": digest}
        for digest in map(_digest, (tmp_path / "lib" / "models.lib", leaf))
    ]
    assert _digest(decoy) not in [entry["sha256"] for entry in key]
    leaf.write_text("R2 out 0 900\n")
    assert _closure_key(tmp_path) != key


def test_closure_key_of_a_library_that_is_not_a_symlink_is_its_files_digests(
    tmp_path,
):
    """A plain library's key is what it was: the digests of its files in
    read order, with no path in them, so moving the tree keeps the key."""
    _write_divider(tmp_path)
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "models.lib").write_text(".lib tt\n.include load.inc\n.endl tt\n")
    (tmp_path / "load.inc").rename(lib / "load.inc")
    (tmp_path / "body.spice").write_text(
        BODY.replace('.include "parts.inc"', f'.lib "{lib / "models.lib"}" tt')
    )

    assert _closure_key(tmp_path) == [
        {"sha256": digest}
        for digest in map(_digest, (lib / "models.lib", lib / "load.inc"))
    ]


@needs_ngspice
@pytest.mark.parametrize("edit", [True, False], ids=["edited", "unchanged"])
def test_edit_beside_the_real_symlinked_library_invalidates_a_partial_local_checkpoint(
    tmp_path, monkeypatch, edit
):
    """After an interrupted two-corner run, editing the file ngspice loads
    makes ``--resume`` recompute the finished corner; with nothing edited,
    the corner is still resumed."""
    leaf, decoy = _symlinked_library(tmp_path)
    request = _local_request(tmp_path)
    artifacts = tmp_path / "results"
    with monkeypatch.context() as patch:
        _interrupt_after_first_record(patch)
        with pytest.raises(_Interrupted):
            sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)
    completed = json.loads((artifacts / "checkpoint.json").read_text())["completed"]
    assert len(completed) == 1
    if edit:
        leaf.write_text("R2 out 0 900\n")

    resumed = sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)
    fresh = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "fresh"))

    assert resumed["environment"]["resume"]["resumed_corners"] == (0 if edit else 1)
    assert _vout(resumed) == _vout(fresh)
    expected = [0.473684, 0.568421, 0.663158] if edit else [0.5, 0.6, 0.7]
    assert _vout(resumed) == pytest.approx(expected, abs=1e-5)
    assert resumed["status"] == fresh["status"] == ("fail" if edit else "pass")
    closure = fresh["environment"]["netlist_closure"]
    assert [entry["sha256"] for entry in closure] == [
        _digest(p)
        for p in (tmp_path / "body.spice", tmp_path / "lib" / "models.lib", leaf)
    ]
    assert _digest(decoy) not in [entry["sha256"] for entry in closure]
