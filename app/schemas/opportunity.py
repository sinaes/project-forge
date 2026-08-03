from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class SourceNote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    statement: str = Field(min_length=1)
    evidence_type: Literal["observed", "inferred", "assumption"]
    source: str | None = None
    confidence: float = Field(ge=0, le=1)


class MarketResearchOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    niche: str = Field(min_length=1)
    target_customers: list[str] = Field(min_length=1)
    customer_problems: list[str] = Field(min_length=1)
    existing_solutions: list[str] = Field(min_length=1)
    competitor_gaps: list[str] = Field(min_length=1)
    demand_signals: list[str] = Field(min_length=1)
    risks: list[str] = Field(min_length=1)
    source_notes: list[SourceNote] = Field(min_length=1)
    confidence_score: float = Field(ge=0, le=1)


class OpportunityScores(BaseModel):
    model_config = ConfigDict(extra="forbid")

    demand: float = Field(ge=0, le=10)
    competition_gap: float = Field(ge=0, le=10)
    ease_of_creation: float = Field(ge=0, le=10)
    usefulness: float = Field(ge=0, le=10)
    differentiation: float = Field(ge=0, le=10)
    marketplace_suitability: float = Field(ge=0, le=10)


class OpportunityCandidateDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    target_customer: str = Field(min_length=1)
    problem_solved: str = Field(min_length=1)
    product_format: str = Field(min_length=1)
    included_assets: list[str] = Field(min_length=1)
    value_proposition: str = Field(min_length=1)
    differentiation: str = Field(min_length=1)
    suggested_price: float = Field(gt=0)
    estimated_creation_complexity: Literal["low", "medium", "high"]
    risks: list[str] = Field(min_length=1)
    scores: OpportunityScores
    selection_reasoning: str = Field(min_length=1)


class OpportunityDraftOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    opportunities: list[OpportunityCandidateDraft] = Field(min_length=3, max_length=5)


class ScoredOpportunity(OpportunityCandidateDraft):
    weighted_score: float = Field(ge=0, le=10)


class OpportunityOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    opportunities: list[ScoredOpportunity] = Field(min_length=3)
    selected_opportunity: str
    target_customer: str
    problem_solved: str
    product_format: str
    included_assets: list[str]
    value_proposition: str
    differentiation: str
    suggested_price: float
    estimated_creation_complexity: Literal["low", "medium", "high"]
    risks: list[str]
    selection_reasoning: str


class ReviewOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["pass", "revise", "reject"]
    quality_score: float = Field(ge=0, le=100)
    issues: list[str]
    required_changes: list[str]
    strengths: list[str]
    confidence: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def validate_decision_details(self) -> "ReviewOutput":
        if self.decision == "revise" and not self.required_changes:
            raise ValueError("A revise decision requires changes")
        if self.decision == "reject" and not self.issues:
            raise ValueError("A reject decision requires issues")
        return self


class WorkflowExecutionSummary(BaseModel):
    workflow_id: str
    agents: list[str]
    opportunity_revisions: int
    prompt_versions: dict[str, str]


class ConceptPackage(BaseModel):
    market_research_summary: MarketResearchOutput
    selected_opportunity: str
    product_concept: OpportunityOutput
    target_customer: str
    differentiation: str
    recommended_product_format: str
    recommended_included_files: list[str]
    suggested_price: float
    risks: list[str]
    quality_review: ReviewOutput
    workflow_execution_summary: WorkflowExecutionSummary
