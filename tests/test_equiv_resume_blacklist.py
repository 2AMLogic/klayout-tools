"""Tests for the ``--resume`` blacklist check on committed stage-1 records
(issue #10975).

:func:`klayout_tools.equiv_stage.load_committed_stage1` reads the committed
netlist whenever a record's ``blacklist`` is not empty, and discards the
record when a blacklisted name is a top-level port of its ``gold`` module,
or when those ports cannot be established at all. The live cut-point
refinement loop never blacklists a port -- it asks ``_parse_module_ports`` --
so such a record can only come from a build whose port parser missed a
declaration (the ``signed`` port of issue #10963), and the ``all_proven``
classification beside it is exactly the false ``"equivalent"`` the parser
fix corrected. No fingerprint of the request can show this: the request did
not change, the parser did. The record's own ``blacklist`` contradicts the
port list of the netlist committed beside it.

Three tiers, like ``tests/test_equiv_resume.py`` (whose RTL sources, logs
and request helpers this module reuses, the way ``test_equiv_stage1_timeout.py``
reuses ``test_equiv_transition.py``'s):

- **Pure unit tests** (no subprocess): the loader's rejection table for the
  new check -- a blacklisted port on an ``all_proven`` and on an
  ``unproven_cells`` record, each way the ports can fail to be established
  (netlist missing, unreadable, a parser error, no ports for ``gold``), and
  the two adoptions that must not change (internal wires only; an empty
  ``blacklist``, which never consults the netlist).
- **Deterministic mocked tests**: through the full ``run_equiv(resume=True)``
  pipeline, a record doctored to blacklist a port is discarded with the
  ``resume_stage_record_discarded`` warning, stage 1 re-runs, and the fresh
  commit replaces the doctored record.
- **Real-Yosys integration tests**: against a real Yosys-written netlist, an
  internal-wire ``blacklist`` is adopted with no Yosys run, and the same
  record with one top-level port added is discarded and re-run back to the
  control run's verdict.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import _paths as paths_module
from klayout_tools import equiv, equiv_stage
from klayout_tools._report_verify import strip_keys
from klayout_tools.equiv import EquivError, run_equiv
from test_equiv_resume import (
    _ALL_PROVEN_LOG,
    _SEQ_GATE_DFF_RTL_BUFFERED,
    _SEQ_GATE_RENAMED_INTERNAL_RTL,
    _SEQ_GOLD_DFF_RTL,
    _SEQ_GOLD_RENAMED_INTERNAL_RTL,
    _UNPROVEN_LOG,
    HAVE_YOSYS,
    _count_script_calls,
    _equiv_dir,
    _mock_yosys_run,
    _record_path,
    _RecordingYosys,
    _seq_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.fixture(autouse=True)
def _bare_name_binary_resolution(monkeypatch):
    """Resolve ``yosys``/``iverilog``/``vvp`` to their bare names, so the
    mocked test's ``yosys -s`` script contract holds on a host with none of
    them installed -- the identically-named autouse fixture of
    ``test_equiv_resume.py``, whose docstring gives the rationale."""

    real_which = shutil.which

    def fake_which(cmd, *args, **kwargs):
        if cmd in ("yosys", "iverilog", "vvp"):
            return cmd
        return real_which(cmd, *args, **kwargs)

    monkeypatch.setattr(paths_module.shutil, "which", fake_which)


# --------------------------------------------------------------------------- #
# Fixtures: stage-1 netlists in the shape Yosys's `write_verilog -noattr`
# emits them -- `gate` first, then the `gold` module whose block alone the
# port parser reads.
# --------------------------------------------------------------------------- #

# The #1353 miniature's: `n1` is an internal wire of both modules, and every
# other name in a `gold` header is a top-level port.
_MINIATURE_NETLIST = """\
module gate(clk, rst, a, b, c, y, z);
  input clk;
  wire clk;
  output y;
  reg y;
  wire n1;
  assign n1 = ~ (a & b);
endmodule

module gold(clk, rst, a, b, c, y, z);
  input clk;
  wire clk;
  input rst;
  wire rst;
  input a;
  wire a;
  input b;
  wire b;
  input c;
  wire c;
  output y;
  reg y;
  output z;
  reg z;
  wire n1;
  assign n1 = a & b;
endmodule
"""

_DFF_NETLIST = """\
module gold(clk, rst, a, b, q);
  input clk;
  wire clk;
  input rst;
  wire rst;
  input [3:0] a;
  wire [3:0] a;
  input [3:0] b;
  wire [3:0] b;
  output [3:0] q;
  reg [3:0] q;
  wire [3:0] sum;
endmodule
"""

_CLASSIFICATIONS = ("all_proven", "unproven_cells")

#: Fields a resumed run may differ in from its control run by construction:
#: wall clock, the additive ``resume`` block, and the diagnostics list, which
#: :func:`_assert_same_verdict` compares on its own -- a discard warning,
#: when there is one, comes first.
_RUN_SCOPED_FIELDS = frozenset({"elapsed_s", "resume", "diagnostics", "attempt_dir"})


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _netlist_path(tmp_path: Path) -> str:
    return str(Path(_equiv_dir(tmp_path)) / "equiv_seq_netlist.v")


def _commit_record(
    tmp_path: Path,
    *,
    classification: str,
    blacklist: list[str],
    netlist: str | bytes | None = _MINIATURE_NETLIST,
) -> None:
    """Write a fingerprint-``"fp"`` stage record beside a log that
    corroborates ``classification``, and the stage-1 netlist ``netlist``
    (``str`` or raw ``bytes``; ``None`` leaves it absent)."""
    out_dir = Path(_equiv_dir(tmp_path))
    out_dir.mkdir(parents=True, exist_ok=True)
    log = _ALL_PROVEN_LOG if classification == "all_proven" else _UNPROVEN_LOG
    (out_dir / "equiv_seq_stage1.log").write_text(log, encoding="utf-8")
    if netlist is not None:
        if isinstance(netlist, bytes):
            Path(_netlist_path(tmp_path)).write_bytes(netlist)
        else:
            Path(_netlist_path(tmp_path)).write_text(netlist, encoding="utf-8")
    (out_dir / "stage1.commit.json").write_text(
        json.dumps(
            {
                "stage": 1,
                "fingerprint": "fp",
                "partial": False,
                "classification": classification,
                "blacklist": blacklist,
                "refinements": 1 if blacklist else 0,
            }
        ),
        encoding="utf-8",
    )


def _load(tmp_path: Path) -> tuple[dict | None, str | None]:
    return equiv_stage.load_committed_stage1(
        _record_path(tmp_path),
        "fp",
        log_path=str(Path(_equiv_dir(tmp_path)) / "equiv_seq_stage1.log"),
        netlist_path=_netlist_path(tmp_path),
    )


def _read_record(tmp_path: Path) -> dict:
    return json.loads(Path(_record_path(tmp_path)).read_text(encoding="utf-8"))


def _doctor_blacklist(tmp_path: Path, blacklist: list[str]) -> None:
    """Rewrite only the committed record's ``blacklist`` -- what a build whose
    port parser missed a port would have committed for an unchanged request,
    with the fingerprint and every other field left exactly as committed."""
    record = _read_record(tmp_path)
    record["blacklist"] = sorted(blacklist)
    Path(_record_path(tmp_path)).write_text(json.dumps(record), encoding="utf-8")


def _recording_mock_yosys_run(run_stdout: str):
    """``_mock_yosys_run`` plus the list of ``yosys -s`` scripts it answered."""
    inner = _mock_yosys_run(run_stdout=run_stdout)
    scripts: list[str] = []

    def _run(cmd, **kwargs):
        if cmd[:2] == ["yosys", "-s"]:
            scripts.append(cmd[2])
        return inner(cmd, **kwargs)

    return _run, scripts


def _codes(report: dict) -> list[str]:
    return [diagnostic["code"] for diagnostic in report["diagnostics"]]


def _assert_same_verdict(resumed: dict, control: dict) -> None:
    """Outside :data:`_RUN_SCOPED_FIELDS` the envelopes match, and the resumed
    run's diagnostics end with the control run's own, byte-identical."""
    assert strip_keys(resumed, _RUN_SCOPED_FIELDS) == strip_keys(
        control, _RUN_SCOPED_FIELDS
    )
    own = len(control["diagnostics"])
    resumed_diags = resumed["diagnostics"]
    assert resumed_diags[len(resumed_diags) - own :] == control["diagnostics"]


# --------------------------------------------------------------------------- #
# Pure unit tests: the loader's blacklist rejection table (no subprocess)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("classification", _CLASSIFICATIONS)
def test_blacklist_naming_a_port_discards_the_record(tmp_path, classification):
    """A blacklisted name that is a top-level port of the committed netlist's
    ``gold`` module discards the record, whichever classification it carries:
    the refinement loop never drops a port, so the record contradicts the
    netlist committed beside it. The reason names the port, not the internal
    wire blacklisted beside it."""
    _commit_record(tmp_path, classification=classification, blacklist=["n1", "y"])

    record, reason = _load(tmp_path)

    assert record is None
    assert reason is not None
    assert "blacklist names top-level port(s) 'y'" in reason
    assert "'n1'" not in reason


def test_every_blacklisted_port_is_named(tmp_path):
    """All the offending names are reported, sorted, so the warning alone says
    which obligations the old build dropped."""
    _commit_record(tmp_path, classification="all_proven", blacklist=["z", "n1", "y"])

    _, reason = _load(tmp_path)

    assert reason is not None
    assert "top-level port(s) 'y', 'z'" in reason


def test_rtlil_escape_cannot_hide_a_blacklisted_port_from_resume(tmp_path):
    _commit_record(
        tmp_path,
        classification="all_proven",
        blacklist=[r"\0sig"],
        netlist=(
            "module gold(clk, \\0sig );\n  input clk;\n  output \\0sig ;\nendmodule\n"
        ),
    )

    record, reason = _load(tmp_path)

    assert record is None
    assert reason is not None and "blacklist names top-level port(s)" in reason


@pytest.mark.parametrize("classification", _CLASSIFICATIONS)
@pytest.mark.parametrize(
    ("case", "netlist"),
    [
        pytest.param("missing", None, id="missing"),
        # Not UTF-8: no port parser can decode it.
        pytest.param(
            "unreadable", b"\xff\xfe\x00m\x00o\x00d\x00u\x00l\x00e", id="unreadable"
        ),
        pytest.param("no_gold_module", "module gate(clk);\n  input clk;\nendmodule\n"),
        pytest.param("gold_without_ports", "module gold();\nendmodule\n"),
    ],
)
def test_blacklist_record_is_discarded_when_the_netlist_cannot_supply_ports(
    tmp_path, classification, case, netlist
):
    """A non-empty blacklist whose ports cannot be read from the committed
    netlist is discarded too: an unchecked blacklist is exactly what made the
    record untrustworthy, so stage 1 re-runs rather than adopt it."""
    _commit_record(
        tmp_path, classification=classification, blacklist=["wide"], netlist=netlist
    )

    record, reason = _load(tmp_path)

    assert record is None
    assert reason is not None
    assert "netlist" in reason


@pytest.mark.parametrize("classification", _CLASSIFICATIONS)
def test_blacklist_record_is_discarded_on_a_parser_error(
    tmp_path, monkeypatch, classification
):
    """A port parser that refuses the netlist -- a header port whose
    declaration it cannot read, the error the ``signed``-port fix raises --
    is another way the ports cannot be established. It must surface as a
    discard naming the parser's own message, never as a failed run."""
    _commit_record(tmp_path, classification=classification, blacklist=["o"])

    def _unreadable_declaration(netlist_path, module_name):
        raise EquivError(
            f"could not read the declaration of port(s) o of module "
            f"'{module_name}' in generated netlist '{netlist_path}'"
        )

    monkeypatch.setattr(equiv_stage, "_parse_module_ports", _unreadable_declaration)

    record, reason = _load(tmp_path)

    assert record is None
    assert reason is not None
    assert "blacklist" in reason
    assert "could not read the declaration of port(s) o" in reason


@pytest.mark.parametrize("classification", _CLASSIFICATIONS)
def test_internal_wire_blacklist_is_adopted(tmp_path, classification):
    """A blacklist of internal wires -- including a name the netlist does not
    carry at all, which is therefore not a port -- is what an honest
    refinement commits, and is adopted as before."""
    _commit_record(tmp_path, classification=classification, blacklist=["n1", "sum"])

    record, reason = _load(tmp_path)

    assert reason is None
    assert record is not None
    assert record["classification"] == classification
    assert record["blacklist"] == ["n1", "sum"]


def test_empty_blacklist_is_adopted_without_a_netlist(tmp_path):
    """An empty ``blacklist`` cannot contradict any port list, so the netlist
    is not consulted: an ``all_proven`` record is still adopted without one,
    exactly as before this check existed."""
    _commit_record(tmp_path, classification="all_proven", blacklist=[], netlist=None)

    record, reason = _load(tmp_path)

    assert reason is None
    assert record is not None


def test_empty_blacklist_never_opens_the_netlist(tmp_path, monkeypatch):
    """An ``unproven_cells`` record still needs the netlist on disk (stage 2's
    input), but with an empty ``blacklist`` the port parser is never run."""

    def _unexpected(netlist_path, module_name):
        raise AssertionError("an empty blacklist must not consult the netlist")

    monkeypatch.setattr(equiv_stage, "_parse_module_ports", _unexpected)
    _commit_record(
        tmp_path,
        classification="unproven_cells",
        blacklist=[],
        netlist=b"\xff\xfe",  # present, but no parser could read it
    )

    record, reason = _load(tmp_path)

    assert reason is None
    assert record is not None


# --------------------------------------------------------------------------- #
# Deterministic mocked tests: the discard through the full pipeline
# --------------------------------------------------------------------------- #


def test_resume_discards_a_port_blacklisting_record_and_reruns_stage1(
    tmp_path, monkeypatch
):
    """The acceptance criterion through ``run_equiv``: a committed record
    whose blacklist names a top-level port is never verdict-bearing. The
    envelope carries the ``resume_stage_record_discarded`` warning, stage 1
    re-runs exactly once, the verdict is the live run's, and the live run's
    own commit replaces the doctored record."""
    request_path = _seq_request(
        tmp_path, gold=_SEQ_GOLD_DFF_RTL, gate=_SEQ_GATE_DFF_RTL_BUFFERED
    )
    mock_run, scripts = _recording_mock_yosys_run("Equivalence successfully proven!\n")
    monkeypatch.setattr(equiv.subprocess, "run", mock_run)

    # The first run commits the record the next resume is offered.
    run_equiv(request_path, resume=True)
    assert _read_record(tmp_path)["blacklist"] == []
    # A build whose port parser missed `q` would have committed that port as
    # a blacklisted wire, beside the same netlist.
    _doctor_blacklist(tmp_path, ["q"])
    Path(_netlist_path(tmp_path)).write_text(_DFF_NETLIST, encoding="utf-8")
    scripts.clear()

    resumed = run_equiv(request_path, resume=True)

    attempt_dir = Path(resumed["artifacts"]["attempt_dir"])
    assert scripts == [str(attempt_dir / "equiv_seq_stage1.ys")], (
        "stage 1 must re-run exactly once"
    )
    assert resumed["resume"] == {
        "resumed_stage": 0,
        "record_path": _record_path(tmp_path),
    }
    assert _codes(resumed) == ["resume_stage_record_discarded"]
    assert "top-level port(s) 'q'" in resumed["diagnostics"][0]["message"]
    assert resumed["status"] == "equivalent"
    assert _read_record(tmp_path)["blacklist"] == []


# --------------------------------------------------------------------------- #
# Real-Yosys integration tests: the check against a real stage-1 netlist
# --------------------------------------------------------------------------- #


def _run_miniature(tmp_path: Path) -> tuple[str, dict]:
    """Run the #1353 miniature for real: stage 1 converges only after its
    refinement loop blacklists the internal wire ``n1``, so the committed
    record carries the non-empty blacklist ``["n1"]``."""
    request_path = _seq_request(
        tmp_path,
        gold=_SEQ_GOLD_RENAMED_INTERNAL_RTL,
        gate=_SEQ_GATE_RENAMED_INTERNAL_RTL,
    )
    control = run_equiv(request_path)
    assert control["status"] == "equivalent"
    assert _codes(control) == ["equiv_cutpoint_refinement"]
    assert _read_record(tmp_path)["blacklist"] == ["n1"]
    return request_path, control


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
def test_resume_adopts_an_internal_wire_blacklist_from_a_real_netlist(
    tmp_path, monkeypatch
):
    """The adoption that must not change, against Yosys's own netlist: the
    parser reads ``n1`` as a wire and every header name it does read as a
    port, so the record is adopted without a single Yosys run."""
    request_path, control = _run_miniature(tmp_path)
    recorder = _RecordingYosys()
    monkeypatch.setattr(equiv.subprocess, "run", recorder)

    resumed = run_equiv(request_path, resume=True)

    assert _count_script_calls(recorder) == 0
    assert resumed["resume"]["resumed_stage"] == 1
    assert _codes(resumed) == ["equiv_cutpoint_refinement"]
    _assert_same_verdict(resumed, control)


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
def test_resume_discards_a_port_blacklist_from_a_real_netlist(tmp_path, monkeypatch):
    """The same record with one top-level port added to its blacklist: the
    discard fires on Yosys's own netlist, stage 1 re-runs, and the envelope
    is the control run's behind the discard warning."""
    request_path, control = _run_miniature(tmp_path)
    _doctor_blacklist(tmp_path, ["n1", "y"])
    recorder = _RecordingYosys()
    monkeypatch.setattr(equiv.subprocess, "run", recorder)

    resumed = run_equiv(request_path, resume=True)

    assert resumed["resume"]["resumed_stage"] == 0
    assert _count_script_calls(recorder) >= 1, "stage 1 must re-run"
    assert _codes(resumed) == [
        "resume_stage_record_discarded",
        "equiv_cutpoint_refinement",
    ]
    assert "top-level port(s) 'y'" in resumed["diagnostics"][0]["message"]
    assert _read_record(tmp_path)["blacklist"] == ["n1"]
    _assert_same_verdict(resumed, control)
