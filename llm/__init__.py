"""定义共享 LLM 协议、画像、预检接口及本地简历渲染入口。"""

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
from .resume_html import render_resume_html
from .resume_import import parse_resume_markdown, section_for_heading
from .profile_extract import (
    ProfileExtractInput, ProfileExtractResult, extract_profile_candidates,
)
from .resume_data import (
    ResumeData,
    ResumeDataDiff,
    ResumeEntry,
    SupplementQuestion,
    apply_resume_data,
    diff_resume_data,
    facts_from_resume_data,
    resume_data_from_profile,
    supplement_questions,
)
from .visual_review import (
    REVIEW_POINTS,
    TOP_ENTRY_KEYS,
    ControlExpectation,
    ControlObservation,
    ControlRule,
    ControlSpec,
    ForegroundFacts,
    FrameInput,
    ReviewSpec,
    StageSpec,
    TargetFacts,
    TopEntryState,
    TopEntryStatus,
    VisualFrame,
    VisualObservationOutput,
    VisualReviewRequest,
    VisualReviewResult,
    build_visual_request,
    review_spec,
    review_visual,
    route_observation,
    top_entry_states,
    validate_visual_observation,
    visual_action,
)

__all__ = [
    "HrDecisionOutput", "HrDecisionRequest", "HoldingMessageOutput",
    "HoldingMessageRequest", "LlmPreflightResult", "Profile", "ProfileFact",
    "ProfileIdentity", "ProfileLoadResult", "ProfileProjection", "ProfileSource",
    "PromptValidation", "ProjectedFact",
    "check_llm_preflight", "load_profile", "project_profile", "validate_prompt_file",
    "render_resume_html", "parse_resume_markdown", "section_for_heading",
    "ProfileExtractInput", "ProfileExtractResult", "extract_profile_candidates",
    "ResumeData", "ResumeDataDiff", "ResumeEntry", "SupplementQuestion",
    "apply_resume_data", "diff_resume_data", "facts_from_resume_data",
    "resume_data_from_profile", "supplement_questions",
    "REVIEW_POINTS", "ControlExpectation", "ControlObservation", "ControlRule",
    "ControlSpec", "ForegroundFacts", "FrameInput", "ReviewSpec", "StageSpec",
    "TargetFacts", "VisualFrame", "VisualObservationOutput", "VisualReviewRequest",
    "VisualReviewResult", "build_visual_request", "review_spec", "review_visual",
    "route_observation", "validate_visual_observation", "visual_action",
    "TOP_ENTRY_KEYS", "TopEntryState", "TopEntryStatus", "top_entry_states",
]
