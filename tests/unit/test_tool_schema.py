"""Tests for client tool argument validation."""

import pytest

from acpbox.tool_schema import validate_tool_arguments, validate_tool_schema


@pytest.mark.parametrize("keyword,valid,invalid", [
    ("minimum", 1, 0), ("maximum", 1, 2), ("exclusiveMinimum", 2, 1),
])
def test_numeric_boundaries_are_enforced(keyword, valid, invalid):
    """Numeric limits in client definitions are applied to generated arguments."""
    schema = {"type": "object", "properties": {"value": {"type": "integer", keyword: 1}}}
    validate_tool_arguments(schema, {"value": valid})
    with pytest.raises(ValueError):
        validate_tool_arguments(schema, {"value": invalid})


def test_valid_schema_is_accepted_without_generating_arguments():
    """A schema with required fields can be checked before an agent turn."""
    validate_tool_schema({"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]})


def test_unsafe_schema_is_rejected_before_an_agent_turn():
    """An unsupported schema is rejected without requiring model output."""
    with pytest.raises(ValueError):
        validate_tool_schema({"type": "object", "properties": {"path": {"$ref": "https://example.com"}}})


def test_supported_nested_schema_accepts_valid_arguments():
    """A supported schema accepts arguments matching its constraints."""
    schema = {"type": "object", "properties": {"name": {"type": "string", "minLength": 1}}, "required": ["name"]}
    validate_tool_arguments(schema, {"name": "valid"})


@pytest.mark.parametrize("arguments", [{}, {"name": ""}, {"name": 42}])
def test_schema_rejects_invalid_arguments(arguments):
    """Invalid arguments fail rather than becoming executable calls."""
    schema = {"type": "object", "properties": {"name": {"type": "string", "minLength": 1}}, "required": ["name"]}
    with pytest.raises(ValueError):
        validate_tool_arguments(schema, arguments)


@pytest.mark.parametrize("keyword", ["$ref", "pattern", "unknown"])
def test_schema_rejects_unapproved_keywords(keyword):
    """Unsupported schema keywords are never silently ignored."""
    with pytest.raises(ValueError):
        validate_tool_arguments({"type": "object", keyword: "example"}, {})


def test_anyof_and_additional_properties_are_validated():
    """Cline-style nullable fields and additional properties retain their semantics."""
    schema = {"type": "object", "properties": {"path": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
              "additionalProperties": False}
    validate_tool_arguments(schema, {"path": None})
    with pytest.raises(ValueError):
        validate_tool_arguments(schema, {"path": 1})
    with pytest.raises(ValueError):
        validate_tool_arguments(schema, {"extra": True})


def test_property_names_and_default_are_not_schema_keywords():
    """Property names and default values do not bypass or trigger keyword checks."""
    schema = {"type": "object", "properties": {"$ref": {"type": "string", "default": {"$ref": "x"}}}}
    arguments = {}
    validate_tool_arguments(schema, arguments)
    assert arguments == {}
    validate_tool_arguments(schema, {"$ref": "value", "extra": True})


@pytest.mark.parametrize("schema", [
    {"type": "object", "$schema": "https://example.com/schema"},
    {"type": "object", "properties": {"x": {"$ref": "https://example.com/schema"}}},
    {"type": "object", "properties": {"x": {"type": "string", "minLength": -1}}},
    {"type": "object", "anyOf": [{}] * 9},
])
def test_invalid_or_unsafe_schema_is_rejected(schema):
    """Invalid dialects, remote references and excessive branches are rejected."""
    with pytest.raises(ValueError):
        validate_tool_arguments(schema, {})


def test_argument_validation_errors_do_not_include_values():
    """Validation errors do not disclose argument values."""
    with pytest.raises(ValueError) as error:
        validate_tool_arguments({"type": "object", "additionalProperties": False}, {"secret": "private"})
    assert "private" not in str(error.value)
