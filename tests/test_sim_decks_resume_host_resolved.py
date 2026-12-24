"""A local ``--resume`` of a deck list re-runs a unit whose deck loads a
host-resolved file that changed (issue #10656).

``tests/test_sim_decks.py``'s resume class covers the staged closure: the
deck, its declared inputs and the includes klt copies into the unit
directory. These cover what that leaves out. An ``.include``/``.lib`` target
under ``models.pdk_root`` or spelled through ``$PDK_ROOT`` is never staged --
the engine reads it in place on the executing host -- so until #10656 no key
covered what it held.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from klayout_tools import sim_deck_expand as sde
from klayout_tools import sim_decks as sd
from klayout_tools import sim_decks_record
from test_sim_decks import _resume, deck_request, run_local

_LIB_BODY = ".lib tt\n.rparam r2 {}\n.endl tt\n"
_DIRECTIVES = {
    "lib": (".lib {target} tt\n", "x.lib"),
    "include": (".include {target}\n", "x.inc"),
}
_KEY_FIELDS = {
    "engine",
    "deck",
    "deck_sha256",
    "inputs",
    "includes",
    "outputs",
    "timeout_s",
}


def _campaign(
    tmp_path: Path, monkeypatch, spelling: str, directive: str
) -> tuple[dict, Path]:
    """A two-unit request. ``reader`` loads a file under ``models.pdk_root``
    through ``directive`` and copies it into its declared output; ``control``
    defines its parameter inline."""
    line, name = _DIRECTIVES[directive]
    pdk = tmp_path / "pdk"
    pdk.mkdir()
    file = pdk / name
    file.write_text(_LIB_BODY.format("1k"), encoding="utf-8")
    if spelling == "pdk_root":
        monkeypatch.delenv("PDK_ROOT", raising=False)
        target = str(file)
    else:
        monkeypatch.setenv("PDK_ROOT", str(pdk))
        target = f"$PDK_ROOT/{name}"
    (tmp_path / "reader.spice").write_text(
        f"* reader deck\n{line.format(target=target)}"
        f"* stub-copy-input: {file} out/got.txt\n",
        encoding="utf-8",
    )
    (tmp_path / "control.spice").write_text(
        f"* control deck\n{_LIB_BODY.format('1k')}* stub-output: out/measure.raw 300\n",
        encoding="utf-8",
    )
    request = deck_request(
        tmp_path,
        models={"pdk_root": str(pdk)},
        options={"ngspice_binary": str(tmp_path / "stub-ngspice")},
        decks=[
            {"id": "reader", "deck": "reader.spice", "outputs": ["out/got.txt"]},
            {"id": "control", "deck": "control.spice", "outputs": ["out/measure.raw"]},
        ],
    )
    return request, file


def _flags(report: dict) -> list[tuple[str, bool]]:
    return [(unit["id"], unit["resumed"]) for unit in report["units"]]


def _read(outdir: Path) -> str:
    return (outdir / "reader" / "out" / "got.txt").read_text(encoding="utf-8")


@pytest.mark.parametrize("backend", ["local", "local-parallel"])
@pytest.mark.parametrize("spelling", ["pdk_root", "pdk_root_env"])
@pytest.mark.parametrize("directive", sorted(_DIRECTIVES))
def test_changed_pdk_file_reruns_only_the_unit_that_loads_it(
    tmp_path, monkeypatch, backend, spelling, directive
):
    request, file = _campaign(tmp_path, monkeypatch, spelling, directive)
    request["backend"] = backend
    workers = {"max_workers": 2} if backend == "local-parallel" else {}

    def resume() -> list[tuple[str, bool]]:
        return _flags(_resume(tmp_path, request, backend=backend, **workers))

    assert resume() == [("reader", False), ("control", False)]
    assert resume() == [("reader", True), ("control", True)]
    file.write_text(_LIB_BODY.format("3k"), encoding="utf-8")  # same length
    assert resume() == [("reader", False), ("control", True)]
    assert _read(tmp_path / "out") == file.read_text(encoding="utf-8")
    run_local(tmp_path, request, outdir="fresh")
    assert _read(tmp_path / "out") == _read(tmp_path / "fresh")
    assert resume() == [("reader", True), ("control", True)]


def test_record_predating_the_field_reruns_the_unit_once(tmp_path, monkeypatch):
    request, _ = _campaign(tmp_path, monkeypatch, "pdk_root", "lib")
    _resume(tmp_path, request)
    for unit_id in ("reader", "control"):
        record = tmp_path / "out" / unit_id / "unit.json"
        data = json.loads(record.read_text(encoding="utf-8"))
        data["key"].pop("host_resolved", None)
        record.write_text(json.dumps(data), encoding="utf-8")
    assert _flags(_resume(tmp_path, request)) == [("reader", False), ("control", True)]
    assert _flags(_resume(tmp_path, request)) == [("reader", True), ("control", True)]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads chmod-000 files")
@pytest.mark.parametrize("backend", ["local", "local-parallel"])
def test_unreadable_pdk_file_fails_only_the_unit_that_loads_it(
    tmp_path, monkeypatch, backend
):
    request, file = _campaign(tmp_path, monkeypatch, "pdk_root", "lib")
    request["backend"] = backend
    workers = {"max_workers": 2} if backend == "local-parallel" else {}
    record = tmp_path / "out" / "reader" / "unit.json"

    def resume() -> dict:
        return _resume(tmp_path, request, backend=backend, **workers)

    file.chmod(0o000)
    try:
        for report in (run_local(tmp_path, request), resume()):
            assert [(unit["id"], unit["status"]) for unit in report["units"]] == [
                ("reader", "error"),
                ("control", "pass"),
            ]
            key = json.loads(record.read_text(encoding="utf-8"))["key"]
            assert key["host_resolved"] == [{"target": str(file), "sha256": None}]
        assert _flags(report) == [("reader", False), ("control", True)]
    finally:
        file.chmod(0o644)
    assert _flags(resume()) == [("reader", False), ("control", True)]
    assert _flags(resume()) == [("reader", True), ("control", True)]


class TestHostResolvedKey:
    def _unit(self, tmp_path: Path, body: str, pdk_root: str | None = None) -> dict:
        request = deck_request(tmp_path, decks=[{"id": "u0", "deck": "deck.spice"}])
        (tmp_path / "deck.spice").write_text(body, encoding="utf-8")
        if pdk_root is not None:
            request["models"] = {"pdk_root": pdk_root}
        return sd.plan_deck_units(request, request_dir=str(tmp_path))[0]

    def test_key_pairs_each_target_with_the_file_it_names_here(
        self, tmp_path, monkeypatch
    ):
        pdk = tmp_path / "pdk"
        pdk.mkdir()
        (pdk / "x.lib").write_text(_LIB_BODY.format("1k"), encoding="utf-8")
        monkeypatch.setenv("PDK_ROOT", str(pdk))
        unit = self._unit(
            tmp_path,
            f'* deck\n.lib "{pdk}/x.lib" tt\n.include "$PDK_ROOT/x.lib"\n',
            pdk_root=str(pdk),
        )
        digest = hashlib.sha256((pdk / "x.lib").read_bytes()).hexdigest()
        key = sim_decks_record.unit_input_key(unit, staging_root=str(tmp_path))
        assert key["host_resolved"] == [
            {"target": f"{pdk}/x.lib", "sha256": digest},
            {"target": "$PDK_ROOT/x.lib", "sha256": digest},
        ]

    def test_relative_target_under_the_pdk_root_names_its_own_directory(self, tmp_path):
        pdk = tmp_path / "pdk"
        (pdk / "decks").mkdir(parents=True)
        (pdk / "decks" / "deck.spice").write_text(
            "* deck\n.include ../models/x.inc\n", encoding="utf-8"
        )
        (pdk / "models").mkdir()
        (pdk / "models" / "x.inc").write_text("* models\n", encoding="utf-8")
        request = deck_request(
            tmp_path,
            models={"pdk_root": str(pdk)},
            decks=[{"id": "u0", "deck": "pdk/decks/deck.spice"}],
        )
        unit = sd.plan_deck_units(request, request_dir=str(tmp_path))[0]
        key = sim_decks_record.unit_input_key(unit, staging_root=str(tmp_path))
        assert key["host_resolved"] == [
            {
                "target": "../models/x.inc",
                "sha256": hashlib.sha256(b"* models\n").hexdigest(),
            }
        ]

    def test_unit_without_such_a_target_keeps_the_earlier_key_shape(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.delenv("PDK_ROOT", raising=False)
        unit = self._unit(tmp_path, "* deck\n.include extra.spice\n")
        assert unit["includes"] and unit["host_resolved"] == []
        key = sim_decks_record.unit_input_key(unit, staging_root=str(tmp_path))
        assert set(key) == _KEY_FIELDS

    def test_worker_form_unit_keeps_the_earlier_key_shape(self, tmp_path):
        (tmp_path / "u0-deck").write_text("* deck\n.lib $PDK_ROOT/x.lib tt\n")
        unit = {
            "id": "u0",
            "deck": {"staged": "u0-deck", "name": "deck.spice"},
            "inputs": [],
            "includes": [],
            "host_resolved": ["$PDK_ROOT/x.lib"],
            "outputs": [],
            "timeout_s": 30,
        }
        key = sim_decks_record.unit_input_key(unit, staging_root=str(tmp_path))
        assert set(key) == _KEY_FIELDS

    def test_lookup_that_cannot_vouch_for_the_files_leaves_the_field_out(
        self, tmp_path
    ):
        pdk = tmp_path / "pdk"
        pdk.mkdir()
        (pdk / "x.lib").write_text(_LIB_BODY.format("1k"), encoding="utf-8")
        unit = self._unit(tmp_path, f"* deck\n.lib {pdk}/x.lib tt\n", pdk_root=str(pdk))
        key = sim_decks_record.unit_input_key(
            unit, staging_root=str(tmp_path), hash_host_resolved=False
        )
        assert set(key) == _KEY_FIELDS

    def test_missing_file_hashes_to_null_until_it_exists(self, tmp_path):
        pdk = tmp_path / "pdk"
        unit = self._unit(tmp_path, f"* deck\n.lib {pdk}/x.lib tt\n", pdk_root=str(pdk))
        key = sim_decks_record.unit_input_key(unit, staging_root=str(tmp_path))
        assert key["host_resolved"] == [{"target": f"{pdk}/x.lib", "sha256": None}]
        pdk.mkdir()
        (pdk / "x.lib").write_text(_LIB_BODY.format("1k"), encoding="utf-8")
        again = sim_decks_record.unit_input_key(unit, staging_root=str(tmp_path))
        assert again["host_resolved"] == [
            {
                "target": f"{pdk}/x.lib",
                "sha256": hashlib.sha256(_LIB_BODY.format("1k").encode()).hexdigest(),
            }
        ]

    def test_unset_variable_names_no_file(self, tmp_path, monkeypatch):
        monkeypatch.delenv("PDK_ROOT", raising=False)
        unit = self._unit(tmp_path, "* deck\n.lib $PDK_ROOT/x.lib tt\n")
        assert unit["host_resolved_paths"] == [None]
        key = sim_decks_record.unit_input_key(unit, staging_root=str(tmp_path))
        assert key["host_resolved"] == [{"target": "$PDK_ROOT/x.lib", "sha256": None}]
        monkeypatch.setenv("PDK_ROOT", str(tmp_path))
        (tmp_path / "x.lib").write_text(_LIB_BODY.format("1k"), encoding="utf-8")
        replanned = self._unit(tmp_path, "* deck\n.lib $PDK_ROOT/x.lib tt\n")
        again = sim_decks_record.unit_input_key(replanned, staging_root=str(tmp_path))
        assert again["host_resolved"] == [
            {
                "target": "$PDK_ROOT/x.lib",
                "sha256": hashlib.sha256(_LIB_BODY.format("1k").encode()).hexdigest(),
            }
        ]


class TestHostTargetPath:
    def test_absolute_and_variable_spellings_name_the_engine_s_file(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdk"))
        file = str(tmp_path / "pdk" / "x.lib")
        for target in (file, "$PDK_ROOT/x.lib", "${PDK_ROOT}/x.lib"):
            assert sde.host_target_path(target, origin_dir="/elsewhere") == file

    def test_relative_target_is_taken_against_the_directive_s_directory(self, tmp_path):
        decks = str(tmp_path / "decks")
        assert sde.host_target_path("models/x.lib", origin_dir=decks) == str(
            tmp_path / "decks" / "models" / "x.lib"
        )
        assert sde.host_target_path("../pdk/x.lib", origin_dir=decks) == str(
            tmp_path / "pdk" / "x.lib"
        )

    def test_unset_variable_names_no_file(self, tmp_path, monkeypatch):
        monkeypatch.delenv("PDK_ROOT", raising=False)
        assert sde.host_target_path("$PDK_ROOT/x.lib", origin_dir=str(tmp_path)) is None
