"""The deck snippet of ``docs/cli/pex.md``'s "A kept deck names its DUT
relative to the deck itself" section (issue #10874) is run as documented.

The section's ``python`` blocks are read out of the guide and executed with
``$KLT_PEX_ARTIFACTS_DIR`` and ``$KLT_PEX_NETLIST`` set the way ``klt pex
--measure-command`` sets them (both absolute). What the section states about
the result is then what the code does: the deck names its DUT relative to the
deck's own directory and carries no client path, the stager the
``remote``/``batch`` backends use resolves the DUT beside the deck and
rewrites only the staged copy, and a report's digests are of the files as
they lie on disk. The relative form also has to resolve when ``--outdir``
goes through a symlink, and the documented ``klt sim`` call has to write its
report under the deck's directory, not the caller's.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools import sim_staging
from klayout_tools.cli import main

_GUIDE = Path(__file__).resolve().parent.parent / "docs" / "cli" / "pex.md"
_SECTION = "### A kept deck names its DUT relative to the deck itself"

# What the snippet's `my_block` instantiation is in the netlist a leg hands
# the command: two resistors to ground, so the `.op` is well posed.
_DUT = ".subckt my_block in out vdd 0\nR1 in 0 1k\nR2 out 0 1k\n.ends\n"


def _section() -> str:
    """The section's own text, from its heading to the next heading."""
    text = _GUIDE.read_text(encoding="utf-8")
    section = re.search(
        rf"^{re.escape(_SECTION)}[ \t]*\n(.*?)(?=^#{{1,3}} |\Z)",
        text,
        flags=re.MULTILINE | re.DOTALL,
    )
    assert section is not None, f"{_GUIDE}: missing {_SECTION!r}"
    return section[1]


def _blocks() -> list[str]:
    """The section's ``python`` blocks, in order."""
    return re.findall(
        r"^```python[ \t]*\n(.*?)^```[ \t]*$",
        _section(),
        flags=re.MULTILINE | re.DOTALL,
    )


def _stated_target() -> str:
    """The relative path the section's prose says the second block yields."""
    match = re.search(
        r"^That is `([^`]+)` for the deck above", _section(), re.MULTILINE
    )
    assert match is not None, f"{_GUIDE}: {_SECTION!r} states no relative path"
    return match[1]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def leg(tmp_path, monkeypatch):
    """One leg as ``klt pex`` hands it to the command: the netlist where
    ``-o`` put it (the ``--outdir`` root) and the per-side artifacts
    directory, both absolute in the environment."""
    outdir = tmp_path / "pex-out"
    netlist = outdir / "extracted.spice"
    netlist.parent.mkdir(parents=True)
    netlist.write_text(_DUT)
    artifacts_dir = outdir / "measure" / "schematic"
    artifacts_dir.mkdir(parents=True)
    monkeypatch.setenv("KLT_PEX_SIDE", "schematic")
    monkeypatch.setenv("KLT_PEX_NETLIST", str(netlist))
    monkeypatch.setenv("KLT_PEX_ARTIFACTS_DIR", str(artifacts_dir))
    return outdir, netlist


def _snippet(blocks: int = 1) -> dict:
    """The namespace after the section's first ``blocks`` python blocks ran."""
    namespace: dict = {"__name__": "pex_deck_snippet"}
    for block in _blocks()[:blocks]:
        exec(compile(block, str(_GUIDE), "exec"), namespace)  # noqa: S102
    return namespace


@pytest.fixture
def linked_leg(tmp_path, monkeypatch):
    """A leg run as ``--outdir link/o5 -o ex5.spice``, where ``link`` points
    into another directory tree of a different depth."""
    caller = tmp_path / "caller"
    real = tmp_path / "scratch" / "deep" / "real"
    caller.mkdir()
    real.mkdir(parents=True)
    (caller / "link").symlink_to(real, target_is_directory=True)
    netlist = caller / "ex5.spice"
    netlist.write_text(_DUT)
    artifacts_dir = caller / "link" / "o5" / "measure" / "schematic"
    artifacts_dir.mkdir(parents=True)
    monkeypatch.chdir(caller)
    monkeypatch.setenv("KLT_PEX_SIDE", "schematic")
    monkeypatch.setenv("KLT_PEX_NETLIST", str(netlist))
    monkeypatch.setenv("KLT_PEX_ARTIFACTS_DIR", str(artifacts_dir))
    return caller, netlist


def _include_in_place(namespace: dict) -> Path:
    """The deck rewritten to include the netlist where it was left."""
    deck = namespace["deck"]
    deck.write_text(
        deck.read_text().replace(
            '.include "dut.spice"', f'.include "{namespace["target"]}"'
        )
    )
    return deck


def _run_request(namespace: dict, monkeypatch, capsys) -> list[str]:
    """Execute the section's third block, its ``klt`` child run in-process,
    and return the argv it spawned."""
    spawned: list[str] = []
    spawn = subprocess.run

    def run(argv, **kwargs):
        if argv[0] != "klt":  # the engine `klt sim` itself starts
            return spawn(argv, **kwargs)
        assert kwargs["stdout"] == subprocess.PIPE
        spawned.extend(argv)
        capsys.readouterr()
        code = main([*argv[1:], "--backend", "local"])
        return subprocess.CompletedProcess(argv, code, capsys.readouterr().out)

    monkeypatch.setattr(subprocess, "run", run)
    exec(compile(_blocks()[2], str(_GUIDE), "exec"), namespace)  # noqa: S102
    return spawned


def test_deck_snippet_names_the_dut_relative_to_the_deck(leg):
    outdir, netlist = leg
    namespace = _snippet()

    deck = namespace["deck"]
    assert deck == outdir / "measure" / "schematic" / "op-point" / "deck.spice"
    text = deck.read_text()
    assert '.include "dut.spice"' in text
    assert str(outdir) not in text
    assert (deck.parent / "dut.spice").read_bytes() == netlist.read_bytes()
    assert json.loads(namespace["request"].read_text())["netlist"] == "deck.spice"


def test_staging_resolves_the_dut_beside_the_deck_and_rewrites_only_the_copy(
    leg,
):
    _, netlist = leg
    namespace = _snippet()

    deck = namespace["deck"]
    dut = deck.parent / "dut.spice"
    written = deck.read_bytes()
    staged = sim_staging.stage_netlist(str(deck), netlist_staged_name="netlist.cir")

    assert [item.staged_name for item in staged.files] == ["netlist.cir", "dut.spice"]
    assert staged.includes[0].local_path == str(dut)
    assert '.include "dut.spice"' in staged.netlist.content
    assert str(netlist) not in staged.netlist.content
    assert deck.read_bytes() == written
    entries = sim_staging.netlist_closure({}, str(deck))
    assert [entry["sha256"] for entry in entries] == [_sha(deck), _sha(dut)]


def test_relative_target_is_taken_from_the_decks_own_directory(leg):
    _, netlist = leg
    namespace = _snippet(blocks=2)

    target = namespace["target"]
    assert target == "../../../extracted.spice" == _stated_target()
    deck = _include_in_place(namespace)
    staged = sim_staging.stage_netlist(str(deck), netlist_staged_name="netlist.cir")

    assert [item.staged_name for item in staged.files] == [
        "netlist.cir",
        "extracted.spice",
    ]
    assert staged.includes[0].local_path == str(netlist)
    assert '.include "extracted.spice"' in staged.netlist.content


def test_relative_target_resolves_through_a_symlinked_outdir(linked_leg):
    _, netlist = linked_leg
    namespace = _snippet(blocks=2)

    deck = _include_in_place(namespace)
    target = namespace["target"]
    # ngspice's rule: the OS follows `..` through the real directories.
    assert os.path.isfile(os.path.join(deck.parent, target))
    # The stager's rule: `..` is removed from the spelled path.
    staged = sim_staging.stage_netlist(str(deck), netlist_staged_name="netlist.cir")
    assert staged.includes[0].local_path == os.path.realpath(netlist)
    entries = sim_staging.netlist_closure({}, str(deck))
    assert [entry["sha256"] for entry in entries] == [_sha(deck), _sha(netlist)]


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="needs ngspice")
def test_documented_sim_call_writes_beside_the_deck_through_a_symlink(
    linked_leg, monkeypatch, capsys
):
    caller, netlist = linked_leg
    namespace = _snippet(blocks=2)
    deck = _include_in_place(namespace)
    before = sorted(path.name for path in caller.iterdir())

    argv = _run_request(namespace, monkeypatch, capsys)

    output = argv[argv.index("-o") + 1]
    assert os.path.isabs(output)
    assert output == str(namespace["run"] / "sim")
    assert (namespace["run"] / "sim" / "report.json").is_file()
    assert sorted(path.name for path in caller.iterdir()) == before
    report = namespace["report"]
    assert report["status"] == "pass"
    assert [entry["sha256"] for entry in report["environment"]["netlist_closure"]] == [
        _sha(deck),
        _sha(netlist),
    ]


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="needs ngspice")
def test_report_digests_pin_the_deck_and_dut_as_they_lie_on_disk(
    leg, tmp_path, monkeypatch, capsys
):
    namespace = _snippet()

    deck = namespace["deck"]
    dut = deck.parent / "dut.spice"
    _run_request(namespace, monkeypatch, capsys)
    report = namespace["report"]
    environment = report["environment"]
    assert report["status"] == "pass"
    assert environment["netlist_sha256"] == _sha(deck)
    assert report["provenance"]["input"]["content_hash"] == f"sha256:{_sha(deck)}"
    assert [entry["sha256"] for entry in environment["netlist_closure"]] == [
        _sha(deck),
        _sha(dut),
    ]

    # Shared byte for byte outside its checkout: --check verifies the kept
    # deck against the files it is named.
    shared = tmp_path / "shared"
    shutil.copytree(namespace["run"], shared)
    assert (
        main(
            [
                "sim",
                "--check",
                str(shared / "sim" / "report.json"),
                "--netlist-at",
                f"0={shared / 'deck.spice'}",
                "--netlist-at",
                f"1={shared / 'dut.spice'}",
                "--format",
                "json",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["status"] == "match"
