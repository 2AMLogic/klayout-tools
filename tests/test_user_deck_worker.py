"""``klt lvs`` deck modules through the supervised worker (issue #11060).

Split from ``tests/test_user_deck.py`` for the per-file size ratchet; shares
its helpers.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from klayout_tools.cli import main
from test_user_deck import _cli_error, _finfet_inputs, _write


def test_cli_lvs_runs_a_deck_module_in_the_supervised_worker(tmp_path, capsys):
    """``klt lvs`` compares in a worker process: the deck module is imported
    and registered there, never in the caller, and its errors come back."""
    gds, deck, ref = _finfet_inputs(tmp_path)
    request = _write(
        tmp_path / "req.json",
        json.dumps(
            {
                "layout": {"file": gds, "top": "INV"},
                "reference": {"netlist": ref, "top": "INV"},
            }
        ),
    )
    argv = ["lvs", request, "--deck-file", deck]
    import_pid = tmp_path / "import.pid"
    with Path(deck).open("a") as handle:
        handle.write(
            "\nimport os\nfrom pathlib import Path\n"
            f"Path({str(import_pid)!r}).write_text(str(os.getpid()))\n"
        )

    assert main([*argv, "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "match"
    assert report["provenance"]["deck"]["name"] == "invfin"
    assert int(import_pid.read_text()) != os.getpid()

    Path(deck).write_text("raise RuntimeError('boom')\n")
    assert "could not be imported: RuntimeError: boom" in _cli_error(argv, capsys)
