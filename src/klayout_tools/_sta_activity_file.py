"""``klt sta``'s ``constraints.power_activity_file`` (issue #12032): switching
activity from a gate-level simulation's VCD, SAIF or FST file.

``klt sta`` validates and emits all its activity fields through this module,
which hands the pair and the per-pin list on to the shared
:mod:`._power_activity` (``klt place-and-route`` uses that one directly).

The file is read here, on the host (:mod:`._sta_activity_vcd`,
:mod:`._sta_activity_saif`, :mod:`._sta_activity_fst`), so the engine -- which
may run in a container -- never opens it. The session script carries one rate
per recorded signal and finds each design net's driver pin, which is where
``set_power_activity`` takes a value.

Rates are per clock cycle of the file, evaluated at the session's clock
period: when the file's ``clock_port`` ran at another period, every rate is
scaled by ``file period / request period``.
"""

from __future__ import annotations

import hashlib
import io
import itertools
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from typing import Any

from . import env_provenance
from ._digest import content_hash
from ._power_activity import power_activity_lines as _given_activity_lines
from ._power_activity import validate_sta_power_activity as _validate_given_activity
from ._report_verify import get_path, hash_check
from ._sta_activity_common import (
    ActivityFileError,
    FileActivity,
    canonical_name,
    scope_parts,
)
from ._sta_activity_fst import SNIFF_BYTES, is_fst, read_fst
from ._sta_activity_saif import read_saif
from ._sta_activity_vcd import read_vcd
from ._tcl import tcl_literal
from .post_route_sta_errors import PostRouteStaError

FIELD = "constraints.power_activity_file"
_KEYS = ("path", "scope")

#: The session's one line of counts: annotated, total and clock-network nets.
_COUNTS_MARKER = "KLT_STA_ACTIVITY_ANNOTATION"
_COUNTS_RE = re.compile(rf"^{_COUNTS_MARKER} (\d+) (\d+) (\d+)\s*$", re.MULTILINE)


@dataclass(frozen=True)
class ActivitySource:
    """A request's activity file, read and ready for every corner session."""

    label: str  # the path as the request wrote it
    scope: str
    envelope: dict[str, Any]  # the response's ``{path, scope}`` identity
    content_hash: str
    activity: FileActivity


def validate_activity_file(
    constraints: dict[str, Any], error: type[Exception]
) -> dict[str, str] | None:
    """The request shape ``{"path": str, "scope": str}``, or ``None`` when the
    field is omitted or ``null``."""
    value = constraints.get("power_activity_file")
    if value is None:
        return None
    if not isinstance(value, dict):
        raise error(f"{FIELD} must be an object with 'path' and 'scope'")
    unknown = sorted(set(value) - set(_KEYS), key=str)
    if unknown:
        raise error(
            f"{FIELD} has unknown key(s): {', '.join(map(str, unknown))} "
            "(allowed: path, scope)"
        )
    for key in _KEYS:
        item = value.get(key)
        if not isinstance(item, str) or not item.strip():
            raise error(f"{FIELD}.{key} must be a non-empty string")
    if not scope_parts(value["scope"]):
        raise error(f"{FIELD}.scope must name the DUT's scope, e.g. 'tb/dut'")
    return {"path": value["path"], "scope": value["scope"]}


def validate_sta_power_activity(
    constraints: dict[str, Any], error: type[Exception]
) -> dict[str, Any] | None:
    """``klt sta``'s power-activity request: what
    :func:`._power_activity.validate_sta_power_activity` returns for the
    global pair or the per-pin list, or ``{"file": {path, scope}}``.

    The file is rejected together with either of those: the engine ignores
    every per-net value once a global pair is set, and a file and hand-listed
    pins would compete for the same driver pins.
    """
    given = _validate_given_activity(constraints, error)
    source = validate_activity_file(constraints, error)
    if source is None:
        return given
    if given is not None:
        other = "power_activity_pins" if "pins" in given else "power_activity"
        raise error(
            f"constraints.{other} and {FIELD} are mutually exclusive: the file "
            "supplies the activity of the nets it records -- give one or the "
            "other"
        )
    return {"file": source}


def power_activity_lines(
    power_activity: dict[str, Any] | None, clock_period_ns: float | None = None
) -> list[str]:
    """The session's activity commands for whichever field the request gave.
    Only a loaded file needs ``clock_period_ns``."""
    if power_activity and "file" in power_activity:
        assert clock_period_ns is not None
        return activity_file_lines(power_activity["file"], clock_period_ns)
    return _given_activity_lines(power_activity)


class _DigestingReader(io.RawIOBase):
    """Digests every byte read through it, so the recorded hash is of exactly
    what the parser saw, even if the path is replaced meanwhile."""

    def __init__(self, raw: io.FileIO) -> None:
        self._raw = raw
        self.sha256 = hashlib.sha256()

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        count = self._raw.readinto(buffer) or 0
        self.sha256.update(memoryview(buffer)[:count])
        return count


def read_activity_file(path: str, scope: str, clock: str) -> tuple[FileActivity, str]:
    """Read ``path`` as VCD, SAIF or FST, told apart by its first bytes, and
    return it with the ``sha256:`` digest of the bytes parsed.

    Raises :class:`ActivityFileError` (or ``OSError``) when it is none of
    them, is malformed, lacks ``scope``, holds no known signal value under it
    or gives one name to signals with different activity.
    """
    parts = scope_parts(scope)
    name = canonical_name(clock)
    try:
        with open(path, "rb", buffering=0) as raw:
            # Taken before peek(), which reads the first buffer, possibly the
            # whole FST. An FST rewritten between two reads is a mix of both.
            version = _file_version(raw)
            reader = _DigestingReader(raw)
            buffered = io.BufferedReader(reader)
            if is_fst(buffered.peek(SNIFF_BYTES)):
                activity = _read_fst(buffered, parts, name)
                if _file_version(raw) != version:
                    raise ActivityFileError("the file changed while it was being read")
            else:
                activity = _read_text(buffered, parts, name)
    except UnicodeDecodeError:
        raise ActivityFileError(
            "not a VCD or SAIF text file, nor an FST file"
        ) from None
    if not activity.signals:
        raise ActivityFileError(
            f"no signal under scope '{'/'.join(parts)}' ever has a 0 or 1 value"
        )
    return activity, "sha256:" + reader.sha256.hexdigest()


def _read_text(
    buffered: io.BufferedReader[_DigestingReader], scope: tuple[str, ...], clock: str
) -> FileActivity:
    """A VCD or a SAIF, told apart by the first character."""
    with io.TextIOWrapper(buffered, encoding="utf-8") as handle:
        line = ""
        for line in handle:
            if line.strip():
                break
        first = line.strip()[:1]
        if first == "$":
            return read_vcd(itertools.chain([line], handle), scope, clock)
        if first in ("(", "/"):
            return read_saif(line + handle.read(), scope, clock)
    raise ActivityFileError("not a VCD, SAIF or FST file")


def _file_version(raw: io.FileIO) -> tuple[int, int]:
    status = os.fstat(raw.fileno())
    return status.st_size, status.st_mtime_ns


def _read_fst(
    buffered: io.BufferedReader[_DigestingReader], scope: tuple[str, ...], clock: str
) -> FileActivity:
    """An FST is parsed by ``klt-wave``, which seeks in it, so it cannot be
    piped there. ``klt-wave`` gets an unnamed private copy of the bytes
    digested: a second read of the file could find others, and neither its
    size nor its mtime would have to show it (``cp -p``)."""
    with tempfile.TemporaryFile() as copy:
        shutil.copyfileobj(buffered, copy, 1 << 20)
        copy.seek(0)
        return read_fst(copy, scope, clock)


def load_power_activity(
    power_activity: dict[str, Any] | None, request_dir: str, clock_port: str
) -> dict[str, Any] | None:
    """Read a validated ``{"file": {path, scope}}`` request into ``{"file":
    ActivitySource}``; any other power-activity value is returned unchanged.

    A relative ``path`` is resolved against the request's directory. A missing,
    unreadable or malformed file is a :class:`PostRouteStaError` naming it.
    """
    if not power_activity or "file" not in power_activity:
        return power_activity
    label, scope = power_activity["file"]["path"], power_activity["file"]["scope"]
    path = os.path.join(request_dir, label)
    if not os.path.isfile(path):
        raise PostRouteStaError(f"{FIELD}: file not found: '{label}'")
    try:
        activity, digest = read_activity_file(path, scope, clock_port)
    except OSError as exc:
        raise PostRouteStaError(
            f"{FIELD}: could not read '{label}': {exc.strerror or exc}"
        ) from exc
    except ActivityFileError as exc:
        raise PostRouteStaError(f"{FIELD}: '{label}': {exc}") from exc
    envelope = env_provenance.repo_relative_path(
        os.path.realpath(path),
        repo_root=env_provenance.find_checkout_root(request_dir),
    )
    return {"file": ActivitySource(label, scope, envelope, digest, activity)}


def _scale(activity: FileActivity, clock_period_ns: float) -> float:
    """What turns the file's rates into rates at ``clock_period_ns``: ``1``
    when the periods agree or the file's clock could not be measured."""
    file_period = activity.clock_period_ns
    if file_period is None or activity.clock_matches(clock_period_ns):
        return 1.0
    return file_period / clock_period_ns


#: Walks every net of the linked design. A net is annotated through its driver:
#: an instance pin takes ``-pins``, a top-level input port ``-input_ports``.
#: Pins on the clock network keep the activity of the SDC clock whatever is
#: set on them, so those nets are counted apart. Every origin is read before
#: the first ``set_power_activity``, which would otherwise make the engine
#: recompute all activity once per net. The engine prints an escaped ``/``
#: unescaped, so a file signal naming a net or instance pin of two different
#: nets is ambiguous and stops the session.
_ANNOTATE_TCL = r"""set klt_act_work {}
set klt_act_total 0
set klt_act_clock 0
set klt_act_owner [dict create]
foreach klt_act_net [get_nets -hierarchical *] {
    set klt_act_drivers {}
    set klt_act_loads {}
    set klt_act_iter [$klt_act_net connected_pin_iterator]
    while {[$klt_act_iter has_next]} {
        set klt_act_pin [$klt_act_iter next]
        if {[$klt_act_pin is_driver]} {
            lappend klt_act_drivers $klt_act_pin
        } else {
            lappend klt_act_loads $klt_act_pin
        }
    }
    $klt_act_iter finish
    if {[llength $klt_act_drivers] + [llength $klt_act_loads] == 0} continue
    incr klt_act_total
    set klt_act_targets {}
    set klt_act_on_clock 0
    foreach klt_act_pin $klt_act_drivers {
        if {[lindex [get_property $klt_act_pin activity] end] eq "clock"} {
            set klt_act_on_clock 1
        } elseif {![$klt_act_pin is_top_level_port]} {
            lappend klt_act_targets -pins $klt_act_pin
        } elseif {[get_property [$klt_act_pin port] direction] eq "input"} {
            lappend klt_act_targets -input_ports [$klt_act_pin port]
        }
    }
    if {$klt_act_on_clock} {
        incr klt_act_clock
        continue
    }
    if {![llength $klt_act_targets]} continue
    set klt_act_first [get_full_name $klt_act_net]
    set klt_act_names [list $klt_act_first]
    set klt_act_ports {}
    foreach klt_act_pin [concat $klt_act_drivers $klt_act_loads] {
        lappend klt_act_names [get_full_name $klt_act_pin]
        if {[$klt_act_pin is_top_level_port]} {
            lappend klt_act_ports [get_full_name $klt_act_pin]
        }
    }
    set klt_act_match {}
    foreach klt_act_name $klt_act_names {
        set klt_act_key [string map {\\ {}} $klt_act_name]
        if {![dict exists $klt_act $klt_act_key]} continue
        if {$klt_act_match eq ""} { set klt_act_match $klt_act_key }
        # A port may share its name with a net it is buffered away from.
        if {$klt_act_name in $klt_act_ports && $klt_act_name ne $klt_act_first} {
            continue
        }
        if {[dict exists $klt_act_owner $klt_act_key]
            && [dict get $klt_act_owner $klt_act_key] ne $klt_act_first} {
            puts stderr "\[ERROR KLT-ACTIVITY-FILE\] signal '$klt_act_key' of the\
                activity file matches both net\
                '[dict get $klt_act_owner $klt_act_key]' and net '$klt_act_first'"
            exit 1
        }
        dict set klt_act_owner $klt_act_key $klt_act_first
    }
    if {$klt_act_match ne ""} {
        lappend klt_act_work [dict get $klt_act $klt_act_match] $klt_act_targets
    }
}
set klt_act_annotated [expr {[llength $klt_act_work] / 2}]"""

_APPLY_TCL = """if {$klt_act_annotated == 0} {
    puts stderr "\\[ERROR KLT-ACTIVITY-FILE\\] $klt_act_message"
    exit 1
}
foreach {klt_act_rate klt_act_targets} $klt_act_work {
    lassign $klt_act_rate klt_act_density klt_act_duty
    foreach {klt_act_flag klt_act_object} $klt_act_targets {
        set_power_activity -density $klt_act_density -duty $klt_act_duty \\
            $klt_act_flag [list $klt_act_object]
    }
}"""


def activity_file_lines(source: ActivitySource, clock_period_ns: float) -> list[str]:
    """The session's activity-file commands: the file's rates (in toggles per
    ns of this session's clock), the walk that maps nets to them, the counts
    line, and -- unless nothing matched, which stops the session -- one
    ``set_power_activity`` per annotated driver."""
    activity = source.activity
    scale = _scale(activity, clock_period_ns)
    lines = ["set klt_act [dict create]"]
    lines += [
        f"dict set klt_act {tcl_literal(name)} {{{rate * scale!r} {duty!r}}}"
        for name, (rate, duty) in activity.signals.items()
    ]
    lines += _ANNOTATE_TCL.split("\n")
    message = (
        f"{FIELD}: '{source.label}' annotated none of the design's nets under "
        f"scope '{source.scope}' (signal names below the scope must be net, "
        "port or instance/PIN names of the design; clock nets take their "
        "activity from the clock definitions)"
    )
    lines.append(
        f'puts "{_COUNTS_MARKER} $klt_act_annotated $klt_act_total $klt_act_clock"'
    )
    lines.append(f"set klt_act_message {tcl_literal(message)}")
    return lines + _APPLY_TCL.split("\n")


def activity_file_basis(
    source: ActivitySource, stdout: str, clock_period_ns: float
) -> dict[str, Any]:
    """What a file changes in one corner session's ``power_basis``:
    ``activity_source`` (the format) and the ``activity_file`` block."""
    activity = source.activity
    matches = activity.clock_matches(clock_period_ns)
    period = activity.clock_period_ns
    counts = _COUNTS_RE.search(stdout)
    annotated, total, clock = (
        (int(text) for text in counts.groups()) if counts else (None, None, None)
    )
    block = {
        "path": source.envelope,
        "content_hash": source.content_hash,
        "format": activity.format,
        "dut_scope": source.scope,
        "file_clock_period_ns": None if period is None else round(period, 6),
        "clock_period_mismatch": None if matches is None else not matches,
        "design_nets_annotated": annotated,
        "design_nets_total": total,
        "design_nets_clock": clock,
    }
    return {"activity_source": activity.format, "activity_file": block}


def activity_file_checks(
    committed: dict[str, Any], request: dict[str, Any], request_dir: str
) -> list[dict[str, Any]]:
    """``klt sta --check``'s entries for the activity file: its current digest
    against the one each corner of the committed report recorded. Empty for a
    request without the field."""
    constraints = request.get("constraints")
    # `--check` does not validate the constraints, so this may be any value.
    given = constraints if isinstance(constraints, dict) else {}
    spec = given.get("power_activity_file")
    if not isinstance(spec, dict) or not isinstance(spec.get("path"), str):
        return []
    try:
        current = content_hash(os.path.join(request_dir, spec["path"]))
    except OSError as exc:
        raise PostRouteStaError(
            f"{FIELD}: could not read '{spec['path']}': {exc.strerror or exc}"
        ) from exc
    entries = committed.get("corners")
    blocks: list[tuple[str, Any]] = [("", committed)]
    if isinstance(entries, list):
        blocks = []
        for entry in entries:
            names = [get_path(entry, (k,)) for k in ("corner", "interconnect_corner")]
            label = ",".join(str(name) for name in names if name is not None)
            blocks.append((f"corners[{label}].", entry))
    path = ("power_basis", "activity_file", "content_hash")
    return [
        hash_check(prefix + ".".join(path), get_path(block, path), current)
        for prefix, block in blocks
    ]
