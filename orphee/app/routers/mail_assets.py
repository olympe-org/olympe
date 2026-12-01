"""The image of the e-mails, public because a mail client loads it without any account."""
import os

from fastapi import APIRouter
from fastapi.responses import FileResponse

from ..services.email.design import TEMPLATES_DIR

router = APIRouter()


@router.get("/logo.png", response_class=FileResponse)
def mail_logo():
  return FileResponse(os.path.join(TEMPLATES_DIR, "logo.png"), media_type="image/png",
                      headers={"Cache-Control": "public, max-age=86400"})
