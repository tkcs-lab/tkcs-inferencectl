# Mac Studio runbook

Use an approved revision with the [production source and inventory](manifest.md#initial-release-inputs). Independently approve the assembled runtime before staging.

## Before installation

Use the existing worker account without sudo. Agree a maintenance window, upstream pause, workflow drain and rollback plan. Keep all diagnostics private. Check the worker GUI domain, login items, other users and startup jobs. Preserve the existing Ollama binary, model storage, inference settings, environment and logs. Verify locally that the original reviewed plist has the expected absolute executable, exactly `ollama serve`, explicit `OLLAMA_HOST`, appropriate manual control and no competing launch mechanisms. Compare any live launchctl environment, PID and listener with that file. Resolve discrepancies before proceeding.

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
/usr/sbin/lsof -nP -iTCP -sTCP:LISTEN
```

A missing service is normal for an unloaded label. Investigate missing domains and permission failures. Require worker-owned log directories without group/world write access. Granite uses `granite.out.log` and `granite.err.log` beside the corresponding Ollama logs. Check those names and the Granite plist are free on first install.

## Production build

Use a private checkout on each host. Obtain `revision` (full approved Git commit) and `py` (stable absolute independent base Python path without whitespace) from the approval record and local runbook. Transfer the verified checkout privately to an offline target. Stop on any error.

```sh
umask 077
git clone https://github.com/tkcs-lab/tkcs-inferencectl.git
cd tkcs-inferencectl
git checkout --detach "${revision:?}"
test "$(git rev-parse HEAD)" = "$revision"
"${py:?}" -I -V
"$py" -I -m pip --version
```

Use native darwin-arm64 CPython 3.15.3 with matching ABI, compatible macOS, venv and compatible pip supporting `--python` (22.3+). Use `-E -s -B` on checkout scripts with sibling imports. `-I` removes the script directory. The installed controller uses its own absolute isolated shebang and explicitly adds its private directory. Standalone inventory collection uses `-I -B`. Pip subprocesses remain isolated.

Set `wheels` to the retained wheel-only directory and `package` to a new private output path. Use only the committed scripts and complete inventory from the approved checkout. No existing runtime directory, virtual environment, local model metadata or weights are needed for packaging. The retained-wheel command runs offline.

```sh
release=granite-docling-v2-2b-r1
"$py" -E -s -B bundle.py prepare "manifests/$release.json" runtime/inventory.json runtime "${package:?}" --wheels "${wheels:?}"
```

Only for separate networked acquisition, omit `--wheels` to download exact binary wheels without dependency resolution. Never use a partial directory, source build or substitute. Verify all 70 filenames, versions, origins, compatible tags and hashes against retained evidence. Compare both scripts, inventory, lock, assets and runtime manifest against the review. Record the approved SHA-256 of runtime.json independently. Retain the checkout, base interpreter, complete bundle and approval evidence. Transfer the bundle privately without weights. Set `pin` from that independent record and `package` to the local bundle directory on each host.

```sh
"$py" -E -s -B bundle.py verify "$package" "${pin:?}"
```

## Site configuration

Set `site` to a new private JSON file outside the checkout. Use mode 0600, worker ownership and no links. Replace documentation addresses and cache path with site values. All keys are required. Conventional ports have no implicit defaults.

```json
{
  "ollama": {"bind": "192.0.2.10", "probe": "192.0.2.10", "port": 11434},
  "granite": {"bind": "127.0.0.1", "probe": "127.0.0.1", "port": 8095},
  "hub_cache": "/Users/worker/.cache/huggingface/hub"
}
```

For shared Ethernet set both Granite address fields to the configured Ollama address. Separate local Ethernet addresses work too. Each concrete IPv4 listener serves only its own address, so that runtime's explicit probe must match its bind. Ports are distinct integers 1–65535. Ensure both are usable by worker. No wildcard, DNS, IPv6, URL, remote probe, proxy probe or shared port. Expect literal `IP:port` in Ollama's plist. An Ethernet listener exposes plaintext inference to reachable clients. Restrict access separately. Loopback can serve a separately managed authenticated proxy. No proxy or network controls are installed here.

Use a canonical absolute Hub directory under the worker home with trusted directories and no redirected ancestors. Provision the approved snapshot and blobs independently before staging. See [manifest](manifest.md) for asset requirements. Keep outbound package and model access disabled during staging, install and startup.

## Read-only cache preflight

Before first staging, run as `worker` from the clean, approved controller checkout with outbound access blocked. Set `py`, `package`, `pin` and `site` as above. For KH18.2d reuse the original v2 bundle, independent runtime.json SHA-256 and site file. Only the controller checkout changes. Do not prepare a new bundle, move blobs or rewrite links.

Record the current Ollama PID and availability. Stop on any error. This checks the bundle, site, existing Ollama settings and [Hub cache](manifest.md#hub-cache-layout) without creating a release, importing the adapter or changing either service.

```sh
"${py:?}" -E -s -B - "${package:?}" "${pin:?}" "${site:?}" <<'PY'
from pathlib import Path
import sys
import bundle, deploy, granite, macos, runtime_manifest as rm

home = macos.worker_home()
package, pin, site_file = sys.argv[1:]
m = bundle.verify(Path(package), pin)
macos.check_private(Path(site_file))
site = macos.validate_site(rm.read_json(Path(site_file)), home)
original, _ = deploy.read_original(macos.Layout(home).agents["ollama"])
deploy.managed_ollama(original, site)
snapshot = granite.snapshot_path(Path(site["hub_cache"]), m)
granite.trusted(home, snapshot)
granite.check_assets(snapshot, m["assets"])
print("Granite cache preflight passed", m["repo"], m["revision"], len(m["assets"]))
PY
```

Expect the approved repository, revision and eight assets. A link may end in the repository or continue once to a shared Xet shard under this same Hub root. Inspect each hop and directory with `readlink` and `ls -ld` if validation fails. Reject foreign ownership, group or other write access, redirects and unexpected targets. Never use a shared filename as a content digest. Confirm Ollama is unchanged. This check does not exercise the staged environment.

## Stage offline before stopping anything

Run `stage` only for an absent release directory. For an already approved stage with the same independent pin, skip that line and repeat `check-granite` and inventory. For an incomplete stage, stop and follow the cleanup guidance below.

```sh
release=granite-docling-v2-2b-r1
releases="$HOME/Library/Application Support/TKCS/granite/releases"
runtime="$releases/$release"
"$py" -E -s -B deploy.py stage "$package" "$pin" --site "${site:?}"
"$py" -E -s -B deploy.py check-granite --granite-dir "$runtime" --site "$site"
"$runtime/.venv/bin/python" -I -B inventory.py
```

Compare the inventory and local model.json to the approved set, site and revision. Verify the outgoing PID is unchanged. Before first install all three operations (stage, check and install) require the same site input. After installation the private installed copy is authoritative. Omit `--site` on upgrades. A conflicting input is refused.

Stage creates a private final directory, a fresh `.venv` there without seeded packages, and installs only hash-pinned local wheels with no index or dependency resolution. It runs pip check and the [offline preflight](architecture.md#granite-preflight) before publishing `approved.json`. Check the resolved base interpreter, activation path, installed inventory and script hashes. Confirm the outgoing PID and service are unchanged. Stage and check take the writer lock. They import the reviewed Python dependencies and never run the adapter, register a job or generate a page. Budget disk, CPU and memory for this work.

On error keep the current service running. Check the pinned snapshot, blob links, metadata, versions, interpreter and imports. Changes to package inputs require a new approved release. Never edit a deployed release in place. If interrupted before approval, verify that no child installer remains. A partial release is ineligible for selection. Before first install a marked, incomplete release with no Granite agent can be removed with `"$py" -E -s -B deploy.py remove "$release" --drained` after confirming no users of that directory. Otherwise use the maintenance cleanup procedure below. If even the marker is missing, inspect and quarantine the incomplete directory manually. Never move a venv for reuse.

## Install in the approved offline window

1. Pause new submissions. Verify the entire outgoing workflow has finished with the operator. Record the previous active state, log paths and settings. For the verified existing Ollama job, **only after drain** and only if registered, explicitly run `launchctl bootout "$domain/name.tkcs.ollama"`. Check that both labels are absent, all relevant processes including runners have exited, and both ports are closed. Do not use blanket kill commands.
2. From this checkout run the installer. Use a stable absolute Python without spaces outside the runtime release tree for the controller. Keep that interpreter installed.

```sh
"$py" -E -s -B deploy.py install --granite-dir "$runtime" --site "$site"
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

`--timeout` sets one startup budget, including registration and readiness (default 180 seconds, range 1–900). Allow separate time for preflight and outgoing release. After one kickstart the controller [checks ownership before and after probes](architecture.md#startup-observations-in-182f). A process can appear during inspection or open a socket before it is ready. Allow the command to finish. A discarded sample consumes the original budget and never causes another start. Failed inspection, competing activity, target exit or an identity or configuration mismatch can end the request early.

On startup failure, compare stderr with the status `error` and the terminal journal event. The reason names the failed predicate. `phase` separates registration, kickstart, acquisition and readiness. `observation=inconsistent` indicates conflicting samples, `unavailable` indicates missing evidence or readiness, and `unsafe` indicates a failed safety check. Compare each label, PID, owner and listener list with `recheck` when present. `unattributed` means a process or listener fell outside the sampled tree. The closing ownership check does not repeat HTTP, so its endpoint reads `unchecked`. Elapsed and remaining seconds cover only startup. No polling history is written.

After kickstart, an unknown TCP result on the target can consume the startup budget even before launchd reports its PID. Allow the command to finish. Acquisition advances to readiness only when both ownership checks agree on a running process. A timeout with `phase=acquisition` can therefore show a PID in one or both reads. Use the [temporary capture](acceptance.md#temporary-capture-for-one-transition) during planned hardware acceptance.

The private `current/transitions.jsonl` contains time, mode, event and sanitized failure text. It excludes requests and command output. Runtime logs can contain sensitive data from the existing applications. Keep them local, restrict access and include them in the site's log retention plan. Retain the controller directory at 0700, lock, state, audit and Granite log files at 0600. Use the installer-generated absolute Python entry point for SSH.

## Failure and interruption

- **Granite health unavailable.** A page can occupy the adapter's single HTTP thread. Check `active_mode`, `ownership_verified` and the listener before interpreting readiness. Wait and sample again. Do not use this signal as an instruction to switch, restart or declare drain. Verify full conversion completion with the owner before any stop.
- **Identity mismatch.** Keep traffic paused. Compare the configured and observed fields in `status --json`, the four fields in `model.json` and the actual Hub directory. The production adapter reports its configured identity. This does not certify the weights. If already running, follow the drain and standby procedure before correcting the deployment.
- **Registration refresh failed.** Check the GUI domain, label, plist path, permissions and disabled overrides. Inspect both runtimes before retrying. Never kickstart a stale job by hand.
- **Lock busy.** Wait for the invocation to finish and inspect status. Do not unlink the lock.
- **Connection lost.** Reconnect and inspect. launchd jobs persist across SSH disconnect. A lost CLI may leave a transition interrupted. With the writer gone, inspect PIDs, ownership, ports and logs. Review `"$ctl" mode standby --dry-run`. If safe, explicitly reconcile with `"$ctl" mode standby --recover`, adding `--drained` only after verified drain if an active runtime must stop. Recovery also supports either active selection. It cannot bypass other safeguards.
- **Stop failed or old PIDs remain.** Do not start anything. Wait and inspect the captured PIDs, their parents and listeners. An orphan or PID reuse can block progress. Resolve through the owning operator. Do not kill unrelated processes or clear the journal to force a switch.
- **Startup failed or timed out.** Keep submissions paused. The incoming job may still be warming up. Do not start the other runtime. Check status and logs. If readiness returns, follow [explicit reconciliation](#explicit-reconciliation). Otherwise drain and return to standby when safe. Correct the cause before retrying.
- **Unknown, inconsistent or unmanaged.** Pause both workflows. Check GUI login, local address, launchctl job paths, service overrides, `ps -axww -o pid=,ppid=,command=`, listeners and plist integrity locally. Resolve bypasses with their owners under maintenance. If the controller cannot verify ownership, it refuses even standby. Restore reviewed configuration or use owner-approved manual shutdown, then verify both sides independently.
- **Logout or reboot.** Re-establish the worker GUI login. Both labels can appear in launchctl as `not running`. Neither should have a PID or listener even if the journal still requests an active mode. Review any discrepancy and manually choose the desired mode.

### Explicit reconciliation

After a failed start, inspect `"$ctl" status --json`. A later healthy runtime can own the host while the recorded failure keeps overall `healthy=false`. Confirm idle transition state, requested, active and observed modes all matching the failed request, verified PID and listener, healthy controller and active runtime, and full release of the other runtime. For documents check both Granite match flags. Resolve any other errors first. During acceptance, record a failed row and stop the exercise before considering recovery.

1. Note the PID and run `"$ctl" mode coding --dry-run` or `"$ctl" mode documents --dry-run` for that same mode. Proceed only for exactly `record coding` or `record documents` respectively.
2. Run the same command once without `--dry-run`. Check `"$ctl" health` and status for overall success with the same PID. Verify the original failure remains in `current/transitions.jsonl` followed by new `started` and `success` events. This records the verified mode without a restart. Reserve `--recover` for interrupted transitions.

### Damaged Granite package

1. Inspect `"$ctl" status --json`. A missing lock, changed manifest or damaged asset can make `health` exit 1 while coding remains healthy. Check `controller_healthy`, `active_mode`, `active_runtime_healthy`, the individual runtime evidence and `granite_packages.manifest.validation`. If the only failure is the inactive Granite package, leave healthy coding running. Record the degradation and keep documents closed.
2. For an explicit coding start from standby, verify `mode_availability.coding.available`, run `"$ctl" mode coding --dry-run` and then `"$ctl" mode coding`. Confirm a successful coding request, healthy managed Ollama and inactive Granite before allowing coding work. Overall health stays negative until Granite is repaired.
3. If Granite owns the host, pause new work and verify the full conversion has drained even if readiness or identity is failing. Review `"$ctl" mode standby --dry-run` and explicitly run `"$ctl" mode standby --drained` for shutdown. Verify PID and listener release. For a deliberate handover directly to coding, use the corresponding coding dry run and `"$ctl" mode coding --drained` instead. Neither occurs automatically.
4. For repair, independently check the retained rollback target or a newly staged release **before stopping a service for maintenance**. Follow the [upgrade and rollback procedure](#upgrade-or-roll-back-granite). A damaged selected package need not pass preflight to replace it. The incoming candidate must pass, including the shared cache. If both releases need a damaged asset, keep documents unavailable until the approved asset is restored and checked. A previous-release pointer may refer to a damaged package after rollback. Never assume it is usable.
5. If the controller checks fail, follow the specific interruption, ownership or agent recovery instructions first. A pending activation requires the administrator's activation recovery procedure. Never edit a pin, delete a journal or bypass an ownership check to enable a mode.

## Upgrade or roll back Granite

Keep the controller installed. Use its matching checkout. No step selects a workload automatically.

1. Choose a new immutable release ID. Review the [manifest changes](manifest.md) and compatible adapter, scripts, inventory and cached snapshot. Prepare and independently approve the new bundle as above. Set `package`, `pin`, `py`, `releases` and `ctl` for this session. Use the candidate's matching base interpreter for staging. While the existing owner is still available, run

   ```sh
   next='granite-docling-v2-2b-r2'  # example only
   "$py" -E -s -B bundle.py verify "$package" "$pin"
   "$py" -E -s -B deploy.py stage "$package" "$pin"
   "$py" -E -s -B deploy.py check-granite --granite-dir "$releases/$next"
   "$ctl" status --json
   ```

   Verify the exact candidate appears in `granite_packages.staged`. For rollback use the release in `granite_packages.rollback` instead. Skip staging, run the same check on its retained directory, and compare the manifest hash to its approval record. **On failed validation do not stop the owner.**
2. Pause submissions, verify full drain, then run `"$ctl" mode standby --drained`. Inspect status, PID evidence and listeners. Reconcile any interrupted mode transition first. Boot out only verified dormant registrations as described under controller removal below. Both labels must be unloaded. Keep traffic paused.
3. For upgrade run `"$py" -E -s -B deploy.py activate "$next" --drained`. For explicit rollback run `"$py" -E -s -B deploy.py rollback --drained` instead. Each validates the candidate again and replaces only the Granite agent and selection record. The previously selected package is now the rollback target. Check `"$ctl" status --json`, plutil, selected manifest pin and rollback ID. Explicitly select documents for acceptance and check identity and reference pages. If unsuccessful, keep submissions paused and follow the same checked rollback procedure. No automatic fallback occurs.
4. If interrupted, inspect status and `current/transitions.jsonl`. When `activation_pending` is true, keep both jobs unloaded, verify drain and run `"$py" -E -s -B deploy.py recover-activation --drained`. It reconciles the plist to the last committed installation record. Inspect the selection again before deciding whether to retry or roll back. Unknown edits require private manual reconciliation. Never clear a pending marker by hand.
5. Keep approved build artifacts and the rollback package. To permanently delete a superseded or incomplete local release, verify retention approval, no installer children and the same drained, unloaded state. Run `"$py" -E -s -B deploy.py remove RELEASE --drained` with that exact ID. Selected and rollback packages are protected. Do not point the command at a filesystem path. The shared Hub cache and logs remain in place.

## Remove or replace the controller

1. Pause submissions, drain and select standby. Confirm full release. If a dormant label is still registered after login or failed startup, inspect its exact path and inactive state first. Boot out only the verified dormant job, e.g. `launchctl bootout "$domain/name.tkcs.ollama"` or `launchctl bootout "$domain/name.tkcs.granite"`. Both labels must be absent.
2. From the checkout run `"$py" -E -s -B deploy.py uninstall`. Repetition is safe. The original Ollama plist and mode are restored, the verified Granite plist moves out of LaunchAgents into a private `rollback-*/` archive alongside the retired controller directory, and existing runtime logs, cache and staged assets remain intact. Preserve audit history and remove retired files under the site's retention policy. The lock stays in place. If drift is detected, compare the live configuration and backup privately before any manual restoration.
3. Check `plutil -lint "$ollama"`. Check original login and restart behavior before restoring service. To explicitly restore previous Ollama service now, verify Granite is absent first, then `launchctl bootstrap "$domain" "$ollama"`. Check status with launchctl and the existing endpoint. Use `launchctl kickstart "$domain/name.tkcs.ollama"` only if dormant and a start is intended. For an upgrade, stay offline and install the new version before resuming work.

## KH18.2g controller replacement and hardware reacceptance

Use the approved offline window as `worker`. Keep both firewalls enabled. Stop on any unexpected result and retain private timing, PID, status and journal evidence.

1. Retain the old and new approved checkouts, base Python, original Ollama plist and mode, private site file outside `current`, selected release, bundle, independent pin and any previous selection. From the new checkout verify the bundle and run `"$py" -E -s -B deploy.py check-granite --granite-dir "$runtime"` against the installed site before stopping anything. Keep the staged release and cache in place.
2. Pause work, resolve any interruptions, confirm full drain and select `"$ctl" mode standby --drained`. Follow [controller removal](#remove-or-replace-the-controller) steps 1–2 from the old checkout. Verify both jobs unloaded, PIDs gone and ports closed. Preserve the printed rollback archive including `retired/transitions.jsonl`. Verify original Ollama bytes and mode. Keep the GUI session stable and leave Ollama unloaded.
3. From the new checkout repeat [installation](#install-in-the-approved-offline-window) steps 2–3 with the unchanged `--granite-dir "$runtime" --site "$site"`. Check both plists, backup, site, release pin, schema 1, version `18.2g` and healthy standby. The new installation starts a fresh journal and has no previous Granite selection. Never overwrite `current` or copy back retired state.
4. Follow [18.2g repeated startup acceptance](acceptance.md#182g-repeated-startup-acceptance). Stop on the first failure. Later reconciliation cannot count toward acceptance.
5. Complete the other applicable [acceptance checks](acceptance.md), including the separate drain refusal and same-mode PID checks, before reopening work. For controller rollback repeat steps 1–3 with checkout roles reversed, using the installed checkout for uninstall and the retained prior checkout for reinstall. Preserve both archives and recheck the prior version, standby and intended workload before resuming. `deploy.py rollback` changes the Granite selection only.

## Change the Hub cache on the same Mac

Use this offline procedure for an installed controller when the same approved portable release must be staged at the same path with a different `hub_cache`. Changing site.json in place would invalidate both the agent and local model metadata. Ordinary uninstall leaves approved releases in place, so use **retire-for-restage in place of uninstall** for this procedure. The command archives **all** local releases, including any previous selection and incomplete stages. It does not move weights or delete releases.

1. Record the selected release, its independent manifest approval, previous selection, site and status. Retain the approved bundles and pins for both selections. Confirm no installer children or other users of the release tree. Keep the checkout, base Python, site inputs, bundles, logs and both cache locations outside the controller and release trees. Reserve space for fresh venvs alongside the archive. Prepare a private `new_site` file with only `hub_cache` changed. Verify the retained bundle before stopping anything.

   ```sh
   "$ctl" status --json
   "$py" -E -s -B bundle.py verify "$package" "$pin"
   ```

2. Pause submissions, verify full workflow drain and keep the GUI session stable. Select standby and check that all recorded PIDs and sockets have been released.

   ```sh
   "$ctl" mode standby --drained
   "$ctl" status --json
   ```

   Reconcile interruptions first. Unload only verified dormant registrations as in [controller removal](#remove-or-replace-the-controller). Verify both labels absent and both runtime trees and listeners gone. Do not log out or bootstrap the restored original Ollama agent during maintenance.

3. Retire under the controller lock. Supply the currently selected portable bundle and its independent pin.

   ```sh
   "$py" -E -s -B deploy.py retire-for-restage "$package" "$pin" --drained
   ```

   Inspect the printed private rollback directory. Preserve `releases/` as evidence only, the retired manifest and site, original plist, Granite agent, journal and previous selection. Verify the original Ollama bytes and mode are restored. Confirm the permanent release root is absent. If the operation is interrupted, keep both jobs unloaded. If the release tree is still in place and the installation unchanged, recheck all gates before explicitly retrying. If already archived, verify its location and pins, then finish any outstanding controller removal with the ordinary uninstall command. Retain both archives if separate. Stop for manual review on any inconsistent state.

4. Arrange the verified snapshot and blobs at the new cache location under the worker home. Use a site-approved offline relocation or an existing validated cache. Keep a way to restore the prior cache. Stage from the same package and pin with a fresh venv. Set `release` to the recorded selection.

   ```sh
   runtime="$releases/$release"
   "$py" -E -s -B deploy.py stage "$package" "$pin" --site "$new_site"
   "$py" -E -s -B deploy.py check-granite --granite-dir "$runtime" --site "$new_site"
   "$py" -E -s -B deploy.py install --granite-dir "$runtime" --site "$new_site"
   "$ctl" status --json
   "$ctl" mode standby
   "$ctl" health
   ```

5. Compare the selected manifest hash to the old pin, check the regenerated model.json path and repeat hardware acceptance before reopening work. The previous pointer remains in the archive. Stage the prior approved bundle separately from retained media for explicit activation if needed. Never run or transplant an archived venv. To reverse the relocation after installation, repeat the same checked retirement and fresh staging with the original site and restored cache. On failed staging follow the [incomplete stage procedure](#stage-offline-before-stopping-anything). If staging succeeded but install was interrupted, first finish that same installation offline. Never overwrite an approved directory.

## Endpoint maintenance and replacement Mac

For an endpoint change, review both old and new addresses, ports, clients and network access. Preserve the prior site file and exact original plist. With the old address still local, drain, reach verified standby, unload both jobs and uninstall as above. Keep the GUI session stable to avoid original login triggers. Independently verify the old and new sockets are free. Only for an explicitly approved Ollama migration, have its owner change just OLLAMA_HOST in the restored plist and review the diff before installation. Repeat check and install with the new site and existing staged directory when the cache is unchanged. Verify status, actual bindings and acceptance before reopening traffic. To undo, repeat offline removal, restore the saved original plist and prior site and reinstall. Loss of the old address requires private manual reconciliation of processes, registrations and sockets before proceeding.

For disk loss, recreate worker, GUI login, trusted base Python, approved original Ollama installation, model storage and logs with both jobs unloaded. Restore the separately retained snapshot and blobs under the new home. Obtain the approved checkout and bundle, verify against the independent pin, create a fresh site file and repeat staging, installation and acceptance. Rebuild from retained wheels if necessary and independently approve any changed bytes. Never copy a venv, old state journal or local metadata to a new host. Restage retained rollback candidates and verify their pins before explicit activation. A new installation has no previous selection until an activation commits.

## Future OliveTin / SSH contract

Use a dedicated restricted key from the approved management host to the worker account, pinned host key, batch mode, no TTY, forwarding, user RC or shell access. A forced-command dispatcher must compare the **entire** `SSH_ORIGINAL_COMMAND` to literal allowed strings, then exec the installed absolute path with a fixed argv array. Reject everything else. Never run user text via a shell, eval or interpolated script. Keep deployment operations, including inventory, bundle, staging, activation, rollback, recovery, retirement, removal and `check-granite`, local to the administrator. Do not expose recovery, logs, arbitrary options or credentials.

- Show overall deployment health, controller safety, active runtime readiness and selected package validation separately using [status JSON v1](architecture.md#status-json-v1). Keep the deployment warning visible when coding is healthy and documents is unavailable. Use per-mode availability only to guide manual actions. Disable routine actions on unknown schema, missing evidence, stale status or controller failure. Refresh and dry-run before changing modes. Endpoint availability and the drain requirement never confirm drain.
- Read-only allowlist includes `status --json` and `health`. Allow a separate literal `mode <selection> --dry-run` for each of the three known selections.
- Give administrators separate confirmed actions for each literal mode. Offer a start without acknowledgement from standby. Offer the corresponding `--drained` variant only after an explicit human confirmation on that invocation. Do not automatically retry, switch on failures or infer drain from telemetry.
- Exit 0 means the command completed. For status, evaluate the JSON health flag even on exit 0. Exit 1 indicates refusal, failure or negative health. Exit 2 indicates invalid arguments. Capture stderr separately. Allow time for observation, offline preflight (including up to 30 seconds for activation and imports), 60-second shutdown and the selected startup budget. On transport errors reconnect and query status first.

No SSH policy, firewall, Bifrost, OliveTin or upstream service changes are installed here.
