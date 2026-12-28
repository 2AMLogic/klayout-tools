"""Inputs that could otherwise silently lose standalone child connectivity."""

import gzip

import klayout.db as kdb
import pytest

from klayout_tools.def_backannotation import backannotate_def
from klayout_tools.extract_spef_def import def_net_instance_pins
from test_def_backannotation import (
    _check_geometry,
    _check_shared_lvs,
    _fixture,
    _flat,
    _read,
    _status,
)


@pytest.mark.parametrize("pcell", [True, False], ids=["pcell", "static-library"])
def test_library_routing_owner_preserves_previous_stream(tmp_path, pcell):
    args = _fixture(tmp_path)
    source = _read(args["source_gds"])
    template = _read(args["source_gds"])
    pair = source.cell("PAIR")
    pair.name = "source_pair"

    class NativePair(kdb.PCellDeclarationHelper):
        def produce_impl(self):
            self.cell.copy_tree(template.cell("PAIR"))

    lib = kdb.Library()
    if pcell:
        lib.layout().register_pcell("PAIR", NativePair())
    else:
        lib.layout().create_cell("PAIR").copy_tree(template.cell("PAIR"))
    lib.register("backannotation_test_pairs")
    try:
        native = (
            source.create_cell("PAIR", lib.name(), {})
            if pcell
            else source.create_cell("PAIR", lib.name())
        )
        for ref in source.cell("TOP").each_inst():
            if ref.cell_index == pair.cell_index():
                ref.cell_index = native.cell_index()
        source.delete_cell(pair.cell_index())
        source.write(str(args["source_gds"]))
        # Retain a readable previous output and resolve it with the library live.
        original = args["source_gds"].read_bytes()
        args["output_gds"].write_bytes(original)
        with pytest.raises(ValueError, match="PAIR.*pair"):
            backannotate_def(**args)
        assert args["output_gds"].read_bytes() == original
        reopened = _read(args["output_gds"])
        emitted = reopened.cell("PAIR")
        assert emitted.library().name() == lib.name()
        assert emitted.is_pcell_variant() == pcell
    finally:
        lib.delete()


@pytest.mark.parametrize(
    "section,other", [("NETS", "SPECIALNETS"), ("SPECIALNETS", "NETS")]
)
@pytest.mark.parametrize("declared", [1, 2])
def test_declared_net_records_are_accounted_for(tmp_path, section, other, declared):
    path = tmp_path / "counts.def"
    path.write_text(
        f"{other} 0 ; END {other}\n"
        f"{section}\n{declared} ; # one record follows\n"
        r'- n\#1 ( inst A ) + PROPERTY note "; # only text" ;' + f" END\n{section}\n"
    )
    refs = def_net_instance_pins(str(path), include_special=True)
    assert refs == {"n#1": (("inst", "A"),)}
    assert refs.complete == (declared == 1)


def test_unaccounted_for_section_preserves_output(tmp_path):
    args = _fixture(tmp_path)
    path = args["routed_def"]
    path.write_text(
        path.read_text().replace(
            "NETS 4 ;", "SPECIALNETS 0 ;\nEND SPECIALNETS\nNETS 5 ; # missing net"
        )
    )
    args["output_gds"].write_bytes(b"previous output")
    with pytest.raises(ValueError, match="incomplete.*NETS"):
        backannotate_def(**args)
    assert args["output_gds"].read_bytes() == b"previous output"


_ROUTE = {"NETS": "M1 ( 10 20 ) ( 30 * )", "SPECIALNETS": "M1 400 ( 10 20 ) ( 30 * )"}


@pytest.mark.parametrize("section", ["NETS", "SPECIALNETS"])
@pytest.mark.parametrize(
    "terminals,pairs,ports",
    [
        ("( u1 B + SYNTHESIZED ) ( u2 A )", (("u1", "B"), ("u2", "A")), ()),
        ("( u1 B ) ( u2 A + SYNTHESIZED )", (("u1", "B"), ("u2", "A")), ()),
        (
            "( u1 B + synthesized )\n ( u2 A\n + SYNTHESIZED )",
            (("u1", "B"), ("u2", "A")),
            (),
        ),
        ("( u1 B + SYNTHESIZED ) ( PIN IN + SYNTHESIZED )", (("u1", "B"),), ("IN",)),
    ],
    ids=["first", "second", "case-and-line-breaks", "port"],
)
def test_synthesized_terminals_stay_in_the_connection_list(
    tmp_path, section, terminals, pairs, ports
):
    path = tmp_path / "synth.def"
    path.write_text(
        f"{section} 1 ;\n- n {terminals} + ROUTED {_ROUTE[section]} ;\nEND {section}\n"
    )
    refs = def_net_instance_pins(str(path), include_special=True)
    assert refs.complete
    # The route's own coordinate tuples are never read as terminals.
    assert refs == {"n": pairs}
    assert refs.port_pins == ({"n": ports} if ports else {})


@pytest.mark.parametrize("section", ["NETS", "SPECIALNETS"])
def test_unclosed_synthesized_connection_reads_no_route_coordinates(tmp_path, section):
    path = tmp_path / "unclosed.def"
    path.write_text(
        f"{section} 1 ;\n- n ( u1 B + SYNTHESIZED + ROUTED {_ROUTE[section]} ;\n"
        f"END {section}\n"
    )
    refs = def_net_instance_pins(str(path), include_special=True)
    assert not refs.complete
    assert dict(refs) == {}


@pytest.mark.parametrize(
    "mid",
    [
        "( u1 B + SYNTHESIZED ) ( u2 A )",
        "( u1 B ) ( u2 A + SYNTHESIZED )",
        "( u1 B + SYNTHESIZED ) ( u2 A + SYNTHESIZED )",
    ],
    ids=["first", "second", "both"],
)
def test_synthesized_terminals_keep_series_child_and_parent_lvs(tmp_path, mid):
    args = _fixture(tmp_path)
    path = args["routed_def"]
    path.write_text(path.read_text().replace("( u1 B ) ( u2 A )", mid))
    backannotate_def(**args)
    series = [("IN", "mid"), ("mid", "OUT")]
    gds = args["output_gds"]
    assert _status(tmp_path, gds, "PAIR", "IN OUT", series) == "match"
    parent = [*series, ("OUT", "ENDPIN")]
    assert _status(tmp_path, gds, "TOP", "IN OUT ENDPIN", parent) == "match"


def test_synthesized_special_terminal_keeps_shared_supply_lvs(tmp_path):
    args = _fixture(tmp_path, shared=True)
    path = args["routed_def"]
    def_text, supply = path.read_text().split("- VDD ")
    terminals, route = supply.split(" + ROUTED ", 1)
    route = route.split(" ;", 1)[0].replace("M1 (", "M1 400 (")
    terminals = terminals.replace("( leftlo A )", "( leftlo A + SYNTHESIZED )")
    assert "SYNTHESIZED" in terminals
    path.write_text(
        def_text.replace("NETS 5 ;", "NETS 4 ;")
        + "END NETS\n"
        + f"SPECIALNETS 1 ;\n- VDD {terminals} + ROUTED {route} ;\n"
        + "END SPECIALNETS\nEND DESIGN\n"
    )
    backannotate_def(**args)
    _check_shared_lvs(tmp_path, args["output_gds"])


@pytest.mark.parametrize("section", ["NETS", "SPECIALNETS"])
@pytest.mark.parametrize("case", ["same-net", "wrong-net", "disconnected"])
def test_via_only_segment_belongs_to_its_declaring_net(tmp_path, section, case):
    args = _fixture(tmp_path)
    path = args["routed_def"]
    text = path.read_text()
    if case == "disconnected":
        owner, via = "mid", "NEW M1 ( 41000 22000 ) V12"
    else:
        text = text.replace("( 33000 * ) FIRST", "( 33000 * )")
        owner = "OUT" if case == "wrong-net" else "mid"
        via = "NEW M1 ( 33000 12000 ) FIRST"

    record = next(line for line in text.splitlines() if line.startswith(f"- {owner} "))
    with_via = f"{record.removesuffix(' ;')} {via} ;"
    if section == "SPECIALNETS":
        with_via = with_via.replace("M1 (", "M1 400 (").replace("M2 (", "M2 400 (")
        text = text.replace(record, "").replace(
            "NETS 4 ;", f"SPECIALNETS 1 ;\n{with_via}\nEND SPECIALNETS\nNETS 3 ;"
        )
    else:
        text = text.replace(record, with_via)
    path.write_text(text)

    gds = args["output_gds"]
    if case == "same-net":
        backannotate_def(**args)
        series = [("IN", "mid"), ("mid", "OUT")]
        assert _status(tmp_path, gds, "PAIR", "IN OUT", series) == "match"
        assert (
            _status(tmp_path, gds, "TOP", "IN OUT ENDPIN", [*series, ("OUT", "ENDPIN")])
            == "match"
        )
    else:
        original = args["source_gds"].read_bytes()
        gds.write_bytes(original)
        message = (
            "shorted.*(?:mid|OUT)"
            if case == "wrong-net"
            else "'mid' is physically open"
        )
        with pytest.raises(ValueError, match=message):
            backannotate_def(**args)
        assert gds.read_bytes() == original


@pytest.mark.parametrize("owner", ["mid", "OUT"])
def test_special_via_statement_with_coincident_placements(tmp_path, owner):
    args = _fixture(tmp_path)
    path = args["routed_def"]
    # Same master and transform as the midpoint's existing via. Both
    # declarations must participate in connectivity checking.
    path.write_text(
        path.read_text().replace(
            "NETS 4 ;",
            f"SPECIALNETS 1 ;\n- {owner} + VIA FIRST N ( 33000 12000 ) ;\n"
            "END SPECIALNETS\nNETS 4 ;",
        )
    )
    if owner == "mid":
        backannotate_def(**args)
        assert (
            _status(
                tmp_path,
                args["output_gds"],
                "PAIR",
                "IN OUT",
                [("IN", "mid"), ("mid", "OUT")],
            )
            == "match"
        )
    else:
        with pytest.raises(ValueError, match="shorted"):
            backannotate_def(**args)
        assert not args["output_gds"].exists()


def test_pin_via_uses_declared_net_with_escaped_name(tmp_path):
    args = _fixture(tmp_path)
    path = args["routed_def"]
    path.write_text(
        path.read_text()
        .replace("- mid (", r"- m\#id (")
        .replace("( 33000 * ) FIRST", "( 33000 * )")
        .replace(
            "NETS 4 ;",
            "PINS 1 ;\n"
            + r"- p + NET m\#id + VIA FIRST ( 33000 12000 )"
            + " ;\nEND PINS\nNETS 4 ;",
        )
    )
    backannotate_def(**args)
    assert (
        _status(
            tmp_path,
            args["output_gds"],
            "PAIR",
            "IN OUT",
            [("IN", "mid"), ("mid", "OUT")],
        )
        == "match"
    )


def _two_master_wildcard(tmp_path):
    args = _fixture(tmp_path, shared=True)
    path = args["routed_def"]
    text, vdd = path.read_text().split("- VDD ")
    route = vdd.split(" + ROUTED ", 1)[1].split(" ;", 1)[0].replace("M1 (", "M1 400 (")
    path.write_text(
        text.replace("rightlo RES ", "rightlo RES2 ")
        .replace("righthi RES ", "righthi RES2 ")
        .replace("NETS 5 ;", "NETS 4 ;")
        + f"END NETS\nSPECIALNETS 1 ;\n- VDD ( * A ) + ROUTED {route} ;\n"
        + "END SPECIALNETS\nEND DESIGN\n"
    )
    tech = args["lefs"][0]
    header, macro = tech.read_text().split("MACRO RES")
    tech.write_text(header + "END LIBRARY\n")
    res = "MACRO RES" + macro.split("END LIBRARY")[0]
    res2 = res.replace("RES", "RES2")
    return args, res, res2


@pytest.mark.parametrize("delivery", ["explicit", "gzip", "discovered"])
def test_wildcard_supply_reads_all_macro_declarations(tmp_path, delivery):
    args, res, res2 = _two_master_wildcard(tmp_path)
    before, pin = res2.split("PIN A")
    body, after = pin.split("END A")
    res2 = before + " ".join(("PIN A" + body + "END A").split()) + after
    contents = ("VERSION 5.8 ;\n" + res + res2 + "END LIBRARY\n").encode()
    directory = tmp_path if delivery == "discovered" else tmp_path / "library"
    directory.mkdir(exist_ok=True)
    path = directory / ("cells.lef.gz" if delivery == "gzip" else "cells.lef")
    path.write_bytes(gzip.compress(contents) if delivery == "gzip" else contents)
    if delivery == "gzip":
        tech = args["lefs"][0]
        compressed = tech.with_suffix(".lef.gz")
        compressed.write_bytes(gzip.compress(tech.read_bytes()))
        tech.unlink()
        args["lefs"][0] = compressed
    if delivery != "discovered":
        args["lefs"].append(path)

    backannotate_def(**args)
    _check_shared_lvs(tmp_path, args["output_gds"])
    flat = _flat(args)
    flat.cell("RES2").clear()
    _check_geometry(args, flat)


def test_wildcard_uses_declared_pins_even_without_port_geometry(tmp_path):
    args, res, res2 = _two_master_wildcard(tmp_path)
    before, pin = res2.split("PIN A")
    _, after = pin.split("END A")
    # KLayout emits no LEF pin shape for this declaration. The native
    # conductor in the placed GDS still needs its wildcard connection.
    res2 = before + "PIN A DIRECTION INOUT ; END A" + after
    (tmp_path / "cells.lef").write_text(res + res2 + "END LIBRARY\n")
    backannotate_def(**args)
    _check_shared_lvs(tmp_path, args["output_gds"])


def test_wildcard_skips_masters_without_the_pin(tmp_path):
    args, res, res2 = _two_master_wildcard(tmp_path)
    res2 = res2.replace("PIN A", "PIN C").replace("END A", "END C")
    res2 = res2.replace("PIN B", "# PIN A is absent here\n PIN B")
    (tmp_path / "cells.lef").write_text(res + res2 + "END LIBRARY\n")
    path = args["routed_def"]
    path.write_text(path.read_text().replace("( * A )", "( * A ) ( * C )"))
    for name in ("rightlo", "righthi"):
        args["pin_points"][name, "C"] = args["pin_points"].pop((name, "A"))
    backannotate_def(**args)
    _check_shared_lvs(tmp_path, args["output_gds"])


def test_wildcard_missing_master_preserves_output(tmp_path):
    args, res, _ = _two_master_wildcard(tmp_path)
    (tmp_path / "cells.lef").write_text(res + "END LIBRARY\n")
    previous = args["source_gds"].read_bytes()
    args["output_gds"].write_bytes(previous)
    with pytest.raises(ValueError, match="missing LEF pin declarations.*right"):
        backannotate_def(**args)
    assert args["output_gds"].read_bytes() == previous
