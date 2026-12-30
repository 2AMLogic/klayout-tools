"""Tests for the request-level validation `klt place-and-route --backend batch`
runs before any upload (issue #7583, `place_and_route_batch._preflight`).

`_preflight` used to gather only what the *upload* needs, so a request defect
that `--backend local` rejects (issue #7538) was packaged, submitted and only
caught inside each remote job -- N per-unit failures, paid for in fleet
capacity. It now runs the shared `_validate_request_level` first.

Reuses `test_place_and_route_batch`'s fake transport (`aws` and the launch
script are replaced, OpenROAD on this host fails the test). The invariant
every refusal asserts: **no transport call was made**.
"""

# ruff: noqa: F401, F811  (the `fake` fixture is imported from the sibling test module)

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import place_and_route, place_and_route_request, sim_batch
from klayout_tools import place_and_route_batch as par_batch
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from test_place_and_route import _make_pdk_install, _stub_openroad_success
from test_place_and_route_batch import _FakeRunner, fake
from test_place_and_route_corners import CORNERS

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: The three request shapes `--backend batch` serves: a rebuild-corner sweep
#: (the fixture's own request), a plain single unit, and the one-element
#: ``rebuild_corners`` list that takes the single-unit path.
SHAPES = {
    "sweep": None,
    "single_unit": {"corner": CORNERS[0]},
    "one_element_list": {"rebuild_corners": [CORNERS[1]]},
}

#: ``(request fields, expected diagnostic)``. The engine is checked first by
#: the validator; the others are reached only by validators *after* it, so
#: together they prove the whole validator runs, not just its head.
DEFECTS = {
    "engine": ({"engine": "siemens-tool"}, "unsupported engine 'siemens-tool'"),
    "route_clock_layers": (
        {"route_clock_layers": "met5-met1"},
        "request.route_clock_layers",
    ),
    "route_layer_adjustments": (
        {"route_layer_adjustments": {"met1-met3": 0.2, "met2": 0.1}},
        "overlapping adjustments",
    ),
    "target_stage": ({"target_stage": "nope"}, "request.target_stage"),
    "floorplan": ({"floorplan": "square"}, "request.floorplan must be a JSON object"),
    "constraints": (
        {"constraints": "fast"},
        "request.constraints must be a JSON object",
    ),
    "output_dbu_um": ({"output_dbu_um": 0}, "request.output_dbu_um"),
    "post_route_sdf": ({"post_route_sdf": True}, "post_route_sdf requires"),
    "route_pin_access": (
        {"route_pin_access": {"via_access_layer": "met9"}},
        "request.route_pin_access.via_access_layer: unknown routing layer",
    ),
    "route_pin_access_zero_count": (
        {"route_pin_access": {"min_access_points": 0}},
        "request.route_pin_access.min_access_points must be an integer "
        "in 1..2147483647",
    ),
    "route_pin_access_overflow_count": (
        {"route_pin_access": {"min_access_points": 2147483648}},
        "request.route_pin_access.min_access_points must be an integer "
        "in 1..2147483647",
    ),
    "route_detailed_iterations": (
        {"route_detailed_iterations": 65},
        "request.route_detailed_iterations must be between 0 and 64",
    ),
    "route_disable_via_gen": (
        {"route_disable_via_gen": "yes"},
        "request.route_disable_via_gen must be a boolean",
    ),
    "timing_driven_placement": (
        {"timing_driven_placement": "off"},
        "request.timing_driven_placement must be a boolean",
    ),
    "resizer_repair": (
        {"resizer_repair": 0},
        "request.resizer_repair must be a boolean",
    ),
}


def _rewrite(fake: _FakeRunner, pdk: dict | None = None, **fields) -> str:
    """Rewrite the fixture's request: ``pdk`` (when given) replaces the
    sweep's ``rebuild_corners`` selector, ``fields`` override top-level keys."""
    path = Path(fake.request_path)
    request = json.loads(path.read_text(encoding="utf-8"))
    if pdk is not None:
        request["pdk"] = {"cell_library": "sky130_fd_sc_hd", **pdk}
    request["batch"] = {"poll_interval_s": 0}
    request.update(fields)
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


def _refusal(path: str, backend: str) -> PlaceAndRouteError:
    with pytest.raises(PlaceAndRouteError) as excinfo:
        run_place_and_route(path, backend=backend)
    return excinfo.value


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("defect", DEFECTS)
def test_request_defect_is_one_error_before_the_first_transport_call(
    fake, defect, shape
):
    fields, message = DEFECTS[defect]
    path = _rewrite(fake, SHAPES[shape], **fields)

    local = _refusal(path, "local")
    batch = _refusal(path, "batch")

    assert message in str(batch)
    # The same diagnostic the local backend gives, not a batch-specific one.
    assert str(batch) == str(local)
    assert fake.calls == []
    assert fake.launched == []


def test_request_defect_wins_over_an_unresolvable_fleet_config(fake, monkeypatch):
    # Error precedence (decided in #7583): the request defect is the more
    # fundamental problem and the one fixed in the request file, so it is
    # reported before any batch-config or packaging problem.
    monkeypatch.delenv(sim_batch.BUCKET_ENV)
    path = _rewrite(fake, target_stage="nope")

    error = _refusal(path, "batch")

    assert "request.target_stage" in str(error)
    assert "job bucket" not in str(error)
    assert fake.calls == []


@pytest.mark.parametrize("shape", ["single_unit", "one_element_list"])
def test_corner_and_rebuild_corners_together_are_still_refused(fake, shape):
    pdk = {**SHAPES[shape], "corner": CORNERS[0], "rebuild_corners": [CORNERS[1]]}
    path = _rewrite(fake, pdk)

    error = _refusal(path, "batch")

    assert "mutually exclusive" in str(error)
    assert fake.calls == []


@pytest.mark.parametrize("shape", SHAPES)
def test_valid_request_submits_without_resolving_the_pdk_on_the_submitter(
    fake, monkeypatch, shape
):
    # The validator must not need anything only the worker has: with every
    # liberty/LEF lookup failing here (the `fake` fixture resolved liberties
    # at setup, so this must be patched explicitly) a valid request submits.
    path = _rewrite(fake, SHAPES[shape])

    def unavailable(*args, **kwargs):
        raise PlaceAndRouteError("PDK resolution attempted on the submitter")

    for module in (place_and_route, place_and_route_request, par_batch):
        monkeypatch.setattr(module, "_resolve_liberty", unavailable, raising=False)
    for module in (place_and_route, place_and_route_request):
        monkeypatch.setattr(module, "_resolve_lef", unavailable, raising=False)

    report = run_place_and_route(path, backend="batch")

    if shape == "sweep":
        assert len(fake.launched) == len(CORNERS)
        assert [unit["status"] for unit in report["corner_runs"]] == ["ok"] * 2
    else:
        assert len(fake.launched) == 1
        assert report["status"] == "ok"
        assert report["environment"]["backend"] == "batch"


def test_route_layer_settings_survive_each_batch_upload(fake):
    fields = {
        "route_layer_adjustments": {"met1-met5": 0.2},
        "route_clock_layers": "met3-met5",
    }
    path = _rewrite(fake, **fields)
    run_place_and_route(path, backend="batch")

    assert len(fake.launched) == len(CORNERS)
    for job_id in fake.launched:
        unit = json.loads(fake.upload(job_id, "request.json").read_text())
        assert {key: unit[key] for key in fields} == fields


def test_pin_access_settings_survive_each_batch_upload(fake):
    block = {"via_access_layer": "met1", "no_pin_access": True}
    path = _rewrite(fake, route_pin_access=block)
    run_place_and_route(path, backend="batch")

    for job_id in fake.launched:
        unit = json.loads(fake.upload(job_id, "request.json").read_text())
        assert unit["route_pin_access"] == block


def test_detailed_iteration_settings_survive_each_batch_upload(fake):
    """The route-stage bounds reach each worker's request document verbatim
    (issue #11677); the worker's own `klt place-and-route` reads them the
    way the local backend does."""
    fields = {"route_detailed_iterations": 4, "route_disable_via_gen": True}
    path = _rewrite(fake, **fields)
    run_place_and_route(path, backend="batch")

    assert len(fake.launched) == len(CORNERS)
    for job_id in fake.launched:
        unit = json.loads(fake.upload(job_id, "request.json").read_text())
        assert {key: unit[key] for key in fields} == fields


def test_pass_switches_survive_each_batch_upload(fake):
    """``timing_driven_placement``/``resizer_repair`` reach each worker's
    request document verbatim (issue #11833)."""
    fields = {"timing_driven_placement": False, "resizer_repair": False}
    path = _rewrite(fake, **fields)
    run_place_and_route(path, backend="batch")

    assert len(fake.launched) == len(CORNERS)
    for job_id in fake.launched:
        unit = json.loads(fake.upload(job_id, "request.json").read_text())
        assert {key: unit[key] for key in fields} == fields


GF180_STACK_DEPTHS = {"gf180mcuA": 3, "gf180mcuB": 4, "gf180mcuC": 5, "gf180mcuD": 5}


@pytest.mark.parametrize("variant", GF180_STACK_DEPTHS)
@pytest.mark.parametrize(
    "library", ["gf180mcu_fd_sc_mcu9t5v0", "gf180mcu_fd_sc_mcu7t5v0"]
)
@pytest.mark.parametrize(
    "field,value",
    [
        ("route_clock_layers", "Metal3-Metal5"),
        ("route_layer_adjustments", {"Metal5": 0.2}),
    ],
)
def test_gf180_layer_settings_use_selected_stack(
    fake, tmp_path, monkeypatch, variant, library, field, value
):
    for name, depth in GF180_STACK_DEPTHS.items():
        install = _make_pdk_install(tmp_path / "install", name, cell_library=library)
        tech = next(install.rglob("*.tlef"))
        tech.write_text(
            "".join(
                f"LAYER Metal{i}\n TYPE ROUTING ;\nEND Metal{i}\n"
                for i in range(1, depth + 1)
            )
        )
    path = _rewrite(
        fake,
        {"cell_library": library, "corner": CORNERS[0]},
        library={"route_layers": {"low": "Metal2", "high": "Metal3"}},
        **{field: value},
    )
    if variant in ("gf180mcuA", "gf180mcuB"):
        for backend in ("local", "batch"):
            with pytest.raises(
                PlaceAndRouteError,
                match=rf"request\.{field}: unknown routing layer 'Metal5'",
            ):
                run_place_and_route(path, backend=backend, pdk_variant=variant)
        assert not fake.calls
    else:
        _stub_openroad_success(monkeypatch, stages=("floorplan",))
        local = run_place_and_route(path, backend="local", pdk_variant=variant)
        assert local["applied"][field] == value
        batch = run_place_and_route(path, backend="batch", pdk_variant=variant)
        assert batch["status"] == "ok"
        assert len(fake.launched) == 1


@pytest.mark.parametrize(
    "variant,clock,valid",
    [
        ("gf180mcuA", "Metal3-Metal4", False),
        ("gf180mcuB", "Metal3-Metal4", True),
        ("gf180mcuB", "Metal3-Metal5", False),
        ("gf180mcuD", "Metal3-Metal5", True),
        (None, "Metal3-Metal5", True),
    ],
)
def test_batch_without_gf180_lef_checks_pinned_variant(fake, variant, clock, valid):
    path = _rewrite(
        fake,
        {"cell_library": "gf180mcu_fd_sc_mcu9t5v0", "corner": CORNERS[0]},
        route_clock_layers=clock,
    )
    if valid:
        result = run_place_and_route(path, backend="batch", pdk_variant=variant)
        assert result["status"] == "ok"
    else:
        with pytest.raises(
            PlaceAndRouteError,
            match=r"request\.route_clock_layers: unknown routing layer",
        ):
            run_place_and_route(path, backend="batch", pdk_variant=variant)
        assert not fake.calls


@pytest.mark.parametrize("installed", [True, False])
def test_batch_checks_custom_stack_when_available(fake, installed):
    path = Path(_rewrite(fake, route_clock_layers="M10-M2"))
    request = json.loads(path.read_text())
    request["pdk"] = {"cell_library": "acme_fd_sc_hd", "corner": CORNERS[0]}
    path.write_text(json.dumps(request))
    if installed:
        tech = (
            path.parent
            / "install/sky130A/libs.ref/acme_fd_sc_hd/techlef"
            / "acme_fd_sc_hd__nom.tlef"
        )
        tech.parent.mkdir(parents=True)
        tech.write_text(
            "LAYER M2\n TYPE ROUTING ;\nEND M2\nLAYER M10\n TYPE ROUTING ;\nEND M10\n"
        )
        assert "reversed layer range" in str(_refusal(str(path), "batch"))
        assert not fake.calls
    else:
        # Without the custom LEF, only the worker can determine stack order.
        par_batch._preflight(request, str(path.parent), None)
        assert "tech LEF" in str(_refusal(str(path), "local"))


@pytest.mark.parametrize("installed", [True, False])
def test_batch_checks_pin_access_layers_when_stack_is_known(fake, installed):
    """A pin-access layer (issue #10349) is checked wherever the routing stack
    can be known: on the submitter against a readable custom tech LEF, with
    no transport call; otherwise only the worker can know the stack, so the
    submitter defers and the worker's own validation names the field."""
    path = Path(_rewrite(fake, route_pin_access={"via_access_layer": "M9"}))
    request = json.loads(path.read_text())
    request["pdk"] = {"cell_library": "acme_fd_sc_hd", "corner": CORNERS[0]}
    path.write_text(json.dumps(request))
    if installed:
        tech = (
            path.parent
            / "install/sky130A/libs.ref/acme_fd_sc_hd/techlef"
            / "acme_fd_sc_hd__nom.tlef"
        )
        tech.parent.mkdir(parents=True)
        tech.write_text(
            "LAYER M2\n TYPE ROUTING ;\nEND M2\nLAYER M10\n TYPE ROUTING ;\nEND M10\n"
        )
        error = _refusal(str(path), "batch")
        assert (
            "request.route_pin_access.via_access_layer: unknown routing layer 'M9' "
            "(bottom to top: M2, M10)" in str(error)
        )
        assert not fake.calls
    else:
        # Without the custom LEF, only the worker can determine the stack.
        par_batch._preflight(request, str(path.parent), None)
        error = _refusal(str(path), "local")
        assert "request.route_pin_access: cannot read tech LEF" in str(error)
