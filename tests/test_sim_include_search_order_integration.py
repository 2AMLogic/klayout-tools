"""A nested relative ``.include`` resolves the way ngspice loads it, on every
``klt sim`` path (issue #10229).

Measured on ngspice 46 and 47: the engine keeps the directory of every file
it has read so far, in read order (the deck's first, each included file's as
its directive is met), and resolves a relative target by trying the working
directory, then those directories in order, loading the first file that
exists. The stager, the per-instance mismatch gated copy and the engine must
therefore agree on which file a name like ``deep/inner.cir`` inside
``sub/frag.cir`` names when a copy sits beside the netlist as well as beside
the fragment -- and on which one it names when a copy sits in a directory an
earlier sibling include brought.

Nothing here touches a network or a backend: the "staged off-host" path is
the stager's own output materialised into a job directory.
"""

from __future__ import annotations

import os
import re
import subprocess

import pytest

from helpers.sim_include_search_fixtures import _siblings, _stage, _tree
from helpers.tool_probes import requires_ngspice
from klayout_tools import sim
from klayout_tools import sim_netlist_includes as ni


def _materialize(files, job_dir):
    """The executing host's job directory after the upload."""
    for item in files:
        data = (
            item.content.encode("utf-8")
            if item.content is not None
            else open(item.local_path, "rb").read()
        )
        (job_dir / item.staged_name).write_bytes(data)


def _gated(body, exclude="xm1"):
    return sim._maybe_gate_instances(
        str(body),
        {"instances": {"exclude": [exclude]}},
        {"vary": "mismatch"},
        "sky130A",
        backend="local",
        explicit_points=False,
        gate_context=([], None, lambda ref: None),
    )[0]


def _loaded_closure(deck: str) -> list[str]:
    """Every file ngspice loads for ``deck``, in read order, as the circuit
    it carries (directive lines dropped: a relocated or staged copy carries
    other spellings of them). The rule is the engine's, written out again
    here: a directory joins the search list when a file in it is read, an
    include is read as its directive is met, and the working directory and
    the klt-owned corner deck's directory hold no netlist file."""
    loaded: list[str] = []
    read: list[str] = []

    def walk(path: str) -> None:
        text = open(path, encoding="utf-8", errors="surrogateescape").read()
        directory = os.path.dirname(os.path.abspath(path))
        if directory not in read:
            read.append(directory)
        loaded.append(
            "".join(
                line + "\n"
                for line in text.split("\n")
                if not re.match(r"^\s*\.inc(?:lude)?\s", line, re.IGNORECASE)
            )
        )
        for line in text.split("\n"):
            match = re.match(r"^\s*\.inc(?:lude)?\s+(\S+)", line, re.IGNORECASE)
            if match is None:
                continue
            target = match.group(1).strip("\"'")
            if os.path.isabs(target):
                hit = target
            else:
                hit = next(
                    os.path.join(d, target)
                    for d in read
                    if os.path.isfile(os.path.join(d, target))
                )
            walk(os.path.abspath(hit))

    walk(deck)
    return loaded


def _staged_deck(netlist, job_dir):
    job_dir.mkdir()
    _materialize(_stage(netlist).files, job_dir)
    return str(job_dir / "netlist.cir")


def test_ungated_gated_and_staged_decks_load_the_same_files(tmp_path):
    body = _tree(tmp_path)

    ungated = _loaded_closure(str(body))
    gated = _loaded_closure(_gated(body))
    staged = _loaded_closure(_staged_deck(body, tmp_path / "job"))

    assert gated[1:] == staged[1:] == ungated[1:]
    assert any("RVAL=1k" in text for text in ungated[1:])
    assert not any("RVAL=2k" in text for text in ungated + gated + staged)
    assert "klt_mmoff_XM1" in gated[0] and "klt_mmoff_XM1" not in ungated[0]


def test_ungated_gated_and_staged_decks_agree_on_an_earlier_siblings_directory(
    tmp_path,
):
    netlist = _siblings(tmp_path, carrier_last=True)

    (tmp_path / "scratch").mkdir()
    relocated = ni.absolutize_closure(
        str(netlist),
        netlist.read_text(),
        str(tmp_path / "scratch"),
        top_name="gated.cir",
    )

    closures = [
        _loaded_closure(deck)
        for deck in (str(netlist), relocated, _staged_deck(netlist, tmp_path / "job"))
    ]

    assert closures[0][1:] == closures[1][1:] == closures[2][1:]
    assert any("through the sibling" in text for text in closures[0])
    assert not any("beside the carrier" in text for text in sum(closures, []))


def test_gated_copy_is_refused_when_the_closure_cannot_be_loaded(tmp_path):
    body = _tree(tmp_path, frag=".include vanished.cir\n")

    with pytest.raises(sim.SimError) as excinfo:
        _gated(body)

    message = str(excinfo.value)
    assert "request.monte_carlo.instances" in message
    assert "'vanished.cir'" in message and "sub/frag.cir" in message


def _op_current(deck: str, corner_dir, seed: int, source: str = "vd") -> float:
    """``i(<source>)`` of one sample: the engine's own deck for the corner,
    run as ``klt sim`` runs it (``cwd=corner_dir``, the deck in
    ``corner_dir``)."""
    corner_dir.mkdir(parents=True, exist_ok=True)
    (corner_dir / "corner.cir").write_text(
        f"* corner\n.options seed={seed}\n.include {deck}\n.op\n"
        f".print op i({source})\n.end\n"
    )
    result = subprocess.run(
        ["ngspice", "-b", "corner.cir", "-o", "out.txt"],
        cwd=corner_dir,
        capture_output=True,
        text=True,
        timeout=120,
    )
    output = (corner_dir / "out.txt").read_text()
    assert result.returncode == 0, output
    match = re.search(rf"{source}#branch\s+([-+0-9.eE]+)", output)
    assert match is not None, output
    return float(match.group(1))


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("seed", [1, 2])
def test_ungated_gated_and_staged_runs_measure_the_same_sample(tmp_path, seed):
    """The engine itself, on the issue's layout: the deck-side 1k copy (not
    the carrier's 2k) and the body-only ``common.cir`` are what all three
    paths simulate, sample for sample."""
    body = _tree(tmp_path)
    decks = {
        "ungated": str(body),
        "gated": _gated(body),
        "staged": _staged_deck(body, tmp_path / "job"),
    }

    currents = {
        name: _op_current(deck, tmp_path / f"corner-{name}", seed)
        for name, deck in decks.items()
    }

    assert len(set(currents.values())) == 1, currents
    # 1 V across RVAL*(1 +- 0.1 agauss): the 1k deck-side copy, never the 2k one
    assert 0.75e-3 < abs(currents["ungated"]) < 1.35e-3
    (tmp_path / "deep" / "inner.cir").unlink()
    carrier_only = _op_current(str(body), tmp_path / "corner-carrier", seed)
    assert abs(carrier_only - currents["ungated"]) > 0.2e-3
    other_seed = _op_current(decks["staged"], tmp_path / "corner-seed", seed + 1)
    assert abs(other_seed - currents["ungated"]) > 1e-9


def _measurable_siblings(tmp_path, *, carrier_last: bool):
    """``_siblings`` with the two copies telling apart: the sibling's is 50k,
    the carrier's 20k, and an ``XR1`` the gate can wrap."""
    netlist = _siblings(tmp_path, carrier_last=carrier_last)
    netlist.write_text(
        netlist.read_text()
        + "V1 d 0 1\nXR1 d 0 rload\n.subckt rload a b\nR1 a b {RVAL}\n.ends\n"
    )
    (tmp_path / "x" / "inner.cir").write_text(".param RVAL=50k\n")
    (tmp_path / "a" / "inner.cir").write_text(".param RVAL=20k\n")
    return netlist


@requires_ngspice(min_major=46)
def test_the_engine_searches_an_earlier_siblings_directory_first(tmp_path):
    """The rule is the engine's, not klt's invention: with ``x/sibling.cir``
    read first, ngspice itself loads ``x/inner.cir`` (50k) for a directive
    carried by ``a/b.cir``, and the gated and staged paths agree; with the
    sibling read after, the carrier's own 20k copy is loaded."""
    first = _measurable_siblings(tmp_path / "first", carrier_last=True)
    decks = {
        "ungated": str(first),
        "gated": _gated(first, exclude="xr1"),
        "staged": _staged_deck(first, tmp_path / "job"),
    }
    currents = {
        name: _op_current(deck, tmp_path / f"corner-{name}", 1, source="v1")
        for name, deck in decks.items()
    }

    assert len(set(currents.values())) == 1, currents
    assert currents["ungated"] == pytest.approx(-1 / 50e3, rel=1e-6)
    later = _measurable_siblings(tmp_path / "later", carrier_last=False)
    assert _op_current(
        str(later), tmp_path / "corner-later", 1, source="v1"
    ) == pytest.approx(-1 / 20e3, rel=1e-6)
