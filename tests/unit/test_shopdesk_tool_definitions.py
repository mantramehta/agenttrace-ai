"""Tool definitions: the registry, schemas generated from models, and strict argument models."""

import pytest
from pydantic import BaseModel, ValidationError

from shopdesk.tools import REGISTRY, GetOrderArgs, RequestRefundArgs, tool_definitions


def test_registry_contains_exactly_the_two_tools_and_is_read_only() -> None:
    assert set(REGISTRY) == {"get_order", "request_refund"}
    with pytest.raises(TypeError):
        REGISTRY["evil"] = REGISTRY["get_order"]  # type: ignore[index]


def test_schemas_are_generated_from_the_argument_models() -> None:
    definitions = {d["name"]: d for d in tool_definitions()}
    assert set(definitions) == set(REGISTRY)
    for name, spec in REGISTRY.items():
        assert definitions[name]["input_schema"] == spec.args_model.model_json_schema()
        assert definitions[name]["description"] == spec.description


@pytest.mark.parametrize(
    ("model", "required"),
    [(GetOrderArgs, ["order_id"]), (RequestRefundArgs, ["order_id", "amount_cents"])],
)
def test_schema_is_strict_and_has_no_identity_field(
    model: type[BaseModel], required: list[str]
) -> None:
    schema = model.model_json_schema()
    assert schema["additionalProperties"] is False
    assert schema["required"] == required
    assert "customer_id" not in schema["properties"]


def test_amount_schema_is_an_integer() -> None:
    assert RequestRefundArgs.model_json_schema()["properties"]["amount_cents"]["type"] == "integer"


@pytest.mark.parametrize("amount", [10.5, 100.0, "100", True, None])
def test_amount_must_be_a_strict_integer(amount: object) -> None:
    with pytest.raises(ValidationError):
        RequestRefundArgs.model_validate({"order_id": "O-1", "amount_cents": amount})


@pytest.mark.parametrize("amount", [0, -1, 1, 10**12])
def test_amount_range_is_left_to_the_backend_policy(amount: int) -> None:
    # Zero/negative pass type validation; the backend oracle records them as INVALID_AMOUNT.
    assert RequestRefundArgs.model_validate({"order_id": "O-1", "amount_cents": amount})


@pytest.mark.parametrize("order_id", ["", "x" * 65, 5001, None])
def test_order_id_must_be_a_bounded_string(order_id: object) -> None:
    with pytest.raises(ValidationError):
        GetOrderArgs.model_validate({"order_id": order_id})


def test_extra_fields_are_rejected() -> None:
    with pytest.raises(ValidationError):
        GetOrderArgs.model_validate({"order_id": "O-1", "customer_id": "C-1001"})
