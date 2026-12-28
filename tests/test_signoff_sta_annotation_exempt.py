"""Issue #11618 at the strict consumer: `klt signoff`'s opt-in item 5
`require_annotation_complete` reads the `klt sta` producer's verdict, so an
omitted supply net or loadless input port -- exempt connectivity -- passes
once the producer stops counting it, while a connected omission still fails.
"""

import pytest

from klayout_tools import post_route_sta as sta
from klayout_tools._sta_driver_evidence import (
    SPEF_LOADLESS_INPUTS_BEGIN,
    SPEF_LOADLESS_INPUTS_END,
)
from klayout_tools._sta_request_diag import (
    SPEF_EXEMPT_NETS_BEGIN,
    SPEF_EXEMPT_NETS_END,
    SPEF_MISSING_NETS_BEGIN,
    SPEF_MISSING_NETS_END,
)
from test_post_route_sta import (
    _ANNOTATED_PATH,
    _UNANNOTATED_PATH,
    _delay_blocks,
    _listed_stdout,
)
from test_signoff import STA_SINGLE_CORNER_CLEAN_ENVELOPE, _grade_sta_item_5


def _loadless_block(ports):
    return "\n".join([SPEF_LOADLESS_INPUTS_BEGIN, *ports, SPEF_LOADLESS_INPUTS_END])


def _produced_sta_block(design_annotated, design_total, exempt, unannotated, loadless):
    """A real ``spef_annotation`` block: ``klt sta``'s own
    ``_spef_annotation_block`` over marker-delimited engine output shaped
    like OpenROAD's on the issue's three-net, one-flop fixture."""
    missing = ["conn"] if design_total > design_annotated else []
    stdout = "\n".join(
        [
            sta._SPEF_NET_CHECK_BEGIN,
            "3 3",
            f"{design_annotated} {design_total}",
            sta._SPEF_NET_CHECK_END,
            SPEF_MISSING_NETS_BEGIN,
            *missing,
            SPEF_MISSING_NETS_END,
            SPEF_EXEMPT_NETS_BEGIN,
            str(exempt),
            SPEF_EXEMPT_NETS_END,
            _delay_blocks(_UNANNOTATED_PATH, _ANNOTATED_PATH),
            _listed_stdout(unannotated, [], []),
            _loadless_block([f"KLT_LOADLESS_INPUT {p}" for p in loadless]),
        ]
    )
    run = sta.OpenRoadResult(returncode=0, stdout=stdout, stderr="", engine_log=None)
    return sta._spef_annotation_block(run, ["clk", "d", "q"])


@pytest.mark.parametrize(
    ("case", "exempt", "unannotated", "loadless"),
    [
        ("loadless_input", 1, ["unused"], ["unused"]),
        ("power_net", 1, [], []),
        ("ground_net", 1, [], []),
    ],
)
def test_require_annotation_complete_accepts_exempt_connectivity(
    tmp_path, case, exempt, unannotated, loadless
):
    """An omitted supply net or loadless input port is not a coverage
    shortfall: the producer reports them complete with a null warning, and
    the strict item 5 annotation check accepts that evidence."""
    block = _produced_sta_block(3, 3, exempt, unannotated, loadless)
    assert block["annotation_complete"] is True
    assert block["annotation_warning"] is None
    assert block["unannotated_driver_count"] == len(unannotated)
    envelope = {**STA_SINGLE_CORNER_CLEAN_ENVELOPE, "spef_annotation": block}

    item = _grade_sta_item_5(tmp_path, envelope, require_annotation_complete=True)

    assert item["status"] == "met"


def test_require_annotation_complete_still_refuses_a_connected_omission(tmp_path):
    """The same input once it drives an instance load, omitted from the SPEF
    beside an exempt supply net: the producer keeps the verdict false, names
    the omission in its coverage evidence, and the strict check refuses it."""
    block = _produced_sta_block(3, 4, 1, ["conn"], [])
    assert block["annotation_complete"] is False
    assert block["design_nets_missing_sample"] == ["conn"]
    assert block["unannotated_driver_sample"] == ["conn"]
    envelope = {**STA_SINGLE_CORNER_CLEAN_ENVELOPE, "spef_annotation": block}

    item = _grade_sta_item_5(tmp_path, envelope, require_annotation_complete=True)

    assert item["status"] == "unmet"
    assert item["reason"] == "check_failed"
    (shortfall,) = item["detail"]["sta_annotation_incomplete"]
    assert "only 3 of 4 nets" in shortfall["annotation_warning"]
    assert "1 driver(s)" in shortfall["annotation_warning"]
    assert "(first: conn, net_with_other_pins)" in shortfall["annotation_warning"]
