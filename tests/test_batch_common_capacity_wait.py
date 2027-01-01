"""Direct tests for ``_batch_common.resolve_capacity_wait_s``, the one
capacity-wait resolver ``klt drc`` and ``klt lvs`` share (issue #12329).

Its messages are the JSON contract's ``error.message``, so each is asserted
whole, for both verbs, through the shared helper and through each module's
public ``resolve_capacity_wait_s``. In a file of its own so
``tests/test_batch_common.py`` keeps headroom under the 500-line file-size
ratchet."""

from __future__ import annotations

import copy

import pytest

from klayout_tools import _batch_common, drc_batch, lvs_batch
from klayout_tools.sim_errors import SimError

VERBS = [
    pytest.param("drc", drc_batch, drc_batch.DrcBatchError, id="drc"),
    pytest.param("lvs", lvs_batch, lvs_batch.LvsBatchError, id="lvs"),
]

_NOT_AN_OBJECT = "`klt {verb}` request field 'batch' must be a JSON object"
_REFUSED_WAIT = (
    "--wait-for-capacity / batch.capacity_wait_s must be a non-negative number "
    "of seconds (got {got})"
)

#: ``(flag, batch_spec, message)`` for a ``batch`` value that is refused before
#: the wait itself is looked at; ``{verb}`` is the only part that varies.
SHAPE_REFUSALS = [
    (None, [], _NOT_AN_OBJECT),
    (None, 0, _NOT_AN_OBJECT),
    (30.0, "90", _NOT_AN_OBJECT),
    (
        None,
        {"zeta": 1, "capacity_wait_s": 5, "alpha": 2},
        "`klt {verb}` request field 'batch' has unknown key(s) alpha, zeta "
        "(only capacity_wait_s is supported)",
    ),
    (
        7.0,
        {"hosts": 2},
        "`klt {verb}` request field 'batch' has unknown key(s) hosts "
        "(only capacity_wait_s is supported)",
    ),
]

#: ``(flag, batch_spec, message)`` for a wait ``klt sim``'s knob parser
#: refuses: its ``request.batch`` becomes the flag and field a ``klt drc`` /
#: ``klt lvs`` caller can actually set, and no verb is named.
WAIT_REFUSALS = [
    (None, {"capacity_wait_s": -1}, _REFUSED_WAIT.format(got="-1")),
    (None, {"capacity_wait_s": True}, _REFUSED_WAIT.format(got="True")),
    (None, {"capacity_wait_s": "60"}, _REFUSED_WAIT.format(got="'60'")),
    (-5.0, None, _REFUSED_WAIT.format(got="-5.0")),
    (-5.0, {"capacity_wait_s": 90}, _REFUSED_WAIT.format(got="-5.0")),
]


def _refusals(verb, module, err_cls, flag, batch_spec):
    """The error from the shared helper and from the module's public
    resolver, for the same input."""
    with pytest.raises(err_cls) as direct:
        _batch_common.resolve_capacity_wait_s(flag, batch_spec, verb, err_cls)
    with pytest.raises(err_cls) as public:
        module.resolve_capacity_wait_s(flag, batch_spec)
    return direct.value, public.value


@pytest.mark.parametrize(("verb", "module", "err_cls"), VERBS)
@pytest.mark.parametrize(("flag", "batch_spec", "message"), SHAPE_REFUSALS)
def test_a_malformed_batch_object_names_the_verb(
    verb, module, err_cls, flag, batch_spec, message
) -> None:
    before = copy.deepcopy(batch_spec)
    direct, public = _refusals(verb, module, err_cls, flag, batch_spec)
    assert str(direct) == str(public) == message.format(verb=verb)
    assert type(direct) is type(public) is err_cls
    assert direct.code is None and public.code is None
    assert direct.__cause__ is None and public.__cause__ is None
    assert batch_spec == before


@pytest.mark.parametrize(("verb", "module", "err_cls"), VERBS)
@pytest.mark.parametrize(("flag", "batch_spec", "message"), WAIT_REFUSALS)
def test_a_refused_wait_names_the_flag_and_field_not_request_batch(
    verb, module, err_cls, flag, batch_spec, message
) -> None:
    before = copy.deepcopy(batch_spec)
    direct, public = _refusals(verb, module, err_cls, flag, batch_spec)
    assert str(direct) == str(public) == message
    assert type(direct) is type(public) is err_cls
    assert direct.code is None and public.code is None
    # The knob parser's own error stays attached as the cause.
    for error in (direct, public):
        assert isinstance(error.__cause__, SimError)
        assert "request.batch.capacity_wait_s" in str(error.__cause__)
    assert batch_spec == before


@pytest.mark.parametrize(("verb", "module", "err_cls"), VERBS)
@pytest.mark.parametrize(
    ("flag", "batch_spec", "expected"),
    [
        (None, None, 0.0),
        (None, {}, 0.0),
        (None, {"capacity_wait_s": 90}, 90.0),
        (30.0, {"capacity_wait_s": 90}, 30.0),
        (30.0, None, 30.0),
        # A zero flag is still a stated flag: it overrides the request field.
        (0.0, {"capacity_wait_s": 90}, 0.0),
        # Only the selected value is validated, as for ``klt sim``.
        (30.0, {"capacity_wait_s": -1}, 30.0),
    ],
)
def test_flag_then_request_field_then_zero(
    verb, module, err_cls, flag, batch_spec, expected
) -> None:
    before = copy.deepcopy(batch_spec)
    direct = _batch_common.resolve_capacity_wait_s(flag, batch_spec, verb, err_cls)
    public = module.resolve_capacity_wait_s(flag, batch_spec)
    assert direct == public == expected
    assert isinstance(direct, float) and isinstance(public, float)
    # The override is applied to a copy: the caller's request is untouched.
    assert batch_spec == before
