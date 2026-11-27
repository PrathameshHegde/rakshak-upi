"""FastAPI application entrypoint for Rakshak UPI."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, Header, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from agents.orchestrator import (
    MODEL_NAME,
    ConfigurationError,
    InvalidImageError,
    get_effective_gemini_key,
    reload_local_env,
    run_inspection_pipeline,
)
from agents.schemas import RakshakResponse

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
logger = logging.getLogger("rakshak-upi")

reload_local_env(override=False)

app = FastAPI(
    title="Rakshak UPI",
    description="Multimodal multi-agent UPI payment risk inspection API.",
    version="1.0.0",
)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
async def serve_index() -> FileResponse:
    """Serve the single-page dark-mode frontend."""
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
async def health_check() -> dict[str, object]:
    """Liveness/readiness endpoint for local and Cloud Run health checks."""
    return {
        "status": "ok",
        "service": "rakshak-upi",
        "model": MODEL_NAME,
        "gemini_configured": bool(get_effective_gemini_key()),
        "safe_browsing_configured": bool(os.getenv("SAFE_BROWSING_API_KEY", "").strip()),
        "upi_check_configured": bool(
            os.getenv("UPI_CHECK_API_URL", "").strip()
            and os.getenv("UPI_CHECK_API_KEY", "").strip()
        ),
    }


@app.post("/api/inspect", response_model=RakshakResponse)
async def inspect_payment(
    message_text: str = Form(""),
    upi_id: str = Form(""),
    image: Optional[UploadFile] = File(None),
    allow_fallback: bool = Form(True),
    x_gemini_api_key: Optional[str] = Header(default=None),
) -> RakshakResponse | JSONResponse:
    """Inspect SMS/WhatsApp text, UPI ID, and/or screenshot/QR image."""
    cleaned_text = (message_text or "").strip()
    cleaned_upi = (upi_id or "").strip()

    image_bytes: bytes | None = None
    if image is not None and image.filename:
        raw = await image.read()
        if raw:
            image_bytes = raw

    if not cleaned_text and not cleaned_upi and image_bytes is None:
        return JSONResponse(
            status_code=400,
            content={
                "error": "empty_input",
                "detail": "Provide at least one input: message_text, upi_id, or an image.",
            },
        )

    try:
        return await run_inspection_pipeline(
            message_text=cleaned_text,
            upi_id=cleaned_upi,
            image_bytes=image_bytes,
            api_key_override=x_gemini_api_key,
            allow_local_fallback=allow_fallback,
        )
    except InvalidImageError as exc:
        return JSONResponse(
            status_code=400,
            content={"error": "invalid_image", "detail": str(exc)},
        )
    except ConfigurationError as exc:
        return JSONResponse(
            status_code=500,
            content={"error": "configuration_error", "detail": str(exc)},
        )
    except Exception as exc:
        logger.exception("Upstream inspection pipeline error")
        return JSONResponse(
            status_code=502,
            content={"error": "upstream_model_error", "detail": str(exc)},
        )
