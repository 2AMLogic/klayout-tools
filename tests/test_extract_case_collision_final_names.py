"""A device-only flat deck is screened on the node spellings it will carry
(issue #9279): the writer's own suffixes and escapes, the ports
``--tie-declared-pins`` adds, and the ``--safe-spice-names`` rename -- not on
the physical net names the report carries."""

from __future__ import annotations

import pytest

from test_extract_case_collision import _KNOWN, _relabel, _relabel_everywhere
from test_extract_top_cell_pins import _subckt_header

#: Declared pins for the ``--tie-declared-pins`` case: ``B`` is not a net name
#: (the gate net is ``A|B``), so the run adds it as a tied port.
_TIE_PINS = frozenset({"A", "B", "b", "VPWR", "VPB"})


def _gds(tmp_path, layout, name="names.gds"):
    from test_extract import _write_gds

    return _write_gds(layout, tmp_path / name)


def _refused(gds, tmp_path, groups, **options):
    """Run to a fresh and to a pre-existing destination: the run is refused
    naming ``groups``, the fresh one stays absent, the existing one is
    byte-for-byte what it was."""
    from klayout_tools.extract import ExtractError, run_extract

    fresh = tmp_path / "fresh.spice"
    existing = tmp_path / "existing.spice"
    existing.write_text(_KNOWN)
    for target in (fresh, existing):
        with pytest.raises(ExtractError, match="differ only by case") as exc_info:
            run_extract(gds, "sky130", output=str(target), **options)
        message = str(exc_info.value)
        assert groups in message
        assert "case-insensitive SPICE reader" in message
        assert "relabel one net" in message and "--no-netlist" in message
    assert not fresh.exists()
    assert existing.read_text() == _KNOWN


def _written(gds, tmp_path, **options):
    from klayout_tools.extract import run_extract

    out = tmp_path / "written.spice"
    run_extract(gds, "sky130", output=str(out), **options)
    return out


# --- KLayout's duplicate-name suffix -----------------------------------------


def test_writer_duplicate_suffix_collides_with_a_drawn_label(tmp_path):
    """Both drains stay ``Y``; the writer respells the second ``Y$1``. A drawn
    ``y$1`` (the source net) is the same node as that to a case-folding
    reader, which the physical names ``Y``/``Y``/``y$1`` never show."""
    layout = _relabel(_make_inverter(), {"VGND": "y$1"})
    _refused(_gds(tmp_path, layout), tmp_path, "'Y$1', 'y$1'")


def test_safe_names_respell_the_duplicate_apart_and_still_write(tmp_path):
    layout = _relabel(_make_inverter(), {"VGND": "y$1"})
    out = _written(_gds(tmp_path, layout), tmp_path, safe_spice_names=True)
    ports = _subckt_header(out).split()[2:]
    assert {"Y_2", "y_1"} <= set(ports)
    assert len({port.lower() for port in ports}) == len(ports)


# --- ports added after the writer ran ----------------------------------------


@pytest.mark.parametrize("safe_spice_names", [False, True], ids=["default", "safe"])
def test_tied_port_collides_with_an_existing_net(tmp_path, safe_spice_names):
    """``--tie-declared-pins`` appends ``B`` to the header after the write; the
    source net is ``b``. Joined by a case-folding reader, ``Rtie_B B A 1u``
    would tie the NMOS source to the gate."""
    layout = _relabel(_make_inverter(extra_a_label="B"), {"VGND": "b"})
    _refused(
        _gds(tmp_path, layout),
        tmp_path,
        "'B', 'b'",
        declared_pins=_TIE_PINS,
        tie_declared_pins=True,
        safe_spice_names=safe_spice_names,
    )


def test_tied_port_without_a_case_twin_still_writes(tmp_path):
    out = _written(
        _gds(tmp_path, _make_inverter(extra_a_label="B")),
        tmp_path,
        declared_pins=frozenset({"A", "B", "VGND", "VPWR", "VPB"}),
        tie_declared_pins=True,
    )
    assert "Rtie_B B A 1u" in out.read_text()


# --- escaped spellings --------------------------------------------------------


def test_escaped_label_is_not_the_merged_label_it_differs_from(tmp_path):
    """``A,B`` is written ``A|B``; a literal ``a|b`` is written ``a\\x7cb``.
    Distinct tokens in a deck, so the default run writes both."""
    layout = _relabel(_make_inverter(extra_a_label="B"), {"VGND": "a|b"})
    out = _written(_gds(tmp_path, layout), tmp_path)
    ports = _subckt_header(out).split()[2:]
    assert "A|B" in ports and "a\\x7cb" in ports


def test_safe_names_join_those_two_spellings_so_that_mode_refuses(tmp_path):
    layout = _relabel(_make_inverter(extra_a_label="B"), {"VGND": "a|b"})
    _refused(_gds(tmp_path, layout), tmp_path, "'A_B', 'a_b'", safe_spice_names=True)


@pytest.mark.parametrize("safe_spice_names", [False, True], ids=["default", "safe"])
def test_non_ascii_label_is_not_the_ascii_letters_it_casefolds_to(
    tmp_path, safe_spice_names
):
    """``ß`` casefolds to ``ss``, but the writer spells it ``\\xc3\\x9f`` and
    ngspice folds only ASCII."""
    layout = _relabel(_make_inverter(), {"A": "SS", "VGND": "ß"})
    out = _written(_gds(tmp_path, layout), tmp_path, safe_spice_names=safe_spice_names)
    assert "SS" in _subckt_header(out).split()[2:]


# --- circuits and names the writer treats specially ---------------------------


def test_circuit_without_devices_is_screened(tmp_path):
    """With ``--hierarchical-cells`` the top circuit holds only subcircuit
    calls, so the writer never asks the delegate about one of its devices."""
    from test_extract import _make_hier_two_children_layout

    layout = _relabel_everywhere(
        _make_hier_two_children_layout(), {"OUT_A": "Out", "OUT_B": "out"}
    )
    _refused(
        _gds(tmp_path, layout, "hier.gds"),
        tmp_path,
        "'Out', 'out'",
        top_cell_pins_only=True,
        hierarchical_cells=("STAGE_A", "STAGE_B"),
    )


def test_net_starting_with_nc_is_compared_under_its_real_spelling(tmp_path):
    """The writer rejects a net named ``nc_...``, so it is written under a
    placeholder and restored afterwards; it still meets ``NC_a``."""
    layout = _relabel(_make_inverter(), {"A": "NC_a", "VGND": "nc_a"})
    _refused(_gds(tmp_path, layout), tmp_path, "'NC_a', 'nc_a'")


def test_nc_nets_without_a_case_twin_still_write(tmp_path):
    layout = _relabel(_make_inverter(), {"A": "nc_b", "VGND": "nc_a"})
    out = _written(_gds(tmp_path, layout), tmp_path)
    assert {"nc_a", "nc_b"} <= set(_subckt_header(out).split()[2:])


def _make_inverter(**kwargs):
    from test_extract import _make_inverter_layout

    return _make_inverter_layout(**kwargs)
