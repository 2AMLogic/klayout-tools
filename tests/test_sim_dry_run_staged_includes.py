"""``klt sim --dry-run`` previews the netlist includes an off-host job would
ship (issue #11335).

The stager reads a deck's ``.include`` targets on the client and uploads
them under job-relative names -- including an absolute path outside
``$PDK_ROOT``, which is how another install's ``design.ngspice`` used to
ship with no pre-submit visibility. These tests pin the dry run's answer for
a corner request: ``staged_includes[]`` with the staged name, the client
source path and the source ``sha256`` (the digest the collected
``environment.netlist_closure[]`` records), and a warning for a file taken
from another PDK tree. Nothing here touches a fleet, SSH or S3: every
transport call is replaced by a failure.

The unit half and the deck-list half live in
``tests/test_sim_provenance_staged.py``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from klayout_tools import sim, sim_provenance, sim_staging
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.cli._stdout_encoding import escaped
from test_sim import _isolate_pdk_search, _make_pdk_store, _write_request

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

MODEL_LIB = "libs.tech/ngspice/sky130.lib.spice"

TRANSPORT_CALLS = ("submit_job", "launch_job", "poll_status", "collect_outputs")


@pytest.fixture
def no_fleet(monkeypatch) -> list[str]:
    """No fleet config from this host, and no transport call goes through: a
    dry run must submit and launch nothing. Returns the calls attempted."""
    for name in (sb.MAX_JOB_SECONDS_ENV, sb.PROVISION_SCRIPT_ENV, sb.BUCKET_ENV):
        monkeypatch.delenv(name, raising=False)
    calls: list[str] = []

    def refuse(call: str):
        def mocked(*args, **kwargs):
            calls.append(call)
            raise AssertionError(f"a dry run must not {call}")

        return mocked

    for call in TRANSPORT_CALLS:
        monkeypatch.setattr(sb, call, refuse(call))
    return calls


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _deck(tmp_path: Path, *includes: str) -> Path:
    """A testbench body with one ``.include`` line per target."""
    lines = [".param vdd=1.8", "Vdd vdd 0 DC {vdd}"]
    lines += [f'.include "{target}"' for target in includes]
    return _write(tmp_path / "tb.spice", "\n".join(lines) + "\n")


def _dut(tmp_path: Path) -> Path:
    return _write(tmp_path / "dut.spice", "* dut\nR1 vdd 0 1k\n")


def _pdk_file(root: Path, *relative: str, text: str = "* pdk file\n") -> Path:
    """A file inside an open_pdks-layout ``sky130A`` tree under ``root``."""
    return _write(root / "sky130A" / "libs.tech" / "ngspice" / Path(*relative), text)


def _request(tmp_path: Path, **models) -> dict:
    """A one-corner ``batch`` request whose models name the ``sky130A``
    variant, resolved on this host by the ``store`` fixture."""
    return {
        "netlist": "tb.spice",
        "analysis": {"kind": "tran", "args": "1n 1u"},
        "models": {"pdk": "sky130A", "lib": MODEL_LIB, **models},
        "backend": "batch",
        "corners": {"process": ["tt"], "params": {"vdd": [1.8]}},
        "options": {"timeout_s": 60},
        "batch": {},
    }


@pytest.fixture
def store(tmp_path, monkeypatch) -> Path:
    """The client's PDK install: the only one ``find_pdk`` searches."""
    root = _make_pdk_store(tmp_path, "pdks", stamp="open_pdks aaaa111")
    _isolate_pdk_search(monkeypatch, [root])
    return root


def _dry_run(tmp_path: Path, request: dict, backend: str = "batch") -> dict:
    path = _write_request(tmp_path, request)
    return sim.run_sim(str(path), backend=backend, dry_run=True)


def _collected_closure(tmp_path: Path, request: dict) -> list[dict]:
    """The closure entries a collected report records for the same deck."""
    job = sim_staging.stage_sim_job(
        request,
        str(tmp_path / "tb.spice"),
        request_dir=str(tmp_path),
        netlist_staged_name="netlist.cir",
        backend="batch",
    )
    return sim_provenance.closure_entries(job.netlist, None)


def _entry(name: str, source: Path) -> dict:
    return {"name": name, "source_path": str(source), "sha256": _sha256(source)}


def _foreign_warning(source: Path) -> str:
    return (
        "staged include 'design.ngspice' comes from another PDK tree, "
        f"{source}, which is neither under $PDK_ROOT nor models.pdk_root: the "
        "job ships a file the models.pdk 'sky130A' stamp does not describe"
    )


# --- corner mode: staged_includes[] ----------------------------------------- #


def test_batch_dry_run_lists_every_staged_include_with_source_and_digest(
    tmp_path, store, no_fleet
):
    """Every include the stager ships is listed before anything is submitted:
    the staged name, the client path it was read from and the digest of
    those bytes -- nested includes too, in the closure's own order."""
    design = _write(
        tmp_path / "shared" / "design.spice", '* design\n.include "cells.spice"\n'
    )
    cells = _write(tmp_path / "shared" / "cells.spice", "* cells\n")
    dut = _dut(tmp_path)
    _deck(tmp_path, str(design), "dut.spice")

    report = _dry_run(tmp_path, _request(tmp_path))

    assert report["status"] == "valid"
    assert report["staged_files"] == []
    assert report["staged_includes"] == [
        _entry("design.spice", design),
        _entry("dut.spice", dut),
        _entry("cells.spice", cells),
    ]
    assert report["warnings"] == []
    assert no_fleet == []


def test_listed_digests_equal_the_collected_netlist_closure_entries(
    tmp_path, store, no_fleet
):
    """The preview's ``sha256`` is the value the collected report records for
    the same file, position for position after the netlist itself."""
    design = _write(tmp_path / "shared" / "design.spice", "* design\n")
    _dut(tmp_path)
    _deck(tmp_path, str(design), "dut.spice")
    request = _request(tmp_path)

    report = _dry_run(tmp_path, request)

    netlist, *closure = _collected_closure(tmp_path, request)
    assert netlist["sha256"] == _sha256(tmp_path / "tb.spice")
    assert [entry["sha256"] for entry in report["staged_includes"]] == [
        entry["sha256"] for entry in closure
    ]
    assert len(closure) == 2
    assert len({entry["sha256"] for entry in closure}) == 2


def test_include_under_the_client_pdk_root_is_left_to_the_runner(
    tmp_path, store, monkeypatch, no_fleet
):
    """A target under the client's ``$PDK_ROOT`` is rewritten for the runner,
    not shipped: it is not listed, and only the repo-local DUT is."""
    monkeypatch.setenv("PDK_ROOT", str(store))
    design = _pdk_file(store, "design.ngspice")
    dut = _dut(tmp_path)
    _deck(tmp_path, str(design), "dut.spice")

    report = _dry_run(tmp_path, _request(tmp_path))

    assert report["staged_includes"] == [_entry("dut.spice", dut)]
    assert report["warnings"] == []


def test_a_local_dry_run_lists_nothing(tmp_path, store, no_fleet):
    """``local``/``local-parallel`` stage nothing; the key is still there."""
    _dut(tmp_path)
    _deck(tmp_path, "dut.spice")

    report = _dry_run(tmp_path, _request(tmp_path), backend="local")

    assert report["staged_includes"] == []
    assert report["warnings"] == []


# --- another PDK tree ------------------------------------------------------- #


def test_include_from_another_pdk_tree_warns_and_stays_valid(tmp_path, store, no_fleet):
    """The issue's case: ``models.pdk`` names a variant, and a staged include
    comes from a different install of it. The warning names the file; the
    plan stays valid and still submits nothing."""
    design = _pdk_file(tmp_path / "other", "design.ngspice")
    dut = _dut(tmp_path)
    _deck(tmp_path, str(design), "dut.spice")

    report = _dry_run(tmp_path, _request(tmp_path))

    assert report["status"] == "valid"
    assert report["staged_includes"] == [
        _entry("design.ngspice", design),
        _entry("dut.spice", dut),
    ]
    assert report["warnings"] == [_foreign_warning(design)]
    assert no_fleet == []


def test_a_repo_local_dut_alone_warns_nothing(tmp_path, store, no_fleet):
    """A file in no PDK tree is an ordinary design include: no warning."""
    dut = _dut(tmp_path)
    _deck(tmp_path, "dut.spice")

    report = _dry_run(tmp_path, _request(tmp_path))

    assert report["staged_includes"] == [_entry("dut.spice", dut)]
    assert report["warnings"] == []


def test_no_warning_without_a_models_pdk_variant(tmp_path, no_fleet):
    """With no ``models.pdk`` there is no stamp to be misled by."""
    design = _pdk_file(tmp_path / "other", "design.ngspice")
    _deck(tmp_path, str(design))
    _write(tmp_path / "corner.lib", "* lib\n")
    request = _request(tmp_path)
    request["models"] = {"lib": "corner.lib"}

    report = _dry_run(tmp_path, request)

    assert report["staged_includes"] == [_entry("design.ngspice", design)]
    assert report["warnings"] == []


def test_every_file_of_a_foreign_tree_gets_its_own_warning(tmp_path, store, no_fleet):
    """A nested include of the foreign tree is staged and warned about too."""
    nested = _pdk_file(tmp_path / "other", "nested.ngspice")
    design = _pdk_file(
        tmp_path / "other",
        "design.ngspice",
        text='* design\n.include "nested.ngspice"\n',
    )
    _deck(tmp_path, str(design))

    report = _dry_run(tmp_path, _request(tmp_path))

    assert report["staged_includes"] == [
        _entry("design.ngspice", design),
        _entry("nested.ngspice", nested),
    ]
    assert [warning.split(" comes from")[0] for warning in report["warnings"]] == [
        "staged include 'design.ngspice'",
        "staged include 'nested.ngspice'",
    ]


# --- the collected report keeps its evidence rule --------------------------- #


def test_collected_closure_keeps_external_entries_path_null(tmp_path, store, no_fleet):
    """The preview is the only place a client path is shown: the collected
    closure entry for the same file stays ``{"path": null, "scope":
    "external"}`` and carries the same ``sha256``."""
    design = _pdk_file(tmp_path / "other", "design.ngspice")
    _deck(tmp_path, str(design))
    request = _request(tmp_path)

    report = _dry_run(tmp_path, request)

    _netlist, collected = _collected_closure(tmp_path, request)
    (previewed,) = report["staged_includes"]
    assert previewed["source_path"] == str(design)
    assert collected == {
        "path": None,
        "scope": "external",
        "sha256": previewed["sha256"],
    }


# --- options.stage_model_inputs keeps its staged_files[] shape -------------- #


def test_staged_model_inputs_keep_their_fields_beside_the_includes(
    tmp_path, store, no_fleet
):
    """Under ``options.stage_model_inputs`` the model-input entries are
    unchanged, and the netlist's includes are listed beside them."""
    dut = _dut(tmp_path)
    _deck(tmp_path, "dut.spice")
    lib = _write(tmp_path / "corner.lib", ".lib tt\n.endl tt\n")
    request = _request(tmp_path, lib="corner.lib")
    del request["models"]["pdk"]
    request["options"]["stage_model_inputs"] = True

    report = _dry_run(tmp_path, request)

    (model,) = report["staged_files"]
    assert model == {
        "name": "corner.lib",
        "field": "models.lib",
        "kind": "library",
        "sha256": _sha256(lib),
        "rewritten": False,
        "source_sha256": _sha256(lib),
    }
    assert report["staged_includes"] == [_entry("dut.spice", dut)]


# --- text ------------------------------------------------------------------- #


def _text_rows(tmp_path: Path, request: dict, capsys) -> list[str]:
    path = _write_request(tmp_path, request)
    argv = ["sim", str(path), "--dry-run", "--backend", "batch", "--format"]
    assert main([*argv, "text"]) == 0
    return capsys.readouterr().out.removesuffix("\n").split("\n")


def test_text_dry_run_shows_each_staged_include_and_the_warning(
    tmp_path, store, no_fleet, capsys
):
    design = _pdk_file(tmp_path / "other", "design.ngspice")
    dut = _dut(tmp_path)
    _deck(tmp_path, str(design), "dut.spice")

    rows = _text_rows(tmp_path, _request(tmp_path), capsys)

    assert rows[2:4] == [
        f"  stage: design.ngspice (include from {design}, sha256 {_sha256(design)})",
        f"  stage: dut.spice (include from {dut}, sha256 {_sha256(dut)})",
    ]
    assert rows[-1] == f"  warning: {_foreign_warning(design)}"


def test_text_dry_run_keeps_the_model_input_row_and_lists_includes_after_it(
    tmp_path, store, no_fleet, capsys
):
    """A staged model input prints as before -- name and kind only, since its
    entry carries no client path -- and the netlist's includes follow it."""
    dut = _dut(tmp_path)
    _deck(tmp_path, "dut.spice")
    _write(tmp_path / "corner.lib", ".lib tt\n.endl tt\n")
    request = _request(tmp_path, lib="corner.lib")
    del request["models"]["pdk"]
    request["options"]["stage_model_inputs"] = True

    rows = _text_rows(tmp_path, request, capsys)

    assert rows[2:4] == [
        "  stage: corner.lib (library)",
        f"  stage: dut.spice (include from {dut}, sha256 {_sha256(dut)})",
    ]
    assert [row for row in rows if row.startswith("  warning: ")] == []


def test_text_dry_run_escapes_a_staged_name_and_its_path(
    tmp_path, store, no_fleet, capsys
):
    """A source path carrying control characters stays on its row (issue
    #10726), like every other dry-run text field, and the stager's own
    sanitised name carries none of them."""
    payload = "\x1b[31mstatus: forged"
    name = f"dut{payload}.spice"
    dut = _write(tmp_path / name, "* dut\n")
    _deck(tmp_path, name)
    request = _request(tmp_path)
    path = _write_request(tmp_path, request)
    argv = ["sim", str(path), "--dry-run", "--backend", "batch", "--format"]

    assert main([*argv, "json"]) == 0
    (entry,) = json.loads(capsys.readouterr().out)["staged_includes"]
    assert entry["source_path"] == str(dut)
    assert "\x1b" not in entry["name"] and entry["name"].endswith(".spice")
    assert main([*argv, "text"]) == 0

    (row,) = [
        line
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("  stage: ")
    ]
    assert row == (
        f"  stage: {entry['name']} (include from {escaped(str(dut))}, "
        f"sha256 {_sha256(dut)})"
    )
