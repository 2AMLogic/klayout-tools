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
//!   block, which `fst-reader` parses but does not expose. Each keyword is
//!   written right after its timestamp and before that time's values, which
//!   is where a simulator that samples at the end of a time step puts them;
//! - the header's end time closes the text, so time after the last value
//!   change still counts.
//!
//! It is not a general converter: dates, versions and attributes are dropped.

use std::fs::File;
use std::io::{self, BufRead, BufReader, Cursor, Read, Seek, SeekFrom, Write};
use std::path::Path;

use fst_reader::{
    FstFilter, FstHierarchyEntry, FstReader, FstScopeType, FstSignalHandle, FstSignalValue,
    FstVarType, ReadSignalsError, ReaderError,
};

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
        ReaderError::MissingGeometry() | ReaderError::MissingHierarchy() => {
            "unfinished or truncated FST file (the simulation writing it has to end first)"
                .to_string()
        }
        ReaderError::Io(e) => format!("truncated or corrupt FST file ({e})"),
        other => format!("not a readable FST file: {other}"),
    })
}

const BLOCK_BLACKOUT: u8 = 2;
const BLOCK_GZIP_WRAPPER: u8 = 254;

/// Block type, section length, uncompressed length, then a 10-byte gzip
/// header: where the deflate stream of a wrapped FST starts.
const GZIP_BODY: usize = 1 + 8 + 8 + 10;

/// Write the FST trace at `path` to `out` as VCD text.
pub fn export(path: &Path, out: &mut impl Write) -> Result<(), ExportError> {
    let mut file = File::open(path).map_err(|e| trace_error("cannot open the trace", e))?;
    let mut first = [0u8; 1];
    let wrapped = match file.read(&mut first) {
        Ok(count) => count == 1 && first[0] == BLOCK_GZIP_WRAPPER,
        Err(e) => return Err(trace_error("cannot read the trace", e)),
    };
    if wrapped {
        let mut bytes = vec![BLOCK_GZIP_WRAPPER];
        file.read_to_end(&mut bytes)
            .map_err(|e| trace_error("cannot read the trace", e))?;
        return export_from(Cursor::new(unwrap_gzip(&bytes)?), out);
    }
    export_from(BufReader::new(file), out)
}

/// The FST inside a whole-file gzip wrapper (`vvp -fst-space`).
fn unwrap_gzip(bytes: &[u8]) -> Result<Vec<u8>, ExportError> {
    let unsupported = || ExportError::Trace("unsupported gzip-wrapped FST file".to_string());
    if bytes.len() < GZIP_BODY {
        return Err(unsupported());
    }
    let length = u64::from_be_bytes(bytes[9..17].try_into().unwrap());
    let (magic, method, flags) = (&bytes[17..19], bytes[19], bytes[20]);
    if magic != [0x1f, 0x8b] || method != 8 || flags != 0 {
        return Err(unsupported());
    }
    let limit = usize::try_from(length).map_err(|_| unsupported())?;
    miniz_oxide::inflate::decompress_to_vec_with_limit(&bytes[GZIP_BODY..], limit)
        .map_err(|e| trace_error("corrupt gzip-wrapped FST file", e))
}

fn export_from<R: BufRead + Seek>(mut input: R, out: &mut impl Write) -> Result<(), ExportError> {
    let unreadable = |e: io::Error| trace_error("cannot read the trace", e);
    let blackouts = read_blackouts(&mut input)?;
    input.seek(SeekFrom::Start(0)).map_err(unreadable)?;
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
    };
    match reader.read_signals(&FstFilter::all(), |time, handle, value| {
        changes.change(time, handle, value)
    }) {
        Ok(()) => {}
        Err(ReadSignalsError::CallbackError(error)) => return Err(error.into()),
        Err(ReadSignalsError::ReadError(e)) => return Err(reader_error(e)),
    }
    changes.finish(header.end_time)?;
    Ok(())
}

/// Every `(time, dump is on)` entry of the file's blackout blocks: one per
/// `$dumpoff` and `$dumpon`. A block that does not fit the file ends the walk;
/// opening the trace then reports what is wrong with it.
fn read_blackouts(input: &mut (impl Read + Seek)) -> Result<Vec<(u64, bool)>, ExportError> {
    let unreadable = |e: io::Error| trace_error("cannot read the trace", e);
    let end = input.seek(SeekFrom::End(0)).map_err(unreadable)?;
    let mut found = Vec::new();
    let mut offset = 0u64;
    while end - offset >= 9 {
        input.seek(SeekFrom::Start(offset)).map_err(unreadable)?;
        let mut head = [0u8; 9];
        input.read_exact(&mut head).map_err(unreadable)?;
        let length = u64::from_be_bytes(head[1..].try_into().unwrap());
        if length < 8 || length > end - offset - 1 {
            break;
        }
        if head[0] == BLOCK_BLACKOUT {
            let mut body = vec![0u8; (length - 8) as usize];
            input.read_exact(&mut body).map_err(unreadable)?;
            parse_blackouts(&body, &mut found)
                .ok_or_else(|| ExportError::Trace("corrupt FST blackout block".to_string()))?;
        }
        offset += 1 + length;
    }
    Ok(found)
}

/// A count, then per entry one activity byte and the time since the previous
/// entry.
fn parse_blackouts(mut body: &[u8], found: &mut Vec<(u64, bool)>) -> Option<()> {
    let count = read_varint(&mut body)?;
    let mut time = 0u64;
    for _ in 0..count {
        let (&active, rest) = body.split_first()?;
        body = rest;
        time = time.checked_add(read_varint(&mut body)?)?;
        found.push((time, active != 0));
    }
    Some(())
}

fn read_varint(bytes: &mut &[u8]) -> Option<u64> {
    let mut value = 0u64;
    for shift in (0..64).step_by(7) {
        let (&byte, rest) = bytes.split_first()?;
        *bytes = rest;
        value |= u64::from(byte & 0x7f) << shift;
        if byte & 0x80 == 0 {
            return Some(value);
        }
    }
    None
}

/// How a handle's values are written.
#[derive(Clone, Copy, PartialEq)]
enum Kind {
    Unknown,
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
}

impl<W: Write, B: Iterator<Item = (u64, bool)>> Changes<'_, W, B> {
    fn change(
        &mut self,
        time: u64,
        handle: FstSignalHandle,
        value: FstSignalValue,
    ) -> io::Result<()> {
        if self.time != Some(time) {
            self.dumps_until(time)?;
            self.stamp(time)?;
        }
        let index = handle.get_index();
        identifier(index, &mut self.id);
        let kind = self.kinds.get(index).copied().unwrap_or(Kind::Unknown);
        match (value, kind) {
            // A handle the hierarchy never declared has no identifier.
            (_, Kind::Unknown) => Ok(()),
            (FstSignalValue::Real(value), _) => writeln!(self.out, "r{value:?} {}", self.id),
            (FstSignalValue::String(text), Kind::Scalar) if text.len() == 1 => {
                self.out.write_all(text)?;
                writeln!(self.out, "{}", self.id)
            }
            (FstSignalValue::String(text), Kind::Text) => {
                self.out.write_all(b"s")?;
                for &byte in text {
                    if byte.is_ascii_graphic() && byte != b'\\' {
                        self.out.write_all(&[byte])?;
                    } else {
                        write!(self.out, "\\x{byte:02x}")?;
                    }
                }
                writeln!(self.out, " {}", self.id)
            }
            (FstSignalValue::String(bits), _) => {
                self.out.write_all(b"b")?;
                self.out.write_all(bits)?;
                writeln!(self.out, " {}", self.id)
            }
        }
    }

    /// Write every `$dumpoff`/`$dumpon` at or before `time`.
    fn dumps_until(&mut self, time: u64) -> io::Result<()> {
        while let Some(&(at, active)) = self.blackouts.peek() {
            if at > time {
                break;
            }
            self.blackouts.next();
            self.stamp(at)?;
            let keyword = if active { "$dumpon" } else { "$dumpoff" };
            writeln!(self.out, "{keyword}\n$end")?;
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

    fn finish(mut self, end_time: u64) -> io::Result<()> {
        self.dumps_until(u64::MAX)?;
        if self.time.is_none_or(|time| end_time > time) {
            self.stamp(end_time)?;
        }
        self.out.flush()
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

    #[test]
    fn blackout_entries_are_deltas_from_the_previous_one() {
        // Two entries: off at 55000, on 34000 later.
        let body = [0x02, 0x00, 0xd8, 0xad, 0x03, 0x01, 0xd0, 0x89, 0x02];
        let mut found = Vec::new();
        assert!(parse_blackouts(&body, &mut found).is_some());
        assert_eq!(found, [(55_000, false), (89_000, true)]);
    }

    #[test]
    fn a_blackout_block_that_ends_early_is_rejected() {
        let mut found = Vec::new();
        assert!(parse_blackouts(&[0x02, 0x00, 0xd8], &mut found).is_none());
        assert!(parse_blackouts(
            &[0x01, 0x00, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff],
            &mut found
        )
        .is_none());
    }
}
