"""``klt lvs``/``klt drc --portable-paths`` under a relocated checkout
(issue #9514).

The opt-in rewrite walks the *returned* report by value -- every
absolute-path string becomes the ``{path, scope}`` envelope, a
``$PDK_ROOT/`` token or a portable string -- and measured each value against
the nearest ``.git`` above the request (``klt lvs``) or the layout
(``klt drc``). For a sandbox copy staged at
``<repo>/loom-nt/<id>/<run>/baseline/`` -- no ``.git`` of its own, beneath a
repository that excludes it -- that is the unrelated repository, so a
rewritten path carried the sandbox prefix under ``scope: "repo"``: the defect
#9457 fixed for the ``file``/``layout`` envelopes and #9510 for ``klt
place-and-route --portable-paths``, left in the two verbs whose walk named no
artifacts directory. Both now make the same root choice: git decides each
*input*; the run's artifacts (``klt lvs``'s kept extracted netlist under
``.klt/lvs/``, ``klt drc``'s retained ``deck_artifacts.dir``) follow the
request's directory.

Real repositories throughout; the ``klayout`` launches are the suite's own
scripted stand-in, so every ``git`` probe runs for real.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from helpers import lvs_runset_fixtures as fx
from helpers.drc_portable_fixtures import (
    drc_argv,
    mkdir,
    run_json,
    scripted_klayout_exe,
    write_deck,
    write_gds,
)
from klayout_tools import env_provenance
from klayout_tools.drc_rerun_replay import rerun_result as drc_rerun_result
from klayout_tools.extract import run_extract
from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_replay import rerun_with_conversion_paths
from test_drc_klayout_engine import _EDGE_PAIR_RDB
from test_lvs import SKY130_INV, _gate_level_replay_request
from test_sim_relocated_checkout import _git, _relocated, _repo

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="requires git")

_EXTERNAL = {"path": None, "scope": "external"}

#: The sandbox prefix the issue reports, beneath the unrelated repository.
_PREFIX = "loom-nt/h/run/baseline/"


# --------------------------------------------------------------------------- #
# `klt lvs`
# --------------------------------------------------------------------------- #


def _lvs(directory: Path) -> dict:
    """The default engine on the packaged sky130 deck over the suite's
    inverter GDS, copied into ``directory`` so the kept extracted netlist
    lands under it."""
    layout = directory / SKY130_INV.name
    shutil.copyfile(SKY130_INV, layout)
    extracted = run_extract(str(layout), "sky130", output=str(directory / "ref.spice"))
    request = directory / "request.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"file": layout.name, "deck": "sky130"},
                "reference": {"netlist": "ref.spice", "top": extracted["top"]},
                "options": {"keep_extracted": True},
                "portable_paths": True,
            }
        )
    )
    return run_lvs(str(request))


def _lvs_gate_level(directory: Path) -> dict:
    """A gate-level reference whose pin-order file is a request input."""
    request = json.loads(_gate_level_replay_request(directory, with_library=False))
    request["portable_paths"] = True
    document = directory / "request.json"
    document.write_text(json.dumps(request))
    return run_lvs(str(document))


def _lvs_runset(monkeypatch, directory: Path) -> dict:
    """The ``klayout-runset`` engine behind its fake binary: every other
    subprocess -- git included -- runs for real."""
    scratch = directory.parent / "fake-bin"
    scratch.mkdir(exist_ok=True)
    fx.install_fake_klayout(monkeypatch, scratch)
    document = directory / "request.json"
    document.write_text(fx.request(directory, 1, portable_paths=True))
    return run_lvs(str(document))


def test_lvs_relocated_report_is_wholly_external(tmp_path):
    """Before the fix ``environment.extracted_netlist`` read ``{"path":
    "loom-nt/h/run/baseline/.klt/lvs/<top>.spice", "scope": "repo"}``: the
    run's one artifact, rebased on the unrelated repository."""
    _repo_, baseline = _relocated(tmp_path)

    report = _lvs(baseline)

    assert report["status"] == "match"
    assert report["environment"]["extracted_netlist"] == _EXTERNAL
    assert (baseline / ".klt" / "lvs").is_dir()
    assert _PREFIX not in json.dumps(report)


def test_lvs_relocated_input_string_is_external(tmp_path):
    """The walk's other side: a caller-supplied pin-order file is an input
    the sandbox holds, so it names nothing in the checkout either."""
    _repo_, baseline = _relocated(tmp_path)

    report = _lvs_gate_level(baseline)

    assert report["status"] == "match"
    assert report["reference_conversion"]["pin_order_files"] == [_EXTERNAL]


def test_lvs_runset_relocated_report_is_wholly_external(tmp_path, monkeypatch):
    """The ``klayout-runset`` engine shares ``_finish_response``, so its
    absolute ``layout``/``reference``/``deck_file`` strings follow too."""
    _repo_, baseline = _relocated(tmp_path)

    report = _lvs_runset(monkeypatch, baseline)

    assert report["layout"] == _EXTERNAL
    assert report["reference"] == _EXTERNAL
    assert report["deck_file"] == _EXTERNAL
    assert _PREFIX not in json.dumps(report)


def test_lvs_plain_checkout_keeps_every_path_byte_for_byte(tmp_path):
    """The previous root choice's own answer, spelled out: an untracked,
    un-ignored design keeps its repo-relative fields, and the ignored
    ``.klt/`` artifact keeps its handle -- the run's directory is not
    excluded, so the output follows it whatever git says about ``.klt/``."""
    repo = _repo(tmp_path / "repo", gitignore=".klt/\n")

    report = _lvs(repo)

    previous = env_provenance.find_repo_root(repo)
    top = SKY130_INV.stem
    assert report["environment"]["extracted_netlist"] == {
        "path": f".klt/lvs/{top}.spice",
        "scope": "repo",
    }
    for field, name in (
        (report["layout"], SKY130_INV.name),
        (report["reference"], "ref.spice"),
    ):
        assert field == env_provenance.repo_relative_path(
            repo / name, repo_root=previous
        )
        assert field["scope"] == "repo"


def test_lvs_ignored_input_in_an_ordinary_checkout_is_external(tmp_path):
    """The one change of heart in an ordinary checkout, the one #9460 made
    for ``klt sim``: a pin-order file under an ignored ``build/`` is not
    content the repository vouches for, while the request beside it keeps
    its root."""
    repo = _repo(tmp_path / "repo", gitignore="build/\n.klt/\n")
    (repo / "build").mkdir()
    request = json.loads(_gate_level_replay_request(repo, with_library=False))
    moved = repo / "build" / "all_cells.spice"
    (repo / "all_cells.spice").rename(moved)
    request["reference"]["pin_order_files"] = [str(moved)]
    request["portable_paths"] = True
    document = repo / "request.json"
    document.write_text(json.dumps(request))

    report = run_lvs(str(document))

    assert report["status"] == "match"
    assert report["reference_conversion"]["pin_order_files"] == [_EXTERNAL]
    assert report["reference"] == {"path": "ref.v", "scope": "repo"}


@pytest.mark.parametrize("relocated", [True, False], ids=["relocated", "plain"])
def test_lvs_replay_rewrites_its_fresh_report_by_the_same_rule(tmp_path, relocated):
    """``--check --rerun`` brings its fresh report into the committed one's
    path convention through the same walk (``lvs_replay``), so it names the
    same artifacts directory: the tracked pin-order file it resolved keeps
    its path, and the report's own ``.klt/lvs/`` follows the report's
    directory -- ``external`` where that directory is excluded, never the
    prefix the original run no longer writes."""
    if relocated:
        repo, directory = _relocated(tmp_path)
    else:
        repo = directory = _repo(tmp_path / "repo", gitignore=".klt/\n")
    pins = repo / "pins.spice"
    pins.write_text("* pins\n")
    _git("-C", str(repo), "add", "pins.spice")
    _git("-C", str(repo), "commit", "-qm", "pins")
    report_dir = directory if relocated else directory / "reports"
    report_dir.mkdir(exist_ok=True)
    committed = {
        "reference_conversion": {
            "pin_order_files": [{"path": "pins.spice", "scope": "repo"}]
        }
    }
    request = {
        "reference": {
            "form": "gate-level-verilog",
            "pin_order_files": committed["reference_conversion"]["pin_order_files"],
        }
    }
    extracted = report_dir / ".klt" / "lvs" / "top.spice"

    def run(reconstructed: dict) -> dict:
        return {
            "reference_conversion": {"pdk": None, "pin_order_files": [str(pins)]},
            "environment": {"extracted_netlist": str(extracted)},
        }

    fresh = rerun_with_conversion_paths(
        request, committed, str(report_dir / "lvs.json"), run
    )

    assert fresh["reference_conversion"]["pin_order_files"] == [
        {"path": "pins.spice", "scope": "repo"}
    ]
    assert fresh["environment"]["extracted_netlist"] == (
        _EXTERNAL
        if relocated
        else {"path": "reports/.klt/lvs/top.spice", "scope": "repo"}
    )


# --------------------------------------------------------------------------- #
# `klt drc`
# --------------------------------------------------------------------------- #


def _drc_inputs(directory: Path) -> tuple[str, str, str, str, str]:
    """``(layout, deck, binary, negative control, artifacts dir)`` under
    ``directory``."""
    return (
        write_gds(directory / "top.gds"),
        write_deck(directory / "decks" / "rules.drc"),
        scripted_klayout_exe(directory / "pinned" / "klayout", _EDGE_PAIR_RDB),
        write_gds(directory / "bad.gds"),
        str(mkdir(directory / "evidence" / "native")),
    )


def _drc(capsys, inputs, *extra) -> dict:
    layout, deck, exe, control, artifacts = inputs
    _, report = run_json(
        capsys,
        drc_argv(
            layout,
            deck,
            exe,
            "--portable-paths",
            "--negative-control",
            control,
            "--keep-deck-artifacts",
            artifacts,
            *extra,
        ),
    )
    return report


def _drc_path_leaves(report: dict) -> dict:
    return {
        "deck": report["deck"],
        "deck_artifacts.dir": report["deck_artifacts"]["dir"],
        "negative_control.file": report["negative_control"]["file"],
    }


def test_drc_relocated_report_carries_no_sandbox_prefix(tmp_path, capsys):
    """Before the fix each leaf read ``loom-nt/h/run/baseline/<path>``: the
    deck repo-relative to the unrelated repository, the retained-files
    directory likewise, the control a ``scope: "repo"`` envelope under it."""
    _repo_, baseline = _relocated(tmp_path)

    report = _drc(capsys, _drc_inputs(baseline))

    assert _drc_path_leaves(report) == {
        "deck": "rules.drc",
        "deck_artifacts.dir": "native",
        "negative_control.file": _EXTERNAL,
    }
    assert report["file"] == _EXTERNAL
    assert _PREFIX not in json.dumps(report)


def test_drc_relocated_crosscheck_file_is_its_basename(tmp_path, capsys):
    """The ``--engine both`` envelope's own ``file`` is the layout, a string
    the schema types ``string``: outside every checkout that vouches for it,
    it is its basename, as a deck outside the repository always was."""
    _repo_, baseline = _relocated(tmp_path)
    layout, deck, exe, _control, _artifacts = _drc_inputs(baseline)

    code, report = run_json(
        capsys,
        [
            "drc",
            layout,
            "--engine",
            "both",
            "--deck",
            "sky130",
            "--deck-file",
            deck,
            "--klayout-binary",
            exe,
            "--portable-paths",
        ],
    )

    assert code == 3
    assert report["file"] == "top.gds"
    assert report["reports"]["native"]["deck"] == "rules.drc"
    assert report["reports"]["native"]["file"] == _EXTERNAL
    assert _PREFIX not in json.dumps(report)


def test_drc_plain_checkout_keeps_every_path_byte_for_byte(tmp_path, capsys):
    """The previous root choice's own answer, spelled out: the deck, the
    control and the retained-files directory are repo-relative exactly as
    the nearest-``.git`` root wrote them."""
    repo = _repo(tmp_path / "repo")

    report = _drc(capsys, _drc_inputs(repo))

    assert _drc_path_leaves(report) == {
        "deck": "decks/rules.drc",
        "deck_artifacts.dir": "evidence/native",
        "negative_control.file": {"path": "bad.gds", "scope": "repo"},
    }
    assert report["file"] == {"path": "top.gds", "scope": "repo"}


def test_drc_ignored_artifacts_directory_keeps_its_handle(tmp_path, capsys):
    """An output is judged by the layout's directory, not its own ignore
    status: the conventional ignored ``.klt/`` keeps its handle."""
    repo = _repo(tmp_path / "repo", gitignore=".klt/\n")
    inputs = _drc_inputs(repo)
    inputs = (*inputs[:-1], str(mkdir(repo / ".klt" / "drc")))

    report = _drc(capsys, inputs)

    assert report["deck_artifacts"]["dir"] == ".klt/drc"


def test_drc_ignored_inputs_in_an_ordinary_checkout_are_external(tmp_path, capsys):
    """The one change of heart in an ordinary checkout: a deck and a control
    under an ignored ``build/`` are not content the repository vouches for,
    so each falls back to the form of a path outside it."""
    repo = _repo(tmp_path / "repo", gitignore="build/\n")
    (repo / "build").mkdir()
    deck = write_deck(repo / "build" / "decks" / "rules.drc")
    control = write_gds(repo / "build" / "bad.gds")

    report = _drc(
        capsys,
        (
            write_gds(repo / "top.gds"),
            deck,
            scripted_klayout_exe(repo / "pinned" / "klayout", _EDGE_PAIR_RDB),
            control,
            str(mkdir(repo / "evidence" / "native")),
        ),
    )

    assert _drc_path_leaves(report) == {
        "deck": "rules.drc",
        "deck_artifacts.dir": "evidence/native",
        "negative_control.file": _EXTERNAL,
    }
    assert report["file"] == {"path": "top.gds", "scope": "repo"}


def test_drc_rerun_rewrites_its_fresh_report_by_the_same_rule(tmp_path, capsys):
    """``--check --rerun`` brings its fresh report into the committed one's
    path convention through ``portable_report`` again (``drc_rerun_replay``):
    the raw report of the same run comes out as the original wrote it."""
    _repo_, baseline = _relocated(tmp_path)
    inputs = _drc_inputs(baseline)
    committed = _drc(capsys, inputs)
    layout, deck, exe, control, artifacts = inputs
    _, raw = run_json(
        capsys,
        drc_argv(
            layout,
            deck,
            exe,
            "--negative-control",
            control,
            "--keep-deck-artifacts",
            artifacts,
        ),
    )
    assert raw["deck"] == deck

    result = drc_rerun_result(
        str(baseline / "drc.json"),
        committed,
        raw,
        input_path=layout,
    )

    assert _drc_path_leaves(result["fresh"]) == _drc_path_leaves(committed)
    assert not {
        "deck",
        "deck_artifacts",
        "negative_control",
    } & {item["field"] for item in result["drift"]}
