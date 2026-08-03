from app.schemas.opportunity import (
    OpportunityCandidateDraft,
    OpportunityOutput,
    ScoredOpportunity,
)

SCORE_WEIGHTS: dict[str, float] = {
    "demand": 0.25,
    "competition_gap": 0.20,
    "ease_of_creation": 0.15,
    "usefulness": 0.20,
    "differentiation": 0.10,
    "marketplace_suitability": 0.10,
}


def weighted_opportunity_score(candidate: OpportunityCandidateDraft) -> float:
    scores = candidate.scores
    value = (
        scores.demand * SCORE_WEIGHTS["demand"]
        + scores.competition_gap * SCORE_WEIGHTS["competition_gap"]
        + scores.ease_of_creation * SCORE_WEIGHTS["ease_of_creation"]
        + scores.usefulness * SCORE_WEIGHTS["usefulness"]
        + scores.differentiation * SCORE_WEIGHTS["differentiation"]
        + scores.marketplace_suitability * SCORE_WEIGHTS["marketplace_suitability"]
    )
    return round(value, 2)


def select_opportunity(
    candidates: list[OpportunityCandidateDraft],
) -> OpportunityOutput:
    if len(candidates) < 3:
        raise ValueError("At least three opportunities are required")
    scored = [
        ScoredOpportunity(
            **candidate.model_dump(),
            weighted_score=weighted_opportunity_score(candidate),
        )
        for candidate in candidates
    ]
    scored.sort(key=lambda candidate: (-candidate.weighted_score, candidate.name))
    selected = scored[0]
    return OpportunityOutput(
        opportunities=scored,
        selected_opportunity=selected.name,
        target_customer=selected.target_customer,
        problem_solved=selected.problem_solved,
        product_format=selected.product_format,
        included_assets=selected.included_assets,
        value_proposition=selected.value_proposition,
        differentiation=selected.differentiation,
        suggested_price=selected.suggested_price,
        estimated_creation_complexity=selected.estimated_creation_complexity,
        risks=selected.risks,
        selection_reasoning=(
            f"Highest deterministic weighted score ({selected.weighted_score}/10). "
            f"{selected.selection_reasoning}"
        ),
    )
