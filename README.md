# tkcs-inferencectl

Manual control of a shared Mac Studio. A one-shot Python CLI manages `name.tkcs.ollama.plist` and `name.tkcs.granite.plist` in the `worker` account’s `~/Library/LaunchAgents/`. Both jobs can register at login and stay dormant until explicitly selected. There is no controller service, scheduler, model download or automatic failover.

| Requested mode | Ollama | Granite-Docling |
| --- | --- | --- |
| `coding` | serving | stopped |
| `documents` | stopped | serving |
| `standby` | stopped | stopped |

**Production build blocked.** The [initial release](manifests/granite-docling-v2-2b-r1.json) needs the approved adapter and full dependency inventory. See the [release gate](docs/manifest.md#initial-release-gate). The launcher is in [runtime/](runtime/). Synthetic test fixtures cannot approve recognition behavior.

[Set site endpoints and cache](docs/runbook.md#site-configuration) before offline staging. Each runtime binds an explicit local IPv4 address and distinct port. A fresh venv lives under `~/Library/Application Support/TKCS/granite/releases/<release>/`. Existing verified Hub assets stay in place.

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
