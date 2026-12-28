"""Tests for staging the data file an XSPICE ``filesource`` model reads
(issue #11656, `src/klayout_tools/sim_staging_data.py`).

The gap this module closes: a netlist that replays a precomputed stimulus
with ``.model <m> filesource (file="noise.dat")`` could not run off-host --
the data file was never uploaded, since the stager followed only the
``.include``/``.lib`` closure -- and a relative name did not run locally
either, because ngspice opens it beside the *top-level deck*, which for
`klt sim` is the per-corner directory it writes, not the netlist's own.

One rule on both hosts: a relative ``file=`` is beside the request's
``netlist``. The submitting host stages the file like an include and
rewrites the reference; the executing host links it into the corner
directory before the engine launches. These tests are pure path resolution
over ``tmp_path``; the ngspice measurements are in the ``needs_ngspice``
cases at the end.
"""

from __future__ import annotations

import json
import os
import shutil

import pytest

from klayout_tools import sim, sim_checkpoint
from klayout_tools import sim_staging as st
from klayout_tools import sim_staging_data as sd
from klayout_tools.sim import SimError
from klayout_tools.sim_provenance import closure_entries

DATA = "0 0\n10u 0.5\n20u 1\n30u 0.5\n40u 0\n"
MODEL = (
    ".model filesrc filesource (file={file}\n"
    "+ amploffset=[0] amplscale=[1] timescale=1)\n"
    "a1 %vd([n 0]) filesrc\n"
    "r1 n 0 1k\n"
)
REQUEST = {"engine": "ngspice", "models": {"pdk": "sky130A"}}


def _write(tmp_path, name: str, text: str, binary: bool = False):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if binary:
        path.write_bytes(text)
    else:
        path.write_text(text)
    return path


def _deck(tmp_path, file: str = '"noise.dat"', body: str = MODEL):
    _write(tmp_path, "noise.dat", DATA)
    return _write(tmp_path, "tb.cir", f"* tb\n{body.format(file=file)}.end\n")


def _stage(netlist_path, **overrides):
    fields = dict(netlist_staged_name="netlist.cir", reserved_names=("request.json",))
    fields.update(overrides)
    return st.stage_netlist(str(netlist_path), **fields)


def _job(tmp_path, netlist_path, backend="batch", **overrides):
    fields = dict(
        request_dir=str(tmp_path),
        netlist_staged_name="netlist.cir",
        reserved_names=("request.json",),
        backend=backend,
    )
    fields.update(overrides)
    return st.stage_sim_job(REQUEST, str(netlist_path), **fields)


# --------------------------------------------------------------------------- #
# Submitting host: the file is staged and the reference rewritten
# --------------------------------------------------------------------------- #


def test_data_file_is_staged_and_the_reference_rewritten(tmp_path):
    """The acceptance shape: ``.files`` carries the data file beside the
    netlist, and the ``.model`` names the staged name -- here the flattened
    basename of a file the netlist reached through a directory."""
    _write(tmp_path, "data/record.dat", DATA)
    netlist = _write(
        tmp_path,
        "tb.cir",
        "* tb\n"
        '.model fs filesource (file="data/record.dat"\n'
        "+ amploffset=[0] amplscale=[1] timescale=1)\n"
        "a1 %vd([n 0]) fs\n"
        "r1 n 0 1k\n",
    )

    staged = _stage(netlist)

    assert [item.staged_name for item in staged.files] == ["netlist.cir", "record.dat"]
    data = staged.includes[0]
    assert isinstance(data, sd.StagedDataFile)
    assert data.local_path == str(tmp_path / "data" / "record.dat")
    assert data.content is None  # uploaded byte-for-byte, never re-serialized
    assert 'file="record.dat"\n+ amploffset' in staged.netlist.content
    assert "data/record.dat" not in staged.netlist.content


@pytest.mark.parametrize("backend", ["batch", "remote"])
def test_both_off_host_backends_deliver_the_data_file(tmp_path, backend):
    """``stage_sim_job`` is the one call both job builders make: each ships
    the netlist and the data file, nothing else."""
    netlist = _deck(tmp_path)

    job = _job(tmp_path, netlist, backend=backend)

    assert [item.staged_name for item in job.files] == ["netlist.cir", "noise.dat"]
    assert 'file="noise.dat"' in job.netlist.netlist.content


def test_data_file_named_by_an_included_file_is_staged(tmp_path):
    """A ``.model`` carried by an include follows the same rule: the data
    file is looked up beside the request's netlist (ngspice's own rule for
    the top deck), never beside the include, and that file is rewritten."""
    _write(tmp_path, "data/noise.dat", DATA)
    _write(tmp_path, "sub/stim.inc", MODEL.format(file='"data/noise.dat"'))
    netlist = _write(tmp_path, "tb.cir", '* tb\n.include "sub/stim.inc"\n')

    staged = _stage(netlist)

    assert [item.staged_name for item in staged.files] == [
        "netlist.cir",
        "stim.inc",
        "noise.dat",
    ]
    included = next(item for item in staged.includes if item.staged_name == "stim.inc")
    assert 'file="noise.dat"' in included.content


def test_absolute_data_file_is_staged_under_a_safe_basename(tmp_path):
    """An absolute path outside any forwarded root is staged like an absolute
    include: uploaded under its sanitized basename, reference rewritten."""
    outside = _write(tmp_path, "elsewhere/noise odd.dat", DATA)
    netlist = _deck(tmp_path, file=json.dumps(str(outside)))

    staged = _stage(netlist)

    assert [item.staged_name for item in staged.files] == [
        "netlist.cir",
        "noise_odd.dat",
    ]
    assert 'file="noise_odd.dat"' in staged.netlist.content


def test_same_data_file_read_by_two_models_is_staged_once(tmp_path):
    netlist = _deck(
        tmp_path,
        body='.model a filesource (file="noise.dat" amploffset=[0] amplscale=[1])\n'
        '.model b filesource (file="noise.dat" amploffset=[0] amplscale=[1])\n'
        "a1 %vd([n 0]) a\na2 %vd([m 0]) b\nr1 n 0 1k\nr2 m 0 1k\n",
    )

    staged = _stage(netlist)

    assert [item.staged_name for item in staged.files] == ["netlist.cir", "noise.dat"]
    assert staged.netlist.content.count('file="noise.dat"') == 2


def test_trailing_comment_and_case_are_read_like_ngspice(tmp_path):
    """The card is matched case-insensitively, a ``$``/``;`` tail comment on
    its ``+`` line is left alone, and a single-line card is read too."""
    netlist = _deck(
        tmp_path,
        body='.MODEL fs FILESOURCE file="noise.dat" $ the record\n'
        "A1 %vd([n 0]) fs\n"
        "r1 n 0 1k\n",
    )

    staged = _stage(netlist)

    assert [item.staged_name for item in staged.files] == ["netlist.cir", "noise.dat"]
    assert 'file="noise.dat" $ the record' in staged.netlist.content


@pytest.mark.parametrize("value", ["FN", "'noise.dat'", "input_file"])
def test_unquoted_file_value_is_a_parameter_and_left_as_written(tmp_path, value):
    """ngspice reads a bare or single-quoted ``file=`` as a ``.param``
    expression, not a file name (measured on ngspice 47): nothing to stage."""
    _write(tmp_path, "noise.dat", DATA)
    netlist = _deck(tmp_path, file=value)

    staged = _stage(netlist)

    assert [item.staged_name for item in staged.files] == ["netlist.cir"]
    assert staged.netlist.content is None


def test_a_filesource_model_in_a_netlist_library_is_followed(tmp_path):
    """The netlist's own ``.lib <file> <section>`` is part of its closure,
    so a ``filesource`` model defined there is staged and rewritten too."""
    _write(tmp_path, "noise.dat", DATA)
    _write(
        tmp_path,
        "secs.lib",
        ".lib tt\n" + MODEL.format(file='"noise.dat"') + "\n.endl tt\n",
    )
    netlist = _write(tmp_path, "tb.cir", '* tb\n.lib "secs.lib" tt\nr1 n 0 1k\n')

    staged = _stage(netlist)

    assert [item.staged_name for item in staged.files] == [
        "netlist.cir",
        "secs.lib",
        "noise.dat",
    ]
    library = next(item for item in staged.includes if item.staged_name == "secs.lib")
    assert 'file="noise.dat"' in library.content


def test_absolute_data_file_under_a_forwarded_pdk_root_is_left_to_the_runner(tmp_path):
    """Like a model library there: the runner has the forwarded root, so a
    data file under it is read in place and never pushed."""
    root = tmp_path / "pdk"
    _write(root, "stim/noise.dat", DATA)
    netlist = _deck(tmp_path, file=json.dumps(str(root / "stim" / "noise.dat")))

    staged = st.stage_netlist(
        str(netlist),
        netlist_staged_name="netlist.cir",
        roots=st.host_resolved_roots({"models": {"pdk_root": str(root)}}),
    )

    assert [item.staged_name for item in staged.files] == ["netlist.cir"]


# --------------------------------------------------------------------------- #
# Refusals at submit, before any upload
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("backend", ["batch", "remote"])
def test_missing_data_file_fails_at_submit_naming_the_file(tmp_path, backend):
    """A referenced data file that is not beside the netlist is a named
    `SimError` for the backend, raised by the staging call both job builders
    make before their first upload -- never a job that dies on the runner."""
    netlist = _deck(tmp_path)
    (tmp_path / "noise.dat").unlink()

    with pytest.raises(SimError) as excinfo:
        _job(tmp_path, netlist, backend=backend)

    message = str(excinfo.value)
    assert f"backend {backend!r}" in message
    assert "data file 'noise.dat' not found" in message
    assert "filesource model 'filesrc'" in message
    assert "tb.cir' line 2" in message
    assert str(tmp_path / "noise.dat") in message
    assert "beside the request's netlist" in message


def test_data_file_beside_the_include_is_not_found_there(tmp_path):
    """ngspice opens the file beside the top deck, so a copy beside the
    carrying include does not count: the error names where klt looked."""
    _write(tmp_path, "sub/stim.inc", MODEL.format(file='"noise.dat"'))
    _write(tmp_path, "sub/noise.dat", DATA)
    netlist = _write(tmp_path, "tb.cir", '* tb\n.include "sub/stim.inc"\n')

    with pytest.raises(st.IncludeStagingError) as excinfo:
        _stage(netlist)

    assert str(tmp_path / "noise.dat") in str(excinfo.value)
    assert "sub" not in str(excinfo.value).split("looked for")[1].split(")")[0]


def test_data_file_over_the_cap_fails_at_submit(tmp_path, monkeypatch):
    """The data byte cap is its own, stated, and checked before upload."""
    netlist = _deck(tmp_path)
    monkeypatch.setattr(sd, "MAX_STAGED_DATA_BYTES", 16)

    with pytest.raises(SimError) as excinfo:
        _job(tmp_path, netlist)

    message = str(excinfo.value)
    assert "data files exceed" in message
    assert "noise.dat" in message
    assert "backend 'batch'" in message


def test_data_files_share_the_include_file_count_cap(tmp_path, monkeypatch):
    """One closure, one count: a data file past the include cap is refused
    by the same named error, so a collected report's closure is never cut."""
    monkeypatch.setattr(st, "MAX_STAGED_INCLUDES", 1)
    _write(tmp_path, "noise.dat", DATA)
    _write(tmp_path, "other.dat", DATA)
    netlist = _write(
        tmp_path,
        "tb.cir",
        '.model a filesource (file="noise.dat" amploffset=[0] amplscale=[1])\n'
        '.model b filesource (file="other.dat" amploffset=[0] amplscale=[1])\n',
    )

    with pytest.raises(st.IncludeStagingError) as excinfo:
        _stage(netlist)

    assert "exceeds 1 files" in str(excinfo.value)
    assert "share this cap" in str(excinfo.value)


def test_environment_variable_in_the_file_name_is_refused_by_name(tmp_path):
    """ngspice expands no ``$VAR`` in a ``.model`` parameter, so a name
    carrying one can never run: refused with that reason, not shipped."""
    netlist = _deck(tmp_path, file='"$DATA/noise.dat"')

    with pytest.raises(st.IncludeStagingError) as excinfo:
        _stage(netlist)

    assert "`$VAR`" in str(excinfo.value)
    assert "$DATA/noise.dat" in str(excinfo.value)


def test_non_utf8_netlist_naming_a_data_file_is_refused_not_re_encoded(tmp_path):
    """The reference must be rewritten, so its carrier has to be decodable,
    exactly like a netlist with an include."""
    card = MODEL.format(file='"noise.dat"').encode("latin-1") + b"* caf\xe9\n"
    netlist = _write(tmp_path, "tb.cir", card, binary=True)
    (tmp_path / "noise.dat").write_bytes(DATA.encode("latin-1") + b"caf\xe9\n")

    with pytest.raises(st.IncludeStagingError) as excinfo:
        _stage(netlist)

    assert "not valid UTF-8" in str(excinfo.value)


# --------------------------------------------------------------------------- #
# Provenance and resume: other bytes are another run
# --------------------------------------------------------------------------- #


def test_data_bytes_are_hashed_into_the_reported_closure_and_the_resume_key(tmp_path):
    """Editing only the data file changes ``environment.netlist_closure``'s
    entry for it and the ``--resume`` key built from the same closure."""
    netlist = _deck(tmp_path)

    before = closure_entries(_stage(netlist), None)
    key_before = sim_checkpoint.netlist_closure_key(REQUEST, str(netlist))
    _write(tmp_path, "noise.dat", DATA.replace("20u 1", "20u 2"))
    after = closure_entries(_stage(netlist), None)
    key_after = sim_checkpoint.netlist_closure_key(REQUEST, str(netlist))

    assert before[0]["sha256"] == after[0]["sha256"]
    assert before[1]["sha256"] != after[1]["sha256"]
    assert key_before == [{"sha256": before[1]["sha256"]}]
    assert key_after == [{"sha256": after[1]["sha256"]}]
    assert key_before != key_after


def test_missing_data_file_makes_the_resume_key_unresolved(tmp_path):
    """A closure klt could not verify is keyed to match no earlier run, the
    same as a missing include."""
    netlist = _deck(tmp_path)
    (tmp_path / "noise.dat").unlink()

    key = sim_checkpoint.netlist_closure_key(REQUEST, str(netlist))

    assert "unresolved" in key[0]
    assert "noise.dat" in key[0]["unresolved"]


def test_captured_bytes_let_a_fleet_shard_upload_what_was_hashed(tmp_path):
    """With ``capture_bytes`` the data file's bytes travel in the snapshot
    like an include's, so every shard ships what the closure hashed."""
    netlist = _deck(tmp_path)

    staged = _stage(netlist, capture_bytes=True)

    assert staged.includes[0].source_bytes == DATA.encode("utf-8")
    entries = closure_entries(staged, None)
    assert entries[1]["sha256"] == closure_entries(_stage(netlist), None)[1]["sha256"]


def test_design_only_scan_uploads_no_data_file(tmp_path):
    """A design-only walk collects deck text to read declarations from; a
    data file is neither, and is skipped there."""
    netlist = _deck(tmp_path)

    staged = _stage(netlist, design_only=True)

    assert [item.staged_name for item in staged.files] == ["netlist.cir"]


# --------------------------------------------------------------------------- #
# Executing host: the corner directory can resolve the name
# --------------------------------------------------------------------------- #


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

needs_ngspice = pytest.mark.skipif(
    shutil.which("ngspice") is None, reason="ngspice absent"
)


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
