"""Macro input digests in ``klt sta`` reports (issue #11038).

``macros[].lef_content_hash`` and the per-corner ``macro_liberties`` list pin
the macro LEF and each macro liberty a session read by ``sha256:`` digest.
Before them a report named both by path only, so two runs whose macro
liberty differed only in its bytes had identical provenance. The tests import
the shared request/stub helpers from ``tests.test_post_route_sta`` and live
in their own module so neither source test file grows past its per-file size
ceiling. ``--check`` / ``--rerun`` coverage is in
``tests/test_sta_check_rerun_macros.py``.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from klayout_tools import _sta_macro_inputs, post_route_sta
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_macro_lef_binding import LEF as _VENDOR_LEF
from test_post_route_sta import (
    _EXTERNAL,
    _MACRO_LEF,
    _MACRO_LIB,
    _checkout,
    _setup_multi_corner_env,
    _setup_success_env,
    _setup_verilog_success_env,
    _sha256_of,
    _spef_text,
    _sta_script_text,
    _stub_openroad_matrix,
    _stub_openroad_multi_corner,
    _stub_openroad_success,
    _write,
    _write_macro_files,
)
from test_post_route_sta_spef_hash import (
    _chmod,
    _rewrite_identical_bytes,
    _touch,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

TT, SS = "tt_025C_1v80", "ss_100C_1v60"
TT_LIB, SS_LIB, ANY_LIB = "sram_tt.lib", "sram_ss.lib", "sram_any.lib"


def _sram(lib: dict[str, str] | None = None) -> dict:
    macro: dict = {"lef": "sram_8x8.lef"}
    if lib is not None:
        macro["lib"] = lib
    return macro


MACRO = _sram({TT: TT_LIB, SS: SS_LIB, "default": ANY_LIB})


def _write_macro_views(flows: Path) -> None:
    """The macro LEF plus three byte-distinct liberties under distinct names."""
    _write_macro_files(flows)
    for name in (TT_LIB, SS_LIB, ANY_LIB):
        _write(flows / name, f"{_MACRO_LIB}/* {name} */\n")


def _record(flows: Path, cell: str, key: str, name: str) -> dict:
    return {
        "cell": cell,
        "lib_key": key,
        "path": _EXTERNAL,
        "content_hash": _sha256_of(flows / name),
    }


def _rewrite(path: Path, area: str) -> None:
    """Edit only a liberty's bytes: same path, same name, other timing data."""
    path.write_text(_MACRO_LIB.replace("400.0", area), encoding="utf-8")


# --------------------------------------------------------------------------- #
# What a report names
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "setup", [_setup_success_env, _setup_verilog_success_env], ids=["def", "verilog"]
)
def test_macro_liberty_digest_identifies_bytes_at_the_same_path(
    tmp_path, monkeypatch, setup
):
    """The motivating case: a flow edits its macro liberty copy between two
    runs. Path, request and every other reported field agree; only the digest
    moves."""
    _write_macro_views(tmp_path)
    request = setup(tmp_path, monkeypatch, macros=[_sram({TT: TT_LIB})])
    _stub_openroad_success(monkeypatch)

    first = run_sta(request)
    expected = [_record(tmp_path, "sram_8x8", TT, TT_LIB)]
    _rewrite(tmp_path / TT_LIB, "410.0")
    second = run_sta(request)

    assert first["macro_liberties"] == expected
    (second_record,) = second["macro_liberties"]
    for report in (first, second):  # run-scoped, never evidence
        del report["macro_liberties"], report["engine_log"]
    assert first == second
    assert second_record == {
        **expected[0],
        "content_hash": _sha256_of(tmp_path / TT_LIB),
    }
    assert second_record["content_hash"] != expected[0]["content_hash"]


def test_each_corner_reports_the_liberty_it_selected(tmp_path, monkeypatch):
    _write_macro_views(tmp_path)
    request = _setup_multi_corner_env(tmp_path, monkeypatch, macros=[MACRO])
    _stub_openroad_multi_corner(monkeypatch)

    report = run_sta(request)

    tt, ss = report["corners"]
    assert tt["macro_liberties"] == [_record(tmp_path, "sram_8x8", TT, TT_LIB)]
    assert ss["macro_liberties"] == [_record(tmp_path, "sram_8x8", SS, SS_LIB)]
    # Which liberty each corner's session really read, per its own script.
    assert TT_LIB in _sta_script_text(tmp_path, f"sta_top__{TT}.tcl")
    assert SS_LIB in _sta_script_text(tmp_path, f"sta_top__{SS}.tcl")
    # Per corner, so never hoisted -- and nobody read the `default` entry.
    assert "macro_liberties" not in report
    assert ANY_LIB not in json.dumps(report["corners"])


def test_default_key_is_named_where_no_exact_corner_entry_exists(tmp_path, monkeypatch):
    _write_macro_views(tmp_path)
    macro = _sram({TT: TT_LIB, "default": ANY_LIB})
    request = _setup_multi_corner_env(tmp_path, monkeypatch, macros=[macro])
    _stub_openroad_multi_corner(monkeypatch)

    tt, ss = (entry["macro_liberties"] for entry in run_sta(request)["corners"])

    assert tt == [_record(tmp_path, "sram_8x8", TT, TT_LIB)]
    assert ss == [_record(tmp_path, "sram_8x8", "default", ANY_LIB)]


def test_matrix_reports_macro_liberties_in_every_cell(tmp_path, monkeypatch):
    _write_macro_views(tmp_path)
    spef = {"min": "min.spef", "max": "max.spef"}
    request = _setup_multi_corner_env(tmp_path, monkeypatch, spef=spef, macros=[MACRO])
    for name in spef.values():
        _write(tmp_path / name, _spef_text())
    _stub_openroad_matrix(monkeypatch)

    corners = run_sta(request)["corners"]

    assert [(c["corner"], c["interconnect_corner"]) for c in corners] == [
        (TT, "min"),
        (TT, "max"),
        (SS, "min"),
        (SS, "max"),
    ]
    by_corner = {TT: TT_LIB, SS: SS_LIB}
    for entry in corners:
        assert entry["macro_liberties"] == [
            _record(tmp_path, "sram_8x8", entry["corner"], by_corner[entry["corner"]])
        ]


def test_records_follow_request_order_and_skip_macros_without_a_lib(
    tmp_path, monkeypatch
):
    _write_macro_views(tmp_path)
    _write(tmp_path / "ram.lef", _MACRO_LEF.replace("sram_8x8", "ram_16x32"))
    _write(tmp_path / "rom.lef", _MACRO_LEF.replace("sram_8x8", "rom_16x32"))
    request = _setup_multi_corner_env(
        tmp_path,
        monkeypatch,
        macros=[
            MACRO,
            {"lef": "ram.lef"},
            {"lef": "rom.lef", "lib": {"default": ANY_LIB}},
        ],
    )
    _stub_openroad_multi_corner(monkeypatch)

    report = run_sta(request)

    assert [entry["cell"] for entry in report["macros"]] == [
        "sram_8x8",
        "ram_16x32",
        "rom_16x32",
    ]
    by_corner = {entry["corner"]: entry for entry in report["corners"]}
    for corner, key, name in ((TT, TT, TT_LIB), (SS, SS, SS_LIB)):
        assert by_corner[corner]["macro_liberties"] == [
            _record(tmp_path, "sram_8x8", key, name),
            _record(tmp_path, "rom_16x32", "default", ANY_LIB),
        ]
    # A LEF-only macro is still a declared LEF: its digest is reported.
    assert [m["lef_content_hash"] for m in report["macros"]] == [
        _sha256_of(tmp_path / name) for name in ("sram_8x8.lef", "ram.lef", "rom.lef")
    ]


def test_lef_digest_is_of_the_source_lef_when_a_derived_lef_is_bound(
    tmp_path, monkeypatch
):
    source = tmp_path / "vendor.lef"
    source.write_bytes(_VENDOR_LEF)
    request = _setup_verilog_success_env(
        tmp_path, monkeypatch, macros=[{"lef": "vendor.lef", "cell": "bank"}]
    )
    _stub_openroad_success(monkeypatch)

    report = run_sta(request)

    (binding,) = report["provenance"]["derived_macro_lefs"]
    derived = tmp_path / ".klt" / "sta" / binding["filename"]
    assert derived.read_bytes() != _VENDOR_LEF
    assert binding["content_hash"] == _sha256_of(derived)
    assert report["macros"][0]["lef"] == str(source)
    assert report["macros"][0]["lef_content_hash"] == _sha256_of(source)
    assert report["macros"][0]["lef_content_hash"] != binding["content_hash"]


def test_no_digest_is_invented_for_an_unread_view(tmp_path, monkeypatch):
    """A LEF-only macro has no liberty to pin; a black box has neither, and
    the stub LEF the run writes for it is not an input."""
    _write_macro_files(tmp_path)
    request = _setup_verilog_success_env(
        tmp_path, monkeypatch, macros=[{"lef": "sram_8x8.lef"}, {"cell": "mystery"}]
    )
    _stub_openroad_success(monkeypatch)

    report = run_sta(request)

    assert report["macro_liberties"] == []
    lef_only, blackbox = report["macros"]
    assert lef_only["lef_content_hash"] == _sha256_of(tmp_path / "sram_8x8.lef")
    assert blackbox["lef_content_hash"] is None
    (stub,) = (tmp_path / ".klt" / "sta").glob("blackbox_*.lef")
    assert _sha256_of(stub) not in json.dumps(report)


def test_request_without_macros_keeps_its_shape(tmp_path, monkeypatch):
    request = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)

    report = run_sta(request)

    assert report["macros"] == report["macro_liberties"] == []


def test_liberty_path_is_a_report_envelope(tmp_path, monkeypatch):
    root, flows = _checkout(tmp_path)
    _write_macro_views(flows)
    request = _setup_success_env(flows, monkeypatch, macros=[_sram({TT: TT_LIB})])
    _stub_openroad_success(monkeypatch)

    (record,) = run_sta(request)["macro_liberties"]

    assert record["path"] == {"path": f"flows/{TT_LIB}", "scope": "repo"}
    assert str(root) not in json.dumps(record)


# --------------------------------------------------------------------------- #
# The digest is of bytes the engine read
# --------------------------------------------------------------------------- #


def _after_first_session(monkeypatch, mutate) -> list[str]:
    """Run the real engine stub, then ``mutate`` once the first corner is
    done. Returns the session scripts, in order."""
    sessions: list[str] = []
    run_engine = post_route_sta.run_openroad

    def engine(script, metrics, **kwargs):
        result = run_engine(script, metrics, **kwargs)
        sessions.append(script)
        if len(sessions) == 1:
            mutate()
        return result

    monkeypatch.setattr(post_route_sta, "run_openroad", engine)
    return sessions


@pytest.mark.parametrize(
    ("target", "label"),
    [
        (TT_LIB, f"request.macros[0].lib['{TT}']"),
        ("sram_8x8.lef", "request.macros[0].lef"),
    ],
    ids=["liberty", "lef"],
)
def test_macro_input_replaced_between_corners_rejects_the_run(
    tmp_path, monkeypatch, target, label
):
    """A file edited after its digest was taken cannot be reported: a later
    corner may have read the other bytes."""
    _write_macro_views(tmp_path)
    request = _setup_multi_corner_env(tmp_path, monkeypatch, macros=[MACRO])
    _stub_openroad_multi_corner(monkeypatch)
    edited = tmp_path / "edited"
    edited.write_text(_MACRO_LIB.replace("sram_8x8", "edited"), encoding="utf-8")
    sessions = _after_first_session(
        monkeypatch, lambda: edited.replace(tmp_path / target)
    )

    with pytest.raises(PostRouteStaError, match="changed during STA") as error:
        run_sta(request)

    assert f"macro input '{label}'" in str(error.value)
    assert str(tmp_path) not in str(error.value)
    assert len(sessions) == 2  # the re-check follows the last corner


@pytest.mark.parametrize(
    "mutate",
    [_touch, _chmod, _rewrite_identical_bytes],
    ids=["utime", "chmod", "identical-rewrite"],
)
def test_metadata_only_change_between_corners_keeps_the_run(
    tmp_path, monkeypatch, mutate
):
    _write_macro_views(tmp_path)
    request = _setup_multi_corner_env(tmp_path, monkeypatch, macros=[MACRO])
    _stub_openroad_multi_corner(monkeypatch)
    target = tmp_path / TT_LIB
    moved = []

    def touch_and_note():
        before = _sta_macro_inputs._file_state(str(target))
        mutate(target)
        # Guard against a vacuous pass: the stat tuple must really move.
        moved.append(_sta_macro_inputs._file_state(str(target)) != before)

    _after_first_session(monkeypatch, touch_and_note)
    report = run_sta(request)

    assert moved == [True]
    tt, ss = report["corners"]
    assert tt["macro_liberties"] == [_record(tmp_path, "sram_8x8", TT, TT_LIB)]
    assert ss["macro_liberties"] == [_record(tmp_path, "sram_8x8", SS, SS_LIB)]


def test_failed_run_keeps_its_engine_error(tmp_path, monkeypatch):
    """The re-check never replaces the engine's own diagnosis."""
    _write_macro_views(tmp_path)
    request = _setup_success_env(tmp_path, monkeypatch, macros=[_sram({TT: TT_LIB})])
    _stub_openroad_success(monkeypatch)
    run_engine = post_route_sta.run_openroad

    def fail_after_edit(script, metrics, **kwargs):
        result = run_engine(script, metrics, **kwargs)
        _rewrite(tmp_path / TT_LIB, "1.0")
        return dataclasses.replace(
            result, returncode=1, stdout="[ERROR ORD-0001] engine failed\n"
        )

    monkeypatch.setattr(post_route_sta, "run_openroad", fail_after_edit)

    with pytest.raises(PostRouteStaError, match="ORD-0001") as error:
        run_sta(request)
    assert "changed during STA" not in str(error.value)


def test_unreadable_macro_input_is_a_request_error_naming_the_field(
    tmp_path, monkeypatch
):
    _write_macro_views(tmp_path)
    request = _setup_success_env(tmp_path, monkeypatch, macros=[MACRO])
    _stub_openroad_success(monkeypatch)

    def unreadable(path):
        raise PermissionError(13, "permission denied", path)

    monkeypatch.setattr(_sta_macro_inputs, "content_hash_required", unreadable)
    with pytest.raises(PostRouteStaError, match="could not read macro input") as error:
        run_sta(request)
    assert "'request.macros[0].lef': permission denied" in str(error.value)
    assert str(tmp_path) not in str(error.value)


def test_unreadable_recheck_is_a_request_error_naming_the_field(tmp_path, monkeypatch):
    _write_macro_views(tmp_path)
    request = _setup_success_env(tmp_path, monkeypatch, macros=[_sram({TT: TT_LIB})])
    _stub_openroad_success(monkeypatch)
    real_hash = _sta_macro_inputs.content_hash_required
    pinned: list[str] = []

    def hash_until_pinned(path):
        if len(pinned) == 2:  # the LEF and the liberty; a re-read is refused
            raise PermissionError(13, "permission denied", path)
        pinned.append(path)
        return real_hash(path)

    monkeypatch.setattr(_sta_macro_inputs, "content_hash_required", hash_until_pinned)
    _after_first_session(monkeypatch, lambda: _touch(tmp_path / TT_LIB))

    with pytest.raises(
        PostRouteStaError, match="could not recheck macro input"
    ) as error:
        run_sta(request)
    assert f"'request.macros[0].lib['{TT}']': permission denied" in str(error.value)
    assert str(tmp_path) not in str(error.value)


# --------------------------------------------------------------------------- #
# The ledger itself
# --------------------------------------------------------------------------- #


def test_ledger_hashes_each_file_once_and_keeps_its_first_label(tmp_path, monkeypatch):
    (tmp_path / "a.lib").write_text("library (a) {}\n", encoding="utf-8")
    (tmp_path / "b.lib").write_text("library (b) {}\n", encoding="utf-8")
    real_hash = _sta_macro_inputs.content_hash_required
    hashed: list[str] = []

    def counted(path):
        hashed.append(path)
        return real_hash(path)

    monkeypatch.setattr(_sta_macro_inputs, "content_hash_required", counted)
    digests = _sta_macro_inputs.MacroInputDigests()
    a, b = (str(tmp_path / name) for name in ("a.lib", "b.lib"))
    first = digests.digest(a, "request.macros[0].lib['default']")
    assert digests.digest(a, "request.macros[1].lef") == first
    assert digests.digest(b, "request.macros[2].lef") == _sha256_of(tmp_path / "b.lib")
    assert hashed == [a, b]

    (tmp_path / "edited").write_text("library (edited) {}\n", encoding="utf-8")
    (tmp_path / "edited").replace(tmp_path / "a.lib")
    with pytest.raises(
        PostRouteStaError, match=r"request\.macros\[0\]\.lib\['default'\]"
    ):
        with digests.stable():
            pass
