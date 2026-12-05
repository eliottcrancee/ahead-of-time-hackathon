"""Langfuse v5 observability helpers with safe fallback when keys are unset."""

from __future__ import annotations

from typing import Any

from langfuse import get_client, observe

from ahead_of_time_starter.config import get_settings

__all__ = ["observe", "record_generation", "record_span", "flush_traces", "langfuse_status"]


def langfuse_status() -> dict[str, Any]:
    settings = get_settings()
    return {
        "enabled": settings.langfuse_enabled,
        "base_url": settings.langfuse_base_url if settings.langfuse_enabled else None,
    }


def record_generation(
    *,
    model: str,
    input_data: Any,
    output_data: Any,
    usage_details: dict[str, int] | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Attach LLM metadata & token counts to the active Langfuse generation span."""
    if not get_settings().langfuse_enabled:
        return
    try:
        client = get_client()
        client.update_current_generation(
            model=model,
            input=input_data,
            output=output_data,
            usage_details=usage_details,
            metadata=metadata,
        )
    except Exception:
        # Never break agent execution if telemetry fails during a live demo
        pass


def record_span(*, output_data: Any = None, metadata: dict[str, Any] | None = None) -> None:
    """Attach structured output or metadata to the current Langfuse span."""
    if not get_settings().langfuse_enabled:
        return
    try:
        client = get_client()
        client.update_current_span(output=output_data, metadata=metadata)
    except Exception:
        pass


def flush_traces() -> None:
    """Flush pending OpenTelemetry spans to Langfuse (important for short-lived CLI runs)."""
    if not get_settings().langfuse_enabled:
        return
    try:
        get_client().flush()
    except Exception:
        pass
