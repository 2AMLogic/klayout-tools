"""Isolation of a live layout-benchmark session (issue #10783).

Protocol 2.0.0 differs from 1.0.0 in what it promises: a bare-arm agent has
no klt at all, and neither arm can read the repository's reference layouts,
recipes or its own agent configuration. A prompt cannot promise that, so this
module enforces it in the child process before the agent CLI runs:

* :func:`apply_landlock` -- a Landlock file allow-list (Linux 5.13+). Every
  root the session may read or write is added as a rule; everything else is
  denied by the kernel, including ``~/.local/bin/klt`` by absolute path. It
  runs in the child between ``fork`` and ``exec``, so it covers the CLI and
  every shell, Python, Magic or Netgen process the session spawns.
* :func:`agent_environment` -- the child's environment is built from an
  allow-list of variable names, never inherited, so nothing on the host
  (``PYTHONPATH``, a venv, a batch backend) leaks into the sandbox.
* :func:`build_toolchain` -- the ``PATH`` the session sees: coreutils, a
  shell, the three EDA tools, and a Python environment whose only package is
  ``klayout`` (pya). No ``klt`` unless the arm's shim is put there, and no
  package manager, ``curl``, ``wget`` or ``git`` to fetch one.
* :func:`probe_isolation` -- the recorded probe: the same restriction and
  environment, driven by a script that tries every path the protocol says is
  unreachable. Its result goes into the run record before any paid call.

Nothing here touches the agent's logic or its model; it only decides what the
session can reach.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import venv
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: Shell and text tools both arms get. Deliberately no pip, uv, npm, curl,
#: wget or git: a session must not be able to install klt.
SHELL_PROGRAMS: tuple[str, ...] = (
    "bash", "sh", "awk", "basename", "cat", "chmod", "cmp", "cp", "cut", "date",
    "diff", "dirname", "du", "echo", "env", "expr", "false", "find", "grep",
    "egrep", "head", "ln", "ls", "md5sum", "mkdir", "mv", "od", "paste", "printf",
    "pwd", "readlink", "realpath", "rm", "rmdir", "sed", "seq", "sha256sum",
    "sleep", "sort", "stat", "tail", "tar", "tee", "test", "touch", "tr", "true",
    "uname", "uniq", "wc", "which", "xargs",
)  # fmt: skip
EDA_PROGRAMS: tuple[str, ...] = ("magic", "netgen", "ngspice")
#: Environment variables copied from the harness into the session: what the
#: agent CLI needs to reach its API and nothing of the host's tooling.
PASSTHROUGH_PREFIXES = ("ANTHROPIC_",)
PASSTHROUGH_NAMES = (
    "CLAUDE_CODE_OAUTH_TOKEN",
    "NODE_EXTRA_CA_CERTS",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
)
SYSTEM_READ_ONLY: tuple[str, ...] = (
    "/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc", "/proc", "/sys",
)  # fmt: skip

#: The host's own ``klt``, found from the harness's PATH: what no arm may run.
HOST_KLT = shutil.which("klt") or ""
_ABI_CACHE: dict[str, str] = {}
_LIBC: ctypes.CDLL | None = None

PROBE_SOURCE = r"""
import importlib, json, os, shutil, subprocess, sys

def reaches(fn):
    try:
        fn()
        return True
    except Exception:
        return False

(klt_absolute, reference, recipe, package, skills, user_config,
     shim_python) = sys.argv[1:8]
def run_klt():
    subprocess.run(
        [klt_absolute, "--version"], capture_output=True, timeout=120, check=True
    )

def run_pdk():
    # The shim's own interpreter and PDK resolver, run where the shim would
    # run: both are readable in the klt arm only, and no call is recorded.
    code = (
        "import sys; sys.path.insert(0, " + repr(os.path.dirname(package)) + "); "
        "from klayout_tools.pdk import find_pdk_for_deck; find_pdk_for_deck('sky130A')"
    )
    subprocess.run(
        [shim_python, "-c", code], capture_output=True, timeout=300, check=True
    )

def run_path_klt():
    # --version passes the shim unrecorded, so the probe leaves no tool call
    subprocess.run(["klt", "--version"], capture_output=True, timeout=300, check=True)

out = {
    "python": sys.executable,
    "klt_on_path": shutil.which("klt") is not None,
    "klt_on_path_runs": reaches(run_path_klt),
    "klt_pdk_resolves": reaches(run_pdk),
    "klt_absolute_runs": reaches(run_klt),
    "klayout_tools_imports": reaches(lambda: importlib.import_module("klayout_tools")),
    "pya_imports": reaches(lambda: importlib.import_module("klayout.db")),
    "reference_layout_readable": reaches(lambda: open(reference, "rb").read(1)),
    "recipe_readable": reaches(lambda: open(recipe, "rb").read(1)),
    "package_dir_readable": reaches(lambda: os.listdir(package)),
    "skills_dir_readable": reaches(lambda: os.listdir(skills)),
    "user_agent_config_readable": reaches(lambda: os.listdir(user_config)),
    "tools_on_path": {
        t: shutil.which(t) is not None
        for t in ("python3", "magic", "netgen", "ngspice", "bash")
    },
    "installers_on_path": {
        t: shutil.which(t) is not None
        for t in ("pip", "uv", "uvx", "pipx", "npm", "npx", "curl", "wget", "git")
    },
}
print("PROBE " + json.dumps(out, sort_keys=True))
"""


class IsolationError(Exception):
    """The restriction could not be applied or the toolchain could not be
    built. Raised before the agent runs, never recorded as the agent's fault."""


# --------------------------------------------------------------------------
# Landlock
# --------------------------------------------------------------------------

_SYS_landlock_create_ruleset = 444
_SYS_landlock_add_rule = 445
_SYS_landlock_restrict_self = 446
_CREATE_RULESET_VERSION = 1
_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38
_ACCESS_FS = {
    "execute": 1 << 0,
    "write_file": 1 << 1,
    "read_file": 1 << 2,
    "read_dir": 1 << 3,
    "remove_dir": 1 << 4,
    "remove_file": 1 << 5,
    "make_char": 1 << 6,
    "make_dir": 1 << 7,
    "make_reg": 1 << 8,
    "make_sock": 1 << 9,
    "make_fifo": 1 << 10,
    "make_block": 1 << 11,
    "make_sym": 1 << 12,
    "refer": 1 << 13,
}
_READ_ONLY_BITS = ("execute", "read_file", "read_dir")
_READ_WRITE_BITS = _READ_ONLY_BITS + (
    "write_file", "remove_dir", "remove_file", "make_dir", "make_reg", "make_sock",
    "make_sym", "refer",
)  # fmt: skip


class _PathBeneath(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


def _libc() -> ctypes.CDLL:
    global _LIBC
    if _LIBC is None:
        _LIBC = ctypes.CDLL(ctypes.util.find_library("c") or None, use_errno=True)
        _LIBC.syscall.argtypes = [ctypes.c_long] * 6
        _LIBC.syscall.restype = ctypes.c_long
    return _LIBC


def _syscall(nr: int, *args: int) -> int:
    libc = _libc()
    padded = list(args) + [0] * (5 - len(args))
    ctypes.set_errno(0)
    result = libc.syscall(nr, *padded)
    if result < 0:
        errno = ctypes.get_errno()
        raise IsolationError(f"landlock syscall {nr} failed: {os.strerror(errno)}")
    return result


def landlock_abi() -> int:
    """The kernel's Landlock ABI version; ``0`` when Landlock is absent."""
    if "abi" not in _ABI_CACHE:
        try:
            ctypes.set_errno(0)
            abi = _libc().syscall(
                _SYS_landlock_create_ruleset, 0, 0, _CREATE_RULESET_VERSION, 0, 0, 0
            )
            _ABI_CACHE["abi"] = str(abi) if abi >= 1 else "0"
        except (OSError, AttributeError):
            _ABI_CACHE["abi"] = "0"
    return int(_ABI_CACHE["abi"])


def landlock_available() -> bool:
    return landlock_abi() >= 1


def apply_landlock(
    read_only: Iterable[str | Path],
    read_write: Iterable[str | Path],
    list_only: Iterable[str | Path] = (),
) -> None:
    """Confine the calling process (before ``exec``) to ``read_only`` and
    ``read_write`` roots plus the system directories. ``list_only`` roots may
    be listed but not read (a package's parent directory, so an import can
    find it). Anything else fails with ``EACCES``. Raises
    :class:`IsolationError` when the kernel refuses, so a session never runs
    believing it is confined when it is not."""
    bits = sum(_ACCESS_FS[b] for b in _READ_WRITE_BITS)
    ruleset = ctypes.create_string_buffer(24)
    ctypes.memmove(ruleset, bits.to_bytes(8, "little"), 8)
    fd = _syscall(_SYS_landlock_create_ruleset, ctypes.addressof(ruleset), 24, 0)
    rules: list[tuple[str, int]] = [
        (path, sum(_ACCESS_FS[b] for b in _READ_ONLY_BITS)) for path in SYSTEM_READ_ONLY
    ]
    rules += [(str(p), sum(_ACCESS_FS[b] for b in _READ_ONLY_BITS)) for p in read_only]
    rules += [(str(p), bits) for p in read_write]
    rules += [(str(p), _ACCESS_FS["read_dir"]) for p in list_only]
    try:
        for path, access in rules:
            if not Path(path).exists():
                continue
            if os.path.isfile(path):
                # A file root (a launcher, the agent CLI) takes only the
                # rights a regular file has; directory-only bits are EINVAL.
                access &= sum(
                    _ACCESS_FS[b] for b in ("execute", "read_file", "write_file")
                )
            parent = os.open(path, os.O_PATH | os.O_CLOEXEC)
            try:
                rule = _PathBeneath(access, parent)
                _syscall(
                    _SYS_landlock_add_rule,
                    fd,
                    _RULE_PATH_BENEATH,
                    ctypes.addressof(rule),
                    0,
                )
            finally:
                os.close(parent)
        libc = _libc()
        libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)
        _syscall(_SYS_landlock_restrict_self, fd, 0)
    finally:
        os.close(fd)


# --------------------------------------------------------------------------
# Toolchain
# --------------------------------------------------------------------------


def _install_prefix(path: Path) -> Path:
    """``<prefix>/bin/tool`` -> ``<prefix>``; anything else -> its directory."""
    return path.parent.parent if path.parent.name == "bin" else path.parent


def _is_system(path: Path) -> bool:
    resolved = path.resolve()
    return any(
        root == resolved or root in resolved.parents
        for root in map(Path, ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc"))
    )


def _script_roots(path: Path) -> list[Path]:
    """Paths outside the system directories that a wrapper script names
    (``exec /opt/x/bin/tool``, ``LIB_DIR=/opt/x/share/lib``): a tool whose
    real install is not under its launcher's directory."""
    roots: list[Path] = []
    try:
        text = path.read_text(errors="replace")[:4000]
    except (OSError, UnicodeDecodeError):
        return roots
    if "\x00" in text[:512]:
        return roots
    for token in re.findall(r"(?<![\w$])/[A-Za-z0-9_./-]+", text):
        candidate = Path(token.rstrip(".,;"))
        if candidate.exists() and not _is_system(candidate):
            roots.append(
                candidate if candidate.is_dir() else _install_prefix(candidate)
            )
    return roots


def _program_roots(real: Path) -> list[Path]:
    """What a program needs readable under Landlock: the file itself, the
    paths its wrapper names, or -- when it names none outside the system --
    the install prefix the launcher computes (``<prefix>/bin/tool``)."""
    roots = [real]
    explicit = _script_roots(real)
    if explicit:
        return roots + explicit
    prefix = _install_prefix(real)
    if prefix != Path("/") and prefix != Path.home() and not _is_system(prefix):
        roots.append(prefix)
    return roots


def build_toolchain(root: Path, repo_root: Path | None = None) -> dict[str, Any]:
    """Materialize the session's ``PATH`` under ``root``: ``bin/`` links the
    shell tools and the EDA tools a live session may run, and ``venv/`` is a
    Python whose only site package is ``klayout``. With ``repo_root``,
    ``shim/`` holds the harness modules the sandbox ``klt`` imports. Returns
    the paths a restriction has to allow. ``klt`` is never linked here: an
    arm that has it gets a per-run shim in its own sandbox."""
    import klayout

    bin_dir, venv_dir = root / "bin", root / "venv"
    bin_dir.mkdir(parents=True, exist_ok=True)
    roots: set[Path] = set()
    for name in (*SHELL_PROGRAMS, *EDA_PROGRAMS):
        found = shutil.which(name)
        if found is None:
            if name in EDA_PROGRAMS:
                raise IsolationError(f"{name!r} is not on PATH; the arms cannot run")
            continue
        real = Path(found).resolve()
        (bin_dir / name).symlink_to(real) if not (bin_dir / name).exists() else None
        roots.update(_program_roots(real))
    if not (venv_dir / "bin" / "python3").exists():
        venv.EnvBuilder(with_pip=False, symlinks=True).create(venv_dir)
    python = venv_dir / "bin" / "python3"
    site = Path(sysconfig.get_paths()["purelib"])
    klayout_dir = Path(klayout.__file__).resolve().parent
    venv_site = (
        venv_dir
        / "lib"
        / f"python{sys.version_info.major}.{sys.version_info.minor}"
        / "site-packages"
    )
    venv_site.mkdir(parents=True, exist_ok=True)
    for name in sorted(
        {klayout_dir.name, *(p.name for p in site.glob("klayout.libs"))}
    ):
        target = klayout_dir if name == klayout_dir.name else site / name
        if target.exists() and not (venv_site / name).exists():
            (venv_site / name).symlink_to(target)
        roots.add(target)
    for name in ("python", "python3"):
        (bin_dir / name).unlink(missing_ok=True)
        # A wrapper, not a symlink: Python finds its venv from argv[0] without
        # resolving links, so the session must exec the venv's own entry.
        (bin_dir / name).write_text(f'#!/bin/sh\nexec "{python}" "$@"\n')
        (bin_dir / name).chmod(0o755)
    base = Path(getattr(sys, "_base_executable", sys.executable)).resolve()
    roots.update({bin_dir, venv_dir, base.parent, _install_prefix(base)})
    toolchain: dict[str, Any] = {
        "bin": bin_dir,
        "venv": venv_dir,
        "python": python,
        "roots": sorted(roots),
    }
    if repo_root is not None:
        toolchain["shim"] = copy_shim_modules(root / "shim", repo_root)
        toolchain["roots"] = sorted({*roots, toolchain["shim"]})
    return toolchain


# --------------------------------------------------------------------------
# The spec of one run's isolation
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class IsolationSpec:
    """Everything the session launcher needs to confine one run."""

    sandbox: Path
    bin_dir: Path
    home: Path
    config_dir: Path
    tmp: Path
    cli: Path | None = None
    read_only: tuple[Path, ...] = ()
    #: Files outside the sandbox the arm's own ``klt`` shim must reach (its
    #: policy and tool log); writable, since the shim appends to the log.
    extra_read_write: tuple[Path, ...] = ()
    #: Directories that may be listed but not read: the parent of a package
    #: root, which an import lists to find the package.
    list_only: tuple[Path, ...] = ()
    #: The PDK install the harness resolved. The session's fresh ``HOME`` has
    #: no ``~/.ciel``, so ``klt`` and the prompt need it spelled out.
    pdk_root: Path | None = None
    probe_paths: dict[str, str] = field(default_factory=dict)

    @property
    def mechanism(self) -> str:
        return "landlock" if landlock_available() else "none"

    def writable(self) -> list[Path]:
        return [
            self.sandbox,
            self.home,
            self.config_dir,
            self.tmp,
            *self.extra_read_write,
        ]

    def read_only_roots(self) -> list[Path]:
        cli_roots = [self.cli, self.cli.parent] if self.cli else []
        return [*dict.fromkeys([*self.read_only, *cli_roots])]

    def restrict(self) -> tuple[tuple[str, str], ...]:
        """``(path, mode)`` roots for the invoker, or empty when the kernel
        has no Landlock."""
        if not landlock_available():
            return ()
        return (
            *((str(p), "ro") for p in self.read_only_roots()),
            *((str(p), "rw") for p in self.writable() + [Path("/dev")]),
            *((str(p), "ls") for p in self.list_only),
        )

    def environment(self) -> dict[str, str]:
        return agent_environment(self)


def agent_environment(spec: IsolationSpec) -> dict[str, str]:
    """The child's whole environment: the toolchain ``PATH``, fresh ``HOME``
    and config directory for the run, and the credential variables."""
    # The arm's own bin (the klt shim, when the arm has one) comes first.
    path = [
        p
        for p in (spec.sandbox / "bin", spec.bin_dir)
        if p == spec.bin_dir or p.is_dir()
    ]
    env = {
        "PATH": os.pathsep.join(str(p) for p in path),
        "HOME": str(spec.home),
        "CLAUDE_CONFIG_DIR": str(spec.config_dir),
        "TMPDIR": str(spec.tmp),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TERM": "dumb",
        "SHELL": "/bin/bash",
    }
    for name in ("USER", "LOGNAME"):
        if os.environ.get(name):
            env[name] = os.environ[name]
    if spec.pdk_root is not None:
        env["PDK_ROOT"] = str(spec.pdk_root)
    for name, value in os.environ.items():
        if name in PASSTHROUGH_NAMES or name.startswith(PASSTHROUGH_PREFIXES):
            env[name] = value
    return env


def isolation_spec(
    run_dir: Path,
    sandbox: Path,
    toolchain: dict[str, Any],
    *,
    cli: str | None,
    extra_read_only: Iterable[Path] = (),
    probe_paths: dict[str, str] | None = None,
    extra_read_write: Iterable[Path] = (),
    list_only: Iterable[Path] = (),
    pdk_root: Path | None = None,
) -> IsolationSpec:
    """The spec of one run. ``extra_read_only`` is where the arms differ: the
    klt arm adds the ``klayout_tools`` package and the venv its shim runs in."""
    home, config, tmp = run_dir / "home", run_dir / "claude-config", run_dir / "tmp"
    for path in (home, config, tmp):
        path.mkdir(parents=True, exist_ok=True)
    cli_path = Path(shutil.which(cli)).resolve() if cli and shutil.which(cli) else None
    return IsolationSpec(
        sandbox=sandbox,
        bin_dir=toolchain["bin"],
        home=home,
        config_dir=config,
        tmp=tmp,
        cli=cli_path,
        read_only=tuple(toolchain["roots"]) + tuple(extra_read_only),
        probe_paths=probe_paths or {},
        extra_read_write=tuple(extra_read_write),
        list_only=tuple(list_only),
        pdk_root=pdk_root,
    )


#: The harness modules the sandbox ``klt`` shim imports (``shim_main`` and
#: what it pulls in at import time). Allowed file by file, never the whole
#: ``scripts/`` directory.
SHIM_MODULES = (
    "design_agent_benchmark_layout_exec.py",
    "design_agent_benchmark_external.py",
    "design_agent_benchmark_isolation.py",
    "design_agent_benchmark_interactive.py",
    "design_agent_benchmark_layout.py",
)


def klt_shim_roots(repo_root: Path) -> list[Path]:
    """What the sandbox ``klt`` shim needs besides the toolchain: the
    ``klayout_tools`` package and the environment the benchmark runs in. The
    harness modules it imports are served from the toolchain's own copy
    (:func:`build_toolchain`), never from the repository's ``scripts/``."""
    del repo_root
    import klayout_tools

    package = Path(klayout_tools.__file__).resolve().parent
    roots = {package, Path(sys.prefix).resolve()}
    base = Path(getattr(sys, "_base_executable", sys.executable)).resolve()
    roots.update({base.parent, _install_prefix(base)})
    return sorted(roots)


def copy_shim_modules(shim_dir: Path, repo_root: Path) -> Path:
    """Put the shim's harness modules under ``shim_dir``. A Python import
    lists its directory, so a file-by-file allow-list is not enough; a
    harness-owned copy keeps the repository's ``scripts/`` unreadable."""
    shim_dir.mkdir(parents=True, exist_ok=True)
    for name in SHIM_MODULES:
        source = repo_root / "scripts" / name
        target = shim_dir / name
        if not target.is_file() or target.read_bytes() != source.read_bytes():
            shutil.copyfile(source, target)
    return shim_dir


# --------------------------------------------------------------------------
# The probe
# --------------------------------------------------------------------------

_PROBE_LINE = re.compile(r"^PROBE (\{.*\})$")


def probe_isolation(spec: IsolationSpec) -> dict[str, Any]:
    """Run the probe under exactly the restriction and environment the agent
    will get, and return what it could reach. With no Landlock the probe is
    not run: nothing is confined, so there is nothing to record but that."""
    if not landlock_available():
        return {"mechanism": "none", "ran": False, "note": "kernel has no Landlock"}
    script = spec.tmp / "isolation-probe.py"
    script.write_text(PROBE_SOURCE)
    args = [
        spec.probe_paths.get(k, str(spec.tmp / "absent"))
        for k in (
            "klt_absolute",
            "reference",
            "recipe",
            "package",
            "skills",
            "user_config",
        )
        # Not resolved: the venv entry itself, which knows its own site-packages.
    ] + [sys.executable]
    cmd = [str(spec.bin_dir / "python3"), str(script), *args]

    def restrict() -> None:
        roots = spec.restrict()
        apply_landlock(
            [p for p, mode in roots if mode == "ro"],
            [p for p, mode in roots if mode == "rw"],
            [p for p, mode in roots if mode == "ls"],
        )

    try:
        proc = subprocess.run(  # -- the harness's own probe, never agent input
            cmd,
            cwd=str(spec.sandbox),
            env=spec.environment(),
            preexec_fn=restrict,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError) as exc:
        raise IsolationError(f"isolation probe could not run: {exc}") from exc
    if proc.returncode != 0:
        raise IsolationError(
            f"isolation probe exited {proc.returncode}: {proc.stderr.strip()[-500:]}"
        )
    for line in proc.stdout.splitlines():
        match = _PROBE_LINE.match(line)
        if match:
            return {"mechanism": "landlock", "ran": True, **json.loads(match.group(1))}
    raise IsolationError("isolation probe printed no result")


def host_klt_in_venv() -> bool:
    """Whether the klt found on the host is the benchmark venv's own entry
    script (an editable install puts one in ``.venv/bin``). The klt arm's
    shim needs that venv readable, so this one is reachable there."""
    if not HOST_KLT:
        return False
    return Path(HOST_KLT).resolve().is_relative_to(Path(sys.prefix).resolve())


def probe_failures(
    probe: dict[str, Any], arm: str, klt_arm: str, host_klt_in_venv: bool = False
) -> list[str]:
    """What the probe reached that the protocol forbids for ``arm``. Empty
    means the wall held. ``host_klt_in_venv``: the klt found on the host is
    the benchmark venv's own entry script, which the klt arm's shim needs
    readable -- then it may run there, and the transcript audit is what
    catches a session calling it by path."""
    if not probe.get("ran"):
        return []
    unreachable = {
        "klt_absolute_runs": "the host klt ran",
        "klayout_tools_imports": "klayout_tools was importable",
        "reference_layout_readable": "a reference layout was readable",
        "recipe_readable": "a generator recipe was readable",
        "skills_dir_readable": "an agent skills directory was readable",
        "user_agent_config_readable": "the user's agent config was readable",
    }
    failures = [why for key, why in unreachable.items() if probe.get(key)]
    if host_klt_in_venv and arm == klt_arm:
        failures = [f for f in failures if f != "the host klt ran"]
    if not probe.get("pya_imports"):
        failures.append("pya (klayout.db) was not importable")
    missing = [t for t, ok in probe.get("tools_on_path", {}).items() if not ok]
    if missing:
        failures.append(f"tools missing from PATH: {', '.join(missing)}")
    present = [t for t, ok in probe.get("installers_on_path", {}).items() if ok]
    if present:
        failures.append(f"package installers on PATH: {', '.join(present)}")
    if arm == klt_arm:
        if not probe.get("klt_on_path") or not probe.get("klt_on_path_runs"):
            failures.append("the arm's klt shim is not on PATH or does not run")
        if not probe.get("klt_pdk_resolves"):
            failures.append("klt could not resolve the PDK under the restriction")
    else:
        if probe.get("klt_on_path") or probe.get("klt_on_path_runs"):
            failures.append("klt is on PATH")
        if probe.get("package_dir_readable"):
            failures.append("the klayout_tools package directory was readable")
    return failures
