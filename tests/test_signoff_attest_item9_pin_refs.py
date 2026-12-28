"""``klt signoff --attest 9``: reference-form pins, a pin declared by the
file that owns its value (issue #5563)."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from helpers.signoff_item9 import OK_ARGV, PINS, make_inventory, make_repo
from klayout_tools.cli import main
from klayout_tools.signoff_attest import (
    AttestationError,
    build_attestation,
    render_envelope,
)

_TOOLCHAIN = {"tools": {"ngspice": {"commit": "a1b2c3d4e5f6"}}}
_NG_REF = {"from": "config/toolchain.json", "key": "tools.ngspice.commit"}


def _pin_repo(tmp_path, pins, files) -> tuple[Path, str]:
    repo = make_repo(tmp_path)
    for name, content in files.items():
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    return (
        repo,
        make_inventory(
            repo, pins=pins, testbenches=["tb/a.spice"], cold_start={"argv": OK_ARGV}
        ),
    )


def _toolchain_repo(tmp_path, pins, toolchain=_TOOLCHAIN) -> tuple[Path, str]:
    return _pin_repo(tmp_path, pins, {"config/toolchain.json": json.dumps(toolchain)})


def _pin_check(envelope: dict, role: str) -> dict:
    return next(
        c
        for c in envelope["attestation"]["checks"]
        if c["check"] == "pin" and c["role"] == role
    )


def test_reference_pin_resolves_and_records_where_it_came_from(tmp_path):
    _, inventory = _toolchain_repo(
        tmp_path,
        {
            "pdk": {"name": "sky130A", "revision": "0fe599b2"},
            "tools": {"ngspice": _NG_REF},
        },
    )

    envelope = build_attestation(9, inventory)

    assert envelope["status"] == "pass"
    tools = _pin_check(envelope, "tools")
    assert tools["passed"] is True
    assert tools["value"] == {"ngspice": "a1b2c3d4e5f6"}
    assert tools["resolved_from"] == {"ngspice": _NG_REF}


def test_pdk_name_and_revision_accept_the_reference_form(tmp_path):
    _, inventory = _pin_repo(
        tmp_path,
        {
            "pdk": {
                "name": {"from": "config/pdk.json", "key": "pdk.name"},
                "revision": {"from": "config/pdk.json", "key": "pdk.revision"},
            },
            "tools": {"ngspice": "42"},
        },
        {
            "config/pdk.json": json.dumps(
                {"pdk": {"name": "sky130A", "revision": "0fe599b2"}}
            )
        },
    )

    envelope = build_attestation(9, inventory)

    assert envelope["status"] == "pass"
    pdk = _pin_check(envelope, "pdk")
    assert pdk["passed"] is True
    assert pdk["value"] == {"name": "sky130A", "revision": "0fe599b2"}
    assert pdk["resolved_from"] == {
        "name": {"from": "config/pdk.json", "key": "pdk.name"},
        "revision": {"from": "config/pdk.json", "key": "pdk.revision"},
    }
    assert "resolved_from" not in _pin_check(envelope, "tools")


def test_no_pdk_form_is_not_treated_as_a_reference(tmp_path):
    _, inventory = _toolchain_repo(
        tmp_path,
        {
            "pdk": {"none": True, "reason": "behavioral RTL only"},
            "tools": {"ngspice": _NG_REF},
        },
    )

    envelope = build_attestation(9, inventory)

    assert _pin_check(envelope, "pdk") == {
        "check": "pin",
        "role": "pdk",
        "passed": True,
        "value": {"none": True, "reason": "behavioral RTL only"},
    }
    assert "resolved_from" in _pin_check(envelope, "tools")


def test_tools_may_mix_a_literal_and_a_reference(tmp_path):
    _, inventory = _toolchain_repo(
        tmp_path, {"tools": {"yosys": "0.48", "ngspice": _NG_REF}}
    )

    envelope = build_attestation(9, inventory)

    tools = _pin_check(envelope, "tools")
    assert tools["passed"] is True
    assert tools["value"] == {"yosys": "0.48", "ngspice": "a1b2c3d4e5f6"}
    assert tools["resolved_from"] == {"ngspice": _NG_REF}


@pytest.mark.parametrize(
    "ref, toolchain",
    [
        ({"from": "config/absent.json", "key": "x"}, _TOOLCHAIN),
        (_NG_REF, {"tools": {"ngspice": {}}}),
        (_NG_REF, {"tools": {"ngspice": {"commit": 42}}}),
        (_NG_REF, {"tools": {"ngspice": {"commit": ""}}}),
        (_NG_REF, {"tools": {"ngspice": {"commit": {"deep": 1}}}}),
        ({"from": "config/toolchain.json", "key": "tools"}, _TOOLCHAIN),
        ({"from": "config/toolchain.json", "key": "  "}, _TOOLCHAIN),
        ({"from": "config/toolchain.json", "key": 5}, _TOOLCHAIN),
        ({"from": "config/toolchain.json"}, _TOOLCHAIN),
        ({"from": "config/toolchain.json", "key": "x", "extra": 1}, _TOOLCHAIN),
        (_NG_REF, "not json {"),
    ],
)
def test_unresolvable_reference_fails_the_check_without_raising(
    tmp_path, ref, toolchain
):
    _, inventory = _toolchain_repo(tmp_path, {"tools": {"ngspice": ref}}, toolchain)

    envelope = build_attestation(9, inventory)

    assert envelope["status"] == "fail"
    assert _pin_check(envelope, "tools")["passed"] is False


@pytest.mark.parametrize(
    "from_value, message",
    [
        ("/etc/hosts", "absolute"),
        ("../toolchain.json", "outside the repository"),
        (5, "non-empty path strings"),
    ],
)
def test_escaping_from_is_refused(tmp_path, from_value, message):
    _, inventory = _toolchain_repo(
        tmp_path, {"tools": {"ngspice": {"from": from_value, "key": "x"}}}
    )

    with pytest.raises(AttestationError, match=message):
        build_attestation(9, inventory)


def test_symlinked_from_is_refused(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "config").mkdir()
    (repo / "config" / "toolchain.json").write_text(json.dumps(_TOOLCHAIN))
    (repo / "config" / "link.json").symlink_to("toolchain.json")
    inventory = make_inventory(
        repo,
        pins={"tools": {"ngspice": {"from": "config/link.json", "key": "x"}}},
        testbenches=["tb/a.spice"],
        cold_start={"argv": OK_ARGV},
    )

    with pytest.raises(AttestationError, match="symlink"):
        build_attestation(9, inventory)


def test_literal_only_pins_keep_the_envelope_unchanged(tmp_path):
    repo = make_repo(tmp_path)
    inventory = make_inventory(
        repo, testbenches=["tb/a.spice"], cold_start={"argv": OK_ARGV}
    )  # the default PINS fixture: literal-only

    envelope = build_attestation(9, inventory)

    assert [
        c["role"] for c in envelope["attestation"]["checks"] if c["check"] == "pin"
    ] == ["pdk", "tools"]
    assert _pin_check(envelope, "pdk") == {
        "check": "pin",
        "role": "pdk",
        "passed": True,
        "value": PINS["pdk"],
    }
    assert _pin_check(envelope, "tools") == {
        "check": "pin",
        "role": "tools",
        "passed": True,
        "value": {"ngspice": "42"},
    }
    assert "resolved_from" not in render_envelope(envelope)
    # And a committed literal envelope re-checks clean (no re-attest churn).
    committed = repo / "evidence" / "item9.json"
    committed.parent.mkdir()
    committed.write_text(render_envelope(envelope))
    assert (
        main(
            ["signoff", "--attest", "9", "--inventory", inventory]
            + ["--check", str(committed), "--format", "json"]
        )
        == 0
    )


def test_check_drifts_after_the_referenced_value_changes(tmp_path, capsys):
    repo, inventory = _toolchain_repo(tmp_path, {"tools": {"ngspice": _NG_REF}})
    committed = repo / "evidence" / "item9.json"
    committed.parent.mkdir()
    committed.write_text(render_envelope(build_attestation(9, inventory)))
    (repo / "config" / "toolchain.json").write_text(
        json.dumps({"tools": {"ngspice": {"commit": "bumped"}}})
    )
    capsys.readouterr()

    code = main(
        ["signoff", "--attest", "9", "--inventory", inventory]
        + ["--check", str(committed), "--format", "json"]
    )

    report = json.loads(capsys.readouterr().out)
    assert code == 3
    assert report["status"] == "drifted"
    assert any(entry["field"].endswith("value.ngspice") for entry in report["drift"])


_GZ_REF = {"from": "config/toolchain.json.gz", "key": "tools.ngspice.commit"}


def _gz_toolchain_repo(tmp_path, payload: bytes) -> tuple[Path, str]:
    repo = make_repo(tmp_path)
    (repo / "config").mkdir()
    (repo / "config" / "toolchain.json.gz").write_bytes(payload)
    return repo, make_inventory(
        repo,
        pins={"pdk": PINS["pdk"], "tools": {"ngspice": _GZ_REF}},
        testbenches=["tb/a.spice"],
        cold_start={"argv": OK_ARGV},
    )


def test_gzip_reference_resolves_like_the_plain_form(tmp_path):
    # The shared dotted-key walker reads through the gzip-transparent envelope
    # reader (#6259), so a ``.json.gz`` owner file is citable as it stands.
    _, inventory = _gz_toolchain_repo(
        tmp_path, gzip.compress(json.dumps(_TOOLCHAIN).encode())
    )

    envelope = build_attestation(9, inventory)

    assert envelope["status"] == "pass"
    tools = _pin_check(envelope, "tools")
    assert tools["value"] == {"ngspice": "a1b2c3d4e5f6"}
    assert tools["resolved_from"] == {"ngspice": _GZ_REF}


def test_truncated_gzip_reference_fails_the_check_without_raising(tmp_path):
    payload = gzip.compress(json.dumps(_TOOLCHAIN).encode())
    _, inventory = _gz_toolchain_repo(tmp_path, payload[: len(payload) // 2])

    envelope = build_attestation(9, inventory)

    assert envelope["status"] == "fail"
    assert _pin_check(envelope, "tools")["passed"] is False


_MAJOR_REF = {"from": "config/toolchain.json", "key": "major"}
_PDK = {"name": "sky130A", "revision": "0fe599b2"}


def _wrong_type(name: str, kind: str) -> str:
    return f"pins.tools.{name} is not a string (got {kind})"


@pytest.mark.parametrize(
    "leaf, kind",
    [
        (_MAJOR_REF, "int"),
        (3, "int"),
        (3.5, "float"),
        (True, "bool"),
        (None, "NoneType"),
        (["3"], "list"),
        ({"major": "3"}, "dict"),
    ],
)
def test_non_string_tool_version_names_the_tool_and_type(tmp_path, leaf, kind):
    _, inventory = _toolchain_repo(
        tmp_path, {"pdk": _PDK, "tools": {"x": leaf}}, {"major": 3}
    )

    envelope = build_attestation(9, inventory)

    assert envelope["status"] == "fail"
    tools = _pin_check(envelope, "tools")
    assert tools["passed"] is False
    assert tools["value"] is None
    assert tools["reason"] == f"wrong type: {_wrong_type('x', kind)}"
    assert "reason" not in _pin_check(envelope, "pdk")


@pytest.mark.parametrize(
    "target, kind", [(False, "bool"), (0, "int"), ([], "list"), ({}, "dict")]
)
def test_reference_to_a_falsy_non_string_is_still_wrong_typed(tmp_path, target, kind):
    _, inventory = _toolchain_repo(
        tmp_path, {"tools": {"x": _MAJOR_REF}}, {"major": target}
    )

    tools = _pin_check(build_attestation(9, inventory), "tools")

    assert tools["reason"] == f"wrong type: {_wrong_type('x', kind)}"
    assert tools["resolved_from"] == {"x": _MAJOR_REF}


def test_every_wrong_typed_tool_is_named_in_name_order(tmp_path):
    _, inventory = _toolchain_repo(
        tmp_path,
        {"tools": {"zeta": 1, "ok": "1.0", "alpha": _MAJOR_REF}},
        {"major": 3},
    )

    tools = _pin_check(build_attestation(9, inventory), "tools")

    assert tools["reason"] == (
        f"wrong type: {_wrong_type('alpha', 'int')}; {_wrong_type('zeta', 'int')}"
    )


def test_wrong_type_reason_reaches_text_output(tmp_path, capsys):
    _, inventory = _toolchain_repo(
        tmp_path, {"pdk": _PDK, "tools": {"x": _MAJOR_REF}}, {"major": 3}
    )
    capsys.readouterr()

    code = main(["signoff", "--attest", "9", "--inventory", inventory])

    assert code == 3
    assert (
        f"[FAIL] pin tools: wrong type: {_wrong_type('x', 'int')}"
        in capsys.readouterr().out.splitlines()
    )


@pytest.mark.parametrize(
    "pins",
    [
        {},
        {"tools": {}},
        {"tools": {"x": ""}},
        {"tools": {"x": {"from": "config/absent.json", "key": "major"}}},
        {"tools": {"x": {"from": "config/toolchain.json", "key": "absent"}}},
        {"tools": {"x": {"from": "config/toolchain.json", "key": "empty"}}},
        {"tools": {"x": {"from": "config/toolchain.json", "key": 5}}},
    ],
)
def test_missing_or_unresolvable_tool_is_not_called_wrong_typed(tmp_path, pins):
    _, inventory = _toolchain_repo(tmp_path, pins, {"major": 3, "empty": ""})

    tools = _pin_check(build_attestation(9, inventory), "tools")

    assert tools["passed"] is False
    assert "reason" not in tools
