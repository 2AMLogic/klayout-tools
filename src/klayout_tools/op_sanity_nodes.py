"""How :func:`klayout_tools.op_sanity.parse_netlist` names a node of the
flattened circuit.

Split out of :mod:`klayout_tools.op_sanity` to keep that file under the
per-file size ratchet.
"""

from __future__ import annotations

from collections.abc import Mapping


def map_node(token: str, prefix: str, node_map: Mapping[str, str]) -> str:
    """The name of ``token``, read inside the instance ``prefix`` whose node
    bindings are ``node_map``. At top level (no prefix) it is the token."""
    node = token.lower()
    if not prefix or node == "0":
        return node
    return node_map.get(node, f"{prefix.lower()}{node}")


def bind_ports(
    ports: list[str], nodes: list[str], shared_nodes: Mapping[str, str]
) -> dict[str, str]:
    """The node bindings of one subcircuit call. A token in ``shared_nodes``
    (ground, a ``.global`` node) belongs to no instance, so it wins over both
    a port of the same name and the instance prefix, as in ngspice. Matching
    the whole token leaves a literal ``bias.gnd`` alone."""
    return {**dict(zip(ports, nodes, strict=True)), **shared_nodes}
