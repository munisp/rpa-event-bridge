from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from ..control_models import (
    CanonicalFieldDefinition, DocumentCandidate, DocumentCrossFieldRule,
    DocumentFieldValue, DocumentMappingProfile, DocumentSchema, DocumentValidationIssue,
)


def normalize_label(value: str) -> str:
    value = value.casefold().replace("&", " and ")
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def _aliases(schema: DocumentSchema, profile: DocumentMappingProfile | None) -> dict[str, list[str]]:
    collisions: dict[str, set[str]] = {}
    for definition in schema.fields:
        labels = [definition.name, definition.name.rsplit(".", 1)[-1].replace("_", " "), *definition.aliases]
        if profile:
            labels.extend(profile.aliases.get(definition.name, []))
        for label in labels:
            normalized = normalize_label(label)
            if normalized:
                collisions.setdefault(normalized, set()).add(definition.name)
    # Ambiguous aliases are deliberately excluded instead of guessing a target field.
    return {label: [next(iter(names))] for label, names in collisions.items() if len(names) == 1}


def _label_pattern(label: str) -> re.Pattern[str]:
    words = [re.escape(item) for item in label.split()]
    expression = r"\s+".join(words)
    return re.compile(rf"^\s*{expression}\s*(?::|#|\||-|–)?\s*(.+?)\s*$", re.IGNORECASE)


def text_candidates(
    schema: DocumentSchema, profile: DocumentMappingProfile | None,
    page_texts: list[str], method: str = "native_text",
) -> list[DocumentCandidate]:
    aliases = _aliases(schema, profile)
    patterns = [(label, values[0], _label_pattern(label)) for label, values in aliases.items()]
    candidates: list[DocumentCandidate] = []
    for page_number, text in enumerate(page_texts, start=1):
        for line in text.splitlines():
            line = line.strip()
            if not line or len(line) > 2000:
                continue
            for label, canonical, pattern in patterns:
                match = pattern.match(line)
                if match:
                    value = match.group(1).strip(" \t|")
                    if value and normalize_label(value) != label:
                        candidates.append(DocumentCandidate(
                            source_label=label, canonical_field=canonical, value=value,
                            confidence=0.96 if method != "vlm" else 0.86,
                            page=page_number, method=method, excerpt=line[:500],
                        ))
    return candidates


@dataclass
class CanonicalResolution:
    fields: dict[str, Any] = field(default_factory=dict)
    evidence: dict[str, DocumentFieldValue] = field(default_factory=dict)
    issues: list[DocumentValidationIssue] = field(default_factory=list)
    review_fields: list[str] = field(default_factory=list)
    unmapped_labels: list[str] = field(default_factory=list)
    confidence: float = 0.0


def _definition_map(schema: DocumentSchema) -> dict[str, CanonicalFieldDefinition]:
    return {item.name: item for item in schema.fields}


def _normalize_scalar(value: Any, definition: CanonicalFieldDefinition, date_formats: list[str]) -> Any:
    if value is None:
        return None
    kind = definition.data_type
    if kind == "string":
        return re.sub(r"\s+", " ", str(value)).strip()
    if kind == "email":
        result = str(value).strip().casefold()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", result):
            raise ValueError("expected an email address")
        return result
    if kind in {"integer", "number"}:
        if isinstance(value, bool):
            raise ValueError("expected a number")
        raw = str(value).strip().replace(",", "")
        negative = raw.startswith("(") and raw.endswith(")")
        raw = raw.strip("()").strip()
        raw = re.sub(r"^[$€£¥]\s*", "", raw)
        number = Decimal(raw)
        if negative:
            number = -number
        if kind == "integer":
            if number != number.to_integral_value():
                raise ValueError("expected an integer")
            return int(number)
        return float(number)
    if kind == "boolean":
        if isinstance(value, bool):
            return value
        normalized = normalize_label(str(value))
        if normalized in {"true", "yes", "y", "1", "active", "checked"}:
            return True
        if normalized in {"false", "no", "n", "0", "inactive", "unchecked"}:
            return False
        raise ValueError("expected a boolean")
    if kind in {"date", "datetime"}:
        if isinstance(value, datetime):
            parsed = value
        else:
            raw = str(value).strip()
            formats = [*date_formats, "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y", "%m/%d/%Y", "%d %b %Y", "%d %B %Y", "%B %d, %Y"]
            parsed = None
            for format_string in formats:
                try:
                    parsed = datetime.strptime(raw, format_string)
                    break
                except ValueError:
                    continue
            if parsed is None:
                parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed.isoformat() if kind == "datetime" else parsed.date().isoformat()
    return value


def _validate_scalar(value: Any, definition: CanonicalFieldDefinition) -> DocumentValidationIssue | None:
    if definition.allowed_values and value not in definition.allowed_values:
        return DocumentValidationIssue(field=definition.name, code="NOT_ALLOWED", message="Value is not in the configured allowed-values list")
    if definition.pattern and value is not None:
        try:
            matched = re.fullmatch(definition.pattern, str(value)) is not None
        except re.error as exc:
            return DocumentValidationIssue(field=definition.name, code="INVALID_SCHEMA_PATTERN", message=f"Schema pattern is invalid: {exc}")
        if not matched:
            return DocumentValidationIssue(field=definition.name, code="PATTERN_MISMATCH", message="Value does not match the configured pattern")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if definition.minimum is not None and value < definition.minimum:
            return DocumentValidationIssue(field=definition.name, code="BELOW_MINIMUM", message=f"Value is below {definition.minimum}")
        if definition.maximum is not None and value > definition.maximum:
            return DocumentValidationIssue(field=definition.name, code="ABOVE_MAXIMUM", message=f"Value is above {definition.maximum}")
    return None


def _cross_field_issues(
    values: dict[str, Any], rules: list[DocumentCrossFieldRule],
) -> list[DocumentValidationIssue]:
    issues: list[DocumentValidationIssue] = []
    for rule in rules:
        try:
            if rule.kind == "date_order" and all(values.get(item) for item in rule.fields[:2]):
                start = datetime.fromisoformat(str(values[rule.fields[0]])).date() if len(str(values[rule.fields[0]])) == 10 else datetime.fromisoformat(str(values[rule.fields[0]]))
                end_value = values[rule.fields[1]]
                end = datetime.fromisoformat(str(end_value)).date() if len(str(end_value)) == 10 else datetime.fromisoformat(str(end_value))
                if end < start:
                    issues.append(DocumentValidationIssue(field=rule.fields[1], code="DATE_ORDER", message=f"{rule.fields[1]} must not precede {rule.fields[0]}"))
            if rule.kind == "sum_equals" and values.get(rule.target) is not None and all(values.get(item) is not None for item in rule.fields):
                expected = sum(Decimal(str(values[item])) for item in rule.fields)
                actual = Decimal(str(values[rule.target]))
                if abs(expected - actual) > Decimal(str(rule.tolerance)):
                    issues.append(DocumentValidationIssue(field=rule.target, code="SUM_MISMATCH", message=f"Expected {expected} from {', '.join(rule.fields)} but extracted {actual}"))
        except (InvalidOperation, ValueError):
            issues.append(DocumentValidationIssue(field=rule.target or rule.fields[0], code="CROSS_FIELD_TYPE", message="Cross-field rule could not be evaluated"))
    return issues


def resolve_canonical(
    outputs: list[Any], schema: DocumentSchema, profile: DocumentMappingProfile | None,
    page_texts: list[str], low_confidence_threshold: float,
) -> CanonicalResolution:
    aliases = _aliases(schema, profile)
    definitions = _definition_map(schema)
    candidates = text_candidates(schema, profile, page_texts)
    unmapped: set[str] = set()
    for output in outputs:
        for label, value in getattr(output, "fields", {}).items():
            normalized = normalize_label(str(label))
            targets = aliases.get(normalized, [])
            if not targets and str(label) in definitions:
                targets = [str(label)]
            if not targets:
                if value is not None:
                    unmapped.add(str(label))
                continue
            candidates.append(DocumentCandidate(
                source_label=str(label), canonical_field=targets[0], value=value,
                confidence=getattr(output, "confidence", 0.5), method=getattr(output, "engine", "extractor"),
            ))
        for candidate in getattr(output, "candidates", []):
            candidate = candidate.model_copy(deep=True)
            if not candidate.canonical_field:
                targets = aliases.get(normalize_label(candidate.source_label), [])
                if targets:
                    candidate.canonical_field = targets[0]
            if candidate.canonical_field not in definitions:
                if candidate.value is not None:
                    unmapped.add(candidate.source_label or str(candidate.canonical_field))
                continue
            if not candidate.method or candidate.method == "vlm":
                candidate.method = getattr(output, "engine", "vlm")
            candidates.append(candidate)

    grouped: dict[str, list[DocumentCandidate]] = {name: [] for name in definitions}
    for candidate in candidates:
        if candidate.canonical_field in grouped and candidate.value not in (None, ""):
            grouped[candidate.canonical_field].append(candidate)

    result = CanonicalResolution(unmapped_labels=sorted(unmapped))
    date_formats = profile.date_formats if profile else []
    required = set(profile.required_fields if profile else [])
    for name, definition in definitions.items():
        options = grouped[name]
        if not options:
            if definition.required or name in required:
                result.issues.append(DocumentValidationIssue(field=name, code="REQUIRED", message="Required canonical field was not extracted"))
                result.review_fields.append(name)
                result.evidence[name] = DocumentFieldValue(status="unresolved")
            continue
        options.sort(key=lambda item: item.confidence, reverse=True)
        selected = options[0]
        distinct = {normalize_label(str(item.value)): item for item in options}
        alternatives = list(distinct.values())
        if len(alternatives) > 1 and alternatives[0].confidence - alternatives[1].confidence < 0.05:
            result.issues.append(DocumentValidationIssue(field=name, code="AMBIGUOUS_VALUES", message="Multiple similarly confident source values require review"))
            result.review_fields.append(name)
        raw = selected.value
        evidence = DocumentFieldValue(
            raw_value=raw, confidence=selected.confidence, status="valid",
            evidence={
                "page": selected.page, "source_label": selected.source_label,
                "bounding_box": selected.bounding_box, "method": selected.method,
                "excerpt": selected.excerpt,
            },
        )
        try:
            value = _normalize_scalar(raw, definition, date_formats)
            issue = _validate_scalar(value, definition)
            if issue:
                evidence.status = "invalid"
                result.issues.append(issue)
                result.review_fields.append(name)
            else:
                result.fields[name] = value
                evidence.value = value
        except (ValueError, TypeError, InvalidOperation) as exc:
            evidence.status = "invalid"
            evidence.value = raw
            result.fields[name] = raw
            result.issues.append(DocumentValidationIssue(field=name, code="TYPE_ERROR", message=str(exc)[:500]))
            result.review_fields.append(name)
        if selected.confidence < low_confidence_threshold:
            result.issues.append(DocumentValidationIssue(field=name, code="LOW_CONFIDENCE", message="Field confidence is below the client review threshold", severity="warning"))
            result.review_fields.append(name)
        result.evidence[name] = evidence

    result.issues.extend(_cross_field_issues(result.fields, schema.cross_field_rules))
    for label in sorted(unmapped):
        result.issues.append(DocumentValidationIssue(code="UNMAPPED_LABEL", message=f"Extracted label {label!r} has no approved canonical mapping", severity="warning"))
    result.review_fields = sorted(set(result.review_fields) | {item.field for item in result.issues if item.field})
    confidences = [item.confidence for item in result.evidence.values()]
    result.confidence = sum(confidences) / len(confidences) if confidences else 0.0
    return result


def validate_canonical_values(
    values: dict[str, Any], schema: DocumentSchema,
    profile: DocumentMappingProfile | None,
) -> tuple[dict[str, Any], list[DocumentValidationIssue]]:
    unknown = set(values) - set(_definition_map(schema))
    if unknown:
        raise ValueError(f"Unknown canonical fields: {sorted(unknown)}")
    definitions = _definition_map(schema)
    normalized: dict[str, Any] = {}
    issues: list[DocumentValidationIssue] = []
    required = set(profile.required_fields if profile else [])
    date_formats = profile.date_formats if profile else []
    for name, definition in definitions.items():
        value = values.get(name)
        if value in (None, ""):
            if definition.required or name in required:
                issues.append(DocumentValidationIssue(field=name, code="REQUIRED", message="Required canonical field is missing"))
            continue
        try:
            value = _normalize_scalar(value, definition, date_formats)
            normalized[name] = value
            issue = _validate_scalar(value, definition)
            if issue:
                issues.append(issue)
        except (ValueError, TypeError, InvalidOperation) as exc:
            normalized[name] = value
            issues.append(DocumentValidationIssue(field=name, code="TYPE_ERROR", message=str(exc)[:500]))
    issues.extend(_cross_field_issues(normalized, schema.cross_field_rules))
    return normalized, issues
