//! Axis-aligned solids and how they touch -- the contact primitives the
//! box-drawn oriented-path classifier (`oriented_path.rs`) is built on.
//!
//! A pure-geometry module: it knows nothing about conductors or paths, only
//! that two closed axis-aligned boxes are separate, overlapping, touching
//! face-to-face, or touching along an edge or a point -- and how to group
//! items by transitive union (which turns pairwise contacts into runs and
//! connected pieces). Moved out of `oriented_path.rs` unchanged when issue
//! #9434 added 45-degree legs to the path representation.

#![allow(dead_code)]

use super::minmax;
use crate::contract::BoxRequest;

/// Coordinate tolerance (um) for every contact / flushness / equal-extent
/// comparison in this module and in `oriented_path.rs`: 1 pm. `klt mom`'s
/// GDS translation multiplies integer database units by `dbu` (typically
/// 0.001 um) in floating point, so two boxes drawn edge-to-edge in the
/// layout can differ by ~1e-14 um in the request; 1e-6 um absorbs that
/// noise while staying three orders of magnitude below the smallest
/// physically drawable feature (one 1 nm dbu step). Two faces closer than
/// this are *touching*; farther apart, they are *separate*.
pub const CONTACT_TOL_UM: f64 = 1e-6;

/// An axis-aligned rectangular solid, normalised so `lo <= hi` per axis.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(super) struct Solid {
    pub(super) lo: [f64; 3],
    pub(super) hi: [f64; 3],
}

impl Solid {
    pub(super) fn from_box(b: &BoxRequest) -> Solid {
        let (x0, x1) = minmax(b.x0_um, b.x1_um);
        let (y0, y1) = minmax(b.y0_um, b.y1_um);
        let (z0, z1) = minmax(b.z0_um, b.z1_um);
        Solid {
            lo: [x0, y0, z0],
            hi: [x1, y1, z1],
        }
    }

    pub(super) fn extent(&self, k: usize) -> f64 {
        self.hi[k] - self.lo[k]
    }

    pub(super) fn center(&self, k: usize) -> f64 {
        0.5 * (self.lo[k] + self.hi[k])
    }

    pub(super) fn volume(&self) -> f64 {
        self.extent(0) * self.extent(1) * self.extent(2)
    }

    pub(super) fn union_bbox(&self, other: &Solid) -> Solid {
        let mut out = *self;
        for k in 0..3 {
            out.lo[k] = out.lo[k].min(other.lo[k]);
            out.hi[k] = out.hi[k].max(other.hi[k]);
        }
        out
    }

    pub(super) fn as_box(&self) -> BoxRequest {
        BoxRequest {
            x0_um: self.lo[0],
            y0_um: self.lo[1],
            x1_um: self.hi[0],
            y1_um: self.hi[1],
            z0_um: self.lo[2],
            z1_um: self.hi[2],
        }
    }

    pub(super) fn same_interval(&self, other: &Solid, k: usize) -> bool {
        (self.lo[k] - other.lo[k]).abs() <= CONTACT_TOL_UM
            && (self.hi[k] - other.hi[k]).abs() <= CONTACT_TOL_UM
    }
}

/// How two solids' closed regions meet.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Contact {
    /// A gap wider than [`CONTACT_TOL_UM`] on at least one axis.
    Separate,
    /// Positive-volume intersection (overlap beyond tolerance on all three
    /// axes).
    Overlap,
    /// Touching on exactly one axis (`normal`) and overlapping on the other
    /// two: a rectangle of positive area.
    Face { normal: usize },
    /// Touching on two or three axes: a shared edge or corner point only.
    EdgeOrPoint,
}

pub(super) fn contact(a: &Solid, b: &Solid) -> Contact {
    let mut touching = 0;
    let mut normal = 0;
    for k in 0..3 {
        let overlap = a.hi[k].min(b.hi[k]) - a.lo[k].max(b.lo[k]);
        if overlap < -CONTACT_TOL_UM {
            return Contact::Separate;
        }
        if overlap <= CONTACT_TOL_UM {
            touching += 1;
            normal = k;
        }
    }
    match touching {
        0 => Contact::Overlap,
        1 => Contact::Face { normal },
        _ => Contact::EdgeOrPoint,
    }
}

fn find(parent: &mut [usize], mut i: usize) -> usize {
    while parent[i] != i {
        parent[i] = parent[parent[i]];
        i = parent[i];
    }
    i
}

pub(super) fn union(parent: &mut [usize], a: usize, b: usize) {
    let (ra, rb) = (find(parent, a), find(parent, b));
    if ra != rb {
        // Smaller root wins: keeps the grouping independent of union order.
        let (lo, hi) = if ra < rb { (ra, rb) } else { (rb, ra) };
        parent[hi] = lo;
    }
}

/// Group `items` (indices `0..n`) by union-find root, each group ascending,
/// groups ordered by their smallest member.
pub(super) fn groups(parent: &mut [usize]) -> Vec<Vec<usize>> {
    let n = parent.len();
    let mut by_root: Vec<Vec<usize>> = vec![Vec::new(); n];
    for i in 0..n {
        let r = find(parent, i);
        by_root[r].push(i);
    }
    by_root.into_iter().filter(|g| !g.is_empty()).collect()
}
