//! A liberty (`.lib`) parser scoped to what Liberty-driven technology
//! mapping needs: per-cell `area`, per-pin `direction`/`function` (the
//! output pin's Boolean function, used by `celllib.rs` to classify a cell
//! against the generic-cell vocabulary
//! `docs/design/synth-techmap-stage-contract.md` section 2.2 defines), and
//! `timing()` NLDM arcs (reused for the area/delay cell-selection score,
//! `nldm.rs` + `celllib.rs`), plus each cell's optional `ff (...)` group
//! (`clocked_on`/`next_state`/`clear`/`preset`) for sequential-cell
//! classification.
//!
//! The shared `klt-liberty-parse` crate parses the grammar, units, and NLDM tables.
//!
//! Same explicit non-goals as the `native/statime` original: no power
//! tables, no `bus`/`bundle` pins, no multi-corner `operating_conditions`
//! selection -- a single `.lib` file per invocation, matching
//! `docs/design/synth-techmap-stage-contract.md` section 3.

use klt_liberty_parse::{
    find_complex_attr, find_groups, find_simple_attr, parse_arc_kind, parse_cap_unit,
    parse_table_parts, parse_time_unit, parse_top, Group,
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

#[derive(Debug, Clone)]
pub struct Table2D {
    pub index1: Vec<f64>,
    pub index2: Vec<f64>,
    pub values: Vec<Vec<f64>>,
}

#[derive(Debug, Clone)]
pub struct TimingArcTables {
    pub related_pin: String,
    pub kind: ArcKind,
    pub cell_rise: Option<Table2D>,
    pub cell_fall: Option<Table2D>,
}

#[derive(Debug, Clone)]
pub struct Pin {
    pub name: String,
    pub direction: Direction,
    /// Average of rise/fall input capacitance (pF), or the bare
    /// `capacitance` attribute when rise/fall aren't split. 0 for outputs.
    pub capacitance_pf: f64,
    /// The `function` attribute on an output pin -- a Boolean expression
    /// over this cell's input pin names (e.g. `"(A&B)"`), used by
    /// `celllib.rs`'s truth-table classifier. `None` for input pins and for
    /// output pins liberty doesn't characterise a function for (rare for a
    /// real standard-cell library, but not assumed).
    pub function: Option<String>,
    pub arcs: Vec<TimingArcTables>,
}

/// A cell's `ff (<Q>, <QN>) { clocked_on: ...; next_state: ...; clear: ...;
/// preset: ...; }` group -- present only on sequential (flip-flop) cells.
/// `native/statime/src/liberty.rs` didn't need this (it identifies a
/// register's D/Q pins structurally); this crate does, to classify which
/// generic `$dff` shape (plain / async-reset) a given liberty cell
/// realises (`celllib.rs`).
#[derive(Debug, Clone, Default)]
pub struct FfInfo {
    /// The internal current-state variable name (`ff`'s first arg, e.g.
    /// `"IQ"`) -- the identifier `next_state` uses to refer to the flop's
    /// own held value.
    pub state_var: String,
    /// The pin name (or `!pin` for an active-low/negedge signal)
    /// `clocked_on` names.
    pub clocked_on: String,
    /// `next_state`'s raw Boolean-expression text.
    pub next_state: String,
    /// `clear`'s raw text (async reset-to-0), e.g. `"RST"` or `"!RESET_B"`.
    pub clear: Option<String>,
    /// `preset`'s raw text (async set-to-1) -- recorded but not mapped by
    /// `celllib.rs` (the generic `$dff` vocabulary is reset-to-0 only, per
    /// `docs/design/synth-techmap-stage-contract.md` section 2.2).
    pub preset: Option<String>,
}

#[derive(Debug, Clone)]
pub struct Cell {
    pub name: String,
    pub area_um2: f64,
    pub pins: HashMap<String, Pin>,
    /// Pin declaration order, as they appeared in the `.lib` file --
    /// `celllib.rs` uses this for deterministic input-pin ordering when a
    /// cell's truth table is built (the pin `HashMap` above has none).
    pub pin_order: Vec<String>,
    pub ff: Option<FfInfo>,
}

#[derive(Debug, Clone)]
pub struct Library {
    pub name: String,
    pub time_unit_to_ns: f64,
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
    let function = find_simple_attr(&group.members, "function").map(|v| v.as_str().to_string());

    let mut arcs = Vec::new();
    for timing_group in find_groups(&group.members, "timing") {
        let related_pin = find_simple_attr(&timing_group.members, "related_pin")
            .map(|v| v.as_str().to_string())
            .unwrap_or_default();
        let kind = parse_arc_kind(&timing_group.members);
        let cell_rise = find_groups(&timing_group.members, "cell_rise")
            .first()
            .map(|g| parse_table(g));
        let cell_fall = find_groups(&timing_group.members, "cell_fall")
            .first()
            .map(|g| parse_table(g));
        arcs.push(TimingArcTables {
            related_pin,
            kind,
            cell_rise,
            cell_fall,
        });
    }

    Pin {
        name,
        direction,
        capacitance_pf,
        function,
        arcs,
    }
}

fn parse_ff(group: &Group) -> FfInfo {
    let state_var = group
        .args
        .first()
        .map(|v| v.as_str().to_string())
        .unwrap_or_default();
    let clocked_on = find_simple_attr(&group.members, "clocked_on")
        .map(|v| v.as_str().to_string())
        .unwrap_or_default();
    let next_state = find_simple_attr(&group.members, "next_state")
        .map(|v| v.as_str().to_string())
        .unwrap_or_default();
    let clear = find_simple_attr(&group.members, "clear").map(|v| v.as_str().to_string());
    let preset = find_simple_attr(&group.members, "preset").map(|v| v.as_str().to_string());
    FfInfo {
        state_var,
        clocked_on,
        next_state,
        clear,
        preset,
    }
}

fn parse_cell(group: &Group) -> Cell {
    let name = group
        .args
        .first()
        .map(|v| v.as_str().to_string())
        .unwrap_or_default();
    let area_um2 = find_simple_attr(&group.members, "area")
        .and_then(|v| v.as_str().parse::<f64>().ok())
        .unwrap_or(0.0);
    let mut pins = HashMap::new();
    let mut pin_order = Vec::new();
    for pin_group in find_groups(&group.members, "pin") {
        let pin = parse_pin(pin_group);
        pin_order.push(pin.name.clone());
        pins.insert(pin.name.clone(), pin);
    }
    let ff = find_groups(&group.members, "ff")
        .first()
        .map(|g| parse_ff(g));
    Cell {
        name,
        area_um2,
        pins,
        pin_order,
        ff,
    }
}

/// Parse an entire liberty file's text into a [`Library`]. Every `cell()`
/// group is parsed, matching `native/statime/src/liberty.rs`'s own
/// "selective parsing is a future optimisation, not this parser's job"
/// posture.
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

    cell ("AND2") {
        area : 6.256;
        pin ("A") {
            direction : "input";
            capacitance : 0.0016;
        }
        pin ("B") {
            direction : "input";
            capacitance : 0.0016;
        }
        pin ("X") {
            direction : "output";
            function : "(A&B)";
            timing () {
                related_pin : "A";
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
            }
            timing () {
                related_pin : "B";
                timing_type : "combinational_fall";
            }
        }
    }

    cell ("DFFRS") {
        ff ("IQ", "IQN") {
            clocked_on : "CLK";
            next_state : "D";
            clear : "!RESET_B";
            preset : "!SET_B";
        }
        area : 12.0;
        pin ("CLK") {
            direction : "input";
        }
        pin ("D") {
            direction : "input";
        }
        pin ("RESET_B") {
            direction : "input";
        }
        pin ("SET_B") {
            direction : "input";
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
            }
        }
    }
}
"#;

    #[test]
    fn parses_area_and_function() {
        let lib = parse(MINI_LIB).unwrap();
        let and2 = &lib.cells["AND2"];
        assert!((and2.area_um2 - 6.256).abs() < 1e-9);
        let x = &and2.pins["X"];
        assert_eq!(x.function.as_deref(), Some("(A&B)"));
        assert_eq!(and2.pin_order, vec!["A", "B", "X"]);
    }

    #[test]
    fn parses_units_and_ordered_delay_tables() {
        let lib = parse(MINI_LIB).unwrap();
        assert_eq!(lib.time_unit_to_ns, 0.01);
        assert_eq!(lib.cap_unit_to_pf, 0.002);
        let arcs = &lib.cells["AND2"].pins["X"].arcs;
        assert_eq!(arcs.len(), 2);
        assert_eq!(arcs[0].related_pin, "A");
        assert_eq!(arcs[1].related_pin, "B");
        assert_eq!(arcs[0].kind, ArcKind::Combinational);
        assert_eq!(arcs[1].kind, ArcKind::Combinational);
        for (table, expected_rows) in [
            (&arcs[0].cell_rise, [[0.10, 0.20], [0.30, 0.40]]),
            (&arcs[0].cell_fall, [[0.11, 0.21], [0.31, 0.41]]),
        ] {
            let table = table.as_ref().unwrap();
            assert_eq!(table.index1, [0.01, 0.5]);
            assert_eq!(table.index2, [0.005, 0.2]);
            assert_eq!(table.values, expected_rows);
        }
    }

    #[test]
    fn parses_ff_group_with_clear_and_preset() {
        let lib = parse(MINI_LIB).unwrap();
        let cell = &lib.cells["DFFRS"];
        let ff = cell.ff.as_ref().unwrap();
        assert_eq!(ff.state_var, "IQ");
        assert_eq!(ff.clocked_on, "CLK");
        assert_eq!(ff.next_state, "D");
        assert_eq!(ff.clear.as_deref(), Some("!RESET_B"));
        assert_eq!(ff.preset.as_deref(), Some("!SET_B"));
        let q = &cell.pins["Q"];
        assert_eq!(q.arcs[0].kind, ArcKind::RisingEdge);
    }

    #[test]
    fn reports_structural_parse_error() {
        let err: LibertyError = parse("library (demo) {").unwrap_err();
        assert_eq!(err.0, "unexpected token in group body: None");
    }
}
