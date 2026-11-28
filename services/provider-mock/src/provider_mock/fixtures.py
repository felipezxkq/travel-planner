"""Loads and validates the fixture data file (``fixtures.json``)."""

from __future__ import annotations

import json
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from provider_mock.money import amount_to_cents
from provider_mock.timeutil import parse_utc_offset

Category = Literal["transport", "accommodation", "activity"]


def _check_amount(value: str) -> str:
    amount_to_cents(value)
    return value


def _check_offset(value: str) -> str:
    parse_utc_offset(value)
    return value


def _check_instant(value: str) -> str:
    if datetime.fromisoformat(value).tzinfo is None:
        raise ValueError("instant must carry a UTC offset")
    return value


class _FixtureModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class LocationFixture(_FixtureModel):
    name: str = Field(min_length=1)
    utc_offset: Annotated[str, AfterValidator(_check_offset)] = Field(alias="utcOffset")


class SupplierFixture(_FixtureModel):
    id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1)
    categories: tuple[Category, ...] = Field(min_length=1, strict=False)


class OfferFixture(_FixtureModel):
    id: str = Field(min_length=1, max_length=128)
    provider_id: str = Field(alias="providerId")
    category: Category
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    origin: str | None = None
    destination: str = Field(min_length=1)
    starts_at: Annotated[str, AfterValidator(_check_instant)] = Field(alias="startsAt")
    ends_at: Annotated[str, AfterValidator(_check_instant)] = Field(alias="endsAt")
    travelers: int = Field(ge=1, le=20)
    price: Annotated[str, AfterValidator(_check_amount)]
    available: bool = True
    restrictions: tuple[str, ...] = Field(default=(), strict=False)

    @model_validator(mode="after")
    def _check_schedule(self) -> Self:
        if datetime.fromisoformat(self.ends_at) <= datetime.fromisoformat(self.starts_at):
            raise ValueError(f"{self.id}: endsAt must be later than startsAt")
        if self.category == "transport" and self.origin is None:
            raise ValueError(f"{self.id}: transport offers need an origin")
        return self


class FixtureSet(_FixtureModel):
    locations: tuple[LocationFixture, ...] = Field(strict=False)
    suppliers: tuple[SupplierFixture, ...] = Field(strict=False)
    offers: tuple[OfferFixture, ...] = Field(strict=False)

    @model_validator(mode="after")
    def _check_references(self) -> Self:
        locations = {location.name for location in self.locations}
        if len(locations) != len(self.locations):
            raise ValueError("duplicate location name")
        suppliers = {supplier.id: supplier for supplier in self.suppliers}
        if len(suppliers) != len(self.suppliers):
            raise ValueError("duplicate supplier id")
        seen: set[str] = set()
        for offer in self.offers:
            if offer.id in seen:
                raise ValueError(f"duplicate offer id {offer.id}")
            seen.add(offer.id)
            supplier = suppliers.get(offer.provider_id)
            if supplier is None:
                raise ValueError(f"{offer.id}: unknown supplier {offer.provider_id}")
            if offer.category not in supplier.categories:
                raise ValueError(f"{offer.id}: {supplier.id} does not serve {offer.category}")
            if offer.destination not in locations:
                raise ValueError(f"{offer.id}: unknown destination {offer.destination}")
            if offer.origin is not None and offer.origin not in locations:
                raise ValueError(f"{offer.id}: unknown origin {offer.origin}")
        return self

    def utc_offset_of(self, location: str) -> str:
        for candidate in self.locations:
            if candidate.name == location:
                return candidate.utc_offset
        raise KeyError(location)


def load_fixtures(path: Path | None = None) -> FixtureSet:
    """Read fixtures from ``path`` or, by default, from the packaged ``fixtures.json``."""
    if path is None:
        text = resources.files("provider_mock").joinpath("fixtures.json").read_text("utf-8")
    else:
        text = path.read_text("utf-8")
    return FixtureSet.model_validate(json.loads(text))
