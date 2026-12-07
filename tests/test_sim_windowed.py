"""Windowed transient expressions are expanded before simulator dispatch."""

import json

import pytest

import test_sim_batch as tb
from helpers.tool_probes import SKIP_NO_NGSPICE
from klayout_tools import sim
from klayout_tools.cli import main
from klayout_tools.sim_measurement_template import expand_request


def _request(**body):
    return {
        "netlist": "body.spice",
        "analysis": {"kind": "tran", "args": "10n 10u"},
        "measurements": [
            {
                "name": "window",
                "unit": "V",
                "limits": {"min": 2.9, "max": 3.1},
                "plausible_range": {"min": 0, "max": 5},
                "windowed": {
                    "of": "v(in)+v(ref)",
                    "reduce": "avg",
                    "from": "7u",
                    "to": "9u",
                    **body,
                },
            }
        ],
    }


@pytest.mark.parametrize("reduce", ["min", "max", "avg", "rms", "pp"])
def test_expand_exact_card_and_keep_grading_fields(reduce):
    request = _request(reduce=reduce)
    spec = request["measurements"][0]
    (actual,) = expand_request(request)["measurements"]
    assert actual == {k: v for k, v in spec.items() if k != "windowed"} | {
        "spice": f".meas tran window {reduce.upper()} par('v(in)+v(ref)') FROM=7u TO=9u"
    }
    assert "windowed" in spec


@pytest.mark.parametrize(
    "body,match",
    [
        ({"reduce": []}, "reduce"),
        ({"reduce": "sum"}, "reduce"),
        ({"of": 'v("a")'}, "of"),
        ({"of": "v(a)\nv(b)"}, "of"),
        ({"of": "v({a})"}, "of"),
        ({"of": "v('a')"}, "of"),
        ({"from": None}, "from"),
        ({"to": True}, "to"),
        ({"from": "1meg"}, "from < to"),
        ({"from": 1, "to": 1}, "from < to"),
        ({"extra": 1}, "extra"),
    ],
)
def test_refuse_invalid_window(body, match):
    with pytest.raises(sim.SimError, match=f"measurement 'window'.*{match}"):
        expand_request(_request(**body))


@pytest.mark.parametrize("key", ["of", "from", "to", "reduce"])
def test_missing_body_key(key):
    request = _request()
    del request["measurements"][0]["windowed"][key]
    with pytest.raises(sim.SimError, match=f"measurement 'window'.*{key}"):
        expand_request(request)


def test_numeric_seconds():
    card = expand_request(_request(**{"from": 0, "to": 1e-5}))["measurements"][0][
        "spice"
    ]
    assert card.endswith("FROM=0 TO=1e-05")


@pytest.mark.parametrize(
    "start,end,bound",
    [("20u", "30u", "from"), ("7u", "11u", "to"), ("1u", "9u", "from")],
)
def test_refuse_window_outside_transient_before_dispatch(tmp_path, start, end, bound):
    request = _request(**{"from": start, "to": end})
    request["analysis"]["args"] = "10n 10u 2u"
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    with pytest.raises(
        sim.SimError, match=rf"windowed\.{bound} .*outside the transient"
    ):
        sim.load_request(str(path))


@pytest.mark.parametrize("context", ["ac", "xyce", "steps", "inside_step", "spice"])
def test_refusal_through_public_request_loader(tmp_path, context):
    request = _request()
    if context == "ac":
        request["analysis"]["kind"] = "ac"
    elif context == "xyce":
        request["engine"] = "xyce"
    elif context in ("steps", "inside_step"):
        step = {"name": "ramp", "analysis": request.pop("analysis")}
        if context == "inside_step":
            step["measurements"] = request.pop("measurements")
        request["analysis_steps"] = [step]
    else:
        request["measurements"][0]["spice"] = ".meas tran foo MAX v(a)"
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    with pytest.raises(sim.SimError, match="measurement 'window'"):
        sim.load_request(str(path))


_EXPLICIT_SAVE_SETS = [
    ({"save_mode": "netlist"}, 'options.save_mode "netlist"'),
    ({"save_vectors": ["i(vv1)", "i(vv2)"]}, "options.save_vectors"),
    (
        {"save_mode": "netlist", "save_vectors": ["i(vv1)"]},
        'options.save_mode "netlist" and options.save_vectors',
    ),
]


def _write_options_request(tmp_path, options, measurements=None):
    request = _request()
    request["options"] = options
    if measurements is not None:
        request["measurements"] = measurements
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return path


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("options,declared", _EXPLICIT_SAVE_SETS)
def test_refuse_explicit_save_set_before_any_corner(
    tmp_path, monkeypatch, options, declared, dry_run
):
    monkeypatch.setattr(
        sim.subprocess, "run", lambda *_args, **_kwargs: pytest.fail("a corner ran")
    )
    path = _write_options_request(tmp_path, options)
    with pytest.raises(sim.SimError) as refused:
        sim.run_sim(str(path), dry_run=dry_run)
    message = str(refused.value)
    assert message.startswith(
        "measurement 'window': windowed cannot be combined with " + declared
    )
    assert "helper vector" in message
    assert "omit options.save_mode / options.save_vectors" in message
    assert "B source" in message and ".save v(<node>)" in message


def test_refusal_names_the_first_windowed_entry():
    request = _request()
    request["options"] = {"save_mode": "netlist"}
    request["measurements"].append({**_request()["measurements"][0], "name": "later"})
    with pytest.raises(sim.SimError, match="^measurement 'window': windowed cannot"):
        expand_request(request)


@pytest.mark.parametrize("reduce", ["min", "max", "avg", "rms", "pp"])
def test_refusal_remedy_card_keeps_the_requested_reduction(reduce):
    # A MAX/MIN/RMS/PP entry graded through an AVG card is a different quantity
    # (a 0-2 V ramp peaks at 2.0 V but averages 1.0 V), so the suggested plain
    # card must carry the entry's own reduction, never a fixed AVG.
    request = _request(reduce=reduce)
    request["options"] = {"save_mode": "netlist"}
    with pytest.raises(sim.SimError) as refused:
        expand_request(request)
    message = str(refused.value)
    assert f"plain .meas tran <name> {reduce.upper()} v(<node>) FROM=<from>" in message
    for other in {"MIN", "MAX", "AVG", "RMS", "PP"} - {reduce.upper()}:
        assert f".meas tran <name> {other} " not in message


@pytest.mark.parametrize("body", [{"reduce": "sum"}, {"reduce": []}, {"reduce": None}])
def test_refusal_remedy_card_uses_a_placeholder_for_an_unusable_reduction(body):
    request = _request(**body)
    request["options"] = {"save_mode": "netlist"}
    with pytest.raises(sim.SimError) as refused:
        expand_request(request)
    message = str(refused.value)
    assert "plain .meas tran <name> <REDUCE> v(<node>) FROM=<from>" in message
    assert "AVG" not in message


@pytest.mark.parametrize("options,declared", _EXPLICIT_SAVE_SETS)
def test_cli_dry_run_exits_one_naming_the_remedies(tmp_path, capsys, options, declared):
    path = _write_options_request(tmp_path, options)
    assert main(["sim", str(path), "--dry-run", "--format", "json"]) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["command"] == "sim"
    assert declared in error["message"]
    assert "helper vector" in error["message"]


@pytest.mark.parametrize(
    "options",
    [None, {}, {"save_mode": "all"}, {"save_mode": "all", "keep_artifacts": True}],
)
def test_default_or_all_save_set_keeps_the_expansion(options):
    request = _request()
    if options is not None:
        request["options"] = options
    assert (
        expand_request(request)["measurements"]
        == expand_request(_request())["measurements"]
    )


@pytest.mark.parametrize("options", [options for options, _ in _EXPLICIT_SAVE_SETS[:2]])
@pytest.mark.parametrize(
    "card",
    [
        ".meas tran i1 AVG i(Vv1) FROM=7u TO=9u",
        ".meas tran p1 AVG par('i(Vv1) + i(Vv2)') FROM=7u TO=9u",
    ],
)
def test_plain_card_keeps_its_explicit_save_set(card, options):
    request = _request()
    request["measurements"] = [{"name": "i1", "spice": card}]
    request["options"] = options
    assert expand_request(request) is request


@pytest.mark.parametrize(
    "context,match",
    [
        ("xyce", "windowed requires ngspice"),
        ("steps", "not supported with analysis_steps"),
    ],
)
def test_existing_refusals_keep_their_messages_under_an_explicit_save_set(
    context, match
):
    request = _request()
    request["options"] = {"save_mode": "netlist"}
    if context == "xyce":
        request["engine"] = "xyce"
    else:
        step = {"name": "ramp", "analysis": request.pop("analysis")}
        step["measurements"] = request.pop("measurements")
        request["analysis_steps"] = [step]
    with pytest.raises(sim.SimError, match=match):
        expand_request(request)


def test_plain_card_with_both_save_options_keeps_the_mutual_exclusion_error(tmp_path):
    (tmp_path / "body.spice").write_text("Vv1 a 0 1\nR1 a 0 1k\n")
    path = _write_options_request(
        tmp_path,
        {"save_mode": "netlist", "save_vectors": ["i(vv1)"]},
        measurements=[
            {"name": "i1", "spice": ".meas tran i1 AVG i(Vv1) FROM=7u TO=9u"}
        ],
    )
    with pytest.raises(sim.SimError, match="mutually exclusive"):
        sim.run_sim(str(path))


def test_forwarded_batch_request_only_carries_the_plain_card(tmp_path, monkeypatch):
    runner = tb._FakeRunner()
    runner.default = tb.fake_completed(tb._status("done"))
    runner.outputs = {"report.json": tb._sim_report()}
    tb._install_fake_batch_transport(monkeypatch, runner=runner)
    uploaded = tb._capture_uploads(monkeypatch, runner)
    (tmp_path / "body.spice").write_text("V1 in 0 1\nR1 in 0 1k\n")
    request = tb._batch_request(tmp_path, **_request())
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    sim.run_sim(str(path))
    assert (
        json.loads(uploaded["request.json"])["measurements"]
        == expand_request(request)["measurements"]
    )


@pytest.mark.parametrize("options", [options for options, _ in _EXPLICIT_SAVE_SETS])
def test_refusal_precedes_batch_submission(tmp_path, monkeypatch, options):
    runner = tb._FakeRunner()
    runner.default = tb.fake_completed(tb._status("done"))
    runner.outputs = {"report.json": tb._sim_report()}
    tb._install_fake_batch_transport(monkeypatch, runner=runner)
    uploaded = tb._capture_uploads(monkeypatch, runner)
    (tmp_path / "body.spice").write_text("V1 in 0 1\nR1 in 0 1k\n")
    request = tb._batch_request(tmp_path, **_request())
    request["options"] = options
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    with pytest.raises(sim.SimError, match="windowed cannot be combined with"):
        sim.run_sim(str(path))
    assert runner.calls == []
    assert uploaded == {}


@SKIP_NO_NGSPICE
def test_real_ngspice_reduces_only_the_requested_interval(tmp_path):
    (tmp_path / "body.spice").write_text(
        "Vsig in 0 PWL(0 0 5u 0 5.1u 2 10u 2)\nVref ref 0 1\nR1 in 0 1k\nR2 ref 0 1k\n"
    )
    request = _request()
    request["measurements"].append(
        {
            "name": "whole",
            "spice": ".meas tran whole AVG par('v(in)+v(ref)') FROM=0 TO=10u",
        }
    )
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    report = sim.run_sim(str(path))
    (corner,) = report["corners"]
    window, whole = corner["measurements"]
    assert corner["status"] == window["status"] == "pass"
    assert window["unit"] == "V"
    assert window["value"] == pytest.approx(3.0)
    assert 1.9 < whole["value"] < 2.1


@pytest.mark.parametrize(
    "spec",
    [
        {"name": "bad name", "windowed": {}},
        {"name": "bad", "windowed": []},
    ],
)
def test_reject_bad_name_or_body(spec):
    request = _request()
    request["measurements"] = [spec]
    with pytest.raises(sim.SimError, match="measurement 'bad"):
        expand_request(request)


def test_unrelated_entries_remain_identical():
    request = {"analysis_steps": "invalid elsewhere", "measurements": [None]}
    assert expand_request(request) is request
