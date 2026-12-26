"""``klt route`` and ``klt gen-compose`` refuse an output that names an input
layout (issue #10962).

Both verbs read layout streams and write a new one; neither edits what it
read. Their output name is followed to the file it denotes, as the shared
writer follows it, and compared with each input as a file -- the guard
``klt cut`` and ``klt fill`` apply to theirs (#10764). Before, ``klt route``
with ``options.output`` equal to ``layout.gds_path``, and ``klt gen-compose``
with an output equal to a block's ``gds_path``, replaced that stream with
what they wrote and exited ``0``.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from helpers.output_alias import ALIAS_KINDS, aliased_output, tree
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.cli import main
from test_gen_compose import pdk_root as pdk_root
from test_gen_compose_blocking_net import _three_net_crossing_request

pytestmark = pytest.mark.usefixtures("pdk_isolation")

#: ``klt route`` anchors ``options.output`` at the request's directory before
#: the writer sees it, so a ``file:`` name is an ordinary file name there.
#: Every other spelling of the input still denotes it.
ROUTE_ALIAS_KINDS = [kind for kind in ALIAS_KINDS if not kind.startswith("url")]
#: ``klt gen-compose`` takes ``options.output`` as written and looks for its
#: directory first, which a ``~/`` or ``file://`` spelling does not name. The
#: rest reach the writer, where each named the input before this change.
COMPOSE_ALIAS_KINDS = ["same", "dot", "symlink", "hardlink", "url"]
BLOCK_SOURCES = ["cell", "generator_report"]

MET1 = (68, 20)
MET1_PIN = (68, 5)
LAYERS = [{"layer": 68, "datatype": 5}]
BOX = {"x0": 0.0, "y0": 0.0, "x1": 2.0, "y1": 1.0}
ROUTE_REFUSAL = "request.options.output must differ from request.layout.gds_path"
COMPOSE_REFUSAL = "request.options.output must differ from the gds_path of block '"


def _placed_layout(path):
    """``path`` holding the ``klt route`` fixture: two macros, each a met1 pad
    with a label, instantiated in one top cell."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("chip_top")
    for name, label, x in (("cell_a", "OUT", 0), ("cell_b", "IN", 60000)):
        cell = layout.create_cell(name)
        cell.shapes(layout.layer(*MET1)).insert(kdb.DBox(0, 0, 2, 2))
        cell.shapes(layout.layer(*MET1_PIN)).insert(kdb.DText(label, 1.0, 1.0))
        top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans(0, False, x, 0)))
    layout.write(str(path))
    return path


def _block_stream(path, cell):
    """``path`` holding one cell: a 2 x 1 um li1 (67/20) rectangle at the
    origin."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    layout.create_cell(cell).shapes(layout.layer(67, 20)).insert(
        kdb.Box(0, 0, 2000, 1000)
    )
    layout.write(str(path))
    return path


def _block(source, block_id, gds, cell):
    """One block whose geometry comes from ``gds``, spelled ``source``'s way."""
    if source == "cell":
        return {
            "id": block_id,
            "cell": {
                "gds_path": str(gds),
                "cell_name": cell,
                "bbox_um": BOX,
                "ports": [],
            },
        }
    return {
        "id": block_id,
        "generator_report": {
            "generator": "gen",
            "cell_name": cell,
            "gds_path": str(gds),
            "bbox_um": BOX,
        },
    }


def _route_request(gds, output=None):
    options = {} if output is None else {"output": output}
    return {
        "layout": {"gds_path": str(gds), "top_cell": "chip_top"},
        "pdk": {"variant": "sky130A"},
        "routing": {"layer_role": "metal2", "width_um": 0.28},
        "nets": [
            {
                "net": "LINK",
                "pins": [
                    {
                        "cell": "cell_a",
                        "label": "OUT",
                        "layers": LAYERS,
                        "direction_deg": 0,
                    },
                    {
                        "cell": "cell_b",
                        "label": "IN",
                        "layers": LAYERS,
                        "direction_deg": 180,
                    },
                ],
            }
        ],
        "options": options,
    }


def _compose_request(pdk_root, blocks, output=None, cell_name="TOP"):
    """A row placement of ``blocks``; ``output`` left to its default when
    ``None``, which writes ``<cell_name>.gds``."""
    options = {"cell_name": cell_name}
    if output is not None:
        options["output"] = output
    return {
        "pdk": {"variant": "sky130A", "root": str(pdk_root)},
        "blocks": blocks,
        "placement": {
            "strategy": "row",
            "order": [block["id"] for block in blocks],
            "spacing_um": 1.0,
        },
        "options": options,
    }


def _request_file(tmp_path, monkeypatch, request):
    """``request`` written into ``tmp_path``, which is also made the working
    directory: a relative output name lands there, as it does for a caller."""
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return path


def _run(capsys, verb, request_path):
    """``klt <verb> --format json``; ``(exit code, stdout, stderr)``."""
    code = main([verb, str(request_path), "--format", "json"])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _refusal(stderr, verb):
    """The message of the one error envelope on ``stderr``."""
    envelope = json.loads(stderr)
    assert envelope["schema_version"] == 1
    assert envelope["error"]["command"] == verb
    return envelope["error"]["message"]


def _top_cells(path):
    layout = kdb.Layout()
    layout.read(str(path))
    return [cell.name for cell in layout.top_cells()]


# --- klt route ---------------------------------------------------------------


@pytest.mark.parametrize("kind", ROUTE_ALIAS_KINDS)
def test_route_output_naming_the_input_is_one_error_envelope(
    tmp_path, capsys, monkeypatch, kind
):
    """Exit 1, one envelope on stderr, and not a byte of the tree changed."""
    source = _placed_layout(tmp_path / "top.gds")
    output = aliased_output(source, kind, monkeypatch)
    path = _request_file(tmp_path, monkeypatch, _route_request(source, output))
    before = tree(tmp_path)

    code, out, err = _run(capsys, "route", path)

    assert (code, out) == (1, "")
    assert _refusal(err, "route").startswith(ROUTE_REFUSAL)
    assert tree(tmp_path) == before


def test_route_relative_output_naming_the_relative_input_is_refused(
    tmp_path, capsys, monkeypatch
):
    """The request as the issue spells it: one relative name for both."""
    _placed_layout(tmp_path / "top.gds")
    path = _request_file(tmp_path, monkeypatch, _route_request("top.gds", "top.gds"))
    before = tree(tmp_path)

    code, out, err = _run(capsys, "route", path)

    assert (code, out) == (1, "")
    assert _refusal(err, "route").startswith(ROUTE_REFUSAL)
    assert tree(tmp_path) == before


def test_route_writes_a_distinct_output_and_leaves_the_input(
    tmp_path, capsys, monkeypatch
):
    source = _placed_layout(tmp_path / "top.gds")
    original = source.read_bytes()
    path = _request_file(tmp_path, monkeypatch, _route_request(source, "routed.gds"))

    code, out, err = _run(capsys, "route", path)

    assert (code, err) == (0, "")
    report = json.loads(out)
    assert report["status"] == "clean"
    assert report["output"]["gds_path"] == str(tmp_path / "routed.gds")
    assert source.read_bytes() == original
    assert (tmp_path / "routed.gds").is_file()


def test_route_dry_run_writes_nothing(tmp_path, capsys, monkeypatch):
    source = _placed_layout(tmp_path / "top.gds")
    path = _request_file(tmp_path, monkeypatch, _route_request(source))
    before = tree(tmp_path)

    code, out, err = _run(capsys, "route", path)

    assert (code, err) == (0, "")
    report = json.loads(out)
    assert report["status"] == "clean" and report["output"] is None
    assert tree(tmp_path) == before


# --- klt gen-compose ---------------------------------------------------------


@pytest.mark.parametrize("kind", COMPOSE_ALIAS_KINDS)
def test_gen_compose_output_naming_a_cell_block_is_one_error_envelope(
    tmp_path, capsys, monkeypatch, pdk_root, kind
):
    """Exit 1, one envelope on stderr, and not a byte of the tree changed."""
    source = _block_stream(tmp_path / "a.gds", "A")
    _block_stream(tmp_path / "b.gds", "B")
    output = aliased_output(source, kind, monkeypatch)
    blocks = [_block("cell", "a", source, "A"), _block("cell", "b", "b.gds", "B")]
    path = _request_file(
        tmp_path, monkeypatch, _compose_request(pdk_root, blocks, output)
    )
    before = tree(tmp_path)

    code, out, err = _run(capsys, "gen-compose", path)

    assert (code, out) == (1, "")
    assert _refusal(err, "gen-compose").startswith(COMPOSE_REFUSAL + "a'")
    assert tree(tmp_path) == before


@pytest.mark.parametrize("source", BLOCK_SOURCES)
def test_gen_compose_relative_output_naming_a_relative_block_is_refused(
    tmp_path, capsys, monkeypatch, pdk_root, source
):
    """The request as the issue spells it: one relative name for both."""
    _block_stream(tmp_path / "a.gds", "A")
    _block_stream(tmp_path / "b.gds", "B")
    blocks = [_block(source, "a", "a.gds", "A"), _block(source, "b", "b.gds", "B")]
    path = _request_file(
        tmp_path, monkeypatch, _compose_request(pdk_root, blocks, "a.gds")
    )
    before = tree(tmp_path)

    code, out, err = _run(capsys, "gen-compose", path)

    assert (code, out) == (1, "")
    assert _refusal(err, "gen-compose").startswith(COMPOSE_REFUSAL + "a'")
    assert tree(tmp_path) == before


@pytest.mark.parametrize("source", BLOCK_SOURCES)
def test_gen_compose_defaulted_output_naming_a_block_is_refused(
    tmp_path, capsys, monkeypatch, pdk_root, source
):
    """No ``options.output``: the default ``<cell_name>.gds`` is checked too."""
    _block_stream(tmp_path / "a.gds", "A")
    blocks = [_block(source, "blk", "a.gds", "A")]
    path = _request_file(
        tmp_path, monkeypatch, _compose_request(pdk_root, blocks, cell_name="a")
    )
    before = tree(tmp_path)

    code, out, err = _run(capsys, "gen-compose", path)

    assert (code, out) == (1, "")
    assert _refusal(err, "gen-compose").startswith(COMPOSE_REFUSAL + "blk'")
    assert tree(tmp_path) == before


def test_gen_compose_suggesting_layers_refuses_the_output_too(
    tmp_path, capsys, monkeypatch, pdk_root
):
    """The layer search stages its trials elsewhere; the result it publishes
    is the caller's own output, refused like any other."""
    output = tmp_path / "bw.gds"  # the stream of the block ``bw``
    request, _reports = _three_net_crossing_request(tmp_path, pdk_root, output)
    request["routing"]["suggest_layers"] = True
    path = _request_file(tmp_path, monkeypatch, request)
    before = tree(tmp_path)

    code, out, err = _run(capsys, "gen-compose", path)

    assert (code, out) == (1, "")
    assert _refusal(err, "gen-compose").startswith(COMPOSE_REFUSAL + "bw'")
    assert tree(tmp_path) == before


def test_gen_compose_output_in_a_missing_directory_is_refused(
    tmp_path, capsys, monkeypatch, pdk_root
):
    _block_stream(tmp_path / "a.gds", "A")
    blocks = [_block("cell", "a", "a.gds", "A")]
    path = _request_file(
        tmp_path,
        monkeypatch,
        _compose_request(pdk_root, blocks, "missing_dir/top.gds"),
    )

    code, out, err = _run(capsys, "gen-compose", path)

    assert (code, out) == (1, "")
    assert _refusal(err, "gen-compose") == (
        f"output directory does not exist: {tmp_path / 'missing_dir'}"
    )


def test_gen_compose_writes_a_distinct_output_and_leaves_the_blocks(
    tmp_path, capsys, monkeypatch, pdk_root
):
    a = _block_stream(tmp_path / "a.gds", "A")
    b = _block_stream(tmp_path / "b.gds", "B")
    originals = (a.read_bytes(), b.read_bytes())
    blocks = [_block("cell", "a", a, "A"), _block("cell", "b", b, "B")]
    path = _request_file(
        tmp_path, monkeypatch, _compose_request(pdk_root, blocks, "top.gds")
    )

    code, out, err = _run(capsys, "gen-compose", path)

    assert (code, err) == (0, "")
    report = json.loads(out)
    assert report["gds_path"] == "top.gds"
    assert _top_cells(tmp_path / "top.gds") == ["TOP"]
    assert (a.read_bytes(), b.read_bytes()) == originals
