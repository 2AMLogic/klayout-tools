"""``klt lvs`` refuses ``klayout-runset``-only options on other engines (issue #9697).

``runset_timeout_s``, ``klayout_binary`` and ``abstract_cell_name_binding`` have
a reader only under the ``klayout-runset`` engine. On ``klayout`` (explicit or
the default) and ``netgen`` they used to be accepted and ignored, so a caller
who believed ``options.klayout_binary`` was applied got the unoptioned
``match``. Each is now an application error (exit 1) that names the key and the
resolved engine, decided by key presence before any extraction, compare or
external tool launch.

The runset side of the contract (valid values still accepted, their own value
validators, the shared ``power_connectivity``) is covered by
``test_lvs_runset_name_binding``, ``test_lvs_runset_power_connectivity_options``
and ``test_lvs_klayout_runset``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from klayout_tools import lvs_runset
from klayout_tools.cli import main

_RESISTOR_SPICE = """\
.SUBCKT top A B
R1 A B 1k
.ENDS top
"""

#: ``(label, request fragment)``: how a request reaches each engine.
#: ``default`` leaves ``engine`` out so the request resolves to ``klayout``.
_ENGINES = (
    ("klayout", {"engine": "klayout"}),
    ("default", {}),
    ("netgen", {"engine": "netgen"}),
)

#: ``(key, value)``: each runset-only key with a value its runset validator
#: accepts, plus ``abstract_cell_name_binding: false`` -- the neutral value a
#: truthiness-based check would let through.
_RUNSET_ONLY = (
    ("runset_timeout_s", 5),
    ("klayout_binary", "/nope"),
    ("abstract_cell_name_binding", "bogus"),
    ("abstract_cell_name_binding", True),
    ("abstract_cell_name_binding", False),
)


def _request(tmp_path: Path, fragment: dict[str, Any], **extra: Any) -> str:
    layout = tmp_path / "layout.spice"
    reference = tmp_path / "reference.spice"
    layout.write_text(_RESISTOR_SPICE)
    reference.write_text(_RESISTOR_SPICE)
    request = {
        "schema": "klt.lvs.request/1",
        "layout": {"netlist": str(layout), "top": "top"},
        "reference": {"netlist": str(reference), "top": "top"},
        **fragment,
        **extra,
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return str(path)


@pytest.mark.parametrize(
    ("engine_label", "fragment"), _ENGINES, ids=[label for label, _ in _ENGINES]
)
@pytest.mark.parametrize(
    ("key", "value"),
    _RUNSET_ONLY,
    ids=[f"{key}={value!r}" for key, value in _RUNSET_ONLY],
)
def test_runset_only_option_is_refused_on_other_engines(
    tmp_path, capsys, engine_label, fragment, key, value
):
    resolved = fragment.get("engine", "klayout")
    path = _request(tmp_path, fragment, options={key: value})

    exit_code = main(["lvs", path, "--format", "json"])

    captured = capsys.readouterr()
    assert exit_code == 1, engine_label
    assert captured.out == ""
    error = json.loads(captured.err)
    assert error["schema_version"] == 1
    assert error["error"]["command"] == "lvs"
    message = error["error"]["message"]
    assert f"options.{key} is not supported by engine '{resolved}'" in message
    assert "klayout-runset" in message


@pytest.mark.parametrize(
    "fragment", [{"engine": "klayout"}, {}], ids=["klayout", "default"]
)
def test_option_free_resistor_request_still_matches(tmp_path, capsys, fragment):
    """Control: the same netlists with no runset-only option compare cleanly,
    so the refusals above are about the option, not the fixture."""
    path = _request(tmp_path, fragment)

    exit_code = main(["lvs", path, "--format", "json"])

    assert exit_code == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"


def test_wrong_engine_option_is_refused_before_a_missing_input_is_read(
    tmp_path, capsys
):
    """No extraction or file read is needed to surface the error: the layout
    netlist does not exist, yet the option diagnostic wins."""
    path = _request(tmp_path, {}, options={"klayout_binary": "/nope"})
    request = json.loads(Path(path).read_text())
    request["layout"]["netlist"] = str(tmp_path / "missing.spice")
    Path(path).write_text(json.dumps(request))

    assert main(["lvs", path, "--format", "json"]) == 1

    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "options.klayout_binary is not supported by engine 'klayout'" in message


def test_shared_power_connectivity_still_reaches_its_parser(tmp_path, capsys):
    """``power_connectivity`` is shared with the runset engine: it is not a
    runset-only key, so a wrong-shaped value still gets its own diagnostic."""
    path = _request(tmp_path, {}, options={"power_connectivity": "sometimes"})

    assert main(["lvs", path, "--format", "json"]) == 1

    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "power_connectivity" in message
    assert "is not supported by engine" not in message


def test_other_options_are_not_swept_into_the_refusal(tmp_path):
    """Only the three runset-only keys get the wrong-engine wording; this
    change adds no catalog of other options."""
    path = _request(tmp_path, {}, options={"combine_devices": False})

    assert main(["lvs", path, "--format", "json"]) == 0


def test_shared_keep_extracted_is_listed_once_among_the_known_options(tmp_path, capsys):
    """Issue #11103: ``keep_extracted`` is read by both engines and reaches
    the request-field check through the runset allowlist, so the "known
    fields" diagnostic names it once."""
    path = _request(tmp_path, {}, options={"keep_extracted": True, "bogus": 1})

    assert main(["lvs", path, "--format", "json"]) == 1

    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert message.count("keep_extracted") == 1


def test_runset_allowlist_is_the_exclusive_keys_plus_the_shared_options():
    """The refusal and the runset parser share one definition, so they cannot
    drift: the engine's own allowlist (its message order, its report echo) is
    the runset-only keys, then the three the ``klayout`` engine reads too."""
    assert lvs_runset.RUNSET_ONLY_OPTIONS == (
        "runset_timeout_s",
        "klayout_binary",
        "abstract_cell_name_binding",
    )
    assert lvs_runset._ALLOWED_OPTIONS == (
        *lvs_runset.RUNSET_ONLY_OPTIONS,
        "power_connectivity",
        "anchor_top_level_pins",
        "keep_extracted",
    )
    # The three shared keys are no runset-only option: the other engines read them.
    assert not {
        "power_connectivity",
        "keep_extracted",
        "anchor_top_level_pins",
    } & set(lvs_runset.RUNSET_ONLY_OPTIONS)
