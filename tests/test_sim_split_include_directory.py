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
    # Deferred library cards only fall back to the library's own directory.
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


def _write_dotdot(root, target, *, carrier="b b/n.cir"):
    """``target`` leaves the split ``b b`` through ``..`` to read ``a/x.cir``."""
    _write(root, carrier, f'.include "{target}"\n.include params.cir\n')
    _write(root, "a/x.cir", "* x\n")
    _write(root, "a/params.cir", ".param res=3000\n")
    return _write(root, "b b/params.cir", ".param res=1000\n")


def _picks(body, tmp_path, request=None):
    """The last file of the staged closure."""
    job = sim_staging.stage_sim_job(
        request or {},
        str(body),
        request_dir=str(tmp_path),
        netlist_staged_name="netlist.cir",
        backend="batch",
    )
    return job.files[-1].source_path


@pytest.mark.parametrize("backend", ["batch", "remote"])
@pytest.mark.parametrize("absolute", [False, True])
def test_dotdot_out_of_a_split_directory_adds_no_directory(tmp_path, backend, absolute):
    target = f"{tmp_path}/b b/../a/x.cir" if absolute else "../a/x.cir"
    expected = _write_dotdot(tmp_path, target)
    body = _write(tmp_path, "body.cir", '.include "b b/n.cir"\n' + _CIRCUIT)
    assert _job(body, backend).netlist.includes[-1].source_path == str(expected)
    # The local resume key hashes the file the local run loads.
    digest = hashlib.sha256(expected.read_bytes()).hexdigest()
    key = sim_checkpoint.netlist_closure_key({}, str(body), local=True)
    assert key[-1] == {"sha256": digest}


@pytest.mark.parametrize(
    "target,params,expected",
    [
        # `b b/../a` contributes `b` alone: never `a`, although x.cir is there.
        ("b b/../a/x.cir", ["a", "c"], "c"),
        ("b b/../a/x.cir", ["a", "b", "c"], "b"),
        # The word `RD/../a` names nothing, because there is no `RD`.
        ("R'D/../a/x.cir", ["a", "c"], "c"),
        # A split name after `..` keeps its first word.
        ("a/../b b/x.cir", ["b", "b b", "c"], "b"),
        # Without a split name `..` changes nothing.
        ("a/../a/x.cir", ["a", "c"], "a"),
    ],
)
def test_dotdot_spellings_search_the_words_as_written(
    tmp_path, target, params, expected
):
    body = _write(
        tmp_path,
        "body.cir",
        f'.include "{target}"\n.include c/bias.cir\n.include params.cir\n',
    )
    for name in ("a/x.cir", "b b/x.cir", "R'D/keep", "c/bias.cir"):
        _write(tmp_path, name, "* text\n")
    for directory in params:
        _write(tmp_path, f"{directory}/params.cir", f"* {directory}\n")
    assert _picks(body, tmp_path) == str(tmp_path / expected / "params.cir")
    copy = tmp_path / "copy"
    copy.mkdir()
    top = absolutize_closure(str(body), body.read_text(), str(copy), top_name="g")
    assert f"{tmp_path / expected / 'params.cir'}" in open(top).read().split("\n")[2]


def test_dotdot_in_the_netlist_path_itself_is_split_as_written(tmp_path):
    """``R&D/../net`` contributes ``R``; the carrier fallback still finds net/."""
    _write(tmp_path, "R&D/keep", "")
    body = _write(tmp_path, "net/body.cir", ".include c/x.cir\n.include params.cir\n")
    _write(tmp_path, "net/c/x.cir", "* x\n")
    own = _write(tmp_path, "net/params.cir", "* own\n")
    split = _write(tmp_path, "R/params.cir", "* first word\n")
    spelled = f"{tmp_path}/R&D/../net/body.cir"
    assert _picks(spelled, tmp_path) == str(split)
    assert _picks(body, tmp_path) == str(own)


def test_a_word_that_leaves_the_working_directory_is_refused(tmp_path):
    body = _write(
        tmp_path, "body.cir", '.include "b ../common.cir"\n.include params.cir\n'
    )
    _write(tmp_path, "b ../common.cir", "* common\n")
    _write(tmp_path, "b ../params.cir", "* params\n")
    with pytest.raises(SimError, match=r"body.cir' line 2:.*sourcepath.*b \.\."):
        _job(body, "batch")


_LIBRARY = (
    ".lib tt\n.include sub/common.cir\n.include c/bias.cir\n"
    ".include params.cir\n.endl tt\n"
)


def _write_symlinked_library(root, right):
    """``lib/m.lib`` links to ``shared/m.lib`` and repeats ``a/common.cir``."""
    common = _write(root, "a/common.cir", "* common\n")
    _write(root, "shared/m.lib", _LIBRARY)
    for directory in ("lib/sub", "shared/sub"):
        (root / directory).mkdir(parents=True)
        (root / directory / "common.cir").symlink_to(common)
    (root / "lib/m.lib").symlink_to(root / "shared/m.lib")
    _write(root, "c/bias.cir", "* bias\n")
    _write(root, "lib/sub/params.cir", ".param res=2000\n")
    return _write(root, f"{right}/params.cir", ".param res=1000\n")


_CARDS = ".include a/common.cir\n.lib lib/m.lib tt\n"


@pytest.mark.parametrize("right", ["c", "shared/sub", "shared"])
def test_symlinked_library_searches_from_its_real_file(tmp_path, right):
    expected = _write_symlinked_library(tmp_path, right)
    body = _write(tmp_path, "body.cir", _CARDS + _CIRCUIT)
    for backend in ("batch", "remote"):
        assert _job(body, backend).netlist.includes[-1].source_path == str(expected)

    # The same cards inside a declared library, staged as model inputs.
    _write(tmp_path, "top.lib", f".lib tt\n{_CARDS}.endl tt\n")
    bare = _write(tmp_path, "bare.cir", _CIRCUIT)
    request = {
        "options": {"stage_model_inputs": True},
        "models": {"lib": "top.lib"},
    }
    assert _picks(bare, tmp_path, request) == str(expected)


def test_declared_models_search_from_the_path_ngspice_opens(tmp_path):
    """The corner deck reads ``models.lib`` with ``.lib`` and
    ``models.param_file`` with ``.include``."""
    _write(tmp_path, "shared/m.lib", ".lib tt\n.include corner.inc\n.endl tt\n")
    _write(tmp_path, "shared/p.inc", ".include corner.inc\n")
    for directory in ("shared", "lib"):
        _write(tmp_path, f"{directory}/corner.inc", f"* {directory}\n")
    for name in ("m.lib", "p.inc"):
        (tmp_path / "lib" / name).symlink_to(tmp_path / "shared" / name)
    body = _write(tmp_path, "body.cir", _CIRCUIT)
    for key, name, expected in [
        ("lib", "m.lib", "shared"),
        ("param_file", "p.inc", "lib"),
    ]:
        request = {
            "options": {"stage_model_inputs": True},
            "models": {key: f"lib/{name}"},
        }
        assert _picks(body, tmp_path, request) == str(
            tmp_path / expected / "corner.inc"
        )


@requires_ngspice(min_major=47)
@pytest.mark.parametrize("layout", ["dotdot", "c", "shared/sub", "shared"])
def test_staged_and_relocated_runs_match_the_original(tmp_path, layout):
    source = tmp_path / "src"
    if layout == "dotdot":
        _write_dotdot(source, "../a/x.cir")
        body = _write(source, "body.cir", '.include "b b/n.cir"\n' + _CIRCUIT)
    else:
        _write_symlinked_library(source, layout)
        body = _write(source, "body.cir", _CARDS + _CIRCUIT)
    job = tmp_path / "job"
    copy = tmp_path / "copy"
    job.mkdir()
    copy.mkdir()
    _materialize(_job(body, "batch").files, job)
    decks = {
        "original": str(body),
        "staged": str(job / "netlist.cir"),
        "relocated": absolutize_closure(
            str(body), body.read_text(), str(copy), top_name="g.cir"
        ),
    }
    for name, deck in decks.items():
        assert _op_current(deck, tmp_path / f"run-{name}", 1) == pytest.approx(-0.001)


def _write_nested_library(root, copies):
    """``q q/top.lib`` includes ``p p/n.cir``, which holds ``.lib m.lib tt``."""
    _write(root, "q q/top.lib", '.lib tt\n.include "../p p/n.cir"\n.endl tt\n')
    _write(root, "p p/n.cir", ".lib m.lib tt\n")
    for directory, value in copies:
        _write(root, f"{directory}/m.lib", f".lib tt\n.param res={value}\n.endl tt\n")
    return _write(root, "body.cir", '.lib "q q/top.lib" tt\n' + _CIRCUIT)


_BOTH = [("q q", 2000), ("p p", 1000)]


@pytest.mark.parametrize("copies", [_BOTH, _BOTH[:1]])
def test_library_card_falls_back_to_the_library_being_expanded(tmp_path, copies):
    body = _write_nested_library(tmp_path, copies)
    expected = str(tmp_path / "q q/m.lib")
    assert _picks(body, tmp_path) == expected
    request = {
        "options": {"stage_model_inputs": True},
        "models": {"lib": "q q/top.lib"},
    }
    bare = _write(tmp_path, "bare.cir", _CIRCUIT)
    assert _picks(bare, tmp_path, request) == expected


def test_library_card_ngspice_cannot_find_is_refused(tmp_path):
    # Only the included file's directory holds m.lib, which ngspice never tries.
    body = _write_nested_library(tmp_path, _BOTH[1:])
    with pytest.raises(SimError, match=r"n.cir' line 1: library 'm.lib' does not"):
        _job(body, "batch")
    # In the netlist's own includes the card has no fallback at all.
    body.write_text('.include "p p/n.cir"\n' + _CIRCUIT)
    match = r"n.cir' line 1: ngspice does not find `.lib` file '.*p p/m.lib'"
    with pytest.raises(SimError, match=match):
        _job(body, "batch")


@requires_ngspice(min_major=47)
def test_nested_library_card_matches_ngspice(tmp_path):
    body = _write_nested_library(tmp_path / "src", _BOTH)
    job = tmp_path / "job"
    job.mkdir()
    _materialize(_job(body, "remote").files, job)
    for name, deck in {"original": body, "staged": job / "netlist.cir"}.items():
        assert _op_current(str(deck), tmp_path / name, 1) == pytest.approx(-0.0005)


@requires_ngspice(min_major=47)
def test_split_directory_with_symlink_followed_by_parent(tmp_path):
    """Traversing the link selects the physical parent. Its spelling still
    contributes the split prefix to ngspice's subsequent search."""
    (tmp_path / "physical" / "child").mkdir(parents=True)
    (tmp_path / "link dir").symlink_to(tmp_path / "physical" / "child")
    _write(tmp_path, "physical/part.cir", ".include params.cir\n")
    _write(tmp_path, "part.cir", ".param res=4000\n")
    _write(tmp_path, "link/params.cir", ".param res=1000\n")
    _write(tmp_path, "physical/params.cir", ".param res=2000\n")
    body = _write(tmp_path, "body.cir", '.include "link dir/../part.cir"\n' + _CIRCUIT)
    root = tmp_path / "job"
    root.mkdir()
    _materialize(_job(body, "batch").files, root)
    for name, path in (("original", body), ("staged", root / "netlist.cir")):
        assert _op_current(str(path), tmp_path / name, 1) == pytest.approx(-0.001)
