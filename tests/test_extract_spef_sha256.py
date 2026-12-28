"""``spef_sha256`` in the ``klt extract`` report (issue #9587).

The digest of the SPEF bytes written, ``null`` exactly when ``spef_path`` is --
the value ``--backend batch`` verifies the SPEF it collects from the runner
against (``tests/test_extract_batch.py`` covers that side).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from klayout_tools import _provenance
from klayout_tools.extract import run_extract

INVERTER = Path(__file__).parent / "corpus" / "sky130" / "sky130_fd_sc_hd__inv_1.gds"


def _run(tmp_path: Path, **extra):
    return run_extract(
        str(INVERTER),
        "sky130",
        parasitics=True,
        output=str(tmp_path / "inv.spice"),
        **extra,
    )


def test_spef_sha256_is_the_digest_of_the_written_spef(tmp_path):
    spef = tmp_path / "inv.spef"
    report = _run(tmp_path, spef_output=str(spef))
    # `schema_version` 5 (issue #9586): the `{path, scope}` envelope, never the
    # absolute path -- `tmp_path` is outside the checkout holding the layout.
    assert report["spef_path"] == {"path": None, "scope": "external"}
    digest = hashlib.sha256(spef.read_bytes()).hexdigest()
    assert report["spef_sha256"] == digest
    # The `sha256:`-prefixed form `klt sta` records is the same bytes' digest.
    assert report["spef_content_hash"] == f"sha256:{digest}"


def test_spef_sha256_is_null_without_spef(tmp_path):
    report = _run(tmp_path)
    assert report["spef_path"] is None
    assert report["spef_sha256"] is None
    assert report["spef_content_hash"] is None
    assert not (tmp_path / "inv.spef").exists()


def _run_at_klt_version(tmp_path: Path, klt_version: str, name: str):
    """One ``--parasitics --spef`` run whose ``*VERSION`` header names
    ``klt_version`` (``_provenance.klt_version`` is looked up at write time),
    returning the report and the SPEF bytes."""
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(_provenance, "klt_version", lambda: klt_version)
        spef = tmp_path / name
        report = _run(tmp_path, spef_output=str(spef))
    return report, spef.read_bytes()


def _without_version_header(data: bytes) -> bytes:
    """The documented comparison-copy normalization, ``sed '/^\\*VERSION /d'``
    (``docs/cli/extract.md``, "Comparing SPEFs across klt pins"): the
    column-0-anchored ``*VERSION`` line dropped, every other line kept."""
    return b"".join(
        line
        for line in data.splitlines(keepends=True)
        if not line.startswith(b"*VERSION ")
    )


def _with_first_cap_value_bumped(data: bytes) -> bytes:
    """The same SPEF with its first ``*CAP`` row's value changed by 1 fF --
    the real parasitics drift a gate must still see."""
    lines = data.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if line == b"*CAP\n":
            node, name, value = lines[index + 1].split()
            lines[index + 1] = (
                b" ".join((node, name, b"%.6f" % (float(value) + 1.0))) + b"\n"
            )
            break
    else:
        raise AssertionError("no *CAP section in the SPEF")
    return b"".join(lines)


def test_spef_digests_follow_the_version_header_across_klt_pins(tmp_path):
    """Issue #11544: ``*VERSION`` is the one line the writer derives from the
    klt version, so a pin bump moves ``spef_sha256``/``spef_content_hash``
    (digests of the original emitted bytes) while no ``*CAP``/``*RES`` value
    changes."""
    old, old_bytes = _run_at_klt_version(tmp_path, "0.10.0", "old.spef")
    new, new_bytes = _run_at_klt_version(tmp_path, "0.10.12", "new.spef")

    old_lines, new_lines = old_bytes.splitlines(), new_bytes.splitlines()
    assert len(old_lines) == len(new_lines)
    assert [(a, b) for a, b in zip(old_lines, new_lines, strict=True) if a != b] == [
        (b'*VERSION "0.10.0"', b'*VERSION "0.10.12"')
    ]
    assert old_bytes.startswith(b'*SPEF "IEEE 1481-1999"\n')
    assert old_bytes.count(b"*VERSION ") == 1

    assert old["spef_sha256"] == hashlib.sha256(old_bytes).hexdigest()
    assert new["spef_sha256"] == hashlib.sha256(new_bytes).hexdigest()
    assert old["spef_sha256"] != new["spef_sha256"]
    assert new["spef_content_hash"] == f"sha256:{new['spef_sha256']}"
    assert old["spef_content_hash"] != new["spef_content_hash"]


def test_version_header_normalization_compares_parasitics_not_the_pin(tmp_path):
    """The gate recipe ``docs/cli/extract.md`` documents (issue #11544): with
    the ``*VERSION`` line dropped from comparison copies, a header-only pin
    bump compares equal, a changed ``*CAP`` value still compares different,
    and the normalization drops exactly that one line and nothing else."""
    _, old_bytes = _run_at_klt_version(tmp_path, "0.10.0", "old.spef")
    _, new_bytes = _run_at_klt_version(tmp_path, "0.10.12", "new.spef")

    assert old_bytes != new_bytes
    assert _without_version_header(old_bytes) == _without_version_header(new_bytes)

    drifted = _with_first_cap_value_bumped(new_bytes)
    assert _without_version_header(drifted) != _without_version_header(old_bytes)
    for data in (old_bytes, new_bytes, drifted):
        normalized = _without_version_header(data)
        assert len(normalized.splitlines()) == len(data.splitlines()) - 1
