"""Error reporting for relative .lib cards under a forwarded PDK root."""

import pytest

from klayout_tools import sim
from klayout_tools import sim_staging as st
from test_sim_staging import _job, _write

UNKNOWN_WORDS = "cannot reproduce ngspice's sourcepath search"
NOT_FOUND = "ngspice does not find `.lib` file"
NOT_QUOTABLE = "cannot be written as a double-quoted path"


@pytest.mark.parametrize("backend", ["batch", "remote"])
@pytest.mark.parametrize(
    "folder, library, comment, carrier, line, reason",
    [
        # klt cannot tell the words of `a"b`, so it refuses the include (#10634).
        ('a"b', "x.lib", b"", "body.cir", "line 1", UNKNOWN_WORDS),
        # ngspice drops the apostrophe from its search word and misses the file.
        ("O'Brien", "x.lib", b"", "mid.inc", "line 2", NOT_FOUND),
        # A library this host lacks is left to the worker's copy of the root.
        ("O'Brien", "absent.lib", b"", "mid.inc", "line 2", NOT_QUOTABLE),
        ("source", "x.lib", b"* \xff\n", "mid.inc", "line 2", "not valid UTF-8"),
    ],
    ids=["double-quote", "apostrophe", "apostrophe-rewrite", "non-utf8"],
)
def test_forwarded_relative_lib_rewrite_errors_name_the_card(
    tmp_path, monkeypatch, backend, folder, library, comment, carrier, line, reason
):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    source = tmp_path / folder
    _write(source, "pdks/x.lib", ".lib tt\n.param res=1k\n.endl tt\n")
    card = f"* mid\n.lib pdks/{library} tt\n".encode()
    (source / "mid.inc").write_bytes(card + comment)
    netlist = _write(source, "body.cir", ".include mid.inc\n")
    with pytest.raises(sim.SimError) as error:
        _job(
            {"models": {"pdk_root": str(source / "pdks")}},
            netlist,
            source,
            backend=backend,
        )
    cause = error.value.__cause__
    assert isinstance(cause, st.IncludeStagingError)
    assert str(error.value) == f"backend '{backend}': {cause}"
    for detail in (str(source / carrier), line, reason):
        assert detail in str(cause)
