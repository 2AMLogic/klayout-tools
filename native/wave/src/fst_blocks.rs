//! The block structure of an FST file, for `vcd_export.rs` (issue #12585):
//! what `fst-reader` does not check or does not expose. Written fresh; not a
//! port.

use std::io::{self, Read, Seek, SeekFrom};

const BLOCK_HEADER: u8 = 0;
const BLOCK_BLACKOUT: u8 = 2;
/// The hierarchy as a gzip stream. The LZ4 forms carry no checksum.
const BLOCK_GZIP_HIERARCHY: u8 = 4;
const BLOCK_GZIP_WRAPPER: u8 = 254;

/// Block type and section length, which counts itself but not the type.
const BLOCK_HEAD: u64 = 1 + 8;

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

/// Walk the file's blocks, which have to fill it exactly, and check the gzip
/// streams among them. `fst-reader` seeks past a block's end without noticing
/// that the file is shorter, and ignores a gzip stream's length and checksum.
pub fn scan(input: &mut (impl Read + Seek)) -> Result<Scan, String> {
    let unreadable = |e: io::Error| format!("cannot read the trace: {e}");
    let end = input.seek(SeekFrom::End(0)).map_err(unreadable)?;
    let mut scan = Scan::default();
    let mut offset = 0u64;
    while offset < end || offset == 0 {
        input.seek(SeekFrom::Start(offset)).map_err(unreadable)?;
        let mut head = Vec::new();
        let mut take = input.by_ref().take(BLOCK_HEAD);
        take.read_to_end(&mut head).map_err(unreadable)?;
        let kind = head.first().copied();
        if offset == 0 && !matches!(kind, Some(BLOCK_HEADER | BLOCK_GZIP_WRAPPER)) {
            return Err(
                "not a readable FST file: it does not start with an FST header".to_string(),
            );
        }
        let Some(length) = head.get(1..9).map(be_u64) else {
            return Err(UNFINISHED.to_string());
        };
        // A block still being written has length 0.
        if length < 8 || length > end - offset - 1 {
            return Err(UNFINISHED.to_string());
        }
        if let Some(kind @ (BLOCK_BLACKOUT | BLOCK_GZIP_HIERARCHY | BLOCK_GZIP_WRAPPER)) = kind {
            let mut body = Vec::new();
            let mut take = input.by_ref().take(length - 8);
            take.read_to_end(&mut body).map_err(unreadable)?;
            match kind {
                BLOCK_BLACKOUT => parse_blackouts(&body, &mut scan.blackouts)
                    .ok_or("corrupt FST blackout block")?,
                BLOCK_GZIP_HIERARCHY => {
                    gunzip(&body).map_err(|e| format!("corrupt FST hierarchy block: {e}"))?;
                }
                _ => {
                    let inner = gunzip(&body);
                    scan.unwrapped =
                        Some(inner.map_err(|e| format!("corrupt gzip-wrapped FST file: {e}"))?);
                }
            }
        }
        offset += 1 + length;
    }
    Ok(scan)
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
