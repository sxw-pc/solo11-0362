# PVC filesystem expansion ledger

A synthetic control plane for an already-bound PVC. Storage operators can track device growth separately from each mount's usable filesystem, then activate a workload route from current node observations. The simulator performs no disk or mount operations. Capacity units are integer MiB. A registered baseline represents an existing binding.

```sh
python -B -m fsgrow --db demo.sqlite demo
python -B -m fsgrow --db demo.sqlite snapshot readiness_checks
python -B -m fsgrow --db demo.sqlite audit
python -B -m unittest discover -s tests -t . -v
```

Python 3.11+ and SQLite are sufficient. The demo creates a new ledger with a controller timeout and partial receipt, an independent node retry, and a replaced mount that invalidates and then restores a serving route. The CLI outputs one JSON result. `audit` runs the original commands against a new in-memory database and compares all materialized projections and the two original evidence logs. `snapshot` and `audit` use a read-only database connection. Audit detects independent mismatches in the supplied database. The independent records do not authenticate a coordinated rewrite of the whole file.

## Command protocol

Use `python -B -m fsgrow --db state.sqlite command REQUEST KIND --json PAYLOAD`. `--file FILE` supplies the same JSON via a file. Request IDs are global. An exact repeat reads the previously committed result. A mismatched repeat is rejected. For a corrected request use a new request ID. Synthetic driver, agent and steward identifiers are operator-supplied role labels.

### Controller

| Command | Required payload | Effect |
| --- | --- | --- |
| `volume-register` | `pvc`, `device`, `profile`, `size`, `quantum`, `limit`, `driver` | Records existing device geometry and driver |
| `grow-request` | `pvc`, `request`, `target` | Opens a monotonic target or supersedes a settled pending target |
| `device-start` | `request`, `attempt`, `driver` | Sends against the current device generation; retry takes `previous` |
| `device-fail` | `attempt`, `driver`, `reason` | Records definitive failure (`busy`, `rejected`) or unsettled `timeout` |
| `device-record` | `attempt`, `driver`, `device`, `receipt`, `observed` | Settles with unchanged, partial, or sufficient physical capacity |

The requested limit and observed device capacity must align to the device quantum. Observations never shrink the device and may report expansion above the target within the declared limit. A generation advances only on actual physical growth. A timeout blocks retry and target replacement until authoritative evidence reconciles the last attempt. A partial observation advances geometry and allows an explicitly linked retry.

### Node agent

| Command | Required payload | Effect |
| --- | --- | --- |
| `node-register` | `node`, `zone`, `agent`, `capability` | Records an `online` or `offline` agent capability |
| `mount-attach` | `pvc`, `node`, `agent`, `mode` | Starts a new mount session without an effective size |
| `mount-detach` | `pvc`, `node`, `agent`, `session` | Closes the mount and abandons outstanding operations |
| `mount-mode` | Mount address, `mode` | Switches between `live` and `quiesced` while operations are settled |
| `filesystem-baseline` | Mount address, `receipt`, `observed`, `generation` | Observes the initial effective size in the current session |
| `filesystem-start` | Mount address, `attempt`, `target` | Sends against a device generation; subsequent sends require `previous` |
| `filesystem-fail` | `attempt`, `agent`, `reason` | Records `timeout`, `busy` or `unsupported` |
| `filesystem-observe` | `attempt`, `agent`, `receipt`, `observed`, `generation`, `evidence` | Applies a `completion` or fresh `probe` to a known attempt |

The mount address consists of `pvc`, `node`, `agent` and `session`. Online growth while live requires both the volume and the node to support it. Otherwise quiesce the mount before dispatch. Observed effective size can advance independently for each node and cannot exceed current device capacity. A later device generation fences an earlier completion. A fresh probe at the new generation can reconcile the old attempt only in the same live attachment epoch. Detach abandons unsettled attempts. Attach begins with fresh evidence. Old receipts remain available for local inspection.

### Workload routing

`workload-register` links `workload`, `pvc` and `steward`. `plan-authorize` takes `workload`, `steward`, `plan`, `base`, `minimum`, `placement`, `cardinality` and a priority-ordered `nodes` array. Supply `anchor` for `resident`, which selects the required pair or set inside that zone. `spread` selects across distinct zones. Authorization rejects plans whose declared topology cannot supply the requested cardinality.

`route-assess` takes `workload`, `plan`, `check`. Its candidates contain a session, observed effective size, last receipt and reason. `route-activate` takes `workload`, `steward` and `check`. It verifies the same selected evidence is still current before changing which nodes serve the workload. Plan replacement fences old checks. The last activated route keeps its original contract until a replacement activates. `route-inspect` takes `workload` and reports current violations of the activated route. A restarted attachment needs a new route check even if the effective size is the same.

### Maintenance windows

Filesystem growth on a `maintenance` profile volume needs the mount quiesced, so the volume must first stop receiving traffic. `window-open` takes `workload`, `steward`, `window` and a `targets` object mapping each maintenance node to its post-growth effective size in MiB. One workload has at most one open window. The window inherits the node scope, placement, cardinality and minimum of the plan behind the currently activated route. In a single atomic operation it evaluates a replacement route with the maintenance nodes excluded (their candidates report `maintenance_window`), activates that takeover route, and registers the window. If no replacement set satisfies the contract, the command is rejected with `takeover_unavailable`: no window is registered and the existing route keeps serving.

While a window is open, `route-assess` and `route-activate` never select its nodes; a readiness check that selected one before the window opened is rejected with `check_includes_maintenance_node`. Takeover selection stays deterministic: the same spread/resident contract applied in plan priority order, skipping excluded nodes, so any replay rebuilds the same route. `window-close` takes `workload`, `steward` and `window`. It succeeds only when every target node is live in its *current* mount session and that session's observed effective size reaches its declared target; detached mounts, quiesced mounts and receipts left by earlier sessions do not count (`window_node_not_recovered` reports the shortfall). Closing re-allows the nodes in fresh evaluations but never changes the active route: the takeover route serves until the next explicit `route-activate`.
