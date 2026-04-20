# System Architecture

## Overview

```
┌─────────────────────────────────────────────────────────────────┐
│  HOSPITAL NETWORK (each site)                                   │
│                                                                 │
│  ┌──────────────┐    DICOM     ┌────────────────────────────┐   │
│  │  PACS / CT   │ ──────────► │   AI_connector (Windows    │   │
│  │  Scanner     │             │   service by Claripi)      │   │
│  └──────────────┘             │                            │   │
│                               │  • Receives DICOM on       │   │
│                               │    port 19001              │   │
│                               │  • Sends to Claripi cloud  │   │
│                               │  • Gets AI result back     │   │
│                               │  • Caches files locally    │   │
│                               │  • C-STOREs result to      │   │
│                               │    DICOM viewer            │   │
│                               └────────────┬───────────────┘   │
│                                            │ writes .dcm files │
│                                            ▼                   │
│                               C:\Program Files (x86)\          │
│                               Claripi\dicom\cached\            │
│                               {StudyUID}\{SeriesUID}\*.dcm     │
│                                            │                   │
│                                            │ watchdog          │
│                                            │ (on_created)      │
│                                            ▼                   │
│  ┌─────────────────────────────────────────────────────────┐   │
│  │  AIAgentService (our Python Windows service)            │   │
│  │                                                         │   │
│  │  Every 3 minutes:                                       │   │
│  │  1. GET  /version    → check for agent update           │   │
│  │  2. POST /validate   → allowed / blocked / None         │   │
│  │  3. sc.exe query     → connector running / stopped      │   │
│  │  4. start/stop connector if needed                      │   │
│  │  5. flush DICOM staging → POST /dicom/upload            │   │
│  │  6. POST /heartbeat  → report status                    │   │
│  └─────────────────────────────────────────────────────────┘   │
│                              │                                  │
└──────────────────────────────│──────────────────────────────────┘
                               │ HTTPS port 443
                               │ Bearer token auth
                               ▼
┌─────────────────────────────────────────────────────────────────┐
│  CLOUD BACKEND                                                  │
│                                                                 │
│  ┌─────────────────────────────────┐                           │
│  │  FastAPI on Render              │                           │
│  │                                 │                           │
│  │  POST /validate                 │                           │
│  │  POST /heartbeat                │                           │
│  │  GET  /version                  │                           │
│  │  POST /dicom/upload             │                           │
│  │  GET  /dicom/studies            │                           │
│  │  GET  /dicom/download/{id}      │                           │
│  └──────────┬──────────────────────┘                           │
│             │                    │                             │
│             ▼                    ▼                             │
│  ┌──────────────────┐  ┌────────────────────────┐             │
│  │  Neon PostgreSQL │  │  Cloudflare R2         │             │
│  │                  │  │                        │             │
│  │  machines        │  │  {machine_id}/         │             │
│  │  licenses        │  │  {study_uid}/          │             │
│  │  agent_versions  │  │  {phase}/              │             │
│  │  dicom_studies   │  │  {filename}.dcm        │             │
│  └──────────────────┘  └────────────────────────┘             │
└─────────────────────────────────────────────────────────────────┘
                               ▲
                               │ ZIP download
┌─────────────────────────────────────────────────────────────────┐
│  GitHub Releases                                                │
│  noorranktools/ai-agent-backend                                 │
│  agent_v1.0.5.zip, agent_v1.0.4.zip, ...                       │
└─────────────────────────────────────────────────────────────────┘
```

---

## Components

### Agent (Windows Service)

Runs on each hospital VM as `AIAgentService`. Written in Python using `pywin32`. Has no UI, no open ports, no user interaction. Runs entirely in the background.

**Key files:**

| File | Role |
|---|---|
| `agent.py` | Windows service class, main loop, cycle orchestration |
| `api_client.py` | All HTTP calls — validate, heartbeat, version check, DICOM upload |
| `config.py` | Single source of truth for all constants and env vars |
| `service_controller.py` | Wraps `sc.exe` to start/stop/query `AI_connector` |
| `updater.py` | Downloads and applies agent updates safely |
| `dicom_capture.py` | Watchdog folder monitor, DICOM staging, batch upload |
| `logger.py` | Rotating file logger (5 MB × 3 files) |

**Persistent state files on disk:**

| File | Contents |
|---|---|
| `machine_id.txt` | UUID generated on first run, stable forever |
| `current_version.txt` | Running agent version string |
| `last_valid_state.txt` | Last definitive "allowed" or "blocked" from server |
| `update_staging/READY` | Flag file written when a new update is staged |
| `agent.py.pending` | New agent.py waiting for next restart to apply |
| `logs/agent.log` | Rotating log, 5 MB × 3 = 15 MB max |
| `dicom_captured/` | Staging folder for .dcm files before upload |

---

### Backend (Render + FastAPI)

Hosted on Render free tier. Stays awake because the agents send heartbeats every 3 minutes, which is more frequent than Render's 15-minute idle timeout.

URL: `https://ai-agent-backend-1pk2.onrender.com`

All endpoints require `Authorization: Bearer <AGENT_API_KEY>` header.

**Endpoints:**

| Endpoint | Method | Purpose |
|---|---|---|
| `/validate` | POST | Returns `allowed` or `blocked` for a machine_id |
| `/heartbeat` | POST | Upserts machine status row in DB |
| `/version` | GET | Returns latest agent version and download URL |
| `/dicom/upload` | POST | Receives a DICOM file, stores in R2, records in DB |
| `/dicom/studies` | GET | Lists captured DICOM studies |
| `/dicom/download/{id}` | GET | Redirects to R2 presigned download URL |

---

### Database (Neon PostgreSQL)

Four tables. No ORMs — raw psycopg2 queries.

```
machines       → one row per VM, updated every heartbeat
licenses       → one row per VM, set manually by operator
agent_versions → one row per release, newest = active version
dicom_studies  → one row per uploaded DICOM file
```

---

### File Storage (Cloudflare R2)

S3-compatible object storage. Zero egress fees (unlike AWS S3). 10 GB free tier.

R2 object key format: `{machine_id}/{study_uid}/{phase}/{filename}.dcm`

Files are uploaded directly from the agent via the backend — the agent never talks to R2 directly. Downloads go via presigned URLs (1-hour expiry).

---

### Agent Distribution (GitHub Releases)

Agent updates are hosted as ZIP files on GitHub Releases at `noorranktools/ai-agent-backend`. The backend's `/version` endpoint returns the latest version string and the direct download URL. Agents download over HTTPS — no credentials needed since releases are public.

---

## Network Traffic Profile

All traffic from agent to backend:
- Protocol: HTTPS (TLS 1.2+), port 443
- Destination: `ai-agent-backend-1pk2.onrender.com` (same domain for all requests)
- Frequency: ~6 requests per 3-minute cycle (version check × 2, validate, heartbeat, + DICOM uploads)
- DICOM upload: max 3 files per cycle, each file ~1–50 MB (CT scan slices)
- Authentication: static Bearer token in every request header

From hospital IT's perspective this looks identical to any HTTPS API client.

---

## Connector Discovery

The Claripi AI connector (`AI_connector` Windows service) was reverse-engineered by inspecting its SQLite database at `C:\Program Files (x86)\Claripi\runner\db\ai_connector.db`. Key findings:

- Listens on port 19001 with AET `AI_connector_1` (DICOM SCP)
- Uploads to `https://platform-kr.claripi.com/api/v1/dicomWeb/-` (Claripi cloud)
- Returns processed results via C-STORE to a configured DICOM destination (e.g. MicroDicom on port 11112)
- Caches all files at `C:\Program Files (x86)\Claripi\dicom\cached\{StudyUID}\{SeriesUID}\*.dcm`
- Cache is temporary — files are deleted after C-STORE completes (~2 minutes per study)
- Two AI workflows: `ClariCT.AI` (CT denoising) and `ClariACE` (Dual Energy enhancement)
- Processed series are identifiable by `SeriesDescription` starting with `[` (e.g. `[ClariCT.AI D10]ULD Sharp`)

---

## Security Model

| Concern | Mitigation |
|---|---|
| Unauthorized control | All endpoints require Bearer token. Token is set via system env var on each VM. |
| Man-in-the-middle | TLS verify=True always. No self-signed cert exceptions. |
| Agent update tampering | Updates downloaded over HTTPS from GitHub. ZIP extracted into staging only. |
| Connector disruption | Fail-safe: validate() returns None on any failure → no connector action taken. |
| VM cloning | machine_id.txt detected by server as duplicate → flagged for manual review. |
| Data exfiltration concern | Only DICOM files already processed by the connector are captured. No patient list, no EMR access. |
