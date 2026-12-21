"""Tests for the off-host `.include`/`.inc` staging closure (issue #2485,
`src/klayout_tools/sim_staging.py`).

The bug this module fixes: both off-host backends uploaded only the
request's own netlist, so a testbench that `.include`s a separate DUT file
(`klt pex`'s entire testbench contract) resolved that include on the
*executing* host, where the submitting host's path does not exist -- and
failed silently, as `unavailable_measurement` rows indistinguishable from a
real regression.

Nothing here touches a network, an `ssh`/`scp`/`aws` binary, or ngspice:
these are pure path-resolution/rewrite tests over files in `tmp_path`. The
two backend job builders that consume this module are covered in
`tests/test_remote_transport.py` and `tests/test_sim_batch.py`.
"""

from __future__ import annotations

import hashlib
import json
import os

import pytest

from klayout_tools import sim
from klayout_tools import sim_staging as st


def _write(tmp_path, name: str, text: str):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _stage(netlist_path, **overrides):
    fields = dict(netlist_staged_name="netlist.cir", reserved_names=("request.json",))
    fields.update(overrides)
    return st.stage_netlist(str(netlist_path), **fields)


# --------------------------------------------------------------------------- #
# The happy path: a testbench that `.include`s its DUT
# --------------------------------------------------------------------------- #


def test_netlist_without_includes_is_uploaded_verbatim(tmp_path):
    """The pre-#2485 shape is preserved exactly for the common case: no
    includes means no rewrite, so the file is still pushed byte-for-byte
    from its own path rather than re-serialized through `content`."""
    netlist = _write(tmp_path, "body.spice", "R1 a b 1k\nC1 b 0 1n\n")

    staged = _stage(netlist)

    assert staged.includes == ()
    assert staged.netlist.staged_name == "netlist.cir"
    assert staged.netlist.local_path == str(netlist)
    assert staged.netlist.content is None
    assert staged.files == (staged.netlist,)


def test_included_dut_is_staged_and_the_directive_rewritten(tmp_path):
    """The issue's own reproduction shape: `examples/design-pipeline/`'s
    `10-pex.testbench.spice` carrying `.include "07-reference.spice"`."""
    _write(tmp_path, "07-reference.spice", ".subckt ota_5t_layout_0 a b c d\n.ends\n")
    netlist = _write(
        tmp_path,
        "10-pex.testbench.spice",
        '* testbench\n.include "07-reference.spice"\nXota a b c d ota_5t_layout_0\n',
    )

    staged = _stage(netlist)

    assert [item.staged_name for item in staged.includes] == ["07-reference.spice"]
    assert staged.includes[0].local_path == str(tmp_path / "07-reference.spice")
    # The netlist is now a rewritten payload pointing at the staged name --
    # a job-relative filename, never the submitting host's path.
    assert staged.netlist.content is not None
    assert '.include "07-reference.spice"' in staged.netlist.content
    assert str(tmp_path) not in staged.netlist.content


def test_absolute_include_is_rewritten_to_a_job_relative_name(tmp_path):
    """An absolute submit-host path is the shape `klt pex` writes when it
    re-points a testbench's DUT line at its own extracted netlist -- it
    cannot survive the trip off-host unrewritten."""
    dut = _write(tmp_path / "elsewhere", "extracted.spice", ".subckt dut a b\n.ends\n")
    netlist = _write(tmp_path, "tb.spice", f".include {dut}\nXd a b dut\n")

    staged = _stage(netlist)

    assert [item.staged_name for item in staged.includes] == ["extracted.spice"]
    assert staged.netlist.content is not None
    assert str(dut) not in staged.netlist.content
    assert '.include "extracted.spice"' in staged.netlist.content


def test_include_closure_recurses(tmp_path):
    """The issue's wording is "recursively" -- an included file's own
    includes must be staged too, resolved relative to *that* file's
    directory (ngspice's own rule), not the top netlist's."""
    _write(tmp_path / "sub", "leaf.spice", ".subckt leaf a b\n.ends\n")
    _write(
        tmp_path / "sub",
        "mid.spice",
        '.include "leaf.spice"\n.subckt mid a b\nXl a b leaf\n.ends\n',
    )
    netlist = _write(tmp_path, "tb.spice", '.include "sub/mid.spice"\nXm a b mid\n')

    staged = _stage(netlist)

    assert sorted(item.staged_name for item in staged.includes) == [
        "leaf.spice",
        "mid.spice",
    ]
    mid = next(i for i in staged.includes if i.staged_name == "mid.spice")
    # mid.spice's own directive was rewritten too (it resolved against
    # sub/, and lands flat beside the netlist on the executing host).
    assert mid.content is not None
    assert '.include "leaf.spice"' in mid.content
    leaf = next(i for i in staged.includes if i.staged_name == "leaf.spice")
    assert leaf.local_path == str(tmp_path / "sub" / "leaf.spice")
    assert leaf.content is None


def test_include_cycle_terminates_and_stages_each_file_once(tmp_path):
    _write(tmp_path, "a.spice", '.include "b.spice"\n')
    _write(tmp_path, "b.spice", '.include "a.spice"\n')
    netlist = _write(tmp_path, "tb.spice", '.include "a.spice"\n')

    staged = _stage(netlist)

    assert sorted(item.staged_name for item in staged.includes) == [
        "a.spice",
        "b.spice",
    ]


def test_same_file_included_twice_is_staged_once(tmp_path):
    _write(tmp_path, "dut.spice", ".subckt dut a b\n.ends\n")
    netlist = _write(
        tmp_path, "tb.spice", '.include "dut.spice"\n.include "./dut.spice"\n'
    )

    staged = _stage(netlist)

    assert [item.staged_name for item in staged.includes] == ["dut.spice"]
    assert staged.netlist.content is not None
    assert staged.netlist.content.count('.include "dut.spice"') == 2


def test_basename_collision_gets_a_distinct_staged_name(tmp_path):
    """Two different files with the same basename must not overwrite each
    other in the flat job directory."""
    _write(tmp_path / "one", "dut.spice", ".subckt dut_one a b\n.ends\n")
    _write(tmp_path / "two", "dut.spice", ".subckt dut_two a b\n.ends\n")
    netlist = _write(
        tmp_path, "tb.spice", '.include "one/dut.spice"\n.include "two/dut.spice"\n'
    )

    staged = _stage(netlist)

    names = [item.staged_name for item in staged.includes]
    assert len(names) == len(set(names)) == 2
    assert "dut.spice" in names
    assert staged.netlist.content is not None
    for name in names:
        assert f'.include "{name}"' in staged.netlist.content


def test_staged_names_never_collide_with_reserved_job_filenames(tmp_path):
    """A DUT file literally named `request.json`/`netlist.cir` must not
    clobber the job's own two reserved inputs."""
    _write(tmp_path, "request.json", "* not really json\n")
    _write(tmp_path, "netlist.cir", "* a second netlist\n")
    netlist = _write(
        tmp_path, "tb.spice", '.include "request.json"\n.include "netlist.cir"\n'
    )

    staged = _stage(netlist)

    names = {item.staged_name for item in staged.includes}
    assert "request.json" not in names
    assert "netlist.cir" not in names
    assert len(names) == 2


def test_staged_names_are_always_safe_job_relative_filenames(tmp_path):
    """Path traversal defense: the staged name is generated here, never
    taken from the netlist's own target text, so nothing a netlist declares
    can write outside the remote job directory."""
    _write(tmp_path / "weird dir", "a b;c.spice", ".subckt s a b\n.ends\n")
    netlist = _write(tmp_path, "tb.spice", '.include "weird dir/a b;c.spice"\n')

    staged = _stage(netlist)

    name = staged.includes[0].staged_name
    assert not os.path.isabs(name)
    assert "/" not in name and ".." not in name
    assert name == "a_b_c.spice"


def test_directive_spelling_and_quoting_are_all_matched(tmp_path):
    _write(tmp_path, "one.spice", "* one\n")
    _write(tmp_path, "two.spice", "* two\n")
    _write(tmp_path, "three.spice", "* three\n")
    netlist = _write(
        tmp_path,
        "tb.spice",
        "  .INC one.spice\n.include 'two.spice'\n.Include \"three.spice\"\n",
    )

    staged = _stage(netlist)

    assert sorted(item.staged_name for item in staged.includes) == [
        "one.spice",
        "three.spice",
        "two.spice",
    ]


def test_non_directive_lines_are_left_byte_identical(tmp_path):
    """Only `.include`/`.inc` lines are touched -- a comment mentioning the
    word, a `.lib` card, and CRLF line endings all survive untouched."""
    _write(tmp_path, "dut.spice", "* dut\n")
    netlist = tmp_path / "tb.spice"
    netlist.write_bytes(
        b"* this deck will .include the dut\r\n"
        b".lib $MODELS/sky130.lib.spice tt\r\n"
        b'.include "dut.spice"\r\n'
        b"R1 a b 1k\r\n"
    )

    staged = _stage(netlist)

    content = staged.netlist.content
    assert content is not None
    assert "* this deck will .include the dut\r\n" in content
    assert ".lib $MODELS/sky130.lib.spice tt\r\n" in content
    assert '.include "dut.spice"\r\n' in content
    assert content.endswith("R1 a b 1k\r\n")


# --------------------------------------------------------------------------- #
# Refuse what cannot be staged (the issue's candidate fix 2)
# --------------------------------------------------------------------------- #


def test_unresolvable_include_raises_a_named_error(tmp_path):
    netlist = _write(tmp_path, "tb.spice", '* tb\n.include "missing-dut.spice"\n')

    with pytest.raises(st.IncludeStagingError) as excinfo:
        _stage(netlist)

    message = str(excinfo.value)
    # Actionable: names the offending file, its line, the target, and where
    # the target was looked for.
    assert "missing-dut.spice" in message
    assert "line 2" in message
    assert str(tmp_path) in message


def test_unresolvable_nested_include_raises_naming_the_included_file(tmp_path):
    _write(tmp_path, "mid.spice", '.include "nowhere.spice"\n')
    netlist = _write(tmp_path, "tb.spice", '.include "mid.spice"\n')

    with pytest.raises(st.IncludeStagingError, match="mid.spice"):
        _stage(netlist)


def test_include_closure_file_count_is_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "MAX_STAGED_INCLUDES", 2)
    for index in range(3):
        _write(tmp_path, f"inc{index}.spice", f"* {index}\n")
    netlist = _write(
        tmp_path,
        "tb.spice",
        "".join(f'.include "inc{index}.spice"\n' for index in range(3)),
    )

    with pytest.raises(st.IncludeStagingError, match="exceeds 2 files"):
        _stage(netlist)


def test_include_closure_byte_budget_is_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "MAX_STAGED_BYTES", 16)
    _write(tmp_path, "big.spice", "* " + "x" * 64 + "\n")
    netlist = _write(tmp_path, "tb.spice", '.include "big.spice"\n')

    with pytest.raises(st.IncludeStagingError, match="exceeds"):
        _stage(netlist)


def test_non_utf8_netlist_with_an_include_is_refused_not_re_encoded(tmp_path):
    _write(tmp_path, "dut.spice", "* dut\n")
    netlist = tmp_path / "tb.spice"
    netlist.write_bytes(b'* caf\xe9 header\n.include "dut.spice"\n')

    with pytest.raises(st.IncludeStagingError, match="UTF-8"):
        _stage(netlist)


def test_non_utf8_netlist_without_includes_still_uploads_verbatim(tmp_path):
    netlist = tmp_path / "tb.spice"
    netlist.write_bytes(b"* caf\xe9 header\nR1 a b 1k\n")

    staged = _stage(netlist)

    assert staged.netlist.local_path == str(netlist)
    assert staged.netlist.content is None


# --------------------------------------------------------------------------- #
# Includes the executing host resolves for itself
# --------------------------------------------------------------------------- #


def test_environment_variable_targets_are_left_verbatim(tmp_path):
    """`$PDK_ROOT/...` describes a path on whichever host expands it -- it
    is the executing host's to resolve, and must not be refused as
    unresolvable just because this host cannot see it."""
    netlist = _write(
        tmp_path, "tb.spice", '.include "$PDK_ROOT/libs.tech/ngspice/foo.spice"\n'
    )

    staged = _stage(netlist)

    assert staged.includes == ()
    assert staged.netlist.local_path == str(netlist)
    assert staged.host_resolved == ("$PDK_ROOT/libs.tech/ngspice/foo.spice",)


def test_pdk_rooted_includes_are_left_verbatim(tmp_path):
    """A model file under the PDK root the request already forwards is
    provisioned on the executing host (`docs/cli/sim.md`'s "Remote
    backend") -- staging it would push a PDK's whole model closure through
    the transport on every submit."""
    pdk_root = tmp_path / "pdks"
    models = _write(pdk_root / "sky130A", "models.spice", "* models\n")
    _write(tmp_path, "dut.spice", "* dut\n")
    netlist = _write(
        tmp_path, "tb.spice", f'.include "{models}"\n.include "dut.spice"\n'
    )

    staged = _stage(netlist, roots=(str(pdk_root),))

    assert [item.staged_name for item in staged.includes] == ["dut.spice"]
    assert staged.host_resolved == (str(models),)
    assert staged.netlist.content is not None
    assert str(models) in staged.netlist.content


def test_host_resolved_roots_is_only_the_forwarded_request_root(monkeypatch):
    """The client's own `$PDK_ROOT` is not forwarded to the runner, so it is
    not a verbatim root (#3770)."""
    monkeypatch.setenv("PDK_ROOT", "/env/pdks")
    assert st.host_resolved_roots({"models": {"pdk_root": "/req/pdks"}}) == (
        "/req/pdks",
    )
    assert st.host_resolved_roots({}) == ()
    assert st.client_pdk_root() == "/env/pdks"
    monkeypatch.delenv("PDK_ROOT")
    assert st.host_resolved_roots({}) == ()
    assert st.client_pdk_root() is None


def test_client_pdk_root_include_is_rewritten_to_env_form(tmp_path, monkeypatch):
    """An absolute include under the submitter's own `$PDK_ROOT` (not
    forwarded) becomes `$PDK_ROOT/<rel>`, which the runner expands (#3770)."""
    pdk_root = tmp_path / "pdks"
    models = _write(pdk_root / "sky130A", "design.ngspice", "* models\n")
    monkeypatch.setenv("PDK_ROOT", str(pdk_root))
    netlist = _write(tmp_path, "tb.spice", f'.include "{models}"\nR1 a b 1k\n')

    staged = _stage(netlist)

    assert staged.includes == ()
    assert staged.host_resolved == ("$PDK_ROOT/sky130A/design.ngspice",)
    assert staged.host_resolved_detail == (
        ("$PDK_ROOT/sky130A/design.ngspice", "env_var"),
    )
    assert staged.netlist.content is not None
    assert '.include "$PDK_ROOT/sky130A/design.ngspice"' in staged.netlist.content
    assert str(pdk_root) not in staged.netlist.content


def test_forwarded_root_wins_over_client_pdk_root(tmp_path, monkeypatch):
    """Under both roots, the forwarded `models.pdk_root` keeps it verbatim."""
    pdk_root = tmp_path / "pdks"
    models = _write(pdk_root / "sky130A", "models.spice", "* models\n")
    monkeypatch.setenv("PDK_ROOT", str(pdk_root))
    netlist = _write(tmp_path, "tb.spice", f'.include "{models}"\n')

    staged = _stage(netlist, roots=(str(pdk_root),))

    assert staged.host_resolved == (str(models),)
    assert staged.host_resolved_detail == ((str(models), "pdk_root"),)


def test_include_outside_client_pdk_root_is_still_staged(tmp_path, monkeypatch):
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdks"))
    _write(tmp_path, "dut.spice", "* dut\n")
    netlist = _write(tmp_path, "tb.spice", '.include "dut.spice"\n')

    staged = _stage(netlist)

    assert [item.staged_name for item in staged.includes] == ["dut.spice"]
    assert staged.host_resolved == ()


# --------------------------------------------------------------------------- #
# Opt-in model staging: `options.stage_model_inputs` (issue #2668)
# --------------------------------------------------------------------------- #


def _job(request, netlist_path, request_dir, **overrides):
    fields = dict(
        request_dir=str(request_dir),
        netlist_staged_name="netlist.cir",
        reserved_names=("request.json",),
        backend="batch",
    )
    fields.update(overrides)
    return st.stage_sim_job(request, str(netlist_path), **fields)


def test_stage_sim_job_reraises_as_a_sim_error_naming_the_backend(tmp_path):
    """Both backends surface a staging failure as `klt sim`'s own documented
    "could not run" error (exit 1), never as a submitted job that comes back
    undiagnosable -- with model staging off (the default)."""
    from klayout_tools.sim import SimError

    netlist = _write(tmp_path, "tb.spice", '.include "missing.spice"\n')

    with pytest.raises(SimError) as excinfo:
        _job({"models": {"pdk": "sky130A"}}, netlist, tmp_path)
    assert "backend 'batch'" in str(excinfo.value)
    assert "missing.spice" in str(excinfo.value)


def _model_request(**overrides):
    request = {
        "netlist": "body.spice",
        "analysis": {"kind": "tran", "args": "1n 1u"},
        "models": {"lib": "models/top.lib"},
        "corners": {"process": ["tt"]},
        "options": {"stage_model_inputs": True},
    }
    request.update(overrides)
    return request


def _by_name(job):
    return {item.staged_name: item for item in job.files}


def _bytes_of(item):
    if item.content is not None:
        return item.content.encode("utf-8")
    with open(item.local_path, "rb") as handle:
        return handle.read()


def _materialize(job, job_dir):
    """What the executing host's job directory holds after the upload."""
    job_dir.mkdir(parents=True, exist_ok=True)
    for item in job.files:
        (job_dir / item.staged_name).write_bytes(_bytes_of(item))


def _model_tree(tmp_path):
    """A model library with nested includes, a file-bearing `.lib`, a shared
    dependency, section definitions and a self-referencing `.lib`."""
    _write(tmp_path, "body.spice", "R1 a b 1k\n")
    _write(tmp_path, "models/common.spice", ".param common=1\n")
    _write(
        tmp_path,
        "models/sub/nested.spice",
        '.include "../common.spice"\n.param nested=2\n',
    )
    _write(
        tmp_path,
        "models/corners.lib",
        ".lib fast\n.param speed=2\n.endl fast\n",
    )
    _write(
        tmp_path,
        "models/top.lib",
        "* top\n"
        ".lib tt\n"
        ".include sub/nested.spice\n"
        '.lib "corners.lib" fast\n'
        ".endl tt\n"
        ".lib ss\n"
        ".lib top.lib tt\n"
        ".endl ss\n",
    )
    return tmp_path / "body.spice"


def test_stage_model_inputs_off_returns_the_request_untouched(tmp_path):
    netlist = _model_tree(tmp_path)
    request = _model_request(options={})

    job = _job(request, netlist, tmp_path)

    assert job.request is request
    assert job.model_files == ()
    assert job.model_assets == ()
    assert [item.staged_name for item in job.files] == ["netlist.cir"]


@pytest.mark.parametrize("value", ["yes", 1, None, [True]])
def test_stage_model_inputs_must_be_a_boolean(tmp_path, value):
    netlist = _model_tree(tmp_path)
    with pytest.raises(sim.SimError, match="stage_model_inputs must be a boolean"):
        _job(_model_request(options={"stage_model_inputs": value}), netlist, tmp_path)


def test_model_closure_is_staged_rewritten_and_self_contained(tmp_path):
    netlist = _model_tree(tmp_path)
    request = _model_request()
    snapshot = json.loads(json.dumps(request))

    job = _job(request, netlist, tmp_path)

    assert request == snapshot  # the caller's request is never mutated
    names = _by_name(job)
    assert set(names) == {
        "netlist.cir",
        "top.lib",
        "nested.spice",
        "corners.lib",
        "common.spice",
    }
    top = names["top.lib"].content
    # Section definitions and `.endl` stay intact; file-bearing references
    # (including the self-reference) point at staged names.
    assert ".lib tt\n" in top and ".endl tt\n" in top and ".lib ss\n" in top
    assert '.include "nested.spice"\n' in top
    assert '.lib "corners.lib" fast\n' in top
    assert '.lib "top.lib" tt\n' in top
    assert str(tmp_path) not in top
    assert names["nested.spice"].content == '.include "common.spice"\n.param nested=2\n'
    # Unmodified files ship byte-for-byte from their own path.
    assert names["corners.lib"].local_path == str(tmp_path / "models/corners.lib")
    assert names["common.spice"].local_path is not None

    worker = job.request
    assert worker["models"]["lib"] == "top.lib"
    assert worker[st.STAGED_MODEL_INPUTS_FIELD] is True
    assert worker["options"]["stage_model_inputs"] is True

    kinds = {asset.name: (asset.kind, asset.field) for asset in job.model_assets}
    assert kinds["top.lib"] == ("library", "models.lib")
    assert kinds["common.spice"] == ("dependency", "models.lib")
    for asset in job.model_assets:
        assert asset.sha256 == _sha(_bytes_of(names[asset.name]))
        assert asset.rewritten is (names[asset.name].content is not None)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_section_libraries_and_explicit_points_share_staged_names(tmp_path):
    netlist = _model_tree(tmp_path)
    _write(
        tmp_path,
        "fam/mos.lib",
        '.lib tt\n.include "../models/common.spice"\n.endl tt\n',
    )
    _write(
        tmp_path,
        "fam/res.lib",
        '.lib tt\n.include "../models/common.spice"\n.endl tt\n',
    )
    request = _model_request(
        corners={
            "process": [
                {
                    "name": "tt",
                    "sections": [
                        {"lib": "fam/mos.lib", "section": "tt"},
                        {"lib": "fam/res.lib", "section": "tt"},
                        "tt",
                    ],
                }
            ]
        },
        _explicit_points=[
            {
                "process": "tt",
                "process_sections": ["tt", "tt", "tt"],
                "process_section_libs": ["fam/mos.lib", "fam/res.lib", None],
            }
        ],
    )

    job = _job(request, netlist, tmp_path)

    names = _by_name(job)
    # The shared dependency is staged once.
    assert [
        n for n in names if n.startswith("common") or n.endswith("common.spice")
    ] == ["common.spice"]
    sections = job.request["corners"]["process"][0]["sections"]
    assert sections == [
        {"lib": "mos.lib", "section": "tt"},
        {"lib": "res.lib", "section": "tt"},
        "tt",
    ]
    assert job.request["_explicit_points"][0]["process_section_libs"] == [
        "mos.lib",
        "res.lib",
        None,
    ]
    fields = {asset.name: asset.field for asset in job.model_assets}
    assert fields["mos.lib"] == "corners.process[0].sections[0].lib"


def test_runner_resolved_osdi_is_not_staged_and_is_forwarded_in_order(tmp_path):
    """Issue #3819: image-baked entries ride along verbatim, in declared order,
    around the one host-local binary that is staged."""
    netlist = _model_tree(tmp_path)
    local = tmp_path / "local.osdi"
    local.write_bytes(b"\x7fELFlocal")
    request = _model_request(
        options={
            "stage_model_inputs": True,
            "osdi_preload": [
                "$PDK_ROOT/ihp/a.osdi",
                "local.osdi",
                "${PDK_ROOT}/ihp/b.osdi",
            ],
        }
    )

    job = _job(request, netlist, tmp_path)

    assert job.request["options"]["osdi_preload"] == [
        "$PDK_ROOT/ihp/a.osdi",
        "local.osdi",
        "${PDK_ROOT}/ihp/b.osdi",
    ]
    osdi_assets = [a for a in job.model_assets if a.kind == "osdi"]
    assert [a.field for a in osdi_assets] == ["options.osdi_preload[1]"]


def test_osdi_binaries_keep_bytes_order_and_get_collision_safe_names(tmp_path):
    netlist = _model_tree(tmp_path)
    first = tmp_path / "a" / "psp103.osdi"
    second = tmp_path / "b" / "psp103.osdi"
    first.parent.mkdir()
    second.parent.mkdir()
    payload_a = bytes(range(256)) + b"\x00\xff\xfe"
    payload_b = b"\x7fELF" + bytes(range(255, -1, -1))
    first.write_bytes(payload_a)
    second.write_bytes(payload_b)
    request = _model_request(
        options={
            "stage_model_inputs": True,
            "osdi_preload": ["b/psp103.osdi", "a/psp103.osdi", "b/psp103.osdi"],
        }
    )

    job = _job(request, netlist, tmp_path)

    preload = job.request["options"]["osdi_preload"]
    assert preload == ["psp103.osdi", "inc1_psp103.osdi", "psp103.osdi"]
    names = _by_name(job)
    assert _bytes_of(names["psp103.osdi"]) == payload_b
    assert _bytes_of(names["inc1_psp103.osdi"]) == payload_a
    assert names["psp103.osdi"].content is None  # never parsed or re-encoded
    osdi_assets = [a for a in job.model_assets if a.kind == "osdi"]
    assert [a.field for a in osdi_assets] == [
        "options.osdi_preload[0]",
        "options.osdi_preload[1]",
    ]
    assert osdi_assets[0].sha256 == _sha(payload_b)


def test_reserved_names_and_spaces_are_never_reused_verbatim(tmp_path):
    _write(tmp_path, "body.spice", "R1 a b 1k\n")
    _write(tmp_path, "m dir/request.json", ".param x=1\n")
    _write(
        tmp_path, "m dir/netlist.cir", '.lib tt\n.include "request.json"\n.endl tt\n'
    )
    _write(tmp_path, "m dir/my models.lib", '.lib "netlist.cir" tt\n')
    request = _model_request(models={"lib": "m dir/my models.lib"})

    job = _job(request, tmp_path / "body.spice", tmp_path)

    names = _by_name(job)
    assert job.request["models"]["lib"] == "my_models.lib"
    assert "inc1_netlist.cir" in names and "inc1_request.json" in names
    assert names["my_models.lib"].content == '.lib "inc1_netlist.cir" tt\n'
    assert '.include "inc1_request.json"' in names["inc1_netlist.cir"].content
    assert names["netlist.cir"].label == "netlist"


def test_model_cycle_terminates(tmp_path):
    _write(tmp_path, "body.spice", "R1 a b 1k\n")
    _write(tmp_path, "models/a.lib", '.lib tt\n.include "b.inc"\n.endl tt\n')
    _write(tmp_path, "models/b.inc", '.lib "a.lib" tt\n')
    job = _job(
        _model_request(models={"lib": "models/a.lib"}),
        tmp_path / "body.spice",
        tmp_path,
    )
    assert sorted(item.staged_name for item in job.model_files) == ["a.lib", "b.inc"]


def test_missing_declared_inputs_name_their_field(tmp_path):
    netlist = _model_tree(tmp_path)
    with pytest.raises(
        sim.SimError, match=r"backend 'batch': models.lib: model library not found"
    ):
        _job(_model_request(models={"lib": "nope.lib"}), netlist, tmp_path)
    with pytest.raises(
        sim.SimError, match=r"options.osdi_preload\[0\]: osdi_preload file not found"
    ):
        _job(
            _model_request(
                options={"stage_model_inputs": True, "osdi_preload": ["x.osdi"]}
            ),
            netlist,
            tmp_path,
        )


def test_missing_dependency_names_field_file_and_line(tmp_path):
    netlist = _model_tree(tmp_path)
    _write(tmp_path, "models/top.lib", ".lib tt\n.endl tt\n.include missing.inc\n")
    with pytest.raises(sim.SimError) as excinfo:
        _job(_model_request(), netlist, tmp_path, backend="remote")
    message = str(excinfo.value)
    assert message.startswith("backend 'remote': models.lib:")
    assert "missing.inc" in message and "line 3" in message


def test_unset_environment_variable_in_a_model_dependency_is_an_error(
    tmp_path, monkeypatch
):
    netlist = _model_tree(tmp_path)
    monkeypatch.delenv("KLT_TEST_UNSET_ROOT", raising=False)
    _write(tmp_path, "models/top.lib", '.include "$KLT_TEST_UNSET_ROOT/x.spice"\n')
    with pytest.raises(sim.SimError, match="environment variable that is not set"):
        _job(_model_request(), netlist, tmp_path)


@pytest.mark.parametrize(
    "line", [".lib a.lib tt extra\n", ".lib\n", '.lib "unterminated tt\n']
)
def test_unsupported_lib_forms_are_named_errors(tmp_path, line):
    netlist = _model_tree(tmp_path)
    _write(tmp_path, "models/top.lib", line)
    with pytest.raises(sim.SimError, match="unsupported `.lib` directive form"):
        _job(_model_request(), netlist, tmp_path)


def test_model_closure_file_cap(tmp_path, monkeypatch):
    netlist = _model_tree(tmp_path)
    monkeypatch.setattr(st, "MAX_STAGED_MODEL_FILES", 2)
    with pytest.raises(
        sim.SimError, match="models.lib: staged job closure exceeds 2 files"
    ):
        _job(_model_request(), netlist, tmp_path)


def test_model_closure_byte_cap(tmp_path, monkeypatch):
    netlist = _model_tree(tmp_path)
    monkeypatch.setattr(st, "MAX_STAGED_MODEL_BYTES", 64)
    with pytest.raises(sim.SimError, match="staged job closure exceeds"):
        _job(_model_request(), netlist, tmp_path)


def test_model_sources_resolve_against_the_request_dir_not_the_netlist_dir(tmp_path):
    request_dir = tmp_path / "req"
    _model_tree(request_dir)
    netlist = _write(tmp_path / "elsewhere", "tb.spice", "R1 a b 1k\n")
    job = _job(_model_request(), netlist, request_dir)
    assert _by_name(job)["top.lib"].content is not None
    with pytest.raises(sim.SimError, match="model library not found"):
        _job(_model_request(), netlist, netlist.parent)


def test_pdk_rooted_model_sources_are_staged_when_opted_in(tmp_path, monkeypatch):
    install = tmp_path / "pdk"
    ngspice = install / "sky130A" / "libs.tech" / "ngspice"
    ngspice.mkdir(parents=True)
    (install / "sky130A" / "libs.tech" / "klayout").mkdir()
    (ngspice / "models").mkdir()
    (ngspice / "models" / "all.spice").write_text(".param pdk=1\n")
    (ngspice / "sky130.lib.spice").write_text(
        ".lib tt\n"
        '.include "$PDK_ROOT/sky130A/libs.tech/ngspice/models/all.spice"\n'
        ".endl tt\n"
    )
    monkeypatch.setenv("PDK_ROOT", str(install))
    netlist = _write(
        tmp_path,
        "body.spice",
        '.include "$PDK_ROOT/sky130A/libs.ref/cells.spice"\nR1 a b 1k\n',
    )
    request = _model_request(
        models={
            "pdk": "sky130A",
            "pdk_root": str(install),
            "lib": "libs.tech/ngspice/sky130.lib.spice",
        }
    )

    job = _job(request, netlist, tmp_path)

    names = _by_name(job)
    assert names["sky130.lib.spice"].content == (
        '.lib tt\n.include "all.spice"\n.endl tt\n'
    )
    assert "all.spice" in names
    # Image selection is untouched; only the library reference moved.
    assert job.request["models"] == {
        "pdk": "sky130A",
        "pdk_root": str(install),
        "lib": "sky130.lib.spice",
    }
    # The netlist's own PDK-rooted include keeps its #2485 behaviour.
    assert job.netlist.host_resolved == ("$PDK_ROOT/sky130A/libs.ref/cells.spice",)


# --- issue #2799: report-side include closure --------------------------------


def _file_sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def test_netlist_closure_hashes_original_bytes_in_resolution_order(tmp_path):
    (tmp_path / "shared.spice").write_text("R1 a b 1k\n")
    (tmp_path / "top.spice").write_text(".include shared.spice\n.param x=1\n")
    entries = st.netlist_closure(
        {}, str(tmp_path / "top.spice"), repo_root=str(tmp_path)
    )
    assert [e["path"] for e in entries] == ["top.spice", "shared.spice"]
    # the rewritten staged copy differs; the digest is of the on-disk file
    assert entries[0]["sha256"] == _file_sha(tmp_path / "top.spice")
    assert entries[1]["sha256"] == _file_sha(tmp_path / "shared.spice")


def test_netlist_closure_digest_tracks_included_file_edit(tmp_path):
    inc = tmp_path / "shared.spice"
    inc.write_text("R1 a b 1k\n")
    top = tmp_path / "top.spice"
    top.write_text(".include shared.spice\n")
    before = st.netlist_closure({}, str(top), repo_root=str(tmp_path))
    inc.write_text("R1 a b 2k\n")
    after = st.netlist_closure({}, str(top), repo_root=str(tmp_path))
    assert before[0]["sha256"] == after[0]["sha256"]
    assert before[1]["sha256"] != after[1]["sha256"]


def test_netlist_closure_lists_host_resolved_targets_unhashed(tmp_path, monkeypatch):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    (tmp_path / "top.spice").write_text(
        ".include $SOME_DECK/models.spice\n.include /pdk/x.spice\n"
    )
    entries = st.netlist_closure(
        {"models": {"pdk_root": "/pdk"}},
        str(tmp_path / "top.spice"),
        repo_root=str(tmp_path),
    )
    assert entries[1:] == [
        {
            "target": "$SOME_DECK/models.spice",
            "sha256": None,
            "unhashed_reason": "env_var",
        },
        {"target": "/pdk/x.spice", "sha256": None, "unhashed_reason": "pdk_root"},
    ]


def test_netlist_closure_missing_include_raises(tmp_path):
    (tmp_path / "top.spice").write_text(".include nope.spice\n")
    with pytest.raises(st.IncludeStagingError):
        st.netlist_closure({}, str(tmp_path / "top.spice"))


def test_tilde_and_quoted_env_targets_still_host_resolved_off_host(tmp_path):
    """Issue #2926: expansion happens on the executing host only; the
    off-host stager leaves `$VAR` includes (quoted or `.inc`) verbatim."""
    netlist = _write(
        tmp_path, "tb.spice", ".inc ${INCDIR}/a.sp\n.include '$INCDIR/b.sp'\n"
    )

    staged = _stage(netlist)

    assert staged.includes == ()
    assert staged.netlist.local_path == str(netlist)
    assert set(staged.host_resolved) == {"${INCDIR}/a.sp", "$INCDIR/b.sp"}


def test_netlist_lib_under_client_pdk_root_is_rewritten(tmp_path, monkeypatch):
    """`.lib <abs under $PDK_ROOT> <section>` -> `$PDK_ROOT/<rel> <section>` (#4097)."""
    pdk_root = tmp_path / "pdks"
    models = _write(pdk_root / "sky130A", "sm141064.ngspice", "* models\n")
    monkeypatch.setenv("PDK_ROOT", str(pdk_root))
    netlist = _write(tmp_path, "tb.spice", f".lib {models} efuse\n.lib tt\nR1 a b 1k\n")

    staged = _stage(netlist)

    assert staged.netlist.content is not None
    assert '.lib "$PDK_ROOT/sky130A/sm141064.ngspice" efuse' in staged.netlist.content
    assert "\n.lib tt\n" in staged.netlist.content
    assert str(pdk_root) not in staged.netlist.content


def test_netlist_lib_outside_pdk_root_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdks"))
    models = _write(tmp_path / "elsewhere", "m.lib", "* models\n")
    netlist = _write(tmp_path, "tb.spice", f'.lib "{models}" tt\n')

    with pytest.raises(st.IncludeStagingError, match="`.lib` target"):
        _stage(netlist)


def test_netlist_lib_one_token_and_other_env_forms_stay_verbatim(tmp_path, monkeypatch):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    netlist = _write(tmp_path, "tb.spice", ".lib tt\n.lib $MODELS/x.lib tt\n")

    staged = _stage(netlist)

    assert staged.netlist.content is None


@pytest.mark.parametrize(
    "target", ["$PDK_ROOT/x.lib", "${PDK_ROOT}/x.lib", '"$PDK_ROOT/x.lib"']
)
def test_netlist_lib_literal_pdk_root_is_refused(tmp_path, monkeypatch, target):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    netlist = _write(tmp_path, "tb.spice", f".lib {target} tt\n")

    with pytest.raises(st.IncludeStagingError, match="names `\\$PDK_ROOT` literally"):
        _stage(netlist)


def test_netlist_lib_refusal_text_does_not_suggest_literal_pdk_root(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdks"))
    models = _write(tmp_path / "elsewhere", "m.lib", "* models\n")
    netlist = _write(tmp_path, "tb.spice", f'.lib "{models}" tt\n')

    with pytest.raises(st.IncludeStagingError) as exc:
        _stage(netlist)
    assert "e.g. `$PDK_ROOT/...`" not in str(exc.value)


# --------------------------------------------------------------------------- #
# Trailing comments and `+` continuations on file-bearing directives (#10268)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "line, rewritten",
    [
        (".include x.inc $ c", '.include "x.inc" $ c'),
        (".inc x.inc $ c", '.inc "x.inc" $ c'),
        (".Include x.inc ; c", '.Include "x.inc" ; c'),
        (".include x.inc;c", '.include "x.inc";c'),
        ('.include "x.inc" $ c', '.include "x.inc" $ c'),
        ("  .INC x.inc $ ; c", '  .INC "x.inc" $ ; c'),
        (".include x.inc $", '.include "x.inc" $'),
    ],
)
def test_commented_include_is_staged_like_its_plain_form(tmp_path, line, rewritten):
    """`.include x.inc $ c` is the `.include x.inc` card plus a comment. It
    used to be read as one `$`-bearing target the executing host resolves, so
    `x.inc` was never shipped and the job died on the runner."""
    _write(tmp_path, "x.inc", ".param res=1k\n")
    netlist = _write(tmp_path, "tb.spice", f"* tb\n{line}\nR1 a 0 {{res}}\n")

    staged = _stage(netlist)

    assert [item.staged_name for item in staged.includes] == ["x.inc"]
    assert staged.host_resolved_detail == ()
    assert staged.netlist.content == f"* tb\n{rewritten}\nR1 a 0 {{res}}\n"


@pytest.mark.parametrize(
    "line, name",
    [
        ('.include "weird dir/a b;c.spice"', "a b;c.spice"),
        ('.include "weird dir/a b;c.spice" $ c', "a b;c.spice"),
        ('.include "weird dir/a b.spice" ; c', "a b.spice"),
    ],
)
def test_quoted_filename_keeps_its_own_comment_markers(tmp_path, line, name):
    """A `;` or a space inside the quotes belongs to the path, comment or
    no comment: the shared comment rule is applied outside the quotes only."""
    _write(tmp_path / "weird dir", name, "* dut\n")
    netlist = _write(tmp_path, "tb.spice", f"{line}\n")

    staged = _stage(netlist)

    assert [item.local_path for item in staged.includes] == [
        str(tmp_path / "weird dir" / name)
    ]
    assert staged.host_resolved_detail == ()


def test_commented_include_inside_a_staged_include_is_staged_too(tmp_path):
    _write(tmp_path / "sub", "leaf.spice", ".subckt leaf a b\n.ends\n")
    _write(
        tmp_path / "sub",
        "mid.spice",
        ".include leaf.spice $ the leaf\n.subckt mid a b\nXl a b leaf\n.ends\n",
    )
    netlist = _write(tmp_path, "tb.spice", ".include sub/mid.spice ; mids\n")

    staged = _stage(netlist)

    assert sorted(item.staged_name for item in staged.includes) == [
        "leaf.spice",
        "mid.spice",
    ]
    mid = next(i for i in staged.includes if i.staged_name == "mid.spice")
    assert mid.content == (
        '.include "leaf.spice" $ the leaf\n.subckt mid a b\nXl a b leaf\n.ends\n'
    )
    assert staged.host_resolved_detail == ()


def test_commented_env_var_include_is_host_resolved_by_its_real_target(tmp_path):
    netlist = _write(
        tmp_path,
        "tb.spice",
        '.include "$PDK_ROOT/libs.tech/ngspice/foo.spice" $ models\n'
        ".inc ${INCDIR}/b.sp ; models\n",
    )

    staged = _stage(netlist)

    assert staged.includes == ()
    assert staged.netlist.local_path == str(netlist)
    assert staged.host_resolved_detail == (
        ("$PDK_ROOT/libs.tech/ngspice/foo.spice", "env_var"),
        ("${INCDIR}/b.sp", "env_var"),
    )


def test_commented_pdk_rooted_include_is_left_verbatim_with_its_comment(tmp_path):
    pdk_root = tmp_path / "pdks"
    models = _write(pdk_root / "sky130A", "models.spice", "* models\n")
    netlist = _write(
        tmp_path, "tb.spice", f'.include "{models}" $ baked into the image\n'
    )

    staged = _stage(netlist, roots=(str(pdk_root),))

    assert staged.includes == ()
    assert staged.netlist.content is None
    assert staged.host_resolved_detail == ((str(models), "pdk_root"),)


def test_commented_include_under_client_pdk_root_is_rewritten_to_env_form(
    tmp_path, monkeypatch
):
    pdk_root = tmp_path / "pdks"
    models = _write(pdk_root / "sky130A", "design.ngspice", "* models\n")
    monkeypatch.setenv("PDK_ROOT", str(pdk_root))
    netlist = _write(tmp_path, "tb.spice", f".include {models} ; baked\n")

    staged = _stage(netlist)

    assert staged.includes == ()
    assert staged.host_resolved_detail == (
        ("$PDK_ROOT/sky130A/design.ngspice", "env_var"),
    )
    assert staged.netlist.content == (
        '.include "$PDK_ROOT/sky130A/design.ngspice" ; baked\n'
    )
    assert str(pdk_root) not in staged.netlist.content


def test_unresolvable_commented_include_names_the_target_without_the_comment(
    tmp_path,
):
    netlist = _write(tmp_path, "tb.spice", ".include missing.inc $ nowhere\n")

    with pytest.raises(st.IncludeStagingError) as excinfo:
        _stage(netlist)

    assert str(excinfo.value).startswith(
        f"netlist '{netlist}' line 1: `.include` target 'missing.inc' does not "
    )


@pytest.mark.parametrize(
    "deck", [".include $ note\n", ".inc ; note\n", ".lib\n", ".lib\n+ tt\n"]
)
def test_directive_with_no_argument_besides_a_comment_is_left_alone(tmp_path, deck):
    """`.include $ note` is the bare `.include` card plus a comment, not a
    `$` variable for the executing host: it stays verbatim and is reported
    nowhere. A `.lib` line with no argument is left alone, continued or not."""
    netlist = _write(tmp_path, "tb.spice", deck)

    staged = _stage(netlist)

    assert staged.netlist.content is None
    assert staged.includes == ()
    assert staged.host_resolved_detail == ()


@pytest.mark.parametrize(
    "line",
    [".lib {lib} tt ; c", '.lib "{lib}" tt $ c', ".LIB {lib} tt;c"],
)
def test_commented_lib_outside_every_pdk_root_is_refused_at_its_line(
    tmp_path, monkeypatch, line
):
    """The commented form gets its uncommented form's refusal (#4097) instead
    of shipping the submitting host's absolute path."""
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdks"))
    models = _write(tmp_path / "elsewhere", "local.lib", "* lib\n")
    netlist = _write(
        tmp_path, "tb.spice", f"* tb\n{line.format(lib=models)}\nR1 a b 1k\n"
    )

    with pytest.raises(st.IncludeStagingError) as excinfo:
        _stage(netlist)

    message = str(excinfo.value)
    assert message.startswith(f"netlist '{netlist}' line 2: `.lib` target")
    assert str(models) in message
    assert "not under $PDK_ROOT" in message


def test_commented_lib_under_client_pdk_root_is_rewritten_to_env_form(
    tmp_path, monkeypatch
):
    pdk_root = tmp_path / "pdks"
    models = _write(pdk_root / "sky130A", "sm141064.ngspice", "* models\n")
    monkeypatch.setenv("PDK_ROOT", str(pdk_root))
    netlist = _write(
        tmp_path, "tb.spice", f".lib {models} efuse ; fuse models\nR1 a b 1k\n"
    )

    staged = _stage(netlist)

    assert staged.netlist.content == (
        '.lib "$PDK_ROOT/sky130A/sm141064.ngspice" efuse ; fuse models\nR1 a b 1k\n'
    )
    assert staged.host_resolved_detail == (
        ("$PDK_ROOT/sky130A/sm141064.ngspice", "env_var"),
    )


def test_commented_lib_forms_keep_their_one_line_meaning(tmp_path, monkeypatch):
    """A forwarded-root target, a `$VAR` target and a section definition read
    exactly as their comment-free lines do; a literal `$PDK_ROOT` is still
    refused."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    pdk_root = tmp_path / "pdks"
    models = _write(pdk_root / "sky130A", "m.lib", "* models\n")
    body = (
        f'.lib "{models}" tt{{comment}}\n'
        ".lib $MODELS/x.lib tt{comment}\n"
        ".lib tt{comment}\n"
        ".endl tt{comment}\n"
    )
    plain = _write(tmp_path, "plain.spice", body.format(comment=""))
    commented = _write(tmp_path, "commented.spice", body.format(comment=" $ note"))

    expected = _stage(plain, roots=(str(pdk_root),))
    staged = _stage(commented, roots=(str(pdk_root),))

    assert expected.netlist.content is None
    assert staged.netlist.content is None
    assert staged.host_resolved_detail == expected.host_resolved_detail == ()

    literal = _write(tmp_path, "lit.spice", ".lib $PDK_ROOT/x.lib tt ; corner\n")
    with pytest.raises(st.IncludeStagingError, match="names `\\$PDK_ROOT` literally"):
        _stage(literal, roots=(str(pdk_root),))


@pytest.mark.parametrize("gap", ["", "\n", "* note\n", "$ note\n", "; note\n"])
@pytest.mark.parametrize("target", ["{lib}", '"{lib}"'])
def test_split_lib_is_refused_at_its_starting_line(tmp_path, monkeypatch, gap, target):
    """`.lib <file>` with its `<section>` on a `+` line is the file reference
    split across lines (ngspice folds across blank and comment lines), not a
    section definition. It must not ship with the submitting host's path."""
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdks"))
    models = _write(
        tmp_path / "elsewhere", "local.lib", ".lib tt\n.param res=1k\n.endl tt\n"
    )
    netlist = _write(
        tmp_path,
        "tb.spice",
        f"* tb\n.lib {target.format(lib=models)}\n{gap}+ tt\nR1 a 0 {{res}}\n",
    )

    with pytest.raises(st.IncludeStagingError) as excinfo:
        _stage(netlist)

    message = str(excinfo.value)
    assert message.startswith(f"netlist '{netlist}' line 2: `.lib` names the file")
    assert str(models) in message and "`+` continuation" in message


def test_split_lib_inside_a_staged_include_names_that_file_and_line(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdks"))
    models = _write(tmp_path / "elsewhere", "local.lib", "* lib\n")
    mid = _write(tmp_path, "mid.spice", f"* mid\n.lib {models}\n+ tt\n")
    netlist = _write(tmp_path, "tb.spice", ".include mid.spice\n")

    with pytest.raises(st.IncludeStagingError) as excinfo:
        _stage(netlist)

    assert str(excinfo.value).startswith(
        f"netlist '{mid}' line 2: `.lib` names the file"
    )


def test_one_token_lib_that_is_not_a_submit_host_path_stays_verbatim(
    tmp_path, monkeypatch
):
    """A section definition and a relative target keep #4097's verbatim rule
    continued or not, and an absolute path under the forwarded PDK root is
    the executing host's to resolve, exactly as its one-line form is."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    pdk_root = tmp_path / "pdks"
    models = _write(pdk_root / "sky130A", "m.lib", "* models\n")
    _write(tmp_path, "rel.lib", "* relative\n")
    sections = _write(tmp_path, "tb.spice", ".lib tt\n+ 1\n.lib rel.lib\n+ tt\n")
    rooted = _write(tmp_path, "root.spice", f".lib {models}\n+ tt\n")

    assert _stage(sections, roots=(str(pdk_root),)).netlist.content is None
    assert _stage(rooted, roots=(str(pdk_root),)).netlist.content is None


def test_uncontinued_absolute_lib_token_is_not_a_split_reference(tmp_path, monkeypatch):
    """Without a ``+`` line after it the token is a section definition, and
    as the last line of a file there is nothing that could continue it."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    models = _write(tmp_path / "elsewhere", "local.lib", "* lib\n")
    followed = _write(tmp_path, "tb.spice", f".lib {models}\n.lib tt\n")
    last = _write(tmp_path, "last.spice", f"* tb\n.lib {models}")

    for netlist in (followed, last):
        staged = _stage(netlist)

        assert staged.netlist.content is None


@pytest.mark.parametrize("backend", ["remote", "batch"])
def test_stage_sim_job_stages_a_commented_include_for_either_backend(tmp_path, backend):
    _write(tmp_path, "x.inc", ".param res=1k\n")
    netlist = _write(tmp_path, "tb.spice", ".include x.inc $ params\n")

    job = _job({"models": {"pdk": "sky130A"}}, netlist, tmp_path, backend=backend)

    assert [item.staged_name for item in job.netlist.includes] == ["x.inc"]
    assert job.netlist.host_resolved_detail == ()


@pytest.mark.parametrize("backend", ["remote", "batch"])
@pytest.mark.parametrize("form", ["commented", "split"])
def test_stage_sim_job_surfaces_backend_file_and_line_before_upload(
    tmp_path, monkeypatch, backend, form
):
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdks"))
    models = _write(tmp_path / "elsewhere", "local.lib", "* lib\n")
    directive = {
        "commented": f".lib {models} tt ; c",
        "split": f".lib {models}\n+ tt",
    }[form]
    netlist = _write(tmp_path, "tb.spice", f"* tb\n{directive}\n")

    with pytest.raises(sim.SimError) as excinfo:
        _job({"models": {"pdk": "sky130A"}}, netlist, tmp_path, backend=backend)

    assert str(excinfo.value).startswith(
        f"backend '{backend}': netlist '{netlist}' line 2: `.lib`"
    )


def test_model_closure_reads_commented_directives_like_their_plain_forms(tmp_path):
    netlist = _model_tree(tmp_path)
    _write(
        tmp_path,
        "models/top.lib",
        "* top\n"
        ".lib tt ; typical\n"
        ".include sub/nested.spice $ shared params\n"
        '.lib "corners.lib" fast ; fast corner\n'
        ".endl tt\n",
    )

    job = _job(_model_request(), netlist, tmp_path)

    names = _by_name(job)
    assert names["top.lib"].content == (
        "* top\n"
        ".lib tt ; typical\n"
        '.include "nested.spice" $ shared params\n'
        '.lib "corners.lib" fast ; fast corner\n'
        ".endl tt\n"
    )
    assert {"nested.spice", "common.spice", "corners.lib"} <= set(names)
    assert names["corners.lib"].local_path == str(tmp_path / "models/corners.lib")


def test_model_include_whose_only_argument_is_a_comment_is_refused_by_name(
    tmp_path,
):
    """A staged model closure refuses what it cannot resolve before upload:
    the comment is not a target, so the directive names no file -- no longer
    an "unset environment variable"."""
    netlist = _model_tree(tmp_path)
    _write(tmp_path, "models/top.lib", ".lib tt\n.include $ note\n.endl tt\n")

    with pytest.raises(sim.SimError) as excinfo:
        _job(_model_request(), netlist, tmp_path)

    message = str(excinfo.value)
    assert message.startswith("backend 'batch': models.lib: `.include` in")
    assert "line 2" in message and "names no file" in message


def test_commented_include_leaves_other_lines_and_source_bytes_intact(tmp_path):
    _write(tmp_path, "dut.spice", "* dut\n")
    netlist = tmp_path / "tb.spice"
    deck = (
        b"* tb ; keeps its comment\r\n"
        b'.param x="a ; b" $ not a directive\r\n'
        b".include dut.spice ; the DUT\r\n"
        b"R1 a b 1k\r\n"
    )
    netlist.write_bytes(deck)

    staged = _stage(netlist, capture_bytes=True)

    assert staged.netlist.content == (
        "* tb ; keeps its comment\r\n"
        '.param x="a ; b" $ not a directive\r\n'
        '.include "dut.spice" ; the DUT\r\n'
        "R1 a b 1k\r\n"
    )
    assert staged.netlist.source_bytes == deck
    assert staged.includes[0].content is None
    assert staged.includes[0].local_path == str(tmp_path / "dut.spice")


def test_local_closure_reads_a_commented_include_the_same_way(tmp_path):
    """The local resume-key walker shares the directive rewrite, so a comment
    must not become an unexpandable `$VAR` target there either."""
    from klayout_tools.sim_local_closure import local_closure

    _write(tmp_path, "x.inc", ".param res=1k\n")
    netlist = _write(tmp_path, "tb.spice", ".include x.inc $ c\n")

    staged = local_closure(str(netlist))

    assert [item.staged_name for item in staged.includes] == ["x.inc"]
    assert staged.host_resolved_detail == ()
