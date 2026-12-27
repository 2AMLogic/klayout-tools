"""Issue #10544: the executing host hashes the file a runner-resolved
`.include` target expands to.

`environment.netlist_closure[]` named such an include as `{target, sha256:
null, unhashed_reason}` and stopped there. The host that runs the engine now
adds `runner_sha256` beside that `null`: on `local` / `local-parallel` this
host, by the deck writer's own expansion. On an off-host backend this host is
the submitter and records nothing, even for a file at the same path. The
client-side lift and join are in `test_sim_batch_include_digest.py`.
"""

from __future__ import annotations

import os

import pytest

from helpers.sim_include_digest import _SHA_A, _TARGET, _include_body, _sha, _target
from helpers.sim_include_digest import pdk as pdk
from helpers.subprocess_fakes import _STUB_VERSION_BANNER, fake_completed
from klayout_tools import sim
from klayout_tools import sim_include_digest as sid
from test_sim_batch import _write_request

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)


# --- the executing host's hash ----------------------------------------------


def test_host_target_sha256_hashes_the_file_the_target_expands_to(pdk):
    _, design = pdk
    assert sid.host_target_sha256(_TARGET, None) == _sha(design.read_bytes())
    assert sid.host_target_sha256("${PDK_ROOT}/variant/models/design.spice", None) == (
        _sha(design.read_bytes())
    )


def test_host_target_sha256_expands_pdk_root_with_the_deck_writer_s_pin(pdk, tmp_path):
    """The local deck writer expands `$PDK_ROOT` to the resolved install, not
    to the environment. Hash the file the engine is handed."""
    pinned = tmp_path / "pinned" / "variant" / "models" / "design.spice"
    pinned.parent.mkdir(parents=True)
    pinned.write_bytes(b"* the install the run resolved\n")

    digest = sid.host_target_sha256(_TARGET, str(tmp_path / "pinned"))

    assert digest == _sha(pinned.read_bytes())
    assert digest != sid.host_target_sha256(_TARGET, None)


def test_host_target_sha256_hashes_an_absolute_pdk_root_path_as_written(pdk):
    """A `pdk_root` entry is an absolute path under the forwarded root."""
    _, design = pdk
    assert sid.host_target_sha256(str(design), None) == _sha(design.read_bytes())


@pytest.mark.parametrize(
    "target",
    [
        "$KLT_TEST_UNSET_10544/design.spice",  # a variable this host has not set
        "$PDK_ROOT/variant/models/missing.spice",  # expands, names no file
        "$PDK_ROOT/variant/models",  # a directory
        "relative/design.spice",  # not an absolute path once expanded
    ],
)
def test_host_target_sha256_is_null_when_the_file_cannot_be_named_or_read(pdk, target):
    assert sid.host_target_sha256(target, None) is None


def test_host_target_sha256_never_reads_a_relative_path_against_the_cwd(
    pdk, monkeypatch
):
    root, _ = pdk
    monkeypatch.chdir(root)
    assert sid.host_target_sha256("variant/models/design.spice", None) is None


def test_host_target_sha256_is_null_when_the_file_cannot_be_opened(pdk, monkeypatch):
    def refuse(path):
        raise PermissionError(path)

    monkeypatch.setattr(sid, "sha256_file", refuse)
    assert sid.host_target_sha256(_TARGET, None) is None


def _deck(tmp_path, body):
    deck = tmp_path / "top.spice"
    deck.write_text(body)
    return str(deck)


def _settled(tmp_path, body, backend, *, pin=None, request=None):
    """`settle()` over the closure `klt sim` captures for a deck of `body`."""
    from klayout_tools.sim_environment_report import NetlistDigests

    request = request or {}
    deck = _deck(tmp_path, body)
    digests = NetlistDigests.capture(request, deck, repo_root=None)
    digests.settle_runner_sha256(request, deck, backend, pin)
    return digests.closure["netlist_closure"]


@pytest.mark.parametrize("backend", ["local", "local-parallel"])
def test_settle_hashes_each_include_target_on_the_executing_host(
    pdk, tmp_path, backend
):
    _, design = pdk
    closure = _settled(tmp_path, f".include {_TARGET}\nR1 a 0 1k\n", backend)

    assert closure[1] == _target(runner_sha256=_sha(design.read_bytes()))
    # The hashed top deck is untouched: the key belongs to `target` entries.
    assert "runner_sha256" not in closure[0]


def test_settle_covers_a_path_under_the_forwarded_pdk_root(pdk, tmp_path):
    root, design = pdk
    closure = _settled(
        tmp_path,
        f".include {design}\n",
        "local",
        request={"models": {"pdk_root": str(root)}},
    )
    assert closure[1] == _target(
        str(design), "pdk_root", runner_sha256=_sha(design.read_bytes())
    )


@pytest.mark.parametrize("backend", ["batch", "remote"])
def test_settle_never_hashes_on_the_submitting_host(pdk, tmp_path, backend):
    """The file exists at the very same path here. It is still not the one
    the runner reads, so the submitter records nothing for it."""
    _, design = pdk
    assert design.is_file()
    closure = _settled(tmp_path, f".include {_TARGET}\n", backend)
    assert closure[1] == _target(runner_sha256=None)


def test_settle_leaves_a_netlist_body_lib_target_null(pdk, tmp_path):
    """klt expands `.include` targets itself and never a `.lib` one, so it
    cannot say which file a `.lib` card named."""
    _, design = pdk
    closure = _settled(tmp_path, f".lib {design} tt\n", "local")
    assert closure[1] == _target(runner_sha256=None)


def test_settle_leaves_a_target_both_directives_name_null(pdk, tmp_path):
    """The entry does not record its directive, so a target a `.lib` card
    also names cannot be attributed to the `.include`."""
    _, design = pdk
    closure = _settled(tmp_path, f".include {design}\n.lib {design} tt\n", "local")
    assert [entry["runner_sha256"] for entry in closure[1:]] == [None, None]


def test_settle_lists_a_lib_card_under_the_forwarded_pdk_root(pdk, tmp_path):
    """A `.lib` under `models.pdk_root` keeps its written path, and only a walk
    that lists libraries sees it beside the `.include` of the same file."""
    root, design = pdk
    closure = _settled(
        tmp_path,
        f".include {design}\n.lib {design} tt\n",
        "local",
        request={"models": {"pdk_root": str(root)}},
    )
    assert [entry["runner_sha256"] for entry in closure[1:]] == [None, None]


def _other_tree(tmp_path):
    """A second PDK root holding `_TARGET`'s file with other bytes."""
    pinned = tmp_path / "pinned"
    other = pinned / "variant" / "models" / "design.spice"
    other.parent.mkdir(parents=True)
    other.write_bytes(b"* another tree\n.model d d\n")
    return str(pinned)


def _written_forms(tmp_path, design, form):
    """A deck body naming `design` by a path, not through `$PDK_ROOT`."""
    if form == "absolute":
        return f".include {design}\n"
    if form == "relative":
        return f".include {os.path.relpath(design, tmp_path)}\n"
    if form == "variable":
        return ".include $KLT_TEST_10544_DIR/design.spice\n"
    (tmp_path / "wrapper.spice").write_text(f".include {design}\n")
    return ".include wrapper.spice\n"


_WRITTEN = ["absolute", "relative", "variable", "nested"]


@pytest.mark.parametrize("form", _WRITTEN)
def test_settle_is_null_when_the_pin_expands_the_entry_to_another_file(
    pdk, tmp_path, monkeypatch, form
):
    """The entry reads `$PDK_ROOT/<rel>`, but the engine is handed the written
    path: the pinned tree's digest would name a file it never opened."""
    _, design = pdk
    monkeypatch.setenv("KLT_TEST_10544_DIR", str(design.parent))
    body = _written_forms(tmp_path, design, form)

    closure = _settled(tmp_path, body, "local", pin=_other_tree(tmp_path))

    entries = [entry for entry in closure if "target" in entry]
    assert entries == [_target(runner_sha256=None)]


@pytest.mark.parametrize("form", _WRITTEN)
@pytest.mark.parametrize("pinned", [False, True])
def test_settle_keeps_the_digest_of_a_written_path_the_pin_agrees_with(
    pdk, tmp_path, monkeypatch, form, pinned
):
    root, design = pdk
    monkeypatch.setenv("KLT_TEST_10544_DIR", str(design.parent))
    body = _written_forms(tmp_path, design, form)

    closure = _settled(tmp_path, body, "local", pin=str(root) if pinned else None)

    entries = [entry for entry in closure if "target" in entry]
    assert entries == [_target(runner_sha256=_sha(design.read_bytes()))]


@pytest.mark.parametrize("written_first", [False, True])
def test_settle_is_null_when_one_target_stands_for_two_files(
    pdk, tmp_path, written_first
):
    """`$PDK_ROOT/x` reads the pinned tree and the written path reads the
    environment's: one `target` string, two files."""
    _, design = pdk
    cards = [f".include {_TARGET}\n", f".include {design}\n"]
    body = "".join(reversed(cards) if written_first else cards)

    closure = _settled(tmp_path, body, "local", pin=_other_tree(tmp_path))

    entries = [entry for entry in closure if "target" in entry]
    assert entries
    assert all(entry == _target(runner_sha256=None) for entry in entries)


def test_settle_adds_no_failure_for_a_target_it_cannot_read(pdk, tmp_path):
    closure = _settled(
        tmp_path,
        f".include $PDK_ROOT/variant/models/missing.spice\n.include {_TARGET}\n",
        "local",
    )
    assert closure[1]["runner_sha256"] is None
    assert closure[2]["runner_sha256"] == sid.host_target_sha256(_TARGET, None)


def test_settle_leaves_an_unresolved_closure_alone(tmp_path):
    closure = {"netlist_closure_error": "missing include"}
    sid.settle(closure, {}, str(tmp_path / "top.spice"), "local", None)
    assert closure == {"netlist_closure_error": "missing include"}


def test_settle_is_null_when_the_closure_no_longer_resolves(pdk, tmp_path):
    """The entries were captured, then an included file went away before the
    kinds could be re-read: nothing is hashed, nothing raises."""
    deck = _deck(tmp_path, f".include gone.spice\n.include {_TARGET}\n")
    closure = {"netlist_closure": [{"sha256": _SHA_A}, _target()]}
    sid.settle(closure, {}, deck, "local", None)
    assert closure["netlist_closure"][1] == _target(runner_sha256=None)


# --- end to end: a local run -------------------------------------------------


def _stub_ngspice(monkeypatch):
    def fake_run(cmd, capture_output, text, timeout, cwd=None, env=None, **kw):
        if "--version" in cmd:
            return fake_completed(_STUB_VERSION_BANNER)
        with open(cmd[cmd.index("-o") + 1], "w", encoding="utf-8") as handle:
            handle.write("clean run\n")
        return fake_completed()

    monkeypatch.setattr(sim.subprocess, "run", fake_run)


def test_local_report_records_the_digest_of_the_include_it_read(
    pdk, tmp_path, monkeypatch
):
    _, design = pdk
    _include_body(tmp_path)
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "1n 1u"},
            "measurements": [{"name": "vmax", "spice": "meas tran vmax MAX v(out)"}],
        },
    )
    _stub_ngspice(monkeypatch)

    report = sim.run_sim(str(request))

    assert report["environment"]["engine_host"] == "local"
    assert report["environment"]["netlist_closure"][1] == _target(
        runner_sha256=_sha(design.read_bytes())
    )


def test_local_report_hashes_the_install_the_deck_writer_pinned(
    pdk, tmp_path, monkeypatch
):
    """`$PDK_ROOT` in the environment names one tree and the request pins
    another. The deck writer hands the engine the pinned install's file, so
    that is the one the report must hash."""
    _, in_environment = pdk
    install = tmp_path / "install"
    (install / "sky130A" / "libs.tech").mkdir(parents=True)
    (install / "sky130A" / "libs.tech" / "models.lib").write_text(".lib tt\n.endl tt\n")
    pinned = install / "variant" / "models" / "design.spice"
    pinned.parent.mkdir(parents=True)
    pinned.write_bytes(b"* the pinned install\n.model d d\n")
    _include_body(tmp_path)
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "1n 1u"},
            "models": {
                "pdk": "sky130A",
                "pdk_root": str(install),
                "lib": "libs.tech/models.lib",
            },
            "corners": {"process": ["tt"]},
        },
    )
    _stub_ngspice(monkeypatch)

    report = sim.run_sim(str(request))

    entry = report["environment"]["netlist_closure"][1]
    assert entry == _target(runner_sha256=_sha(pinned.read_bytes()))
    assert entry["runner_sha256"] != _sha(in_environment.read_bytes())
