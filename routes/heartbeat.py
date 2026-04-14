from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from typing import Optional
from auth import verify_key
from database import get_conn

router = APIRouter()


class HeartbeatRequest(BaseModel):
    machine_id: str
    connector_status: str
    agent_version: str
    agent_status: str
    last_valid_state: Optional[str] = None
    agent_py_pending: bool = False
    timestamp: str


@router.post("/heartbeat")
def heartbeat(req: HeartbeatRequest, request: Request, _=Depends(verify_key)):
    source_ip = request.client.host

    with get_conn() as conn:
        with conn.cursor() as cur:
            # Upsert machine record
            cur.execute("""
                INSERT INTO machines (
                    machine_id, last_seen, connector_status, agent_version,
                    agent_status, last_valid_state, agent_py_pending, source_ip
                )
                VALUES (%s, NOW(), %s, %s, %s, %s, %s, %s)
                ON CONFLICT (machine_id) DO UPDATE SET
                    last_seen          = NOW(),
                    connector_status   = EXCLUDED.connector_status,
                    agent_version      = EXCLUDED.agent_version,
                    agent_status       = EXCLUDED.agent_status,
                    last_valid_state   = EXCLUDED.last_valid_state,
                    agent_py_pending   = EXCLUDED.agent_py_pending,
                    source_ip          = EXCLUDED.source_ip
            """, (
                req.machine_id, req.connector_status, req.agent_version,
                req.agent_status, req.last_valid_state, req.agent_py_pending,
                source_ip
            ))

            # Flag duplicate if same machine_id from different IP
            cur.execute("""
                UPDATE machines SET is_duplicate = TRUE
                WHERE machine_id = %s
                  AND source_ip != %s
                  AND is_duplicate = FALSE
            """, (req.machine_id, source_ip))

        conn.commit()

    return {"ok": True}
