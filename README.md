# tkcs-inferencectl

Manual control of the shared Mac Studio `tkcs-llm-1` (192.168.121.102). A one-shot Python CLI manages `name.tkcs.ollama.plist` and `name.tkcs.granite.plist` in the `worker` account’s `~/Library/LaunchAgents/`. Both jobs can register at login and stay dormant until explicitly selected. There is no controller service, scheduler, model download or automatic failover.

| Requested mode | Ollama · 11434 | Granite-Docling · 8095 |
| --- | --- | --- |
| `coding` | serving | stopped |
| `documents` | stopped | serving |
| `standby` | stopped | stopped |

**Deployment is a separate maintenance operation.** Follow the [KH16 staging and preflight procedure](docs/runbook.md#permanent-kh16-layout) before stopping Ollama. Granite uses a fresh, release-specific virtual environment under the worker's TKCS directory and the existing Hub cache. The [KH16 manifest input](manifests/kh16-r3.json) needs the owner's read-only Python inventory and reviewed wheels before a complete installation can be built. Only the separate bundle preparation command acquires dependencies. Leave R4/R4a undisturbed. No access to either TKCS host is needed to run the automated tests.

- [Installation, operations, recovery, rollback and restricted SSH contract](docs/runbook.md)
- [Manifest schema, lock and trust model](docs/manifest.md)
- [Administrator upgrade and rollback](docs/runbook.md#upgrade-or-roll-back-granite)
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

The controller uses Python 3.9+ and the standard library. Offline build tests also need base CPython with pip 22.3+ and venv. Run from the checkout on Linux or macOS.

```sh
python3 -m unittest -v
./tkcs-inferencectl --help
```

GitHub Actions runs the suite on Ubuntu and macOS and lints the plist on macOS. Tests use temporary deployment trees, real virtual environment activation and file locks, local package and model fixtures, and simulated launchd and network responses. Hardware acceptance on the Mac Studio remains separate.
