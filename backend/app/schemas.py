
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

Role = Literal["admin", "developer", "viewer"]


class UserRegister(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=12, max_length=128, repr=False)

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value):
        return value.strip().lower() if isinstance(value, str) else value


class UserLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=1, max_length=128, repr=False)

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value):
        return value.strip().lower() if isinstance(value, str) else value


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: EmailStr
    role: Role
    is_active: bool
    created_at: datetime


class AccessToken(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int


class UserRoleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Role


class IncidentCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    title: str = Field(min_length=3, max_length=200)
    description: str = Field(min_length=1, max_length=10_000)
    severity: Literal["low", "medium", "high", "critical"] = "medium"


class IncidentUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    title: str | None = Field(default=None, min_length=3, max_length=200)
    description: str | None = Field(default=None, min_length=1, max_length=10_000)
    severity: Literal["low", "medium", "high", "critical"] | None = None
    status: Literal["open", "investigating", "resolved", "closed"] | None = None


class IncidentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    owner_id: int | None
    title: str
    description: str
    severity: str
    status: str
    created_at: datetime
    deleted_at: datetime | None = None


class IncidentPage(BaseModel):
    items: list[IncidentRead]
    total: int
    limit: int
    offset: int


class IncidentOwnerUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner_id: int = Field(gt=0)


class RepositoryConnect(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    owner: str = Field(min_length=1, max_length=39, pattern=r"^[A-Za-z0-9-]+$")
    name: str = Field(min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def validate_repository_name(cls, value: str) -> str:
        import re

        if value in {".", ".."} or re.fullmatch(r"[A-Za-z0-9._-]+", value) is None:
            raise ValueError("Repository name contains unsupported characters")
        return value


class RepositoryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    connected_by_id: int
    github_repo_id: int
    owner_login: str
    name: str
    full_name: str
    html_url: str
    description: str | None
    default_branch: str
    visibility: str
    is_private: bool
    is_archived: bool
    connected_at: datetime


class RepositoryPage(BaseModel):
    items: list[RepositoryRead]
    total: int
    limit: int
    offset: int


class RepositoryOwnerUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connected_by_id: int = Field(gt=0)


class BranchRead(BaseModel):
    name: str
    commit_sha: str
    protected: bool


class CommitRead(BaseModel):
    sha: str
    html_url: str
    message: str
    author: str | None
    committed_at: datetime | None


class SourceFileRead(BaseModel):
    path: str
    sha: str
    size: int
    encoding: str
    content: str


class GitHubWebhookRepository(BaseModel):
    id: int = Field(gt=0)
    full_name: str = Field(min_length=1, max_length=511)

    model_config = ConfigDict(extra="ignore")


class GitHubWorkflowDefinition(BaseModel):
    id: int | None = Field(default=None, gt=0)
    name: str | None = Field(default=None, max_length=255)
    path: str | None = Field(default=None, max_length=1024)

    model_config = ConfigDict(extra="ignore")


class GitHubWorkflowRun(BaseModel):
    id: int = Field(gt=0)
    name: str | None = Field(default=None, max_length=255)
    workflow_id: int | None = Field(default=None, gt=0)
    run_number: int = Field(ge=1)
    run_attempt: int = Field(default=1, ge=1)
    status: str = Field(max_length=50)
    conclusion: str | None = Field(default=None, max_length=50)
    head_sha: str = Field(min_length=40, max_length=64, pattern=r"^[0-9a-fA-F]+$")
    head_branch: str = Field(min_length=1, max_length=255)
    html_url: str | None = Field(default=None, max_length=2048)
    event: str | None = Field(default=None, max_length=100)
    created_at: datetime | None = None
    updated_at: datetime | None = None
    run_started_at: datetime | None = None

    model_config = ConfigDict(extra="ignore")


class GitHubWorkflowRunEvent(BaseModel):
    action: str = Field(min_length=1, max_length=100)
    repository: GitHubWebhookRepository
    workflow_run: GitHubWorkflowRun
    workflow: GitHubWorkflowDefinition | None = None

    model_config = ConfigDict(extra="ignore")


class IngestionResult(BaseModel):
    status: Literal["processed", "ignored", "duplicate"]
    incident_id: int | None = None


class TriageEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal["description", "logs", "metadata"]
    observation: str = Field(min_length=1, max_length=600)


TriageComponent = Annotated[str, Field(min_length=1, max_length=200)]
TriageStep = Annotated[str, Field(min_length=1, max_length=1000)]
TriageUncertainty = Annotated[str, Field(min_length=1, max_length=1000)]


class TriageAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: Literal[
        "database_failure",
        "api_error",
        "dependency_failure",
        "authentication_error",
        "infrastructure_problem",
        "cicd_failure",
        "other",
    ]
    probable_severity: Literal["low", "medium", "high", "critical"]
    affected_components: list[TriageComponent] = Field(max_length=20)
    investigation_priority: Literal["p0", "p1", "p2", "p3"]
    recommended_next_steps: list[TriageStep] = Field(min_length=1, max_length=20)
    evidence: list[TriageEvidence] = Field(max_length=20)
    uncertainty_notes: list[TriageUncertainty] = Field(max_length=10)
    confidence: float = Field(ge=0, le=1)


class IncidentTriageRead(BaseModel):
    id: int
    incident_id: int
    status: Literal["running", "succeeded", "failed"]
    analysis: TriageAnalysis | None
    requested_model: str
    model_used: str | None
    generation_id: str | None
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: float
    input_characters: int
    duration_ms: int | None
    error_code: str | None
    created_at: datetime
    completed_at: datetime | None

    model_config = ConfigDict(from_attributes=True)
