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
fn values_recorded_before_a_dumpoff_of_their_time_step_stay_before_it() {
    let text = exported("activity_dumpall.fst");
    let step = text.split("\n#55000\n").nth(1).unwrap();
    let (recorded, rest) = step.split_once("$dumpoff\n$end\n").unwrap();
    let window = rest.split("\n#89000\n$dumpon\n").next().unwrap();
    let theirs = fs::read_to_string(fixture_path("activity_dumpall.vcd")).unwrap();
    let snapshot = theirs.split("\n#55000\n$dumpall\n").nth(1).unwrap();
    let (snapshot, _) = snapshot.split_once("$end\n").unwrap();
    // The `$dumpall`, one value per identifier, and nothing else.
    assert_eq!(recorded.lines().count(), snapshot.lines().count());
    assert!(!recorded.contains("bxx"), "{recorded}");
    // The checkpoint, and what `$dumpoff` left scheduled, are in the window.
    assert!(window.starts_with("bxx"), "{window}");
    assert!(window.contains("\nb00 "), "{window}");
}

/// `activity_dumpoff.fst` with its blackout block replaced by `entries`:
/// `(dump is on, time since the previous entry)`.
fn with_blackouts(entries: &[(bool, u64)]) -> tempfile::NamedTempFile {
    let bytes = fs::read(fixture_path("activity_dumpoff.fst")).unwrap();
    let mut body = vec![entries.len() as u8];
    for &(active, mut delta) in entries {
        body.push(active.into());
        while delta > 0x7f {
            body.push(delta as u8 | 0x80);
            delta >>= 7;
        }
        body.push(delta as u8);
    }
    let mut made = Vec::new();
    let mut offset = 0;
    while offset < bytes.len() {
        let length = u64::from_be_bytes(bytes[offset + 1..offset + 9].try_into().unwrap());
        let next = offset + 1 + length as usize;
        if bytes[offset] == 2 {
            made.push(2);
            made.extend((8 + body.len() as u64).to_be_bytes());
            made.extend(&body);
        } else {
            made.extend(&bytes[offset..next]);
        }
        offset = next;
    }
    let file = tempfile::NamedTempFile::new().unwrap();
    fs::write(file.path(), made).unwrap();
    file
}

#[test]
fn a_dumpoff_whose_place_in_its_time_step_is_open_is_a_trace_error() {
    let same = with_blackouts(&[(false, 55_000), (true, 34_000)]);
    let mut text = Vec::new();
    export(same.path(), &mut text).unwrap();
    assert_eq!(
        String::from_utf8(text).unwrap(),
        exported("activity_dumpoff.fst")
    );

    // Values change at 52 ns, with no checkpoint that says which side of the
    // `$dumpoff` they belong to.
    let unmarked = with_blackouts(&[(false, 52_000), (true, 37_000)]);
    let message = trace_error(unmarked.path());
    assert!(
        message.contains("value change at time 52000 came before or after the $dumpoff"),
        "{message}"
    );

    let twice = with_blackouts(&[(false, 55_000), (true, 0), (false, 0), (true, 34_000)]);
    let message = trace_error(twice.path());
    assert!(
        message.contains("more than one $dumpoff or $dumpon at time 55000"),
        "{message}"
    );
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

    let empty = tmp.path().join("empty.fst");
    fs::write(&empty, b"").unwrap();
    assert!(trace_error(&empty).contains("not a readable FST file"));

    assert!(trace_error(&fixture_path("activity.vcd")).contains("not a readable FST file"));
    assert!(trace_error(&tmp.path().join("absent.fst")).contains("cannot open the trace"));
}

/// `fst-reader` accepts each of these: the gzip trailer they damage is the
/// last thing in the file, and it reads neither that nor a block's bounds.
#[test]
fn a_trace_that_lost_its_last_bytes_or_fails_its_checksum_is_a_trace_error() {
    let tmp = tempfile::tempdir().unwrap();
    let damaged = tmp.path().join("damaged.fst");
    for (fixture, what) in [
        ("activity.fst", "corrupt FST hierarchy block"),
        ("activity_wrapped.fst", "corrupt gzip-wrapped FST file"),
    ] {
        let bytes = fs::read(fixture_path(fixture)).unwrap();
        for cut in [1, 8, 40] {
            fs::write(&damaged, &bytes[..bytes.len() - cut]).unwrap();
            let message = trace_error(&damaged);
            assert!(
                message.contains("unfinished or truncated"),
                "{fixture} -{cut}: {message}"
            );
        }
        // Trailing bytes that are not a block.
        fs::write(&damaged, [&bytes[..], b"\0\0"].concat()).unwrap();
        assert!(trace_error(&damaged).contains("unfinished or truncated"));

        // The trailer is the CRC-32, then the length.
        for (from_end, why) in [(8, "checksum"), (4, "length")] {
            let mut bytes = bytes.clone();
            let at = bytes.len() - from_end;
            bytes[at] ^= 1;
            fs::write(&damaged, &bytes).unwrap();
            let expected = format!("{what}: gzip {why} mismatch");
            assert_eq!(trace_error(&damaged), expected);
        }
    }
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

fn with_times(header: (u64, u64), block: (u64, u64)) -> tempfile::NamedTempFile {
    // Both the header and each value-change block begin with the type,
    // length, start time and end time. The header occupies 330 bytes.
    let mut bytes = fs::read(fixture_path("activity.fst")).unwrap();
    for (offset, (start, end)) in [(0, header), (330, block)] {
        bytes[offset + 9..offset + 17].copy_from_slice(&start.to_be_bytes());
        bytes[offset + 17..offset + 25].copy_from_slice(&end.to_be_bytes());
    }
    let file = tempfile::NamedTempFile::new().unwrap();
    fs::write(file.path(), bytes).unwrap();
    file
}

fn rejected_before_export(file: &tempfile::NamedTempFile) -> String {
    let output = klt_wave(&["vcd", file.path().to_str().unwrap()]);
    assert_eq!(output.status.code(), Some(1));
    assert!(output.stdout.is_empty());
    String::from_utf8(output.stderr).unwrap()
}

#[test]
fn value_change_blocks_must_fit_within_the_trace() {
    let whole = (0, 99_000);
    for (header, block, message) in [
        ((1, 99_000), whole, "value-change block"),
        ((0, 33_464), whole, "value-change block"),
        (whole, (10, 9), "value-change block"),
        ((10, 9), whole, "header"),
    ] {
        let error = rejected_before_export(&with_times(header, block));
        assert!(error.contains(message), "{error}");
    }
    // A quiet interval after the last block still counts.
    let later = with_times((0, 100_000), whole);
    let mut text = Vec::new();
    export(later.path(), &mut text).unwrap();
    assert!(text.ends_with(b"#100000\n"));
}

#[test]
fn a_time_table_must_end_where_its_block_does() {
    // Header and block agree, but the time table has steps after their end.
    let error = rejected_before_export(&with_times((0, 94_999), (0, 94_999)));
    assert!(error.contains("time table runs from 0 to 99000"), "{error}");
    // `fst-reader` would report nothing at the times the table lacks.
    let error = rejected_before_export(&with_times((0, 99_001), (0, 99_001)));
    assert!(error.contains("time table runs from 0 to 99000"), "{error}");
}

/// `activity_flush.fst` after `edit`. Its two value-change blocks start at
/// 330 and 409, and the second one's time deltas 8, 2 and 10 are at 459.
fn flushed(edit: impl FnOnce(&mut Vec<u8>)) -> tempfile::NamedTempFile {
    let mut bytes = fs::read(fixture_path("activity_flush.fst")).unwrap();
    assert_eq!((bytes[330], bytes[409], bytes[486]), (8, 8, 3));
    assert_eq!(bytes[459..462], [8, 2, 10]);
    edit(&mut bytes);
    let file = tempfile::NamedTempFile::new().unwrap();
    fs::write(file.path(), bytes).unwrap();
    file
}

#[test]
fn a_trace_flushed_into_two_blocks_reads_like_its_vcd() {
    let ours = parse_vcd(&exported("activity_flush.fst"));
    let theirs = fs::read_to_string(fixture_path("activity_flush.vcd")).unwrap();
    let theirs = parse_vcd(&theirs);
    assert_eq!(ours.signals, theirs.signals);
    assert_eq!((ours.end, theirs.end), (20, 20));
}

#[test]
fn a_trace_must_hold_the_value_change_blocks_its_header_counts() {
    for (block, left) in [(330..409, 1), (409..486, 1), (330..486, 0)] {
        let error = rejected_before_export(&flushed(|bytes| drop(bytes.drain(block))));
        let expected = format!("{left} value-change block(s) where its header counts 2");
        assert!(error.contains(&expected), "{error}");
    }
    // One block too many for the count.
    let error = rejected_before_export(&flushed(|bytes| bytes[72] = 1));
    assert!(error.contains("2 value-change block(s)"), "{error}");
}

#[test]
fn each_signal_index_must_cover_exactly_its_blocks_handles() {
    // Each block declares one handle with data. The second block stores
    // that count at 446, the offset at 450 and the index length at 451..459.
    for (offset, value, message) in [
        (381, 0, "signal index handle count is 0, expected 1"),
        (458, 0, "signal index handle count is 0, expected 1"),
        (446, 2, "signal index handle count is 1, expected 2"),
        (450, 4, "signal index handle count is 2, expected 1"),
        (373, 2, "signal index disagrees"),
        (450, 2, "signal index disagrees"),
        (450, 0x80, "malformed signal index"),
        (458, 0xff, "signal index does not fit"),
        (443, 20, "initial frame overlaps"),
    ] {
        let error = rejected_before_export(&flushed(|bytes| bytes[offset] = value));
        assert!(error.contains(message), "{offset}: {error}");
    }
}

#[test]
fn every_changed_time_delta_is_a_trace_error() {
    for offset in 459..462 {
        for bit in 0..7 {
            let error = rejected_before_export(&flushed(|bytes| bytes[offset] ^= 1 << bit));
            assert!(error.contains("its time table runs from"), "{error}");
        }
    }
    // The table's stored size, step count and a continued last delta.
    for (offset, message) in [
        (476, "does not fit in it"),
        (485, "is malformed"),
        (461, "is malformed"),
    ] {
        let error = rejected_before_export(&flushed(|bytes| bytes[offset] ^= 0x80));
        assert!(error.contains(message), "{offset}: {error}");
    }
}

#[test]
fn a_blackout_can_end_at_the_trace_end_but_not_after_it() {
    let at_end = with_blackouts(&[(false, 55_000), (true, 81_000)]);
    let mut text = Vec::new();
    export(at_end.path(), &mut text).unwrap();
    assert!(text.ends_with(b"#136000\n$dumpon\n$end\n"));

    let too_late = with_blackouts(&[(false, 55_000), (true, 81_001)]);
    let error = rejected_before_export(&too_late);
    assert!(error.contains("blackout block"), "{error}");
    assert!(error.contains("136001"), "{error}");
}

#[test]
fn the_binary_reads_the_file_open_as_stdin_from_its_start() {
    use std::io::{Seek, SeekFrom};
    for name in ["activity_dumpoff.fst", "activity_wrapped.fst"] {
        let mut file = fs::File::open(fixture_path(name)).unwrap();
        file.seek(SeekFrom::End(0)).unwrap();
        let output = Command::new(env!("CARGO_BIN_EXE_klt-wave"))
            .args(["vcd", "-"])
            .stdin(file)
            .output()
            .expect("klt-wave should run");
        assert!(output.status.success());
        assert_eq!(String::from_utf8(output.stdout).unwrap(), exported(name));
    }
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
