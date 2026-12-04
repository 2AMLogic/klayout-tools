"""Inputs that could otherwise silently lose standalone child connectivity."""

import klayout.db as kdb
import pytest

from klayout_tools.def_backannotation import backannotate_def
from klayout_tools.extract_spef_def import def_net_instance_pins
from test_def_backannotation import _fixture, _read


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
