# Hardware acceptance · tkcs-llm-1

**Pending on the Mac Studio.** Record operator, macOS version, controller revision, date and results for each item. Use an approved test window after R4/R4a completion. Keep work paused between test requests, explicitly drain before every disruptive step and use non-sensitive local fixtures. Stop on any unexpected runtime activity. Follow the [runbook](runbook.md) for all operations and recovery.

## Baseline and deployment

- [ ] Verify worker login, GUI domain and SSH access without TTY. Inspect the live launchers, cache, health contract, background jobs and log directories. Confirm the permanent Granite location with the site administrator.
- [ ] Record existing settings and approved reference results for each runtime separately. Confirm Ollama executable, binding, storage, environment, logging, `qwen4:coder64k` residency and typical reported size (about 35 GB). Confirm Granite MLX-VLM 0.8.6, model ID, pinned revision, launch arguments and recognition fixtures.
- [ ] Install offline. Check both plists in `~/Library/LaunchAgents/` with `plutil`. Confirm that `granite.out.log` and `granite.err.log` sit alongside the original Ollama logs in `~/Library/Logs/tkcs-code/`. Compare the backup to the original and the effective Ollama dictionaries excluding only `RunAtLoad` and `KeepAlive`. Check file permissions, stable Python path, offline cache reuse, no downloads and no new runtime. Repeat installation and verify no changes.
- [ ] Verify that launchctl output, process names, ancestry and listening PIDs agree with the controller on this macOS release. Establish standby. Confirm JSON works with both services down and compare memory pressure and swap with native readings.

## Exercise from tkcs-linux-1 over SSH

- [ ] Start coding. Verify only 11434 is serving, `/api/ps` works, and an approved OpenCode request succeeds through the existing access path. Check residency after the request and compare the prior configuration and logs. Repeat coding selection and verify PID stability.
- [ ] Disconnect SSH after start and reconnect. Verify the same PID and persistent logs. Verify a dry run and a switch without acknowledgement leave the PID and journaled request unchanged. Exercise lock contention during a planned transition and confirm a competing invocation cannot start a second job.
- [ ] Drain coding and select documents. Verify the old PID and all Ollama runner PIDs exit, 11434 closes and model allocations are released. Use independent process/listener samples and Activity Monitor or native memory tools to check for overlap and GPU/unified memory release. Allow for file caching and lagging swap figures.
- [ ] Verify only 8095 is serving, `/healthz` is healthy and a Knowledge Hub test through the existing `/v1/chat/completions` path succeeds. Compare recognition results against the experimental baseline with the same fixtures, precision, image handling and generation settings. Confirm identity and revision independently of controller metadata. Disconnect SSH and recheck Granite PID and persistent logs.
- [ ] Drain documents and switch back to coding. Verify all Granite descendants exit, 8095 closes, MLX allocations are released and OpenCode connectivity returns. Confirm the controller performs no automatic model requests.
- [ ] Test each active mode to standby and back independently. Verify intentional shutdown persists beyond normal launchd restart intervals, no automatic fallback occurs and both service logs remain available. Verify deliberate restart through standby gives a fresh PID.
- [ ] With the worker desktop locked and logged in, complete a manual switch entirely over noninteractive SSH. In a separate approved logout/reboot test verify domain loss prevents changes, both registered jobs stay dormant on login without a PID or listener and stale requested mode never masks stopped services. Reconcile manually.
- [ ] Check the private transition log for metadata only. Record any unsupported diagnostics or health payload differences without copying prompts, document data, credentials or application logs into the report.

## Rollback rehearsal

- [ ] From verified offline state uninstall twice. Confirm exact original Ollama plist bytes and POSIX mode, retired Granite agent, intact experiment, model cache and retained logs. Re-establish the intended service using the runbook. Verify the selected client path and reopen only the appropriate workload.
