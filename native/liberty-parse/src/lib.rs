//! Liberty syntax and table decoding shared by Statime and Techmap.
//! Each consumer extracts its own cell and pin model from the parsed groups.

mod parser;

pub use parser::{parse_top, Group, Member, Value};
use std::fmt;

#[derive(Debug)]
pub struct LibertyError(pub String);

impl fmt::Display for LibertyError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}", self.0)
    }
}

/// Multiplier from the library's time unit to nanoseconds.
pub fn parse_time_unit(s: &str) -> f64 {
    // e.g. "1ns", "1ps", "10ps"
    let s = s.trim();
    let split_at = s
        .find(|c: char| !c.is_ascii_digit() && c != '.')
        .unwrap_or(s.len());
    let (num, unit) = s.split_at(split_at);
    let num: f64 = if num.is_empty() {
        1.0
    } else {
        num.parse().unwrap_or(1.0)
    };
    let unit = unit.trim().to_ascii_lowercase();
    let base_to_ns = match unit.as_str() {
        "ns" => 1.0,
        "ps" => 1e-3,
        "us" => 1e3,
        "s" => 1e9,
        _ => 1.0,
    };
    num * base_to_ns
}

/// Multiplier from the library's capacitive load unit to picofarads.
pub fn parse_cap_unit(args: &[Value]) -> f64 {
    // capacitive_load_unit(1.0, "pf") or (1.0, "ff")
    if args.len() < 2 {
        return 1.0;
    }
    let num: f64 = args[0].as_str().parse().unwrap_or(1.0);
    let unit = args[1].as_str().to_ascii_lowercase();
    let base_to_pf = match unit.as_str() {
        "pf" => 1.0,
        "ff" => 1e-3,
        "nf" => 1e3,
        _ => 1.0,
    };
    num * base_to_pf
}

fn parse_number_list(s: &str) -> Vec<f64> {
    s.split(',')
        .filter_map(|tok| tok.trim().parse::<f64>().ok())
        .collect()
}

pub fn find_complex_attr<'a>(members: &'a [Member], name: &str) -> Option<&'a [Value]> {
    members.iter().find_map(|m| match m {
        Member::ComplexAttr(n, args) if n == name => Some(args.as_slice()),
        _ => None,
    })
}

pub fn find_simple_attr<'a>(members: &'a [Member], name: &str) -> Option<&'a Value> {
    members.iter().find_map(|m| match m {
        Member::SimpleAttr(n, v) if n == name => Some(v),
        _ => None,
    })
}

pub fn find_groups<'a>(members: &'a [Member], name: &str) -> Vec<&'a Group> {
    members
        .iter()
        .filter_map(|m| match m {
            Member::Group(g) if g.name == name => Some(g),
            _ => None,
        })
        .collect()
}

/// Raw table axes and rows in the order and units given by the library.
pub struct TableParts {
    pub index1: Vec<f64>,
    pub index2: Vec<f64>,
    pub values: Vec<Vec<f64>>,
}

pub fn parse_table_parts(group: &Group) -> TableParts {
    let index1 = find_complex_attr(&group.members, "index_1")
        .and_then(|v| v.first())
        .map(|v| parse_number_list(v.as_str()))
        .unwrap_or_default();
    let index2 = find_complex_attr(&group.members, "index_2")
        .and_then(|v| v.first())
        .map(|v| parse_number_list(v.as_str()))
        .unwrap_or_default();
    let values = find_complex_attr(&group.members, "values")
        .unwrap_or_default()
        .iter()
        .map(|v| parse_number_list(v.as_str()))
        .collect();
    TableParts {
        index1,
        index2,
        values,
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ArcKind {
    /// `timing_type` absent, or one of the `combinational*` values.
    Combinational,
    /// `timing_type: rising_edge` -- the clock-to-Q arc of a positive-edge
    /// register.
    RisingEdge,
    /// `timing_type: falling_edge`.
    FallingEdge,
    /// Other timing types, including constraints such as setup and hold.
    Other,
}

pub fn parse_arc_kind(members: &[Member]) -> ArcKind {
    match find_simple_attr(members, "timing_type").map(|v| v.as_str()) {
        None => ArcKind::Combinational,
        Some("combinational") | Some("combinational_rise") | Some("combinational_fall") => {
            ArcKind::Combinational
        }
        Some("rising_edge") => ArcKind::RisingEdge,
        Some("falling_edge") => ArcKind::FallingEdge,
        Some(_) => ArcKind::Other,
    }
}
