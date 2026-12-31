"""Draw the companion bond pad the ``klt chip check`` example reads (issue
#12385): a regular octagon of the process's top metal (and its ``dfpad``
marker) with a ``Passiv`` opening 2.1 um inside it, centred on the origin.

The dimensions follow the IHP bondpad PCell (``Pas_c`` = 2.1 um passivation
enclosure); this script draws only the layers the check reads, so it needs no
PDK install and no PCell library. It is not a substitute for that PCell in a
layout to be fabricated.

    python make_companion.py --top-metal 134/0 bondpad_sg13g2.gds
    python make_companion.py --top-metal 126/0 bondpad_sg13cmos5l.gds
"""

from __future__ import annotations

import argparse
import math

import klayout.db as kdb

DIAMETER_UM = 70.0
ENCLOSURE_UM = 2.1
PASSIV = (9, 0)
DFPAD = (41, 0)


def octagon(width: float) -> kdb.DPolygon:
    """A regular octagon ``width`` um across its flats."""
    half = width / 2
    side = round(half * (math.sqrt(2) - 1), 3)
    ring = [(half, side), (side, half), (-side, half), (-half, side)]
    ring += [(-x, -y) for x, y in ring]
    return kdb.DPolygon([kdb.DPoint(x, y) for x, y in ring])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("output", help="GDS file to write")
    parser.add_argument(
        "--top-metal", required=True, help="drawing layer/datatype of the top metal"
    )
    args = parser.parse_args()
    metal = tuple(int(part) for part in args.top_metal.split("/"))

    layout = kdb.Layout()
    layout.dbu = 0.001
    pad = layout.create_cell("bondpad_70x70")
    for layer in (metal, DFPAD):
        pad.shapes(layout.layer(*layer)).insert(octagon(DIAMETER_UM))
    opening = octagon(DIAMETER_UM - 2 * ENCLOSURE_UM)
    pad.shapes(layout.layer(*PASSIV)).insert(opening)
    layout.write(args.output)


if __name__ == "__main__":
    main()
