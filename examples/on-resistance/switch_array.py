#!/usr/bin/env python3
"""Draw a SKY130 multi-finger nfet switch for ``klt extract --on-resistance-*``.

One active stripe carries ``--fingers`` gates, so neighbouring fingers share a
source or drain diffusion. The source/drain regions alternate S, D, S, ...;
each has a column of contacts, an li1 strap and mcon vias to a met1 rail. The
source rail runs below the array and the drain rail above it. Port ``A`` is the
left end of the source rail and port ``B`` the right end of the drain rail (an
opposite-end feed). Every dimension is in database units of 1 nm.

This is a measurement fixture, not a DRC-clean or optimised power switch.

Usage::

    python3 switch_array.py --fingers 2000 -o switch.gds

It prints the two ``--on-resistance-port`` values for the layout it wrote.
"""

from __future__ import annotations

import argparse

import klayout.db as kdb

#: Gate pitch, gate length and finger width, in nm.
PITCH, GATE, WIDTH = 610, 150, 2000
#: Contact / via side, and the rail height.
CUT, RAIL = 170, 1000

LAYERS = {
    "diff": (65, 20),
    "nsdm": (93, 44),
    "poly": (66, 20),
    "licon": (66, 44),
    "li1": (67, 20),
    "li1_label": (67, 5),
    "mcon": (67, 44),
    "met1": (68, 20),
    "met1_label": (68, 5),
    "poly_label": (66, 5),
}


def switch_array(fingers: int, contacts: int = 3) -> kdb.Layout:
    """The layout of ``fingers`` shared-diffusion fingers, with ``contacts``
    contacts on each source/drain region."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("SWITCH")

    def rect(layer: str, x0: int, y0: int, x1: int, y1: int) -> None:
        top.shapes(layout.layer(*LAYERS[layer])).insert(kdb.Box(x0, y0, x1, y1))

    def label(layer: str, name: str, x: int, y: int) -> None:
        top.shapes(layout.layer(*LAYERS[layer])).insert(kdb.Text(name, x, y))

    end = fingers * PITCH + PITCH - GATE
    rect("diff", 0, 0, end, WIDTH)
    rect("nsdm", -150, -150, end + 150, WIDTH + 150)
    source_y, drain_y = -600 - RAIL, WIDTH + 600
    rect("met1", 0, source_y, end, source_y + RAIL)
    rect("met1", 0, drain_y, end, drain_y + RAIL)
    for i in range(fingers):
        x = i * PITCH + PITCH - GATE
        rect("poly", x, -200, x + GATE, WIDTH + 200)
    rect("poly", PITCH - GATE, WIDTH + 200, end - PITCH + GATE, WIDTH + 400)
    for region in range(fingers + 1):
        left = region * PITCH
        centre = left + (PITCH - GATE) // 2
        x0, x1 = centre - CUT // 2, centre - CUT // 2 + CUT
        for row in range(contacts):
            y = (2 * row + 1) * WIDTH // (2 * contacts) - CUT // 2
            rect("licon", x0, y, x1, y + CUT)
        is_drain = region % 2
        rail_y = drain_y if is_drain else source_y
        low = 0 if is_drain else source_y
        high = drain_y + RAIL if is_drain else WIDTH
        rect("li1", x0 - 40, low, x1 + 40, high)
        for offset in (200, 600):
            rect("mcon", x0, rail_y + offset, x1, rail_y + offset + CUT)
    label("met1_label", "S", 100, source_y + RAIL // 2)
    label("met1_label", "D", end - 100, drain_y + RAIL // 2)
    label("poly_label", "G", end // 2, WIDTH + 300)
    return layout


def ports(fingers: int) -> list[str]:
    """The two ``--on-resistance-port`` values for ``switch_array(fingers)``."""
    end = (fingers * PITCH + PITCH - GATE) / 1000
    source_y, drain_y = (-600 - RAIL) / 1000, (WIDTH + 600) / 1000
    rail, pad = RAIL / 1000, 0.3
    return [
        f"name=A,net=S,layer=metal1,box=0:{source_y:.3f}:{pad}:{source_y + rail:.3f}",
        f"name=B,net=D,layer=metal1,box={end - pad:.3f}:{drain_y:.3f}:{end:.3f}:"
        f"{drain_y + rail:.3f}",
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--fingers", type=int, default=2000)
    parser.add_argument("--contacts", type=int, default=3)
    parser.add_argument("-o", "--output", default="switch.gds")
    args = parser.parse_args()
    switch_array(args.fingers, args.contacts).write(args.output)
    for port in ports(args.fingers):
        print(port)


if __name__ == "__main__":
    main()
