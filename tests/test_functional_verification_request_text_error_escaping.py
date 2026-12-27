"""The ``--format text`` error line of ``klt functional-verification`` shows
the control characters of the request values #10926 left printing raw as
visible escapes, on one line (issue #11086).

The request values ten more error messages name still printed raw after PR
#11065: the ``root``, ``variant`` and ``cell_library`` of the request's
``pdk`` block, an ``options.includes`` entry, the ``options.sdf`` file path
and the ``scope`` entry and ``request.sources`` strings a ``--mutations``
run's ``scope`` error lists. A line break in one added a line that read like
a ``status: pass`` row of klt's own, and an ESC in one drove the terminal.
The PDK lookup, include and SDF errors carry their message whole
(``FunctionalVerificationError.carried``, as ``klt extract`` does), the
``scope`` error the strings it lists, and the CLI hands what is carried to
``emit_error``: each control character shows as an escape on the one line. A
PDK lookup that searched a root the request gave labels that candidate
``request.pdk.root``, not as the ``--pdk-root`` flag the caller did not
pass; a root from the flag keeps its label. The JSON ``error.message`` is
the message as composed, that label included, and the exit status is the
same in either format.

Hermetic: no simulator is reached -- each request fails while it is
validated, or while the ``--mutations`` documents are checked -- the host's
``$PDK`` selects no variant for the PDK lookup, whose search every PDK case
pins to one root, on a fabricated install where one must be found, and the
``request.sources`` strings of a ``scope`` error are matched before any is
resolved, so the hostile one need not exist. The hostile values and the
control-character check are ``test_functional_verification_text_escaping.py``'s.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import functional_verification as fv
from klayout_tools import pdk
from klayout_tools.cli import main
from klayout_tools.cli._stdout_encoding import escaped_within
from test_functional_verification_text_error_escaping import _PDK_HINT
from test_functional_verification_text_escaping import (
    _RAW,
    _SHOWN,
    _assert_no_control_characters,
)

#: A hostile directory name -- ``_RAW`` without the NUL no path can hold --
#: and the spelling the text line gives it.
_DIR = _RAW.replace("\x00", "")
_DIR_SHOWN = _SHOWN.replace("\\x00", "")

#: An environment variable no host exports, for the errors naming an unset one.
_UNSET_VAR = "KLT_FV_REQUEST_TEXT_ESCAPING_UNSET"
_UNSET_TAIL = (
    f" references unset environment variable ${_UNSET_VAR}; export it before "
    "running or use a literal path"
)

_PDK_BLOCK = {"cell_library": "sky130_fd_sc_hd"}
_NO_INSTALL = (
    "no supported-layout PDK install (open_pdks, or a flat single-PDK install "
    "like IHP-Open-PDK's SG13G2) was found. Searched, in order: "
)
_LIBRARY_MISSING = "cell models not found: standard-cell library "
#: The errors whose JSON envelope carries a ``code``.
_CODED = frozenset(
    {
        "request.pdk.root install lacks the library",
        "request.pdk.root flat install lacks the library",
        "request.pdk.cell_library",
    }
)

#: The request members each request-file error is reached through.
_REQUESTS = {
    "request.pdk.root not found": {"pdk": {**_PDK_BLOCK, "root": f"root{_RAW}"}},
    "request.pdk.root install lacks the library": {
        "pdk": {**_PDK_BLOCK, "root": f"root{_DIR}"}
    },
    "request.pdk.root flat install lacks the library": {
        "pdk": {**_PDK_BLOCK, "root": f"flat{_DIR}"}
    },
    "request.pdk.variant": {"pdk": {**_PDK_BLOCK, "variant": _RAW, "root": "."}},
    "request.pdk.cell_library": {
        "pdk": {**_PDK_BLOCK, "cell_library": _RAW, "root": "install"}
    },
    "include directory not found": {"options": {"includes": [_RAW]}},
    "include entry unset variable": {
        "options": {"includes": [f"{_RAW}/${_UNSET_VAR}"]}
    },
    "SDF file not found": {"options": {"sdf": {"file": f"{_RAW}.sdf"}}},
    "SDF file unset variable": {"options": {"sdf": {"file": f"{_RAW}/${_UNSET_VAR}"}}},
}
#: The ``--mutations`` runs whose ``scope`` error is the one ``name`` says:
#: the request's ``sources`` and the proposals document.
_MUTATION_SCHEMA = "klt.functional_verification.mutation_proposals/1"
_MUTATIONS = {
    "scope entry outside request.sources": (
        ["gcd.v"],
        {"schema": _MUTATION_SCHEMA, "scope": [_RAW], "proposals": []},
    ),
    "scope error among other validation errors": (
        ["gcd.v"],
        {"schema": _MUTATION_SCHEMA, "scope": [_RAW], "proposals": [{"index": 1}]},
    ),
    "request.sources string the scope error lists": (
        ["gcd.v", _RAW + ".v"],
        {"schema": _MUTATION_SCHEMA, "scope": ["zzz.v"], "proposals": []},
    ),
}
_SCOPE = (
    "mutation proposals 'scope' must be a subset of request.sources -- not "
    "present in request.sources: "
)
#: The per-proposal errors of the one document whose proposal is missing
#: every field but ``index``.
_ENTRY_ERRORS = "; ".join(
    f"mutation proposals.proposals[0] is missing required field: {field}"
    for field in ("category", "file", "line", "original_code", "mutated_code")
)

_CASES = (*_REQUESTS, *_MUTATIONS)


@pytest.fixture(autouse=True)
def _host_environment(monkeypatch):
    """The host's ``$PDK`` (CI sets one) selects no variant, and the unset
    variable the path cases name stays unset."""
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.delenv(_UNSET_VAR, raising=False)


def _case(tmp_path, name: str) -> tuple[list[str], str, str]:
    """``(arguments after the verb, error.message, the text line after ``klt
    functional-verification: ``)`` for the error ``name`` names, with the
    request file and the files around it written so the error is that one:
    the RTL source exists, the testbench module is importable, a PDK case
    that must find an install has a fabricated one under the root its request
    names, and a ``--mutations`` case has its proposals document."""
    (tmp_path / "gcd.v").write_text("module gcd; endmodule\n")
    (tmp_path / "test_gcd.py").write_text("# stub\n")
    for install in (f"root{_DIR}/sky130A", "install/sky130A", f"flat{_DIR}"):
        for asset in ("libs.tech", "libs.ref"):
            (tmp_path / install / asset).mkdir(parents=True, exist_ok=True)
    document = {
        "hdl_toplevel": "gcd",
        "testbench": {"module": "test_gcd"},
        **_REQUESTS.get(name, {}),
    }
    argv = []
    if name in _MUTATIONS:
        document["sources"], proposals = _MUTATIONS[name]
        (tmp_path / "proposals.json").write_text(json.dumps(proposals))
        argv += ["--mutations", str(tmp_path / "proposals.json")]
    else:
        document["sources"] = ["gcd.v"]
    request = tmp_path / "request.json"
    request.write_text(json.dumps(document))
    root = tmp_path / f"root{_DIR}"
    messages = {
        "request.pdk.root not found": (
            f"{_NO_INSTALL}request.pdk.root ({tmp_path}/root{_RAW}). {_PDK_HINT}",
            f"{_NO_INSTALL}request.pdk.root ({tmp_path}/root{_SHOWN}). {_PDK_HINT}",
        ),
        "request.pdk.root install lacks the library": (
            f"{_LIBRARY_MISSING}'sky130_fd_sc_hd' not found under resolved PDK "
            f"install 'sky130A' at '{root}'",
            f"{_LIBRARY_MISSING}'sky130_fd_sc_hd' not found under resolved PDK "
            f"install 'sky130A' at '{tmp_path}/root{_DIR_SHOWN}'",
        ),
        "request.pdk.root flat install lacks the library": (
            f"{_LIBRARY_MISSING}'sky130_fd_sc_hd' not found under resolved PDK "
            f"install 'flat{_DIR}' at '{tmp_path}/flat{_DIR}'",
            f"{_LIBRARY_MISSING}'sky130_fd_sc_hd' not found under resolved PDK "
            f"install 'flat{_DIR_SHOWN}' at '{tmp_path}/flat{_DIR_SHOWN}'",
        ),
        "request.pdk.variant": (
            f"no supported-layout PDK install providing variant '{_RAW}' was "
            f"found. Searched, in order: request.pdk.root ({tmp_path}). {_PDK_HINT}",
            f"no supported-layout PDK install providing variant '{_SHOWN}' was "
            f"found. Searched, in order: request.pdk.root ({tmp_path}). {_PDK_HINT}",
        ),
        "request.pdk.cell_library": (
            f"{_LIBRARY_MISSING}'{_RAW}' not found under resolved PDK install "
            f"'sky130A' at '{tmp_path / 'install'}'",
            f"{_LIBRARY_MISSING}'{_SHOWN}' not found under resolved PDK install "
            f"'sky130A' at '{tmp_path / 'install'}'",
        ),
        "include directory not found": (
            f"include directory not found: {_RAW}",
            f"include directory not found: {_SHOWN}",
        ),
        "include entry unset variable": (
            f"request.options.includes entry '{_RAW}/${_UNSET_VAR}'{_UNSET_TAIL}",
            f"request.options.includes entry '{_SHOWN}/${_UNSET_VAR}'{_UNSET_TAIL}",
        ),
        "SDF file not found": (
            f"SDF file not found: {_RAW}.sdf",
            f"SDF file not found: {_SHOWN}.sdf",
        ),
        "SDF file unset variable": (
            f"request.options.sdf.file '{_RAW}/${_UNSET_VAR}'{_UNSET_TAIL}",
            f"request.options.sdf.file '{_SHOWN}/${_UNSET_VAR}'{_UNSET_TAIL}",
        ),
        "scope entry outside request.sources": (
            f"{_SCOPE}{_RAW} (request.sources has: gcd.v)",
            f"{_SCOPE}{_SHOWN} (request.sources has: gcd.v)",
        ),
        "scope error among other validation errors": (
            f"--mutations input has 6 validation errors: {_ENTRY_ERRORS}; "
            f"{_SCOPE}{_RAW} (request.sources has: gcd.v)",
            f"--mutations input has 6 validation errors: {_ENTRY_ERRORS}; "
            f"{_SCOPE}{_SHOWN} (request.sources has: gcd.v)",
        ),
        "request.sources string the scope error lists": (
            f"{_SCOPE}zzz.v (request.sources has: gcd.v, {_RAW}.v)",
            f"{_SCOPE}zzz.v (request.sources has: gcd.v, {_SHOWN}.v)",
        ),
    }
    message, shown = messages[name]
    return [str(request), *argv], message, shown


@pytest.mark.parametrize("fmt", ["text", "json"])
@pytest.mark.parametrize("name", _CASES)
def test_error_line_shows_the_request_values_escaped(name, fmt, tmp_path, capsys):
    """Each error's message names a string the request or the ``--mutations``
    documents hold. The ``--format text`` line shows each of its control
    characters as an escape and stays one line; the JSON ``error.message`` is
    the message as composed, and the exit status is the same in either
    format."""
    argv, message, shown = _case(tmp_path, name)

    assert main(["functional-verification", *argv, "--format", fmt]) == 1

    err = capsys.readouterr().err
    _assert_no_control_characters(err)
    if fmt == "json":
        error = {"command": "functional-verification", "message": message}
        if name in _CODED:
            error["code"] = "pdk_no_verilog_view"
        assert json.loads(err) == {"schema_version": 1, "error": error}
    else:
        assert err == f"klt functional-verification: {shown}\n"
        assert message not in err


@pytest.mark.parametrize("name", _REQUESTS)
def test_error_carries_its_message_for_the_text_line(name, tmp_path):
    """The library's error carries its message whole, for the CLI's
    ``--format text`` line to fit: every string the request gave it or a
    lookup derived from one is inside it. The message -- what a library caller
    and the JSON envelope read -- is as composed."""
    argv, message, shown = _case(tmp_path, name)

    with pytest.raises(fv.FunctionalVerificationError) as raised:
        fv.run_functional_verification(*argv)

    assert str(raised.value) == message
    assert raised.value.carried == (message,)
    assert escaped_within(message, raised.value.carried) == shown


@pytest.mark.parametrize("member", ["cell_library", "variant"])
def test_request_root_label_leaves_the_request_values_verbatim(
    member, tmp_path, capsys
):
    """A request value that spells the flag's search candidate is reported as
    the request spelled it: the ``request.pdk.root`` label is applied where the
    candidate itself is formatted, not by rewriting the composed message."""
    [request] = _case(tmp_path, "request.pdk.root not found")[0]
    root = tmp_path / "install"
    value = f"--pdk-root flag ({root})"
    document = json.loads((tmp_path / "request.json").read_text())
    document["pdk"] = {**_PDK_BLOCK, "root": "install", member: value}
    (tmp_path / "request.json").write_text(json.dumps(document))

    assert main(["functional-verification", request, "--format", "json"]) == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]

    if member == "cell_library":
        assert message == (
            f"{_LIBRARY_MISSING}'{value}' not found under resolved PDK install "
            f"'sky130A' at '{root}'"
        )
    else:
        assert message == (
            f"no supported-layout PDK install providing variant '{value}' was "
            f"found. Searched, in order: request.pdk.root ({root}). {_PDK_HINT}"
        )


@pytest.mark.parametrize("name", sorted(_MUTATIONS))
def test_scope_error_carries_its_one_diagnostic(name, tmp_path):
    """A ``scope`` error lists the ``scope`` entry and every
    ``request.sources`` string; the error carries that one diagnostic, alone
    or inside the aggregate, and its message is as composed."""
    argv, message, shown = _case(tmp_path, name)
    [request, _, proposals] = argv

    with pytest.raises(fv.FunctionalVerificationError) as raised:
        fv.run_functional_verification_with_mutations(request, proposals)

    assert str(raised.value) == message
    assert raised.value.carried == (message[message.index(_SCOPE) :],)
    assert escaped_within(message, raised.value.carried) == shown


@pytest.mark.parametrize("count", [2, 2000])
@pytest.mark.parametrize("entry_point", ["whole run", "scope check"])
def test_scope_error_carry_does_not_grow_with_the_sources(entry_point, count, tmp_path):
    """The error line searches its message once for each carried string, so a
    ``scope`` error carries one string however many sources it lists."""
    name = "scope entry outside request.sources"
    [request, _, proposals] = _case(tmp_path, name)[0]
    sources = [f"rtl_{index}.v" for index in range(count)]
    document = json.loads((tmp_path / "request.json").read_text())
    (tmp_path / "request.json").write_text(json.dumps({**document, "sources": sources}))

    with pytest.raises(fv.FunctionalVerificationError) as raised:
        if entry_point == "whole run":
            fv.run_functional_verification_with_mutations(request, proposals)
        else:
            fv._validate_mutation_scope([_RAW], sources)

    assert raised.value.carried == (str(raised.value),)
    assert str(raised.value).endswith(f", rtl_{count - 1}.v)")


def test_lookup_without_a_pinned_root_keeps_the_search_labels(tmp_path, monkeypatch):
    """``root_label`` names a pinned ``root`` only: a search of the
    environment and the store keeps each candidate's own origin."""
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "env"))
    monkeypatch.setattr(pdk, "STORE_DIRS", [str(tmp_path / "store")])
    monkeypatch.setattr(pdk, "SHARED_ROOTS", [])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])

    with pytest.raises(pdk.PdkNotFoundError) as raised:
        pdk.find_pdk(root=None, root_label="request.pdk.root")

    message = str(raised.value)
    assert f"PDK_ROOT environment variable ({tmp_path / 'env'})" in message
    assert f"search root: {tmp_path / 'store'} ({tmp_path / 'store'})" in message
    assert "request.pdk.root" not in message


def test_failed_pdk_lookup_labels_the_flag_root_as_the_flag(tmp_path):
    """A lookup that searched the ``--pdk-root`` flag's root keeps today's
    label, also over a ``request.pdk.root`` the flag wins from, and carries
    its message, that root included, for the ``--format text`` line."""
    [request] = _case(tmp_path, "request.pdk.root not found")[0]
    flag_root = tmp_path / f"flag{_DIR}"

    with pytest.raises(fv.FunctionalVerificationError) as raised:
        fv.run_functional_verification(request, pdk_root=str(flag_root))

    assert f"Searched, in order: --pdk-root flag ({flag_root})." in str(raised.value)
    assert "request.pdk.root" not in str(raised.value)
    assert raised.value.carried == (str(raised.value),)


#: The same request members spelled ordinarily: nothing to escape.
_ORDINARY = {
    "request.pdk.root not found": {"pdk": {**_PDK_BLOCK, "root": "nowhere"}},
    "include directory not found": {"options": {"includes": ["inc"]}},
    "SDF file not found": {"options": {"sdf": {"file": "x.sdf"}}},
    "scope entry outside request.sources": {"sources": ["gcd.v"]},
}


@pytest.mark.parametrize("name", sorted(_ORDINARY))
def test_error_line_keeps_ordinary_request_values_as_spelled(name, tmp_path, capsys):
    """A request value with nothing to escape renders exactly the message the
    JSON envelope carries -- the pre-fix spelling, on one line."""
    (tmp_path / "gcd.v").write_text("module gcd; endmodule\n")
    (tmp_path / "test_gcd.py").write_text("# stub\n")
    (tmp_path / "proposals.json").write_text(
        json.dumps({"schema": _MUTATION_SCHEMA, "scope": ["other.v"], "proposals": []})
    )
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "hdl_toplevel": "gcd",
                "testbench": {"module": "test_gcd"},
                "sources": ["gcd.v"],
                **_ORDINARY[name],
            }
        )
    )
    argv = (
        ["--mutations", str(tmp_path / "proposals.json")] if name in _MUTATIONS else []
    )

    assert (
        main(["functional-verification", str(request), *argv, "--format", "json"]) == 1
    )
    message = json.loads(capsys.readouterr().err)["error"]["message"]

    assert main(["functional-verification", str(request), *argv]) == 1
    assert capsys.readouterr().err == f"klt functional-verification: {message}\n"
    if name == "request.pdk.root not found":
        assert message == (
            f"{_NO_INSTALL}request.pdk.root ({tmp_path}/nowhere). {_PDK_HINT}"
        )
