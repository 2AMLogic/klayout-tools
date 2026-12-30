"""The ``save`` card of a ``klt sim`` corner deck's ``.control`` block.

Split out of :mod:`klayout_tools.sim` (per-file size ratchet).
"""

from __future__ import annotations

from typing import Any

from . import sim_form_signals, sim_settled
from .sim_checkpoint_keys import DEFAULT_SAVE_MODE


def required_save_vectors(
    save_vectors: tuple[str, ...], measurements_spec: list[dict[str, Any]]
) -> list[str]:
    """``options.save_vectors`` plus every ``v(x)``/``i(x)`` vector the
    declared measurements reference, de-duplicated, in first-seen order.

    Every form that names a signal contributes its texts -- free-text fields
    verbatim, structured-form fields via :mod:`sim_form_signals`.

    Only the parenthesized forms are detected; a measurement that names a
    vector bare (``out`` rather than ``v(out)``) must list it in
    ``save_vectors`` itself.
    """
    vectors = list(save_vectors)
    for spec in measurements_spec:
        texts = [spec.get("spice"), spec.get("expr")]
        for form in ("crossings", "step_resolution", "transition"):
            body = spec.get(form)
            if isinstance(body, dict):
                texts.append(body.get("signal"))
        texts.extend(sim_settled.signal_texts(spec))
        texts.extend(sim_form_signals.signal_texts(spec))
        for text in texts:
            if not isinstance(text, str):
                continue
            for prefix, args in sim_form_signals.SAVE_TOKEN_RE.findall(text):
                kind = prefix[0].lower()
                for arg in args.split(","):
                    arg = arg.strip().lower()
                    if arg:
                        vector = f"{kind}({arg})"
                        if vector not in vectors:
                            vectors.append(vector)
    return vectors


def save_control_lines(
    measurements_spec: list[dict[str, Any]],
    raw_path: str | None,
    save_mode: str,
    save_vectors: tuple[str, ...],
    force: bool = False,
) -> list[str]:
    """The ``save`` card ``sim._corner_deck_control_lines`` emits (step 2 of
    its ordering contract), or no lines when the corner has nothing to save
    or ``save_mode`` opts out. ``force`` (``analysis.op_check``, issue #5077;
    ``checks.terminal_voltage``, issue #12146) counts as something to save."""
    if save_mode != DEFAULT_SAVE_MODE or not (
        measurements_spec or raw_path is not None or force
    ):
        return []
    if save_vectors:
        return [
            "save " + " ".join(required_save_vectors(save_vectors, measurements_spec))
        ]
    return ["save all"]
