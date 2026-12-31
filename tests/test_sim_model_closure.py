"""Pre-dispatch library closure on the host running a corner-mode sweep."""

import hashlib
import json
import shutil

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from klayout_tools import sim
from test_sim import _write_body, _write_request

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(directory, *, models, process, backend="local", options=None):
    path = _write_request(
        directory,
        {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "1n 1u"},
            "corners": {"process": process},
            "models": models,
            "options": {"threads_per_worker": 1, **(options or {})},
        },
    )
    return sim.run_sim(str(path), backend=backend, artifacts_dir=str(directory / "out"))


def _entry(library, name, section, files):
    return {"library": library, "name": name, "section": section, "files": files}


@pytest.mark.parametrize("backend", ["local", "local-parallel"])
def test_selected_library_reads_and_raw_hashes_before_dispatch(
    tmp_path, monkeypatch, backend
):
    _write_body(tmp_path)
    models = tmp_path / "models"
    models.mkdir()
    (models / "devices").mkdir()
    (models / "early").mkdir()
    root = models / "root.lib"
    root.write_text(
        '.lib tt\n.lib "devices/corner.lib" typ\n.endl\n'
        '.lib ss\n.lib "unselected.lib" ss\n.include "early/flags.inc"\n.endl\n'
    )
    nested = models / "devices/corner.lib"
    nested.write_text(".lib typ\n.inc load.inc\n.endl\n")
    (models / "devices/load.inc").write_bytes(b"* shadowed\n")
    flags = models / "early/flags.inc"
    flags.write_text("* always read\n")
    leaf = models / "early/load.inc"
    leaf.write_bytes(b"* raw bytes \xff\r\n")
    before = _hash(leaf)

    _stub_subprocess_run(monkeypatch)
    run_backend = sim._BACKENDS[backend]

    def change_leaf(**kwargs):
        leaf.write_text("* changed after capture\n")
        return run_backend(**kwargs)

    monkeypatch.setitem(sim._BACKENDS, backend, change_leaf)
    args = {"models": {"lib": "models/root.lib"}, "process": ["tt"], "backend": backend}
    first = _run(tmp_path, **args)["environment"]
    second = _run(tmp_path, **args)["environment"]
    assert first["models_lib_sha256"] == second["models_lib_sha256"] == _hash(root)
    assert before != _hash(leaf)
    for env, digest in [(first, before), (second, _hash(leaf))]:
        assert env["model_library_closure"] == [
            [
                _entry(
                    "models.lib",
                    "root.lib",
                    "tt",
                    {
                        "devices/corner.lib": _hash(nested),
                        "early/flags.inc": _hash(flags),
                        "early/load.inc": digest,
                    },
                )
            ]
        ]


def test_relocated_bundles_keep_root_identity_and_per_corner_search(
    tmp_path, monkeypatch
):
    _stub_subprocess_run(monkeypatch)
    original = tmp_path / "original"
    original.mkdir()
    _write_body(original)
    for family in ("a", "b", "shared"):
        directory = original / family
        directory.mkdir()
        (directory / "root.lib").write_text(".lib tt\n.inc leaf.inc\n.endl\n")
        (directory / "leaf.inc").write_text(f"* {family}\n")
    moved = tmp_path / "relocated"
    shutil.copytree(original, moved)
    process = [
        {
            "name": family,
            "sections": [
                {"lib": f"{family}/root.lib", "section": "tt"},
                {"lib": "shared/root.lib", "section": "tt"},
            ],
        }
        for family in ("a", "b")
    ]
    expected = [
        [
            _entry(
                f"corner_section_libs[{index}]", "root.lib", "tt", {"leaf.inc": digest}
            ),
            _entry(
                "corner_section_libs[1]",
                "root.lib",
                "tt",
                {f"../{family}/leaf.inc": digest},
            ),
        ]
        for family, index in [("a", 0), ("b", 2)]
        for digest in [_hash(original / family / "leaf.inc")]
    ]
    for directory in (original, moved):
        env = _run(directory, models={}, process=process)["environment"]
        assert env["models_lib_sha256"] is None
        assert env["model_library_closure"] == expected
        assert str(tmp_path) not in json.dumps(env["model_library_closure"])


@pytest.mark.parametrize(
    ("root", "init", "complete"),
    [
        (".lib tt\n.endl\n", [], True),
        (".lib tt\n.inc missing\n.endl\n", [], False),
        (".lib tt\n.inc root.lib\n.endl\n", [], False),
        (".lib tt\n.lib root.lib tt\n.endl\n", [], False),
        (".lib tt\n.lib x y z\n.endl\n", [], False),
        (".lib other\n.endl\n", [], False),
        (".lib tt\n", [], False),
        (".lib tt\n.endl\n.lib tt\n.lib missing tt\n.endl\n", [], True),
        ('.lib tt\n.inc "broken\n.endl\n', [], False),
        (".lib tt\n.endl\n", ["set sourcepath=(.)"], False),
        (".lib tt\n.endl\n", ["set ngbehavior=ps"], False),
    ],
)
def test_incomplete_is_distinct_from_complete_empty(
    tmp_path, monkeypatch, root, init, complete
):
    _write_body(tmp_path)
    (tmp_path / "root.lib").write_text(root)
    _stub_subprocess_run(monkeypatch)
    report = _run(
        tmp_path,
        models={"lib": "root.lib"},
        process=["tt"],
        options={"ngspice_init": init},
    )
    assert report["corners"][0]["status"] == "pass"
    expected = [[_entry("models.lib", "root.lib", "tt", {})]] if complete else None
    assert report["environment"]["model_library_closure"] == expected


def test_param_file_precedes_netlist_and_models_in_search(tmp_path, monkeypatch):
    _stub_subprocess_run(monkeypatch)
    body = _write_body(tmp_path)
    for directory in ("param", "design", "model"):
        folder = tmp_path / directory
        folder.mkdir()
        (folder / "x.inc").write_text(f"* from {directory}\n")
    body.write_text(body.read_text() + ".include design/x.inc\n")
    (tmp_path / "param/params.inc").write_text("* params\n")
    (tmp_path / "model/root.lib").write_text(".lib tt\n.inc x.inc\n.endl\n")
    env = _run(
        tmp_path,
        models={"lib": "model/root.lib", "param_file": "param/params.inc"},
        process=["tt"],
    )["environment"]
    assert env["model_library_closure"][0][0]["files"] == {
        "../param/x.inc": _hash(tmp_path / "param/x.inc")
    }


@pytest.mark.usefixtures("stub_sim_build")
def test_reused_local_corner_does_not_acquire_new_evidence(tmp_path, monkeypatch):
    _write_body(tmp_path)
    (tmp_path / "root.lib").write_text(".lib tt\n.inc leaf\n.endl\n.lib ss\n.endl\n")
    leaf = tmp_path / "leaf"
    leaf.write_text("* first observation\n")
    _stub_subprocess_run(monkeypatch)
    kwargs = dict(models={"lib": "root.lib"}, process=["tt", "ss"])
    first = _run(
        tmp_path, **kwargs, options={"resume": True, "wall_clock_budget_s": 1e-6}
    )["environment"]
    assert first["resume"]["checkpoint_retained"]
    assert first["model_library_closure"][0][0]["files"] == {"leaf": _hash(leaf)}
    leaf.write_text("* other bytes under the same top-level library\n")
    resumed = _run(tmp_path, **kwargs, options={"resume": True})["environment"]
    assert resumed["resume"]["resumed_corners"] == 1
    assert resumed["model_library_closure"] is None


def test_library_symlink_opens_real_directory_and_include_keeps_written_directory(
    tmp_path, monkeypatch
):
    _stub_subprocess_run(monkeypatch)
    _write_body(tmp_path)
    model = tmp_path / "model"
    actual, links = model / "actual", model / "links"
    actual.mkdir(parents=True)
    links.mkdir()
    (tmp_path / "root.lib").symlink_to(model / "root.lib")
    (model / "root.lib").write_text(".lib tt\n.inc $LINK_DIR/link.inc\n.endl\n")
    (links / "link.inc").symlink_to(actual / "carrier.inc")
    (actual / "carrier.inc").write_text(".inc device.inc\n")
    (actual / "device.inc").write_text("* shadowed\n")
    (links / "device.inc").write_text("* selected\n")
    monkeypatch.setenv("LINK_DIR", str(links))
    env = _run(tmp_path, models={"lib": "root.lib"}, process=["tt"])["environment"]
    assert env["model_library_closure"][0][0]["files"] == {
        "actual/carrier.inc": _hash(actual / "carrier.inc"),
        "links/device.inc": _hash(links / "device.inc"),
    }


def test_file_in_retained_corner_directory_shadows_library_input(tmp_path, monkeypatch):
    _stub_subprocess_run(monkeypatch)
    _write_body(tmp_path)
    (tmp_path / "root.lib").write_text(".lib tt\n.inc leaf.inc\n.endl\n")
    leaf = tmp_path / "leaf.inc"
    leaf.write_text("* model tree\n")
    kwargs = dict(
        models={"lib": "root.lib"}, process=["tt"], options={"keep_artifacts": True}
    )
    first = _run(tmp_path, **kwargs)
    assert first["environment"]["model_library_closure"][0][0]["files"] == {
        "leaf.inc": _hash(leaf)
    }
    (tmp_path / "out" / "tt_novdd_27C" / "leaf.inc").write_text(
        "* ngspice searches here first\n"
    )
    second = _run(tmp_path, **kwargs)
    assert second["environment"]["model_library_closure"] is None


def test_scan_limit_preserves_corner_result(tmp_path, monkeypatch):
    _stub_subprocess_run(monkeypatch)
    _write_body(tmp_path)
    (tmp_path / "root.lib").write_text(".lib tt\n.inc leaf\n.endl\n")
    (tmp_path / "leaf").write_text("* leaf\n")
    monkeypatch.setattr(sim.sim_model_closure, "_MAX_READS", 2)
    report = _run(tmp_path, models={"lib": "root.lib"}, process=["tt"])
    assert report["environment"]["model_library_closure"] is None
    assert report["corners"][0]["status"] == "pass"


def test_unreadable_dependency_does_not_fail_the_simulation(tmp_path, monkeypatch):
    _stub_subprocess_run(monkeypatch)
    _write_body(tmp_path)
    leaf = tmp_path / "leaf"
    leaf.write_text("* protected\n")
    (tmp_path / "root.lib").write_text(".lib tt\n.inc leaf\n.endl\n")

    def readonly(path, mode):
        if path == str(leaf):
            raise PermissionError
        return open(path, mode)

    monkeypatch.setattr(sim.sim_model_closure, "open", readonly, raising=False)
    report = _run(tmp_path, models={"lib": "root.lib"}, process=["tt"])
    assert report["environment"]["model_library_closure"] is None
    assert report["corners"][0]["status"] == "pass"


def test_home_init_requires_matching_bytes_and_ordinary_search_settings(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("HOME", str(tmp_path))
    home = tmp_path / ".spiceinit"
    home.write_text("* ordinary corner settings\nset ngbehavior=hsa\n")
    init = sim.sim_spiceinit.effective_init((), (), engine="ngspice", offhost=False)
    assert sim.sim_model_closure._ordinary_init(init)
    home.write_text("set sourcepath = (.)\n")
    assert not sim.sim_model_closure._ordinary_init(init)
    changed = sim.sim_spiceinit.effective_init((), (), engine="ngspice", offhost=False)
    assert not sim.sim_model_closure._ordinary_init(changed)
