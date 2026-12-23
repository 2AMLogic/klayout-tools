"""A library the design reaches through a link into the PDK ships with the
relative files below it (#10636, review of PR #10701).

ngspice opens the library by its real path, so its relative targets are found
inside the PDK. The worker owns what a design *names* under the PDK root, but
the job already carries this library, and nothing says the worker has the
files beside the submitter's copy.
"""

from __future__ import annotations

import os

import pytest

from helpers.sim_include_search_fixtures import _materialize, _op_current, _write
from helpers.tool_probes import requires_ngspice
from klayout_tools import sim_staging as st
from klayout_tools.sim_local_closure import local_closure

NGSPICE_DIR = "sky130A/libs.tech/ngspice"
VERSIONED = "ciel/sky130/versions/0123abc"
DUT = ".subckt dut a b\nR1 a b {RVAL}\n.ends\nV1 d 0 1\nXR d 0 dut\n.end\n"
NESTED = {"tt.cir": "corners/tt.cir", "r.inc": "cells/r.inc"}

#: setup: (where the variant's files lie under the root, $PDK_ROOT is set,
#: the request names models.pdk_root)
SETUPS = {
    "pdk_root_env": ("", True, False),
    "versioned_install": (VERSIONED, True, False),
    "request_pdk_root": ("", True, True),
    "request_pdk_root_only": ("", False, True),
}


@pytest.fixture(params=SETUPS)
def pdk(request, tmp_path, monkeypatch):
    """``(directory of the real ngspice files, request)`` for one setup."""
    prefix, env, named = SETUPS[request.param]
    root = tmp_path / "pdk"
    real = root / prefix / NGSPICE_DIR
    _write(real, "sky.lib", ".lib tt\n.include corners/tt.cir\n.endl tt\n")
    _write(real, "corners/tt.cir", ".include ../cells/r.inc\n")
    _write(real, "cells/r.inc", ".param RVAL=1000\n")
    if prefix:
        os.symlink(f"{prefix}/sky130A", root / "sky130A")
    if env:
        monkeypatch.setenv("PDK_ROOT", str(root))
    else:
        monkeypatch.delenv("PDK_ROOT", raising=False)
    return real, ({"models": {"pdk_root": str(root)}} if named else {})


def _design(tmp_path, link: str, cards: str = ".lib models/sky.lib tt\n"):
    """The netlist, with ``models`` (or only ``models/sky.lib``) linked to
    the PDK's ngspice directory through the variant's usual path."""
    netlist = _write(tmp_path, "design/tb.cir", f"* tb\n{cards}{DUT}")
    target = tmp_path / "pdk" / NGSPICE_DIR
    models = tmp_path / "design" / "models"
    if link == "directory":
        os.symlink(target, models)
    else:
        models.mkdir()
        os.symlink(target / "sky.lib", models / "sky.lib")
    return netlist


def _job(netlist, request, backend="batch"):
    return st.stage_sim_job(
        request,
        str(netlist),
        request_dir=str(netlist.parent),
        netlist_staged_name="netlist.cir",
        backend=backend,
    )


def _sources(files):
    return {item.staged_name: item.source_path for item in files}


@pytest.mark.parametrize("backend", ["batch", "remote"])
@pytest.mark.parametrize("link", ["directory", "file"])
def test_library_linked_into_the_pdk_ships_its_nested_files(
    tmp_path, pdk, link, backend
):
    real, request = pdk
    netlist = _design(tmp_path, link)

    job = _job(netlist, request, backend)

    assert _sources(job.files) == {
        "netlist.cir": str(netlist),
        "sky.lib": str(netlist.parent / "models" / "sky.lib"),
        **{name: str(real / path) for name, path in NESTED.items()},
    }
    assert job.netlist.host_resolved == ()  # nothing depends on the worker's tree
    assert not any("pdk" in (item.content or "").lower() for item in job.files)


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("link", ["directory", "file"])
def test_job_runs_where_the_submitters_pdk_does_not_exist(
    tmp_path, pdk, link, monkeypatch
):
    _, request = pdk
    netlist = _design(tmp_path, link)
    original = _op_current(str(netlist), tmp_path / "original", 1, source="v1")
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    _materialize(_job(netlist, request).files, job_dir)
    os.rename(tmp_path / "pdk", tmp_path / "elsewhere")
    monkeypatch.delenv("PDK_ROOT", raising=False)

    staged = _op_current(
        str(job_dir / "netlist.cir"), tmp_path / "staged", 1, source="v1"
    )

    assert staged == original
    assert abs(original) == pytest.approx(1e-3, rel=1e-6)


@pytest.mark.parametrize("link", ["directory", "file"])
def test_nested_and_second_libraries_found_beside_the_linked_one_ship(
    tmp_path, pdk, link
):
    """A nested ``.lib`` of the linked library, and one the netlist names that
    is found only through the linked library's directory."""
    real, request = pdk
    _write(real, "sky.lib", ".lib tt\n.lib nested.lib tt\n.endl tt\n")
    _write(real, "nested.lib", ".lib tt\n.include cells/r.inc\n.endl tt\n")
    _write(real, "extra.lib", ".lib tt\n.param EXTRA=1\n.endl tt\n")
    netlist = _design(tmp_path, link, ".lib models/sky.lib tt\n.lib extra.lib tt\n")

    job = _job(netlist, request)

    assert _sources(job.netlist.includes) == {
        "sky.lib": str(netlist.parent / "models" / "sky.lib"),
        "nested.lib": str(real / "nested.lib"),
        "extra.lib": str(real / "extra.lib"),
        "r.inc": str(real / "cells" / "r.inc"),
    }
    assert job.netlist.host_resolved == ()


@pytest.mark.parametrize("directive", ["include", "lib"])
def test_a_path_the_design_writes_under_the_pdk_stays_with_the_worker(
    tmp_path, pdk, directive
):
    """Relative from the design or absolute, and also inside a linked library:
    a path that names the PDK root is the worker's, as before."""
    real, request = pdk
    section = " tt" if directive == "lib" else ""
    other = tmp_path / "pdk" / NGSPICE_DIR / "other.spice"
    _write(real, "other.spice", ".lib tt\n.param OTHER=1\n.endl tt\n")
    relative = f"../pdk/{NGSPICE_DIR}/other.spice"
    _write(
        real,
        "sky.lib",
        f".lib tt\n.include corners/tt.cir\n.{directive} {other}{section}\n.endl tt\n",
    )
    netlist = _design(
        tmp_path,
        "directory",
        f".{directive} {relative}{section}\n.lib models/sky.lib tt\n",
    )

    job = _job(netlist, request)

    assert set(_sources(job.netlist.includes)) == {"sky.lib", *NESTED}
    if not request:
        env_form = f"$PDK_ROOT/{NGSPICE_DIR}/other.spice"
        assert job.netlist.host_resolved == (env_form, env_form)
        for item in job.files[:2]:
            assert f'.{directive} "{env_form}"{section}\n' in item.content


def test_design_inside_the_pdk_root_keeps_its_targets_on_the_worker(
    tmp_path, monkeypatch
):
    """The netlist's own directory can lie under ``$PDK_ROOT``. It is not
    there through a link, so its includes keep the worker's spelling."""
    monkeypatch.setenv("PDK_ROOT", str(tmp_path))
    netlist = _write(tmp_path, "design/tb.cir", "* tb\n.include r.inc\n")
    _write(tmp_path, "design/r.inc", ".param RVAL=1000\n")

    job = _job(netlist, {})

    assert job.netlist.includes == ()
    assert job.netlist.host_resolved == ("$PDK_ROOT/design/r.inc",)


def test_off_host_resume_identity_and_report_hash_the_shipped_files(tmp_path, pdk):
    """The resume key of an off-host run and ``environment.netlist_closure``
    walk by the same rule, so both name the files the job carries."""
    real, request = pdk
    netlist = _design(tmp_path, "directory")

    closure = local_closure(str(netlist), roots=st.host_resolved_roots(request))
    report = st.netlist_closure(request, str(netlist))

    assert {name: str(real / path) for name, path in NESTED.items()}.items() <= (
        _sources(closure.includes).items()
    )
    assert closure.host_resolved == ()
    assert len(report) == 4
    assert all(entry["sha256"] for entry in report)


def test_linked_library_reached_from_an_included_fragment_ships_the_same_files(
    tmp_path, pdk
):
    real, request = pdk
    netlist = _design(tmp_path, "directory", ".include sub/frag.cir\n")
    _write(tmp_path, "design/sub/frag.cir", ".lib ../models/sky.lib tt\n")

    job = _job(netlist, request)

    assert set(_sources(job.netlist.includes)) == {"frag.cir", "sky.lib", *NESTED}
    assert job.netlist.host_resolved == ()


def test_linked_library_with_a_missing_nested_file_is_refused_at_submit(tmp_path, pdk):
    """Before a job is dispatched and paid for, not on the worker."""
    real, request = pdk
    os.remove(real / "corners" / "tt.cir")
    netlist = _design(tmp_path, "directory")

    with pytest.raises(st.SimError, match=r"models[/\\]sky.lib.*'corners/tt.cir'"):
        _job(netlist, request)


def test_a_fragments_relative_path_into_the_pdk_stays_with_the_worker(tmp_path, pdk):
    """The job ships the fragment, but it lies in the design: its path leads
    from there into the PDK, so the file is the worker's."""
    real, request = pdk
    _write(real, "other.spice", ".param OTHER=1\n")
    target = f"../../pdk/{NGSPICE_DIR}/other.spice"
    netlist = _design(tmp_path, "directory", ".include sub/frag.cir\n")
    _write(tmp_path, "design/sub/frag.cir", f".include {target}\n")

    job = _job(netlist, request)

    assert set(_sources(job.netlist.includes)) == {"frag.cir"}
    env_form = f"$PDK_ROOT/{NGSPICE_DIR}/other.spice"
    assert job.netlist.host_resolved == (target if request else env_form,)
