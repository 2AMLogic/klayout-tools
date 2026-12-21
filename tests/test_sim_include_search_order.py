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

from helpers.tool_probes import requires_ngspice
from klayout_tools import sim
from klayout_tools import sim_netlist_includes as ni
from klayout_tools import sim_staging as st

FRAG = (
    "* frag\n"
    ".inc deep/inner.cir\n"
    ".include common.cir\n"
    ".subckt dut d g s b\n"
    "R1 d s {RVAL*COMMON*(1+0.1*agauss(0,1,3))}\n"
    ".ends\n"
)
BODY = '* body\n.include "sub/frag.cir"\nXM1 d g 0 0 dut\nVg g 0 0\nVd d 0 1\n.end\n'


def _write(root, name: str, text: str):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _tree(tmp_path, *, frag: str = FRAG):
    """The issue's layout: the netlist includes ``sub/frag.cir``, which names
    ``deep/inner.cir`` -- a copy beside the netlist (1k) and one beside the
    carrier (2k) -- and ``common.cir``, which exists only beside the netlist."""
    body = _write(tmp_path, "body.cir", BODY)
    _write(tmp_path, "sub/frag.cir", frag)
    _write(tmp_path, "deep/inner.cir", ".param RVAL=1k\n")
    _write(tmp_path, "sub/deep/inner.cir", ".param RVAL=2k\n")
    _write(tmp_path, "common.cir", ".param COMMON=1\n")
    return body


def _chain(tmp_path):
    """tb.cir -> a/mid.cir -> b/leaf.cir -> inner.cir, with a copy of
    ``inner.cir`` beside the netlist, beside ``mid`` and beside ``leaf``."""
    netlist = _write(tmp_path, "tb.cir", '.include "a/mid.cir"\n')
    _write(tmp_path, "a/mid.cir", '.include "../b/leaf.cir"\n')
    _write(tmp_path, "b/leaf.cir", '.include "inner.cir"\n')
    for name in ("inner.cir", "a/inner.cir", "b/inner.cir"):
        _write(tmp_path, name, f"* {name}\n")
    return netlist


def _siblings(tmp_path, *, carrier_last: bool):
    """A netlist including ``x/sibling.cir`` and ``a/b.cir`` (in the order
    ``carrier_last`` picks), ``b.cir`` naming ``inner.cir``, a copy of which
    sits in ``x/`` and in ``a/``: x/ is read before b.cir only when the
    sibling comes first."""
    includes = (
        ["a/b.cir", "x/sibling.cir"]
        if not carrier_last
        else [
            "x/sibling.cir",
            "a/b.cir",
        ]
    )
    netlist = _write(tmp_path, "tb.cir", "".join(f".include {i}\n" for i in includes))
    _write(tmp_path, "x/sibling.cir", "* sibling\n.param sib=1\n")
    _write(tmp_path, "a/b.cir", '.include "inner.cir"\n')
    _write(tmp_path, "x/inner.cir", "* through the sibling\n")
    _write(tmp_path, "a/inner.cir", "* beside the carrier\n")
    return netlist


def _by_name(staged):
    return {item.staged_name: item for item in staged.files}


def _stage(netlist):
    return st.stage_netlist(str(netlist), netlist_staged_name="netlist.cir")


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


# --------------------------------------------------------------------------- #
# The stager
# --------------------------------------------------------------------------- #


def test_stager_takes_the_copy_beside_the_netlist_over_the_carriers(tmp_path):
    """The netlist's directory is read before the fragment's, so the
    deck-side ``deep/inner.cir`` is the one simulated -- and staged."""
    body = _tree(tmp_path)

    staged = _stage(body)

    inner = _by_name(staged)["inner.cir"]
    assert inner.local_path == str(tmp_path / "deep" / "inner.cir")
    assert len(staged.includes) == 3  # frag, the deck-side inner, common


def test_stager_stages_a_nested_target_that_exists_only_beside_the_netlist(tmp_path):
    """Before the rule, the stager looked beside the fragment only and
    refused the closure; ngspice finds ``common.cir`` beside the netlist."""
    body = _tree(tmp_path)

    staged = _stage(body)

    common = _by_name(staged)["common.cir"]
    assert common.local_path == str(tmp_path / "common.cir")


def test_stager_searches_the_directories_read_so_far_in_read_order(tmp_path):
    """Each copy is reached only once the directories read before it hold
    none: beside the netlist, beside ``mid`` (read before ``leaf``), then
    beside ``leaf`` itself."""
    netlist = _chain(tmp_path)

    def staged_inner():
        return _by_name(_stage(netlist))["inner.cir"].local_path

    assert staged_inner() == str(tmp_path / "inner.cir")
    os.remove(tmp_path / "inner.cir")
    assert staged_inner() == str(tmp_path / "a" / "inner.cir")
    os.remove(tmp_path / "a" / "inner.cir")
    assert staged_inner() == str(tmp_path / "b" / "inner.cir")
    os.remove(tmp_path / "b" / "inner.cir")
    with pytest.raises(st.IncludeStagingError, match="b/leaf.cir"):
        _stage(netlist)


def test_stager_searches_a_directory_an_earlier_sibling_include_brought(tmp_path):
    """Not a stack: ``x/sibling.cir`` is read before ``a/b.cir``, so ``x/``
    is searched for ``b.cir``'s include before ``b.cir``'s own directory."""
    netlist = _siblings(tmp_path, carrier_last=True)

    staged = _stage(netlist)

    assert _by_name(staged)["inner.cir"].local_path == str(tmp_path / "x" / "inner.cir")


def test_stager_ignores_a_directory_a_later_sibling_include_brings(tmp_path):
    netlist = _siblings(tmp_path, carrier_last=False)
    os.remove(tmp_path / "a" / "inner.cir")

    with pytest.raises(st.IncludeStagingError, match="a/b.cir"):
        _stage(netlist)


def test_staged_closure_is_reported_breadth_first(tmp_path):
    """The walk is depth-first now; the reported order is what it was."""
    netlist = _write(
        tmp_path, "tb.cir", '.include "a.cir"\n.include "b.cir"\n.include "c.cir"\n'
    )
    _write(tmp_path, "a.cir", '.include "d.cir"\n')
    for name in ("b.cir", "c.cir", "d.cir"):
        _write(tmp_path, name, f"* {name}\n")

    staged = _stage(netlist)

    assert [item.staged_name for item in staged.includes] == [
        "a.cir",
        "b.cir",
        "c.cir",
        "d.cir",
    ]


def test_staged_closure_reports_the_file_ngspice_loads(tmp_path):
    body = _tree(tmp_path)

    closure = st.netlist_closure({}, str(body), repo_root=str(tmp_path))

    assert [entry["path"] for entry in closure] == [
        "body.cir",
        "sub/frag.cir",
        "deep/inner.cir",
        "common.cir",
    ]


def test_model_dependency_follows_the_same_order(tmp_path):
    """A model library's own ``.include`` is searched the same way: the copy
    beside the outer library, not the one beside the carrying model file."""
    _write(tmp_path, "body.spice", "R1 a b 1k\n")
    _write(tmp_path, "models/top.lib", '.include "sub/nested.spice"\n')
    _write(tmp_path, "models/sub/nested.spice", '.include "common.spice"\n')
    _write(tmp_path, "models/common.spice", "* outer\n")
    _write(tmp_path, "models/sub/common.spice", "* carrier\n")
    request = {
        "netlist": "body.spice",
        "models": {"lib": "models/top.lib"},
        "corners": {"process": ["tt"]},
        "options": {"stage_model_inputs": True},
    }

    job = st.stage_sim_job(
        request,
        str(tmp_path / "body.spice"),
        request_dir=str(tmp_path),
        netlist_staged_name="netlist.cir",
        backend="batch",
    )

    common = _by_name(job)["common.spice"]
    assert common.local_path == str(tmp_path / "models" / "common.spice")
    assert [asset.name for asset in job.model_assets] == [
        "top.lib",
        "nested.spice",
        "common.spice",
    ]


def test_sim_staging_docstring_states_the_measured_search_order():
    doc = " ".join(st.__doc__.split())
    assert "ngspice 46/47" in doc
    assert (
        "the working directory, then the directory of every file read so far in "
        "textual depth-first order, first existing file wins" in doc
    )
    assert "IncludeSearchPath" in doc


# --------------------------------------------------------------------------- #
# The gated copy's relocation
# --------------------------------------------------------------------------- #


def _lines(path):
    return open(path, encoding="utf-8").read().split("\n")


def _directives(path):
    return [line for line in _lines(path) if ni._NETLIST_INCLUDE_RE.match(line)]


def _target(line):
    match = ni._NETLIST_INCLUDE_RE.match(line)
    assert match is not None, line
    return ni._split_include_target(match)[1]


def test_relocation_rewrites_every_level_and_copies_only_what_carries_a_directive(
    tmp_path,
):
    body = _tree(tmp_path)
    dest = tmp_path / "scratch"
    dest.mkdir()
    before = {p: p.read_bytes() for p in tmp_path.rglob("*.cir")}

    top = ni.absolutize_closure(str(body), BODY, str(dest), top_name="gated.cir")

    assert top == str(dest / "gated.cir")
    (frag_directive,) = _directives(top)
    frag_copy = _target(frag_directive)
    assert frag_copy == str(dest / "1_frag.cir")
    inner, common = (_target(line) for line in _directives(frag_copy))
    assert inner == str(tmp_path / "deep" / "inner.cir")
    assert common == str(tmp_path / "common.cir")
    assert sorted(os.listdir(dest)) == ["1_frag.cir", "gated.cir"]
    # the user's files are never written
    assert {p: p.read_bytes() for p in before} == before


def test_relocation_follows_an_earlier_sibling_include(tmp_path):
    netlist = _siblings(tmp_path, carrier_last=True)
    dest = tmp_path / "scratch"
    dest.mkdir()

    top = ni.absolutize_closure(
        str(netlist), netlist.read_text(), str(dest), top_name="gated.cir"
    )

    _, b_directive = _directives(top)
    b_copy = _target(b_directive)
    assert _target(_directives(b_copy)[0]) == str(tmp_path / "x" / "inner.cir")


def test_relocation_leaves_absolute_env_and_tilde_targets_as_written(tmp_path):
    body = _write(tmp_path, "tb.cir", "")
    dest = tmp_path / "scratch"
    dest.mkdir()
    text = (
        ".include /abs/a.cir $ note\n"
        '.include "$PDK_ROOT/models/x.spice"\n'
        ".include ~/models/y.spice\n"
    )

    top = ni.absolutize_closure(str(body), text, str(dest), top_name="gated.cir")

    assert open(top).read() == text
    assert os.listdir(dest) == ["gated.cir"]


def test_relocation_refuses_a_target_that_resolves_nowhere(tmp_path):
    body = _tree(tmp_path, frag=".inc deep/inner.cir\n.include vanished.cir\n")
    dest = tmp_path / "scratch"
    dest.mkdir()

    with pytest.raises(ni.IncludeRelocationError) as excinfo:
        ni.absolutize_closure(str(body), BODY, str(dest), top_name="gated.cir")

    message = str(excinfo.value)
    assert "sub/frag.cir" in message and "line 2" in message
    assert "'vanished.cir'" in message
    assert str(tmp_path) in message and str(tmp_path / "sub") in message


def test_relocation_keeps_quoting_trailing_comments_and_crlf(tmp_path):
    body = _write(tmp_path, "tb.cir", "")
    sub = tmp_path / "sub dir"
    _write(tmp_path, "sub dir/frag.cir", "")
    (sub / "frag.cir").write_bytes(b"* frag\r\n.include inner.cir ; keep\r\n")
    _write(tmp_path, "sub dir/inner.cir", "* inner\n")
    dest = tmp_path / "scratch"
    dest.mkdir()

    top = ni.absolutize_closure(
        str(body),
        ".INC './sub dir/frag.cir' $ tail\r\nR1 a b 1k\r\n",
        str(dest),
        top_name="g",
    )

    assert open(top, "rb").read() == (
        f".INC '{dest / '1_frag.cir'}' $ tail\r\nR1 a b 1k\r\n".encode()
    )
    assert open(dest / "1_frag.cir", "rb").read() == (
        f'* frag\r\n.include "{sub / "inner.cir"}" ; keep\r\n'.encode()
    )


def test_relocation_terminates_on_a_cycle(tmp_path):
    body = _write(tmp_path, "tb.cir", '.include "a.cir"\n')
    _write(tmp_path, "a.cir", '.include "b.cir"\n')
    _write(tmp_path, "b.cir", '.include "a.cir"\n')
    dest = tmp_path / "scratch"
    dest.mkdir()

    top = ni.absolutize_closure(str(body), ".include a.cir\n", str(dest), top_name="g")

    a_copy = _target(_lines(top)[0])
    assert _target(_lines(_target(_lines(a_copy)[0]))[0]) == str(tmp_path / "a.cir")


def test_relocation_keeps_non_utf8_bytes(tmp_path):
    body = tmp_path / "tb.cir"
    body.write_bytes(b'* caf\xe9\n.include "frag.cir"\n')
    (tmp_path / "frag.cir").write_bytes(b'* caf\xe9\n.include "inner.cir"\n')
    (tmp_path / "inner.cir").write_bytes(b"* caf\xe9\n")
    dest = tmp_path / "scratch"
    dest.mkdir()
    top_text = body.read_bytes().decode("utf-8", errors="surrogateescape")

    top = ni.absolutize_closure(str(body), top_text, str(dest), top_name="g")

    assert open(top, "rb").read().startswith(b"* caf\xe9\n")
    assert open(dest / "1_frag.cir", "rb").read().startswith(b'* caf\xe9\n.include "')


# --------------------------------------------------------------------------- #
# The three paths agree on what the engine loads
# --------------------------------------------------------------------------- #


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
