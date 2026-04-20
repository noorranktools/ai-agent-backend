# Hospital VM AI Agent System

A production-safe system for managing AI connector services on hospital VMs, capturing DICOM medical imaging data, and controlling software licenses remotely — all over standard HTTPS with zero impact on clinical workflows.

---

## Documents

| Document | What it covers |
|---|---|
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | Full system diagram, components, data flows |
| [AGENT.md](docs/AGENT.md) | Every agent module explained in detail |
| [BACKEND.md](docs/BACKEND.md) | FastAPI server, database, file storage |
| [DICOM_CAPTURE.md](docs/DICOM_CAPTURE.md) | How DICOM files are discovered, captured, and uploaded |
| [VISION.md](docs/VISION.md) | Why we built this, the business problem, future roadmap |
| [DEPLOYMENT.md](docs/DEPLOYMENT.md) | Step-by-step install and operations guide |

---

## What This System Does

Each hospital runs a Windows VM with a third-party AI connector service (Claripi AI_connector) that:
- Receives CT/MRI scans from the hospital PACS system over DICOM protocol
- Sends scans to Claripi's cloud platform for AI processing (denoising, enhancement)
- Returns processed results to the hospital DICOM viewer (MicroDicom)

Our system sits alongside this connector and:

1. **Controls the connector** — starts or stops it based on a license decision from our backend
2. **Monitors health** — sends heartbeats every 3 minutes so we know every VM is alive
3. **Self-updates safely** — downloads and applies agent updates without ever touching the connector
4. **Captures DICOM data** — watches the connector's cache folder and uploads CT images (before and after AI processing) to our backend for model training

**Critical constraint:** The connector must never be broken. Any API failure = do nothing.

---

## Stack

| Layer | Technology | Why |
|---|---|---|
| Agent | Python + pywin32 | Runs as Windows service, no external runtime needed |
| Backend | FastAPI on Render | Simple, free tier, always-on |
| Database | Neon PostgreSQL | Serverless Postgres, permanent free tier |
| File storage | Cloudflare R2 | 10 GB free, zero egress fees, S3-compatible |
| Agent hosting | GitHub Releases | Free, reliable, HTTPS download |

---

## Quick Status Check

To check if a VM is healthy: look at the `machines` table in Neon.

To block a VM's connector: insert a row into `licenses` with `status = 'blocked'`.

To release an agent update: insert a row into `agent_versions` with the GitHub release ZIP URL.
