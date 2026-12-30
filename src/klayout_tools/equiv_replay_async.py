"""Level-accurate asynchronous set and reset in counterexample replay
(issue #12114).

``write_verilog`` renders a flip-flop with two asynchronous controls as one
edge-triggered block, ``always @(posedge clk, posedge set, posedge clr)``. A
Liberty ``clear_preset_var*`` cell derives ``set`` and ``clr`` from both pins,
so when the pins change in one time step the simulator can run the block on a
transient value and then miss the settled one, leaving the output wrong until
the next clock. The solver's model applies both controls as levels, so the
replay has to as well.
"""

from __future__ import annotations

import os
import re

from .equiv_errors import EquivError

_HEADER = re.compile(r"^(\s*)always\s*@\((.*)\)\s*$")
_EVENT = re.compile(r"(?:posedge|negedge)\s+(.+)")
#: A branch testing one net, ``\a.b [1]`` (escaped, then a bit) included.
_BRANCH = re.compile(
    r"^\s*(?:else\s+)?if \(!?(\\\S+ (?:\[\d+\])?|[^()!\s]+)\) .+<=.+;$"
)


def level_async_controls(netlist: str) -> str:
    """``netlist`` with each two-control flip-flop block split in two: the
    same body on the clock edge alone, and its control branches again on any
    change of either control. Other blocks are left as written."""
    lines = netlist.split("\n")
    out: list[str] = []
    index = 0
    while index < len(lines):
        header = _HEADER.match(lines[index])
        out.append(lines[index])
        index += 1
        if header is None:
            continue
        indent = header[1]
        events = {}
        for item in header[2].split(","):
            if event := _EVENT.fullmatch(item.strip()):
                events[event[1]] = item.strip()
        body = []
        while index < len(lines) and lines[index].startswith(indent + " "):
            body.append(lines[index])
            index += 1
        controls: list[str] = []
        for line in body:
            branch = _BRANCH.match(line)
            if branch is None or branch[1].strip() not in events:
                break
            controls.append(branch[1].strip())
        clocks = [event for net, event in events.items() if net not in controls]
        if len(controls) < 2 or len(clocks) != 1:
            out += body
            continue
        # An escaped identifier ends at whitespace, so keep a space after it.
        changes = ", ".join(
            f"{edge} {net} " if net.startswith("\\") else f"{edge} {net}"
            for net in controls
            for edge in ("posedge", "negedge")
        )
        out[-1] = f"{indent}always @({clocks[0]} )"
        out += body
        out.append(f"{indent}always @({changes})")
        out += body[: len(controls)]
    return "\n".join(out)


def level_async_replay_netlist(netlist_path: str, output_dir: str) -> str:
    """The netlist a sequential replay compiles: ``netlist_path`` itself, or a
    copy in ``output_dir`` when :func:`level_async_controls` changes it. An
    unreadable netlist is left for the compile to report."""
    try:
        with open(netlist_path, encoding="utf-8") as handle:
            netlist = handle.read()
    except (OSError, UnicodeDecodeError):
        return netlist_path
    rewritten = level_async_controls(netlist)
    if rewritten == netlist:
        return netlist_path
    path = os.path.join(output_dir, "equiv_seq_replay_netlist.v")
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(rewritten)
    except OSError as exc:
        raise EquivError(f"could not write replay netlist '{path}': {exc}") from exc
    return path
