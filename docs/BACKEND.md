# Backend — How It Works

The backend is a FastAPI application hosted on Render. It is the central control point for all hospital VMs: it answers license queries, records heartbeats, serves agent update information, and stores captured DICOM files.

---

## Hosting

| Service | Provider | Tier | URL |
|---|---|---|---|
| API server | Render Web Service | Free (512 MB RAM) | `https://ai-agent-backend-1pk2.onrender.com` |
| Database | Neon PostgreSQL | Free (512 MB) | Neon console |
| File storage | Cloudflare R2 | Free (10 GB) | R2 dashboard |

Render's free tier spins down after 15 minutes of inactivity. Since agents send heartbeats every 3 minutes, the server is always warm.

---

## File Structure

```
backend/
├── main.py               # FastAPI app, registers all routers
├── database.py           # psycopg2 connection pool
├── auth.py               # Bearer token verification (verify_key dependency)
├── storage.py            # Cloudflare R2 boto3 client
├── schema.sql            # CREATE TABLE statements (run once on Neon)
├── requirements.txt      # Python dependencies
├── Procfile              # web: uvicorn main:app --host 0.0.0.0 --port $PORT
└── routes/
    ├── validate.py       # POST /validate
    ├── heartbeat.py      # POST /heartbeat
    ├── version.py        # GET /version
    └── dicom.py          # POST /dicom/upload, GET /dicom/studies, GET /dicom/download/{id}
```

---

## Authentication

Every endpoint (except `GET /`) requires:
```
Authorization: Bearer <AGENT_API_KEY>
```

The `verify_key` FastAPI dependency reads `AGENT_API_KEY` from the environment and compares it to the header. Returns HTTP 403 if missing or wrong. The same key is set on every VM via `setx AGENT_API_KEY "..." /M`.

---

## Endpoints

### `POST /validate`

**Purpose:** Decide whether a VM's AI connector should be running.

**Request:**
```json
{ "machine_id": "f1d6d429-3144-4a19-a485-fec0cb29c62f" }
```

**Logic:**
```sql
SELECT status FROM licenses WHERE machine_id = $1
```
- If a row exists → return its `status` (`"allowed"` or `"blocked"`)
- If no row exists → return `"allowed"` (fail-safe default: unknown machines are allowed)

**Response:**
```json
{ "status": "allowed" }
```

**To block a VM:** Insert or update a row in the `licenses` table:
```sql
INSERT INTO licenses (machine_id, status) VALUES ('...', 'blocked')
ON CONFLICT (machine_id) DO UPDATE SET status = 'blocked';
```

**To unblock:**
```sql
UPDATE licenses SET status = 'allowed' WHERE machine_id = '...';
```

---

### `POST /heartbeat`

**Purpose:** Record that a VM is alive and update its current state.

**Request:**
```json
{
  "machine_id": "f1d6d429-3144-4a19-a485-fec0cb29c62f",
  "connector_status": "running",
  "agent_version": "1.0.5",
  "agent_status": "healthy",
  "last_valid_state": "allowed",
  "agent_py_pending": false,
  "timestamp": "2026-04-15T03:10:05Z",
  "dicom_pending": 0,
  "dicom_uploaded": 2
}
```

**Logic:**
1. Upsert into `machines` table (insert on first heartbeat, update on all subsequent)
2. Check if the same `machine_id` is seen from a different IP → set `is_duplicate = true` if so

**Duplicate detection:** If a VM is cloned (same `machine_id.txt` on two machines), both will send heartbeats from different IPs. The server flags `is_duplicate = true` for operator review. No automatic action — a human decides which to block.

**Response:** `{ "ok": true }`

---

### `GET /version`

**Purpose:** Tell the agent what the latest version is and where to download it.

**Logic:**
```sql
SELECT version, url FROM agent_versions ORDER BY created_at DESC LIMIT 1
```

**Response:**
```json
{ "version": "1.0.5", "url": "https://github.com/.../agent_v1.0.5.zip" }
```

**To release a new agent version:**
```sql
INSERT INTO agent_versions (version, url)
VALUES ('1.0.6', 'https://github.com/noorranktools/ai-agent-backend/releases/download/v1.0.6/agent_v1.0.6.zip');
```

Within 3 minutes every online agent will detect the new version, download it, and stage it for the next restart.

---

### `POST /dicom/upload`

**Purpose:** Receive a DICOM file from an agent and store it in Cloudflare R2.

**Request:** Multipart form data
```
file:       <binary .dcm file>
machine_id: "f1d6d429-..."
phase:      "before" | "after"
study_uid:  "1.2.826.0.1.3680043..."
modality:   "CT"
```

**Logic:**
1. Build R2 key: `{machine_id}/{study_uid}/{phase}/{filename}`
2. Upload file bytes to R2
3. Insert row into `dicom_studies` table with metadata

**Response:** `{ "ok": true, "key": "f1d6d429-.../1.2.826.../.../file.dcm" }`

---

### `GET /dicom/studies`

**Purpose:** List captured DICOM studies.

**Query params:** `machine_id` (optional filter)

**Response:** Array of study records ordered by `captured_at DESC`:
```json
[
  {
    "id": 42,
    "machine_id": "f1d6d429-...",
    "study_uid": "1.2.826...",
    "phase": "before",
    "r2_key": "f1d6d429-.../1.2.826.../before/file.dcm",
    "file_size_bytes": 524288,
    "modality": "CT",
    "captured_at": "2026-04-15T03:10:05Z"
  }
]
```

---

### `GET /dicom/download/{study_id}`

**Purpose:** Generate a secure download link for a captured DICOM file.

**Logic:**
1. Look up `r2_key` from `dicom_studies` by `id`
2. Generate an R2 presigned URL (valid for 1 hour)
3. Redirect the client to that URL

The file downloads directly from Cloudflare R2 — no bandwidth goes through the Render server.

---

## Database (Neon PostgreSQL)

Raw `psycopg2` — no ORM. Connection via `DATABASE_URL` environment variable.

### Schema

```sql
-- One row per VM. Updated every 3 minutes via heartbeat.
CREATE TABLE machines (
    machine_id        TEXT PRIMARY KEY,
    last_seen         TIMESTAMPTZ,
    connector_status  TEXT,          -- "running" | "stopped" | "unknown"
    agent_version     TEXT,          -- e.g. "1.0.5"
    agent_status      TEXT,          -- "healthy"
    last_valid_state  TEXT,          -- "allowed" | "blocked"
    agent_py_pending  BOOLEAN DEFAULT FALSE,
    source_ip         TEXT,
    is_duplicate      BOOLEAN DEFAULT FALSE
);

-- License control. One row per VM. Set manually by operator.
CREATE TABLE licenses (
    machine_id  TEXT PRIMARY KEY,
    status      TEXT NOT NULL DEFAULT 'allowed'   -- "allowed" | "blocked"
);

-- Agent version registry. Insert a row to trigger an update rollout.
CREATE TABLE agent_versions (
    version     TEXT PRIMARY KEY,
    url         TEXT NOT NULL,         -- direct download URL for the ZIP
    created_at  TIMESTAMPTZ DEFAULT NOW()
);

-- One row per uploaded DICOM file.
CREATE TABLE dicom_studies (
    id              SERIAL PRIMARY KEY,
    machine_id      TEXT NOT NULL,
    study_uid       TEXT NOT NULL,
    phase           TEXT NOT NULL,     -- "before" | "after"
    r2_key          TEXT NOT NULL,     -- Cloudflare R2 object key
    file_size_bytes BIGINT,
    modality        TEXT,              -- "CT", "MR", etc.
    captured_at     TIMESTAMPTZ DEFAULT NOW()
);
```

### Useful queries

**See all online VMs:**
```sql
SELECT machine_id, last_seen, connector_status, agent_version, agent_py_pending
FROM machines
ORDER BY last_seen DESC;
```

**See VMs not heard from in > 10 minutes (possibly down):**
```sql
SELECT machine_id, last_seen, connector_status
FROM machines
WHERE last_seen < NOW() - INTERVAL '10 minutes';
```

**See all captured DICOM studies:**
```sql
SELECT machine_id, study_uid, phase, modality, file_size_bytes, captured_at
FROM dicom_studies
ORDER BY captured_at DESC;
```

**Count by phase:**
```sql
SELECT phase, COUNT(*) FROM dicom_studies GROUP BY phase;
```

---

## File Storage (Cloudflare R2)

R2 is Cloudflare's S3-compatible object storage. Zero egress fees — downloads cost nothing.

### Connection (`storage.py`)

```python
import boto3
r2 = boto3.client(
    "s3",
    endpoint_url=f"https://{CF_ACCOUNT_ID}.r2.cloudflarestorage.com",
    aws_access_key_id=R2_ACCESS_KEY_ID,
    aws_secret_access_key=R2_SECRET_ACCESS_KEY,
)
```

### Object key structure

```
{machine_id}/{study_uid}/{phase}/{filename}.dcm

Example:
f1d6d429-3144-4a19-a485-fec0cb29c62f/
  1.2.826.0.1.3680043.8.498.237.../
    before/
      1.2.410.200069...384.1.dcm
      1.2.410.200069...384.2.dcm
    after/
      1.2.410.200069...384.1.dcm   ← AI-processed version
```

### Presigned URLs

Download links expire after 1 hour:
```python
url = r2.generate_presigned_url(
    "get_object",
    Params={"Bucket": R2_BUCKET_NAME, "Key": r2_key},
    ExpiresIn=3600,
)
```

---

## Environment Variables (set on Render dashboard)

| Variable | Description |
|---|---|
| `DATABASE_URL` | Neon PostgreSQL connection string |
| `AGENT_API_KEY` | Shared secret for Bearer token auth |
| `CF_ACCOUNT_ID` | Cloudflare account ID |
| `R2_ACCESS_KEY_ID` | R2 API token key |
| `R2_SECRET_ACCESS_KEY` | R2 API token secret |
| `R2_BUCKET_NAME` | R2 bucket name (e.g. `dicom-captures`) |

---

## Deploying a Backend Update

```bash
# On local machine (F:\backend\)
git add -A
git commit -m "describe change"
git push origin main
```

Render auto-deploys on every push to `main`. The deploy takes ~1 minute. Agents will reconnect automatically on the next cycle.
