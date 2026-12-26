"""Shared native-extension loader used across the ``klt`` verb modules.

Each caller supplies its extension name, error type and installation hints.
"""

from __future__ import annotations

import functools
import importlib
import importlib.metadata
import json
import os
import shutil
import site
import subprocess
import sysconfig
from collections.abc import Iterator
from typing import Any


def native_provenance(module_name: str, dist_name: str) -> dict[str, Any]:
    """Which native build produced a report: module name plus the installed
    ``dist_name`` distribution version, ``None`` when no distribution
    metadata exists (e.g. a ``maturin develop`` build)."""
    try:
        version: str | None = importlib.metadata.version(dist_name)
    except importlib.metadata.PackageNotFoundError:
        version = None
    return {"module": module_name, "version": version}


def load_native_extension(
    module_name: str,
    error_cls: type[Exception],
    build_dir: str,
    install_hint: str,
    docs_link: str | None = None,
    extra: str | None = None,
) -> Any:
    """Import ``module_name`` (a native Rust extension), raising
    ``error_cls`` with a build-instructions message if it is not installed.

    ``build_dir`` is the ``native/<x>/`` directory ``maturin develop
    --release`` should be run from; ``install_hint`` is the alternate
    install command (e.g. ``uv sync --group yield`` or ``pip install
    ./native/mom``) quoted in the message's ``(or ...)`` clause;
    ``docs_link`` -- when given -- is appended as a trailing ``; see
    <docs_link>``, matching the two callers whose message links a docs page.
    ``extra`` -- when given -- names the ``klayout-tools[<extra>]`` extra that
    ships a prebuilt wheel of the extension; the message then leads with the
    installed-tool / ``uvx`` install path (a repo-checkout recipe alone is
    useless to a release-pinned consumer).
    """
    try:
        return importlib.import_module(module_name)
    except ImportError as exc:
        prefix = f"the {module_name} extension is not installed -- "
        if extra is not None:
            prefix += (
                f"installed tool / uvx users: re-run with the extra "
                f"(`pip install 'klayout-tools[{extra}]'`, or `uvx --from "
                f'"klayout-tools[{extra}]" klt ...`); prebuilt wheels cover '
                "Linux x86_64 and macOS arm64 only, other platforms build "
                "from source. "
            )
            prefix += "From a repo checkout, run"
        else:
            prefix += "from a repo checkout, run"
        message = (
            f"{prefix} `maturin develop --release` inside {build_dir} "
            f"(or `{install_hint}`)"
        )
        if docs_link is not None:
            message += f"; see {docs_link}"
        raise error_cls(message) from exc


# --------------------------------------------------------------------------- #
# Cargo-built native binaries (`klt-techmap`, `klt-wave`) -- issue #3189
# --------------------------------------------------------------------------- #


@functools.cache
def _cargo_reported_target_dir(crate_dir: str) -> str | None:
    """The target directory cargo itself would build ``crate_dir`` into,
    from ``cargo metadata`` -- the only way to honour a ``build.target-dir``
    set in a cargo config file. ``None`` when cargo is absent or cannot
    answer. Cached per crate; this only reads metadata, it never builds."""
    cargo = shutil.which("cargo")
    if cargo is None:
        return None
    try:
        completed = subprocess.run(
            [cargo, "metadata", "--no-deps", "--format-version", "1", "--offline"],
            cwd=crate_dir,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    try:
        target = json.loads(completed.stdout).get("target_directory")
    except (json.JSONDecodeError, AttributeError):
        return None
    return target if isinstance(target, str) and target else None


def _cargo_target_dirs(crate_dir: str) -> list[str]:
    """Candidate target directories for ``crate_dir``, cheapest first: the
    crate-local ``target/``, then ``$CARGO_TARGET_DIR`` (relative to the
    crate, as cargo resolves it). Cargo's own answer is consulted
    separately, only when these miss."""
    dirs = [os.path.join(crate_dir, "target")]
    env_dir = os.environ.get("CARGO_TARGET_DIR")
    if env_dir:
        dirs.append(os.path.normpath(os.path.join(crate_dir, env_dir)))
    return dirs


def _binary_in(target_dir: str, name: str) -> str | None:
    for profile in ("release", "debug"):
        candidate = os.path.join(target_dir, profile, name)
        if os.path.isfile(candidate):
            return candidate
    return None


def find_cargo_binary(crate_dir: str, name: str) -> str | None:
    """The built ``name`` binary for the cargo crate at ``crate_dir``, or
    ``None`` -- release preferred over debug in each target directory.

    Cargo does not always build into ``<crate>/target``: ``CARGO_TARGET_DIR``
    or a config file's ``build.target-dir`` redirects it (common on hosts
    that share one target dir across projects), so a hardcoded
    ``<crate>/target/...`` reported a built binary as missing (#3189).
    Never runs ``cargo build`` -- building stays a deliberate step.
    """
    seen: set[str] = set()
    for target_dir in _cargo_target_dirs(crate_dir):
        seen.add(target_dir)
        found = _binary_in(target_dir, name)
        if found is not None:
            return found
    reported = _cargo_reported_target_dir(crate_dir)
    if reported is not None and os.path.normpath(reported) not in seen:
        return _binary_in(reported, name)
    return None


# --------------------------------------------------------------------------- #
# Wheel-installed native binaries (the `klt-wave-native` bin wheel) -- #11114
# --------------------------------------------------------------------------- #


def _script_dirs() -> list[str]:
    """Candidate script install directories, as an installer sees them: the
    running interpreter's own, then the user scheme's (a `pip install
    --user` target -- only reachable when user site-packages are enabled)."""
    dirs = [sysconfig.get_path("scripts")]
    if site.ENABLE_USER_SITE:
        dirs.append(
            sysconfig.get_path(
                "scripts", scheme="nt_user" if os.name == "nt" else "posix_user"
            )
        )
    return [d for d in dirs if d]


def find_installed_binary(dist_name: str, name: str) -> str | None:
    """The ``name`` executable the ``dist_name`` wheel installed, or ``None``
    when that distribution is not installed.

    A maturin ``bindings = "bin"`` wheel (the prebuilt form of a
    cargo-built binary such as ``klt-wave``) is the executable and nothing
    else: no importable module, just a file the installer puts in the
    environment's scripts directory -- which is where this looks, never on
    ``PATH`` alone (under ``uvx``/``uv tool install`` a dependency's scripts
    are installed but not linked onto ``PATH``). A ``--target`` tree's own
    ``bin/`` comes first, then the location the installed RECORD gives
    (installers rewrite it there: ``uv`` records ``../../../bin/<name>``,
    ``pip`` a relative or absolute path), then the
    interpreter's own scripts directory, then the user scheme's for a ``pip
    install --user`` -- which ``importlib.metadata`` only sees when the user
    site itself is enabled, so the two agree.
    """
    try:
        dist = importlib.metadata.distribution(dist_name)
    except importlib.metadata.PackageNotFoundError:
        return None
    exe = f"{name}.exe" if os.name == "nt" else name

    def _candidates() -> Iterator[str]:
        # `pip install --target` keeps `bin/` inside the target but records
        # `../../bin/<name>`, an entry `dist.files` drops on Python 3.12+ as
        # missing. So look in the distribution's own tree first; an ordinary
        # site-packages has no `bin/`.
        yield os.path.normpath(str(dist.locate_file(f"bin/{exe}")))
        for path in dist.files or ():
            if os.path.basename(str(path)) == exe:
                yield os.path.normpath(str(dist.locate_file(path)))
        # Only reached when the recorded location is no help.
        for scripts_dir in _script_dirs():
            yield os.path.join(scripts_dir, exe)

    for candidate in _candidates():
        if os.path.isfile(candidate):
            return candidate
    return None


def build_cargo_binary(crate_dir: str, name: str, *, release: bool = False) -> str:
    """Build the crate at ``crate_dir`` and return the path cargo reports for
    the ``name`` executable -- wherever its target directory is. For tests
    and benchmark scripts, never production code paths. Raises
    ``RuntimeError`` if the build fails or reports no such executable."""
    command = ["cargo", "build", "--message-format=json-render-diagnostics"]
    if release:
        command.append("--release")
    completed = subprocess.run(
        command, cwd=crate_dir, capture_output=True, text=True, check=False
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"cargo build failed in {crate_dir}:\n{completed.stderr[-4000:]}"
        )
    executable = None
    for line in completed.stdout.splitlines():
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        if (
            message.get("reason") == "compiler-artifact"
            and message.get("target", {}).get("name") == name
            and message.get("executable")
        ):
            executable = message["executable"]
    if executable is None or not os.path.isfile(executable):
        raise RuntimeError(
            f"cargo build in {crate_dir} produced no `{name}` executable"
        )
    return executable
