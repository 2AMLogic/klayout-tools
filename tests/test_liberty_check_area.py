"""`klt liberty check --lef --check-area` (issue #11723): a Liberty cell's
`area` against its LEF `MACRO`'s `SIZE`.

The checks run against hand-written Liberty and LEF text -- no PDK, no
design, no OpenROAD -- and the ``offline`` fixture makes that a property of
the test rather than an accident of the host. The pin comparison that
``--lef`` makes on its own is covered by ``test_liberty_check_cli.py``; what
matters here is that it is *unchanged* unless the caller opts in, since a
stock PDK library can disagree with its own LEF.
"""

from __future__ import annotations

import json

import pytest

from helpers.liberty_check_fixtures import check, go_offline, library, write
from klayout_tools.liberty_check import (
    DEFAULT_AREA_TOLERANCE,
    LibertyCheckError,
    check_liberty,
)

_BUS_BITS = [f"D[{bit}]" for bit in range(8)]
_PINS = ["A", "Y", "VPWR", "VGND", *_BUS_BITS]


@pytest.fixture
def offline(monkeypatch, tmp_path):
    go_offline(monkeypatch, tmp_path)


def _lef(
    pins: list[str], macro: str = "inv", size: tuple[str, str] | None = None
) -> str:
    body = "".join(
        f"  PIN {name}\n    DIRECTION INPUT ;\n    USE SIGNAL ;\n  END {name}\n"
        for name in pins
    )
    size_line = f"  SIZE {size[0]} BY {size[1]} ;\n" if size else ""
    return f"MACRO {macro}\n  CLASS CORE ;\n{size_line}{body}END {macro}\n"


def _size_lef(tmp_path, size: tuple[str, str] | None = ("1.38", "2.72")):
    """A LEF naming ``inv`` with every pin the fixture library gives it, so
    the pin comparison is clean and only the area can find anything."""
    return write(tmp_path, "inv.lef", _lef(_PINS, size=size))


def _library_with_area(area: str | None) -> str:
    """The fixture library with its ``inv`` cell's ``area`` replaced
    (``None`` removes the attribute)."""
    line = "    area : 1.0;\n"
    text = library("inv")
    assert line in text
    return text.replace(line, "" if area is None else f"    area : {area};\n")


def _run(
    capsys, tmp_path, area: str | None = "1.0", *options: str, size=("1.38", "2.72")
):
    lib = write(tmp_path, "inv.lib", _library_with_area(area))
    lef = _size_lef(tmp_path, size)
    code, out, err = check(
        capsys,
        str(lib),
        "--lef",
        str(lef),
        "--check-area",
        *options,
        "--format",
        "json",
    )
    return code, json.loads(out) if out else None, err, lib, lef


def test_check_area_passes_when_the_liberty_area_is_the_lef_size(
    tmp_path, capsys, offline
):
    """1 um^2 against ``SIZE 1 BY 1``: no finding, the default tolerance is
    stated in the report, and the comparison is recorded on the cell."""
    lib = write(tmp_path, "inv.lib", library("inv"))
    lef = _size_lef(tmp_path, size=("1", "1"))
    code, out, err = check(
        capsys, str(lib), "--lef", str(lef), "--check-area", "--format", "json"
    )
    assert (code, err) == (0, "")
    report = json.loads(out)
    assert report["area_tolerance"] == DEFAULT_AREA_TOLERANCE == 0.01
    assert report["findings"] == []
    [cell] = report["files"][0]["cells"]
    assert cell["lef"] == {
        "macro": "inv",
        "liberty_only": [],
        "lef_only": [],
        "area": {"liberty": 1.0, "lef": 1.0},
    }
    code, out, _ = check(capsys, str(lib), "--lef", str(lef), "--check-area")
    assert (code, out) == (0, "1 file(s) checked: pass\n")


def test_check_area_reports_a_mismatch_naming_the_cell_and_both_values(
    tmp_path, capsys, offline
):
    """``area : 1.0`` against ``SIZE 1.38 BY 2.72`` (= 3.7536 um^2): one
    finding, exit 1, the cell and both values in its text and its fields."""
    code, report, _, lib, lef = _run(capsys, tmp_path)
    assert code == 1
    assert (report["status"], report["finding_count"]) == ("fail", 1)
    [finding] = report["findings"]
    assert finding["code"] == "lef_area_mismatch"
    assert (finding["cell"], finding["pin"], finding["group"]) == (
        "inv",
        None,
        "library(inv)/cell(inv)",
    )
    assert (finding["path"], finding["lef"]) == (str(lib), str(lef))
    assert finding["liberty_area"] == 1.0
    assert finding["lef_area"] == pytest.approx(3.7536)
    assert finding["message"] == (
        "library(inv)/cell(inv): area 1.0 differs from LEF MACRO 'inv' "
        "SIZE 1.38 x 2.72 = 3.7536 um^2 by -73.36% (tolerance 1.00%)"
    )
    assert report["files"][0]["cells"][0]["lef"]["area"] == {
        "liberty": 1.0,
        "lef": pytest.approx(3.7536),
    }
    code, out, _ = check(capsys, str(lib), "--lef", str(lef), "--check-area")
    assert (code, len(out.splitlines())) == (1, 2)
    assert "lef_area_mismatch  " in out
    assert "library(inv)/cell(inv): area 1.0 differs from LEF MACRO 'inv'" in out
    assert "3.7536 um^2 by -73.36% (tolerance 1.00%)" in out


def test_text_report_distinguishes_areas_at_tight_tolerance(tmp_path, capsys, offline):
    lib = write(tmp_path, "inv.lib", _library_with_area("3.753601"))
    lef = _size_lef(tmp_path)
    code, out, err = check(
        capsys, str(lib), "--lef", str(lef), "--check-area", "--area-tolerance", "0"
    )
    assert (code, err) == (1, "")
    assert "area 3.753601 differs from LEF MACRO 'inv' SIZE 1.38 x 2.72 = 3.7536" in out
    assert "by +0.0000266% (tolerance 0.00%)" in out


@pytest.mark.parametrize(
    ("tolerance", "expected"),
    [(None, 0), ("0.001", 0), ("0.0005", 1)],
    ids=["default-1%", "0.1%", "0.05%"],
)
def test_check_area_tolerance_is_a_fraction_of_the_lef_area(
    tmp_path, capsys, offline, tolerance, expected
):
    """``3.75`` is 0.096% below 3.7536: within the default 1% and a stated
    0.1%, beyond a stated 0.05%. The report echoes the tolerance it used."""
    options = () if tolerance is None else ("--area-tolerance", tolerance)
    code, report, _, _, _ = _run(capsys, tmp_path, "3.75", *options)
    assert code == expected
    assert report["area_tolerance"] == float(tolerance or 0.01)
    assert len(report["findings"]) == expected
    if expected:
        assert "(tolerance 0.05%)" in report["findings"][0]["message"]


@pytest.mark.parametrize(
    ("size", "area", "tolerance", "expected"),
    [
        (("1", "1"), "0.99", "0.01", 0),
        (("1", "1"), "1.01", "0.01", 0),
        (("1", "1"), "0.9899999999999999", "0.01", 1),
        (("1", "1"), "1.0100000000000002", "0.01", 1),
        (("1", "1"), "1.0100000000000001", "0.01", 1),
        (("0.1", "0.1"), "0.01", "0", 0),
        (("0.1", "0.1"), "0.010000000000000002", "0", 1),
        (("1e-400", "1e400"), "1", "0", 0),
        (("1.23456789", "1.23456789"), "1.5241578750190521", "0", 0),
        (
            ("1.234567890123456789", "1.234567890123456789"),
            "1.524157875323883675019051998750190521",
            "0",
            0,
        ),
    ],
)
def test_area_tolerance_includes_the_decimal_boundary(
    tmp_path, capsys, offline, size, area, tolerance, expected
):
    code, report, err, _, _ = _run(
        capsys, tmp_path, area, "--area-tolerance", tolerance, size=size
    )
    assert (code, err) == (expected, "")
    assert report["finding_count"] == expected


@pytest.mark.parametrize(
    "declared",
    [None, '"abc"', "1__2", "NaN", "sNaN", "1e999"],
    ids=["absent", "text", "malformed-number", "nan", "signaling-nan", "overflow"],
)
def test_check_area_is_no_match_when_the_liberty_cell_has_no_usable_area(
    tmp_path, capsys, offline, declared
):
    """Recorded with ``null`` on the Liberty side -- never a match, never a
    finding: nothing was compared."""
    code, report, _, _, _ = _run(capsys, tmp_path, declared)
    assert (code, report["findings"]) == (0, [])
    assert report["files"][0]["cells"][0]["lef"]["area"] == {
        "liberty": None,
        "lef": pytest.approx(3.7536),
    }


@pytest.mark.parametrize(
    "size",
    [
        None,
        (".", "2.72"),
        ("0", "2.72"),
        ("1e-200", "1e-200"),
        ("1e200", "1e200"),
        ("1e9999999", "1"),
    ],
    ids=["no-size", "malformed-size", "zero-size", "underflow", "overflow", "extreme"],
)
def test_check_area_is_no_match_when_the_macro_has_no_usable_size(
    tmp_path, capsys, offline, size
):
    code, report, _, _, _ = _run(capsys, tmp_path, size=size)
    json.dumps(report, allow_nan=False)
    assert (code, report["findings"]) == (0, [])
    assert report["files"][0]["cells"][0]["lef"]["area"] == {
        "liberty": 1.0,
        "lef": None,
    }


def test_area_is_not_compared_unless_the_caller_opts_in(tmp_path, capsys, offline):
    """A stock PDK library can disagree with its own LEF, so ``--lef`` alone
    keeps comparing pins only: a mismatching ``area`` is no finding, the
    report states no tolerance, and the cell record carries no ``area``."""
    lib = write(tmp_path, "inv.lib", library("inv"))
    lef = _size_lef(tmp_path)
    code, out, err = check(capsys, str(lib), "--lef", str(lef), "--format", "json")
    assert (code, err) == (0, "")
    report = json.loads(out)
    assert (report["area_tolerance"], report["findings"]) == (None, [])
    assert "area" not in report["files"][0]["cells"][0]["lef"]
    code, out, _ = check(capsys, str(lib), "--lef", str(lef))
    assert (code, out) == (0, "1 file(s) checked: pass\n")
    plain = check_liberty([str(lib)], lef=str(lef))
    assert (plain["area_tolerance"], plain["findings"]) == (None, [])
    assert "area" not in plain["files"][0]["cells"][0]["lef"]


def test_the_library_api_takes_the_tolerance_and_reports_it(tmp_path, offline):
    """``area_tolerance`` is the whole opt-in: without it nothing is compared;
    with it the report states the value the comparison used."""
    lib = write(tmp_path, "inv.lib", library("inv"))
    lef = str(_size_lef(tmp_path))
    loose = check_liberty([str(lib)], lef=lef, area_tolerance=0.75)
    assert (loose["area_tolerance"], loose["status"]) == (0.75, "pass")
    assert loose["files"][0]["cells"][0]["lef"]["area"] == {
        "liberty": 1.0,
        "lef": pytest.approx(3.7536),
    }
    strict = check_liberty([str(lib)], lef=lef, area_tolerance=0.5)
    assert (strict["area_tolerance"], strict["status"]) == (0.5, "fail")
    assert [finding["code"] for finding in strict["findings"]] == ["lef_area_mismatch"]
    plain = check_liberty([str(lib)], lef=lef)
    assert (plain["area_tolerance"], plain["status"]) == (None, "pass")
    assert "area" not in plain["files"][0]["cells"][0]["lef"]


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_check_area_without_lef_is_an_error_with_no_report(
    tmp_path, capsys, offline, fmt
):
    lib = write(tmp_path, "inv.lib", library("inv"))
    code, out, err = check(capsys, str(lib), "--check-area", "--format", fmt)
    assert code == 1 and out == ""
    if fmt == "json":
        error = json.loads(err)["error"]
        assert (error["command"], error["message"]) == (
            "liberty check",
            "--check-area requires --lef",
        )
    else:
        assert err == "klt liberty check: --check-area requires --lef\n"


def test_library_api_requires_lef_when_area_check_is_enabled():
    with pytest.raises(LibertyCheckError, match="requires --lef"):
        check_liberty(["unread.lib"], area_tolerance=0)


def test_area_tolerance_without_check_area_is_an_error(tmp_path, capsys, offline):
    lib = write(tmp_path, "inv.lib", library("inv"))
    lef = _size_lef(tmp_path)
    code, out, err = check(
        capsys,
        str(lib),
        "--lef",
        str(lef),
        "--area-tolerance",
        "0.5",
        "--format",
        "json",
    )
    assert code == 1 and out == ""
    error = json.loads(err)["error"]
    assert error["message"] == "--area-tolerance requires --check-area"


@pytest.mark.parametrize("bad", [-0.1, float("nan"), float("inf"), float("-inf")])
def test_library_api_rejects_invalid_tolerance(tmp_path, offline, bad):
    lib = write(tmp_path, "inv.lib", library("inv"))
    lef = _size_lef(tmp_path)
    with pytest.raises(ValueError, match="finite, non-negative"):
        check_liberty([str(lib)], lef=str(lef), area_tolerance=bad)


@pytest.mark.parametrize("bad", ["-0.1", "nan", "inf", "1e999"])
def test_invalid_area_tolerance_is_a_cli_error(tmp_path, capsys, offline, bad):
    lib = write(tmp_path, "inv.lib", library("inv"))
    lef = _size_lef(tmp_path)
    code, out, err = check(
        capsys,
        str(lib),
        "--lef",
        str(lef),
        "--check-area",
        "--area-tolerance",
        bad,
        "--format",
        "json",
    )
    assert code == 1 and out == ""
    error = json.loads(err)["error"]
    assert error["message"] == (
        "--area-tolerance must be a finite, non-negative fraction of the LEF area"
    )
