"""A failed ABC run names the module and ABC's cause (issue #12100).

A constrained run ``tee``s its ``abc`` pass into ``<top>_abc.log``, so Yosys's
``ERROR:`` line and module banners are only there; an unconstrained run has
them on the process streams. ABC's own stderr reaches the process either way.
The stream shapes below are trimmed from Yosys 0.67 / ABC 1.01 output, except
the ``no fanout`` one, which is the reporter's.
"""

from __future__ import annotations

import json
import shutil

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from helpers.subprocess_fakes import fake_completed
from klayout_tools import synthesize, synthesize_abc_stages
from klayout_tools._yosys_error_messages import synthesis_error_message
from klayout_tools.cli import main
from klayout_tools.synthesize import SynthesizeError
from test_synthesize import _stub_yosys_success, _write_request
from test_synthesize_genlib import (
    _BUF,
    _CORNER,
    _INV,
    _LIBRARY,
    _NAND2,
    _NOR2,
    _liberty,
)
from test_synthesize_genlib import (
    tmp_path as tmp_path,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_ERROR = "ERROR: ABC script did not complete successfully\n"


def _transcript(*abc_lines: str) -> str:
    """``top`` has nothing to map, ``good`` maps, ``sub`` runs ``abc_lines``."""
    banner = "{}. Extracting gate netlist of module `\\{}' to `<abc>/input.blif'..\n"
    return (
        banner.format("6.1", "top")
        + "Don't call ABC as there is nothing to map.\n"
        + banner.format("6.2", "good")
        + "ABC: + map \n"
        + "ABC: Error: recovered from in good\n"
        + banner.format("6.3", "sub")
        + "Extracted 14 gates and 22 wires to a netlist network.\n"
        + "ABC: + read_blif <abc>/input.blif \n"
        + "".join(f"ABC: {line}\n" for line in abc_lines)
    )


_ABORT_STDERR = (
    "** cmd error: aborting 'source /run/abc_mapping.script'\n"
    "** cmd error: aborting 'source /tmp/yosys-abc-x/abc.script'\n"
)
_UNKNOWN_STDERR = (
    "** cmd error: unknown command 'bogus_cmd'\n"
    '(this is likely caused by using an alias defined in "abc.rc"\n'
    "without having this file in the current or parent directory)\n" + _ABORT_STDERR
)


def _log(tmp_path, text: str) -> str:
    path = tmp_path / "top_abc.log"
    path.write_text(text)
    return str(path)


def _message(tmp_path, *abc_lines: str, stderr: str, tee: bool) -> str:
    transcript = _transcript(*abc_lines) + _ERROR
    if tee:
        completed = fake_completed(returncode=1, stderr=stderr)
        return synthesis_error_message(completed, _log(tmp_path, transcript))
    completed = fake_completed(returncode=1, stdout=transcript, stderr=stderr + _ERROR)
    return synthesis_error_message(completed)


_PREFIX = (
    "yosys synthesis failed: ERROR: ABC script did not complete successfully"
    " -- ABC failed while mapping module 'sub': "
)


@pytest.mark.parametrize("tee", [True, False], ids=["constrained", "unconstrained"])
@pytest.mark.parametrize(
    ("abc_lines", "stderr", "causes"),
    [
        (
            ["+ source /run/abc_mapping.script "],
            _UNKNOWN_STDERR,
            "** cmd error: unknown command 'bogus_cmd'",
        ),
        (
            ["+ source /run/abc_mapping.script "],
            "The current network is not mapped.\n" + _ABORT_STDERR,
            "The current network is not mapped.",
        ),
        (
            [
                "+ source /run/abc_mapping.script ",
                "node 7 has no fanout",
                "Error: The command has failed.",
            ],
            _ABORT_STDERR,
            "node 7 has no fanout | Error: The command has failed.",
        ),
        (
            ["+ map ", "Assertion `p' failed."],
            "",
            "Assertion `p' failed.",
        ),
    ],
    ids=["unknown_command", "bare_stderr", "map_error", "crash_without_marker"],
)
def test_abc_failure_names_the_module_and_cause(
    tmp_path, abc_lines, stderr, causes, tee
):
    message = _message(tmp_path, *abc_lines, stderr=stderr, tee=tee)
    # The library hint (#11667) may quote an `Error:` line ahead of the clause.
    assert message.startswith(f"yosys synthesis failed: {_ERROR.strip()}")
    assert message.endswith(f" -- ABC failed while mapping module 'sub': {causes}")


def test_teed_log_names_the_module_even_if_the_error_is_also_on_stderr(tmp_path):
    """stdout then holds only the banners of ``synth``'s own, successful, pass."""
    completed = fake_completed(
        returncode=1,
        stdout="5.1. Extracting gate netlist of module `\\good' to `<abc>/in'..\n",
        stderr=_UNKNOWN_STDERR + _ERROR,
    )
    log = _log(tmp_path, _transcript("+ source map.abc ") + _ERROR)
    assert synthesis_error_message(completed, log).endswith(
        " -- ABC failed while mapping module 'sub': "
        "** cmd error: unknown command 'bogus_cmd'"
    )


def test_missing_abc_output_file_is_an_abc_failure():
    """A Yosys that runs ``yosys-abc`` once per module folds its stderr in."""
    error = "ERROR: Can't open ABC output file `/tmp/x/output.blif'."
    completed = fake_completed(
        returncode=1,
        stdout=_transcript("** cmd error: unknown command 'bogus_cmd'"),
        stderr=error + "\n",
    )
    assert synthesis_error_message(completed) == (
        f"yosys synthesis failed: {error} -- ABC failed while mapping module "
        "'sub': ** cmd error: unknown command 'bogus_cmd'"
    )


def test_non_abc_failure_naming_an_abc_module_is_unchanged():
    error = "ERROR: Module `\\ABC' is not a valid top."
    completed = fake_completed(
        returncode=1, stdout=_transcript("+ map "), stderr=error + "\n"
    )
    assert synthesis_error_message(completed) == f"yosys synthesis failed: {error}"


def test_non_abc_failure_is_unchanged_by_the_abc_log(tmp_path):
    completed = fake_completed(
        returncode=1,
        stderr="ERROR: Can't open output file `x.v' for writing.\n",
    )
    mapped = _log(tmp_path, _transcript("Error: recovered from in sub"))
    assert synthesis_error_message(completed, mapped) == (
        "yosys synthesis failed: ERROR: Can't open output file `x.v' for writing."
    )
    # A crash with no `ERROR:` anywhere keeps the stream-tail message too.
    crashed = fake_completed(returncode=-11, stderr="boom\n")
    assert synthesis_error_message(crashed, mapped) == (
        "yosys exited with code -11: boom"
    )


def test_a_stale_abc_log_is_never_reported(tmp_path, monkeypatch):
    log = tmp_path / "top_abc.log"
    log.write_text(_transcript("Error: from an earlier run") + _ERROR)
    monkeypatch.setattr(
        synthesize,
        "run_in_group",
        lambda *args, **kwargs: fake_completed(returncode=-11),
    )
    with pytest.raises(SynthesizeError) as info:
        synthesize._run_yosys(str(tmp_path / "s.ys"), abc_log_path=str(log))
    assert str(info.value) == "yosys exited with code -11: no output captured"


def test_staged_mapping_hands_the_abc_log_to_the_tail_stage(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(
        synthesize,
        "_run_yosys",
        lambda script, **kwargs: (
            seen.update({script: kwargs.get("abc_log_path")}) or ""
        ),
    )
    monkeypatch.setattr(
        synthesize_abc_stages.StagedMapping, "check_checkpoint", lambda self: None
    )
    stages = synthesize_abc_stages.StagedMapping(
        "pre.ys", "generic.ys", "tail.ys", tmp_path / "n.v", tmp_path / "s.json", 1.0
    )
    synthesize_abc_stages.run_mapping(stages, abc_log_path="top_abc.log")
    assert seen == {"pre.ys": None, "generic.ys": None, "tail.ys": "top_abc.log"}


# --------------------------------------------------------------------------- #
# The `klt synthesize --format json` envelope
# --------------------------------------------------------------------------- #

_HIERARCHY = (
    "module adder(input [3:0] a, input [3:0] b, output [3:0] s);\n"
    "  assign s = a + b;\nendmodule\n"
    "module top(input [3:0] a, input [3:0] b, output [3:0] s);\n"
    "  adder u0(.a(a), .b(b), .s(s));\nendmodule\n"
)


def _request(tmp_path, monkeypatch, *, constrained: bool) -> str:
    """A hierarchical design with a custom `abc_script` on a `tiny_sc` install
    ABC can read (it has no built-in `-constr` entry)."""
    _isolate_pdk(monkeypatch, tmp_path)
    lib_dir = tmp_path / "install" / "tinyA" / "libs.ref" / _LIBRARY / "lib"
    lib_dir.mkdir(parents=True)
    (tmp_path / "install" / "tinyA" / "libs.tech").mkdir()
    (lib_dir / f"{_LIBRARY}__{_CORNER}.lib").write_text(
        _liberty(_INV, _NAND2, _NOR2, _BUF)
    )
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "install"))
    (tmp_path / "top.v").write_text(_HIERARCHY)
    (tmp_path / "map.abc").write_text("strash\nbogus_cmd\nmap\n")
    request = {
        "engine": "yosys",
        "sources": ["top.v"],
        "hdl_toplevel": "top",
        "pdk": {"cell_library": _LIBRARY, "corner": _CORNER},
        "synthesis": {"abc_script": "map.abc"},
    }
    if constrained:
        request["constraints"] = {"abc_constr": {"driving_cell": "BUF", "load_ff": 5}}
    return _write_request(tmp_path / "request.json", request)


def _envelope_message(request: str, capsys) -> str:
    assert main(["synthesize", request, "--format", "json"]) == 1
    return json.loads(capsys.readouterr().err)["error"]["message"]


def test_stubbed_constrained_run_reads_the_teed_log(tmp_path, monkeypatch, capsys):
    request = _request(tmp_path, monkeypatch, constrained=True)
    _stub_yosys_success(monkeypatch, hdl_toplevel="top")

    def fail_mapping(argv, **kwargs):
        run_dir = next((tmp_path / ".klt" / "synthesize").iterdir())
        (run_dir / "top_abc.log").write_text(_transcript("+ source map.abc ") + _ERROR)
        return fake_completed(returncode=1, stderr=_UNKNOWN_STDERR)

    monkeypatch.setattr(synthesize, "run_in_group", fail_mapping)
    assert _envelope_message(request, capsys) == (
        _PREFIX + "** cmd error: unknown command 'bogus_cmd'"
    )


@pytest.mark.parametrize(
    "constrained", [True, False], ids=["constrained", "unconstrained"]
)
def test_live_hierarchical_failure_names_the_submodule(
    tmp_path, monkeypatch, capsys, constrained
):
    if shutil.which("yosys") is None:
        pytest.skip("yosys is not installed")
    request = _request(tmp_path, monkeypatch, constrained=constrained)
    message = _envelope_message(request, capsys)
    assert "ABC failed while mapping module 'adder': " in message
    assert "unknown command 'bogus_cmd'" in message
    # The constrained run really is the tee'd shape, the other one is not.
    assert bool(list(tmp_path.glob(".klt/synthesize/*/top_abc.log"))) == constrained
