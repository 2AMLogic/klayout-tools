"""FST activity files ``klt sta`` rejects, and files that change while they are
read (issue #12585). What a good FST gives is in ``test_sta_activity_fst.py``.
"""

from __future__ import annotations

import hashlib

import pytest

from klayout_tools import _sta_activity_file
from klayout_tools.cli import main
from klayout_tools.post_route_sta import PostRouteStaError
from test_post_route_sta import _propagated_constraints, _setup_success_env
from test_sta_activity_fst import (
    FIXTURES,
    _field,
    _fst_copy,
    _print_fixture,
    _script_converter,
    _stub_engine,
    load,
    needs_cargo,
    posix_only,
    use_checkout_klt_wave,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.fixture
def klt_wave(monkeypatch) -> str:
    return use_checkout_klt_wave(monkeypatch)


def _truncated(data: bytes) -> bytes:
    return data[:400]


def _flip(data: bytes, offset: int, mask: int) -> bytes:
    changed = bytearray(data)
    changed[offset] ^= mask
    return bytes(changed)


@needs_cargo
@pytest.mark.parametrize(
    ("fixture", "damage", "match"),
    [
        ("activity.fst", lambda data: data[:-1], "unfinished or truncated"),
        ("activity.fst", lambda data: data[:-8], "unfinished or truncated"),
        ("activity_wrapped.fst", lambda data: data[:-1], "unfinished or truncated"),
        ("activity_wrapped.fst", lambda data: data[:-8], "unfinished or truncated"),
        (
            "activity_wrapped.fst",
            lambda data: _flip(data, -8, 1),
            "corrupt gzip-wrapped FST file: gzip checksum mismatch",
        ),
        # The header ends at 33464 ps but the value-change block ends at 99000.
        (
            "activity.fst",
            lambda data: _flip(data, 22, 1),
            "corrupt FST value-change block",
        ),
        # The second blackout delta puts $dumpon at 154536 ps, past 136000.
        (
            "activity_dumpoff.fst",
            lambda data: _flip(data, 620, 4),
            "corrupt FST blackout block",
        ),
    ],
)
def test_damaged_fst_is_exit_1_naming_the_file_before_the_engine_runs(
    klt_wave, tmp_path, monkeypatch, capsys, fixture, damage, match
):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, constraints=_propagated_constraints(**_field())
    )
    (tmp_path / "sim.fst").write_bytes(damage((FIXTURES / fixture).read_bytes()))
    scripts = _stub_engine(monkeypatch)
    assert main(["sta", request_path, "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert f"'sim.fst': {match}" in captured.err + captured.out
    assert not scripts


@needs_cargo
@pytest.mark.parametrize(
    ("damage", "scope", "match"),
    [
        (_truncated, "tb/dut", "'sim.fst': unfinished or truncated FST file"),
        (lambda data: _flip(data, 380, 0xFF), "tb/dut", "'sim.fst': corrupt FST file"),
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


def _before_conversion(monkeypatch, action) -> None:
    """Run ``action`` once the digest is taken and before the conversion."""
    read_fst = _sta_activity_file.read_fst

    def act_then_read(trace, scope, clock):
        action()
        return read_fst(trace, scope, clock)

    monkeypatch.setattr(_sta_activity_file, "read_fst", act_then_read)


@needs_cargo
def test_path_replaced_while_the_fst_is_read_does_not_matter(
    klt_wave, tmp_path, monkeypatch
):
    """`klt-wave` is handed the open file, so what the path holds by then is
    neither digested nor converted."""
    path = _fst_copy(tmp_path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    other = _fst_copy(tmp_path, "activity_dumpoff.fst", "new.fst")
    _before_conversion(monkeypatch, lambda: other.replace(path))
    source = load(tmp_path)
    assert source.content_hash == f"sha256:{digest}"
    assert source.activity.duration_ns == 99


@posix_only
def test_fst_rewritten_during_format_detection_is_rejected(tmp_path, monkeypatch):
    """The format probe already buffered and hashed the original trace."""
    path = _fst_copy(tmp_path, "activity_dumpoff.fst")
    other = (FIXTURES / "activity.fst").read_bytes()
    is_fst = _sta_activity_file.is_fst

    def rewrite_then_identify(head):
        path.write_bytes(other)
        return is_fst(head)

    monkeypatch.setattr(_sta_activity_file, "is_fst", rewrite_then_identify)
    _script_converter(tmp_path, monkeypatch, _print_fixture("activity.vcd"))
    with pytest.raises(PostRouteStaError, match="'sim.fst': the file changed while"):
        load(tmp_path)


@posix_only
def test_fst_rewritten_while_it_is_read_is_rejected(tmp_path, monkeypatch):
    """A file modified in place after the digest was taken must not be
    reported under that digest."""
    path = _fst_copy(tmp_path)
    other = (FIXTURES / "activity_dumpoff.fst").read_bytes()
    _before_conversion(monkeypatch, lambda: path.write_bytes(other))
    _script_converter(tmp_path, monkeypatch, _print_fixture("activity.vcd"))
    with pytest.raises(PostRouteStaError, match="'sim.fst': the file changed while"):
        load(tmp_path)
