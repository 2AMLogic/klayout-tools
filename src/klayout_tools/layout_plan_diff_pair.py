"""Width and strap parameters for differential-pair layout-plan groups."""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_number


def strap_splits_warning(group_id: str) -> str:
    return (
        f"device_groups (id '{group_id}'): derived params.strap_splits=true "
        "because the resolved splits is > 1 -- a diff_pair drawn without "
        "strapping leaves every sub-instance but one per device floating "
        "(issue #5557)"
    )


def _strap_decline_reason(
    unit_w: float | None, gate_contact: bool, family: str | None
) -> str:
    from .gen_diff_pair_strap import DIFF_PAIR_STRAP_FAMILIES, STRAP_CHANNEL_MIN_W_UM

    if unit_w is not None and unit_w < STRAP_CHANNEL_MIN_W_UM:
        return (
            f"the resolved unit w_um ({unit_w}) is below the strap's width floor "
            f"STRAP_CHANNEL_MIN_W_UM ({STRAP_CHANNEL_MIN_W_UM})"
        )
    if not gate_contact:
        return "the strap requires params.gate_contact=true"
    if family not in DIFF_PAIR_STRAP_FAMILIES:
        return f"strapping is unsupported on PDK family '{family}'"
    return ""


def apply_strap_splits(
    resolved: dict[str, Any],
    derived: dict[str, Any],
    group: dict[str, Any],
    overrides: dict[str, Any],
    family: str | None,
) -> list[str]:
    """Derive strapping for eligible split pairs and explain implicit choices.

    Use the generator's family and width limits and the effective gate-contact
    setting. Record a derived value so the executor can report a diverging
    override. Explicit strap requests go through normal generator validation.
    """
    if group["generator"] != "diff_pair":
        return []
    splits = overrides.get("splits", 2)
    if not (is_number(splits) and splits > 1):
        return []
    # The two `w_um` sources are in different units: an explicit
    # `params.w_um` override is already the per-unit PCell param
    # (`apply_diff_pair_unit_w_um` deliberately leaves it alone), while the
    # netlist-derived value is the whole matched device's width and still
    # needs the same `splits` division the resolved param gets. Dividing the
    # override too understated the unit width by a factor of `splits`, so a
    # plan whose per-unit width fit the strap silently derived nothing --
    # #5557's floating-sub-instances failure mode.
    unit_w: float | None
    if "w_um" in overrides:
        unit_w = overrides["w_um"]
        if not (is_number(unit_w) and unit_w > 0):
            return []  # the generator's own validator rejects it
    else:
        whole_w = derived.get("w_um")
        if whole_w is None:
            # No netlist W and no override: the PCell's own default
            # (0.42 um) applies -- exactly the strap's floor, so it fits.
            unit_w = None
        elif is_number(whole_w) and whole_w > 0:
            unit_w = whole_w / splits
        else:
            return []
    gate_contact = overrides.get("gate_contact", resolved.get("gate_contact", False))
    reason = _strap_decline_reason(unit_w, gate_contact, family)
    if reason:
        if "strap_splits" in overrides:
            return []
        return [
            f"device_groups (id '{group['id']}'): params.strap_splits was NOT "
            f"derived although the resolved splits is {splits} -- {reason}. "
            f"The group keeps the unstrapped sub-instance-level ports, so "
            f"{int(splits) - 1} of the {int(splits)} sub-instances per device "
            "stay unbound and floating (issue #5557)"
        ]
    derived["strap_splits"] = True
    resolved["strap_splits"] = True
    if "strap_splits" in overrides:
        return []
    return [strap_splits_warning(group["id"])]


def apply_diff_pair_unit_w_um(
    resolved: dict[str, Any],
    derived: dict[str, Any],
    group: dict[str, Any],
    overrides: dict[str, Any],
) -> list[str]:
    """Divide the netlist-derived ``w_um`` by the resolved ``splits`` for a
    ``diff_pair`` group (issue #1731's scope decision, moved here beside the
    other derived-param helpers). ``diff_pair``'s ``w_um`` PCell param is
    the *unit sub-instance* width, not the whole matched device's width --
    ``gen.py``'s ``_diff_pair_layout()`` draws each matched device as
    ``splits`` unit instances wide (default ``splits=2``).
    ``_netlist_derived_size_params()`` maps the digest's ``W`` straight onto
    ``w_um`` with no ``splits`` awareness, so a netlist device with ``W=20``
    would otherwise resolve ``w_um=20.0`` and draw a 40 um device -- 2x the
    schematic. Only the netlist-derived value is divided: an explicit
    ``params.w_um`` override is the caller directly setting the per-unit
    PCell param and is left alone. Returns any ``warnings[]`` entries."""
    if not (
        group["generator"] == "diff_pair"
        and "w_um" in derived
        and "w_um" not in overrides
    ):
        return []
    resolved_splits = overrides.get("splits", 2)
    is_valid_splits = is_number(resolved_splits) and resolved_splits > 0
    if not is_valid_splits:
        # An invalid `splits` override (non-numeric, non-positive) is left
        # for `gen_describe.py`'s own `_diff_pair_validate` to reject
        # (`params.splits must be >= 1`) rather than this module dividing by
        # a value it cannot itself validate.
        return []
    netlist_w = derived["w_um"]
    unit_w = netlist_w / resolved_splits
    resolved["w_um"] = unit_w
    if resolved_splits == 1:
        return []
    return [
        f"device_groups (id '{group['id']}'): diff_pair draws each "
        f"matched device as 'splits' unit instances wide, so the "
        f"netlist-derived w_um ({netlist_w}) was auto-divided by "
        f"the resolved splits ({resolved_splits}) to w_um="
        f"{unit_w} so the drawn device reproduces the netlist W"
    ]
