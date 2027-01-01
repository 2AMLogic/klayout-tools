"""``options.require_model_library_closure`` (issue #12406): a request that
needs the executing host to be able to report
``environment.model_library_closure``.

A fleet runner older than the closure observation runs the job, passes the
version gate and reports ``runner_model_library_closure_status:
"unreported"`` -- found out only after the run is paid for. The option turns
that into a mandatory runner feature (``sim_batch_contract_spec``): refused
before launch when every published image predates
:data:`FIRST_RUNNER_RELEASE`, and by the job's own preflight when the worker
cannot show the capability (:data:`WORKER_PROBE`).

It requires the *capability*, not a result: a capable runner still reports
``null`` (``unconfirmed``) when it cannot walk the libraries. Runs that never
observe a closure -- deck list, command list, Xyce, SSH ``remote`` -- are
refused rather than accepted without evidence.
"""

from __future__ import annotations

from typing import Any

from .sim_errors import SimError

OPTION = "require_model_library_closure"

#: The runner-feature registry name, as refusals and reports spell it.
FEATURE = f"options.{OPTION}"

#: ``git tag --contains 090ca96d6`` lists v0.10.17 first.
FIRST_RUNNER_RELEASE = (0, 10, 17)


def declared(request: dict[str, Any]) -> bool:
    """Whether ``request`` sets the option; a non-boolean raises
    :class:`~klayout_tools.sim.SimError` rather than reading as off."""
    options = request.get("options")
    value = options.get(OPTION, False) if isinstance(options, dict) else False
    if not isinstance(value, bool):
        raise SimError(f"{FEATURE} must be a boolean (got {value!r})")
    return value


#: This feature's ``sim_batch_contract_spec`` registry row.
ROW = (FIRST_RUNNER_RELEASE, declared)


def _refuse(kind: str) -> None:
    raise SimError(
        f"{FEATURE} cannot be met by {kind}, which never observes a model "
        "library closure -- nothing was run or launched (drop the option, or "
        "use an ngspice corner request on the local, local-parallel or batch "
        "backend)"
    )


def refuse_unobservable_request(request: dict[str, Any]) -> None:
    """Refuse the request shapes that have no closure observation on any
    backend. Validates the option for every request."""
    if not declared(request):
        return
    if "decks" in request:
        _refuse("a deck-list request")
    if "commands" in request:
        _refuse("a command-list request")
    if request.get("engine") == "xyce":
        _refuse('engine "xyce"')


def refuse_unobservable_backend(request: dict[str, Any], backend: str) -> None:
    """Refuse the SSH ``remote`` backend, whose report carries no closure.
    Takes the *final* backend: a single unit under a host default runs local."""
    if backend == "remote" and declared(request):
        _refuse('the SSH "remote" backend')


# A development build can share the release segment yet predate the
# observation, and `--dry-run` takes none. Run one real local report, on a
# replay executable (no solver), and require the field -- `null` counts.
WORKER_PROBE = """(
    probe=$(mktemp -d) || exit 1
    trap 'rm -rf -- "$probe"' EXIT
    cd "$probe" || exit 1
    echo 'V1 out 0 1' > body.sp || exit 1
    cat > replay <<'KLT_CLOSURE_REPLAY' || exit 1
#!/bin/sh
case "$1" in --version|-v) echo 'ngspice-47';; esac
exit 0
KLT_CLOSURE_REPLAY
    chmod +x replay || exit 1
    cat > request.json <<'KLT_CLOSURE_REQUEST' || exit 1
{"netlist":"body.sp","analysis":{"kind":"tran","args":"1n 4n"},
 "options":{"ngspice_binary":"./replay"}}
KLT_CLOSURE_REQUEST
    klt sim request.json --backend local --format json > result.json 2>/dev/null || :
    python3 -I - <<'KLT_CLOSURE_RESULT' 2>/dev/null
import json
with open("result.json") as handle:
    environment = json.load(handle)["environment"]
raise SystemExit(0 if "model_library_closure" in environment else 1)
KLT_CLOSURE_RESULT
)"""
