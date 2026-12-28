- **One shared PDK-isolation test fixture replaces 35 per-file copies**
  (#9013; tests only — no `klt` behaviour or JSON change). The 35
  `test_gen_*`, `test_gen_compose_*` and `test_layout_plan_*` modules that
  each carried a byte-identical `_isolate` autouse fixture now opt into the
  `pdk_isolation` fixture in `tests/helpers/pdk_install_fixtures.py`
  (`pytestmark = pytest.mark.usefixtures("pdk_isolation")`). The fixture
  also empties `pdk.SHARED_ROOTS`, which the copies missed, so a host
  `~/pdks` install can no longer leak into those results.
