"""Unit tests for `klayout_tools._provenance.combined_content_hash`'s
combination order (issue #9036), split out of `test_provenance.py` for its
size-ratchet ceiling.

The digest sorts the *per-file digests*, not the absolute paths, so a source
set spanning two roots (a PDK install's models next to a project netlist)
hashes the same wherever those roots sit relative to each other. The
order-independence, path-independence, `sha256:` prefix and unresolvable-file
cases stay in `test_provenance.py`.

`klayout_tools._digest.legacy_combined_content_hash` is the *previous*
combination order (issue #9738): the pre-#9036 digest every release through
0.10.0 recorded, kept only so `klt synthesize --check` can verify a report
recorded before the change.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from klayout_tools import _digest, _provenance


def test_combined_content_hash_is_independent_of_root_layout(tmp_path):
    lib_bytes = b"module lib; endmodule\n"
    top_bytes = b"module top; endmodule\n"
    layout_1 = tmp_path / "layout-1"
    layout_2 = tmp_path / "layout-2"
    for root, lib_dir, top_dir in (
        (layout_1, "a-lib", "b-proj"),
        (layout_2, "b-lib", "a-proj"),
    ):
        (root / lib_dir).mkdir(parents=True)
        (root / top_dir).mkdir(parents=True)
        (root / lib_dir / "lib.v").write_bytes(lib_bytes)
        (root / top_dir / "top.v").write_bytes(top_bytes)

    lib_first = [str(layout_1 / "a-lib" / "lib.v"), str(layout_1 / "b-proj" / "top.v")]
    top_first = [str(layout_2 / "b-lib" / "lib.v"), str(layout_2 / "a-proj" / "top.v")]
    assert sorted(lib_first)[0].endswith("lib.v")
    assert sorted(top_first)[0].endswith("top.v")

    per_file_digests = sorted(
        [hashlib.sha256(lib_bytes).hexdigest(), hashlib.sha256(top_bytes).hexdigest()]
    )
    expected = (
        "sha256:"
        + hashlib.sha256("".join(per_file_digests).encode("utf-8")).hexdigest()
    )

    digest_1 = _provenance.combined_content_hash(lib_first)
    digest_2 = _provenance.combined_content_hash(top_first)
    assert digest_1 == digest_2
    assert digest_1 == expected


def test_combined_content_hash_keeps_duplicate_contents(tmp_path):
    a = tmp_path / "a.v"
    b = tmp_path / "b.v"
    contents = b"module dup; endmodule\n"
    a.write_bytes(contents)
    b.write_bytes(contents)

    file_digest = hashlib.sha256(contents).hexdigest()
    doubled = (
        "sha256:"
        + hashlib.sha256((file_digest + file_digest).encode("utf-8")).hexdigest()
    )

    assert _provenance.combined_content_hash([str(a), str(b)]) == doubled
    assert _provenance.combined_content_hash([str(a), str(b)]) != (
        _provenance.combined_content_hash([str(a)])
    )


def test_combined_content_hash_single_path_is_digest_of_the_file_digest(tmp_path):
    a = tmp_path / "a.v"
    contents = b"module a; endmodule\n"
    a.write_bytes(contents)

    file_digest = hashlib.sha256(contents).hexdigest()
    expected = "sha256:" + hashlib.sha256(file_digest.encode("utf-8")).hexdigest()

    assert _provenance.combined_content_hash([str(a)]) == expected


def test_combined_content_hash_none_entry_yields_none(tmp_path):
    existing = tmp_path / "a.v"
    existing.write_bytes(b"module a; endmodule\n")

    assert _provenance.combined_content_hash([str(existing), None]) is None


# --------------------------------------------------------------------------- #
# legacy_combined_content_hash (issue #9738)
# --------------------------------------------------------------------------- #


def _file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _legacy_digest(*paths: Path) -> str:
    """The pre-#9036 digest spelled out: per-file digests concatenated in
    sorted-*path* order -- independent of the helper under test."""
    per_file = [_file_digest(path) for path in sorted(paths, key=str)]
    return "sha256:" + hashlib.sha256("".join(per_file).encode("utf-8")).hexdigest()


def _write_pair(root: Path, *, digests_follow_paths: bool) -> list[str]:
    """`a.v` and `b.v` under ``root`` whose per-file digests sort in path
    order or against it, as asked -- `b.v` is salted until its digest lands
    on the wanted side of `a.v`'s."""
    a = root / "a.v"
    b = root / "b.v"
    a.write_bytes(b"module a; endmodule\n")
    for salt in range(1000):
        b.write_bytes(f"module b; endmodule // {salt}\n".encode())
        if (_file_digest(a) < _file_digest(b)) == digests_follow_paths:
            return [str(a), str(b)]
    raise AssertionError("no salt put b.v's digest on the requested side")


def test_legacy_combined_content_hash_sorts_paths_not_digests(tmp_path):
    """A set whose digests sort against its paths is the half #9036 moved:
    the legacy digest concatenates them in path order and differs from the
    current one, whatever order the paths are listed in."""
    paths = _write_pair(tmp_path, digests_follow_paths=False)
    legacy = _legacy_digest(*(Path(path) for path in paths))

    assert legacy != _provenance.combined_content_hash(paths)
    assert _digest.legacy_combined_content_hash(paths) == legacy
    assert _digest.legacy_combined_content_hash(paths[::-1]) == legacy


def test_legacy_match_requires_the_same_bytes_as_the_fresh_run(tmp_path):
    paths = _write_pair(tmp_path, digests_follow_paths=False)
    current = _provenance.combined_content_hash(paths)
    Path(paths[0]).write_text("module edited; endmodule\n")
    recorded = _legacy_digest(*(Path(path) for path in paths))

    assert not _digest.matches_legacy_source_hash(paths, recorded, current)


def test_legacy_combined_content_hash_agrees_when_digests_follow_paths(tmp_path):
    """The half #9036 left unchanged: digests already sorted in path order,
    so the two algorithms record the same value."""
    paths = _write_pair(tmp_path, digests_follow_paths=True)
    legacy = _legacy_digest(*(Path(path) for path in paths))

    assert _digest.legacy_combined_content_hash(paths) == legacy
    assert _provenance.combined_content_hash(paths) == legacy


def test_legacy_combined_content_hash_depends_on_where_the_files_live(tmp_path):
    """Why #9036 replaced it and why no new report records it: the same two
    files hash differently once their roots swap relative order, where the
    current digest does not move."""
    lib_bytes = b"module lib; endmodule\n"
    top_bytes = b"module top; endmodule\n"
    layouts = []
    for root, lib_dir, top_dir in (
        (tmp_path / "layout-1", "a-lib", "b-proj"),
        (tmp_path / "layout-2", "b-lib", "a-proj"),
    ):
        (root / lib_dir).mkdir(parents=True)
        (root / top_dir).mkdir(parents=True)
        (root / lib_dir / "lib.v").write_bytes(lib_bytes)
        (root / top_dir / "top.v").write_bytes(top_bytes)
        layouts.append([root / lib_dir / "lib.v", root / top_dir / "top.v"])

    first, second = ([str(path) for path in layout] for layout in layouts)
    assert _digest.legacy_combined_content_hash(first) != (
        _digest.legacy_combined_content_hash(second)
    )
    assert _provenance.combined_content_hash(first) == (
        _provenance.combined_content_hash(second)
    )


def test_legacy_combined_content_hash_none_when_any_file_unresolvable(tmp_path):
    """Same rule as the current digest, including a falsy entry -- which the
    pre-#9036 `sorted(paths)` could not even take."""
    existing = tmp_path / "a.v"
    existing.write_bytes(b"module a; endmodule\n")
    missing = tmp_path / "nope.v"

    assert _digest.legacy_combined_content_hash([str(existing), str(missing)]) is None
    assert _digest.legacy_combined_content_hash([str(existing), None]) is None
