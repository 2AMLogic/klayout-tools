"""Two ``coarse``-mode pin-access openings of ``klt lef-abstract`` end to end
through ``run_lef_abstract`` (issue #10970), split from
``tests/test_lef_abstract_obs_access.py``, which sits at its file-size
ratchet ceiling and whose fixtures are shared here: drawn metal stays in
``OBS`` inside a lower-layer pin's window on a layer that carries a pin of
its own, and a layer stating its spacing only in a ``SPACINGTABLE`` opens
by ``WIDTH + SPACING`` per side as one with a plain statement does.
"""

from __future__ import annotations

import klayout.db as kdb

import test_lef_abstract_obs_access as base

_box_um = base._box_um


def test_drawn_metal_stays_in_obs_on_a_layer_with_its_own_pin(tmp_path, monkeypatch):
    """``met2`` carries a pin of its own (B) and a strip drawn across ``met1``
    pin A's window. Subtracting ``met2``'s port must not take the metal put
    back inside the window with it: the strip stays in ``OBS``, while B's
    port and the rest of A's window stay open."""
    report = base._run(
        tmp_path,
        monkeypatch,
        obs_mode="coarse",
        layout=base._layout(
            base._with(
                (base.MET2_NET, (1.5, 2.5, 4.0, 3.5)),
                (base.MET2_NET, (6.0, 6.0, 7.0, 7.0)),
            )
        ),
        descriptor=base._descriptor(
            [
                {"name": "A", "layer": list(base.MET1_NET), "x": 1.5, "y": 3.0},
                {"name": "B", "layer": list(base.MET2_NET), "x": 6.5, "y": 6.5},
            ]
        ),
    )
    met2 = base._obs_regions(report["_lef_text"])["met2"]
    strip = kdb.Region(_box_um(1.5, 2.5, 4.0, 3.5))
    window = kdb.Region(_box_um(0.6, 1.6, 2.4, 4.4))
    assert not (met2 & strip & window).is_empty()
    assert (met2 & (window - strip)).is_empty()
    assert (met2 & kdb.Region(_box_um(6.0, 6.0, 7.0, 7.0))).is_empty()


#: ``met2`` as sky130's ``met1`` states itself (``sky130_fd_sc_hd__nom.tlef``):
#: a plain ``WIDTH``, the plain ``SPACING`` commented out, the rule only in
#: a ``SPACINGTABLE``.
_SKY130_SHAPED_MET2 = (
    "LAYER met2\n  TYPE ROUTING ;\n  DIRECTION VERTICAL ;\n  PITCH 0.5 ;\n"
    "  OFFSET 0.25 ;\n  WIDTH 0.14 ;\n  # SPACING 0.14 ;\n"
    "  SPACINGTABLE\n    PARALLELRUNLENGTH 0\n    WIDTH 0 0.14\n"
    "    WIDTH 3 0.28 ;\nEND met2\n"
)


def test_sky130_shaped_spacingtable_opens_width_plus_spacing(tmp_path, monkeypatch):
    """A layer whose spacing is only the zero-width row of a ``SPACINGTABLE``
    is sized like one with a plain statement: the ``met1`` pin's window on
    ``met2`` grows by 0.14 + 0.14 per side, and no warning names the layer."""
    report = base._run(
        tmp_path,
        monkeypatch,
        obs_mode="coarse",
        tech_lef_text=base._TECH_LEF_TEXT.replace(
            base._layer_text("met2", "VERTICAL", 0.2, 0.2, 0.5, 0.25),
            _SKY130_SHAPED_MET2,
        ),
    )
    opening = base._opening(report["_lef_text"], "met2")
    assert opening.bbox() == _box_um(0.72, 1.72, 2.28, 4.28)
    assert opening.area() == 1560 * 2560  # one rectangle, (0.72, 1.72) - (2.28, 4.28)
    assert base._pin(report)["obs_covering_layers"] == []
    assert not any("coarse obs: layer 'met2'" in w for w in report["warnings"])
