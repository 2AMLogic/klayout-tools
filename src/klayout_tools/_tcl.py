"""Literal Tcl words shared by OpenROAD script generators."""

_TCL_ESCAPES = {ch: "\\" + ch for ch in ' \\"$[]{};#'}
_TCL_ESCAPES.update({"\n": r"\n", "\r": r"\r", "\t": r"\t", "\v": r"\v", "\f": r"\f"})

#: What Tcl's parser acts on wherever it meets it inside a command word: the
#: word separators (``tcl_literal`` escapes each), ``;``, which ends the
#: command, ``$`` and ``[``, which open a substitution, and ``\``, which
#: starts one. Deliberately narrower than :data:`_TCL_ESCAPES`: ``"``, ``{``,
#: ``}`` and ``]`` matter only where a word begins or a substitution ends,
#: never where OpenROAD puts its script path, and ``#`` opens a comment only
#: as a command's first character. Also narrower than ``str.isspace``: Tcl
#: does not separate words on a no-break space.
TCL_METACHARACTERS = frozenset(" \t\n\r\v\f;$[\\")


def tcl_literal(text: str) -> str:
    """Quote one word, preserving ordinary names and paths byte-for-byte.

    Control characters can occur in paths or HDL names. Encode newlines as
    ``\\n``: a backslash followed by a physical newline is Tcl continuation.
    """
    return "".join(_TCL_ESCAPES.get(ch, ch) for ch in text) if text else "{}"


def tcl_metacharacters(text: str) -> str:
    """The distinct characters of ``text`` from :data:`TCL_METACHARACTERS`,
    in order of appearance -- ``""`` when there are none.

    OpenROAD splices its script argument into Tcl source rather than
    opening it as a file (issue #11679), so a path holding any of these
    never reaches the file it names."""
    return "".join(dict.fromkeys(ch for ch in text if ch in TCL_METACHARACTERS))
