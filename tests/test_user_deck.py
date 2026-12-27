"""User-supplied deck modules (issue #11060): ``klt extract --deck-file
<deck.py>`` and ``klt lvs --deck-file <deck.py>`` under ``engine: klayout``.

A deck module is a Python file defining ``EXTRACTION_DECK`` in the built-in
decks' own form, run on the pip engine under its file stem, so a private or
unlisted process gets the built-in engine's report and the whole ``klt lvs``
option set without the standalone ``klayout`` binary. Fixtures:
:mod:`tests.helpers.user_deck_fixtures` (an invented FinFET process, no PDK)
and a copy of gf180mcu's own deck under another name.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.extract_inverter_fixtures import _make_gf180mcu_inverter_layout
from helpers.user_deck_fixtures import (
    DECK_SOURCE,
    INVERTER_REFERENCE,
    draw_finfet_inverter,
)
from klayout_tools.cli import main
from klayout_tools.decks import (
    UnknownExtractionDeckError,
    get_extraction_deck,
    known_extraction_deck_names,
)
from klayout_tools.decks.user_deck import load_user_deck, registered_deck
from klayout_tools.env_provenance import lint_envelope_files
from klayout_tools.extract import run_extract
from klayout_tools.lvs import LvsError, run_lvs

GF180MCU_COPY = (
    '"""gf180mcu\'s own extraction deck, under another name."""\n'
    "from klayout_tools.decks.gf180mcu import EXTRACTION_DECK\n"
)


@pytest.fixture(autouse=True)
def _static_build_identity(monkeypatch):
    """`klt lvs` provenance probes git; irrelevant to every assertion here."""
    from klayout_tools import build_identity

    monkeypatch.setattr(
        build_identity,
        "_checkout_identity",
        lambda *a, **k: {
            "git_commit": None,
            "git_tag": None,
            "dirty": None,
            "is_release": False,
        },
    )


def _checkout(tmp_path: Path) -> None:
    """Make ``tmp_path`` a checkout, so report paths record as ``repo`` scope."""
    (tmp_path / ".git").mkdir()


def _write(path: Path, text: str) -> str:
    path.write_text(text)
    return str(path)


def _finfet_inputs(tmp_path: Path, *, reference: str = INVERTER_REFERENCE):
    deck = _write(tmp_path / "invfin.py", DECK_SOURCE)
    gds = str(tmp_path / "inv.gds")
    draw_finfet_inverter().write(gds)
    ref = _write(tmp_path / "ref.cdl", reference)
    return gds, deck, ref


def _extract_finfet(tmp_path: Path) -> dict:
    gds, deck, _ = _finfet_inputs(tmp_path)
    return run_extract(gds, None, deck_file=deck, output=str(tmp_path / "o.spice"))


def _lvs_finfet(tmp_path: Path, *, reference=INVERTER_REFERENCE, request_extra=None):
    gds, deck, ref = _finfet_inputs(tmp_path, reference=reference)
    request = {
        "deck_file": deck,
        "layout": {"file": gds, "top": "INV"},
        "reference": {"netlist": ref, "top": "INV"},
    }
    return run_lvs(json.dumps({**request, **(request_extra or {})}))


def _cli_error(argv: list[str], capsys) -> str:
    rc = main([*argv, "--format", "json"])
    captured = capsys.readouterr()
    assert rc == 1
    assert captured.out == ""
    envelope = json.loads(captured.err)
    assert envelope["error"]["command"] == argv[0]
    return envelope["error"]["message"]


# --------------------------------------------------------------------------- #
# klt extract
# --------------------------------------------------------------------------- #


def test_deck_module_extracts_on_the_pip_engine(tmp_path):
    """The issue's reproducer: an unlisted FinFET process, extracted with the
    built-in engine's report and ``M`` cards carrying ``NFIN``/``L``/``W``."""
    report = _extract_finfet(tmp_path)
    assert report["deck"] == "invfin"
    assert "engine" not in report
    assert report["device_counts"] == {"nfin": 1, "pfin": 1}
    nfin, pfin = report["devices"]
    assert nfin["nets"] == {"s": "VSS", "g": "A", "d": "Y", "b": "vsub"}
    assert pfin["nets"] == {"s": "VPWR", "g": "A", "d": "Y", "b": "VB"}
    assert nfin["params"] == {"l_um": 0.02, "w_um": 0.081, "nfin": 3, "fingers": 1}
    assert {net["name"] for net in report["nets"] if net["pin"]} == {
        "A",
        "VB",
        "VPWR",
        "VSS",
        "Y",
        "vsub",
    }
    netlist = (tmp_path / "o.spice").read_text()
    assert "M$1 Y A VSS vsub nfin L=0.02U W=0.081U NFIN=3" in netlist
    assert "M$2 Y A VPWR VB pfin L=0.02U W=0.081U NFIN=3" in netlist


def test_deck_module_report_pins_the_file(tmp_path):
    _checkout(tmp_path)
    report = _extract_finfet(tmp_path)
    deck = load_user_deck(str(tmp_path / "invfin.py"))
    assert report["deck_file"] == {"path": "invfin.py", "scope": "repo"}
    provenance = report["provenance"]["deck"]
    assert provenance["name"] == "invfin"
    assert provenance["content_hash"] == f"sha256:{deck.sha256}"
    assert provenance["released"] is False
    assert "options" not in provenance


def test_cli_deck_file_flag_request_document_and_text(tmp_path, capsys):
    gds, deck, _ = _finfet_inputs(tmp_path)
    _checkout(tmp_path)
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.extract.request/1",
                "file": "inv.gds",
                "deck_file": "invfin.py",
                "output": "r.spice",
            }
        )
    )
    for argv in (
        ["extract", gds, "--deck-file", deck, "-o", str(tmp_path / "f.spice")],
        ["extract", str(request)],
    ):
        assert main([*argv, "--format", "json"]) == 0
        emitted = capsys.readouterr().out
        assert json.loads(emitted)["deck"] == "invfin"
    saved = tmp_path / "report.json"
    saved.write_text(emitted)
    assert lint_envelope_files([str(saved)])["finding_count"] == 0
    assert (
        main(
            [
                "extract",
                gds,
                "--deck-file",
                deck,
                "-o",
                str(tmp_path / "t.spice"),
                "--format",
                "text",
            ]
        )
        == 0
    )
    lines = capsys.readouterr().out.splitlines()
    assert lines[lines.index("deck: invfin") - 1] == "deck_file: invfin.py"


def test_a_copy_of_a_built_in_deck_gives_the_built_in_result(tmp_path):
    deck = _write(tmp_path / "mygf.py", GF180MCU_COPY)
    gds = str(tmp_path / "inv.gds")
    _make_gf180mcu_inverter_layout().write(gds)
    module = run_extract(gds, None, deck_file=deck, output=str(tmp_path / "a.spice"))
    builtin = run_extract(gds, "gf180mcu", output=str(tmp_path / "b.spice"))
    for field in (
        "devices",
        "nets",
        "device_count",
        "net_count",
        "device_counts",
        "device_classes",
        "netlist_normalized_sha256",
    ):
        assert module[field] == builtin[field], field
    assert (
        module["provenance"]["deck"]["options"]
        == builtin["provenance"]["deck"]["options"]
    )
    assert (
        module["provenance"]["deck"]["options_explicit"]
        == (builtin["provenance"]["deck"]["options_explicit"])
    )
    assert (
        module["provenance"]["deck"]["content_hash"]
        != (builtin["provenance"]["deck"]["content_hash"])
    )
    assert "deck_file" not in builtin


def test_registration_is_per_run_and_never_joins_the_build_time_registries(tmp_path):
    deck = _write(tmp_path / "mygf.py", GF180MCU_COPY)
    user_deck = load_user_deck(deck)
    assert user_deck.name == "mygf" and registered_deck("mygf") is None
    with pytest.raises(UnknownExtractionDeckError):
        get_extraction_deck("mygf")
    assert "mygf" not in known_extraction_deck_names()
    gds = str(tmp_path / "inv.gds")
    _make_gf180mcu_inverter_layout().write(gds)
    run_extract(gds, None, deck_file=deck, output=str(tmp_path / "o.spice"))
    assert registered_deck("mygf") is None
    with pytest.raises(UnknownExtractionDeckError):
        get_extraction_deck("mygf")


@pytest.mark.parametrize(
    "name, source, fragment",
    [
        (
            "bad.py",
            "raise RuntimeError('boom')\n",
            "could not be imported: RuntimeError: boom",
        ),
        ("empty.py", "X = 1\n", "defines no EXTRACTION_DECK"),
        ("wrong.py", "EXTRACTION_DECK = 42\n", "must be an ExtractionDeck"),
        ("sky130.py", GF180MCU_COPY, "'sky130' is the name of a built-in deck"),
        ("extraction.py", GF180MCU_COPY, "'extraction' is the name of a built-in deck"),
        ("my-deck.py", GF180MCU_COPY, "'my-deck' cannot name a deck"),
    ],
)
def test_unusable_deck_files_are_structured_errors(
    tmp_path, capsys, name, source, fragment
):
    gds, _, _ = _finfet_inputs(tmp_path)
    deck = _write(tmp_path / name, source)
    assert fragment in _cli_error(["extract", gds, "--deck-file", deck], capsys)
    assert registered_deck(Path(name).stem) is None


def test_missing_deck_file_is_a_structured_error(tmp_path, capsys):
    gds, _, _ = _finfet_inputs(tmp_path)
    assert "--deck-file not found" in _cli_error(
        ["extract", gds, "--deck-file", str(tmp_path / "nope.py")], capsys
    )


@pytest.mark.parametrize(
    "flags, fragment",
    [
        (["--parasitics"], "cannot be combined with --parasitics"),
        (["--pdk", "sky130A"], "cannot be combined with --pdk"),
        (["--pdk-root", "/pdk"], "cannot be combined with --pdk-root"),
        (["--device-model", "bjt=x"], "cannot be combined with --device-model"),
        (["--deck", "gf180mcu"], "--deck and --deck-file are mutually exclusive"),
    ],
)
def test_refused_combinations_are_structured_errors(tmp_path, capsys, flags, fragment):
    gds, deck, _ = _finfet_inputs(tmp_path)
    if "--pdk-root" in flags:
        (tmp_path / "pdk").mkdir()
    assert fragment in _cli_error(
        ["extract", gds, "--deck-file", deck, "-o", str(tmp_path / "o.spice"), *flags],
        capsys,
    )


def test_backend_batch_is_refused_for_a_deck_module(tmp_path, capsys, monkeypatch):
    gds, deck, _ = _finfet_inputs(tmp_path)
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps({"schema": "klt.extract.request/1", "file": gds, "deck_file": deck})
    )
    for argv in (
        ["extract", gds, "--deck-file", deck, "--backend", "batch"],
        ["extract", str(request), "--backend", "batch"],
    ):
        assert "--backend batch cannot run a --deck-file deck module" in _cli_error(
            argv, capsys
        )
    monkeypatch.setenv("KLT_EXTRACT_BACKEND", "batch")
    assert "--backend batch cannot run a --deck-file deck module" in _cli_error(
        ["extract", str(request)], capsys
    )


# --------------------------------------------------------------------------- #
# klt extract --check / --rerun
# --------------------------------------------------------------------------- #


def _committed(tmp_path: Path, capsys) -> Path:
    gds, deck, _ = _finfet_inputs(tmp_path)
    assert (
        main(
            [
                "extract",
                gds,
                "--deck-file",
                deck,
                "-o",
                str(tmp_path / "o.spice"),
                "--format",
                "json",
            ]
        )
        == 0
    )
    report = tmp_path / "report.json"
    report.write_text(capsys.readouterr().out)
    return report


def test_check_verifies_the_deck_file_by_hash_without_importing(tmp_path, capsys):
    _checkout(tmp_path)
    report = _committed(tmp_path, capsys)
    assert main(["extract", "--check", str(report), "--format", "json"]) == 0
    checks = json.loads(capsys.readouterr().out)["checks"]
    deck_check = next(c for c in checks if c["field"] == "provenance.deck.content_hash")
    assert deck_check["match"] is True
    assert deck_check["actual"].startswith("sha256:")
    (tmp_path / "invfin.py").write_text("raise RuntimeError('edited after the run')\n")
    assert main(["extract", "--check", str(report), "--format", "json"]) == 3
    checks = json.loads(capsys.readouterr().out)["checks"]
    assert [c["field"] for c in checks if not c["match"]] == [
        "provenance.deck.content_hash"
    ]


def test_rerun_matches_an_unchanged_deck_module(tmp_path, capsys):
    _checkout(tmp_path)
    report = _committed(tmp_path, capsys)
    assert main(["extract", "--check", str(report), "--rerun", "--format", "json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "match" and result["drift"] == []
    assert result["fresh"]["deck"] == "invfin" and "not_rerun" not in result


def test_rerun_reports_an_edited_deck_module_without_importing_it(tmp_path, capsys):
    _checkout(tmp_path)
    report = _committed(tmp_path, capsys)
    (tmp_path / "invfin.py").write_text("raise RuntimeError('must not be imported')\n")
    assert main(["extract", "--check", str(report), "--rerun", "--format", "json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "drifted"
    assert [entry["field"] for entry in result["drift"]] == [
        "provenance.deck.content_hash"
    ]
    assert "fresh" not in result
    assert "was not imported" in result["not_rerun"]
    assert main(["extract", "--check", str(report), "--rerun", "--format", "text"]) == 3
    assert "provenance.deck.content_hash:" in capsys.readouterr().out


def test_rerun_names_a_deck_module_it_cannot_locate(tmp_path, capsys):
    _checkout(tmp_path)
    report = _committed(tmp_path, capsys)
    (tmp_path / "invfin.py").unlink()
    assert "--deck-file not found" in _cli_error(
        ["extract", "--check", str(report), "--rerun"], capsys
    )


# --------------------------------------------------------------------------- #
# klt lvs
# --------------------------------------------------------------------------- #


def test_lvs_with_a_deck_module_anchors_pins_and_accepts_every_hint(tmp_path):
    hints = {"equivalent_pins": {"INV": [["A", "Y"]]}}
    report = _lvs_finfet(
        tmp_path,
        request_extra={"options": {"anchor_top_level_pins": True}, "hints": hints},
    )
    assert report["hints_applied"] == {"INV": [["A", "Y"]]}
    assert report["status"] == "match" and report["engine"] == "klayout"
    assert report["top_level_pin_anchoring"]["enabled"] is True
    assert report["provenance"]["deck"] == {
        "name": "invfin",
        "content_hash": f"sha256:{load_user_deck(str(tmp_path / 'invfin.py')).sha256}",
        "released": False,
    }
    assert report["deck_file"] == {"path": None, "scope": "external"}


def test_lvs_mismatch_on_a_pin_relabelling_with_anchoring_on(tmp_path):
    swapped = INVERTER_REFERENCE.replace("M0 Y A VSS", "M0 A Y VSS").replace(
        "M1 Y A VPWR", "M1 A Y VPWR"
    )
    assert swapped != INVERTER_REFERENCE
    report = _lvs_finfet(
        tmp_path,
        reference=swapped,
        request_extra={"options": {"anchor_top_level_pins": True}},
    )
    assert report["status"] == "mismatch"
    assert report["top_level_pin_anchoring"]["enabled"] is True


def test_lvs_deck_module_check_and_rerun(tmp_path, capsys):
    _checkout(tmp_path)
    report = _lvs_finfet(tmp_path)
    saved = tmp_path / "lvs.json"
    saved.write_text(json.dumps(report))
    assert report["deck_file"] == {"path": "invfin.py", "scope": "repo"}
    assert main(["lvs", "--check", str(saved), "--format", "json"]) == 0
    capsys.readouterr()
    assert main(["lvs", "--check", str(saved), "--rerun", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"
    (tmp_path / "invfin.py").write_text("raise RuntimeError('must not be imported')\n")
    assert main(["lvs", "--check", str(saved), "--format", "json"]) == 3
    checked = json.loads(capsys.readouterr().out)
    assert "deck_only_drift" not in checked
    failures = [c["field"] for c in checked["checks"] if not c["match"]]
    assert failures == ["provenance.deck.content_hash"]
    assert main(["lvs", "--check", str(saved), "--rerun", "--format", "json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "drifted" and "fresh" not in result
    assert "was not imported" in result["not_rerun"]
    assert registered_deck("invfin") is None


def test_lvs_deck_flag_fills_the_request(tmp_path):
    gds, deck, ref = _finfet_inputs(tmp_path)
    request = {
        "layout": {"file": gds, "top": "INV"},
        "reference": {"netlist": ref, "top": "INV"},
    }
    report = run_lvs(json.dumps(request), deck_file=deck)
    assert (
        report["status"] == "match" and report["provenance"]["deck"]["name"] == "invfin"
    )


def test_lvs_deck_module_conflicts_and_errors(tmp_path):
    gds, deck, ref = _finfet_inputs(tmp_path)
    request = {
        "deck_file": deck,
        "layout": {"file": gds, "top": "INV"},
        "reference": {"netlist": ref, "top": "INV"},
    }
    with pytest.raises(LvsError, match="deck_file conflicts with layout.deck"):
        run_lvs(
            json.dumps({**request, "layout": {**request["layout"], "deck": "asap7"}})
        )
    with pytest.raises(LvsError, match="deck_file conflicts with layout.deck"):
        run_lvs(json.dumps(request), deck="asap7")
    with pytest.raises(LvsError, match="deck_vars only applies to engine"):
        run_lvs(json.dumps({**request, "deck_vars": {"a": "1"}}))
    with pytest.raises(LvsError, match="--deck-file conflicts with request.deck_file"):
        run_lvs(json.dumps(request), deck_file=str(tmp_path / "other.py"))
    with pytest.raises(LvsError, match="could not be imported: RuntimeError"):
        run_lvs(
            json.dumps(
                {
                    **request,
                    "deck_file": _write(
                        tmp_path / "broken.py", "raise RuntimeError('x')\n"
                    ),
                }
            )
        )
    with pytest.raises(LvsError, match="--deck-file not found"):
        run_lvs(json.dumps({**request, "deck_file": str(tmp_path / "nope.py")}))
    assert registered_deck("invfin") is None


def test_lvs_backend_batch_is_refused_for_a_deck_module(tmp_path, capsys):
    gds, deck, ref = _finfet_inputs(tmp_path)
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "deck_file": deck,
                "layout": {"file": gds, "top": "INV"},
                "reference": {"netlist": ref, "top": "INV"},
            }
        )
    )
    assert "--deck-file deck module" in _cli_error(
        ["lvs", str(request), "--deck-file", deck, "--backend", "batch"], capsys
    )
    assert "deck_file cannot be forwarded by --backend batch" in _cli_error(
        ["lvs", str(request), "--backend", "batch"], capsys
    )
