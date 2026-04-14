import os
from fastapi import APIRouter, Depends, UploadFile, File, Form, HTTPException
from fastapi.responses import RedirectResponse
from typing import Optional
from auth import verify_key
from database import get_conn
from storage import get_r2

router = APIRouter(prefix="/dicom")


@router.post("/upload")
def upload_dicom(
    file: UploadFile = File(...),
    machine_id: str = Form(...),
    phase: str = Form(...),        # "before" | "after"
    study_uid: str = Form(...),
    modality: Optional[str] = Form(None),
    _=Depends(verify_key),
):
    bucket = os.environ["R2_BUCKET_NAME"]
    key = f"{machine_id}/{study_uid}/{phase}/{file.filename}"

    content = file.file.read()
    file_size = len(content)

    get_r2().put_object(Bucket=bucket, Key=key, Body=content)

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO dicom_studies
                    (machine_id, study_uid, phase, r2_key, file_size_bytes, modality)
                VALUES (%s, %s, %s, %s, %s, %s)
            """, (machine_id, study_uid, phase, key, file_size, modality))
        conn.commit()

    return {"ok": True, "key": key}


@router.get("/studies")
def list_studies(machine_id: Optional[str] = None, _=Depends(verify_key)):
    with get_conn() as conn:
        with conn.cursor() as cur:
            if machine_id:
                cur.execute(
                    "SELECT * FROM dicom_studies WHERE machine_id = %s ORDER BY captured_at DESC",
                    (machine_id,)
                )
            else:
                cur.execute("SELECT * FROM dicom_studies ORDER BY captured_at DESC")
            rows = cur.fetchall()

    return {"studies": [dict(r) for r in rows]}


@router.get("/download/{study_id}")
def download_study(study_id: int, _=Depends(verify_key)):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT r2_key FROM dicom_studies WHERE id = %s", (study_id,)
            )
            row = cur.fetchone()

    if not row:
        raise HTTPException(status_code=404, detail="Study not found")

    url = get_r2().generate_presigned_url(
        "get_object",
        Params={"Bucket": os.environ["R2_BUCKET_NAME"], "Key": row["r2_key"]},
        ExpiresIn=3600,
    )
    return RedirectResponse(url)
