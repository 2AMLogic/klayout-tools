//! The self term of a panel, integrated over its own rectangle (#10895).
//!
//! [`kernel_average`] is the area average of `1 / sqrt(r^2 + h^2)` over a
//! rectangle of half sides `a`, `b`: the potential a unit charge density
//! spread over the panel produces at its own centre, `h` away from the
//! sheet. `h = 0` is the singular self term; `h > 0` is an image charge as
//! its own panel sees it. On a square of side `s` the self term is the
//! classic `4 ln(1 + sqrt 2) / s`, which the fill used to take for every
//! panel at `s = sqrt(area)`. A long rectangle averages far lower, because
//! most of it lies well away from its centre, so the equal-area square
//! overstated a narrow panel's self term and the solve left most of its
//! charge unplaced. [`Panel::side_vectors`] carries the real sides.

use std::f64::consts::TAU;

use crate::geometry::Panel;

use super::norm3;

/// The panel's half sides, the shorter first.
pub(super) fn half_sides(panel: &Panel) -> (f64, f64) {
    let a = 0.5 * norm3(&panel.side_vectors[0]);
    let b = 0.5 * norm3(&panel.side_vectors[1]);
    if a <= b {
        (a, b)
    } else {
        (b, a)
    }
}

/// Area average of `1 / sqrt(r^2 + h^2)` over the rectangle of half sides
/// `a`, `b` centred on the origin. The charge and its images must both be
/// averaged over this one shape: as the charge approaches a PEC plane its
/// image term cancels the self term exactly, which two shapes cannot do.
pub(super) fn kernel_average(a: f64, b: f64, h: f64) -> f64 {
    let r = a.hypot(b).hypot(h);
    (a * (b / a.hypot(h)).asinh() + b * (a / b.hypot(h)).asinh() - h * (a * b).atan2(h * r))
        / (a * b)
}

/// The length of the arc of the circle of radius `rho` about the centre of
/// the rectangle of half sides `a <= b` that lies inside it: the whole
/// circle up to `a`, then a little less past each of the two sides.
pub(super) fn arc(a: f64, b: f64, rho: f64) -> f64 {
    TAU * rho - 4.0 * rho * (a / rho).min(1.0).acos() - 4.0 * rho * (b / rho).min(1.0).acos()
}
