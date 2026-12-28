"""The resume fingerprint keys the Monte Carlo drawn seeds (issue #8390).

Corner IDs carry no seeds, so before this fix two MC requests differing only
in ``monte_carlo.seed`` shared one fingerprint. Then ``checkpoint.json``
reuse, the ``--resume`` harvest of a retained shard map and ``--attach <map>``
could all hand back samples drawn from the other seed. Each path below has a
changed-seed case and a same-seed control, so a refusal can only come from
the seed. The non-MC golden fingerprint, computed on ``origin/main`` @
``1258a9ad2`` before the fix, shows that legacy checkpoints and maps still
match."""

from __future__ import annotations

import json

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.sim_checkpoint_file import INIT_KEYED
from test_sim_batch_async import _attach_shards
from test_sim_batch_resume_harvest import _harvest, _harvest_fixture

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

#: ``_fp(_base())`` on ``origin/main`` @ ``1258a9ad2`` (pre-#8390). A non-MC
#: request must keep it, so its existing checkpoint and shard map stay valid.
LEGACY_NON_MC_FINGERPRINT = (
    "5d4f62d4456cf776dedea470b0d6a26c1a24d6f6db18b8a6b482b94e1608a09f"
)
#: ``_fp(_mc(seed=42))`` on the same pre-#8390 commit. It was also the
#: seed-43 value, which is the bug. An MC checkpoint written then stops
#: matching once (the accepted cost in the issue).
LEGACY_MC_SEED42_FINGERPRINT = (
    "2bc1ac7a52f85a098955f052e09428105aa3d46512972ecf67b0f004e93c7077"
)
_BODY = "* golden\nR1 a 0 1k\n.end\n"


@pytest.fixture
def body(tmp_path):
    path = tmp_path / "body.cir"
    path.write_text(_BODY)
    return str(path)


def _base():
    return sim.expand_corners({"temperature_c": [27, 85]}, [])


def _mc(seed=42, **extra):
    points, _ = sim._expand_monte_carlo(
        _base(), {"n": 3, "seed": seed, "vary": "both", **extra}
    )
    return points


def _fp(body, points):
    return sim._checkpoint_fingerprint(
        netlist_path=body,
        models_lib=None,
        analysis={"type": "op"},
        measurements_spec=[],
        corner_points=points,
        timeout_s=1.0,
        engine="ngspice",
    )


# --- the fingerprint itself -------------------------------------------------


def test_fingerprint_differs_for_a_changed_seed(body):
    assert _fp(body, _mc(42)) != _fp(body, _mc(43))


def test_fingerprint_is_stable_for_the_same_seed(body):
    assert _fp(body, _mc(42)) == _fp(body, _mc(42))


def test_fingerprint_differs_for_sequential_vs_derived_at_one_seed(body):
    derived = _fp(body, _mc(42, seed_mode="derived"))
    sequential = _fp(body, _mc(42, seed_mode="sequential"))
    assert derived != sequential


@pytest.mark.parametrize("scope", ["shared", "point", "per_corner"])
def test_fingerprint_differs_for_a_changed_seed_under_every_scope(body, scope):
    assert _fp(body, _mc(42, seed_scope=scope)) != _fp(body, _mc(43, seed_scope=scope))


def test_non_mc_fingerprint_is_unchanged_from_before_the_fix(body):
    assert _fp(body, _base()) == LEGACY_NON_MC_FINGERPRINT


def test_existing_mc_fingerprint_is_invalidated_once(body):
    assert _fp(body, _mc(42)) != LEGACY_MC_SEED42_FINGERPRINT


# --- checkpoint.json reuse ---------------------------------------------------


def _write_checkpoint(tmp_path, fingerprint, points, **fields):
    path = tmp_path / "checkpoint.json"
    completed = {
        p.corner_id: {"corner_id": p.corner_id, "status": "pass"} for p in points
    }
    path.write_text(
        json.dumps(
            {
                "fingerprint": fingerprint,
                "completed": completed,
                "engine_version": "46",
                **(fields or {INIT_KEYED: True}),
            }
        )
    )
    return str(path)


def test_checkpoint_from_another_seed_reuses_no_corner(tmp_path, body):
    """A seed-42 checkpoint resumed by a seed-43 request is treated as absent
    (the documented checkpoint behaviour on any fingerprint mismatch): no
    seed-42 sample is reused."""
    path = _write_checkpoint(tmp_path, _fp(body, _mc(42)), _mc(42))

    reused, version, _ = sim.restore_checkpoint(path, _fp(body, _mc(43)))

    assert reused == {}
    assert version is None


def test_checkpoint_from_the_same_seed_is_reused(tmp_path, body):
    """Control for the case above: only the seed differs between them."""
    path = _write_checkpoint(tmp_path, _fp(body, _mc(42)), _mc(42))

    reused, version, _ = sim.restore_checkpoint(path, _fp(body, _mc(42)))

    assert set(reused) == {p.corner_id for p in _mc(42)}
    assert version == "46"


def test_legacy_non_mc_checkpoint_is_still_reused(tmp_path, body):
    """One that names its request: it predates the init-line marker (#11270)."""
    path = _write_checkpoint(
        tmp_path, LEGACY_NON_MC_FINGERPRINT, _base(), request_sha256="same"
    )

    reused, _, _ = sim.restore_checkpoint(
        path, _fp(body, _base()), request_sha256="same"
    )

    assert set(reused) == {p.corner_id for p in _base()}


def test_legacy_non_mc_shard_map_still_opens_for_resume(tmp_path, body):
    (tmp_path / sb.BATCH_SHARDS_FILENAME).write_text(
        json.dumps(
            {
                "schema_version": 1,
                "fingerprint": LEGACY_NON_MC_FINGERPRINT,
                "hosts": 1,
                "shards": [{"index": 0, "job_id": "klt-sim-a", "units_sha256": "aa"}],
            }
        )
    )

    manifest = sb._ShardManifest.open(
        str(tmp_path), _fp(body, _base()), hosts=1, resume=True
    )

    assert manifest.prior["0"]["job_id"] == "klt-sim-a"


# --- partial shard map: `--resume` harvest and `--attach` ---------------------


def _as_blocking_map(manifest_path, fingerprint):
    """Turn the fixture's ``--submit-only`` map into what a *blocking* seed-42
    run leaves: no ``request_sha256``, so only the fingerprint can catch a
    changed seed."""
    with open(manifest_path, encoding="utf-8") as handle:
        document = json.load(handle)
    document.pop("request_sha256", None)
    document.pop("request_sections", None)
    document["fingerprint"] = fingerprint
    with open(manifest_path, "w", encoding="utf-8") as handle:
        json.dump(document, handle)
    with open(manifest_path, "rb") as handle:
        return handle.read()


def test_resume_harvest_refuses_a_map_from_another_seed(tmp_path, monkeypatch, body):
    runner, request, payload = _harvest_fixture(tmp_path, monkeypatch)
    before = _as_blocking_map(payload["manifest_path"], _fp(body, _mc(42)))
    calls = len(runner.calls)

    with pytest.raises(sim.SimError) as err:
        _harvest(tmp_path, request, fingerprint=_fp(body, _mc(43)))

    assert err.value.code == "resume_fingerprint_mismatch"
    assert str(err.value).startswith("--resume: shard map")
    assert open(payload["manifest_path"], "rb").read() == before
    assert len(runner.calls) == calls  # refused before any S3 read


def test_resume_harvest_accepts_a_map_from_the_same_seed(tmp_path, monkeypatch, body):
    runner, request, payload = _harvest_fixture(tmp_path, monkeypatch)
    _as_blocking_map(payload["manifest_path"], _fp(body, _mc(42)))

    corners, _, environment = _harvest(
        tmp_path, request, fingerprint=_fp(body, _mc(42))
    )

    assert len(corners) == 10
    assert all(c["status"] == "pass" for c in corners)
    assert all(entry["resumed"] for entry in environment["fleet"])


def test_attach_refuses_a_map_from_another_seed_before_any_collect(
    tmp_path, monkeypatch, body
):
    runner, request, payload = _harvest_fixture(tmp_path, monkeypatch)
    before = _as_blocking_map(payload["manifest_path"], _fp(body, _mc(42)))
    calls = len(runner.calls)

    with pytest.raises(sim.SimError) as err:
        _attach_shards(
            tmp_path,
            request,
            payload["manifest_path"],
            shard_fingerprint=_fp(body, _mc(43)),
        )

    assert err.value.code == "resume_fingerprint_mismatch"
    assert open(payload["manifest_path"], "rb").read() == before
    assert len(runner.calls) == calls  # no status read, no collect


def test_attach_accepts_a_map_from_the_same_seed(tmp_path, monkeypatch, body):
    _, request, payload = _harvest_fixture(tmp_path, monkeypatch)
    _as_blocking_map(payload["manifest_path"], _fp(body, _mc(42)))

    corners, _, _ = _attach_shards(
        tmp_path,
        request,
        payload["manifest_path"],
        shard_fingerprint=_fp(body, _mc(42)),
    )

    assert len(corners) == 10
