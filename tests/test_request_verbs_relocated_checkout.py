"""Request-anchored verbs under a relocated checkout (issue #9510).

`klt synthesize`/`op-sanity`/`size`/`place-and-route`/`sta`/`em`/
`functional-verification` anchored every `{path, scope}` field on the
nearest `.git` above the *request*, and `klt lef-abstract` on the layout's
own directory (it passed no root at all) -- the #9454 defect, for the verbs
that fix and #9457 did not list. For a sandbox copy staged at
`<repo>/loom-nt/<id>/<run>/baseline/` -- no `.git` of its own, beneath a
repository that excludes it -- that is the unrelated repository, so a field
carried the sandbox prefix under `scope: "repo"` and named nothing in the
checkout the report is committed into. Each verb now makes one root choice,
`env_provenance_repo.checkout_roots`: git decides each *input* path (#9460),
and an *output* follows the anchor, so an ignored `.klt/` artifacts
directory keeps its handle in an ordinary checkout.

Real repositories throughout (the enclosing one has a commit, so it has an
index); every engine is the suite's own stub, each of which hands a `git`
probe to the real runner -- except `klt op-sanity`, run on real ngspice.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools import env_provenance, env_provenance_repo, op_sanity
from klayout_tools.em import run_em
from klayout_tools.functional_verification import run_functional_verification
from klayout_tools.lef_abstract import run_lef_abstract
from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.place_and_route_portable import portable_response
from klayout_tools.post_route_sta import run_sta
from klayout_tools.synthesize import run_synthesize
from klayout_tools.synthesize_script import _script_path_text
from test_em import _request as _em_request
from test_em import _stub as _geode_stub
from test_functional_verification import (
    _RESULTS_XML_WITH_SKIP,
    _setup_inputs,
    _stub_runner,
)
from test_functional_verification import (
    _base_request as _fv_request,
)
from test_functional_verification import _FakeRunner as _FvRunner
from test_functional_verification import (
    _write_request as _fv_write_request,
)
from test_lef_abstract import (
    _basic_descriptor,
    _basic_layout,
    _make_pdk_install,
    _write_layout,
    _write_socket,
)
from test_op_sanity import _SKIP_NO_SKY130
from test_place_and_route import _setup_success_env as _pnr_setup
from test_place_and_route import _stub_openroad_success as _pnr_stub
from test_post_route_sta import _setup_success_env as _sta_setup
from test_post_route_sta import _stub_openroad_success as _sta_stub
from test_sim_relocated_checkout import _relocated, _repo
from test_synthesize import (
    _GCD_RTL,
    _MACRO_MODULE_STATS,
    _macro_success_env,
    _main_script_path,
    _stub_yosys_success,
)
from test_synthesize import (
    _base_request as _synth_request,
)
from test_synthesize import _make_pdk_install as _synth_pdk_install
from test_synthesize import (
    _write_request as _synth_write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_EXTERNAL = {"path": None, "scope": "external"}

#: The sandbox prefix the issue reports, beneath the unrelated repository.
_PREFIX = "loom-nt/h/run/baseline/"

#: One verb run: its input fields and its output fields, each as the
#: `{path, scope}` envelope the report carries beside the file it names,
#: relative to the run's directory.
Fields = dict[str, tuple[dict, str]]
Verb = Callable[[pytest.MonkeyPatch, Path], tuple[Fields, Fields]]


def _field(envelope: dict) -> dict:
    """The `{path, scope}` pair alone (an envelope may carry a `sha256`)."""
    return {key: envelope[key] for key in ("path", "scope")}


def _lef_abstract(monkeypatch, directory: Path) -> tuple[Fields, Fields]:
    _isolate_pdk(monkeypatch, directory)
    _make_pdk_install(directory / "install", "sky130A")
    monkeypatch.setenv("PDK_ROOT", str(directory / "install"))
    layout = _write_layout(_basic_layout(), directory / "block.gds")
    socket = _write_socket(_basic_descriptor(), directory / "socket.json")
    report = run_lef_abstract(
        layout,
        socket,
        macro_name="analog_block",
        cell_library="sky130_fd_sc_hd",
        output_path=str(directory / "out.lef"),
    )
    return {"file": (_field(report["file"]), "block.gds")}, {}


def _synthesize(monkeypatch, directory: Path) -> tuple[Fields, Fields]:
    request = _macro_success_env(
        directory, monkeypatch, macros=[{"lef": "sram_8x8.lef"}]
    )
    _stub_yosys_success(monkeypatch, module_stats=_MACRO_MODULE_STATS)
    report = run_synthesize(request)
    run_dir = Path(_main_script_path(request)).parent.relative_to(directory)
    macro = report["macros"][0]
    outputs = {
        "netlist_path": (report["netlist_path"], "gcd_synth.v"),
        "script_path": (report["script_path"], "synth_gcd.ys"),
        "macros[0].blackbox_path": (
            macro["blackbox_path"],
            "sram_8x8_blackbox.v",
        ),
    }
    inputs = {"macros[0].lef": (_field(macro["lef"]), "sram_8x8.lef")}
    return inputs, {
        label: (_field(field), (run_dir / name).as_posix())
        for label, (field, name) in outputs.items()
    }


def _sta(monkeypatch, directory: Path) -> tuple[Fields, Fields]:
    request = _sta_setup(directory, monkeypatch)
    _sta_stub(monkeypatch)
    report = run_sta(request)
    script = report["engine_log"]["script_path"]
    return (
        {"def_path": (report["def_path"], "top.def")},
        {"engine_log.script_path": (_field(script), script["path"])},
    )


def _place_and_route(monkeypatch, directory: Path) -> tuple[Fields, Fields]:
    request = _pnr_setup(directory, monkeypatch, target_stage="floorplan")
    _pnr_stub(monkeypatch, stages=("floorplan",))
    report = run_place_and_route(request)
    script = report["engine_logs"][0]["script_path"]
    return (
        {"netlist": (report["netlist"], "gcd_synth.v")},
        {"engine_logs[0].script_path": (_field(script), script["path"])},
    )


def _em(monkeypatch, directory: Path) -> tuple[Fields, Fields]:
    request = _em_request(directory, _geode_stub(directory))
    artifacts = run_em(request)["artifacts"]
    names = {"mesh": "m.msh", "spec": "out/spec.json", "report": "out/report.json"}
    return {}, {f"artifacts.{k}": (_field(artifacts[k]), n) for k, n in names.items()}


def _functional_verification(monkeypatch, directory: Path) -> tuple[Fields, Fields]:
    _setup_inputs(directory)
    request = _fv_write_request(directory / "request.json", _fv_request())
    _stub_runner(monkeypatch, _FvRunner(_RESULTS_XML_WITH_SKIP))
    environment = run_functional_verification(request)["environment"]
    out = ".klt/functional-verification/"
    return (
        {"sources[0]": (_field(environment["sources"][0]), "gcd.v")},
        {
            "results_xml": (
                _field(environment["results_xml"]),
                f"{out}results_icarus.xml",
            ),
            "build_log": (_field(environment["build_log"]), f"{out}build_icarus.log"),
        },
    )


_VERBS: tuple[Verb, ...] = (
    _lef_abstract,
    _synthesize,
    _sta,
    _place_and_route,
    _em,
    _functional_verification,
)
_IDS = [verb.__name__.lstrip("_") for verb in _VERBS]


def _run(verb: Verb, monkeypatch, directory: Path) -> dict[str, tuple[dict, str]]:
    inputs, outputs = verb(monkeypatch, directory)
    return {**inputs, **outputs}


# --------------------------------------------------------------------------- #
# the primitive
# --------------------------------------------------------------------------- #


def test_relocated_request_anchors_on_the_enclosing_repo(tmp_path):
    """The measured mechanism behind #9510, pinned at the primitive: the
    nearest `.git` above the request -- the root every request-anchored verb
    chose -- is the unrelated repository, and a path rebased on it keeps the
    sandbox prefix under `scope: "repo"`."""
    repo, baseline = _relocated(tmp_path)
    request = baseline / "request.json"
    request.write_text("{}")

    root = env_provenance.find_repo_root(request.parent)

    assert root == str(repo.resolve())
    assert env_provenance.repo_relative_path(request, repo_root=root) == {
        "path": _PREFIX + "request.json",
        "scope": "repo",
    }


def test_relocated_layout_anchors_on_its_own_directory(tmp_path):
    """`klt lef-abstract` passed no root, so the normalizer derived the same
    answer from the layout's own directory: the same prefix, unprompted."""
    _repo_, baseline = _relocated(tmp_path)
    layout = baseline / "block.gds"
    layout.write_bytes(b"")

    assert env_provenance.repo_relative_path(layout) == {
        "path": _PREFIX + "block.gds",
        "scope": "repo",
    }


def test_checkout_roots_are_two_views_of_one_checkout(tmp_path):
    """Every request-anchored verb's one root choice: the inputs' root is the
    checkout (git's verdict per path), the outputs' follows the anchor."""
    _repo_, baseline = _relocated(tmp_path)

    inputs, outputs = env_provenance_repo.checkout_roots(baseline)

    assert inputs == str(_repo_.resolve()) and inputs.anchor_excluded()
    assert outputs is env_provenance_repo.NO_REPO_ROOT
    plain = _repo(tmp_path / "plain")
    assert env_provenance_repo.checkout_roots(plain) == (
        str(plain.resolve()),
        str(plain.resolve()),
    )
    loose = tmp_path / "loose"
    loose.mkdir()
    assert env_provenance_repo.checkout_roots(loose) == (None, None)


def test_input_envelope_anchors_on_the_file_s_own_directory(tmp_path):
    """`klt lef-abstract`'s one call: the layout's own checkout decides, and
    `None` stays `absent` (the layout-free mode)."""
    repo, baseline = _relocated(tmp_path)
    layout = baseline / "block.gds"
    layout.write_bytes(b"")

    assert env_provenance_repo.input_envelope(layout) == _EXTERNAL
    assert env_provenance_repo.input_envelope(None) == {"path": None, "scope": "absent"}
    (repo / "top.gds").write_bytes(b"")
    assert env_provenance_repo.input_envelope(repo / "top.gds") == {
        "path": "top.gds",
        "scope": "repo",
    }


# --------------------------------------------------------------------------- #
# the verbs
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("verb", _VERBS, ids=_IDS)
def test_fields_are_external_from_a_relocated_checkout(tmp_path, monkeypatch, verb):
    """The issue's reproduction, one run per verb. Before the fix each field
    read `{"path": "loom-nt/h/run/baseline/<file>", "scope": "repo"}` -- a
    path that names nothing in the checkout the report is committed into.
    Inputs are git's verdict, outputs follow the excluded anchor."""
    _repo_, baseline = _relocated(tmp_path)

    fields = _run(verb, monkeypatch, baseline)

    assert fields
    for label, (field, _name) in fields.items():
        assert field == _EXTERNAL, label


@pytest.mark.parametrize("verb", _VERBS, ids=_IDS)
def test_fields_are_unchanged_in_a_plain_checkout(tmp_path, monkeypatch, verb):
    """The guard must not fire on an ordinary checkout: an untracked,
    un-ignored request (a design just written) keeps today's fields byte for
    byte -- spelled out as the previous root choice's own answer."""
    repo = _repo(tmp_path / "repo")

    fields = _run(verb, monkeypatch, repo)

    previous = env_provenance.find_repo_root(repo)
    assert previous is not None
    for label, (field, name) in fields.items():
        assert field == env_provenance.repo_relative_path(
            repo / name, repo_root=previous
        ), label
        assert field["scope"] == "repo" and not field["path"].startswith("loom-nt/")


@pytest.mark.parametrize("verb", _VERBS, ids=_IDS)
def test_ignored_artifacts_directory_keeps_its_handle(tmp_path, monkeypatch, verb):
    """`.klt/` -- where every run's outputs land by default -- is ignored by
    convention. An output is judged by the anchor, not by its own ignore
    status (#9460), so it keeps `scope: "repo"` here; so does an un-ignored
    input beside the request."""
    repo = _repo(tmp_path / "repo", gitignore=".klt/\n")

    fields = _run(verb, monkeypatch, repo)

    for label, (field, _name) in fields.items():
        assert field["scope"] == "repo", label


def test_ignored_input_in_an_ordinary_checkout_is_external(tmp_path, monkeypatch):
    """The one change of heart in an ordinary checkout, the one #9460 made
    for `klt sim`: an input the repository excludes is not content it
    vouches for, while the same run's outputs keep the root."""
    repo = _repo(tmp_path / "repo", gitignore="*.lef\n.klt/\n")

    inputs, outputs = _synthesize(monkeypatch, repo)

    assert inputs["macros[0].lef"][0] == _EXTERNAL
    for label, (field, _name) in outputs.items():
        assert field["scope"] == "repo", label


def test_plain_root_strips_the_verdict_so_a_script_never_changes(tmp_path, monkeypatch):
    """The retained `.ys` is a different mechanism from the `{path, scope}`
    fields: it relativises paths by arithmetic and must keep doing so
    whatever git says. An RTL source under an ignored `build/` is spelled
    `build/gcd.v` in the script, exactly as before, and still runs with the
    repository as its cwd -- while the same path as an input field is
    `external`."""
    repo = _repo(tmp_path / "repo", gitignore="build/\n.klt/\n")
    root = env_provenance.find_checkout_root(repo)
    source = repo / "build" / "gcd.v"
    source.parent.mkdir()
    assert env_provenance.repo_relative_path(source, repo_root=root) == _EXTERNAL

    assert type(env_provenance_repo.plain_root(root)) is str
    assert env_provenance_repo.plain_root(root) == str(repo.resolve())
    assert env_provenance_repo.plain_root(None) is None
    assert env_provenance_repo.plain_root("/plain") == "/plain"
    assert _script_path_text(str(source), repo_root=root) == "build/gcd.v"

    _isolate_pdk(monkeypatch, repo)
    _synth_pdk_install(repo / "install", "sky130A")
    monkeypatch.setenv("PDK_ROOT", str(repo / "install"))
    source.write_text(_GCD_RTL)
    request = _synth_write_request(
        repo / "request.json", _synth_request(sources=["build/gcd.v"])
    )
    _stub_yosys_success(monkeypatch)

    report = run_synthesize(request)

    script = (repo / report["script_path"]["path"]).read_text()
    assert "build/gcd.v" in script
    assert str(repo) not in script
    assert report["script_path"]["scope"] == "repo"


def test_sta_ignored_input_in_an_ordinary_checkout_is_external(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo", gitignore="top.def\n")

    inputs, outputs = _sta(monkeypatch, repo)

    assert inputs["def_path"][0] == _EXTERNAL
    assert outputs["engine_log.script_path"][0]["scope"] == "repo"


# --------------------------------------------------------------------------- #
# `klt place-and-route --portable-paths`: the by-value walk
# --------------------------------------------------------------------------- #


def test_portable_output_is_external_from_a_relocated_checkout(tmp_path, monkeypatch):
    """The opt-in rewrite replaces absolute host-path strings by value; it
    used the nearest `.git` too, so a relocated run's artifact carried the
    sandbox prefix under `scope: "repo"` like every envelope."""
    _repo_, baseline = _relocated(tmp_path)
    request = _pnr_setup(
        baseline, monkeypatch, target_stage="place", portable_paths=True
    )
    _pnr_stub(monkeypatch, stages=("floorplan", "place"))

    report = run_place_and_route(request)

    assert report["unrouted_def_path"] == _EXTERNAL


def test_portable_walk_asks_git_per_value_and_keeps_outputs(tmp_path):
    """With the artifacts directory named, the request's checkout is the
    repository: an ignored *input* is `external`, a tracked one keeps its
    path, and an output is judged by the anchor, so the ignored `.klt/`
    keeps its handle -- in a bare path and inside a message alike."""
    repo = _repo(tmp_path / "repo", gitignore=".klt/\nbuild/\n")
    (repo / "design").mkdir()
    (repo / "design" / "top.v").write_text("module top; endmodule\n")
    artifacts = repo / ".klt" / "place-and-route"
    top = repo / "design" / "top.v"
    response = {
        "def_path": str(artifacts / "gcd.def"),
        "netlist": str(repo / "build" / "top.v"),
        "tracked": str(top),
        "reason": f"reading {artifacts}/gcd.def after {top}",
    }

    walked = portable_response(
        response, request_dir=str(repo), output_dir=str(artifacts)
    )

    assert walked["def_path"] == {
        "path": ".klt/place-and-route/gcd.def",
        "scope": "repo",
    }
    assert walked["netlist"] == _EXTERNAL
    assert walked["tracked"] == {"path": "design/top.v", "scope": "repo"}
    assert walked["reason"] == "reading .klt/place-and-route/gcd.def after design/top.v"


def test_portable_walk_without_an_artifacts_directory_is_unchanged(tmp_path):
    """A caller that names no artifacts directory keeps the nearest-`.git`
    root: the walker's own default, which every verb has now left (`klt
    lvs`/`klt drc` name theirs since #9514), pinned so it does not move."""
    repo = _repo(tmp_path / "repo", gitignore=".klt/\nbuild/\n")

    walked = portable_response(
        {"netlist": str(repo / "build" / "top.v")}, request_dir=str(repo)
    )

    assert walked["netlist"] == {"path": "build/top.v", "scope": "repo"}


# --------------------------------------------------------------------------- #
# `klt op-sanity`: one real ngspice corner (the engine is not stubbed)
# --------------------------------------------------------------------------- #

_EXAMPLES = Path(__file__).parent.parent / "examples" / "design-pipeline"


def _stage_op_sanity(directory: Path) -> Path:
    for name in ("sim-op.request.json", "ota_5t.spice"):
        shutil.copyfile(_EXAMPLES / name, directory / name)
    return directory / "sim-op.request.json"


@_SKIP_NO_SKY130
def test_op_sanity_netlist_is_external_from_a_relocated_checkout(tmp_path):
    _repo_, baseline = _relocated(tmp_path)
    request = _stage_op_sanity(baseline)

    report = op_sanity.run_op_sanity(str(request), corner="tt/1.620V/-40C")

    assert report["netlist"] == _EXTERNAL


@_SKIP_NO_SKY130
def test_op_sanity_netlist_is_unchanged_in_a_plain_checkout(tmp_path):
    repo = _repo(tmp_path / "repo")
    request = _stage_op_sanity(repo)

    report = op_sanity.run_op_sanity(str(request), corner="tt/1.620V/-40C")

    assert report["netlist"] == {"path": "ota_5t.spice", "scope": "repo"}
