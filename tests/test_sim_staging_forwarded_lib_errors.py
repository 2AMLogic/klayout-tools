"""Error reporting for relative .lib cards under a forwarded PDK root."""

import pytest

from klayout_tools import sim
from klayout_tools import sim_staging as st
from test_sim_staging import _job, _write


@pytest.mark.parametrize("backend", ["batch", "remote"])
@pytest.mark.parametrize(
    "directory, quote, comment, reason",
    [
        ('a"b', "'", b"", "cannot be written as a double-quoted path"),
        ("O'Brien", '"', b"", "cannot be written as a double-quoted path"),
        ("pdks", "", b"* \xff\n", "not valid UTF-8"),
    ],
    ids=["double-quote", "apostrophe", "non-utf8"],
)
def test_forwarded_relative_lib_rewrite_errors_name_the_card(
    tmp_path, monkeypatch, backend, directory, quote, comment, reason
):
    # The odd name is the PDK's: klt refuses to search a netlist folder whose
    # name ngspice splits or transforms (#10634), before any card is rewritten.
    monkeypatch.delenv("PDK_ROOT", raising=False)
    source = tmp_path / "source"
    target = f"{directory}/x.lib"
    _write(source, target, ".lib tt\n.param res=1k\n.endl tt\n")
    carrier = source / "mid.inc"
    card = f".lib {quote}{target}{quote} tt\n"
    carrier.write_bytes(b"* mid\n" + card.encode() + comment)
    netlist = _write(source, "body.cir", ".include mid.inc\n")
    with pytest.raises(sim.SimError) as error:
        _job(
            {"models": {"pdk_root": str(source / directory)}},
            netlist,
            source,
            backend=backend,
        )
    cause = error.value.__cause__
    assert isinstance(cause, st.IncludeStagingError)
    assert str(error.value) == f"backend '{backend}': {cause}"
    for detail in (str(carrier), "line 2", target, reason):
        assert detail in str(cause)
