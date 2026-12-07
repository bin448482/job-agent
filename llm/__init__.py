"""定义未读 HR 工作流共享的 LLM 协议、画像和预检接口。"""

from .preflight import (
    LlmPreflightResult,
    ProfileProjection,
    PromptValidation,
    ProfileLoadResult,
    check_llm_preflight,
    load_profile,
    project_profile,
    validate_prompt_file,
)
from .schemas import (
    HrDecisionOutput,
    HrDecisionRequest,
    HoldingMessageOutput,
    HoldingMessageRequest,
    Profile,
    ProfileFact,
    ProfileIdentity,
    ProfileSource,
    ProjectedFact,
)
from .visual_review import (
    REVIEW_POINTS,
    ControlExpectation,
    ControlObservation,
    ControlRule,
    ControlSpec,
    ForegroundFacts,
    FrameInput,
    ReviewSpec,
    StageSpec,
    TargetFacts,
    VisualFrame,
    VisualObservationOutput,
    VisualReviewRequest,
    VisualReviewResult,
    build_visual_request,
    review_spec,
    review_visual,
    route_observation,
    validate_visual_observation,
    visual_action,
)

__all__ = [
    "HrDecisionOutput", "HrDecisionRequest", "HoldingMessageOutput",
    "HoldingMessageRequest", "LlmPreflightResult", "Profile", "ProfileFact",
    "ProfileIdentity", "ProfileLoadResult", "ProfileProjection", "ProfileSource",
    "PromptValidation", "ProjectedFact",
    "check_llm_preflight", "load_profile", "project_profile", "validate_prompt_file",
    "REVIEW_POINTS", "ControlExpectation", "ControlObservation", "ControlRule",
    "ControlSpec", "ForegroundFacts", "FrameInput", "ReviewSpec", "StageSpec",
    "TargetFacts", "VisualFrame", "VisualObservationOutput", "VisualReviewRequest",
    "VisualReviewResult", "build_visual_request", "review_spec", "review_visual",
    "route_observation", "validate_visual_observation", "visual_action",
]
