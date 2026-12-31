# Design and implementation

## Ownership

`tkcs-inferencectl` enters [controller.py](../controller.py) once per invocation. [macos.py](../macos.py) contains the worker identity check, filesystem layout, probes and launchctl calls. [deploy.py](../deploy.py) renders the [Granite template](../deploy/name.tkcs.granite.plist) and derives the Ollama configuration from the installed plist. It has no service start or stop operation.

- Use only `gui/<worker UID>`. No system daemon, second Ollama, background controller or user-domain fallback. The per-user GUI domain survives SSH disconnection. It normally ends at full GUI logout or reboot. A locked desktop is sufficient. An SSH-only login after reboot does not create this domain. Service operation and transitions require an existing worker GUI login, though commands need no GUI interaction or TTY.
- Both plists live in `~/Library/LaunchAgents/` as `name.tkcs.ollama.plist` and `name.tkcs.granite.plist`. Login may register both jobs. With `RunAtLoad` and `KeepAlive` false and no other triggers, both remain dormant until selected. Registration alone does not count as running. The Granite launcher must run the adapter in the foreground. launchd owns stdout/stderr and the runtime lifetime.
- The installer changes only those two launchd flags in the existing Ollama plist and refuses additional launch triggers. The separate `OLLAMA_KEEP_ALIVE=-1` environment variable continues to keep loaded models resident while Ollama runs.
- A job can retain settings from a previous registration at the same path. A path match and the on-disk plist digest alone cannot verify launchd's cached settings. For a new start the controller removes any dormant target with `bootout`, verifies removal and release, revalidates the file, and runs `bootstrap`. It rechecks standby, registration path, dormant state and file integrity before `kickstart` (without `-k`). Failed removal or registration blocks the start. A stopped job cannot respawn through a restart policy. A crash stays down. No previous mode is replayed after login. Inspect status and explicitly select a mode.
- State lives under the home from the worker password database, independent of SSH environment variables. A nonblocking exclusive `flock` on a fixed file outside the replaceable installation serializes all permitted writers, including deployment. Kernel lock release handles process death. Never remove the lock file. Status attempts a shared lock and marks a contended sample busy and unhealthy.
- Only `worker` may run the tool. A different user, manual launcher, other launchd domain, or direct launchctl invocation can bypass this cooperative lock. Restrict host access and remove competing startup mechanisms during migration. Probes cannot eliminate an out-of-band start racing the final check, or identify an arbitrary renamed executable on an unexpected port.

## Transition invariants

1. Under lock, read the journal and sample both services. Compare the launchd label's registered path and PID against the expected agent, the process tree from `ps`, and listening PIDs from `lsof`. Recognize `ollama serve`, `ollama runner`, `ollama_llama_server`, `start-model.sh` and `serve_granite.py`. Unknown launchctl output, missing domain, unreadable process data, ambiguous ownership, two active jobs, foreign listeners and stray runners prevent a switch. Command-line matching can conservatively flag unrelated commands. Investigate them manually.
2. Check both installed plist digests and manual activation flags. Check the incoming executable, disabled override and [Granite prerequisites](#kh16-preflight) before stopping the owner. Refresh discovery after preflight before authorizing a stop. A matching healthy selection is idempotent. A matching active but unready selection fails without a restart, even with `--drained`. Dry runs check prerequisites and describe registration changes and acknowledgements without modifying the journal or services.
3. For any stop of an active runtime, require `--drained`. Neither Ollama model residency nor the Granite health route is an active-request count. No reliable workflow or in-flight request signal was supplied. Pause upstream submissions and check the whole workflow externally. Keep it paused through the switch. Bifrost retains governance.
4. Atomically replace `state.json` with the request, UTC timestamp, outgoing PIDs and an in-progress marker. Append metadata-only events to `transitions.jsonl`. After bootout, require job removal, loss of all captured PIDs including descendants, no matching process or listener, and TCP refusal at the old address. A timeout, HTTP error or failed inspection cannot prove shutdown. Budget 60 seconds for stop. A failed or interrupted shutdown retains PID evidence for the next invocation.
5. Rediscover before starting, refresh the target registration as described above, and rediscover after bootstrap. Start only from verified standby. Wait up to `--timeout` seconds (default 180, range 1–900 including registration) for managed process, owned listener, successful probe and absence of the other runtime. Native commands have independent timeouts capped by the remaining phase budget. Initial inspection is separate. Polling adds up to half a second. No recursive retries, process kills or automatic rollback.
6. Record success or failure, then unlock. Failure may leave a partially started runtime. A marker without a live writer indicates interruption. Explicit recovery repeats discovery and all normal safeguards. Rejected preconditions leave the previously accepted request intact. A dry run and lock contention do not append events.

## KH16 preflight

[granite.py](../granite.py) validates the same deployment at initial check, install, dry run and every incoming documents start. No code imports the adapter during validation. Its module body would immediately load weights and start an HTTP server.

- Check the exact reviewed `start-model.sh` and `serve_granite.py` bytes against their SHA-256 digests. The launcher changes into its own directory, sources `.venv/bin/activate`, enables offline mode and executes `python -u serve_granite.py`. The adapter binds 192.168.121.102:8095 and reads `model.json` there. A script change requires renewed review.
- Require the metadata fields `repo`, `revision`, `mlx_vlm` and `path` from the [permanent layout](runbook.md#permanent-kh16-layout). The adapter passes the literal path to `load`. Require the absolute pinned Hub path and reject redirected snapshot directories. Hub file symlinks may resolve to the repository's blobs.
- Check the pinned byte lengths and readability of `config.json`, `generation_config.json`, `processor_config.json`, `tokenizer.json`, `tokenizer_config.json`, `chat_template.jinja`, `model.safetensors` (5,367,138,000 bytes) and the supplied `model.sig` sidecar. Parse the JSON files and reject unexpected safetensors files. This is a local inventory check. It neither verifies the signature nor cryptographically attests the weights. Same-size substitutions may go undetected.
- Check the activation file, virtual environment metadata and executable. In a bounded child with the agent's environment, activate the trusted environment using Bash, confirm Python's actual prefix resolves to that environment, check all six package versions and import the dependencies and adapter symbols. Allow 30 seconds for this step before the stop and startup budgets. No call to `load`, `generate`, a download API or an inference endpoint occurs. The checked environment, activation script and installed packages must be trusted by the administrator. The controller does not sandbox third-party Python code.

## Readiness

The host must own `192.168.121.102`. Connections go directly to that address. HTTP probes use native curl without user configuration, proxies or redirect following. Neither route generates inference requests.

- Ollama requires 200 and a JSON `models` list at `/api/ps`. An empty list means the server is available with no reported loaded models. No warmup or unload request is sent. Stopping Ollama releases residency. Its original settings govern subsequent loads.
- Granite requires a 200 JSON object from `/healthz` with `status: "ok"`, `model: "ibm-granite/granite-docling-v2-2b"`, `revision: "1188de9c73d1944d15bbd03ea8691fffe9d1ac09"` and `mlx_vlm: "0.8.6"`. Missing, duplicate or contradictory identity fields fail readiness. An otherwise ready response is cross-checked against the local script and snapshot configuration. An owned server reporting an invalid identity during startup fails the transition without starting a replacement.
- KH16 uses a single-threaded `HTTPServer`. During page generation the health route may time out. The same process and its listener can still own the host. A timeout is neither proof of work nor evidence of drain. Readiness can recover on the next sample without a lifecycle operation. If the owner is uncertain, switching stays blocked. Release still requires explicit TCP refusal, disappearance of the process tree and listener, and an unloaded job.

## Status JSON v1

`status --json` emits one JSON object. Consumers should check the exit code and `schema_version`, tolerate additional fields, and use `healthy` for the overall verdict.

| Field | Meaning |
| --- | --- |
| `schema_version` | Integer 1 |
| `requested_mode` | Last accepted mode, or null before first selection |
| `active_mode` | Verified physical owner (`coding` or `documents`) even during a health timeout, `standby` with no activity, `inconsistent` for conflicting ownership or `unknown` if unverified |
| `observed_mode` | `coding`, `documents`, `standby`, `unhealthy`, `inconsistent` (concurrent or foreign activity), or `unknown` (incomplete observation) |
| `transition_state`, `transition_timestamp` | `idle`, `in_progress`, `interrupted` or `unknown`, and UTC ISO 8601 time of last state write or null |
| `last_transition_result`, `error` | `success`, `failed`, `interrupted` or null, and last failure detail or null |
| `busy`, `healthy`, `errors` | Controller lock contention (independent of workload activity), agreement with a successful request and no errors, diagnostic string array |
| `release_pids` | Outgoing PID snapshot during a stop or after an unverified stop |
| `runtimes.ollama`, `runtimes.granite` | Each has `launchd_state`, nullable `pid`, `managed` (matching process in job tree), `ownership_verified` (running managed job, no foreign PIDs, listener attributed when endpoint is open), `process_pids`, `listener_pids`, `unmanaged_pids`, `port`, `endpoint` (closed, ready, unavailable, unhealthy or unknown), `active`, `healthy`. A stopped runtime is inactive and individually unhealthy. Standby can be healthy overall. |
| `runtimes.ollama.loaded_models` | Array of name and available size, size_vram and expires_at values, or null if unavailable |
| `runtimes.granite.configured_model`, `configured_revision`, `configured_mlx_vlm` | Required KH16 values pinned by the controller |
| `runtimes.granite.observed_model`, `observed_revision`, `observed_mlx_vlm` | Values reported in the current health response, null for absent or invalid fields. No fallback to configured values or a previous sample. |
| `runtimes.granite.identity_matches`, `configuration_matches` | Response identity comparison and separate local script/metadata/path comparison. Each is null when that check was not performed. The local comparison runs after positive HTTP readiness. |
| `memory.pressure`, `memory.swap`, `memory.swap_used_bytes` | macOS pressure level (normal, warning, critical or raw level), native swap summary and approximate used bytes. Unsupported readings are null and do not control switching. |

For example, while a managed Granite listener is present but its health request times out, `active_mode` remains `documents`, `observed_mode` is `unhealthy`, `endpoint` is `unavailable`, and overall `healthy` is false. Poll status again. Do not trigger a restart or release on this signal.

CPU, memory and GPU reclamation must be confirmed on hardware. Process exit and port closure are the lifecycle gates. Memory pressure by itself cannot establish ownership.
