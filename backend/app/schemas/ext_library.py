"""Request and response shapes of ``/api/ext/v2/library`` (and, later, MCP)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, ClassVar, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.models.enums import BlobFormat
from app.schemas.library import ModelCategoryOut, _validate_metadata


def _no_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("NUL characters are not allowed")
    return value


Text = Annotated[str, AfterValidator(_no_nul)]
Name = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=200),
    AfterValidator(_no_nul),
]
TagName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
    AfterValidator(_no_nul),
]


class _ModelFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: Annotated[Text, Field(max_length=20000)] | None = None
    category_id: int | None = None
    metadata: dict[Text, Text] | None = None

    @field_validator("metadata")
    @classmethod
    def _check_metadata(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        return _validate_metadata(value)


class LibraryModelCreate(_ModelFields):
    field_docs: ClassVar[dict[str, str]] = {
        "name": "Model name.",
        "description": "Model description.",
        "category_id": "A category id, from the category list.",
        "metadata": "Your own key and value pairs, at most 50.",
        "tags": "Tag names; new ones are created.",
    }
    name: Name
    tags: list[TagName] | None = Field(default=None, max_length=100)


class LibraryModelPatch(_ModelFields):
    """Only the fields sent are applied; ``tags`` replaces the model's set."""

    field_docs: ClassVar[dict[str, str]] = {
        "name": "New name.",
        "description": "Model description.",
        "category_id": "A category id, from the category list.",
        "metadata": "Your own key and value pairs, at most 50. Replaces all of them.",
        "tags": "Tag names; replaces the model's tags.",
    }
    name: Name | None = None
    tags: list[TagName] | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def _not_null(self) -> LibraryModelPatch:
        for field in ("name", "tags"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class LibraryModelSummary(BaseModel):
    id: int
    slug: str
    name: str
    description: str | None
    category_id: int | None
    tags: list[str]
    created_at: datetime
    updated_at: datetime
    current_version_id: int | None
    editable: bool


class LibraryModelDetail(LibraryModelSummary):
    category: ModelCategoryOut | None
    metadata: dict[str, str] | None


class LibraryModelPage(BaseModel):
    items: list[LibraryModelSummary]
    total: int


class VersionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field_docs: ClassVar[dict[str, str]] = {
        "name": "Version name.",
        "note": "What changed.",
        "base_version_id": "The model's current version id (current_version_id).",
        "replace_paths": "Paths of current files to leave out, to change or drop them.",
    }
    name: Annotated[Text, Field(max_length=100)] | None = None
    note: Annotated[Text, Field(max_length=2000)] | None = None
    base_version_id: int
    replace_paths: list[Text] = Field(default_factory=list, max_length=100)


class VersionOut(BaseModel):
    id: int
    number: int
    name: str | None
    note: str | None
    created_at: datetime
    is_current: bool


class VersionCreated(VersionOut):
    # Paths left out of this version, to be uploaded to it.
    awaiting_paths: list[str]


class ConversionOut(BaseModel):
    state: Literal["pending", "ready", "failed", "none"]
    parts: Literal["pending", "ok", "single", "too_large", "failed", "none"] = "none"
    error: str | None = None


class LibraryFileOut(BaseModel):
    id: int
    path: str
    size: int
    hash: str
    format: BlobFormat
    design_source: dict | None = None
    conversion: ConversionOut


class VersionDetail(VersionOut):
    model_id: int
    editable: bool
    files: list[LibraryFileOut]


class LibraryUploadOut(BaseModel):
    file_id: int
    blob_hash: str
    size: int
    job_id: uuid.UUID


class NamedOut(BaseModel):
    id: int
    name: str
