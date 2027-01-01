"""Exact SDF time-unit rewrite for the two producer exports (issue #8332).

``fixtures/sdf_time_unit/asap7_seq_opensta.sdf`` is real OpenSTA 3.1.0
``write_sdf -divider . -include_typ`` output (OpenROAD ``openroad/orfs``
image, public ASAP7 RVT TT Liberty, ``time_unit : "1ps"``) for
``asap7_seq_top.v``: async set/reset and plain flops, a latch, a scan flop,
a clock gate and an XOR, so it carries every construct OpenSTA writes --
``INTERCONNECT``, ``IOPATH`` with empty ``()`` members, ``COND``-wrapped
``IOPATH`` with parenthesized expressions, and ``SETUP``/``HOLD``/
``RECOVERY``/``REMOVAL``/``WIDTH`` checks with negative limits and
``COND``-wrapped ports.

The oracle below is independent of the module: a flat regex over value
lists, compared as :class:`~decimal.Decimal`.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path

import pytest

from klayout_tools import place_and_route_sta, post_route_sta
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from klayout_tools.sdf_time_unit import (
    SdfTimeUnitError,
    convert_sdf_file,
    convert_sdf_text,
    validate_unit,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_FIXTURE = Path(__file__).parent / "fixtures" / "sdf_time_unit"
_OPENSTA_SDF = (_FIXTURE / "asap7_seq_opensta.sdf").read_text(encoding="utf-8")
#: The fixture as both producers deliver it (issue #12499): OpenSTA's wall
#: clock replaced by the fixed date, every other byte the engine's.
_ENGINE_DATE = '(DATE "Mon Nov 30 22:49:40 2026")'
_DELIVERED_SDF = _OPENSTA_SDF.replace(_ENGINE_DATE, '(DATE "Thu Jan 01 00:00:00 1970")')
assert _OPENSTA_SDF.count(_ENGINE_DATE) == 1

_NUM = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
#: Every value list: ``(n)``, ``(n:n:n)`` with any member empty, or ``()``.
_VALUE_LIST = re.compile(
    rf"\((\s*(?:{_NUM})?\s*(?::\s*(?:{_NUM})?\s*:\s*(?:{_NUM})?\s*)?)\)"
)


def _values(text: str) -> list[Decimal | None]:
    out: list[Decimal | None] = []
    for body in _VALUE_LIST.findall(text):
        for member in body.split(":") if ":" in body else [body]:
            out.append(Decimal(member) if member.strip() else None)
    return out


def _skeleton(text: str) -> str:
    """The text with every value list and the TIMESCALE header blanked."""
    text = re.sub(r"\(TIMESCALE [^)]*\)", "(TIMESCALE)", text)
    return _VALUE_LIST.sub("()", text)


def _check_exact(original: str, converted: str, factor: Decimal) -> int:
    before, after = _values(original), _values(converted)
    assert len(before) == len(after)
    for old, new in zip(before, after, strict=True):
        assert (old is None) == (new is None)
        if old is not None:
            assert new == old * factor, (old, new)
    assert _skeleton(original) == _skeleton(converted)
    return sum(value is not None for value in before)


# --------------------------------------------------------------------------- #
# The rewrite itself
# --------------------------------------------------------------------------- #


def test_opensta_asap7_export_converts_exactly_to_ns():
    converted, original = convert_sdf_text(_OPENSTA_SDF, "1ns")

    assert original == "1ps"
    assert "(TIMESCALE 1ns)" in converted and "(TIMESCALE 1ps)" not in converted
    counted = _check_exact(_OPENSTA_SDF, converted, Decimal("0.001"))
    assert counted > 400
    # Header numbers, quoted strings and names keep their bytes.
    for header in (
        "VOLTAGE 0.700::0.700",
        'PROCESS "1.000::1.000"',
        "TEMPERATURE 25.000::25.000",
    ):
        assert header in converted
    # Spot checks: digits move, none are lost; negative limits keep their sign.
    assert (
        "(IOPATH CLK QN (0.044373:0.044373:0.044373) (0.044802:0.044802:0.044802))"
        in converted
    )
    assert (
        "(RECOVERY (posedge SETN) (posedge CLK) (-0.008427:-0.008427:-0.008427))"
        in converted
    )
    assert "(IOPATH SETN QN () (0.000000:0.000000:0.000000))" in converted
    gated = "(IOPATH CLK GCLK () (0.008243:0.008243:0.008243)))"
    assert f"(COND (ENA) | (~ENA & SE)\n     {gated}" in converted
    hold = "(COND adacond0 (posedge CLK)) (-0.000059:-0.000059:-0.000059))"
    assert f"(HOLD (COND adacond0 (negedge D)) {hold}" in converted


@pytest.mark.parametrize(("unit", "factor"), [("1ps", "1"), ("1us", "0.000001")])
def test_other_units_and_identity(unit, factor):
    converted, _ = convert_sdf_text(_OPENSTA_SDF, unit)
    assert f"(TIMESCALE {unit})" in converted
    _check_exact(_OPENSTA_SDF, converted, Decimal(factor))


def test_round_trip_restores_every_value():
    there, _ = convert_sdf_text(_OPENSTA_SDF, "1us")
    back, original = convert_sdf_text(there, "1ps")
    assert original == "1us"
    assert _values(back) == _values(_OPENSTA_SDF)
    assert _skeleton(back) == _skeleton(_OPENSTA_SDF)


def _sdf(body: str, timescale: str = "1ps") -> str:
    return f'(DELAYFILE (SDFVERSION "3.0") (TIMESCALE {timescale})\n{body}\n)\n'


def _cell(inner: str) -> str:
    return f'(CELL (CELLTYPE "c") (INSTANCE u[3])\n{inner}\n)'


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # Empty triplet members and an all-empty list.
        (
            "(DELAY (ABSOLUTE (IOPATH A Y (1::3) (::) ())))",
            "(IOPATH A Y (0.001::0.003) (::) ()))",
        ),
        # OpenSTA rounds each member after computing typ from unrounded values.
        # Rescaling preserves the typ written by OpenSTA.
        (
            "(TIMINGCHECK (SETUP (negedge D) (posedge CLK) (44.373:44.374:44.374)))",
            "(SETUP (negedge D) (posedge CLK) (0.044373:0.044374:0.044374)))",
        ),
        # A value list spelled like an edge keyword is still a value.
        ("(DELAY (ABSOLUTE (IOPATH A Y (10) (01))))", "(IOPATH A Y (0.010) (0.001)))"),
        # Edge port specs with bus indices and escaped identifiers.
        (
            "(DELAY (ABSOLUTE (IOPATH (posedge A[1]) \\y\\[2\\] (5:6:7))))",
            "(IOPATH (posedge A[1]) \\y\\[2\\] (0.005:0.006:0.007)))",
        ),
        # Pulse-limit pairs, RETAIN, INCREMENT and CONDELSE.
        (
            "(DELAY (INCREMENT (IOPATH A Y (RETAIN (2)) ((1:2:3) (4:5:6)))))",
            "(IOPATH A Y (RETAIN (0.002)) ((0.001:0.002:0.003) (0.004:0.005:0.006)))))",
        ),
        (
            "(DELAY (ABSOLUTE (CONDELSE (IOPATH A Y (7)))))",
            "(CONDELSE (IOPATH A Y (0.007)))))",
        ),
        # A quoted COND name and a numeric literal in the condition.
        (
            '(DELAY (ABSOLUTE (COND "n1" B==1\'b1 (IOPATH A Y (8)))))',
            '(COND "n1" B==1\'b1 (IOPATH A Y (0.008)))))',
        ),
        # PORT, DEVICE and exponent spellings.
        (
            "(DELAY (ABSOLUTE (PORT A (1e3)) (DEVICE (2.5E-1))))",
            "(PORT A (1)) (DEVICE (0.00025))))",
        ),
        # SETUPHOLD with signed limits, SCOND/CCOND, NOCHANGE, SKEW, PERIOD.
        (
            "(TIMINGCHECK (SETUPHOLD D (posedge CLK) (-3) (+4) (SCOND en) (CCOND en))"
            " (NOCHANGE (posedge E) (negedge D) (1) (2)) (SKEW A B (9))"
            " (PERIOD CLK (100)) (RECREM (posedge R) (posedge CLK) (1) (-1)))",
            "(TIMINGCHECK (SETUPHOLD D (posedge CLK) (-0.003) (0.004) (SCOND en)"
            " (CCOND en)) (NOCHANGE (posedge E) (negedge D) (0.001) (0.002))"
            " (SKEW A B (0.009)) (PERIOD CLK (0.100))"
            " (RECREM (posedge R) (posedge CLK) (0.001) (-0.001)))",
        ),
    ],
)
def test_constructs_convert(body, expected):
    converted, _ = convert_sdf_text(_sdf(_cell(body)), "1ns")
    assert expected in converted
    assert "(INSTANCE u[3])" in converted


def test_multiplier_and_precision_in_the_source_header():
    converted, original = convert_sdf_text(
        _sdf(_cell("(DELAY (ABSOLUTE (IOPATH A Y (4.5))))"), "10ps"), "1ns"
    )
    assert original == "10ps"
    assert "(IOPATH A Y (0.045))" in converted
    converted, original = convert_sdf_text(
        _sdf(_cell("(DELAY (ABSOLUTE (IOPATH A Y (4.5))))"), "1ns/1ps"), "1ps"
    )
    assert original == "1ns" and "(IOPATH A Y (4500))" in converted


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (
            _sdf(_cell("(DELAY (ABSOLUTE (PATHPULSE A Y (1))))")),
            "unsupported delay entry PATHPULSE",
        ),
        (
            _sdf(_cell("(DELAY (PATHPULSEPERCENT A Y (1)))")),
            "unsupported DELAY PATHPULSEPERCENT",
        ),
        (
            _sdf(_cell("(TIMINGENV (ARRIVAL A (1)))")),
            "unsupported CELL clause TIMINGENV",
        ),
        (_sdf(_cell("(LABEL (ABSOLUTE (t (1))))")), "unsupported CELL clause LABEL"),
        (
            _sdf(_cell("(TIMINGCHECK (FULLSKEW A B (1) (2)))")),
            "unsupported timing check FULLSKEW",
        ),
        (_sdf(_cell("(DELAY (ABSOLUTE (IOPATH A Y 5)))")), "bare number '5'"),
        (_sdf(_cell("(DELAY (ABSOLUTE (IOPATH A Y (x 1))))")), "unrecognized clause"),
        (
            _sdf(_cell("(DELAY (ABSOLUTE (COND A (PORT A (1)))))")),
            "unsupported delay entry COND",
        ),
        (_sdf(_cell("(DELAY (ABSOLUTE (IOPATH A Y (1e99))))")), "out of range"),
        (_sdf('(INCLUDE "x.sdf")'), "unsupported top-level clause INCLUDE"),
        (_sdf("", timescale="1.5ns"), "unreadable TIMESCALE"),
        ('(DELAYFILE (SDFVERSION "3.0"))', "no TIMESCALE header"),
        ("(DELAYFILE (TIMESCALE 1ps)", "unbalanced parentheses"),
        ("(CELL)", "does not start with (DELAYFILE"),
    ],
)
def test_unsupported_constructs_fail_closed(text, message):
    with pytest.raises(SdfTimeUnitError, match=re.escape(message)):
        convert_sdf_text(text, "1ns")


def test_failed_file_conversion_leaves_no_file(tmp_path):
    good = tmp_path / "good.sdf"
    good.write_text(_OPENSTA_SDF, encoding="utf-8")
    assert convert_sdf_file(str(good), "1ns") == "1ps"
    assert good.read_text(encoding="utf-8") == convert_sdf_text(_OPENSTA_SDF, "1ns")[0]
    bad = tmp_path / "bad.sdf"
    bad.write_text(_sdf(_cell("(TIMINGENV (ARRIVAL A (1)))")), encoding="utf-8")
    with pytest.raises(SdfTimeUnitError, match="no SDF was delivered"):
        convert_sdf_file(str(bad), "1ns")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["good.sdf"]


@pytest.mark.parametrize("value", ["1 ns", "10ps", "1fs", "ns", "1NS", 1, True, {}])
def test_validate_unit_rejects_other_values(value):
    with pytest.raises(
        ValueError, match=r"request\.sdf_time_unit must be one of 1ps, 1ns, 1us"
    ):
        validate_unit(value, "request.sdf", True, ValueError)


def test_validate_unit_requires_the_export():
    assert validate_unit(None, "request.sdf", False, ValueError) is None
    assert validate_unit("1us", "request.sdf", True, ValueError) == "1us"
    with pytest.raises(ValueError, match=r"sdf_time_unit requires request\.sdf: true"):
        validate_unit("1ns", "request.sdf", False, ValueError)


# --------------------------------------------------------------------------- #
# `klt sta` (`sdf_time_unit`), stubbed engine
# --------------------------------------------------------------------------- #


def _write_fixture_sdf_after(module, monkeypatch, text=_OPENSTA_SDF) -> None:
    """Let the stubbed session run, then put real OpenSTA output where its
    ``write_sdf`` line points, as the real engine would. ``text`` may be a
    callable of that path, for an engine whose output differs between files."""
    inner = module.run_openroad

    def run(script_path, *args, **kwargs):
        result = inner(script_path, *args, **kwargs)
        for line in Path(script_path).read_text(encoding="utf-8").splitlines():
            if line.startswith("write_sdf "):
                target = Path(line.split()[-1])
                written = text if isinstance(text, str) else text(str(target))
                target.write_text(written, encoding="utf-8")
        return result

    monkeypatch.setattr(module, "run_openroad", run)


def _sha256(path: Path) -> str:
    import hashlib

    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _sta_env(tmp_path, monkeypatch, sdf_text=_OPENSTA_SDF, **overrides):
    from test_post_route_sta import _setup_success_env, _stub_openroad_success

    (tmp_path / "top.spef").write_text("*D_NET clk 0.01\n*END\n", encoding="utf-8")
    request_path = _setup_success_env(
        tmp_path, monkeypatch, spef="top.spef", **overrides
    )
    _stub_openroad_success(monkeypatch, spef_check=(1, 1, 1, 1))
    _write_fixture_sdf_after(post_route_sta, monkeypatch, sdf_text)
    return request_path


def test_sta_sdf_time_unit_delivers_converted_file_and_reports_it(
    tmp_path, monkeypatch
):
    request_path = _sta_env(tmp_path, monkeypatch, sdf=True, sdf_time_unit="1ns")

    report = run_sta(request_path)

    sdf_file = tmp_path / ".klt" / "sta" / "top.tt_025C_1v80.sdf"
    delivered = sdf_file.read_text(encoding="utf-8")
    assert delivered == convert_sdf_text(_DELIVERED_SDF, "1ns")[0]
    assert report["sdf"] == {
        "path": None,
        "scope": "external",
        "content_hash": _sha256(sdf_file),
        "time_unit": "1ns",
        "converted_from": "1ps",
    }


def test_sta_without_unit_changes_only_the_engine_files_date(tmp_path, monkeypatch):
    request_path = _sta_env(tmp_path, monkeypatch, sdf=True)

    report = run_sta(request_path)

    sdf_file = tmp_path / ".klt" / "sta" / "top.tt_025C_1v80.sdf"
    assert sdf_file.read_text(encoding="utf-8") == _DELIVERED_SDF
    assert set(report["sdf"]) == {"path", "scope", "content_hash"}
    assert report["sdf"]["content_hash"] == _sha256(sdf_file)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"sdf_time_unit": "1ns"}, "request.sdf_time_unit requires request.sdf: true"),
        ({"sdf": False, "sdf_time_unit": "1ns"}, "requires request.sdf: true"),
        ({"sdf": True, "sdf_time_unit": "1 ns"}, "must be one of 1ps, 1ns, 1us"),
    ],
)
def test_sta_rejects_bad_unit_requests(tmp_path, monkeypatch, overrides, message):
    request_path = _sta_env(tmp_path, monkeypatch, **overrides)
    with pytest.raises(PostRouteStaError, match=re.escape(message)):
        run_sta(request_path)


def test_sta_unsupported_construct_is_an_error_with_no_file(tmp_path, monkeypatch):
    unsupported = _sdf(_cell("(TIMINGENV (ARRIVAL A (1)))"))
    request_path = _sta_env(
        tmp_path, monkeypatch, unsupported, sdf=True, sdf_time_unit="1ns"
    )
    with pytest.raises(
        PostRouteStaError, match="request.sdf_time_unit: cannot convert"
    ):
        run_sta(request_path)
    assert not list((tmp_path / ".klt" / "sta").glob("*.sdf"))


# --------------------------------------------------------------------------- #
# `klt place-and-route` (`post_route_sdf_time_unit`), stubbed engine
# --------------------------------------------------------------------------- #


def _par_env(tmp_path, monkeypatch, sdf_text=_OPENSTA_SDF, **overrides):
    from test_place_and_route import (
        _setup_success_env,
        _stub_merge_def_to_gds,
        _stub_openroad_success_with_post_route_spef,
        _stub_run_extract_for_post_route_spef,
    )

    request_path = _setup_success_env(
        tmp_path, monkeypatch, post_route_spef=True, **overrides
    )
    writes = True if overrides.get("post_route_sdf") else None
    _stub_openroad_success_with_post_route_spef(monkeypatch, writes_sdf=writes)
    _stub_merge_def_to_gds(monkeypatch)
    _stub_run_extract_for_post_route_spef(monkeypatch)
    _write_fixture_sdf_after(place_and_route_sta, monkeypatch, sdf_text)
    return request_path


def test_par_unit_delivers_converted_file_and_reports_it(tmp_path, monkeypatch):
    request_path = _par_env(
        tmp_path, monkeypatch, post_route_sdf=True, post_route_sdf_time_unit="1ns"
    )

    spef_sta = run_place_and_route(request_path)["spef_sta"]

    sdf_file = Path(spef_sta["sdf_path"])
    delivered = sdf_file.read_text(encoding="utf-8")
    assert delivered == convert_sdf_text(_DELIVERED_SDF, "1ns")[0]
    assert spef_sta["sdf_time_unit"] == "1ns"
    assert spef_sta["sdf_converted_from"] == "1ps"
    assert spef_sta["sdf_content_hash"] == _sha256(sdf_file)


def test_par_without_unit_adds_no_fields(tmp_path, monkeypatch):
    request_path = _par_env(tmp_path, monkeypatch, post_route_sdf=True)

    spef_sta = run_place_and_route(request_path)["spef_sta"]

    assert Path(spef_sta["sdf_path"]).read_text(encoding="utf-8") == _DELIVERED_SDF
    unit_keys = {"sdf_time_unit", "sdf_converted_from", "sdf_content_hash"}
    assert not unit_keys & set(spef_sta)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        (
            {"post_route_sdf_time_unit": "1ns"},
            "request.post_route_sdf_time_unit requires request.post_route_sdf: true",
        ),
        ({"post_route_sdf": True, "post_route_sdf_time_unit": "ps"}, "must be one of"),
    ],
)
def test_par_rejects_bad_unit_requests(tmp_path, monkeypatch, overrides, message):
    request_path = _par_env(tmp_path, monkeypatch, **overrides)
    with pytest.raises(PlaceAndRouteError, match=re.escape(message)):
        run_place_and_route(request_path)


def test_par_unit_key_is_a_known_request_key(tmp_path, monkeypatch):
    request_path = _par_env(tmp_path, monkeypatch, post_route_sdf=True)
    request = json.loads(Path(request_path).read_text(encoding="utf-8"))
    request["post_route_sdf_time_units"] = "1ns"  # misspelt: still rejected
    Path(request_path).write_text(json.dumps(request), encoding="utf-8")
    with pytest.raises(PlaceAndRouteError, match="post_route_sdf_time_units"):
        run_place_and_route(request_path)
