"""``--negative-control`` with a fixture drawn under its own top cell name
(issue #8218).

``--top`` describes the layout *under test*, but both ``klt drc`` engines
replayed it verbatim on the known-bad fixture, so a generic fixture whose
top cell was not called ``TOP`` failed the whole run with ``top cell not
found in stream: TOP`` -- an error naming the real input's cell, with
nothing to say the control was what failed. Both engines now check a
single-top fixture on its own top cell when it does not have the recorded
one, record that cell as ``negative_control.top``, and prefix every other
error of the fixture run with ``negative control '<path>':``.

Kept out of ``tests/test_drc.py`` and ``tests/test_drc_klayout_engine.py``:
both sit at their per-file size ceiling, so the #8218 coverage lands here
(the helpers it needs are imported from them, the same cross-module pattern
``tests/test_drc_top_replay.py`` uses).
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.drc import DrcError, run_drc
from klayout_tools.drc_klayout_engine import run_drc_klayout_engine
from test_drc import _make_clean_layout, _make_violation_layout
from test_drc_klayout_engine import (
    _DECK_ABORT_STDERR,
    _EDGE_PAIR_RDB,
    _EMPTY_RDB,
    _assert_setup,
    _stub_by_input,
    _stub_klayout_drc_subprocess,
    _write_deck_file,
)

# The stubbed `subprocess.run` must not swallow provenance's own git probe.
pytestmark = pytest.mark.usefixtures("real_build_identity_git")

# --------------------------------------------------------------------------- #
# curated engine
# --------------------------------------------------------------------------- #


def _named_fixture(directory: Path, name: str, *, clean=False, extra_tops=()):
    """A known-bad fixture drawn under its own top cell ``name``."""
    path = directory / f"{name.lower()}.gds"
    layout = _make_clean_layout() if clean else _make_violation_layout()
    layout.top_cell().name = name
    for extra in extra_tops:
        layout.create_cell(extra)
    layout.write(str(path))
    return str(path)


def _clean_layout(directory: Path) -> str:
    path = directory / "good.gds"
    _make_clean_layout().write(str(path))
    return str(path)


def test_curated_negative_control_falls_back_to_its_own_top_cell(tmp_path):
    good = _clean_layout(tmp_path)
    bad = _named_fixture(tmp_path, "NEGCTL")

    report = run_drc(
        good,
        "sky130",
        top="TOP",
        negative_control=bad,
        negative_control_categories=["poly.width.1"],
    )

    # The real layout is still scoped by the recorded `--top`.
    assert report["top"] == "TOP"
    assert report["status"] == "clean"
    assert report["negative_control"] == {
        "file": bad,
        "status": "passed",
        "violation_count": 1,
        "rules_found": ["poly.width.1"],
        "expected_categories": ["poly.width.1"],
        "top": "NEGCTL",
    }


def test_cli_curated_negative_control_fallback_json(tmp_path, capsys):
    good = _clean_layout(tmp_path)
    bad = _named_fixture(tmp_path, "NEGCTL")

    code = main(
        [
            "drc",
            good,
            "--deck",
            "sky130",
            "--top",
            "TOP",
            "--negative-control",
            bad,
            "--format",
            "json",
        ]
    )

    assert code == 0
    control = json.loads(capsys.readouterr().out)["negative_control"]
    assert control["status"] == "passed"
    assert control["top"] == "NEGCTL"


def test_curated_negative_control_with_matching_top_records_no_top(tmp_path):
    good = _clean_layout(tmp_path)
    bad = _named_fixture(tmp_path, "TOP")

    report = run_drc(good, "sky130", top="TOP", negative_control=bad)

    assert report["negative_control"]["status"] == "passed"
    assert "top" not in report["negative_control"]


def test_curated_negative_control_without_top_records_no_top(tmp_path):
    good = _clean_layout(tmp_path)
    bad = _named_fixture(tmp_path, "NEGCTL")

    report = run_drc(good, "sky130", negative_control=bad)

    assert "top" not in report
    assert report["negative_control"]["status"] == "passed"
    assert "top" not in report["negative_control"]


def test_curated_negative_control_with_several_tops_names_the_control(tmp_path):
    good = _clean_layout(tmp_path)
    bad = _named_fixture(tmp_path, "NEGCTL", extra_tops=("OTHER",))

    with pytest.raises(DrcError) as exc:
        run_drc(good, "sky130", top="TOP", negative_control=bad)

    assert str(exc.value).startswith(f"negative control '{bad}': ")
    assert "top cell not found in stream: TOP" in str(exc.value)
    assert exc.value.code is None


def test_curated_negative_control_with_no_top_cell_names_the_control(tmp_path):
    good = _clean_layout(tmp_path)
    bad = tmp_path / "empty.gds"
    kdb.Layout().write(str(bad))

    with pytest.raises(DrcError) as exc:
        run_drc(good, "sky130", top="TOP", negative_control=str(bad))

    assert str(exc.value).startswith(f"negative control '{bad}': ")
    assert "top cell not found in stream: TOP" in str(exc.value)


def test_curated_negative_control_missing_file_names_the_control(tmp_path):
    good = _clean_layout(tmp_path)
    missing = str(tmp_path / "missing.gds")

    with pytest.raises(DrcError) as exc:
        run_drc(good, "sky130", top="TOP", negative_control=missing)

    assert str(exc.value) == (
        f"negative control '{missing}': file not found: {missing}"
    )


def test_curated_negative_control_fallback_leaves_the_real_top_check_alone(
    tmp_path,
):
    good = _clean_layout(tmp_path)
    bad = _named_fixture(tmp_path, "NEGCTL")

    # The control passes on its own top cell; the real layout, which has no
    # such cell, still fails -- and that error is about the real layout.
    with pytest.raises(DrcError) as exc:
        run_drc(good, "sky130", top="ABSENT", negative_control=bad)

    assert str(exc.value) == "top cell not found in stream: ABSENT"


def test_curated_negative_control_failure_on_fallback_is_not_prefixed(tmp_path):
    good = _clean_layout(tmp_path)
    bad = _named_fixture(tmp_path, "NEGCTL", clean=True)

    with pytest.raises(DrcError) as exc:
        run_drc(good, "sky130", top="TOP", negative_control=bad)

    assert exc.value.code == "negative_control_failed"
    assert str(exc.value).startswith(
        f"negative control '{bad}' failed on the same deck: "
    )


def test_curated_negative_control_fallback_is_deterministic(tmp_path):
    """What ``--check --rerun`` replays: the recorded ``top`` plus the control
    file alone decide the cell, so two runs agree (the curated replay of the
    control itself is issue #8217)."""
    good = _clean_layout(tmp_path)
    bad = _named_fixture(tmp_path, "NEGCTL")

    def control_block():
        return run_drc(good, "sky130", top="TOP", negative_control=bad)[
            "negative_control"
        ]

    assert control_block() == control_block()
    assert control_block()["top"] == "NEGCTL"


# --------------------------------------------------------------------------- #
# klayout engine
# --------------------------------------------------------------------------- #


def _write_gds(path: Path, top: str = "TOP") -> str:
    """A one-shape GDS under top cell ``top``: the stubbed subprocess never
    reads it, but the engine loads and scopes it before launching."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    layout.create_cell(top).shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 100, 1000))
    layout.write(str(path))
    return str(path)


def test_klayout_negative_control_falls_back_to_its_own_top_cell(tmp_path, monkeypatch):
    # Keyed on the *file name*: only a control run on the whole `negctl.gds`
    # (not on an `input-top.gds` subtree copy) resolves here.
    _stub_by_input(monkeypatch, {"real.gds": _EMPTY_RDB, "negctl.gds": _EDGE_PAIR_RDB})
    gds = _write_gds(tmp_path / "real.gds")
    bad = _write_gds(tmp_path / "negctl.gds", "NEGCTL")
    deck = _write_deck_file(tmp_path / "deck.lydrc")

    report = run_drc_klayout_engine(
        gds, deck, top="TOP", negative_control=bad, negative_control_categories=["W.1"]
    )

    assert report["top"] == "TOP"
    assert report["violation_count"] == 0
    assert report["negative_control"] == {
        "file": bad,
        "status": "passed",
        "violation_count": 1,
        "rules_found": ["W.1"],
        "expected_categories": ["W.1"],
        "top": "NEGCTL",
    }


def test_klayout_negative_control_with_matching_top_records_no_top(
    tmp_path, monkeypatch
):
    _stub_by_input(monkeypatch, {"real.gds": _EMPTY_RDB, "bad.gds": _EDGE_PAIR_RDB})
    gds = _write_gds(tmp_path / "real.gds")
    bad = _write_gds(tmp_path / "bad.gds")
    deck = _write_deck_file(tmp_path / "deck.lydrc")

    report = run_drc_klayout_engine(gds, deck, top="TOP", negative_control=bad)

    assert report["negative_control"]["status"] == "passed"
    assert "top" not in report["negative_control"]


def test_klayout_negative_control_without_top_records_no_top(tmp_path, monkeypatch):
    _stub_by_input(monkeypatch, {"real.gds": _EMPTY_RDB, "negctl.gds": _EDGE_PAIR_RDB})
    gds = _write_gds(tmp_path / "real.gds")
    bad = _write_gds(tmp_path / "negctl.gds", "NEGCTL")
    deck = _write_deck_file(tmp_path / "deck.lydrc")

    report = run_drc_klayout_engine(gds, deck, negative_control=bad)

    assert "top" not in report
    assert report["negative_control"]["status"] == "passed"
    assert "top" not in report["negative_control"]


def test_klayout_negative_control_with_several_tops_names_the_control(
    tmp_path, monkeypatch
):
    _stub_by_input(monkeypatch, {"real.gds": _EMPTY_RDB})
    gds = _write_gds(tmp_path / "real.gds")
    bad = tmp_path / "two-tops.gds"
    layout = kdb.Layout()
    layout.create_cell("NEGCTL")
    layout.create_cell("OTHER")
    layout.write(str(bad))
    deck = _write_deck_file(tmp_path / "deck.lydrc")

    with pytest.raises(DrcError) as exc:
        run_drc_klayout_engine(gds, deck, top="TOP", negative_control=str(bad))

    assert str(exc.value).startswith(f"negative control '{bad}': ")
    assert "top cell not found in stream: TOP" in str(exc.value)
    assert exc.value.code is None


def test_klayout_negative_control_missing_file_names_the_control(tmp_path, monkeypatch):
    _stub_by_input(monkeypatch, {"real.gds": _EMPTY_RDB})
    gds = _write_gds(tmp_path / "real.gds")
    deck = _write_deck_file(tmp_path / "deck.lydrc")
    missing = str(tmp_path / "missing.gds")

    with pytest.raises(DrcError) as exc:
        run_drc_klayout_engine(gds, deck, top="TOP", negative_control=missing)

    assert str(exc.value) == (
        f"negative control '{missing}': file not found: {missing}"
    )


def test_klayout_negative_control_deck_abort_keeps_its_code_and_details(
    tmp_path, monkeypatch
):
    _stub_klayout_drc_subprocess(
        monkeypatch, rdb_xml=_EMPTY_RDB, returncode=1, stderr=_DECK_ABORT_STDERR
    )
    gds = _write_gds(tmp_path / "real.gds")
    bad = _write_gds(tmp_path / "negctl.gds", "NEGCTL")
    deck = _write_deck_file(tmp_path / "deck.lydrc")

    with pytest.raises(DrcError) as exc:
        run_drc_klayout_engine(gds, deck, top="TOP", negative_control=bad)

    assert str(exc.value).startswith(f"negative control '{bad}': klayout reported")
    assert exc.value.code == "klayout_deck_aborted"
    assert (
        exc.value.details["abort"]["symbol"]
        == "this_method_does_not_exist_in_the_drc_dsl"
    )


def test_klayout_negative_control_fallback_reruns_as_match(
    tmp_path, monkeypatch, capsys
):
    _stub_by_input(monkeypatch, {"test.gds": _EMPTY_RDB, "negctl.gds": _EDGE_PAIR_RDB})
    gds, deck = _assert_setup(tmp_path)
    bad = _write_gds(tmp_path / "negctl.gds", "NEGCTL")

    assert (
        main(
            [
                "drc",
                gds,
                "--engine",
                "klayout",
                "--deck-file",
                deck,
                "--top",
                "TOP",
                "--negative-control",
                bad,
                "--negative-control-categories",
                "W.1",
                "--format",
                "json",
            ]
        )
        == 4  # coverage_unknown: the real layout is clean
    )
    saved = tmp_path / "report.json"
    saved.write_text(capsys.readouterr().out, encoding="utf-8")

    assert main(["drc", "--check", str(saved), "--rerun", "--format", "json"]) == 0
    replay = json.loads(capsys.readouterr().out)
    assert replay["status"] == "match"
    assert replay["fresh"]["negative_control"]["top"] == "NEGCTL"
