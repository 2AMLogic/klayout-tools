"""What a workflow step's ``run:`` script really passes to pytest.

The static pins on ci.yml's ``native-extraction-cross-check`` job hold its
pytest step to the node ids the job's no-skip guard has to cover
(``tests/test_ci_pdk_provisioning.py`` and
``tests/test_ci_native_rule_id_snapshot_node.py``). They matched
``\\btests/\\S+`` against the raw script, and that also matches inside bash
comments: a node id dropped from the command and left in a ``#`` line kept
the pin green while the job -- green too -- no longer ran it (issue #10318).
``pytest_node_ids`` reads only what the shell would execute.
"""

import re

_NODE_ID = re.compile(r"\btests/\S+")
#: Unquoted characters that end a word, so a ``#`` right after one starts one.
_WORD_END = ";|&()"


def without_shell_comments(script: str) -> str:
    """``script`` line for line, with every bash comment dropped: from a ``#``
    that starts a word outside quotes to the end of its line. A ``#`` inside
    a word (``a#b``, ``$#``, ``${#items[@]}``), inside quotes or escaped
    stays. Quoting is tracked per line, so a here-document body is read as
    commands: a ``#`` there is dropped too, which a pin that only reads
    arguments wants anyway.
    """
    kept = []
    for line in script.splitlines():
        code = []
        quote = ""
        starts_word = True
        i = 0
        while i < len(line):
            char = line[i]
            if char == "\\" and quote != "'":
                code.append(line[i : i + 2])
                i += 2
                starts_word = False
                continue
            if quote:
                if char == quote:
                    quote = ""
            elif char in "'\"":
                quote = char
            elif char == "#" and starts_word:
                break
            code.append(char)
            starts_word = not quote and (char.isspace() or char in _WORD_END)
            i += 1
        kept.append("".join(code))
    return "\n".join(kept)


def pytest_node_ids(script: str) -> set[str]:
    """Every test file or node id ``script`` names outside a comment."""
    return set(_NODE_ID.findall(without_shell_comments(script)))


def _indent(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def node_only_in_a_comment(workflow: str, node: str) -> str:
    """``workflow`` with ``node`` removed from the command line that lists
    it and left as one standalone ``#`` line above the first line of that
    command: the silent escape of issue #10318, which leaves the job green
    while the node no longer runs. The comment takes that first line's
    indentation, as a ``run: |`` block reads its own from its first line."""
    lines = workflow.splitlines(keepends=True)
    (at,) = (
        i for i, line in enumerate(lines) if line.strip().rstrip("\\").strip() == node
    )
    indent = _indent(lines[at])
    start = at
    while start and lines[start - 1].rstrip().endswith("\\"):
        start -= 1
    if start < at:
        indent = _indent(lines[start])
    del lines[at]
    lines.insert(start, f"{indent}# {node}\n")
    return "".join(lines)
