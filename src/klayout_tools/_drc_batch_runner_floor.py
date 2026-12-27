"""Runner-version floors of ``klt drc --backend batch`` request fields (issue
#11421).

The runner executes ``request.json`` with its own ``klt``, and the
runner-version gate compares major.minor only -- so a field whose meaning the
submitting client's klt gave it in a later patch release can mean something
else on an older runner within the same minor. The first such field is the
sky130A ``feol`` opt-in (issue #9294): from klt 0.10.1 ``--deck-var
feol=true`` selects ``sky130A_mr.drc``, and a 0.10.0 runner runs
``sky130A.lydrc`` instead, whose FEOL section is a constant ``false`` --
silently, unless the caller pinned the deck hash.
:data:`pdk_native_drc.OPT_IN_SIBLING_DECKS` declares each field's floor;
this module turns a request's use of one into two refusals, neither of
which lets ``klayout`` start:

* :func:`submit_refusal` -- before any S3 write, when the image pointer
  published the runner's klt version.
* :func:`preflight_script` -- shell the client generates into the job
  command, so it needs nothing of the runner's klt but ``--version``. It is
  the check that holds when the pointer was unreadable at submit.

A prerelease of the minimum version can predate the opt-in. For example,
``0.10.1.devN`` is below a ``0.10.1`` floor, while ``0.10.2.devN`` meets it.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Mapping
from typing import Any, NamedTuple

from . import sim_batch
from .pdk_native_drc import OPT_IN_OFF_VALUES, OPT_IN_SIBLING_DECKS
from .sim_batch import BATCH_RUNNER_FEATURE_CODE

#: The release segment of a klt version string: ``major.minor[.patch]``.
_RELEASE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")

# Bash and Python both match this against the lower-case klt version. Local
# labels (+...) and post releases belong to or follow the tagged release.
_PRERELEASE = r"^[0-9]+([.][0-9]+)*[._-]?(a|b|c|rc|pre|dev)"


def _version_key(version: object) -> tuple[int, int, int, bool] | None:
    """Order klt builds by major, minor and patch, with prereleases first."""
    if not isinstance(version, str) or not (match := _RELEASE.match(version)):
        return None
    major, minor, patch = (int(part) if part else 0 for part in match.groups())
    return (major, minor, patch, re.match(_PRERELEASE, version.lower()) is None)


class Floor(NamedTuple):
    """A request field's use, and the klt release that first honours it."""

    what: str  # the field, as the flag that set it
    since: str  # the first klt release whose `klt drc` gives it that meaning
    variant: str
    sibling: str

    @property
    def key(self) -> tuple[int, int, int, bool]:
        release = _version_key(self.since)
        assert release is not None, self.since
        return release


#: Stands for the runner's ``klt --version`` string, which only the runner's
#: shell knows.
_RUNNER = "@RUNNER@"


def request_floors(request: Mapping[str, Any]) -> list[Floor]:
    """Every floored field ``request`` uses, judged from its fields alone:
    the submitting host need not have the PDK installed. An opt-in applies
    only where the native resolution runs (``klayout`` / ``both``), for the
    ``pdk`` variant that declares it, with no explicit ``deck_file`` (which
    wins over every selection) and with the global set to something other
    than its off values."""
    if request.get("engine") not in ("klayout", "both") or request.get("deck_file"):
        return []
    entry = OPT_IN_SIBLING_DECKS.get(request.get("pdk"))  # type: ignore[arg-type]
    deck_vars = request.get("deck_vars")
    if entry is None or not isinstance(deck_vars, Mapping):
        return []
    value = deck_vars.get(entry["global"])
    if value is None or str(value).lower() in OPT_IN_OFF_VALUES:
        return []
    return [
        Floor(
            what=f"--deck-var {entry['global']}={value}",
            since=entry["since"],
            variant=request["pdk"],
            sibling=entry["sibling"],
        )
    ]


def _refusal(floors: list[Floor], cause: str, outcome: str) -> str:
    """The refusal for ``floors``: what the request asks for, the klt release
    it needs (the highest floor binds), why the runner cannot be trusted with
    it (``cause``) and what happened instead (``outcome``)."""
    selects = " and ".join(
        f"{floor.what} selects the PDK-native deck {floor.sibling} for {floor.variant}"
        for floor in floors
    )
    since = max(floors, key=lambda floor: floor.key).since
    return (
        f"{selects}, which needs klt {since} or newer; {cause} -- {outcome} "
        f"(rebuild the runner image from klt {since}+, or run with "
        "--backend local)"
    )


def submit_refusal(
    request: Mapping[str, Any], images: list[dict[str, Any]] | None
) -> str | None:
    """Why the published runner ``images`` cannot run ``request``, or ``None``
    to go on: no floored field is used, no image was published, or one of
    their versions is unreadable -- the runner-side gate then decides, as it
    always does when the pointer could not be read."""
    floors = request_floors(request)
    if not floors or not images:
        return None
    needed = max(floor.key for floor in floors)
    for image in images:
        key = _version_key(image.get("klt_version"))
        if key is None or key >= needed:
            return None
    published = "; ".join(
        f"pdk {image.get('pdk')}, region {image.get('region')} running klt "
        f"{image.get('klt_version')}"
        + (f" from ref {image['klt_ref']}" if image.get("klt_ref") else "")
        for image in images
    )
    return _refusal(
        floors,
        "the batch image pointer publishes the fleet runner image for "
        + published
        + ", which predates the selection and would run a different deck "
        "without it",
        "the request was not submitted and no instance was launched",
    )


def _refusal_report(floors: list[Floor], cause: str) -> str:
    return json.dumps(
        {
            "schema_version": 1,
            "error": {
                "command": "drc",
                "code": BATCH_RUNNER_FEATURE_CODE,
                "message": _refusal(floors, cause, "DRC was not run"),
            },
        }
    )


def preflight_script(request: Mapping[str, Any]) -> str:
    """The job command's floor gate for ``request`` (ends in ``"; "``), or
    ``""`` when no floored field is used. It follows the runner-version
    preflight and reads its ``$rv`` (the runner's ``klt --version``) and
    ``$rfull`` (its release segment). A runner below a floor gets a ``klt
    drc`` error envelope in ``report.json`` naming the field, its own version
    and the required one, and the job exits 1 before ``klt drc`` starts. A
    runner version that could not be read is refused the same way: nothing
    vouches that it makes the selection."""
    floors = request_floors(request)
    if not floors:
        return ""
    too_old = _refusal_report(
        floors,
        "the fleet runner's klt " + _RUNNER + " predates the selection and "
        "would run a different deck without it",
    )
    # The preflight has restricted $rv to JSON-safe characters. Substitute
    # it after serializing, at the marker following all request-supplied text.
    head, _, tail = too_old.rpartition(_RUNNER)
    unreadable = _refusal_report(
        floors,
        "the fleet runner's klt version could not be established, so "
        "nothing vouches that it makes the selection",
    )
    report = f'"$EDA_OUTPUT_DIR/{sim_batch.BATCH_REPORT_FILENAME}"'
    major, minor, patch, _ = max(floor.key for floor in floors)
    needed = (major * 10**6 + minor) * 10**6 + patch
    return (
        "freport=; "
        f'if [ -z "$rfull" ]; then freport={shlex.quote(unreadable)}; '
        'else IFS=. read -r f1 f2 f3 _ <<<"$rfull"; '
        "rk=$(( (10#${f1:-0} * 1000000 + 10#${f2:-0}) * 1000000 "
        "+ 10#${f3:-0} )); "
        f'if [[ "$rk" -lt {needed} || ( "$rk" -eq {needed} && '
        f"$(printf '%s' \"$rv\" | tr '[:upper:]' '[:lower:]') =~ {_PRERELEASE} ) ]]; "
        f'then freport={shlex.quote(head)}"$rv"{shlex.quote(tail)}; fi; fi; '
        'if [ -n "$freport" ]; then '
        f"printf '%s\\n' \"$freport\" | tee {report} >&2; exit 1; fi; "
    )
