"""Magic output from `klt route`, `klt clip` and `klt gen-compose` is refused
(issue #10753).

A Magic layout is one file per cell, and KLayout writes each cell file beside
the path the output names, under the cell's own name. `klt cut` and `klt fill`
refuse every name that selects KLayout's Magic writer (#10748); these three
verbs still handed such a name to the writer. With the output beside other
Magic files, `klt route` rewrote every one of them and exited `0`, and
`klt clip` and `klt gen-compose` emptied the file the output named. All three
now refuse the name before any input is read, with the same message. These
tests pin the refusal, check that a refused run leaves every file as it was,
and that GDSII and OASIS output, and a `klt route` dry run, work as before.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any, NamedTuple

import klayout.db as kdb
import pytest

from helpers.output_alias import tree
from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools._c_stdout import magic_output_problem
from klayout_tools.cli import main
from klayout_tools.clip import ClipError, run_clip
from klayout_tools.gen_compose import GenComposeError, compose
from klayout_tools.route_labelled import RouteError, route
from test_gen_compose_blocking_net import _three_net_crossing_request

pytestmark = pytest.mark.usefixtures("pdk_isolation")

VERBS = ["clip", "route", "gen-compose"]

#: Every output name here selects the `MAG` format in
#: `SaveLayoutOptions.set_format_from_filename`. The last three are the names
#: of the Magic design's own cell files, beside which the output is placed.
_MAGIC_NAMES = ["out.mag", "out.MAG", "out.mag.gz", "CHIP.mag", "A.mag", "B.mag"]

#: The issue's own output for each verb, each beside the input.
_ISSUE_OUTPUT = {"clip": "CHIP.mag", "route": "ROUTED.mag", "gen-compose": "A.mag"}

MET1 = (68, 20)
CHIP_BBOX = {"x0": 0.0, "y0": 0.0, "x1": 22.0, "y1": 2.0}
_GDS2_HEADER = b"\x00\x06\x00\x02"
_SEED = b"an earlier output\x00\xff"


class Verb(NamedTuple):
    """One verb as the tests drive it: its library call, the exception that
    call refuses with, and its ``klt`` argv. Both take the input layout and
    the output name; a request document is written under ``tmp_path``, so
    the input's directory holds nothing but the input."""

    run: Callable[[Path, str], Any]
    error: type[Exception]
    argv: Callable[[Path, str], list[str]]


def _design(directory: Path, *, lambda_metadata: bool) -> Path:
    """The issue's tree under ``directory``: ``in.gds`` holding ``CHIP``,
    which instantiates ``A`` and ``B``, each a 2 um met1 square, beside the
    Magic design ``CHIP.mag``, ``A.mag`` and ``B.mag`` as KLayout's own Magic
    writer leaves it. With ``lambda_metadata`` the stream carries, persisted,
    the ``lambda`` metadata a Magic read adds -- the input with which `klt
    route` used to rewrite all three cell files. Returns ``in.gds``."""
    directory.mkdir()
    layout = kdb.Layout()
    layout.dbu = 0.001
    top, met1 = layout.create_cell("CHIP"), layout.layer(*MET1)
    for index, name in enumerate("AB"):
        cell = layout.create_cell(name)
        cell.shapes(met1).insert(kdb.Box(0, 0, 2000, 2000))
        top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans(index * 20000, 0)))
    magic = kdb.SaveLayoutOptions()
    magic.format, magic.mag_lambda, magic.mag_tech = "MAG", 0.5, "sky130A"
    layout.write(str(directory / "CHIP.mag"), magic)
    if lambda_metadata:
        layout.add_meta_info(kdb.LayoutMetaInfo("lambda", "1.0", "", True))
    options = kdb.SaveLayoutOptions()
    options.write_context_info = True
    layout.write(str(directory / "in.gds"), options)
    assert sorted(path.name for path in directory.iterdir()) == [
        "A.mag",
        "B.mag",
        "CHIP.mag",
        "in.gds",
    ]
    return directory / "in.gds"


def _output(tmp_path: Path, gds: Path, name: str, place: str) -> Path:
    """``name`` beside the input, or in a directory of their own."""
    directory = gds.parent if place == "beside_input" else tmp_path / "out"
    directory.mkdir(exist_ok=True)
    return directory / name


def _route_request(gds: Path | str, output: str | None) -> dict[str, Any]:
    """The issue's request: one net from the edge of ``A`` to the edge of
    ``B``, on sky130A met2. No ``options.output`` is a dry run."""
    return {
        "layout": {"gds_path": str(gds), "top_cell": "CHIP"},
        "pdk": {"variant": "sky130A"},
        "routing": {"layer_role": "metal2", "width_um": 0.6},
        "nets": [
            {
                "net": "N",
                "pins": [
                    {"cell": "A", "x_um": 2.0, "y_um": 1.0, "direction_deg": 0},
                    {"cell": "B", "x_um": 0.0, "y_um": 1.0, "direction_deg": 180},
                ],
            }
        ],
        "options": {} if output is None else {"output": output},
    }


def _compose_request(pdk_root: Path, gds: Path | str, output: str) -> dict[str, Any]:
    """``CHIP`` placed alone. Its ``bbox_um`` is declared, so the block is
    not read until after the output path is checked."""
    return {
        "pdk": {"variant": "sky130A", "root": str(pdk_root)},
        "blocks": [
            {
                "id": "blk",
                "cell": {
                    "gds_path": str(gds),
                    "cell_name": "CHIP",
                    "bbox_um": CHIP_BBOX,
                    "ports": [],
                },
            }
        ],
        "placement": {"strategy": "row", "order": ["blk"], "spacing_um": 1.0},
        "options": {"cell_name": "TOP", "output": output},
    }


@pytest.fixture
def pdk_root(tmp_path):
    """A fabricated sky130A install, as `klt gen-compose` resolves one."""
    make_install(tmp_path / "pdk_install", "sky130A", assets=())
    return tmp_path / "pdk_install"


@pytest.fixture
def verbs(tmp_path, pdk_root):
    """The three verbs, each with its request document written to a path of
    its own under ``tmp_path``, outside the input's directory."""

    def run_route(gds, output):
        return route(_route_request(gds, output), str(gds.parent))

    def run_compose(gds, output):
        return compose(_compose_request(pdk_root, gds, output), str(gds.parent))

    def request_argv(verb, build):
        def argv(gds, output):
            path = tmp_path / f"{verb.replace('-', '_')}.json"
            path.write_text(json.dumps(build(gds, output)), encoding="utf-8")
            return [verb, str(path)]

        return argv

    def clip_argv(gds, output):
        return ["clip", str(gds), "--cell", "CHIP", "-o", output]

    return {
        "clip": Verb(
            lambda gds, output: run_clip(str(gds), output, cell="CHIP"),
            ClipError,
            clip_argv,
        ),
        "route": Verb(run_route, RouteError, request_argv("route", _route_request)),
        "gen-compose": Verb(
            run_compose,
            GenComposeError,
            request_argv("gen-compose", partial(_compose_request, pdk_root)),
        ),
    }


def _assert_names_the_alternatives(message: str) -> None:
    assert message.startswith("Magic output is not supported: ")
    assert "GDSII" in message and "OASIS" in message
    assert message.endswith("name a GDSII (.gds) or OASIS (.oas) output instead")


def _refusal(stderr: str, verb: str) -> str:
    """The message of the one error envelope on ``stderr``."""
    envelope = json.loads(stderr)
    assert envelope == {
        "schema_version": 1,
        "error": {"command": verb, "message": envelope["error"]["message"]},
    }
    return envelope["error"]["message"]


def _written(verb: str, report: dict[str, Any]) -> str:
    """The output path a success report names."""
    if verb == "route":
        return report["output"]["gds_path"]
    return report["gds_path" if verb == "gen-compose" else "output"]


def _top_cells(path: Path) -> list[str]:
    layout = kdb.Layout()
    layout.read(str(path))
    return [cell.name for cell in layout.top_cells()]


# --- Library: a Magic output name is refused ----------------------------------


@pytest.mark.parametrize("seeded", [False, True], ids=["fresh", "seeded"])
@pytest.mark.parametrize("place", ["beside_input", "elsewhere"])
@pytest.mark.parametrize("name", _MAGIC_NAMES)
@pytest.mark.parametrize("verb", VERBS)
def test_a_name_selecting_the_magic_writer_is_refused_and_nothing_changes(
    tmp_path, verbs, verb, name, place, seeded
):
    """The message is the one `klt cut` and `klt fill` refuse with. No file
    at the output, no cell file beside it, and nothing seeded or already
    there loses its bytes."""
    verb_ = verbs[verb]
    gds = _design(tmp_path / "src", lambda_metadata=True)
    output = _output(tmp_path, gds, name, place)
    if seeded and not output.exists():
        output.write_bytes(_SEED)
    before = tree(tmp_path)

    with pytest.raises(verb_.error) as excinfo:
        verb_.run(gds, str(output))

    assert str(excinfo.value) == magic_output_problem(str(output))
    assert getattr(excinfo.value, "code", None) is None
    assert f"'{output}'" in str(excinfo.value)
    _assert_names_the_alternatives(str(excinfo.value))
    assert tree(tmp_path) == before


@pytest.mark.parametrize("verb", VERBS)
def test_the_refusal_comes_before_the_input_is_read(tmp_path, verbs, verb):
    """An input that does not exist gets the same refusal as a readable one:
    each verb's missing-file error never appears."""
    verb_ = verbs[verb]
    missing = tmp_path / "src" / "absent.gds"
    output = tmp_path / "src" / "out.mag"
    before = tree(tmp_path)

    with pytest.raises(verb_.error) as excinfo:
        verb_.run(missing, str(output))

    assert str(excinfo.value) == magic_output_problem(str(output))
    assert tree(tmp_path) == before


@pytest.mark.parametrize("verb", VERBS)
def test_an_output_that_is_also_the_input_is_refused_for_magic(tmp_path, verbs, verb):
    """Both refusals apply to this output; the Magic one is reported, as it
    is for `klt cut` and `klt fill`."""
    verb_ = verbs[verb]
    _design(tmp_path / "src", lambda_metadata=True)
    source = tmp_path / "src" / "CHIP.mag"
    before = tree(tmp_path)

    with pytest.raises(verb_.error) as excinfo:
        verb_.run(source, str(source))

    assert str(excinfo.value) == magic_output_problem(str(source))
    assert tree(tmp_path) == before


# --- CLI ----------------------------------------------------------------------


@pytest.mark.parametrize("lambda_metadata", [True, False], ids=["lambda", "plain"])
@pytest.mark.parametrize("verb", VERBS)
def test_cli_issue_output_beside_the_magic_design_is_one_envelope(
    tmp_path, capfd, verbs, verb, lambda_metadata
):
    """The issue's rows. `klt route` used to exit `0` with a `lambda`-carrying
    input and rewrite `CHIP.mag`, `A.mag` and `B.mag`, and to leave a 0-byte
    `ROUTED.mag` without one; `klt clip` and `klt gen-compose` used to empty
    the file the output named."""
    gds = _design(tmp_path / "src", lambda_metadata=lambda_metadata)
    output = gds.parent / _ISSUE_OUTPUT[verb]
    argv = verbs[verb].argv(gds, str(output))
    before = tree(tmp_path)

    code = main([*argv, "--format", "json"])

    captured = capfd.readouterr()
    assert (code, captured.out) == (1, "")
    assert _refusal(captured.err, verb) == magic_output_problem(str(output))
    assert tree(tmp_path) == before


@pytest.mark.parametrize("place", ["beside_input", "elsewhere"])
@pytest.mark.parametrize("name", _MAGIC_NAMES + ["two\nlines.mag"])
@pytest.mark.parametrize("verb", VERBS)
def test_cli_refusal_is_one_envelope_and_leaves_every_file_alone(
    tmp_path, capfd, verbs, verb, name, place
):
    """Exit 1, one envelope on stderr, whatever the directory, the letter
    case or the content of the name."""
    gds = _design(tmp_path / "src", lambda_metadata=False)
    output = _output(tmp_path, gds, name, place)
    argv = verbs[verb].argv(gds, str(output))
    before = tree(tmp_path)

    code = main([*argv, "--format", "json"])

    captured = capfd.readouterr()
    assert (code, captured.out) == (1, "")
    assert _refusal(captured.err, verb) == magic_output_problem(str(output))
    assert tree(tmp_path) == before


@pytest.mark.parametrize("verb", VERBS)
def test_cli_text_refusal_is_one_line(tmp_path, capfd, verbs, verb):
    gds = _design(tmp_path / "src", lambda_metadata=False)
    output = gds.parent / "out.mag"
    argv = verbs[verb].argv(gds, str(output))
    before = tree(tmp_path)

    code = main(argv)

    captured = capfd.readouterr()
    assert (code, captured.out) == (1, "")
    (line,) = captured.err.splitlines()
    assert line == f"klt {verb}: {magic_output_problem(str(output))}"
    assert tree(tmp_path) == before


@pytest.mark.parametrize("verb", VERBS)
def test_a_relative_output_name_is_refused(tmp_path, capfd, monkeypatch, verbs, verb):
    """The request as the issue spells it. `klt route` anchors a relative
    output at the request's directory before the writer sees it, so its
    message names that path; `klt clip` and `klt gen-compose`, whose relative
    output is the working directory's, name it as given."""
    monkeypatch.chdir(tmp_path)
    _design(tmp_path / "src", lambda_metadata=False)
    argv = verbs[verb].argv(Path("src/in.gds"), "src/rel.mag")
    before = tree(tmp_path)
    named = str(tmp_path / "src" / "rel.mag") if verb == "route" else "src/rel.mag"

    code = main([*argv, "--format", "json"])

    captured = capfd.readouterr()
    assert (code, captured.out) == (1, "")
    assert _refusal(captured.err, verb) == magic_output_problem(named)
    assert tree(tmp_path) == before


# --- Output that is not Magic works as before ---------------------------------


@pytest.mark.parametrize("name", ["out.gds", "out.oas"])
@pytest.mark.parametrize("verb", VERBS)
def test_cli_gdsii_and_oasis_output_is_written(tmp_path, capfd, verbs, verb, name):
    """A separate output in either recommended format is written beside the
    Magic design, which keeps its bytes."""
    gds = _design(tmp_path / "src", lambda_metadata=False)
    before = tree(gds.parent)
    output = gds.parent / name

    code = main([*verbs[verb].argv(gds, str(output)), "--format", "json"])

    captured = capfd.readouterr()
    assert (code, captured.err) == (0, "")
    assert _written(verb, json.loads(captured.out)) == str(output)
    stream = output.read_bytes()
    assert stream.startswith(b"%SEMI-OASIS" if name.endswith(".oas") else _GDS2_HEADER)
    assert tree(gds.parent) == {**before, name: stream}


@pytest.mark.parametrize("name", ["out.Mag", "out"])
def test_a_name_klayout_does_not_resolve_to_magic_is_written(
    tmp_path, capfd, verbs, name
):
    """The refusal follows KLayout's own name-to-format selection, as it does
    for `klt cut` and `klt fill`: a name KLayout leaves unresolved is
    written, as the GDS2 stream the shared writer falls back to (#9578)."""
    gds = _design(tmp_path / "src", lambda_metadata=False)
    output = tmp_path / name

    code = main([*verbs["clip"].argv(gds, str(output)), "--format", "json"])

    captured = capfd.readouterr()
    assert (code, captured.err) == (0, "")
    assert output.read_bytes().startswith(_GDS2_HEADER)


def test_route_dry_run_writes_nothing(tmp_path, capfd):
    """No ``options.output``: the routed layout is reported, not written."""
    gds = _design(tmp_path / "src", lambda_metadata=True)
    request = tmp_path / "route.json"
    request.write_text(json.dumps(_route_request(gds, None)), encoding="utf-8")
    before = tree(tmp_path)

    code = main(["route", str(request), "--format", "json"])

    captured = capfd.readouterr()
    assert (code, captured.err) == (0, "")
    report = json.loads(captured.out)
    assert report["status"] == "clean" and report["output"] is None
    assert tree(tmp_path) == before


def test_gen_compose_default_output_is_written(tmp_path, capfd, monkeypatch, pdk_root):
    """No ``options.output``: the default ``<cell_name>.gds`` is written."""
    monkeypatch.chdir(tmp_path)
    gds = _design(tmp_path / "src", lambda_metadata=False)
    request = _compose_request(pdk_root, gds, "unused")
    del request["options"]["output"]
    path = tmp_path / "compose.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    before = tree(gds.parent)

    code = main(["gen-compose", str(path), "--format", "json"])

    captured = capfd.readouterr()
    assert (code, captured.err) == (0, "")
    assert json.loads(captured.out)["gds_path"] == "TOP.gds"
    assert _top_cells(tmp_path / "TOP.gds") == ["TOP"]
    assert tree(gds.parent) == before


def test_gen_compose_suggesting_layers_refuses_the_output_too(
    tmp_path, capfd, monkeypatch, pdk_root
):
    """The layer search stages its trials elsewhere, as GDSII; the result it
    publishes is the caller's own output, refused like any other."""
    request, _reports = _three_net_crossing_request(tmp_path, pdk_root, "unused")
    request["routing"]["suggest_layers"] = True
    request["options"]["output"] = "cross.mag"
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    before = tree(tmp_path)

    code = main(["gen-compose", str(path), "--format", "json"])

    captured = capfd.readouterr()
    assert (code, captured.out) == (1, "")
    assert _refusal(captured.err, "gen-compose") == magic_output_problem("cross.mag")
    assert tree(tmp_path) == before
