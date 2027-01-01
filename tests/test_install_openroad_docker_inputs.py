"""Check which host files the installed OpenROAD wrapper binds into Docker."""

from __future__ import annotations

import csv
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from klayout_tools._openroad_input_mounts import input_files_env_value
from klayout_tools._tcl import tcl_literal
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
        return root.resolve()
    pytest.skip(f"no writable scratch directory outside /tmp in {_OFF_TMP_CANDIDATES}")


def _sibling_layout(root: Path) -> tuple[Path, Path]:
    """``work/views`` (the inputs) beside ``work/route`` (the request)."""
    views, route = root / "work" / "views", root / "work" / "route"
    views.mkdir(parents=True)
    route.mkdir()
    (views / "macro.lef").write_text("MACRO sram_8x8\nEND sram_8x8\n")
    return views, route


def _input_env(
    tmp_path: Path, input_files: list[Path] | None, **extra: str
) -> dict[str, str]:
    """A wrapper env whose ``$TMPDIR`` is a pytest ``tmp_path`` subdir, so the
    off-``/tmp`` tree is under none of the fixed mounts."""
    env = {"TMPDIR": str(tmp_path / "tmpdir")}
    if input_files is not None:
        env["KLT_OPENROAD_INPUT_FILES"] = input_files_env_value(map(str, input_files))
    env.update(extra)
    (tmp_path / "tmpdir").mkdir(exist_ok=True)
    return _wrapper_env(tmp_path, env)


def _install_wrapper(tmp_path):
    _install(tmp_path, {"TMPDIR": str(tmp_path)})
    # Record argv with NUL delimiters so even newlines in filenames round-trip.
    (tmp_path / "stub/docker").write_text(
        '#!/bin/sh\nprintf "%s\\0" "$@" > "$DOCKER_ARGV_LOG"\n'
    )


def _argv(tmp_path):
    return (tmp_path / "run-argv.log").read_bytes().decode().split("\0")[:-1]


def _file_mounts(argv):
    return [
        next(csv.reader([argv[i + 1]], strict=True))
        for i, arg in enumerate(argv)
        if arg == "--mount"
    ]


def _bind(file):
    return ["type=bind", f"source={file}", f"target={file}", "readonly"]


def _run_wrapper(tmp_path, cwd, env):
    subprocess.run(
        [tmp_path / "dest/openroad", "-version"],
        cwd=cwd,
        env=env,
        check=True,
        capture_output=True,
        timeout=60,
    )
    return _argv(tmp_path)


def test_wrapper_mounts_only_distinct_regular_files(tmp_path, off_tmp):
    views, route = _sibling_layout(off_tmp)
    # Punctuation and a literal escape sequence are part of a single filename.
    lef = views / 'macro "%0A":1,2\n.lef'
    lef.touch()
    link_to_dir = views / "alias"
    link_to_dir.symlink_to(views)
    missing = views / "missing"
    _install_wrapper(tmp_path)
    baseline = _run_wrapper(tmp_path, route, _input_env(tmp_path, None))
    env = _input_env(tmp_path, [lef, lef, views, link_to_dir, Path("/"), missing])
    argv = _run_wrapper(tmp_path, route, env)
    assert _mounts(argv) == _mounts(baseline)
    assert _file_mounts(argv) == [_bind(lef)]
    assert not missing.exists()
    assert "KLT_OPENROAD_INPUT_FILES" not in [
        argv[i + 1] for i, arg in enumerate(argv) if arg == "-e"
    ]


def test_wrapper_reports_a_path_that_csv_would_change(tmp_path, off_tmp):
    views, route = _sibling_layout(off_tmp)
    lef = views / "macro\r\nview.lef"
    lef.touch()
    _install_wrapper(tmp_path)
    result = subprocess.run(
        [tmp_path / "dest/openroad", "-version"],
        cwd=route,
        env=_input_env(tmp_path, [lef]),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode != 0
    assert "macro" in result.stderr and "remove the CRLF sequence" in result.stderr
    assert not (tmp_path / "run-argv.log").exists()


@pytest.mark.parametrize("mount", ["pwd", "tmpdir", "tmp", "pdk", "cache"])
def test_input_under_a_fixed_mount_keeps_its_access_mode(tmp_path, off_tmp, mount):
    views, route = _sibling_layout(off_tmp)
    cache = off_tmp / "cache"
    cache.mkdir()
    _install_wrapper(tmp_path)
    env = _input_env(tmp_path, None, PDK_ROOT=str(views), KLT_CACHE_DIR=str(cache))
    roots = {
        "pwd": route,
        "tmpdir": Path(env["TMPDIR"]),
        "tmp": Path("/tmp"),
        "pdk": views,
        "cache": cache,
    }
    root = roots[mount]
    with tempfile.NamedTemporaryFile(dir=root) as f:
        env["KLT_OPENROAD_INPUT_FILES"] = input_files_env_value([f.name])
        argv = _run_wrapper(tmp_path, route, env)
    mode = ":ro" if mount in {"pdk", "cache"} else ""
    assert _mounts(argv).count(f"{root}:{root}{mode}") == 1
    assert _file_mounts(argv) == []


def _run_driver(tmp_path, cwd, files, command="read_lef", **extra):
    (cwd / "stage.tcl").write_text(
        "".join(f"{command} {tcl_literal(str(file))}\n" for file in files) + "exit\n"
    )
    env = _input_env(tmp_path, None, **extra)
    env["PATH"] = f"{tmp_path / 'dest'}{os.pathsep}{env['PATH']}"
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    subprocess.run(
        [
            sys.executable,
            "-c",
            "from klayout_tools._openroad_engine import run_openroad; "
            "run_openroad('stage.tcl', 'metrics.json', error_cls=RuntimeError, "
            "container_id_wait_s=0.0)",
        ],
        cwd=cwd,
        env=env,
        check=True,
        capture_output=True,
        timeout=120,
    )
    return _argv(tmp_path)


@pytest.mark.parametrize("launch_from", ["route", "work"])
@pytest.mark.parametrize("through_link", [False, True])
def test_installed_launcher_mounts_uncovered_sibling_file(
    tmp_path, off_tmp, launch_from, through_link
):
    views, route = _sibling_layout(off_tmp)
    lef = views / "macro.lef"
    (route / "views").symlink_to("../views")
    _install_wrapper(tmp_path)
    cwd = route if launch_from == "route" else route.parent
    argv = _run_driver(
        tmp_path, cwd, [route / "views/macro.lef" if through_link else lef]
    )
    assert f"{cwd}:{cwd}" in _mounts(argv)
    assert _file_mounts(argv) == ([_bind(lef)] if cwd == route else [])


@pytest.mark.parametrize("parent_dir", ["views", "route"])
def test_installed_launcher_mounts_a_fragment_in_a_sibling_directory(
    tmp_path, off_tmp, parent_dir
):
    views, route = _sibling_layout(off_tmp)
    fragment = views / "arcs.inc"
    fragment.touch()
    deck = off_tmp / "work" / parent_dir / "slow.lib"
    # As the engine reads it: relative to the working directory, not the deck.
    deck.write_text("library (a) { include_file(../views/arcs.inc); }\n")
    _install_wrapper(tmp_path)
    argv = _run_driver(tmp_path, route, [deck], command="read_liberty")
    expected = [deck, fragment] if parent_dir == "views" else [fragment]
    assert _file_mounts(argv) == [_bind(file) for file in expected]


@pytest.mark.parametrize("layout", ["home", "link-to-home", "link-to-top-level"])
def test_input_file_adds_no_directory_mount(tmp_path, off_tmp, layout):
    views, route = _sibling_layout(off_tmp)
    home = off_tmp / "home"
    home.mkdir()
    target = home / "macro.lef"
    target.touch()
    if layout == "link-to-top-level":
        target = Path("/etc/services")
        assert target.is_file()
    entry = target
    if layout.startswith("link-"):
        entry = views / "alias.lef"
        entry.symlink_to(target)
    _install_wrapper(tmp_path)
    env = _input_env(tmp_path, None, HOME=str(home))
    baseline = _run_wrapper(tmp_path, route, env)
    argv = _run_driver(tmp_path, route, [entry], HOME=str(home))
    assert _mounts(argv) == _mounts(baseline)
    # On macOS /etc is itself a symlink. The file at each spelling is needed.
    expected = dict.fromkeys((entry, target, target.resolve()))
    assert _file_mounts(argv) == [_bind(file) for file in expected]


def _linked_tmpdir(root: Path, target: Path | None = None) -> tuple[Path, Path]:
    """A temp directory and a symlink ``link`` naming it, for ``$TMPDIR``."""
    real = target or root / "real"
    real.mkdir(exist_ok=True)
    link = root / "link"
    link.symlink_to(real)
    return real, link


def _access(argv, path):
    """How the container sees *path*: the mode of the deepest bind covering
    it, or ``None`` when it lies outside every destination."""
    binds = [
        (mount.split(":")[1], "ro" if mount.endswith(":ro") else "rw")
        for mount in _mounts(argv)
    ]
    binds += [(bind[2].removeprefix("target="), "ro") for bind in _file_mounts(argv)]
    covering = [
        (len(dest), mode) for dest, mode in binds if Path(path).is_relative_to(dest)
    ]
    return max(covering, default=(0, None))[1]


def test_symlinked_tmpdir_is_writable_under_both_names(tmp_path, off_tmp):
    """Issue #12430: a path the caller resolved opens like the link's."""
    real, link = _linked_tmpdir(off_tmp)
    (real / "probe.tcl").touch()
    _install_wrapper(tmp_path)
    cwd, cache = tmp_path / "cwd", tmp_path / ".cache/klt"
    argv = _run_wrapper(tmp_path, cwd, _wrapper_env(tmp_path, {"TMPDIR": str(link)}))
    assert _mounts(argv) == [
        f"{cwd}:{cwd}",
        f"{link}:{link}",
        f"{real}:{real}",
        "/tmp:/tmp",
        f"{cache}:{cache}:ro",
    ]
    assert _access(argv, link / "probe.tcl") == "rw"
    assert _access(argv, real / "probe.tcl") == "rw"
    assert _file_mounts(argv) == []
    # The directory itself, not its parent: nothing beside it is exposed.
    assert _access(argv, off_tmp / "sibling") is None
    assert f"HOME={link}" in argv


@pytest.mark.parametrize(
    "same_as", ["tmp", "cwd", "{}/real//", "{}//real", "{}/./real", "/{}/real/"]
)
def test_symlinked_tmpdir_adds_no_duplicate_destination(tmp_path, off_tmp, same_as):
    """Docker refuses a destination named twice, so the resolved path gets no
    second mount where /tmp, the working directory or the cache (in any
    spelling) names it."""
    target = Path("/tmp") if same_as == "tmp" else None
    real, link = _linked_tmpdir(off_tmp, target)
    _install_wrapper(tmp_path)
    cwd = real if same_as == "cwd" else tmp_path / "cwd"
    cache_is_real = "{}" in same_as
    cache = same_as.format(off_tmp) if cache_is_real else f"{tmp_path}/.cache/klt"
    env = _wrapper_env(tmp_path, {"TMPDIR": str(link), "KLT_CACHE_DIR": cache})
    argv = _run_wrapper(tmp_path, cwd, env)
    # Where /tmp is itself a symlink (macOS) its resolved path is the mount.
    resolved = os.path.realpath(real)
    expected = dict.fromkeys(
        [f"{cwd}:{cwd}", f"{link}:{link}", f"{resolved}:{resolved}", "/tmp:/tmp"]
    )
    if not cache_is_real:
        expected[f"{cache}:{cache}:ro"] = None
    assert _mounts(argv) == list(expected)


@pytest.mark.parametrize("name", ["co:lon", "/"])
def test_unmountable_resolved_tmpdir_is_left_out(tmp_path, off_tmp, name):
    """``-v`` cannot express these paths, and the link's own mount works
    without them, so the run goes on with that mount alone."""
    _real, link = _linked_tmpdir(off_tmp, off_tmp / name)
    _install_wrapper(tmp_path)
    cwd, cache = tmp_path / "cwd", tmp_path / ".cache/klt"
    env = {
        "TMPDIR": str(link),
        # Without these the wrapper needs a writable $TMPDIR for its cid file.
        "KLT_OPENROAD_CIDFILE": str(tmp_path / "container.cid"),
        "KLT_OPENROAD_INVOCATION_ID": "this-invocation",
    }
    argv = _run_wrapper(tmp_path, cwd, _wrapper_env(tmp_path, env))
    assert _mounts(argv) == [
        f"{cwd}:{cwd}",
        f"{link}:{link}",
        "/tmp:/tmp",
        f"{cache}:{cache}:ro",
    ]


@pytest.mark.parametrize(
    "spelling", ["{}//real", "{}/./real/", "{}/real/../real", "/{}/real/"]
)
def test_unlinked_tmpdir_spelling_adds_no_second_mount(tmp_path, off_tmp, spelling):
    """Docker cleans ``//``, ``.`` and ``..`` out of a destination before it
    compares, so another spelling of a plain directory stays its only mount.
    Bash's ``pwd -P`` keeps a leading ``//``, which Docker does not."""
    (off_tmp / "real").mkdir()
    tmpdir = spelling.format(off_tmp)
    _install_wrapper(tmp_path)
    cwd, cache = tmp_path / "cwd", tmp_path / ".cache/klt"
    argv = _run_wrapper(tmp_path, cwd, _wrapper_env(tmp_path, {"TMPDIR": tmpdir}))
    assert _mounts(argv) == [
        f"{cwd}:{cwd}",
        f"{tmpdir}:{tmpdir}",
        "/tmp:/tmp",
        f"{cache}:{cache}:ro",
    ]


def test_input_under_resolved_tmpdir_needs_no_file_bind(tmp_path, off_tmp):
    """A listed file keeps the resolved directory's writable mount, while an
    input outside every mount is still bound read-only."""
    views, _route = _sibling_layout(off_tmp)
    real, link = _linked_tmpdir(off_tmp)
    probe, lef = real / "probe.tcl", views / "macro.lef"
    probe.touch()
    _install_wrapper(tmp_path)
    listed = input_files_env_value(map(str, [link / "probe.tcl", probe, lef]))
    env = _wrapper_env(
        tmp_path, {"TMPDIR": str(link), "KLT_OPENROAD_INPUT_FILES": listed}
    )
    argv = _run_wrapper(tmp_path, tmp_path / "cwd", env)
    assert _file_mounts(argv) == [_bind(lef)]
    assert _access(argv, probe) == "rw"
    assert _access(argv, lef) == "ro"
