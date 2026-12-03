from __future__ import annotations

from datetime import datetime
from typing import Any

from .adapters.base import PermanentAdapterError
from .control_models import FieldMapping
from .models import BridgeEvent


def _convert(rule: FieldMapping, value: Any) -> Any:
    if rule.transform == "constant":
        return rule.constant
    if rule.transform == "coalesce":
        return value if value not in (None, "") else rule.fallback
    if value is None:
        return None
    if rule.transform == "direct": return value
    if rule.transform == "trim": return str(value).strip()
    if rule.transform == "lower": return str(value).lower()
    if rule.transform == "upper": return str(value).upper()
    if rule.transform == "string": return str(value)
    if rule.transform == "integer": return int(str(value).strip())
    if rule.transform == "number": return float(str(value).strip())
    if rule.transform == "boolean":
        normalized = str(value).strip().lower()
        if normalized in {"true", "1", "yes", "y", "on"}: return True
        if normalized in {"false", "0", "no", "n", "off"}: return False
        raise ValueError(f"Cannot convert {value!r} to boolean")
    if rule.transform == "iso_date":
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).isoformat()
    if rule.transform == "lookup":
        return rule.lookup.get(str(value), rule.fallback)
    raise ValueError(f"Unsupported transform: {rule.transform}")


def transform_payload(payload: dict[str, Any], mappings: list[FieldMapping]) -> dict[str, Any]:
    """Apply only declarative transforms; submitted mapping code is never evaluated."""
    if not mappings:
        return dict(payload)
    result: dict[str, Any] = {}
    errors: list[str] = []
    for rule in mappings:
        value = payload.get(rule.source)
        try:
            converted = _convert(rule, value)
        except (ValueError, TypeError, OverflowError) as exc:
            errors.append(f"{rule.source}: {exc}")
            continue
        if converted is None:
            converted = rule.fallback
        if rule.required and converted in (None, ""):
            errors.append(f"{rule.source}: required value is missing")
            continue
        if converted is not None or not rule.required:
            result[rule.target] = converted
    if errors:
        raise PermanentAdapterError("Field mapping failed: " + "; ".join(errors)[:3500])
    return result


def mapped_event(event: BridgeEvent, mappings: list[FieldMapping]) -> BridgeEvent:
    if not mappings:
        return event
    return event.model_copy(update={"payload": transform_payload(event.payload, mappings)})


def mapping_preview(payload: dict[str, Any], mappings: list[FieldMapping]) -> dict[str, Any]:
    mapped = transform_payload(payload, mappings)
    return {
        "valid": True,
        "input_fields": sorted(payload),
        "output_fields": sorted(mapped),
        "mapped": mapped,
        "unmapped_sources": sorted(set(payload) - {rule.source for rule in mappings}),
    }
