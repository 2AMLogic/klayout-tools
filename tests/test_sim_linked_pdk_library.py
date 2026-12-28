"""A netlist library reached through a link into the PDK ships whole (#10634).

ngspice searches a ``.lib`` from its real path, which lies under the PDK root
here. The files it needs belong to the shipped library all the same: a worker
may have no PDK, or not that path in it."""

import hashlib
import json
import os
from pathlib import Path

import pytest

from helpers.sim_include_search_fixtures import _materialize, _op_current, _write
from helpers.tool_probes import requires_ngspice
from klayout_tools import sim, sim_mismatch_closure, sim_staging
from klayout_tools.sim_local_closure import local_closure

_CIRCUIT = "Vd d 0 1\nR1 d 0 {res}\n"
_CARD = ".lib models/pdk.lib.spice tt\n"
_NESTED = ["corners/tt.spice", "common.spice"]


def _install(tmp_path, version=False):
    """A PDK whose library reaches two more files, and its ngspice directory."""
    pdk = tmp_path / "pdk"
    real = pdk / ("versions/v1" if version else "sky130A") / "ngspice"
    _write(real, "pdk.lib.spice", ".lib tt\n.include corners/tt.spice\n.endl tt\n")
    _write(real, "corners/tt.spice", ".include ../common.spice\n")
    _write(real, "common.spice", ".param res=1000\n")
    if version:
        (pdk / "sky130A").symlink_to("versions/v1")
    return pdk / "sky130A/ngspice", real


def _project(tmp_path, installed, link="directory", cards=_CARD):
    project = tmp_path / "proj"
    project.mkdir()
    if link == "directory":
        (project / "models").symlink_to(installed)
    else:
        (project / "models").mkdir()
        (project / "models/pdk.lib.spice").symlink_to(installed / "pdk.lib.spice")
    return _write(project, "body.cir", cards + _CIRCUIT)


def _request(tmp_path, monkeypatch, root):
    """Name the PDK in the environment, in the request, or nowhere."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    if root == "environment":
        monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdk"))
    return {"models": {"pdk_root": str(tmp_path / "pdk")}} if root == "request" else {}


def _job(body, request, backend="batch"):
    return sim_staging.stage_sim_job(
        request,
        str(body),
        request_dir=str(body.parent),
        netlist_staged_name="netlist.cir",
        backend=backend,
    ).netlist


_ROOTS = pytest.mark.parametrize("root", ["environment", "request", "neither"])


@_ROOTS
@pytest.mark.parametrize("version", [False, True], ids=["plain", "version-link"])
@pytest.mark.parametrize("link", ["directory", "file"])
def test_nested_files_of_a_linked_library_ship(
    tmp_path, monkeypatch, root, version, link
):
    installed, real = _install(tmp_path, version)
    body = _project(tmp_path, installed, link)
    request = _request(tmp_path, monkeypatch, root)
    library = str(body.parent / "models/pdk.lib.spice")
    expected = [library, *(str(real / name) for name in _NESTED)]
    for backend in ("batch", "remote"):
        staged = _job(body, request, backend)
        assert [f.source_path for f in staged.includes] == expected
        assert staged.host_resolved == ()
        assert not any("pdk/" in (f.content or "") for f in staged.files)
    # The resume key covers the same files.
    roots = sim_staging.host_resolved_roots(request)
    closure = local_closure(str(body), roots=roots)
    assert [f.source_path for f in closure.includes] == expected


@requires_ngspice(min_major=47)
@_ROOTS
@pytest.mark.parametrize("version", [False, True], ids=["plain", "version-link"])
def test_the_job_runs_on_a_worker_without_the_pdk(tmp_path, monkeypatch, root, version):
    body = _project(tmp_path, _install(tmp_path, version)[0])
    request = _request(tmp_path, monkeypatch, root)
    assert _op_current(str(body), tmp_path / "original", 1) == pytest.approx(-0.001)
    job = tmp_path / "job"
    job.mkdir()
    _materialize(_job(body, request).files, job)
    (tmp_path / "pdk").rename(tmp_path / "gone")
    monkeypatch.delenv("PDK_ROOT", raising=False)
    deck = str(job / "netlist.cir")
    assert _op_current(deck, tmp_path / "staged", 1) == pytest.approx(-0.001)


@_ROOTS
def test_nested_libraries_and_a_later_project_library_ship(tmp_path, monkeypatch, root):
    """A nested ``.lib`` follows the rule too, and so does a project library
    that finds a file only through the linked library's directory."""
    installed, real = _install(tmp_path)
    _write(real, "pdk.lib.spice", ".lib tt\n.lib corners/r.lib tt\n.endl tt\n")
    _write(real, "corners/r.lib", ".lib tt\n.include ../common.spice\n.endl tt\n")
    _write(real, "extra/late.spice", "* late\n")
    body = _project(tmp_path, installed, cards=_CARD + ".lib own/own.lib tt\n")
    own = _write(
        body.parent, "own/own.lib", ".lib tt\n.include extra/late.spice\n.endl tt\n"
    )
    staged = _job(body, _request(tmp_path, monkeypatch, root))
    assert {f.source_path for f in staged.includes} == {
        str(body.parent / "models/pdk.lib.spice"),
        str(real / "corners/r.lib"),
        str(real / "common.spice"),
        str(own),
        str(real / "extra/late.spice"),
    }


@pytest.mark.parametrize("target", ["{real}/more.spice", "../pdk/sky130A/ngspice/{m}"])
def test_paths_the_user_spells_into_the_pdk_stay_there(tmp_path, monkeypatch, target):
    """Also after a linked library put that very directory on the search list."""
    installed, real = _install(tmp_path)
    _write(real, "more.spice", "* more\n")
    target = target.format(real=real, m="more.spice")
    body = _project(tmp_path, installed, cards=_CARD + ".lib own/own.lib tt\n")
    _write(body.parent, "own/own.lib", f'.lib tt\n.include "{target}"\n.endl tt\n')
    more = str(real / "more.spice")

    staged = _job(body, _request(tmp_path, monkeypatch, "environment"))
    assert staged.host_resolved == ("$PDK_ROOT/sky130A/ngspice/more.spice",)
    assert more not in [f.source_path for f in staged.includes]
    staged = _job(body, _request(tmp_path, monkeypatch, "request"))
    assert staged.host_resolved == (target,)
    assert more not in [f.source_path for f in staged.includes]


def _shadowed(tmp_path):
    """The library's nested file names ``common.spice``: ngspice loads the
    netlist's copy (2 kΩ), not the one beside the nested file."""
    installed, real = _install(tmp_path)
    _write(real, "corners/tt.spice", ".include common.spice\n")
    _write(real, "corners/common.spice", ".param res=1000\n")
    body = _project(tmp_path, installed)
    return body, _write(body.parent, "common.spice", ".param res=2000\n")


@_ROOTS
def test_a_linked_library_may_use_a_design_file(tmp_path, monkeypatch, root):
    """The nested file ships, so it is not refused as the worker's PDK file."""
    body, common = _shadowed(tmp_path)
    staged = _job(body, _request(tmp_path, monkeypatch, root))
    assert staged.includes[-1].source_path == str(common)


@requires_ngspice(min_major=47)
@_ROOTS
def test_a_gated_local_copy_keeps_the_design_file(tmp_path, monkeypatch, root):
    """``monte_carlo.instances`` relocates the netlist, so the nested file
    needs a copy that names the design's ``common.spice``."""
    body, _ = _shadowed(tmp_path)
    request = _request(tmp_path, monkeypatch, root)
    gated = tmp_path / "gated"
    gated.mkdir()
    text, _files = sim_mismatch_closure.flatten(
        str(body),
        roots=sim_staging.host_resolved_roots(request),
        destination=str(gated / "netlist.cir"),
    )
    deck = _write(gated, "netlist.cir", text)
    for name, path in {"original": body, "gated": deck}.items():
        current = _op_current(str(path), tmp_path / name, 1)
        assert current == pytest.approx(-0.0005)


def test_a_library_the_worker_owns_may_not_use_a_design_file(tmp_path, monkeypatch):
    """Named by its PDK path, the library stays there, and so do its files."""
    body, common = _shadowed(tmp_path)
    real = tmp_path / "pdk/sky130A/ngspice"
    body.write_text(f".lib {real}/pdk.lib.spice tt\n{_CIRCUIT}")
    request = _request(tmp_path, monkeypatch, "environment")
    with pytest.raises(sim.SimError, match=r"PDK file '.*/corners/tt.spice' line 1"):
        _job(body, request)
    common.unlink()
    staged = _job(body, request)
    assert staged.includes == ()
    assert staged.host_resolved == ("$PDK_ROOT/sky130A/ngspice/pdk.lib.spice",)


@_ROOTS
def test_the_report_lists_the_nested_files(tmp_path, monkeypatch, root):
    installed, real = _install(tmp_path)
    body = _project(tmp_path, installed)
    request = _request(tmp_path, monkeypatch, root)
    entries = sim_staging.netlist_closure(request, str(body))
    assert len(entries) == 4 and all(entry["sha256"] for entry in entries)
    assert "unhashed_reason" not in json.dumps(entries)


@pytest.mark.parametrize("spelled", ["absolute", "relative"])
def test_how_a_linked_library_spells_a_pdk_file(tmp_path, monkeypatch, spelled):
    """An absolute path stays with the worker. A relative one ships, also when
    ngspice finds it from the project's directory."""
    installed, real = _install(tmp_path)
    common = str(real / "common.spice")
    target = common if spelled == "absolute" else "../pdk/sky130A/ngspice/common.spice"
    _write(real, "corners/tt.spice", f".include {target}\n")
    body = _project(tmp_path, installed)
    staged = _job(body, _request(tmp_path, monkeypatch, "environment"))
    ships = common in [f.source_path for f in staged.includes]
    assert ships == (spelled == "relative")
    left = () if ships else ("$PDK_ROOT/sky130A/ngspice/common.spice",)
    assert staged.host_resolved == left


def test_a_netlist_inside_the_pdk_leaves_its_neighbours_there(tmp_path, monkeypatch):
    _, real = _install(tmp_path)
    body = _write(real, "tb.cir", ".include common.spice\n" + _CIRCUIT)
    staged = _job(body, _request(tmp_path, monkeypatch, "environment"))
    assert staged.includes == ()
    assert staged.host_resolved == ("$PDK_ROOT/sky130A/ngspice/common.spice",)


def test_a_linked_neighbour_does_not_make_a_worker_library_ship(tmp_path, monkeypatch):
    """Both libraries lie in one PDK directory. The one named by its PDK path
    stays there, so what it reads may still not name a design file."""
    body, _ = _shadowed(tmp_path)
    real = tmp_path / "pdk/sky130A/ngspice"
    _write(real, "corners/tt.spice", "* no includes\n")
    _write(real, "corners/z.spice", ".include common.spice\n")
    _write(real, "z.lib", ".lib tt\n.include corners/z.spice\n.endl tt\n")
    body.write_text(f"{_CARD}.lib {real}/z.lib tt\n{_CIRCUIT}")
    request = _request(tmp_path, monkeypatch, "environment")
    with pytest.raises(sim.SimError, match=r"PDK file '.*/corners/z.spice' line 1"):
        _job(body, request)


@_ROOTS
def test_off_host_resume_identity_and_report_hash_the_shipped_files(
    tmp_path, monkeypatch, root
):
    body = _project(tmp_path, _install(tmp_path)[0])
    request = _request(tmp_path, monkeypatch, root)
    shipped = [f.source_path for f in _job(body, request).includes]
    roots = sim_staging.host_resolved_roots(request)
    closure = local_closure(str(body), roots=roots)
    assert closure.host_resolved == ()
    report = sim_staging.netlist_closure(request, str(body))
    expected = {hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in shipped}
    assert expected <= {entry["sha256"] for entry in report}


@_ROOTS
def test_linked_library_reached_from_an_included_fragment_ships_the_same_files(
    tmp_path, monkeypatch, root
):
    installed, real = _install(tmp_path)
    body = _project(tmp_path, installed, cards=".include sub/frag.cir\n")
    fragment = _write(body.parent, "sub/frag.cir", ".lib ../models/pdk.lib.spice tt\n")
    staged = _job(body, _request(tmp_path, monkeypatch, root))
    library = body.parent / "models/pdk.lib.spice"
    assert {os.path.normpath(f.source_path) for f in staged.includes} == {
        str(fragment),
        str(library),
        *(str(real / name) for name in _NESTED),
    }
    assert staged.host_resolved == ()


@_ROOTS
def test_linked_library_with_a_missing_nested_file_is_refused_at_submit(
    tmp_path, monkeypatch, root
):
    """Before a job is dispatched and paid for, not on the worker."""
    installed, real = _install(tmp_path)
    (real / "corners/tt.spice").unlink()
    body = _project(tmp_path, installed)
    request = _request(tmp_path, monkeypatch, root)
    with pytest.raises(sim.SimError, match=r"pdk\.lib\.spice.*'corners/tt\.spice'"):
        _job(body, request)


@pytest.mark.parametrize("root", ["environment", "request"])
def test_a_fragments_relative_path_into_the_pdk_stays_with_the_worker(
    tmp_path, monkeypatch, root
):
    """The job ships the fragment, but it lies in the design: its path leads
    from there into the PDK, so the file is the worker's."""
    installed, real = _install(tmp_path)
    _write(real, "other.spice", "* other\n")
    target = "../../pdk/sky130A/ngspice/other.spice"
    body = _project(tmp_path, installed, cards=".include sub/frag.cir\n")
    fragment = _write(body.parent, "sub/frag.cir", f".include {target}\n")
    staged = _job(body, _request(tmp_path, monkeypatch, root))
    assert [f.source_path for f in staged.includes] == [str(fragment)]
    spelled = "$PDK_ROOT/sky130A/ngspice/other.spice"
    assert staged.host_resolved == (spelled if root == "environment" else target,)
