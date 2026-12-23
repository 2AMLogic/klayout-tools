"""Where `klt pex --extract-only` writes its netlist when `-o` is omitted
(issue #10369).

`klt extract`'s default is `<layout>` with its extension replaced by
`.spice`, which is where a committed `klt extract --parasitics -o
<layout>.spice` signoff netlist conventionally sits. An extraction-only pass
run as a prep step used to overwrite it -- silently, and with fewer pins
whenever `--pins` names a subset of the promoted ones. The netlist now goes
to `<outdir>/<layout-stem>_pex.spice`, under both engines, with an explicit
`-o` and every measured mode unchanged.

A sibling of the other `tests/test_pex_*.py` modules (file-size ratchet: new
files stay at or under 500 lines); the shared layout fixtures come from
`tests/test_pex.py`, and the runset-engine route reuses the faked `klayout`
subprocess of `tests/test_extract_runset.py`.
"""

# ruff: noqa: F401, F811
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from klayout_tools._digest import content_hash
from klayout_tools.cli import main
from klayout_tools.pex import run_pex
from klayout_tools.pex_runset import PexRunset
from test_extract_runset import _inputs
from test_extract_runset import fake_klayout as fake_klayout
from test_pex import resistor_layout, resistor_layout_promoted_taps

# --- where the extraction-only netlist is written (issue #10369) -----------


def _sha256(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _subckt_header(path) -> str:
    """The netlist's `.SUBCKT` header line, as written."""
    for line in Path(path).read_text().splitlines():
        if line.upper().startswith(".SUBCKT"):
            return line
    raise AssertionError(f"{path} declares no .SUBCKT")


def _pex_netlist(outdir, layout) -> Path:
    """The extraction-only artifact: `<outdir>/<layout-stem>_pex.spice`."""
    return Path(outdir) / f"{Path(layout).stem}_pex.spice"


def _signoff_netlist(capsys, layout) -> tuple[Path, bytes, str]:
    """`<layout>.spice` as a committed `klt extract --parasitics` signoff
    netlist: written through the CLI, returned with its bytes and hash."""
    signoff = Path(layout).with_suffix(".spice")
    assert (
        main(
            [
                "extract",
                layout,
                "--deck",
                "sky130",
                "--parasitics",
                "-o",
                str(signoff),
                "--format",
                "json",
            ]
        )
        == 0
    )
    extract_report = json.loads(capsys.readouterr().out)
    committed = signoff.read_bytes()
    assert _sha256(signoff) == extract_report["netlist_sha256"]
    return signoff, committed, extract_report["netlist_sha256"]


def _extract_only_cli(capsys, layout, *extra) -> tuple[int, dict]:
    """One `klt pex --extract-only` with no `-o`: `(exit code, JSON report)`."""
    exit_code = main(
        [
            "pex",
            layout,
            "--deck",
            "sky130",
            "--extract-only",
            "--format",
            "json",
            *extra,
        ]
    )
    return exit_code, json.loads(capsys.readouterr().out)


def test_cli_pex_extract_only_without_output_leaves_the_committed_extract_netlist(
    tmp_path, resistor_layout_promoted_taps, capsys
):
    """Issue #10369: `klt pex --extract-only` with no `-o` wrote its netlist
    to `<layout>.spice` -- the path a committed `klt extract` signoff netlist
    occupies -- and, with `--pins` naming a subset of the promoted pins,
    replaced it with one that lacks the rest. The signoff artifact must be
    byte-identical afterwards; the generated PEX netlist carries only the
    declared pins, under the work directory."""
    signoff, committed, committed_sha = _signoff_netlist(
        capsys, resistor_layout_promoted_taps
    )
    assert _subckt_header(signoff) == ".SUBCKT RES RA RB VSUB VNW"
    reference = tmp_path / "reference.spice"
    reference.write_text(".SUBCKT RES RA RB\nR1 RA RB 289.2\n.ENDS RES\n")

    exit_code, report = _extract_only_cli(
        capsys,
        resistor_layout_promoted_taps,
        "--reference-netlist",
        str(reference),
        "--pins",
        "RA,RB",
    )

    assert signoff.read_bytes() == committed
    assert _sha256(signoff) == committed_sha
    assert _subckt_header(signoff) == ".SUBCKT RES RA RB VSUB VNW"
    pex_netlist = _pex_netlist(tmp_path / ".klt" / "pex", resistor_layout_promoted_taps)
    assert pex_netlist.is_file()
    assert _subckt_header(pex_netlist) == ".SUBCKT RES RA RB"
    assert report["extraction"]["netlist_sha256"] == _sha256(pex_netlist)
    assert exit_code == 4
    assert report["status"] == "not_checked"
    assert report["measurement"]["mode"] == "extract-only"
    assert report["testbenches"] == []
    assert report["delta"] == []
    assert report["reference_netlist_sha256"] == content_hash(str(reference))
    assert report["model_mismatch"] is None


def test_cli_pex_extract_only_without_signoff_artifact_writes_no_sibling(
    tmp_path, resistor_layout_promoted_taps, capsys
):
    """With no committed extraction beside the layout, an extraction-only run
    without `-o` creates `<outdir>/<layout-stem>_pex.spice` under the default
    `.klt/pex/` and no `<layout>.spice` at all."""
    exit_code, report = _extract_only_cli(capsys, resistor_layout_promoted_taps)

    assert exit_code == 4
    pex_netlist = _pex_netlist(tmp_path / ".klt" / "pex", resistor_layout_promoted_taps)
    assert pex_netlist.is_file()
    assert not Path(resistor_layout_promoted_taps).with_suffix(".spice").exists()


def test_cli_pex_extract_only_outdir_stays_distinct_from_the_signoff_netlist(
    tmp_path, resistor_layout_promoted_taps, capsys
):
    """An explicit `--outdir` selects the artifact directory. Even when it is
    the layout's own directory -- where the signoff netlist lives too -- the
    `_pex` stem keeps the two files apart."""
    layout = resistor_layout_promoted_taps
    signoff, committed, _ = _signoff_netlist(capsys, layout)

    exit_code, report = _extract_only_cli(capsys, layout, "--outdir", str(tmp_path))

    assert exit_code == 4
    pex_netlist = _pex_netlist(tmp_path, layout)
    assert pex_netlist.is_file()
    assert pex_netlist != signoff
    assert signoff.read_bytes() == committed
    assert report["extraction"]["netlist_sha256"] == _sha256(pex_netlist)


def test_cli_pex_extract_only_explicit_output_wins(
    tmp_path, resistor_layout_promoted_taps, capsys
):
    """`-o` is written exactly where it points, and no `_pex.spice` artifact
    is created beside it."""
    explicit = tmp_path / "chosen" / "netlist.spice"
    exit_code, report = _extract_only_cli(
        capsys,
        resistor_layout_promoted_taps,
        "-o",
        str(explicit),
        "--outdir",
        str(tmp_path / "art"),
    )

    assert exit_code == 4
    assert explicit.is_file()
    assert _subckt_header(explicit).upper().startswith(".SUBCKT RES ")
    assert not _pex_netlist(tmp_path / "art", resistor_layout_promoted_taps).exists()
    assert not Path(resistor_layout_promoted_taps).with_suffix(".spice").exists()
    assert report["extraction"]["netlist_sha256"] == _sha256(explicit)


def test_run_pex_extract_only_without_output_uses_the_work_directory(
    tmp_path, resistor_layout_promoted_taps
):
    """The Python API has the CLI's omitted-output behaviour: no `output`
    lands the netlist under `artifacts_dir`, else under `.klt/pex/` beside
    the layout, and the report's hash identifies that file."""
    layout = resistor_layout_promoted_taps
    report = run_pex(layout, [], "sky130", extract_only=True)
    implicit = _pex_netlist(tmp_path / ".klt" / "pex", layout)
    assert implicit.is_file()
    assert report["extraction"]["netlist_sha256"] == _sha256(implicit)

    report = run_pex(
        layout, [], "sky130", artifacts_dir=str(tmp_path / "art"), extract_only=True
    )
    explicit_outdir = _pex_netlist(tmp_path / "art", layout)
    assert explicit_outdir.is_file()
    assert report["extraction"]["netlist_sha256"] == _sha256(explicit_outdir)
    assert not Path(layout).with_suffix(".spice").exists()


def test_run_pex_extract_only_resolves_the_artifact_at_the_shared_entry_point(
    tmp_path, resistor_layout, monkeypatch
):
    """The destination is resolved once, at the shared entry point, and only
    for extraction-only: an explicit `-o` passes through untouched, and a
    measured mode that names no `-o` still hands `klt extract` its own
    default."""
    import klayout_tools.pex as pex_module

    class _ReachedExtraction(Exception):
        pass

    seen: dict = {}

    def fake_extract_every_top(_layout, _deck, _tops, *, output, **_kwargs):
        seen["output"] = output
        raise _ReachedExtraction

    monkeypatch.setattr(pex_module, "extract_every_top", fake_extract_every_top)
    outdir = str(tmp_path / "art")
    artifact = _pex_netlist(outdir, resistor_layout)

    with pytest.raises(_ReachedExtraction):
        run_pex(resistor_layout, [], "sky130", artifacts_dir=outdir, extract_only=True)
    assert seen["output"] == str(artifact)

    with pytest.raises(_ReachedExtraction):
        run_pex(
            resistor_layout,
            [],
            "sky130",
            output=str(tmp_path / "chosen.spice"),
            artifacts_dir=outdir,
            extract_only=True,
        )
    assert seen["output"] == str(tmp_path / "chosen.spice")

    reference = tmp_path / "reference.spice"
    reference.write_text(".SUBCKT RES RA RB\nR1 RA RB 289.2\n.ENDS RES\n")
    with pytest.raises(_ReachedExtraction):
        run_pex(
            resistor_layout,
            [],
            "sky130",
            measure_command=["true"],
            reference_netlist=str(reference),
            artifacts_dir=outdir,
        )
    assert seen["output"] is None


def test_run_pex_extract_only_runset_engine_uses_the_work_directory(
    tmp_path, fake_klayout
):
    """The runset engine route (`--engine klayout-runset`, no `--deck`) shares
    the policy: the netlist is the PEX artifact under the work directory, and
    no sibling `<layout>.spice` is written."""
    gds, deck_file = _inputs(tmp_path)
    report = run_pex(
        gds, [], None, runset=PexRunset(deck_file=deck_file), extract_only=True
    )

    assert report["extraction"]["engine"] == "klayout-runset"
    artifact = _pex_netlist(tmp_path / ".klt" / "pex", gds)
    assert artifact.is_file()
    assert not (tmp_path / "l.spice").exists()
    assert report["extraction"]["netlist_sha256"] == _sha256(artifact)


def test_cli_pex_extract_only_names_the_artifact_in_the_report(
    tmp_path, resistor_layout_promoted_taps, capsys
):
    """Inside a repository the report's `netlist` envelope is the actual PEX
    output -- an output, so `.klt/`'s ignore status does not make it
    `external` -- bound to `extraction.netlist_sha256`, and the text
    rendering points at the same file."""
    (tmp_path / ".git").mkdir()
    layout = resistor_layout_promoted_taps

    exit_code, report = _extract_only_cli(capsys, layout)

    artifact = _pex_netlist(tmp_path / ".klt" / "pex", layout)
    assert exit_code == 4
    assert report["netlist"] == {"path": ".klt/pex/res_taps_pex.spice", "scope": "repo"}
    assert report["extraction"]["netlist_sha256"] == _sha256(artifact)

    assert main(["pex", layout, "--deck", "sky130", "--extract-only"]) == 4
    assert "netlist: .klt/pex/res_taps_pex.spice\n" in capsys.readouterr().out


def test_cli_pex_extract_only_rerun_regenerates_its_own_artifact(
    tmp_path, resistor_layout_promoted_taps, capsys
):
    """Re-running the same extraction-only command rewrites the PEX artifact
    in place rather than refusing or writing a second file."""
    _exit_code, _report = _extract_only_cli(capsys, resistor_layout_promoted_taps)
    artifact = _pex_netlist(tmp_path / ".klt" / "pex", resistor_layout_promoted_taps)
    first = artifact.read_bytes()
    artifact.write_text("* edited between runs\n")

    exit_code, report = _extract_only_cli(capsys, resistor_layout_promoted_taps)

    assert exit_code == 4
    assert artifact.read_bytes() == first
    assert sorted(p.name for p in artifact.parent.iterdir()) == [artifact.name]
    assert report["extraction"]["netlist_sha256"] == _sha256(artifact)
