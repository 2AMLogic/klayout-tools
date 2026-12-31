"""Exercise the SG13G2 provisioning script offline, including its compiler probe."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
SCRIPT = "fetch-sg13g2-sim-toolchain.sh"


def _executable(path, body):
    path.write_text(body)
    path.chmod(0o755)


@pytest.fixture
def installation(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in (SCRIPT, "_install_common.sh"):
        shutil.copyfile(SCRIPTS / name, scripts / name)
    pin = re.search(r'^OPENVAF_R_TAG="(.*?)"$', (scripts / SCRIPT).read_text(), re.M)
    assert pin
    tag = pin[1]

    tech = tmp_path / "pdks/ihp-open-pdk/ihp-sg13g2/libs.tech"
    va = tech / "verilog-a"
    va.mkdir(parents=True)
    osdi = tech / "ngspice/osdi"
    osdi.mkdir(parents=True)
    # Like the PDK helper: native unless asked for generic, no `set -e`, and
    # a trailing `echo` that hides a failed compile.
    _executable(
        va / "openvaf-compile-va.sh",
        """#!/bin/sh
target=native
for arg in "$@"; do
  case $arg in
    --compile-model-generic) target=generic ;;
  esac
done
openvaf-r "$target" "$MODEL"
echo done
""",
    )
    tools = tmp_path / "tools"
    tools.mkdir()
    _executable(
        tools / "ngspice",
        """#!/bin/sh
case "$1" in
  --version) echo 'ngspice-47' ;;
  -b) grep -Fx "pre_osdi $MODEL" "$2" && grep -Fx devhelp "$2" &&
      test -f "$MODEL" && echo verify >> "$EVENTS" ;;
  *) exit 1 ;;
esac
""",
    )
    # The Linux provisioner calls GNU mktemp --suffix. Give its verification
    # deck a fresh .cir path on BSD test hosts as well.
    _executable(
        tools / "mktemp",
        '#!/bin/sh\n[ "$1" = "--suffix=.cir" ] || exec /usr/bin/mktemp "$@"\n'
        'dir=$(/usr/bin/mktemp -d "$TMPDIR/verify.XXXXXX") || exit 1\n'
        'touch "$dir/deck.cir" && echo "$dir/deck.cir"\n',
    )
    _executable(tools / "curl", '#!/bin/sh\necho download >> "$EVENTS"\nexit 1\n')
    events = tmp_path / "events"
    events.touch()
    compiler_prefix = tmp_path / "compiler"
    env = {
        "PATH": os.pathsep.join((str(tools), os.defpath)),
        "TMPDIR": str(tmp_path),
        "LC_ALL": "C",
        "OPENVAF_R_INSTALL_PREFIX": str(compiler_prefix),
        "EVENTS": str(events),
        "MODEL": str(osdi / "example.osdi"),
    }

    def run(*args):
        return subprocess.run(
            ["bash", str(scripts / SCRIPT), *args],
            env=env,
            capture_output=True,
            text=True,
        )

    return run, compiler_prefix, osdi, events, tag


def _cache_compiler(prefix, tag, body):
    binary = prefix / "bin/openvaf-r"
    binary.parent.mkdir(parents=True)
    _executable(binary, body)
    (prefix / ".installed-version").write_text(tag + "\n")
    return binary


# Answers the startup probe, then "compiles" by writing the CPU target into the
# model; fails instead while `<prefix>/fail` exists.
COMPILER = """#!/bin/sh
[ "$1" = --version ] && { echo probe >> "$EVENTS"; exit 0; }
[ -e "${0%/bin/*}/fail" ] && exit 1
echo "compile $1" >> "$EVENTS"
echo "$1" > "$2"
"""


def _stamp(tag):
    return f"{tag} target_cpu=generic\n"


def _take_events(events):
    lines = events.read_text().splitlines()
    events.write_text("")
    return lines


def test_unstartable_compiler_preserves_loader_error_and_stops(installation):
    run, prefix, osdi, events, tag = installation
    binary = _cache_compiler(prefix, tag, "#!/klt-nonexistent-interpreter-7539\n")

    result = run()

    assert result.returncode != 0
    assert f"cannot start pinned compiler {binary}" in result.stderr
    assert re.search(
        r"bad interpreter|No such file or directory|required file not found",
        result.stderr,
    )
    assert events.read_text() == ""
    assert not (osdi / ".compiled-version").exists()


def test_startable_compiler_is_probed_before_models_are_built(installation):
    run, prefix, osdi, events, tag = installation
    _cache_compiler(prefix, tag, COMPILER)

    result = run()

    assert result.returncode == 0, result.stderr
    assert events.read_text().splitlines() == ["probe", "compile generic", "verify"]
    assert (osdi / "example.osdi").read_text() == "generic\n"
    assert (osdi / ".compiled-version").read_text() == _stamp(tag)


def test_cached_models_are_verified_without_a_compiler(installation):
    run, prefix, osdi, events, tag = installation
    (osdi / ".compiled-version").write_text(_stamp(tag))
    (osdi / "example.osdi").touch()

    result = run()

    assert result.returncode == 0, result.stderr
    assert not prefix.exists()
    assert events.read_text().splitlines() == ["verify"]


def test_legacy_native_models_are_rebuilt_until_successful_then_reused(installation):
    run, prefix, osdi, events, tag = installation
    _cache_compiler(prefix, tag, COMPILER)
    model = osdi / "example.osdi"
    model.write_text("native\n")
    marker = osdi / ".compiled-version"
    marker.write_text(tag + "\n")
    (prefix / "fail").touch()

    for _ in range(2):
        result = run()

        assert result.returncode != 0
        assert _take_events(events) == ["probe"]
        assert not marker.exists()

    (prefix / "fail").unlink()
    result = run()

    assert result.returncode == 0, result.stderr
    assert _take_events(events) == ["probe", "compile generic", "verify"]
    assert model.read_text() == "generic\n"
    assert marker.read_text() == _stamp(tag)

    result = run()

    assert result.returncode == 0, result.stderr
    assert _take_events(events) == ["verify"]


def test_failed_forced_rebuild_is_retried(installation):
    run, prefix, osdi, events, tag = installation
    _cache_compiler(prefix, tag, COMPILER)
    assert run().returncode == 0
    # --force refetches the compiler too: hand the cached stub back as the download.
    with (prefix.parent / "scripts/_install_common.sh").open("a") as helpers:
        helpers.write(
            'fetch_and_verify() { tar -czf "$3" '
            '-C "$OPENVAF_R_INSTALL_PREFIX/bin" openvaf-r; }\n'
        )
    (prefix / "fail").touch()

    assert run("--force").returncode != 0
    assert not (osdi / ".compiled-version").exists()

    (prefix / "fail").unlink()
    _take_events(events)
    assert run().returncode == 0
    assert _take_events(events) == ["probe", "compile generic", "verify"]


def test_helper_without_a_generic_option_is_refused(installation):
    run, prefix, osdi, events, tag = installation
    _cache_compiler(prefix, tag, COMPILER)
    helper = osdi.parents[1] / "verilog-a/openvaf-compile-va.sh"
    helper.write_text('#!/bin/sh\nopenvaf-r native "$MODEL"\n')

    result = run()

    assert result.returncode != 0
    assert "has no --compile-model-generic option" in result.stderr
    assert events.read_text().splitlines() == ["probe"]
    assert not (osdi / ".compiled-version").exists()
