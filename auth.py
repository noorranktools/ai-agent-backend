import os
from fastapi import Header, HTTPException


def verify_key(authorization: str = Header(...)):
    expected = f"Bearer {os.environ.get('AGENT_API_KEY', '')}"
    if not authorization or authorization != expected:
        raise HTTPException(status_code=401, detail="Unauthorized")
