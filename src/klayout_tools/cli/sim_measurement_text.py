"""Text-mode engine, unit, measurement and corner rows for ``klt sim``."""

from __future__ import annotations

from ..sim_process_legs import print_value_table
from ._stdout_encoding import escaped

_ENGINE_VERSION_LIMIT = 300


def print_engine(env: dict) -> None:
    """Bound the displayed version after expanding its control characters."""
    version = escaped(env["engine_version"] or "-")
    if len(version) > _ENGINE_VERSION_LIMIT:
        version = version[: _ENGINE_VERSION_LIMIT - 3] + "..."
    print(f"engine: {env['engine']} {version}")


def print_corner(corner: dict) -> None:
    print(
        f"{escaped(corner['corner_id'])}  [{escaped(corner['status'])}]  "
        f"runtime={escaped(corner['runtime_s'])}s"
    )
    for diag in corner["diagnostics"]:
        code = escaped(diag["code"])
        step = diag.get("step")
        label = f" [step={escaped(step)}]" if step is not None else ""
        print(f"    diagnostic: {code}{label} - {escaped(diag['message'])}")


def print_measurement_head(m: dict, corners: list[dict]) -> None:
    """Name/status/worst-case line, then the per-corner value rows."""
    if m.get("statistic") == "probit_sigma":
        print(
            f"  {m['name']} [{m['status']}]  {m['grid']}={m['value']!r} "
            f"{m['unit']} (max={m['limits']['max']!r}, source={m['source']})"
        )
        for fit in m["by_corner"]:
            print(f"    {escaped(fit['corner_id'])}: {fit['reason'] or fit['sigma']}")
        return
    worst = m["worst_case"]
    if worst is not None:
        worst_desc = (
            f"worst={worst['value']!r} @ {escaped(worst['corner_id'])} "
            f"(margin={worst['margin']!r})"
        )
    else:
        worst_desc = "worst=-"
    print(f"  {m['name']} [{m['status']}]  {worst_desc}")
    print_value_table(m["name"], corners)


def _print_population_limits(mc: dict) -> None:
    """The dispersion-bound verdict, one line next to the sigma-window line
    (issue #6967) -- a courtesy; the JSON contract is the API. Only the
    declared bound(s) are shown (issue #11153). A no-op when the measurement
    declared no ``population_limits``."""
    population = mc.get("population_limits")
    if population is None:
        return
    bound = f"{population['k']:g}*sigma"
    if population["max"] is not None:
        bound += f" <= {population['max']!r}"
    if "min" in population:
        # `0.5 < 3*sigma <= 1.0` with both, `3*sigma > 0.5` with a floor alone.
        if population["max"] is None:
            bound += f" > {population['min']!r}"
        else:
            bound = f"{population['min']!r} < {bound}"
    print(
        f"    mc: population {bound} [{population['status']}] "
        f"(margin={population['margin']!r}, "
        f"worst_corner={population['worst_corner']!r})"
    )


def print_monte_carlo(mc: dict | None) -> None:
    if mc is None:
        return
    stats = f"n={mc['n']} mean={mc['mean']!r} sigma={mc['stddev']!r}"
    quantiles = "  ".join(f"{key}={value!r}" for key, value in mc["quantiles"].items())
    print(f"    mc: {stats}  {quantiles}".rstrip())
    window = mc["sigma_window"]
    if window is not None:
        print(
            f"    mc: mean+/-{window['k']:g}sigma = "
            f"[{window['low']!r}, {window['high']!r}] "
            f"[{window['status']}] (margin={window['margin']!r})"
        )
    _print_population_limits(mc)


def print_diagnostic(diagnostic: dict, *, indent: str) -> None:
    """Print one ``diagnostic:`` row: a deck or command unit's own, or a
    ``--dry-run`` report's report-level finding (issue #11404)."""
    print(
        f"{indent}diagnostic: {escaped(diagnostic['severity'])} "
        f"{escaped(diagnostic['code'])} - {escaped(diagnostic['message'])}"
    )


def print_unit_rows(unit: dict, *, deck: bool) -> None:
    """Print one deck or command unit, including its diagnostics and missing outputs."""
    exit_code = "-" if unit["exit_code"] is None else escaped(unit["exit_code"])
    resumed = " (resumed)" if deck and unit.get("resumed") else ""
    duration = f" duration={escaped(unit['duration_s'])}s" if deck else ""
    print(
        f"  {escaped(unit['id'])} [{escaped(unit['status'])}]{resumed} "
        f"exit={exit_code}{duration}  {escaped(unit['stdout'])}"
    )
    for diagnostic in unit["diagnostics"]:
        print_diagnostic(diagnostic, indent="    ")
    if unit["missing_outputs"]:
        print(
            f"    missing outputs: {', '.join(map(escaped, unit['missing_outputs']))}"
        )
