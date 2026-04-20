# Deployment Guide

Everything needed to deploy the system from scratch, roll out agent updates, and operate the fleet day-to-day.

---

## Prerequisites

| Tool | Where |
|---|---|
| Python 3.11+ | Each hospital VM |
| pip | Each hospital VM |
| GitHub account | `noorranktools` |
| GitHub CLI (`gh`) | Local development machine |
| Neon account | https://console.neon.tech |
| Cloudflare account | https://dash.cloudflare.com |
| Render account | https://render.com |

---

## Part 1 — Backend (one time)

### 1. Neon PostgreSQL

1. Create a new Neon project
2. Go to **SQL Editor** and run the contents of `backend/schema.sql`
3. Copy the connection string from **Connection Details** — looks like:
   `postgresql://user:password@ep-xxx.us-east-2.aws.neon.tech/neondb?sslmode=require`

### 2. Cloudflare R2

1. Go to **R2 Object Storage** → Create bucket → name it `dicom-captures`
2. Go to **Manage R2 API tokens** → Create token with:
   - Permissions: Object Read & Write
   - Bucket: `dicom-captures`
3. Note down: Account ID, Access Key ID, Secret Access Key

### 3. Render

1. Connect GitHub repo `noorranktools/ai-agent-backend` to Render
2. Create a **Web Service** from the repo root
3. Set build command: `pip install -r requirements.txt`
4. Set start command: `uvicorn main:app --host 0.0.0.0 --port $PORT`
5. Set working directory: `backend/`
6. Add environment variables:

| Key | Value |
|---|---|
| `DATABASE_URL` | Neon connection string |
| `AGENT_API_KEY` | Choose a strong random string (e.g. 32-char hex) |
| `CF_ACCOUNT_ID` | Cloudflare account ID |
| `R2_ACCESS_KEY_ID` | R2 token key |
| `R2_SECRET_ACCESS_KEY` | R2 token secret |
| `R2_BUCKET_NAME` | `dicom-captures` |

7. Deploy → wait for green status
8. Verify: `curl https://ai-agent-backend-1pk2.onrender.com/` should return `{"status":"ok"}`

---

## Part 2 — Agent on a New VM

### 1. Copy agent files

Copy the entire `agent/` folder to `C:\agent\` on the VM. The simplest method is to start a Python HTTP server on your local machine and download from the VM:

**On local machine:**
```batch
cd F:\
python -m http.server 8080
```

**On VM:**
```batch
mkdir C:\agent
powershell -command "Invoke-WebRequest http://192.168.X.X:8080/agent/agent.py -OutFile C:\agent\agent.py"
REM repeat for each file
```

Or copy all at once with a download script.

### 2. Install Python dependencies

```batch
pip install -r C:\agent\requirements.txt
```

Dependencies: `pywin32`, `requests`, `packaging`, `watchdog`, `pydicom`

If you see PATH warnings about Scripts directory — ignore them. They are about CLI tools we don't use.

### 3. Set environment variables

```batch
setx AGENT_BASE_URL "https://ai-agent-backend-1pk2.onrender.com" /M
setx AGENT_API_KEY "your-32-char-secret-here" /M
setx DICOM_CAPTURE_ENABLED "true" /M
```

Note: `/M` sets system-wide. Changes take effect when the service next starts.

### 4. Write initial version file

```batch
echo 1.0.5 > C:\agent\current_version.txt
```

Use whatever the current latest version is.

### 5. Install and start the service

```batch
python C:\agent\agent.py install
python C:\agent\agent.py start
```

### 6. Verify startup

```batch
sc query AIAgentService
powershell -command "Get-Content C:\agent\logs\agent.log -Tail 30"
```

Expected log output:
```
AIAgentService starting
  Agent version   : 1.0.5
  Machine ID      : <uuid>
  Server URL      : https://ai-agent-backend-1pk2.onrender.com
  Connector svc   : AI_connector
  Connector state : running
  Last valid state: none
  agent.py.pending: False
DICOM capture started — watching C:\Program Files (x86)\Claripi\dicom\cached
Connectivity OK (server version: 1.0.5)
validate → allowed
Connector running and license allowed — no action needed
heartbeat sent (connector=running)
```

### 7. Configure Windows SCM failure recovery (optional but recommended)

```batch
sc failure AIAgentService reset= 86400 actions= restart/60000/restart/60000/restart/60000
```

This restarts the agent automatically if it crashes, up to 3 times per day with 60-second delays.

---

## Part 3 — Releasing an Agent Update

### 1. Edit files locally

Make your changes in `F:\agent\`.

### 2. Create a ZIP

```batch
powershell -command "
$files = @(
  'F:\agent\agent.py',
  'F:\agent\api_client.py',
  'F:\agent\config.py',
  'F:\agent\dicom_capture.py',
  'F:\agent\logger.py',
  'F:\agent\service_controller.py',
  'F:\agent\updater.py',
  'F:\agent\requirements.txt'
)
Compress-Archive -Path $files -DestinationPath 'F:\agent_v1.0.6.zip' -Force
"
```

### 3. Create GitHub release

```batch
F:\tools\gh.exe release create v1.0.6 "F:\agent_v1.0.6.zip#agent_v1.0.6.zip" ^
  --repo noorranktools/ai-agent-backend ^
  --title "v1.0.6 - describe the change" ^
  --notes "What changed and why"
```

### 4. Register in Neon

In the Neon SQL editor:
```sql
INSERT INTO agent_versions (version, url)
VALUES (
  '1.0.6',
  'https://github.com/noorranktools/ai-agent-backend/releases/download/v1.0.6/agent_v1.0.6.zip'
)
ON CONFLICT (version) DO UPDATE SET url = EXCLUDED.url;
```

### 5. Rollout happens automatically

Within 3 minutes every online agent will detect the new version and stage the download. On next service restart (manual or scheduled) the update is applied.

**If agent.py changed:** Requires two restarts to fully apply — first restart stages `agent.py.pending`, second restart applies it.

Watch the log for:
```
updater — New version available: 1.0.5 → 1.0.6 — staging download
updater — Update staged for v1.0.6 — will apply on next service restart
```

Then restart:
```batch
sc stop AIAgentService
sc start AIAgentService
```

---

## Part 4 — Day-to-Day Operations

### Check all VMs are alive

```sql
SELECT machine_id, last_seen, connector_status, agent_version, agent_py_pending
FROM machines
ORDER BY last_seen DESC;
```

### Alert: VM not seen in 10 minutes

```sql
SELECT machine_id, last_seen
FROM machines
WHERE last_seen < NOW() - INTERVAL '10 minutes';
```

### Block a VM's connector

```sql
INSERT INTO licenses (machine_id, status)
VALUES ('f1d6d429-3144-4a19-a485-fec0cb29c62f', 'blocked')
ON CONFLICT (machine_id) DO UPDATE SET status = 'blocked';
```

Takes effect within 3 minutes (next validate cycle).

### Unblock a VM

```sql
UPDATE licenses SET status = 'allowed'
WHERE machine_id = 'f1d6d429-3144-4a19-a485-fec0cb29c62f';
```

### Check DICOM capture stats

```sql
SELECT machine_id, phase, COUNT(*) as files, SUM(file_size_bytes) as total_bytes
FROM dicom_studies
GROUP BY machine_id, phase
ORDER BY machine_id, phase;
```

### Download a captured DICOM file

```
GET https://ai-agent-backend-1pk2.onrender.com/dicom/download/{id}
Authorization: Bearer <AGENT_API_KEY>
```

Returns a redirect to an R2 presigned URL. Open in browser or use curl.

### Read VM logs remotely

You cannot access VM logs remotely yet (no remote shell). The heartbeat payload includes enough status for basic monitoring. For detailed logs you need RDP or physical access to the VM.

Future improvement: add a `/logs` endpoint that returns the last N lines of agent.log.

---

## Troubleshooting

### Agent service won't start

```batch
python C:\agent\agent.py debug
```

Runs in foreground so you see all errors immediately.

### Connector not being controlled

1. Check `sc query AI_connector` — is the service name correct?
2. Check `CONNECTOR_SERVICE_NAME` in `config.py` on the VM
3. Check `validate → allowed/blocked` in the log — is the backend responding?

### DICOM capture not running

1. Check `DICOM_CAPTURE_ENABLED` env var: `powershell -command "[System.Environment]::GetEnvironmentVariable('DICOM_CAPTURE_ENABLED', 'Machine')"`
2. Check the watch dir exists: `dir "C:\Program Files (x86)\Claripi\dicom\cached"`
3. Check for ERROR lines mentioning `dicom_capture` in agent.log

### Heartbeat stops appearing in Neon

1. Check if Render is sleeping (hit the URL manually to wake it)
2. Check `agent.log` for heartbeat errors
3. Check if `AGENT_API_KEY` matches between VM env var and Render env var

### Update not applying

1. Check `update_staging/READY` exists on VM: `dir C:\agent\update_staging\`
2. If READY exists but update didn't apply — check log for errors during apply
3. If no READY — check log for download errors

### `agent.py.pending` never clears

This was a bug in versions before 1.0.3. In v1.0.3+ `updater.py` swaps `agent.py.pending → agent.py` at the start of every startup. If you still see it after two restarts on v1.0.3+, check the log for errors during the swap.

---

## GitHub CLI Setup (local machine)

```batch
REM Install (already done)
winget install --id GitHub.cli

REM Copy exe to F:\tools (avoids C: drive space issues)
copy "C:\Program Files\GitHub CLI\gh.exe" F:\tools\gh.exe

REM Authenticate
F:\tools\gh.exe auth login
REM Choose: GitHub.com → HTTPS → Paste authentication token
REM Paste your noorranktools PAT token
```

---

## Version History

| Version | Change |
|---|---|
| 1.0.0 | Initial release: validate, heartbeat, connector control, self-update |
| 1.0.1 | Added DICOM capture (watchdog folder monitor) |
| 1.0.2 | Fixed CONNECTOR_SERVICE_NAME: AIConnectorService → AI_connector |
| 1.0.3 | Fixed updater: agent.py.pending now properly swapped on each startup |
| 1.0.4 | Fixed DICOM import crash: wrapped in try/except so service never dies |
| 1.0.5 | Fixed heartbeat: added **extra kwargs for DICOM telemetry fields |
