"""Argv tests for the request-supplied input mounts that the wrapper
`scripts/install-openroad-docker.sh` writes adds from
`KLT_OPENROAD_INPUT_DIRS` (issue #10205).

Split from `test_install_openroad_docker.py`, which sits near its
file-size-ratchet ceiling; the installer harness is imported from there.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from test_install_openroad_docker import _install, _mounts, _wrapper_env

#: Directories a scratch tree can live in that the wrapper never mounts as a
#: whole: a pytest ``tmp_path`` sits under ``/tmp``, which the wrapper mounts
#: whenever ``$TMPDIR`` differs from it, so a sibling input directory built
#: there reads as already covered and never exercises the read-only mount.
_OFF_TMP_CANDIDATES = ("/var/tmp", "/dev/shm")


@pytest.fixture
def off_tmp(request):
    """A scratch directory outside ``/tmp``, removed with the test."""
    for candidate in _OFF_TMP_CANDIDATES:
        if candidate.startswith("/tmp") or os.path.realpath(candidate).startswith(
            "/tmp/"
        ):
            continue
        try:
            root = Path(tempfile.mkdtemp(prefix="klt-input-mounts-", dir=candidate))
        except OSError:
            continue
        request.addfinalizer(lambda root=root: shutil.rmtree(root, ignore_errors=True))
        return root
    pytest.skip(f"no writable scratch directory outside /tmp in {_OFF_TMP_CANDIDATES}")


def _run_wrapper(tmp_path: Path, cwd: Path, env: dict[str, str]) -> list[str]:
    """Run the installed wrapper from ``cwd`` and return its docker argv."""
    log = tmp_path / "run-argv.log"
    log.unlink(missing_ok=True)
    completed = subprocess.run(
        [str(tmp_path / "dest" / "openroad"), "-version"],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    return log.read_text().splitlines()


def _sibling_layout(root: Path) -> tuple[Path, Path]:
    """``work/views`` (the inputs) beside ``work/route`` (the request)."""
    views, route = root / "work" / "views", root / "work" / "route"
    views.mkdir(parents=True)
    route.mkdir()
    (views / "macro.lef").write_text("MACRO sram_8x8\nEND sram_8x8\n")
    return views, route


def _input_env(tmp_path: Path, input_dirs: str | None, **extra: str) -> dict[str, str]:
    """A wrapper env whose ``$TMPDIR`` is a pytest ``tmp_path`` subdir, so the
    off-``/tmp`` tree is under none of the fixed mounts."""
    env = {"TMPDIR": str(tmp_path / "tmpdir")}
    if input_dirs is not None:
        env["KLT_OPENROAD_INPUT_DIRS"] = input_dirs
    env.update(extra)
    (tmp_path / "tmpdir").mkdir(exist_ok=True)
    return _wrapper_env(tmp_path, env)


def test_wrapper_mounts_uncovered_input_dir_read_only(tmp_path, off_tmp):
    """Issue #10205: launched from ``work/route``, the sibling ``work/views``
    holding the request's macro LEF is under no fixed mount, so the wrapper
    bind-mounts it at the identical path, read-only."""
    views, route = _sibling_layout(off_tmp)
    _install(tmp_path, {"TMPDIR": str(tmp_path)})
    argv = _run_wrapper(tmp_path, route, _input_env(tmp_path, str(views)))
    mounts = _mounts(argv)
    assert f"{views}:{views}:ro" in mounts
    assert f"{route}:{route}" in mounts


def test_wrapper_keeps_access_mode_of_input_dir_under_pwd(tmp_path, off_tmp):
    """Launched from the common ancestor ``work``, ``work/views`` is already
    under the read-write ``$PWD`` mount: no read-only mount is layered on it."""
    views, route = _sibling_layout(off_tmp)
    work = route.parent
    _install(tmp_path, {"TMPDIR": str(tmp_path)})
    argv = _run_wrapper(tmp_path, work, _input_env(tmp_path, str(views)))
    mounts = _mounts(argv)
    assert f"{work}:{work}" in mounts
    assert f"{views}:{views}:ro" not in mounts
    assert not any(m.startswith(f"{views}:") for m in mounts)


@pytest.mark.parametrize("root", ["tmpdir", "tmp"])
def test_wrapper_keeps_access_mode_of_input_dir_under_a_fixed_mount(
    tmp_path, off_tmp, request, root
):
    """An input directory already under ``$TMPDIR`` (read-write) or ``/tmp``
    (read-write, mounted beside a different ``$TMPDIR``) keeps that mode: the
    covering mount is there, and no read-only one is layered on top."""
    views, route = _sibling_layout(off_tmp)
    _install(tmp_path, {"TMPDIR": str(tmp_path)})
    tmpdir = tmp_path / "tmpdir"
    tmpdir.mkdir()
    if root == "tmpdir":
        covered, covering = tmpdir, f"{tmpdir}:{tmpdir}"
    else:  # pytest's own tmp_path need not be under /tmp; this input must be
        covered = Path(tempfile.mkdtemp(prefix="klt-input-mounts-", dir="/tmp"))
        request.addfinalizer(lambda: shutil.rmtree(covered, ignore_errors=True))
        covering = "/tmp:/tmp"
    (covered / "macro.lef").write_text("MACRO sram_8x8\nEND sram_8x8\n")
    argv = _run_wrapper(tmp_path, route, _input_env(tmp_path, str(covered)))
    mounts = _mounts(argv)
    assert covering in mounts
    assert not any(m.startswith(f"{covered}:") and m.endswith(":ro") for m in mounts)


def test_wrapper_keeps_access_mode_of_input_dir_under_pdk_root(tmp_path, off_tmp):
    views, route = _sibling_layout(off_tmp)
    _install(tmp_path, {"TMPDIR": str(tmp_path)})
    pdk = off_tmp / "pdk"
    (pdk / "libs.ref").mkdir(parents=True)
    argv = _run_wrapper(
        tmp_path, route, _input_env(tmp_path, f"{pdk}/libs.ref", PDK_ROOT=str(pdk))
    )
    mounts = _mounts(argv)
    assert f"{pdk}:{pdk}:ro" in mounts
    assert f"{pdk}/libs.ref:{pdk}/libs.ref:ro" not in mounts


@pytest.mark.parametrize("below", ["", "liberty"])
def test_wrapper_binds_the_cache_root_once_for_an_input_in_it(tmp_path, off_tmp, below):
    """Docker rejects a duplicate destination before starting the engine, so
    an input directly in the klt cache root adds no second bind, and one
    below it keeps the root's read-only mount."""
    views, route = _sibling_layout(off_tmp)
    cache = off_tmp / "cache"
    held = cache / below
    held.mkdir(parents=True)
    _install(tmp_path, {"TMPDIR": str(tmp_path)})
    env = _input_env(tmp_path, str(held), KLT_CACHE_DIR=str(cache))
    mounts = _mounts(_run_wrapper(tmp_path, route, env))
    assert [m for m in mounts if m.startswith(str(cache))] == [f"{cache}:{cache}:ro"]


def test_wrapper_mounts_parent_of_pwd_read_only(tmp_path, off_tmp):
    """An input directly under ``work`` is exposed by mounting ``work``; the
    read-write ``$PWD`` inside it stays a mount of its own, which Docker
    mounts after its parent."""
    views, route = _sibling_layout(off_tmp)
    work = route.parent
    (work / "top.lef").write_text("MACRO top\nEND top\n")
    _install(tmp_path, {"TMPDIR": str(tmp_path)})
    mounts = _mounts(_run_wrapper(tmp_path, route, _input_env(tmp_path, str(work))))
    assert f"{work}:{work}:ro" in mounts
    assert f"{route}:{route}" in mounts


def test_wrapper_mounts_each_input_dir_once(tmp_path, off_tmp):
    """Repeated, trailing-slash and ``..`` spellings of one directory, and a
    directory nested in another, each produce a single mount."""
    views, route = _sibling_layout(off_tmp)
    (views / "nested").mkdir()
    value = "\n".join(
        [
            str(views),
            f"{views}/",
            f"{views}//",
            f"{views}/../views",
            str(views / "nested"),
        ]
    )
    _install(tmp_path, {"TMPDIR": str(tmp_path)})
    mounts = _mounts(_run_wrapper(tmp_path, route, _input_env(tmp_path, value)))
    assert mounts.count(f"{views}:{views}:ro") == 1
    assert not any(m.startswith(f"{views}/nested:") for m in mounts)


def test_wrapper_ignores_missing_and_root_input_dirs(tmp_path, off_tmp):
    """Docker creates a missing bind-mount source as root (issue #3151), so
    a stale entry is ignored rather than materialised; the filesystem root is
    never handed to the container; blank lines are dropped."""
    views, route = _sibling_layout(off_tmp)
    missing = off_tmp / "missing"
    value = "\n".join(["", "/", str(missing), f"{missing}/"])
    _install(tmp_path, {"TMPDIR": str(tmp_path)})
    argv = _run_wrapper(tmp_path, route, _input_env(tmp_path, value))
    assert not missing.exists()
    assert "/:/:ro" not in _mounts(argv)
    assert f"{missing}:{missing}:ro" not in _mounts(argv)
    # The sibling directory is still mounted when listed beside the ignored entries.
    argv = _run_wrapper(tmp_path, route, _input_env(tmp_path, f"{value}\n{views}"))
    assert f"{views}:{views}:ro" in _mounts(argv)


def test_wrapper_mounts_input_dir_with_spaces_verbatim(tmp_path, off_tmp):
    views, route = _sibling_layout(off_tmp)
    spaced = off_tmp / "my views"
    spaced.mkdir()
    _install(tmp_path, {"TMPDIR": str(tmp_path)})
    mounts = _mounts(_run_wrapper(tmp_path, route, _input_env(tmp_path, str(spaced))))
    assert f"{spaced}:{spaced}:ro" in mounts


def test_wrapper_without_input_dirs_mounts_as_before(tmp_path, off_tmp):
    """No variable, or an empty one: the mount list is exactly the pre-#10205
    one, so a native caller and an older `klt` see no change."""
    views, route = _sibling_layout(off_tmp)
    _install(tmp_path, {"TMPDIR": str(tmp_path)})
    baseline = _mounts(_run_wrapper(tmp_path, route, _input_env(tmp_path, None)))
    assert not any(m.startswith(f"{views}:") for m in baseline)
    assert _mounts(_run_wrapper(tmp_path, route, _input_env(tmp_path, ""))) == baseline


def test_wrapper_does_not_forward_input_dirs_into_the_container(tmp_path, off_tmp):
    """The variable names host directories for the wrapper itself; it is not
    in the container's environment allowlist."""
    views, route = _sibling_layout(off_tmp)
    _install(tmp_path, {"TMPDIR": str(tmp_path)})
    argv = _run_wrapper(tmp_path, route, _input_env(tmp_path, str(views)))
    assert "KLT_OPENROAD_INPUT_DIRS" not in [
        argv[i + 1] for i, a in enumerate(argv) if a == "-e"
    ]


_SRC = Path(__file__).resolve().parent.parent / "src"

_DRIVER = (
    "from klayout_tools._openroad_engine import run_openroad; "
    "run_openroad('stage.tcl', 'metrics.json', error_cls=RuntimeError, "
    "container_id_wait_s=0.0)"
)


@pytest.mark.parametrize("launch_from", ["route", "work"])
def test_installed_launcher_mounts_what_the_engine_launch_hands_it(
    tmp_path, off_tmp, launch_from
):
    """End to end through the real driver: a script in ``work/route`` that
    reads a LEF in the sibling ``work/views`` is handed to the wrapper with
    that directory, and the wrapper bind-mounts it read-only when launched
    from ``work/route`` and finds it already under ``$PWD`` from ``work``."""
    views, route = _sibling_layout(off_tmp)
    work = route.parent
    _install(tmp_path, {"TMPDIR": str(tmp_path)})
    (tmp_path / "tmpdir").mkdir()
    cwd = route if launch_from == "route" else work
    (cwd / "stage.tcl").write_text(f"read_lef {views / 'macro.lef'}\nexit\n")
    env = _input_env(tmp_path, None)
    env["PATH"] = f"{tmp_path / 'dest'}{os.pathsep}{env['PATH']}"
    env["PYTHONPATH"] = str(_SRC)
    completed = subprocess.run(
        [sys.executable, "-c", _DRIVER],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    mounts = _mounts((tmp_path / "run-argv.log").read_text().splitlines())
    assert f"{cwd}:{cwd}" in mounts
    if launch_from == "route":
        assert f"{views}:{views}:ro" in mounts
    else:
        assert not any(m.startswith(f"{views}:") for m in mounts)


@pytest.mark.parametrize("launch_from", ["route", "work"])
def test_installed_launcher_mounts_the_target_of_a_linked_directory(
    tmp_path, off_tmp, launch_from
):
    """``work/route/views -> ../views``: the path the script names is under
    ``$PWD`` from ``work/route``, but the directory it leads to is not and is
    mounted read-only. From ``work`` both are under the read-write ``$PWD``."""
    views, route = _sibling_layout(off_tmp)
    (route / "views").symlink_to("../views")
    _install(tmp_path, {"TMPDIR": str(tmp_path)})
    (tmp_path / "tmpdir").mkdir()
    cwd = route if launch_from == "route" else route.parent
    (cwd / "stage.tcl").write_text(f"read_lef {route / 'views' / 'macro.lef'}\nexit\n")
    env = _input_env(tmp_path, None)
    env["PATH"] = f"{tmp_path / 'dest'}{os.pathsep}{env['PATH']}"
    env["PYTHONPATH"] = str(_SRC)
    completed = subprocess.run(
        [sys.executable, "-c", _DRIVER],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    mounts = _mounts((tmp_path / "run-argv.log").read_text().splitlines())
    assert f"{cwd}:{cwd}" in mounts
    assert not any(m.startswith(f"{route / 'views'}:") for m in mounts)
    assert (f"{views}:{views}:ro" in mounts) == (launch_from == "route")
    if launch_from == "work":
        assert not any(m.startswith(f"{views}:") for m in mounts)
