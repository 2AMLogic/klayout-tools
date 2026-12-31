"""``units[].host_resolved_files`` (issue #12323): digests, taken on the
executing host, of the model files a deck unit loads that klt does not ship.

The client and the fake worker have their own ``$PDK_ROOT``, holding different
bytes at the same paths below it, so a digest in the report says which host
read the file."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import scrub_pdk_search_space
from klayout_tools import sim, sim_decks_host_files
from klayout_tools import sim_batch as sb
from klayout_tools.sim_decks_record import content_hashes
from test_sim_decks import (
    TestBatchAsync as _BatchAsync,  # underscore: not collected a second time
)
from test_sim_decks import (
    _FakeFleet,
    batch_deck_request,
    write_request,
    write_stub_engine,
)
from test_sim_decks_batch_split import _install, _MultiFleet, _staged_ids
from test_sim_decks_worker_env import _capture

_FIELD = "host_resolved_files"
_NGSPICE = "sky130A/libs.tech/ngspice"
_NAMED = f"$PDK_ROOT/{_NGSPICE}/"

#: What each deck loads from the PDK, and why.
_LOADED = (
    "models.lib",  # the deck's `.lib <file> tt`
    "nested.inc",  # its `.include`, relative to the library
    "sections.lib",  # the selected section's `.lib <file> <section>`
    "deep.inc",  # that section's `.include`
    "dev.osdi",  # the deck's `pre_osdi`
    "shipped.inc",  # named by a file that ships with the job
)


def _pdk(root: Path, version: str) -> None:
    """A ``sky130A`` whose every model file names ``version``."""
    directory = root / _NGSPICE
    directory.mkdir(parents=True, exist_ok=True)
    files = {
        "models.lib": (
            ".lib tt\n"
            '.include "nested.inc"\n'
            '.lib "sections.lib" fet\n'
            ".endl tt\n"
            ".lib ss\n"
            '.lib "slow.lib" fet\n'
            ".endl ss\n"
        ),
        "nested.inc": "",
        "sections.lib": '.lib fet\n.include "deep.inc"\n.endl fet\n',
        "deep.inc": "",
        "slow.lib": ".lib fet\n.endl fet\n",
        "shipped.inc": "",
        "unrelated.lib": "",
        "dev.osdi": "\x7fELF",
    }
    for name, body in files.items():
        (directory / name).write_text(f"* {name} {version}\n{body}", encoding="utf-8")


def _digests(root: Path, names=_LOADED) -> dict[str, str]:
    return {
        _NAMED + name: hashlib.sha256((root / _NGSPICE / name).read_bytes()).hexdigest()
        for name in names
    }


def _worker_digests(tmp_path: Path, version: str, names=_LOADED) -> dict[str, str]:
    _pdk(tmp_path / "expected", version)
    return _digests(tmp_path / "expected", names)


def _deck_text(extra: str = "") -> str:
    return (
        "* deck\n"
        '.include "local.inc"\n'
        f'.lib "$PDK_ROOT/{_NGSPICE}/models.lib" tt\n'
        ".control\n"
        f"pre_osdi $PDK_ROOT/{_NGSPICE}/dev.osdi\n"
        ".endc\n"
        f"{extra}"
        ".end\n"
    )


def _request(tmp_path: Path, ids=("a",), *, extra: str = "", **batch) -> dict:
    write_stub_engine(tmp_path)
    request = batch_deck_request(tmp_path)  # writes a deck.spice of its own
    (tmp_path / "local.inc").write_text(
        f".include $PDK_ROOT/{_NGSPICE}/shipped.inc\n", encoding="utf-8"
    )
    (tmp_path / "deck.spice").write_text(_deck_text(extra), encoding="utf-8")
    request["decks"] = [{"id": unit, "deck": "deck.spice"} for unit in ids]
    request["batch"].update(batch)
    return request


class _WorkerPdk(_MultiFleet):
    """Each job runs with ``$PDK_ROOT`` at the worker's own install, at the
    revision ``versions`` gives its first deck id, and reports that revision's
    stamp. ``strip`` acts as a runner without the field."""

    def __init__(self, tmp_path: Path, versions=None, *, strip: bool = False):
        super().__init__()
        self.root = tmp_path / "worker-pdk"
        self.versions = versions or {}
        self.strip = strip

    def collect(self, config, job_id, local_dir, **kwargs):
        first = _staged_ids(self.specs[job_id])[0]
        version = self.versions.get(first, "worker")
        _pdk(self.root, version)
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("PDK_ROOT", str(self.root))
            super().collect(config, job_id, local_dir, **kwargs)
        capture = _capture(stamp=hashlib.sha256(version.encode()).hexdigest())
        (Path(local_dir) / sb.BATCH_WORKER_ENVIRONMENT_FILENAME).write_text(
            json.dumps(capture), encoding="utf-8"
        )
        if self.strip:
            _strip(Path(local_dir))


def _strip(local_dir: Path) -> None:
    """Remove the field from the report and the unit records, as a runner
    that predates it writes them."""
    path = local_dir / sb.BATCH_REPORT_FILENAME
    report = json.loads(path.read_text(encoding="utf-8"))
    for row in report["units"]:
        del row[_FIELD]
    path.write_text(json.dumps(report), encoding="utf-8")
    for path in (local_dir / sb.BATCH_ARTIFACTS_DIRNAME).glob("*/unit.json"):
        record = json.loads(path.read_text(encoding="utf-8"))
        del record["result"][_FIELD]
        path.write_text(json.dumps(record), encoding="utf-8")


@pytest.fixture(autouse=True)
def _client_host(tmp_path, monkeypatch):
    """The submitting host: its own PDK, and its own ``HOME`` -- the capture
    reads a ``~/.spiceinit``."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    scrub_pdk_search_space(monkeypatch)
    _pdk(tmp_path / "pdk", "client")
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdk"))


def _fleet(monkeypatch, tmp_path, **kwargs) -> _WorkerPdk:
    fleet = _WorkerPdk(tmp_path, **kwargs)
    _install(monkeypatch, fleet)
    return fleet


def _run(tmp_path: Path, request: dict, out: str = "out", **kwargs) -> dict:
    return sim.run_sim(
        str(write_request(tmp_path, request)),
        backend="batch",
        artifacts_dir=str(tmp_path / out),
        **kwargs,
    )


def _evidence(report: dict) -> dict[str, dict | None]:
    return {unit["id"]: unit[_FIELD] for unit in report["units"]}


def test_the_report_carries_the_workers_digests(tmp_path, monkeypatch):
    fleet = _fleet(monkeypatch, tmp_path)
    request = _request(tmp_path)
    report = _run(tmp_path, request)

    expected = _worker_digests(tmp_path, "worker")
    assert report["status"] == "pass"
    assert _evidence(report) == {"a": {"complete": True, "sha256": expected}}
    # The client's own copies sit at the same paths and hold other bytes.
    assert not set(expected.values()) & set(_digests(tmp_path / "pdk").values())
    unit = report["units"][0]
    assert list(unit["include_sha256"]) == ["local.inc"]  # staged files, as before
    worker = report["environment"]["remote"]["worker_environment"]
    assert worker["pdk"]["stamp_sha256"] == hashlib.sha256(b"worker").hexdigest()
    record = json.loads((tmp_path / "out" / "a" / "unit.json").read_text())
    assert record["result"][_FIELD] == unit[_FIELD]
    assert fleet.specs


@pytest.mark.parametrize("changed", ["nested.inc", "deep.inc", "dev.osdi"])
def test_a_changed_nested_or_osdi_file_changes_its_digest_alone(
    tmp_path, monkeypatch, changed
):
    """Same deck bytes, same revision stamp, one other byte on the worker."""

    class Edited(_WorkerPdk):
        edit = False

        def collect(self, config, job_id, local_dir, **kwargs):
            run = sim_decks_host_files.capture

            def capture(unit, **where):
                if self.edit:
                    with (self.root / _NGSPICE / changed).open("a") as handle:
                        handle.write("* edited\n")
                return run(unit, **where)

            with monkeypatch.context() as patch:
                patch.setattr(sim_decks_host_files, "capture", capture)
                super().collect(config, job_id, local_dir, **kwargs)

    fleet = Edited(tmp_path)
    _install(monkeypatch, fleet)
    request = _request(tmp_path)
    before = _run(tmp_path, request)
    fleet.edit = True
    after = _run(tmp_path, request, "again")

    first, second = before["units"][0], after["units"][0]
    assert first["deck_sha256"] == second["deck_sha256"]
    pdk = [
        r["environment"]["remote"]["worker_environment"]["pdk"] for r in (before, after)
    ]
    assert pdk[0] == pdk[1]
    old, new = first[_FIELD]["sha256"], second[_FIELD]["sha256"]
    assert [name for name in old if old[name] != new[name]] == [_NAMED + changed]


def test_each_shard_keeps_its_own_files_and_revision(tmp_path, monkeypatch):
    _fleet(monkeypatch, tmp_path, versions={"a": "one", "b": "two"})
    request = _request(tmp_path, ("a", "b"), max_units_per_job=1, max_concurrent_jobs=1)
    report = _run(tmp_path, request)

    assert report["environment"]["remote"]["shard_count"] == 2
    assert _evidence(report) == {
        unit: {"complete": True, "sha256": _worker_digests(tmp_path, version)}
        for unit, version in (("a", "one"), ("b", "two"))
    }
    shards = report["environment"]["remote"]["shards"]
    assert {s["unit_ids"][0]: s["worker_pdk"]["stamp_sha256"] for s in shards} == {
        "a": hashlib.sha256(b"one").hexdigest(),
        "b": hashlib.sha256(b"two").hexdigest(),
    }


def test_attach_reports_what_a_blocking_run_does(tmp_path, monkeypatch):
    request = _request(tmp_path)
    fleet = _WorkerPdk(tmp_path)
    _BatchAsync.install(monkeypatch, fleet)
    submitted = _run(tmp_path, request, submit_only=True)
    attached = _run(tmp_path, request, attach_job_id=submitted["job_id"])

    assert _evidence(attached) == {
        "a": {"complete": True, "sha256": _worker_digests(tmp_path, "worker")}
    }


def test_a_runner_without_the_field_reads_unknown(tmp_path, monkeypatch):
    """The client holds every file the deck names; none of them stands in."""
    _fleet(monkeypatch, tmp_path, strip=True)
    report = _run(tmp_path, _request(tmp_path))

    assert report["status"] == "pass"
    assert _evidence(report) == {"a": None}


def test_a_job_that_left_nothing_reads_unknown(tmp_path, monkeypatch):
    fleet = _FakeFleet({"state": "failed", "exit_code": "1"}, fail_collect=True)
    _install(monkeypatch, fleet)
    report = _run(tmp_path, _request(tmp_path))

    assert report["status"] == "error"
    assert _evidence(report) == {"a": None}


@pytest.mark.parametrize(
    "target, named",
    [
        ("$PDK_ROOT/sky130A/absent.inc", "$PDK_ROOT/sky130A/absent.inc"),
        ("$KLT_TEST_UNSET/x.inc", "$KLT_TEST_UNSET/x.inc"),
    ],
)
def test_an_unresolved_target_is_a_named_gap(tmp_path, monkeypatch, target, named):
    monkeypatch.delenv("KLT_TEST_UNSET", raising=False)
    _fleet(monkeypatch, tmp_path)
    report = _run(tmp_path, _request(tmp_path, extra=f".include {target}\n"))

    expected = {**_worker_digests(tmp_path, "worker"), named: None}
    assert _evidence(report) == {"a": {"complete": False, "sha256": expected}}


def test_a_deck_that_loads_nothing_from_the_host_reads_empty(tmp_path, monkeypatch):
    _fleet(monkeypatch, tmp_path)
    request = _request(tmp_path)
    (tmp_path / "deck.spice").write_text("* deck\n.end\n", encoding="utf-8")
    report = _run(tmp_path, request)

    assert _evidence(report) == {"a": {"complete": True, "sha256": {}}}


def test_resume_keeps_the_runs_evidence_and_eligibility(tmp_path, monkeypatch):
    """A reused unit reports what its own run read. A record from before the
    field is still reused, and reads unknown."""
    _fleet(monkeypatch, tmp_path)
    request = _request(tmp_path)
    first = _run(tmp_path, request)
    again = _run(tmp_path, request, resume=True)
    assert again["units"][0]["resumed"] is True
    assert _evidence(again) == _evidence(first)

    path = tmp_path / "out" / "a" / "unit.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    del record["result"][_FIELD]
    path.write_text(json.dumps(record), encoding="utf-8")
    older = _run(tmp_path, request, resume=True)
    assert older["units"][0]["resumed"] is True
    assert _evidence(older) == {"a": None}


@pytest.mark.parametrize(
    "value",
    [
        None,
        [],
        {},
        {"complete": "yes", "sha256": {}},
        {"complete": True, "sha256": []},
        {"complete": True, "sha256": {"$PDK_ROOT/x": "abc"}},
    ],
)
def test_a_malformed_value_is_unknown(value):
    record = {"result": {_FIELD: value}}
    assert content_hashes((), record)[_FIELD] is None


# --------------------------------------------------------------------------- #
# The walk itself
# --------------------------------------------------------------------------- #


def _capture_here(
    tmp_path: Path, deck: str, files: dict[str, str], *, root: str = "pdk"
) -> dict:
    """Capture ``deck`` in a unit directory of its own, ``files`` below the
    PDK root ``tmp_path / root``."""
    for name, body in files.items():
        path = tmp_path / root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    unit_dir = tmp_path / "unit"
    unit_dir.mkdir(exist_ok=True)
    (unit_dir / "deck.spice").write_text(deck, encoding="utf-8")
    unit = {"deck": {"name": "deck.spice"}, "pdk_root": str(tmp_path / root)}
    return sim_decks_host_files.capture(
        unit, unit_dir=str(unit_dir), run_deck="deck.spice"
    )


def test_split_and_commented_library_cards_are_followed(tmp_path):
    """Lines a card continues across survive the line filter."""
    got = _capture_here(
        tmp_path,
        "* d\n.lib $PDK_ROOT/top.lib tt\n",
        {
            "top.lib": (
                "* top\n"
                ".lib tt $ header comment\n"
                ".lib\n"
                "* between\n"
                "\n"
                '+ "split.inc.lib"\n'
                "+ fet\n"
                "+ // trailing\n"
                ".endl tt\n"
            ),
            "split.inc.lib": ".lib fet\n.param x=1\n+ y=2\n.INC inner.inc\n.endl\n",
            "inner.inc": ".model m nmos\n",
        },
    )

    assert got["complete"] is True
    assert list(got["sha256"]) == [
        "$PDK_ROOT/inner.inc",
        "$PDK_ROOT/split.inc.lib",
        "$PDK_ROOT/top.lib",
    ]


def test_a_section_without_a_header_is_incomplete(tmp_path):
    got = _capture_here(
        tmp_path,
        "* d\n.lib $PDK_ROOT/top.lib ff\n",
        {"top.lib": ".lib tt\n.endl tt\n"},
    )

    assert got["complete"] is False
    assert list(got["sha256"]) == ["$PDK_ROOT/top.lib"]


def test_an_unreadable_card_is_incomplete(tmp_path):
    got = _capture_here(
        tmp_path,
        "* d\n.include $PDK_ROOT/top.inc\n",
        {"top.inc": ".lib one two three\n"},
    )

    assert got["complete"] is False
    assert list(got["sha256"]) == ["$PDK_ROOT/top.inc"]


@pytest.mark.parametrize(
    "init", ["set ngbehavior=ps\n", "set sourcepath = ( /elsewhere )\n"]
)
@pytest.mark.parametrize("where", ["home", "unit"])
def test_an_init_that_changes_the_lookup_is_incomplete(tmp_path, init, where):
    (tmp_path / "unit").mkdir()
    (tmp_path / where / ".spiceinit").write_text(init, encoding="utf-8")
    got = _capture_here(
        tmp_path, "* d\n.include $PDK_ROOT/top.inc\n", {"top.inc": "* m\n"}
    )

    assert got["complete"] is False
    assert list(got["sha256"]) == ["$PDK_ROOT/top.inc"]


def test_a_linked_variant_is_named_through_its_link(tmp_path):
    """ciel/volare: ``<root>/sky130A`` links into a per-revision store, and
    ngspice takes a library's directory from the real path."""
    store = tmp_path / "linked" / "store" / "0123abc" / "sky130A"
    store.mkdir(parents=True)
    (store / "top.lib").write_text('.lib tt\n.include "n.inc"\n.endl tt\n')
    (store / "n.inc").write_text("* n\n")
    (tmp_path / "linked" / "sky130A").symlink_to(store)
    deck = "* d\n.lib $PDK_ROOT/sky130A/top.lib tt\n"
    got = _capture_here(tmp_path, deck, {}, root="linked")

    assert got["complete"] is True
    assert list(got["sha256"]) == [
        "$PDK_ROOT/sky130A/n.inc",
        "$PDK_ROOT/sky130A/top.lib",
    ]


def test_a_file_in_the_unit_directory_is_not_a_host_file(tmp_path):
    """ngspice tries the unit directory first; that file is staged evidence."""
    (tmp_path / "unit").mkdir()
    (tmp_path / "unit" / "n.inc").write_text("* beside the deck\n")
    got = _capture_here(
        tmp_path,
        "* d\n.include $PDK_ROOT/top.inc\n",
        {"top.inc": ".include n.inc\n", "n.inc": "* in the PDK\n"},
    )

    assert got == {
        "complete": True,
        "sha256": {
            "$PDK_ROOT/top.inc": hashlib.sha256(b".include n.inc\n").hexdigest()
        },
    }


def test_a_file_under_home_is_not_named_by_the_users_path(tmp_path):
    library = tmp_path / "home" / "models" / "own.inc"
    library.parent.mkdir()
    library.write_text("* mine\n", encoding="utf-8")

    got = _capture_here(tmp_path, f"* d\n.include {library}\n", {})

    assert got == {
        "complete": True,
        "sha256": {
            "~/models/own.inc": hashlib.sha256(library.read_bytes()).hexdigest()
        },
    }


def test_a_target_no_file_system_accepts_does_not_fail_the_capture(tmp_path):
    """The engine reports such a card; taking the unit down is not klt's part."""
    got = _capture_here(tmp_path, "* d\n.include /nowhere/a\0b\n", {})

    assert got == {"complete": False, "sha256": {"/nowhere/a\0b": None}}
