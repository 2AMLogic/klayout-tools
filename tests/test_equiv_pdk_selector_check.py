"""`klt equiv`'s top-level ``pdk`` selector: committed evidence and the real
engine (issue #10194).

Resolution and request errors are ``test_equiv_pdk_selector.py``; this
module is what follows from a selector having been used. Two groups, both on
the fabricated local install of ``helpers/equiv_pdk_fixtures.py``:

- **``--check`` / ``--rerun`` / ``--resume``** (stubbed engine): the selector
  is resolved the same way the proof resolved it, so a committed report
  drifts when the selected Liberty's bytes change, a full re-run matches, and
  a sequential stage record is discarded once they do.
- **Real Yosys**: the issue's own reproduction -- two library inverters
  against a library buffer, a request error with no selector, `equivalent`
  through one -- for both engines, a mixed request, and the CLI transcript.
"""

from __future__ import annotations

import json
import shutil

import pytest

from helpers.equiv_pdk_fixtures import (
    AUX_FIELD,
    GATE_CELLS,
    GOLD_CELLS,
    LIB,
    NOMINAL_CORNER,
    OTHER_CORNER,
    SEQ_GATE_CELLS,
    SEQ_GOLD,
    SOURCES_FIELD,
    check_entry,
    commit,
    discard_diagnostic,
    install_fake_yosys,
    install_pdk,
    liberty,
    pdk_liberty,
    write_local_liberty,
    write_request,
)
from klayout_tools._digest import content_hash
from klayout_tools.cli import main
from klayout_tools.equiv import (
    EquivError,
    check_equiv_report,
    rerun_equiv_report,
    run_equiv,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

HAVE_YOSYS = shutil.which("yosys") is not None

needs_yosys = pytest.mark.skipif(
    not HAVE_YOSYS, reason="yosys is not installed on this machine"
)


@pytest.fixture
def stubbed_yosys(monkeypatch):
    return install_fake_yosys(monkeypatch)


# --------------------------------------------------------------------------- #
# --check / --rerun / --resume: the same request support
# --------------------------------------------------------------------------- #


def test_check_detects_a_change_to_the_selected_liberty_bytes(
    tmp_path, monkeypatch, stubbed_yosys
):
    root = install_pdk(monkeypatch, tmp_path)
    request = write_request(tmp_path, pdk={"cell_library": LIB})
    committed = commit(tmp_path, run_equiv(request))
    stubbed_yosys.scripts.clear()

    assert check_equiv_report(committed, request)["status"] == "match"
    assert stubbed_yosys.scripts == []

    pdk_liberty(root).write_text(liberty(NOMINAL_CORNER, invert=False))

    result = check_equiv_report(committed, request)

    assert result["status"] == "drifted"
    assert check_entry(result, SOURCES_FIELD)["match"] is True
    assert not check_entry(result, AUX_FIELD)["match"]


def test_check_drifts_when_the_selected_corner_file_is_swapped_out(
    tmp_path, monkeypatch, stubbed_yosys
):
    """A changed selection is drift too: with the nominal corner's file gone
    the lookup resolves the library's other corner, whose bytes differ."""
    install_pdk(monkeypatch, tmp_path, corners=(NOMINAL_CORNER, OTHER_CORNER))
    request = write_request(tmp_path, pdk={"cell_library": LIB})
    committed = commit(tmp_path, run_equiv(request))
    pdk_liberty(tmp_path / "install", NOMINAL_CORNER).unlink()

    result = check_equiv_report(committed, request)

    assert result["status"] == "drifted"
    assert not check_entry(result, AUX_FIELD)["match"]


def test_rerun_resolves_the_selector_and_matches(tmp_path, monkeypatch, stubbed_yosys):
    install_pdk(monkeypatch, tmp_path)
    request = write_request(
        tmp_path, pdk={"cell_library": LIB, "corner": NOMINAL_CORNER}
    )
    committed = commit(tmp_path, run_equiv(request))

    result = rerun_equiv_report(committed, request)

    assert result["status"] == "match"
    assert result["fresh"]["provenance"]["deck"]["name"] == f"{LIB}__{NOMINAL_CORNER}"


def test_sequential_stage_reuse_is_tied_to_the_selected_liberty_content(
    tmp_path, monkeypatch, stubbed_yosys
):
    """A committed stage record made through the selector is adopted while
    the selected Liberty's bytes stand, and discarded once they change --
    the fingerprint covers the effective Liberty, wherever it came from."""
    root = install_pdk(monkeypatch, tmp_path)
    request = write_request(
        tmp_path,
        gold=SEQ_GOLD,
        gate=SEQ_GATE_CELLS,
        engine="yosys-sequential",
        pdk={"cell_library": LIB},
    )

    first = run_equiv(request, resume=True)
    assert first["status"] == "equivalent"
    assert first["resume"]["resumed_stage"] == 0

    resumed = run_equiv(request, resume=True)

    assert resumed["resume"]["resumed_stage"] == 1
    assert [script.name for script in stubbed_yosys.scripts] == ["equiv_seq_stage1.ys"]
    assert resumed["provenance"] == first["provenance"]

    pdk_liberty(root).write_text(liberty(NOMINAL_CORNER, invert=False))
    discarded = run_equiv(request, resume=True)

    assert discarded["resume"]["resumed_stage"] == 0
    assert "fingerprint" in discard_diagnostic(discarded)["message"]
    assert [script.name for script in stubbed_yosys.scripts] == [
        "equiv_seq_stage1.ys"
    ] * 2


# --------------------------------------------------------------------------- #
# Real Yosys: the issue's reproduction
# --------------------------------------------------------------------------- #


@needs_yosys
def test_gate_level_pair_is_equivalent_through_the_selector_and_nothing_else(
    tmp_path, monkeypatch
):
    """Without a liberty the cell instances have no definition -- the engine
    error the issue reported; through the selector the same pair is proven."""
    install_pdk(monkeypatch, tmp_path)

    with pytest.raises(EquivError, match="is not part of the design"):
        run_equiv(write_request(tmp_path, gold=GOLD_CELLS, gate=GATE_CELLS))

    report = run_equiv(
        write_request(
            tmp_path, gold=GOLD_CELLS, gate=GATE_CELLS, pdk={"cell_library": LIB}
        )
    )

    assert report["status"] == "equivalent"
    assert report["diagnostics"] == []


@needs_yosys
def test_mixed_request_through_yosys(tmp_path, monkeypatch):
    root = install_pdk(monkeypatch, tmp_path)
    local = write_local_liberty(tmp_path)

    report = run_equiv(
        write_request(
            tmp_path,
            gold=GOLD_CELLS,
            gate=GATE_CELLS,
            gold_liberty="local.lib",
            pdk={"cell_library": LIB},
        )
    )

    assert report["status"] == "equivalent"
    assert report["gold"]["liberty"] == local
    assert report["gate"]["liberty"] == str(pdk_liberty(root))


@needs_yosys
def test_sequential_engine_through_yosys_with_the_selector(tmp_path, monkeypatch):
    install_pdk(monkeypatch, tmp_path)

    report = run_equiv(
        write_request(
            tmp_path,
            gold=SEQ_GOLD,
            gate=SEQ_GATE_CELLS,
            engine="yosys-sequential",
            pdk={"cell_library": LIB, "corner": NOMINAL_CORNER},
        )
    )

    assert report["status"] == "equivalent"
    assert report["provenance"]["deck"]["name"] == f"{LIB}__{NOMINAL_CORNER}"


@needs_yosys
def test_cli_reproduction_of_the_issue(tmp_path, monkeypatch, capsys):
    """The issue's transcript: a committed request naming the PDK, run through
    ``klt equiv <request> --format json``, is a verdict with a deck -- not
    the engine's undefined-module error."""
    root = install_pdk(monkeypatch, tmp_path)
    request = write_request(
        tmp_path,
        gold=GOLD_CELLS,
        gate=GATE_CELLS,
        pdk={"cell_library": LIB, "corner": NOMINAL_CORNER},
    )

    assert main(["equiv", request, "--format", "json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "equivalent"
    assert report["gate"]["liberty"] == str(pdk_liberty(root))
    assert report["provenance"]["deck"] == {
        "name": f"{LIB}__{NOMINAL_CORNER}",
        "content_hash": content_hash(str(pdk_liberty(root))),
        "released": False,
    }
