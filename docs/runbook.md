# Mac Studio runbook

## Before migration

**Do not interrupt R4/R4a.** This is a future maintenance procedure for the administrator on `tkcs-llm-1`, not a command sequence to run during an experiment. Use the existing `worker` account throughout, without sudo. Keep diagnostic output private.

1. Confirm with the experiment owner that R4/R4a has completed and obtain a maintenance window. Identify the owners of upstream submissions on `tkcs-linux-1` (192.168.121.101). Agree how to pause OpenCode/TLD and Knowledge Hub work and how to verify whole-job completion. Preserve the current launch and rollback procedures.
2. Check the Mac has a stable, absolute Python 3.9+ interpreter path without spaces and native `launchctl`, `ps`, `lsof`, `curl`, `tail` and `sysctl`. A worker graphical login is required for `gui/<uid>`. Keep that session logged in. Use SSH without a TTY for the steps below. Confirm the local address is 192.168.121.102.
3. Review the existing plist **locally**, including settings that might be sensitive. Expect label `name.tkcs.ollama`, `/opt/homebrew/bin/ollama serve`, existing binding, model storage, persistent residency settings and absolute stdout/stderr paths. Check the log parent directories are worker-owned and not group/world writable. The supplied Ollama configuration uses `~/Library/Logs/tkcs-code/ollama.out.log` and `ollama.err.log`. Granite uses the same directories with `granite.out.log` and `granite.err.log`. Check the proposed log names and `~/Library/LaunchAgents/name.tkcs.granite.plist` are free before first install. The installer refuses to overwrite an existing Granite agent. Check startup overrides and other jobs (including Homebrew services, login items, other users and manual launchers). Resolve conflicting startup paths separately. Do not start a second Ollama.
4. Review `~/kh16-r3/mac/start-model.sh`, `serve_granite.py`, their environment, relative files, log policy and actual TKCS software directory conventions. Keep the experiment intact. Choose a reviewed permanent worker-owned directory. Stage identical launcher, adapter and required assets there, preserving executable flags. Reuse the verified MLX-VLM 0.8.6 environment using its stable absolute interpreter path. Do not relocate a virtualenv blindly. If there are hard-coded experimental paths, login-shell dependencies, downloads, detached processes or missing assets, resolve the packaging separately before proceeding.
5. Confirm the executable launcher has an absolute shebang, runs the adapter in the foreground without shell profiles, and preserves **all** model, precision, generation and image-processing settings. Confirm local-only inference at 192.168.121.102:8095 and the [health response contract](architecture.md#readiness). The launcher must use `ibm-granite/granite-docling-v2-2b` revision `1188de9c73d1944d15bbd03ea8691fffe9d1ac09`, respect the offline environment and have no cloud fallback. Check these against the actual scripts and baseline recognition fixtures. The deployment script cannot infer these facts from filenames.
6. Locate the **existing** Hugging Face hub cache, often `$HOME/.cache/huggingface/hub`. Verify the complete, readable `models--ibm-granite--granite-docling-v2-2b/snapshots/<revision>/` tree, including symlink targets and all required shards. Installation checks for config and safetensors markers only. The agent sets `HF_HUB_CACHE`, `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1`. No copy of the model or network fetch is needed. If the actual layout differs, stop and review the integration.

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

## Install in the approved offline window

1. Pause new submissions. Verify the entire outgoing workflow has finished with the operator. Record the previous active state, log paths and settings. Stop any experimental process through its existing owner-approved procedure only after experiment completion. For the verified existing Ollama job, **only after drain** and only if registered, explicitly run `launchctl bootout "$domain/name.tkcs.ollama"`. Check that both labels are absent, all relevant processes including runners have exited, and both ports are closed. Do not use blanket kill commands.
2. From this checkout run the installer, replacing the example paths with the reviewed locations. Use the same stable interpreter for subsequent installations. The new controller directory under Application Support is a proposed location for this component. It does not impose a Granite deployment location.

```sh
python3 deploy.py install \
  --granite-dir "$HOME/Library/Application Support/TKCS/granite" \
  --hub-cache "$HOME/.cache/huggingface/hub"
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
| Verify current selection | `"$ctl" health` |
| Plan a switch | `"$ctl" mode documents --dry-run` |
| Start from standby | `"$ctl" mode coding` or `"$ctl" mode documents` |
| Switch after verified coding drain | `"$ctl" mode documents --drained --timeout 300` |
| Switch after verified document drain | `"$ctl" mode coding --drained` |
| Release the host after drain | `"$ctl" mode standby --drained` |
| Read last 100 lines per stream | `"$ctl" logs ollama` or `"$ctl" logs granite` |

For each disruptive action, prevent new submissions, verify with the operator that all agent steps, tool calls, page requests and pending retries have completed, and only then acknowledge with `--drained`. A quiet socket, unloaded model or gap between pages is insufficient. Verify `health` and status before reopening the selected workload. Never automatically set this flag or schedule mode changes.

Re-selecting a healthy mode keeps its PID. To deliberately restart it, drain, select standby, verify release, then select the desired mode. Selecting an unhealthy managed runtime again with `--drained` attempts a stop followed by a fresh start.

The private `current/transitions.jsonl` contains time, mode, event and sanitized failure text. It excludes requests and command output. Runtime logs can contain sensitive data from the existing applications. Keep them local, restrict access and include them in the site's log retention plan. Retain the controller directory at 0700, lock, state, audit and Granite log files at 0600. Use the installer-generated absolute Python entry point for SSH.

## Failure and interruption

- **Lock busy.** Wait for the invocation to finish and inspect status. Do not unlink the lock.
- **Connection lost.** Reconnect and inspect. launchd jobs persist across SSH disconnect. A lost CLI may leave a transition interrupted. With the writer gone, inspect PIDs, ownership, ports and logs. Review `"$ctl" mode standby --dry-run`. If safe, explicitly reconcile with `"$ctl" mode standby --recover`, adding `--drained` only after verified drain if an active runtime must stop. Recovery also supports either active selection. It cannot bypass other safeguards.
- **Stop failed or old PIDs remain.** Do not start anything. Wait and inspect the captured PIDs, their parents and listeners. An orphan or PID reuse can block progress. Resolve through the owning operator. Do not kill unrelated processes or clear the journal to force a switch.
- **Startup failed or timed out.** The incoming job may still be warming up. Do not start the other runtime. Check status and logs. If it becomes healthy, explicitly reselect the same mode to record success. Otherwise drain and return to standby when safe. Correct the cause before retrying.
- **Unknown, inconsistent or unmanaged.** Pause both workflows. Check GUI login, local address, launchctl job paths, service overrides, `ps -axww -o pid=,ppid=,command=`, listeners and plist integrity locally. Resolve bypasses with their owners under maintenance. If the controller cannot verify ownership, it refuses even standby. Restore reviewed configuration or use owner-approved manual shutdown, then verify both sides independently.
- **Logout or reboot.** Re-establish the worker GUI login. Both labels can appear in launchctl as `not running`. Neither should have a PID or listener even if the journal still requests an active mode. Review any discrepancy and manually choose the desired mode.

## Roll back or upgrade

1. Pause submissions, drain and select standby. Confirm full release. If a dormant label is still registered after login or failed startup, inspect its exact path and inactive state first. Boot out only the verified dormant job, e.g. `launchctl bootout "$domain/name.tkcs.ollama"` or `launchctl bootout "$domain/name.tkcs.granite"`. Both labels must be absent.
2. From the checkout run `python3 deploy.py uninstall`. Repetition is safe. The original Ollama plist and mode are restored, the verified Granite plist moves out of LaunchAgents into a private `rollback-*/` archive alongside the retired controller directory, and existing runtime logs, experiment, cache and staged assets remain intact. Preserve audit history and remove retired files under the site's retention policy. The lock stays in place. If drift is detected, compare the live configuration and backup privately before any manual restoration.
3. Check `plutil -lint "$ollama"`. The supplied original has both launchd flags enabled, so expect Ollama to start on the next login. To explicitly restore previous Ollama service now, verify Granite is absent first, then `launchctl bootstrap "$domain" "$ollama"`. Check status with launchctl and the existing endpoint. Use `launchctl kickstart "$domain/name.tkcs.ollama"` only if dormant and a start is intended. To return to the experiment instead, keep Ollama stopped and account for its original login behavior. For an upgrade, stay offline and install the new version before resuming work.

## Future OliveTin / SSH contract

Use a dedicated restricted key from `192.168.121.101` to `worker@192.168.121.102`, pinned host key, batch mode, no TTY, forwarding, user RC or shell access. A forced-command dispatcher must compare the **entire** `SSH_ORIGINAL_COMMAND` to literal allowed strings, then exec the installed absolute path with a fixed argv array. Reject everything else. Never run user text via a shell, eval or interpolated script. Do not expose deployment, recovery, logs, arbitrary options or credentials.

- Read-only allowlist includes `status --json` and `health`. Allow a separate literal `mode <selection> --dry-run` for each of the three known selections.
- Give administrators separate confirmed actions for each literal mode. Offer a start without acknowledgement from standby. Offer the corresponding `--drained` variant only after an explicit human confirmation on that invocation. Do not automatically retry, switch on failures or infer drain from telemetry.
- Exit 0 means the command completed. For status, evaluate the JSON health flag even on exit 0. Exit 1 indicates refusal, failure or negative health. Exit 2 indicates invalid arguments. Capture stderr separately. Allow enough time for preflight, 60-second shutdown and the selected startup budget. On transport errors reconnect and query status first.

No SSH policy, firewall, Bifrost, OliveTin or upstream service changes are installed here.
