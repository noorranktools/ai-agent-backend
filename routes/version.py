from fastapi import APIRouter, Depends
from auth import verify_key
from database import get_conn

router = APIRouter()


@router.get("/version")
def get_version(_=Depends(verify_key)):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT version, url FROM agent_versions ORDER BY created_at DESC LIMIT 1"
            )
            row = cur.fetchone()

    if not row:
        # No version registered yet — return current so agent never tries to update
        return {"version": "1.0.0", "url": ""}

    return {"version": row["version"], "url": row["url"]}
