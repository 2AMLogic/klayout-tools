"""``klt sta`` switching activity from an FST file (issue #12585).

An FST is read by piping it through ``klt-wave vcd`` into the VCD reader, so
the tests that pin *what is read* use the real binary (built with ``cargo`` on
demand) and the ``activity*`` fixtures under ``native/wave/tests/fixtures/``:
one Icarus simulation recorded both as VCD and as FST. The tests that pin how
the Python side treats the converter (absent, too old, failing, stopped) use
a shell script in its place and run everywhere.

The live tier (Icarus, cocotb, the OpenSTA session) is in
``test_sta_activity_fst_live.py``.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import _sta_activity_file, wave
from klayout_tools._native import build_cargo_binary
from klayout_tools._sta_activity_file import load_power_activity, read_activity_file
from klayout_tools._sta_activity_fst import is_fst
from klayout_tools.cli import main
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from klayout_tools.post_route_sta_verify import check_sta_report
from test_post_route_sta import (
    _propagated_constraints,
    _setup_success_env,
    _setup_verilog_success_env,
    _write,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES = REPO_ROOT / "native" / "wave" / "tests" / "fixtures"

needs_cargo = pytest.mark.skipif(
    shutil.which("cargo") is None, reason="cargo is not installed on this machine"
)
posix_only = pytest.mark.skipif(os.name != "posix", reason="uses a /bin/sh script")


@functools.cache
def _checkout_klt_wave() -> str:
    return build_cargo_binary(wave._WAVE_CRATE_DIR, "klt-wave")


def use_checkout_klt_wave(monkeypatch) -> str:
    """Make the checkout's ``klt-wave``, built if need be, the converter.
    ``_binary_path`` itself prefers a release build, which may be stale."""
    binary = _checkout_klt_wave()
    monkeypatch.setattr(wave, "_binary_path", lambda command="klt wave": binary)
    return binary


@pytest.fixture
def klt_wave(monkeypatch) -> str:
    return use_checkout_klt_wave(monkeypatch)


def _script_converter(tmp_path: Path, monkeypatch, body: str) -> Path:
    """Stand a shell script in for ``klt-wave``; it records its arguments."""
    script = tmp_path / "fake-klt-wave"
    record = tmp_path / "fake-klt-wave.args"
    script.write_text(f'#!/bin/sh\necho "$@" > {record}\n{body}\n', encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setattr(wave, "_binary_path", lambda command="klt wave": str(script))
    return record


def _print_fixture(name: str) -> str:
    return f"cat {FIXTURES / name}"


def _fst_copy(tmp_path: Path, fixture: str = "activity.fst", name: str = "sim.fst"):
    return Path(shutil.copy(FIXTURES / fixture, tmp_path / name))


def _field(path: str = "sim.fst", scope: str = "tb/dut") -> dict[str, Any]:
    return {"power_activity_file": {"path": path, "scope": scope}}


def load(tmp_path: Path, **field: str):
    request = {"file": _field(**field)["power_activity_file"]}
    loaded = load_power_activity(request, str(tmp_path), "clk")
    assert loaded is not None
    return loaded["file"]


# -- the same simulation as VCD and as FST ------------------------------------#


@needs_cargo
@pytest.mark.parametrize("stem", ["activity", "activity_dumpoff"])
@pytest.mark.parametrize("scope", ["tb", "tb/dut", "tb/dut/u1"])
def test_fst_gives_what_the_same_simulation_s_vcd_gives(klt_wave, stem, scope):
    vcd, _ = read_activity_file(str(FIXTURES / f"{stem}.vcd"), scope, "clk")
    fst, _ = read_activity_file(str(FIXTURES / f"{stem}.fst"), scope, "clk")
    assert (vcd.format, fst.format) == ("vcd", "fst")
    assert fst.signals == vcd.signals
    assert fst.duration_ns == vcd.duration_ns
    assert fst.clock_period_ns == vcd.clock_period_ns
    assert fst.clock_toggles == vcd.clock_toggles


@needs_cargo
def test_fst_names_vectors_escapes_aliases_and_counts_no_unknown_time(klt_wave):
    """The numbers themselves, so the comparison above cannot pass on two
    wrong readings: 99 ns at a 10 ns clock, timescale 1 ps."""
    activity, _ = read_activity_file(str(FIXTURES / "activity.fst"), "tb/dut", "clk")
    assert activity.duration_ns == 99
    assert activity.clock_period_ns == 10
    assert activity.clock_matches(10) is True
    signals = activity.signals
    assert signals["clk"] == (19 / 99, 49 / 99)
    # A vector is one signal per bit.
    assert signals["q[0]"] == (4 / 99, 50 / 99)
    assert signals["q[1]"] == (3 / 99, 34 / 99)
    # `\u/n1` loses its escape; it is `x` from 42 to 52 ns, which is neither
    # high time nor, by itself, a toggle.
    assert signals["u/n1"] == (3 / 99, 57 / 99)
    # `w` and the port `u1/a` are one net under two names.
    assert signals["w"] == signals["u1/a"] == signals["u/n1"]
    assert sorted(signals) == [
        *("clk", "d[0]", "d[1]", "late", "q[0]", "q[1]", "rst"),
        *("u/n1", "u1/a", "u1/b", "u1/y", "w", "y"),
    ]


@needs_cargo
def test_fst_dumpoff_window_is_left_out_as_in_the_vcd(klt_wave):
    """`$dumpoff` at 55 ns and `$dumpon` at 89 ns of a 136 ns run: the window
    is not recorded time, and the clock edge at 55 ns falls inside it."""
    path = str(FIXTURES / "activity_dumpoff.fst")
    activity, _ = read_activity_file(path, "tb/dut", "clk")
    assert activity.duration_ns == 136 - (89 - 55)
    assert activity.clock_period_ns == 10
    # Ten toggles up to 50 ns and ten from 90 ns on. High for 25 ns before
    # the window, then 89-90, four half periods and 135-136.
    assert activity.signals["clk"] == (20 / 102, (25 + 1 + 20 + 1) / 102)


@needs_cargo
def test_gzip_wrapped_fst_is_read(klt_wave):
    plain, _ = read_activity_file(str(FIXTURES / "activity.fst"), "tb/dut", "clk")
    path = str(FIXTURES / "activity_wrapped.fst")
    wrapped, digest = read_activity_file(path, "tb/dut", "clk")
    assert wrapped == plain
    assert digest == "sha256:" + hashlib.sha256(Path(path).read_bytes()).hexdigest()


@needs_cargo
def test_format_is_told_apart_by_content_not_by_name(klt_wave, tmp_path):
    fst_named_vcd = shutil.copy(FIXTURES / "activity.fst", tmp_path / "sim.vcd")
    vcd_named_fst = shutil.copy(FIXTURES / "activity.vcd", tmp_path / "sim.fst")
    assert read_activity_file(fst_named_vcd, "tb/dut", "clk")[0].format == "fst"
    assert read_activity_file(vcd_named_fst, "tb/dut", "clk")[0].format == "vcd"


def test_fst_is_recognised_by_its_first_block():
    plain = (FIXTURES / "activity.fst").read_bytes()
    wrapped = (FIXTURES / "activity_wrapped.fst").read_bytes()
    assert is_fst(plain[:19]) and is_fst(wrapped[:19])
    assert not is_fst(b"")
    assert not is_fst(b"$date today $end\n")
    assert not is_fst(b"(SAIFILE (DURATION 16))")
    # A block of another type, and a wrapper that holds no gzip stream.
    assert not is_fst(b"\x01" + plain[1:19])
    assert not is_fst(wrapped[:17] + b"\x00\x00")


@needs_cargo
def test_digest_is_of_the_fst_file_itself(klt_wave, tmp_path):
    path = _fst_copy(tmp_path)
    source = load(tmp_path)
    assert source.activity.format == "fst"
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert source.content_hash == f"sha256:{digest}"


# -- files that are rejected ---------------------------------------------------#


def _truncated(data: bytes) -> bytes:
    return data[:400]


def _flipped(data: bytes) -> bytes:
    return data[:380] + bytes([data[380] ^ 0xFF]) + data[381:]


@needs_cargo
@pytest.mark.parametrize(
    ("damage", "scope", "match"),
    [
        (_truncated, "tb/dut", "'sim.fst': unfinished or truncated FST file"),
        (_flipped, "tb/dut", "'sim.fst': corrupt FST file"),
        (
            None,
            "tb/cpu",
            r"'sim.fst': scope 'tb/cpu' is not in the file "
            r"\(scopes: tb, tb/dut, tb/dut/u1, tb/idle\)",
        ),
        (
            None,
            "tb/idle",
            "'sim.fst': no signal under scope 'tb/idle' ever has a 0 or 1 value",
        ),
    ],
)
def test_bad_fst_is_an_error_that_names_the_file(
    klt_wave, tmp_path, damage, scope, match
):
    path = _fst_copy(tmp_path)
    if damage is not None:
        path.write_bytes(damage(path.read_bytes()))
    with pytest.raises(PostRouteStaError, match=match) as raised:
        load(tmp_path, scope=scope)
    assert str(raised.value).startswith("constraints.power_activity_file: ")


@needs_cargo
def test_bad_fst_is_exit_1_from_the_cli(klt_wave, tmp_path, monkeypatch, capsys):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, constraints=_propagated_constraints(**_field())
    )
    (tmp_path / "sim.fst").write_bytes(
        _truncated((FIXTURES / "activity.fst").read_bytes())
    )
    assert main(["sta", request_path, "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert "'sim.fst': unfinished or truncated FST file" in captured.err + captured.out


def test_fst_replaced_while_it_is_read_is_rejected(tmp_path, monkeypatch):
    """`klt-wave` opens the path itself, so a file swapped in after the
    digest was taken must not be reported under that digest."""
    _fst_copy(tmp_path)
    read_fst = _sta_activity_file.read_fst

    def replace_then_read(path, scope, clock):
        shutil.copy(FIXTURES / "activity_dumpoff.fst", tmp_path / "new.fst")
        (tmp_path / "new.fst").replace(path)
        return read_fst(path, scope, clock)

    monkeypatch.setattr(_sta_activity_file, "read_fst", replace_then_read)
    _script_converter(tmp_path, monkeypatch, _print_fixture("activity.vcd"))
    with pytest.raises(PostRouteStaError, match="'sim.fst': the file changed while"):
        load(tmp_path)


# -- the converter -------------------------------------------------------------#


def test_without_klt_wave_the_error_names_the_file_and_the_install(
    tmp_path, monkeypatch
):
    """A base install has no `klt-wave`. VCD and SAIF never ask for it."""
    monkeypatch.setattr(wave, "_loaded_from_checkout", lambda: False)
    monkeypatch.setattr(wave, "find_installed_binary", lambda *_args: None)
    _fst_copy(tmp_path)
    with pytest.raises(PostRouteStaError) as raised:
        load(tmp_path)
    message = str(raised.value)
    assert message.startswith(
        "constraints.power_activity_file: 'sim.fst': an FST file is read through "
        "the klt-wave binary: "
    )
    assert "pip install 'klayout-tools[wave]'" in message
    assert 'uvx --from "klayout-tools[wave]" klt sta ...' in message
    assert "cargo build --release" in message

    shutil.copy(FIXTURES / "activity.vcd", tmp_path / "sim.vcd")
    assert load(tmp_path, path="sim.vcd").activity.format == "vcd"
    saif = "(SAIFILE (TIMESCALE 1 ns) (DURATION 16) (INSTANCE tb (INSTANCE dut\n"
    saif += "(NET (clk (T0 8) (T1 8) (TC 16)) (n1 (T0 8) (T1 8) (TC 4))))))\n"
    _write(tmp_path / "sim.saif", saif)
    assert load(tmp_path, path="sim.saif").activity.format == "saif"


@posix_only
def test_converter_is_given_the_file_and_its_text_is_read_as_fst(tmp_path, monkeypatch):
    record = _script_converter(tmp_path, monkeypatch, _print_fixture("activity.vcd"))
    path = _fst_copy(tmp_path)
    source = load(tmp_path)
    assert record.read_text().split() == ["vcd", str(path), "--format", "json"]
    vcd, _ = read_activity_file(str(FIXTURES / "activity.vcd"), "tb/dut", "clk")
    assert source.activity.format == "fst"
    assert source.activity.signals == vcd.signals
    assert source.activity.clock_matches(10) is True


@posix_only
def test_klt_wave_without_the_vcd_mode_is_reported_as_too_old(tmp_path, monkeypatch):
    """What the 0.1.0 wheel answers: a usage error, exit 2."""
    body = "echo \"klt-wave: unknown mode 'vcd' (usage: ...)\" >&2\nexit 2"
    _script_converter(tmp_path, monkeypatch, body)
    _fst_copy(tmp_path)
    with pytest.raises(PostRouteStaError) as raised:
        load(tmp_path)
    message = str(raised.value)
    assert "'sim.fst': the klt-wave binary found is too old to convert" in message
    assert "klt-wave-native 0.1.1 or later" in message
    assert "pip install --upgrade 'klayout-tools[wave]'" in message


@posix_only
@pytest.mark.parametrize(
    ("body", "match"),
    [
        # Its own error, although the text it had written ends mid-header.
        (
            "printf '$timescale 1ps $end\\n$scope module tb'\n"
            'echo \'{"error": {"command": "wave vcd", "message": "bad block"}}\' >&2\n'
            "exit 1",
            "'sim.fst': bad block$",
        ),
        ("echo plain words >&2\nexit 1", "'sim.fst': plain words$"),
        ("kill -9 $$", "'sim.fst': klt-wave was stopped by signal 9"),
        # Text the VCD reader rejects, from a converter that reports success.
        ("echo '$timescale 1ps $end'", r"'sim.fst': no '\$enddefinitions'"),
    ],
)
def test_converter_failures_are_errors_that_name_the_file(
    tmp_path, monkeypatch, body, match
):
    _script_converter(tmp_path, monkeypatch, body)
    _fst_copy(tmp_path)
    with pytest.raises(PostRouteStaError, match=match):
        load(tmp_path)


def test_klt_wave_that_cannot_be_launched_is_an_error(tmp_path, monkeypatch):
    missing = str(tmp_path / "no-such-klt-wave")
    monkeypatch.setattr(wave, "_binary_path", lambda command="klt wave": missing)
    _fst_copy(tmp_path)
    with pytest.raises(PostRouteStaError, match="'sim.fst': .*could not launch klt-w"):
        load(tmp_path)


@posix_only
def test_reader_error_stops_a_converter_that_is_still_writing(tmp_path, monkeypatch):
    """The scope check fails at the end of the header; the converter would
    otherwise write value changes for ever."""
    body = (
        "echo '$timescale 1ps $end $scope module tb $end $upscope $end'\n"
        "echo '$enddefinitions $end'\n"
        "while echo '#1'; do :; done 2>/dev/null\n"
        "exit 0"
    )
    _script_converter(tmp_path, monkeypatch, body)
    _fst_copy(tmp_path)
    with pytest.raises(PostRouteStaError, match="scope 'tb/dut' is not in the file"):
        load(tmp_path)


# -- the report and --check ----------------------------------------------------#


def _stub_engine(monkeypatch) -> list[str]:
    scripts: list[str] = []

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="26Q3-771-gdeadbeef\n")
        scripts.append(Path(cmd[5]).read_text(encoding="utf-8"))
        Path(cmd[4]).write_text(json.dumps({"power__total": 2e-5}), encoding="utf-8")
        return fake_completed(stdout="KLT_STA_ACTIVITY_ANNOTATION 3 5 1\n")

    patch_openroad_run(monkeypatch, fake_run)
    return scripts


@posix_only
@pytest.mark.parametrize("setup", [_setup_success_env, _setup_verilog_success_env])
def test_run_sta_reports_the_fst_in_def_and_verilog_mode(tmp_path, monkeypatch, setup):
    constraints = _propagated_constraints(**_field())
    if setup is _setup_verilog_success_env:
        constraints.pop("propagated_clock", None)
    constraints["clock_period_ns"] = 10.0
    request_path = setup(tmp_path, monkeypatch, constraints=constraints)
    path = _fst_copy(tmp_path)
    _script_converter(tmp_path, monkeypatch, _print_fixture("activity.vcd"))
    scripts = _stub_engine(monkeypatch)

    report = run_sta(request_path)

    basis = report["power_basis"]
    assert basis["activity_source"] == "fst"
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert basis["activity_file"] == {
        "path": {"path": None, "scope": "external"},
        "content_hash": f"sha256:{digest}",
        "format": "fst",
        "dut_scope": "tb/dut",
        "file_clock_period_ns": 10.0,
        "clock_period_mismatch": False,
        "design_nets_annotated": 3,
        "design_nets_total": 5,
        "design_nets_clock": 1,
    }
    assert f"dict set klt_act u/n1 {{{3 / 99!r} {57 / 99!r}}}" in scripts[0]


@posix_only
def test_check_reports_a_changed_fst_as_drifted(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, constraints=_propagated_constraints(**_field())
    )
    _fst_copy(tmp_path)
    _script_converter(tmp_path, monkeypatch, _print_fixture("activity.vcd"))
    _stub_engine(monkeypatch)
    committed = _write(tmp_path / "report.json", json.dumps(run_sta(request_path)))
    assert check_sta_report(committed, request_path)["status"] == "match"

    _fst_copy(tmp_path, "activity_dumpoff.fst")
    result = check_sta_report(committed, request_path)
    assert result["status"] == "drifted"
    drifted = [c["field"] for c in result["checks"] if not c["match"]]
    assert drifted == ["power_basis.activity_file.content_hash"]
