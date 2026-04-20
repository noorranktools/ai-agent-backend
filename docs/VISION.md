# Vision

## The Problem

Claripi sells AI-powered medical imaging software to hospitals. The software runs on a Windows VM inside the hospital network and processes CT scans using cloud AI models. The business model requires:

- **License enforcement** — hospitals should only be able to use the connector if they have an active license. Currently there is no remote kill switch. A hospital could stop paying and keep using the software indefinitely.
- **Fleet visibility** — there is no central dashboard showing which hospital VMs are online, what version they are running, or whether the AI connector is functioning.
- **Training data collection** — to improve the AI models, Claripi needs CT scan data (before and after AI processing) from real clinical cases. Currently there is no automated way to collect this.
- **Safe remote updates** — pushing software updates to hospital VMs is risky. If an update breaks the AI connector, it disrupts clinical workflows, which is unacceptable.

## The Solution

A lightweight Python agent runs as a Windows service alongside the AI connector on each hospital VM. It is invisible to hospital staff and has zero impact on the connector's normal operation.

### License Control
Every 3 minutes the agent calls our backend (`/validate`). The backend checks a database table. If the hospital's license is `blocked`, the agent stops the AI connector. If it is `allowed`, the agent ensures the connector is running. If the backend is unreachable for any reason — network issue, server down, anything — the agent does absolutely nothing. The connector keeps its current state. This is the fail-safe principle.

### Fleet Monitoring
Every cycle the agent sends a heartbeat with its current status: connector running/stopped, agent version, last license decision. The backend records this in a PostgreSQL database. From the Neon dashboard an operator can see every VM, when it was last seen, and what state it is in.

### DICOM Data Collection
The Claripi AI connector writes every CT scan it processes to a local cache folder. Our agent watches this folder using a filesystem watcher. When new DICOM files appear, the agent:
- Copies them immediately (the cache is temporary — files are deleted after processing)
- Reads the DICOM headers to identify whether the image is a raw scan (before AI) or a processed result (after AI)
- Uploads them to Cloudflare R2 storage via our backend in small batches (3 files per 3-minute cycle) to avoid network spikes

This gives Claripi a growing dataset of paired before/after CT images for model training, collected passively from real clinical use with no disruption to hospital workflows.

### Safe Self-Updates
Agent updates are delivered via GitHub Releases. The agent checks for a new version at startup, downloads the ZIP, and stages it. On the next service restart the new files are applied. `agent.py` itself cannot be overwritten while running (Windows file lock) so it is staged as `agent.py.pending` and applied on the following restart. At no point can an update failure affect the AI connector — if staging or applying fails, the current version keeps running.

## Design Principles

**Fail-safe over fail-loud.** When in doubt, do nothing. The connector's clinical function takes absolute priority over any management action.

**Invisible by design.** The agent blends in with normal HTTPS traffic. All communication goes to the same backend domain on port 443. DICOM uploads are rate-limited to 3 files per 3 minutes — indistinguishable from normal web traffic.

**No new attack surface.** The agent opens no listening ports. It only makes outbound HTTPS calls. No SSH, no RDP, no custom protocol.

**Operator in the loop.** No automatic destructive actions. Blocking a connector requires a human to insert a database row. Duplicate machine IDs are flagged for manual review, not automatically acted on.

## Future Roadmap

- **Dashboard UI** — a web interface showing all VMs, their status, license state, and DICOM capture statistics
- **Audit trail** — log every license decision, every connector stop/start, to a tamper-evident audit table
- **Multi-site licensing** — license by hospital group, not just individual machine
- **DICOM dataset browser** — view and download captured studies from the web UI
- **Automated model training pipeline** — trigger model retraining when enough new data accumulates in R2
- **Push commands** — allow the backend to send one-off commands (restart connector, clear cache) without waiting for the 3-minute poll cycle
