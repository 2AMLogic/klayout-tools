"""Verdicts that depend on which corner, file or namespace is meant (#10314).

A parameter one corner declares is not declared in another, two decks may share
a file name, a ``.csparam`` gives no card a value, and a deck the variants
share is not a file of the variant.
"""

from __future__ import annotations

import ast

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from helpers.pdk_option_fixtures import LAUNCH_CALL, deck_with, runner_with
from helpers.pdk_option_sim_fixtures import body, request, store
from klayout_tools import sim
from klayout_tools.pdk_option_devices import option_device_families
from klayout_tools.pdk_option_launch import launched_runsets
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_pdk_option_check import (
    MODEL_OPTION_EXCLUDED_CODE,
    exclusion_diagnostics,
    preflight,
)

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_MODEL = "ppolyf_u_2k_6p0"
_ONE_K_MODEL = "ppolyf_u_1k_6p0"
_PROMOTE = (MODEL_OPTION_EXCLUDED_CODE,)
_PASSIVE = f"V1 in 0 1\nR1 in 0 {_MODEL}\n"
_LIBRARY = (
    f".lib resistor\n.model {_MODEL} R (rsh=2000)\n.endl\n"
    f".lib parameter\n.param {_MODEL}=1000\n.endl\n"
    f".lib constant\n.model {_MODEL} R (rsh=2000)\n"
    f".csparam {_MODEL}=1000\n.endl\n"
)


def _dry_run(tmp_path, corners, *, netlist=_PASSIVE):
    (tmp_path / "models.lib").write_text(_LIBRARY, encoding="utf-8")
    models = {"pdk": "gf180mcuD", "lib": str(tmp_path / "models.lib")}
    path = request(
        tmp_path, netlist=netlist, models=models, corners={"process": corners}
    )
    return sim.run_sim(path, dry_run=True, fail_on_diagnostic=list(_PROMOTE))


@pytest.mark.parametrize(
    "corners",
    [["resistor"], ["resistor", "parameter"], ["parameter", "resistor"], ["constant"]],
)
def test_one_corner_that_instantiates_the_model_keeps_the_finding(
    tmp_path, monkeypatch, corners
):
    store(tmp_path, monkeypatch)

    with pytest.raises(SimError) as excinfo:
        _dry_run(tmp_path, corners)

    assert excinfo.value.code == MODEL_OPTION_EXCLUDED_CODE


def test_a_parameter_every_corner_declares_is_a_value(tmp_path, monkeypatch):
    store(tmp_path, monkeypatch)

    assert _dry_run(tmp_path, ["parameter"])["status"] == "valid"


def test_a_control_constant_in_the_netlist_hides_nothing(tmp_path, monkeypatch):
    store(tmp_path, monkeypatch)

    with pytest.raises(SimError):
        _dry_run(tmp_path, ["resistor"], netlist=f".csparam {_MODEL}=1k\n{_PASSIVE}")


_CALL = LAUNCH_CALL
_HERE = "os.path.dirname(os.path.abspath(__file__))"


def _launching(*lines):
    """The fixture runner with the launch call replaced by ``lines``."""
    assert _CALL in runner_with()
    return runner_with().replace(_CALL, "\n    ".join(lines))


@pytest.mark.parametrize(
    "lines",
    [
        [f'run_check(os.path.join({_HERE}, "gf180mcu.lvs"), switches)'],
        [
            'deck = os.path.join(os.path.dirname(__file__), "gf180mcu.lvs")',
            "run_check(deck, switches)",
        ],
        ['run_check(Path(__file__).resolve().parent / "gf180mcu.lvs", switches)'],
        ['run_check(f"{Path(__file__).parent}/gf180mcu.lvs", switches)'],
        [f'run_check(sws=switches, lvs_file={_HERE} + "/./gf180mcu.lvs")'],
    ],
)
def test_the_runset_beside_the_runner_is_paired(tmp_path, monkeypatch, lines):
    info = store(tmp_path, monkeypatch, runner=_launching(*lines))

    assert option_device_families(info)["status"] == "known"


@pytest.mark.parametrize(
    "lines",
    [
        ['run_check(Path(__file__).parent / "qualified" / "gf180mcu.lvs", switches)'],
        [f'run_check(os.path.join({_HERE}, "qualified", "gf180mcu.lvs"), switches)'],
        [
            'name = "gf180mcu.lvs"',
            'run_check(os.path.join(os.getcwd(), "x", name), switches)',
        ],
        [
            f"folder = os.path.join({_HERE}, arguments['--deck'])",
            'run_check(os.path.join(folder, "gf180mcu.lvs"), switches)',
        ],
        ['run_check("/opt/pdk/gf180mcu.lvs", switches)'],
        # A relative path is read from the child's working directory, which
        # `cwd=` or the caller's shell may put anywhere.
        ['run_check("gf180mcu.lvs", switches)'],
        ["run_check(sws=switches, lvs_file='./gf180mcu.lvs')"],
        ['run_check(os.path.abspath("gf180mcu.lvs"), switches)'],
        [f'run_check(os.path.join({_HERE}, Path("x.lvs").resolve()), switches)'],
        ['deck = "gf180mcu.lvs"', 'deck = "x.lvs"', "run_check(deck, switches)"],
    ],
)
def test_a_runset_at_another_or_unresolved_path_is_not_paired(
    tmp_path, monkeypatch, lines
):
    info = store(tmp_path, monkeypatch, runner=_launching(*lines))

    capability = option_device_families(info)

    assert (capability["status"], capability["reason"]) == (
        "unknown",
        "runset_not_paired",
    )
    netlist = body(tmp_path, f"Xa in 0 0 {_ONE_K_MODEL}\nXb in 0 0 {_MODEL}\n")
    assert preflight(netlist, info, _PROMOTE) == []


def test_a_bare_name_launched_from_another_directory_is_not_paired(
    tmp_path, monkeypatch
):
    launch = 'check_call(f"klayout -b -r {lvs_file} {build_switches_string(sws)}", '
    elsewhere = (
        'check_call(f"klayout -b -r gf180mcu.lvs {build_switches_string(sws)}", '
        'cwd=Path(__file__).parent / "qualified", '
    )
    assert launch in runner_with()
    info = store(tmp_path, monkeypatch, runner=runner_with().replace(launch, elsewhere))

    capability = option_device_families(info)

    assert capability["reason"] == "runset_not_paired"


@pytest.mark.parametrize(
    "source, expected",
    [
        ('call(f"klayout -b -r {D}/a.lvs -rd x=1")', {"a.lvs"}),
        ("call(f\"klayout -r '{__file__}'\")", {"run_lvs.py"}),
        ('call(["klayout", "-r", os.path.join(D, "a.lvs")])', {"a.lvs"}),
        ('call(f"klayout\\t-r\\n{D}/b.lvs")', {"b.lvs"}),
        ('call(f"-r {D.parent}/o/a.lvs")', {"../o/a.lvs"}),
        ("call(f\"-r {D.parent.parent / 'a.lvs'}\")", {"../../a.lvs"}),
        ("call(f\"-r {os.path.dirname(str(D) + '/q/')}/a.lvs\")", {"q/a.lvs"}),
        ('"""Usage: run -r <dir>"""\np.add_argument("-r", "--run")', set()),
        ('call("klayout -b -r a.lvs -rd x=1")', None),
        ('call(["klayout", "-r", "a.lvs"])', None),
        ('call("klayout -r /<runner-dir>.lvs")', None),
        ('call(["klayout", "-r"])', None),
        ('cmd.append("-r")', None),
        ('call("klayout -b -r " + deck)', None),
        ('call(f"klayout -r {deck!r}")', None),
        ('def f(deck):\n    call(["klayout", "-r", deck])', None),
        ('DECK = D\ndef f():\n    global DECK\ncall(f"-r {DECK}/a.lvs")', None),
        ('from x import DECK\ncall(f"-r {DECK}")', None),
        ('def f(d):\n    call(["-r", d])\nf(__file__)\nlater(f)', None),
        (
            'def f(d):\n    call(["-r", d])\nf(D / "a.lvs")\nf(D / "b.lvs")',
            {"a.lvs", "b.lvs"},
        ),
        ('def f(d):\n    call(["-r", d])\nf(D / "a.lvs")\nf("b.lvs")', None),
        ("call(f\"-r {str(D.joinpath('d'))}/a.lvs\")", {"d/a.lvs"}),
    ],
)
def test_the_launch_argument_is_resolved_or_reported_unresolved(source, expected):
    # `D` is the runner's own directory, assigned once and ahead of any use.
    preamble = "D = Path(__file__).parent\n"

    found = launched_runsets(ast.parse(preamble + source))

    assert found == (None if expected is None else frozenset(expected))


def test_a_shared_rule_deck_is_named_from_the_pdk_root(tmp_path, monkeypatch):
    shared = tmp_path / "store" / "common" / "rules.lvs"
    shared.parent.mkdir(parents=True)
    shared.write_text(
        "case POLY_RES\nwhen '1k'\n"
        "  extract_devices(resistor('shared_1k', 1.0, R), { 'R' => r })\n"
        "when '2k'\n"
        "  extract_devices(resistor('shared_2k', 1.0, R), { 'R' => r })\n"
        "end\n",
        encoding="utf-8",
    )
    deck = deck_with() + "# %include ../../../../../common/rules.lvs\n"
    info = store(tmp_path, monkeypatch, runner=None, deck=deck)
    netlist = body(tmp_path, "Xa in 0 0 shared_2k\n")

    (finding,) = preflight(netlist, info)

    assert "$PDK_ROOT/common/rules.lvs" in finding["evidence"]
    assert str(tmp_path) not in str(finding)


def test_no_variant_reads_no_netlist(monkeypatch):
    def read(*args, **kwargs):
        raise AssertionError("the netlist was scanned")

    monkeypatch.setattr("klayout_tools.sim_pdk_option_check._load_instances", read)

    assert exclusion_diagnostics("design.spice", None) == []
