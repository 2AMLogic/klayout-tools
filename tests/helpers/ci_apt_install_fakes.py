"""Fake `apt-get`, `dpkg` and `curl` for running `scripts/ci-apt-install.sh`.

The wrapper's tests never invoke the real apt: they put these fakes on
`PATH` and run the script with `CI_APT_NO_SUDO=1`, so every
retry/timeout/fatal-error/mirror path is exercised deterministically and in
seconds. `FAKE_APT_MODE` selects how the fake `apt-get` behaves, and
`FAKE_CURL_MODE` selects which mirror host(s) the fake `curl` reports as
reachable -- issue #1665 gave the script a reachability probe -- independent
of real network access.

Every fake apt-get invocation appends its argv to `FAKE_APT_LOG`, so tests
can assert on attempt counts and on the options the script passed.

Originally defined in `tests/test_ci_apt_install.py`; extracted so that
further test modules for the script can share them (the per-file size
ratchet caps that module, issue #8869).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "ci-apt-install.sh"
# The apt-mirror selection `ci-apt-install.sh` sources.
MIRROR_SCRIPT = REPO_ROOT / "scripts" / "_ci_apt_mirror.sh"

# Every fake apt-get invocation appends its argv to this file, so tests can
# assert on attempt counts and on the options the script passed.
_FAKE_APT = r"""#!/usr/bin/env bash
echo "$*" >>"$FAKE_APT_LOG"

verb=""
for arg in "$@"; do
    case "$arg" in
        update|install) verb="$arg"; break ;;
    esac
done

updates="$(grep -c ' update' "$FAKE_APT_LOG" || true)"
installs="$(grep -c ' install ' "$FAKE_APT_LOG" || true)"

case "$FAKE_APT_MODE" in
    ok)
        echo "Reading package lists... Done"
        exit 0
        ;;
    fail_first_update)
        if [[ "$verb" == "update" && "$updates" -eq 1 ]]; then
            echo "E: Failed to fetch .../InRelease  Connection timed out" >&2
            exit 1
        fi
        exit 0
        ;;
    fail_first_install)
        if [[ "$verb" == "install" && "$installs" -eq 1 ]]; then
            echo "E: Failed to fetch .../ngspice.deb  Connection timed out" >&2
            exit 1
        fi
        exit 0
        ;;
    missing_package)
        if [[ "$verb" == "install" ]]; then
            echo "E: Unable to locate package definitely-not-a-real-package" >&2
            exit 100
        fi
        exit 0
        ;;
    slow_install)
        # The issue #2662 signature: `update` is fine and the *install*
        # is slow-but-not-dead, so it is killed by the per-command cap
        # rather than erroring. A later attempt succeeds -- which only
        # happens if the budget still has room for one.
        if [[ "$verb" == "install" && "$installs" -eq 1 ]]; then
            echo "Get:3 .../cmake amd64 3.28.3-1build7 [11.2 MB]"
            sleep "${FAKE_APT_SLOW_SECONDS:-10}"
            exit 0
        fi
        exit 0
        ;;
    stale_index_install)
        # The one install failure a fresh `apt-get update` fixes: the
        # cached index no longer matches what the mirror serves.
        if [[ "$verb" == "install" && "$installs" -eq 1 ]]; then
            echo "E: Failed to fetch .../cmake.deb  Hash Sum mismatch" >&2
            exit 100
        fi
        exit 0
        ;;
    always_fail)
        echo "E: Failed to fetch .../InRelease  Connection timed out" >&2
        exit 1
        ;;
    hang)
        sleep 60
        exit 0
        ;;
esac
exit 0
"""

_FAKE_DPKG = """#!/usr/bin/env bash
exit 0
"""

# Stands in for the real `curl` reachability probe `sanitize_sources` (issue
# #1665) runs before rewriting anything. The probed host is embedded in the
# last argument (`http://<host><path>`); which host(s) "answer" is
# controlled by $FAKE_CURL_MODE so tests can simulate either mirror being
# the degraded one without touching the network.
_FAKE_CURL = r"""#!/usr/bin/env bash
url="${@: -1}"
host="$(echo "$url" | sed -E 's#https?://([^/]+).*#\1#')"

case "$FAKE_CURL_MODE" in
    all_ok)
        exit 0
        ;;
    good_only)
        [[ "$host" == "archive.ubuntu.com" ]] && exit 0
        exit 7
        ;;
    flaky_only)
        [[ "$host" == "azure.archive.ubuntu.com" ]] && exit 0
        exit 7
        ;;
    all_fail)
        exit 7
        ;;
    *)
        # Default: mirrors the historical assumption (issue #1219) that
        # archive.ubuntu.com is healthy -- keeps every pre-existing rewrite
        # test's expectations (azure -> archive) unchanged.
        [[ "$host" == "archive.ubuntu.com" ]] && exit 0
        exit 7
        ;;
esac
"""


def _fake_bin(tmp_path: Path) -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    apt = bindir / "apt-get"
    apt.write_text(_FAKE_APT)
    apt.chmod(0o755)
    dpkg = bindir / "dpkg"
    dpkg.write_text(_FAKE_DPKG)
    dpkg.chmod(0o755)
    curl = bindir / "curl"
    curl.write_text(_FAKE_CURL)
    curl.chmod(0o755)
    return bindir


def _run(
    tmp_path: Path,
    *packages: str,
    mode: str = "ok",
    **extra_env: str,
) -> tuple[subprocess.CompletedProcess, Path]:
    bindir = _fake_bin(tmp_path)
    apt_log = tmp_path / "apt-invocations.txt"
    apt_log.write_text("")
    env = dict(os.environ)
    env.update(
        {
            "PATH": f"{bindir}{os.pathsep}{env['PATH']}",
            "FAKE_APT_LOG": str(apt_log),
            "FAKE_APT_MODE": mode,
            "CI_APT_NO_SUDO": "1",
            "CI_APT_BACKOFF": "0",
            # No real source files unless a test opts in.
            "CI_APT_SOURCE_FILES": str(tmp_path / "no-such-sources.list"),
            # Likewise for the mirror-list file the deb822 `mirror+file:`
            # indirection points at: without this default, every test that
            # doesn't override it falls through to the script's real default
            # (`/etc/apt/apt-mirrors.txt`), so running this file standalone on
            # a real Ubuntu host would `sed -i` the live system apt config as a
            # side effect of unrelated unit tests.
            "CI_APT_MIRROR_LIST_FILES": str(tmp_path / "no-such-mirrors.txt"),
        }
    )
    env.update(extra_env)
    proc = subprocess.run(
        [str(SCRIPT), *packages],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    return proc, apt_log


def _invocations(apt_log: Path) -> list[str]:
    return [line for line in apt_log.read_text().splitlines() if line.strip()]
