
## Session-history migration to air, 2026-11-30

Moved pansa's live agent histories to air, where development resumes.

| DB | pansa | air after | messages / sessions |
|---|---|---|---|
| `~/.hermes/state.db` | 385 M → snapshot **399 M** | 399 M | **36,307 messages, 465 sessions** |
| `~/.local/share/opencode/opencode.db` | 737 M → snapshot **742 M** | 742 M | **517 sessions** |

**Method, and why it was not `cp`:** both DBs were **live** (written within
minutes, with `-wal` and `-shm` present). Copying a live SQLite file yields a torn
read. Each was snapshotted with `VACUUM INTO`, which folds the WAL in and produces a
consistent single file; `pragma integrity_check` returns `ok` on both, and the
table counts match the sources (30 and 46).

**Air's own histories were preserved, not overwritten:**
`~/history-backup-20261130/{opencode.db,state.db}.air-original` (326 M total). Air
had 25,874 messages of its own; that DB is still on disk.

**Both services were stopped before the swap** — `hermes-gateway.service` and the
`opencode serve` process. Replacing a SQLite file under a running process is how
you get a corrupt DB and a service that crash-loops. Both were restarted
afterwards: hermes-gateway `active (running)`, opencode listening on
`127.0.0.1:49374`.

**Space:** air was at 95 % before the copy and is unchanged after, because the
originals are counted twice in `~` only via the backup dir; 5.7 G free remains.
