"""``spef_sha256`` in the ``klt extract`` report (issue #9587).

The digest of the SPEF bytes written, ``null`` exactly when ``spef_path`` is --
the value ``--backend batch`` verifies the SPEF it collects from the runner
against (``tests/test_extract_batch.py`` covers that side).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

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
