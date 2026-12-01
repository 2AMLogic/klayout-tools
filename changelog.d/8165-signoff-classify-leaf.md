- **`klt signoff`'s envelope classifier is its own leaf module** (#8165):
  `_classify` and the typed-shape validation it feeds moved out of the
  6,337-line `signoff.py` into `signoff_classify.py`, and the inline
  `if/elif` chain ahead of the `_STRUCTURAL_KINDS` predicate table (#2839)
  folded into that same table as one `_is_*_shape` entry per kind, in the
  same recognition order. Behaviour-preserving: no JSON field, error
  message or classification result changes, and `build.grading_ruleset_id`
  still covers the code (it hashes every `signoff*.py`). The attestation
  path (`signoff_attest_item8`) now recognises cited envelopes without
  importing the orchestrator, and `_classify`'s complexity-baseline entry
  (15 > 10) is retired. `signoff._classify` still resolves for callers.
