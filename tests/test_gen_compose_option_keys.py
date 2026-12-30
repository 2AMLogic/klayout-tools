"""``klt gen-compose`` rejects unknown ``request.options`` keys (#12004).

``options`` was read key by key, so a misspelt ``output`` was dropped and the
composed stream went to the default ``<cell_name>.gds`` in the current
directory, with exit ``0`` and no warning.
"""

from __future__ import annotations

import pytest

from helpers.output_alias import tree
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.gen_compose import compose
from test_gen_compose import pdk_root as pdk_root
from test_route_compose_output_alias import (
    _block,
    _block_stream,
    _compose_request,
    _refusal,
    _request_file,
    _run,
    _top_cells,
)

pytestmark = pytest.mark.usefixtures("pdk_isolation")

#: What each mode adds to the request. Both re-enter ``compose()``, and each has
#: requirements of its own that this request does not meet: the key check has to
#: come ahead of them.
MODES = {
    "plain": {},
    "compact": {"options": {"compact": True}},
    "suggest_layers": {
        "routing": {"layer_role": "metal", "width_um": 0.17, "suggest_layers": True}
    },
}


def _one_block_request(tmp_path, pdk_root):
    gds = _block_stream(tmp_path / "a.gds", "a")
    return _compose_request(pdk_root, [_block("cell", "a", gds, "a")], cell_name="t")


@pytest.mark.parametrize("existing", [False, True], ids=["absent", "existing"])
@pytest.mark.parametrize("mode", MODES)
def test_unknown_option_keys_are_refused_before_anything_is_written(
    tmp_path, capsys, monkeypatch, pdk_root, mode, existing
):
    """Exit 1 naming every unknown key; the default output is neither created
    nor changed."""
    request = _one_block_request(tmp_path, pdk_root)
    added = dict(MODES[mode])
    request["options"] |= added.pop("options", {})
    request["options"] |= {"zzz": 1, "output_path": "build/x.gds"}
    request |= added
    if existing:
        (tmp_path / "t.gds").write_bytes(b"not to be replaced")
    path = _request_file(tmp_path, monkeypatch, request)
    before = tree(tmp_path)

    code, out, err = _run(capsys, "gen-compose", path)

    assert (code, out) == (1, "")
    assert _refusal(err, "gen-compose") == (
        "unknown field(s) in `klt gen-compose` request.options: output_path, zzz "
        "-- known fields: boundary, cell_name, check_placement, compact, output"
    )
    assert tree(tmp_path) == before


def test_every_documented_key_and_comment_are_accepted(tmp_path, pdk_root):
    request = _one_block_request(tmp_path, pdk_root)
    output = tmp_path / "out.gds"
    request["options"] = {
        "cell_name": "t",
        "output": str(output),
        "boundary": {"bbox_um": {"x0": 0, "y0": 0, "x1": 5, "y1": 5}},
        "check_placement": True,
        "compact": False,
        "_comment": ["re-run with", "klt gen-compose request.json"],
    }

    report = compose(request)

    assert report["gds_path"] == str(output)
    assert report["warnings"] == []
    assert _top_cells(output) == ["t"]
