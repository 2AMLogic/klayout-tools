"""Compare the row planner with an exhaustive oracle over small graphs.

The oracle enumerates device permutations, S/D orientations and every
order-preserving same-gate matching, without reusing any planner code.
"""

import random
from collections import Counter, defaultdict
from functools import cache
from itertools import permutations, product

import pytest

from cmos_row_plan_support import cell
from klayout_tools.cmos_row_plan import RowPlanError, plan_row

NETS, GATES = ["a", "b", "c", "d"], ["A", "B"]
OTHER = {"S": "D", "D": "S"}
PARALLEL = {"N1": ("a", "A", "b"), "N2": ("a", "B", "b")}
LOOP = {"N1": ("x", "A", "a"), "N2": ("x", "B", "x"), "N3": ("b", "C", "x")}
SPLIT = {"N1": ("a", "A", "b"), "N2": ("c", "A", "d")}
MIXED = {"N1": ("a", "A", "b"), "N2": ("a", "B", "b"), "N3": ("c", "A", "c")}
CASES = [
    (PARALLEL, {"P1": ("a", "A", "c"), "P2": ("b", "B", "c")}),
    (LOOP, {"P1": ("a", "A", "c"), "P2": ("c", "B", "c"), "P3": ("c", "C", "d")}),
    (SPLIT, {"P1": ("a", "B", "b"), "P2": ("a", "A", "b")}),
    (
        MIXED | {"N4": ("d", "B", "e")},
        {"P1": ("a", "A", "b"), "P2": ("c", "B", "d"), "P3": ("d", "A", "e")},
    ),
    (
        {"N1": ("x", "A", "y"), "N2": ("y", "B", "z"), "N3": ("z", "C", "w")},
        {"P1": ("x", "A", "y"), "P2": ("y", "C", "z"), "P3": ("z", "B", "w")},
    ),
    (PARALLEL, {}),
    ({}, SPLIT | {"P3": ("a", "B", "a")}),
]


def net(device, label):
    return device[0 if label == "D" else 2]


def layout(spec, order, lefts):
    """Oriented rows, break IDs and gate sequence of one strip layout."""
    rows, gates = [], []
    for device_id, left in zip(order, lefts, strict=True):
        rows.append({"id": device_id, "left": left, "right": OTHER[left]})
        gates.append(spec[device_id][1])
    left_nets = [net(spec[o["id"]], o["left"]) for o in rows]
    right_nets = [net(spec[o["id"]], o["right"]) for o in rows]
    breaks = [
        rows[k]["id"] for k in range(1, len(rows)) if right_nets[k - 1] != left_nets[k]
    ]
    return rows, breaks, gates


def layouts(spec, order=None):
    """Every minimum-break layout of one polarity as (rows, breaks, gates)."""
    orders = [tuple(order)] if order is not None else permutations(sorted(spec))
    found, best = [], None
    for perm in orders:
        choices = [
            ["S"] if net(spec[i], "D") == net(spec[i], "S") else ["S", "D"]
            for i in perm
        ]
        for lefts in product(*choices):
            rows, breaks, gates = layout(spec, perm, lefts)
            if best is None or len(breaks) < best:
                best, found = len(breaks), []
            if len(breaks) == best:
                found.append((rows, breaks, gates))
    return found


def formula(spec):
    """Break minimum of an unpinned strip: max(1, odd / 2) per component, minus one."""
    degree, adjacent = Counter(), defaultdict(set)
    for d, _, s in spec.values():
        degree[d] += 1
        degree[s] += 1
        adjacent[d].add(s)
        adjacent[s].add(d)
    seen, total = set(), 0
    for start in degree:
        if start in seen:
            continue
        stack, odd = [start], 0
        seen.add(start)
        while stack:
            vertex = stack.pop()
            odd += degree[vertex] % 2
            stack += [other for other in adjacent[vertex] if other not in seen]
            seen.update(adjacent[vertex])
        total += max(1, odd // 2)
    return total - 1 if degree else 0


def conflict(spec, order):
    """First pinned neighbors that cannot share diffusion, or None."""
    rights = {net(spec[order[0]], "S"), net(spec[order[0]], "D")}
    for first, second in zip(order, order[1:], strict=False):
        options = (
            {"S", "D"} if net(spec[second], "S") != net(spec[second], "D") else {"S"}
        )
        facing = [label for label in options if net(spec[second], label) in rights]
        if not facing:
            return first, second
        rights = {net(spec[second], OTHER[label]) for label in facing}
    return None


@cache
def lcs(a, b):
    if not a or not b:
        return 0
    paired = 1 + lcs(a[1:], b[1:]) if a[0] == b[0] else 0
    return max(lcs(a[1:], b), lcs(a, b[1:]), paired)


def matchings(a, b, i=0, j=0):
    """Every order-preserving same-gate matching as (n position, p position) pairs."""
    if i == len(a) or j == len(b):
        yield ()
        return
    for k in range(j, len(b)):
        if a[i] == b[k]:
            for rest in matchings(a, b, i + 1, k + 1):
                yield ((i, k),) + rest
    yield from matchings(a, b, i + 1, j)


def pairing(a, b):
    """Smallest maximum matching by (n position, p position)."""
    best = lcs(tuple(a), tuple(b))
    return min(m for m in matchings(tuple(a), tuple(b)) if len(m) == best)


def key(rows):
    return tuple((o["id"], o["left"] != "S") for o in rows)


def oracle(n, p, pinned):
    """Optimal plan by exhaustive enumeration."""
    found = {"n": layouts(n, pinned.get("n")), "p": layouts(p, pinned.get("p"))}
    for polarity, spec in (("n", n), ("p", p)):
        if polarity in pinned and found[polarity][0][1]:
            return ("conflict", polarity, conflict(spec, pinned[polarity]))
    candidates = []
    for rows_n, breaks_n, gates_n in found["n"]:
        for rows_p, breaks_p, gates_p in found["p"]:
            score = (
                len(breaks_n) + len(breaks_p),
                -lcs(tuple(gates_n), tuple(gates_p)),
            )
            candidates.append((score, key(rows_n), key(rows_p)))
            candidates[-1] += (rows_n, breaks_n, gates_n, rows_p, breaks_p, gates_p)
    best = min(candidates, key=lambda c: c[:3])
    score, _, _, rows_n, breaks_n, gates_n, rows_p, breaks_p, gates_p = best
    pairs = [
        {"n": rows_n[i]["id"], "p": rows_p[k]["id"], "net": gates_n[i]}
        for i, k in pairing(gates_n, gates_p)
    ]
    plan = {
        "schema_version": "klt.cmos_row.plan/1",
        "rows": {"n": rows_n, "p": rows_p},
        "breaks_before": {"n": breaks_n, "p": breaks_p},
        "gate_pairs": pairs,
    }
    return ("plan", (score[0], -score[1]), plan)


def check(n, p, pinned=None):
    """The planner matches the oracle's verdict, score, tie-break and pairing."""
    kind, *expected = oracle(n, p, pinned or {})
    if kind == "conflict":
        polarity, neighbors = expected
        with pytest.raises(RowPlanError) as exc:
            plan_row(cell(n, p, pinned))
        assert exc.value.code == "pinned_adjacency_conflict"
        assert polarity in str(exc.value)
        assert all(device_id in str(exc.value) for device_id in neighbors)
        return
    score, plan = expected
    row = cell(n, p, pinned)
    assert plan_row(row) == plan
    assert row == cell(n, p, pinned)
    breaks = plan["breaks_before"]
    assert (len(breaks["n"]) + len(breaks["p"]), len(plan["gate_pairs"])) == score
    for polarity, spec in (("n", n), ("p", p)):
        if spec and polarity not in (pinned or {}):
            assert {len(found[1]) for found in layouts(spec)} == {formula(spec)}
            assert len(breaks[polarity]) == formula(spec)


@pytest.mark.parametrize("n,p", CASES)
@pytest.mark.parametrize("pin", [None, "n", "p", "np"])
def test_structured_cases(n, p, pin):
    pinned = {}
    for polarity in pin or "":
        ids = sorted((n, p)["np".index(polarity)])
        pinned[polarity] = ids[::-1] if pin == "np" else ids
    check(n, p, pinned or None)


def random_cell(seed):
    rng = random.Random(seed)
    spec = {}
    for polarity, count in (("n", rng.randint(1, 3)), ("p", rng.randint(1, 3))):
        spec[polarity] = {
            f"{polarity.upper()}{k}": (
                rng.choice(NETS),
                rng.choice(GATES),
                rng.choice(NETS),
            )
            for k in range(count)
        }
    pinned = {}
    if rng.random() < 0.4:
        polarity = rng.choice("np")
        ids = sorted(spec[polarity])
        rng.shuffle(ids)
        pinned[polarity] = ids
    return spec["n"], spec["p"], pinned


@pytest.mark.parametrize("seed", range(120))
def test_random_cells(seed):
    check(*random_cell(seed))
