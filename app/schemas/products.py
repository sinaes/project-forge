from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ProductFileSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    artifact_type: Literal["tracker", "checklist", "guide", "listing"]
    filename: str = Field(min_length=1, max_length=120)
    purpose: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_filename(self) -> "ProductFileSpec":
        if (
            "/" in self.filename
            or "\\" in self.filename
            or self.filename in {".", ".."}
            or Path(self.filename).name != self.filename
        ):
            raise ValueError("Filename must be a safe basename")
        expected_extensions = {
            "tracker": ".csv",
            "checklist": ".pdf",
            "guide": ".pdf",
            "listing": ".md",
        }
        if (
            Path(self.filename).suffix.lower()
            != expected_extensions[self.artifact_type]
        ):
            raise ValueError("Filename extension does not match artifact type")
        return self


class SpreadsheetColumnSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1)
    data_type: Literal["text", "number", "currency", "date", "category"]
    required: bool = False
    allowed_values: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_allowed_values(self) -> "SpreadsheetColumnSpec":
        if self.data_type == "category" and not self.allowed_values:
            raise ValueError("Category columns require allowed values")
        return self


class SpreadsheetSpec(BaseModel):
    title: str = Field(min_length=1)
    instructions: str = Field(min_length=1)
    columns: list[SpreadsheetColumnSpec] = Field(min_length=2, max_length=30)
    include_sample_row: bool = True

    @model_validator(mode="after")
    def validate_unique_columns(self) -> "SpreadsheetSpec":
        names = [column.name.casefold() for column in self.columns]
        if len(names) != len(set(names)):
            raise ValueError("Spreadsheet column names must be unique")
        return self


class ChecklistSectionSpec(BaseModel):
    heading: str = Field(min_length=1)
    item_topics: list[str] = Field(min_length=1)


class ChecklistSpec(BaseModel):
    title: str = Field(min_length=1)
    introduction: str = Field(min_length=1)
    sections: list[ChecklistSectionSpec] = Field(min_length=1)


class GuideSectionSpec(BaseModel):
    heading: str = Field(min_length=1)
    purpose: str = Field(min_length=1)


class GuideSpec(BaseModel):
    title: str = Field(min_length=1)
    audience: str = Field(min_length=1)
    sections: list[GuideSectionSpec] = Field(min_length=2)


class ListingSpec(BaseModel):
    marketplace: str = Field(min_length=1)
    title_max_length: int = Field(ge=20, le=200)
    description_requirements: list[str] = Field(min_length=1)
    tag_count: int = Field(ge=3, le=30)


class ProductSpecification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_name: str = Field(min_length=1)
    target_customer: str = Field(min_length=1)
    product_purpose: str = Field(min_length=1)
    files: list[ProductFileSpec]
    spreadsheet_spec: SpreadsheetSpec
    checklist_spec: ChecklistSpec
    guide_spec: GuideSpec
    listing_spec: ListingSpec
    quality_requirements: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_supported_bundle(self) -> "ProductSpecification":
        types = [file.artifact_type for file in self.files]
        if sorted(types) != ["checklist", "guide", "listing", "tracker"]:
            raise ValueError("Exactly one file of each supported type is required")
        filenames = [file.filename.casefold() for file in self.files]
        if len(filenames) != len(set(filenames)):
            raise ValueError("Product filenames must be unique")
        return self


ScalarValue = str | int | float | bool | None


class ChecklistContentSection(BaseModel):
    heading: str = Field(min_length=1)
    items: list[str] = Field(min_length=1)


class GuideContentSection(BaseModel):
    heading: str = Field(min_length=1)
    paragraphs: list[str] = Field(min_length=1)


class ListingContent(BaseModel):
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    feature_bullets: list[str] = Field(min_length=3)
    tags: list[str] = Field(min_length=3)
    suggested_price: float = Field(gt=0)


class ProductContent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tracker_sample_row: dict[str, ScalarValue]
    checklist_introduction: str = Field(min_length=1)
    checklist_sections: list[ChecklistContentSection] = Field(min_length=1)
    guide_introduction: str = Field(min_length=1)
    guide_sections: list[GuideContentSection] = Field(min_length=2)
    listing: ListingContent


class ManifestFile(BaseModel):
    filename: str
    artifact_type: str
    mime_type: str
    size_bytes: int = Field(ge=0)
    checksum: str = Field(pattern=r"^[0-9a-f]{64}$")


class ProductManifest(BaseModel):
    product_name: str
    product_version: int = Field(ge=1)
    workflow_id: str
    included_files: list[ManifestFile]
    generated_timestamp: datetime
    prompt_versions: dict[str, str]
    model_information: dict[str, str]


class ArtifactDescriptor(BaseModel):
    artifact_type: str
    filename: str
    relative_path: str
    mime_type: str
    size_bytes: int = Field(ge=0)
    checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    version: int = Field(ge=1)
    metadata_json: dict[str, Any] = Field(default_factory=dict)


class ArtifactRead(ArtifactDescriptor):
    model_config = ConfigDict(from_attributes=True)

    id: str
    workflow_run_id: str
    task_id: str
    created_at: datetime
