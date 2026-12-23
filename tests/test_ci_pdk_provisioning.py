"""Static regression tests for the repo's two PDK provisioning paths.

Path 1 -- the sky130A composite action (issue #5658). Before #5658 the
seven workflows that provision the pinned sky130A PDK all cached `~/.ciel`
under one key (`sky130A-ciel-f6eeac7...`) while installing two different
payloads: `-l sky130_fd_pr` (the four sim-canary sites) versus `-l
sky130_fd_pr -l sky130_fd_sc_hd` (the three std-cell consumers). The fetch
was gated solely on the cache-hit output and the key carried no library
input, so whichever payload populated the key first was handed to every
consumer -- and the nightly device-models-only entry won by construction,
leaving equiv-canary / place-and-route-smoke / post-route-sta-live to run
synthesis, P&R and STA against a sky130A tree with no liberty/LEF.

The fix replaces the seven copy-pasted Install-ciel/Cache/Fetch triples with
one composite action (`.github/actions/setup-sky130a-pdk`) whose library
list is an input folded into the cache key, so a differing library list
cannot share a key by construction. Those assertions read the workflow text,
the same way `test_artifact_determinism.py` pins ci.yml.

Path 2 -- ci.yml's inline dual-family site (issues #8443, #8475). The
`native-extraction-cross-check` job provisions sky130A AND gf180mcuD by
running `ciel enable` itself rather than through the action: the action is
single-family, and calling it twice would make each post-job save capture
the whole `~/.ciel` under each family's key -- #5658's payload-vs-key
failure again. That site therefore carries its own guards, asserted on the
parsed YAML (`yaml.safe_load`; pyyaml is a runtime dependency): its pins
must equal the action's input defaults, it must be the only `ciel enable`
site outside the composite action, and its `pdks-ciel-...` cache key must
fold in every payload input, carry no `restore-keys` and save only on main.

The same job runs the klayout-runset LVS suites (issue #9030), so its pytest
step must list them, its no-skip guard must still read the log they land in,
and its gf180mcu library list must carry every `libs.ref` library they read.

It also runs the native-oracle node ids of two gf180mcu sibling modules
(issue #9433) whose "agrees with the native runset" tests back verdicts in
test_lvs_native_extraction_cross_check_gf180mcu.py's verdict set, so its
pytest step must list those node ids too.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from helpers.ci_run_scripts import pytest_node_ids

REPO_ROOT = Path(__file__).parent.parent
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
ACTIONS_DIR = REPO_ROOT / ".github" / "actions"
ACTION_DIR = ACTIONS_DIR / "setup-sky130a-pdk"
ACTION = ACTION_DIR / "action.yml"

#: The workflows that provision the sky130A PDK, and how many provisioning
#: sites each carries. equiv-canary, place-and-route-smoke and
#: post-route-sta-live consume the standard-cell library (they synthesize,
#: place-and-route, or run STA), so they must request both library families;
#: the sim canaries need only the device models.
SC_HD_CONSUMERS = (
    "equiv-canary.yml",
    "place-and-route-smoke.yml",
    "post-route-sta-live.yml",
)
DEVICE_MODEL_SITES = {
    "design-agent-benchmark.yml": 3,
    "kb-drift-canary.yml": 1,
}

#: The using-step id every call site keeps, so `steps.pdk-cache.outputs.*`
#: resolves at the call site exactly as the inline triple's cache step did.
CALL_SITE_ID = "id: pdk-cache"

#: Both library families, as the std-cell consumers must request them. The
#: composite action passes each element of this string as a `-l` flag.
BOTH_LIBS = "libs: sky130_fd_pr sky130_fd_sc_hd"

#: The pinned open_pdks commit every site fetched before the composite action
#: (re-verified in the workflows at the time of #5658).
PINNED_COMMIT = "f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7"

#: Path 2's site: the one job that runs `ciel enable` inline (issues #8443,
#: #8475), named so a drift in either direction fails with the job named.
CROSS_CHECK_WORKFLOW = "ci.yml"
CROSS_CHECK_JOB = "native-extraction-cross-check"

#: Everything that can change the inline site's `~/.ciel` payload, and so
#: must reach its cache key (the #5658 rule, one site over).
CROSS_CHECK_PAYLOAD_INPUTS = (
    "CIEL_VERSION",
    "OPEN_PDKS_COMMIT",
    "SKY130_LIBS",
    "GF180MCU_LIBS",
)
CROSS_CHECK_STORE_PATH = "~/.ciel"
CROSS_CHECK_KEY_STEP = "pdk-key"
CROSS_CHECK_RESTORE_STEP = "pdk-cache"
CROSS_CHECK_DERIVED_KEY = "${{ steps.pdk-key.outputs.key }}"
SAVE_ON_MAIN_GUARD = "github.ref == 'refs/heads/main'"

#: The klayout-runset LVS suites the cross-check job runs next to its
#: native-deck files (issue #9030). Both skip without the `klayout` binary,
#: which no other PDK-provisioning job installs.
CROSS_CHECK_RUNSET_SUITES = (
    "tests/test_lvs_runset_name_binding.py",
    "tests/test_lvs_runset_abstract.py",
)
#: The native-oracle tests of the gf180mcu sibling modules that back the
#: agreement verdicts in the gf180mcu cross-check module's verdict set
#: (issues #9433, #9439). Node ids, not whole files: each module also
#: carries tests with skipifs of its own (the installed-ngspice-models one
#: in test_gf180mcu_ppolyf_6p0.py) that this job does not gate on. The
#: unsalicided-resistor id is parametrized over `npolyf_u`, `nplus_u` and
#: `pplus_u`, so the bare id runs all three rows.
CROSS_CHECK_SIBLING_NATIVE_ORACLES = (
    "tests/test_gf180mcu_ppolyf_6p0.py::test_class_and_r_agree_with_native_runset",
    "tests/test_gf180mcu_ppolyf_dw_lvs.py::test_enclosed_body_agrees_with_native_runset",
    "tests/test_gf180mcu_ppolyf_dw_lvs.py::test_boundary_sweep_agrees_with_native_runset",
    "tests/test_gf180mcu_ppolyf_dw_lvs.py::test_well_connectivity_agrees_with_native_runset",
    "tests/test_extract_gf180mcu_unsalicided_resistors.py::test_r_and_w_match_the_native_deck",
)
CROSS_CHECK_PYTEST_STEP = "Run the native-deck cross-check tests"
CROSS_CHECK_NO_SKIP_STEP = "Assert the cross-checks actually ran (no silent skip)"
#: Both forms a `-rs` pytest log reports a skip in: the summary entry and the
#: tally. Must stay equal to the guard's own grep in ci.yml.
SKIPPED_LOG_FORMS = r"^SKIPPED \[|[0-9]+ skipped"


def _read(path: Path) -> str:
    return path.read_text()


def _yaml(path: Path) -> dict:
    return yaml.safe_load(_read(path))


def _cross_check_job() -> dict:
    return _yaml(WORKFLOWS / CROSS_CHECK_WORKFLOW)["jobs"][CROSS_CHECK_JOB]


def _step(job: dict, step_id: str) -> dict:
    matches = [step for step in job["steps"] if step.get("id") == step_id]
    assert len(matches) == 1, f"expected exactly one step id: {step_id}"
    return matches[0]


def _step_by_name(job: dict, name: str) -> dict:
    matches = [step for step in job["steps"] if step.get("name") == name]
    assert len(matches) == 1, f"expected exactly one step named: {name}"
    return matches[0]


def _pytest_files(run: str) -> set[str]:
    """Every test file a pytest invocation names, node ids reduced to files,
    shell comments excluded."""
    return {node.split("::", 1)[0] for node in pytest_node_ids(run)}


def _pdk_store_cache_steps(job: dict, uses_prefix: str) -> list[dict]:
    """The job's `actions/cache*` steps whose path is the inline PDK store."""
    return [
        step
        for step in job["steps"]
        if str(step.get("uses", "")).startswith(uses_prefix)
        and (step.get("with") or {}).get("path") == CROSS_CHECK_STORE_PATH
    ]


def _jobs_running_ciel_enable(workflow: dict) -> list[str]:
    """Job ids whose own steps run `ciel enable`; a `uses:` of a composite
    action does not count, since that is the sanctioned path."""
    return [
        job_id
        for job_id, job in (workflow.get("jobs") or {}).items()
        if any(
            "ciel enable" in str(step.get("run", ""))
            for step in (job.get("steps") or [])
        )
    ]


def _call_sites(workflow: str) -> list[str]:
    """Each `uses:` step block of the composite action in one workflow.

    A block runs from its `- name:`/`- id:`/`- uses:` line to the next
    sibling step or end of file, mirroring test_artifact_determinism.py's
    block-scoped-assertion style.
    """
    blocks: list[str] = []
    for match in re.finditer(r"^(?=      - )", workflow, re.MULTILINE):
        blocks.append(workflow[match.start() :])
    return [
        block.split("\n      - ", 1)[0]
        for block in blocks
        if "./.github/actions/setup-sky130a-pdk" in block.split("\n      - ", 1)[0]
    ]


def test_composite_action_exists() -> None:
    assert ACTION.is_file(), f"missing {ACTION.relative_to(REPO_ROOT)}"


def test_action_cache_key_folds_in_the_library_slug() -> None:
    """The one assertion that makes the collision structurally impossible:
    the cache key must be derived from the library list, not a constant."""
    text = _read(ACTION)
    keys = [
        line.strip() for line in text.splitlines() if line.strip().startswith("key:")
    ]
    assert len(keys) == 1, f"expected exactly one cache key in the action, got {keys}"
    assert "inputs.pdk-commit" in keys[0] or PINNED_COMMIT in keys[0], (
        f"key does not carry the pinned commit: {keys[0]}"
    )
    assert "steps.libs-slug.outputs.slug" in keys[0], (
        f"key does not embed the library slug (issue #5658's fix): {keys[0]}"
    )
    # ...the pinned commit reaches the key through the input's default, so a
    # silent default drift would silently move every consumer's cache.
    commit_default = re.search(r"pdk-commit:.*?default:\s*(\S+)", text, re.DOTALL)
    assert commit_default is not None, "pdk-commit input has no default"
    assert commit_default.group(1) == PINNED_COMMIT, commit_default.group(1)
    # ...and the slug must actually be a function of the libs input.
    slug_step = re.search(
        r"id: libs-slug.*?run:.*?\n(.*?)(?=\n      - |\Z)", text, re.DOTALL
    )
    assert slug_step is not None, "action has no libs-slug step"
    assert "inputs.libs" in slug_step.group(1), (
        "libs-slug is not derived from the libs input"
    )


def test_action_defaults_to_the_device_models_only_library_list() -> None:
    text = _read(ACTION)
    default = re.search(r"^\s+default:\s*(\S+)", text, re.MULTILINE)
    assert default is not None, "libs input has no default"
    assert default.group(1) == "sky130_fd_pr", default.group(1)


def test_action_fetch_is_gated_on_cache_miss() -> None:
    """Preserves the inline triple's cache-miss gate. Composite-action steps
    cannot carry `timeout-minutes` (the runner rejects the manifest with
    "Unexpected value 'timeout-minutes'" -- observed live on the first
    equiv-canary dispatch), so the 20-minute fetch cap the triples carried
    lives on the `uses:` step at each call site instead (asserted below)."""
    text = _read(ACTION)
    fetch = re.search(r"- name: Fetch full sky130A PDK.*?(?=\Z)", text, re.DOTALL)
    assert fetch is not None, "action has no fetch step"
    body = fetch.group(0)
    assert "steps.pdk-cache.outputs.cache-hit != 'true'" in body, (
        "fetch step is not gated on a cache miss"
    )
    assert not re.search(r"^\s*timeout-minutes:", body, re.MULTILINE), (
        "composite steps must not carry timeout-minutes (runner rejects it)"
    )
    assert "ciel enable --pdk-family sky130" in body
    assert PINNED_COMMIT in body or "inputs.pdk-commit" in body


def test_every_call_site_carries_the_20_minute_cap() -> None:
    """The fetch cap the inline triples carried (`timeout-minutes: 20` on the
    fetch step) must survive at every call site."""
    expected: dict[str, int] = {**DEVICE_MODEL_SITES, **{k: 1 for k in SC_HD_CONSUMERS}}
    for name in expected:
        workflow = _read(WORKFLOWS / name)
        calls = _call_sites(workflow)
        assert calls, f"{name} has no setup-sky130a-pdk call site"
        for call in calls:
            assert re.search(r"^ +timeout-minutes: 20$", call, re.MULTILINE), (
                f"{name}: setup-sky130a-pdk call site lost the 20-minute cap"
            )


def test_action_has_no_restore_keys_fallback() -> None:
    """A restore-keys fallback would let a device-models-only entry satisfy a
    std-cell request and silently reintroduce the collision through the
    restore path (issue #5658). The inline triple had none either."""
    cache_step = re.search(
        r"- name: Cache full sky130A PDK.*?(?=\n      - |\Z)",
        _read(ACTION),
        re.DOTALL,
    )
    assert cache_step is not None
    # Match the mapping key, not prose (the step's comment says "do not add
    # restore-keys").
    assert not re.search(r"^\s*restore-keys:", cache_step.group(0), re.MULTILINE), (
        "cache step carries a restore-keys fallback"
    )


def test_no_workflow_defines_its_own_pdk_cache_key() -> None:
    """The composite action is the single source of the sky130A PDK cache
    key. A workflow that still carries an inline `sky130A-ciel` key is a
    site the migration missed -- the exact copy-paste drift #5658 fixes."""
    offenders: list[str] = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        if "sky130A-ciel" in _read(path):
            offenders.append(path.name)
    assert not offenders, (
        f"workflows still defining an inline sky130A PDK cache key: {offenders}"
    )


def test_every_pdk_provisioning_site_calls_the_composite_action() -> None:
    """Seven sites across five workflows, each keeping the pdk-cache step id."""
    expected: dict[str, int] = {**DEVICE_MODEL_SITES, **{k: 1 for k in SC_HD_CONSUMERS}}
    for name, count in expected.items():
        workflow = _read(WORKFLOWS / name)
        calls = _call_sites(workflow)
        assert len(calls) == count, (
            f"{name}: expected {count} setup-sky130a-pdk sites, found {len(calls)}"
        )
        for call in calls:
            assert CALL_SITE_ID in call, f"{name}: call site lost `{CALL_SITE_ID}`"


def test_std_cell_consumers_request_both_library_families() -> None:
    for name in SC_HD_CONSUMERS:
        workflow = _read(WORKFLOWS / name)
        calls = _call_sites(workflow)
        assert calls, f"{name} has no setup-sky130a-pdk call site"
        for call in calls:
            assert BOTH_LIBS in call, (
                f"{name}: std-cell consumer does not request both library "
                f"families ({BOTH_LIBS!r} missing)"
            )


def test_device_model_sites_stay_device_models_only() -> None:
    """The sim canaries must not silently grow a standard-cell dependency (a
    multi-GB payload change hiding in a `with:` would also change what their
    cache entry means for every other consumer of that key)."""
    for name in DEVICE_MODEL_SITES:
        workflow = _read(WORKFLOWS / name)
        calls = _call_sites(workflow)
        assert calls, f"{name} has no setup-sky130a-pdk call site"
        for call in calls:
            assert "sky130_fd_sc_hd" not in call, (
                f"{name}: device-models-only site now requests sky130_fd_sc_hd"
            )


def test_cross_check_pins_equal_the_composite_action_defaults() -> None:
    """The mechanical form of ci.yml's "a bump there is a bump here". Without
    it, bumping the action's pin fails
    `test_action_cache_key_folds_in_the_library_slug` until PINNED_COMMIT is
    updated, while the cross-check job silently keeps cross-checking the
    curated decks against the OLD open_pdks build -- the drift #8443 exists
    to prevent, one level up (issue #8475)."""
    inputs = _yaml(ACTION)["inputs"]
    env = _cross_check_job()["env"]
    assert env["OPEN_PDKS_COMMIT"] == inputs["pdk-commit"]["default"] == PINNED_COMMIT
    # str() both sides: the runner hands env values over as strings, and an
    # unquoted `2.7` default would parse as a float while the env stays "2.7".
    assert str(env["CIEL_VERSION"]) == str(inputs["ciel-version"]["default"])


def test_cross_check_steps_read_the_pins_from_the_job_env() -> None:
    """The pin link is only live if the steps consume the env. A step that
    hardcoded a commit or `ciel==X` would keep the old pin after both the env
    and the action were bumped, with the test above still green."""
    runs = [str(step.get("run", "")) for step in _cross_check_job()["steps"]]
    enables = [run for run in runs if "ciel enable" in run]
    assert enables, "cross-check job no longer runs `ciel enable`"
    for run in enables:
        assert re.search(r"\$\{?OPEN_PDKS_COMMIT\b", run), run
        assert not re.search(r"\b[0-9a-f]{40}\b", run), f"hardcoded commit: {run}"
    installs = [run for run in runs if "ciel==" in run]
    assert installs, "cross-check job no longer installs ciel"
    for run in installs:
        assert re.search(r"\$\{?CIEL_VERSION\b", run), run
        assert not re.search(r"ciel==\d", run), f"hardcoded ciel version: {run}"


def test_cross_check_is_the_only_inline_ciel_enable_site() -> None:
    """Every `ciel enable` in `.github/` is accounted for: the composite
    action, and ci.yml's cross-check job. A second inline site would be a
    provisioning path with no pin link, no cache-key invariant and no fetch
    cap, landing unguarded -- `test_no_workflow_defines_its_own_pdk_cache_key`
    greps only `sky130A-ciel` and the call-site dict above is a fixed list,
    so neither would notice (issue #8475)."""
    inline: dict[str, list[str]] = {}
    for path in sorted(WORKFLOWS.glob("*.yml")):
        jobs = _jobs_running_ciel_enable(_yaml(path))
        if jobs:
            inline[path.name] = jobs
    assert inline == {CROSS_CHECK_WORKFLOW: [CROSS_CHECK_JOB]}
    # ...and among composite actions, only setup-sky130a-pdk may run ciel.
    running_ciel = sorted(
        path.parent.name
        for path in ACTIONS_DIR.glob("*/action.yml")
        if "ciel enable" in _read(path)
    )
    assert running_ciel == [ACTION_DIR.name]


def test_cross_check_cache_key_folds_in_every_payload_input() -> None:
    """#5658's rule, one site over: the inline store holds both families, so
    its key must be a function of everything that can change what it holds
    -- and the restore/save steps must consume that derived key, not a
    literal that could drift from it."""
    job = _cross_check_job()
    run = _step(job, CROSS_CHECK_KEY_STEP)["run"]
    assert "key=pdks-ciel-" in run
    for var in CROSS_CHECK_PAYLOAD_INPUTS:
        assert re.search(rf"\$\{{?{var}\b", run), f"cache key does not embed ${var}"
    restores = _pdk_store_cache_steps(job, "actions/cache/restore@")
    saves = _pdk_store_cache_steps(job, "actions/cache/save@")
    assert restores and saves, "cross-check job lost its PDK-store cache steps"
    for step in [*restores, *saves]:
        assert step["with"]["key"] == CROSS_CHECK_DERIVED_KEY


def test_cross_check_pdk_cache_has_no_restore_keys_and_saves_only_on_main() -> None:
    """The two guards the composite action has (see
    `test_action_has_no_restore_keys_fallback` and the uv-cache note above
    ci.yml's `jobs:` key): no `restore-keys`, which would let a stale-key
    entry satisfy this payload, and no save off `refs/heads/main`, which
    would write a `pdks-ciel-...` entry per PR branch into a pool that sits
    at its 10 GB LRU cap (issue #8475). The combined `actions/cache` would
    do exactly that, so it must not appear either."""
    job = _cross_check_job()
    restores = _pdk_store_cache_steps(job, "actions/cache/restore@")
    assert [step.get("id") for step in restores] == [CROSS_CHECK_RESTORE_STEP]
    for step in restores:
        assert "restore-keys" not in (step.get("with") or {})
    saves = _pdk_store_cache_steps(job, "actions/cache/save@")
    assert len(saves) == 1, "expected exactly one PDK-store save step"
    for step in saves:
        assert SAVE_ON_MAIN_GUARD in str(step.get("if")), step.get("if")
    assert _pdk_store_cache_steps(job, "actions/cache@") == []


def test_cross_check_job_runs_the_klayout_runset_suites() -> None:
    """Issue #9030. Both suites skip without the `klayout` binary and the
    `test` job has none (the wheel ships no CLI), so a suite missing from
    this step is collected-and-skipped on every leg while every job stays
    green -- how a red name-binding test reached main unnoticed."""
    run = _step_by_name(_cross_check_job(), CROSS_CHECK_PYTEST_STEP)["run"]
    missing = set(CROSS_CHECK_RUNSET_SUITES) - _pytest_files(run)
    assert not missing, (
        f"Add to the {CROSS_CHECK_JOB} job's `{CROSS_CHECK_PYTEST_STEP}` step: "
        f"{sorted(missing)}"
    )


def test_cross_check_job_runs_the_gf180mcu_sibling_native_oracles() -> None:
    """Issues #9433, #9439. The verdict set in
    test_lvs_native_extraction_cross_check_gf180mcu.py cites these tests as
    the agreement evidence for `ppolyf_u_1k_6p0`, the two `ppolyf_u_*_dw`
    resistors and the three unsalicided resistors (`npolyf_u`, `nplus_u`,
    `pplus_u`), but they live in sibling modules. A node id missing from this
    step is skipif-skipped on every leg (no `klayout` binary, no gf180mcuD)
    while the verdict keeps claiming an agreement CI never ran -- the #8443
    hole reopening at the edges. Compared as whole node ids: a whole-file
    entry would also collect those modules' other skipif tests. Node ids are
    read outside shell comments, so one left only in a ``#`` line does not
    count."""
    run = _step_by_name(_cross_check_job(), CROSS_CHECK_PYTEST_STEP)["run"]
    listed = pytest_node_ids(run)
    missing = set(CROSS_CHECK_SIBLING_NATIVE_ORACLES) - listed
    assert not missing, (
        f"Add to the {CROSS_CHECK_JOB} job's `{CROSS_CHECK_PYTEST_STEP}` step: "
        f"{sorted(missing)}"
    )


def test_cross_check_no_skip_guard_reads_the_pytest_log() -> None:
    """The runset suites have no step of their own: the job's no-skip guard
    is the only thing turning their skip into a red job, so it must keep
    reading the log the pytest step writes and keep matching both skip
    forms."""
    job = _cross_check_job()
    logs = re.findall(
        r"\|\s*tee\s+(\S+\.log)", _step_by_name(job, CROSS_CHECK_PYTEST_STEP)["run"]
    )
    guard = _step_by_name(job, CROSS_CHECK_NO_SKIP_STEP)["run"]
    assert len(logs) == 1, f"pytest step must tee exactly one log, found {logs}"
    assert logs[0] in guard, f"guard no longer reads {logs[0]}"
    assert SKIPPED_LOG_FORMS in guard, "guard no longer matches both skip forms"


def test_cross_check_gf180mcu_libs_cover_the_runset_suites_library() -> None:
    """`_foundry()` in test_lvs_runset_abstract.py resolves `libs.ref/<lib>`
    itself and skips when the library is absent, so every library the runset
    suites name has to be in the job's GF180MCU_LIBS or they skip in CI."""
    named = {
        library
        for suite in CROSS_CHECK_RUNSET_SUITES
        for library in re.findall(
            r"libs\.ref/([A-Za-z0-9_]+)", _read(REPO_ROOT / suite)
        )
    }
    assert named, "the runset suites name no libs.ref library"
    libs = set(_cross_check_job()["env"]["GF180MCU_LIBS"].split())
    missing = named - libs
    assert not missing, f"Add to {CROSS_CHECK_JOB}'s GF180MCU_LIBS: {sorted(missing)}"
