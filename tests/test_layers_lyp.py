"""``klt layers --lyp`` (issue #11009): naming a stream's layers from a KLayout
layer-properties file.

The shared palette covers every kind of entry the option has to tell apart: a
plain layer, a hidden one, one inside a group, an empty name, a pair named
three times over, each wildcard form, a layer-name source and an entry for
another cellview. The stream has one layer per case, plus one the palette
never mentions.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

import jsonschema
import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.layers import LayersError, layers_report

HEAD = '<?xml version="1.0" encoding="utf-8"?>\n<layer-properties>\n'
TAIL = "</layer-properties>\n"


def entry(name: str, source: str, *, visible: bool = True, tag: str = "properties"):
    """One palette entry in the nesting KLayout itself writes."""
    return (
        f" <{tag}>\n"
        "  <fill-color>#ff0000</fill-color>\n"
        f"  <visible>{str(visible).lower()}</visible>\n"
        f"  <name>{name}</name>\n"
        f"  <source>{source}</source>\n"
        f" </{tag}>\n"
    )


def group(name: str, *members: str) -> str:
    """A group node whose ``<group-members>`` each hold one child's fields."""
    return (
        " <properties>\n"
        f"  <name>{name}</name>\n"
        "  <source>*/*@*</source>\n" + "".join(members) + " </properties>\n"
    )


PALETTE = (
    HEAD
    + group("metals", entry("via1.drawing", "70/0@1", tag="group-members"))
    + entry("gate.drawing", "10/0@1")
    + entry("wire1.drawing", "30/0@1", visible=False)
    + entry("", "40/0@1")
    + entry("", "60/0@1")
    + entry("m5.drawing", "60/0@1")
    + entry("late.drawing", "60/0@1")
    + entry("wild.any", "*/*@1")
    + entry("wild.datatype", "50/*@1")
    + entry("wild.layer", "*/0@1")
    + entry("by.name", "li1.drawing@1")
    + entry("other.cellview", "10/5@2")
    + TAIL
)

#: What ``PALETTE`` names each layer of the stream the fixture below writes.
EXPECTED_NAMES = {
    (10, 0): "gate.drawing",
    (10, 5): "other.cellview",
    (30, 0): "wire1.drawing",
    (40, 0): None,
    (50, 0): None,
    (60, 0): "m5.drawing",
    (70, 0): "via1.drawing",
    (80, 0): None,
}


def write_palette(tmp_path: Path, text: str = PALETTE, name: str = "table.lyp") -> Path:
    path = tmp_path / name
    path.write_text(text)
    return path


def write_layout(tmp_path: Path, named: dict | None = None) -> Path:
    """A stream with one box on every layer ``EXPECTED_NAMES`` covers; OASIS,
    so ``named`` layers keep the name the stream itself carries."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    for layer, datatype in EXPECTED_NAMES:
        top.shapes(layout.layer(layer, datatype)).insert(kdb.Box(0, 0, 10, 10))
    for (layer, datatype), name in (named or {}).items():
        layout.set_info(
            layout.layer(layer, datatype), kdb.LayerInfo(layer, datatype, name)
        )
    path = tmp_path / "design.oas"
    layout.write(str(path))
    return path


def names_by_pair(report: dict) -> dict:
    return {(e["layer"], e["datatype"]): e["name"] for e in report["layers"]}


def test_lyp_fills_names_and_pins_the_file(tmp_path, monkeypatch):
    path, lyp = write_layout(tmp_path), write_palette(tmp_path)
    monkeypatch.chdir(tmp_path)

    report = layers_report(str(path), lyp="table.lyp")

    assert names_by_pair(report) == EXPECTED_NAMES
    assert report["lyp"] == {
        "file": "table.lyp",
        "content_hash": "sha256:" + hashlib.sha256(lyp.read_bytes()).hexdigest(),
    }


def test_layers_without_lyp_is_unchanged(tmp_path):
    report = layers_report(str(write_layout(tmp_path)))

    assert "lyp" not in report
    assert set(e["name"] for e in report["layers"]) == {None}


def test_stream_name_is_never_overridden(tmp_path):
    path = write_layout(tmp_path, named={(80, 0): "stream.name"})
    lyp = write_palette(tmp_path, HEAD + entry("palette.name", "80/0@1") + TAIL)

    report = layers_report(str(path), lyp=str(lyp))

    assert names_by_pair(report)[(80, 0)] == "stream.name"


def test_lyp_names_combine_with_flattened(tmp_path):
    path, lyp = write_layout(tmp_path), write_palette(tmp_path)

    report = layers_report(str(path), lyp=str(lyp), flattened=True)

    assert names_by_pair(report) == EXPECTED_NAMES
    assert all("flattened_shapes" in e for e in report["layers"])


def test_empty_palette_names_nothing(tmp_path):
    path = write_layout(tmp_path)
    lyp = write_palette(tmp_path, '<?xml version="1.0"?>\n<layer-properties/>\n')

    report = layers_report(str(path), lyp=str(lyp))

    assert names_by_pair(report) == dict.fromkeys(EXPECTED_NAMES)
    assert report["lyp"]["file"] == str(lyp)


def test_klayout_saved_palette_names_the_same_layers(tmp_path):
    """A palette saved by KLayout (``<header>``, ``<expanded>``, brightness
    and style elements, the group nesting) reads like the hand-written one."""
    import klayout.lay as lay

    lyp = write_palette(tmp_path)
    saved = tmp_path / "saved.lyp"
    view = lay.LayoutView()
    try:
        view.load_layer_props(str(lyp))
        view.save_layer_props(str(saved))
    finally:
        view.destroy()

    path = write_layout(tmp_path)
    assert (
        layers_report(str(path), lyp=str(saved))["layers"]
        == layers_report(str(path), lyp=str(lyp))["layers"]
    )


def test_lyp_cannot_be_combined_with_deck(tmp_path, capsys):
    path, lyp = write_layout(tmp_path), write_palette(tmp_path)

    with pytest.raises(LayersError, match="--lyp and --deck cannot be combined"):
        layers_report(str(path), lyp=str(lyp), deck="sky130")
    assert main(["layers", str(path), "--lyp", str(lyp), "--deck", "sky130"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "klt layers: --lyp and --deck cannot be combined" in captured.err


@pytest.mark.parametrize(
    "text",
    [
        "this is not xml\n",
        '<?xml version="1.0"?>\n<foo><bar/></foo>\n',
        HEAD + entry("gate.drawing", "10/0@1")[:40],
        "",
    ],
    ids=["not-xml", "wrong-root", "truncated", "empty"],
)
def test_malformed_palette_raises_a_path_specific_error(tmp_path, text):
    path, lyp = write_layout(tmp_path), write_palette(tmp_path, text)

    with pytest.raises(
        LayersError,
        match=f"could not read layer properties file '{re.escape(str(lyp))}'",
    ):
        layers_report(str(path), lyp=str(lyp))


def test_missing_directory_and_unreadable_palette_raise(tmp_path):
    path = write_layout(tmp_path)
    directory = tmp_path / "sub"
    directory.mkdir()
    locked = write_palette(tmp_path, name="locked.lyp")
    locked.chmod(0)

    cases = [(tmp_path / "nope.lyp", "not found"), (directory, "is not a file")]
    if not os.access(locked, os.R_OK):
        cases.append((locked, "is not readable"))
    for lyp, reason in cases:
        with pytest.raises(
            LayersError, match=f"layer properties file {reason}: {re.escape(str(lyp))}"
        ):
            layers_report(str(path), lyp=str(lyp))


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_cli_palette_errors_use_the_error_envelope(tmp_path, capfd, fmt):
    """Exit 1 with the standard envelope on stderr, nothing on stdout -- at
    the file-descriptor level too, since KLayout's own reader is involved --
    and no traceback."""
    path = write_layout(tmp_path)
    malformed = write_palette(tmp_path, "not a palette\n")
    missing = tmp_path / "nope.lyp"
    cases = [
        (missing, f"layer properties file not found: {missing}"),
        (malformed, f"could not read layer properties file '{malformed}': "),
    ]

    for lyp, prefix in cases:
        assert main(["layers", str(path), "--lyp", str(lyp), "--format", fmt]) == 1
        captured = capfd.readouterr()
        assert captured.out == ""
        assert "Traceback" not in captured.err
        if fmt == "json":
            err = json.loads(captured.err)
            assert set(err) == {"schema_version", "error"}
            assert err["error"]["command"] == "layers"
            line = err["error"]["message"]
        else:
            line = captured.err
            assert line.startswith("klt layers: ") and line.endswith("\n")
            line = line[len("klt layers: ") : -1]
        assert line.startswith(prefix)


def test_cli_lyp_json_stdout_is_a_single_document(tmp_path, capfd):
    """KLayout's palette reader writes nothing of its own to either stream."""
    path, lyp = write_layout(tmp_path), write_palette(tmp_path)

    assert main(["layers", str(path), "--lyp", str(lyp), "--format", "json"]) == 0
    captured = capfd.readouterr()

    assert captured.err == ""
    assert names_by_pair(json.loads(captured.out)) == EXPECTED_NAMES


def test_cli_lyp_text_names_the_palette(tmp_path, capsys):
    path, lyp = write_layout(tmp_path), write_palette(tmp_path)

    assert main(["layers", str(path), "--lyp", str(lyp), "--format", "json"]) == 0
    digest = json.loads(capsys.readouterr().out)["lyp"]["content_hash"]
    assert main(["layers", str(path), "--lyp", str(lyp)]) == 0
    out = capsys.readouterr().out

    assert f"lyp: {lyp} ({digest})\n" in out
    assert "gate.drawing" in out


_SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[1]
        / "docs"
        / "schemas"
        / "layers-response.schema.json"
    ).read_text()
)


@pytest.mark.parametrize(
    "options", [["--lyp", "PALETTE"], ["--deck", "sky130"]], ids=["lyp", "deck"]
)
def test_table_payload_validates_against_the_response_schema(tmp_path, capsys, options):
    """Real output carries the table block, validates against the shipped
    schema, and stops validating once the block loses a required field."""
    path, lyp = write_layout(tmp_path), write_palette(tmp_path)
    argv = ["layers", str(path), "--format", "json"] + [
        str(lyp) if arg == "PALETTE" else arg for arg in options
    ]

    assert main(argv) == 0
    payload = json.loads(capsys.readouterr().out)
    key = options[0][2:]

    jsonschema.Draft202012Validator.check_schema(_SCHEMA)
    jsonschema.validate(payload, _SCHEMA, cls=jsonschema.Draft202012Validator)
    for field in payload[key]:
        broken = json.loads(json.dumps(payload))
        del broken[key][field]
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(broken, _SCHEMA, cls=jsonschema.Draft202012Validator)
