"""A shared table of include-search layouts, with the file ngspice loads for each.

Every layout is a small tree whose "probe" files carry the marker ``@@<n>@@``
(:data:`PROBE`). The tree is materialized once per *reader*. ngspice gets
``.param kltprobe = <n>`` (:func:`ohms`), which sets the resistor across ``Vd``,
so the current it measures names the file it loaded; a ``klt`` lookup gets the
card it reads (``.param <name>_mm``, a binned ``.model``, an element) with the
same ``<n>``. The lookup selects the file ngspice does when it reports the
``<n>`` the engine measured on the same tree.

The layouts are the ones issue #10657 and its reviews found: ordinary
directories, separators in directory names, symlinked ``.include`` and
``.lib``, ``..``, repeated files, a variable, a library section and a
``models.param_file``. The engine's answer is measured, never hard-coded, so
the table is checked against the installed ngspice first.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

#: Stands for the probe's number in a layout's files.
PROBE = re.compile(r"@@(\d+)@@")

#: ``Vd d 0 1`` across ``R9``: the probe makes ``i(Vd) = -1 / <n>``. A
#: ``source``d file is read as a deck, so its layout measures the title it
#: announces instead, with a plain resistor.
BODY = "Vd d 0 1\nR9 d 0 {kltprobe}\n"
PLAIN = "Vd d 0 1\nR9 d 0 1k\n"
EMPTY = "* empty\n"

#: A probe's text for one reader, given its number.
Probe = Callable[[int], str]


def ohms(number: int) -> str:
    """The probe as ngspice measures it (a file read twice may define it twice)."""
    return f".param kltprobe = {number}\n"


def title(number: int) -> str:
    """The probe as ngspice reads a ``source``d file: as a deck, by its title."""
    return f"* {number}\n"


def circuit(number: int) -> str:
    """The probe as an element reader sees it."""
    return f"R{number} d 0 {number}\nR{number}b n{number} d 1g\n"


def sigma(number: int) -> str:
    return f".param s{number}_mm = {number}\n"


def binned(number: int) -> str:
    return f".model n{number}.1 nmos lmin=0 lmax=1\n"


def library(body: str, section: str = "tt") -> str:
    return f".lib {section}\n{body}.endl {section}\n"


@dataclass(frozen=True)
class Layout:
    """One tree: ``files`` by relative name, ``links`` of ``(name, target)``,
    the deck's ``shape`` and the files a reader is not held to (by number).

    ``netlist``: the deck includes ``body.cir``. ``model``: it selects
    ``library``'s section first, then the netlist. ``param``: the parameter
    file comes first. ``source``: a control block ``source``s a probe.
    ``earlier``: a library whose ``tt`` section is selected before
    ``library``'s.
    """

    name: str
    files: dict[str, str]
    links: tuple[tuple[str, str], ...] = ()
    shape: str = "netlist"
    library: str = "m/top.lib"
    param_file: str = ""
    variable: str = ""
    skip: tuple[int, ...] = ()
    earlier: str = ""

    def write(self, root: Path, probe: Probe) -> None:
        """Materialize the tree under ``root``, each marker replaced by
        ``probe(<n>)``."""
        for name, text in self.files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(PROBE.sub(lambda m: probe(int(m.group(1))), text))
        for name, target in self.links:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).symlink_to(target)

    def deck(self, root: Path) -> str:
        """The corner deck `klt sim` writes, in a directory of its own."""
        cards = []
        if self.shape == "param":
            cards.append(f'.include "{root / self.param_file}"')
        if self.earlier:
            cards.append(f'.lib "{root / self.earlier}" tt')
        if self.shape in ("model", "param"):
            cards.append(f'.lib "{root / self.library}" tt')
        cards.append(f'.include "{root / "body.cir"}"')
        return "* corner\n" + "\n".join(cards) + "\n.op\n.print op i(Vd)\n.end\n"

    def measured(self, root: Path, corner: Path) -> int | None:
        """The ``<n>`` of the probe file ngspice loads for this layout, or
        ``None`` when it loads none (a missing file stops the run). Writes
        the tree for the engine."""
        self.write(root, title if self.shape == "source" else ohms)
        corner.mkdir(parents=True, exist_ok=True)
        (corner / "deck.cir").write_text(self.deck(root))
        env = (
            {**os.environ, self.variable: str(root / "var")} if self.variable else None
        )
        run = subprocess.run(
            ["ngspice", "-b", "deck.cir", "-o", "out.txt"],
            cwd=corner,
            env=env,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=120,
        )
        output = (corner / "out.txt").read_text()
        assert run.returncode in (0, 1), output
        if self.shape == "source":
            found = re.search(r"^Circuit: \* (\d+)$", output, re.MULTILINE)
            return None if found is None else int(found.group(1))
        found = re.search(r"vd#branch\s+([-+0-9.eE]+)", output)
        current = float(found.group(1)) if found else 0.0
        return round(-1 / current) if current else None


NETLIST_LAYOUTS = (
    Layout(
        "a nested include beside the netlist and its carrier",
        {
            "body.cir": BODY + ".include a/n.cir\n",
            "a/n.cir": EMPTY + ".include p.cir\n",
            "p.cir": "@@1000@@",
            "a/p.cir": "@@3000@@",
        },
    ),
    Layout(
        "an earlier sibling's directory",
        {
            "body.cir": BODY + ".include x/s.cir\n.include a/b.cir\n",
            "x/s.cir": EMPTY,
            "a/b.cir": EMPTY + ".include inner.cir\n",
            "x/inner.cir": "@@1000@@",
            "a/inner.cir": "@@2000@@",
        },
    ),
    Layout(
        "a directory name ngspice splits",
        {
            "body.cir": BODY
            + '.include "b b/k.cir"\n.include c/bias.cir\n.include p.cir\n',
            "b b/k.cir": EMPTY,
            "c/bias.cir": EMPTY,
            "b b/p.cir": "@@1000@@",
            "c/p.cir": "@@2000@@",
        },
    ),
    Layout(
        "'..' through a symlinked directory",
        {
            "body.cir": BODY
            + ".include lk/../k.cir\n.include c/bias.cir\n.include p.cir\n",
            "k.cir": EMPTY,
            "x/k.cir": EMPTY,
            "x/y/z": "",
            "c/bias.cir": EMPTY,
            "x/p.cir": "@@1000@@",
            "c/p.cir": "@@2000@@",
        },
        links=(("lk", "x/y"),),
    ),
    Layout(
        "a symlinked include keeps the directory it was written in",
        {
            "body.cir": BODY + ".include l/n.cir\n",
            "real/n.cir": EMPTY + ".include i.cir\n",
            "real/i.cir": "@@1000@@",
            "l/i.cir": "@@2000@@",
        },
        links=(("l/n.cir", "../real/n.cir"),),
    ),
    Layout(
        "one file included twice",
        {
            "body.cir": BODY + ".include x/cell.cir\n.include y/cell.cir\n",
            "x/cell.cir": EMPTY + ".include common/tech.cir\n",
            "y/cell.cir": EMPTY + ".include common/tech.cir\n",
            "common/tech.cir": EMPTY + ".include par.cir\n",
            "common/par.cir": "@@1000@@",
        },
    ),
    Layout(
        "a variable the engine expands",
        {
            "body.cir": BODY + ".include $KLTPROBE/z.cir\n",
            "var/z.cir": "@@1000@@",
            "z.cir": "@@2000@@",
        },
        variable="KLTPROBE",
    ),
    Layout(
        "source inside a control block",
        {
            "body.cir": PLAIN + ".include b/x.cir\n.include a/c.cir\n",
            "b/x.cir": EMPTY,
            "a/c.cir": EMPTY + ".control\nsource s.sp\n.endc\n",
            "s.sp": "@@1000@@",
            "a/s.sp": "@@3000@@",
        },
        shape="source",
    ),
)

MODEL_LAYOUTS = (
    Layout(
        "a library include beside the netlist and the library",
        {
            "body.cir": BODY,
            "m/top.lib": library(EMPTY + ".include c.spice\n"),
            "c.spice": "@@1000@@",
            "m/c.spice": "@@3000@@",
        },
        shape="model",
    ),
    Layout(
        "a nested include inside the library",
        {
            "body.cir": BODY,
            "m/top.lib": library(EMPTY + ".include a/n.cir\n"),
            "m/a/n.cir": EMPTY + ".include p.cir\n",
            "m/p.cir": "@@1000@@",
            "m/a/p.cir": "@@3000@@",
        },
        shape="model",
    ),
    Layout(
        "a directory the netlist read comes first",
        {
            "body.cir": BODY + ".include nb/n.cir\n",
            "nb/n.cir": EMPTY,
            "m/top.lib": library(EMPTY + ".include i.cir\n"),
            "i.cir": "@@1000@@",
            "nb/i.cir": "@@500@@",
            "m/i.cir": "@@3000@@",
        },
        shape="model",
    ),
    Layout(
        "a directory name ngspice splits, inside a library",
        {
            "body.cir": BODY,
            "m/top.lib": library(EMPTY + '.include "b b/k.cir"\n.include p.cir\n'),
            "m/b b/k.cir": EMPTY,
            "m/b b/p.cir": "@@1000@@",
            "m/p.cir": "@@3000@@",
        },
        shape="model",
    ),
    Layout(
        "a symlinked library is opened by its real path",
        {
            "body.cir": BODY,
            "m/top.lib": library(EMPTY + ".include i.cir\n"),
            "m/i.cir": "@@1000@@",
            "l/i.cir": "@@2000@@",
        },
        links=(("l/m.lib", "../m/top.lib"),),
        shape="model",
        library="l/m.lib",
    ),
    Layout(
        "the parameter file's directory comes first",
        {
            "body.cir": BODY,
            "pf/p.cir": EMPTY,
            "m/top.lib": library(EMPTY + ".include i.cir\n"),
            "pf/i.cir": "@@500@@",
            "i.cir": "@@2000@@",
            "m/i.cir": "@@1000@@",
        },
        shape="param",
        param_file="pf/p.cir",
    ),
)
