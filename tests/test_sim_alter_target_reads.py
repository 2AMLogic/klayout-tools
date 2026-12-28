"""Step and pass alter validation must read each netlist file once per call.

Both validators ask the same netlist four questions -- waveform-declared
sources, DC targets that only name a ``.param``, AC targets that name no
element, and the include closure behind the last two -- and used to reopen the
root (and walk the includes) for each one (#8618).
"""

import builtins
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import pytest

from klayout_tools import sim, sim_passes, sim_steps

_ARGS = "dec 5 10 1e5"
_POINTS = [sim.CornerPoint(None, {}, 27)]


def _steps(alters):
    request = {
        "netlist": "unused.sp",
        "analysis_steps": [
            {"name": "only", "alter": alters, "analysis": {"kind": "ac", "args": _ARGS}}
        ],
    }
    return sim_steps.resolve_analysis_steps(request)[0]


def _passes(alters):
    entries = [
        {"target": target, "value": 1, "field": "ac" if suffix else "dc"}
        for target, suffix in alters
    ]
    return sim_passes.resolve_analysis(
        {
            "kind": "ac",
            "args": _ARGS,
            "passes": [{"name": "only", "alter": entries}],
        }
    )


#: form -> (build the resolved analysis from (dc targets, ac targets), validator)
_FORMS = {
    "step": (
        lambda dc, ac: _steps({**dict.fromkeys(dc, 1), **{f"{a}.ac": 1 for a in ac}}),
        sim_steps.validate_alter_targets,
    ),
    "pass": (
        lambda dc, ac: _passes([(t, False) for t in dc] + [(a, True) for a in ac]),
        sim_passes.validate_alter_targets,
    ),
}


def _validate(form, root, dc, ac):
    build, validator = _FORMS[form]
    validator(build(dc, ac), str(root), _POINTS)


def test_waveform_and_included_target_scan_without_loading_runner(tmp_path):
    root = tmp_path / "root.sp"
    root.write_text(
        ".param vbias=1 level=1\n.include rails.sp\n"
        "Vclock out 0 PULSE(0 {level} 0 1n 1n 1u 2u)\n"
    )
    (tmp_path / "rails.sp").write_text("Vbias bias 0 1\n")
    script = dedent("""
        import sys
        from klayout_tools.sim_alter_scan import AlterNetlistScan

        scan = AlterNetlistScan(sys.argv[1])
        assert scan.waveforms == {"vclock": "pulse"}
        assert scan.param_only_targets(["vbias", "level"]) == {"level": ["vclock"]}
        assert "klayout_tools.sim" not in sys.modules, "scan loaded the runner"
    """)
    subprocess.run([sys.executable, "-c", script, str(root)], check=True)


@pytest.mark.parametrize("form", sorted(_FORMS))
def test_mixed_dc_and_ac_alters_read_each_file_once(tmp_path, monkeypatch, form):
    """The `.param` of the same name does not make the DC target invalid: the
    included `Vbias` element does, and the same closure proves `Vac` exists."""
    root = tmp_path / "root.sp"
    child = tmp_path / "rails.sp"
    root.write_text("* top\n.param vbias=1\n.include rails.sp\n")
    child.write_text("Vbias out 0 1\nVac in 0 AC 1\n")
    reads = []
    real_open = builtins.open

    def count_open(path, *args, **kwargs):
        if Path(str(path)) in (root, child):
            reads.append(Path(str(path)))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", count_open)
    _validate(form, root, ["Vbias"], ["Vac"])
    assert sorted(reads) == sorted([root, child])


@pytest.mark.parametrize("form", sorted(_FORMS))
def test_conclusively_missing_ac_source_is_rejected(tmp_path, form):
    root = tmp_path / "root.sp"
    root.write_text(".param vbias=1\n.include rails.sp\n")
    (tmp_path / "rails.sp").write_text("Vbias out 0 1\n")
    with pytest.raises(sim.SimError, match=rf"{form} 'only'.*Vac.*names no element"):
        _validate(form, root, ["Vbias"], ["Vac"])


@pytest.mark.parametrize("form", sorted(_FORMS))
def test_unresolved_include_defers_the_ac_verdict(tmp_path, form):
    root = tmp_path / "root.sp"
    root.write_text(".param vbias=1\n.include absent.sp\n")
    _validate(form, root, ["Vbias"], ["Vac"])


@pytest.mark.parametrize("form", sorted(_FORMS))
def test_unreadable_root_defers_every_verdict(tmp_path, form):
    root = tmp_path / "root.sp"
    root.write_bytes(b"\xff\xfe\x00 not utf-8 \xc3\x28\n")
    _validate(form, root, ["Vbias", "level"], ["Vac"])
    _validate(form, tmp_path / "missing.sp", ["Vbias", "level"], ["Vac"])


@pytest.mark.parametrize("form", sorted(_FORMS))
def test_diagnostic_precedence(tmp_path, form):
    """Waveform first, then a missing AC source, then a parameter-only name."""
    root = tmp_path / "root.sp"
    root.write_text(
        ".param level=1\nVrail v 0 {level}\nVclock c 0 PULSE(0 1 0 1n 1n 1u 2u)\n"
    )
    dc = ["Vclock", "level"]
    ac = ["Vghost"]
    for target, diagnostic in (
        ("Vclock", "explicit PULSE waveform"),
        ("Vghost", "names no element"),
        ("level", "names a .param, not an element"),
    ):
        with pytest.raises(sim.SimError, match=diagnostic):
            _validate(form, root, dc, ac)
        for names in (dc, ac):
            if target in names:
                names.remove(target)


@pytest.mark.parametrize("form", sorted(_FORMS))
def test_root_declarations_settle_the_call_without_opening_includes(
    tmp_path, monkeypatch, form
):
    """No DC target names a `.param` and there is no AC target, so the root
    settles the call: one root open, no include open."""
    root = tmp_path / "root.sp"
    child = tmp_path / "rails.sp"
    root.write_text(".param other=1\nVdc a 0 1\n.include rails.sp\n")
    child.write_text("Vac in 0 AC 1\n")
    reads = []
    real_open = builtins.open

    def count_open(path, *args, **kwargs):
        reads.append(Path(str(path)))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", count_open)
    _validate(form, root, ["Vdc"], [])
    assert child not in reads
    assert reads.count(root) == 1
