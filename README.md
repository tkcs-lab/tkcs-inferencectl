# tkcs-inferencectl

Manual control of the shared Mac Studio `tkcs-llm-1` (192.168.121.102). A one-shot Python CLI manages `name.tkcs.ollama.plist` and `name.tkcs.granite.plist` in the `worker` account’s `~/Library/LaunchAgents/`. Both jobs can register at login and stay dormant until explicitly selected. There is no controller service, scheduler, model download or automatic failover.

| Requested mode | Ollama · 11434 | Granite-Docling · 8095 |
| --- | --- | --- |
| `coding` | serving | stopped |
| `documents` | stopped | serving |
| `standby` | stopped | stopped |

**Deployment is a separate maintenance operation.** This repository originally contained only a README and license. The live Ollama plist, experimental Granite scripts, cache and directory conventions must be checked on the Mac before deployment. Leave R4/R4a undisturbed. No access to either TKCS host is needed to run the automated tests.

- [Installation, operations, recovery, rollback and restricted SSH contract](docs/runbook.md)
- [Design, safety boundaries and JSON v1](docs/architecture.md)
- [Mac Studio acceptance checklist](docs/acceptance.md)

## Daily use

After installation, run as `worker` with its GUI launchd domain available. Use the installed absolute path for SSH.

```sh
ctl="$HOME/Library/Application Support/TKCS/inferencectl/current/tkcs-inferencectl"
"$ctl" status --json
"$ctl" mode documents --dry-run
```

**Before stopping a runtime, pause new work and verify completion of the whole outgoing workflow with its owner.** Only then use `--drained`. The flag is an administrator assertion. Endpoint inactivity cannot establish that an OpenCode task or multi-page conversion has finished.

## Development

Python 3.9+ and the standard library. Run from the checkout on Linux or macOS.

```sh
python3 -m unittest -v
./tkcs-inferencectl --help
```

Tests simulate launchd, native command output and local networking. They use temporary deployment trees, real file locks and a separate competing process. They do not operate production services or demonstrate hardware readiness.
