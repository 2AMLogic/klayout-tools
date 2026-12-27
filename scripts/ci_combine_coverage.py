#!/usr/bin/env python3
"""Combine the Python 3.12 test shards' coverage into one report (issue #11405).

Each sharded test job uploads its coverage data as
``coverage-shard-<k>-of-<N>.data``, and only when its tests passed. This script
merges them and writes the same ``coverage.json`` a single unsharded run did,
which ``check_coverage_baseline.py`` then holds to the committed floors.

Fail-closed: a shard that is missing would lower coverage, or hide behind the
floors' tolerance, so it is an error here and no report is written. The set of
shards must be exactly 1..N for the one N every file name carries, and every
file must hold measured branches.

Usage (from the repository root, with the ``dev`` extra installed)::

    python scripts/ci_combine_coverage.py SHARD_DIR --json coverage.json

Exit status: 0 combined, 1 the shards are incomplete or unusable.
"""

from __future__ import annotations

import argparse
import re
import sys
import tempfile
from pathlib import Path

import coverage

NAME = re.compile(r"coverage-shard-([1-9]\d*)-of-([1-9]\d*)\.data")
# A test measures a module it generates in its tmp dir, which exists only on
# the runner that ran it; the package's own files are what the floors key.
INCLUDE = ["src/klayout_tools/*"]


class IncompleteShards(Exception):
    """The shard data does not add up to one full run."""


def find_shards(directory: Path) -> list[Path]:
    """Every shard's data file in shard order, or `IncompleteShards`."""
    found: dict[int, Path] = {}
    counts: set[int] = set()
    for path in sorted(directory.glob("*")):
        match = NAME.fullmatch(path.name)
        if match is None:
            raise IncompleteShards(f"unexpected file {path.name}")
        found[int(match[1])] = path
        counts.add(int(match[2]))
    if not found:
        raise IncompleteShards(f"no shard data in {directory}")
    if len(counts) > 1:
        raise IncompleteShards(f"shards of different splits: {sorted(counts)}")
    (count,) = counts
    if set(found) != set(range(1, count + 1)):
        missing = sorted(set(range(1, count + 1)) - set(found))
        raise IncompleteShards(
            f"have shards {sorted(found)} of {count}, missing {missing}: "
            "its tests failed or it never ran"
        )
    return [found[index] for index in sorted(found)]


def check_measured(path: Path) -> None:
    data = coverage.CoverageData(basename=str(path))
    try:
        data.read()
        measured = any(data.arcs(name) for name in data.measured_files())
    except coverage.CoverageException as exc:
        raise IncompleteShards(f"{path.name} is not readable: {exc}") from exc
    if not measured:
        raise IncompleteShards(f"{path.name} holds no measured branches")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("directory", type=Path)
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        shards = find_shards(args.directory)
        for path in shards:
            check_measured(path)
    except IncompleteShards as exc:
        print(f"::error::Coverage shards are incomplete: {exc}", file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory() as scratch:
        combined = coverage.Coverage(data_file=str(Path(scratch) / "combined"))
        combined.combine([str(path) for path in shards], strict=True, keep=True)
        combined.save()
        combined.report(include=INCLUDE)
        combined.json_report(outfile=str(args.json), include=INCLUDE)
    print(f"Combined {len(shards)} shard(s) into {args.json}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
