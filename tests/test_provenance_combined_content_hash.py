"""Unit tests for `klayout_tools._provenance.combined_content_hash`'s
combination order (issue #9036), split out of `test_provenance.py` for its
size-ratchet ceiling.

The digest sorts the *per-file digests*, not the absolute paths, so a source
set spanning two roots (a PDK install's models next to a project netlist)
hashes the same wherever those roots sit relative to each other. The
order-independence, path-independence, `sha256:` prefix and unresolvable-file
cases stay in `test_provenance.py`.
"""

from __future__ import annotations

import hashlib

from klayout_tools import _provenance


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
