- **Request documents accept the `_comment` annotation on every verb**
  (#10096). `klt lvs` refused a request document carrying a top-level
  `_comment` key (`unknown field(s) in `klt lvs` request document: _comment`)
  from 0.10.1 (#9675) through 0.10.9, while `klt gen-compose` accepted the
  same key and `klt synthesize`, `klt place-and-route` and `klt sta` treated
  it as the sanctioned annotation -- so a generated request could record its
  re-run instruction for one verb and be a hard error for the next.
  `klt lvs`, `klt drc`, `klt extract` and `klt route` now accept it too --
  at the top level, and for `klt lvs` inside `layout`, `reference`,
  `options` and `hints` -- and ignore it: any JSON value, never read,
  validated or echoed. `klt drc`, `klt extract` and `klt route` had rejected
  the key since their own unknown-field checks landed (before 0.10.0).
  Every other unknown key is still an application error (exit 1) with the
  same message; `_typo`, `_commment` and `_other` gain no exemption, and no
  report changes.
