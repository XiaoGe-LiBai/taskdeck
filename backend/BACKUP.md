# TaskDeck v2 — Data Directory, Backup & Restore Guide

## 1. Host Bind-Mount Permissions (`appuser` UID/GID `10001:10001`)

The `taskdeck-v2` container runs as non-root user `appuser` (`UID=10001`, `GID=10001`).

- If you use the default named Docker volume (`taskdeck_v2_data:/app/data` in `docker-compose.v2.yml`), Docker initializes `/app/data` with `10001:10001` ownership automatically.
- If you switch to a host bind mount (`./data:/app/data`), create the directory and assign ownership **before** starting the container:

```bash
mkdir -p ./data
chown -R 10001:10001 ./data
```

Do **not** use `chmod 777`:
- SQLite runs in **WAL mode** (`journal_mode=WAL`), which creates and removes `taskdeck.db-wal` and `taskdeck.db-shm` sidecar files inside `/app/data`. `appuser` (`10001:10001`) must own and be able to write to both the `/app/data` directory and any pre-existing database files.
- When `TASKDECK_SECRET_KEY` is unset, TaskDeck creates `/app/data/.runtime_secret` with mode `0600` (`appuser`-only read/write).
- On startup, `/usr/local/bin/docker-entrypoint.sh` checks `[ -w "$DATA_DIR" ]` and exits immediately with an actionable error if `/app/data` is not writable.

---

## 2. Mandatory Paired Backup (`taskdeck.db` + `.runtime_secret`)

> **CRITICAL**: Always back up and restore `taskdeck.db` **together with** `.runtime_secret` (or your explicit `TASKDECK_SECRET_KEY`) as an indivisible pair.

In `backend/app/core/crypto.py`, TaskDeck derives two separate HKDF-SHA256 subkeys from the master secret (`TASKDECK_SECRET_KEY` if set, otherwise `/app/data/.runtime_secret`):

1. `taskdeck-endpoint-fernet-v1`: Fernet key used to encrypt/decrypt upstream QingLong and YYB credentials in `service_endpoints`.
2. `taskdeck-card-hmac-v1`: HMAC-SHA256 key used to compute `cards.code_hash` for card redemption verification.

The same master secret also signs active JWT sessions. If `taskdeck.db` is restored without its matching `.runtime_secret` (or `TASKDECK_SECRET_KEY`):
- Upstream endpoint credential decryption fails (`InvalidToken`), marking endpoints `DEGRADED` with `[KEY_MISMATCH]` until credentials are re-entered in `/admin/endpoints`.
- Existing unused cards in `cards` fail HMAC lookup (`code_hash` mismatch) and cannot be redeemed.
- Existing user sessions are invalidated.

---

## 3. Online Hot Backup (`sqlite3 .backup`)

> **WARNING**: Never back up a running SQLite WAL database with raw `cp taskdeck.db ...`. A raw file copy misses uncommitted frames in `taskdeck.db-wal` and can capture a torn, corrupted snapshot.

Always use SQLite's online backup API (`sqlite3 .backup` or Python `sqlite3.Connection.backup()`), which acquires consistent snapshots safely while the app is live.

### Option A: Container-Side Backup (Works with Named Volumes or Bind Mounts)

```bash
TS=$(date -u +%Y%m%dT%H%M%SZ)
BACKUP_DIR="./backups/${TS}"
mkdir -p "${BACKUP_DIR}"

# 1. Create a consistent hot snapshot inside the running container
docker compose -f docker-compose.v2.yml exec -T taskdeck-v2 \
  sqlite3 /app/data/taskdeck.db ".backup '/tmp/taskdeck.db.bak'"

# 2. Copy the snapshot and paired .runtime_secret out of the container
docker compose -f docker-compose.v2.yml cp taskdeck-v2:/tmp/taskdeck.db.bak "${BACKUP_DIR}/taskdeck.db"
docker compose -f docker-compose.v2.yml cp taskdeck-v2:/app/data/.runtime_secret "${BACKUP_DIR}/.runtime_secret"

# 3. Clean up the temporary snapshot inside the container
docker compose -f docker-compose.v2.yml exec -T taskdeck-v2 rm -f /tmp/taskdeck.db.bak

# 4. Lock down permissions on the backed-up secret (if using TASKDECK_SECRET_KEY env var instead, back up your .env securely too)
chmod 600 "${BACKUP_DIR}/.runtime_secret"
```

*(Note: If you explicitly configure `TASKDECK_SECRET_KEY` in `.env`, `/app/data/.runtime_secret` may not exist; in that case ensure your `.env` / `TASKDECK_SECRET_KEY` value is backed up alongside `taskdeck.db`.)*

### Option B: Host-Side Backup (Bind Mount `./data:/app/data`)

Using the host `sqlite3` CLI:

```bash
TS=$(date -u +%Y%m%dT%H%M%SZ)
BACKUP_DIR="./backups/${TS}"
mkdir -p "${BACKUP_DIR}"

sqlite3 ./data/taskdeck.db ".backup '${BACKUP_DIR}/taskdeck.db'"
cp -p ./data/.runtime_secret "${BACKUP_DIR}/.runtime_secret"
chmod 600 "${BACKUP_DIR}/.runtime_secret"
```

Python fallback (if `sqlite3` CLI is not installed on the host):

```bash
python3 -c "
import shutil, sqlite3
src = sqlite3.connect('./data/taskdeck.db')
dst = sqlite3.connect('${BACKUP_DIR}/taskdeck.db')
with dst:
    src.backup(dst)
dst.close()
src.close()
shutil.copy2('./data/.runtime_secret', '${BACKUP_DIR}/.runtime_secret')
"
chmod 600 "${BACKUP_DIR}/.runtime_secret"
```

### Verify Backup Integrity

```bash
sqlite3 "${BACKUP_DIR}/taskdeck.db" "PRAGMA integrity_check;"
# Expected output: ok
```

---

## 4. Restore Procedure

> **WARNING**: Never run `docker compose -f docker-compose.v2.yml down -v` during maintenance or restore — `-v` permanently deletes the `taskdeck_v2_data` volume.

### Step 1: Stop the Container

```bash
docker compose -f docker-compose.v2.yml stop taskdeck-v2
```

### Step 2: Restore Paired Files & Remove Stale WAL/SHM Sidecars

**If using a host bind mount (`./data:/app/data`):**

```bash
# Replace BACKUP_DIR with the snapshot directory you want to restore
cp "${BACKUP_DIR}/taskdeck.db" ./data/taskdeck.db
cp "${BACKUP_DIR}/.runtime_secret" ./data/.runtime_secret

# Remove stale WAL/SHM files from the previous database state
rm -f ./data/taskdeck.db-wal ./data/taskdeck.db-shm

# Restore required ownership and secret permissions
chown -R 10001:10001 ./data
chmod 600 ./data/.runtime_secret
```

**If using the default named volume (`taskdeck_v2_data`):**

Mount the named volume in a short-lived helper container (`--rm`) using `python:3.12-slim` (already cached locally from the build) to replace the files, remove stale `-wal`/`-shm`, and fix ownership:

```bash
# Confirm the exact Compose volume name (typically taskdeck-v2_taskdeck_v2_data)
docker volume ls | grep taskdeck_v2_data

docker run --rm \
  -v taskdeck-v2_taskdeck_v2_data:/app/data \
  -v "$(pwd)/${BACKUP_DIR}:/backup:ro" \
  python:3.12-slim sh -c '
    rm -f /app/data/taskdeck.db-wal /app/data/taskdeck.db-shm &&
    cp /backup/taskdeck.db /app/data/taskdeck.db &&
    cp /backup/.runtime_secret /app/data/.runtime_secret &&
    chown -R 10001:10001 /app/data &&
    chmod 600 /app/data/.runtime_secret
  '
```

### Step 3: Start & Verify

```bash
docker compose -f docker-compose.v2.yml up -d
```

1. Confirm the container starts cleanly and `/api/health` returns HTTP `200` (`"status": "ok"`):
   ```bash
   curl -fsS http://127.0.0.1:13002/api/health
   ```
2. Sign in to `/admin/endpoints` and verify existing QingLong/YYB endpoints do **not** show `DEGRADED` or `[KEY_MISMATCH]`.
3. Confirm existing cards/users/points balances match the restored snapshot.
