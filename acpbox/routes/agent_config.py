"""ACP agent capability discovery endpoint."""

from fastapi import APIRouter, HTTPException, Request

from acpbox.acp_stdio import AcpStdioError
from acpbox.errors import openai_error_body

router = APIRouter(prefix="/v1/agent", tags=["Agent Capabilities"])


@router.get("/capabilities")
async def get_capabilities(request: Request) -> dict:
    """Discover agent session options without modifying native configuration."""
    try:
        return await request.app.state.runner.get_capabilities()
    except AcpStdioError as exc:
        raise HTTPException(status_code=503, detail=openai_error_body(str(exc), exc.code)) from exc
