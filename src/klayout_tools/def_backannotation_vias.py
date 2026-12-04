"""Recover the declaring net of via instances emitted anonymously by KLayout."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from pathlib import Path
from tempfile import TemporaryDirectory

import klayout.db as kdb

from .extract_spef_def import DefName, def_statements, def_tokens


def _via_placements(top: kdb.Cell) -> Iterator[tuple[str, kdb.ICplxTrans]]:
    for ref in top.each_inst():
        if ref.property(1) is None and ref.cell.name.startswith("VIA_"):
            for trans in ref.cell_inst.each_cplx_trans():
                yield ref.cell.name, trans


def _record_inputs(text: str) -> tuple[str, list[tuple[str, str, str]]]:
    """Keep the technology declarations that determine each record's placements."""
    context = []
    records: list[tuple[str, str, str]] = []
    statements = def_statements(text)
    for statement in statements:
        keyword = statement.partition(" ")[0].upper()
        if keyword == "PROPERTYDEFINITIONS":
            # A DESIGN property declaration is not the design header.
            for _ in _section_records(statements, keyword):
                pass
        elif keyword in {"VERSION", "DESIGN", "UNITS", "DIVIDERCHAR", "BUSBITCHARS"}:
            context.append(statement)
        elif keyword in {"VIAS", "NONDEFAULTRULES", "STYLES"}:
            context.append(statement)
            context.extend(_section_records(statements, keyword))
            context.append(f"END {keyword}")
        elif keyword in {"NETS", "SPECIALNETS", "PINS"}:
            for record in _section_records(statements, keyword):
                tokens = def_tokens(record)
                next(tokens)  # record introducer (-)
                name = next(tokens)
                if keyword == "PINS":
                    # KLayout also emits a pin's + VIA as a top-level instance.
                    for token in tokens:
                        if token == "+" and next(tokens).upper() == "NET":
                            name = next(tokens)
                            break
                    else:
                        continue  # A pin without a net cannot declare a via owner.
                records.append((keyword, DefName(name), record))
    return "\n".join(context), records


def _section_records(statements: Iterator[str], section: str) -> Iterator[str]:
    for statement in statements:
        if statement == f"END {section}":
            return
        yield statement
    raise ValueError(f"incomplete DEF {section} section")


def declared_vias(
    path: Path, top: kdb.Cell, read: Callable[[Path], kdb.Layout]
) -> Iterator[tuple[str, kdb.ICplxTrans, str]]:
    """Match each full-layout placement to its owner using KLayout's route grammar.

    Give each net a positive integer ID. For each bit, read just the records
    whose net has that bit set. A placement's presence in those layouts spells
    out its declaring net. This costs one technology read per bit even when
    thousands of nets share a via master. Zero means no declaration was found.
    """
    expected = Counter(_via_placements(top))
    if not expected:
        return
    context, records = _record_inputs(path.read_text(encoding="utf-8-sig"))
    names = list(dict.fromkeys(net for _, net, _ in records))
    net_ids = {name: i for i, name in enumerate(names, start=1)}
    owners: dict[tuple[str, kdb.ICplxTrans], int] = defaultdict(int)
    with TemporaryDirectory() as scratch:
        fragment = Path(scratch) / "nets.def"
        for bit in range(len(names).bit_length()):
            mask = 1 << bit
            sections: dict[str, list[str]] = defaultdict(list)
            for section, net, record in records:
                if net_ids[net] & mask:
                    sections[section].append(record)
            with fragment.open("w", encoding="utf-8") as stream:
                print(context, file=stream)
                for section, subset in sections.items():
                    print(
                        f"{section} {len(subset)} ;",
                        *subset,
                        f"END {section}",
                        sep="\n",
                        file=stream,
                    )
                print("END DESIGN", file=stream)
            isolated = read(fragment)
            observed = Counter(_via_placements(isolated.cell(top.name)))
            for placement, count in observed.items():
                if count > expected[placement]:
                    raise ValueError(f"unexpected DEF via placement {placement}")
                if count < expected[placement]:
                    # Only some copies at this exact transform have the bit:
                    # identical conductors were declared on different nets.
                    raise ValueError(
                        f"coincident DEF vias at {placement} are shorted across nets"
                    )
                owners[placement] |= mask

    for master, trans in _via_placements(top):
        owner = owners[master, trans]
        if not 1 <= owner <= len(names):
            raise ValueError(
                f"cannot identify the declaring DEF net for {master} at {trans}"
            )
        yield master, trans, names[owner - 1]
