"""Strict Pydantic v2 request/response schemas for CDDE MVP v2.0."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class RoleSwitchIn(BaseModel):
    role: Literal["plant_scheduler", "plant_supervisor", "commercial_rep", "review_committee"]


class DemandIn(BaseModel):
    demand_id: str | None = Field(default=None, max_length=40)
    demand_type: Literal["Internal", "External"] = "External"
    customer_name: str = Field(default="", max_length=200)
    project_name: str = Field(default="", max_length=200)
    plant: str = Field(default="Plant 02", max_length=80)
    product: str = Field(default="AAC Block", max_length=80)
    quantity: float = Field(gt=0, le=1_000_000)
    min_commitment: float = Field(default=0, ge=0)
    min_batch_size: float = Field(default=0, ge=0)
    required_date: str
    latest_date: str | None = None
    margin_per_unit: float = Field(default=0, ge=-10000, le=100000)
    production_cost: float = Field(default=180, ge=0)
    operational_penalty: float = Field(default=0, ge=0)
    programme_days: float = Field(default=0, ge=0, le=365)
    programme_cost_per_day: float = Field(default=0, ge=0, le=10_000_000)
    programme_mode: Literal["proportional", "threshold"] = "proportional"
    critical_fulfilment_pct: float = Field(default=90.0, gt=0, le=100)
    contractual_priority: float = Field(default=50.0, ge=0, le=100)
    urgency_score: float = Field(default=50.0, ge=0, le=100)
    confidence: Literal["Firm", "Probable", "Forecast"] = "Firm"
    status: Literal["Open", "Partial", "Allocated", "Deferred", "Closed"] = "Open"
    source_type: str = Field(default="Manual", max_length=50)
    source_reference: str = Field(default="", max_length=250)

    @field_validator("required_date")
    @classmethod
    def validate_required_date(cls, v: str) -> str:
        date.fromisoformat(v)
        return v

    @field_validator("latest_date")
    @classmethod
    def validate_latest_date(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return None
        date.fromisoformat(v)
        return v

    @model_validator(mode="after")
    def validate_cross_fields(self) -> DemandIn:
        if self.latest_date and self.latest_date < self.required_date:
            raise ValueError("latest_date cannot be earlier than required_date")
        if self.min_commitment > self.quantity:
            raise ValueError("min_commitment cannot exceed quantity")
        if self.min_batch_size > self.quantity:
            raise ValueError("min_batch_size cannot exceed quantity")
        return self


class CapacityUpdateIn(BaseModel):
    theoretical: float | None = Field(default=None, ge=0)
    maintenance: float | None = Field(default=None, ge=0)
    downtime: float | None = Field(default=None, ge=0)
    changeover: float | None = Field(default=None, ge=0)
    committed: float | None = Field(default=None, ge=0)
    stock_on_hand: float | None = Field(default=None, ge=0)


class CapacityCreateIn(BaseModel):
    plant: str
    product: str
    production_date: str
    theoretical: float = Field(ge=0)
    maintenance: float = Field(default=0, ge=0)
    downtime: float = Field(default=0, ge=0)
    changeover: float = Field(default=0, ge=0)
    committed: float = Field(default=0, ge=0)
    stock_on_hand: float = Field(default=0, ge=0)

    @field_validator("production_date")
    @classmethod
    def validate_prod_date(cls, v: str) -> str:
        date.fromisoformat(v)
        return v


class AllocationRunIn(BaseModel):
    plant: str = "Plant 02"
    product: str | None = None
    production_date: str | None = None
    programme_mode: Literal["auto", "proportional", "threshold"] = "auto"
    enforce_forecast_cap: bool = True
    enforce_min_batch: bool = True
    enforce_min_commitment: bool = True


class ApproveAllocationIn(BaseModel):
    plant: str = "Plant 02"
    product: str | None = None
    production_date: str | None = None
    user: str = "demo-supervisor"


class OverrideIn(BaseModel):
    demand_id: str
    actual: float = Field(ge=0)
    reason: str = Field(default="", max_length=500)
    user: str = Field(default="demo-supervisor", max_length=100)
    plant: str = "Plant 02"
    product: str | None = None
    production_date: str | None = None
    allow_over_capacity: bool = False


class ReviewResolutionIn(BaseModel):
    decision: Literal["Approved", "Reverted", "Escalated"]
    notes: str = Field(min_length=3, max_length=500)
    reviewer: str = Field(default="review-committee", max_length=100)


class ScenarioIn(BaseModel):
    name: str = Field(default="Custom What-If Scenario", max_length=120)
    plant: str = "Plant 02"
    product: str | None = None
    production_date: str | None = None
    allocations: dict[str, float]
    created_by: str = "demo-supervisor"
    programme_mode: Literal["auto", "proportional", "threshold"] = "auto"

    @field_validator("allocations")
    @classmethod
    def validate_non_negative(cls, v: dict[str, float]) -> dict[str, float]:
        for k, q in v.items():
            if q < 0:
                raise ValueError(f"Allocation for {k} cannot be negative ({q})")
        return v


class RuleUpdateIn(BaseModel):
    value: float


class KpiUpdateIn(BaseModel):
    before_val: float | None = None
    pilot_val: float | None = None


class AIExtractIn(BaseModel):
    text: str = Field(min_length=1, max_length=5000)
    source_type: str = Field(default="WhatsApp", max_length=40)
    default_plant: str = Field(default="Plant 02", max_length=80)


class AIReviewIn(BaseModel):
    action: Literal["approve", "edit", "reject"]
    user: str = Field(default="demo-scheduler", max_length=100)
    edits: dict | None = None


class ImportCommitIn(BaseModel):
    rows: list[dict]
