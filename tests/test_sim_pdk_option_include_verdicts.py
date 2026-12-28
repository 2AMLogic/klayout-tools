"""Verdicts that depend on which file a relative include opens (#10314).

ngspice searches the directories of the files it has opened, in that order,
before the including file's own. The expected parameter/model readings of the
first test were measured on ngspice-47.
"""

from __future__ import annotations

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from helpers.pdk_option_sim_fixtures import body, request, store
from klayout_tools import sim
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_pdk_option_check import MODEL_OPTION_EXCLUDED_CODE, preflight

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_MODEL = "ppolyf_u_2k_6p0"
_PROMOTE = (MODEL_OPTION_EXCLUDED_CODE,)
_PASSIVE = f"V1 in 0 1\nR1 in 0 {_MODEL}\n"
_DECLARES = f".param {_MODEL}=1000\n"
_DEFINES = f".model {_MODEL} R (rsh=2000)\n"


def _write(tmp_path, files):
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _library(*lines):
    cards = "".join(f"{line}\n" for line in lines)
    return f".lib resistor\n{_DEFINES}{cards}.endl resistor\n"


def _rejected(tmp_path, monkeypatch, files, *, sections=("resistor",), params=True):
    """Whether the promoted dry run rejects the passive card."""
    store(tmp_path, monkeypatch)
    _write(tmp_path, files)
    models = {"pdk": "gf180mcuD", "lib": str(tmp_path / "lib/models.lib")}
    if params:
        models["param_file"] = str(tmp_path / "params/top.inc")
    path = request(
        tmp_path,
        netlist=_PASSIVE,
        models=models,
        corners={"process": list(sections)},
    )
    try:
        report = sim.run_sim(path, dry_run=True, fail_on_diagnostic=list(_PROMOTE))
    except SimError as exc:
        assert exc.code == MODEL_OPTION_EXCLUDED_CODE
        return True
    assert report["status"] == "valid"
    return False


@pytest.mark.parametrize(
    "declared_in, rejected", [("params", False), ("lib", True)], ids=["first", "own"]
)
def test_a_nested_include_is_read_from_the_first_directory_searched(
    tmp_path, monkeypatch, declared_in, rejected
):
    files = {
        "params/top.inc": "* empty\n",
        "params/chosen.inc": "* empty\n",
        "lib/chosen.inc": "* empty\n",
        "lib/models.lib": _library(".include chosen.inc"),
    }
    files[f"{declared_in}/chosen.inc"] = _DECLARES

    assert _rejected(tmp_path, monkeypatch, files) is rejected


@pytest.mark.parametrize("beside_netlist, rejected", [(True, False), (False, True)])
def test_the_netlist_directory_is_searched_before_the_library(
    tmp_path, monkeypatch, beside_netlist, rejected
):
    files = {
        "chosen.inc": _DECLARES if beside_netlist else "* empty\n",
        "lib/chosen.inc": "* empty\n" if beside_netlist else _DECLARES,
        "lib/models.lib": _library(".include chosen.inc"),
    }

    assert _rejected(tmp_path, monkeypatch, files, params=False) is rejected


def _chain(length, last=_DECLARES):
    files = {f"params/p{i}.inc": f".include p{i + 1}.inc\n" for i in range(length - 1)}
    files[f"params/p{length - 1}.inc"] = last
    files["params/top.inc"] = ".include p0.inc\n"
    files["lib/models.lib"] = _library()
    return files


@pytest.mark.parametrize("length", [18, 40], ids=["read", "past_the_bound"])
def test_a_parameter_at_the_end_of_a_long_chain_is_never_called_a_model(
    tmp_path, monkeypatch, length
):
    assert _rejected(tmp_path, monkeypatch, _chain(length)) is False


def test_a_long_chain_read_to_its_end_without_it_keeps_the_finding(
    tmp_path, monkeypatch
):
    assert _rejected(tmp_path, monkeypatch, _chain(18, "* empty\n")) is True


@pytest.mark.parametrize(
    "line",
    [
        ".include missing.inc",
        ".include $KLT_TEST_UNSET/x.inc",
        ".include",
        ".lib missing.lib tt",
        ".endl\n.endl",
        ".lib left_open",
    ],
)
def test_a_deck_that_cannot_be_followed_leaves_the_card_unjudged(
    tmp_path, monkeypatch, line
):
    monkeypatch.delenv("KLT_TEST_UNSET", raising=False)
    info = store(tmp_path, monkeypatch)
    _write(tmp_path, {"models.lib": _library(line)})
    netlist = body(tmp_path, _PASSIVE)

    class Point:
        param_file = None
        process = None
        process_sections = ("resistor",)

        def section_lib(self, index, default):
            return default

    found = preflight(
        netlist,
        info,
        _PROMOTE,
        points=[Point()],
        models_lib=str(tmp_path / "models.lib"),
    )

    assert found == []


def test_one_readable_corner_without_it_keeps_the_finding(tmp_path, monkeypatch):
    files = {
        "lib/models.lib": (
            f"{_library()}.lib broken\n.include missing.inc\n.endl broken\n"
        ),
        "lib/other.lib": _library(),
    }
    # A library is read whole, so `broken` stops every corner of models.lib.
    assert _rejected(tmp_path, monkeypatch, files, params=False) is False

    path = request(
        tmp_path,
        netlist=_PASSIVE,
        models={"pdk": "gf180mcuD", "lib": str(tmp_path / "lib/models.lib")},
        corners={
            "process": [
                "resistor",
                {
                    "name": "other",
                    "sections": [
                        {"lib": str(tmp_path / "lib/other.lib"), "section": "resistor"}
                    ],
                },
            ]
        },
    )
    with pytest.raises(SimError):
        sim.run_sim(path, dry_run=True, fail_on_diagnostic=list(_PROMOTE))


@pytest.mark.parametrize(
    "files",
    [
        {
            "lib/models.lib": _library(".lib models.lib extra")
            + f".lib extra\n{_DECLARES}.endl extra\n"
        },
        {
            "lib/models.lib": _library(".include defs.inc"),
            "lib/defs.inc": f".lib resistor\n{_DECLARES}.endl resistor\n",
        },
    ],
    ids=["nested_library_card", "section_in_an_included_file"],
)
def test_a_parameter_the_selected_section_pulls_in_is_a_value(
    tmp_path, monkeypatch, files
):
    assert _rejected(tmp_path, monkeypatch, files, params=False) is False


def test_a_parameter_file_library_card_is_read(tmp_path, monkeypatch):
    files = {
        "params/top.inc": ".lib globals.lib tt\n",
        "params/globals.lib": f".lib tt\n{_DECLARES}.endl tt\n",
        "lib/models.lib": _library(),
    }

    assert _rejected(tmp_path, monkeypatch, files) is False


def test_an_unselected_section_or_a_subcircuit_parameter_hides_nothing(
    tmp_path, monkeypatch
):
    files = {
        "lib/models.lib": _library(f".subckt cell a b\n{_DECLARES}.ends")
        + f".lib extra\n{_DECLARES}.endl extra\n"
    }

    assert _rejected(tmp_path, monkeypatch, files, params=False) is True
