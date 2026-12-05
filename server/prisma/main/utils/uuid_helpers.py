"""Parse UUID path/body fields without raising Django ValidationError (HTTP 500)."""
from __future__ import annotations

import uuid
from typing import Optional


def parse_uuid(value) -> Optional[uuid.UUID]:
    """
    Return a UUID for ``value``, or ``None`` when missing/invalid.

    Use before ORM lookups on UUID primary keys so malformed input yields
    HTTP 400 instead of an unhandled ``ValidationError`` / DEBUG HTML 500.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return uuid.UUID(text)
    except (ValueError, TypeError, AttributeError):
        return None


def require_uuid(value, field_name: str = "id"):
    """
    Parse ``value`` as UUID or return an error message string.

    Returns:
        tuple: ``(uuid.UUID | None, error_message | None)``.
        On success ``error_message`` is None; on failure ``uuid`` is None.
    """
    parsed = parse_uuid(value)
    if parsed is None:
        return None, f"Invalid {field_name}."
    return parsed, None
