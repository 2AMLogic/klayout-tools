//! `klt-wave vcd <trace.fst>`: an FST trace as VCD text (issue #12585).
//! Written fresh; not a port.
//!
//! `klt sta` reads switching activity from a VCD. Icarus under cocotb records
//! only FST, so `klt sta` pipes that file through this export and keeps one
//! implementation of its statistics. The text is what the simulator's own VCD
//! of the same run says, in the terms a statistics reader depends on:
//!
//! - scopes stay separate `$scope` entries and names are written as stored
//!   (`q [1:0]`, `\u/n1`), unlike a `klt wave build` store's dotted names;
//! - signals that share an FST handle share one identifier code;
//! - a `$dumpoff`/`$dumpon` interval is restored from the FST's blackout
//!   block, which `fst-reader` parses but does not expose. That block holds
//!   times only, so the order within a `$dumpoff`'s own time step comes from
//!   the all-`x` checkpoint the simulator writes there (see
//!   [`Changes::settle`]). A trace that leaves the order open is an error;
//! - the header's end time closes the text, so time after the last value
//!   change still counts.
//!
//! It is not a general converter: dates, versions and attributes are dropped.
//!
//! A trace that lost its end or whose gzip data is damaged is an error, which
//! `fst-reader` alone does not notice in every case (see [`fst_blocks`]).

use std::collections::HashMap;
use std::fs::File;
use std::io::{self, BufRead, BufReader, Cursor, Seek, SeekFrom, Write};
use std::path::Path;

use fst_reader::{
    FstFilter, FstHierarchyEntry, FstReader, FstScopeType, FstSignalHandle, FstSignalValue,
    FstVarType, ReadSignalsError, ReaderError,
};

use crate::fst_blocks::{self, UNFINISHED};
use crate::fst_convert::{timescale_from_exponent, var_type_str};

/// Why an export stopped.
#[derive(Debug)]
pub enum ExportError {
    /// The file cannot be read as a finished FST trace.
    Trace(String),
    /// The VCD text could not be written (the reader may have gone away).
    Output(io::Error),
}

impl From<io::Error> for ExportError {
    fn from(error: io::Error) -> Self {
        ExportError::Output(error)
    }
}

fn trace_error(what: &str, error: impl std::fmt::Display) -> ExportError {
    ExportError::Trace(format!("{what}: {error}"))
}

/// What `fst-reader` could not read, in terms of the file.
fn reader_error(error: ReaderError) -> ExportError {
    ExportError::Trace(match error {
        // A writer adds both blocks when the simulation ends.
        ReaderError::MissingGeometry() | ReaderError::MissingHierarchy() => UNFINISHED.to_string(),
        ReaderError::Io(e) => format!("truncated or corrupt FST file ({e})"),
        other => format!("not a readable FST file: {other}"),
    })
}

/// Write the FST trace at `path` to `out` as VCD text. `-` is the file open
/// as standard input, for a caller that must not have the path looked up a
/// second time.
pub fn export(path: &Path, out: &mut impl Write) -> Result<(), ExportError> {
    let opened = if path == Path::new("-") {
        stdin_file()
    } else {
        File::open(path)
    };
    let mut file = BufReader::new(opened.map_err(|e| trace_error("cannot open the trace", e))?);
    let scan = fst_blocks::scan(&mut file).map_err(ExportError::Trace)?;
    match scan.unwrapped {
        Some(inner) => {
            let mut inner = Cursor::new(inner);
            let scan = fst_blocks::scan(&mut inner).map_err(ExportError::Trace)?;
            export_from(inner, scan.blackouts, out)
        }
        None => export_from(file, scan.blackouts, out),
    }
}

/// Standard input as a file that can be sought in.
fn stdin_file() -> io::Result<File> {
    #[cfg(unix)]
    let owned = std::os::fd::AsFd::as_fd(&io::stdin()).try_clone_to_owned()?;
    #[cfg(windows)]
    let owned = std::os::windows::io::AsHandle::as_handle(&io::stdin()).try_clone_to_owned()?;
    Ok(File::from(owned))
}

fn export_from<R: BufRead + Seek>(
    mut input: R,
    blackouts: Vec<(u64, bool)>,
    out: &mut impl Write,
) -> Result<(), ExportError> {
    let rewound = input.seek(SeekFrom::Start(0));
    rewound.map_err(|e| trace_error("cannot read the trace", e))?;
    let mut reader = FstReader::open(input).map_err(reader_error)?;
    let header = reader.get_header();
    if !(-15..=2).contains(&header.timescale_exponent) {
        return Err(ExportError::Trace(format!(
            "unsupported FST timescale 1e{} s",
            header.timescale_exponent
        )));
    }
    let (unit, value) = timescale_from_exponent(header.timescale_exponent);
    writeln!(out, "$timescale {value}{unit} $end")?;

    let mut kinds: Vec<Kind> = Vec::new();
    let mut failed: Option<io::Error> = None;
    reader
        .read_hierarchy(|entry| {
            if failed.is_none() {
                failed = declare(entry, &mut kinds, out).err();
            }
        })
        .map_err(reader_error)?;
    if let Some(error) = failed {
        return Err(error.into());
    }
    writeln!(out, "$enddefinitions $end")?;

    let mut changes = Changes {
        out,
        kinds,
        time: None,
        blackouts: blackouts.into_iter().peekable(),
        id: String::new(),
        held: None,
    };
    // FstFilter::all() stops at the header end. Ask for the entire time
    // table so a late change cannot be silently clipped by that cutoff.
    let trace = header.start_time..=header.end_time;
    let filter = FstFilter::filter_time(0, u64::MAX);
    match reader.read_signals(&filter, |time, handle, value| {
        if !trace.contains(&time) {
            return Err(ExportError::Trace(format!(
                "corrupt FST value change: time {time} outside trace {trace:?}"
            )));
        }
        changes.change(time, handle, value)
    }) {
        Ok(()) => {}
        Err(ReadSignalsError::CallbackError(error)) => return Err(error),
        Err(ReadSignalsError::ReadError(e)) => return Err(reader_error(e)),
    }
    changes.finish(header.end_time)?;
    Ok(())
}

/// How a handle's values are written.
#[derive(Clone, Copy, PartialEq)]
enum Kind {
    Unknown,
    /// A named event: it has no value, so nothing depends on its order.
    Event,
    Scalar,
    Vector,
    Real,
    Text,
}

fn declare(
    entry: FstHierarchyEntry,
    kinds: &mut Vec<Kind>,
    out: &mut impl Write,
) -> io::Result<()> {
    match entry {
        FstHierarchyEntry::Scope { tpe, name, .. } => {
            writeln!(out, "$scope {} {name} $end", scope_keyword(tpe))
        }
        FstHierarchyEntry::UpScope => writeln!(out, "$upscope $end"),
        FstHierarchyEntry::Var {
            tpe,
            name,
            length,
            handle,
            ..
        } => {
            // An FST real is 8 bytes long and a string has no length; a VCD
            // declares them as 64 bits and 1.
            let (keyword, kind, size) = match (tpe, length) {
                (FstVarType::GenericString, _) | (_, 0) => ("string", Kind::Text, 1),
                (FstVarType::Event, _) => (var_type_str(tpe), Kind::Event, length),
                _ if tpe.is_real() => (var_type_str(tpe), Kind::Real, 64),
                (_, 1) => (var_type_str(tpe), Kind::Scalar, 1),
                _ => (var_type_str(tpe), Kind::Vector, length),
            };
            let index = handle.get_index();
            if kinds.len() <= index {
                kinds.resize(index + 1, Kind::Unknown);
            }
            kinds[index] = kind;
            let mut id = String::new();
            identifier(index, &mut id);
            writeln!(out, "$var {keyword} {size} {id} {name} $end")
        }
        _ => Ok(()),
    }
}

fn scope_keyword(tpe: FstScopeType) -> &'static str {
    match tpe {
        FstScopeType::Task => "task",
        FstScopeType::Function => "function",
        FstScopeType::Begin => "begin",
        FstScopeType::Fork => "fork",
        _ => "module",
    }
}

/// The VCD identifier code of a handle: printable characters other than `$`,
/// so no code can read as a keyword such as `$end`.
fn identifier(mut index: usize, id: &mut String) {
    const ALPHABET: &[u8] =
        b"!\"#%&'()*+,-./0123456789:;<=>?@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`abcdefghijklmnopqrstuvwxyz{|}~";
    id.clear();
    loop {
        id.push(ALPHABET[index % ALPHABET.len()] as char);
        index /= ALPHABET.len();
        if index == 0 {
            break;
        }
    }
}

/// The value-change section being written.
struct Changes<'a, W: Write, B: Iterator<Item = (u64, bool)>> {
    out: &'a mut W,
    kinds: Vec<Kind>,
    /// The last timestamp written.
    time: Option<u64>,
    blackouts: std::iter::Peekable<B>,
    id: String,
    /// The values of the time step being read, while it holds a `$dumpoff`.
    held: Option<Vec<Held>>,
}

/// A value change that waits for its place relative to a `$dumpoff`.
struct Held {
    index: usize,
    line: Vec<u8>,
    /// Every bit is `x` (a real is NaN), as in a `$dumpoff`'s checkpoint.
    unknown: bool,
}

impl<W: Write, B: Iterator<Item = (u64, bool)>> Changes<'_, W, B> {
    fn change(
        &mut self,
        time: u64,
        handle: FstSignalHandle,
        value: FstSignalValue,
    ) -> Result<(), ExportError> {
        if self.time != Some(time) {
            self.dumps_until(time)?;
            self.stamp(time)?;
        }
        let index = handle.get_index();
        let kind = self.kinds.get(index).copied().unwrap_or(Kind::Unknown);
        // A handle the hierarchy never declared has no identifier.
        if kind == Kind::Unknown {
            return Ok(());
        }
        identifier(index, &mut self.id);
        match &mut self.held {
            None => write_value(self.out, kind, &self.id, &value)?,
            Some(held) => {
                let mut line = Vec::new();
                write_value(&mut line, kind, &self.id, &value)?;
                let unknown = match value {
                    FstSignalValue::Real(value) => value.is_nan(),
                    FstSignalValue::String(bits) => bits.iter().all(|b| matches!(b, b'x' | b'X')),
                };
                held.push(Held {
                    index,
                    line,
                    unknown,
                });
            }
        }
        Ok(())
    }

    /// Write every `$dumpoff`/`$dumpon` at or before `time`. The values of a
    /// `$dumpoff` at `time` itself are then held until the step is complete.
    fn dumps_until(&mut self, time: u64) -> Result<(), ExportError> {
        self.settle()?;
        while let Some((at, active)) = self.blackouts.next_if(|&(at, _)| at <= time) {
            if self.blackouts.next_if(|&(next, _)| next == at).is_some() {
                return Err(ExportError::Trace(format!(
                    "more than one $dumpoff or $dumpon at time {at}: an FST file does not \
                     record their order relative to the values of that time"
                )));
            }
            self.stamp(at)?;
            if active {
                writeln!(self.out, "$dumpon\n$end")?;
            } else {
                self.held = Some(Vec::new());
                if at < time {
                    self.settle()?;
                }
            }
        }
        Ok(())
    }

    /// Write a held time step with its `$dumpoff` in place.
    ///
    /// The FST keeps the order of one signal's values, and `$dumpoff` writes
    /// an all-`x` checkpoint of every signal. What a signal has before that
    /// was recorded before the `$dumpoff` (a `$dumpall`, say) and counts.
    /// After it comes at most the value at the end of the time step, which is
    /// inside the window. So the last all-`x` value is the checkpoint, or is
    /// that final value right behind it, which gives the same statistics.
    fn settle(&mut self) -> Result<(), ExportError> {
        let Some(held) = self.held.take() else {
            return Ok(());
        };
        let mut checkpoints: HashMap<usize, usize> = HashMap::new();
        for (position, change) in held.iter().enumerate() {
            if change.unknown {
                checkpoints.insert(change.index, position);
            }
        }
        let mut after = Vec::new();
        for (position, change) in held.iter().enumerate() {
            match checkpoints.get(&change.index) {
                Some(&checkpoint) if position < checkpoint => self.out.write_all(&change.line)?,
                None if matches!(self.kinds[change.index], Kind::Scalar | Kind::Vector) => {
                    return Err(ExportError::Trace(format!(
                        "the file does not record whether a value change at time {} came \
                         before or after the $dumpoff at that time",
                        self.time.unwrap_or(0)
                    )));
                }
                _ => after.push(change),
            }
        }
        writeln!(self.out, "$dumpoff\n$end")?;
        for change in after {
            self.out.write_all(&change.line)?;
        }
        Ok(())
    }

    fn stamp(&mut self, time: u64) -> io::Result<()> {
        if self.time != Some(time) {
            writeln!(self.out, "#{time}")?;
            self.time = Some(time);
        }
        Ok(())
    }

    fn finish(mut self, end_time: u64) -> Result<(), ExportError> {
        self.dumps_until(end_time)?;
        self.settle()?;
        self.stamp(end_time)?;
        Ok(self.out.flush()?)
    }
}

fn write_value(
    out: &mut impl Write,
    kind: Kind,
    id: &str,
    value: &FstSignalValue,
) -> io::Result<()> {
    match (value, kind) {
        (FstSignalValue::Real(value), _) => writeln!(out, "r{value:?} {id}"),
        (FstSignalValue::String(text), Kind::Scalar | Kind::Event) if text.len() == 1 => {
            out.write_all(text)?;
            writeln!(out, "{id}")
        }
        (FstSignalValue::String(text), Kind::Text) => {
            out.write_all(b"s")?;
            for &byte in *text {
                if byte.is_ascii_graphic() && byte != b'\\' {
                    out.write_all(&[byte])?;
                } else {
                    write!(out, "\\x{byte:02x}")?;
                }
            }
            writeln!(out, " {id}")
        }
        (FstSignalValue::String(bits), _) => {
            out.write_all(b"b")?;
            out.write_all(bits)?;
            writeln!(out, " {id}")
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn identifiers_are_distinct_and_never_hold_a_dollar() {
        let mut seen = std::collections::HashSet::new();
        let mut id = String::new();
        for index in 0..20_000 {
            identifier(index, &mut id);
            assert!(!id.contains('$') && id.chars().all(|c| c.is_ascii_graphic()));
            assert!(seen.insert(id.clone()), "identifier {id:?} used twice");
        }
    }
}
