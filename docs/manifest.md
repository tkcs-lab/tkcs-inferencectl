# Granite runtime package v2

The [initial release input](../manifests/granite-docling-v2-2b-r1.json) and versioned sources define an immutable release. Use `granite-docling-v2-2b-r1`, then r2, r3 and so on for changed artifacts. Never reassign an approved ID. Only the build template permits a null lock digest. [Preparation](runbook.md#production-build) creates a portable bundle containing exactly runtime.json, lock.json, start-model.sh, serve_granite.py and wheels/. V1 packages with local metadata are incompatible. Status JSON stays at v1.

## Initial release gate

**Blocked.** Two null approval pins deliberately fail validation. Obtain these exact inputs before approving the first build.

1. The original reviewed `serve_granite.py`, SHA-256 `258c36f6ba4bc1c554c65a499684aa2e9f70f35678b8d1bd27f8a3b4da5bc886`. Review the minimal edit to consume the two validated launcher arguments (bind, decimal port) without defaults. Commit as `runtime/serve_granite.py` and pin its new digest. The original launcher's bytes matched the repository fixture. The [production launcher](../runtime/start-model.sh) now forwards both fields under isolated Python.
2. The complete captured inventory.json from native CPython 3.15.3 darwin-arm64, original SHA-256 `7d5b669c5eacf97439c93fb2cbfe5f2411118470d65423ad2232d6cfefda9f73`. This file digest differs from the normalized packages digest. Review all 70 normalized package/version pairs including transitive dependencies and tooling. Commit as `runtime/inventory.json` with exactly `implementation`, `platform`, `python` and `packages` as emitted by inventory.py. Pin the packages digest below. Never infer the missing versions.

Confirm native `<doclang>`, temperature 0.0, 16,384-token budget, lossless RGB PNG conversion, no enhancement or DocLang repair, unchanged response validation, HTTP routes, offline loading and sensitive-data logging restrictions in source review and fixture acceptance. These behaviors cannot be established from script digests alone.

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
| `cache` | `worker-hf-hub-v1` uses the worker's configured `HUB_CACHE/models--NS--NAME/snapshots/REVISION`. Individual Hub symlinks may resolve to sibling repository blobs. |
| `health` | `granite-healthz-v1` uses the installed local probe address and port, status and identity contract in [readiness](architecture.md#readiness). Expected model and revision come from this same record. |
| `parameters` | `adapter-defined-v1`. The hash-pinned launcher, adapter, metadata and model inputs define the settings. Only the listener address and port are launcher arguments. No inference overrides. |
| `ownership` | `exclusive-gpu`. No shared serving, leases or scheduling. |

Stage generates private model.json with exactly repo, revision, mlx_vlm and path. The path joins the site cache to the manifest repository and snapshot revision. Preflight and static inspection recompute the expected bytes from the pinned manifest and agent and require byte equality. The private installation record pins site.json and both plists. Neither host paths nor endpoint settings enter runtime.json. The initial asset list supplies lengths, without independent weight hashes. Verify provenance separately and record any absent weight attestation.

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
