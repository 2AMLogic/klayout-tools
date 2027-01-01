"""What a ``klt characterize`` request forwards into the ``options`` of the
``klt sim`` requests it generates (issues #2513, #11270, #12538).

Split out of :mod:`klayout_tools.characterize` to keep that module under its
size ceiling.
"""

from __future__ import annotations

from typing import Any

from .sim_corner_axes import validate_ngspice_options
from .sim_corners import validate_nodeset_rules
from .sim_errors import SimError
from .sim_spiceinit import validate_ngspice_init
from .sim_staging import stage_model_inputs_requested


def resolve_sim_options(spec: dict[str, Any]) -> dict[str, Any]:
    """Validate the solver aids ``options.nodeset``, ``options.ngspice_options``
    and ``options.ngspice_init`` (issue #11270) and the model staging switch
    ``options.stage_model_inputs`` (issue #12538), and return them as the
    ``options`` fragment every generated ``klt sim`` request is given.

    A cell whose testbench only finds its operating point by gmin stepping
    needs the same help ``klt sim`` already takes, and none of it was
    reachable here. Each value goes through ``klt sim``'s own validator, so
    the same shape, the same refusals and the same normalized form apply --
    up front, so a bad value is named against *this* request before any
    testbench is written or simulated.

    ``stage_model_inputs`` used to be accepted and then dropped, so an
    off-host run that asked for its own model files ran with the runner's.
    ``true`` is forwarded; ``false`` is ``klt sim``'s default and adds no key.

    Only the keys that are set are returned, so a request declaring none of
    them generates a byte-identical ``klt sim`` request. ``klt sim``
    validates each again and resolves a ``nodeset`` rule's ``match`` against
    the one corner a characterize request has.
    """
    from .characterize import CharacterizeError

    try:
        resolved = {
            "nodeset": validate_nodeset_rules(
                spec.get("nodeset"), label="request.options.nodeset"
            ),
            "ngspice_options": validate_ngspice_options(spec.get("ngspice_options")),
            "ngspice_init": list(validate_ngspice_init(spec.get("ngspice_init"))),
            "stage_model_inputs": stage_model_inputs_requested({"options": spec}),
        }
    except SimError as exc:
        # `klt sim` names the key as it sits in *its* request (`options.x`);
        # here it sits under `request.options`, like every other field this
        # command names in an error.
        text = str(exc)
        raise CharacterizeError(
            "request." + text if text.startswith("options.") else text
        ) from exc
    return {name: value for name, value in resolved.items() if value}


def merge_sim_options(target: dict[str, Any], options: dict[str, Any]) -> None:
    """Add what the characterize request forwards into one generated ``klt
    sim`` request's ``options`` (``target``), in place.

    ``osdi_preload`` (issue #2513) is already resolved to absolute paths
    against the characterize request's directory, so it means the same thing
    from the generated request's own (work) directory. The solver aids and
    ``stage_model_inputs`` are what :func:`resolve_sim_options` validated
    once, up front. A key the request did not set is not added.
    """
    if options["osdi_preload"]:
        target["osdi_preload"] = list(options["osdi_preload"])
    target.update(options.get("sim_options") or {})
