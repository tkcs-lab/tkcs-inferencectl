# Design and implementation

## Ownership

`tkcs-inferencectl` enters [controller.py](../controller.py) once per invocation. [macos.py](../macos.py) contains the worker identity check, filesystem layout, probes and launchctl calls. [deploy.py](../deploy.py) renders the [Granite template](../deploy/name.tkcs.granite.plist) and derives the Ollama configuration from the installed plist. It has no service start or stop operation.

- Use only `gui/<worker UID>`. No system daemon, second Ollama, background controller or user-domain fallback. The per-user GUI domain survives SSH disconnection. It normally ends at full GUI logout or reboot. A locked desktop is sufficient. An SSH-only login after reboot does not create this domain. Service operation and transitions require an existing worker GUI login, though commands need no GUI interaction or TTY.
- Both plists live in `~/Library/LaunchAgents/` as `name.tkcs.ollama.plist` and `name.tkcs.granite.plist`. Login may register both jobs. With `RunAtLoad` and `KeepAlive` false and no other triggers, both remain dormant until selected. Registration alone does not count as running. The Granite launcher must run the adapter in the foreground. launchd owns stdout/stderr and the runtime lifetime.
- The installer changes only those two launchd flags in the existing Ollama plist and refuses additional launch triggers. The separate `OLLAMA_KEEP_ALIVE=-1` environment variable continues to keep loaded models resident while Ollama runs.
- `bootstrap` registers a missing job. Only a verified dormant job receives `kickstart` (without `-k`). `bootout` removes the outgoing job. A stopped job cannot respawn through a restart policy. A crash stays down. No previous mode is replayed after login. Inspect status and explicitly select a mode.
- State lives under the home from the worker password database, independent of SSH environment variables. A nonblocking exclusive `flock` on a fixed file outside the replaceable installation serializes all permitted writers, including deployment. Kernel lock release handles process death. Never remove the lock file. Status attempts a shared lock and marks a contended sample busy and unhealthy.
- Only `worker` may run the tool. A different user, manual launcher, other launchd domain, or direct launchctl invocation can bypass this cooperative lock. Restrict host access and remove competing startup mechanisms during migration. Probes cannot eliminate an out-of-band start racing the final check, or identify an arbitrary renamed executable on an unexpected port.

## Transition invariants

1. Under lock, read the journal and sample both services. Compare the launchd label's registered path and PID against the expected agent, the process tree from `ps`, and listening PIDs from `lsof`. Recognize `ollama serve`, `ollama runner`, `ollama_llama_server`, `start-model.sh` and `serve_granite.py`. Unknown launchctl output, missing domain, unreadable process data, ambiguous ownership, two active jobs, foreign listeners and stray runners prevent a switch. Command-line matching can conservatively flag unrelated commands. Investigate them manually.
2. Check both installed plist digests and manual activation flags. Before changing owners, check the incoming executable, disabled override and, for Granite, the adapter and local snapshot markers. A healthy matching selection makes no launchd changes. A managed unhealthy selection can be restarted with drain acknowledgement. Dry runs inspect the same preconditions and print needed acknowledgements without changing the journal or services.
3. For any stop, require `--drained`. Neither Ollama model residency nor the Granite health route is an active-request count. No reliable workflow or in-flight request signal was supplied. Pause upstream submissions and check the whole workflow externally. Keep it paused through the switch. Bifrost retains governance.
4. Atomically replace `state.json` with the request, UTC timestamp, outgoing PIDs and an in-progress marker. Append metadata-only events to `transitions.jsonl`. After bootout, require job removal, loss of all captured PIDs including descendants, no matching process or listener, and TCP refusal at the old address. A timeout, HTTP error or failed inspection cannot prove shutdown. Budget 60 seconds for stop. A failed or interrupted shutdown retains PID evidence for the next invocation.
5. Rediscover before starting, including after bootstrap. Start only from verified standby. Wait up to `--timeout` seconds (default 180, range 1–900 including registration) for managed process, owned listener, successful probe and absence of the other runtime. Native commands have independent timeouts capped by the remaining phase budget. Initial inspection is separate. Polling adds up to half a second. No recursive retries, process kills or automatic rollback.
6. Record success or failure, then unlock. Failure may leave a partially started runtime. A marker without a live writer indicates interruption. Explicit recovery repeats discovery and all normal safeguards. Rejected preconditions leave the previously accepted request intact. A dry run and lock contention do not append events.

## Readiness

The host must own `192.168.121.102`. Connections go directly to that address. HTTP probes use native curl without user configuration, proxies or redirect following. Neither route generates inference requests.

- Ollama requires 200 and a JSON `models` list at `/api/ps`. An empty list means the server is available with no reported loaded models. No warmup or unload request is sent. Stopping Ollama releases residency. Its original settings govern subsequent loads.
- Granite requires 200 from `/healthz` with plain `ok`, `healthy`, `up` or `ready`, or a JSON object with such a status or a positive boolean `ok`, `healthy` or `ready`. Negative flags, errors and conflicting reported model or revision fail readiness. Compare this contract to the real adapter before migration. The controller never calls `/v1/chat/completions`. The configured identity is the intended baseline, not proof of which weights were loaded.

## Status JSON v1

`status --json` emits one JSON object. Consumers should check the exit code and `schema_version`, tolerate additional fields, and use `healthy` for the overall verdict.

| Field | Meaning |
| --- | --- |
| `schema_version` | Integer 1 |
| `requested_mode` | Last accepted mode, or null before first selection |
| `observed_mode` | `coding`, `documents`, `standby`, `unhealthy`, `inconsistent` (concurrent or foreign activity), or `unknown` (incomplete observation) |
| `transition_state`, `transition_timestamp` | `idle`, `in_progress`, `interrupted` or `unknown`, and UTC ISO 8601 time of last state write or null |
| `last_transition_result`, `error` | `success`, `failed`, `interrupted` or null, and last failure detail or null |
| `busy`, `healthy`, `errors` | Contention flag, agreement with a successful request and no errors, diagnostic string array |
| `release_pids` | Outgoing PID snapshot during a stop or after an unverified stop |
| `runtimes.ollama`, `runtimes.granite` | Each has `launchd_state`, nullable `pid`, `managed`, `process_pids`, `listener_pids`, `unmanaged_pids`, `port`, `endpoint` (closed, ready, unhealthy or unknown), `active`, `healthy`. A stopped runtime is inactive and individually unhealthy. Standby can be healthy overall. |
| `runtimes.ollama.loaded_models` | Array of name and available size, size_vram and expires_at values, or null if unavailable |
| `runtimes.granite.configured_model`, `configured_revision` | Expected model ID and pinned Hub revision |
| `memory.pressure`, `memory.swap`, `memory.swap_used_bytes` | macOS pressure level (normal, warning, critical or raw level), native swap summary and approximate used bytes. Unsupported readings are null and do not control switching. |

CPU, memory and GPU reclamation must be confirmed on hardware. Process exit and port closure are the lifecycle gates. Memory pressure by itself cannot establish ownership.
