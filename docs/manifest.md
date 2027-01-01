# Granite runtime package v2

The [initial release input](../manifests/granite-docling-v2-2b-r1.json) and versioned sources define an immutable release. Use `granite-docling-v2-2b-r1`, then r2, r3 and so on for changed artifacts. Never reassign an approved ID. Only the build template permits a null lock digest. [Preparation](runbook.md#production-build) creates a portable bundle containing exactly runtime.json, lock.json, start-model.sh, serve_granite.py and wheels/. V1 packages with local metadata are incompatible. Status JSON stays at v1.

## Initial release inputs

- [runtime/inventory.json](../runtime/inventory.json) preserves all 70 captured CPython 3.15.3 darwin-arm64 distributions including transitive dependencies and tooling. Its raw SHA-256 is `7d5b669c5eacf97439c93fb2cbfe5f2411118470d65423ad2232d6cfefda9f73`. The template pins the normalized packages digest described below. Keep the approved binary wheels separately.
- [runtime/start-model.sh](../runtime/start-model.sh) launches [runtime/serve_granite.py](../runtime/serve_granite.py) under isolated Python with the two required listener arguments. The template pins both production files. The reviewed source before adaptation had SHA-256 `258c36f6ba4bc1c554c65a499684aa2e9f70f35678b8d1bd27f8a3b4da5bc886`. The production adapter validates the endpoint before loading the local snapshot. Completion IDs begin with `granite-` and temporary page directories with `granite-page-`.

The adapter accepts the native `<doclang>` prompt and one inline page image. It converts transport to lossless RGB PNG without enhancement, generates at temperature 0.0 with a maximum budget of 16,384 tokens and returns the model text unchanged. Missing closing markers fail without repair. Verify recognition, HTTP responses, offline behavior and sensitive-data logging on hardware before admitting traffic.

## Runtime fields

[The validator](../runtime_manifest.py) implements a closed JSON schema. All fields are required. Duplicate keys, unknown fields, wrong types, unsupported contracts and schema versions fail. SHA-256 values are 64 lowercase hex characters over raw bytes. The administrator supplies the approved digest of runtime.json separately to verification and staging.

| Key | Required value or meaning |
| --- | --- |
| `schema_version`, `runtime` | Integer 2 and `granite` |
| `release` | Unique local package ID matching `[a-z0-9][a-z0-9_-]{0,47}` |
| `platform`, `implementation`, `python` | `darwin-arm64`, `cpython`, exact 3.x.y patch version from inventory |
| `required` | Canonical lowercase distribution names to exact version strings. Includes all six direct adapter requirements. The lock must agree. `mlx-vlm` supplies the expected health and metadata version. |
| `lock_sha256`, `inventory_sha256` | SHA-256 of lock.json bytes and of Python `json.dumps(packages, sort_keys=True).encode()` respectively. Recompute the latter from the full lock on every load. |
| `scripts` | Exactly the two fixed launcher and adapter basenames mapped to their reviewed SHA-256 digests |
| `repo`, `revision` | Hub namespace/name and 40 lowercase hex commit ID. No branch names, URLs or traversal. |
| `assets` | Safe lowercase basenames to objects with positive integer `bytes` and optional `sha256`. All eight v1 adapter inputs are mandatory. Additional non-weight files can be required. One model.safetensors only. |
| `cache` | `worker-hf-hub-v1` uses the worker's configured `HUB_CACHE/models--NS--NAME/snapshots/REVISION`. See [Hub cache layout](#hub-cache-layout) for the permitted links. |
| `health` | `granite-healthz-v1` uses the installed local probe address and port, status and identity contract in [readiness](architecture.md#readiness). Expected model and revision come from this same record. |
| `parameters` | `adapter-defined-v1`. The hash-pinned launcher, adapter, metadata and model inputs define the settings. Only the listener address and port are launcher arguments. No inference overrides. |
| `ownership` | `exclusive-gpu`. No shared serving, leases or scheduling. |

Stage generates private model.json with exactly repo, revision, mlx_vlm and path. The path joins the site cache to the manifest repository and snapshot revision. Preflight and static inspection recompute the expected bytes from the pinned manifest and agent and require byte equality. The private installation record pins site.json and both plists. Neither host paths nor endpoint settings enter runtime.json. The initial asset list supplies lengths, without independent weight hashes. Verify provenance separately and record any absent weight attestation.

## Hub cache layout

Let `H` be the validated site `hub_cache` and `R` be `H/models--NS--NAME` derived from the approved `repo`. Each required file in `R/snapshots/REVISION` can be a regular file or use either Hub layout. A snapshot can mix them.

| Entry | Permitted destination |
| --- | --- |
| Snapshot link | `../../blobs/ETAG` in the same repository. The name is a single component matching `[A-Za-z0-9][A-Za-z0-9._-]*`. |
| `R/blobs/ETAG` | Regular file, or one link to `../../blobs/HH/XET` under `H`. |
| `H/blobs/HH/XET` | Regular file only. `XET` is 64 lowercase hex characters and `HH` is its first two. |

Each link must use the exact relative form above or its exact absolute destination. Reject skipped or extra hops, other repositories, detours through `..`, redirected directories, dangling links and cycles. All directories below the worker home along these paths must be real, worker-owned and free of group or other write bits. Links must belong to the worker. Final files must be worker-owned, owner-readable, single-link regular files without group or other write bits. Mode 0400 is valid.

The [2.8.0 downloader](https://github.com/huggingface/huggingface_hub/blob/v2.8.0/src/huggingface_hub/file_download.py) can deduplicate Xet downloads through its [shared store](https://github.com/huggingface/huggingface_hub/blob/v2.8.0/src/huggingface_hub/utils/_shared_blobs.py). The shared key is a Xet file hash. Neither filename supplies a manifest SHA-256. The controller reads the payload directly after validating the chain. It does not manage the store or rely on its marker or `.refs` bookkeeping. Every layout gets the same weight inventory, exact size, optional SHA-256, JSON object and readability checks.

## Lock and trust

The v1 lock contains integer `schema_version` and a `wheels` object. Each normalized distribution name maps to exactly `version`, `file` and `sha256`. For example, the following illustrates the entry shape with a placeholder digest. A partial lock cannot provision a release.

```json
{
  "schema_version": 1,
  "wheels": {
    "mlx-vlm": {
      "version": "0.8.6",
      "file": "mlx_vlm-0.8.6-py3-none-any.whl",
      "sha256": "<approved wheel SHA-256>"
    }
  }
}
```

Preparation uses every entry in the reviewed inventory. Compare that complete set against the lock. Bundle verification checks file inventory and hashes. Offline installation independently requires hashes, compatible wheel tags and a successful pip check. Preflight requires exact installed metadata equality and imports. Neither hashes nor pip check prove that the captured inventory was authoritative or that all optional native libraries work. The trusted administrator, checkout, base Python, pip, cache and reviewed artifacts are the trust boundary. A party able to change worker-owned code and its approval records can bypass these checks. Hashes provide integrity relative to an independently trusted pin. They do not authenticate a publisher or sandbox a wheel.

## Compatible changes

For a new release, copy the template and change the ID. For a model revision update the commit, inventory and any available hashes, check the already provisioned snapshot, and review the adapter's actual reported identity. For a dependency change update applicable direct pins and review and pin a fresh complete inventory. For an adapter update review the code, parameter settings, foreground behavior, health response and offline restrictions before changing the script digest. Prepare, review and stage a new package in every case. Never edit the selected files.

Different health semantics, a new executable interface, remotely supplied code, sharded weights or a new runtime type require a separate controller design review. No manifest field configures shell text, plugin imports, executable locations, sockets or service ownership policy.
