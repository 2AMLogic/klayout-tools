"""The ``+`` continuation fold of the mismatch-sigma library scan (issue #8971).

``sim_mismatch_scan`` carried its own fold, a leftover of the per-module copies
the shared :func:`klayout_tools._spice_text.fold_spice_continuations` replaced
elsewhere (#1741, #3703). The two differed only in the whitespace around a
continuation's text -- after the ``+`` and at the end of the line -- which the
shared fold drops and the private copy kept. Every card the scan matches is
whitespace-insensitive, so the switch changed nothing it reads; these tests
hold it that way on both paths into a file: the selected ``.lib`` section and
a file the section ``.include``s. ``_PAD`` is that whitespace.

Like ``tests/test_sim_mismatch_scale.py``, every test builds a **synthetic**
sg13g2-shaped library under ``tmp_path`` -- no PDK install, no ngspice.
"""

from __future__ import annotations

from klayout_tools import sim

_PAD = "   "


def _resolve(scale, corner, sections=("mos_tt_mismatch",), pdk="ihp-sg13g2"):
    points = sim.expand_corners({"process": list(sections)}, [])
    return sim._resolve_mismatch_scale(
        {"mismatch_scale": scale},
        pdk,
        corner_points=points,
        models={"lib": str(corner)},
        request_dir=str(corner.parent),
    )


def test_section_scan_folds_a_padded_continuation(tmp_path):
    """In the selected section's own file a padded continuation still joins
    its card: both sigmas of a ``.param`` card are read, and a ``.lib <file>
    <section>`` card split over one still opens the nested section."""
    (tmp_path / "nested.lib").write_text(
        ".lib inner\n  .param sg13g2_a_mm = 1\n.endl inner\n"
    )
    corner = tmp_path / "corner.lib"
    corner.write_text(
        ".lib mos_tt_mismatch\n"
        f"  .lib nested.lib\n+ inner{_PAD}\n"
        f"  .param sg13g2_b_mm = 2\n+{_PAD}sg13g2_c_mm = 3{_PAD}\n"
        ".endl mos_tt_mismatch\n"
    )
    assert _resolve(2, corner).cards == (
        ("sg13g2_a_mm", 2.0),
        ("sg13g2_b_mm", 4.0),
        ("sg13g2_c_mm", 6.0),
    )


def test_included_file_scan_folds_a_padded_continuation(tmp_path):
    """The same in a file the section ``.include``s, which the scan reads
    whole rather than as a section."""
    (tmp_path / "sigma.lib").write_text(
        f".param sg13g2_a_mm = 1\n+ sg13g2_b_mm = 2{_PAD}\n"
    )
    corner = tmp_path / "corner.lib"
    corner.write_text(
        ".lib mos_tt_mismatch\n  .include sigma.lib\n.endl mos_tt_mismatch\n"
    )
    assert _resolve(2, corner).cards == (
        ("sg13g2_a_mm", 2.0),
        ("sg13g2_b_mm", 4.0),
    )
