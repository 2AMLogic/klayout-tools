"""The ``.spiceinit`` a compared corner ran under, which its deck omits."""

from __future__ import annotations

import hashlib
import json

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from test_sim import _write_body
from test_sim_batch_kept_artifacts import _deck
from test_sim_compare_decks import CORNER, LIB, _compare, _edit, _kept
from test_sim_model_closure import _run

PIN, OTHER_PIN = "set num_threads=1", "set num_threads=4"
HSA, LT = "set ngbehavior=hsa", "set ngbehavior=lt"
NONE = {"source": "none", "lines": None, "sha256": None}


def _block(*lines, source="request"):
    text = "".join(f"{line}\n" for line in lines).encode()
    return {
        "source": source,
        "lines": None if source == "home" else list(lines),
        "sha256": "sha256:" + hashlib.sha256(text).hexdigest(),
    }


def _local(report, block):
    _edit(report, lambda d: d["environment"].update(ngspice_init=block))


def _batch(report, block, *, retained=False):
    """The corner's job saw ``block``; the run's other job saw no init file."""
    job = {"job_id": "job-1", "worker_environment": {"ngspice_init": block}}
    other = {"job_id": "job-2", "worker_environment": {"ngspice_init": NONE}}
    remote = {"fleet": [other, job]}
    if retained:
        remote = {**other, "run": {"jobs": [{**job, "record_status": "observed"}]}}

    def change(data):
        data["corners"][0]["job_id"] = "job-1"
        data["environment"].update(
            remote=remote, ngspice_init={"source": "runner", "observed": None}
        )

    _edit(report, change)


def _retained(report, block):
    _batch(report, block, retained=True)


def _forget_job(data, corner_ids):
    """Only the library of a reused corner is left, not its job's record."""
    library = {"corner_ids": corner_ids, "runner_models_lib_sha256": LIB}
    job = {"job_id": "gone", "record_status": "unknown"}
    data["corners"][0]["job_id"] = "gone"
    data["environment"].update(
        remote={"run": {"jobs": [job]}},
        resume={"models_lib_reuse": {"libraries": [library]}},
    )


@pytest.mark.parametrize("record", [_local, _batch, _retained])
@pytest.mark.parametrize("portable", [False, True])
def test_a_changed_init_setting_is_different(tmp_path, capsys, record, portable):
    left, a = _kept(tmp_path / "A")
    right, b = _kept(tmp_path / "B")
    if portable:
        for deck in (a, b):
            deck.write_text(_deck("$REQUEST_DIR/netlist.cir"))
    record(left, _block(PIN, HSA))
    record(right, _block(OTHER_PIN, HSA))
    assert _compare(left, right) == 0
    record(right, _block(PIN, LT))
    capsys.readouterr()
    assert _compare(left, right, "--format", "json") == 3
    result = json.loads(capsys.readouterr().out)
    assert result["deck"] == ("identical" if portable else "checkout_path_only")
    assert result["inputs_match"] is False


@pytest.mark.parametrize(
    ("a", "b", "code"),
    [
        (_block(PIN, source="thread_pin"), NONE, 0),
        (_block(PIN, HSA), _block(HSA), 0),
        (_block(HSA, PIN), _block(HSA, OTHER_PIN), 3),
        (_block(PIN, "echo $num_threads"), _block(OTHER_PIN, "echo $num_threads"), 3),
        (_block(HSA), NONE, 3),
        (_block(HSA, source="home"), _block(HSA, source="home"), 0),
        (_block(HSA, source="home"), _block(HSA), 0),
        (_block(HSA, source="home"), _block(LT, source="home"), 3),
        (_block(HSA, source="home"), NONE, 3),
        (None, None, 0),
        (None, NONE, 3),
        (None, _block(HSA), 3),
        (None, _block(HSA, source="home"), 3),
    ],
    ids=[
        "only-a-pin",
        "pin-in-one",
        "later-thread-count",
        "pin-is-read",
        "no-file",
        "same-home",
        "home-has-the-requested-bytes",
        "other-home",
        "home-or-none",
        "unrecorded",
        "unrecorded-or-none",
        "unrecorded-or-request",
        "unrecorded-or-home",
    ],
)
@pytest.mark.parametrize("record", [_local, _batch])
def test_only_klts_own_thread_pin_is_ignored(tmp_path, record, a, b, code):
    left, _ = _kept(tmp_path / "A")
    right, _ = _kept(tmp_path / "B")
    record(left, a)
    record(right, b)
    assert _compare(left, right) == code
    assert _compare(right, left) == code


def test_a_corner_without_a_job_record_uses_what_every_job_observed(tmp_path):
    """The library alone identifies a reused corner whose job was not kept."""

    def collected(name, block):
        report, _ = _kept(tmp_path / name)
        _edit(report, lambda data: _forget_job(data, [CORNER]))
        _local(report, {"source": "runner", "observed": block})
        return report

    left = collected("A", _block(HSA))
    assert _compare(left, collected("B", _block(PIN, HSA))) == 0
    assert _compare(left, collected("C", _block(LT))) == 3


@pytest.mark.usefixtures("real_build_identity_git", "bare_name_ngspice_resolution")
def test_init_lines_of_local_portable_decks(tmp_path, monkeypatch, capsys):
    """``klt sim`` itself records both init files. The decks are identical."""
    _stub_subprocess_run(monkeypatch)
    reports = []
    for name, threads, mode in (("A", 1, HSA), ("B", 2, HSA), ("C", 1, LT)):
        root = tmp_path / name
        (root / ".git").mkdir(parents=True)
        _write_body(root)
        (root / "x.lib").write_text(".lib tt\nR9 a b 1\n.endl tt\n")
        data = _run(
            root,
            models={"lib": "x.lib"},
            process=["tt"],
            options={
                "keep_artifacts": True,
                "portable_artifacts": True,
                "threads_per_worker": threads,
                "ngspice_init": [mode],
            },
        )
        init = data["environment"]["ngspice_init"]
        assert init["lines"] == [f"set num_threads={threads}", mode]
        report = root / "report.json"
        report.write_text(json.dumps(data))
        reports.append(report)
    assert _compare(*reports[:2], corner="tt/novdd/27C") == 0
    capsys.readouterr()
    assert (
        _compare(reports[0], reports[2], "--format", "json", corner="tt/novdd/27C") == 3
    )
    result = json.loads(capsys.readouterr().out)
    assert result["deck"] == "identical"
    assert result["inputs_match"] is False


def test_malformed_corner_ids_are_unusable_evidence(tmp_path, capsys):
    left, _ = _kept(tmp_path / "A")
    right, _ = _kept(tmp_path / "B")
    for report in (left, right):
        _edit(report, lambda data: _forget_job(data, 5))
    assert _compare(left, right, "--format", "json") == 1
    assert json.loads(capsys.readouterr().err)["error"]["command"] == "sim"


def test_libraries_with_one_digest_and_a_missing_name(tmp_path):
    left, _ = _kept(tmp_path / "A")
    right, _ = _kept(tmp_path / "B")
    libraries = [{"name": "x.lib", "sha256": LIB}, {"sha256": LIB}]

    def unnamed(data):
        data["corners"][0].update(job_id="job", process_section_lib_sha256=[LIB])
        data["environment"]["remote"] = {
            "job_id": "job",
            "runner_corner_section_libs": libraries,
        }

    for report in (left, right):
        _edit(report, unnamed)
    assert _compare(left, right) == 0
