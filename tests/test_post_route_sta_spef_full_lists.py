"""``spef_annotation_full_lists``: complete missing-net and unannotated-driver
lists beyond the 20-entry samples (issue #11187)."""

import shutil
import subprocess

import pytest

from klayout_tools import post_route_sta as sta
from klayout_tools._sta_driver_evidence import (
    SPEF_LOADLESS_INPUTS_BEGIN,
    SPEF_LOADLESS_INPUTS_END,
)
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_post_route_sta import (
    _ANNOTATED_PATH,
    _UNANNOTATED_PATH,
    _delay_blocks,
    _setup_multi_corner_env,
    _setup_success_env,
    _stub_openroad_success,
    _write,
)
from test_post_route_sta import (
    _listed_stdout as _base_listed_stdout,
)
from test_post_route_sta_spef_design_nets import _TCL


def _loadless_block(ports):
    """The issue #11618 loadless-input evidence block listing ``ports``."""
    return "\n".join(
        [
            SPEF_LOADLESS_INPUTS_BEGIN,
            *[f"KLT_LOADLESS_INPUT {port}" for port in ports],
            SPEF_LOADLESS_INPUTS_END,
        ]
    )


def _listed_stdout(unannotated, partial, floating, loadless=None):
    """``test_post_route_sta._listed_stdout`` plus the loadless-input block
    (issue #11618); ``None`` omits it."""
    stdout = _base_listed_stdout(unannotated, partial, floating)
    return stdout if loadless is None else stdout + "\n" + _loadless_block(loadless)


_MISSING = [f"missed_{i}" for i in range(37)]
_TIMED = [f"unused_in[{i}]" for i in range(35)]
_FLOATING = [f"clkload{i}/Z" for i in range(25)]
_REQUEST_FIELD = "spef_annotation_full_lists"


def _annotation(tail: str, *, full_lists: bool = True) -> dict:
    run = sta.OpenRoadResult(
        returncode=0,
        stdout="\n".join(
            [tail, _delay_blocks(_UNANNOTATED_PATH, _ANNOTATED_PATH)],
        ),
        stderr="",
        engine_log=None,
    )
    return sta._spef_annotation_block(run, ["a"], full_lists=full_lists)


def _net_check(annotated: int, total: int, missing: list[str] | None) -> str:
    lines = [
        sta._SPEF_NET_CHECK_BEGIN,
        "1 1",
        f"{annotated} {total}",
        sta._SPEF_NET_CHECK_END,
    ]
    if missing is not None:
        lines += [
            sta._SPEF_MISSING_NETS_BEGIN,
            *missing,
            sta._SPEF_MISSING_NETS_END,
        ]
    return "\n".join(lines)


def test_full_lists_hold_every_entry_and_samples_stay_capped():
    unannotated = _FLOATING + _TIMED
    block = _annotation(
        "\n".join(
            [
                _net_check(1, 38, _MISSING),
                _listed_stdout(unannotated, [], _FLOATING, []),
            ]
        )
    )

    assert block["full_lists"] == {
        "design_nets_missing": {"names": _MISSING, "complete": True},
        "unannotated_drivers": {
            "names": _TIMED,
            "complete": True,
            "floating_excluded": True,
            "loadless_input_excluded": True,
        },
    }
    assert block["design_nets_missing_sample"] == _MISSING[:20]
    assert block["unannotated_driver_sample"] == _TIMED[:20]
    assert len(block["unannotated_driver_detail"]) == 20


def test_no_full_lists_block_unless_requested():
    block = _annotation(
        "\n".join([_net_check(1, 38, _MISSING), _listed_stdout(_TIMED, [], [], [])]),
        full_lists=False,
    )

    assert "full_lists" not in block
    assert len(block["design_nets_missing_sample"]) == 20
    assert len(block["unannotated_driver_sample"]) == 20


def test_nothing_missing_is_complete_and_empty():
    block = _annotation(
        "\n".join([_net_check(3, 3, []), _listed_stdout([], [], [], [])]),
    )

    assert block["full_lists"]["design_nets_missing"] == {
        "names": [],
        "complete": True,
    }
    assert block["full_lists"]["unannotated_drivers"] == {
        "names": [],
        "complete": True,
        "floating_excluded": True,
        "loadless_input_excluded": True,
    }


@pytest.mark.parametrize(
    ("drivers", "floating", "loadless", "net_rows"),
    [
        ([r"a\[0\]/Q", "a[0]/Q"], ["a[0]/Q"], [], ["a[0]/Q 1 a_net"]),
        (["a[0]/Q"], ["a[0]/Q", r"a\[0\]/Q"], [], []),
        (["a[0]/Q"], ["a[0]/Q"], [r"a\[0\]/Q"], []),
        (["a[0]/Q"], [], [], ["a[0]/Q 1 a_net", r"a\[0\]/Q 2 another_net"]),
    ],
)
def test_ambiguous_driver_rows_keep_gating(drivers, floating, loadless, net_rows):
    """A repeated or conflicting key cannot identify an exempt driver or net."""
    block = _annotation(
        "\n".join(
            [
                _net_check(1, 1, []),
                _listed_stdout(
                    drivers + ["unused"], [], floating, loadless + ["unused"]
                ),
                sta._DRIVER_NETS_BEGIN,
                *[f"KLT_DRIVER_NET {row}" for row in net_rows],
                sta._DRIVER_NETS_END,
            ]
        )
    )

    assert block["annotation_complete"] is False
    assert block["unannotated_driver_count"] == len(drivers) + 1
    assert block["floating_driver_count"] == 0
    assert block["loadless_input_driver_sample"] == ["unused"]
    assert block["loadless_input_driver_count"] == 1
    assert block["unannotated_driver_sample"] == drivers
    assert block["unannotated_driver_detail"] == [
        {"pin": pin, "net_status": None, "net": None} for pin in drivers
    ]
    assert block["full_lists"]["unannotated_drivers"]["names"] == drivers
    assert block["full_lists"]["unannotated_drivers"]["complete"] is True
    assert f"{len(drivers)} driver(s)" in block["annotation_warning"]


def test_loadless_input_ports_leave_the_full_driver_list_too():
    """Issue #11618: the opt-in full list has the same population as the
    sample -- gating drivers only -- so an exempt port never reads as a
    coverage shortfall, and the flag says which exemptions were applied."""
    unannotated = _FLOATING + ["unused"] + _TIMED
    block = _annotation(
        "\n".join(
            [
                _net_check(1, 1, []),
                _listed_stdout(unannotated, [], _FLOATING, ["unused"]),
            ]
        )
    )

    assert block["full_lists"]["unannotated_drivers"] == {
        "names": _TIMED,
        "complete": True,
        "floating_excluded": True,
        "loadless_input_excluded": True,
    }
    assert block["unannotated_driver_sample"] == _TIMED[:20]
    assert block["loadless_input_driver_sample"] == ["unused"]
    assert block["annotation_complete"] is False
    assert [d["pin"] for d in block["unannotated_driver_detail"]] == _TIMED[:20]


def test_full_driver_list_flags_an_unknown_loadless_split():
    """Without the loadless-input block the full list may still contain the
    port; the flag says so rather than implying it was exempted."""
    block = _annotation(
        "\n".join([_net_check(1, 1, []), _listed_stdout(["unused"], [], [], None)])
    )

    assert block["full_lists"]["unannotated_drivers"] == {
        "names": ["unused"],
        "complete": True,
        "floating_excluded": True,
        "loadless_input_excluded": False,
    }


@pytest.mark.parametrize(
    ("net_check", "expected"),
    [
        # Neither block: the script never reached the correlation.
        ("", {"names": None, "complete": False}),
        # Counts present, listing block absent.
        (_net_check(1, 38, None), {"names": None, "complete": False}),
        # Fewer names than the counts say are missing.
        (
            _net_check(1, 38, _MISSING[:20]),
            {"names": _MISSING[:20], "complete": False},
        ),
    ],
)
def test_untrustworthy_net_listing_is_not_complete(net_check, expected):
    block = _annotation(net_check)

    assert block["full_lists"]["design_nets_missing"] == expected


def _counted(count: int, pins: list[str]) -> str:
    """A `report_parasitic_annotation` block whose listing may disagree with
    its own summary count."""
    return "\n".join(
        [
            sta._PARASITIC_ANNOTATION_BEGIN,
            f"Found {count} unannotated drivers.",
            *[f" {pin}" for pin in pins],
            "Found 0 partially unannotated drivers.",
            sta._PARASITIC_ANNOTATION_END,
        ]
    )


@pytest.mark.parametrize(
    ("tail", "names"),
    [
        # An OpenSTA build without `-report_unannotated`: counts only.
        (_counted(35, []), None),
        # A short listing is shown, but never as complete.
        (_counted(35, _TIMED[:4]), _TIMED[:4]),
        # No `report_parasitic_annotation` at all.
        ("", None),
    ],
)
def test_unlistable_or_short_pin_listing_is_not_complete(tail, names):
    floating = "\n".join([sta._FLOATING_DRIVERS_BEGIN, sta._FLOATING_DRIVERS_END])
    block = _annotation("\n".join([_net_check(1, 1, []), tail, floating]))

    assert block["full_lists"]["unannotated_drivers"] == {
        "names": names,
        "complete": False,
        "floating_excluded": False,
        "loadless_input_excluded": False,
    }


def test_unknown_floating_split_is_flagged():
    unannotated = _FLOATING + _TIMED
    block = _annotation(
        "\n".join([_net_check(1, 1, []), _listed_stdout(unannotated, [], None, None)])
    )

    assert block["floating_driver_count"] is None
    assert block["full_lists"]["unannotated_drivers"] == {
        "names": unannotated,
        "complete": True,
        "floating_excluded": False,
        "loadless_input_excluded": False,
    }


@pytest.mark.parametrize("full_lists", [False, True])
def test_generated_tcl_collects_every_missing_net_only_on_request(tmp_path, full_lists):
    tclsh = shutil.which("tclsh")
    if tclsh is None:
        pytest.skip("needs tclsh")
    script = tmp_path / "correlate.tcl"
    script.write_text(
        _TCL
        # The shared stubs give an unknown net a lone output pin, which the loop
        # skips. Give every net here a sink so it counts as missing.
        + "\nproc get_pins {quiet option net} {return {driver sink}}"
        + "\nset nets {"
        + " ".join(_MISSING)
        + "}\n"
        + "\n".join(sta._spef_net_check_lines([], full_lists=full_lists))
    )
    output = subprocess.run(
        [tclsh, str(script)], text=True, capture_output=True, check=True
    )
    collected = sta._extract_block(
        output.stdout, sta._SPEF_MISSING_NETS_BEGIN, sta._SPEF_MISSING_NETS_END
    ).split()

    assert collected == (_MISSING if full_lists else _MISSING[:20])


def _spef_env(tmp_path, monkeypatch, **overrides) -> str:
    _write(tmp_path / "top.spef", "*D_NET clk 0.01\n*END\n")
    return _setup_success_env(tmp_path, monkeypatch, spef="top.spef", **overrides)


def _stub_missing(monkeypatch) -> None:
    _stub_openroad_success(
        monkeypatch,
        spef_check=(1, 1, 1, 38),
        spef_missing_nets=_MISSING,
        spef_parasitic_annotation=None,
    )


def test_run_sta_reports_full_lists_when_requested(tmp_path, monkeypatch):
    request_path = _spef_env(tmp_path, monkeypatch, **{_REQUEST_FIELD: True})
    _stub_missing(monkeypatch)

    annotation = run_sta(request_path)["spef_annotation"]

    assert annotation["full_lists"]["design_nets_missing"] == {
        "names": _MISSING,
        "complete": True,
    }
    assert annotation["design_nets_missing_sample"] == _MISSING[:20]
    script = (tmp_path / ".klt" / "sta" / "sta_top.tcl").read_text()
    assert "klt_design_missing_limit" not in script


@pytest.mark.parametrize("overrides", [{}, {_REQUEST_FIELD: False}])
def test_run_sta_default_report_stays_bounded(tmp_path, monkeypatch, overrides):
    request_path = _spef_env(tmp_path, monkeypatch, **overrides)
    _stub_missing(monkeypatch)

    annotation = run_sta(request_path)["spef_annotation"]

    assert "full_lists" not in annotation
    assert annotation["design_nets_missing_sample"] == _MISSING[:20]
    script = (tmp_path / ".klt" / "sta" / "sta_top.tcl").read_text()
    assert "set klt_design_missing_limit 20" in script


def test_run_sta_map_form_spef_reports_full_lists_per_corner(tmp_path, monkeypatch):
    _write(tmp_path / "top.spef", "*D_NET clk 0.01\n*END\n")
    request_path = _setup_multi_corner_env(
        tmp_path,
        monkeypatch,
        corners=("tt_025C_1v80",),
        spef={"min": "top.spef", "max": "top.spef"},
        **{_REQUEST_FIELD: True},
    )
    _stub_missing(monkeypatch)

    report = run_sta(request_path)

    assert [
        entry["spef_annotation"]["full_lists"]["design_nets_missing"]["names"]
        for entry in report["corners"]
    ] == [_MISSING, _MISSING]


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({_REQUEST_FIELD: "yes"}, "must be a boolean"),
        ({_REQUEST_FIELD: 1}, "must be a boolean"),
        ({_REQUEST_FIELD: True}, "requires spef"),
    ],
)
def test_invalid_full_lists_request_is_rejected(
    tmp_path, monkeypatch, overrides, message
):
    request_path = _setup_success_env(tmp_path, monkeypatch, **overrides)

    with pytest.raises(PostRouteStaError, match=message):
        run_sta(request_path)
