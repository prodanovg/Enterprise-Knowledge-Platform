import asyncio
import logging
import os
from pathlib import Path

import httpx
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from dotenv import load_dotenv
from pipeline_v3 import PipelineConfig, run_distiller_star
load_dotenv()

app = FastAPI(title="PDF Distiller + STAR processing service")
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

DOTNET_API_BASE_URL = os.getenv("DOTNET_API_BASE_URL", "http://localhost:5182").rstrip("/")
PROCESSING_RESULT_PATH = os.getenv("PROCESSING_RESULT_PATH", "/api/ProcessingJob/{processing_job_id}/result")
PROCESSING_DELAY_SECONDS = float(os.getenv("PROCESSING_DELAY_SECONDS", "0"))
DOTNET_API_KEY = os.getenv("DOTNET_API_KEY", "")


async def send_processing_result(processing_job_id: str, payload: dict) -> None:
    if not DOTNET_API_KEY:
        raise RuntimeError("DOTNET_API_KEY is required for callback authentication")
    callback_path = PROCESSING_RESULT_PATH.replace("{processing_job_id}", processing_job_id)
    callback_url = f"{DOTNET_API_BASE_URL}/{callback_path.lstrip('/')}"
    logger.info("Sending processing callback: method=POST url=%s", callback_url)
    async with httpx.AsyncClient(verify=False, timeout=30) as client:
        response = await client.post(callback_url, json=payload,
                                     headers={"X-API-Key": DOTNET_API_KEY})
        logger.info("Processing callback response: status=%s url=%s", getattr(response, "status_code", "unknown"), callback_url)
        response.raise_for_status()


@app.post("/process")
async def process_document(
    processing_job_id: str = Form(..., alias="processingJobId"),
    document_id: str = Form(..., alias="documentId"),
    file: UploadFile = File(...),
):
    if not processing_job_id.strip() or not document_id.strip() or not file.filename:
        raise HTTPException(status_code=400, detail="processingJobId, documentId and file are required")

    logger.info("Processing started: processingJobId=%s documentId=%s filename=%s",
                processing_job_id, document_id, Path(file.filename).name)
    document_bytes = await file.read()  # Verify upload arrival; never log the contents.
    if PROCESSING_DELAY_SECONDS > 0:
        await asyncio.sleep(PROCESSING_DELAY_SECONDS)

    try:
        result = await asyncio.to_thread(
            run_distiller_star,
            document_bytes,
            file.filename,
            PipelineConfig(
                model=os.getenv("OLLAMA_MODEL", "qwen3:8b"),
                ollama_url=os.getenv("OLLAMA_URL", "http://localhost:11434"),
                num_ctx=int(os.getenv("OLLAMA_NUM_CTX", "2048")),
                prefer_gpu=True,
            ),
        )
    except Exception as exc:
        logger.exception("Pipeline failed for processingJobId=%s: %s", processing_job_id, exc)
        raise HTTPException(status_code=502, detail="PDF Distiller + STAR pipeline failed") from exc
    try:
        await send_processing_result(processing_job_id, result)
    except (httpx.HTTPError, RuntimeError) as exc:
        logger.exception("Callback failed for processingJobId=%s: %s", processing_job_id, exc)
        raise HTTPException(status_code=502, detail=".NET processing-result callback failed") from exc

    logger.info("Processing completed and callback succeeded: processingJobId=%s documentId=%s",
                processing_job_id, document_id)
    return {"status": "completed", "processingJobId": processing_job_id, "documentId": document_id}
