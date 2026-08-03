import json
from pathlib import Path

from app.agents.base import Agent
from app.core.prompts import PromptLoader
from app.llm.base import LLMClient
from app.schemas.agents import AgentContext, AgentResult
from app.schemas.opportunity import ConceptPackage
from app.schemas.products import ProductContent, ProductSpecification
from app.schemas.quality import ProductQualityReview, ProductValidationReport
from app.services.product_package import (
    ProductPackageService,
    validate_product_content,
)
from app.services.product_quality import (
    ProductApprovalService,
    ProductPackageValidator,
    evaluate_quality_gate,
)

PRODUCT_PROMPT_VERSION = "v1"
QUALITY_PROMPT_VERSION = "v1"


class ProductPlannerAgent(Agent):
    name = "product_planner"
    prompt_version = PRODUCT_PROMPT_VERSION

    def __init__(self, llm: LLMClient, model: str, prompts: PromptLoader) -> None:
        self.llm = llm
        self.model = model
        self.model_name = model
        self.prompts = prompts

    async def execute(self, context: AgentContext) -> AgentResult:
        concept = ConceptPackage.model_validate(
            context.input_data.get("concept_package")
        )
        specification = await self.llm.generate_structured(
            model=self.model_name,
            system_prompt=self.prompts.load(self.name, PRODUCT_PROMPT_VERSION),
            user_prompt=concept.model_dump_json(indent=2),
            response_model=ProductSpecification,
        )
        return AgentResult(
            status="completed",
            summary=f"Planned the {specification.product_name} product bundle.",
            structured_output={
                "concept_package": concept.model_dump(mode="json"),
                "product_specification": specification.model_dump(mode="json"),
            },
            next_agent="content_builder",
            next_task_type="content_building",
        )


class ContentBuilderAgent(Agent):
    name = "content_builder"
    prompt_version = PRODUCT_PROMPT_VERSION

    def __init__(self, llm: LLMClient, model: str, prompts: PromptLoader) -> None:
        self.llm = llm
        self.model = model
        self.model_name = model
        self.prompts = prompts

    async def execute(self, context: AgentContext) -> AgentResult:
        specification = ProductSpecification.model_validate(
            context.input_data.get("product_specification")
        )
        revision_requested = context.task_type == "content_revision"
        content = await self.llm.generate_structured(
            model=self.model_name,
            system_prompt=self.prompts.load(self.name, PRODUCT_PROMPT_VERSION),
            user_prompt=json.dumps(
                {
                    "concept_package": context.input_data.get("concept_package"),
                    "product_specification": specification.model_dump(mode="json"),
                    "revision_requested": revision_requested,
                    "previous_product_content": context.input_data.get(
                        "product_content"
                    ),
                    "required_changes": context.input_data.get("required_changes", []),
                    "quality_review": context.input_data.get("quality_review"),
                },
                indent=2,
            ),
            response_model=ProductContent,
        )
        validate_product_content(specification, content)
        return AgentResult(
            status="completed",
            summary="Built validated structured product content.",
            structured_output={
                **context.input_data,
                "product_content": content.model_dump(mode="json"),
                "product_version": context.input_data.get("product_version", 1),
                "product_revision_count": context.input_data.get(
                    "product_revision_count", 0
                ),
                "review_history": context.input_data.get("review_history", []),
            },
            next_agent="package_generator",
            next_task_type="package_generation",
        )


class PackageGeneratorAgent(Agent):
    name = "package_generator"
    model = "deterministic"
    prompt_version = "deterministic-v1"

    def __init__(self, artifacts_root: Path, llm_model: str) -> None:
        self.service = ProductPackageService(artifacts_root)
        self.llm_model = llm_model

    async def execute(self, context: AgentContext) -> AgentResult:
        specification = ProductSpecification.model_validate(
            context.input_data.get("product_specification")
        )
        content = ProductContent.model_validate(
            context.input_data.get("product_content")
        )
        version = int(context.input_data.get("product_version", 1))
        descriptors, manifest = self.service.generate(
            workflow_id=context.workflow_id,
            task_id=context.task_id,
            specification=specification,
            content=content,
            generated_at=context.workflow_created_at,
            prompt_versions={
                "product_planner": PRODUCT_PROMPT_VERSION,
                "content_builder": PRODUCT_PROMPT_VERSION,
            },
            model=self.llm_model,
            version=version,
        )
        return AgentResult(
            status="completed",
            summary=f"Generated deterministic product version {version}.",
            structured_output={
                **context.input_data,
                "product_version": version,
                "manifest": manifest.model_dump(mode="json"),
                "artifacts": [
                    descriptor.model_dump(mode="json") for descriptor in descriptors
                ],
            },
            next_agent="product_validator",
            next_task_type="product_validation",
        )


class ProductValidatorAgent(Agent):
    name = "product_validator"
    model = "deterministic"
    prompt_version = "deterministic-v1"

    def __init__(self, artifacts_root: Path, max_file_size_bytes: int) -> None:
        self.validator = ProductPackageValidator(
            artifacts_root,
            max_file_size_bytes,
        )

    async def execute(self, context: AgentContext) -> AgentResult:
        specification = ProductSpecification.model_validate(
            context.input_data.get("product_specification")
        )
        version = int(context.input_data.get("product_version", 1))
        report = self.validator.validate(
            workflow_id=context.workflow_id,
            version=version,
            specification=specification,
        )
        output = {
            key: value
            for key, value in context.input_data.items()
            if key != "artifacts"
        }
        output["validation_report"] = report.model_dump(mode="json")
        if not report.passed:
            return AgentResult(
                status="failed",
                summary="Deterministic product validation failed.",
                structured_output=output,
            )
        return AgentResult(
            status="completed",
            summary=f"Validated product version {version}.",
            structured_output=output,
            next_agent="quality_reviewer",
            next_task_type="quality_review",
        )


class QualityReviewerAgent(Agent):
    name = "quality_reviewer"
    prompt_version = QUALITY_PROMPT_VERSION

    def __init__(
        self,
        *,
        llm: LLMClient,
        model: str,
        prompts: PromptLoader,
        artifacts_root: Path,
        minimum_overall_score: float,
        max_revisions: int,
    ) -> None:
        self.llm = llm
        self.model = model
        self.model_name = model
        self.prompts = prompts
        self.approval = ProductApprovalService(artifacts_root)
        self.minimum_overall_score = minimum_overall_score
        self.max_revisions = max_revisions

    async def execute(self, context: AgentContext) -> AgentResult:
        specification = ProductSpecification.model_validate(
            context.input_data.get("product_specification")
        )
        validation = ProductValidationReport.model_validate(
            context.input_data.get("validation_report")
        )
        version = int(context.input_data.get("product_version", 1))
        revision_count = int(context.input_data.get("product_revision_count", 0))
        review = await self.llm.generate_structured(
            model=self.model_name,
            system_prompt=self.prompts.load(self.name, QUALITY_PROMPT_VERSION),
            user_prompt=json.dumps(
                {
                    "product_specification": specification.model_dump(mode="json"),
                    "product_content": context.input_data.get("product_content"),
                    "manifest": context.input_data.get("manifest"),
                    "deterministic_validation": validation.model_dump(mode="json"),
                    "minimum_overall_score": self.minimum_overall_score,
                },
                indent=2,
            ),
            response_model=ProductQualityReview,
        )
        expected_files = {file.filename for file in specification.files}
        gate = evaluate_quality_gate(
            validation=validation,
            review=review,
            expected_files=expected_files,
            minimum_overall_score=self.minimum_overall_score,
        )
        history = [
            *context.input_data.get("review_history", []),
            {
                "product_version": version,
                "review": review.model_dump(mode="json"),
                "gate": gate.model_dump(mode="json"),
            },
        ]
        common_output = {
            **context.input_data,
            "quality_review": review.model_dump(mode="json"),
            "quality_gate": gate.model_dump(mode="json"),
            "review_history": history,
        }
        if gate.decision == "reject":
            return AgentResult(
                status="failed",
                summary="The product was rejected by the quality gate.",
                structured_output=common_output,
            )
        if gate.decision == "revise":
            if revision_count >= self.max_revisions:
                return AgentResult(
                    status="failed",
                    summary="Maximum product revisions exhausted.",
                    structured_output=common_output,
                )
            required_changes = list(
                dict.fromkeys([*review.required_changes, *gate.reasons])
            )
            return AgentResult(
                status="completed",
                summary=f"Requested revision {revision_count + 1}.",
                structured_output={
                    **common_output,
                    "product_version": version + 1,
                    "product_revision_count": revision_count + 1,
                    "required_changes": required_changes,
                },
                next_agent="content_builder",
                next_task_type="content_revision",
            )
        approved = self.approval.approve(
            workflow_id=context.workflow_id,
            task_id=context.task_id,
            version=version,
            review=review,
        )
        return AgentResult(
            status="completed",
            summary=f"Approved product version {version}.",
            structured_output={
                **common_output,
                "approved_version": version,
                "artifacts": [
                    descriptor.model_dump(mode="json") for descriptor in approved
                ],
            },
            completion_requested=True,
        )


def build_product_agents(
    *,
    llm: LLMClient,
    model: str,
    prompts: PromptLoader,
    artifacts_root: Path,
    minimum_overall_score: float,
    max_revisions: int,
    max_file_size_bytes: int,
) -> tuple[Agent, Agent, Agent, Agent, Agent]:
    return (
        ProductPlannerAgent(llm, model, prompts),
        ContentBuilderAgent(llm, model, prompts),
        PackageGeneratorAgent(artifacts_root, model),
        ProductValidatorAgent(artifacts_root, max_file_size_bytes),
        QualityReviewerAgent(
            llm=llm,
            model=model,
            prompts=prompts,
            artifacts_root=artifacts_root,
            minimum_overall_score=minimum_overall_score,
            max_revisions=max_revisions,
        ),
    )
