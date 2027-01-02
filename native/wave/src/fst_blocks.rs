//! The block structure of an FST file, for `vcd_export.rs` (issue #12585):
//! what `fst-reader` does not check or does not expose. Written fresh; not a
//! port.

use std::io::{self, BufRead, Read, Seek, SeekFrom};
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

/// Unpack a whole-file gzip wrapper (`vvp -fst-space`) before scanning.
/// Standard input may already be positioned at the end of the file.
pub fn unwrap_gzip(input: &mut (impl BufRead + Seek)) -> Result<Option<Vec<u8>>, String> {
    input.rewind().map_err(unreadable)?;
    if input.fill_buf().map_err(unreadable)?.first() != Some(&BLOCK_GZIP_WRAPPER) {
        return Ok(None);
    }
    let end = input.seek(SeekFrom::End(0)).map_err(unreadable)?;
    let (_, length) = block_header(input, 0, end)?;
    if length + 1 != end {
        return Err(UNFINISHED.to_string());
    }
    gunzip(&block_body(input, length)?)
        .map(Some)
        .map_err(|e| format!("corrupt gzip-wrapped FST file: {e}"))
}

/// Validate the unwrapped trace and collect its `(time, dump is on)` entries.
/// `fst-reader` can unwrap a file on its own, so accepting a wrapper here
/// would let it read signals from blocks we never checked for blackouts.
pub fn scan(input: &mut (impl Read + Seek)) -> Result<Vec<(u64, bool)>, String> {
    let end = input.seek(SeekFrom::End(0)).map_err(unreadable)?;
    if end == 0 {
        return Err("not a readable FST file: empty file".to_string());
    }
    let (kind, length) = block_header(input, 0, end)?;
    if kind == BLOCK_GZIP_WRAPPER {
        return Err("nested gzip wrappers are not supported in an FST file".to_string());
    }

    let mut blackouts = Vec::new();
    let trace = block_times(input, length, "header")?;
    let declared = declared_value_blocks(input, length)?;
    let mut value_blocks = 0;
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
                check_time_table(input, offset + 1 + length, length, &times)
                    .and_then(|table| check_signal_index(input, kind, offset, table))
                    .map_err(|e| format!("corrupt FST value-change block: {e}"))?;
                value_blocks += 1;
            }
            BLOCK_BLACKOUT => {
                parse_blackouts(&block_body(input, length)?, &mut blackouts)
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
    if value_blocks != declared {
        return Err(format!(
            "corrupt FST file: {value_blocks} value-change block(s) where its header \
             counts {declared}"
        ));
    }
    for (time, _) in &blackouts {
        if !trace.contains(time) {
            return Err(format!(
                "corrupt FST blackout block: time {time} outside trace {trace:?}"
            ));
        }
    }
    Ok(blackouts)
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

/// The header's count of value-change blocks. It follows the two times that
/// [`block_times`] has read and five other 8-byte fields.
fn declared_value_blocks(input: &mut impl Read, length: u64) -> Result<u64, String> {
    if length < 8 + 64 {
        return Err(UNFINISHED.to_string());
    }
    let mut bytes = [0; 48];
    input.read_exact(&mut bytes).map_err(unreadable)?;
    Ok(be_u64(&bytes[40..]))
}

/// Check the time table of the value-change block that ends at `end` against
/// the block's own `times` and return the table's file offset.
/// The table closes the block with one delta per time step, followed by its
/// uncompressed size, stored size and step count.
///
/// A writer ends a block at its last time step, so a table that ends anywhere
/// else has a wrong delta, also where no signal changes at the wrong time.
fn check_time_table(
    input: &mut (impl Read + Seek),
    end: u64,
    length: u64,
    times: &RangeInclusive<u64>,
) -> Result<u64, String> {
    const SIZES: u64 = 3 * 8;
    // Leave room for the four fixed header fields and the index length.
    let room = length.checked_sub(5 * 8 + SIZES).ok_or("it is too short")?;
    let mut sizes = [0; SIZES as usize];
    input
        .seek(SeekFrom::Start(end - SIZES))
        .map_err(unreadable)?;
    input.read_exact(&mut sizes).map_err(unreadable)?;
    let [size, stored, steps] = [0, 8, 16].map(|at| be_u64(&sizes[at..at + 8]));
    if stored > room {
        return Err("its time table does not fit in it".to_string());
    }
    let start = end - SIZES - stored;
    input.seek(SeekFrom::Start(start)).map_err(unreadable)?;
    let mut table = Vec::new();
    input
        .take(stored)
        .read_to_end(&mut table)
        .map_err(unreadable)?;
    if size != stored {
        let limit = usize::try_from(size).map_err(|e| e.to_string())?;
        table = miniz_oxide::inflate::decompress_to_vec_zlib_with_limit(&table, limit)
            .map_err(|e| format!("its time table: {e}"))?;
    }

    let (first, last) = time_table_ends(&table, steps).ok_or("its time table is malformed")?;
    // Without a time step, the block is its start time alone.
    let first = first.unwrap_or(*times.start());
    let last = last.unwrap_or(*times.start());
    if first < *times.start() || last != *times.end() {
        return Err(format!(
            "its time table runs from {first} to {last}, its times are {times:?}"
        ));
    }
    Ok(start)
}

/// A block stores the handle count just after its initial-value frame, and
/// the signal index and its byte length just before the time table. A short
/// index silently turns the missing handles into signals with no changes in
/// release builds of `fst-reader`. Check it before emitting any VCD.
fn check_signal_index(
    input: &mut (impl Read + Seek),
    kind: u8,
    offset: u64,
    time_table: u64,
) -> Result<(), String> {
    let index_end = time_table - 8;
    input.seek(SeekFrom::Start(index_end)).map_err(unreadable)?;
    let mut length = [0; 8];
    input.read_exact(&mut length).map_err(unreadable)?;
    let length = u64::from_be_bytes(length);
    // Block type, length, start time, end time and memory requirement.
    let frame = offset + 1 + 4 * 8;
    let index = index_end
        .checked_sub(length)
        .filter(|&start| start > frame)
        .ok_or("signal index does not fit in the block")?;

    input.seek(SeekFrom::Start(frame)).map_err(unreadable)?;
    let _size = read_varint(input).ok_or("missing frame size")?;
    let stored = read_varint(input).ok_or("missing stored frame size")?;
    let _handles = read_varint(input).ok_or("missing frame handle count")?;
    let data = input
        .stream_position()
        .map_err(unreadable)?
        .checked_add(stored)
        .filter(|&start| start < index)
        .ok_or("initial frame overlaps the signal index")?;
    input.seek(SeekFrom::Start(data)).map_err(unreadable)?;
    let declared = read_varint(input).ok_or("missing handle count")?;
    let packing = input.stream_position().map_err(unreadable)?;
    if packing >= index {
        return Err("signal index overlaps the handle count or packing type".to_string());
    }

    input.seek(SeekFrom::Start(index)).map_err(unreadable)?;
    let (covered, has_changes) =
        index_summary(input.take(length), kind).ok_or("malformed signal index")?;
    if covered != declared {
        return Err(format!(
            "signal index handle count is {covered}, expected {declared}"
        ));
    }
    // Even an all-quiet block has the packing byte, but no value streams.
    if has_changes != (index > packing + 1) {
        return Err("signal index disagrees with the presence of value data".to_string());
    }
    Ok(())
}

/// Count handles and tell whether any have changes. Odd entries (offsets
/// and aliases) cover one handle. Even entries encode a run of unchanged
/// handles. Older indexes encode an alias as zero followed by its target.
fn index_summary(mut index: io::Take<impl Read>, kind: u8) -> Option<(u64, bool)> {
    let mut count = 0u64;
    let mut has_changes = false;
    while index.limit() != 0 {
        let entry = read_varint(&mut index)?;
        let handles = match entry {
            0 if kind != BLOCK_VC_DYNAMIC_ALIAS2 && has_changes => {
                read_varint(&mut index)?;
                1
            }
            0 => return None,
            odd if odd & 1 == 1 => {
                // The first stream starts immediately after the packing
                // byte (offset 1). Later entries can alias earlier streams.
                if !has_changes && odd >> 1 != 1 {
                    return None;
                }
                has_changes = true;
                1
            }
            run => u64::from(u32::try_from(run).ok()? >> 1),
        };
        count = count.checked_add(handles)?;
    }
    Some((count, has_changes))
}

/// The first and last time of a table of `steps` deltas. They cannot be
/// negative, so every time in between is within those two.
fn time_table_ends(mut table: &[u8], steps: u64) -> Option<(Option<u64>, Option<u64>)> {
    let (mut first, mut last) = (None, None);
    for _ in 0..steps {
        let time = last.unwrap_or(0u64).checked_add(read_varint(&mut table)?)?;
        first = first.or(Some(time));
        last = Some(time);
    }
    table.is_empty().then_some((first, last))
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

/// A count, then per entry a dump flag and the time since the previous entry.
/// Treating a damaged flag as "on" can erase a whole blackout window.
fn parse_blackouts(mut body: &[u8], found: &mut Vec<(u64, bool)>) -> Option<()> {
    let count = read_varint(&mut body)?;
    let mut time = 0u64;
    for _ in 0..count {
        let (&flag, rest) = body.split_first()?;
        let active = match flag {
            0 => false,
            1 => true,
            _ => return None,
        };
        body = rest;
        time = time.checked_add(read_varint(&mut body)?)?;
        found.push((time, active));
    }
    body.is_empty().then_some(())
}

fn read_varint(input: &mut impl Read) -> Option<u64> {
    let mut value = 0u64;
    for shift in (0..64).step_by(7) {
        let mut buf = [0];
        input.read_exact(&mut buf).ok()?;
        let [byte] = buf;
        if shift == 63 && byte > 1 {
            return None;
        }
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
    fn index_counts_offsets_aliases_and_runs_of_unchanged_handles() {
        let summary = |bytes: &[u8], kind| index_summary(bytes.take(bytes.len() as u64), kind);
        // Offset 1, 64 unchanged, alias of the first handle, repeated alias,
        // then another offset (a two-byte delta).
        let index = [3, 0x80, 1, 0x7f, 1, 0x81, 1];
        assert_eq!(summary(&index, BLOCK_VC_DYNAMIC_ALIAS2), Some((68, true)));
        assert_eq!(
            summary(&[0x80, 1], BLOCK_VC_DYNAMIC_ALIAS2),
            Some((64, false))
        );
        assert_eq!(summary(&[4, 3], BLOCK_VC_DATA), Some((3, true)));
        assert_eq!(summary(&[4, 5], BLOCK_VC_DATA), None);
        // In the older encoding a zero introduces the alias target.
        assert_eq!(
            summary(&[3, 0, 1, 4], BLOCK_VC_DYNAMIC_ALIAS),
            Some((4, true))
        );
        assert_eq!(summary(&[3, 0], BLOCK_VC_DYNAMIC_ALIAS), None);
        assert_eq!(summary(&[3, 0], BLOCK_VC_DYNAMIC_ALIAS2), None);
        assert_eq!(summary(&[3, 0x80], BLOCK_VC_DATA), None);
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
    fn a_time_table_holds_exactly_its_steps() {
        // 8, 10 and 20, then a delta of 300.
        let table = [8, 2, 10, 0xac, 0x02];
        assert_eq!(time_table_ends(&table, 4), Some((Some(8), Some(320))));
        assert_eq!(time_table_ends(&[], 0), Some((None, None)));
        assert_eq!(time_table_ends(&table, 3), None);
        assert_eq!(time_table_ends(&table, 5), None);
        // A sum past 64 bits.
        let most = [0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0x01];
        assert!(time_table_ends(&most, 1).is_some());
        assert_eq!(time_table_ends(&[&most[..], &[1]].concat(), 2), None);
    }

    #[test]
    fn a_blackout_block_must_contain_exactly_the_declared_entries() {
        let mut found = Vec::new();
        assert!(parse_blackouts(&[0x00, 0x00, 0x01], &mut found).is_none());
        assert!(parse_blackouts(&[0x01, 0x02, 0x01], &mut found).is_none());
        assert!(parse_blackouts(&[0x02, 0x00, 0xd8], &mut found).is_none());
        assert!(parse_blackouts(
            &[0x01, 0x00, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff],
            &mut found
        )
        .is_none());
    }
}
