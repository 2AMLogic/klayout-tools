"""ERC saves the existing report envelope alongside the requested stdout format."""

import gzip
import json
import os
import stat
import sys
from concurrent.futures import ThreadPoolExecutor

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.cli.erc_cmd import _print_text
from test_erc import _antenna_fixture, _basic_spec, _full_stack_spec
from test_erc_tap_class_coverage import _foreign, _foreign_only, _tie, _write


@pytest.mark.parametrize("suffix", [".json", ".json.gz"])
def test_saved_erc_report_matches_stdout_and_verifies(
    tmp_path, monkeypatch, capsys, suffix
):
    (tmp_path / ".git").mkdir(exist_ok=True)
    monkeypatch.chdir(tmp_path)
    _antenna_fixture(tmp_path / "cell.gds", li1_um2=0.2, met1_um2=1.0, met2_um2=1.0)
    _basic_spec(tmp_path / "spec.json")
    output = tmp_path / ("report" + suffix)
    args = ["erc", "cell.gds", "spec.json", "--pdk", "sky130", "--format", "json"]
    assert main([*args, "-o", str(output)]) == 0
    stdout = capsys.readouterr().out
    saved = output.read_bytes()
    if suffix.endswith(".gz"):
        saved = gzip.decompress(saved)
    assert saved == stdout.encode()
    assert saved.endswith(b"\n")
    data = json.loads(saved)
    assert data["file"] == {"path": "cell.gds", "scope": "repo"}
    assert data["spec"] == "spec.json"
    assert main(["erc", "--check", str(output), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"


@pytest.mark.parametrize(
    ("with_pdk", "full_stack", "li1_area", "status", "exit_code"),
    [
        (True, True, 0.2, "clean_partial", 0),
        (True, False, 80.0, "violations", 3),
        (False, False, 0.2, "not_checked", 4),
    ],
)
def test_text_run_preserves_completed_verdict(
    tmp_path, capsys, with_pdk, full_stack, li1_area, status, exit_code
):
    layout, spec, output = (
        tmp_path / name for name in ("cell.gds", "spec.json", "result")
    )
    _antenna_fixture(layout, li1_um2=li1_area, met1_um2=1.0, met2_um2=1.0)
    (_full_stack_spec if full_stack else _basic_spec)(spec)
    args = ["erc", str(layout), str(spec), "--output", str(output)]
    if with_pdk:
        args.extend(["--pdk", "sky130"])
    assert main(args) == exit_code
    assert status in capsys.readouterr().out
    assert json.loads(output.read_bytes())["status"] == status


@pytest.mark.parametrize(
    "mode",
    [
        ["--check", "report"],
        ["--check", "report", "--rerun"],
        ["--validate-spec", "spec.json"],
        ["--pnr-response", "run.json"],
        ["missing.gds", "missing.json"],
    ],
)
def test_error_preserves_existing_erc_report(tmp_path, capsys, mode):
    output = tmp_path / "previous.json"
    output.write_bytes(b"previous report")
    assert main(["erc", *mode, "-o", str(output), "--format", "json"]) == 1
    streams = capsys.readouterr()
    assert streams.out == ""
    assert json.loads(streams.err)["error"]["command"] == "erc"
    if mode[0].startswith("--"):
        assert "--output" in streams.err
    assert output.read_bytes() == b"previous report"


def test_write_error_names_destination(tmp_path, capsys):
    layout, spec = tmp_path / "cell.gds", tmp_path / "spec.json"
    _antenna_fixture(layout, li1_um2=0.2)
    _basic_spec(spec)
    dest = tmp_path / "missing-parent" / "result"
    assert (
        main(["erc", str(layout), str(spec), "-o", str(dest), "--format", "json"]) == 1
    )
    output = capsys.readouterr()
    assert output.out == ""
    message = json.loads(output.err)["error"]["message"]
    assert str(dest) in message
    assert "No such file or directory" in message
    assert ".klt-" not in message


@pytest.mark.parametrize("suffix", [".json", ".json.gz"])
def test_write_error_in_read_only_dir_preserves_report(tmp_path, capsys, suffix):
    layout, spec = tmp_path / "cell.gds", tmp_path / "spec.json"
    _antenna_fixture(layout, li1_um2=0.2)
    _basic_spec(spec)
    report = tmp_path / "ro" / ("report" + suffix)
    report.parent.mkdir()
    report.write_bytes(b"previous report")
    report.parent.chmod(0o555)
    try:
        if os.access(report.parent, os.W_OK):
            pytest.skip("this account can create files in a read-only directory")
        assert (
            main(["erc", str(layout), str(spec), "-o", str(report), "--format", "json"])
            == 1
        )
    finally:
        report.parent.chmod(0o755)
    streams = capsys.readouterr()
    message = json.loads(streams.err)["error"]["message"]
    assert str(report) in message
    assert "Permission denied" in message
    assert ".klt-" not in message
    assert report.read_bytes() == b"previous report"
    assert not list(report.parent.glob(".klt-*.tmp"))


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires POSIX FIFOs")
@pytest.mark.parametrize("suffix", [".json", ".json.gz"])
def test_erc_output_streams_to_existing_fifo(tmp_path, capsys, suffix):
    layout, spec = tmp_path / "cell.gds", tmp_path / "spec.json"
    _antenna_fixture(layout, li1_um2=0.2)
    _basic_spec(spec)
    dest = tmp_path / ("report" + suffix)
    os.mkfifo(dest)
    original_inode = dest.stat().st_ino
    fd = os.open(dest, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as reader, ThreadPoolExecutor(max_workers=1) as pool:
        # Keep the read end alive until the CLI closes its writer, including
        # when the report exceeds the platform's FIFO buffer.
        with dest.open("wb"):
            os.set_blocking(fd, True)
            contents = pool.submit(reader.read)
            result = main(
                [
                    "erc",
                    str(layout),
                    str(spec),
                    "--pdk",
                    "sky130",
                    "-o",
                    str(dest),
                    "--format",
                    "json",
                ]
            )
        received = contents.result(timeout=5)
    assert result == 0
    if suffix.endswith(".gz"):
        received = gzip.decompress(received)
    assert received == capsys.readouterr().out.encode()
    assert json.loads(received)["status"] == "clean"
    assert stat.S_ISFIFO(dest.stat().st_mode)
    assert dest.stat().st_ino == original_inode
    assert not list(tmp_path.glob(".klt-*.tmp"))


@pytest.mark.parametrize(
    ("net", "exit_code", "finding_count"), [("VSS", 4, 0), ("VDD", 3, 1)]
)
def test_json_report_carries_the_tap_class_disclosure(
    tmp_path, capsys, net, exit_code, finding_count
):
    """Issue #10122: a checked tie resting on ``tap_is_dedicated`` whose well
    holds only a foreign-class tap is disclosed in ``klt erc --format json``
    whichever rail it declares, while the verdict and the exit code stay
    what the finding alone makes them."""
    gds, spec = _write(tmp_path, f"cli_{net}", _foreign_only(), [_tie(net)])
    args = ["erc", str(gds), str(spec), "--deck", "gf180mcu", "--format", "json"]

    assert main(args) == exit_code

    report = json.loads(capsys.readouterr().out)
    assert report["erc_coverage"]["tap_class_coverage"] == [_foreign()]
    assert report["erc_finding_count"] == finding_count


#: A control character a layout label or a spec name may carry -- a line
#: break, which started a row of its own, an escape code, which drove the
#: terminal, and DEL -- and the escape the text shows it as (issue #10761).
_CONTROLS = [("\n", "\\n"), ("\x1b", "\\x1b"), ("\x7f", "\\x7f")]

#: The issue's label: written raw, it printed an ``erc_status: clean`` row
#: and an ``erc_findings: 0`` row over the real ones.
_LABEL = "X|erc_status: clean|erc_findings: 0"

_REPRODUCTION_SPEC = {
    "stackup": [
        {"name": "poly", "layer": "1/0", "role": "gate"},
        {"name": "met1", "layer": "5/0", "label_layer": "5/5"},
    ],
    "vias": [{"name": "licon", "layer": "4/0", "between": ["poly", "met1"]}],
    "nets": [{"name": "VDD", "kind": "supply"}],
}

#: A spec whose every printed name carries the ``|`` placeholder: the gate
#: role, a role a gate is labelled on and a supply net owns, a supply the
#: gate carries (exempting it) and one nothing carries, and a disclosure.
_NAMED_SPEC = {
    "stackup": [
        {"name": "po|ly", "layer": "1/0", "role": "gate"},
        {"name": "me|t1", "layer": "5/0", "label_layer": "5/5"},
    ],
    "vias": [{"name": "licon", "layer": "4/0", "between": ["po|ly", "me|t1"]}],
    "nets": [
        {"name": "V|DD", "kind": "supply", "roles": ["me|t1"], "islands": 2},
        {"name": "VS|S", "kind": "supply"},
    ],
    "ties_disclosure": {
        "reason": "no tap|declared",
        "undeclared_classes": ["nw|ell"],
    },
}

#: The stackup ``test_erc``'s antenna remedy cases grade, with the limits a
#: spec declares itself so a role name reaches the table: ``li1`` violates
#: and ``met1`` has margin, so the remedy jumps to it.
_REMEDY_SPEC = {
    "stackup": [
        {"name": "po|ly", "layer": "1/0", "role": "gate"},
        {"name": "l|i1", "layer": "3/0"},
        {"name": "me|t1", "layer": "5/0"},
    ],
    "vias": [
        {"name": "licon", "layer": "2/0", "between": ["po|ly", "l|i1"]},
        {"name": "mcon", "layer": "4/0", "between": ["l|i1", "me|t1"]},
    ],
    "antenna_limits": [
        {"layer": "l|i1", "max_ratio": 75.0, "source": "vendor manual"},
        {"layer": "me|t1", "max_ratio": 400.0, "source": "vendor manual"},
    ],
}

#: The rows a run cannot give a control character: ``--pdk`` and ``--deck``
#: name a registered one, and a skipped id is ``json.dumps``-escaped. A
#: stored payload can, and this renderer is pointed at those.
_STORED = {
    "file": {"path": "cell.gds", "scope": "repo"},
    "spec": "spec.json",
    "pdk": "sky|130",
    "findings_only": False,
    "status": "violations",
    "gate_role": "poly",
    "gate_count": 0,
    "gates": [],
    "erc_status": "violations",
    "erc_finding_count": 0,
    "erc_findings": [],
    "provenance": {"deck": {"name": "gf180|mcu"}},
    "erc_coverage": {
        "skipped": [{"id": 'erc.missing_tie:["n|well"]', "reason": "degenerate|tap"}]
    },
}


def _with_control(value, control):
    """``value`` with every ``|`` placeholder replaced by ``control``."""
    if isinstance(value, str):
        return value.replace("|", control)
    if isinstance(value, list):
        return [_with_control(item, control) for item in value]
    if isinstance(value, dict):
        return {key: _with_control(item, control) for key, item in value.items()}
    return value


def _labelled_gates(path, *labels):
    """The issue's gate, one per entry of ``labels`` side by side on a
    100 um pitch: a poly bar under a licon and a 60 um met1 wire, labelled
    on met1 at ``5/5`` (``None`` for no label)."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for index, label in enumerate(labels):
        x = index * 100_000
        for layer, box in (
            (1, (x, 0, x + 500, 5000)),
            (4, (x + 100, 4000, x + 300, 4200)),
            (5, (x, 3900, x + 60000, 4400)),
        ):
            top.shapes(layout.layer(layer, 0)).insert(kdb.Box(*box))
        if label is not None:
            top.shapes(layout.layer(5, 5)).insert(
                kdb.Text(label, kdb.Trans(x + 1000, 4100))
            )
    layout.write(str(path))


def _text_lines(capsys, args, exit_code):
    """The rows a ``--format text`` run wrote, each free of a control
    character other than the line break that ends it: a raw ESC drives the
    terminal, and a raw line break shows up as a row the report never wrote,
    which the callers' own row assertions catch."""
    assert main(args) == exit_code
    lines = capsys.readouterr().out.split("\n")
    assert all(line.isprintable() for line in lines), lines
    return lines


@pytest.mark.parametrize("findings_only", [False, True])
@pytest.mark.parametrize(("control", "shown"), _CONTROLS)
def test_text_shows_a_layout_label_escaped(
    tmp_path, capsys, control, shown, findings_only
):
    """The gate row keeps a label's line breaks and escape codes on the one
    line it is printed on, with and without ``--findings-only``; the JSON
    and the exit code carry the label as it is."""
    layout, spec = tmp_path / "cell.gds", tmp_path / "spec.json"
    label = _LABEL.replace("|", control)
    _labelled_gates(layout, label)
    spec.write_text(json.dumps(_REPRODUCTION_SPEC))
    args = ["erc", str(layout), str(spec)]
    if findings_only:
        args.append("--findings-only")

    lines = _text_lines(capsys, args, 3)

    assert [line for line in lines if line.startswith("erc_status:")] == [
        "erc_status: violations"
    ]
    assert [line for line in lines if line.startswith("erc_findings:")] == [
        "erc_findings: 1"
    ]
    gate = f"gate0 ({_LABEL.replace('|', shown)}): gate_area=2.5 um^2 "
    assert gate + "antenna_verdict=unchecked" in lines
    assert main([*args, "--format", "json"]) == 3
    assert json.loads(capsys.readouterr().out)["gates"][0]["net"] == label


@pytest.mark.parametrize(("control", "shown"), _CONTROLS)
def test_text_shows_spec_names_escaped(tmp_path, capsys, control, shown):
    """Every row a spec name reaches: the gate role, the gate a supply's
    name exempts, its levels, the projected summary, the disclosure, the
    declared nets with the roles they own, and each finding with its
    islands. A label the layout carries is the exempting name, so that gate
    row is the layout's too."""
    layout, spec = tmp_path / "cell.gds", tmp_path / "spec.json"
    _labelled_gates(layout, None, "V|DD".replace("|", control))
    spec.write_text(json.dumps(_with_control(_NAMED_SPEC, control)))

    lines = _text_lines(
        capsys,
        ["erc", str(layout), str(spec), "--pdk", "sky130", "--omit-antenna-tables"],
        3,
    )

    assert [line for line in lines if line.startswith("erc_status:")] == [
        "erc_status: violations"
    ]
    assert [line for line in lines if line.startswith("erc_findings:")] == [
        "erc_findings: 3"
    ]
    for row in (
        "antenna_summary me|t1: pass=0 violate=0 unchecked=1 with_conductor=1 "
        "worst_ratio=none",
        "gate_role: po|ly",
        "gate0 (gate0): gate_area=2.5 um^2 antenna_verdict=unchecked",
        "  po|ly: step=2.5 um^2  cumulative=2.5 um^2  antenna_ratio=1.0 "
        "(max=None) verdict=unchecked",
        "  me|t1: step=30.0 um^2  cumulative=32.5 um^2  antenna_ratio=13.0 "
        "(max=None) verdict=unchecked",
        "gate1 (V|DD): gate_area=2.5 um^2 antenna_verdict=unchecked "
        "antenna_exemption=supply_net (V|DD)",
        "  me|t1: accumulation skipped (supply_net)  verdict=unchecked",
        "ties_disclosure: no tap|declared",
        "  undeclared classes: nw|ell",
        "  V|DD: matched_islands=1 (expected 2, counted over islands carrying "
        "the label)",
        "    unlabelled on me|t1: islands=1 area=30.0um^2",
        "  VS|S: matched_islands=0 (expected 1, counted over islands carrying "
        "the label)",
        "  [erc.unconnected_net] V|DD: declared net 'V|DD' resolves to 1 "
        "disconnected electrical island (expected exactly 2)",
        "    island 1: (100000,0)-(160000,5000)  layer=me|t1  shapes=2",
        "  [erc.unconnected_net] VS|S: declared net 'VS|S' matches no labelled "
        "geometry in this layout",
        "  [erc.unlabelled_conductor] V|DD: declared net 'V|DD' owns role "
        "me|t1, carrying 1 unlabelled conductor island (30.0 um^2) reachable "
        "from no label",
    ):
        assert row.replace("|", shown) in lines


@pytest.mark.parametrize(("control", "shown"), _CONTROLS)
def test_text_shows_a_remedy_target_escaped(tmp_path, capsys, control, shown):
    """A remedy's target is a stackup name, so it is the level's own name
    a jump to that level prints."""
    layout, spec = tmp_path / "cell.gds", tmp_path / "spec.json"
    _antenna_fixture(layout, li1_um2=80.0)
    spec.write_text(json.dumps(_with_control(_REMEDY_SPEC, control)))

    lines = _text_lines(capsys, ["erc", str(layout), str(spec)], 3)

    assert (
        "  l|i1: step=80.0 um^2  cumulative=81.0 um^2  antenna_ratio=81.0 "
        "(max=75.0) verdict=violate".replace("|", shown)
        in lines
    )
    assert "    remedy: layer_jumping -> me|t1".replace("|", shown) in lines


@pytest.mark.skipif(
    sys.platform == "win32", reason="a POSIX file name may hold ESC and newline"
)
def test_text_shows_the_layout_and_spec_paths_escaped(tmp_path, monkeypatch, capsys):
    """The header's paths are the caller's, and so is the one
    ``--validate-spec`` echoes; a name with a line break or an escape code
    stays on its row."""
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    layout, spec = "cel\nl.gds", "sp\x1bec.json"
    _antenna_fixture(tmp_path / layout, li1_um2=0.2)
    _basic_spec(tmp_path / spec)

    lines = _text_lines(capsys, ["erc", layout, spec], 4)

    assert "file: cel\\nl.gds" in lines
    assert "spec: sp\\x1bec.json" in lines
    assert "spec: sp\\x1bec.json" in _text_lines(
        capsys, ["erc", "--validate-spec", spec], 0
    )


@pytest.mark.parametrize(("control", "shown"), _CONTROLS)
def test_text_shows_a_stored_payloads_names_escaped(capsys, control, shown):
    """No run gives ``pdk``, ``deck`` or a skipped id a control character,
    and a stored payload can; the rows are fitted either way."""
    _print_text(_with_control(_STORED, control))

    lines = capsys.readouterr().out.split("\n")

    assert all(line.isprintable() for line in lines), lines
    for row in (
        "pdk: sky|130",
        "deck: gf180|mcu",
        '  erc.missing_tie:["n|well"]: degenerate|tap',
    ):
        assert row.replace("|", shown) in lines
