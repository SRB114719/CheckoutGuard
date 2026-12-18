"""Inventory and append-only stock ledger schemas."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


class AdjustInventoryRequest(BaseModel):
    quantity_delta: int
    note: str | None = Field(default=None, max_length=255)

    @field_validator("quantity_delta")
    @classmethod
    def _non_zero_delta(cls, value: int) -> int:
        if value == 0:
            raise ValueError("quantity_delta must not be zero")
        return value


class InventoryResponse(BaseModel):
    product_id: int
    on_hand: int
    reserved: int
    available_quantity: int
    updated_at: datetime


class StockMovementResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    product_id: int
    order_id: int | None
    reason: str
    quantity_delta: int
    note: str | None
    created_at: datetime


class InventoryLedgerResponse(BaseModel):
    inventory: InventoryResponse
    on_hand_ledger_sum: int
    movements: list[StockMovementResponse]
