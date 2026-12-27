"""Method-of-Moments ground-capacitance cross-check for extraction."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from .extract_base import ExtractError, spice_safe_net_name

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ParasiticsDeck


#: Relative permittivity assumed for the `klt mom` cross-check
#: (`--mom-net`, issue #798): SiO2's textbook value, the same
#: ``background_permittivity`` `docs/cli/mom.md`'s own worked examples use.
#: The cross-check needs *some* single value (the deck's curated
#: ``cap_area_ff_um2``/``cap_perim_ff_um`` coefficients do not themselves
#: carry a declared permittivity -- see `_mom_ground_capacitance_for_net`'s
#: docstring for how it is used to invert an implied z-gap from them), and
#: this keeps it identical to `klt mom`'s own existing convention rather
#: than inventing a second one.
MOM_CROSSCHECK_BACKGROUND_PERMITTIVITY = 3.9

#: Vacuum permittivity, F/m (CODATA 2018) -- mirrors
#: `tests/test_mom_validation.py`'s own `EPS0_F_PER_M`, the constant this
#: repo's `klt mom` validation already grades the solver against.
_EPS0_F_PER_M = 8.854_187_812_8e-12

#: How far beyond a net shape's own bounding box the synthesized ground
#: plate (`_mom_ground_capacitance_for_net`) extends, as a multiple of that
#: shape's own implied z-gap. A ground plate exactly the same size as the
#: net's own footprint loses a large share of the net's edge field lines to
#: open space rather than terminating them on the plate below -- the deck's
#: own `cap_area_ff_um2` coefficient implicitly assumes an effectively
#: infinite plane, the same assumption a real PDK's field-solver-derived
#: coefficient table is built from (see `docs/design/extract-fidelity-
#: roadmap.md` section 2.2). `3.0` is not a free parameter tuned to match
#: any particular net -- it was chosen from a convergence sweep run during
#: this feature's implementation (issue #798's PR description records the
#: measured numbers): the self-capacitance of a representative
#: single-shape net moves by less than 0.3% between `2x` and `5x` padding
#: at a fixed panel size, so `3x` sits solidly in the "additional padding no
#: longer changes the answer" regime without materially growing the panel
#: count.
_MOM_CROSSCHECK_GROUND_PAD_FACTOR = 3.0


def _mom_crosscheck_gap_um(cap_area_ff_um2: float, eps_r: float) -> float:
    """Invert the parallel-plate formula ``C/A = eps0 * eps_r / d`` to the
    z-gap ``d`` (in um) a PDK's own ``cap_area_ff_um2`` coefficient implies
    at relative permittivity ``eps_r``.

    This is the exact formula ``tests/test_mom_validation.py``'s
    ``parallel_plate_ff`` (the closed form `klt mom` is graded against)
    computes capacitance *from* -- ``parallel_plate_ff(area, gap, eps_r) ==
    EPS0_F_PER_M * eps_r * (area / gap) * 1e9``, i.e. ``C/A == EPS0_F_PER_M *
    1e9 * eps_r / gap``, solved here for ``gap`` given a *known* ``C/A``
    (the deck's own curated coefficient) instead of a known ``gap``. It does
    not claim to recover the real physical li1/met1-to-substrate distance
    (this repo's decks curate no such stackup height -- see
    :class:`~klayout_tools.decks.ParasiticsDeck`); it is the spacing an
    idealised, infinite parallel plate at relative permittivity ``eps_r``
    would need to reproduce that coefficient's area term. See
    `_mom_ground_capacitance_for_net`'s docstring for how it is used.
    """
    return _EPS0_F_PER_M * 1e9 * eps_r / cap_area_ff_um2


def _mom_ground_capacitance_for_net(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    dbu: float,
    parasitics_deck: ParasiticsDeck,
    metal_index: list[int],
    background_permittivity: float = MOM_CROSSCHECK_BACKGROUND_PERMITTIVITY,
) -> dict[str, Any]:
    """Cross-check one net's lumped-RC ground capacitance against `klt
    mom`'s Method-of-Moments field solver (issue #798, Phase 1b of epic
    #701) -- ``klt extract --mom-net <net>``'s implementation.

    For each of the deck's ``metals`` roles with a curated
    :class:`~klayout_tools.decks.LayerRC` and non-empty geometry on
    ``net`` (read via ``l2n.polygons_of_net``, the same per-net/per-layer
    API :func:`_compute_parasitics` uses), every constituent shape's
    axis-aligned bounding box becomes one `klt mom` conductor panel for
    ``net``, at an idealised z-height derived from *that role's own*
    ``cap_area_ff_um2`` coefficient (see :func:`_mom_crosscheck_gap_um`) --
    a role with a larger area-capacitance coefficient implies a closer
    (smaller-gap) plane, a smaller coefficient a farther one, exactly the
    inverse relationship the parallel-plate formula states. A second
    conductor, ``"gnd"``, is synthesized directly beneath each such shape:
    a plate at ``z=0`` covering that shape's own bbox padded by
    :data:`_MOM_CROSSCHECK_GROUND_PAD_FACTOR` times its implied gap in every
    direction (see that constant's docstring for why a same-size plate
    underestimates the capacitance a real, effectively-infinite ground
    plane would show). `klt mom`'s solver is then run on this synthesized
    two-conductor request directly (:func:`~klayout_tools.mom.
    solve_capacitance_matrix`, no GDS/spec-file round trip), and the
    ``"net"``/``"net"`` diagonal of the returned Maxwell capacitance matrix
    -- the capacitance between ``net`` and ``gnd`` in this isolated
    two-conductor system, the same reading `docs/cli/mom.md`'s own
    parallel-plate worked example uses -- is this net's MoM-derived ground
    capacitance.

    **Scope, stated plainly (this is a cross-check, not a general-purpose
    field solve):** only the deck's ``metals`` roles are modelled -- a net
    whose lumped-RC ground capacitance also draws on the ``poly``/
    ``diffusion`` roles (when a deck curates them; sky130 curates no
    ``diffusion`` role at all, see ``decks/sky130_parasitics.py``) is not
    fully
    represented here, and this function always says so in its returned
    ``warnings``. The synthesized ``gnd`` plate is a *modelling choice*
    (an idealised infinite-plane stand-in), not a measurement of this
    layout's real substrate/well geometry -- exactly the same idealisation
    the lumped-RC coefficient it is compared against already makes (see
    `docs/design/extract-fidelity-roadmap.md` section 2.2's description of
    how a PDK's own area/fringe coefficient table is derived).

    Returns ``{"net", "net_id", "mom_capacitance_ff",
    "background_permittivity", "panel_size_um", "panel_count",
    "ground_pad_factor", "warnings"}``. ``net_id`` is ``net.cluster_id`` --
    the identity of the exact net *object* whose geometry was solved, which
    ``net`` (a layout label) does **not** pin down: several genuinely
    distinct, un-strapped islands can share one label (issue #765/#811), so
    the caller resolves this solve back to its ``_compute_parasitics`` ground
    entry by ``net_id`` rather than re-matching by name (see
    :func:`_mom_ground_entry_for_crosscheck`).
    ``mom_capacitance_ff`` is ``None`` (with an explanatory ``warnings``
    entry, never a silent zero) when ``net`` has no ground-eligible geometry
    on any curated ``metals`` role. Raises :class:`~klayout_tools.mom.
    MomError` (via ``solve_capacitance_matrix``) for a missing/unbuilt
    ``klt_mom_native`` extension or a solver-level failure (a singular
    matrix, or the panel-count guard) -- the caller (`run_extract`) turns
    that into a clean :class:`ExtractError`, matching how every other
    engine-dependency failure in this module is surfaced.
    """
    from . import mom as mom_module

    net_boxes: list[dict[str, float]] = []
    gnd_boxes: list[dict[str, float]] = []
    min_gap_um: float | None = None
    warning_notes = [
        "the `--mom-net` cross-check covers only the deck's `metals` roles "
        "(e.g. li1..met5 for sky130) -- a `poly`/`diffusion` ground-"
        "capacitance role, when curated, is not included in this "
        "comparison, and the synthesized ground plate is an idealised "
        "stand-in, not a measurement of this layout's real substrate/well "
        "geometry; see docs/cli/extract.md's `--mom-net` section"
    ]

    for i, layer_rc in enumerate(parasitics_deck.metals):
        if layer_rc is None or i >= len(metal_index):
            continue
        region = l2n.polygons_of_net(net, metal_index[i])
        if region.is_empty():
            continue
        gap_um = _mom_crosscheck_gap_um(
            layer_rc.cap_area_ff_um2, background_permittivity
        )
        min_gap_um = gap_um if min_gap_um is None else min(min_gap_um, gap_um)
        pad_um = _MOM_CROSSCHECK_GROUND_PAD_FACTOR * gap_um
        region.merged_semantics = False
        for polygon in region.each():
            box = polygon.bbox()
            x0_um = box.left * dbu
            y0_um = box.bottom * dbu
            x1_um = box.right * dbu
            y1_um = box.top * dbu
            net_boxes.append(
                {
                    "x0_um": x0_um,
                    "y0_um": y0_um,
                    "x1_um": x1_um,
                    "y1_um": y1_um,
                    "z0_um": gap_um,
                    "z1_um": gap_um,
                }
            )
            gnd_boxes.append(
                {
                    "x0_um": x0_um - pad_um,
                    "y0_um": y0_um - pad_um,
                    "x1_um": x1_um + pad_um,
                    "y1_um": y1_um + pad_um,
                    "z0_um": 0.0,
                    "z1_um": 0.0,
                }
            )

    if not net_boxes or min_gap_um is None:
        return {
            "net": spice_safe_net_name(net.expanded_name()),
            "net_id": net.cluster_id,
            "mom_capacitance_ff": None,
            "background_permittivity": background_permittivity,
            "panel_size_um": None,
            "panel_count": None,
            "ground_pad_factor": _MOM_CROSSCHECK_GROUND_PAD_FACTOR,
            "warnings": [
                "net has no ground-eligible geometry on any of the deck's "
                "curated `metals` roles -- no `klt mom` cross-check is "
                "possible"
            ],
        }

    panel_size_um = min(mom_module.DEFAULT_PANEL_SIZE_UM, min_gap_um / 4.0)
    try:
        response = mom_module.solve_capacitance_matrix(
            [
                {"name": "net", "boxes": net_boxes},
                {"name": "gnd", "boxes": gnd_boxes},
            ],
            background_permittivity,
            panel_size_um=panel_size_um,
        )
    except mom_module.MomError as exc:
        # Re-raised as `ExtractError` (this module's own engine-failure
        # exception) rather than left as `MomError`: every other
        # engine-dependency failure `run_extract` can hit (an unresolvable
        # PDK, a bad deck) surfaces as `ExtractError`, and `run_extract`
        # does not otherwise know to catch `MomError` -- see this function's
        # docstring.
        raise ExtractError(f"--mom-net cross-check failed: {exc}") from exc
    net_index = response["conductors"].index("net")
    mom_capacitance_ff = response["capacitance_matrix_ff"][net_index][net_index]

    return {
        "net": spice_safe_net_name(net.expanded_name()),
        "net_id": net.cluster_id,
        "mom_capacitance_ff": round(mom_capacitance_ff, 6),
        "background_permittivity": background_permittivity,
        "panel_size_um": round(panel_size_um, 6),
        "panel_count": response["panel_count"],
        "ground_pad_factor": _MOM_CROSSCHECK_GROUND_PAD_FACTOR,
        "warnings": warning_notes + list(response["warnings"]),
    }


def _mom_ground_entry_for_crosscheck(
    ground_nets: list[dict[str, Any]], mom_crosscheck: Mapping[str, Any]
) -> dict[str, Any] | None:
    """Return the :func:`_compute_parasitics` ground entry belonging to the
    exact net object :func:`_mom_ground_capacitance_for_net` solved, or
    ``None`` if that net carries no ground-eligible parasitics geometry.

    **Resolved by ``net_id`` (``Net.cluster_id``), never by name (issue
    #811)** -- the same rule :func:`_inject_parasitics` already follows for
    issue #765. A ``--mom-net`` *name* does not identify a net object:
    several genuinely distinct, electrically unconnected islands can carry
    one layout label (the ``gcd`` corpus block has 105 separate un-strapped
    ``VGND`` islands, 88 ``VPWR``). The solver measures one specific island's
    geometry, while a name-keyed lookup over the ``(net, net_id)``-sorted
    ground list would always return the *smallest-``net_id``* entry sharing
    that label -- so for any duplicated label the solved island's
    capacitance could be written onto a different island's SPICE ``C`` card
    and ``parasitics.nets[]`` entry, with the reported
    ``lumped_rc_capacitance_ff``/``delta_ff`` comparing two different pieces
    of geometry. Keying both halves on the id the solve already carries makes
    them agree by construction rather than by iteration-order coincidence.
    """
    net_id = mom_crosscheck["net_id"]
    return next((entry for entry in ground_nets if entry["net_id"] == net_id), None)
