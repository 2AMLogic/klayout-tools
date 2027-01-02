# `klt artifact`

Client for the fleet artifact store (issue #4063). Evidence bytes that are too
large for git, such as sim outputs and signoff campaign results, go to an
object store through an **artifact broker**. Git keeps a small **manifest** that
names each object by its sha256, plus whatever Markdown summary the repo
writes beside it. `klt` and a reviewer then check the bytes by hash.

```
klt artifact put FILE... [--manifest PATH [--keep-existing-producer]]
    [--repo OWNER/NAME] [--name N | --name-prefix PREFIX [--name-root DIR]]
    [--media-type T] [--producer-tool T] [--producer-version V] [--commit SHA]
    [--broker URL] [--format text|json]
klt artifact preflight [--repo OWNER/NAME] [--broker URL] [--format text|json]
klt artifact get REF -o OUT|- [--repo OWNER/NAME] [--force] [--broker URL]
    [--format text|json]
klt artifact get MANIFEST --all -o DIR [--prefix NAME/] [--force] [--broker URL]
    [--format text|json]
klt artifact verify MANIFEST[#SELECTOR] [--broker URL] [--format text|json]
klt artifact verify MANIFEST[#SELECTOR] --presence [--broker URL] [--format text|json]
klt artifact verify MANIFEST[#SELECTOR] --local [--root DIR] [--format text|json]
klt artifact test-store --dir DIR [--port N] [--format text|json]
```

Access: evidence bytes are **private** and manifests are **public**. A manifest
commits safely to a public repo, but only callers the broker admits can
resolve its `uri`s. The broker has no public-read route.

To test a script that calls these commands, run it against
[`klt artifact test-store`](#testing-against-a-test-store-test-store), a
stand-in for the store that ships with `klt`. It is not evidence storage.

## Configuration

| Setting | Flag | Environment | Default |
|---|---|---|---|
| Broker base URL | `--broker` | `KLT_ARTIFACT_BROKER` | none: required |
| Repo the objects belong to | `--repo` | `KLT_ARTIFACT_REPO` | the `origin` remote of the current directory |

With neither `--repo` nor `KLT_ARTIFACT_REPO`, the repo is the last two path
segments of the `origin` remote's URL, whatever that URL is: a clone whose
`origin` is the local path `/tmp/acme/local.git` stores under `acme/local`.
[`klt artifact preflight`](#preflight) reports the repo a `put` from the
current directory would use, which of the three named it, and whether the
broker accepts a put for it.

Use an HTTP or HTTPS broker URL without credentials, a query or a fragment.
Presigned URLs from the broker can include a query, which the client sends
unchanged. Both URLs must have a host that Python can encode with IDNA.
Percent-encode spaces and non-ASCII characters in paths and queries before
signing. If either URL fails these checks or contains an invalid port,
unmatched IPv6 brackets, a raw space or a control character, `klt` and the
standalone verifier exit `1` without printing the URL. In JSON mode the
error code is `bad_url`.

The broker identifies the caller by its network identity, so `klt` holds no
token, key or cloud credential and does not use a cloud SDK. If the broker
refuses, `klt` reports the refusal and stops. It never falls back to a local
copy or a direct store path.

## The wire contract

`klt` sends `POST <broker>/v1/put|get|stat|delete` with a JSON body
`{"kind": "evidence", "repo": "owner/name", "sha256": "<hex>", "size": N}`.
`size` is sent for `put` only. `delete` takes the `stat` body.
[`verify --presence`](#quick-presence-check---presence-issue-12599) also sends
`POST <broker>/v1/list`, whose body names a repo and no object:
`{"kind": "evidence", "repo": "owner/name", "limit": 1000, "cursor": "<next>"}`,
with `cursor` left out of the first call.

Every such `POST`, each 429 retry included, also carries three
caller-reported run headers, read from the environment (2AMLogic/2am#9181):

- `X-Loom-Artifact-Kind: evidence` — always.
- `X-Loom-Sweep-Id` — `LOOM_SWEEP_ID`, when it fully matches
  `[A-Za-z0-9][A-Za-z0-9._:-]{0,127}`.
- `X-Loom-Run-Repo` — `LOOM_REPO`, when a valid sweep ID is sent and it
  fully matches `[A-Za-z0-9._-]{1,128}/[A-Za-z0-9._-]{1,128}`, with neither
  component `.` nor `..`.

An unset or malformed value leaves its header off and never fails the
request. A malformed sweep ID takes the run repo header with it; a malformed
repo costs only itself. The body's `repo` is still the object's repo, and
`X-Loom-Run-Repo` is the **calling run's** repo: the two can differ. The
presigned `PUT` and `GET` carry none of these headers. On the broker side an
absent or malformed header is recorded as `unreported` on the request's span
and costs nothing else (2AMLogic/2am `infra/artifact-store/README.md` §
"Correlation headers").

- **put** answers `{key, url, method, headers, expires_at, exists: false}`.
  `klt` uploads the file with exactly those `headers`, plus `Content-Length`
  if the broker did not list it. It sends nothing else: no implicit
  `Content-Type`. If the broker bound the upload to an
  `x-amz-checksum-sha256` that is not the file's digest, `klt` refuses before
  sending a byte. If the object already exists, the answer is
  `{key, exists: true}`. Objects are immutable and named by their digest, so
  that is a success and nothing is re-sent. [`preflight`](#preflight) sends
  this request for a fixed probe digest and uploads nothing, whichever of the
  two answers comes back.
- **get** answers a presigned GET URL, or a 404 `not_found`.
- **stat** answers `{key, exists, size}`.
- **list** answers `{objects: [{key, size}, ...], next}`: objects stored
  under the repo's prefix, at most `limit` of them (1 to 1000; the broker's
  own default is 100), and `next` only while more follow. `klt` sends `next`
  back as the `cursor` of the following call, treats it as opaque, and
  relies on no order among the objects. An object with no `key` or no
  integer `size`, an `objects` that is not a list, or a `next` that is not
  a string makes the answer unusable (`broker_bad_response`). Repeated
  observations of a manifest key must agree on its size, even across pages.
  A broker without the route answers 404, 405 or 501. A caller without a
  `list` grant for the requested repo gets 403 `not_granted`.
- **delete** answers any 200 JSON object. The broker owns authorization and
  any retention policy; `delete` never lists, so it deletes only objects
  it is told to name. A broker without `/v1/delete` answers a route-level
  refusal (404, 405 or 501) — since `stat` had already confirmed the object
  present, `klt` surfaces that as `unsupported_operation` (exit 1).
  Other refusals, including 403 and 503, keep `broker_refused`.
- A **refusal** is `{"error", "message"}` with a 4xx or 5xx status. Examples
  are 403 `repo_firewalled`, `repo_unknown`, `not_granted` or `unknown_caller`,
  503 `fleet_unavailable`, 429, and 502 `store_error`.

**Presigned URLs are bearer credentials for five minutes.** `klt` keeps them
in memory and hands them to Python's `http.client` in-process. A URL is never
printed, logged, put in an error message, written to a manifest or passed in
argv. When the store rejects a transfer, `klt` reports only the HTTP status,
the store's short error code and, when the error body carries one, the store's
request id — each only as a bounded run of plain characters, because an S3
error body can echo the signed request.

## Manifest

```json
{
  "schema_version": 1,
  "entries": [
    {
      "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
      "size": 18234,
      "kind": "evidence",
      "producer": {"tool": "klt", "version": "0.4.2", "loom.repo": "owner/name",
                   "commit": "0123456789abcdef0123456789abcdef01234567"},
      "uri": "artifact:evidence/owner__name/9f/9f86d081…",
      "name": "sim/run1/report.json",
      "media_type": "application/json"
    }
  ]
}
```

Each entry carries exactly `sha256`, `size`, `kind`, `producer` (`tool`,
`version`, `loom.repo`, `commit`) and `uri`. `name` and `media_type` are
optional. An unknown field or a malformed one fails the whole manifest.

- The `uri` is a logical name, `artifact:<key>`, that only the broker
  resolves (operator ruling H1, 2AMLogic/2am#5553). `<key>` is the broker's
  own `key`, verbatim; `klt` never assembles it. The `uri` names no storage
  location, so there is nothing to configure and a manifest is safe to commit
  to a public repo.
- `get` and `verify` accept the `artifact:` scheme only. Any other `uri`,
  `s3://` included, fails the manifest with `invalid_manifest`.
- `name` defaults to the file's path relative to its git checkout, or to the
  bare file name outside a checkout. It is never an absolute path. `put
  --name-prefix` sets it instead to `PREFIX/` plus the path relative to
  `--name-root` (see [`put`](#put)).
- `producer.commit` defaults to `git rev-parse HEAD` in the current directory,
  and is `null` outside a checkout.
- `put --manifest PATH` merges into the file, creating it if needed. An entry
  with the same `sha256` and `name` as an existing entry replaces it, so that
  entry's `producer` becomes the current run's. `put --keep-existing-producer`
  leaves the existing entry as it is instead (see
  [Merging into an existing manifest](#merging-into-an-existing-manifest---keep-existing-producer)).
- On POSIX, a manifest `put` creates has the permissions of any file created
  in that directory: `0666` less the umask (`0664` under `0002`, `0644` under
  `0022`, `0600` under `0077`), or what the directory's default ACL gives. A
  merge keeps the permission bits of the manifest it replaces, whatever the
  umask: a `0664` manifest stays `0664`, and one narrowed to `0640` or `0600`
  stays narrowed. The merged manifest is a new file moved over the old one, so
  only those bits carry over, not the old file's owner, group or ACL.

## `put`

`put` hashes each file, asks the broker for a put, uploads, and emits one entry
per file. It exits `0` when every file is stored or was already present.

`--format json`: `{schema_version: 1, status: "stored", manifest, entries,
objects: [{sha256, key, uploaded}], merge}`. `uploaded` is `false` for an
object that was already stored. `merge` is `{appended, restamped}` for a run
with `--manifest` and `null` for one without (see
[Merging into an existing manifest](#merging-into-an-existing-manifest---keep-existing-producer)).

### A stalled upload is retried

A presigned PUT that fails in transit, because the store stops answering or the
connection is reset, is tried again on a fresh connection, the file rewound to
its first byte, up to 3 attempts in all. Before the second attempt `klt` sleeps
a random time up to 1 s and before the third up to 4 s (full jitter, as for a
429), so a stall costs one transfer timeout, not the whole publish. A small PUT
is idempotent, an object being named by its sha256, so a retry after a lost
answer stores the same bytes.

### A busy store is asked again

A `503` from the store (its `SlowDown` and `ServiceUnavailable`) or a `500`
(its `InternalError`) asks for the same request again, so `klt` sends the
presigned PUT again: the same file from its first byte, to the same URL with
the same headers, and with no second presign. The status alone decides, so a
`503` whose error body cannot be read is retried too.

These retries share the attempts of a stalled upload. Each presigned URL gets
3 attempts in all, whether an attempt failed in transit or was answered `500`
or `503`, with the same sleeps before the second and third attempts (up to
1 s, then up to 4 s) and none after the last. A dropped connection followed by
two `503`s is therefore three PUTs, two sleeps and one presign. Once the upload
succeeds, a `put` of several files carries on with the next file and writes
one entry per file.

If the last attempt is still answered `500` or `503`, `klt` exits `1` with
`transfer_failed`. In `--format json` the `error` then carries `attempts: 3`
beside the store's last answer (`http_status`, `store_code` and
`store_request_id`) and the object's `name`, `key` and `sha256`. The manifest
is not written.

### A refused URL is presigned again once

If the store returns `403` on the first wire PUT for an object, `klt` asks the
broker for a fresh presigned URL once, with no backoff. The fresh answer must
name the original key, and any bound checksum header must match the file's
digest. The next PUT rewinds and reads from the same open file. If the fresh
answer reports the object already stored, `klt` skips the PUT and reports
`uploaded: false` in JSON or `present` in text.

Only a `403` on the first wire PUT earns a fresh URL. A `403` on a later
attempt (after a transport retry, or after a `500` or `503`) or on the fresh
URL ends the upload immediately, so a `503` followed by a `403` is two PUTs and
one presign. The fresh URL has 3 attempts of its own. Any other non-200
answer, such as a `400` or a `501`, ends the upload at once. A `GET` is still
attempted once, whatever the store answers, because a sink that has already
received bytes cannot be fed them twice.

When the attempts run out, `klt` exits `1` with `transfer_failed`, and in
`--format json` the `error` carries `attempts: 3`. If the last attempt failed
in transit, the error carries no store answer. If the store answered it, the
error also carries `http_status`, `store_code` and `store_request_id`. A
rejection that ended the upload before the attempts ran out carries those
three fields and no `attempts`. If the client receives the status but reading
the error body fails, it still uses that status to decide whether to retry.
The code and request ID are then `null`.

### A failed broker request identifies the input

If the broker refuses a PUT URL, keeps rate-limiting the request or cannot
be reached, stderr and JSON `error.message` give the entry name and full
SHA-256 before the broker diagnostic. An empty name falls back to the input
path in the message. This applies to both the initial request and the fresh
request after a store `403`.

In `--format json`, the schema-v1 `error` includes `name` (the entry name),
`path` (the file argument exactly as supplied) and `sha256`. For example,
`--name-prefix p --name-root in ./in/f2.txt` gives `name` of `p/f2.txt` and
`path` of `./in/f2.txt`. A failed presign supplies no `key`.

- `broker_refused` retains `broker_status`, `broker_error` and `broker_message`.
- `broker_rate_limited` retains those fields plus `attempts` and, when the
  broker supplied a retry delay, `retry_after_s`.
- `broker_unreachable` has no broker response fields.

`put` exits `1` with empty stdout. Earlier files stay stored, later files
receive no requests and the manifest stays untouched.

### A rejected upload names its object

When the store rejects the upload, the error also names the object key.
The message is `NAME (key KEY, sha256 SHA): ` followed by
the store's answer, for example:

```
klt artifact put: report.json (key evidence/acme__widgets/1e/1e49…, sha256 1e49…): presigned PUT was rejected: HTTP 403 (AccessDenied), request 4442587FB7D0A2F9
```

`, request <id>` appears only when the store's error body carried a request
id; the broker's own JSON replies carry none. In `--format json` the `error`
carries `name`, `key` and `sha256` beside `http_status`, `store_code` and
`store_request_id` (and `attempts`, when a `500` or `503` outlived its
retries), and `NAME` is the entry's `name`. Only `put` names the
object: a `GET` the store refuses, from `get` or `verify`, reports the store's
answer alone, as before.

The retry is per upload. With several files, the first one whose upload is
rejected for good, or cannot be completed, still stops the run with exit `1`:
the files before it are stored, and the manifest is not written.

### A manifest that cannot be written

`--manifest` is merged once every file is stored, and the OS can refuse that
write: the directory does not take the `.manifest-*.tmp` file the merged
manifest is written to, or that file cannot be moved over the manifest. `put`
then exits `1` with `error.code: "write_failed"`, the same code as a `get
--all` output that cannot be written and the counterpart of the
`unreadable_input` of a manifest that cannot be read. The manifest is left
exactly as it was, contents and permissions, no temporary file is left behind,
and stdout stays empty;
the error goes to stderr as for any other failure. Its message names the
manifest as it was passed and the OS reason:

```
klt artifact put: cannot write manifest evidence/m.json: Permission denied
```

The files are stored already. Once the manifest can be written, the same
command finds them present and records them without sending them again.

### Naming many files (`--name-prefix`)

```
klt artifact put FILE... --name-prefix PREFIX [--name-root DIR] [--manifest PATH]
```

`--name` names one file, so a collection whose entries must be named
`<collection>/<id>/corners/<name>.log`, the layout a consumer then selects by
with `get MANIFEST#NAME`, took one `put` and one interpreter start per object.
`--name-prefix` stores any number of files in one run and names each one
`PREFIX/<the file's path relative to DIR>`:

- `DIR` is `--name-root`, else the current directory. Both it and each file are
  resolved first, so a symlink is followed and the name does not depend on how
  the file was spelled on the command line.
- The prefix and the path are joined by exactly one `/`: `--name-prefix
  coll/run-1` and `--name-prefix coll/run-1/` name alike. An empty prefix names
  by the relative path alone.
- Before the broker is asked anything, `put` exits `2` when a file does not lie
  under `DIR`, when two files would get one name, when `--name-prefix` is given
  with `--name`, or when `--name-root` is given without `--name-prefix`.
  Nothing is uploaded and the manifest is not touched.

This is the writer-side twin of
[`get --all`](#restoring-a-whole-manifest---all): store a run with
`--name-prefix <collection>/<id>/ --name-root <staged>` and bring it back with
`klt artifact get MANIFEST --all -o <collection>/<id>`.

### Merging into an existing manifest (`--keep-existing-producer`)

```
klt artifact put FILE... --manifest PATH [--keep-existing-producer]
```

`put --manifest PATH` identifies an entry by its `sha256` and `name` together.
For each file it puts:

- If the manifest has no entry with that pair, the entry is appended. The same
  bytes under a new name are a new entry, even though the store already holds
  the object and the file is reported `present`.
- If the manifest has one, the default is that the new entry replaces it in
  place. The entry keeps its position and takes this run's `producer`, so a
  run from a later commit or another `klt` version changes `producer.version`
  and `producer.commit` on every entry it puts again.
- With `--keep-existing-producer` the existing entry is left exactly as it is,
  in its position. A resumed run then only appends, and the manifest's git
  diff is purely additive.

The flag keeps the whole existing entry, not only its `producer`: a
`--media-type` given on the resuming run does not change an entry that is
kept. The flag needs `--manifest`. Without one, `put` exits `2` before the
broker is asked anything.

With or without the flag, a run with `--manifest` reports what the merge did:

- `merge.appended` counts the entries added to the manifest.
- `merge.restamped` counts the existing entries whose `producer` this run
  changed. An entry replaced by one with an identical `producer` is not
  counted, and with `--keep-existing-producer` the count is always `0`.
- `entries` holds, for each file in argument order, the entry as the manifest
  now has it. For a kept entry that is the existing one, not the one this run
  built. `objects[].uploaded` still says, per file, whether bytes were sent.
- In text, the last line is `manifest: PATH (N appended, M re-stamped)`, after
  the `stored` or `present` line of each file.

For example, `old.txt` was stored from an earlier commit. A resume puts it
again beside `new.txt` and `alias.txt`, a copy of `old.txt`:

```
$ klt artifact put old.txt new.txt alias.txt --manifest m.json --keep-existing-producer
present 0a78ee5b…e7ac1a            10  old.txt
stored  ffcf40a6…60d9f8            10  new.txt
present 0a78ee5b…e7ac1a            10  alias.txt
manifest: m.json (2 appended, 0 re-stamped)
```

The same run without the flag, on the same starting manifest, reports
`2 appended, 1 re-stamped`. Repeating either command reports
`0 appended, 0 re-stamped`. The file is rewritten each time in `put`'s own
formatting, so a manifest that `put` wrote comes out byte for byte the same.

## `preflight`

```
klt artifact preflight [--repo OWNER/NAME] [--broker URL] [--format text|json]
```

`put` finds out that the broker refuses its repo only when it has a file to
hash, and for a harness that is after the run that produced the file: an hour
of simulation, then `403 repo_unknown` on the first of 500 objects (issue
#12545). `preflight` asks the broker the same question with nothing to store,
so a harness can run it before it submits the job:

```
$ klt artifact preflight --repo acme/widgets
accepted: the broker takes evidence puts for acme/widgets (repo from --repo)
$ ./run-the-long-job.sh
$ klt artifact put out/* --repo acme/widgets --manifest evidence/artifacts.manifest.json
```

Run it where, and as, the `put` will run: from the same directory, with the
same `--repo`, `--broker` and environment, on the same host. The broker
identifies the caller by its network identity, so an answer obtained on
another machine says nothing about this one. It takes no `FILE` and no
`--manifest`; either is a usage error (exit `2`).

What it does:

- It resolves the broker and the repo as `put` does: `--broker`, then
  `KLT_ARTIFACT_BROKER`; `--repo`, then `KLT_ARTIFACT_REPO`, then the `origin`
  remote of the current directory.
- It sends one `POST <broker>/v1/put`, the request `put` sends, with `kind`
  `evidence`, the resolved `repo`, and the digest and size of a fixed 23-byte
  probe document: sha256
  `998c3debb7bce6a71279cb3c36b20823afb8467c132c4a210266de1013d5da8c`. It asks
  `put` and not `stat` or `get` because a broker can let a caller read a repo
  it may not write to.
- It holds the answer to what `put` holds it to before sending a byte: the
  `key` names the digest and can be written as an `artifact:<key>` `uri`, and,
  unless the broker reports the probe already stored, the answer carries a
  well-formed presigned `PUT` URL that is bound to no other checksum.
- Then it stops. The probe is never uploaded: no connection to the store is
  opened, no object is created, and no manifest is read or written. A
  presigned URL in the answer is discarded unused and, like every other, is
  never printed, logged or put in an error.

It exits `0` only when the broker accepts. `--format json`:
`{schema_version: 1, status: "accepted", repo, repo_source, kind}`. `repo` is
the repo the broker was asked about, `kind` is `evidence`, and `repo_source`
says what named the repo: `flag` (`--repo`), `env` (`KLT_ARTIFACT_REPO`) or
`origin` (the git remote). An `origin` repo is an inference, so check that it
is the one you meant, and pass `--repo` or set `KLT_ARTIFACT_REPO` if not.

Before submitting a job, check for the
[test store marker](#every-report-says-it-came-from-a-test-store).
If `test_store` is `true`, only the loopback store accepted the probe.
Run `preflight` again with the fleet broker URL to confirm fleet access.

### A refusal names the repo that was refused

A broker refusal exits `1`. The message is the resolved repo, what named it,
and the broker's own code and message:

```
$ klt artifact preflight
klt artifact preflight: acme/local (repo from the git origin remote): artifact broker refused put (HTTP 403): repo_unknown: this repo is not in the fleet manifest
```

In `--format json` the `error` keeps `code: "broker_refused"` with
`broker_status`, `broker_error` and `broker_message`, as from any other
subcommand, and adds `repo` and `repo_source`:

```json
{
  "schema_version": 1,
  "error": {
    "command": "artifact preflight",
    "message": "acme/local (repo from the git origin remote): artifact broker refused put (HTTP 403): repo_unknown: this repo is not in the fleet manifest",
    "code": "broker_refused",
    "broker_status": 403,
    "broker_error": "repo_unknown",
    "broker_message": "this repo is not in the fleet manifest",
    "repo": "acme/local",
    "repo_source": "origin"
  }
}
```

Nothing but an accepting answer is success. Each of these also exits `1`:

| `error.code` | When | `repo`, `repo_source` |
|---|---|---|
| `broker_unconfigured` | no `--broker` and no `KLT_ARTIFACT_BROKER` | absent: the broker is resolved first |
| `bad_url` | the broker URL is malformed | absent |
| `repo_unconfigured` | no `--repo`, no `KLT_ARTIFACT_REPO` and no usable `origin` | absent: there is no repo |
| `bad_repo` | the repo is not a storable `owner/name` | absent |
| `broker_refused` | the broker refuses the put (`repo_unknown`, `not_granted`, `repo_firewalled`, `fleet_unavailable`, …) | present |
| `broker_rate_limited` | the broker still answers 429 after the [retries](#rate-limiting) every broker call gets | present |
| `broker_unreachable` | the broker cannot be reached | present |
| `broker_bad_response` | the answer is not a JSON object, names no `key` or a `key` no `uri` can carry, has malformed `headers`, or offers no presigned `PUT` for a probe it does not hold | present |
| `key_mismatch` | the `key` does not name the probe's digest, or the upload is bound to another checksum | present |
| `bad_url` | the presigned URL is malformed (it is not printed) | present |

The first four fail before the broker is asked anything.

### What `accepted` does not promise

`accepted` is the broker's answer at the moment it was asked, for this
caller, this repo and kind `evidence`. It confirms current broker access
only, and reserves nothing. The `put` that follows the run can still fail:

- the broker can refuse then what it accepted before (a grant withdrawn, a
  repo firewalled), or be unreachable or rate-limiting;
- the store can reject or drop the upload (`transfer_failed`), which only a
  real upload finds out;
- the files themselves can be refused: unreadable (`unreadable_input`) or
  outside the store's 1 byte to 5 GiB (`bad_size`);
- the manifest can be unwritable (`write_failed`).

So keep handling `put`'s exit code. `preflight` moves the common failures, a
wrong or unknown repo and a caller with no grant, to before the run; it does
not make them impossible after it.

## `get`

`REF` is one of:

- a sha256, stored under `--repo`;
- an `artifact:<key>` URI, exactly as a manifest entry's `uri` publishes it
  (see [Manifest](#manifest)), so a `uri` copied out of a manifest can be
  handed straight back:
  `klt artifact get "artifact:evidence/<OWNER>__<REPO>/fd/fd16...2147" -o -`;
- `MANIFEST[#SELECTOR]`, where `SELECTOR` is an entry's `sha256` or `name`. A
  manifest with a single entry needs no selector.

For a manifest entry or an `artifact:` URI, the repo comes from the stored
key's `evidence/<owner>__<name>/` segment. A URI needs no `--repo`, and
`--repo` does not override the key's; it is used only when the key has some
other shape (then `$KLT_ARTIFACT_REPO`, then the git `origin`, as for a bare
sha256). A URI carries no size, so its fetch is checked against the digest and
the broker's key but not against a size. A URI whose key does not end in a
64-digit lowercase hex sha256, a bare `artifact:` included, fails with
`invalid_manifest` before the broker is asked. Only the `artifact:` scheme is
a URI REF: any other string (`s3://...`, `https://...`) is read as a manifest
path.

The bytes are streamed to a temporary file beside `OUT`. They are moved into
place **only** when the recomputed sha256 matches the requested digest (the
manifest's) and the digest the broker's key names, and when the size matches
the entry. Otherwise the temporary file is deleted and `get` exits `1` with
`error.code` set to `hash_mismatch`, `key_mismatch` or `size_mismatch`. If the
broker answers a key other than the manifest `uri`'s key, that is also a
`key_mismatch`.

A download that ends before the `Content-Length` the store announced has
arrived is not a mismatch: nothing shows the bytes are wrong, only that some
are missing. `get` deletes the temporary file and exits `1` with
`transfer_failed` and the message `presigned GET transfer failed: short read,
got N of M bytes`; `--format json` carries `attempts: 1`, because a download
is attempted once. Running it again is the cure. `get --all` stops at that
entry with the same error, and so does `verify`. A complete body is still
judged by its digest, so tampered bytes of the right length are a
`hash_mismatch`.

An existing `OUT` is replaced only with `--force`. Missing
parent directories of `OUT` are created, including intermediate ones, so a
clean checkout can restore an object at its manifest entry name with
`klt artifact get MANIFEST#NAME -o NAME` run from the repo root.

The OS can refuse `OUT`: its directory cannot be created or does not take the
temporary file, or the verified file cannot be moved over `OUT` (with
`--force`, a directory is in the way). `get` then exits `1` with
`error.code: "write_failed"`, the code `get --all` reports for an output it
cannot write. No temporary file is left behind, an existing `OUT` is left as
it was, and stdout stays empty; the error goes to stderr as for any other
failure. Its message names `OUT` as it was passed and the OS reason:

```
klt artifact get: cannot write evidence/report.json: Permission denied
```

`-o -` writes the verified bytes to stdout and no JSON envelope. Errors still
go to stderr. With `--format json`, the success payload is
`{schema_version: 1, status: "verified", sha256, size, key, name, output}`.

### A write that fails mid-download is `write_failed`

A download can fail on this machine and not on the network: the disk fills
(`ENOSPC`) or a file-size limit is reached (`EFBIG`) while the bytes are being
written to the temporary file. `get` and `get --all` then exit `1` with
`error.code: "write_failed"` and an empty stdout. The message names the file
and the OS reason:

```
klt artifact get: cannot write evidence/wave.raw: No space left on device
```

The file named is `OUT`, or for `--all` the failing entry's file under `DIR`.
With `-o -` there is no output file, so it is the temporary file in the system
temp directory. The temporary file is removed and an existing output keeps its
bytes. `get --all` stops at that entry, as for any other output it cannot
write.

A connection that drops mid-download is still `transfer_failed`. A caller
that retries on `transfer_failed` therefore does not retry a full disk, which
a second transfer cannot fix.

### Restoring a whole manifest (`--all`)

```
klt artifact get MANIFEST --all -o DIR [--prefix NAME/] [--force]
```

`--all` restores every entry of `MANIFEST` in one process, each at its
manifest `name` under `DIR` — the layout `klt artifact get MANIFEST#NAME -o
NAME` gives one entry at a time — so a manifest of N entries costs N broker
round trips through one broker client instead of N interpreter starts.
`--all` is explicit, never inferred from `-o`: without it `get MANIFEST`
still restores a single object, and a one-entry manifest still restores that
one file to `-o OUT`.

- Every entry goes through the check of the single-object form: the bytes are
  written only when they re-hash to the manifest's digest, the broker key's
  and the entry's size. A failing entry is recorded and the run goes on to
  the next one; nothing unverified is written for it and no temporary file is
  left behind.
- An entry whose file at `DIR/<name>` already re-hashes to its `sha256` and
  `size` is left alone (`present`). That is what makes an interrupted
  restore resumable: run the same command again and only what is missing or
  mismatched is fetched.
- A file that exists but does not re-hash to its entry is replaced only with
  `--force`; without it that entry is `output_exists` and counts as failed.
- `--prefix NAME/` restores only the entries whose `name` starts with
  `PREFIX`, each still at its full manifest name under `DIR`. A prefix that
  selects no entry is an error (`entry_not_found`), as is an empty manifest:
  nothing selected never reads as success.
- Before the first fetch, the whole run is refused if a selected `name` would
  resolve outside `DIR` — an absolute path, a `..` climb, or a symlink escape
  (`name_escapes_root`, the `verify --local` check) — or if two selected
  entries with different `sha256` would restore to the same file
  (`duplicate_name`).

A long restore writes the same stderr heartbeat as `verify` (issue #8985): a
run still going after 30 s writes `klt artifact get: <done> of <total>
entries restored` to stderr every 30 s, in either format. stdout still
carries the report alone.

As with `verify_manifest` below,
`klayout_tools.artifact_restore.restore_manifest(client, path, output)` takes
any object with the broker client's `fetch_into` method in place of a
`BrokerClient`, so the restore can be exercised offline the same way; its
optional `progress` argument receives the heartbeat lines.

Per-entry `status`:

| Status | Meaning |
|---|---|
| `restored` | Fetched, verified and written |
| `present` | The file was already there and re-hashed to the entry; not fetched |
| `missing` | The broker answered 404 for the object |
| `hash_mismatch`, `key_mismatch`, `size_mismatch` | The fetched bytes failed verification; nothing written |
| `output_exists` | A file that does not re-hash to the entry is already at `DIR/<name>` and `--force` was not given; left untouched |
| `no_name` | The entry has no `name`, so there is nowhere to write it |

Exit codes for `--all`:

- `0` — every selected entry is `restored` or `present`.
- `3` — the run completed and at least one entry is not (`missing`, a
  mismatch, `output_exists` or `no_name`); the report says which.
- `1` — the run did not complete: a malformed or unreadable manifest, an
  empty selection (`entry_not_found`), `name_escapes_root`,
  `duplicate_name`, an entry the client cannot fetch (`bad_kind`), or — as
  for a single `get` — an output path that cannot be written
  (`write_failed`), no broker configured, a broker refusal other than a
  missing object, a rate limit that outlasted the retries, or an unreachable
  broker. Entries restored before the failure are on disk and verified;
  re-run to resume.
- `2` — usage: `--all` with a `#SELECTOR`, a bare sha256 or an `artifact:`
  URI, `--all` with `-o -`, or `--prefix` without `--all`.

`--format json`: `{schema_version: 1, status: "ok"|"failed", manifest, output,
entry_count, failed_count, entries: [{sha256, name, size, status, path}]}`.
`output` is `DIR` as given and each `path` the entry's file under it (`null`
for `no_name`). `--format text` prints one line per entry and a summary line:

```
restored       9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08  sim/run1/report.json
present        fd16a5d1f2b3c4d5e6f708192a3b4c5d6e7f8091a2b3c4d5e6f708192a3b4147  sim/run1/summary.json
sim/artifacts.manifest.json -> out: ok (0 of 2 failed)
```

## `verify`

`verify` stats each entry, then fetches it and re-hashes it. It exits `0` when
every entry is `ok`. It exits `3` when any entry is `missing`, `size_mismatch`,
`hash_mismatch` or `key_mismatch`. It exits `1` on a malformed manifest, a
broker refusal other than a missing object, or a download that fails in
transit (`transfer_failed`). That includes one the store cuts short of its
announced `Content-Length`: the run stops at that entry, and the entry is not
reported as a `hash_mismatch`. A throttled broker (HTTP 429) is
retried with backoff first (see below), so a rate limit that persists fails the
run as `broker_rate_limited`, not as an unverified or mismatched entry.

Store verification with `--format json` emits
`{schema_version: 1, manifest, mode: "store", status: "ok"|"failed",
entry_count, failed_count, entries: [{sha256, name, size, uri, status, ...}]}`.
A [test store](#testing-against-a-test-store-test-store) run instead carries
`mode: "test_store"` and `test_store: true`. Signoff rejects it as evidence.

Two things are additions to that check and leave it as it is.
[`--presence`](#quick-presence-check---presence-issue-12599) asks only whether
the store holds each entry, in a few broker calls and with no download. And a
run that [stops early](#a-run-that-stops-early-issue-12599) now names the
entries it had checked in its error.

### Verifying one entry (`#SELECTOR`, issue #12452)

```
klt artifact verify MANIFEST[#SELECTOR] [--broker URL] [--format text|json]
```

`SELECTOR` is an entry's `sha256` or `name`, as for `get`. Exactly that one
entry is checked — `stat`, then a hashed `get` — and the other entries are
neither stat'ed nor fetched, so confirming one layout out of a manifest that
lists many costs one download, not all of them. The run reports on that entry
alone: `--format json` is the whole-manifest shape with `manifest` the path
without the `#SELECTOR`, one result in `entries` and `entry_count: 1`; the text
report and the heartbeat below count it alone; and the exit code is that
entry's — `0` when it is `ok`, `3` with its per-entry verdict (`missing`,
`size_mismatch`, `hash_mismatch`, `key_mismatch`) otherwise, whatever the state
of the other entries. The manifest is still validated as a whole first, and the
selector follows `get`'s rules: repeated entries for one digest count once,
and a selector matching no entry — or entries of different digests — exits `1`
with `entry_not_found` before any broker request. A broker refusal exits `1`
as for a whole-manifest run.

### Quick presence check (`--presence`, issue #12599)

```
klt artifact verify MANIFEST[#SELECTOR] --presence [--broker URL] [--format text|json]
```

A full `verify` makes two broker calls and one download per entry, and the
broker limits how fast one caller may call it (see
[Rate limiting](#rate-limiting)). A manifest of 5,011 small objects was
reported to take over an hour that way. `--presence` answers a narrower
question in a handful of calls: **is every entry in the store, under its
exact key, with its recorded size?**

- It asks the broker's `list` op which objects each repo in the manifest
  holds, up to 1000 a call, until every entry of that repo is found or the
  listing ends. A repo that holds 5,000 objects is listed in five calls. A
  manifest whose entries belong to several repos lists each of them.
- Nothing is downloaded and no `get` is sent.
- A 403 `not_granted` on `list` switches that repo to `stat`. The check
  still tries `list` for other repos. A missing route (404, 405 or 501)
  switches all remaining repos to `stat`.
- For a repo with N distinct manifest keys, the check requests at most N−1
  pages, then uses `stat` for each undecided key. A single key therefore
  needs just one `stat`. To confirm presence, the answer must say
  `exists: true`, name the entry's own key and give an integer size.
- Conflicting sizes for a manifest key, or a missing size for a listed
  or existing object, stop the run with `broker_bad_response` and exit `1`.
  Other refusals and exhausted retries also exit `1`. The check never
  falls back to a local copy.
- `MANIFEST#SELECTOR` checks the one selected entry. `--presence` with
  `--local` is a usage error (exit `2`).

| Entry status | Meaning |
|---|---|
| `ok` | The store holds an object under the entry's exact key, and its size is the entry's `size`. Its contents were not read |
| `missing` | The store holds no object under that key |
| `size_mismatch` | The object is there with another size, reported as `stored_size` |
| `key_mismatch` | From `stat` only: the key the broker gives the entry's repo and digest is not the key in the entry's `uri` |

The exit code is `0` when every entry is `ok` and `3` otherwise, as for a
full verify.

With `--format json` the report is `{schema_version: 1, manifest, mode:
"presence", rehashed: false, status: "ok"|"failed", entry_count,
failed_count, entries: [{sha256, name, size, uri, status, stored_size?}]}`.
Against a [test store](#testing-against-a-test-store-test-store) `mode` is
`"test_store"`, as for a full verify, and `rehashed: false` still says which
check ran. The text report ends with the line `presence check: keys and sizes
were compared with the store; contents were not re-hashed`.

#### What a presence check proves — and what it does not

- **It shows** that, when it ran, the broker's listing (or its `stat`)
  named an object under each entry's exact key with the recorded size. That
  is the question to ask after a large `put`, before citing the manifest:
  did everything land?
- **It does not prove contents.** No byte of any object was read. An object
  of the right size with other bytes is `ok` here and `hash_mismatch` in a
  full verify. To re-hash chosen entries, run `klt artifact verify
  MANIFEST#SELECTOR` for each. To re-hash all of them, run the full verify
  where its run time is acceptable.
- **It is not store verification for `klt signoff`.** The report's `mode` is
  neither `"store"` nor `"local"`, and it says `rehashed: false`.
  [Offline item 2](signoff.md#grading-a-store-held-layout-offline) rejects
  it as `artifact_verification`, whatever its rows say.

The standalone `artifact_verify.py` has no presence check: `--presence` is a
`klt artifact verify` option.

### A run that stops early (issue #12599)

A broker-backed verify can stop before it has checked every entry: SIGINT or
SIGTERM, a broker refusal, a throttle that outlasts its retries, or a
download that fails in transit. Once at least one entry has been checked,
the error that ends the run says what had been checked:

```json
{
  "schema_version": 1,
  "error": {
    "command": "artifact verify",
    "message": "stopped by SIGTERM",
    "code": "interrupted",
    "signal": "SIGTERM",
    "partial": {
      "incomplete": true,
      "entry_count": 5011,
      "checked_count": 2,
      "failed_count": 1,
      "entries": [
        {"sha256": "9f86…", "name": "sim/a.raw", "size": 10240,
         "uri": "artifact:evidence/owner__name/9f/9f86…", "status": "ok"},
        {"sha256": "2c26…", "name": "sim/b.raw", "size": 10240,
         "uri": "artifact:evidence/owner__name/2c/2c26…", "status": "missing"}
      ]
    }
  }
}
```

- **Where it is written.** On **stderr**, as the error envelope under
  `--format json`. **stdout stays empty**, so a stopped run is never taken
  for a report. If stderr is closed at launch, the error is discarded and
  the exit code is unchanged. Heartbeat lines can precede the envelope on
  stderr. Read the JSON from its first `{`.
- **`error.partial`.** `incomplete` is always `true`. `entry_count` is the
  number of entries the run set out to check (the manifest's total),
  `checked_count` the number it finished, and `failed_count` the number of
  those that are not `ok`. `entries` holds one row per checked entry, in
  manifest order, with the fields and statuses of a report row. A stopped
  `--presence` run adds `rehashed: false`. Each listing page can decide
  entries anywhere in the manifest. If a later page or repo fails, the
  block retains those results and omits undecided keys and any key with
  conflicting sizes. The check infers absence from a listing only after
  it reaches the last page.
- **The error itself is unchanged.** A broker or transfer error keeps its
  `code`, `message`, other fields and exit `1`. A signal is `code:
  "interrupted"` with `signal: "SIGINT"` or `"SIGTERM"`.
- **Exit code.** `1` for an error. `130` for SIGINT and `143` for SIGTERM
  (`128` plus the signal number), the status a shell reports for a process
  that signal killed. A process that was started with a signal ignored
  still ignores it: a non-interactive shell starts a background job (`klt
  artifact verify ... &`) with SIGINT ignored, so stop that one with SIGTERM.
- **When nothing had been checked**, there is no `partial`, and the error is
  what it always was. That covers a malformed manifest, an unconfigured
  broker and a failure on the first entry. A signal that arrives then is
  still `interrupted`, with the exit code above.
- **Text.** `--format text` writes the error line to stderr and, after it,
  `incomplete: 2 of 5011 entries checked, 1 failed (--format json lists
  them)`.
- **It is not a verification.** The block has no `mode` and no `status`, and
  it sits inside an error. `klt signoff` rejects it as
  `artifact_verification` even when every checked entry is `ok`, and also
  rejects a document that carries `incomplete`, `checked_count`, `partial`
  or `rehashed` beside `mode: "store"`. Resuming a stopped run is not
  supported: run `verify` again, or check the remaining entries one at a
  time with `#SELECTOR`.

`klt artifact verify` and the standalone verifier behave the same way. In
Python, `verify_manifest`, `verify_selected` and `verify_presence` raise the
`ArtifactError` with the block in `details["partial"]`. They install no
signal handler: the two command lines wrap the call in
`artifact_verify.stoppable()`, which makes SIGINT and SIGTERM raise an
`interrupted` `ArtifactError` for the length of the check and then puts the
previous handlers back.

### Recording store verification for a layout

Use the repo-relative layout path for `--name` and save the JSON report
from the broker-backed run (#12439).

```bash
klt artifact put layout/top.gds --name layout/top.gds --manifest storage.json
klt artifact verify storage.json --format json > verify.json
```

To verify just the layout, use `klt artifact verify storage.json#layout/top.gds
--format json > verify.json`. Either report works for offline grading.
In both cases, cite `storage.json` without the selector.

Commit the manifest and report alongside a passing file-backed
`klt signoff --attest 2 --input layout/top.gds` envelope. Cite them with
`artifact_manifest` and `artifact_verification` in the
[item 2 block entry](signoff.md#grading-a-store-held-layout-offline).
An `ok` row records that the store supplied bytes matching the full key
in `uri`, SHA-256 and size during this run. Signoff checks the exact entry
name as well. A different repository's key for identical bytes cannot
reuse the row.

Offline grading discloses the prior report and leaves both input
verification fields `null`. Only a fresh read can confirm current
availability. Run `verify` again or grade with `--artifact-manifest
storage.json` to fetch again. A local check, a
[presence check](#quick-presence-check---presence-issue-12599), manifest
validation, an [interrupted run](#a-run-that-stops-early-issue-12599), an
untracked copy, a release asset or a regeneration claim cannot supply this
observation.

### Progress on a long verify (issue #8985)

The report is written after the last entry has been checked, so a large
manifest can run for many minutes with nothing on stdout. A run that stops
before then [reports the entries it had checked](#a-run-that-stops-early-issue-12599)
on stderr. During a long broker-backed `verify`, a progress line on
**stderr** shows how many entries have been checked.

```
klt artifact verify: 120 of 553 entries checked
```

- The lines go to **stderr only**, in `--format text` and `--format json`
  alike. stdout still carries the report alone, and the exit codes are
  unchanged.
- The clock is checked after each entry in a full verify and after each
  listing page or `stat` in a presence check. A line is written once at
  least 30 s have passed since the start or the previous line. A single
  slow request, including any [rate-limit backoff](#rate-limiting), is
  silent until it returns.
- A run that later ends in the `--format json` error envelope can have
  heartbeat lines ahead of it on stderr, as with `klt extract` today: read the
  envelope from its first `{`.
- `verify --local` writes no heartbeat: it reads local files and is fast.

### Local verification (`--local`)

```
klt artifact verify MANIFEST[#SELECTOR] --local [--root DIR]
```

`--local` is an explicit, opt-in mode, not a fallback: a broker-backed
`verify` still never falls back to a local copy on a broker refusal. With
`--local` the broker is not contacted at all — no network, no credential, and
no broker URL needs to be configured. Each entry whose `name` resolves to a
file under `--root` (default: the manifest's git checkout root, else the
current directory) is re-hashed in place and its sha256 and size compared to
the manifest entry. This is how a report check re-establishes a record's
committed summary in a clean CI checkout, where the broker is unreachable by
policy (CI holds no broker credential — see § Configuration).

Per-entry statuses: `ok`, `absent` (no file under `--root` at that name),
`hash_mismatch` (same-length or appended content differs), `size_mismatch`
(the file is shorter than the manifest's `size`), and `no_name` (the entry
has no `name`, so nothing can be resolved for it — reported, never a crash).
A `name` that would resolve outside the verify root — an absolute path, a
`..` climb, or a symlink whose target escapes the root — refuses the whole
run with `name_escapes_root` before anything is read.

Exit codes for `--local`:

- `0` — every checked entry is `ok`.
- `3` — a checked entry is not `ok`. With a `#SELECTOR`, exactly one entry is
  checked and an `absent` one is a failure: you named an entry you need.
  Without a selector every entry is checked and `absent`/`no_name` entries
  are reported but expected: the large objects live in the store, not in git.
- `1` — malformed or unreadable manifest, an unreadable file
  (`unreadable_input`), an entry name escaping the root
  (`name_escapes_root`), or — only without a selector — a run in which **no**
  entry resolved to a file (`nothing_verified`). An empty checkout must
  never look like a pass.
- `2` — usage (e.g. `--root` without `--local`).

With `--format json`, a local report carries `mode: "local"` and the resolved
`root`. Named entries include their local `path`. Local reports omit the
store `uri`.

#### What a local verify proves — and what it does not

The manifest is the committed root of trust: editing a committed file changes
its sha256, so the local verify fails against the manifest entry; swapping
the manifest breaks the digests the record itself cites and fails the
broker-side `verify` wherever the store is reachable. What a local verify
does **not** prove is that a committed file's contents were actually computed
from the record's raw samples — that re-establishment needs the store, and
stays with the broker-backed `verify` (on the batch fleet or another
credentialed job).

For the same reason a local verify is not the store verification that T1
item 2 asks of a layout stream kept in the store
([`design-evidence-tiers.md`](../design-evidence-tiers.md), item 2). Run
without a selector it exits `0` with the layout `absent` when a committed
summary matches, and it reports `ok` for a matching local copy that was
never uploaded. Only the broker-backed `klt artifact verify MANIFEST` shows
that the store supplied the entry's bytes.

#### The committed-summary convention

`klt` cannot compute a chip's published statistics: per-point worst cases,
knee accounting and stray-sample rejection are chip-defined compositions (see
your report extractor), not a generic rollup. The division of labor is: the
chip owns the payload, `klt` owns the binding.

- **At record time** (where the store is reachable): write a small
  `summary.json` beside the large objects carrying exactly the statistics the
  record publishes, store every object into the manifest with
  `klt artifact put FILE... --manifest MANIFEST`, and **commit both the
  manifest and `summary.json`** to git. The summary is small; the large
  objects stay store-only.
- **At check time** (clean checkout, no credentials): run
  `klt artifact verify --local MANIFEST#sim/…/summary.json`, then have the
  report check read the committed summary and compare the published figures
  to it. The selector guarantees the summary named by the check is the one
  bound to that manifest.
- **Full cross-check** (batch fleet or any store-reachable job): the plain
  broker-backed `klt artifact verify MANIFEST` re-hashes the raw samples and
  closes the loop the local check cannot.

Migration recipe for a chip repo whose report `--check` re-reads per-sample
bytes from the checkout:

1. Add the summary write at record time, next to the existing
   `artifact put --manifest` call, and commit it beside the manifest.
2. Point the check's evidence binding at
   `klt artifact verify --local MANIFEST#<summary name>` (exit `0` required),
   then compare against the summary instead of the raw bytes.
3. Keep the raw-bytes crosscheck on a store-reachable job; it moves, it does
   not disappear.

### Rate limiting

Every broker call (`put`, `get`, `stat`, `list`, so `verify` too) retries HTTP 429 up to
8 attempts. It uses the broker's `Retry-After` when it can read the value
as a finite number of whole seconds. Otherwise it sleeps for a random
time in `[0, 1s]`, `[0, 2s]`, `[0, 4s]`, … (full jitter, so
concurrent publishers do not retry in lockstep), capped at 30s per sleep and
180s in total. Retries are silent on
success and no other status is retried. When they run out the error has
`code: "broker_rate_limited"` and `details` with `broker_status: 429`,
`attempts` and, for a usable header, `retry_after_s`. The exit code stays `1`.

The limit is per caller, and it sets how long a full verify takes. Measured
against the fleet broker for issue #12599, the first hundred or so calls were
answered at once and the rest at about two a second. A full verify makes two
calls per entry (`stat`, then `get`), so a long run settled at about one
entry a second whatever the object sizes, with most of that time spent in
these silent retries. Splitting a manifest across several processes did not
help, because they share the one limit. To learn whether a large manifest's
objects are all in the store, use
[`--presence`](#quick-presence-check---presence-issue-12599), which needs a
few calls in all.

## Standalone verifier (no `klt` install)

A chip repo's CI can byte-verify a manifest without installing `klt` at all
(issue #5958). `klayout_tools/artifact_verify.py` — in the repo and in the
wheel — is a **single-file, stdlib-only** copy of the whole verify path
above, with a CLI of its own:

```
python artifact_verify.py MANIFEST --broker URL [--format text|json]
```

(`--broker` may be omitted when `KLT_ARTIFACT_BROKER` is set.) It takes a plain
`MANIFEST` and checks every entry; the `MANIFEST#SELECTOR` form and
`--presence` above are `klt artifact verify` arguments. A run that
[stops early](#a-run-that-stops-early-issue-12599) writes the same error, with
the same `error.partial` and exit code, as `klt artifact verify`. Vendor it by
copying that one file out of a `klayout-tools` release tag, or out of the
installed wheel's `klayout_tools/` directory. It runs under `python -I` with
no `klt`, no `klayout` and no third-party packages, emits the same
`--format json` report, writes the same progress lines on stderr, and uses the
same exit codes (`0`/`1`/`2`/`3`, same meanings as above) as `klt artifact
verify`. There is no second implementation to drift: `klt artifact verify`
imports this same module, and `tests/test_artifact_verify.py` runs a vendored
copy under `python -I` and diffs its report against the verb's.

Given the URL of a [test store](#testing-against-a-test-store-test-store), the
standalone verifier marks its report and its error exactly as `klt artifact
verify` does. A copy vendored from a release older than the test store sends
no `X-Klt-Test-Store` header, so the test store refuses it.

### Offline CI: an injected fake broker client

`verify_manifest(client, path)` accepts any object with the broker client's
`presign` and `fetch_into` methods in place of a `BrokerClient`, so a repo's
CI can exercise the exact verification code with no broker reachable and no
socket opened. The function itself prints nothing. To get the heartbeat lines
above, pass a third argument, `progress`: a callable that receives one line
(with no trailing newline) each time the heartbeat fires. `klt artifact
verify` and the standalone script pass a writer that prints each line to
stderr. A minimal fake:

```python
from artifact_verify import Presigned, verify_manifest


class FakeClient:
    def __init__(self, objects):  # sha256 hex -> bytes
        self.objects = objects

    def presign(self, op, kind, repo, sha256, size=None):
        data = self.objects.get(sha256)
        return Presigned(
            key=f"evidence/{repo}/{sha256[:2]}/{sha256}",
            exists=data is not None,
            size=len(data) if data is not None else None,
        )

    def fetch_into(self, target, sink):
        import hashlib

        data = self.objects[target.sha256]
        if sink is not None:
            sink(data)
        return {
            "key": target.key,
            "sha256": hashlib.sha256(data).hexdigest(),
            "size": len(data),
        }


report = verify_manifest(FakeClient({...}), "artifacts.manifest.json")
```

Stat the entry with `presign`, hash the fetched bytes with `fetch_into`: the
fake controls both, so every verdict (`ok`, `missing`, `size_mismatch`,
`hash_mismatch`, `key_mismatch`) can be rehearsed offline. Never log or
print anything `fetch_into` is handed if your fake mints URLs.

`klayout_tools.artifact_presence.verify_presence(client, path)` takes the same
fake. A client with no `call` method cannot be asked to `list`, so each entry
is decided by `presign("stat", ...)` alone and `fetch_into` is never used.

## Testing against a test store (`test-store`)

Scripts that call `klt artifact put`, `preflight`, `get`, `verify` or `delete`
need tests for when the store refuses, loses or corrupts something.
The shared store cannot produce any of that on demand, and a test must not
upload to it or depend on reaching it. `klt artifact test-store` (issue
#12467) is a stand-in that ships with `klt`: one process that plays the broker
and the object store behind its presigned URLs, over a directory.

```
klt artifact test-store --dir DIR [--port N] [--format text|json]
```

The commands under test are the real ones. They talk to the test store over
HTTP exactly as they talk to the fleet broker, so every report, `error.code`
and exit code a test sees is made by the client code that runs in production.
Nothing needs a repo checkout, a network beyond loopback or another package.

**A test store is not evidence storage.** A report made against it shows how
a script behaves. It is no proof that the fleet store holds anything, and it
must never be committed or cited as evidence. `klt signoff` and `klt sta`
fetch stored objects through `KLT_ARTIFACT_BROKER` too: never produce or grade
evidence in an environment where that variable names a test store.

### Starting and stopping it

The command creates `DIR` if needed, listens on `127.0.0.1` only (there is no
option to listen anywhere else), prints one report, and serves until it is
interrupted. `--port` picks the port; the default `0` takes a free one.

- `--format json` prints `{schema_version: 1, status: "serving", test_store:
  true, broker, dir, port, pid}` on **one line**. Every other `klt` report is
  indented over several lines; this one is not, because the process goes on
  running and its reader cannot wait for the end of the file. Read one line.
- `--format text` prints the broker URL alone on the first line and a notice
  on the second, so a shell script can `read -r` the URL.
- `broker` is the URL to pass as `--broker` or export as
  `KLT_ARTIFACT_BROKER`: `http://127.0.0.1:<port>/klt-test-store`.
- `SIGINT` or `SIGTERM` stops it with exit `0`, from the moment the report is
  printed. Objects stay in `DIR`, and a later run over the same `DIR` serves
  them again.
- It exits `1` with `error.code: "test_store_failed"` if it cannot create or
  open `DIR/objects`, if `objects` is a symlink, or if `--port` is outside
  0 to 65535 or cannot be bound.

The store logs no request and prints nothing after its report. Its presigned
URLs are signed with a value made for the run, and like the fleet store's they
never appear in the output of the commands that use them.

### Every report says it came from a test store

The broker URL ends in `/klt-test-store`. A client that sees that path knows,
before it sends anything, that it is talking to a test store:

| Output | How it is marked |
|---|---|
| `put`, `preflight`, `get`, `get --all`, `verify` and `delete` reports (`--format json`) | `test_store: true` |
| `verify` report, `--presence` included | also `mode: "test_store"`, never `mode: "store"` or `mode: "presence"` |
| error envelope (`--format json`) | `error.test_store: true` |
| text report or text error | a last line `test store: not evidence storage` |
| `get -o -` | stdout is the object's bytes alone, as always; the line `klt artifact get: test store: not evidence storage` goes to stderr |

Because the mark comes from the URL, a run that never reaches the store is
marked too: `broker_unreachable` against a test store's URL carries
`error.test_store: true`, and so does the `output_exists` of a `get` that
stops before it sends anything. Two kinds of run take no broker and carry no
mark: a usage error (exit `2`) and `verify --local`. Reports from any other broker are unchanged: they
carry no `test_store` field, and `schema_version` stays `1`.

The client also tells the store that it will mark its reports, with the
request header `X-Klt-Test-Store: 1`, and the store refuses a broker call
without it (HTTP 400, `broker_error: "test_store_undeclared"`). An older
`klt`, an older vendored `artifact_verify.py`, or a client given the address
without the `/klt-test-store` path therefore cannot make an unmarked report
against a test store. The [standalone verifier](#standalone-verifier-no-klt-install)
marks its report and its error the same way as `klt artifact verify`. In
Python, `preflight_put`, `restore_manifest`, `verify_manifest` and `verify_selected`
return reports with `test_store: true` when given a test store's `BrokerClient`.
Both verification functions also set `mode: "test_store"`.

### Forcing a failure

The store keeps two things in `DIR`:

- `objects/<key>` — one file per stored object. `<key>` is the key `put`
  reports in `objects[].key` and a manifest entry carries after `artifact:`
  in its `uri`: `evidence/<owner>__<name>/<aa>/<sha256>`. `list` names the
  files at such a key under the repo's directory, in key order, and passes
  over any other name (a test's own notes, an upload in progress).
- `faults.json` — optional. It names the failures the store is to produce.
  The store reads it on every request, so a test writes it to select a
  failure and removes it to have a healthy store again.

Use regular files and directories under `DIR`. The store refuses symlinks
in an object path, including links added after the broker issued a transfer
URL. A broker request for such an object returns HTTP 500 with
`broker_error: "test_store_bad_object"`. A linked `faults.json` counts as
an invalid faults file.

Each condition below is selected through one of those two, or needs nothing
from the store at all. The results are what the real client gives:

| Condition | How to select it | `verify` | `get -o FILE` |
|---|---|---|---|
| Healthy | nothing | `0`, `ok` | `0`, `verified` |
| Nothing listening | stop the test store and keep its URL | `1`, `broker_unreachable` | `1`, `broker_unreachable` |
| Broker answers 403 | `{"refuse": {"status": 403}}` | `1`, `broker_refused` | `1`, `broker_refused` |
| Broker answers 429 every time | `{"refuse": {"status": 429}}` | `1`, `broker_rate_limited` | `1`, `broker_rate_limited` |
| Object missing | delete `objects/<key>` | `3`, entry `missing` | `1`, `broker_refused` with `broker_status: 404` |
| Same-length content change | rewrite `objects/<key>` with other bytes of the same length | `3`, entry `hash_mismatch` | `1`, `hash_mismatch` |
| `stat` reports another size | `{"stat_size": N}` | `3`, entry `size_mismatch` | `0`, `verified` (`get` does not call `stat`) |
| Manifest entry has the wrong size | edit `size` in the manifest | `3`, entry `size_mismatch` | `1`, `size_mismatch` |
| Broker returns another key | `{"wrong_key": true}` | `3`, entry `key_mismatch` | `1`, `key_mismatch` |
| Store answers 500 | `{"download_status": 500}` | `1`, `transfer_failed` | `1`, `transfer_failed` |
| Store cuts the download short | `{"download_short": true}` | `1`, `transfer_failed` | `1`, `transfer_failed` |
| `put` refused | `{"refuse": {"status": 403, "ops": ["put"]}}` (or `503`) | — | `put` and `preflight` both exit `1` with `broker_refused` |

The test store answers `POST .../v1/list` too, so
[`verify --presence`](#quick-presence-check---presence-issue-12599) runs
against it unchanged. Its conditions are selected the same way:

| Condition | How to select it | `verify --presence` |
|---|---|---|
| Healthy | nothing | `0`, `ok` |
| Object missing | delete `objects/<key>` | `3`, entry `missing` |
| Object has another size | rewrite `objects/<key>` with bytes of another length, or edit `size` in the manifest | `3`, entry `size_mismatch` with `stored_size` |
| Same-length content change | rewrite `objects/<key>` with other bytes of the same length | `0`, `ok`: a presence check reads no contents |
| Broker has no `list` | `{"refuse": {"status": 404, "ops": ["list"]}}` (or `405`, `501`) | each entry is asked for with `stat`: the exit code and statuses are those of the store's objects |
| Broker refuses everything | `{"refuse": {"status": 503}}` | `1`, `broker_refused` |
| The store reports another size | `{"stat_size": N}` | `3`, entry `size_mismatch` |
| Broker returns another key | `{"wrong_key": true}` | `3`: entry `missing` when a listing decided it, `key_mismatch` when `stat` did |

A failed `get` writes no output file. The 429 case does not wait out the
[retry backoff](#rate-limiting): the test store sends `Retry-After: 0` with
each 429, so the client makes its 8 attempts at once and reports
`attempts: 8` and `retry_after_s: 0`.

`faults.json` is one JSON object with any of these fields:

| Field | Value | Effect |
|---|---|---|
| `refuse` | `{"status": 400–599, "error"?, "message"?, "ops"?}` | The broker answers each call with this refusal. `ops` limits it to some of `put`, `get`, `stat`, `delete` and `list`; without it every call is refused. `error` and `message` default to `test_store_fault` and a sentence naming `faults.json`. |
| `stat_size` | integer ≥ 0 | `stat` and `list` report this size for an object that exists. |
| `wrong_key` | `true` | The broker answers with the key of another object (an all-zero digest), in `list` for every object it names. |
| `download_status` | 400–599 | The store answers a presigned GET with this status. |
| `download_short` | `true` | The store announces the object's full length, sends half of it and closes. |
| `upload_status` | 400–599 | The store answers a presigned PUT with this status and stores nothing: `put` exits `1` with `transfer_failed`. |

An unknown field, a value of the wrong type or a file that is not JSON fails
**every** request until it is fixed: broker calls are refused with HTTP 500
and `broker_error: "test_store_bad_faults"`, whose message says what is wrong.
A misspelt fault never reads as a healthy store. A fault applies to every
object; to fail one entry of several, delete or rewrite that object's file.

### A worked consumer test

This `pytest` module is all a consumer needs: an installed `klt`, and no
checkout of this repo. It covers one success and one forced failure. A test of
your own script would export `KLT_ARTIFACT_BROKER` and run that script where
this one runs `klt`.

<!-- worked-consumer-test: tests/test_artifact_test_store_processes.py runs this block -->
```python
import json
import subprocess
from pathlib import Path

import pytest

REPO = "acme/widgets"


@pytest.fixture
def test_store(tmp_path):
    """One test store per test: the report `klt artifact test-store` prints."""
    command = ["klt", "artifact", "test-store", "--dir", str(tmp_path / "store")]
    server = subprocess.Popen(
        [*command, "--format", "json"], stdout=subprocess.PIPE, text=True
    )
    try:
        yield json.loads(server.stdout.readline())
    finally:
        server.terminate()
        server.wait(timeout=30)


def klt_artifact(test_store, *argv):
    """Run `klt artifact ...` against the test store: the run and its JSON."""
    command = ["klt", "artifact", *argv, "--broker", test_store["broker"]]
    run = subprocess.run([*command, "--format", "json"], capture_output=True, text=True)
    return run, json.loads(run.stdout or run.stderr)


@pytest.fixture
def report(tmp_path):
    path = tmp_path / "report.json"
    path.write_text('{"status": "clean"}\n')
    return path


def test_a_stored_report_verifies(test_store, report, tmp_path):
    manifest = tmp_path / "artifacts.manifest.json"
    put = ("put", str(report), "--manifest", str(manifest), "--repo", REPO)

    run, stored = klt_artifact(test_store, *put)
    assert run.returncode == 0
    run, verified = klt_artifact(test_store, "verify", str(manifest))

    assert run.returncode == 0
    assert verified["status"] == "ok"
    # The report says where it was made. It is not evidence.
    assert stored["test_store"] is True
    assert verified["test_store"] is True


def test_a_refusing_store_fails_the_publish(test_store, report):
    fault = {"refuse": {"status": 403, "error": "repo_firewalled"}}
    Path(test_store["dir"], "faults.json").write_text(json.dumps(fault))

    run, refused = klt_artifact(test_store, "put", str(report), "--repo", REPO)

    assert run.returncode == 1
    assert refused["error"]["code"] == "broker_refused"
    assert refused["error"]["broker_error"] == "repo_firewalled"
    assert refused["error"]["test_store"] is True
```

A Python test that already imports `klayout_tools` can run the store in its
own process instead: `with klayout_tools.artifact_test_store.StoreServer(DIR)
as store:` serves from a background thread, and `store.broker_url` is the URL.

## `delete`

`klt artifact delete REF... [--keep MANIFEST]... [--yes] [--force-referenced]`.
`REF` is as for `get`. Deletion is irreversible and objects are shared across
manifests by digest, so it is a **dry run by default**: without `--yes` only
`stat` is called and each object is reported as `would_delete` or `absent`.
With `--yes`, `klt` sends `POST /v1/delete` through the broker only.

Every `--keep MANIFEST` protects the objects it names. If any target's sha256
is in one, `delete` exits `1` with `error.code: "still_referenced"` before
the first delete call, so nothing is deleted; `--force-referenced` overrides.
With no `--keep`, the guard cannot run, and the output says so
(`guard.checked: false`). An object that is already absent is `absent` and a
success. Duplicate targets are collapsed.

Keys get the same pre-flight: every `REF` is `stat`ed, and the key `stat`
returns must name the requested digest and, when the `REF` carries one — an
`artifact:<key>` URI or a `MANIFEST[#SELECTOR]` entry — be that key. If any
key disagrees, `delete` exits `1` with `error.code: "key_mismatch"` before
the first delete call, so nothing is deleted, whether or not `--yes` is given.

The broker must implement `POST /v1/delete`. If the delete call itself is
refused with 404, 405 or 501 — `stat` had already reported the object
present, so the route, not the object, is what is missing — `delete` exits
`1` with `error.code: "unsupported_operation"`, whose `error` still carries
`broker_status`, `broker_error` and `broker_message`, and whose message says
the broker does not implement delete for that object. The command stops at
the first refusal. If earlier deletes succeeded, the diagnostic lists their
SHA-256 digests. If none succeeded, an unsupported-operation message says
nothing was deleted. Other refusals, including 403 `not_granted` and
503 `fleet_unavailable`, keep `error.code: "broker_refused"`.

`--format json`: `{schema_version: 1, status: "dry_run"|"deleted", objects:
[{sha256, key, status}], guard: {keep_manifests, checked, forced}}`; in a dry
run each object also carries `exists`, `size` and `would_delete`. `status` is
`would_delete`, `deleted` or `absent`.

Finding unreferenced objects is out of scope: it needs a retention policy,
which belongs broker-side. `klt` uses the broker's `list` op only to look up
the keys a manifest names (`verify --presence`), never to choose what to
delete.

## Citing a stored artifact from `klt signoff --manifest`

A `klt signoff --manifest` evidence entry can fetch a stored report through
the **command-backed** form, with `klt
artifact get -o -` as the command. The optional `pointer` from issue #2342
still applies when the stored document is a composite report:

```json
"evidence": {
  "3": {
    "command": ["klt", "artifact", "get",
                "evidence/artifacts.manifest.json#reports/composed.json", "-o", "-"],
    "pointer": "/drc"
  }
}
```

`klt signoff` grades the stdout of that command exactly as it would a file. The
bytes are hash-verified before they reach stdout. A mismatched or missing
object exits non-zero with empty stdout, so the item renders `unmet` with
`command_failed`. Grading such a manifest needs the broker to be reachable.
Campaign outputs are cited the same way.

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Done: stored, a put accepted by the broker (`preflight`), fetched and verified, every entry ok — checked by `verify` (with `--presence`: in the store with its recorded size, not re-hashed), or of a `get --all` restore restored or already present — or delete (dry run, deleted or absent) |
| `1` | Not done: no broker, a broker refusal (`error.code: "broker_refused"` with `broker_status`, `broker_error` and `broker_message`; a route-level 404/405/501 on delete — a broker with no `/v1/delete` — is code `"unsupported_operation"` instead), a broker still rate-limiting after retries (`broker_rate_limited`), an unreachable broker (`broker_unreachable`), a malformed manifest, unreadable input, a `put` upload the store rejected — a `403` that outlived its one fresh presign, a `500` or `503` that outlived its 3 attempts, or any other status at once — or that failed in transit after its retries (`transfer_failed`; a rejection carries `http_status`, `store_code` and `store_request_id`, and from `put` also `name`, `key` and `sha256`; `attempts` is present when the attempts ran out), a `put --manifest` that cannot be written (`write_failed`), a single-object `get` whose bytes failed verification, a `put`, `get` or `delete` whose broker key disagrees with the requested digest, or — `get` and `delete` only — with the key in an `artifact:<key>` URI / `MANIFEST[#SELECTOR]` entry, or — `put` only — an upload the broker bound to an `x-amz-checksum-sha256` that is not the file's digest (each `key_mismatch`), a `delete` of a still-referenced object (`still_referenced`), or — `verify` with a `#SELECTOR` — a selector matching no entry or entries of different digests (`entry_not_found`), or — `verify --local` only — a run in which no entry resolved (`nothing_verified`), or — `verify --local` and `get --all` — an entry name escaping the root (`name_escapes_root`), or — `get --all` only — an empty selection (`entry_not_found`: a manifest or `--prefix` with no entry to restore), two entries with different digests restoring to one file (`duplicate_name`), or an entry of a kind the client cannot fetch (`bad_kind`), or — a single-object `get` and `get --all` alike — an output path that cannot be written (`write_failed`). [`preflight`](#a-refusal-names-the-repo-that-was-refused) reports broker, configuration and response errors with `repo` and `repo_source` once the repo is known |
| `2` | Usage error |
| `3` | `verify`, or `get --all`: ran to the end, and at least one entry is missing or mismatched (broker-backed, `--presence` or `--local`; with a `#SELECTOR`, the one selected entry) or not restored (`missing`, a mismatch, `output_exists` or `no_name`) |
| `130`, `143` | A broker-backed `verify` stopped by SIGINT or SIGTERM (`128` plus the signal number). stdout is empty and the error on stderr has `code: "interrupted"`; like an exit `1` after some entries, it [names the entries already checked](#a-run-that-stops-early-issue-12599) |

`test-store` exits `0` when it is interrupted after serving and `1` when it
cannot start (`test_store_failed`). The codes above are the same against a
[test store](#testing-against-a-test-store-test-store) as against the fleet
store.

The library behind the verb is `klayout_tools.artifact_verify` (the verify
path, vendorable standalone as above), `klayout_tools.artifact_objects`
(put/get/delete), `klayout_tools.artifact_put` (the upload step of `put`),
`klayout_tools.artifact_preflight` (`preflight`),
`klayout_tools.artifact_presence` (`verify --presence`),
`klayout_tools.artifact_manifest_write` (`put`'s manifest write),
`klayout_tools.artifact_fetch` (the download step of `get`) and
`klayout_tools.artifact_restore` (`get --all`, built on
`artifact_objects.fetch_to`); `artifact_verify` and `artifact_fetch.fetch_to`
are re-exported through `artifact_objects`. `klayout_tools.artifact_test_store`
is the [test store](#testing-against-a-test-store-test-store); it builds no
report.
