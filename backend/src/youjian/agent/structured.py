"""Build portable strict schemas for model responses and tool arguments."""

import json
from typing import Any

from pydantic import BaseModel

from youjian.providers.chat import JsonSchemaFormat


def strict_model_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Use the common OpenAI and Ark subset while keeping local value validation."""
    schema = model.model_json_schema()
    _prepare_schema(schema)
    return schema


def _prepare_schema(schema: dict[str, Any]) -> None:
    # These Pydantic keywords include constraints outside Ark's strict subset.
    for key in (
        "title",
        "default",
        "format",
        "pattern",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
    ):
        schema.pop(key, None)
    if schema.get("type") == "object":
        properties = schema.setdefault("properties", {})
        schema["required"] = list(properties)
        schema["additionalProperties"] = False
    for key in ("$defs", "properties"):
        for subschema in schema.get(key, {}).values():
            _prepare_schema(subschema)
    for key in ("anyOf", "allOf", "oneOf", "prefixItems"):
        for subschema in schema.get(key, []):
            _prepare_schema(subschema)
    if isinstance(items := schema.get("items"), dict):
        _prepare_schema(items)


def strict_response_format(name: str, model: type[BaseModel]) -> JsonSchemaFormat:
    """Use the same explicit format in both SDKs."""
    return {
        "type": "json_schema",
        "json_schema": {"name": name, "strict": True, "schema": strict_model_schema(model)},
    }


def json_object(text: str) -> dict[str, Any] | None:
    """Accept a single JSON object as returned by a strict response."""
    try:
        result = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return result if isinstance(result, dict) else None
