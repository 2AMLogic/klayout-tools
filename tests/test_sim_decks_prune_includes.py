"""``options.prune_staged_includes`` for deck-list requests (issue #11730):
a unit tree that keeps no staged ``.include``/``.lib``/``pre_osdi`` copies.

The stub engine of ``tests/test_sim_decks.py`` stands in for ngspice; the
closure the deck names is staged by the real planner, so what is pruned is
exactly what ``include_sha256`` lists. One real-ngspice test proves the
engine really read the staged copies before they went away.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from helpers.tool_probes import requires_ngspice
from klayout_tools import sim, sim_decks_unit_files
from klayout_tools.sim import SimError
from test_sim_decks import write_stub_engine

OPTION = "prune_staged_includes"

_LIB = ".lib tt\n.endl tt\n"
_OSDI = b"\x7fELF" + bytes(range(256)) * 4

#: The staged closure, by unit-relative name: what ``include_sha256`` lists.
_STAGED = ["lib/a.osdi", "lib/m.lib", "models/sub/x.inc"]

#: What every pruned unit still holds, whatever its status.
_KEPT = ["deck.spice", "lib/extra.spice", "stderr.bin", "stdout.bin", "unit.json"]

_PASS = "* stub-output: lib/out.raw 300\n* stub-output: out/measure.raw 100\n"


def _campaign(tmp_path: Path, *, body: str = _PASS, **deck_fields) -> dict:
    """A two-unit campaign sharing one library, one compiled model and one
    nested include; each unit also stages an input and declares outputs
    beside them, so the prune must tell copies from evidence."""
    write_stub_engine(tmp_path)
    (tmp_path / "lib").mkdir(exist_ok=True)
    (tmp_path / "lib" / "m.lib").write_text(_LIB, encoding="utf-8")
    (tmp_path / "lib" / "a.osdi").write_bytes(_OSDI)
    (tmp_path / "models" / "sub").mkdir(parents=True, exist_ok=True)
    (tmp_path / "models" / "sub" / "x.inc").write_text("* nested\n", encoding="utf-8")
    (tmp_path / "extra.spice").write_text("* extra input\n", encoding="utf-8")
    (tmp_path / "deck.spice").write_text(
        "* caller-composed deck\n"
        f"{body}"
        '.lib "lib/m.lib" tt\n'
        ".include models/sub/x.inc\n"
        ".control\n"
        "pre_osdi lib/a.osdi\n"
        ".endc\n",
        encoding="utf-8",
    )
    unit = {
        "id": "u1",
        "deck": "deck.spice",
        "inputs": [{"path": "extra.spice", "name": "lib/extra.spice"}],
        "outputs": ["lib/out.raw", "out/measure.raw"],
    }
    unit.update(deck_fields)
    return {
        "backend": "local",
        "engine": "ngspice",
        "options": {"ngspice_binary": str(tmp_path / "stub-ngspice")},
        "decks": [unit, {**unit, "id": "u2"}],
    }


def _pruned(tmp_path: Path, **kwargs) -> dict:
    request = _campaign(tmp_path, **kwargs)
    request["options"][OPTION] = True
    return request


def _sources(root: Path, names) -> dict[str, bytes]:
    """The caller's files, by path relative to ``root``, as they are now."""
    return {name: (root / name).read_bytes() for name in names}


_CAMPAIGN_SOURCES = (
    "deck.spice",
    "extra.spice",
    "lib/m.lib",
    "lib/a.osdi",
    "models/sub/x.inc",
)


def _tree(outdir: Path) -> set[str]:
    return {
        str(path.relative_to(outdir)) for path in outdir.rglob("*") if path.is_file()
    }


def _run(tmp_path: Path, request: dict, outdir: str = "out", **kwargs) -> dict:
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return sim.run_sim(
        str(path),
        backend=request.get("backend", "local"),
        artifacts_dir=str(tmp_path / outdir),
        **kwargs,
    )


def _digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


# --------------------------------------------------------------------------- #
# The acceptance criteria
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("body", "fields", "status"),
    [
        (_PASS, {}, "pass"),
        ("* stub-exit: 3\n", {}, "error"),
        ("* stub-sleep: 30\n", {"timeout_s": 0.5}, "timeout"),
    ],
    ids=["pass", "error", "timeout"],
)
def test_no_staged_copy_survives_on_any_status(tmp_path, body, fields, status):
    request = _pruned(tmp_path, body=body, **fields)
    before = _sources(tmp_path, _CAMPAIGN_SOURCES)
    report = _run(tmp_path, request)
    tree = _tree(tmp_path / "out")
    for unit in report["units"]:
        assert unit["status"] == status
        assert sorted(unit["include_sha256"]) == _STAGED
        for name in unit["include_sha256"]:
            assert f"{unit['id']}/{name}" not in tree
        for name in _KEPT:
            assert f"{unit['id']}/{name}" in tree
    # A directory the prune emptied goes too; one still holding a file stays.
    assert not (tmp_path / "out" / "u1" / "models").exists()
    assert (tmp_path / "out" / "u1" / "lib").is_dir()
    assert _sources(tmp_path, _CAMPAIGN_SOURCES) == before


def test_streams_outputs_and_deck_survive_a_pass(tmp_path):
    report = _run(tmp_path, _pruned(tmp_path))
    outdir = tmp_path / "out"
    for unit in report["units"]:
        assert unit["outputs"] == ["lib/out.raw", "out/measure.raw"]
        assert unit["missing_outputs"] == []
        assert (outdir / unit["stdout"]).read_bytes() == b"ngspice-46 stub banner\n"
        assert (outdir / unit["stderr"]).read_bytes() == b""
        raw = (outdir / unit["id"] / "lib" / "out.raw").read_bytes()
        assert raw == (bytes(range(256)) * 2)[:300]
        deck = (outdir / unit["id"] / "deck.spice").read_bytes()
        assert deck == (tmp_path / "deck.spice").read_bytes()
        assert unit["deck_sha256"] == _digest(deck)
        record = json.loads((outdir / unit["id"] / "unit.json").read_text())
        assert record["result"]["status"] == "pass"
        assert record["key"]["includes"] == unit["include_sha256"]


def test_hashes_are_those_of_the_source_files(tmp_path):
    report = _run(tmp_path, _pruned(tmp_path))
    unit = report["units"][0]
    sources = _sources(tmp_path, _CAMPAIGN_SOURCES)
    assert unit["include_sha256"] == {name: _digest(sources[name]) for name in _STAGED}
    assert unit["input_sha256"] == {"lib/extra.spice": _digest(sources["extra.spice"])}


def test_report_is_unchanged_by_the_option(tmp_path):
    request = _campaign(tmp_path)
    plain = _run(tmp_path, request, outdir="out-plain")["units"]
    request["options"][OPTION] = True
    pruned = _run(tmp_path, request, outdir="out-pruned")["units"]
    for before, after in zip(plain, pruned, strict=True):
        assert after | {"duration_s": 0} == before | {"duration_s": 0}
    copies = {f"{unit}/{name}" for unit in ("u1", "u2") for name in _STAGED}
    assert copies <= _tree(tmp_path / "out-plain")
    assert not copies & _tree(tmp_path / "out-pruned")


def test_inputs_and_outputs_beside_the_closure_are_never_removed(tmp_path):
    """``lib/`` holds a closure copy, the one input and the one output."""
    report = _run(tmp_path, _pruned(tmp_path))
    assert report["units"][0]["outputs"] == ["lib/out.raw", "out/measure.raw"]
    assert {n for n in _tree(tmp_path / "out") if n.startswith("u1/lib/")} == {
        "u1/lib/extra.spice",
        "u1/lib/out.raw",
    }


def test_a_missing_output_beside_the_closure_stays_reported(tmp_path):
    """The output's empty parent directory is not evidence and may go; the
    report still names the output missing, and the input beside it stays."""
    request = _pruned(tmp_path, outputs=["lib/out.raw"], body="* writes nothing\n")
    unit = _run(tmp_path, request)["units"][0]
    assert unit["status"] == "pass"
    assert unit["outputs"] == [] and unit["missing_outputs"] == ["lib/out.raw"]
    assert [n for n in _tree(tmp_path / "out") if n.startswith("u1/lib/")] == [
        "u1/lib/extra.spice"
    ]


def test_local_parallel_prunes_every_unit(tmp_path):
    request = _pruned(tmp_path)
    request["backend"] = "local-parallel"
    request["options"]["max_workers"] = 2
    report = _run(tmp_path, request)
    assert report["passed"] == 2
    assert not {f"{u}/{n}" for u in ("u1", "u2") for n in _STAGED} & _tree(
        tmp_path / "out"
    )


def test_nothing_outside_the_unit_directories_is_touched(tmp_path):
    outdir = tmp_path / "out"
    (outdir / "other" / "lib").mkdir(parents=True)
    (outdir / "keep.txt").write_text("not a unit\n", encoding="utf-8")
    (outdir / "other" / "lib" / "m.lib").write_text("* someone else's\n")
    request = _pruned(tmp_path)
    before = _sources(tmp_path, _CAMPAIGN_SOURCES)
    mtimes = {n: (tmp_path / n).stat().st_mtime_ns for n in before}
    _run(tmp_path, request)
    assert _sources(tmp_path, _CAMPAIGN_SOURCES) == before
    assert {n: (tmp_path / n).stat().st_mtime_ns for n in before} == mtimes
    assert (outdir / "keep.txt").read_text() == "not a unit\n"
    assert (outdir / "other" / "lib" / "m.lib").read_text() == "* someone else's\n"
    assert {path.name for path in outdir.iterdir()} == {"u1", "u2", "other", "keep.txt"}


def test_resume_skips_a_pruned_unit_and_reruns_a_changed_closure(tmp_path):
    request = _pruned(tmp_path)
    first = _run(tmp_path, request, resume=True)
    assert [unit["resumed"] for unit in first["units"]] == [False, False]
    tree = _tree(tmp_path / "out")
    stamp = (tmp_path / "out" / "u1" / "stdout.bin").stat().st_mtime_ns
    second = _run(tmp_path, request, resume=True)
    assert [unit["resumed"] for unit in second["units"]] == [True, True]
    assert second["environment"]["resume"] == {
        "resumed_units": 2,
        "resumed_ids": ["u1", "u2"],
    }
    assert _tree(tmp_path / "out") == tree  # a skipped unit is left untouched
    assert (tmp_path / "out" / "u1" / "stdout.bin").stat().st_mtime_ns == stamp
    # The key is computed from the source tree, not from the pruned copies.
    (tmp_path / "models" / "sub" / "x.inc").write_text("* edited\n", encoding="utf-8")
    third = _run(tmp_path, request, resume=True)
    assert [unit["resumed"] for unit in third["units"]] == [False, False]
    assert (tmp_path / "out" / "u1" / "stdout.bin").stat().st_mtime_ns != stamp
    assert not {"u1/lib/m.lib", "u1/models/sub/x.inc"} & _tree(tmp_path / "out")


# --------------------------------------------------------------------------- #
# Without the option
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("value", [False, None], ids=["false", "unset"])
def test_without_the_option_the_copies_stay(tmp_path, value):
    request = _campaign(tmp_path)
    if value is not None:
        request["options"][OPTION] = value
    _run(tmp_path, request)
    for unit in ("u1", "u2"):
        for name in _STAGED:
            assert (tmp_path / "out" / unit / name).read_bytes() == (
                tmp_path / name
            ).read_bytes()


# --------------------------------------------------------------------------- #
# Refusals, before anything runs or is uploaded
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("value", [None, "false", "true", 1, 0, [], {}])
def test_option_must_be_a_boolean(tmp_path, value):
    request = _campaign(tmp_path)
    request["options"][OPTION] = value
    with pytest.raises(
        SimError, match="options.prune_staged_includes must be a boolean"
    ):
        _run(tmp_path, request)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("backend", ["remote", "batch"])
@pytest.mark.parametrize("dry_run", [False, True], ids=["run", "dry-run"])
def test_off_host_backends_refuse_the_option(tmp_path, backend, dry_run):
    request = _pruned(tmp_path)
    request["backend"] = backend
    with pytest.raises(SimError, match="supported on the 'local' and 'local-parallel'"):
        _run(tmp_path, request, dry_run=dry_run)
    assert not (tmp_path / "out").exists()


def test_every_off_host_submit_funnel_refuses_before_staging(tmp_path):
    """Nothing is patched: a reached transport would fail for its own
    reasons, so the named refusal is what proves it was never reached."""
    from klayout_tools import sim_decks as sd

    for backend in ("remote", "batch"):
        request = _pruned(tmp_path)
        request["backend"] = backend
        with pytest.raises(SimError, match="options.prune_staged_includes"):
            sd.stage_deck_job(request, request_dir=str(tmp_path))
        with pytest.raises(SimError, match="options.prune_staged_includes"):
            sd.plan_deck_units(
                request, request_dir=str(tmp_path), allow_worker_form=False
            )


def test_option_is_not_shipped_to_a_worker(tmp_path):
    from klayout_tools import sim_decks_staging

    assert OPTION not in sim_decks_staging.WORKER_OPTION_KEYS


# --------------------------------------------------------------------------- #
# The prune itself
# --------------------------------------------------------------------------- #


def test_engine_removing_a_copy_is_success_and_a_directory_is_reported(
    tmp_path, monkeypatch
):
    """What the engine leaves behind decides: a copy it already deleted is
    gone; a path that is a directory now holds engine content and is never
    removed blindly -- it is named on a warning the completion record and
    the report share, and the status stays the engine's."""
    from klayout_tools import sim_decks as sd

    request = _pruned(tmp_path, body="* stub-exit: 3\n")
    request["decks"] = request["decks"][:1]
    real_spawn = sd.spawn_engine_process

    def engine(argv, **kwargs):
        unit_dir = tmp_path / "out" / "u1"
        (unit_dir / "lib" / "a.osdi").unlink()
        (unit_dir / "models" / "sub" / "x.inc").unlink()
        os.rmdir(unit_dir / "models" / "sub")
        os.rmdir(unit_dir / "models")
        (unit_dir / "lib" / "m.lib").unlink()
        (unit_dir / "lib" / "m.lib").mkdir()
        (unit_dir / "lib" / "m.lib" / "engine.txt").write_text("evidence\n")
        return real_spawn(argv, **kwargs)

    monkeypatch.setattr(sd, "spawn_engine_process", engine)
    unit = _run(tmp_path, request)["units"][0]
    assert unit["status"] == "error"
    codes = [d["code"] for d in unit["diagnostics"]]
    assert "engine_exit" in codes
    warnings = [
        d for d in unit["diagnostics"] if d["code"] == "staged_include_prune_failed"
    ]
    assert len(warnings) == 1
    assert warnings[0]["severity"] == "warning"
    assert "lib/m.lib" in warnings[0]["message"]
    assert "lib/a.osdi" not in warnings[0]["message"]
    assert (tmp_path / "out" / "u1" / "lib" / "m.lib" / "engine.txt").read_text() == (
        "evidence\n"
    )
    assert not (tmp_path / "out" / "u1" / "models").exists()
    record = json.loads((tmp_path / "out" / "u1" / "unit.json").read_text())
    assert record["result"]["diagnostics"] == unit["diagnostics"]


def test_prune_removes_only_a_symlink_never_its_target(tmp_path):
    target = tmp_path / "caller.lib"
    target.write_text(_LIB, encoding="utf-8")
    unit_dir = tmp_path / "u1"
    unit_dir.mkdir()
    (unit_dir / "m.lib").symlink_to(target)
    diagnostics: list = []
    sim_decks_unit_files.prune_staged_includes(
        {"includes": [{"name": "m.lib"}]},
        unit_dir=str(unit_dir),
        diagnostics=diagnostics,
    )
    assert not (unit_dir / "m.lib").is_symlink()
    assert target.read_text() == _LIB
    assert diagnostics == []


# --------------------------------------------------------------------------- #
# The real engine
# --------------------------------------------------------------------------- #


@requires_ngspice(min_major=47)
def test_real_ngspice_reads_the_staged_copies_then_they_are_gone(tmp_path):
    """The issue's own deck: ``.lib "lib/m.lib" tt`` plus ``pre_osdi``. The
    library's 1k load halves the divider (``v(out) = 0.5``) and the model
    file is refused as too short, so ngspice demonstrably opened both
    staged copies before the prune removed them; it still exits 0."""
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "m.lib").write_text(".lib tt\nR2 out 0 1000\n.endl tt\n")
    (tmp_path / "lib" / "a.osdi").write_bytes(_OSDI)
    (tmp_path / "deck.spice").write_text(
        "* divider\nVdd power 0 DC 1\nR1 power out 1k\n"
        '.lib "lib/m.lib" tt\n'
        ".control\nop\nprint v(out) > out.txt\npre_osdi lib/a.osdi\n.endc\n.end\n",
        encoding="utf-8",
    )
    names = ("deck.spice", "lib/m.lib", "lib/a.osdi")
    before = _sources(tmp_path, names)
    request = {
        "backend": "local",
        "options": {OPTION: True},
        "decks": [{"id": "u1", "deck": "deck.spice", "outputs": ["out.txt"]}],
    }
    unit = _run(tmp_path, request)["units"][0]
    assert unit["status"] == "pass"
    assert "5.000000e-01" in (tmp_path / "out" / "u1" / "out.txt").read_text()
    assert "a.osdi" in (tmp_path / "out" / "u1" / "stderr.bin").read_text()
    assert sorted(unit["include_sha256"]) == ["lib/a.osdi", "lib/m.lib"]
    assert not (tmp_path / "out" / "u1" / "lib").exists()
    for name in ("deck.spice", "out.txt", "stdout.bin", "stderr.bin", "unit.json"):
        assert (tmp_path / "out" / "u1" / name).is_file()
    assert _sources(tmp_path, names) == before
