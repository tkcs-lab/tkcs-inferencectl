# Mac Studio runbook

## Before migration

**Do not interrupt R4/R4a.** This is a future maintenance procedure for the administrator on `tkcs-llm-1`, not a command sequence to run during an experiment. Use the existing `worker` account throughout, without sudo. Keep diagnostic output private.

1. Confirm with the experiment owner that R4/R4a has completed and obtain a maintenance window. Identify the owners of upstream submissions on `tkcs-linux-1` (192.168.121.101). Agree how to pause OpenCode/TLD and Knowledge Hub work and how to verify whole-job completion. Preserve the current launch and rollback procedures.
2. Check the Mac has a stable, absolute Python 3.9+ interpreter path without spaces and native `launchctl`, `ps`, `lsof`, `curl`, `tail` and `sysctl`. A worker graphical login is required for `gui/<uid>`. Keep that session logged in. Use SSH without a TTY for the steps below. Confirm the local address is 192.168.121.102.
3. Review the existing plist **locally**, including settings that might be sensitive. Expect label `name.tkcs.ollama`, `/opt/homebrew/bin/ollama serve`, existing binding, model storage, persistent residency settings and absolute stdout/stderr paths. Check the log parent directories are worker-owned and not group/world writable. The supplied Ollama configuration uses `~/Library/Logs/tkcs-code/ollama.out.log` and `ollama.err.log`. Granite uses the same directories with `granite.out.log` and `granite.err.log`. Check the proposed log names and `~/Library/LaunchAgents/name.tkcs.granite.plist` are free before first install. The installer refuses to overwrite an existing Granite agent. Check startup overrides and other jobs (including Homebrew services, login items, other users and manual launchers). Resolve conflicting startup paths separately. Do not start a second Ollama.
4. Review the existing KH16 environment and activation script locally. Preserve the experiment and the reviewed recognition settings. Check the [permanent layout](#permanent-kh16-layout) and run the offline preflight before stopping any service.

Read-only checks on the Mac (the launchctl output may contain environment settings).

```sh
id -un
domain="gui/$(id -u)"
ollama="$HOME/Library/LaunchAgents/name.tkcs.ollama.plist"
granite="$HOME/Library/LaunchAgents/name.tkcs.granite.plist"
plutil -lint "$ollama"
launchctl print "$domain" >/dev/null
launchctl print-disabled "$domain"
launchctl print "$domain/name.tkcs.ollama"
launchctl print "$domain/name.tkcs.granite"
/usr/sbin/lsof -nP -iTCP:11434 -iTCP:8095 -sTCP:LISTEN
```

A missing service is normal for an unloaded label. A missing domain or permission failure needs investigation.

## Permanent KH16 layout

Use a private worker checkout and the same reviewed controller revision for all commands. Stop at any error. Keep R4/R4a undisturbed. These steps require an approved window even though staging and checks never stop jobs.

### Collect the missing evidence

The repository has six package pins and the reviewed launcher and adapter digests. It lacks the exact interpreter, transitive versions, original wheels and the script bodies. The [KH16 manifest input](../manifests/kh16-r3.json) cannot be installed by itself. From the checkout the owner's minimal read-only collection command is

```sh
"$HOME/kh16-r3/mac/.venv/bin/python" -I -B inventory.py
```

This enumerates installed distributions including tooling, without importing the adapter or loading a model. As with any Python startup, use only a trusted environment. To capture the result and the three small inputs for the build machine, run once in a private shell

```sh
set -eu
umask 077
kh16="$HOME/kh16-r3/mac"
inputs="$HOME/kh16-package-input"
mkdir "$inputs"
"$kh16/.venv/bin/python" -I -B inventory.py > "$inputs/inventory.json"
cp "$kh16/start-model.sh" "$kh16/serve_granite.py" "$kh16/model.json" "$inputs/"
```

Inspect the output and compare the scripts, launcher environment and model metadata to the approved reference. Confirm a standard isolated CPython build, native arm64 and no external import paths, unrecorded local patches or editable packages. Duplicates and direct URL installations require separate provenance review. If any evidence is missing, stop. Keep the original experiment intact. No later step needs it.

### Acquire and review wheels separately

On an approved networked arm64 Mac with a compatible macOS version, transfer just the inputs privately. Use a permanent **base CPython** matching the collected major, minor and patch version with standard venv support and pip 22.3+ supporting `--python`. Use matching ABI and build options on both machines. Set `py` to the verified absolute path on each host. Check the printed interpreter and pip versions first. Do not start from an activated environment.

```sh
py="$(command -v python3)"
"$py" -I -V
"$py" -I -m pip --version
inputs="$HOME/kh16-package-input"
package="$HOME/granite-kh16-r3-bundle"
"$py" bundle.py prepare manifests/kh16-r3.json "$inputs/inventory.json" "$inputs" "$package"
```

Only `prepare` contacts the default pip index. It downloads binary wheels for every exact inventory entry without resolving new versions. A missing compatible wheel, mismatched pin or incomplete inventory blocks the procedure. Investigate with the owner. Never use a partial directory, silently rebuild from source, substitute versions or install from a bare six-pin list. After failure use a fresh output directory.

Review `runtime.json`, `lock.json`, the three files and the wheel provenance, filenames, hashes and versions against the inventory and trusted upstream records. A newly downloaded wheel matching a version is not proof of the original bytes. Retain the approved bundle, inventory and base interpreter for future reconstruction. Record the SHA-256 printed on the last line independently in the change record after review. Transfer the bundle privately with no weights. Use that trusted value for `pin` on both hosts. Never derive approval from the transferred files alone.

```sh
pin='REPLACE_WITH_APPROVED_RUNTIME_JSON_SHA256'
"$py" bundle.py verify "$package" "$pin"
```

### Stage offline before stopping anything

On the target use the same matching independent base CPython for staging. Verify base Python, pip, disk space and bundle as above. Keep the network disconnected from external package and model sources. The shared cache must already exist under the worker's home with the reviewed snapshot. Example KH16 metadata

```json
{
  "repo": "ibm-granite/granite-docling-v2-2b",
  "path": "/Users/worker/.cache/huggingface/hub/models--ibm-granite--granite-docling-v2-2b/snapshots/1188de9c73d1944d15bbd03ea8691fffe9d1ac09",
  "revision": "1188de9c73d1944d15bbd03ea8691fffe9d1ac09",
  "mlx_vlm": "0.8.6"
}
```

```sh
releases="$HOME/Library/Application Support/TKCS/granite/releases"
runtime="$releases/kh16-r3"
hub="$HOME/.cache/huggingface/hub"
"$py" deploy.py stage "$package" "$pin"
"$py" deploy.py check-granite --granite-dir "$runtime" --hub-cache "$hub"
```

Stage creates a private final directory, a fresh `.venv` there without seeded packages, and installs only hash-pinned local wheels with no index or dependency resolution. It runs pip check and the [offline preflight](architecture.md#kh16-preflight) before publishing `approved.json`. Check the resolved base interpreter, activation path, installed inventory and script hashes. Confirm the outgoing PID and service are unchanged. Stage and check take the writer lock. They import the reviewed Python dependencies and never run the adapter, register a job or generate a page. Budget disk, CPU and memory for this work.

On error keep the current service running. Check the pinned snapshot, blob links, metadata, versions, interpreter and imports. Fix the source and build a new release. Never edit a deployed release in place. If interrupted before approval, verify that no child installer remains. A partial release is ineligible for selection. Before first install a marked, incomplete release with no Granite agent can be removed with `"$py" deploy.py remove kh16-r3 --drained` after confirming no users of that directory. Otherwise use the maintenance cleanup procedure below. If even the marker is missing, inspect and quarantine the incomplete directory manually. Never move a venv for reuse.

## Install in the approved offline window

1. Pause new submissions. Verify the entire outgoing workflow has finished with the operator. Record the previous active state, log paths and settings. Stop any experimental process through its existing owner-approved procedure only after experiment completion. For the verified existing Ollama job, **only after drain** and only if registered, explicitly run `launchctl bootout "$domain/name.tkcs.ollama"`. Check that both labels are absent, all relevant processes including runners have exited, and both ports are closed. Do not use blanket kill commands.
2. From this checkout run the installer. Use a stable absolute Python without spaces outside the experiment or runtime release tree for the controller. Keep that interpreter installed.

```sh
"$py" deploy.py install --granite-dir "$runtime" --hub-cache "$hub"
```

3. On success, verify the paths, effective settings and initial state. Each command below assumes the preceding check succeeded.

```sh
base="$HOME/Library/Application Support/TKCS/inferencectl"
ctl="$base/current/tkcs-inferencectl"
plutil -lint "$ollama" "$granite"
"$ctl" status --json
"$ctl" mode standby --dry-run
"$ctl" mode standby
"$ctl" health
```

Initially expect requested mode null and observed standby. The explicit standby request initializes the journal. **If active processes appear unexpectedly, stop here and investigate.** Resume traffic only for the selected mode after [hardware acceptance](acceptance.md).

The installer and uninstaller take the controller lock. They never stop or start jobs. Installation stages private files, saves the byte-for-byte original in `current/original.plist` plus its POSIX mode in `manifest.json`, then creates the Granite plist next to Ollama in `~/Library/LaunchAgents/` and atomically replaces the Ollama plist at its original path. It preserves settings other than the two manual activation flags. Verify any site-specific ACLs or extended attributes separately before replacing files. Keep the backup private. Repeating an identical install is a no-op. After an interrupted install, inspect the backup and rerun with identical inputs while still offline. A different installation or configuration drift requires review and rollback before replacement.

## Operate

Run individual commands as needed. Define `ctl` as above on each new session. Examples are independent manual actions.

| Action | Command |
| --- | --- |
| Inspect | `"$ctl" status` or `"$ctl" status --json` |
| Check overall deployment health | `"$ctl" health` |
| Plan a switch | `"$ctl" mode documents --dry-run` |
| Start from standby | `"$ctl" mode coding` or `"$ctl" mode documents` |
| Switch after verified coding drain | `"$ctl" mode documents --drained --timeout 300` |
| Switch after verified document drain | `"$ctl" mode coding --drained` |
| Release the host after drain | `"$ctl" mode standby --drained` |
| Read last 100 lines per stream | `"$ctl" logs ollama` or `"$ctl" logs granite` |

For each disruptive action, prevent new submissions, verify with the operator that all agent steps, tool calls, page requests and pending retries have completed, and only then acknowledge with `--drained`. A quiet socket, unloaded model or gap between pages is insufficient. Inspect `health` and status before reopening the selected workload. For an isolated package failure follow [Granite recovery](#damaged-granite-package). Never automatically set this flag or schedule mode changes.

Re-selecting a healthy mode keeps its PID. Re-selecting an active but unready mode fails without restarting it, even with `--drained`. For a deliberate restart, drain, explicitly select standby, verify release, then select the desired mode. When starting a dormant job, expect the controller to boot out the old registration and bootstrap the checked plist before kickstart.

The private `current/transitions.jsonl` contains time, mode, event and sanitized failure text. It excludes requests and command output. Runtime logs can contain sensitive data from the existing applications. Keep them local, restrict access and include them in the site's log retention plan. Retain the controller directory at 0700, lock, state, audit and Granite log files at 0600. Use the installer-generated absolute Python entry point for SSH.

## Failure and interruption

- **Granite health unavailable.** A page can occupy the adapter's single HTTP thread. Check `active_mode`, `ownership_verified` and the listener before interpreting readiness. Wait and sample again. Do not use this signal as an instruction to switch, restart or declare drain. Verify full conversion completion with the owner before any stop.
- **Identity mismatch.** Keep traffic paused. Compare the configured and observed fields in `status --json`, the four fields in `model.json` and the actual Hub directory. The supplied adapter reports its configured identity. This does not certify the weights. If already running, follow the drain and standby procedure before correcting the deployment.
- **Registration refresh failed.** Check the GUI domain, label, plist path, permissions and disabled overrides. Inspect both runtimes before retrying. Never kickstart a stale job by hand.
- **Lock busy.** Wait for the invocation to finish and inspect status. Do not unlink the lock.
- **Connection lost.** Reconnect and inspect. launchd jobs persist across SSH disconnect. A lost CLI may leave a transition interrupted. With the writer gone, inspect PIDs, ownership, ports and logs. Review `"$ctl" mode standby --dry-run`. If safe, explicitly reconcile with `"$ctl" mode standby --recover`, adding `--drained` only after verified drain if an active runtime must stop. Recovery also supports either active selection. It cannot bypass other safeguards.
- **Stop failed or old PIDs remain.** Do not start anything. Wait and inspect the captured PIDs, their parents and listeners. An orphan or PID reuse can block progress. Resolve through the owning operator. Do not kill unrelated processes or clear the journal to force a switch.
- **Startup failed or timed out.** The incoming job may still be warming up. Do not start the other runtime. Check status and logs. If it becomes healthy, explicitly reselect the same mode to record success. Otherwise drain and return to standby when safe. Correct the cause before retrying.
- **Unknown, inconsistent or unmanaged.** Pause both workflows. Check GUI login, local address, launchctl job paths, service overrides, `ps -axww -o pid=,ppid=,command=`, listeners and plist integrity locally. Resolve bypasses with their owners under maintenance. If the controller cannot verify ownership, it refuses even standby. Restore reviewed configuration or use owner-approved manual shutdown, then verify both sides independently.
- **Logout or reboot.** Re-establish the worker GUI login. Both labels can appear in launchctl as `not running`. Neither should have a PID or listener even if the journal still requests an active mode. Review any discrepancy and manually choose the desired mode.

### Damaged Granite package

1. Inspect `"$ctl" status --json`. A missing lock, changed manifest or damaged asset can make `health` exit 1 while coding remains healthy. Check `controller_healthy`, `active_mode`, `active_runtime_healthy`, the individual runtime evidence and `granite_packages.manifest.validation`. If the only failure is the inactive Granite package, leave healthy coding running. Record the degradation and keep documents closed.
2. For an explicit coding start from standby, verify `mode_availability.coding.available`, run `"$ctl" mode coding --dry-run` and then `"$ctl" mode coding`. Confirm a successful coding request, healthy managed Ollama and inactive Granite before allowing coding work. Overall health stays negative until Granite is repaired.
3. If Granite owns the host, pause new work and verify the full conversion has drained even if readiness or identity is failing. Review `"$ctl" mode standby --dry-run` and explicitly run `"$ctl" mode standby --drained` for shutdown. Verify PID and listener release. For a deliberate handover directly to coding, use the corresponding coding dry run and `"$ctl" mode coding --drained` instead. Neither occurs automatically.
4. For repair, independently check the retained rollback target or a newly staged release **before stopping a service for maintenance**. Follow the [upgrade and rollback procedure](#upgrade-or-roll-back-granite). A damaged selected package need not pass preflight to replace it. The incoming candidate must pass, including the shared cache. If both releases need a damaged asset, keep documents unavailable until the approved asset is restored and checked. A previous-release pointer may refer to a damaged package after rollback. Never assume it is usable.
5. If the controller checks fail, follow the specific interruption, ownership or agent recovery instructions first. A pending activation requires the administrator's activation recovery procedure. Never edit a pin, delete a journal or bypass an ownership check to enable a mode.

## Upgrade or roll back Granite

Keep the controller installed. Use its matching checkout. No step selects a workload automatically.

1. Choose a new immutable release ID. Review the [manifest changes](manifest.md) and compatible adapter, scripts, inventory and cached snapshot. Prepare and independently approve the new bundle as above. Set `package`, `pin`, `py`, `hub`, `releases` and `ctl` for this session. Use the candidate's matching base interpreter for staging. While the existing owner is still available, run

   ```sh
   next='kh16-r4'  # example only
   "$py" bundle.py verify "$package" "$pin"
   "$py" deploy.py stage "$package" "$pin"
   "$py" deploy.py check-granite --granite-dir "$releases/$next" --hub-cache "$hub"
   "$ctl" status --json
   ```

   Verify the exact candidate appears in `granite_packages.staged`. For rollback use the release in `granite_packages.rollback` instead. Skip staging, run the same check on its retained directory, and compare the manifest hash to its approval record. **On failed validation do not stop the owner.**
2. Pause submissions, verify full drain, then run `"$ctl" mode standby --drained`. Inspect status, PID evidence and listeners. Reconcile any interrupted mode transition first. Boot out only verified dormant registrations as described under controller removal below. Both labels must be unloaded. Keep traffic paused.
3. For upgrade run `"$py" deploy.py activate "$next" --drained`. For explicit rollback run `"$py" deploy.py rollback --drained` instead. Each validates the candidate again and replaces only the Granite agent and selection record. The previously selected package is now the rollback target. Check `"$ctl" status --json`, plutil, selected manifest pin and rollback ID. Explicitly select documents for acceptance and check identity and reference pages. If unsuccessful, keep submissions paused and follow the same checked rollback procedure. No automatic fallback occurs.
4. If interrupted, inspect status and `current/transitions.jsonl`. When `activation_pending` is true, keep both jobs unloaded, verify drain and run `"$py" deploy.py recover-activation --drained`. It reconciles the plist to the last committed installation record. Inspect the selection again before deciding whether to retry or roll back. Unknown edits require private manual reconciliation. Never clear a pending marker by hand.
5. Keep approved build artifacts and the rollback package. To permanently delete a superseded or incomplete local release, verify retention approval, no installer children and the same drained, unloaded state. Run `"$py" deploy.py remove RELEASE --drained` with that exact ID. Selected and rollback packages are protected. Do not point the command at a filesystem path. The shared Hub cache and logs remain in place.

## Remove or replace the controller

1. Pause submissions, drain and select standby. Confirm full release. If a dormant label is still registered after login or failed startup, inspect its exact path and inactive state first. Boot out only the verified dormant job, e.g. `launchctl bootout "$domain/name.tkcs.ollama"` or `launchctl bootout "$domain/name.tkcs.granite"`. Both labels must be absent.
2. From the checkout run `python3 deploy.py uninstall`. Repetition is safe. The original Ollama plist and mode are restored, the verified Granite plist moves out of LaunchAgents into a private `rollback-*/` archive alongside the retired controller directory, and existing runtime logs, experiment, cache and staged assets remain intact. Preserve audit history and remove retired files under the site's retention policy. The lock stays in place. If drift is detected, compare the live configuration and backup privately before any manual restoration.
3. Check `plutil -lint "$ollama"`. The supplied original has both launchd flags enabled, so expect Ollama to start on the next login. To explicitly restore previous Ollama service now, verify Granite is absent first, then `launchctl bootstrap "$domain" "$ollama"`. Check status with launchctl and the existing endpoint. Use `launchctl kickstart "$domain/name.tkcs.ollama"` only if dormant and a start is intended. To return to the experiment instead, keep Ollama stopped and account for its original login behavior. For an upgrade, stay offline and install the new version before resuming work.

## Future OliveTin / SSH contract

Use a dedicated restricted key from `192.168.121.101` to `worker@192.168.121.102`, pinned host key, batch mode, no TTY, forwarding, user RC or shell access. A forced-command dispatcher must compare the **entire** `SSH_ORIGINAL_COMMAND` to literal allowed strings, then exec the installed absolute path with a fixed argv array. Reject everything else. Never run user text via a shell, eval or interpolated script. Keep deployment operations, including inventory, bundle, staging, activation, rollback, recovery, removal and `check-granite`, local to the administrator. Do not expose recovery, logs, arbitrary options or credentials.

- Show overall deployment health, controller safety, active runtime readiness and selected package validation separately using [status JSON v1](architecture.md#status-json-v1). Keep the deployment warning visible when coding is healthy and documents is unavailable. Use per-mode availability only to guide manual actions. Disable routine actions on unknown schema, missing evidence, stale status or controller failure. Refresh and dry-run before changing modes. Endpoint availability and the drain requirement never confirm drain.
- Read-only allowlist includes `status --json` and `health`. Allow a separate literal `mode <selection> --dry-run` for each of the three known selections.
- Give administrators separate confirmed actions for each literal mode. Offer a start without acknowledgement from standby. Offer the corresponding `--drained` variant only after an explicit human confirmation on that invocation. Do not automatically retry, switch on failures or infer drain from telemetry.
- Exit 0 means the command completed. For status, evaluate the JSON health flag even on exit 0. Exit 1 indicates refusal, failure or negative health. Exit 2 indicates invalid arguments. Capture stderr separately. Allow time for observation, offline preflight (including up to 30 seconds for activation and imports), 60-second shutdown and the selected startup budget. On transport errors reconnect and query status first.

No SSH policy, firewall, Bifrost, OliveTin or upstream service changes are installed here.
