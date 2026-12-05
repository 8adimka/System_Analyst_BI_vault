"""Prepare protocol schemas for strict model output, without changing stored data."""
from copy import deepcopy
from typing import Any


def strict_output_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Require explicit fields, including defaults retained for legacy records.

    Walk schema positions only: a property named ``default`` is user data, not
    a schema annotation. Keep types, nullability, references and constraints.
    Open dictionaries cannot be represented by this fixed-field protocol.
    """
    if not isinstance(schema, dict) or schema.get("type") != "object" or "anyOf" in schema:
        raise ValueError("Output schema root must be an object")
    result = deepcopy(schema)

    def visit(node):
        if not isinstance(node, dict):
            raise ValueError("Output subschema must be an object")
        node.pop("default", None)
        if node.get("type") == "object" or "properties" in node:
            properties = node.setdefault("properties", {})
            if not isinstance(properties, dict):
                raise ValueError("Output schema properties must be an object")
            if node.get("additionalProperties", False) is not False:
                raise ValueError("Output schema cannot contain open dictionaries")
            required = node.get("required", [])
            if (not isinstance(required, list) or
                    any(not isinstance(key, str) or key not in properties for key in required)):
                raise ValueError("Output schema required must refer to declared properties")
            node["required"] = list(properties)
            node["additionalProperties"] = False
        for keyword in ("properties", "$defs", "definitions"):
            children = node.get(keyword, {})
            if not isinstance(children, dict):
                raise ValueError("Output schema definitions must be an object")
            for child in children.values():
                visit(child)
        if "items" in node:
            visit(node["items"])
        if "anyOf" in node:
            choices = node["anyOf"]
            if not isinstance(choices, list) or not choices:
                raise ValueError("Output schema anyOf must contain alternatives")
            for child in choices:
                visit(child)
        # These compositions are outside the strict-output subset used here.
        if any(key in node for key in ("allOf", "oneOf", "not", "if", "then", "else",
                                       "dependentRequired", "dependentSchemas", "patternProperties")):
            raise ValueError("Unsupported output schema composition")

    visit(result)
    return result


def protocol_schema_checks() -> dict[str, bool]:
    """Preflight every model-facing format before starting an expensive run."""
    from .models import Draft, Research, Review
    from .patching import DraftPatch
    from .segmented import DraftPart

    checks = {}
    for model in (Research, Draft, Review, DraftPart, DraftPatch):
        try:
            strict_output_schema(model.model_json_schema())
        except ValueError:
            checks[model.__name__] = False
        else:
            checks[model.__name__] = True
    return checks
