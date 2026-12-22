"""Validate that docs/openapi.yaml stays in sync with the library's models and endpoints."""

import types
import typing
from enum import Enum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel
from pydantic.fields import FieldInfo

from advocu.models import READ_DATA_MODELS
from advocu.models import READ_ONLY_ACTIVITY_TYPES
from advocu.models import WRITE_MODELS
from advocu.models import Activity
from advocu.models import ActivityType
from advocu.models import ContentType
from advocu.models import DraftCreated
from advocu.models import EventFormat
from advocu.models import InteractionFormat
from advocu.models import InteractionType
from advocu.models import ProductFeedbackContentType
from advocu.models import SignificanceType
from advocu.models import WritableActivityType

OPENAPI_PATH = Path(__file__).parent.parent / "docs" / "openapi.yaml"

MODEL_ENUMS: tuple[type[Enum], ...] = (
    ActivityType,
    ContentType,
    EventFormat,
    InteractionFormat,
    InteractionType,
    ProductFeedbackContentType,
    SignificanceType,
)

# Write-model constraints enforced in custom validators rather than Field(...) metadata.
CUSTOM_VALIDATOR_CONSTRAINTS: dict[str, dict[str, int]] = {
    "activityUrl": {"maxLength": 500},
}


def _load_spec() -> dict[str, Any]:
    return yaml.safe_load(OPENAPI_PATH.read_text(encoding="utf-8"))


def _resolve_schema(schemas: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in schema:
        ref = schema["$ref"]
        prefix = "#/components/schemas/"
        assert ref.startswith(prefix), f"Unexpected $ref: {ref}"
        schema = schemas[ref.removeprefix(prefix)]
    return schema


def _resolve_properties(schemas: dict[str, Any], schema: dict[str, Any]) -> dict[str, dict[str, Any]]:
    resolved = _resolve_schema(schemas, schema)
    props: dict[str, dict[str, Any]] = {}
    for branch in resolved.get("allOf", ()):
        props.update(_resolve_properties(schemas, branch))
    props.update(resolved.get("properties", {}))
    return props


def _wire_fields(model_cls: type[BaseModel]) -> dict[str, FieldInfo]:
    return {info.alias or name: info for name, info in model_cls.model_fields.items()}


def _annotation_members(annotation: Any) -> tuple[Any, ...]:
    origin = typing.get_origin(annotation)
    if origin in (typing.Union, types.UnionType):
        return tuple(arg for arg in typing.get_args(annotation) if arg is not type(None))
    return (annotation,)


def _extract_model_type(annotation: Any) -> type[BaseModel] | None:
    for arg in _annotation_members(annotation):
        if isinstance(arg, type) and issubclass(arg, BaseModel):
            return arg
    return None


def _extract_enum_type(annotation: Any) -> type[Enum] | None:
    for arg in _annotation_members(annotation):
        if isinstance(arg, type) and issubclass(arg, Enum):
            return arg
    return None


def _pydantic_constraints(field_info: FieldInfo) -> dict[str, int]:
    found: dict[str, int] = {}
    for meta in field_info.metadata:
        if hasattr(meta, "min_length") and meta.min_length is not None:
            found["minLength"] = meta.min_length
        if hasattr(meta, "max_length") and meta.max_length is not None:
            found["maxLength"] = meta.max_length
        if hasattr(meta, "ge") and meta.ge is not None:
            found["minimum"] = meta.ge
    return found


def _spec_constraints(prop_schema: dict[str, Any]) -> dict[str, int]:
    return {key: prop_schema[key] for key in ("minLength", "maxLength", "minimum") if key in prop_schema}


def test_openapi_spec_covers_all_endpoints_and_activity_types():
    spec = _load_spec()
    assert spec["openapi"] == "3.1.0"
    paths = spec["paths"]

    get_activities = paths["/activities"]["get"]
    assert get_activities["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ActivityPage"
    }

    patch_activity = paths["/activities/{activityId}"]["patch"]
    patch_body = patch_activity["requestBody"]["content"]["application/json"]["schema"]
    assert patch_body["required"] == ["data"]
    assert patch_body["properties"]["data"] == {"$ref": "#/components/schemas/ActivityWriteData"}
    assert patch_activity["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/Activity"
    }

    for writable in WritableActivityType:
        draft_path = f"/activity-drafts/{writable.value}"
        assert draft_path in paths and "post" in paths[draft_path], draft_path
        post_op = paths[draft_path]["post"]
        expected_model = WRITE_MODELS[writable].__name__
        assert post_op["requestBody"]["content"]["application/json"]["schema"] == {
            "$ref": f"#/components/schemas/{expected_model}"
        }
        assert post_op["responses"]["201"] == {"$ref": "#/components/responses/DraftCreated"}

    for ro_type in READ_ONLY_ACTIVITY_TYPES:
        assert f"/activity-drafts/{ro_type}" not in paths


def test_openapi_enums_match_model_enums():
    schemas = _load_spec()["components"]["schemas"]
    for enum_cls in MODEL_ENUMS:
        assert enum_cls.__name__ in schemas
        assert schemas[enum_cls.__name__]["enum"] == [member.value for member in enum_cls]


def test_openapi_top_level_response_models_match_pydantic():
    schemas = _load_spec()["components"]["schemas"]

    activity_schema = schemas["Activity"]
    activity_fields = _wire_fields(Activity)
    assert set(activity_schema["properties"]) == set(activity_fields)
    expected_required = {name for name, info in activity_fields.items() if info.is_required()}
    assert set(activity_schema["required"]) == expected_required

    data_refs = {branch["$ref"] for branch in activity_schema["properties"]["data"]["anyOf"]}
    expected_data_refs = {f"#/components/schemas/{cls.__name__}" for cls in READ_DATA_MODELS.values()}
    assert data_refs == expected_data_refs

    page_schema = schemas["ActivityPage"]
    assert page_schema["required"] == ["content"]
    assert page_schema["properties"]["content"]["items"] == {"$ref": "#/components/schemas/Activity"}

    draft_schema = schemas["DraftCreated"]
    draft_fields = _wire_fields(DraftCreated)
    assert set(draft_schema["properties"]) == set(draft_fields)
    assert set(draft_schema["required"]) == set(draft_fields)


def test_openapi_read_models_match_pydantic():
    schemas = _load_spec()["components"]["schemas"]

    for activity_type, model_cls in READ_DATA_MODELS.items():
        schema_name = model_cls.__name__
        assert schema_name in schemas, f"Missing read schema for {activity_type}: {schema_name}"
        spec_props = _resolve_properties(schemas, schemas[schema_name])
        model_fields = _wire_fields(model_cls)
        assert set(spec_props) == set(model_fields), f"Field mismatch on {schema_name}"

        for field_name, field_info in model_fields.items():
            prop = spec_props[field_name]
            enum_cls = _extract_enum_type(field_info.annotation)
            if enum_cls is not None:
                assert prop == {"$ref": f"#/components/schemas/{enum_cls.__name__}"}, (
                    f"{schema_name}.{field_name} should reference {enum_cls.__name__}"
                )

            nested_cls = _extract_model_type(field_info.annotation)
            if nested_cls is not None:
                nested_spec_props = _resolve_properties(schemas, prop)
                nested_model_fields = _wire_fields(nested_cls)
                assert set(nested_spec_props) == set(nested_model_fields), (
                    f"Nested field mismatch on {schema_name}.{field_name} ({nested_cls.__name__})"
                )


def test_openapi_write_models_match_pydantic():
    schemas = _load_spec()["components"]["schemas"]

    write_union_refs = {branch["$ref"] for branch in schemas["ActivityWriteData"]["anyOf"]}
    expected_write_refs = {f"#/components/schemas/{cls.__name__}" for cls in WRITE_MODELS.values()}
    assert write_union_refs == expected_write_refs

    for writable, model_cls in WRITE_MODELS.items():
        schema_name = model_cls.__name__
        assert schema_name in schemas, f"Missing write schema for {writable.value}: {schema_name}"
        resolved_schema = _resolve_schema(schemas, schemas[schema_name])
        assert resolved_schema.get("unevaluatedProperties") is False, (
            f"{schema_name} should forbid unknown properties with unevaluatedProperties: false"
        )

        spec_props = _resolve_properties(schemas, schemas[schema_name])
        model_fields = _wire_fields(model_cls)
        assert set(spec_props) == set(model_fields), f"Field mismatch on {schema_name}"

        for field_name, field_info in model_fields.items():
            prop = spec_props[field_name]
            enum_cls = _extract_enum_type(field_info.annotation)
            if enum_cls is not None:
                assert prop == {"$ref": f"#/components/schemas/{enum_cls.__name__}"}, (
                    f"{schema_name}.{field_name} should reference {enum_cls.__name__}"
                )

            expected_constraints = {
                **CUSTOM_VALIDATOR_CONSTRAINTS.get(field_name, {}),
                **_pydantic_constraints(field_info),
            }
            assert _spec_constraints(prop) == expected_constraints, f"Constraint mismatch on {schema_name}.{field_name}"

            nested_cls = _extract_model_type(field_info.annotation)
            if nested_cls is not None:
                assert prop.get("additionalProperties") is False, (
                    f"{schema_name}.{field_name} should set additionalProperties: false"
                )
                nested_spec_props = _resolve_properties(schemas, prop)
                nested_model_fields = _wire_fields(nested_cls)
                assert set(nested_spec_props) == set(nested_model_fields), (
                    f"Nested field mismatch on {schema_name}.{field_name} ({nested_cls.__name__})"
                )
                for nested_name, nested_info in nested_model_fields.items():
                    assert _spec_constraints(nested_spec_props[nested_name]) == _pydantic_constraints(nested_info), (
                        f"Constraint mismatch on {schema_name}.{field_name}.{nested_name}"
                    )
