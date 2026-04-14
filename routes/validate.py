from fastapi import APIRouter, Depends
from pydantic import BaseModel
from auth import verify_key
from database import get_conn

router = APIRouter()


class ValidateRequest(BaseModel):
    machine_id: str


@router.post("/validate")
def validate(req: ValidateRequest, _=Depends(verify_key)):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT status FROM licenses WHERE machine_id = %s",
                (req.machine_id,)
            )
            row = cur.fetchone()

    # If machine has no license row → default allow (fail-safe)
    status = row["status"] if row else "allowed"
    return {"status": status}
