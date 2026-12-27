"""Magic output from `klt cut` and `klt fill` is refused (issue #10748).

A Magic layout is one file per cell, and KLayout writes each cell file beside
the path `-o` names, under the cell's own name. With `-o` beside the input
those are the input's own files: `klt cut src/TOP.mag -o src/CUT.mag` exited 0
and left `src/TOP.mag` without the shapes the rule had removed, and `klt fill`
rewrote both cell files, or overwrote its input outright when `-o` named one
of its cell files. Both verbs now refuse every name that selects KLayout's
Magic writer, before the input is read. These tests pin the refusal, check
that a refused run leaves every file as it was, and distinguish the output
error from the independent Magic input refusal (#10749).
"""

from __future__ import annotations

import errno
import json
import os

import klayout.db as kdb
import pytest

from klayout_tools._c_stdout import magic_output_problem
from klayout_tools.cli import main
from klayout_tools.cut import CutError, run_cut
from klayout_tools.fill import FillError, run_fill
from klayout_tools.fill_rules import run_fill_rules

#: The issue's layers: `run_cut` removes `1/0` from `TOP`, and `run_fill`
#: fills the sky130 `met1` drawing layer `68/20` onto `36/28`.
_CUT_LAYER = (1, 0)
_DRAWN = (68, 20)
_FILL = (36, 28)

#: Every `-o` name here selects the `MAG` format in
#: `SaveLayoutOptions.set_format_from_filename`. The last two are the names
#: of the input's own cell files.
_MAGIC_NAMES = ["out.mag", "out.MAG", "out.mag.gz", "TOP.mag", "SUB.mag"]

#: KLayout does not resolve these to Magic, so the shared writer writes each
#: as one GDS2 stream (#9578) and neither verb refuses the name.
_GDS2_NAMES = ["out.Mag", "out", "out.mag.bak"]

_GDS2_HEADER = b"\x00\x06\x00\x02"  # a GDSII HEADER record
_SEED = b"pre-existing output\x00\xff"


def _hierarchy():
    """`TOP` holding a box on each of two layers and one placement of `SUB`,
    which holds the same boxes, at 0.001 um."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top, sub = layout.create_cell("TOP"), layout.create_cell("SUB")
    for layer in (_CUT_LAYER, _DRAWN):
        index = layout.layer(*layer)
        top.shapes(index).insert(kdb.Box(0, 0, 500, 500))
        sub.shapes(index).insert(kdb.Box(0, 0, 1000, 1000))
    top.insert(kdb.CellInstArray(sub.cell_index(), kdb.Trans(5000, 0)))
    return layout


def _write_magic_input(directory):
    """The issue's reproduction input: `TOP.mag` and `SUB.mag`, written by
    KLayout's own Magic writer. Returns the path of `TOP.mag`."""
    directory.mkdir()
    options = kdb.SaveLayoutOptions()
    options.format = "MAG"
    options.mag_lambda = 0.1
    options.mag_tech = "scmos"
    _hierarchy().write(str(directory / "TOP.mag"), options)
    assert sorted(path.name for path in directory.iterdir()) == ["SUB.mag", "TOP.mag"]
    return directory / "TOP.mag"


def _write_gds_input(directory):
    directory.mkdir()
    _hierarchy().write(str(directory / "in.gds"))
    return directory / "in.gds"


def _missing_input(directory):
    return directory / "absent.gds"


_INPUTS = {
    "gds_input": _write_gds_input,
    "magic_input": _write_magic_input,
    "missing_input": _missing_input,
}


def _cut(source, output):
    return run_cut(str(source), str(output), layers=[_CUT_LAYER])


def _fill(source, output):
    return run_fill(
        str(source),
        "sky130",
        [_DRAWN],
        str(output),
        extent_um=(0, 0, 60, 60),
        spacing_um=0.5,
    )


def _cut_argv(source, output, *tail):
    return ["cut", str(source), "--remove-layer", "1/0", "-o", str(output), *tail]


def _fill_argv(source, output, *tail):
    return [
        "fill",
        str(source),
        "--pdk",
        "sky130",
        "--layers",
        "[[68,20]]",
        "--extent",
        "0,0,60,60",
        "--spacing",
        "0.5",
        "-o",
        str(output),
        *tail,
    ]


#: verb -> (library call, its exception, its argv).
_VERBS = {
    "cut": (_cut, CutError, _cut_argv),
    "fill": (_fill, FillError, _fill_argv),
}


def _place(tmp_path, source_kind, name, place, seeded):
    """The input of ``source_kind`` under `tmp_path`, and the path `-o` names:
    beside the input, or in a directory of their own. When ``seeded`` it
    already holds a file, as do the cell files KLayout would write there
    where they are not the input's own. Returns both paths."""
    source = _INPUTS[source_kind](tmp_path / "src")
    directory = source.parent if place == "beside_input" else tmp_path / "out"
    directory.mkdir(exist_ok=True)
    if seeded:
        for name_there in (name, "TOP.mag", "SUB.mag"):
            if not (directory / name_there).exists():
                (directory / name_there).write_bytes(_SEED)
    return source, directory / name


def _tree(root):
    """Every entry under ``root`` by relative path: a file's bytes, `None`
    for a directory."""
    return {
        str(path.relative_to(root)): path.read_bytes() if path.is_file() else None
        for path in root.rglob("*")
    }


def _cells(path, layer):
    """Each cell of the stream at ``path`` with its shape count on ``layer``."""
    layout = kdb.Layout()
    layout.read(str(path))
    index = layout.find_layer(*layer)
    return {
        cell.name: cell.shapes(index).size() if index is not None else 0
        for cell in layout.each_cell()
    }


def _assert_names_the_alternatives(message):
    assert "Magic output is not supported" in message
    assert "GDSII" in message and "OASIS" in message


# --- Library: a Magic output name is refused ----------------------------------


@pytest.mark.parametrize("seeded", [False, True], ids=["fresh", "seeded"])
@pytest.mark.parametrize("place", ["beside_input", "elsewhere"])
@pytest.mark.parametrize("source_kind", sorted(_INPUTS))
@pytest.mark.parametrize("name", _MAGIC_NAMES)
@pytest.mark.parametrize("verb", sorted(_VERBS))
def test_a_name_selecting_the_magic_writer_is_refused_and_nothing_changes(
    tmp_path, verb, name, source_kind, place, seeded
):
    """The refused run exits before it reads the input: an input that does
    not exist gets the same refusal as a readable one. No file at `-o`, no
    cell file beside it, and nothing seeded loses its bytes."""
    run, error, _ = _VERBS[verb]
    source, output = _place(tmp_path, source_kind, name, place, seeded)
    before = _tree(tmp_path)

    with pytest.raises(error) as excinfo:
        run(source, output)

    message = str(excinfo.value)
    assert getattr(excinfo.value, "code", None) is None
    assert str(output) in message
    _assert_names_the_alternatives(message)
    assert _tree(tmp_path) == before


@pytest.mark.parametrize("name", ["out.gds", "out.oas"])
@pytest.mark.parametrize("verb", sorted(_VERBS))
def test_gds_input_is_written_to_gdsii_or_oasis(tmp_path, verb, name):
    """The copy keeps its hierarchy in either recommended output format."""
    run, _, _ = _VERBS[verb]
    source = _write_gds_input(tmp_path / "src")
    before = _tree(source.parent)
    output = tmp_path / name

    report = run(source, output)

    assert report["output"] == str(output)
    stream = output.read_bytes()
    if name.endswith(".oas"):
        assert stream.startswith(b"%SEMI-OASIS")
    else:
        assert stream.startswith(_GDS2_HEADER)
    if verb == "cut":
        assert _cells(output, _CUT_LAYER) == {"SUB": 1, "TOP": 0}
    else:
        fill = _cells(output, _FILL)
        assert fill["SUB"] == 0 and fill["TOP"] > 0
    assert _tree(source.parent) == before


@pytest.mark.parametrize("name", _GDS2_NAMES)
@pytest.mark.parametrize("verb", sorted(_VERBS))
def test_a_name_klayout_does_not_resolve_to_magic_is_written(tmp_path, verb, name):
    """The refusal follows KLayout's own name-to-format selection. A name it
    leaves unresolved is written, as the GDS2 stream the shared writer falls
    back to (#9578)."""
    run, _, _ = _VERBS[verb]
    source = _write_gds_input(tmp_path / "src")
    output = tmp_path / name

    run(source, output)

    assert output.read_bytes().startswith(_GDS2_HEADER)


@pytest.mark.parametrize("source_kind", ["gds_input", "missing_input"])
@pytest.mark.parametrize("name", _MAGIC_NAMES)
def test_fill_rules_refuses_magic_output_and_nothing_changes(
    tmp_path, capfd, name, source_kind
):
    """`klt fill --rules` writes the layout through its own path, which refuses
    the same names before it reads the input."""
    source, output = _place(tmp_path, source_kind, name, "beside_input", True)
    rules = tmp_path / "rules.json"
    rule = {
        "layer": list(_DRAWN),
        "fill_layer": list(_FILL),
        "spacing_um": 0.5,
        "fill_size_um": 1.0,
    }
    rules.write_text(json.dumps({"layers": [rule]}), encoding="utf-8")
    before = _tree(tmp_path)

    with pytest.raises(FillError) as excinfo:
        run_fill_rules(str(source), str(rules), str(output), extent_um=(0, 0, 60, 60))

    message = str(excinfo.value)
    assert str(output) in message
    _assert_names_the_alternatives(message)
    assert _tree(tmp_path) == before

    argv = ["fill", str(source), "--rules", str(rules), "--extent", "0,0,60,60"]
    assert main([*argv, "-o", str(output), "--format", "json"]) == 1

    captured = capfd.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"] == {"command": "fill", "message": message}
    assert _tree(tmp_path) == before


# --- Library: the shared check ------------------------------------------------


@pytest.mark.parametrize("name", _MAGIC_NAMES)
def test_the_problem_names_the_path_and_the_alternatives(name):
    message = magic_output_problem(f"src/{name}")

    assert message is not None
    assert message.startswith("Magic output is not supported: 'src/")
    assert f"src/{name}'" in message
    assert message.rstrip().endswith(
        "name a GDSII (.gds) or OASIS (.oas) output instead"
    )


@pytest.mark.parametrize(
    "name",
    [
        "out.gds",
        "out.gds.gz",
        "out.oas",
        "out.oas.gz",
        "out.GDS",
        "out.OAS",
        *_GDS2_NAMES,
    ],
)
def test_no_problem_for_a_name_written_as_one_stream(name):
    assert magic_output_problem(name) is None


# --- CLI ----------------------------------------------------------------------


@pytest.mark.parametrize("name", [*_MAGIC_NAMES, "two\nlines.mag"])
@pytest.mark.parametrize("verb", sorted(_VERBS))
def test_cli_refusal_is_one_envelope_and_leaves_every_file_alone(
    tmp_path, capfd, verb, name
):
    """The regression from the issue, `-o` beside the input: exit 1 instead
    of 0, empty stdout, and the whole of stderr is one envelope."""
    _, _, argv = _VERBS[verb]
    source = _write_magic_input(tmp_path / "src")
    output = source.parent / name
    before = _tree(tmp_path)

    code = main(argv(source, output, "--format", "json"))

    captured = capfd.readouterr()
    assert code == 1
    assert captured.out == ""
    envelope = json.loads(captured.err)
    assert envelope == {
        "schema_version": 1,
        "error": {"command": verb, "message": envelope["error"]["message"]},
    }
    assert str(output) in envelope["error"]["message"]
    _assert_names_the_alternatives(envelope["error"]["message"])
    assert _tree(tmp_path) == before


@pytest.mark.skipif(
    os.name != "posix" or os.fsdecode(b"\xff") != "\udcff",
    reason="requires an undecodable POSIX filename byte",
)
@pytest.mark.parametrize("name", [b"tile_\xff.mag", b"tile_\xff.MAG.gz"])
@pytest.mark.parametrize("verb", sorted(_VERBS))
def test_cli_preserves_magic_output_with_undecodable_name(tmp_path, capfd, verb, name):
    _, _, argv = _VERBS[verb]
    source = _write_gds_input(tmp_path / "src")
    cell = _write_magic_input(tmp_path / "cells")
    output = cell.with_name(os.fsdecode(name))
    try:
        output.write_bytes(cell.read_bytes())
    except OSError as exc:
        if exc.errno in (errno.EINVAL, errno.EILSEQ):
            pytest.skip("filesystem requires UTF-8 filenames")
        raise
    before = _tree(tmp_path)

    code = main(argv(source, output, "--format", "json"))

    captured = capfd.readouterr()
    assert code == 1
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == verb
    assert str(output) in error["message"]
    _assert_names_the_alternatives(error["message"])
    assert _tree(tmp_path) == before


@pytest.mark.parametrize("name", [*_MAGIC_NAMES, "two\nlines.mag"])
@pytest.mark.parametrize("verb", sorted(_VERBS))
def test_cli_text_refusal_is_one_line(tmp_path, capfd, verb, name):
    _, _, argv = _VERBS[verb]
    source = _write_magic_input(tmp_path / "src")
    output = source.parent / name
    before = _tree(tmp_path)

    code = main(argv(source, output))

    captured = capfd.readouterr()
    assert code == 1
    assert captured.out == ""
    (line,) = captured.err.splitlines()
    assert line.startswith(f"klt {verb}: Magic output is not supported: ")
    assert str(output).replace("\n", r"\n") in line
    _assert_names_the_alternatives(line)
    assert _tree(tmp_path) == before


@pytest.mark.parametrize("name", ["out.gds", "out.oas"])
@pytest.mark.parametrize("verb", sorted(_VERBS))
def test_magic_input_is_refused_for_stream_output(tmp_path, capfd, verb, name):
    run, error, argv = _VERBS[verb]
    source = _write_magic_input(tmp_path / "src")
    output = tmp_path / name
    output.write_bytes(_SEED)
    before = _tree(tmp_path)

    with pytest.raises(error, match="Magic input is not supported") as excinfo:
        run(source, output)
    assert _tree(tmp_path) == before

    assert main(argv(source, output, "--format", "json")) == 1

    captured = capfd.readouterr()
    assert captured.out == ""
    envelope = json.loads(captured.err)
    assert envelope["error"] == {"command": verb, "message": str(excinfo.value)}
    assert _tree(tmp_path) == before


@pytest.mark.parametrize("name", ["out.gds", "out.oas"])
@pytest.mark.parametrize("verb", sorted(_VERBS))
def test_cli_accepts_gds_input_named_mag(tmp_path, capfd, verb, name):
    """The input format follows its content, while the output follows its name."""
    _, _, argv = _VERBS[verb]
    source = _write_gds_input(tmp_path / "src").rename(tmp_path / "src" / "TOP.mag")
    before = _tree(source.parent)
    output = tmp_path / name

    assert main(argv(source, output, "--format", "json")) == 0

    assert json.loads(capfd.readouterr().out)["output"] == str(output)
    assert sorted(_cells(output, _FILL)) == ["SUB", "TOP"]
    assert _tree(source.parent) == before
