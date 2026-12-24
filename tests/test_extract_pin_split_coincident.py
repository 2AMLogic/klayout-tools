"""Two pin labels with no resistance between them, in ``--resistance-network``.

#10720 gives each label position its own pin. #10576 makes network terminals
0 ohm apart one node. Two pins cannot be one node: written that way, one of
them was left on no card at all.
"""

import pytest

from test_extract_pin_split import AIN, PAD, _nmos, _Run, _wire


@pytest.mark.parametrize("layout", [_nmos, _wire])
def test_labels_1_nm_apart_stay_on_one_connected_pin(tmp_path, layout):
    near = ("AIN", PAD[1] + 1, PAD[2])
    run = _Run(tmp_path, layout(PAD, near))

    assert "AIN|PAD" in run.ports
    assert not {"AIN", "PAD"} & set(run.ports)
    labels = run.labels("AIN|PAD")
    assert (labels["separate_pins"], labels["pins"]) == (False, [])
    assert labels["reason"] == "coincident_labels"
    used = {node for card in run.cards for node in card[1:]}
    assert set(run.ports) <= used


@pytest.mark.parametrize("layout", [_nmos, _wire])
@pytest.mark.parametrize("step", [10, 100, AIN[1] - PAD[1]])
def test_labels_further_apart_are_pins_with_the_wire_between_them(
    tmp_path, layout, step
):
    run = _Run(tmp_path, layout(PAD, ("AIN", PAD[1] + step, PAD[2])))

    assert {"AIN", "PAD"} <= set(run.ports)
    # 0.4 um wide Metal1 at 0.09 ohm/square.
    route = step / 400 * 0.09
    assert run.ohms("AIN", "PAD")["AIN", "PAD"] == pytest.approx(route, rel=1e-6)
