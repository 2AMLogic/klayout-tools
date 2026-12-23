"""ngspice's sourcepath words and the two unsplit include fallbacks (#10634)."""

import hashlib

import pytest

from helpers.sim_include_search_fixtures import _materialize, _op_current, _write
from helpers.tool_probes import requires_ngspice
from klayout_tools import sim_checkpoint, sim_staging
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_netlist_includes import absolutize_closure

_CIRCUIT = "Vd d 0 1\nR1 d 0 {res}\n"


def _job(body, backend):
    return sim_staging.stage_sim_job(
        {},
        str(body),
        request_dir=str(body.parent),
        netlist_staged_name="netlist.cir",
        backend=backend,
    )


@pytest.mark.parametrize("backend", ["batch", "remote"])
@pytest.mark.parametrize("directory", ["b b", "b;b", "b,b"])
@pytest.mark.parametrize("alias", [False, True])
def test_searches_words_of_each_include_spelling(tmp_path, backend, directory, alias):
    common = _write(tmp_path, "a/common.cir", "* common\n")
    spelling = tmp_path / directory / "common.cir"
    spelling.parent.mkdir()
    spelling.symlink_to(common)
    first = ".include a/common.cir\n" if alias else ""
    body = _write(
        tmp_path,
        "body.cir",
        first + f'.include "{directory}/common.cir"\n'
        ".include c/bias.cir\n.include params.cir\n" + _CIRCUIT,
    )
    _write(tmp_path, "c/bias.cir", "* bias\n")
    _write(tmp_path, f"{directory}/params.cir", ".param res=1000\n")
    for dirname, value in [("c", 2000), ("b", 3000)]:
        expected = _write(tmp_path, f"{dirname}/params.cir", f".param res={value}\n")
        assert _job(body, backend).netlist.includes[-1].source_path == str(expected)

    (tmp_path / "b/params.cir").unlink()
    (tmp_path / "c/params.cir").unlink()
    with pytest.raises(
        SimError, match=rf"body\.cir' line {4 if alias else 3}.*params.cir"
    ):
        _job(body, backend)


@pytest.mark.parametrize(
    "root,nested", [("ordinary", False), ("b b", False), ("R&D", True)]
)
def test_working_layouts_keep_staged_files_and_closure_keys(tmp_path, root, nested):
    common = _write(
        tmp_path,
        f"{root}/a/common.cir" if nested else f"{root}/common.cir",
        ".include params.cir\n" if nested else "* common\n",
    )
    params = _write(common.parent, "params.cir", ".param res=1000\n")
    body = _write(
        tmp_path / root if nested else tmp_path,
        "body.cir",
        '.include "a/common.cir"\n'
        if nested
        else f'.include "{root}/common.cir"\n.include params.cir\n',
    )
    expected = [
        {"sha256": hashlib.sha256(p.read_bytes()).hexdigest()} for p in (common, params)
    ]
    for local in (True, False):
        assert (
            sim_checkpoint.netlist_closure_key({}, str(body), local=local) == expected
        )
    job = _job(body, "batch")
    assert [(f.staged_name, f.source_path) for f in job.netlist.includes] == [
        ("common.cir", str(common)),
        ("params.cir", str(params)),
    ]
    assert job.netlist.netlist.content == (
        '.include "common.cir"\n'
        if nested
        else '.include "common.cir"\n.include "params.cir"\n'
    )


@requires_ngspice(min_major=47)
@pytest.mark.parametrize("backend", ["batch", "remote"])
@pytest.mark.parametrize(
    "directory,current",
    [("bb", -0.001), ("b b", -0.0005), ("b;b", -0.0005), ("b,b", -0.0005)],
)
def test_staged_operating_point_matches_ngspice(tmp_path, backend, directory, current):
    body = _write(
        tmp_path,
        "body.cir",
        f'.include "{directory}/common.cir"\n'
        ".include c/bias.cir\n.include params.cir\n" + _CIRCUIT,
    )
    _write(tmp_path, f"{directory}/common.cir", "* common\n")
    _write(tmp_path, f"{directory}/params.cir", ".param res=1000\n")
    _write(tmp_path, "c/bias.cir", "* bias\n")
    _write(tmp_path, "c/params.cir", ".param res=2000\n")
    job = tmp_path / "job"
    job.mkdir()
    _materialize(_job(body, backend).files, job)
    assert _op_current(str(body), tmp_path / "local", 1) == pytest.approx(current)
    assert _op_current(
        str(job / "netlist.cir"), tmp_path / "staged", 1
    ) == pytest.approx(current)


@pytest.mark.parametrize("backend", ["batch", "remote"])
@pytest.mark.parametrize(
    "dirname", ["R&D", "R,D", "R'D", "R{D", r"R\D", "R<D", "R>D", "R\tD"]
)
def test_split_parent_uses_whole_carrier_after_searchpath(tmp_path, backend, dirname):
    root = tmp_path / dirname
    body = _write(root, "body.cir", ".include a/x.cir\n")
    _write(root, "a/x.cir", ".include inner.cir\n")
    _write(root, "inner.cir", "* shadow\n")
    carrier = _write(root, "a/inner.cir", "* carrier\n")
    assert _job(body, backend).netlist.includes[-1].source_path == str(carrier)
    carrier.unlink()
    with pytest.raises(SimError, match=r"a/x.cir' line 1.*inner.cir") as exc:
        _job(body, backend)
    assert str(root) in str(exc.value)


def test_recent_directory_is_updated_on_return_and_only_used_for_includes(tmp_path):
    common = _write(tmp_path, "b b/common.cir", '.include "c c/child.cir"\n')
    _write(tmp_path, "c c/child.cir", "* child\n")
    for directory in ("b b", "c c"):
        _write(tmp_path, f"{directory}/params.cir", f"* {directory}\n")
    body = _write(
        tmp_path, "body.cir", '.include "b b/common.cir"\n.include params.cir\n'
    )
    assert _job(body, "remote").netlist.includes[1].source_path == str(
        common.parent / "params.cir"
    )
    # Deferred library cards only have the carrier fallback.
    body.write_text(".lib outer.lib tt\n")
    _write(
        tmp_path,
        "outer.lib",
        '.lib tt\n.include "b b/common.cir"\n.lib params.cir tt\n.endl\n',
    )
    with pytest.raises(SimError, match=r"outer.lib' line 3.*library 'params.cir'"):
        _job(body, "remote")


def test_unsupported_sourcepath_reports_the_directory_and_card(tmp_path):
    body = _write(
        tmp_path, "body.cir", '.include "b{x,y}/common.cir"\n.include params.cir\n'
    )
    _write(tmp_path, "b{x,y}/common.cir", "* common\n")
    _write(tmp_path, "b{x,y}/params.cir", "* params\n")
    with pytest.raises(SimError, match=r"body.cir' line 2:.*sourcepath.*b\{x,y\}"):
        _job(body, "batch")


@requires_ngspice(min_major=47)
@pytest.mark.parametrize("directory", ["b b", "b;b", "b,b"])
def test_relocated_recent_include_matches_engine(tmp_path, directory):
    body = _write(
        tmp_path,
        "body.cir",
        f'.include "{directory}/common.cir"\n.include params.cir\n' + _CIRCUIT,
    )
    _write(tmp_path, f"{directory}/common.cir", "* common\n")
    _write(tmp_path, f"{directory}/params.cir", ".param res=1000\n")
    dest = tmp_path / "copy"
    dest.mkdir()
    copied = absolutize_closure(
        str(body), body.read_text(), str(dest), top_name="copy.cir"
    )
    assert _op_current(str(body), tmp_path / "local", 1) == pytest.approx(-0.001)
    assert _op_current(copied, tmp_path / "relocated", 1) == pytest.approx(-0.001)


def test_model_inputs_after_captured_netlist_keep_the_recent_include(tmp_path):
    body = _write(tmp_path, "body.cir", ".lib outer.lib tt\n")
    _write(tmp_path, "outer.lib", '.lib tt\n.include "b b/common.cir"\n.endl tt\n')
    _write(tmp_path, "b b/common.cir", "* common\n")
    params = _write(tmp_path, "b b/params.cir", ".param res=1000\n")
    _write(tmp_path, "models/lib.cir", ".include params.cir\n")
    captured = sim_staging.stage_netlist(
        str(body), netlist_staged_name="netlist.cir", capture_bytes=True
    )
    request = {
        "options": {"stage_model_inputs": True},
        "models": {"lib": "models/lib.cir"},
    }
    for snapshot in (None, captured):
        job = sim_staging.stage_sim_job(
            request,
            str(body),
            request_dir=str(tmp_path),
            netlist_staged_name="netlist.cir",
            captured_netlist=snapshot,
            backend="batch",
        )
        assert job.files[-1].source_path == str(params)


@pytest.mark.parametrize("backend", ["batch", "remote"])
def test_repeated_carrier_cannot_share_one_rewrite_between_split_directories(
    tmp_path, backend
):
    body = _write(
        tmp_path, "body.cir", '.include "a a/common.cir"\n.include "b b/common.cir"\n'
    )
    common = _write(tmp_path, "a a/common.cir", ".include params.cir\n")
    _write(tmp_path, "a a/params.cir", ".param res=1000\n")
    _write(tmp_path, "b b/params.cir", ".param res=2000\n")
    (tmp_path / "b b/common.cir").symlink_to(common)
    with pytest.raises(
        SimError, match=r"body.cir' line 2: repeated include .*b b/common.cir"
    ):
        _job(body, backend)
