# Hardware acceptance · Mac Studio

**Pending on the Mac Studio.** Record operator, macOS version, controller revision, date and results for each item. Use an approved test window. Keep work paused between test requests, explicitly drain before every disruptive step and use non-sensitive local fixtures. Stop on any unexpected runtime activity. Follow the [runbook](runbook.md) for all operations and recovery.

## Baseline and deployment

- [ ] Verify worker login, GUI domain and SSH access without TTY. Inspect the live launchers, cache, health contract, background jobs and log directories. Confirm the permanent Granite location with the site administrator.
- [ ] Record existing settings and approved reference results for each runtime separately. Confirm Ollama executable, binding, storage, environment, logging and the operator-approved existing model. Record its residency and reported size from `/api/ps` as the comparison baseline. Confirm Granite MLX-VLM 0.8.6, model ID, pinned revision, launch arguments and recognition fixtures.
- [ ] Run the [read-only cache preflight](runbook.md#read-only-cache-preflight) against the original bundle pin and unchanged site. Verify all eight files. For the observed cache, expect six repository files plus two links through repository blobs to shared shards `dd` (model.safetensors, 5,367,138,000 bytes) and `2f` (tokenizer.json, 13,385,514 bytes). Check the full Xet keys against the shard prefixes, worker ownership, safe directory modes and mode 0400 on both payloads. Record absent asset hashes. Confirm no writes to the cache, downloads or service changes.
- [ ] **F01** Before stopping Ollama, run the runbook’s offline check-granite command on the staged files. Verify the activated interpreter uses the intended environment, the reviewed package set imports, and metadata resolves to the same pinned cache with all assets. Confirm Ollama PID and availability are unchanged. Test a missing dependency only on an isolated staging copy. Confirm refusal before bootout. Do not edit the live cache or environment.
- [ ] Install offline. Check both plists in `~/Library/LaunchAgents/` with `plutil`. Confirm that `granite.out.log` and `granite.err.log` sit alongside the original Ollama logs in their configured directories. Compare the backup to the original and the effective Ollama dictionaries excluding only `RunAtLoad` and `KeepAlive`. Check file permissions, stable Python path, offline cache reuse, no downloads and no new runtime. Repeat installation and verify no changes.
- [ ] Verify that launchctl output, process names, ancestry and listening PIDs agree with the controller on this macOS release. Establish standby. Confirm JSON works with both services down and compare memory pressure and swap with native readings.

## 18.2g repeated startup acceptance

**Pending operator execution.** CI cannot certify the Mac Studio. Use the [replacement procedure](runbook.md#kh182g-controller-replacement-and-hardware-reacceptance) through healthy standby. Confirm version `18.2g`, schema 1, the approved site and both model references. Record the controller commit, OS, Ollama and MLX-VLM versions. Pause normal submissions for the entire exercise.

Run each row by hand in order. Complete **at least three full rounds** for 18 successful first invocations. Each round returns to standby. Before each row verify the source mode, save its process tree including runners and record its listener PIDs. For each `--drained` row, independently verify completion of the whole workflow, including pending retries and tool calls or remaining pages. Stop if that cannot be confirmed.

| From | To | One invocation | After verification |
| --- | --- | --- | --- |
| Standby | Coding | `time "$ctl" mode coding --timeout 300` | Synthetic coding request |
| Coding | Documents | `time "$ctl" mode documents --drained --timeout 300` | Synthetic test page |
| Documents | Coding | `time "$ctl" mode coding --drained --timeout 300` | Synthetic coding request |
| Coding | Standby | `time "$ctl" mode standby --drained` | Verify full release |
| Standby | Documents | `time "$ctl" mode documents --timeout 300` | Synthetic test page |
| Documents | Standby | `time "$ctl" mode standby --drained` | Verify full release |

For **each row**, keep a private record of the round, source and destination, UTC times, wall time, exit code and following evidence.

1. Use the [temporary capture](#temporary-capture-for-one-transition) to sample both services during handover. Inspect `launchctl print` for each GUI label locally and record only state, runs and PID. Compare `ps -axww -o pid=,ppid=,uid=,lstart=,command=` and `lsof -nP -iTCP:<port> -sTCP:LISTEN` on both configured ports. Confirm outgoing label unloaded, all old PIDs gone, socket gone and TCP refused before incoming service. Confirm no overlap or extra starts. Keep full commands, environments and logs private.
2. Require exit 0 on the first invocation. Capture `"$ctl" status --json` privately and require `"$ctl" health` exit 0. Check matching requested, active and observed modes, idle transition, success, no error, no unmanaged or release PIDs, healthy controller and overall health. Confirm one managed healthy owner with the expected listener and ready endpoint in either active mode. Standby requires both endpoints closed and no owner. Compare new `current/transitions.jsonl` entries to the command and timestamps. Require one `started` followed by one `success`.
3. For coding, use the approved OpenCode path with a synthetic prompt and check the response and expected model in `/api/ps`. For documents, check both Granite match flags, local and authorized client `/healthz`, expected `/v1/models` and an approved synthetic page through Knowledge Hub. Compare DocLang with the reference. Recheck PID stability and health after inference completes.

**On any failure or unexpected activity**, stop the sequence and keep work paused. Do not retry, reconcile, switch, boot out or kill anything during evidence collection. Record stderr and the failed row. Take read-only status and health samples immediately and again after initialization has had time to settle. Compare both labels, process start times and parentage, listeners, endpoint states, journal events and private runtime logs with the failed sample. Share only sanitized metadata. Escalate unresolved ownership or release evidence to the operator. Later [explicit reconciliation](runbook.md#explicit-reconciliation) is a separate recovery decision and cannot turn a failed row into a pass.

### Temporary capture for one transition

Use two worker terminals. In terminal A, from the approved checkout with `py` set as in the runbook, start this foreground sampler **before each row**. It uses the checkout's read-only parsers, reads the installed ports and writes one private JSONL file outside the installation. It takes no controller lock, sends no probes or inference requests and never invokes a mode command. It stops on Ctrl-C, inspection failure or a seven-minute limit.

```sh
umask 077
capture=$(mktemp "$HOME/kh18-startup.XXXXXXXX") && printf '%s\n' "$capture"
"${py:?}" -E -s -B -u - >"${capture:?}" <<'PY'
from datetime import datetime, timezone
import json, os, sys, time
from macos import Layout, Mac, PATTERNS, RUNTIMES, Refused, bounded_state, descendants, listeners, processes, worker_home

mac = Mac(Layout(worker_home()))
site = json.loads((mac.layout.current / "site.json").read_bytes())
end = time.monotonic() + 420
tracked = set()
count = 0

def emit(event, **fields):
    utc = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    print(json.dumps(dict(utc=utc, sample=count, event=event, **fields)))

try:
    while time.monotonic() < end:
        count += 1
        emit("begin")
        roots = []
        for name in RUNTIMES:
            job = mac.job(name, end)
            emit("job", runtime=name, state=bounded_state(job.state), pid=job.pid,
                 runs=job.runs, exit_code=job.exit_code)
            roots.append(job.pid)
        table = processes(end)
        for pid in roots:
            tracked.update(descendants(table, pid))
        tracked.update(p for p, proc in table.items()
                       if any(pattern.search(proc.command) for pattern in PATTERNS.values()))
        emit("ps", live={p: dict(parent=table[p].parent, same_uid=table[p].uid == os.getuid(),
                                 start=" ".join(table[p].started))
                         for p in tracked if p in table})
        for name in RUNTIMES:
            emit("listen", runtime=name, pids=sorted(listeners(site[name], end)))
        if count == 1:
            print("First sample complete", file=sys.stderr)
        time.sleep(0.1)
except KeyboardInterrupt:
    pass
except (OSError, Refused):
    emit("inspection_incomplete")
    sys.exit("Capture incomplete. Check the last sample.")
PY
```

Wait for the first complete sample. In terminal B note the round, row and filename, then issue the single timed command. After it returns, allow two more samples and press Ctrl-C **in A only**. Check the capture with `tail -n 24 "$capture"` and compare the UTC times with the journal, elapsed time and local launchd run counts. On failure follow the stop procedure above. Keep the file private and retire it under the site's evidence retention policy.

The sampler records the direct service state (up to 96 characters, JSON escaped) and exposes missing or ambiguous counters as null. It never uses a state allowlist. Timestamps mark completion of individual reads. The 100 ms pause is additional to command time. Use successive `begin` times to measure the actual interval. A missing PID in a complete `ps` sample and an empty listener list are separate observations. Neither proves TCP refusal. Record gaps, incomplete samples or events too short to observe as unverified. Never infer absence of overlap from a gap or repeat a transition to fill it.

## Exercise from the approved management host over SSH

- [ ] **F03** From a dormant login registration, check the dry-run plan for removal and bootstrap. In a separate approved test session verify a stale dormant registration at the same path is replaced and the reviewed executable, working directory and environment take effect. Check failure to refresh prevents kickstart. Keep private launchctl output local.
- [ ] Start coding. Verify only the configured Ollama port is serving, `/api/ps` works, and an approved OpenCode request succeeds through the existing access path. Compare the model, residency and reported size after the request with the recorded baseline. Compare the prior configuration and logs. Repeat coding selection and verify PID stability.
- [ ] Disconnect SSH after start and reconnect. Verify the same PID and persistent logs. Verify a dry run and a switch without acknowledgement leave the PID and journaled request unchanged. Exercise lock contention during a planned transition and confirm a competing invocation cannot start a second job.
- [ ] Drain coding and select documents. Verify the old PID and all Ollama runner PIDs exit, the configured Ollama port closes and model allocations are released. Use independent process/listener samples and Activity Monitor or native memory tools to check for overlap and GPU/unified memory release. Allow for file caching and lagging swap figures.
- [ ] Verify only the configured Granite port is serving, `/healthz` is healthy and a Knowledge Hub test through the existing `/v1/chat/completions` path succeeds. Compare recognition results against the approved reference with the same fixtures, precision, image handling and generation settings. Confirm opaque `granite-` completion IDs, exact DocLang output, rejected invalid requests and cleanup of temporary page files. Confirm identity and revision independently of controller metadata. Disconnect SSH and recheck Granite PID and persistent logs.
- [ ] **F02** Compare `/healthz` fields `model`, `revision`, `mlx_vlm` with the reviewed metadata and configured and observed JSON fields. Expect both match flags true. Inspect the snapshot path and revision independently. Exercise missing and conflicting identity with test doubles only.
- [ ] **F04** During an approved long test page, take one status sample. If the single-threaded endpoint times out, confirm `active_mode=documents`, verified ownership, unavailable readiness, negative health and no PID change. Wait for page completion and verify recovery without restart. Record an unobserved timeout scenario as untested. Never force a switch during a page.
- [ ] Drain documents and switch back to coding. Verify all Granite descendants exit, the configured Granite port closes, MLX allocations are released and OpenCode connectivity returns. Confirm the controller performs no automatic model requests.
- [ ] Test each active mode to standby and back independently. Verify intentional shutdown persists beyond normal launchd restart intervals, no automatic fallback occurs and both service logs remain available. Verify deliberate restart through standby gives a fresh PID.
- [ ] With the worker desktop locked and logged in, complete a manual switch entirely over noninteractive SSH. In a separate approved logout/reboot test verify domain loss prevents changes, both registered jobs stay dormant on login without a PID or listener and stale requested mode never masks stopped services. Reconcile manually.
- [ ] Check the private transition log for metadata only. Record any unsupported diagnostics or health payload differences without copying prompts, document data, credentials or application logs into the report.

## Rollback rehearsal

- [ ] From verified offline state uninstall twice. Confirm exact original Ollama plist bytes and POSIX mode, retired Granite agent, model cache and retained logs. Re-establish the intended service using the runbook. Verify the selected client path and reopen only the appropriate workload.

## Permanent packaging and upgrade rehearsal

- [ ] Compare the native Python build and all 70 installed distributions against the committed inventory. Review wheel origin, lock and manifest pins, launcher and adapter hashes, offline flags and parameter equivalence. Verify the transferred bundle independently. Stop on any unknown locally patched dependency.
- [ ] With outbound network blocked, stage into the final worker-owned path and check before stopping any service. Confirm pip check and exact inventory, release-local activation and interpreter prefix, independent permanent base executable, no external source references or linked venv, and unchanged Ollama PID. Compare snapshot path, blob targets and disk usage. No duplicated weights.
- [ ] Record static validation, dependency and asset status, selected release and configured identity. Check hashes against independent evidence where available. Record absent weight attestation explicitly. Perform the recognition, health, exclusivity, drain, recovery and SSH checks above with the permanent package.
- [ ] Stage a second approved test release while serving. Check CLI status, unchanged PID and no new service. Use isolated fixtures for bad pins, failed imports, incomplete installs and both activation interruption windows. Check refusal and explicit recovery.
- [ ] Pause, drain, reach verified standby and unload dormant registrations. Activate and check the new manifest and previous pointer, unchanged Ollama bytes and logs, no automatic start and successful explicit documents acceptance. Repeat for explicit rollback. Recheck old identity and reference output. Verify cleanup of an unprotected retired test release preserves both protected packages and shared assets. Retain private audit evidence.

## Failure isolation and health domains

Use a disposable test installation and isolated cache fixtures for fault injection. Never corrupt production files or shared blobs.

- [ ] **F05** With coding active, exercise an invalid selected manifest, missing lock and truncated asset separately. Verify refusal of documents before bootout, stable Ollama PID, explicit drained standby and subsequent coding availability. Confirm no automatic action.
- [ ] **F05** With a verified Granite owner and damaged selection, verify refusal without drain, then explicit drained standby and full process and listener release. Independently validate a retained candidate, perform offline rollback, verify standby and explicitly test documents again. Check unchanged Ollama configuration. Use test doubles for ambiguous ownership, stale PIDs, unknown ports, pending activation and altered agents. Each must block routine switching.
- [ ] **F06** Record JSON for healthy coding with broken Granite, standby, an unready managed runtime and a blocked controller. Compare the four [health and availability signals](architecture.md#reading-health-and-availability-f06) to independent observations. Confirm overall health stays negative on selected package failure. Verify no endpoint or mode flag is used as evidence of drain.

## Site and replacement rehearsal

- [ ] On disposable worker installations exercise shared Ethernet, a different address and ports, then Ethernet Ollama with loopback Granite. Compare private site pin, both plists, launchctl settings, status bind/probe/port, actual PID and `lsof -nP -a -iTCP:"$port" -sTCP:LISTEN -Fpfn` using each configured port. Verify local health, permitted client paths and no direct Granite access from Ethernet in loopback mode.
- [ ] Check refusal of mismatched Ollama settings before any change, ignored SSH overrides, duplicate keys, site drift, address loss and wildcard, foreign or extra listeners. Confirm no release from a timeout, no kickstart on uncertainty and no restart at login. Exercise controlled endpoint replacement and restoration.
- [ ] On a clean replacement using only retained approved inputs, verify all 70 distributions and rebuild offline. Compare artifact pins across different cache roots, check exact derived metadata and refusal on path or byte edits. Verify unchanged snapshot and blob storage, no outbound requests, reference recognition, HTTP errors and absence of sensitive content in logs. Repeat F05/F06, interrupted activation, rollback and exact original plist restoration.
- [ ] On a disposable Mac installation with a rollback candidate, rehearse [same-host cache relocation](runbook.md#change-the-hub-cache-on-the-same-mac). Verify refusal with an active owner, bad pin or live listener. Record both manifest pins, archive contents, original Ollama restoration, new cache path, fresh venv and unchanged portable hash. Confirm dormant login and explicit selection, repeat recognition and reverse the procedure without reusing archived venvs.
