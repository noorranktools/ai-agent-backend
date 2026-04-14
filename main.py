from fastapi import FastAPI
from routes import validate, heartbeat, version, dicom

app = FastAPI(title="AI Agent Backend")

app.include_router(validate.router)
app.include_router(heartbeat.router)
app.include_router(version.router)
app.include_router(dicom.router)

@app.get("/")
def root():
    return {"status": "ok"}
