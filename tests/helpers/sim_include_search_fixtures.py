"""Shared netlist layouts for include search-order regressions."""

from __future__ import annotations

import os
import re
import subprocess

from klayout_tools import sim_staging as st
from klayout_tools.sim_batch_contract import BATCH_NETLIST_FILENAME
from klayout_tools.sim_batch_netlist import BatchNetlist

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


def _stage_deck(netlist, job_dir):
    job_dir.mkdir()
    _materialize(_stage(netlist).files, job_dir)
    return str(job_dir / "netlist.cir")


#: A directive that names a file: ``.include``/``.inc``, or a two-token ``.lib``.
_FILE_DIRECTIVE = re.compile(
    r"^\s*\.(?:inc(?:lude)?\s+(\S+)|lib\s+(\S+)\s+\S+)", re.IGNORECASE
)


def _loaded_closure(deck: str) -> list[str]:
    """Every file ngspice loads for ``deck``, in read order, as the circuit
    it carries (directive lines dropped: a relocated or staged copy carries
    other spellings of them). The rule is the engine's, written out again
    here: a directory joins the search list when a file in it is read, an
    include is read as its directive is met, a ``$NAME`` that starts a target
    comes from the environment, and the working directory and the klt-owned
    corner deck's directory hold no netlist file."""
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
                if not _FILE_DIRECTIVE.match(line)
            )
        )
        for line in text.split("\n"):
            match = _FILE_DIRECTIVE.match(line)
            if match is None:
                continue
            target = (match.group(1) or match.group(2)).strip("\"'")
            if target.startswith("$"):
                name, _, rest = target[1:].partition("/")
                target = os.path.join(os.environ[name], rest)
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


def _model_job(body, root, *, captured, process=("tt",), models=None):
    """Stage ``body``'s model closure for ``corners.process`` and materialize
    the job under ``root``: ``(root, job)``."""
    request = {
        "models": {"lib": "models/top.lib"} if models is None else models,
        "corners": {"process": list(process)},
        "options": {"stage_model_inputs": True},
    }
    snapshot = (
        BatchNetlist.capture(request, str(body)).require_staged() if captured else None
    )
    job = st.stage_sim_job(
        request,
        str(body),
        request_dir=str(body.parent),
        netlist_staged_name=BATCH_NETLIST_FILENAME,
        backend="batch",
        captured_netlist=snapshot,
    )
    root.mkdir()
    _materialize(job.files, root)
    return root, job


def _staged_deck(root, job, sections, name="corner.cir"):
    """One corner's deck over the staged job, as `klt sim` writes it: the
    model ``.lib`` cards, then the staged netlist. The library is expanded
    after the complete body include has been read."""
    library = root / job.request["models"]["lib"]
    netlist = root / job.netlist.netlist.staged_name
    return _write(
        root,
        name,
        "".join(f'.lib "{library}" {section}\n' for section in sections)
        + f'.include "{netlist}"\n',
    )


def _deck(root, name, sections, library, netlist="body.cir"):
    """A corner deck: the model ``.lib`` cards, then the netlist."""
    return _write(
        root,
        name,
        "".join(f".lib {library} {section}\n" for section in sections)
        + f".include {netlist}\n",
    )


def _currents(tmp_path, decks, prefix):
    return [
        _op_current(str(deck), tmp_path / f"{prefix}{n}", 1)
        for n, deck in enumerate(decks)
    ]
