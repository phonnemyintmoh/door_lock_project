"""Fingerprint-only routes, mounted without changing existing handlers."""
from pathlib import Path
from fastapi import Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from fingerprint import FingerprintError, FingerprintService


class FingerprintEnroll(BaseModel):
    name: str = Field(default="", max_length=120)
    user_id: int | None = Field(default=None, ge=1)


def install_fingerprint(app, face_connection, require_unlocked):
    path = next(row[2] for row in face_connection.execute("PRAGMA database_list") if row[1] == "main")
    if not path:
        raise RuntimeError("Fingerprint integration requires a file-backed door database.")
    service = FingerprintService(path)
    app.state.fingerprint = service
    app.router.add_event_handler("shutdown", service.bridge.close)

    def call(action, *args):
        try:
            return action(*args)
        except FingerprintError as error:
            raise HTTPException(error.status, str(error)) from error

    @app.get("/fingerprint/status")
    def fingerprint_status():
        return service.status()

    @app.get("/fingerprints", dependencies=[Depends(require_unlocked)])
    def fingerprints():
        return service.list_templates()

    @app.post("/fingerprint/enroll", dependencies=[Depends(require_unlocked)])
    def fingerprint_enroll(body: FingerprintEnroll):
        return call(service.enroll, body.name, body.user_id)

    @app.post("/fingerprint/verify")
    def fingerprint_verify():
        return call(service.verify)

    @app.delete("/fingerprints/{template_id}", dependencies=[Depends(require_unlocked)])
    def fingerprint_delete(template_id: int):
        return call(service.delete, template_id)

    @app.get("/fingerprint-ui.js", include_in_schema=False)
    def fingerprint_ui():
        return Response((Path(__file__).parent / "fingerprint-ui.js").read_text(),
                        media_type="application/javascript", headers={"Cache-Control": "no-store"})

    return service
