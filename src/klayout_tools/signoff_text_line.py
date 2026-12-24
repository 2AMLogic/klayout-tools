"""Write a logical line of a signoff report, including any verdict colour."""

from __future__ import annotations


def print_report_line(
    text: str = "",
    *,
    style: tuple[str, str] = ("", ""),
    before: str = "",
    after: str = "",
) -> None:
    """Escape the report text before inserting renderer-owned palette codes.

    The optional style applies only to the middle span. All three text spans
    can contain external values, including values formatted with repr or JSON.
    Only print itself supplies the line break.
    """
    # Import at render time: the CLI parser imports the signoff grading modules
    # that also host some of the report's text renderers.
    from .cli._stdout_encoding import escaped

    start, reset = style
    print(f"{escaped(before)}{start}{escaped(text)}{reset}{escaped(after)}")
