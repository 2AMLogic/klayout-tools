//! The block structure of an FST file, for `vcd_export.rs` (issue #12585):
//! what `fst-reader` does not check or does not expose. Written fresh; not a
//! port.

use std::io::{self, Read, Seek, SeekFrom};
use std::ops::RangeInclusive;

const BLOCK_HEADER: u8 = 0;
const BLOCK_VC_DATA: u8 = 1;
const BLOCK_BLACKOUT: u8 = 2;
/// The hierarchy as a gzip stream. The LZ4 forms carry no checksum.
const BLOCK_GZIP_HIERARCHY: u8 = 4;
const BLOCK_VC_DYNAMIC_ALIAS: u8 = 5;
const BLOCK_VC_DYNAMIC_ALIAS2: u8 = 8;
const BLOCK_GZIP_WRAPPER: u8 = 254;

/// Said of a file that ends early or lacks what a writer adds last.
pub const UNFINISHED: &str =
    "unfinished or truncated FST file (the simulation writing it has to end first)";

/// What [`scan`] found.
#[derive(Default)]
pub struct Scan {
    /// Every `(time, dump is on)` entry of the blackout blocks: one per
    /// `$dumpoff` and `$dumpon`.
    pub blackouts: Vec<(u64, bool)>,
    /// The FST inside a whole-file gzip wrapper (`vvp -fst-space`).
    pub unwrapped: Option<Vec<u8>>,
}

/// Walk the blocks before conversion. `fst-reader` can seek past EOF, ignores
/// gzip checksums and uses the header's end time to filter value changes, so
/// contradictory times could silently shorten or extend the exported trace.
pub fn scan(input: &mut (impl Read + Seek)) -> Result<Scan, String> {
    let end = input.seek(SeekFrom::End(0)).map_err(unreadable)?;
    if end == 0 {
        return Err("not a readable FST file: empty file".to_string());
    }
    let (kind, length) = block_header(input, 0, end)?;
    let mut scan = Scan::default();
    if kind == BLOCK_GZIP_WRAPPER {
        if length + 1 != end {
            return Err(UNFINISHED.to_string());
        }
        let inner = gunzip(&block_body(input, length)?)
            .map_err(|e| format!("corrupt gzip-wrapped FST file: {e}"))?;
        scan.unwrapped = Some(inner);
        return Ok(scan);
    }

    let trace = block_times(input, length, "header")?;
    let mut offset = 1 + length;
    while offset < end {
        let (kind, length) = block_header(input, offset, end)?;
        match kind {
            BLOCK_VC_DATA | BLOCK_VC_DYNAMIC_ALIAS | BLOCK_VC_DYNAMIC_ALIAS2 => {
                let times = block_times(input, length, "value-change block")?;
                // After $dumpflush, Icarus can end the trace later than the
                // final block if no more signals change.
                if !trace.contains(times.start()) || !trace.contains(times.end()) {
                    return Err(format!(
                        "corrupt FST value-change block: times {times:?} outside trace {trace:?}"
                    ));
                }
            }
            BLOCK_BLACKOUT => {
                parse_blackouts(&block_body(input, length)?, &mut scan.blackouts)
                    .ok_or("corrupt FST blackout block")?;
            }
            BLOCK_GZIP_HIERARCHY => {
                gunzip(&block_body(input, length)?)
                    .map_err(|e| format!("corrupt FST hierarchy block: {e}"))?;
            }
            BLOCK_HEADER | BLOCK_GZIP_WRAPPER => {
                return Err("corrupt FST file: unexpected second header".to_string())
            }
            _ => {}
        }
        offset += 1 + length;
    }
    for (time, _) in &scan.blackouts {
        if !trace.contains(time) {
            return Err(format!(
                "corrupt FST blackout block: time {time} outside trace {trace:?}"
            ));
        }
    }
    Ok(scan)
}

fn unreadable(e: io::Error) -> String {
    format!("cannot read the trace: {e}")
}

/// Read the type and length, which counts itself but not the type.
fn block_header(
    input: &mut (impl Read + Seek),
    offset: u64,
    end: u64,
) -> Result<(u8, u64), String> {
    let mut head = [0; 9];
    if end - offset < head.len() as u64 {
        return Err(UNFINISHED.to_string());
    }
    input.seek(SeekFrom::Start(offset)).map_err(unreadable)?;
    input.read_exact(&mut head).map_err(unreadable)?;
    if offset == 0 && !matches!(head[0], BLOCK_HEADER | BLOCK_GZIP_WRAPPER) {
        return Err("not a readable FST file: it does not start with an FST header".to_string());
    }
    // A block still being written has length 0.
    let length = be_u64(&head[1..]);
    if length < 8 || length > end - offset - 1 {
        return Err(UNFINISHED.to_string());
    }
    Ok((head[0], length))
}

/// The header and all three value-change block types start with the same
/// pair of timestamps. Leave the (potentially large) value data on disk.
fn block_times(
    input: &mut impl Read,
    length: u64,
    kind: &str,
) -> Result<RangeInclusive<u64>, String> {
    if length < 8 + 16 {
        return Err(UNFINISHED.to_string());
    }
    let mut bytes = [0; 16];
    input.read_exact(&mut bytes).map_err(unreadable)?;
    let times = be_u64(&bytes[..8])..=be_u64(&bytes[8..]);
    if times.is_empty() {
        return Err(format!("corrupt FST {kind}: reversed times {times:?}"));
    }
    Ok(times)
}

fn block_body(input: &mut impl Read, length: u64) -> Result<Vec<u8>, String> {
    let mut body = Vec::new();
    input
        .take(length - 8)
        .read_to_end(&mut body)
        .map_err(unreadable)?;
    Ok(body)
}

fn be_u64(bytes: &[u8]) -> u64 {
    bytes
        .iter()
        .fold(0, |value, &b| (value << 8) | u64::from(b))
}

fn le_u32(bytes: &[u8]) -> u32 {
    bytes
        .iter()
        .rev()
        .fold(0, |value, &b| (value << 8) | u32::from(b))
}

/// Decompress a block body that is an uncompressed length and a gzip stream:
/// a 10-byte header, deflate data, and a trailer with CRC-32 and length.
fn gunzip(body: &[u8]) -> Result<Vec<u8>, String> {
    const PREFIX: usize = 8 + 10;
    if body.len() < PREFIX + 8 {
        return Err("incomplete gzip stream".to_string());
    }
    let (head, rest) = body.split_at(PREFIX);
    let (deflated, trailer) = rest.split_at(rest.len() - 8);
    // Magic number, deflate, no optional header fields.
    if head[8..12] != [0x1f, 0x8b, 8, 0] {
        return Err("unsupported gzip header".to_string());
    }
    let length = be_u64(&head[..8]);
    let limit = usize::try_from(length).map_err(|e| e.to_string())?;
    let data = miniz_oxide::inflate::decompress_to_vec_with_limit(deflated, limit)
        .map_err(|e| e.to_string())?;
    if data.len() != limit || le_u32(&trailer[4..]) != length as u32 {
        return Err("gzip length mismatch".to_string());
    }
    if le_u32(&trailer[..4]) != crc32(&data) {
        return Err("gzip checksum mismatch".to_string());
    }
    Ok(data)
}

/// The CRC-32 a gzip trailer holds.
fn crc32(data: &[u8]) -> u32 {
    const TABLE: [u32; 256] = {
        let mut table = [0u32; 256];
        let mut index = 0;
        while index < 256 {
            let mut value = index as u32;
            let mut bit = 0;
            while bit < 8 {
                value = (value >> 1) ^ ((value & 1) * 0xedb8_8320);
                bit += 1;
            }
            table[index] = value;
            index += 1;
        }
        table
    };
    !data.iter().fold(!0, |crc: u32, &byte| {
        (crc >> 8) ^ TABLE[((crc ^ u32::from(byte)) & 0xff) as usize]
    })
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

#[cfg(test)]
mod tests {
    use super::*;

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
