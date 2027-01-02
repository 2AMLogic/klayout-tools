"""FST activity files ``klt sta`` rejects, and files that change while they are
read (issue #12585). What a good FST gives is in ``test_sta_activity_fst.py``.
"""

from __future__ import annotations

import gzip
import hashlib
import os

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
    # fst-reader checks some malformed indexes only in debug builds. Exercise
    # the same rejection path as the binary shipped in the wheel.
    return use_checkout_klt_wave(monkeypatch, release=True)


def _truncated(data: bytes) -> bytes:
    return data[:400]


def _flip(data: bytes, offset: int, mask: int) -> bytes:
    changed = bytearray(data)
    changed[offset] ^= mask
    return bytes(changed)


def _gzip_wrapped(data: bytes) -> bytes:
    """``data`` as ``vvp -fst-space`` writes it."""
    body = len(data).to_bytes(8, "big") + gzip.compress(data, mtime=0)
    return b"\xfe" + (len(body) + 8).to_bytes(8, "big") + body


@needs_cargo
def test_one_gzip_wrapper_preserves_the_blackout_window(klt_wave, tmp_path):
    data = (FIXTURES / "activity_dumpoff.fst").read_bytes()
    (tmp_path / "sim.fst").write_bytes(_gzip_wrapped(data))
    activity = load(tmp_path, scope="tb/dut").activity
    assert activity.duration_ns == 102
    assert activity.signals["d[0]"][0] == 5 / 102


@needs_cargo
def test_a_block_with_no_changes_still_counts_toward_duration(klt_wave, tmp_path):
    # The second block covers 8 to 20 ns. Remove the one edge at 10 ns
    # together with its stream, leaving the timestamps and one quiet handle.
    data = bytearray((FIXTURES / "activity_flush.fst").read_bytes())
    data[417] -= 2  # block length
    data[441] = 0  # uncompressed value data size
    data[450] = 2  # index run of one unchanged handle
    del data[448:450]
    (tmp_path / "sim.fst").write_bytes(data)
    activity = load(tmp_path, scope="tb").activity
    assert activity.duration_ns == 20
    assert activity.signals == {"d": (2 / 20, 3 / 20)}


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
        (
            "activity_dumpoff.fst",
            lambda data: _gzip_wrapped(_gzip_wrapped(data)),
            "nested gzip wrappers",
        ),
        (
            "activity_flush.fst",
            lambda data: _gzip_wrapped(_gzip_wrapped(data[:409] + data[486:])),
            "nested gzip wrappers",
        ),
        # The header ends at 33464 ps but the value-change block ends at 99000.
        (
            "activity.fst",
            lambda data: _flip(data, 22, 1),
            "corrupt FST value-change block",
        ),
        # An invalid flag in place of $dumpoff must not become $dumpon.
        (
            "activity_dumpoff.fst",
            lambda data: _gzip_wrapped(_flip(data, 613, 2)),
            "corrupt FST blackout block",
        ),
        # The second blackout delta puts $dumpon at 154536 ps, past 136000.
        (
            "activity_dumpoff.fst",
            lambda data: _flip(data, 620, 4),
            "corrupt FST blackout block",
        ),
        # `activity_flush.fst` has value-change blocks at 330 and 409.
        (
            "activity_flush.fst",
            lambda data: data[:409] + data[486:],
            "corrupt FST file: 1 value-change block(s) where its header counts 2",
        ),
        # Zero the length of either signal index. Both blocks declare one
        # handle and the other block still gives enough edges for a result.
        (
            "activity_flush.fst",
            lambda data: _flip(data, 381, 1),
            "corrupt FST value-change block: signal index handle count is 0",
        ),
        (
            "activity_flush.fst",
            lambda data: _flip(data, 458, 1),
            "corrupt FST value-change block: signal index handle count is 0",
        ),
        # The index now claims one unchanged handle but still has value data.
        (
            "activity_flush.fst",
            lambda data: _gzip_wrapped(_flip(data, 450, 1)),
            "corrupt FST value-change block: signal index disagrees",
        ),
        # The second block's steps are 8, 2 and 10 ns. With 6 for the 2 they
        # end at 24 ns, where nothing changes, past the block's 20.
        (
            "activity_flush.fst",
            lambda data: _flip(data, 460, 4),
            "corrupt FST value-change block: its time table runs from 8 to 24",
        ),
        (
            "activity_flush.fst",
            lambda data: _gzip_wrapped(_flip(data, 460, 4)),
            "corrupt FST value-change block: its time table runs from 8 to 24",
        ),
    ],
)
def test_damaged_fst_is_exit_1_naming_the_file_before_the_engine_runs(
    klt_wave, tmp_path, monkeypatch, capsys, fixture, damage, match
):
    scope = "tb" if fixture == "activity_flush.fst" else "tb/dut"
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints=_propagated_constraints(clock_period_ns=10, **_field(scope=scope)),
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
    """`klt-wave` is handed the bytes digested, so what the path holds by then
    is neither digested nor converted."""
    path = _fst_copy(tmp_path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    other = _fst_copy(tmp_path, "activity_dumpoff.fst", "new.fst")
    _before_conversion(monkeypatch, lambda: other.replace(path))
    source = load(tmp_path)
    assert source.content_hash == f"sha256:{digest}"
    assert source.activity.duration_ns == 99


def _during_format_detection(monkeypatch, action) -> None:
    """Run ``action`` once the first bytes are read and digested."""
    is_fst = _sta_activity_file.is_fst

    def act_then_identify(head):
        action()
        return is_fst(head)

    monkeypatch.setattr(_sta_activity_file, "is_fst", act_then_identify)


@needs_cargo
@pytest.mark.parametrize("moment", [_during_format_detection, _before_conversion])
def test_fst_swapped_for_one_of_its_size_and_mtime_keeps_digest_and_activity_paired(
    klt_wave, tmp_path, monkeypatch, moment
):
    """`cp -p` over the file leaves its inode, size and mtime as they were,
    so nothing but reading the bytes once ties the activity to the digest."""
    path = _fst_copy(tmp_path, "activity_flush.fst")
    first = path.read_bytes()
    # The same trace with the last edge at 14 ns instead of 10.
    second = first[:460] + b"\x06\x06" + first[462:]
    status = path.stat()

    def put(data: bytes) -> None:
        path.write_bytes(data)
        os.utime(path, ns=(status.st_atime_ns, status.st_mtime_ns))

    put(second)
    other = load(tmp_path, scope="tb")
    assert other.activity.signals == {"d": (3 / 20, 9 / 20)}

    put(first)
    moment(monkeypatch, lambda: put(second))
    source = load(tmp_path, scope="tb")
    assert path.read_bytes() == second
    assert source.content_hash == "sha256:" + hashlib.sha256(first).hexdigest()
    assert source.activity.signals == {"d": (3 / 20, 13 / 20)}


@posix_only
def test_fst_rewritten_during_format_detection_is_rejected(tmp_path, monkeypatch):
    """The format probe already buffered and hashed the original trace."""
    path = _fst_copy(tmp_path, "activity_dumpoff.fst")
    other = (FIXTURES / "activity.fst").read_bytes()
    _during_format_detection(monkeypatch, lambda: path.write_bytes(other))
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
