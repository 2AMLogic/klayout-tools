"""Text rendering of ``klt sta``'s ``net_electrical`` block (issue #11998).

Own module because ``sta_cmd.py`` sits at the file-size limit.
"""

from __future__ import annotations


def print_net_electrical(results: list[dict] | None, *, indent: str) -> None:
    """Per ``constraints.report_nets`` selection: one line for the net, one per
    slew and limit class, and one per violating pin. A value that was not
    measured prints its status or ``unavailable``, never a number."""
    for entry in results or ():
        ((kind, name),) = entry["selection"].items()
        label = f"{indent}net_electrical[{entry['index']}] {kind}={name}"
        if entry["status"] != "measured":
            print(f"{label}: {entry['status']} ({entry['reason']})")
            continue
        cap = entry["capacitance_pf"]
        print(
            f"{label}: driver={entry['driver_pin']} net={entry['net']} "
            f"loads={entry['load_count']} "
            f"capacitance_pf={'unavailable' if cap is None else cap}"
        )
        for key in ("worst_rise_slew", "worst_fall_slew"):
            slew = entry[key]
            value = (
                f"{slew['value_ns']} ns at {slew['pin']}"
                if slew["status"] == "measured"
                else slew["status"]
            )
            print(f"{indent}  {key}: {value}")
        for key in ("max_capacitance", "max_transition"):
            _print_limit_check(key, entry[key], indent=indent)


def _print_limit_check(key: str, check: dict, *, indent: str) -> None:
    if check["status"] == "unavailable":
        print(f"{indent}  {key}: unavailable")
        return
    print(
        f"{indent}  {key}: {check['status']} "
        f"(checked={check['checked_pin_count']}, "
        f"unlimited={len(check['unlimited_pins'])}, "
        f"skipped={len(check['skipped_pins'])})"
    )
    for row in check["violators"] or ():
        print(
            f"{indent}    {row['pin']}: value={row['value']} "
            f"limit={row['limit']} {check['unit']}"
        )
