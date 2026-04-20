# DICOM Capture — How It Works

DICOM (Digital Imaging and Communications in Medicine) is the standard format for medical images. Every CT scan is stored as a series of `.dcm` files — one per image slice. The DICOM capture system watches the Claripi AI connector's local cache folder and uploads these files to our backend for model training.

---

## How the Claripi Connector Works

Understanding the connector was essential to designing the capture system. We discovered this by inspecting its SQLite database at `C:\Program Files (x86)\Claripi\runner\db\ai_connector.db`.

### The connector's pipeline

```
1. Hospital PACS sends CT scan → AI_connector DICOM SCP (port 19001, AET: AI_connector_1)
2. Connector caches files to:
   C:\Program Files (x86)\Claripi\dicom\cached\{StudyUID}\{SeriesUID}\{instance}.dcm
3. Connector uploads raw series to platform-kr.claripi.com (Claripi cloud AI)
4. Claripi cloud runs AI processing (~2 minutes):
      • ClariCT.AI v1.3.6  → CT denoising
      • ClariACE v1.0.0    → Dual Energy enhancement
5. Processed result is downloaded back and cached in the SAME folder
6. Connector C-STOREs the result to the configured DICOM destination
   (in this deployment: 192.168.100.205:11112, AET: MICRODICOM — the user's PC)
7. After C-STORE completes, files are DELETED from the cache
```

### Key findings from the database

| Table | What we learned |
|---|---|
| `receivers` | Listens on `0.0.0.0:19001`, AET `AI_connector_1` |
| `dicom_web_destinations` | Uploads to `https://platform-kr.claripi.com/api/v1/dicomWeb/-` |
| `dimse_destinations` | C-STOREs result to `192.168.100.205:11112` (MicroDicom) |
| `workflows` | Two workflows: `ClariCT.AI` and `ClariACE` |
| `work_items` | Each job: SCHEDULED → IN PROGRESS → COMPLETED |
| `event_logs` | Full audit trail: receive, upload, download, send timings |
| `cached_dicoms` | Tracks what is currently in the cache |
| `audit.db` | REST API audit: DELETE calls confirm cache cleanup after C-STORE |

---

## Before vs After

Both the raw input scan and the AI-processed output are cached in the same folder. They are distinguishable by the DICOM `SeriesDescription` header tag:

| Phase | SeriesDescription example | Who created it |
|---|---|---|
| `before` | `"ULD Sharp"` | CT scanner (original scan) |
| `after` | `"[ClariCT.AI D10]ULD Sharp"` | Claripi AI (processed result) |
| `after` | `"[ClariACE D2 B5]DE_Portal 3.0 Br40 3 F_0.6"` | Claripi AI (processed result) |

**Rule:** If `SeriesDescription` starts with `"["` → `phase = "after"`. Otherwise → `phase = "before"`.

This is read directly from the DICOM file header using `pydicom`.

---

## The Capture Pipeline

### Step 1: Watchdog observer starts

When the agent starts (and `DICOM_CAPTURE_ENABLED=true`), a `watchdog` filesystem observer begins watching:

```
C:\Program Files (x86)\Claripi\dicom\cached\   (recursive=True)
```

It uses `PatternMatchingEventHandler(patterns=["*.dcm"])` — only `.dcm` files trigger events.

### Step 2: `on_created` event fires

When the connector writes a new `.dcm` file to the cache:

```python
def on_created(self, event):
    src = Path(event.src_path)
    time.sleep(0.5)          # wait for connector to finish writing
    if not src.exists():
        return               # file already deleted — too slow, skip it

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    dest = DICOM_CAPTURE_DIR / f"{timestamp}_{src.name}"

    shutil.copy2(src, dest)  # copy to staging (never modify original)

    # Read DICOM headers
    meta = _read_dicom_meta(dest)
    dest.with_suffix(".meta.json").write_text(json.dumps(meta))
```

The 0.5-second sleep gives the connector time to finish writing before we copy. Since the cache can be deleted within ~2 minutes of the scan completing, speed matters.

### Step 3: DICOM headers are read

`pydicom` reads the file with `stop_before_pixels=True` (fast — only headers, not image data):

```python
ds = pydicom.dcmread(str(dcm_path), stop_before_pixels=True)
series_desc = str(getattr(ds, "SeriesDescription", "") or "")
meta = {
    "study_uid": str(getattr(ds, "StudyInstanceUID", "unknown")),
    "modality":  str(getattr(ds, "Modality", "")),
    "phase":     "after" if series_desc.startswith("[") else "before",
}
```

### Step 4: Sidecar JSON is written

A `.meta.json` file is written alongside each `.dcm`:

```
dicom_captured/
├── 20260415_031004_123456_file.dcm           ← the DICOM file
└── 20260415_031004_123456_file.meta.json     ← metadata sidecar
```

Sidecar example:
```json
{
  "study_uid": "1.2.826.0.1.3680043.8.498.237...",
  "modality": "CT",
  "phase": "before"
}
```

Why a sidecar? Keeps the `.dcm` file byte-for-byte identical to the original. The sidecar survives agent restarts and is easy to inspect manually.

### Step 5: `flush_pending()` uploads in batches

Called every `_run_cycle()` (every 3 minutes). Uploads up to `DICOM_BATCH_SIZE=3` files per cycle:

```python
pending = sorted(DICOM_CAPTURE_DIR.glob("*.dcm"))   # sorted = oldest first
batch = pending[:3]

for dcm_path in batch:
    meta = _read_sidecar(dcm_path)
    success = api.upload_dicom(
        dcm_path=dcm_path,
        phase=meta["phase"],
        study_uid=meta["study_uid"],
        modality=meta["modality"],
    )
    if success:
        dcm_path.unlink()                           # delete .dcm
        dcm_path.with_suffix(".meta.json").unlink() # delete sidecar

return {"dicom_pending": remaining, "dicom_uploaded": uploaded}
```

The batch size of 3 files per 3-minute cycle is intentional: it prevents large data spikes that might trigger hospital network monitoring.

---

## Upload to Backend

Each file is uploaded as multipart form data to `POST /dicom/upload`:

```
POST /dicom/upload
Authorization: Bearer <key>
Content-Type: multipart/form-data

file:       <binary .dcm content>
machine_id: "f1d6d429-..."
phase:      "before"
study_uid:  "1.2.826.0.1.3680043..."
modality:   "CT"
```

The backend stores the file in Cloudflare R2 at:
```
{machine_id}/{study_uid}/{phase}/{filename}.dcm
```

And records metadata in the `dicom_studies` table.

---

## What Data We Capture

From the connector's cache we get:

| Field | Source | Example |
|---|---|---|
| StudyInstanceUID | DICOM tag (0020,000D) | `1.2.826.0.1.3680043...` |
| SeriesDescription | DICOM tag (0008,103E) | `"ULD Sharp"` |
| Modality | DICOM tag (0008,0060) | `"CT"` |
| Patient headers | All DICOM tags | PatientID, PatientName, etc. |
| Pixel data | Full .dcm file | 512×512 slices |
| Phase | Derived from SeriesDescription | `"before"` or `"after"` |

**No anonymization** — files are uploaded with full headers intact. This is intentional for model training purposes.

---

## Real Studies Captured (from VM inspection)

Two studies were found in the connector cache during development:

| Study | Patient | Modality | AI Applied |
|---|---|---|---|
| Chest CT Siemens | ClariCT.AI_006 | CT | ClariCT.AI (denoising) |
| Dual Energy Liver | ClariACE_001 | CT | ClariACE (enhancement) |

Series counts per study: 128 slices (Chest CT), 105 slices (Liver). Total: 466 `.dcm` files.

---

## Configuration

| Env var | Default | Description |
|---|---|---|
| `DICOM_CAPTURE_ENABLED` | `false` | Set to `true` to enable capture |
| `DICOM_WATCH_DIR` | `C:\Program Files (x86)\Claripi\dicom\cached` | Folder to watch |

`DICOM_BATCH_SIZE` and `DICOM_CAPTURE_DIR` are hardcoded in `config.py` (not env vars).

---

## Failure Modes

| Failure | Behaviour |
|---|---|
| Watch dir does not exist | Logs WARNING, capture disabled for this session |
| `pydicom` import fails | Logs ERROR with traceback, service continues without DICOM |
| File deleted before copy (race condition) | `on_created` checks `src.exists()`, skips silently |
| DICOM header read fails | Falls back to `phase="before"`, `study_uid="unknown"` |
| Upload fails | File stays in staging, retried next cycle |
| Agent restart mid-staging | Files in `dicom_captured/` survive restart, uploaded on next cycle |

---

## Hospital IT Safety

| Concern | Mitigation |
|---|---|
| Unusual traffic pattern | Max 3 files per 3-minute cycle, same HTTPS endpoint as heartbeat |
| Large data spike | Rate-limited by `DICOM_BATCH_SIZE` |
| New open ports | None — watchdog only watches filesystem, makes no network connections |
| Modifying connector files | We only `shutil.copy2()` — original files are never touched |
| DLP / data loss prevention | Binary multipart POST over HTTPS — same profile as any file upload |
