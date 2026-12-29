"""Schedule fill rules around enclosure dependencies and summed minima."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .fill import FillError

if TYPE_CHECKING:
    from .fill_rules_file import FillRule


def check_dependencies(rules: list[FillRule]) -> None:
    """Each ``enclosed_by`` group names the fill layer of another entry, and
    the entries' dependencies form no cycle, so every entry can be filled
    after the entries whose fill it must lie inside."""
    writers = {
        layer: index for index, rule in enumerate(rules) for layer in rule.fill_layers
    }
    for index, rule in enumerate(rules):
        for gi, group in enumerate(rule.enclosed_by):
            layer, datatype = group.fill_layer
            if writers.get(group.fill_layer) == index:
                raise FillError(
                    f"--rules layers[{index}]: enclosed_by[{gi}] fill_layer "
                    f"{layer}/{datatype} is this entry's own fill_layer"
                )
            if group.fill_layer not in writers:
                raise FillError(
                    f"--rules layers[{index}]: enclosed_by[{gi}] fill_layer "
                    f"{layer}/{datatype} is no entry's fill_layer"
                )
    fill_order(rules)


def fill_order(rules: list[FillRule]) -> list[FillRule]:
    """``rules`` in the order to fill them: at each step the first entry, in
    file order, whose ``enclosed_by`` producers are all placed. Among ready
    entries, those without a summed minimum go first. Raises
    :class:`~klayout_tools.fill.FillError` when a cycle leaves none."""
    order: list[FillRule] = []
    placed: set[tuple[int, int]] = set()
    pending = sorted(rules, key=lambda rule: rule.sum_min is not None)
    while pending:
        ready = next(
            (
                i
                for i, rule in enumerate(pending)
                if all(g.fill_layer in placed for g in rule.enclosed_by)
            ),
            None,
        )
        if ready is None:
            names = ", ".join(rule.name for rule in pending)
            raise FillError(f"--rules: enclosed_by forms a cycle among {names}")
        rule = pending.pop(ready)
        order.append(rule)
        placed.update(rule.fill_layers)
    return order


def check_producers(rules: list[FillRule], chosen: list[FillRule]) -> None:
    """``chosen`` holds every entry whose fill a chosen entry must lie
    inside: without its producer, that fill would be placed against the
    input's alone, and go where the run's fill is not."""
    producers = {layer: rule for rule in rules for layer in rule.fill_layers}
    selected = {layer for rule in chosen for layer in rule.fill_layers}
    omitted = [
        f"{producers[group.fill_layer].name}, whose fill on "
        f"{group.fill_layer[0]}/{group.fill_layer[1]} must enclose the fill "
        f"of {rule.name} (enclosed_by[{index}])"
        for rule in chosen
        for index, group in enumerate(rule.enclosed_by)
        if group.fill_layer not in selected
    ]
    if omitted:
        raise FillError("--layers omits " + "; ".join(omitted))
