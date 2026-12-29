"""Item 11's skipped-rule resolution against the real gf180mcu runset.

Issue #11758: line-end via geometry on each side of the cut, checked by the
PDK's unmodified ``gf180mcu.drc`` through ``klt drc --engine klayout`` and
graded from that report. Needs a ``klayout`` binary and a gf180mcuD install.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.drc import DrcError
from klayout_tools.pdk_compat import OPEN_PDKS_PIN
from test_signoff_power_delivery_lef_skips import ERC, _grade

_PDK_ROOT = Path.home() / ".ciel"
_RUNSET = _PDK_ROOT / "gf180mcuD/libs.tech/klayout/tech/drc/gf180mcu.drc"
_SOURCES = _PDK_ROOT / "gf180mcuD/SOURCES"

# Another open_pdks revision installs a runset signoff has not pinned.
pytestmark = pytest.mark.skipif(
    shutil.which("klayout") is None
    or not _RUNSET.is_file()
    or not _SOURCES.is_file()
    or OPEN_PDKS_PIN not in _SOURCES.read_text(),
    reason="needs the klayout binary and the pinned gf180mcuD under ~/.ciel",
)


def _line_end_via(path: Path, side: str, overhang: float) -> None:
    """A Via1 at the end of a 0.28 um wire on the ``side`` metal, which runs
    ``overhang`` um past the cut, under a wide pad on the other metal."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    wire, pad = (34, 36) if side == "below" else (36, 34)
    for layer, box in (
        (35, kdb.DBox(0.0, 0.0, 0.26, 0.26)),
        (wire, kdb.DBox(-2.0, -0.01, 0.26 + overhang, 0.27)),
        (pad, kdb.DBox(-0.06, -0.06, 0.32, 0.32)),
    ):
        top.shapes(layout.layer(layer, 0)).insert(box)
    layout.write(str(path))


def _runset_report(
    tmp_path: Path, gds: Path, capsys, deck_file: Path | None = None
) -> dict:
    from klayout_tools.drc_klayout_app import _preflight_klayout_version

    try:
        _preflight_klayout_version(shutil.which("klayout"), "0.30.9")
    except DrcError as exc:
        pytest.skip(str(exc))
    base = [
        "--engine",
        "klayout",
        "--pdk",
        "gf180mcuD",
        "--pdk-root",
        str(_PDK_ROOT),
        "--deck-var",
        "decks=via1,via2,via3,via4",
        *([] if deck_file is None else ["--deck-file", str(deck_file)]),
    ]
    assert main(["drc", *base, "--list-rule-categories", "--format", "text"]) == 0
    categories = tmp_path / "via.categories.txt"
    categories.write_text(capsys.readouterr().out)
    report = tmp_path / "runset.json"
    main(
        [
            "drc",
            str(gds),
            *base,
            "--expect-rule-categories-file",
            str(categories),
            "--format",
            "json",
            "-o",
            str(report),
        ]
    )
    capsys.readouterr()
    return json.loads(report.read_text())


def _erc_of(report: dict) -> dict:
    """An ERC part that hashed the layout ``report`` checked."""
    provenance = {**ERC["provenance"], "input": report["provenance"]["input"]}
    return {**ERC, "top": "TOP", "provenance": provenance}


def test_real_report_of_a_same_named_edited_runset_is_refused(tmp_path, capsys):
    # Only rule_decks/via.rb differs, so the entry script's digest still
    # matches the pin; the digest of the loaded tree does not.
    copy = tmp_path / "drc"
    shutil.copytree(_RUNSET.parent, copy, ignore=shutil.ignore_patterns("testing"))
    via = copy / "rule_decks/via.rb"
    published = via.read_text()
    edited = published.replace("enclosed(eol, 0.06.um", "enclosed(eol, 0.001.um")
    assert edited != published
    via.write_text(edited)
    gds = tmp_path / "via.gds"
    _line_end_via(gds, "below", 0.01)

    report = _runset_report(tmp_path, gds, capsys, copy / _RUNSET.name)

    # The edited rule no longer fires, under the PDK's file name and variant.
    assert "V1.3c" not in report["rule_counts"]
    assert report["provenance"]["deck"]["name"] == _RUNSET.name
    assert report["provenance"]["pdk"]["name"] == "gf180mcuD"
    item = _grade(tmp_path, erc=_erc_of(report), drc=report)
    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    rules = item["detail"]["lef_rule_skips"]["skipped_rules"]
    assert all("not a pinned PDK revision" in r["problem"] for r in rules)


@pytest.mark.parametrize(("side", "rule"), [("below", "V1.3c"), ("above", "V1.4b")])
@pytest.mark.parametrize(("overhang", "passes"), [(0.06, True), (0.01, False)])
def test_real_runset_report_resolves_or_refuses(
    tmp_path, capsys, side, rule, overhang, passes
):
    gds = tmp_path / "via.gds"
    _line_end_via(gds, side, overhang)
    report = _runset_report(tmp_path, gds, capsys)

    item = _grade(tmp_path, erc=_erc_of(report), drc=report)

    assert (rule in report["rule_counts"]) is not passes
    if passes:
        assert (item["status"], item["reason"]) == ("met", None)
        return
    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    rules = item["detail"]["lef_rule_skips"]["skipped_rules"]
    assert [r["layer"] for r in rules if r["resolution"] == "violated"] == ["Via1"]
