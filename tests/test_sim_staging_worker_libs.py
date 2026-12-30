"""Worker library discovery and compatibility with previously staged jobs."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from klayout_tools import sim, sim_staging
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_netlist import BatchNetlist
from klayout_tools.sim_staging_worker_libs import unverified_libraries
from test_sim_batch import _launches, _sim_report
from test_sim_batch_worker_library import (
    CIRCUIT,
    NESTED,
    VERIFIED,
    WORKER,
    _finished,
    _fleet,
    _refused_resume,
    _reused,
    _write_deck,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


@pytest.mark.parametrize("form", WORKER + VERIFIED)
def test_the_shared_resume_key_does_not_move(tmp_path, monkeypatch, form):
    models, named = _write_deck(tmp_path, monkeypatch, form)

    def capture():
        return BatchNetlist.capture({"models": models}, str(tmp_path / "body.spice"))

    netlist = capture()
    assert netlist.require_staged().worker_libraries == ((named,) if named else ())
    key = netlist.closure_key()
    assert key == capture().closure_key()
    files = []
    if form in NESTED or form == "shipped":
        files.append("local.lib")
    if form == "included_continuation":
        files.append("group.inc")
    if form == "included":
        files.append("models.inc")
    assert key == [
        {"sha256": hashlib.sha256((tmp_path / name).read_bytes()).hexdigest()}
        for name in files
    ]


@pytest.mark.parametrize("header", ["tt", '"Tt" // process', "TT $comment"])
def test_every_worker_resolved_library_is_recorded_once(tmp_path, monkeypatch, header):
    """A shipped library's selected section can call the worker's too, and a
    ``$VAR`` path is the worker's to expand. Another section's calls are not
    read, and an instance scan follows no library."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    pdk = tmp_path / "worker-pdk"
    (tmp_path / "local.lib").write_text(
        f'* library\n.lib {header}\n.lib "{pdk}/x.lib" tt\n.endl tt\n'
        f'.lib ff\n.lib "{pdk}/unused.lib" ff\n.endl ff\n'
    )
    deck = tmp_path / "body.spice"
    deck.write_text(
        '* t\n.lib "local.lib" tt\n.lib $MODELS/y.lib tt\n.lib $MODELS/y.lib ff\n'
    )

    def stage(**kwargs):
        return sim_staging.stage_netlist(
            str(deck), netlist_staged_name="netlist.cir", roots=(str(pdk),), **kwargs
        )

    assert sorted(stage().worker_libraries) == ["$MODELS/y.lib", f"{pdk}/x.lib"]
    assert stage(design_only=True).worker_libraries == ()


@pytest.mark.parametrize(
    ("parent", "child"),
    [
        ('.include "group.inc"\n+ tt', '.lib "/worker-pdk/x.lib"'),
        ('.lib "/worker-pdk/x.lib"\n.include "group.inc"', "+ tt"),
    ],
)
def test_continuation_crosses_a_library_include(tmp_path, monkeypatch, parent, child):
    runner, run, submitted, _, _ = _fleet(tmp_path, monkeypatch, "no_library")
    _upgrade_request(tmp_path)
    (tmp_path / "body.spice").write_text(CIRCUIT + ".lib a.lib tt\n")
    (tmp_path / "a.lib").write_text(f"* library\n.lib tt\n{parent}\n.endl tt\n")
    (tmp_path / "group.inc").write_text(child + "\n")
    monkeypatch.chdir(tmp_path)
    assert _finished(run())
    assert "/worker-pdk/x.lib" in _refused_resume(run, runner, submitted)


def test_incomplete_library_expansion_is_unverifiable():
    files = {"top": [".lib a tt"], "a": [".lib tt", '.include "b"'], "b": [".endl"]}
    assert unverified_libraries("top", files, include_limit=0) == (
        "a (cannot expand include 'b')",
    )
    files["b"] = ['.include "a"']
    assert unverified_libraries("top", files, include_limit=100) == (
        "a (cannot expand include 'a')",
    )
    files["a"] = [".lib ff", ".endl"]
    assert unverified_libraries("top", files, include_limit=100) == (
        "a (cannot verify section 'tt')",
    )


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        ([".incl\n"], ("top (cannot parse include '.incl')",)),
        ([".lib\n"], ("top (cannot parse library '.lib')",)),
        ([".lib worker.lib\n"], ("worker.lib",)),
        (['.lib " local.lib" tt\n'], (" local.lib",)),
        (['.lib "dir/../local.lib" tt\n'], ("dir/../local.lib",)),
        (['.incfoo "././local.lib"\n'], ()),
    ],
)
def test_scan_only_verifies_targets_proven_to_be_in_the_upload(lines, expected):
    files = {"top": lines, "local.lib": [".param rload=1k\n"]}
    assert unverified_libraries("top", files, include_limit=100) == expected


def test_unterminated_library_continuation_is_unverifiable():
    files = {"top": [".lib a tt"], "a": [".lib tt", ".lib " + "\\\\"]}
    assert unverified_libraries("top", files, include_limit=100) == (
        "a (unterminated library continuation)",
    )


@pytest.mark.parametrize(
    ("init", "inline"),
    [
        (("set ngbehavior=ps",), True),
        (("* set ngbehavior=ps",), False),
        (("*#set ngbehavior=ps",), True),
        (("  *#set ngbehavior=hsa; set ngbehavior=ps",), True),
        (("* comment", "  *#*#set ngbehavior=hsa; set ngbehavior=ps"), False),
        (("* comment\n  *#set ngbehavior=ps",), True),
        (("set ngbehavior=ps", "\t*#set ngbehavior=hsa"), False),
        (("set ngbehavior=ps", "  *#*#set ngbehavior=hsa"), True),
        (("set ngbehavior=ps", "set ngbehavior=hsa"), False),
        (("set ngbehavior=hsa\nset ngbehavior = 'LTA'",), True),
        (("set ngbehavior=ps; set ngbehavior=hsa",), False),
        (("set ngbehavior=ps", "unset ngbehavior"), False),
        (("set ngbehavior=ps", "unset *"), False),
        (("set ngbehavior=ps", "set ngbehavior"), False),
        (("set numdgt=7 ngbehavior=ps",), True),
        (("set ngbehavior=hsa ngbehavior=ps",), False),
        (("set ngbehavior=ps", "echo 'set ngbehavior=hsa'"), True),
        (("echo 'set ngbehavior=ps'",), False),
    ],
)
def test_ngspice_init_can_select_inline_libraries(init, inline):
    files = {"top": [".lib local.lib tt"], "local.lib": [".param rload=1k"]}
    assert unverified_libraries("top", files, include_limit=100, ngspice_init=init) == (
        () if inline else ("local.lib (cannot verify section 'tt')",)
    )


def test_worker_pin_can_activate_a_first_indented_command():
    # Section mode verifies tt. In inline mode ngspice tries to open a file "tt".
    files = {"top": [".lib local.lib tt"], "local.lib": [".lib tt", ".endl"]}
    assert unverified_libraries(
        "top", files, include_limit=100, ngspice_init=["  *#set ngbehavior=ps"]
    ) == ("top (cannot expand include 'tt')",)


def _write_worker_dependency_deck(root, form):
    pdk = root / "worker-pdk"
    library = pdk / "x.lib"
    target = library
    request_path = root / "request.json"
    request = json.loads(request_path.read_text())
    request["models"]["pdk_root"] = str(pdk)
    if form == "incl":
        target = pdk / "group.inc"
        card = f'.incl "{target}"'
    elif form in {"ps", "lt"}:
        request["options"] = {"ngspice_init": [f"set ngbehavior = '{form}'"]}
        section = " tt" if form == "lt" else ""
        card = f'.lib "{library}"{section}'
    else:
        continuation = "\\\\"
        (root / "local.lib").write_text(
            f"* library\n.lib tt\n* comment {continuation}\n"
            f'.lib {continuation}\n"{library}" tt\n.endl tt\n'
        )
        card = ".lib local.lib tt"
    request_path.write_text(json.dumps(request))
    (root / "body.spice").write_text(CIRCUIT + card + "\n")
    return str(target)


@pytest.mark.parametrize("form", ["incl", "ps", "lt", "backslash"])
@pytest.mark.parametrize(
    ("hosts", "cut_off"),
    [(1, False), (2, False), (2, True)],
    ids=["receipt", "completed", "interrupted"],
)
def test_unshipped_dependencies_refuse_automatic_reuse(
    tmp_path, monkeypatch, form, hosts, cut_off
):
    runner, run, submitted, _, _ = _fleet(
        tmp_path, monkeypatch, "no_library", hosts=hosts, cut_off=cut_off
    )
    target = _write_worker_dependency_deck(tmp_path, form)
    corners = run()["corners"]
    assert sum(corner["status"] == "pass" for corner in corners) == (
        2 if cut_off else 4
    )
    assert target in _refused_resume(run, runner, submitted)


def test_relative_alias_of_shipped_library_resumes_finished_run(tmp_path, monkeypatch):
    runner, run, submitted, _, _ = _fleet(tmp_path, monkeypatch, "no_library")
    (tmp_path / "body.spice").write_text(
        CIRCUIT + '.lib local.lib ss\n.lib "./local.lib" tt // load\n'
    )
    (tmp_path / "local.lib").write_text(
        "* library\n.lib ss\n.param slow=1\n.endl ss\n"
        ".lib tt\n.param rload=1k\n.endl tt\n"
    )
    assert _finished(run())
    submitted.clear()
    runner.calls.clear()
    assert _reused(run(resume=True)) == 4
    assert submitted == [] and runner.calls == []


def test_effective_init_preserves_shipped_library_resume(tmp_path, monkeypatch):
    runner, run, submitted, _, _ = _fleet(
        tmp_path, monkeypatch, "shipped", cut_off=True
    )
    request_path = tmp_path / "request.json"
    request = json.loads(request_path.read_text())
    request["options"] = {"ngspice_init": ["set ngbehavior=ps", "set ngbehavior=hsa"]}
    request_path.write_text(json.dumps(request))

    assert run()["environment"]["remote"]["unrun_units"] == 2
    assert _reused(run(resume=True)) == 2

    submitted.clear()
    runner.calls.clear()
    assert _reused(run(resume=True)) == 4
    assert submitted == [] and runner.calls == []


def _upgrade_request(root):
    path = root / "request.json"
    request = json.loads(path.read_text())
    request["models"]["pdk_root"] = "/worker-pdk"
    request["batch"]["provision_script_path"] = "./batch-fleet-provision.sh"
    path.write_text(json.dumps(request))


def _upgrade_deck(root, form):
    # The first card changes discovery order if the reuse scan also stages files.
    (root / "body.spice").write_text(
        CIRCUIT
        + "R2 out 0 {rload}\n"
        + ".lib a.lib tt // nominal load\n.lib b.lib tt\n.lib a.lib ss\n"
    )
    load = '.lib "/worker-pdk/x.lib" tt' if form == "worker" else ".param rload=1k"
    (root / "a.lib").write_text(
        f"* library A\n.lib tt\n{load}\n.endl tt\n.lib ss\n.param rs=2k\n.endl ss\n"
    )
    (root / "b.lib").write_text("* library B\n.lib tt\n.param rb=3k\n.endl tt\n")
    _upgrade_request(root)


@pytest.mark.parametrize("form", ["worker", "shipped"])
@pytest.mark.parametrize("kind", ["receipt", "shards"])
@pytest.mark.parametrize("action", ["attach", "resume"])
def test_upgrade_collects_the_original_jobs(tmp_path, monkeypatch, form, kind, action):
    """The fixtures are actual submit-only records from merge base 1fd958695."""
    hosts = 1 if kind == "receipt" else 2
    runner, run, submitted, out, _ = _fleet(
        tmp_path, monkeypatch, "no_library", hosts=hosts
    )
    monkeypatch.chdir(tmp_path)
    _upgrade_deck(tmp_path, form)
    fixture = (
        Path(__file__).parent
        / "fixtures"
        / "sim_batch_worker_library"
        / f"{form}-{kind}.json"
    )
    out.mkdir()
    record = json.loads(fixture.read_bytes())
    if kind == "receipt":
        path = out / sb.BATCH_RECEIPT_FILENAME
        target = record["job_id"]
        jobs = {target}
    else:
        path = out / sb.BATCH_SHARDS_FILENAME
        target = str(path)
        jobs = {row["job_id"] for row in record["shards"]}
        request = json.loads((tmp_path / "request.json").read_text())
        points = {p.corner_id: p for p in sim.expand_corners(request["corners"], [])}
        for row in record["shards"]:
            runner.outputs_by_job[row["job_id"]] = {
                "report.json": _sim_report(points=[points[u] for u in row["units"]])
            }
    path.write_bytes(fixture.read_bytes())

    if action == "resume" and form == "worker":
        assert "/worker-pdk/x.lib" in _refused_resume(run, runner, submitted)
        return

    report = run(attach_job_id=target) if action == "attach" else run(resume=True)
    assert _finished(report)
    remote = report["environment"]["remote"]
    collected = (
        {remote["job_id"]} if hosts == 1 else {row["job_id"] for row in remote["fleet"]}
    )
    assert collected == jobs
    assert _launches(runner) == []
