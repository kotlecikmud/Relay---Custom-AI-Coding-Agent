from typing import List, Optional, Dict, Any
from pydantic import BaseModel

class ProjectCreateRequest(BaseModel):
    name: str
    path: Optional[str] = None
    remote_url: Optional[str] = None
    branch: Optional[str] = None
    auth_token: Optional[str] = None
    creation_type: Optional[str] = None # "empty", "import", "clone"
    approval_mode: Optional[str] = "Supervised" # "Supervised" or "Autonomous"

class ProjectImportRequest(BaseModel):
    export_data: Dict[str, Any]
    path: str
    name: Optional[str] = None

class ProjectUpdateRequest(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    path: Optional[str] = None               # new root directory (absolute)
    create_if_missing: bool = False          # create the folder when it does not exist yet


class WorkspaceDirUpdateRequest(BaseModel):
    new_path: str
    migrate_files: bool = False

class AgentPromptUpdateRequest(BaseModel):
    # Any omitted/None section is left unchanged. A blank string resets that section to its default.
    system_prompt: Optional[str] = None
    rules: Optional[str] = None
    guidance: Optional[str] = None

class AgentPromptResetRequest(BaseModel):
    sections: Optional[List[str]] = None  # None = reset everything

class ProviderAccountCreateRequest(BaseModel):
    provider_name: str
    label: str
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    default_model: Optional[str] = None
    priority_order: Optional[int] = 0
    enabled: bool = True
    # Optional manual pacing (seconds between calls). Leave empty to let the app learn it.
    rate_limit_delay_seconds: Optional[float] = None

class ProviderAccountUpdateRequest(BaseModel):
    label: Optional[str] = None
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    default_model: Optional[str] = None
    priority_order: Optional[int] = None
    enabled: Optional[bool] = None
    # Seconds between two calls on this key. A number switches the key to MANUAL pacing; the app stops learning for it.
    rate_limit_delay_seconds: Optional[float] = None
    # False = back to automatic (learned) pacing; True = keep/enable manual pacing. When switching back to automatic,
    # rate_limit_delay_seconds (if given) is the value the learning restarts from.
    rate_limit_delay_manual: Optional[bool] = None


class FallbackQueueReorderRequest(BaseModel):
    account_ids: List[str]

class GeminiDiscoverRequest(BaseModel):
    api_key: Optional[str] = None
    account_id: Optional[str] = None
    base_url: Optional[str] = None

class GroqDiscoverRequest(GeminiDiscoverRequest):
    pass

class SessionCreateRequest(BaseModel):
    project_id: Optional[str] = None
    title: Optional[str] = "New Session"
    provider: Optional[str] = "mock"
    model: Optional[str] = "mock-model"
    approval_mode: Optional[str] = "Supervised"
    mode: Optional[str] = "standard"            # "standard" | "reverse_engineering"
    unlimited_steps: Optional[bool] = None      # None = default (on for reverse_engineering, off otherwise)
    step_limit: Optional[int] = None            # custom number of steps; None / 0 = the default from Settings (else 60)

class SessionUpdateRequest(BaseModel):
    title: Optional[str] = None
    provider: Optional[str] = None
    model: Optional[str] = None
    approval_mode: Optional[str] = None
    mode: Optional[str] = None
    unlimited_steps: Optional[bool] = None
    step_limit: Optional[int] = None            # omitted = unchanged; 0 = back to the default; 1..10000 = custom limit


class StepLimitSettingRequest(BaseModel):
    default_step_limit: Optional[int] = None    # None / 0 = no custom default (built-in 60, auto-extended)


class ImageIn(BaseModel):
    mime: str
    data: str                      # base64 (a "data:image/png;base64," prefix is tolerated)
    name: Optional[str] = None

class MessageSendRequest(BaseModel):
    content: str = ""
    images: Optional[List[ImageIn]] = None

class TaskApprovalRequest(BaseModel):
    decision: str # "approved", "rejected", "cancelled"

class PlanDecisionRequest(BaseModel):
    decision: str                       # "approved", "revise", "cancelled"
    comments: Optional[str] = None      # used with "revise"
    steps: Optional[List[str]] = None   # the user's edited steps (used with "approved")

class GhidraConfigRequest(BaseModel):
    enabled: Optional[bool] = None
    install_dir: Optional[str] = None
    java_home: Optional[str] = None
    python: Optional[str] = None
    max_heap_mb: Optional[int] = None
    projects_dir: Optional[str] = None

class ReaConfigRequest(BaseModel):
    enabled: Optional[bool] = None
    command: Optional[str] = None
    args: Optional[str] = None
    call_timeout_seconds: Optional[int] = None

class FileSaveRequest(BaseModel):
    filepath: str
    content: str

class GitCommitRequest(BaseModel):
    message: str

class GitBranchRequest(BaseModel):
    branch: str
    create_new: bool = False

class GitPushRequest(BaseModel):
    branch: Optional[str] = None

class ProviderSettingUpdateRequest(BaseModel):
    provider_name: str
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    default_model: Optional[str] = None
    enabled: bool = True
