"""Deck identity, source reads and path redaction through both replay commands."""

import importlib.util
import json
import os
import py_compile
import subprocess
import sys
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.decks.user_deck import DeckPin
from klayout_tools.extract import ExtractError, run_extract
from klayout_tools.lvs import run_lvs
from test_user_deck import _checkout, _finfet_inputs


def _run(verb, inputs, deck, directory):
    layout, _, reference = inputs
    if verb == "extract":
        return run_extract(
            layout, None, deck_file=str(deck), output=str(directory / "out.sp")
        )
    request = {
        "layout": {"file": layout, "top": "INV"},
        "reference": {"netlist": reference},
    }
    return run_lvs(json.dumps(request), deck_file=str(deck))


@pytest.mark.parametrize("verb", ["extract", "lvs"])
def test_symlink_replays_resolved_source_under_its_logical_name(tmp_path, capsys, verb):
    _checkout(tmp_path)
    inputs = _finfet_inputs(tmp_path)
    link = tmp_path / "current.py"
    link.symlink_to(Path(inputs[1]).name)
    report = _run(verb, inputs, link, tmp_path)
    assert report["deck_file"] == {"path": "invfin.py", "scope": "repo"}
    assert report["provenance"]["deck"]["name"] == "current"
    saved = tmp_path / "report.json"
    saved.write_text(json.dumps(report))
    assert main([verb, "--check", str(saved), "--rerun", "--format", "json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["drift"] == []
    assert result["fresh"]["provenance"]["deck"] == report["provenance"]["deck"]


@pytest.mark.parametrize("verb", ["extract", "lvs"])
def test_a_deck_named_refusal_runs_and_replays(tmp_path, capsys, verb):
    """``refusal`` names no ``klayout_tools.decks`` module, so a deck file may
    take it: shared diagnostics stay outside the package that reserves stems
    (PR #11481)."""
    _checkout(tmp_path)
    inputs = _finfet_inputs(tmp_path)
    deck = Path(inputs[1]).rename(tmp_path / "refusal.py")
    report = _run(verb, inputs, deck, tmp_path)
    assert report["provenance"]["deck"]["name"] == "refusal"
    saved = tmp_path / "report.json"
    saved.write_text(json.dumps(report))
    assert main([verb, "--check", str(saved), "--rerun", "--format", "json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "match"
    assert result["drift"] == []


@pytest.mark.parametrize("verb", ["extract", "lvs"])
def test_symlink_to_external_source_keeps_path_redacted(tmp_path, verb):
    checkout = tmp_path / "repo"
    checkout.mkdir()
    _checkout(checkout)
    inputs = _finfet_inputs(checkout)
    outside = tmp_path / "private.py"
    Path(inputs[1]).rename(outside)
    link = checkout / "current.py"
    link.symlink_to(outside)
    report = _run(verb, inputs, link, checkout)
    assert report["deck_file"] == {"path": None, "scope": "external"}
    assert report["provenance"]["deck"]["name"] == "current"


# Loaded at interpreter startup so the CLI and forked or spawned LVS workers
# all observe their own file opens. The environment and hook are subprocess-local.
_AUDIT_HOOK = """
import os, sys

keys = ("TEST_SOURCE", "TEST_PYC", "TEST_OPENS")
source, cache, log = (os.environ[key] for key in keys)
def record(event, args):
    if event == "open" and args[0] in (source, cache):
        with open(log, "a") as stream:
            print(os.getpid(), args[0], sep="\\t", file=stream)
sys.addaudithook(record)
"""


@pytest.mark.parametrize("verb", ["extract", "lvs"])
def test_replay_opens_the_source_once_in_the_executor(tmp_path, verb):
    _checkout(tmp_path)
    inputs = _finfet_inputs(tmp_path)
    source = inputs[1]
    cache = importlib.util.cache_from_source(source)
    py_compile.compile(source, doraise=True)
    saved = tmp_path / "report.json"
    saved.write_text(json.dumps(_run(verb, inputs, source, tmp_path)))
    log = tmp_path / "opens.txt"
    hook_dir = tmp_path / "audit"
    hook_dir.mkdir()
    (hook_dir / "sitecustomize.py").write_text(_AUDIT_HOOK)
    env = dict(os.environ, TEST_SOURCE=source, TEST_PYC=cache, TEST_OPENS=str(log))
    env["PYTHONPATH"] = os.pathsep.join([str(hook_dir), env.get("PYTHONPATH", "")])
    command = [
        sys.executable,
        "-m",
        "klayout_tools.cli",
        verb,
        "--check",
        str(saved),
        "--rerun",
        "--format",
        "json",
    ]
    with subprocess.Popen(
        command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    ) as proc:
        stdout, stderr = proc.communicate(timeout=60)
    assert proc.returncode == 0, stderr
    assert json.loads(stdout)["status"] == "match"
    (opened,) = log.read_text().splitlines()
    pid, path = opened.split("\t")
    assert path == source
    assert (int(pid) == proc.pid) == (verb == "extract")


@pytest.mark.parametrize("engine", ["klayout", "klayout-runset"])
def test_python_module_pin_cannot_be_ignored_by_another_deck(tmp_path, engine):
    kwargs = {"engine": engine, "_deck_pin": DeckPin("current", "sha256:" + "0" * 64)}
    if engine == "klayout-runset":
        runset = tmp_path / "process.lvs"
        runset.touch()
        kwargs["deck_file"] = str(runset)
    with pytest.raises(ExtractError, match="deck module replay pin"):
        run_extract(str(tmp_path / "layout.gds"), None, **kwargs)
