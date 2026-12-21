//! Surface discretisation: turn each conductor's axis-aligned box(es) into a
//! flat set of constant-charge-density panels for the potential-coefficient
//! matrix fill in `solver.rs`.

use crate::contract::{BoxRequest, ConductorRequest};

/// Oriented series paths for mixed-axis windings (L/U traces, square
/// spirals) -- increment (iii), issue #2728: a separate representation
/// alongside the parallel-bundle model below, not a relaxation of
/// `classify_bars`. `solid` holds the box-contact primitives that classifier
/// is built on; `polygon_path` decomposes a constant-width polygon outline
/// with 45-degree legs (issue #9434) into the same oriented path.
pub(crate) mod oriented_path;
pub(crate) mod polygon_path;
pub(crate) mod solid;

/// One flat rectangular panel: a constant-charge-density collocation point
/// (`center`) with an `area` (um^2), tagged with the index of the conductor
/// it belongs to (an index into the caller's conductor-name list).
///
/// `side_vectors` carries the panel's two in-plane edge vectors (um): the
/// point `center + (xi/2) * side_vectors[0] + (eta/2) * side_vectors[1]`
/// sweeps the panel for `xi, eta` in `[-1, 1]`. The near-field kernel fill
/// in `solver.rs` integrates over the panel through exactly that map
/// (`panel_pair_potential_average`); the far-field centroid kernel ignores
/// it, which is why it lives next to the geometry rather than inside the
/// kernel's own data.
#[derive(Debug, Clone, Copy)]
pub struct Panel {
    pub center: [f64; 3],
    pub area_um2: f64,
    pub conductor_index: usize,
    pub side_vectors: [[f64; 3]; 2],
}

/// Minimum extent (um) below which a box dimension is treated as exactly
/// zero (a flat plate / a degenerate wall to skip), guarding against
/// floating-point noise in caller-supplied coordinates rather than requiring
/// exact equality.
const EPS_UM: f64 = 1e-9;

/// Upper bound on total panel count. The dense potential-coefficient matrix
/// is `O(n^2)` in both memory and per-iteration solve time (a full matrix at
/// this cap is `8000^2 * 8 bytes` ~= 512 MiB), so an unreasonably fine
/// `panel_size_um` relative to a large conductor -- most likely a caller
/// mismatching scale between a tiny and a huge conductor in the same request
/// -- fails fast with a clear message instead of exhausting memory or
/// hanging on an oversized solve. `solver.rs`'s iterative (preconditioned CG)
/// solve (#799) is materially cheaper at this scale than the direct `O(n^3)`
/// LU factorisation it replaced -- see
/// `docs/design/mom-iterative-solver.md` -- but the dense `O(n^2)` fill this
/// guard bounds is unchanged by that; a matrix-free reformulation would be
/// needed to lift this cap meaningfully, not just a faster solve step. MVP
/// conductor counts (a handful of plates/coax cross-sections) stay far under
/// this cap at the default `panel_size_um`; raise it, or increase
/// `panel_size_um`, if a legitimate geometry needs more panels than this.
const MAX_PANELS: usize = 8000;

/// Discretise every conductor's boxes into panels, target panel edge length
/// `panel_size_um`. Returns an error string (surfaced to the caller as a
/// `ValueError`) if a conductor has no boxes, a box is a degenerate point/line
/// (zero area on every face), `panel_size_um` is not positive, or the
/// resulting panel count would exceed `MAX_PANELS`.
pub fn discretize(
    conductors: &[ConductorRequest],
    panel_size_um: f64,
) -> Result<Vec<Panel>, String> {
    if panel_size_um <= 0.0 {
        return Err(format!(
            "panel_size_um must be positive, got {panel_size_um}"
        ));
    }
    if conductors.is_empty() {
        return Err("at least one conductor is required".to_string());
    }

    // Count the panels each box *would* produce before generating any of
    // them -- a caller mismatching a very fine panel_size_um against a very
    // large conductor can imply an astronomical panel count (e.g. 1e12),
    // and materialising that many `Panel`s (even transiently, before a
    // post-hoc length check) is exactly the OOM/hang this guard exists to
    // avoid. `estimated_panel_count` uses saturating arithmetic, so a
    // request that would overflow lands well above `MAX_PANELS` and is
    // rejected without ever allocating.
    let mut estimated_total: u64 = 0;
    for conductor in conductors {
        if conductor.boxes.is_empty() {
            return Err(format!(
                "conductor {:?} has no boxes -- every conductor needs at least one",
                conductor.name
            ));
        }
        for b in &conductor.boxes {
            estimated_total =
                estimated_total.saturating_add(estimated_panel_count(b, panel_size_um));
        }
        if estimated_total > MAX_PANELS as u64 {
            return Err(format!(
                "geometry would discretise into more than {MAX_PANELS} panels \
                 (a dense O(n^2) solve at that size risks exhausting memory) \
                 -- increase panel_size_um, or check for a large scale mismatch \
                 between conductors in this request"
            ));
        }
    }

    let mut panels = Vec::new();
    for (conductor_index, conductor) in conductors.iter().enumerate() {
        let before = panels.len();
        for b in &conductor.boxes {
            discretize_box(b, panel_size_um, conductor_index, &mut panels);
        }
        if panels.len() == before {
            return Err(format!(
                "conductor {:?} produced zero panels -- every box is a degenerate point or line (check x0/x1, y0/y1)",
                conductor.name
            ));
        }
        dedupe_coincident_panels(&mut panels, before);
    }
    Ok(panels)
}

/// Remove exact-duplicate panels (identical center, within `EPS_UM`) that
/// were added for *this* conductor since index `start`, keeping the first
/// occurrence of each.
///
/// A multi-box conductor -- e.g. a coax-style shield built from several
/// abutting wall boxes (see `docs/cli/mom.md`'s "Worked example: coax") --
/// can have two different boxes meet at a right-angle corner such that one
/// box's outward face and its neighbour's outward face occupy the *exact
/// same* 3D rectangle (one wall's `y0` face and the perpendicular wall's
/// `y1` face, both spanning the same `x`/`z` range at their shared `y`).
/// Both panels describe the identical physical patch of the conductor's own
/// surface: keeping both double-counts that patch in the potential-
/// coefficient fill, and gives `solver.rs` two panels at `r = 0` of each
/// other -- a divide-by-zero in the off-diagonal `1/(4 pi eps r)` kernel.
///
/// This generalises the flat-plate case just above (`z0_um == z1_um` emits
/// one face, not six coincident ones, "avoiding... a singular matrix") from
/// one box's own opposite faces to two *different* boxes of the same
/// conductor. Only ever compares panels within one conductor -- a genuine
/// coincidence *between* different conductors (overlapping/short-circuited
/// surfaces) is a malformed request, not a discretisation artefact to paper
/// over, and is left for the solver to report as singular/ill-conditioned.
fn dedupe_coincident_panels(panels: &mut Vec<Panel>, start: usize) {
    let mut seen: std::collections::HashSet<[i64; 3]> = std::collections::HashSet::new();
    let mut write = start;
    for read in start..panels.len() {
        if seen.insert(quantize(&panels[read].center)) {
            panels.swap(write, read);
            write += 1;
        }
    }
    panels.truncate(write);
}

/// Quantise a panel center to `EPS_UM` resolution for exact-duplicate
/// detection (a `HashSet` needs `Eq`/`Hash`, which `f64` does not
/// implement).
fn quantize(center: &[f64; 3]) -> [i64; 3] {
    [
        (center[0] / EPS_UM).round() as i64,
        (center[1] / EPS_UM).round() as i64,
        (center[2] / EPS_UM).round() as i64,
    ]
}

/// Upper bound on the number of panels `discretize_box` would emit for `b`,
/// computed without generating any of them (see `discretize`'s early guard).
/// Saturates at `u64::MAX` rather than overflowing/panicking on pathological
/// (huge extent, tiny panel size) inputs.
fn estimated_panel_count(b: &BoxRequest, panel_size_um: f64) -> u64 {
    let (x0, x1) = minmax(b.x0_um, b.x1_um);
    let (y0, y1) = minmax(b.y0_um, b.y1_um);
    let (z0, z1) = minmax(b.z0_um, b.z1_um);
    let flat = (z1 - z0).abs() < EPS_UM;

    let nx = face_segment_count(x1 - x0, panel_size_um);
    let ny = face_segment_count(y1 - y0, panel_size_um);
    let nz = face_segment_count(z1 - z0, panel_size_um);

    let xy_face = nx.saturating_mul(ny);
    if flat {
        return xy_face;
    }
    let yz_face = ny.saturating_mul(nz);
    let xz_face = nx.saturating_mul(nz);
    // top + bottom (xy_face each) + 2x side walls in each of the other two
    // orientations.
    xy_face
        .saturating_mul(2)
        .saturating_add(yz_face.saturating_mul(2))
        .saturating_add(xz_face.saturating_mul(2))
}

/// Segment count along one axis for `subdivide_1d`'s `n`, as a `u64` (a
/// zero/near-zero extent -- a degenerate wall `emit_face` skips entirely --
/// contributes `0`, matching that skip rather than the `.max(1)` floor
/// `subdivide_1d` itself applies to a *non-degenerate* extent).
fn face_segment_count(extent: f64, panel_size_um: f64) -> u64 {
    if extent.abs() < EPS_UM {
        return 0;
    }
    let n = (extent.abs() / panel_size_um).round();
    if !n.is_finite() || n < 1.0 {
        1
    } else {
        n as u64
    }
}

/// Subdivide a box's surface into panels appended to `out`.
///
/// A box with `z0_um == z1_um` is a flat plate: a single face in the XY
/// plane is emitted (not six coincident faces, which would make the
/// potential-coefficient matrix singular). A box with `z1_um > z0_um` emits
/// all six faces of the rectangular prism; any face with zero area (e.g. a
/// box that is itself a zero-width wall in X or Y) is silently skipped.
fn discretize_box(
    b: &BoxRequest,
    panel_size_um: f64,
    conductor_index: usize,
    out: &mut Vec<Panel>,
) {
    let (x0, x1) = minmax(b.x0_um, b.x1_um);
    let (y0, y1) = minmax(b.y0_um, b.y1_um);
    let (z0, z1) = minmax(b.z0_um, b.z1_um);

    let flat = (z1 - z0).abs() < EPS_UM;

    // Top/bottom (XY) faces.
    emit_face(
        (x0, x1),
        (y0, y1),
        panel_size_um,
        |u, v| [u, v, z1],
        conductor_index,
        out,
    );
    if !flat {
        emit_face(
            (x0, x1),
            (y0, y1),
            panel_size_um,
            |u, v| [u, v, z0],
            conductor_index,
            out,
        );
        // Side walls: X-normal (YZ faces) at x0 and x1.
        emit_face(
            (y0, y1),
            (z0, z1),
            panel_size_um,
            |u, v| [x0, u, v],
            conductor_index,
            out,
        );
        emit_face(
            (y0, y1),
            (z0, z1),
            panel_size_um,
            |u, v| [x1, u, v],
            conductor_index,
            out,
        );
        // Side walls: Y-normal (XZ faces) at y0 and y1.
        emit_face(
            (x0, x1),
            (z0, z1),
            panel_size_um,
            |u, v| [u, y0, v],
            conductor_index,
            out,
        );
        emit_face(
            (x0, x1),
            (z0, z1),
            panel_size_um,
            |u, v| [u, y1, v],
            conductor_index,
            out,
        );
    }
}

// --- PEEC bar/filament discretisation ---------------------------------------
//
// Turns each of a conductor's box(es) into a "bar": a current-flow axis (the
// box's longest dimension -- see `MIN_BAR_ASPECT_RATIO`) plus a grid of
// cross-section filaments spanning the bar's full length. A conductor may
// contribute more than one box (e.g. a coax shield's several wall segments,
// #1841's "increment (i)") -- each box is classified and discretised
// independently, with every resulting filament tagged back to the owning
// conductor (see `Filament::conductor_index`), so `peec.rs`'s pairwise fill
// naturally sums contributions across a multi-box conductor's filaments. This
// is a *volumetric* discretisation (unlike `discretize`'s surface panels),
// feeding `peec::solve_inductance_matrix_nh`/`peec::resistance_ohm` rather
// than `solver::solve_capacitance_matrix_ff`. See docs/cli/mom.md's "PEEC
// inductance/resistance" section for the full scope and the reasoning behind
// the restrictions below.

/// Minimum current-flow-axis aspect ratio (`length / max(other two
/// extents)`) a box must have to be treated as a PEEC "bar" -- i.e. a
/// conductor whose current flow is well-approximated as uniform along one
/// axis. A conductor whose box is not at least this elongated (e.g. a square
/// pad or via) is rejected with a clear error rather than silently given a
/// made-up current-flow direction -- see docs/cli/mom.md's "PEEC
/// inductance/resistance" section.
pub const MIN_BAR_ASPECT_RATIO: f64 = 3.0;

/// Upper bound on total filament count across every conductor. PEEC's
/// pairwise mutual-inductance fill is `O(f^2)` in the total filament count
/// `f` (see `peec::solve_inductance_matrix_nh`); this cap keeps that
/// quadratic accumulation bounded, the same role `MAX_PANELS` plays for the
/// capacitance solve's dense matrix (looser here since PEEC has no `O(n^3)`
/// factorisation to worry about).
const MAX_FILAMENTS: usize = 6000;

pub(crate) const AXIS_NAMES: [&str; 3] = ["x", "y", "z"];

/// One PEEC current-flow filament: a thin bar-shaped sub-element spanning its
/// own conductor's full bar length along that conductor's current-flow axis,
/// carried as an explicit 3-D centreline segment.
///
/// Before issue #1842 this was a *transverse-plane* position only, because
/// every filament in a request was guaranteed parallel, aligned and
/// equal-length (`classify_shared_axis_bars`'s shared-axis/shared-span
/// checks). With those checks relaxed, a filament pair can differ in
/// direction *and* in axial position, so the pair's mutual inductance needs
/// both endpoints, not a scalar separation -- see
/// `peec::mutual_geom_um`.
#[derive(Debug, Clone, Copy)]
pub struct Filament {
    pub conductor_index: usize,
    /// Centreline start point (um), in request (x, y, z) coordinates.
    pub start_um: [f64; 3],
    /// Centreline end point (um). `end_um - start_um` is the filament's
    /// current-flow direction *and* its length.
    pub end_um: [f64; 3],
    pub area_um2: f64,
    /// The filament's two transverse extents (um), in ascending axis-index
    /// order over the two non-axis coordinates -- i.e. the filament's true
    /// rectangular cross-section width and height, not just their product
    /// (`area_um2`). `peec::self_partial_inductance_nh` needs the actual
    /// rectangle shape (not merely its area) for the exact Hoer & Love
    /// closed-form self-inductance (issue #836) -- an equal-area substitute
    /// shape is exactly the approximation that closed form replaces.
    pub extent_um: [f64; 2],
}

impl Filament {
    /// Centreline length (um).
    pub fn length_um(&self) -> f64 {
        let mut acc = 0.0;
        for k in 0..3 {
            let d = self.end_um[k] - self.start_um[k];
            acc += d * d;
        }
        acc.sqrt()
    }
}

/// The bar geometry PEEC discretises every conductor into: every conductor's
/// cross-section filaments (each an explicit 3-D centreline segment), plus
/// each conductor's own axial length (um).
///
/// Conductors no longer need to share a current-flow axis or an axial span
/// (issue #1842) -- `conductor_length_um` is therefore per conductor, not one
/// value for the whole request.
#[derive(Debug)]
pub struct BarLayout {
    pub filaments: Vec<Filament>,
    /// Each filament's share of its conductor's unit terminal current,
    /// parallel to `filaments` (issue #2729). A parallel-bundle conductor's
    /// filaments each carry `1 / N` of the current (the plain bundle
    /// average); a series winding's filaments each carry their cross-section
    /// area fraction of their *own leg's* current (every leg carries the full
    /// terminal current, because legs are in series). `peec` weights every
    /// partial-inductance pair term by `w_i * w_j`.
    pub filament_weight: Vec<f64>,
    /// Each conductor's own bar length (um), indexed by the same conductor
    /// index `Filament::conductor_index` carries. For a series winding this
    /// is its total electrical centreline length.
    pub conductor_length_um: Vec<f64>,
    /// The series legs of every winding conductor (empty for a layout with
    /// only parallel bundles), in conductor then traversal order. Resistance
    /// of a winding is the sum over its legs (`peec::resistance_ohm`).
    pub series_segments: Vec<SeriesSegment>,
}

/// One series leg of a winding conductor, as far as DC resistance needs it:
/// electrical centreline length and conducting cross-section area.
#[derive(Debug, Clone, Copy)]
pub struct SeriesSegment {
    pub conductor_index: usize,
    pub length_um: f64,
    pub area_um2: f64,
}

/// One box (of a conductor, which may contribute more than one -- see the
/// "PEEC bar/filament discretisation" module docs above) reduced to "bar"
/// terms. `pub(crate)` (rather than module-private): both `discretize_bars`
/// (PEEC filament discretisation) and `fullwave::classify_conductors` (the
/// frequency-domain retarded solve, #893) need this shared shape -- see
/// `classify_shared_axis_bars` below, the common validation both paths call
/// through.
pub(crate) struct Bar {
    pub(crate) axis: usize,
    pub(crate) axis_lo_um: f64,
    pub(crate) axis_hi_um: f64,
    /// The two non-axis extents, in ascending axis-index order.
    pub(crate) transverse_um: [(f64, f64); 2],
}

pub(crate) fn classify_bar(name: &str, b: &BoxRequest) -> Result<Bar, String> {
    let (x0, x1) = minmax(b.x0_um, b.x1_um);
    let (y0, y1) = minmax(b.y0_um, b.y1_um);
    let (z0, z1) = minmax(b.z0_um, b.z1_um);
    let lo = [x0, y0, z0];
    let hi = [x1, y1, z1];
    let extent = [x1 - x0, y1 - y0, z1 - z0];

    for (i, e) in extent.iter().enumerate() {
        if *e < EPS_UM {
            return Err(format!(
                "conductor {name:?}: this bar-shaped-conductor discretisation (used by both \
                 PEEC inductance/resistance and the full-wave retarded solve) requires a \
                 true 3-D bar (non-zero extent on every axis) -- its {} extent is ~0 (a \
                 flat/zero-thickness box, fine for capacitance, has no cross-sectional area \
                 to carry current)",
                AXIS_NAMES[i]
            ));
        }
    }

    let axis = (0..3)
        .max_by(|&a, &c| extent[a].partial_cmp(&extent[c]).unwrap())
        .expect("0..3 is non-empty");
    let other: Vec<usize> = (0..3).filter(|&i| i != axis).collect();
    let max_other = extent[other[0]].max(extent[other[1]]);
    if extent[axis] < MIN_BAR_ASPECT_RATIO * max_other {
        return Err(format!(
            "conductor {name:?}: this bar-shaped-conductor discretisation requires an \
             elongated conductor (its longest axis at least {MIN_BAR_ASPECT_RATIO}x its \
             other two extents, so 'current flows along the long axis' is a defensible \
             approximation) -- got extents x={:.4}um \
             y={:.4}um z={:.4}um, not elongated enough; a conductor this close to \
             square/cubic (e.g. a pad or a via) has no well-defined single current-flow \
             direction under this MVP's model",
            extent[0], extent[1], extent[2]
        ));
    }

    Ok(Bar {
        axis,
        axis_lo_um: lo[axis],
        axis_hi_um: hi[axis],
        transverse_um: [(lo[other[0]], hi[other[0]]), (lo[other[1]], hi[other[1]])],
    })
}

/// Validate that every box, of every conductor, is individually bar-shaped
/// (see `MIN_BAR_ASPECT_RATIO`), and that every box of a *multi-box*
/// conductor shares its conductor's one current-flow axis and `[lo, hi]`
/// extent along it (#1841's "increment (i)" -- "multi-box conductors
/// sharing one axis"). This is the precondition **both** `discretize_bars`
/// (PEEC filament discretisation, #797) and `classify_full_wave_bars`
/// (the frequency-domain retarded solve, #893) require, factored out so the
/// two callers can never drift apart on what "bar-shaped" means.
///
/// Issue #1842 (increment (ii) of `docs/design/mom-general-conductor-geometry.md`,
/// landed in #1879) removed the two *cross-conductor* relational checks this
/// function's pre-#1842 ancestor carried -- that every conductor share one
/// current-flow axis, and that every conductor span the same `[lo, hi]`
/// along it. Both existed only because `peec::mutual_inductance_h` was the
/// parallel/aligned/equal-length special case of Neumann's formula; with
/// `peec::mutual_geom_um` handling filament pairs of arbitrary relative
/// orientation and offset, neither restriction is load-bearing any more.
/// What remains: every box must individually be a bar (a well-defined
/// single current-flow direction -- the filament bundle is still a bundle
/// of *straight* segments), and a multi-box conductor's own boxes must be
/// parallel co-spanning bars (otherwise the conductor has no single bar
/// length for `BarLayout::conductor_length_um` and no single equivalent
/// thin wire for the full-wave solve). Mixed-axis boxes within one
/// conductor (e.g. a coax shield's four wall segments) still need the
/// general Ruehli mesh, a follow-up beyond increments (i) and (ii). See
/// docs/cli/mom.md's "PEEC inductance/resistance" section.
///
/// Increment (iii) (#2728) classifies an open mixed-axis *winding* into an
/// explicit series path in [`oriented_path`] instead of relaxing this
/// function: its parallel-bundle checks stay exactly as they are. The static
/// PEEC solve (`discretize_bars`, #2729) routes such a conductor to the
/// series-path model, and so does the full-wave sweep
/// (`classify_full_wave_bars`, #2730); a winding therefore never reaches this
/// function.
///
/// Returns one entry **per box** (not per conductor, now that a conductor
/// may contribute more than one), in request order (conductor order, then
/// box order within each conductor). Each entry is
/// `(conductor_index, conductor_name, Bar)`: `conductor_index` is the
/// owning conductor's position in `conductors` (not the entry's own
/// position in `bars`, which no longer lines up 1:1 with conductor
/// position) -- this is what lets `discretize_bars` attribute a box's
/// filaments back to the right conductor, and what lets
/// `classify_full_wave_bars` aggregate a multi-box conductor's boxes into
/// one equivalent wire.
pub(crate) fn classify_bars(
    conductors: &[ConductorRequest],
) -> Result<Vec<(usize, &str, Bar)>, String> {
    if conductors.is_empty() {
        return Err("at least one conductor is required".to_string());
    }

    let mut bars: Vec<(usize, &str, Bar)> = Vec::new();
    for (conductor_index, c) in conductors.iter().enumerate() {
        if c.boxes.is_empty() {
            return Err(format!(
                "conductor {:?}: this bar-shaped-conductor discretisation requires every \
                 conductor to have at least one box (got 0)",
                c.name
            ));
        }
        for b in &c.boxes {
            bars.push((conductor_index, c.name.as_str(), classify_bar(&c.name, b)?));
        }
    }

    // Increment (i)'s within-conductor discipline (#1841): a multi-box
    // conductor's own boxes must be parallel, co-spanning bars -- otherwise
    // the conductor has no single bar length (`BarLayout::conductor_length_um`,
    // the DC-resistance length) and no single equivalent thin wire for the
    // full-wave solve. `bars` is grouped by conductor (they were pushed in
    // conductor order above), so each conductor's slice is contiguous.
    let mut group_start = 0usize;
    for c in conductors {
        let group = &bars[group_start..group_start + c.boxes.len()];
        group_start += c.boxes.len();
        let (axis, lo, hi) = {
            let first = &group[0].2;
            (first.axis, first.axis_lo_um, first.axis_hi_um)
        };
        for (_, _, bar) in group.iter().skip(1) {
            if bar.axis != axis {
                return Err(format!(
                    "conductor {:?}: this bar-shaped-conductor discretisation requires a \
                     multi-box conductor's own boxes to share the same current-flow axis -- \
                     its first box is along {}, but a later box is along {}; mixed-axis \
                     geometry within one conductor (e.g. a coax shield's four wall segments, \
                     an L-shaped loop) needs the general Ruehli mesh, a follow-up beyond \
                     this MVP's one-axis-per-conductor bar model",
                    c.name, AXIS_NAMES[axis], AXIS_NAMES[bar.axis]
                ));
            }
            if (bar.axis_lo_um - lo).abs() > EPS_UM || (bar.axis_hi_um - hi).abs() > EPS_UM {
                return Err(format!(
                    "conductor {:?}: this bar-shaped-conductor discretisation requires a \
                     multi-box conductor's own boxes to share the same length and axial \
                     alignment -- its first box spans [{lo:.4}, {hi:.4}] um along {}, but a \
                     later box spans [{:.4}, {:.4}] um; offset/unequal-length bars within \
                     one conductor need the general Ruehli mesh, a follow-up beyond this MVP",
                    c.name, AXIS_NAMES[axis], bar.axis_lo_um, bar.axis_hi_um
                ));
            }
        }
    }

    Ok(bars)
}

/// The one current-flow axis and `[lo, hi]` axial span shared by *every*
/// conductor in `bars`, or `None` when they do not all share one. Each
/// conductor's own span (its boxes are guaranteed co-axis/co-spanning by
/// [`classify_bars`]) is represented by its first entry; `bars` being
/// grouped by conductor, a conductor's later boxes are skipped.
///
/// No longer a precondition of the solve itself (see `classify_bars`), but
/// still the precondition of the derived **transmission-line** quantities in
/// `fullwave.rs` (characteristic impedance, propagation constant, port
/// de-embedding), which are only meaningful for conductors running alongside
/// each other over a common axial span.
pub(crate) fn shared_axial_span(bars: &[(usize, &str, Bar)]) -> Option<(usize, f64, f64)> {
    let mut span: Option<(usize, f64, f64)> = None;
    let mut prev_index: Option<usize> = None;
    for (conductor_index, _, bar) in bars {
        if prev_index == Some(*conductor_index) {
            continue;
        }
        prev_index = Some(*conductor_index);
        match span {
            None => span = Some((bar.axis, bar.axis_lo_um, bar.axis_hi_um)),
            Some((axis, lo, hi)) => {
                if bar.axis != axis
                    || (bar.axis_lo_um - lo).abs() > EPS_UM
                    || (bar.axis_hi_um - hi).abs() > EPS_UM
                {
                    return None;
                }
            }
        }
    }
    span
}

/// Map a bar-local `(axial, u, v)` coordinate triple back to request
/// `(x, y, z)`, where `u`/`v` are the two non-axis coordinates in ascending
/// axis-index order (the same convention `Bar::transverse_um` uses).
fn to_xyz_on_axis(axis: usize, axial: f64, u: f64, v: f64) -> [f64; 3] {
    let mut out = [0.0_f64; 3];
    let mut transverse = [u, v].into_iter();
    for (i, slot) in out.iter_mut().enumerate() {
        *slot = if i == axis {
            axial
        } else {
            transverse.next().expect("exactly two non-axis coordinates")
        };
    }
    out
}

/// How one conductor is handed to its mesher: the shared result of the
/// topology routing every consumer runs on every conductor. Private to this
/// module -- the static PEEC discretisation (`discretize_bars`) generates
/// filaments from it, and the full-wave classification
/// (`classify_full_wave_bars`) builds its equivalent wire or keeps the path
/// to mesh leg by leg.
enum Plan<'a> {
    /// A parallel bundle: one entry per box, in box order, every entry tagged
    /// with the conductor's request-level index.
    Bundle(Vec<(usize, &'a str, Bar)>),
    /// A series winding.
    Path(oriented_path::OrientedPath),
}

/// Route one conductor to its mesher: decide its topology first (parallel
/// bundle vs series winding, issue #2729), then validate the outcome. This
/// is the one place both solves agree on request-index attribution and on
/// rejection text.
///
/// A conductor that is neither keeps the legacy `classify_bars` rejection
/// message (so existing diagnostics and tests are unchanged), extended with
/// the reason it is not a winding either. A conductor whose boxes are a
/// valid bundle but whose polygon classification fails (issue #9434: the
/// outline is read first, never its bbox) reports that failure alone.
fn plan_conductor<'a>(conductor_index: usize, c: &'a ConductorRequest) -> Result<Plan<'a>, String> {
    match oriented_path::classify_conductor_topology(conductor_index, c) {
        Ok(oriented_path::ConductorTopology::ParallelBundle) => {
            let mut bars = classify_bars(std::slice::from_ref(c))?;
            // `classify_bars` sees one conductor at a time, so its own index
            // is always 0: re-tag every box with the request-level index.
            for entry in &mut bars {
                entry.0 = conductor_index;
            }
            Ok(Plan::Bundle(bars))
        }
        Ok(oriented_path::ConductorTopology::OrientedPath(path)) => Ok(Plan::Path(path)),
        Err(path_err) => Err(match classify_bars(std::slice::from_ref(c)) {
            Err(legacy) => {
                format!("{legacy} (it is not a supported series winding either: {path_err})")
            }
            Ok(_) => path_err,
        }),
    }
}

/// Discretise every conductor's box(es) into bar/filament layouts, target
/// filament edge length `filament_size_um`. Every box, of every conductor,
/// must be individually bar-shaped (see `MIN_BAR_ASPECT_RATIO`), and a
/// multi-box conductor's own boxes must share one current-flow axis and
/// axial extent -- see docs/cli/mom.md's "PEEC inductance/resistance"
/// section for why these MVP restrictions exist and what a follow-up would
/// need to relax them. A multi-box conductor's several boxes each get their
/// own filament grid; every filament is tagged with `Filament::
/// conductor_index` (the owning conductor's position in `conductors`), so
/// `peec.rs`'s pairwise fill sums a multi-box conductor's filaments together
/// transparently.
pub fn discretize_bars(
    conductors: &[ConductorRequest],
    filament_size_um: f64,
) -> Result<BarLayout, String> {
    if filament_size_um <= 0.0 {
        return Err(format!(
            "filament_size_um must be positive, got {filament_size_um}"
        ));
    }
    if conductors.is_empty() {
        return Err("at least one conductor is required".to_string());
    }

    // Decide each conductor's topology first (parallel bundle vs series
    // winding, issue #2729) through the adapter the full-wave classification
    // shares, so request order, index attribution and diagnostics have one
    // owner. One plan per conductor, in request order.
    let mut plans: Vec<Plan> = Vec::with_capacity(conductors.len());
    for (conductor_index, c) in conductors.iter().enumerate() {
        plans.push(plan_conductor(conductor_index, c)?);
    }

    // Pre-count bundle filaments before generating any of them, mirroring
    // `discretize`'s panel guard -- fail fast on a scale-mismatched request
    // rather than materialise an astronomical filament count. (Windings are
    // guarded by `discretize_oriented_path` itself; the total is re-checked
    // below.)
    let mut estimated_total: u64 = 0;
    for plan in &plans {
        if let Plan::Bundle(bars) = plan {
            for (_, _, bar) in bars {
                let n0 = face_segment_count(
                    bar.transverse_um[0].1 - bar.transverse_um[0].0,
                    filament_size_um,
                );
                let n1 = face_segment_count(
                    bar.transverse_um[1].1 - bar.transverse_um[1].0,
                    filament_size_um,
                );
                estimated_total = estimated_total.saturating_add(n0.saturating_mul(n1));
            }
        }
    }
    if estimated_total > MAX_FILAMENTS as u64 {
        return Err(format!(
            "PEEC cross-section discretisation would produce more than {MAX_FILAMENTS} \
             filaments -- increase filament_size_um, or check for a scale mismatch between \
             conductors in this request"
        ));
    }

    let mut filaments = Vec::new();
    let mut filament_weight = Vec::new();
    let mut series_segments = Vec::new();
    let mut conductor_length_um = vec![0.0; conductors.len()];
    for plan in &plans {
        match plan {
            Plan::Bundle(bars) => {
                let first = filaments.len();
                for (conductor_index, name, bar) in bars {
                    let before = filaments.len();
                    let (u0, u1) = bar.transverse_um[0];
                    let (v0, v1) = bar.transverse_um[1];
                    // A multi-box conductor's boxes are guaranteed co-spanning
                    // by `classify_bars`, so any one of them gives the
                    // conductor's bar length.
                    conductor_length_um[*conductor_index] = bar.axis_hi_um - bar.axis_lo_um;
                    for (uc, ulen) in subdivide_1d(u0, u1, filament_size_um) {
                        for (vc, vlen) in subdivide_1d(v0, v1, filament_size_um) {
                            filaments.push(Filament {
                                conductor_index: *conductor_index,
                                start_um: to_xyz_on_axis(bar.axis, bar.axis_lo_um, uc, vc),
                                end_um: to_xyz_on_axis(bar.axis, bar.axis_hi_um, uc, vc),
                                area_um2: ulen * vlen,
                                extent_um: [ulen, vlen],
                            });
                        }
                    }
                    if filaments.len() == before {
                        return Err(format!(
                            "conductor {name:?} produced zero PEEC filaments (degenerate \
                             cross-section)"
                        ));
                    }
                }
                // Equal-current bundle: every filament carries 1/N.
                let n = (filaments.len() - first) as f64;
                filament_weight.extend(std::iter::repeat_n(1.0 / n, filaments.len() - first));
            }
            Plan::Path(path) => append_series_path(
                path,
                filament_size_um,
                &mut filaments,
                &mut filament_weight,
                &mut series_segments,
                &mut conductor_length_um,
            )?,
        }
    }
    if filaments.len() > MAX_FILAMENTS {
        return Err(format!(
            "PEEC cross-section discretisation would produce more than {MAX_FILAMENTS} \
             filaments -- increase filament_size_um, or check for a scale mismatch between \
             conductors in this request"
        ));
    }

    Ok(BarLayout {
        filaments,
        filament_weight,
        conductor_length_um,
        series_segments,
    })
}

/// Discretise one series winding and append its filaments, current weights
/// and resistance legs. Every leg carries the full terminal current (legs are
/// in series); within a leg the current splits over the cross-section
/// filaments in proportion to their area (uniform current density). A
/// filament's direction already follows the traversal, so the signed Neumann
/// interaction between legs needs no further per-leg sign.
fn append_series_path(
    path: &oriented_path::OrientedPath,
    filament_size_um: f64,
    filaments: &mut Vec<Filament>,
    filament_weight: &mut Vec<f64>,
    series_segments: &mut Vec<SeriesSegment>,
    conductor_length_um: &mut [f64],
) -> Result<(), String> {
    let path_filaments = oriented_path::discretize_oriented_path(path, filament_size_um)?;
    for seg in &path.segments {
        let mine: Vec<&oriented_path::PathFilament> = path_filaments
            .iter()
            .filter(|f| f.segment_index == seg.segment_index)
            .collect();
        let area: f64 = mine.iter().map(|f| f.filament.area_um2).sum();
        if mine.is_empty() || area <= 0.0 {
            return Err(format!(
                "winding conductor index {} produced zero PEEC filaments (degenerate \
                 cross-section)",
                seg.conductor_index
            ));
        }
        for f in mine {
            filaments.push(f.filament);
            filament_weight.push(f.filament.area_um2 / area);
        }
        series_segments.push(SeriesSegment {
            conductor_index: seg.conductor_index,
            length_um: seg.length_um(),
            area_um2: area,
        });
    }
    conductor_length_um[path.conductor_index] = path.total_length_um();
    Ok(())
}

/// Build a [`BarLayout`] of series windings only (one per path, each path's
/// `conductor_index` its slot) -- used by the solver's unit tests to exercise
/// `OrientedPath::reversed` and hand-built paths directly.
#[cfg(test)]
pub(crate) fn layout_from_paths(
    paths: &[oriented_path::OrientedPath],
    filament_size_um: f64,
) -> Result<BarLayout, String> {
    let mut filaments = Vec::new();
    let mut filament_weight = Vec::new();
    let mut series_segments = Vec::new();
    let count = paths
        .iter()
        .map(|p| p.conductor_index + 1)
        .max()
        .unwrap_or(0);
    let mut conductor_length_um = vec![0.0; count];
    for p in paths {
        append_series_path(
            p,
            filament_size_um,
            &mut filaments,
            &mut filament_weight,
            &mut series_segments,
            &mut conductor_length_um,
        )?;
    }
    Ok(BarLayout {
        filaments,
        filament_weight,
        conductor_length_um,
        series_segments,
    })
}

fn minmax(a: f64, b: f64) -> (f64, f64) {
    if a <= b {
        (a, b)
    } else {
        (b, a)
    }
}

/// Subdivide a `(u0,u1) x (v0,v1)` rectangular face into a grid of panels,
/// mapping each `(u_center, v_center)` collocation point to 3D via `to_xyz`.
/// Skips the face entirely if either extent is ~zero (a degenerate wall).
fn emit_face(
    (u0, u1): (f64, f64),
    (v0, v1): (f64, f64),
    panel_size_um: f64,
    to_xyz: impl Fn(f64, f64) -> [f64; 3],
    conductor_index: usize,
    out: &mut Vec<Panel>,
) {
    let du = u1 - u0;
    let dv = v1 - v0;
    if du.abs() < EPS_UM || dv.abs() < EPS_UM {
        return;
    }
    for (uc, ulen) in subdivide_1d(u0, u1, panel_size_um) {
        for (vc, vlen) in subdivide_1d(v0, v1, panel_size_um) {
            // `to_xyz` is affine in (u, v), so the side vectors are exact
            // chord differences between opposite edge midpoints -- evaluated
            // here rather than assumed axis-aligned so the panel's own
            // parameterisation stays the single source of truth.
            let u_lo = to_xyz(uc - ulen / 2.0, vc);
            let u_hi = to_xyz(uc + ulen / 2.0, vc);
            let v_lo = to_xyz(uc, vc - vlen / 2.0);
            let v_hi = to_xyz(uc, vc + vlen / 2.0);
            out.push(Panel {
                center: to_xyz(uc, vc),
                area_um2: ulen * vlen,
                conductor_index,
                side_vectors: [sub3(u_hi, u_lo), sub3(v_hi, v_lo)],
            });
        }
    }
}

fn sub3(a: [f64; 3], b: [f64; 3]) -> [f64; 3] {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}

/// Split `[lo, hi]` into `n = max(1, round((hi-lo)/panel_size)))` equal
/// segments, returning each segment's `(center, length)`. `pub(crate)`:
/// `fullwave.rs` reuses this for its axial mesh (the same uniform-grid
/// convention `discretize`/`discretize_bars` already use for panels/
/// filaments).
pub(crate) fn subdivide_1d(lo: f64, hi: f64, panel_size: f64) -> Vec<(f64, f64)> {
    let extent = hi - lo;
    let n = ((extent / panel_size).round() as usize).max(1);
    let len = extent / n as f64;
    (0..n).map(|i| (lo + (i as f64 + 0.5) * len, len)).collect()
}

// --- full-wave (retarded-kernel) bar geometry -------------------------------
//
// The frequency-domain solve (`fullwave.rs`, #893) reuses the same
// bar-shaped-conductor restriction as PEEC (`classify_bars` above) but needs
// coarser information than PEEC's filament bundle: just each conductor's
// equivalent-wire centreline (for inter-segment distance *and* the
// `dl . dl'` orientation factor the retarded kernel carries) and total
// cross-sectional area (to derive an effective thin-wire radius for its own
// self term) -- see `fullwave.rs`'s module docs for why a single equivalent
// wire per conductor, refined only along its own axial direction, is this
// MVP's tractable scope.

/// One conductor's geometry as seen by the full-wave solve: its equivalent
/// thin wire's centreline (start/end, um, in request `(x, y, z)`
/// coordinates) and total cross-sectional area (um^2, used to derive an
/// equivalent thin-wire radius `sqrt(area / pi)`).
///
/// Before issue #1842 this was a transverse-plane centroid only, valid
/// because every conductor was guaranteed parallel and co-spanning. With
/// that restriction relaxed, the retarded kernel needs each wire's full 3-D
/// centreline.
#[derive(Debug, Clone, Copy)]
pub struct FullWaveConductorGeom {
    pub start_um: [f64; 3],
    pub end_um: [f64; 3],
    pub area_um2: f64,
}

/// The bar geometry the full-wave solve discretises every conductor into:
/// each conductor's [`FullWaveConductorGeom`], in the same order as the
/// request's `conductors`, plus the `[lo, hi]` axial span they all share
/// **if** they share one.
///
/// `shared_axial_span` is `None` for cross-axis or axially-offset requests,
/// and always for a request containing a series winding. The retarded
/// impedance fill itself does not need it (issue #1842), but the derived
/// transmission-line quantities and port de-embedding do -- see
/// `fullwave::solve_full_wave_sweep`.
///
/// `windings[i]` is `Some` exactly when conductor `i` is a series winding
/// (issue #2730): the solve then meshes the path's legs individually instead
/// of the one equivalent straight wire `conductors[i]` describes (for a
/// winding that entry only records the terminal-to-terminal chord and the
/// volume-equivalent area, for diagnostics).
pub struct FullWaveBarLayout {
    pub shared_axial_span: Option<(f64, f64)>,
    pub conductors: Vec<FullWaveConductorGeom>,
    pub windings: Vec<Option<oriented_path::OrientedPath>>,
}

/// Classify every conductor's box(es) into the bar geometry the full-wave
/// retarded solve needs. Each conductor is routed by [`plan_conductor`] --
/// the same adapter the static PEEC solve (`discretize_bars`) uses, so the
/// two meshers cannot drift on topology routing, index attribution or
/// rejection text: a parallel bundle goes through
/// `classify_bars` (every box individually bar-shaped; a multi-box
/// conductor's own boxes co-axis and co-spanning) and is combined into the
/// single equivalent thin wire this module's docs describe -- total
/// cross-sectional area is the sum of each box's transverse rectangle area,
/// and the transverse centroid is that same area-weighted average, the
/// natural generalisation of "one equivalent wire per conductor" from one
/// box to several (e.g. a coax shield's wall segments combine into one
/// effective shield wire); a connected non-branching mixed-axis chain is kept
/// as its [`oriented_path::OrientedPath`] (issue #2730). The shared axis index
/// itself is not part of [`FullWaveBarLayout`] -- unlike PEEC's `BarLayout`,
/// `fullwave.rs` never needs to name it (its error messages only reference
/// axial positions/distances, already axis-agnostic).
pub fn classify_full_wave_bars(
    conductors: &[ConductorRequest],
) -> Result<FullWaveBarLayout, String> {
    if conductors.is_empty() {
        return Err("at least one conductor is required".to_string());
    }

    // Per-conductor routing through the same adapter the static PEEC
    // discretisation (`discretize_bars`) uses, so a request classifies the
    // same way for both solves. `bars` collects the bundle conductors' per-box
    // bars (request-index tagged, box order) and `windings` keeps one slot
    // per conductor, both in request order.
    let mut bars: Vec<(usize, &str, Bar)> = Vec::new();
    let mut windings: Vec<Option<oriented_path::OrientedPath>> =
        Vec::with_capacity(conductors.len());
    for (conductor_index, c) in conductors.iter().enumerate() {
        match plan_conductor(conductor_index, c)? {
            Plan::Bundle(one) => {
                bars.extend(one);
                windings.push(None);
            }
            Plan::Path(path) => windings.push(Some(path)),
        }
    }
    let any_winding = windings.iter().any(Option::is_some);
    let shared_axial_span = if any_winding {
        None
    } else {
        shared_axial_span(&bars).map(|(_axis, lo, hi)| (lo, hi))
    };

    // Per-conductor aggregation over the per-box bars. `classify_bars`
    // guarantees a conductor's boxes share one axis and axial span, so their
    // box-local `(u, v)` transverse coordinates are comparable and one
    // equivalent-wire centreline per conductor is well-defined.
    let mut area_um2 = vec![0.0_f64; conductors.len()];
    let mut weighted_centroid_um = vec![[0.0_f64; 2]; conductors.len()];
    let mut first_bar: Vec<Option<&Bar>> = vec![None; conductors.len()];
    for (conductor_index, _, bar) in &bars {
        if first_bar[*conductor_index].is_none() {
            first_bar[*conductor_index] = Some(bar);
        }
        let (u0, u1) = bar.transverse_um[0];
        let (v0, v1) = bar.transverse_um[1];
        let area = (u1 - u0) * (v1 - v0);
        area_um2[*conductor_index] += area;
        weighted_centroid_um[*conductor_index][0] += area * 0.5 * (u0 + u1);
        weighted_centroid_um[*conductor_index][1] += area * 0.5 * (v0 + v1);
    }

    // For a bundle conductor `area_um2[i]` is a sum of strictly-positive
    // per-box areas (every box passed `classify_bar`'s non-zero-extent
    // check), and it contributed at least one box (`classify_bars` rejects
    // zero boxes) -- so this division is never by zero.
    let geoms: Vec<FullWaveConductorGeom> = (0..conductors.len())
        .map(|i| {
            if let Some(path) = &windings[i] {
                let length_um = path.total_length_um();
                let volume_um3: f64 = path
                    .segments
                    .iter()
                    .map(|s| s.length_um() * s.area_um2())
                    .sum();
                return FullWaveConductorGeom {
                    start_um: path.start_terminal_um(),
                    end_um: path.end_terminal_um(),
                    area_um2: volume_um3 / length_um,
                };
            }
            let bar = first_bar[i].expect("classify_bars rejects zero-box conductors");
            let uc = weighted_centroid_um[i][0] / area_um2[i];
            let vc = weighted_centroid_um[i][1] / area_um2[i];
            FullWaveConductorGeom {
                start_um: to_xyz_on_axis(bar.axis, bar.axis_lo_um, uc, vc),
                end_um: to_xyz_on_axis(bar.axis, bar.axis_hi_um, uc, vc),
                area_um2: area_um2[i],
            }
        })
        .collect();

    Ok(FullWaveBarLayout {
        shared_axial_span,
        conductors: geoms,
        windings,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn one_box_conductor(name: &str, b: BoxRequest) -> ConductorRequest {
        ConductorRequest::from_boxes(name.to_string(), vec![b], None)
    }

    #[test]
    fn flat_plate_emits_one_face_only() {
        let c = one_box_conductor(
            "plate",
            BoxRequest {
                x0_um: 0.0,
                y0_um: 0.0,
                x1_um: 2.0,
                y1_um: 2.0,
                z0_um: 1.0,
                z1_um: 1.0,
            },
        );
        let panels = discretize(&[c], 1.0).unwrap();
        // 2x2 um face at panel_size 1.0um -> 2x2 = 4 panels, all at z=1.0.
        assert_eq!(panels.len(), 4);
        assert!(panels.iter().all(|p| (p.center[2] - 1.0).abs() < 1e-12));
        let total_area: f64 = panels.iter().map(|p| p.area_um2).sum();
        assert!((total_area - 4.0).abs() < 1e-9);
    }

    #[test]
    fn thick_box_emits_six_faces() {
        let c = one_box_conductor(
            "box",
            BoxRequest {
                x0_um: 0.0,
                y0_um: 0.0,
                x1_um: 1.0,
                y1_um: 1.0,
                z0_um: 0.0,
                z1_um: 1.0,
            },
        );
        let panels = discretize(&[c], 0.5).unwrap();
        // Each face is 1x1um subdivided into 2x2 = 4 panels; 6 faces -> 24.
        assert_eq!(panels.len(), 24);
        let total_area: f64 = panels.iter().map(|p| p.area_um2).sum();
        // Surface area of a 1x1x1 cube = 6.
        assert!((total_area - 6.0).abs() < 1e-9);
    }

    #[test]
    fn empty_conductors_is_an_error() {
        assert!(discretize(&[], 1.0).is_err());
    }

    #[test]
    fn zero_panel_size_is_an_error() {
        let c = one_box_conductor(
            "plate",
            BoxRequest {
                x0_um: 0.0,
                y0_um: 0.0,
                x1_um: 1.0,
                y1_um: 1.0,
                z0_um: 0.0,
                z1_um: 0.0,
            },
        );
        assert!(discretize(&[c], 0.0).is_err());
    }

    #[test]
    fn degenerate_point_box_is_an_error() {
        let c = one_box_conductor(
            "point",
            BoxRequest {
                x0_um: 1.0,
                y0_um: 1.0,
                x1_um: 1.0,
                y1_um: 1.0,
                z0_um: 0.0,
                z1_um: 0.0,
            },
        );
        assert!(discretize(&[c], 1.0).is_err());
    }

    #[test]
    fn excessive_panel_count_is_a_clean_error_not_a_panic() {
        // A huge plate discretised far too finely relative to its size --
        // e.g. a mismatched-scale request pairing a tiny conductor's
        // panel_size_um with a much larger one -- must fail fast with a
        // message, not attempt an O(n^2) allocation.
        let c = one_box_conductor(
            "huge",
            BoxRequest {
                x0_um: 0.0,
                y0_um: 0.0,
                x1_um: 1000.0,
                y1_um: 1000.0,
                z0_um: 0.0,
                z1_um: 0.0,
            },
        );
        let err = discretize(&[c], 0.5).unwrap_err();
        assert!(err.contains("panels"), "unexpected error message: {err}");
    }

    #[test]
    fn mismatched_scale_rejected_without_materialising_panels() {
        // A tiny (nm-scale) conductor paired with a very large plate at a
        // panel size sized for the tiny one implies an astronomical (e.g.
        // ~1e12) panel count -- must be rejected by the pre-count guard
        // before any allocation is attempted, or this test would hang/OOM
        // rather than complete quickly.
        let tiny = one_box_conductor(
            "tiny",
            BoxRequest {
                x0_um: 0.0,
                y0_um: 0.0,
                x1_um: 0.002,
                y1_um: 0.002,
                z0_um: 0.0,
                z1_um: 0.0,
            },
        );
        let big = one_box_conductor(
            "big",
            BoxRequest {
                x0_um: 0.0,
                y0_um: 0.0,
                x1_um: 1000.0,
                y1_um: 1000.0,
                z0_um: 500.0,
                z1_um: 500.0,
            },
        );
        let err = discretize(&[tiny, big], 0.001).unwrap_err();
        assert!(err.contains("panels"), "unexpected error message: {err}");
    }

    #[test]
    fn abutting_boxes_at_a_right_angle_corner_do_not_emit_coincident_panels() {
        // Two boxes of the same conductor meeting at a right-angle corner --
        // the exact shape of the coax fixture's shield walls
        // (docs/design/mom-iterative-solver.md's "Fixing a fill bug the
        // direct solve had been hiding", #799). Box "north" spans the full
        // x range at y=[8,9]; box "east" spans x=[8,9] at y=[1,8]. North's
        // y0 (bottom) face and east's y1 (top) face both lie in the y=8
        // plane and overlap over x=[8,9] -- without deduplication this
        // would emit two panels at the exact same 3-D location, each a
        // divide-by-zero (`r = 0`) away from the other in the
        // potential-coefficient fill.
        let c = ConductorRequest::from_boxes(
            "shield".to_string(),
            vec![
                BoxRequest {
                    x0_um: 0.0,
                    y0_um: 8.0,
                    x1_um: 9.0,
                    y1_um: 9.0,
                    z0_um: 0.0,
                    z1_um: 0.5,
                },
                BoxRequest {
                    x0_um: 8.0,
                    y0_um: 1.0,
                    x1_um: 9.0,
                    y1_um: 8.0,
                    z0_um: 0.0,
                    z1_um: 0.5,
                },
            ],
            None,
        );
        let panels = discretize(&[c], 0.5).unwrap();

        // No two panels share a (quantised) center -- the coincident pair
        // this fixture is built to trigger was actually removed, not just
        // absent by chance.
        let mut seen = std::collections::HashSet::new();
        for panel in &panels {
            let key = quantize(&panel.center);
            assert!(
                seen.insert(key),
                "duplicate panel center {:?} survived deduplication",
                panel.center
            );
        }

        // Sanity: deduplication actually removed panels relative to the
        // naive per-box sum (2 panels at the shared corner, at panel_size
        // 0.5um over a 1x0.5um overlap strip) -- this assertion would catch
        // a regression where `dedupe_coincident_panels` silently became a
        // no-op.
        let naive_total: usize = [
            BoxRequest {
                x0_um: 0.0,
                y0_um: 8.0,
                x1_um: 9.0,
                y1_um: 9.0,
                z0_um: 0.0,
                z1_um: 0.5,
            },
            BoxRequest {
                x0_um: 8.0,
                y0_um: 1.0,
                x1_um: 9.0,
                y1_um: 8.0,
                z0_um: 0.0,
                z1_um: 0.5,
            },
        ]
        .iter()
        .map(|b| {
            let mut out = Vec::new();
            discretize_box(b, 0.5, 0, &mut out);
            out.len()
        })
        .sum();
        assert!(
            panels.len() < naive_total,
            "expected deduplication to remove at least one coincident panel: \
             deduped={}, naive sum={naive_total}",
            panels.len()
        );
    }
    // --- bar/filament (PEEC) discretisation ---------------------------------

    fn bar_box(x1: f64, y1: f64, z1: f64) -> BoxRequest {
        BoxRequest {
            x0_um: 0.0,
            y0_um: 0.0,
            x1_um: x1,
            y1_um: y1,
            z0_um: 0.0,
            z1_um: z1,
        }
    }

    #[test]
    fn straight_bar_discretises_into_a_filament_grid() {
        // Length along x (100um), 2x2um cross section in y/z.
        let c = one_box_conductor("wire", bar_box(100.0, 2.0, 2.0));
        let layout = discretize_bars(&[c], 1.0).unwrap();
        assert_eq!(layout.conductor_length_um, vec![100.0]);
        // 2x2um cross section at 1um filament size -> 2x2 = 4 filaments.
        assert_eq!(layout.filaments.len(), 4);
        let total_area: f64 = layout.filaments.iter().map(|f| f.area_um2).sum();
        assert!((total_area - 4.0).abs() < 1e-9);
        // Every filament runs the full 100um along x (the longest extent).
        for f in &layout.filaments {
            assert!((f.length_um() - 100.0).abs() < 1e-9);
            assert!((f.start_um[0] - 0.0).abs() < 1e-12);
            assert!((f.end_um[0] - 100.0).abs() < 1e-12);
            assert_eq!(f.start_um[1], f.end_um[1]);
            assert_eq!(f.start_um[2], f.end_um[2]);
        }
    }

    #[test]
    fn near_cubic_box_is_rejected_as_not_bar_shaped() {
        // Aspect ratio ~1:1:1 -- no well-defined current-flow axis.
        let c = one_box_conductor("pad", bar_box(5.0, 5.0, 5.0));
        let err = discretize_bars(&[c], 1.0).unwrap_err();
        assert!(err.contains("bar-shaped"), "unexpected error: {err}");
    }

    #[test]
    fn flat_zero_thickness_box_is_rejected_for_peec() {
        // Fine for capacitance (a flat plate), but has no cross-sectional
        // area to carry current.
        let c = one_box_conductor("plate", bar_box(10.0, 10.0, 0.0));
        let err = discretize_bars(&[c], 1.0).unwrap_err();
        assert!(err.contains("3-D bar"), "unexpected error: {err}");
    }

    #[test]
    fn multi_box_conductor_is_accepted_and_each_box_gets_its_own_filament_grid() {
        // "shield" is built from two wall-segment boxes -- the coax-shield
        // shape (#1841's "increment (i)"): a north wall and a south wall,
        // each its own box of the *same* electrical conductor, sharing the
        // x current-flow axis and the same [0, 100]um axial span. "core" is
        // an ordinary single-box conductor on the same axis/span.
        let shield = ConductorRequest::from_boxes(
            "shield".to_string(),
            vec![
                BoxRequest {
                    x0_um: 0.0,
                    y0_um: 8.0,
                    x1_um: 100.0,
                    y1_um: 9.0,
                    z0_um: 0.0,
                    z1_um: 2.0,
                },
                BoxRequest {
                    x0_um: 0.0,
                    y0_um: -9.0,
                    x1_um: 100.0,
                    y1_um: -8.0,
                    z0_um: 0.0,
                    z1_um: 2.0,
                },
            ],
            None,
        );
        let core = one_box_conductor("core", bar_box(100.0, 2.0, 2.0));
        let layout = discretize_bars(&[shield, core], 1.0).unwrap();

        // Per-conductor lengths: both the two-box "shield" and the single-box
        // "core" span [0, 100]um along x (issue #1842 made this per conductor
        // rather than one request-wide bar length).
        assert_eq!(layout.conductor_length_um, vec![100.0, 100.0]);

        // Each shield wall is 1um(y) x 2um(z) -> 1x2 = 2 filaments per wall,
        // two walls -> 4 filaments, all tagged conductor_index 0 (shield's
        // position in the request). Core is 2x2um -> 4 filaments, tagged
        // conductor_index 1.
        let shield_filaments = layout
            .filaments
            .iter()
            .filter(|f| f.conductor_index == 0)
            .count();
        let core_filaments = layout
            .filaments
            .iter()
            .filter(|f| f.conductor_index == 1)
            .count();
        assert_eq!(
            shield_filaments, 4,
            "expected 4 filaments across shield's 2 boxes"
        );
        assert_eq!(
            core_filaments, 4,
            "expected 4 filaments for core's single box"
        );
        assert_eq!(layout.filaments.len(), 8);
    }

    #[test]
    fn multi_box_conductor_with_boxes_on_different_axes_is_still_rejected() {
        // A conductor's own boxes must also share one current-flow axis --
        // mixed-axis geometry (even within one electrical conductor) is
        // increment (ii)'s territory, not this increment's.
        let l_shaped = ConductorRequest::from_boxes(
            "l".to_string(),
            vec![
                bar_box(100.0, 2.0, 2.0), // along x
                BoxRequest {
                    x0_um: 0.0,
                    y0_um: 0.0,
                    x1_um: 2.0,
                    y1_um: 100.0,
                    z0_um: 0.0,
                    z1_um: 2.0,
                }, // along y
            ],
            None,
        );
        let err = discretize_bars(&[l_shaped], 1.0).unwrap_err();
        assert!(
            err.contains("same current-flow axis"),
            "unexpected error: {err}"
        );
    }

    /// Issue #1842: a request mixing current-flow axes (the L-shaped-loop
    /// case the old `classify_shared_axis_bars` rejected outright) is now
    /// accepted, with each conductor's filaments carrying its own direction.
    #[test]
    fn mixed_axis_conductors_are_accepted() {
        let along_x = one_box_conductor("a", bar_box(100.0, 2.0, 2.0));
        let along_y = ConductorRequest::from_boxes(
            "b".to_string(),
            vec![BoxRequest {
                x0_um: 200.0,
                y0_um: 0.0,
                x1_um: 202.0,
                y1_um: 100.0,
                z0_um: 0.0,
                z1_um: 2.0,
            }],
            None,
        );
        let layout = discretize_bars(&[along_x, along_y], 1.0).unwrap();
        assert_eq!(layout.conductor_length_um, vec![100.0, 100.0]);
        // Conductor 0's filaments run along x, conductor 1's along y.
        let a = layout
            .filaments
            .iter()
            .find(|f| f.conductor_index == 0)
            .unwrap();
        let b = layout
            .filaments
            .iter()
            .find(|f| f.conductor_index == 1)
            .unwrap();
        assert!((a.end_um[0] - a.start_um[0]).abs() > 1.0);
        assert_eq!(a.start_um[1], a.end_um[1]);
        assert!((b.end_um[1] - b.start_um[1]).abs() > 1.0);
        assert_eq!(b.start_um[0], b.end_um[0]);
    }

    /// Issue #1842: conductors of different length / axial offset (the
    /// "offset loop" case the old shared-axial-span check rejected) are now
    /// accepted, each carrying its own bar length.
    #[test]
    fn mismatched_length_or_alignment_is_accepted() {
        let short = one_box_conductor("a", bar_box(100.0, 2.0, 2.0));
        let long = ConductorRequest::from_boxes(
            "b".to_string(),
            vec![BoxRequest {
                x0_um: 30.0,
                y0_um: 10.0,
                x1_um: 230.0,
                y1_um: 12.0,
                z0_um: 0.0,
                z1_um: 2.0,
            }],
            None,
        );
        let layout = discretize_bars(&[short, long], 1.0).unwrap();
        assert_eq!(layout.conductor_length_um, vec![100.0, 200.0]);
    }

    #[test]
    fn excessive_filament_count_is_a_clean_error() {
        // Long enough to satisfy the bar-shape aspect-ratio guard (length
        // 100000um vs a 1000x1000um cross section), but that same
        // 1000x1000um cross section at a 0.01um filament size implies ~1e10
        // filaments -- must fail fast rather than allocate.
        let c = one_box_conductor("wire", bar_box(100_000.0, 1000.0, 1000.0));
        let err = discretize_bars(&[c], 0.01).unwrap_err();
        assert!(err.contains("filaments"), "unexpected error: {err}");
    }
}
