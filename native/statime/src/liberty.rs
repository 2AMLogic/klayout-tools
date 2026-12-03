//! A liberty (`.lib`) parser scoped to what NLDM gate-level STA needs:
//! library-level units, and per-cell pin direction/capacitance plus
//! `timing()` arcs (`cell_rise`/`cell_fall`/`rise_transition`/`fall_transition`
//! 2D lookup tables).
//!
//! This is **not** a general liberty parser -- it does not model power
//! tables, `bus`/`bundle` pins, statetable-based sequential cells, or
//! multi-corner `operating_conditions` selection (real STA does; this spike
//! reads whichever single `.lib` file it is pointed at, exactly the same
//! single-corner scope `klt synthesize`'s own `abc -liberty` invocation
//! already has, per `docs/design/yosys-synthesis-spike.md`).
//! The shared `klt-liberty-parse` crate parses the grammar, units, and NLDM tables.

use klt_liberty_parse::{
    find_complex_attr, find_groups, find_simple_attr, parse_arc_kind, parse_cap_unit,
    parse_table_parts, parse_time_unit, parse_top, Group, Member,
};
pub use klt_liberty_parse::{ArcKind, LibertyError};
use std::collections::HashMap;

// ---------------------------------------------------------------------
// Semantic model
// ---------------------------------------------------------------------

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Direction {
    Input,
    Output,
    Inout,
}

/// `timing_sense` -- determines which input edge maps to which output edge
/// for a given arc. `NonUnate` is also this parser's default when the
/// attribute is absent, which is the conservative choice (evaluate both
/// input edges for either output edge) rather than assuming a polarity
/// that might be wrong.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TimingSense {
    Positive,
    Negative,
    NonUnate,
}

/// A 2D NLDM lookup table: rows indexed by `index_1` (input transition,
/// ns), columns by `index_2` (output load, pF).
#[derive(Debug, Clone)]
pub struct Table2D {
    pub index1: Vec<f64>,
    pub index2: Vec<f64>,
    pub values: Vec<Vec<f64>>,
}

#[derive(Debug, Clone)]
pub struct TimingArcTables {
    pub related_pin: String,
    pub kind: Option<ArcKind>,
    pub sense: TimingSense,
    pub cell_rise: Option<Table2D>,
    pub cell_fall: Option<Table2D>,
    pub rise_transition: Option<Table2D>,
    pub fall_transition: Option<Table2D>,
}

#[derive(Debug, Clone)]
pub struct Pin {
    pub name: String,
    pub direction: Direction,
    /// Average of rise/fall input capacitance (pF), or the bare
    /// `capacitance` attribute when rise/fall aren't split. 0 for outputs.
    pub capacitance_pf: f64,
    pub arcs: Vec<TimingArcTables>,
}

#[derive(Debug, Clone)]
pub struct Cell {
    pub name: String,
    pub pins: HashMap<String, Pin>,
}

#[derive(Debug, Clone)]
pub struct Library {
    pub name: String,
    /// Multiply liberty time-unit values by this to get nanoseconds.
    pub time_unit_to_ns: f64,
    /// Multiply liberty cap-unit values by this to get picofarads.
    pub cap_unit_to_pf: f64,
    pub cells: HashMap<String, Cell>,
}

fn parse_table(group: &Group) -> Table2D {
    let parts = parse_table_parts(group);
    Table2D {
        index1: parts.index1,
        index2: parts.index2,
        values: parts.values,
    }
}

fn parse_timing_sense(members: &[Member]) -> TimingSense {
    match find_simple_attr(members, "timing_sense").map(|v| v.as_str()) {
        Some("positive_unate") => TimingSense::Positive,
        Some("negative_unate") => TimingSense::Negative,
        _ => TimingSense::NonUnate,
    }
}

fn parse_pin(group: &Group) -> Pin {
    let name = group
        .args
        .first()
        .map(|v| v.as_str().to_string())
        .unwrap_or_default();
    let direction = match find_simple_attr(&group.members, "direction").map(|v| v.as_str()) {
        Some("output") => Direction::Output,
        Some("inout") => Direction::Inout,
        _ => Direction::Input,
    };
    let rise_cap = find_simple_attr(&group.members, "rise_capacitance")
        .and_then(|v| v.as_str().parse::<f64>().ok());
    let fall_cap = find_simple_attr(&group.members, "fall_capacitance")
        .and_then(|v| v.as_str().parse::<f64>().ok());
    let bare_cap = find_simple_attr(&group.members, "capacitance")
        .and_then(|v| v.as_str().parse::<f64>().ok());
    let capacitance_pf = match (rise_cap, fall_cap, bare_cap) {
        (Some(r), Some(f), _) => (r + f) / 2.0,
        (_, _, Some(c)) => c,
        _ => 0.0,
    };

    let mut arcs = Vec::new();
    for timing_group in find_groups(&group.members, "timing") {
        let related_pin = find_simple_attr(&timing_group.members, "related_pin")
            .map(|v| v.as_str().to_string())
            .unwrap_or_default();
        let kind = parse_arc_kind(&timing_group.members);
        let sense = parse_timing_sense(&timing_group.members);
        let cell_rise = find_groups(&timing_group.members, "cell_rise")
            .first()
            .map(|g| parse_table(g));
        let cell_fall = find_groups(&timing_group.members, "cell_fall")
            .first()
            .map(|g| parse_table(g));
        let rise_transition = find_groups(&timing_group.members, "rise_transition")
            .first()
            .map(|g| parse_table(g));
        let fall_transition = find_groups(&timing_group.members, "fall_transition")
            .first()
            .map(|g| parse_table(g));
        arcs.push(TimingArcTables {
            related_pin,
            kind: Some(kind),
            sense,
            cell_rise,
            cell_fall,
            rise_transition,
            fall_transition,
        });
    }

    Pin {
        name,
        direction,
        capacitance_pf,
        arcs,
    }
}

fn parse_cell(group: &Group) -> Cell {
    let name = group
        .args
        .first()
        .map(|v| v.as_str().to_string())
        .unwrap_or_default();
    let mut pins = HashMap::new();
    for pin_group in find_groups(&group.members, "pin") {
        let pin = parse_pin(pin_group);
        pins.insert(pin.name.clone(), pin);
    }
    Cell { name, pins }
}

/// Parse an entire liberty file's text into a [`Library`].
///
/// Every `cell()` group in the file is parsed (not just ones a particular
/// netlist references) -- selective parsing is a valid future optimisation
/// but this spike measures the full, general parse path.
pub fn parse(src: &str) -> Result<Library, LibertyError> {
    let top = parse_top(src)?;
    if top.name != "library" {
        return Err(LibertyError(format!(
            "expected top-level 'library' group, got '{}'",
            top.name
        )));
    }
    let name = top
        .args
        .first()
        .map(|v| v.as_str().to_string())
        .unwrap_or_default();
    let time_unit_to_ns = find_simple_attr(&top.members, "time_unit")
        .map(|v| parse_time_unit(v.as_str()))
        .unwrap_or(1.0);
    let cap_unit_to_pf = find_complex_attr(&top.members, "capacitive_load_unit")
        .map(parse_cap_unit)
        .unwrap_or(1.0);

    let mut cells = HashMap::new();
    for cell_group in find_groups(&top.members, "cell") {
        let cell = parse_cell(cell_group);
        cells.insert(cell.name.clone(), cell);
    }

    Ok(Library {
        name,
        time_unit_to_ns,
        cap_unit_to_pf,
        cells,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const MINI_LIB: &str = r#"
library ("test_lib") {
    time_unit : "10ps";
    capacitive_load_unit(2.0, "ff");

    cell ("BUF1") {
        area : 1.0;
        pin ("A") {
            direction : "input";
            capacitance : 0.002;
        }
        pin ("Y") {
            direction : "output";
            timing () {
                related_pin : "A";
                timing_sense : "positive_unate";
                cell_rise ("d") {
                    index_1 ("0.01, 0.5");
                    index_2 ("0.005, 0.2");
                    values ("0.10, 0.20", \
                            "0.30, 0.40");
                }
                cell_fall ("d") {
                    index_1 ("0.01, 0.5");
                    index_2 ("0.005, 0.2");
                    values ("0.11, 0.21", \
                            "0.31, 0.41");
                }
                rise_transition ("d") {
                    index_1 ("0.01, 0.5");
                    index_2 ("0.005, 0.2");
                    values ("0.05, 0.06", \
                            "0.07, 0.08");
                }
                fall_transition ("d") {
                    index_1 ("0.01, 0.5");
                    index_2 ("0.005, 0.2");
                    values ("0.15, 0.16", \
                            "0.17, 0.18");
                }
            }
        }
    }

    cell ("DFF1") {
        ff (IQ, IQN) {
            clocked_on : "CLK";
            next_state : "D";
        }
        pin ("CLK") {
            direction : "input";
            capacitance : 0.003;
        }
        pin ("D") {
            direction : "input";
            capacitance : 0.002;
            timing () {
                related_pin : "CLK";
                timing_type : "setup_rising";
            }
        }
        pin ("Q") {
            direction : "output";
            timing () {
                related_pin : "CLK";
                timing_type : "rising_edge";
                cell_rise ("d") {
                    index_1 ("0.01, 0.5");
                    index_2 ("0.005, 0.2");
                    values ("0.40, 0.45", \
                            "0.50, 0.55");
                }
                cell_fall ("d") {
                    index_1 ("0.01, 0.5");
                    index_2 ("0.005, 0.2");
                    values ("0.40, 0.45", \
                            "0.50, 0.55");
                }
                rise_transition ("d") {
                    index_1 ("0.01, 0.5");
                    index_2 ("0.005, 0.2");
                    values ("0.08, 0.09", \
                            "0.10, 0.11");
                }
                fall_transition ("d") {
                    index_1 ("0.01, 0.5");
                    index_2 ("0.005, 0.2");
                    values ("0.08, 0.09", \
                            "0.10, 0.11");
                }
            }
            timing () {
                related_pin : "CLK";
                timing_type : "falling_edge";
                timing_sense : "negative_unate";
            }
        }
    }
}
"#;

    #[test]
    fn parses_library_units() {
        let lib = parse(MINI_LIB).unwrap();
        assert_eq!(lib.name, "test_lib");
        assert_eq!(lib.time_unit_to_ns, 0.01);
        assert_eq!(lib.cap_unit_to_pf, 0.002);
        assert_eq!(lib.cells.len(), 2);
    }

    #[test]
    fn parses_combinational_arc() {
        let lib = parse(MINI_LIB).unwrap();
        let cell = &lib.cells["BUF1"];
        let a = &cell.pins["A"];
        assert_eq!(a.direction, Direction::Input);
        assert!((a.capacitance_pf - 0.002).abs() < 1e-12);
        let y = &cell.pins["Y"];
        assert_eq!(y.direction, Direction::Output);
        assert_eq!(y.arcs.len(), 1);
        let arc = &y.arcs[0];
        assert_eq!(arc.related_pin, "A");
        assert_eq!(arc.kind, Some(ArcKind::Combinational));
        assert_eq!(arc.sense, TimingSense::Positive);
        let table = arc.cell_rise.as_ref().unwrap();
        assert_eq!(table.index1, vec![0.01, 0.5]);
        assert_eq!(table.index2, vec![0.005, 0.2]);
        assert_eq!(table.values, vec![vec![0.10, 0.20], vec![0.30, 0.40]]);
    }

    #[test]
    fn parses_sequential_arc_and_skips_setup_check() {
        let lib = parse(MINI_LIB).unwrap();
        let cell = &lib.cells["DFF1"];
        let d = &cell.pins["D"];
        assert_eq!(d.arcs.len(), 1);
        assert_eq!(d.arcs[0].kind, Some(ArcKind::Other)); // setup_rising
        let q = &cell.pins["Q"];
        assert_eq!(q.arcs.len(), 2);
        assert_eq!(q.arcs[0].kind, Some(ArcKind::RisingEdge));
        assert_eq!(q.arcs[0].sense, TimingSense::NonUnate);
        assert_eq!(q.arcs[0].related_pin, "CLK");
        assert_eq!(q.arcs[1].kind, Some(ArcKind::FallingEdge));
        assert_eq!(q.arcs[1].sense, TimingSense::Negative);
    }

    #[test]
    fn parses_fall_delay_and_transition_tables() {
        let lib = parse(MINI_LIB).unwrap();
        let arc = &lib.cells["BUF1"].pins["Y"].arcs[0];
        for (table, expected_rows) in [
            (&arc.cell_fall, [[0.11, 0.21], [0.31, 0.41]]),
            (&arc.rise_transition, [[0.05, 0.06], [0.07, 0.08]]),
            (&arc.fall_transition, [[0.15, 0.16], [0.17, 0.18]]),
        ] {
            let table = table.as_ref().unwrap();
            assert_eq!(table.index1, [0.01, 0.5]);
            assert_eq!(table.index2, [0.005, 0.2]);
            assert_eq!(table.values, expected_rows);
        }
    }

    #[test]
    fn reports_structural_parse_error() {
        let err: LibertyError = parse("library (demo) {").unwrap_err();
        assert_eq!(err.0, "unexpected token in group body: None");
    }
}
