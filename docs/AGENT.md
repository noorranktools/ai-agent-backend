# Agent — How It Works

The agent is a Python Windows service that runs silently on each hospital VM alongside the Claripi AI connector. It has one job: manage the connector safely based on instructions from the central backend, while collecting DICOM imaging data for model training.

---

## File Structure on the VM

```
C:\agent\
├── agent.py                  # Windows service class + main loop
├── api_client.py             # All HTTP communication
├── config.py                 # Constants and environment variables
├── service_controller.py     # sc.exe wrappers for connector control
├── updater.py                # Safe self-update mechanism
├── dicom_capture.py          # DICOM folder watcher + upload
├── logger.py                 # Rotating log setup
├── requirements.txt          # Python dependencies
├── current_version.txt       # Running version e.g. "1.0.5"
├── machine_id.txt            # Stable UUID, generated once on first run
├── last_valid_state.txt      # Last "allowed" or "blocked" from server
├── agent.py.pending          # New agent.py waiting to be applied (if present)
├── update_staging/           # Temporary folder during update download
│   └── READY                 # Flag file: update is ready to apply
├── dicom_captured/           # Staging area for .dcm files before upload
│   ├── 20260415_120000_abc.dcm
│   └── 20260415_120000_abc.meta.json
└── logs/
    └── agent.log             # Rotating log, 5 MB × 3 = 15 MB max
```

---

## `agent.py` — The Service

This is the entry point. It registers with Windows Service Control Manager (SCM) using `pywin32`.

### Service lifecycle

```
Windows SCM
    │
    ├─ SvcDoRun()         ← called when service starts
    │     setup_logger()
    │     _log_startup_banner()   ← logs version, machine ID, connector state
    │     threading.Event()       ← stop_event, used to wake service on stop signal
    │     _run(stop_event)
    │
    └─ SvcStop()          ← called when service is stopped
          stop_event.set()        ← wakes the wait() in main loop immediately
```

### `_run(stop_event)` — startup sequence

```
1. apply_staged_update()     ← apply any pending update before anything else
2. api = APIClient()
3. stage_update(api)         ← check for newer version, download if available
4. Start DICOM capture watcher (if DICOM_CAPTURE_ENABLED=true)
5. Main loop:
     while not stop_event.is_set():
         _run_cycle(api, dicom)
         stop_event.wait(timeout=180)    ← 3-minute sleep, interruptible
6. dicom.stop()              ← clean shutdown of watchdog observer
```

### `_run_cycle(api, dicom)` — one full cycle every 3 minutes

```
1. _check_connectivity()     ← GET /version, purely informational
2. status = api.validate()   ← "allowed" | "blocked" | None
3. connector_status = get_connector_status()
4. Act on license:
     allowed + stopped  → start_connector()
     blocked + running  → stop_connector()
     unknown connector  → NO ACTION (ambiguous, don't guess)
     None (API failed)  → NO ACTION (fail-safe)
5. save_last_valid_state(status)
6. dicom_stats = dicom.flush_pending()   ← upload staged DICOM files
7. api.heartbeat(connector_status, ..., **dicom_stats)
```

An outer `try/except` around the entire cycle ensures that any unexpected bug logs an error and continues — the loop never crashes.

---

## `config.py` — Constants

Single source of truth. Every other module imports from here. Values come from environment variables with safe defaults.

| Constant | Default | Description |
|---|---|---|
| `BASE_URL` | `https://your-server.com/api` | Backend URL, set via `AGENT_BASE_URL` env var |
| `API_KEY` | `""` | Bearer token, set via `AGENT_API_KEY` env var |
| `MACHINE_ID` | (generated) | Stable UUID read from `machine_id.txt` |
| `POLL_INTERVAL_SECONDS` | `180` | 3 minutes between cycles |
| `HTTP_TIMEOUT_SECONDS` | `15` | Per-request timeout |
| `VALIDATE_RETRIES` | `3` | Retry attempts before returning None |
| `VALIDATE_RETRY_DELAY` | `2` | Seconds between retries |
| `CONNECTOR_SERVICE_NAME` | `"AI_connector"` | Windows service name of the connector |
| `DICOM_CAPTURE_ENABLED` | `false` | Set `DICOM_CAPTURE_ENABLED=true` to enable |
| `DICOM_WATCH_DIR` | `C:\Program Files (x86)\Claripi\dicom\cached` | Folder to watch |
| `DICOM_CAPTURE_DIR` | `<agent_dir>\dicom_captured` | Local staging folder |
| `DICOM_BATCH_SIZE` | `3` | Max files uploaded per cycle |

`MACHINE_ID` is generated once using `uuid.uuid4()` and written to `machine_id.txt`. On every subsequent start it is read from that file. This makes the ID stable across restarts.

---

## `api_client.py` — HTTP Communication

All outbound HTTP. Every method returns a value or `None`/`False` — never raises to the caller.

### `validate() → "allowed" | "blocked" | None`

Posts `{"machine_id": ...}` to `/validate`. Retries up to 3 times with 2-second gaps. Returns `None` if all attempts fail. The caller treats `None` as "do nothing" — this is the fail-safe principle.

```python
for attempt in range(1, VALIDATE_RETRIES + 1):
    try:
        resp = session.post("/validate", json={"machine_id": MACHINE_ID}, timeout=15)
        resp.raise_for_status()
        return resp.json().get("status")   # "allowed" or "blocked"
    except Exception:
        sleep(2)
return None   # all retries exhausted → caller does nothing
```

### `heartbeat(...) → None`

Posts current machine status. Fire-and-forget — failure is logged as WARNING and swallowed. Accepts `**extra` kwargs so DICOM stats (`dicom_pending`, `dicom_uploaded`) merge into the payload automatically.

### `check_version() → (version, url) | (None, None)`

Gets latest version from `/version`. Returns `(None, None)` on any failure. Used both for the connectivity check and for triggering updates.

### `upload_dicom(dcm_path, phase, study_uid, modality) → bool`

Multipart POST of one `.dcm` file to `/dicom/upload`. Uses a 60-second timeout (larger files). Returns `True` on success, `False` on any failure.

### `download_file(url, dest) → bool`

Streams a file from `url` to `dest` path. Used for downloading agent update ZIPs from GitHub. 60-second timeout.

---

## `service_controller.py` — Connector Control

Wraps `sc.exe` to query and control the `AI_connector` Windows service. Never raises.

### `get_connector_status() → "running" | "stopped" | "unknown"`

Runs `sc query AI_connector` and parses the output for `STATE`. Returns:
- `"running"` if output contains `RUNNING`
- `"stopped"` if output contains `STOPPED`
- `"unknown"` if sc.exe fails, times out, or gives unexpected output

`"unknown"` is treated as "do nothing" by the caller. It is logged at ERROR level so it appears in heartbeats and alerts the operator.

### `start_connector() → bool`

Runs `sc start AI_connector`. Treats error code 1056 (already running) as success.

### `stop_connector() → bool`

Runs `sc stop AI_connector`. Treats error code 1062 (not started) as success.

All `sc.exe` calls have a 10-second timeout. On timeout, returns `False` and the status becomes `"unknown"`.

---

## `updater.py` — Safe Self-Update

Two-phase update mechanism designed so that a failed or partial update never affects the running agent or the connector.

### Phase 1: `stage_update(api)` — called at startup

```
check_version() → is remote newer than current_version.txt?
    yes → download ZIP to update_staging/agent_update.zip
        → extract ZIP to update_staging/
        → write update_staging/READY (contains version string)
    no  → return silently
failure at any step → log error, no READY flag → no update applied
```

The READY flag is written LAST, only after a complete successful extract. This is the atomic signal that staging is safe to apply.

### Phase 2: `apply_staged_update()` — called at startup BEFORE stage_update

```
agent.py.pending exists? → copy it over agent.py (safe: Python has closed the file)
READY flag exists?
    yes → for each file in update_staging/:
              if agent.py → copy as agent.py.pending (can't overwrite running file)
              else        → copy over live file
          write new version to current_version.txt
          delete update_staging/ directory
    no  → return silently
failure → log ERROR, leave READY flag, continue with current version (retry next start)
```

### Why agent.py is special

On Windows, a running Python script's `.py` file cannot be overwritten while it is executing (file lock). All other `.py` files can be replaced safely because they were imported at startup and Python no longer holds them open. `agent.py` is special because it is the entry point being actively executed by the service process.

**Solution:** Copy new `agent.py` as `agent.py.pending`. On the next startup, `apply_staged_update()` detects the pending file and copies it over `agent.py` before any code runs (safe because it is a fresh process start). The heartbeat includes `agent_py_pending: true` to alert the operator that one restart is needed.

**Typical update rollout for a change to agent.py:**
```
Cycle N:   stage_update downloads ZIP, writes READY
Restart 1: apply_staged_update copies all files, agent.py → agent.py.pending
           new updater.py and other modules are live immediately
Restart 2: apply_staged_update copies agent.py.pending → agent.py
           agent.py.pending: False, everything fully updated
```

### `has_pending_agent_py() → bool`

Returns `True` if `agent.py.pending` exists. Included in every heartbeat payload.

---

## `dicom_capture.py` — DICOM Watcher

See [DICOM_CAPTURE.md](DICOM_CAPTURE.md) for full detail.

---

## `logger.py` — Logging

Sets up a rotating file logger:
- File: `C:\agent\logs\agent.log`
- Max size: 5 MB per file
- Backups: 3 (so 15 MB total max)
- Format: `2026-04-15 03:10:04 [DEBUG   ] module_name — message`
- Also streams to console (useful during `python agent.py debug` mode)

Called once in `SvcDoRun()`. All other modules use `logging.getLogger(__name__)`.

---

## Error Containment Table

| Failure | What happens |
|---|---|
| `/validate` HTTP timeout | Retry 3× with 2s gap → `None` → no connector action |
| `/heartbeat` failure | Logged as WARNING, swallowed, loop continues |
| `sc.exe` timeout | Returns `"unknown"` → no restart attempted |
| Connector state unknown | Logged as ERROR, no action, heartbeat reports unknown |
| DICOM capture import fails | Logged as ERROR, service continues without DICOM |
| DICOM file copy fails | Logged as ERROR, that file skipped, others continue |
| DICOM upload fails | File stays in staging, retried next cycle |
| Update download fails | No READY flag, no apply, current version continues |
| Update apply fails | READY flag preserved, retry next restart |
| `agent.py` in update ZIP | Copied as `agent.py.pending`, heartbeat flag set |
| `_run_cycle` unexpected exception | Logged as ERROR, loop continues |
| Agent service crashes | Windows SCM restarts it; AI_connector unaffected |

---

## Installation (on a new VM)

```batch
REM 1. Copy agent files to C:\agent\
REM 2. Install Python dependencies
pip install -r C:\agent\requirements.txt

REM 3. Set environment variables
setx AGENT_BASE_URL "https://ai-agent-backend-1pk2.onrender.com" /M
setx AGENT_API_KEY "your-secret-key" /M
setx DICOM_CAPTURE_ENABLED "true" /M

REM 4. Write initial version
echo 1.0.5 > C:\agent\current_version.txt

REM 5. Install and start the Windows service
python C:\agent\agent.py install
python C:\agent\agent.py start

REM 6. Verify
sc query AIAgentService
powershell -command "Get-Content C:\agent\logs\agent.log -Tail 20"
```

## Debug Mode (run in foreground, not as service)

```batch
python C:\agent\agent.py debug
```

Runs the full agent loop in the terminal. Ctrl+C to stop. Useful for testing on a new VM before installing as a service.
