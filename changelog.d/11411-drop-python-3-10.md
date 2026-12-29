- **Python 3.10 is no longer supported; the floor is now 3.11** (#11411):
  `requires-python` is `>=3.11`, so an install on 3.10 no longer resolves.
  Python 3.10 reached end of life in October 2026, and holding the floor
  there kept `uv.lock` on Pillow 12.3.0 because Pillow 13.0.0 requires 3.11.
  The lock now takes Pillow 13.0.0 and drops the 3.10-only package forks and
  `exceptiongroup`. CI, the publish jobs and the prebuilt native wheels
  (`cp311-abi3`) all start at 3.11, and a pull request tests 3.11 and 3.12
  in place of 3.10 and 3.12. Python 3.10 users should stay on the last
  release that supported it.
