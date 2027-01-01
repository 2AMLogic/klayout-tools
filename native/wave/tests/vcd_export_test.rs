//! `klt-wave vcd` (issue #12585) against the `activity*` fixtures: one Icarus
//! simulation of `tests/fixtures/activity.v` recorded as VCD and as FST. The
//! export of the FST has to say what the simulator's own VCD says, because
//! `klt sta` computes switching activity from it.

use std::collections::BTreeMap;
use std::fs;
use std::path::PathBuf;
use std::process::Command;

use klt_wave_native::vcd_export::{export, ExportError};

fn fixture_path(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests")
        .join("fixtures")
        .join(name)
}

fn exported(name: &str) -> String {
    let mut text = Vec::new();
    export(&fixture_path(name), &mut text).expect("export should succeed");
    String::from_utf8(text).unwrap()
}

fn trace_error(path: &std::path::Path) -> String {
    match export(path, &mut Vec::new()) {
        Err(ExportError::Trace(message)) => message,
        other => panic!("expected a trace error, got {other:?}"),
    }
}

/// One declared signal: its `$var` type and width, and its value at each time
/// it was written, widened to that width.
#[derive(Debug, Default, PartialEq)]
struct Signal {
    kind: String,
    width: usize,
    values: Vec<(u64, String)>,
}

/// A VCD as `scope/path/name -> Signal`, plus the names grouped by identifier
/// code and the last timestamp.
struct Vcd {
    signals: BTreeMap<String, Signal>,
    aliases: Vec<Vec<String>>,
    end: u64,
}

fn widen(value: &str, width: usize) -> String {
    let fill = match value.chars().next() {
        Some('x') => 'x',
        Some('z') => 'z',
        _ => '0',
    };
    let pad: String = std::iter::repeat_n(fill, width.saturating_sub(value.len())).collect();
    pad + value
}

fn parse_vcd(text: &str) -> Vcd {
    let mut signals: BTreeMap<String, Signal> = BTreeMap::new();
    let mut by_id: BTreeMap<String, Vec<String>> = BTreeMap::new();
    let mut scope: Vec<&str> = Vec::new();
    let mut time = 0u64;
    let mut words = text.split_whitespace();
    while let Some(word) = words.next() {
        match word {
            "$scope" => {
                scope.push(words.nth(1).unwrap());
            }
            "$upscope" => {
                scope.pop();
            }
            "$var" => {
                let kind = words.next().unwrap().to_string();
                let width = words.next().unwrap().parse().unwrap();
                let id = words.next().unwrap();
                let name: Vec<&str> = words.by_ref().take_while(|w| *w != "$end").collect();
                let path = format!("{}/{}", scope.join("/"), name.concat());
                by_id.entry(id.to_string()).or_default().push(path.clone());
                signals.insert(
                    path,
                    Signal {
                        kind,
                        width,
                        values: Vec::new(),
                    },
                );
            }
            _ if word.starts_with('#') => time = word[1..].parse().unwrap(),
            _ if word.starts_with('$') => {}
            _ => {
                let (value, id) = match word.strip_prefix('b') {
                    Some(bits) => (bits, words.next().unwrap()),
                    None => word.split_at(1),
                };
                for path in by_id.get(id).into_iter().flatten() {
                    let signal = signals.get_mut(path).unwrap();
                    let value = widen(value, signal.width);
                    signal.values.push((time, value));
                }
            }
        }
    }
    let mut aliases: Vec<Vec<String>> = by_id.into_values().collect();
    aliases.sort();
    Vcd {
        signals,
        aliases,
        end: time,
    }
}

#[test]
fn the_export_declares_what_the_simulator_s_vcd_declares() {
    let text = exported("activity.fst");
    assert!(text.starts_with("$timescale 1ps $end\n$scope module tb $end\n"));
    // A vector keeps its range and an escaped name its backslash.
    assert!(text.contains(" q [1:0] $end\n"), "{text}");
    assert!(text.contains(" \\u/n1 $end\n"), "{text}");

    let ours = parse_vcd(&text);
    let theirs = parse_vcd(&fs::read_to_string(fixture_path("activity.vcd")).unwrap());
    let declared = |vcd: &Vcd| -> Vec<(String, String, usize)> {
        let each = vcd.signals.iter();
        each.map(|(path, signal)| (path.clone(), signal.kind.clone(), signal.width))
            .collect()
    };
    assert_eq!(declared(&ours), declared(&theirs));
    // Signals sharing a handle share an identifier, as in the VCD.
    assert_eq!(ours.aliases, theirs.aliases);
    let shared = vec!["tb/dut/w".to_string(), "tb/dut/u1/a".to_string()];
    assert!(ours.aliases.contains(&shared), "{:?}", ours.aliases);
}

#[test]
fn the_export_records_the_values_and_end_time_of_the_simulator_s_vcd() {
    let ours = parse_vcd(&exported("activity.fst"));
    let theirs = parse_vcd(&fs::read_to_string(fixture_path("activity.vcd")).unwrap());
    assert_eq!(ours.signals, theirs.signals);
    // The run ends 4 ns after the last value change.
    assert_eq!((ours.end, theirs.end), (99_000, 99_000));
    assert_eq!(
        ours.signals["tb/dut/d[1:0]"].values[3],
        (42_000, "x1".to_string())
    );
}

#[test]
fn dumpoff_and_dumpon_come_back_from_the_blackout_block() {
    let text = exported("activity_dumpoff.fst");
    // Each keyword follows its timestamp directly, so the values written at
    // that time fall inside the window, as in the simulator's VCD.
    assert!(text.contains("\n#55000\n$dumpoff\n$end\n"), "{text}");
    assert!(text.contains("\n#89000\n$dumpon\n$end\n"), "{text}");
    assert_eq!(text.matches("$dump").count(), 2);
    assert!(!exported("activity.fst").contains("$dump"));

    let theirs = fs::read_to_string(fixture_path("activity_dumpoff.vcd")).unwrap();
    assert_eq!(parse_vcd(&text).end, parse_vcd(&theirs).end);
}

#[test]
fn a_gzip_wrapped_fst_reads_like_the_plain_one() {
    assert_eq!(exported("activity_wrapped.fst"), exported("activity.fst"));
}

#[test]
fn a_file_that_is_not_a_finished_fst_is_a_trace_error() {
    let tmp = tempfile::tempdir().unwrap();
    let bytes = fs::read(fixture_path("activity.fst")).unwrap();

    let truncated = tmp.path().join("truncated.fst");
    fs::write(&truncated, &bytes[..400]).unwrap();
    assert!(trace_error(&truncated).contains("unfinished or truncated FST file"));

    let wrapped = fs::read(fixture_path("activity_wrapped.fst")).unwrap();
    let cut = tmp.path().join("cut.fst");
    fs::write(&cut, &wrapped[..wrapped.len() - 40]).unwrap();
    assert!(trace_error(&cut).contains("corrupt gzip-wrapped FST file"));

    assert!(trace_error(&fixture_path("activity.vcd")).contains("not a readable FST file"));
    assert!(trace_error(&tmp.path().join("absent.fst")).contains("cannot open the trace"));
}

fn klt_wave(arguments: &[&str]) -> std::process::Output {
    Command::new(env!("CARGO_BIN_EXE_klt-wave"))
        .args(arguments)
        .output()
        .expect("klt-wave should run")
}

#[test]
fn the_binary_writes_the_export_to_stdout() {
    let path = fixture_path("activity_dumpoff.fst");
    let output = klt_wave(&["vcd", path.to_str().unwrap()]);
    assert!(output.status.success());
    assert!(output.stderr.is_empty());
    assert_eq!(
        String::from_utf8(output.stdout).unwrap(),
        exported("activity_dumpoff.fst")
    );
}

#[test]
fn the_binary_reports_a_bad_trace_as_exit_1_with_an_error_envelope() {
    let tmp = tempfile::tempdir().unwrap();
    let mut bytes = fs::read(fixture_path("activity.fst")).unwrap();
    // Inside the value-change block: `fst-reader` panics on it.
    bytes[380] ^= 0xff;
    let corrupt = tmp.path().join("corrupt.fst");
    fs::write(&corrupt, &bytes).unwrap();

    let output = klt_wave(&["vcd", corrupt.to_str().unwrap(), "--format", "json"]);
    assert_eq!(output.status.code(), Some(1));
    let error: serde_json::Value = serde_json::from_slice(&output.stderr).unwrap();
    assert_eq!(error["error"]["command"], "wave vcd");
    let message = error["error"]["message"].as_str().unwrap();
    assert!(message.contains("corrupt FST file"), "{message}");

    let output = klt_wave(&["vcd", fixture_path("counter.vcd").to_str().unwrap()]);
    assert_eq!(output.status.code(), Some(1));
    let stderr = String::from_utf8(output.stderr).unwrap();
    assert!(
        stderr.starts_with("error: not a readable FST file"),
        "{stderr}"
    );
}
