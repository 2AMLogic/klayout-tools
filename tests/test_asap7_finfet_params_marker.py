"""`adapt_extracted_netlist` accepts a ``PARAMS:`` separator on ``M`` cards (#8284).

The adapter's input compatibility, not ngspice syntax: ngspice rejects the
marker on a native ``M`` instance, but a third-party producer may write it
before the assignments. The marker is dropped from the ``N`` card; every
refusal that fires for a genuinely malformed unmarked card still fires for
the marked one.

Split out of ``tests/test_asap7_finfet.py`` (at its 1627-line ratchet
ceiling) like the comment pass-through pin next door.
"""

from __future__ import annotations

import pytest

from klayout_tools import asap7_bsimcmg

_UNMARKED = "M1 d g s b nfet L=0.02U W=0.081U NFIN=4\n"


@pytest.mark.parametrize("marker", ["PARAMS:", "params:", "Params:"])
def test_params_marker_is_dropped_and_card_adapts_like_the_unmarked_one(marker):
    assert (
        asap7_bsimcmg.adapt_extracted_netlist(f"M1 d g s b nfet {marker} NFIN=4")
        == "N1 d g s b nfet NFIN=4"
    )
    marked = _UNMARKED.replace("nfet ", f"nfet {marker} ")
    assert asap7_bsimcmg.adapt_extracted_netlist(marked) == (
        asap7_bsimcmg.adapt_extracted_netlist(_UNMARKED)
    )


def test_marker_without_assignments_still_requires_nfin():
    with pytest.raises(ValueError, match="no NFIN"):
        asap7_bsimcmg.adapt_extracted_netlist("M1 d g s b nfet PARAMS:\n")


@pytest.mark.parametrize(
    "card",
    ["M1 d g s nfet PARAMS: NFIN=3", "M1 d g s b nfet x PARAMS: NFIN=3"],
    ids=["missing-bulk", "extra-node"],
)
def test_marked_card_with_wrong_node_count_is_still_refused(card):
    with pytest.raises(ValueError, match="unexpected FinFET card shape"):
        asap7_bsimcmg.adapt_extracted_netlist(card + "\n")


def test_marked_card_with_mis_scaling_param_is_still_refused():
    with pytest.raises(ValueError, match="carries NF="):
        asap7_bsimcmg.adapt_extracted_netlist("M1 d g s b nfet PARAMS: NFIN=3 NF=2\n")
