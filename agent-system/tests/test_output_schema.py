"""Strict-output contract regression checks; no SDK process or network."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from orchestrator.models import Draft, Research, Review
from orchestrator.output_schema import protocol_schema_checks, strict_output_schema
from orchestrator.patching import DraftPatch
from orchestrator.segmented import DraftPart


class OutputSchemaTests(unittest.TestCase):
    def assert_strict_nodes(self, node):
        self.assertNotIn("default", node)
        if node.get("type") == "object":
            self.assertIs(node["additionalProperties"], False)
            self.assertEqual(set(node["required"]), set(node["properties"]))
        for keyword in ("properties", "$defs", "definitions"):
            for child in node.get(keyword, {}).values():
                self.assert_strict_nodes(child)
        if "items" in node:
            self.assert_strict_nodes(node["items"])
        for child in node.get("anyOf", []):
            self.assert_strict_nodes(child)

    def test_all_five_model_formats_meet_the_strict_output_contract(self):
        for model in (Research, Draft, Review, DraftPart, DraftPatch):
            with self.subTest(model=model.__name__):
                original = model.model_json_schema()
                before = deepcopy(original)
                sent = strict_output_schema(original)
                self.assert_strict_nodes(sent)
                self.assertEqual(original, before)
                self.assertEqual(strict_output_schema(sent), sent)
        self.assertEqual(protocol_schema_checks(), {
            "Research": True, "Draft": True, "Review": True, "DraftPart": True, "DraftPatch": True})

    def test_nullable_defaults_arrays_and_named_default_properties_keep_their_types(self):
        schema = {"type": "object", "properties": {
            "default": {"type": "string", "default": "default", "minLength": 1},
            "choice": {"anyOf": [{"type": "null"}, {"$ref": "#/$defs/Choice"}], "default": None},
            "rows": {"type": "array", "maxItems": 3, "items": {
                "type": "object", "properties": {"count": {"type": "integer", "minimum": 1, "default": 1}}}},
        }, "$defs": {"Choice": {"type": "object", "properties": {
            "kind": {"type": "string", "enum": ["a", "b"], "default": "a"}}}}}
        sent = strict_output_schema(schema)
        self.assert_strict_nodes(sent)
        self.assertIn("default", sent["required"])
        self.assertEqual(sent["properties"]["default"], {"type": "string", "minLength": 1})
        self.assertEqual(sent["properties"]["choice"]["anyOf"], schema["properties"]["choice"]["anyOf"])
        self.assertEqual(sent["properties"]["rows"]["maxItems"], 3)
        self.assertEqual(sent["properties"]["rows"]["items"]["properties"]["count"]["minimum"], 1)
        self.assertEqual(sent["$defs"]["Choice"]["properties"]["kind"]["enum"], ["a", "b"])

    def test_protocol_limits_and_legacy_review_defaults_are_unchanged(self):
        part = strict_output_schema(DraftPart.model_json_schema())
        self.assertEqual(part["properties"]["index"], DraftPart.model_json_schema()["properties"]["index"])
        review = strict_output_schema(Review.model_json_schema())
        self.assertEqual(review["$defs"]["Finding"]["properties"]["severity"],
                         Review.model_json_schema()["$defs"]["Finding"]["properties"]["severity"])
        legacy = {"reviewed_version": 1, "questions": [], "findings": [{
            "id": "R1", "severity": "major", "blocking": True, "claim": "Synthetic issue",
            "evidence": [{"path": "source.txt", "symbol": "", "revision": "synthetic",
                          "observation": "Synthetic evidence"}], "impact": "Ambiguity",
            "requested_change": "Clarify", "status": "open", "draft_anchor": "AC.1"}]}
        self.assertEqual(Review.model_validate(legacy).findings[0].category, "requirements")

    def test_incompatible_schemas_fail_instead_of_silently_discarding_fields(self):
        invalid = [None, {}, {"type": "array"},
                   {"type": "object", "additionalProperties": True},
                   {"type": "object", "additionalProperties": {"type": "string"}},
                   {"type": "object", "properties": [], "required": []},
                   {"type": "object", "properties": {}, "required": ["missing"]},
                   {"type": "object", "properties": {"item": {"allOf": [{"type": "string"}]}}},
                   {"type": "object", "properties": {"item": {"anyOf": []}}}]
        for schema in invalid:
            with self.subTest(schema=schema), self.assertRaises(ValueError):
                strict_output_schema(schema)

    def test_preflight_names_the_incompatible_protocol_without_calling_model(self):
        with patch.object(Review, "model_json_schema", return_value={"type": "object", "additionalProperties": True}):
            checks = protocol_schema_checks()
        self.assertIs(checks["Review"], False)
        self.assertTrue(all(ok for name, ok in checks.items() if name != "Review"))


if __name__ == "__main__":
    unittest.main()
