#!/usr/bin/env python3
"""Seeded, deterministic draw of a wide sky130A sample from pinned shuttle
indexes (Epic #520, issue #8183).

From the repository root:

    python scripts/tt_corpus_draw.py --shuttle tt06 --shuttle tt07 \
        --index-commit <tinytapeout-index commit> \
        --index-sha256 tt06=<sha256> --index-sha256 tt07=<sha256> \
        --ingest --output tests/corpus/tt_sky130_wide_sample.json
    python scripts/tt_corpus_baseline.py \
        --sample tests/corpus/tt_sky130_wide_sample.json \
        --output tests/corpus/tt_sky130_wide_baseline.json

docs/guides/tinytapeout-benchmark.md gives the command with the pinned
commit and hashes.

Draw rule. Within each shuttle, every sky130A index row is ranked by the hex
SHA-256 of the UTF-8 fields seed, shuttle id, macro and source commit joined
by single NUL bytes with no trailing separator; ties break by shuttle, macro
and commit. The first ``--per-shuttle`` rows are kept before any eligibility
filtering, so a row that cannot be measured stays in the sample and surfaces
as an exclusion in the baseline. Shuttles are concatenated in the order given,
and the same index bytes and seed redraw the same rows whatever the order of
the index's records.

Each index is read at one immutable ``TinyTapeout/tinytapeout-index`` commit
through the fetch cache's paced transport, or from ``--index-file`` offline,
and must match the SHA-256 given for its shuttle. ``--ingest`` then fetches
each drawn design's pinned archive through ``tt_corpus_fetch.run``. A replay
reuses cached downloads and retries failed downloads.
The draw summary counts all network attempts, including index requests. Each
shuttle's ingest summary counts only attempts to fetch its artifacts. The
sample file records the seed, the rule, each index's commit and hash, and
the SHA-256 of its own rows, so one digest checks a redraw. No design source
is written outside the cache.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from tt_corpus_fetch import (
    DEFAULT_MIN_INTERVAL_S,
    BlobCache,
    FetchError,
    PacedHttpTransport,
    Transport,
    project_identity,
    shuttle_pdk,
    walk_index,
)
from tt_corpus_fetch import (
    run as fetch_run,
)

PDK = "sky130A"
SEED = "klt-tt-wide-v1"
PER_SHUTTLE = 20
SAMPLE_ID = "sky130-wide"
INDEX_REPO = "https://github.com/TinyTapeout/tinytapeout-index"
RAW_INDEX_URL = (
    "https://raw.githubusercontent.com/TinyTapeout/tinytapeout-index/"
    "{commit}/index/{shuttle}.json"
)
RULE = (
    "Within each shuttle, rank every sky130A index row by the hex SHA-256 of "
    "the UTF-8 fields seed, shuttle id, macro and source commit joined by "
    "single NUL bytes with no trailing separator; ties break by shuttle, macro "
    "and commit. Keep the first per_shuttle rows before any eligibility "
    "filtering and concatenate the shuttles in the order listed."
)
ROWS_DIGEST_RULE = (
    "SHA-256 of the UTF-8 text 'shuttle<TAB>macro<TAB>commit<LF>' per drawn "
    "row, in file order"
)
HEX64 = re.compile(r"[a-f0-9]{64}")


def rank_key(seed: str, shuttle: str, macro: str, commit: str) -> str:
    fields = (seed, shuttle, macro, commit)
    return hashlib.sha256(b"\0".join(field.encode() for field in fields)).hexdigest()


def draw(
    index: dict[str, Any],
    *,
    shuttle: str,
    seed: str = SEED,
    per_shuttle: int = PER_SHUTTLE,
) -> list[dict[str, Any]]:
    """The first ``per_shuttle`` rows of one shuttle's index, in draw order."""
    if shuttle_pdk(shuttle) != PDK:
        raise ValueError(f"shuttle {shuttle!r} is not a {PDK} shuttle")
    records = walk_index(index, shuttle=shuttle, pdk=PDK)
    indexed = {
        project_identity(project): project for project in index.get("projects", [])
    }
    ranked = sorted(
        records,
        key=lambda record: (
            rank_key(seed, record["shuttle"], record["macro"], record["commit"]),
            record["shuttle"],
            record["macro"],
            record["commit"],
        ),
    )
    rows = []
    for record in ranked[:per_shuttle]:
        project = indexed.get(record["macro"], {})
        rows.append(
            {
                "shuttle": shuttle,
                "macro": record["macro"],
                "repo": record["repo"],
                "commit": record["commit"],
                "title": str(record["title"] or "").strip(),
                "author": str(project.get("author") or "").strip(),
                "tiles": project.get("tiles"),
                "analog_pins": list(project.get("analog_pins") or []),
            }
        )
    return rows


def rows_digest(rows: list[dict[str, Any]]) -> str:
    text = "".join(
        f"{row['shuttle']}\t{row['macro']}\t{row['commit']}\n" for row in rows
    )
    return hashlib.sha256(text.encode()).hexdigest()


def ingest(rows: list[dict[str, Any]], cache: BlobCache) -> list[dict[str, Any]]:
    """Fetch each shuttle's drawn rows through ``tt_corpus_fetch.run``."""
    summaries = []
    for shuttle in dict.fromkeys(row["shuttle"] for row in rows):
        view = {
            "id": shuttle,
            "projects": [row for row in rows if row["shuttle"] == shuttle],
        }
        before = cache.network_requests
        summary = fetch_run(view, cache, shuttle=shuttle, pdk=PDK)
        summary["network_requests"] = cache.network_requests - before
        summaries.append(summary)
    return summaries


def _pairs(values: list[str], option: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for value in values:
        shuttle, separator, rest = value.partition("=")
        if not separator or not shuttle or not rest or shuttle in parsed:
            raise ValueError(
                f"{option} expects SHUTTLE=VALUE once per shuttle: {value!r}"
            )
        parsed[shuttle] = rest
    return parsed


def load_index(
    shuttle: str, *, commit: str | None, path: str | None, digest: str, cache: BlobCache
) -> tuple[dict[str, Any], dict[str, Any]]:
    """One shuttle's index document and its provenance, verified against ``digest``."""
    if not HEX64.fullmatch(digest):
        raise ValueError(f"--index-sha256 for {shuttle} is not a SHA-256 hex digest")
    if path is not None:
        raw = Path(path).read_bytes()
        source: dict[str, Any] = {"file": path}
    else:
        if not commit:
            raise ValueError(
                f"--index-commit is required unless --index-file names {shuttle}"
            )
        raw, _, _ = cache.fetch(RAW_INDEX_URL.format(commit=commit, shuttle=shuttle))
        source = {
            "repo": INDEX_REPO,
            "commit": commit,
            "path": f"index/{shuttle}.json",
        }
    actual = hashlib.sha256(raw).hexdigest()
    if actual != digest:
        raise ValueError(f"{shuttle} index sha256 {actual} is not the pinned {digest}")
    index = json.loads(raw)
    if index.get("id") not in (None, shuttle):
        raise ValueError(f"the index for {shuttle} declares id {index.get('id')!r}")
    return index, {"shuttle": shuttle, **source, "sha256": actual}


def main(argv: list[str] | None = None, transport: Transport | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--shuttle",
        action="append",
        required=True,
        metavar="ID",
        help="sky130A shuttle id such as tt06; repeat to draw more shuttles, "
        "in concatenation order",
    )
    parser.add_argument(
        "--index-commit",
        help="TinyTapeout/tinytapeout-index commit holding index/<shuttle>.json "
        "for every shuttle",
    )
    parser.add_argument(
        "--index-file",
        action="append",
        default=[],
        metavar="ID=PATH",
        help="read one shuttle's index from a local file instead of the network",
    )
    parser.add_argument(
        "--index-sha256",
        action="append",
        required=True,
        metavar="ID=HEX",
        help="pinned SHA-256 of the index bytes; a mismatch is an error",
    )
    parser.add_argument(
        "--per-shuttle",
        type=int,
        default=PER_SHUTTLE,
        help="rows kept per shuttle (default %(default)s)",
    )
    parser.add_argument("--seed", default=SEED, help="draw seed (default %(default)s)")
    parser.add_argument("--cache-dir", type=Path, default=Path(".cache/tt-corpus"))
    parser.add_argument(
        "--min-interval",
        type=float,
        default=DEFAULT_MIN_INTERVAL_S,
        help="pacing floor in seconds between requests (default %(default)s)",
    )
    parser.add_argument(
        "--ingest",
        action="store_true",
        help="also fetch each drawn design's pinned archive into the cache",
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)

    try:
        files = _pairs(args.index_file, "--index-file")
        digests = _pairs(args.index_sha256, "--index-sha256")
        shuttles = list(dict.fromkeys(args.shuttle))
        if len(shuttles) != len(args.shuttle):
            raise ValueError("--shuttle repeats a shuttle")
        if missing := [shuttle for shuttle in shuttles if shuttle not in digests]:
            raise ValueError(f"--index-sha256 is missing {', '.join(missing)}")
        if args.per_shuttle < 1:
            raise ValueError("--per-shuttle must be at least 1")
        cache = BlobCache(
            args.cache_dir, transport or PacedHttpTransport(args.min_interval)
        )
        rows: list[dict[str, Any]] = []
        indexes = []
        for shuttle in shuttles:
            index, record = load_index(
                shuttle,
                commit=args.index_commit,
                path=files.get(shuttle),
                digest=digests[shuttle],
                cache=cache,
            )
            rows.extend(
                draw(
                    index, shuttle=shuttle, seed=args.seed, per_shuttle=args.per_shuttle
                )
            )
            indexes.append(record)
        document = {
            "schema_version": 1,
            "id": SAMPLE_ID,
            "note": (
                "Wide sky130A sample drawn from pinned Tiny Tapeout shuttle "
                "indexes (issue #8183). Each project carries its shuttle, "
                "repository and pinned commit, and the title, author, tiles "
                "and analog pins read from the index (title and author "
                "trimmed). Rows that cannot be measured stay here and carry "
                "their reason in tt_sky130_wide_baseline.json."
            ),
            "shuttles": shuttles,
            "draw": {
                "seed": args.seed,
                "per_shuttle": args.per_shuttle,
                "rule": RULE,
                "rows_sha256": rows_digest(rows),
                "rows_sha256_rule": ROWS_DIGEST_RULE,
            },
            "source_indexes": indexes,
            "projects": rows,
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(document, indent=2) + "\n")
        index_requests = cache.network_requests
        summaries = ingest(rows, cache) if args.ingest else []
    except (FetchError, OSError, ValueError) as exc:
        print(json.dumps({"schema_version": 1, "error": str(exc)}))
        return 2
    drawn = {
        shuttle: sum(row["shuttle"] == shuttle for row in rows) for shuttle in shuttles
    }
    print(
        json.dumps(
            {
                "schema_version": 1,
                "output": str(args.output),
                "total": len(rows),
                "by_shuttle": drawn,
                "index_requests": index_requests,
                "network_requests": cache.network_requests,
                "rows_sha256": rows_digest(rows),
            }
        )
    )
    for summary in summaries:
        print(
            json.dumps(
                {
                    key: summary[key]
                    for key in (
                        "shuttle",
                        "total",
                        "included",
                        "excluded",
                        "network_requests",
                    )
                }
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
