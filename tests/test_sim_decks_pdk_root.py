"""A deck-list run pins ``$PDK_ROOT`` to the install ``models.pdk`` names
(issue #11826), as a corner request does.

Two stores hold one model library each, told apart by the value in it. The
stub engine prints the ``PDK_ROOT`` it was handed and the contents of every
file its (klt-expanded) deck names, so klt's own expansion and the engine's
environment are both visible without ngspice.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from helpers.tool_probes import requires_ngspice
from klayout_tools import pdk, sim, sim_decks_engine
from klayout_tools import sim_decks as sd
from test_sim_decks import write_request

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_LIB = "sky130A/libs.tech/ngspice/sky130.lib.spice"
_TARGET = f"$PDK_ROOT/{_LIB}"

_STUB_ENGINE = """#!/usr/bin/env python3
import os
import sys

if sys.argv[1:] == ["--version"]:
    print("ngspice-46 stub banner")
    sys.exit(0)
print("engine-root", os.environ.get("PDK_ROOT"))
for line in open(sys.argv[2], encoding="utf-8"):
    words = line.split()
    if words[:1] in ([".lib"], [".include"]):
        with open(words[1].strip('"'), encoding="utf-8") as handle:
            print(handle.read())
"""


def _store(root: Path, value: int) -> Path:
    make_install(root, "sky130A")
    _write_lib(root, value)
    return root


def _write_lib(store: Path, value: int) -> None:
    (store / _LIB).write_text(f".lib tt\n.param vb={value}\n.endl\n", encoding="utf-8")


def _request(tmp_path: Path, deck: str, *, models=None, ids=("a",), **options) -> dict:
    (tmp_path / "d.spice").write_text(deck, encoding="utf-8")
    request: dict = {"decks": [{"id": unit, "deck": "d.spice"} for unit in ids]}
    if models is not None:
        request["models"] = models
    if options:
        request["options"] = options
    return request


def _stub_request(tmp_path: Path, deck: str, **kwargs) -> dict:
    engine = tmp_path / "stub-ngspice"
    engine.write_text(_STUB_ENGINE, encoding="utf-8")
    engine.chmod(0o755)
    return _request(tmp_path, deck, ngspice_binary=str(engine), **kwargs)


def _run(tmp_path: Path, request: dict, backend: str = "local", **kwargs) -> dict:
    path = write_request(tmp_path, request)
    return sim.run_sim(
        str(path), backend=backend, artifacts_dir=str(tmp_path / "out"), **kwargs
    )


def _stdout(tmp_path: Path, unit: str = "a") -> str:
    return (tmp_path / "out" / unit / "stdout.bin").read_text(encoding="utf-8")


_LOADS_LIB = f'* deck\n.lib "{_TARGET}" tt\n'
_NO_PDK_FILE = "* deck that needs no PDK file\n"


@pytest.fixture
def store(tmp_path) -> Path:
    return _store(tmp_path / "store", 1)


@pytest.mark.parametrize("backend", ["local", "local-parallel"])
@pytest.mark.parametrize("environment", [None, "other"])
def test_models_pdk_root_is_what_the_run_sees(
    tmp_path, store, monkeypatch, backend, environment
):
    """Unset, or naming another store: ``models.pdk_root`` wins both in the
    directive klt rewrites and in the engine's environment."""
    if environment is not None:
        other = _store(tmp_path / environment, 2)
        monkeypatch.setenv("PDK_ROOT", str(other))
    before = dict(os.environ)
    request = _stub_request(
        tmp_path,
        _LOADS_LIB,
        models={"pdk": "sky130A", "pdk_root": str(store)},
        ids=("a", "b"),
    )

    report = _run(tmp_path, request, backend)

    assert report["status"] == "pass", report
    for unit in ("a", "b"):
        assert f"engine-root {store}\n" in _stdout(tmp_path, unit)
        assert "vb=1" in _stdout(tmp_path, unit)
    assert dict(os.environ) == before


def test_a_discovered_install_is_pinned_without_pdk_root(tmp_path, store, monkeypatch):
    monkeypatch.setattr(pdk, "STORE_DIRS", [str(store)])
    request = _stub_request(tmp_path, _LOADS_LIB, models={"pdk": "sky130A"})

    report = _run(tmp_path, request)

    assert report["status"] == "pass", report
    assert f"engine-root {store}\n" in _stdout(tmp_path)
    assert "vb=1" in _stdout(tmp_path)


def test_discovery_goes_past_a_pdk_root_without_the_variant(
    tmp_path, store, monkeypatch
):
    """As for a corner request: ``$PDK_ROOT`` is only the first place searched."""
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "no-pdk-here"))
    monkeypatch.setattr(pdk, "STORE_DIRS", [str(store)])
    request = _stub_request(tmp_path, _LOADS_LIB, models={"pdk": "sky130A"})

    report = _run(tmp_path, request)

    assert report["status"] == "pass", report
    assert f"engine-root {store}\n" in _stdout(tmp_path)


def test_staged_includes_are_expanded_with_the_same_root(tmp_path, store):
    (tmp_path / "local.inc").write_text(f'.lib "{_TARGET}" tt\n', encoding="utf-8")
    request = _stub_request(
        tmp_path,
        "* deck\n.include local.inc\n",
        models={"pdk": "sky130A", "pdk_root": str(store)},
    )

    report = _run(tmp_path, request)

    assert report["status"] == "pass", report
    staged = (tmp_path / "out" / "a" / "local.inc").read_text(encoding="utf-8")
    assert staged == f'.lib "{store}/{_LIB}" tt\n'


@pytest.mark.parametrize(
    "models",
    [
        None,
        {"pdk_root": "{store}"},
        {"pdk": "sky130A", "pdk_root": "{store}/absent"},
        {"pdk": "gf180mcuD", "pdk_root": "{store}"},
    ],
    ids=["no-models", "no-models-pdk", "no-such-root", "no-such-variant"],
)
@pytest.mark.parametrize("environment", [None, "kept"])
def test_the_environment_is_left_alone_otherwise(
    tmp_path, store, monkeypatch, models, environment
):
    if environment is not None:
        monkeypatch.setenv("PDK_ROOT", environment)
    if models is not None:
        models = {key: value.format(store=store) for key, value in models.items()}
    request = _stub_request(tmp_path, _NO_PDK_FILE, models=models)

    report = _run(tmp_path, request)

    assert report["status"] == "pass", report
    assert f"engine-root {environment}\n" in _stdout(tmp_path)


def test_resume_hashes_the_library_under_the_pinned_root(tmp_path, store):
    request = _stub_request(
        tmp_path, _LOADS_LIB, models={"pdk": "sky130A", "pdk_root": str(store)}
    )

    def resumed() -> bool:
        report = _run(tmp_path, request, resume=True)
        assert report["status"] == "pass", report
        return report["units"][0]["resumed"]

    assert resumed() is False
    assert resumed() is True
    _write_lib(store, 3)
    assert resumed() is False
    assert "vb=3" in _stdout(tmp_path)
    assert resumed() is True


def test_an_off_host_worker_pins_from_its_own_request(tmp_path, store):
    """The submitting host resolves nothing; the worker, running the staged
    request, does."""
    request = _stub_request(
        tmp_path, _LOADS_LIB, models={"pdk": "sky130A", "pdk_root": str(store)}
    )
    files, worker_request = sd.stage_deck_job(request, request_dir=str(tmp_path))
    job = tmp_path / "job"
    job.mkdir()
    for item in files:
        shutil.copyfile(item.local_path, job / item.staged_name)

    report = sd.run_deck_request(
        worker_request, request_dir=str(job), backend="local-parallel"
    )

    assert report["status"] == "pass", report
    stdout = (job / ".klt" / "sim" / "a" / "stdout.bin").read_text(encoding="utf-8")
    assert f"engine-root {store}\n" in stdout


@pytest.mark.skipif(os.name != "posix", reason="POSIX engine supervisor")
def test_the_posix_supervisor_hands_its_engine_the_environment(tmp_path):
    with open(tmp_path / "out", "wb") as out, open(tmp_path / "err", "wb") as err:
        process = sim_decks_engine._spawn_supervised(
            ["/bin/sh", "-c", 'printf %s "$PDK_ROOT"'],
            cwd=str(tmp_path),
            stdout=out,
            stderr=err,
            env={**os.environ, "PDK_ROOT": "/pinned"},
        )
        assert process.wait(timeout=30) == 0
    assert (tmp_path / "out").read_bytes() == b"/pinned"


@requires_ngspice(min_major=47)
@pytest.mark.parametrize("environment", [None, "other"])
def test_ngspice_and_klt_see_one_root(tmp_path, store, monkeypatch, environment):
    """``.lib`` is expanded by klt; the ``.control`` block is not rewritten,
    so ngspice reads ``$PDK_ROOT`` there from its environment."""
    if environment is not None:
        monkeypatch.setenv("PDK_ROOT", str(_store(tmp_path / environment, 2)))
    (store / "report.cmd").write_text("echo sourced-from-store\n", encoding="utf-8")
    deck = (
        "* real engine\n"
        f'.lib "{_TARGET}" tt\n'
        "v1 a 0 {vb}\n"
        "r1 a 0 1k\n"
        ".control\n"
        "op\n"
        "print v(a)\n"
        "echo control-root=$PDK_ROOT\n"
        "source $PDK_ROOT/report.cmd\n"
        ".endc\n"
        ".end\n"
    )
    request = _request(
        tmp_path, deck, models={"pdk": "sky130A", "pdk_root": str(store)}
    )

    report = _run(tmp_path, request)

    assert report["status"] == "pass", report
    stdout = _stdout(tmp_path)
    assert "v(a) = 1.000000e+00" in stdout
    assert f"control-root={store}" in stdout
    assert "sourced-from-store" in stdout
