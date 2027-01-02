"""Issue #12559: the estimate behind the slow ``$sdf_annotate`` warning.

Icarus Verilog 13.0 resolves each instance name of an ``INTERCONNECT`` endpoint
by comparing it with the scope's child instances in byte order of their names,
so annotating a flat netlist takes time that grows with its square, with
nothing printed meanwhile. ``klt`` counts those comparisons before the build
and says so on stderr when they pass a bound.

Nothing here simulates. The one ``needs_icarus`` test runs the measurement
script on a chain of 300 buffers, and is skipped where ``iverilog`` is not
installed. The command-level tests are in
``test_functional_verification_sdf_annotation_warning.py``.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from helpers.sdf_annotate_chain import (
    CELLS,
    DELAY,
    WARNING,
    chain,
    chain_comparisons,
    chain_sdf,
    sdf_file,
    slash_chain,
)
from helpers.tool_probes import SKIP_NO_ICARUS as needs_icarus
from klayout_tools import functional_verification_sdf_annotation_cost as annotation_cost
from klayout_tools import functional_verification_sdf_module_index as module_index
from klayout_tools.functional_verification_sdf_annotation_cost import (
    SLOW_ANNOTATION_COMPARISONS,
    AnnotationCost,
    estimate_annotation_cost,
    warn_slow_annotation,
)
from klayout_tools.sdf_syntax import interconnect_delay_counts

REPO_ROOT = Path(__file__).resolve().parents[1]
MEASURE_SCRIPT = REPO_ROOT / "scripts" / "measure_sdf_annotate_scaling.py"
_GUIDE = REPO_ROOT / "docs" / "cli" / "functional-verification.md"


def _estimate(tmp_path: Path, netlist: str, sdf: str, scope: str = "top") -> int:
    (tmp_path / "flat.v").write_text(netlist, encoding="utf-8")
    (tmp_path / "cells.v").write_text(CELLS, encoding="utf-8")
    (tmp_path / "flat.sdf").write_text(sdf, encoding="utf-8")
    cost = estimate_annotation_cost(
        [str(tmp_path / "flat.sdf")],
        [str(tmp_path / "flat.v"), str(tmp_path / "cells.v")],
        scope,
    )
    assert cost is not None
    return cost.comparisons


# -- the estimate -------------------------------------------------------------


def test_each_endpoint_costs_its_place_among_the_sorted_instance_names(tmp_path):
    """Three buffers sort as written, so the two entries cost 1 + 2 and 2 + 3."""
    assert _estimate(tmp_path, chain(3), chain_sdf(3)) == 8


def test_instance_names_are_ordered_by_byte(tmp_path):
    """Capitals sort before ``_``, which sorts before lower case, and digits
    compare as characters: ``a10`` comes before ``a9``. The same order was
    read out of a compiled ``.vvp`` file on Icarus 13.0."""
    cells = "".join(
        f" repro_buf {name} (.A(a), .Y(y));\n" for name in ("a9", "a", "_a", "B", "a10")
    )
    netlist = f"module top (a, y);\n input a;\n output y;\n{cells}endmodule\n"
    assert sorted(["a9", "a", "_a", "B", "a10"]) == ["B", "_a", "a", "a10", "a9"]

    def cost(source: str, load: str) -> int:
        entry = f"    (INTERCONNECT {source}.Y {load}.A {DELAY})\n"
        return _estimate(tmp_path, netlist, sdf_file(entry))

    assert cost("a9", "B") == 5 + 1
    assert cost("a10", "_a") == 4 + 2


def test_flat_chain_estimate_grows_with_the_square_of_the_netlist(tmp_path):
    small = _estimate(tmp_path, chain(100), chain_sdf(100))
    large = _estimate(tmp_path, chain(200), chain_sdf(200))
    assert (small, large) == (chain_comparisons(100), chain_comparisons(200))
    assert small == pytest.approx(100**2, rel=0.02)
    assert large / small == pytest.approx(4, rel=0.02)


def test_estimate_is_linear_in_the_entries_of_one_scope(tmp_path):
    """Half the entries of the same netlist cost half the comparisons."""
    every_second = sdf_file(
        "".join(
            f"    (INTERCONNECT u\\/_{k}_.Y u\\/_{k + 1}_.A {DELAY})\n"
            for k in range(0, 199, 2)
        )
    )
    whole = _estimate(tmp_path, chain(200), chain_sdf(200))
    half = _estimate(tmp_path, chain(200), every_second)
    assert half / whole == pytest.approx(0.5, rel=0.02)


def test_instances_sorting_before_the_endpoints_raise_the_estimate(tmp_path):
    """Siblings no entry names are still compared when they sort first: each
    of the 400 adds one comparison to both endpoints of all 99 entries."""
    fill = "".join(f" repro_buf \\a/x{k}  (.A(a));\n" for k in range(400))
    base = _estimate(tmp_path, chain(100), chain_sdf(100))
    assert _estimate(tmp_path, chain(100, body=fill), chain_sdf(100)) == (
        base + 2 * 99 * 400
    )


def test_instances_sorting_after_the_endpoints_do_not(tmp_path):
    fill = "".join(f" repro_buf \\z/x{k}  (.A(a));\n" for k in range(400))
    base = _estimate(tmp_path, chain(100), chain_sdf(100))
    assert _estimate(tmp_path, chain(100, body=fill), chain_sdf(100)) == base


def test_nets_in_the_scope_do_not_raise_the_estimate(tmp_path):
    """The same 400 names as nets: the estimate counts instances only.

    Measured on Icarus 13.0, that holds for a net a cell output drives and not
    for one a continuous assignment drives, which is compared on every lookup
    wherever its name sorts. The estimate leaves those out, and the guide says
    so; a routed netlist has few of them."""
    nets = "".join(f" wire \\a/x{k} ;\n assign \\a/x{k}  = a;\n" for k in range(400))
    base = _estimate(tmp_path, chain(100), chain_sdf(100))
    assert _estimate(tmp_path, chain(100, body=nets), chain_sdf(100)) == base


@pytest.mark.parametrize(("child", "added"), [("zz_child", 0), ("a_child", 2 * 99)])
def test_instances_inside_a_child_module_do_not(tmp_path, child, added):
    """The 400 cells of a child module are not siblings of the chain. Only the
    one instance holding them is, and only when its own name sorts first."""
    fill = "".join(f" repro_buf \\a/x{k}  (.A(a));\n" for k in range(400))
    modules = f"module block (a);\n input a;\n{fill}endmodule\n"
    body = f" block {child} (.a(a));\n"
    base = _estimate(tmp_path, chain(100), chain_sdf(100))
    netlist = chain(100, body=body, modules=modules)
    assert _estimate(tmp_path, netlist, chain_sdf(100)) == base + added


def test_hierarchical_endpoint_is_searched_for_in_each_scope(tmp_path):
    """``blk.u/_k_.Y`` looks ``blk`` up among the top's three instances, then
    the cell among the block's hundred."""
    top = (
        "module top (a, y);\n input a;\n output y;\n"
        " repro_buf aa (.A(a));\n repro_buf ab (.A(a));\n"
        " block blk (.a(a), .y(y));\nendmodule\n"
    )
    netlist = chain(100, name="block") + top
    within_block = _estimate(tmp_path, netlist, chain_sdf(100), scope="block")
    assert within_block == chain_comparisons(100)
    assert _estimate(tmp_path, netlist, chain_sdf(100, prefix="blk.")) == (
        within_block + 2 * 99 * 3
    )


def test_entries_of_a_named_cell_are_resolved_below_that_cell(tmp_path):
    """Icarus resolves a ``CELL``'s own ``INSTANCE`` once, then its entries'
    endpoints from there: the cell's path is not paid for again per entry."""
    top = (
        "module top (a, y);\n input a;\n output y;\n"
        " block blk (.a(a), .y(y));\nendmodule\n"
    )
    entries = "".join(
        f"    (INTERCONNECT u\\/_{k}_.Y u\\/_{k + 1}_.A {DELAY})\n" for k in range(99)
    )
    sdf = sdf_file(entries, celltype="block", instance="blk")
    netlist = chain(100, name="block") + top
    assert _estimate(tmp_path, netlist, sdf) == chain_comparisons(100)


def test_port_endpoint_and_unknown_instance_cost_nothing(tmp_path):
    """A top-level port has no instance to look up, and a name the sources do
    not declare is left to the guards that refuse it."""
    entries = (
        f"    (INTERCONNECT a u\\/_0_.A {DELAY})\n"
        f"    (INTERCONNECT u\\/_2_.Y y {DELAY})\n"
        f"    (INTERCONNECT missing.Y u\\/_1_.A {DELAY})\n"
    )
    assert _estimate(tmp_path, chain(3), sdf_file(entries)) == 1 + 3 + 2


def test_entry_without_two_endpoints_is_counted_and_costs_nothing(tmp_path):
    """What such an entry means is for the simulator's own parser to say."""
    entries = (
        "    (INTERCONNECT u\\/_2_.Y)\n"
        f"    (INTERCONNECT u\\/_0_.Y u\\/_1_.A {DELAY})\n"
    )
    (tmp_path / "flat.v").write_text(chain(3), encoding="utf-8")
    (tmp_path / "flat.sdf").write_text(sdf_file(entries), encoding="utf-8")
    cost = estimate_annotation_cost(
        [str(tmp_path / "flat.sdf")], [str(tmp_path / "flat.v")], "top"
    )
    assert cost == AnnotationCost(interconnect_entries=2, comparisons=1 + 2)


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"(INTERCONNECT": "( INTERCONNECT"}, id="space"),
        pytest.param({"(INTERCONNECT": "(\n\tINTERCONNECT"}, id="line-break"),
        pytest.param({"INTERCONNECT": "interconnect"}, id="lower-case"),
        pytest.param(
            {
                "(CELL\n": "( cell\n",
                "(INSTANCE": "( instance",
                "(DELAY\n": "( delay\n",
                "(ABSOLUTE": "( absolute",
            },
            id="enclosing-clauses",
        ),
        pytest.param({"_.Y ": "_ . Y /* to */ "}, id="inside-the-path"),
        pytest.param(
            {"(INTERCONNECT": "(INTERCONNECT /* (a b) */"}, id="before-the-path"
        ),
        pytest.param(
            {"(INTERCONNECT": "// (INTERCONNECT a.Y b.A (1))\n (INTERCONNECT"},
            id="commented-out-entries",
        ),
    ],
)
@pytest.mark.parametrize("instance", ["", "blk"])
def test_spelling_of_the_sdf_does_not_change_the_estimate(tmp_path, changes, instance):
    """Icarus reads SDF keywords in any case, with whitespace and comments
    between tokens. Every spelling of one file is one estimate, over the
    entries the report's ``interconnect_delays`` counts."""
    top = (
        "module top (a, y);\n input a;\n output y;\n"
        " block blk (.a(a), .y(y));\nendmodule\n"
    )
    scope = "top" if instance else "block"
    plain = chain_sdf(30).replace("(INSTANCE)", f"(INSTANCE {instance})")
    respelled = plain
    for written, other in changes.items():
        assert written in respelled
        respelled = respelled.replace(written, other)
    for name, text in (
        ("flat.v", chain(30, name="block") + top),
        ("flat.sdf", respelled),
    ):
        (tmp_path / name).write_text(text, encoding="utf-8")
    cost = estimate_annotation_cost(
        [str(tmp_path / "flat.sdf")], [str(tmp_path / "flat.v")], scope
    )
    assert cost == AnnotationCost(29, chain_comparisons(30))
    assert interconnect_delay_counts(respelled) == (29, 29, 0)


@pytest.mark.parametrize(
    "header", ["(DIVIDER /)", "(DIVIDER/)", "( divider/ )", "(DIVIDER/* */ /)"]
)
def test_divider_needs_no_space_after_its_keyword(tmp_path, header):
    """Read as ``.``, the default, each ``u_0_/Y`` was a port of the scope
    and cost nothing."""
    assert _estimate(tmp_path, *slash_chain(30, header)) == chain_comparisons(30)


@pytest.mark.parametrize(
    ("declared", "looked_up"),
    [("top$0", "top$0"), ("$top$", "$top$"), ("\\top/x ", "top/x")],
)
def test_scope_is_known_by_its_verilog_name(tmp_path, declared, looked_up):
    """The netlist parser names a module for SPICE, ``top_0`` for ``top$0``.
    The scope is looked up by the name the source gives it."""
    netlist = chain(30, name=declared)
    cost = _estimate(tmp_path, netlist, chain_sdf(30), scope=looked_up)
    assert cost == chain_comparisons(30)


@pytest.mark.parametrize("child", ["blk$0", "\\$paramod\\blk\\W=4 "])
def test_child_module_is_known_by_its_verilog_name(tmp_path, child):
    """Yosys names a parameterized module with an escaped identifier."""
    top = (
        "module top (a, y);\n input a;\n output y;\n"
        f" {child} blk (.a(a), .y(y));\nendmodule\n"
    )
    netlist = chain(30, name=child) + top
    assert _estimate(tmp_path, netlist, chain_sdf(30, prefix="blk.")) == (
        chain_comparisons(30) + 2 * 29
    )


def test_module_whose_name_starts_with_the_scopes_does_not_hide_it(tmp_path):
    other = "module top$0 (a);\n input a;\nendmodule\n"
    netlist = chain(30, modules=other)
    assert _estimate(tmp_path, netlist, chain_sdf(30)) == chain_comparisons(30)


def test_quoted_and_root_level_entries_are_counted_as_the_report_does(tmp_path):
    """An entry in a string is not one. One in a ``DELAY`` outside every
    ``CELL`` is, and its endpoints start at the scope."""
    sdf = (
        '(DELAYFILE (DESIGN "(CELL (DELAY (ABSOLUTE (INTERCONNECT a b (1))))")\n'
        f" (DELAY (ABSOLUTE (INTERCONNECT u\\/_0_.Y u\\/_1_.A {DELAY}))))\n"
    )
    assert interconnect_delay_counts(sdf) == (1, 1, 0)
    assert _estimate(tmp_path, chain(3), sdf) == 1 + 2


@pytest.mark.parametrize("name", ["child{}", "child${}", "\\child/{} "])
def test_each_source_is_lexed_once_however_many_modules_are_looked_up(
    tmp_path, monkeypatch, name
):
    """A hierarchical netlist asks for one module per child. Each lookup used
    to lex the whole source again, which grew with the square of the number of
    children. A source that declares none of them is not lexed at all."""
    children = 40
    names = [name.format(k) for k in range(children)]
    blocks = "".join(chain(2, name=child) for child in names)
    cells = "".join(f" {child} blk{k} (.a(a));\n" for k, child in enumerate(names))
    netlist = f"{blocks}module top (a);\n input a;\n{cells}endmodule\n"
    sdf = sdf_file(
        "".join(
            f"    (INTERCONNECT blk{k}.u\\/_0_.Y blk{k}.u\\/_1_.A {DELAY})\n"
            for k in range(children)
        )
    )
    lexed: list[str] = []
    searched: list[str] = []
    mask = module_index.mask_verilog_comments_and_strings
    headers = module_index._MAY_DECLARE_RE

    class Headers:
        def findall(self, text: str) -> list[str]:
            searched.append(text)
            return headers.findall(text)

    monkeypatch.setattr(
        module_index,
        "mask_verilog_comments_and_strings",
        lambda text: lexed.append(text) or mask(text),
    )
    monkeypatch.setattr(module_index, "_MAY_DECLARE_RE", Headers())
    places = range(1, children + 1)

    # Each entry looks its child up twice, then ``u/_0_`` and ``u/_1_`` in it.
    assert _estimate(tmp_path, netlist, sdf) == sum(2 * at + 1 + 2 for at in places)
    assert lexed == [netlist]
    assert searched == [netlist, CELLS]


def test_scope_outside_the_gate_level_grammar_is_counted_as_no_instances(tmp_path):
    """No instance list, no estimate: the entries are counted and nothing is
    claimed about their cost."""
    rtl = "module top (input a, output reg y);\n always @(*) y = a;\nendmodule\n"
    (tmp_path / "rtl.v").write_text(rtl, encoding="utf-8")
    (tmp_path / "flat.sdf").write_text(chain_sdf(4), encoding="utf-8")
    cost = estimate_annotation_cost(
        [str(tmp_path / "flat.sdf")], [str(tmp_path / "rtl.v")], "top"
    )
    assert cost == AnnotationCost(interconnect_entries=3, comparisons=0)


def test_unreadable_sdf_gives_no_estimate_and_no_warning(tmp_path, capsys):
    (tmp_path / "flat.v").write_text(chain(3), encoding="utf-8")
    missing = [str(tmp_path / "absent.sdf")]
    assert estimate_annotation_cost(missing, [str(tmp_path / "flat.v")], "top") is None
    assert warn_slow_annotation(missing, [str(tmp_path / "flat.v")], "top") is None
    assert capsys.readouterr().err == ""


# -- the warning --------------------------------------------------------------


def _warning_for(monkeypatch, capsys, entries: int, comparisons: int) -> str:
    monkeypatch.setattr(
        annotation_cost,
        "estimate_annotation_cost",
        lambda *_: AnnotationCost(entries, comparisons),
    )
    warn_slow_annotation([], [], "top")
    return capsys.readouterr().err


def test_warning_gives_the_entry_count_and_the_estimate(monkeypatch, capsys):
    """The reported netlist, were its endpoints spread evenly: 284,544 entries
    in a scope of 131,000 instances, so 131,000 comparisons an entry. The run
    was measured at 3,440 CPU-seconds for the first 62 % of them."""
    line = _warning_for(monkeypatch, capsys, 284_544, 284_544 * 131_000)
    assert line.startswith(WARNING)
    assert line.count("\n") == 1
    assert "the 284544 INTERCONNECT entries" in line
    assert "about 3.7e+10 instance-name comparisons" in line
    assert "an estimated 31 min to 2.6 h of $sdf_annotate" in line
    assert "in each simulator process" in line
    assert "docs/cli/functional-verification.md" in line


def test_warning_gives_short_estimates_in_seconds(monkeypatch, capsys):
    line = _warning_for(monkeypatch, capsys, 40_000, 2_000_000_000)
    assert "an estimated 100 s to 8 min of $sdf_annotate" in line


@pytest.mark.parametrize("comparisons", [0, SLOW_ANNOTATION_COMPARISONS])
def test_no_warning_at_or_below_the_bound(monkeypatch, capsys, comparisons):
    assert _warning_for(monkeypatch, capsys, 40_000, comparisons) == ""


def test_bound_is_the_documented_one():
    """The guide names the bound and the rates; a change here changes it."""
    assert SLOW_ANNOTATION_COMPARISONS == 1_000_000_000
    assert annotation_cost.COMPARISON_SECONDS == (50e-9, 250e-9)
    guide = _GUIDE.read_text(encoding="utf-8")
    assert "1,000,000,000 comparisons" in guide
    assert "50 ns" in guide and "250 ns" in guide


# -- the measurement script ---------------------------------------------------


@needs_icarus
def test_measurement_script_times_a_small_chain(tmp_path):
    """The guide's reproducer runs, and its comparisons are klt's estimate."""
    run = subprocess.run(
        [sys.executable, str(MEASURE_SCRIPT), "300", "--keep", str(tmp_path)],
        check=True,
        capture_output=True,
        text=True,
        timeout=300,
    )
    header, row = run.stdout.strip().splitlines()
    assert header.split() == [
        "instances",
        "interconnect_entries",
        "comparisons",
        "annotation_cpu_s",
        "ms_per_entry",
        "ns_per_comparison",
    ]
    instances, entries, comparisons = row.split()[:3]
    assert (int(instances), int(entries)) == (300, 299)
    assert float(comparisons) == pytest.approx(chain_comparisons(300), rel=1e-3)
    assert (tmp_path / "n300" / "flat.sdf").read_text(encoding="utf-8") == chain_sdf(
        300
    )
    assert (tmp_path / "n300" / "flat.v").read_text(encoding="utf-8") == chain(300)
