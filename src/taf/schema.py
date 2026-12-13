"""Machine-readable envelope and typed reference rules, generated from the runtime registry."""

from .model import COMMON, FIELDS, LISTS, PREFIX, REFS, STATUS


def record_schema():
    variants = []
    for kind, fields in FIELDS.items():
        props = {k: {} for k in sorted(COMMON | fields)}
        props.update(
            id={"type": "string", "pattern": "^" + PREFIX[kind] + "-[0-9]{3,}$"},
            type={"const": kind},
            status={"enum": sorted(STATUS[kind])},
            title={"type": "string", "pattern": r"\S"},
            record_version={"type": "integer", "minimum": 1},
            metadata={"type": "object"},
            transition_history={"type": "array"},
        )
        for attr in ("created_at", "updated_at"):
            props[attr] = {"type": "string", "format": "date-time"}
        for key in LISTS.get(kind, ()):
            props[key] = {"type": "array"}
        for key, allowed in REFS.get(kind, {}).items():
            entry = {
                "type": "string",
                "pattern": "^(" + "|".join(sorted(PREFIX[k] for k in allowed)) + ")-[0-9]{3,}$",
            }
            props[key] = (
                {"type": "array", "items": entry}
                if key in LISTS.get(kind, ())
                else {"anyOf": [entry, {"type": "null"}]}
            )
        variants.append(
            {
                "type": "object",
                "properties": props,
                "additionalProperties": False,
                "required": ["id", "type", "status", "record_version", "title", "created_at", "updated_at"],
            }
        )
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "TAF Core stored record envelope",
        "description": "Envelope, field inventory and typed IDs. Use taf validate for domain, lifecycle and cross-record checks.",
        "oneOf": variants,
    }
