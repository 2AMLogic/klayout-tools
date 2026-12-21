"""The per-instance mismatch gate's view of a netlist's include closure
(issue #10175).

``monte_carlo.instances`` selects top-level ``X`` instances. A circuit body
that ``.include``s its DUT keeps those instances in a separate flat file, so
the gate reads the body with every top-level, design-owned include spliced in
-- the same textual inclusion ngspice performs -- and leaves the executing
host's own includes (PDK model libraries) alone.
"""

import pytest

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


def test_a_kept_directive_in_a_nested_fragment_is_absolute_from_its_own_file(
    tmp_path,
):
    """ngspice resolves a relative include against the executing directory
    first (measured on ngspice-47: a same-named file beside the working
    directory wins over the one beside the including file), so a directive
    the gate keeps cannot stay relative once its file's text moves into the
    gated copy. It is pinned to the file it named: the one beside the
    fragment that carried it."""
    _entry(tmp_path, '.include "sub/dut.spice"\n')
    _write(tmp_path, "sub/inner.spice", "R9 a b 1\n")
    _write(
        tmp_path,
        "sub/dut.spice",
        '.subckt pad a b\n.include "inner.spice"\n.ends pad\n',
    )
    _write(tmp_path, "inner.spice", "R8 a b 2\n")

    text, files = closure.flatten(str(tmp_path / "body.spice"))

    assert f'.include "{tmp_path / "sub" / "inner.spice"}"' in text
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
