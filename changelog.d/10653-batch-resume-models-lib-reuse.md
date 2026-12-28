- **`klt sim --backend batch --resume` says when its corners ran under two
  versions of a worker-read `models.lib`** (#10653). When the request's
  `models.lib` is one the worker reads from its own PDK and the runner image
  changed between an interrupted run and its resume, the resumed report could
  put corners simulated under the old library beside corners simulated under
  the new one without a word. Each collected job now names the corners it
  returned (`corner_ids` on `environment.remote` and each `fleet[]` entry), a
  batch checkpoint and the completion record of a finished run keep the
  library hash the worker reported for each corner, and a resumed report
  compares them in
  `environment.resume.models_lib_reuse`. A report that mixes libraries
  carries a `resume_models_lib_mixed` warning; one that reuses a corner whose
  library was never recorded carries `resume_models_lib_unverified`. A resume
  where the library did not change still reuses its corners and reports
  `match`. Neither warning changes the status or reruns a corner.
