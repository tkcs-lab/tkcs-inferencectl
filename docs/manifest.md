# Granite runtime package v1

The [KH16 release input](../manifests/kh16-r3.json) contains every known deployment pin from the reviewed KH16 configuration. Three values require local evidence. Only a build input accepts null for all three. [Preparation](runbook.md#acquire-and-review-wheels-separately) fills them from the captured Python version, generated lock and supplied model metadata. The resulting `runtime.json` is the deployable version. Preserve its exact bytes alongside `lock.json`, `model.json`, `start-model.sh`, `serve_granite.py` and `wheels/`. Do not commit machine-local packages or inventory.

## Runtime fields

[The validator](../runtime_manifest.py) implements a closed JSON schema. All fields are required. Duplicate keys, unknown fields, wrong types, unsupported contracts and schema versions fail. SHA-256 values are 64 lowercase hex characters over raw bytes. The administrator supplies the approved digest of runtime.json separately to verification and staging.

| Key | Required value or meaning |
| --- | --- |
| `schema_version`, `runtime` | Integer 1 and `granite` |
| `release` | Unique local package ID matching `[a-z0-9][a-z0-9_-]{0,47}` |
| `platform`, `implementation`, `python` | `darwin-arm64`, `cpython`, exact 3.x.y patch version from inventory |
| `required` | Canonical lowercase distribution names to exact version strings. Includes all six direct adapter requirements. The lock must agree. `mlx-vlm` supplies the expected health and metadata version. |
| `lock_sha256`, `model_json_sha256` | Hash of the complete dependency lock and of the adapter's literal local metadata file |
| `scripts` | Exactly the two fixed launcher and adapter basenames mapped to their reviewed SHA-256 digests |
| `repo`, `revision` | Hub namespace/name and 40 lowercase hex commit ID. No branch names, URLs or traversal. |
| `assets` | Safe lowercase basenames to objects with positive integer `bytes` and optional `sha256`. All eight v1 adapter inputs are mandatory. Additional non-weight files can be required. One model.safetensors only. |
| `cache` | `worker-hf-hub-v1` uses the worker's existing `~/.cache/huggingface/hub/models--NS--NAME/snapshots/REVISION`. Individual Hub symlinks may resolve to sibling repository blobs. |
| `health` | `granite-healthz-v1` uses the fixed local address and port, status and identity contract in [readiness](architecture.md#readiness). Expected model and revision come from this same record. |
| `parameters` | `adapter-defined-v1`. The hash-pinned launcher, adapter, metadata and model inputs define the settings. No argument, environment or parameter overrides. |
| `ownership` | `exclusive-gpu`. No shared serving, leases or scheduling. |

The KH16 scripts themselves are external. No independent numeric precision, sampling or image transform specification is available here. Review those settings in the exact adapter before approval and compare recognition on hardware. The controller does not parse Python or assert equivalence of a changed adapter.

## Lock and trust

The v1 lock contains integer `schema_version` and a `wheels` object. Each normalized distribution name maps to exactly `version`, `file` and `sha256`. For example, the following illustrates the entry shape with a placeholder digest. A partial lock cannot provision KH16.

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

The acquisition step records every distribution in the isolated reference environment, including indirect dependencies and tooling. Compare that complete set against the lock. Bundle verification checks file inventory and hashes. Offline installation independently requires hashes, compatible wheel tags and a successful pip check. Preflight requires exact installed metadata equality and imports. Neither hashes nor pip check prove that the captured inventory was authoritative or that all optional native libraries work. The trusted administrator, checkout, base Python, pip, cache and reviewed artifacts are the trust boundary. A party able to change worker-owned code and its approval records can bypass these checks. Hashes provide integrity relative to an independently trusted pin. They do not authenticate a publisher or sandbox a wheel.

## Compatible changes

For a new release, copy the template and change the ID. For a model revision update the commit, inventory and any available hashes, supply the matching local model.json, check the already provisioned snapshot, and review the adapter's actual reported identity. For a dependency change update applicable direct pins and collect a fresh complete inventory. For an adapter update review the code, parameter settings, foreground behavior, health response and offline restrictions before changing the script digest. Prepare, review and stage a new package in every case. Never edit the selected files.

Different health semantics, a new executable interface, remotely supplied code, sharded weights or a new runtime type require a separate controller design review. No manifest field configures shell text, plugin imports, executable locations, sockets or service ownership policy.
