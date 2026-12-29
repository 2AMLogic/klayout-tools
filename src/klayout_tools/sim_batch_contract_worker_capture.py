"""Source template for the stdlib-only batch worker capture."""

#: The worker-side capture program. It is passed to ``python3 -I -c`` as one
#: shell-quoted argument (never interpolated with untrusted text); request
#: values arrive as ``sys.argv`` and everything it observes is serialised with
#: :mod:`json`. Stdlib only, every probe individually guarded and bounded, and
#: it always exits 0 -- a failed capture is a ``diagnostics`` entry, never a
#: job failure. Only allowlisted environment variables are read.
WORKER_CAPTURE_TEMPLATE = r"""
@DESCRIPTOR_READER@
@LAUNCHER_READER@
import hashlib, json, os, shutil, sys
import subprocess as sp
BAN, STR, T = @BAN@, @STR@, @TIMEOUT@
capture_digest = sys.argv[1] != "--omit-binary-digest"
args = sys.argv[1:] if capture_digest else sys.argv[2:]
pinned_root = None
if args[0] == "--pdk-root":
    pinned_root, args = args[1], args[2:]
out, req_bin, variant, staged = args[:4]
model_names = args[4:4 + @MODELS@]
diag = []
def clip(v, n=STR):
    if not isinstance(v, str):
        return None
    v = "".join(c if (c >= " " or c in "\n\t") else "?" for c in v)
    return v[:n]
def guard(label, fn, default=None):
    try:
        return fn()
    except BaseException as exc:
        diag.append(label + ": " + clip(type(exc).__name__ + " " + str(exc), 160))
        return default
def read(path, n):
    with open(path, "rb") as h:
        return h.read(n + 1)[:n].decode("utf-8", "replace")
def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()
doc = {"schema": 1}
def launcher(path):
    # What the selected executable is and, for a launcher script, the chain
    # it execs through -- the client's ``ngspice_build.probe_engine_build``
    # shape (#11664).
    kind, chain = what_runs(path)
    s = {"binary_kind": kind}
    if kind == "launcher":
        s["launcher_target"] = chain[-1] if chain else None
        s["launcher_target_sha256"] = (
            None if not chain else file_sha256(chain[-1]))
    return s
def sim():
    sel = req_bin or os.environ.get("KLT_NGSPICE_BINARY") or "ngspice"
    src = "request" if req_bin else ("KLT_NGSPICE_BINARY" if os.environ.get("KLT_NGSPICE_BINARY") else "PATH")
    path = shutil.which(sel)
    s = {"requested_binary": clip(sel), "binary_source": src,
         "selected_path": clip(path) if path else None, "version_banner": None,
         "version_probe": "unavailable"}
    if path:
        if capture_digest:
            s["binary_sha256"] = guard("simulator digest", lambda: file_sha256(path))
            s.update(guard("simulator launcher", lambda: launcher(path), {}))
        try:
            r = sp.run([path, "--version"], stdin=sp.DEVNULL,
                               stdout=sp.PIPE, stderr=sp.STDOUT,
                               timeout=T)
            s["version_banner"] = clip(r.stdout[:BAN * 4].decode("utf-8", "replace"), BAN)
            s["version_probe"] = "ok" if r.returncode == 0 else "exit_%d" % r.returncode
        except sp.TimeoutExpired:
            s["version_probe"] = "timeout"
        except BaseException as exc:
            s["version_probe"] = "error"
            diag.append("simulator probe: " + clip(type(exc).__name__, 80))
    else:
        diag.append("simulator binary not found on worker")
    return s
doc["simulator"] = guard("simulator", sim, {"selected_path": None, "version_banner": None})
@STORE_EVIDENCE@
def pdk():
    root = os.environ.get("PDK_ROOT")
    p = {"variant": clip(variant) or None, "root": clip(root), "stamp_scheme": None,
         "stamp_sha256": None, "stamp_text": None, "models_staged": staged == "1",
         "install": None, "store_layout": None}
    tree = guard("pdk variant", lambda: evidence_tree(root, variant, pinned_root))
    vdir = None
    if tree is not None:
        search_root, vdir = tree
        p["install"] = guard("pdk install", lambda: store_install(vdir))
        p["store_layout"] = guard("pdk store layout", lambda: store_layout(vdir, search_root))
    if root and variant:
        # Preserve the root/<variant> stamp used for revision comparison (#6445).
        try:
            text = read(os.path.join(root, variant, "SOURCES"), 16384)
        except OSError as exc:
            diag.append("pdk stamp unreadable: " + clip(type(exc).__name__, 80))
        else:
            norm = "\n".join(l.rstrip() for l in text.replace("\r\n", "\n").strip().split("\n"))
            p["stamp_scheme"] = "sources-sha256"
            p["stamp_sha256"] = hashlib.sha256(norm.encode("utf-8")).hexdigest()
            p["stamp_text"] = clip(norm, 1000)
            return p
    elif staged != "1":
        diag.append("pdk root or variant unknown on worker")
    # Without SOURCES, read the marker where the install evidence does (#10102):
    # the resolved variant tree, else the #5318 nested bundle link.
    if vdir is None:
        if not (root and variant):
            return p
        vdir = os.path.join(root, variant)
    sv = guard("pdk store stamp", lambda: store_version(vdir))
    if sv:
        p["stamp_scheme"] = "store-version-sha256"
        p["stamp_sha256"] = hashlib.sha256(sv.encode("utf-8")).hexdigest()
        p["stamp_text"] = clip("store:" + sv, 1000)
    return p
doc["pdk"] = guard("pdk", pdk, {"variant": clip(variant) or None})
def cpu():
    for line in read("/proc/cpuinfo", 1 << 18).split("\n"):
        if line.lower().startswith("model name") and ":" in line:
            return clip(line.split(":", 1)[1].strip())
    diag.append("cpu model not reported")
doc["cpu_model"] = guard("cpu", cpu)
doc["omp_num_threads"] = clip(os.environ.get("OMP_NUM_THREADS"), 40)
def manifest():
    path = os.environ.get("KLT_IMAGE_MANIFEST")
    for cand in ([path] if path else []) + ["/etc/klt-image-manifest.json", "/opt/klt/image-manifest.json"]:
        if not os.path.isfile(cand):
            continue
        data = json.loads(read(cand, 65536))
        if not isinstance(data, dict):
            raise ValueError("manifest is not an object")
        keep = ("pdk", "pdk_snapshot", "pdk_ref", "pdk_pinned", "ngspice_version",
                "klt_ref", "built_at", "image_id")
        m = {k: (data[k] if isinstance(data[k], (bool, int)) else clip(data[k]))
             for k in keep if k in data and isinstance(data[k], (str, bool, int))}
        m["path"] = clip(cand)
        return m
    return None
doc["image_manifest"] = guard("image manifest", manifest)
def model_inputs():
    if staged != "1":
        return None, None
    base = os.environ.get("EDA_INPUT_DIR") or "."
    found = []
    for name in model_names:
        found.append({"name": clip(name), "sha256": file_sha256(os.path.join(base, name))})
    return found[:@MODEL_REPORT@], closure_digest(found)
def closure_digest(found):
    # Mirror of the client's `model_inputs_closure_digest`: sha256 over the
    # sorted (name, sha256) pairs of every file hashed, by the name the job
    # was given. No digest (None) unless every file hashed.
    if not found:
        return None
    pairs = []
    for name, entry in zip(model_names, found):
        if not isinstance(entry["sha256"], str):
            return None
        pairs.append((name, entry["sha256"]))
    h = hashlib.sha256()
    for name, sha in sorted(pairs):
        h.update(name.encode("utf-8") + b"\0" + sha.encode("ascii") + b"\n")
    return {"count": len(pairs), "sha256": h.hexdigest()}
doc["model_inputs"], doc["model_inputs_closure"] = guard(
    "model inputs", model_inputs, (None, None))
doc["diagnostics"] = diag[:20]
body = json.dumps(doc, ensure_ascii=True)
tmp = out + ".tmp"
with open(tmp, "w") as h:
    h.write(body)
os.replace(tmp, out)
"""  # noqa: E501
