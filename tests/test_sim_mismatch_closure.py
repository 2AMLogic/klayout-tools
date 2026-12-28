"""The per-instance mismatch gate's view of a netlist's include closure
(issue #10175).

``monte_carlo.instances`` selects top-level ``X`` instances. A circuit body
that ``.include``s its DUT keeps those instances in a separate flat file, so
the gate reads the body with every top-level, design-owned include spliced in
-- the same textual inclusion ngspice performs -- and leaves the executing
host's own includes (PDK model libraries) alone.
"""

import re
from pathlib import Path

import pytest

from helpers import sim_override_layouts as layouts
from helpers.sim_include_search_fixtures import _loaded_closure, _op_current
from helpers.tool_probes import requires_ngspice
from klayout_tools import sim_mismatch_closure as closure
from klayout_tools import sim_mismatch_gate as gate
from klayout_tools import sim_staging

DUT = (
    "* two matched devices\n"
    "XM1 d g s b sky130_fd_pr__nfet_01v8 L=0.15 W=1\n"
    "+ m=4\n"
    "XM2 d2 g s b sky130_fd_pr__nfet_01v8 L=0.15 W=1\n"
)


def _write(tmp_path, name, text):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _entry(tmp_path, text):
    return _write(tmp_path, "body.spice", text)


def test_top_level_include_is_spliced_in_place(tmp_path):
    entry = _entry(tmp_path, '.param vdd=1.8\n.include "dut.spice"\nVdd vdd 0 {vdd}\n')
    dut = _write(tmp_path, "dut.spice", DUT)

    text, files = closure.flatten(str(entry))

    lines = text.split("\n")
    assert lines[0] == ".param vdd=1.8"
    assert lines[1 : 1 + len(DUT.splitlines())] == DUT.splitlines()
    assert lines[-2] == "Vdd vdd 0 {vdd}"
    assert ".include" not in text
    assert files == [str(entry), str(dut)]


def test_spliced_instances_are_gated_by_the_unchanged_gate(tmp_path):
    """The flatten alone makes the fragment's devices selectable: the gate
    that runs afterwards is ``gate_netlist`` as it was."""
    _entry(tmp_path, '.include "dut.spice"\n')
    _write(tmp_path, "dut.spice", DUT)
    text, _ = closure.flatten(str(tmp_path / "body.spice"))

    gated, rows = gate.gate_netlist(text, ["xm1"], [], "mc_mm_switch")

    assert {r["instance"]: r["randomised"] for r in rows} == {
        "XM1": True,
        "XM2": False,
    }
    # the kept instance is byte-identical, its `+` continuation included
    assert "XM1 d g s b sky130_fd_pr__nfet_01v8 L=0.15 W=1\n+ m=4" in gated
    assert "XM2 d2 g s b klt_mmoff_XM2" in gated
    assert gated.count(".subckt klt_mmoff_XM2") == 1


def test_nested_includes_are_spliced_recursively(tmp_path):
    entry = _entry(tmp_path, '.include "sub/top.spice"\n')
    top = _write(tmp_path, "sub/top.spice", 'R1 vdd d 1k\n.include "leaf.spice"\n')
    leaf = _write(tmp_path, "sub/leaf.spice", DUT)

    text, files = closure.flatten(str(entry))

    assert text.startswith("R1 vdd d 1k\n* two matched devices")
    assert ".include" not in text
    assert files == [str(entry), str(top), str(leaf)]


@pytest.mark.parametrize(
    "wrapper",
    [
        ".subckt pad a b\n{inc}\n.ends pad\n",
        ".control\n{inc}\n.endc\n",
    ],
)
def test_includes_inside_a_subckt_or_control_block_stay_directives(tmp_path, wrapper):
    _entry(tmp_path, wrapper.format(inc='.include "dut.spice"'))
    _write(tmp_path, "dut.spice", DUT)

    text, files = closure.flatten(str(tmp_path / "body.spice"))

    assert text == wrapper.format(inc=f'.include "{tmp_path / "dut.spice"}"')
    assert files == [str(tmp_path / "body.spice")]


def test_a_kept_directive_pins_the_first_file_in_ngspice_search_order(tmp_path):
    _entry(tmp_path, '.include "sub/dut.spice"\n')
    _write(tmp_path, "sub/inner.spice", "R9 a b 1\n")
    _write(
        tmp_path,
        "sub/dut.spice",
        '.subckt pad a b\n.include "inner.spice"\n.ends pad\n',
    )
    _write(tmp_path, "inner.spice", "R8 a b 2\n")

    text, files = closure.flatten(str(tmp_path / "body.spice"))

    assert f'.include "{tmp_path / "inner.spice"}"' in text
    assert files == [str(tmp_path / "body.spice"), str(tmp_path / "sub" / "dut.spice")]


@pytest.mark.parametrize(
    "target",
    [
        "$PDK_ROOT/sky130A/models/sky130.lib.spice",
        "$DESIGN_LIB/cells.spice",
        "{pdk}/sky130A/models/devices.spice",
        "{pdk}/other/models.spice",
    ],
)
def test_host_resolved_includes_are_left_verbatim(tmp_path, monkeypatch, target):
    """An include the executing host resolves for itself is never spliced:
    an environment variable, an absolute path under the forwarded
    ``models.pdk_root``, or an absolute path under this host's own
    ``$PDK_ROOT`` (which the stager rewrites to ``$PDK_ROOT/<rel>`` for the
    runner). PDK model libraries therefore stay outside the selection, even
    though every one of these files exists here and holds ``X`` cards."""
    pdk = tmp_path / "opt" / "pdk"
    monkeypatch.setenv("PDK_ROOT", str(pdk))
    for name in (
        "sky130A/models/sky130.lib.spice",
        "sky130A/models/devices.spice",
        "other/models.spice",
    ):
        _write(pdk, name, DUT)
    directive = f'.include "{target.format(pdk=pdk)}"'
    entry = _entry(tmp_path, f"{directive}\n")

    text, files = closure.flatten(str(entry), roots=(str(pdk / "sky130A"),))

    assert text == f"{directive}\n"
    assert files == [str(entry)]


def test_include_under_the_forwarded_pdk_root_by_relative_path_stays_a_directive(
    tmp_path,
):
    _entry(tmp_path, '.include "pdk/models.spice"\n')
    _write(tmp_path, "pdk/models.spice", DUT)

    text, files = closure.flatten(
        str(tmp_path / "body.spice"), roots=(str(tmp_path / "pdk"),)
    )

    assert text == f'.include "{tmp_path / "pdk" / "models.spice"}"\n'
    assert files == [str(tmp_path / "body.spice")]


def test_an_inc_spelling_and_a_trailing_comment_are_recognised(tmp_path):
    _entry(tmp_path, '.inc "dut.spice" $ the DUT\nVdd vdd 0 1.8\n')
    _write(tmp_path, "dut.spice", DUT)

    text, _ = closure.flatten(str(tmp_path / "body.spice"))

    assert text.startswith("* two matched devices")
    assert text.rstrip("\n").endswith("Vdd vdd 0 1.8")
    assert "$ the DUT" not in text


def test_a_missing_include_is_left_for_the_engine(tmp_path):
    _entry(tmp_path, '.include "nowhere.spice"\n')

    text, files = closure.flatten(str(tmp_path / "body.spice"))

    assert text == '.include "nowhere.spice"\n'
    assert files == [str(tmp_path / "body.spice")]


def test_an_include_cycle_terminates(tmp_path):
    entry = _entry(tmp_path, '.include "b.spice"\n')
    b = _write(tmp_path, "b.spice", 'R1 a b 1\n.include "body.spice"\n')

    text, files = closure.flatten(str(entry))

    assert text.count("R1 a b 1") == 1
    assert text.count(f'.include "{entry}"') == 1
    assert files == [str(entry), str(b)]


def test_the_same_file_included_twice_is_spliced_twice(tmp_path):
    """ngspice includes it twice (and rejects the duplicate element), so the
    gate must not fold one site away and report a circuit ngspice will not
    read."""
    _entry(tmp_path, '.include "dut.spice"\n.include "dut.spice"\n')
    dut = _write(tmp_path, "dut.spice", DUT)

    text, files = closure.flatten(str(tmp_path / "body.spice"))

    assert text.count("XM1 d g s b") == 2
    assert files == [str(tmp_path / "body.spice"), str(dut)]


def test_a_closure_past_the_staging_file_cap_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(sim_staging, "MAX_STAGED_INCLUDES", 2)
    _entry(tmp_path, "".join(f'.include "f{k}.spice"\n' for k in range(3)))
    for k in range(3):
        _write(tmp_path, f"f{k}.spice", f"R{k} a b 1\n")

    with pytest.raises(gate.GateError, match="exceeds 2 files"):
        closure.flatten(str(tmp_path / "body.spice"))


def test_a_closure_past_the_staging_byte_cap_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(sim_staging, "MAX_STAGED_BYTES", 32)
    _entry(tmp_path, '.include "dut.spice"\n')
    _write(tmp_path, "dut.spice", DUT)

    with pytest.raises(gate.GateError, match="exceeds 0 MiB"):
        closure.flatten(str(tmp_path / "body.spice"))


def test_a_closure_exactly_at_the_staging_byte_cap_is_read(tmp_path, monkeypatch):
    """The cap is inclusive, as the stager's: a closure of exactly
    ``MAX_STAGED_BYTES`` is read, one byte more is refused."""
    _entry(tmp_path, '.include "dut.spice"\n')
    dut = _write(tmp_path, "dut.spice", DUT)
    size = dut.stat().st_size

    monkeypatch.setattr(sim_staging, "MAX_STAGED_BYTES", size)
    text, _ = closure.flatten(str(tmp_path / "body.spice"))
    assert "XM2 d2 g s b" in text

    monkeypatch.setattr(sim_staging, "MAX_STAGED_BYTES", size - 1)
    with pytest.raises(gate.GateError, match="exceeds 0 MiB"):
        closure.flatten(str(tmp_path / "body.spice"))


# --------------------------------------------------------------------------- #
# What the gated copy loads below a nested `$NAME` include (issue #10629)
# --------------------------------------------------------------------------- #

VARIABLE_LAYOUTS = sorted(
    key for key in layouts.OVERRIDE_LAYOUTS if key.startswith("variable")
)


def _variable_design(tmp_path, monkeypatch, key):
    """``(netlist, root, current)`` of one ``variable*`` layout: ``models.cir``,
    named through a variable in a fragment, includes a ``corner.inc`` that
    exists beside the netlist (1k) and beside itself (2k)."""
    root = tmp_path / "design"
    build, current = layouts.OVERRIDE_LAYOUTS[key]
    for name, value in layouts.variables(root).items():
        monkeypatch.setenv(name, value)
    return build(root), root, current * 1e-3


def _gated(netlist, work, **kwargs):
    """The gated copy as ``klt sim`` writes it under ``work``: ``(path, files)``."""
    work.mkdir()
    destination = str(work / "netlist.mismatch-gated.cir")
    text, files = closure.flatten(str(netlist), destination=destination, **kwargs)
    Path(destination).write_text(text)
    return destination, files


@pytest.mark.parametrize("key", VARIABLE_LAYOUTS)
def test_a_nested_variable_include_pins_what_its_file_includes(
    tmp_path, monkeypatch, key
):
    """ngspice finds ``corner.inc`` for the netlist beside the netlist, whose
    directory it searched first. The gate follows ``$NAME/models.cir`` to see
    that, and the copy it hands the engine names the same ``corner.inc``."""
    netlist, root, _ = _variable_design(tmp_path, monkeypatch, key)

    gated, files = _gated(netlist, tmp_path / "gated")

    assert files == [str(netlist), str(root / "blk" / "f.cir")]
    loaded = "".join(_loaded_closure(gated))
    assert re.findall(r"RVAL=\dk", loaded) == ["RVAL=1k"]
    assert str(root / "models" / "corner.inc") not in loaded


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("key", VARIABLE_LAYOUTS)
def test_the_gated_copy_reads_the_original_current(tmp_path, monkeypatch, key):
    netlist, _, current = _variable_design(tmp_path, monkeypatch, key)
    plain = _op_current(str(netlist), tmp_path / "plain", 1, source="v1")
    assert plain == pytest.approx(current)

    gated, _ = _gated(netlist, tmp_path / "gated")

    assert _op_current(gated, tmp_path / "run", 1, source="v1") == pytest.approx(
        current
    )


def test_a_library_behind_a_nested_variable_is_read_past_the_staging_cap(
    tmp_path, monkeypatch
):
    """Only the spliced files count against the stager's caps. The library a
    fragment names through ``$KLT_TEST_MODELS`` is read to pin its references
    and never spliced, so a local gate takes one of any size."""
    root = tmp_path / "design"
    count = sim_staging.MAX_STAGED_INCLUDES + 8
    _write(root, "blk/f.cir", ".include $KLT_TEST_MODELS/models.cir\n" + DUT)
    _write(
        root,
        "models/models.cir",
        "".join(f'.include "m{k}.inc"\n' for k in range(count)),
    )
    for k in range(count):
        _write(root, f"models/m{k}.inc", f".param r{k}={k}\n")
    body = _write(root, "body.spice", '.include "blk/f.cir"\n')
    monkeypatch.setenv("KLT_TEST_MODELS", str(root / "models"))
    work = tmp_path / "gated"
    work.mkdir()
    destination = str(work / "netlist.mismatch-gated.cir")

    text, files = closure.flatten(str(body), destination=destination)

    assert files == [str(body), str(root / "blk" / "f.cir")]
    assert text.count("XM1 d g s b") == 1
    assert text.startswith(".include $KLT_TEST_MODELS/models.cir\n")


@pytest.mark.parametrize(
    "key", [key for key in VARIABLE_LAYOUTS if key != "variable-library"]
)
def test_offhost_a_nested_variable_include_is_refused_by_name(
    tmp_path, monkeypatch, key
):
    """The runner's environment is not this host's. Spliced into the gated
    copy, the card would be one the stager expands with this host's variable
    and ships, while the netlist as written is refused; so the gate refuses
    it, naming the file, the line and the card."""
    netlist, root, _ = _variable_design(tmp_path, monkeypatch, key)
    work = tmp_path / "gated"
    work.mkdir()

    with pytest.raises(gate.GateError) as refused:
        closure.flatten(
            str(netlist),
            offhost=True,
            destination=str(work / "netlist.mismatch-gated.cir"),
        )

    message = str(refused.value)
    assert f"netlist '{root / 'blk' / 'f.cir'}' line 1" in message
    assert "$KLT_TEST" in message and "--backend local" in message


@pytest.mark.parametrize(
    "card",
    ['.lib "$KLT_TEST_MODELS/models.lib" tt', ".include $PDK_ROOT/frag.cir"],
)
def test_offhost_a_nested_reference_the_runner_expands_is_left_as_written(
    tmp_path, card
):
    """A ``.lib`` named through a variable, and ``$PDK_ROOT``, are the
    runner's to expand in a netlist as written; the gated copy keeps them so."""
    root = tmp_path / "design"
    _write(root, "blk/f.cir", f"{card}\n{DUT}")
    body = _write(root, "body.spice", '.include "blk/f.cir"\n')
    work = tmp_path / "gated"
    work.mkdir()

    text, _ = closure.flatten(
        str(body), offhost=True, destination=str(work / "netlist.mismatch-gated.cir")
    )

    assert text.startswith(card + "\n" + DUT)
