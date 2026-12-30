"""Exercise the ASAP7 provisioning script offline through its entry point."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
SCRIPT = "fetch-asap7-sim-toolchain.sh"

# "Compiles" by writing the CPU target into the module (like openvaf-r, native
# unless asked otherwise); fails instead while $FAIL_COMPILE exists.
COMPILER = """#!/bin/sh
target=native
while [ $# -gt 1 ]; do
  case $1 in
    --target_cpu) target=$2; shift 2 ;;
    -o) out=$2; shift 2 ;;
    *) exit 1 ;;
  esac
done
echo "compile $target" >> "$EVENTS"
[ -e "$FAIL_COMPILE" ] && exit 1
echo "$target" > "$out"
"""

# Records the ABI preflight and the load check; the load fails while
# $FAIL_LOAD exists.
NGSPICE = """#!/bin/sh
case "$1" in
  --version) echo abi >> "$EVENTS"; echo 'ngspice-47' ;;
  -b)
    grep -qFx "pre_osdi $MODEL" "$2" && grep -qFx devhelp "$2" &&
      test -f "$MODEL" || exit 1
    echo load >> "$EVENTS"
    if [ -e "$FAIL_LOAD" ]; then echo "Library couldn't be loaded"
    else echo bsimcmg_va; fi ;;
  *) exit 1 ;;
esac
"""


def _executable(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o755)


class Installation:
    def __init__(self, root):
        scripts = root / "scripts"
        scripts.mkdir()
        for name in (SCRIPT, "_install_common.sh"):
            shutil.copyfile(SCRIPTS / name, scripts / name)
        self.script = scripts / SCRIPT
        text = self.script.read_text()
        self.commit, self.tag = (
            re.search(rf'^{name}="(.*?)"$', text, re.M)[1]
            for name in ("VA_MODELS_COMMIT", "OPENVAF_R_TAG")
        )

        store = root / "pdks/asap7-sim"
        (store / "bsimcmg-va").mkdir(parents=True)
        (store / "bsimcmg-va/.commit").write_text(self.commit + "\n")
        (store / "osdi").mkdir()
        self.model = store / "osdi/bsimcmg.osdi"
        self.marker = store / "osdi/.compiled-version"

        prefix = root / "compiler"
        self.compiler = prefix / "bin/openvaf-r"
        _executable(self.compiler, COMPILER)
        (prefix / ".installed-version").write_text(self.tag + "\n")

        tools = root / "tools"
        _executable(tools / "ngspice", NGSPICE)
        _executable(tools / "curl", '#!/bin/sh\necho download >> "$EVENTS"\nexit 1\n')
        # The pinned-compiler path is gated on Linux x86-64.
        _executable(
            tools / "uname",
            '#!/bin/sh\ncase "$1" in -s) echo Linux ;; -m) echo x86_64 ;; esac\n',
        )
        self.events = root / "events"
        self.events.touch()
        self.env = {
            "PATH": os.pathsep.join((str(tools), os.defpath)),
            "TMPDIR": str(root),
            "LC_ALL": "C",
            "OPENVAF_R_INSTALL_PREFIX": str(prefix),
            "EVENTS": str(self.events),
            "MODEL": str(self.model),
            "FAIL_COMPILE": str(root / "fail-compile"),
            "FAIL_LOAD": str(root / "fail-load"),
        }

    def run(self):
        """Run the script with no flags; return its status and tool calls."""
        self.events.write_text("")
        result = subprocess.run(
            ["bash", str(self.script)], env=self.env, capture_output=True, text=True
        )
        return result, self.events.read_text().splitlines()


@pytest.fixture
def installation(tmp_path):
    return Installation(tmp_path)


@pytest.mark.parametrize("override", [False, True], ids=["pinned", "OPENVAF_R_BIN"])
def test_fresh_build_is_generic_and_then_reused(installation, override, tmp_path):
    if override:
        binary = tmp_path / "override/openvaf-r"
        _executable(binary, COMPILER)
        installation.compiler.unlink()
        installation.env["OPENVAF_R_BIN"] = str(binary)

    result, events = installation.run()

    assert result.returncode == 0, result.stderr
    assert events == ["abi", "compile generic", "load"]
    assert installation.model.read_text() == "generic\n"

    result, events = installation.run()

    assert result.returncode == 0, result.stderr
    assert events == ["abi", "load"]


@pytest.mark.parametrize("start", ["legacy-native", "module-missing"])
@pytest.mark.parametrize("failure", ["FAIL_COMPILE", "FAIL_LOAD"])
def test_failed_rebuild_is_retried_until_it_succeeds(installation, start, failure):
    stamp = f"{installation.commit}+{installation.tag}"
    if start == "legacy-native":
        installation.model.write_text("native\n")
    else:
        stamp += "+target_cpu=generic"
    installation.marker.write_text(stamp + "\n")
    flag = Path(installation.env[failure])
    flag.touch()
    failed = ["abi", "compile generic"]
    if failure == "FAIL_LOAD":
        failed.append("load")

    for _ in range(2):
        result, events = installation.run()

        assert result.returncode != 0
        assert events == failed

    flag.unlink()
    result, events = installation.run()

    assert result.returncode == 0, result.stderr
    assert events == ["abi", "compile generic", "load"]
    assert installation.model.read_text() == "generic\n"

    result, events = installation.run()

    assert result.returncode == 0, result.stderr
    assert events == ["abi", "load"]
