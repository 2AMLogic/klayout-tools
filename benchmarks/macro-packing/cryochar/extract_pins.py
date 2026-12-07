"""Rebuild core-pins.csv from the 97ebb91 CryoChar checkout (see README)."""

import csv
import gzip
import re
import sys
from collections import defaultdict
from pathlib import Path

# The pinned CryoChar source tree supplies these readers.
from assemble import stream
from prepare_carrier import section
from specimen_banks import BANKS, contacts, pin_labels


def master_labels(root):
    labels = defaultdict(lambda: defaultdict(set))
    sources = [
        "flow/shuttle-stream/populated-selection.gds.gz",
        "flow/readout/cryo_char_ctrl.gds",
    ]
    for source in sources:
        layout = stream(root / source)
        for cell in layout.each_cell():
            if cell.name != "cryo_char_ctrl" and not cell.name.startswith(
                ("mim_", "sw_bank_")
            ):
                continue
            box = cell.bbox()
            for metal in (34, 36, 42, 46, 81):
                for shape in cell.shapes(layout.layer(metal, 10)).each():
                    if shape.is_text():
                        text = shape.text
                        labels[cell.name][text.string].add(
                            (text.x - box.left, text.y - box.bottom)
                        )
    for bank in BANKS:
        path = root / "design" / (bank + ".gds")
        layout = stream(path)
        cell = layout.top_cell()
        box = cell.bbox()
        for pin, _, _, x, y in contacts(path, cell, pin_labels(cell)):
            labels["dut_" + cell.name][pin].add((x - box.left, y - box.bottom))
    return labels


def main(root):
    labels = master_labels(root)
    with gzip.open(
        root / "flow/shuttle-stream/device-carrier/input.def.gz", "rt"
    ) as source:
        definition = source.read()
    masters = {}
    for name, entry in section(definition, "COMPONENTS").items():
        master = entry.split()[1].removesuffix("_kelvin")
        if master in labels:
            if not entry.endswith(" N"):
                raise ValueError(f"Expected a fixed-orientation instance at {name}")
            masters[name] = master
    records = []
    for net, entry in section(definition, "NETS").items():
        pins = re.findall(r"\( (\S+) (\S+) \)", entry.split(" + USE ")[0])
        if any(name not in masters for name, _ in pins):
            continue
        for name, pin in pins:
            master = masters[name]
            (point,) = labels[master][pin]
            records.append((net, master, pin, *point))
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(("net", "id", "pin", "x_nm", "y_nm"))
    writer.writerows(sorted(records))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
