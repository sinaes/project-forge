from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ValidationCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    passed: bool
    critical: bool = True
    details: str = Field(min_length=1)


class ProductValidationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_version: int = Field(ge=1)
    passed: bool
    checks: list[ValidationCheck] = Field(min_length=1)
    critical_issues: list[str]

    @model_validator(mode="after")
    def validate_summary(self) -> "ProductValidationReport":
        calculated = all(check.passed for check in self.checks)
        if self.passed != calculated:
            raise ValueError("Validation pass state must match its checks")
        if self.passed and self.critical_issues:
            raise ValueError("Passing validation cannot contain critical issues")
        if not self.passed and not self.critical_issues:
            raise ValueError("Failed validation requires critical issues")
        return self


class QualityIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severity: Literal["critical", "major", "minor"]
    description: str = Field(min_length=1)
    filename: str | None = None


class ProductQualityReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["pass", "revise", "reject"]
    overall_score: float = Field(ge=0, le=100)
    completeness_score: float = Field(ge=0, le=100)
    usefulness_score: float = Field(ge=0, le=100)
    clarity_score: float = Field(ge=0, le=100)
    consistency_score: float = Field(ge=0, le=100)
    issues: list[QualityIssue]
    required_changes: list[str]
    approved_files: list[str]
    rejected_files: list[str]

    @model_validator(mode="after")
    def validate_decision(self) -> "ProductQualityReview":
        if self.decision == "revise" and not self.required_changes:
            raise ValueError("A revise decision requires changes")
        if self.decision == "reject" and not self.issues:
            raise ValueError("A reject decision requires issues")
        if self.decision == "pass" and self.rejected_files:
            raise ValueError("A passing review cannot reject files")
        if len(self.approved_files) != len(set(self.approved_files)):
            raise ValueError("Approved filenames must be unique")
        if len(self.rejected_files) != len(set(self.rejected_files)):
            raise ValueError("Rejected filenames must be unique")
        if set(self.approved_files) & set(self.rejected_files):
            raise ValueError("A file cannot be both approved and rejected")
        return self


class QualityGateResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["pass", "revise", "reject"]
    reasons: list[str]
