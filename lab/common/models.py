from __future__ import annotations

from pydantic import BaseModel, Field


class OrderItem(BaseModel):
    sku: str = Field(pattern=r"^SKU-\d{3}$")
    quantity: int = Field(ge=1, le=10)


class OrderRequest(BaseModel):
    customerId: str = Field(min_length=3, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    items: list[OrderItem] = Field(min_length=1, max_length=5)
