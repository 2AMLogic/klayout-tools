"""The staged-closure report keys of :mod:`klayout_tools.sim_provenance`
(issue #11335): the unit half of the ``--dry-run`` preview, and what a
deck-list dry run says about the files it ships.

The corner-request end-to-end half lives in
``tests/test_sim_dry_run_staged_includes.py``.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from klayout_tools import sim, sim_provenance, sim_staging
from klayout_tools import sim_batch as sb
from klayout_tools.sim_errors import SimError
from test_sim import _isolate_pdk_search, _make_pdk_store, _write_request

TRANSPORT_CALLS = ("submit_job", "launch_job", "poll_status", "collect_outputs")


@pytest.fixture
def no_fleet(monkeypatch) -> list[str]:
    """No transport call goes through: a dry run must submit nothing."""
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


def _file(tmp_path: Path, relative: str, text: str = "* file\n") -> Path:
    path = tmp_path / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _staged(path: Path, name: str = "inc.spice") -> sim_staging.StagedFile:
    """A deck-style ``StagedFile``: uploaded byte-for-byte from ``local_path``."""
    return sim_staging.StagedFile(
        staged_name=name, label=f"include {name} of u1", local_path=str(path)
    )


def _job(*includes: sim_staging.StagedFile, models: dict | None = None):
    body = sim_staging.StagedFile(
        staged_name="netlist.cir", label="netlist", content="* body\n"
    )
    request = {"models": models} if models is not None else {}
    return sim_staging.StagedSimJob(
        netlist=sim_staging.StagedNetlist(netlist=body, includes=includes),
        request=request,
    )


# --- source_fields / deck_staged_entry -------------------------------------- #


def test_source_fields_name_the_client_file_and_hash_its_bytes(tmp_path):
    source = _file(tmp_path, "dut.spice", "* dut\nR1 vdd 0 1k\n")

    fields = sim_provenance.source_fields(_staged(source))

    assert fields == {"source_path": str(source), "sha256": _sha256(source)}


def test_source_fields_prefer_the_stagers_own_source_path(tmp_path):
    """A rewritten include keeps ``source_path`` (what was read) beside its
    rewritten ``content``; that is the file named and hashed."""
    source = _file(tmp_path, "design.ngspice", "* design\n")
    item = sim_staging.StagedFile(
        staged_name="design.ngspice",
        label="include design.ngspice",
        content="* rewritten\n",
        source_path=str(source),
    )

    assert sim_provenance.source_fields(item) == {
        "source_path": str(source),
        "sha256": _sha256(source),
    }


def test_source_fields_refuse_a_file_that_is_no_longer_there(tmp_path):
    source = _file(tmp_path, "gone.spice")
    source.unlink()

    with pytest.raises(FileNotFoundError):
        sim_provenance.source_fields(_staged(source))


def test_deck_staged_entry_keeps_name_and_kind_and_adds_the_source(tmp_path):
    source = _file(tmp_path, "deck.spice", "* deck\n")
    item = _staged(source, "sha-0123456789abcdef-deck.spice")

    assert sim_provenance.deck_staged_entry(item) == {
        "name": "sha-0123456789abcdef-deck.spice",
        "kind": "include sha-0123456789abcdef-deck.spice of u1",
        "source_path": str(source),
        "sha256": _sha256(source),
    }


# --- pdk_install_dir -------------------------------------------------------- #


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/pdks/sky130A/libs.tech/ngspice/design.ngspice", "/pdks/sky130A"),
        ("/pdks/sky130A/libs.ref/sky130_fd_sc_hd/cell.spice", "/pdks/sky130A"),
        (
            "/home/u/.volare/sky130A/libs.tech/ngspice/x.spice",
            "/home/u/.volare/sky130A",
        ),
        ("/opt/ihp-sg13g2/libs.tech/ngspice/models.lib", "/opt/ihp-sg13g2"),
        ("/opt/flat/libs.tech/ngspice/x.spice", "/opt/flat"),
        ("/opt/flat/libs.ref/x.spice", "/opt/flat"),
        ("/libs.tech/x.spice", "/"),
        ("rel/../pdks/sky130A/libs.tech/x.spice", "pdks/sky130A"),
        ("/opt/pdks/sky130A/", None),
        ("/home/u/design/libs.tech.spice", None),
        ("/home/u/design/dut.spice", None),
    ],
)
def test_pdk_install_dir_is_the_directory_holding_the_marker(path, expected):
    assert sim_provenance.pdk_install_dir(path) == expected


# --- foreign_pdk_warnings --------------------------------------------------- #


def _foreign(tmp_path: Path, name: str = "design.ngspice") -> dict:
    source = _file(tmp_path, f"other/sky130A/libs.tech/ngspice/{name}")
    return {"name": name, "source_path": str(source), "sha256": "0" * 64}


def _local(tmp_path: Path, name: str = "dut.spice") -> dict:
    source = _file(tmp_path, name)
    return {"name": name, "source_path": str(source), "sha256": "1" * 64}


def test_foreign_pdk_warnings_name_each_file_of_another_pdk_tree(tmp_path):
    includes = [_foreign(tmp_path), _local(tmp_path), _foreign(tmp_path, "cells.spice")]

    warnings = sim_provenance.foreign_pdk_warnings(
        includes, {"models": {"pdk": "sky130A"}}
    )

    assert [w.split(" comes from")[0] for w in warnings] == [
        "staged include 'design.ngspice'",
        "staged include 'cells.spice'",
    ]
    assert all(w.endswith("stamp does not describe") for w in warnings)
    assert "'sky130A' stamp" in warnings[0]


@pytest.mark.parametrize(
    "models",
    [
        {},
        {"models": None},
        {"models": {}},
        {"models": {"pdk": ""}},
    ],
    ids=["no-models", "null", "empty", "blank-pdk"],
)
def test_foreign_pdk_warnings_need_a_models_pdk_variant(tmp_path, models):
    assert sim_provenance.foreign_pdk_warnings([_foreign(tmp_path)], models) == []


def test_foreign_pdk_warnings_say_nothing_for_design_files(tmp_path):
    request = {"models": {"pdk": "sky130A"}}

    assert sim_provenance.foreign_pdk_warnings([_local(tmp_path)], request) == []


# --- staged_environment ----------------------------------------------------- #


def test_a_real_run_without_the_option_gains_no_key(tmp_path):
    job = _job(_staged(_file(tmp_path, "dut.spice")), models={"pdk": "sky130A"})

    assert (
        sim_provenance.staged_environment(job, {}, enabled=False, dry_run=False) == {}
    )


def test_a_real_run_under_the_option_keeps_its_two_keys(tmp_path):
    request = {"options": {"pdk_revision": "open_pdks aaaa111"}}
    job = _job(_staged(_file(tmp_path, "dut.spice")))

    assert sim_provenance.staged_environment(
        job, request, enabled=True, dry_run=False
    ) == {
        "staged_model_inputs": [],
        "pdk_revision_asserted": {
            "value": "open_pdks aaaa111",
            "scope": "caller-asserted",
        },
    }


def test_a_dry_run_previews_the_closure_and_adds_the_option_keys(tmp_path):
    dut = _file(tmp_path, "dut.spice", "* dut\n")
    request = {"options": {"pdk_revision": "open_pdks aaaa111"}}
    job = _job(_staged(dut), models={"pdk": "sky130A"})

    fields = sim_provenance.staged_environment(job, request, enabled=True, dry_run=True)

    assert fields == {
        "staged_model_inputs": [],
        "pdk_revision_asserted": {
            "value": "open_pdks aaaa111",
            "scope": "caller-asserted",
        },
        "staged_includes": [
            {"name": "inc.spice", "source_path": str(dut), "sha256": _sha256(dut)}
        ],
        "closure_warnings": [],
    }


def test_a_dry_run_without_the_option_previews_only(tmp_path):
    dut = _file(tmp_path, "dut.spice", "* dut\n")
    job = _job(_staged(dut))

    assert sim_provenance.staged_environment(job, {}, enabled=False, dry_run=True) == {
        "staged_includes": [
            {"name": "inc.spice", "source_path": str(dut), "sha256": _sha256(dut)}
        ],
        "closure_warnings": [],
    }


def test_a_dry_run_with_nothing_staged_lists_nothing(tmp_path):
    assert sim_provenance.staged_environment(
        _job(), {}, enabled=False, dry_run=True
    ) == {
        "staged_includes": [],
        "closure_warnings": [],
    }


# --- deck-list dry run ------------------------------------------------------ #


def _deck_list(tmp_path: Path) -> dict:
    """One unit whose deck includes a DUT and declares an input, beside the
    stub files it names; ``batch`` with a provision script and bucket so the
    config resolves without a fleet."""
    _file(tmp_path, "deck.spice", '* deck\n.include "dut.spice"\n')
    _file(tmp_path, "dut.spice", "* dut\n")
    _file(tmp_path, "extra.spice", "* extra input\n")
    provision = _file(tmp_path, "prov.sh", "#!/bin/sh\nexit 0\n")
    provision.chmod(0o755)
    return {
        "backend": "batch",
        "models": {"pdk": "sky130A"},
        "decks": [{"id": "u1", "deck": "deck.spice", "inputs": ["extra.spice"]}],
        "batch": {"provision_script_path": str(provision), "bucket": "fake-bucket"},
    }


def _shared_name(path: Path) -> str:
    """The content-addressed staged name ``DeckStager`` gives a file's bytes."""
    return f"sha-{_sha256(path)[:16]}-{path.name}"


def _shipped(path: Path, kind: str) -> dict:
    return {
        "name": _shared_name(path),
        "kind": kind,
        "source_path": str(path),
        "sha256": _sha256(path),
    }


def test_deck_list_batch_dry_run_names_the_source_and_digest_of_each_file(
    tmp_path, no_fleet
):
    """A deck-list dry run stages at declared relative paths instead of
    rewriting; every ``staged_files[]`` entry -- the deck, a declared input
    or a staged include -- now says which client file ships and its sha256."""
    path = _write_request(tmp_path, _deck_list(tmp_path))

    report = sim.run_sim(str(path), backend="batch", dry_run=True)

    assert report["status"] == "valid"
    assert report["staged_files"] == [
        _shipped(tmp_path / "deck.spice", "deck u1"),
        _shipped(tmp_path / "extra.spice", "input extra.spice of u1"),
        _shipped(tmp_path / "dut.spice", "include dut.spice of u1"),
    ]
    assert "staged_includes" not in report
    assert no_fleet == []


def test_deck_and_corner_dry_runs_agree_on_a_shared_dut(
    tmp_path, no_fleet, monkeypatch
):
    """The same DUT file ships in both modes; both report one source path
    and one sha256 for it."""
    root = _make_pdk_store(tmp_path / "pdks-store", "pdks", stamp="open_pdks aaaa111")
    _isolate_pdk_search(monkeypatch, [root])
    dut = _file(tmp_path, "dut.spice", "* dut\nR1 vdd 0 1k\n")
    _file(
        tmp_path,
        "tb.spice",
        '.param vdd=1.8\nVdd vdd 0 DC {vdd}\n.include "dut.spice"\n',
    )
    _file(tmp_path, "deck.spice", '* deck\n.include "dut.spice"\n')
    corner = {
        "netlist": "tb.spice",
        "analysis": {"kind": "tran", "args": "1n 1u"},
        "models": {"pdk": "sky130A", "lib": "libs.tech/ngspice/sky130.lib.spice"},
        "backend": "batch",
        "corners": {"process": ["tt"], "params": {"vdd": [1.8]}},
        "options": {"timeout_s": 60},
        "batch": {},
    }

    deck_report = sim.run_sim(
        str(_write_request(tmp_path, _deck_list(tmp_path), "deck.json")),
        backend="batch",
        dry_run=True,
    )
    corner_report = sim.run_sim(
        str(_write_request(tmp_path, corner, "corner.json")),
        backend="batch",
        dry_run=True,
    )

    (deck_include,) = [e for e in deck_report["staged_files"] if "include" in e["kind"]]
    (corner_include,) = corner_report["staged_includes"]
    expected = {"source_path": str(dut), "sha256": _sha256(dut)}
    for entry in (deck_include, corner_include):
        assert {key: entry[key] for key in expected} == expected


def test_local_deck_list_dry_run_stages_nothing(tmp_path, no_fleet):
    request = _deck_list(tmp_path)
    request["backend"] = "local"
    path = _write_request(tmp_path, request)

    report = sim.run_sim(str(path), backend="local", dry_run=True)

    assert report["staged_files"] == []
    assert no_fleet == []


def test_deck_list_dry_run_still_refuses_an_absolute_include_outside_the_pdk(
    tmp_path, no_fleet
):
    """The deck path never ships the issue's absolute-path include: it is
    refused before anything is staged, so it has nothing to preview."""
    request = _deck_list(tmp_path)
    design = _file(tmp_path, "elsewhere/sky130A/libs.tech/ngspice/design.ngspice")
    _file(tmp_path, "deck.spice", f'.include "{design}"\n')
    path = _write_request(tmp_path, request)

    with pytest.raises(SimError, match="cannot be staged without modifying the deck"):
        sim.run_sim(str(path), backend="batch", dry_run=True)
    assert no_fleet == []
