# Design and implementation

## Ownership

`tkcs-inferencectl` enters [controller.py](../controller.py) once per invocation. [macos.py](../macos.py) contains the worker identity check, filesystem layout, probes and launchctl calls. [deploy.py](../deploy.py) renders the [Granite template](../deploy/name.tkcs.granite.plist) and derives the Ollama configuration from the installed plist. It has no service start or stop operation.

- Use only `gui/<worker UID>`. No system daemon, second Ollama, background controller or user-domain fallback. The per-user GUI domain survives SSH disconnection. It normally ends at full GUI logout or reboot. A locked desktop is sufficient. An SSH-only login after reboot does not create this domain. Service operation and transitions require an existing worker GUI login, though commands need no GUI interaction or TTY.
- Both plists live in `~/Library/LaunchAgents/` as `name.tkcs.ollama.plist` and `name.tkcs.granite.plist`. Login may register both jobs. With `RunAtLoad` and `KeepAlive` false and no other triggers, both remain dormant until selected. Registration alone does not count as running. The Granite launcher must run the adapter in the foreground. launchd owns stdout/stderr and the runtime lifetime.
- The installer changes only those two launchd flags in the existing Ollama plist and refuses additional launch triggers. The separate `OLLAMA_KEEP_ALIVE=-1` environment variable continues to keep loaded models resident while Ollama runs.
- A job can retain settings from a previous registration at the same path. A path match and the on-disk plist digest alone cannot verify launchd's cached settings. For a new start the controller removes any dormant target with `bootout`, verifies removal and release, revalidates the file, and runs `bootstrap`. It rechecks standby, registration path, dormant state and file integrity before `kickstart` (without `-k`). Failed removal or registration blocks the start. A stopped job cannot respawn through a restart policy. A crash stays down. No previous mode is replayed after login. Inspect status and explicitly select a mode.
- State lives under the home from the worker password database, independent of SSH environment variables. A nonblocking exclusive `flock` on a fixed file outside the replaceable installation serializes all permitted writers, including deployment. Kernel lock release handles process death. Never remove the lock file. Status attempts a shared lock and marks a contended sample busy and unhealthy.
- Only `worker` may run the tool. A different user, manual launcher, other launchd domain, or direct launchctl invocation can bypass this cooperative lock. Restrict host access and remove competing startup mechanisms during migration. Probes cannot eliminate an out-of-band start racing the final check, or identify an arbitrary renamed executable on an unexpected port.

## Site authority

Before installation the administrator supplies [one private JSON file](runbook.md#site-configuration). Installation records a canonical copy as current/site.json and pins its SHA-256 alongside both agent digests. Later commands use that copy under the controller lock. No SSH environment or runtime CLI override is accepted. Ollama must already declare the literal endpoint. Granite receives generated launchd values. Agent checks compare those values to the site independently of Granite package validity. During activation the site pin remains unchanged.

Each observation checks concrete, canonical IPv4 addresses with a local socket bind before connecting. A single-address listener cannot answer at a second interface, so a differing probe is ambiguous and refused. Distinct ports allow port-wide inspection without filtering out a foreign listener. Numeric lsof fields must show one exact address, port and descriptor or confirmed absence. An additional launchd PID query checks for incorrect server ports without counting runner IPC sockets. Wildcards, ambiguous results, unavailable addresses and failed inspection block handover. This assumes stable local addressing and trusted host routing throughout a transition. The controller cannot secure a hostile worker account or network stack.

## Transition invariants

1. Under lock, read the journal and sample both services. Compare the launchd label's registered path and PID against the expected agent, the process tree from `ps`, and listening PIDs from `lsof`. Recognize `ollama serve`, `ollama runner`, `ollama_llama_server`, `start-model.sh` and `serve_granite.py`. Unknown launchctl output, missing domain, unreadable process data, ambiguous ownership, two active jobs, foreign listeners and stray runners prevent a switch. Command-line matching can conservatively flag unrelated commands. Investigate them manually.
2. Verify that no activation is pending. Check both installed plist digests, service identities and manual activation flags. Check the incoming executable and disabled override. Only a Granite start requires [Granite preflight](#granite-preflight). Refresh discovery after preflight before authorizing a stop. A matching healthy selection is idempotent. A matching active but unready selection fails without a restart, even with `--drained`. Dry runs check prerequisites and describe registration changes and acknowledgements without modifying the journal or services.
3. For any stop of an active runtime, require `--drained`. Neither Ollama model residency nor the Granite health route is an active-request count. No reliable workflow or in-flight request signal was supplied. Pause upstream submissions and check the whole workflow externally. Keep it paused through the switch. Bifrost retains governance.
4. Atomically replace `state.json` with the request, UTC timestamp, outgoing PIDs and an in-progress marker. Append metadata-only events to `transitions.jsonl`. After bootout, require job removal, loss of all captured PIDs including descendants, no matching process or listener, and TCP refusal at the old address. A timeout, HTTP error or failed inspection cannot prove shutdown. Budget 60 seconds for stop. A failed or interrupted shutdown retains PID evidence for the next invocation. If a previously tracked child is still alive outside the outgoing tree on refresh, record a failed handover with the prior PIDs before any bootout. Retrying cannot clear a live orphan.
5. Rediscover before starting, refresh the target registration as described above, and rediscover after bootstrap. Start only from verified standby. The monotonic `--timeout` budget (default 180 seconds, range 1–900) includes registration, kickstart and readiness. Native commands, TCP probes and poll sleeps are capped by the remaining budget. Initial inspection, preflight and outgoing shutdown are separate.
6. Record success or failure, then unlock. Failure may leave a partially started runtime. A marker without a live writer indicates interruption. Explicit recovery repeats discovery and all normal safeguards. Rejected preconditions leave the previously accepted request intact. A dry run and lock contention do not append events.

### Startup observations in 18.2f

**What the evidence establishes.** The 18.2c Granite refusal and the 18.2e Ollama refusal preceded eventual healthy ownership. Reconciliation preserved the reported PIDs. Neither journal captured enough intermediate evidence to reconstruct the exact ordering. In particular, the 18.2e acquisition message did not distinguish an unexpected launchd state from listener activity or a non-closed endpoint before process recognition.

[Command and socket tests](../tests/test_startup.py) reproduced three paths on the 18.2e baseline.

- If launchd reported a dormant job just before creation, the next `ps` and `lsof` could see a real server with no sampled root. Subtracting the empty tree classified it as unmanaged. This path produced a different error from the reported Ollama incident.
- If launchd reported a PID and `ps` still saw a proxy, the server could execute and answer HTTP before inspection finished. The old acquisition check refused immediately with the observed Ollama message. This is a plausible explanation for the hardware failure. The [launchctl manual](https://github.com/alexey-lysiuk/macos-sdk/blob/896cd40df984b847d486723edce50e247385617e/MacOSX26.5.sdk/usr/share/man/man1/launchctl.1#L111-L143) describes the possible `xpcproxy` stage.
- An outgoing label reappearing during the target HTTP request could escape the earlier launchd check and allow success. This separate safety issue was observed in simulation.

**How a poll works.** After one kickstart, read both jobs, one process table with start times, and the PID and port listeners. Probe both endpoints and check Granite configuration during a documents start, even before acquisition. Then inspect both ports again, refresh the process table and both jobs, and repeat the PID socket checks. Both sides must exclude all competing activity. A released label must stay unloaded, even if a new registration is dormant. The other endpoint must have returned TCP refusal. The normal stop gate still runs before startup.

| Evidence | Decision |
| --- | --- |
| Missing initial PID or command followed by matching ancestry, changing listener visibility, disagreement between socket queries, or readiness without a sampled listener | Discard the response. Require a fresh complete poll. Every initially unattributed PID must be accounted for in the closing tree. |
| Registered target awaiting execution, known process awaiting its socket, or unavailable readiness | Wait within the same budget. After kickstart an unknown target TCP result can precede even the first PID. If both inspections succeed and all safety checks pass, poll again. Unknown proves neither absence nor readiness. The other endpoint still requires TCP refusal. |
| Known foreign process, unexplained listener, conflicting runtime, registration loss, changed acquired identity, failed inspection, wrong configuration or model | Refuse immediately. No retry of a failed inspection command or lifecycle operation. |
| Stable running target, matching server and listener identities, verified settings, positive readiness and exclusivity | Record success only before the original monotonic deadline. |

**Provisional evidence and acquisition.** The opening check supplies a candidate PID and `ps` start time. The closing check tests that candidate for loss or replacement during the probe. A changed start time on the same PID is sufficient to refuse. Both checks also enforce every previously confirmed identity. Only after the consistency and socket checks agree can this poll pin a running root or its identified listening server for future polls. A root can be acquired before a socket exists. A discarded poll leaves all existing pins and the acquisition phase unchanged. For example, a listener seen only on the closing read needs a fresh matching pair before it can become the required listener.

A launcher may exec its adapter. A runner alone cannot identify the server. Loss or replacement of a confirmed root or listening process ends the request, even during an otherwise inconsistent poll. Start times have one-second resolution. This cannot exclude same-second PID reuse with indistinguishable commands, changes wholly between inspections or an external action after the last check. The cooperative lock and controlled host remain necessary.

Each retry discards the prior readiness result, sleeps at most 0.5 seconds and uses the original deadline for every native command and connection. Persistent uncertainty fails closed. Only the terminal error enters the existing journal and status fields. The controller performs no automatic stop, restart, fallback or reconciliation.

### Failure isolation (F05)

The installed service record and both LaunchAgents are controller safety inputs. They remain mandatory even for standby. The selected Granite release files, dependency lock, environment and cached assets determine Granite eligibility. They can fail independently of those safety inputs. Discovery skips the idle Granite definition during transitions. A running job can fail identity or readiness checks while its launchd ownership, process tree and listener remain verifiable.

Only an explicit request can stop that owner after drain. Standby stops there. An explicit coding switch must also validate Ollama and verify full Granite release before starting it. A documents start checks the complete package before disrupting an owner and repeats static checks before bootstrap and kickstart. A damaged selection can be replaced under the normal offline activation or rollback checks. There is no exception for an ambiguous owner, an unknown endpoint, agent drift, live outgoing processes or pending activation.

## Package selection and recovery

[The manifest](manifest.md) supplies release data. The controller owns lifecycle and enforces fixed macOS paths, site-specific endpoints, process recognition and the drain gate. Granite validation owns the adapter contract. The installer renders the same manual plist for each release, pointing directly to a private, versioned directory. The environment pins runtime.json by SHA-256, the activation script and pyvenv.cfg by digest, and the resolved interpreter by path. The private controller installation record pins both plists.

A fresh environment created at its permanent path avoids non-relocatable activation scripts and console entry points. A mutable shared venv would also make rollback ambiguous. The administrator stages independent releases while holding the existing writer lock. Successful validation publishes a private receipt last. Routine commands have no way to acquire, install, select or delete packages. All deployment actions leave service control to the operator.

Activation requires explicit drain, no outstanding mode transition or release PIDs, both jobs unloaded, closed endpoints and an independently revalidated candidate. It checks system state again after preflight. The controller keeps its installed code, mode journal, Ollama plist and original backup. Under lock the installer audits the request, saves both Granite plists to private `activation.plist` beside the lock, replaces the Granite plist, and atomically commits the new and previous selections in `current/manifest.json`. It then clears the marker and audits completion. Mode changes refuse an outstanding marker. Explicit recovery accepts only a known plist and restores the one matching the committed digest. It never starts either job. Rollback revalidates the retained release and requires the exact previous plist digest. This protects against process interruption. Back up files separately for disk loss or filesystem corruption.

Changing the cache root on the same host requires [explicit offline retirement](runbook.md#change-the-hub-cache-on-the-same-mac). Under the deployment lock the administrator supplies the selected bundle and independent pin. The tool checks the installed agent and runtime identity, verifies the retained bundle, repeats drained maintenance checks and archives the entire release tree by rename before retiring the agents and controller. The archived release tree and previous selection remain evidence. Only a fresh stage generates replacement metadata and a new venv. Ordinary uninstall, removal and activation protections are unchanged.

## Granite preflight

[granite.py](../granite.py) validates the same deployment at initial check, install, dry run and every incoming documents start. No code imports the adapter during validation. Its module body would immediately load weights and start an HTTP server.

- Check the exact reviewed `start-model.sh` and `serve_granite.py` bytes against their SHA-256 digests. The launcher changes into its own directory, sources `.venv/bin/activate`, enables offline mode and executes isolated unbuffered Python with the adapter and two quoted arguments from the installed agent, `TKCS_BIND` and `TKCS_PORT`. The adapter rechecks the canonical IPv4 address, local bind and decimal port before loading weights. A script change requires renewed review.
- Require the metadata fields `repo`, `revision`, `mlx_vlm` and `path` from the [permanent layout](runbook.md#site-configuration). The adapter passes the literal path to `load`. Require the absolute pinned Hub path and reject redirected snapshot directories. Check each asset link against the [repository and shared Hub layouts](manifest.md#hub-cache-layout) during preflight and static inspection.
- Check the pinned byte lengths and readability of `config.json`, `generation_config.json`, `processor_config.json`, `tokenizer.json`, `tokenizer_config.json`, `chat_template.jinja`, `model.safetensors` (5,367,138,000 bytes) and the supplied `model.sig` sidecar. Parse the JSON files, reject unexpected safetensors files and verify any declared SHA-256 values. The supplied inventory has no asset digests. This is a local inventory check. It neither verifies the signature nor cryptographically attests the weights. Same-size substitutions may go undetected.
- Check the activation file, virtual environment metadata and executable. In a bounded child with the agent's environment, activate the trusted environment using Bash, confirm Python's actual prefix resolves to that environment, check exact Python implementation, version, architecture and the entire locked distribution set and import the dependencies and adapter symbols. Allow 30 seconds for this step before the stop and startup budgets. No call to `load`, `generate`, a download API or an inference endpoint occurs. The checked environment, activation script and installed packages must be trusted by the administrator. The controller does not sandbox third-party Python code.

## Readiness

Connections go directly to each validated local probe address. HTTP probes use native curl without user configuration, proxies or redirect following. Neither route generates inference requests.

- Ollama requires 200 and a JSON `models` list at `/api/ps`. An empty list means the server is available with no reported loaded models. No warmup or unload request is sent. Stopping Ollama releases residency. Its original settings govern subsequent loads.
- For the initial manifest Granite requires a 200 JSON object from `/healthz` with `status: "ok"`, `model: "ibm-granite/granite-docling-v2-2b"`, `revision: "1188de9c73d1944d15bbd03ea8691fffe9d1ac09"` and `mlx_vlm: "0.8.6"`. Missing, duplicate or contradictory identity fields fail readiness. An otherwise ready response is cross-checked against the local script and snapshot configuration. An owned server reporting an invalid identity during startup fails the transition without starting a replacement.
- The [production adapter](../runtime/serve_granite.py) uses a single-threaded `HTTPServer`. During page generation the health route may time out. The same process and its listener can still own the host. A timeout is neither proof of work nor evidence of drain. Readiness can recover on the next sample without a lifecycle operation. If the owner is uncertain, switching stays blocked. Release still requires explicit TCP refusal, disappearance of the process tree and listener, and an unloaded job.

## Status JSON v1

`status --json` emits one JSON object. Consumers should check the exit code and `schema_version`, tolerate additional fields, and use `healthy` for the overall verdict.

| Field | Meaning |
| --- | --- |
| `schema_version`, `controller_version` | Integer 1 and controller release string |
| `controller_healthy` | Boolean. A stable locked sample with readable idle journal, trusted installed agents, no pending activation, no live orphan evidence and verified exclusive ownership or standby. Independent of readiness, prior request success and package contents. |
| `active_runtime_healthy` | Boolean readiness of the verified physical owner in this sample. Null in standby or without a unique verified owner. See the per-runtime ownership and endpoint fields for evidence. |
| `mode_availability` | Object keyed by `coding`, `documents` and `standby`. Each has boolean `available`, nullable `reason` and nullable boolean `requires_drain`. See below. |
| `granite_packages.selected`, `rollback` | Installed and previous release IDs. Null if unavailable. A rollback pointer is revalidated at use. |
| `granite_packages.staged`, `incomplete`, `activation_pending` | Other approved release IDs with readable definitions, other incomplete/unreadable entries and an activation recovery flag. Recheck candidates with deploy.py before drain. |
| `granite_packages.manifest` | When inspectable, runtime, release, schema_version, sha256, lock_sha256, python, validation, dependencies, assets and hashed_assets. Validation is `static_checks_passed`, `failed` or `unchecked` if the installation or agent could not be read. Dependencies are `versions_checked`, assets are `inventory_checked`, or either can be `failed` or `unchecked`. hashed_assets lists only verified digest names. Failure may omit identity or digest fields. Status reads metadata and assets without importing package code. Only full preflight exercises activation and imports. |
| `requested_mode` | Last accepted mode, or null before first selection |
| `active_mode` | Verified physical owner (`coding` or `documents`) even during a health timeout, `standby` with no activity, `inconsistent` for conflicting ownership or `unknown` if unverified |
| `observed_mode` | `coding`, `documents`, `standby`, `unhealthy`, `inconsistent` (concurrent or foreign activity), or `unknown` (incomplete observation) |
| `transition_state`, `transition_timestamp` | `idle`, `in_progress`, `interrupted` or `unknown`, and UTC ISO 8601 time of last state write or null |
| `last_transition_result`, `error` | `success`, `failed`, `interrupted` or null, and last failure detail or null |
| `busy`, `healthy`, `errors` | Controller lock contention (independent of workload activity), agreement with a successful request and no errors, diagnostic string array |
| `release_pids` | Outgoing PID snapshot during a stop or after an unverified stop |
| `runtimes.ollama`, `runtimes.granite` | Each has `launchd_state`, nullable `pid`, `managed` (matching process in job tree), `ownership_verified` (running managed job, no foreign PIDs, listener attributed when endpoint is open), `process_pids`, `listener_pids`, `unmanaged_pids`, `bind`, `probe`, `port` (all three endpoint settings null on invalid site configuration), `endpoint` (closed, ready, unavailable, unhealthy or unknown), `active`, `healthy`. A stopped runtime is inactive and individually unhealthy. Standby can be healthy overall. |
| `runtimes.ollama.loaded_models` | Array of name and available size, size_vram and expires_at values, or null if unavailable |
| `runtimes.granite.configured_model`, `configured_revision`, `configured_mlx_vlm` | Expected values from the selected, validated runtime manifest or null if unavailable |
| `runtimes.granite.observed_model`, `observed_revision`, `observed_mlx_vlm` | Values reported in the current health response, null for absent or invalid fields. No fallback to configured values or a previous sample. |
| `runtimes.granite.identity_matches`, `configuration_matches` | Response identity comparison and separate local script/metadata/path comparison. Each is null when that check was not performed. The local comparison runs after positive HTTP readiness. |
| `memory.pressure`, `memory.swap`, `memory.swap_used_bytes` | macOS pressure level (normal, warning, critical or raw level), native swap summary and approximate used bytes. Unsupported readings are null and do not control switching. |

### Reading health and availability (F06)

`healthy` and the exit code of `health` cover the entire deployment. A successful request must agree with the observation, with healthy controller checks and no reported errors, including selected package or prospective start check failures. This remains conservative even when just one mode is impaired.

`available` means the current checks allow considering that selection. For a different active owner `requires_drain` is true even if its endpoint is unready. It is false when no stop is needed and null when unavailable. The reason is null if available, otherwise one of the following.

- `controller_blocked` applies to all routine modes during contention, interruption or unsafe lifecycle observations.
- `package_unavailable` means Granite failed or lacked static validation.
- `runtime_unready` means an existing owner cannot be reselected as healthy.
- `start_check_failed` means an incoming executable or launchd enablement check failed.

Availability is advisory and does not run imports or certify a start. A fresh dry run and transition still check their own prerequisites. No status value establishes workflow completion or authorizes a stop.

For example, with healthy coding and a missing Granite lock the following fields can coexist in one status sample (excerpt).

```json
{
  "healthy": false,
  "controller_healthy": true,
  "active_mode": "coding",
  "active_runtime_healthy": true,
  "granite_packages": {"manifest": {"validation": "failed"}},
  "mode_availability": {
    "coding": {"available": true, "reason": null, "requires_drain": false},
    "documents": {"available": false, "reason": "package_unavailable", "requires_drain": null},
    "standby": {"available": true, "reason": null, "requires_drain": true}
  }
}
```

While a managed Granite listener is present but its health request times out, `active_mode` remains `documents`, `observed_mode` is `unhealthy`, `endpoint` is `unavailable`, and overall `healthy` is false. Poll status again. Do not trigger a restart or release on this signal.

CPU, memory and GPU reclamation must be confirmed on hardware. Process exit and port closure are the lifecycle gates. Memory pressure by itself cannot establish ownership.
