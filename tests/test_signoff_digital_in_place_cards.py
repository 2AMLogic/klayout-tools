"""Item 7 requires a matching switching card for every testbench and source."""

import pytest

from klayout_tools.signoff_pex_disclosure import REASON_DIGITAL_NOT_IN_PLACE
from test_signoff_digital_in_place import (
    _BLOCK,
    _COUPLED,
    _OPTION,
    _edited,
    _item7,
    _stimulus,
)

_CARD = _BLOCK["stimulus"]["cards"][0]


@pytest.mark.parametrize(
    "cards",
    [
        None,
        [],
        [_CARD, _CARD],
        ["Vsw"],
        [{**_CARD, "testbench": 7}],
        [{**_CARD, "testbench": False}],
        [{**_CARD, "source": "Vother"}],
        [{**_CARD, "source": []}],
        [{**_CARD, "card": "Vother A 0 PULSE(0 1 1n)"}],
        [{**_CARD, "card": "Vsw A 0 DC 0 ; former PULSE(0 1 1n)"}],
        [{**_CARD, "card": "Vsw A 0 DC 0\nVx B 0 PULSE(0 1 1n)"}],
    ],
)
def test_missing_or_inconsistent_source_card_is_unmet(tmp_path, cards):
    stimulus = _stimulus(cards=cards)
    if cards is None:
        del stimulus["cards"]
    envelope = {**_COUPLED, "digital_in_place": _edited(stimulus=stimulus)}
    assert _item7(tmp_path, envelope, _OPTION)["reason"] == REASON_DIGITAL_NOT_IN_PLACE


def test_opt_in_requires_one_card_for_each_source_in_each_bench(tmp_path):
    sources = ["sw", "Vclk"]
    cards = [
        {"testbench": i, "source": source, "card": f"{card_name} A 0 PWL(0 0 1n 1)"}
        for i in range(2)
        for source, card_name in zip(sources, ["VSW", "vCLK"], strict=True)
    ]

    def grade(rows):
        block = _edited(stimulus=_stimulus(sources=sources, cards=rows))
        return _item7(
            tmp_path,
            {**_COUPLED, "testbenches": [{}, {}], "digital_in_place": block},
            _OPTION,
        )

    assert grade(cards)["status"] == "met"
    assert grade(cards[:-1])["reason"] == REASON_DIGITAL_NOT_IN_PLACE
    assert grade([*cards[:-1], cards[0]])["reason"] == REASON_DIGITAL_NOT_IN_PLACE


@pytest.mark.parametrize("benches", [None, [], "bench", [None]])
def test_opt_in_requires_testbenches_to_correspond_to_cards(tmp_path, benches):
    assert (
        _item7(tmp_path, {**_COUPLED, "testbenches": benches}, _OPTION)["reason"]
        == REASON_DIGITAL_NOT_IN_PLACE
    )
