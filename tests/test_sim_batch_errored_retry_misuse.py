"""``--retry-errored`` refused by name before any submission (issue #11689):
without ``--resume``, off the ``batch`` backend, with ``--attach``, and on a
deck-list request. What the flag does once admitted is in
test_sim_batch_errored_retry_run.py."""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from test_sim_batch_errored_retry_run import _sweep
from test_sim_decks import _FakeFleet as _DeckFleet
from test_sim_decks import (
    batch_deck_request,
    install_fake_batch,
    write_request,
    write_stub_engine,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


@pytest.mark.parametrize(
    ("flags", "message"),
    [
        (["--retry-errored"], "--retry-errored only applies with --resume"),
        (
            ["--resume", "--retry-errored", "--backend", "local"],
            "--retry-errored applies only to the batch backend (got 'local')",
        ),
        (
            ["--resume", "--retry-errored", "--attach", "klt-sim-none"],
            "--retry-errored does not apply with --attach",
        ),
    ],
)
def test_retry_errored_misuse_is_refused_before_any_submission(
    tmp_path, monkeypatch, capsys, flags, message
):
    sweep = _sweep(tmp_path, monkeypatch)
    argv = ["sim", str(sweep.path), "-o", str(sweep.local), "--format", "json", *flags]
    assert main(argv) == 1
    assert message in json.loads(capsys.readouterr().err)["error"]["message"]
    assert not sweep.fleet.argvs_matching("launch")


@pytest.mark.parametrize("mode", ["decks", "commands"])
def test_retry_errored_is_refused_on_list_requests(tmp_path, monkeypatch, capsys, mode):
    write_stub_engine(tmp_path)
    install_fake_batch(monkeypatch, _DeckFleet({"state": "done"}))
    request = (
        batch_deck_request(tmp_path)
        if mode == "decks"
        else {"backend": "batch", "commands": [{"id": "u", "argv": ["echo", "ok"]}]}
    )
    path = write_request(tmp_path, request)
    argv = [
        "sim",
        str(path),
        "--resume",
        "--retry-errored",
        "-o",
        str(tmp_path / "out"),
        "--format",
        "json",
    ]
    assert main(argv) == 1
    assert (
        "--retry-errored only applies to corner requests"
        in json.loads(capsys.readouterr().err)["error"]["message"]
    )
