"""``--pins`` order defines the top ``.SUBCKT`` pin order (issue #5255)."""

from __future__ import annotations

import re
from collections.abc import Sequence


def _apply_pin_order_to_spice(
    netlist_path: str, top_name: str, order: Sequence[str]
) -> list[int] | None:
    """Issue #5255: reorder ``top_name``'s ``.SUBCKT`` header pins so the
    names in ``order`` (``--pins``, case-insensitive) come first in the given
    order; every other pin keeps its existing relative order. A no-op when
    ``order`` is empty or the header is absent (device-free layout).

    Match any component label on a promoted pin (#5534), or the complete
    header token (#6021). The SPICE writer joins multiple drawn labels with
    a pipe and hex-escapes a pipe inside a single drawn label. Compare each
    component with the declared label's escaped spelling. Promotion itself
    uses individual layout labels before the header reaches this function.

    The pin's token text is never rewritten -- only its position moves -- and a
    pin matching several declared names is emitted once, at the position of the
    earliest name it matches (it leaves ``pool`` on that first hit). Return
    the permutation of the original port slots when a header was found."""
    if not order:
        return None
    with open(netlist_path, encoding="utf-8") as handle:
        lines = handle.read().split("\n")
    header_re = re.compile(rf"^\.subckt\s+{re.escape(top_name)}(\s|$)", re.IGNORECASE)
    start = next((i for i, line in enumerate(lines) if header_re.match(line)), None)
    if start is None:
        return None
    last = start
    while last + 1 < len(lines) and lines[last + 1].startswith("+"):
        last += 1
    tokens = " ".join(
        [lines[start]] + [line[1:] for line in lines[start + 1 : last + 1]]
    ).split()
    head, pins = tokens[:2], tokens[2:]
    pool = list(range(len(pins)))
    first: list[int] = []
    for name in order:
        wanted = name.lower()
        written_label = wanted.replace("|", r"\x7c")
        matches = [p for p in pool if written_label in pins[p].lower().split("|")]
        if not matches and "|" in wanted:
            # The joined spelling is a fallback for an already promoted port.
            matches = [p for p in pool if wanted == pins[p].lower()]
        for pin in matches:
            pool.remove(pin)
            first.append(pin)
    permutation = first + pool
    rebuilt = head + [pins[index] for index in permutation]
    new_lines: list[str] = []
    current = ""
    for tok in rebuilt:
        if current and len(current) + 1 + len(tok) > 80:
            new_lines.append(current)
            current = "+ " + tok
        else:
            current = f"{current} {tok}" if current else tok
    new_lines.append(current)
    lines[start : last + 1] = new_lines
    with open(netlist_path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines))
    return permutation
