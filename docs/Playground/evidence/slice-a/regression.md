# Slice A regression run

**Run:** 2026-12-06 on the Windows host, commands from the repository root.

| Suite | Result |
|---|---|
| Workshop 2 `pytest` | 133 passed, 9 skipped (CLM client, numpy: same as baseline) |
| Workshop 2 `ruff` | clean |
| `workshops/080-persona-portal/tests` | 57 passed |
| `ux-workspace/tests` | 33 passed |
| `ux-workspace/studio/tests` | 87 passed |
| `ux-workspace/studio` `ruff` | clean |
| `ux-workspace/hub/hub_sidecar.py --check` | 9/9 manifests ok |
| WebUI `test_rehearsal_lock.py`, `test_extension_sidecar_proxy.py`, `test_rejected_write_connection_close.py` | 753 passed |

Known pre-existing failures not caused by this change: 34 tests in WebUI
`test_issue8113_agent_readiness.py` and `test_8529_direct_launch_managed_relaunch.py` fail on this
Windows host with the changes reverted as well. Six pre-existing ruff findings in
`workshops/080-persona-portal` (on unchanged lines) were left alone.
