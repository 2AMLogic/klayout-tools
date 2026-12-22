"""Splitting one SPICE card into tokens -- the rule every netlist-reading
``klt`` verb shares (issue #5461).

A card is whitespace-separated, *except* that an expression may contain
spaces: ``ad='int((nf+1)/2) * W/nf * 0.18u'``, ``w={2 * wn}``, ``w=(2 *
1u)``. And ngspice accepts four spellings of one parameter assignment --
``w=1``, ``w =1``, ``w= 1``, ``w = 1`` -- which every caller here wants
collapsed to the first, because they all go on to ask "is this token a
``name=value`` parameter?".

:func:`split_spice_tokens` answers both at once. It began as three
hand-rolled copies (``spice_flatten``, ``pex``, ``sim_mismatch_gate``); the
two lesser ones understood neither parentheses nor the spaced spellings, so
"the model name is the last token without ``=``" read ``0.15`` as the model
of ``XM1 d g s b sky130_fd_pr__nfet_01v8 w = 1 l = 0.15``. That is the same
failure family as issues #2866 (a quoted expression containing spaces) and
#4383 (parameter expressions), each previously fixed inside one copy rather
than by converging on one tokenizer -- which is why a third variant of the
bug stayed reachable until this module existed.

Companion modules: ``_spice_text`` (line-level pre-processing -- inline
comments, ``+`` continuation folding) runs *before* this one;
``_spice_number`` parses an individual value token *after* it.
"""

from __future__ import annotations


def _lex(line: str, *, punctuation: str = "") -> list[str]:
    """Split on whitespace, emitting selected punctuation outside groups as tokens."""
    tokens: list[str] = []
    current: list[str] = []
    quote = ""
    depth = 0
    chars = iter(line)
    for ch in chars:
        if quote:
            if ch == "\\":
                current.extend((ch, next(chars, "")))
                continue
            quote = "" if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch in "{()}":
            depth = max(0, depth + (1 if ch in "{(" else -1))
        elif depth == 0 and (ch.isspace() or ch in punctuation):
            if current:
                tokens.append("".join(current))
                current = []
            if ch in punctuation:
                tokens.append(ch)
            continue
        current.append(ch)
    if current:
        tokens.append("".join(current))
    return tokens


def reader_parameter_error(card: str) -> str | None:
    """Identify parameter separators KLayout cannot consume on a device card."""
    if "=" not in card or ("," not in card and "*" not in card):
        return None
    tokens = _lex(card, punctuation=",=;")
    after_star = False
    for index, token in enumerate(tokens):
        if token in (";", "$"):
            break
        if token == "*":
            after_star = True
        elif token == "=":
            if after_star:
                return "move the trailing * comment to its own line"
            if index >= 2 and tokens[index - 2] == ",":
                return "separate device parameters with whitespace"
    return None


def split_spice_tokens(line: str) -> list[str]:
    """:func:`_lex`, then re-join ``name = value`` / ``name= value`` /
    ``name =value`` spellings into one ``name=value`` token."""
    tokens = _lex(line)
    merged: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        has_next = index + 1 < len(tokens)
        if token == "=" and merged and has_next:
            merged[-1] = f"{merged[-1]}={tokens[index + 1]}"
            index += 2
        elif token.endswith("=") and token != "=" and has_next:
            merged.append(token + tokens[index + 1])
            index += 2
        elif token.startswith("=") and token != "=" and merged:
            merged[-1] = merged[-1] + token
            index += 1
        else:
            merged.append(token)
            index += 1
    return merged


def spice_nodes(tokens: list[str]) -> list[str]:
    """Read positional nodes, including comma-separated and parenthesized lists."""
    nodes: list[str] = []
    for token in tokens:
        if token.startswith("(") and token.endswith(")"):
            token = token[1:-1]
        nodes.extend(split_spice_tokens(token.replace(",", " ")))
    return nodes


def split_card_assignments(
    tokens: list[str],
) -> tuple[list[tuple[str, str]], str | None]:
    """Return assignments in source order and the model immediately before them.

    Pass tokens after the card name. The parameter tail begins at an optional
    ``PARAMS:`` separator or the first assignment. Preserve spelling and order
    so callers can apply last-assignment-wins with case-insensitive names
    while still reporting the original parameter names.
    """
    for index, token in enumerate(tokens):
        if token.lower() == "params:" or "=" in token:
            return _assignments(tokens[index:]), tokens[index - 1] if index else None
    return [], None


def _assignments(tokens: list[str]) -> list[tuple[str, str]]:
    """Read ``name=value`` tokens, including brace-wrapped parameter lists."""
    pairs = []
    pending = list(reversed(tokens))
    while pending:
        token = pending.pop()
        if token.startswith("{") and token.endswith("}"):
            pending.extend(reversed(split_spice_tokens(token[1:-1])))
            continue
        name, sep, value = token.partition("=")
        if sep and name:
            pairs.append((name, value))
    return pairs
