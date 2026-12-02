from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from services.pr_status import PrStatus

ISSUE_KEY_PATTERN = r"^[A-Z][A-Z0-9]{1,9}-\d{1,7}$"


class ReviewerOut(BaseModel):
    name: str | None
    role: str | None
    approved: bool
    state: str | None
    account_id: str | None = None
    avatar_url: str | None = None


class ReviewPersonOut(BaseModel):
    name: str | None
    # Ajuste pedido com a correção já no ar volta a `pending`: a vez é do revisor.
    state: Literal["approved", "changes_requested", "pending"]
    account_id: str | None = None
    avatar_url: str | None = None


class ReviewProgressOut(BaseModel):
    """Andamento da review de um PR aberto: o badge mostra a foto de cada revisor, pintada
    com o estado dele, e o "N/X"."""

    approvals: int
    reviewers: int
    # Pedidos de ajuste ainda sem correção.
    changes_requested: int
    # Aprovações que a regra de Configurações › Fluxo de trabalho › Pull requests pede.
    required: int
    # Quem revisa, na ordem: aprovou, pediu ajuste, falta revisar.
    people: list[ReviewPersonOut] = []


class ApprovalRuleSettings(BaseModel):
    """0 é a regra de antes (basta uma aprovação), 50 é "pelo menos metade", 100 "todos"."""

    min_percent: int = Field(ge=0, le=100, strict=True)
    # Piso em número de aprovações, somado à porcentagem (vale o que pedir mais). 0: sem piso.
    min_approvals: int = Field(default=0, ge=0, le=10, strict=True)


class PullRequestOut(BaseModel):
    repo_slug: str
    id: int
    title: str
    state: str
    status: PrStatus
    status_label: str
    draft: bool
    source_branch: str | None
    destination_branch: str | None
    url: str | None
    updated_on: datetime | None
    approvals: int
    changes_requested: int
    reviewers: list[ReviewerOut]
    build_status: str | None
    build_failed: bool
    comment_count: int | None
    match: Literal["branch", "title"]
    provider: Literal["bitbucket", "github"] = "bitbucket"
    # Ajuste pedido e correção já enviada — explica o status "PR aberta" com o pedido
    # do revisor ainda em aberto no Bitbucket.
    fix_pushed: bool
    review: ReviewProgressOut | None = None


class BranchOut(BaseModel):
    name: str
    target_date: datetime | None
    stale: bool


class RepoPrStatusOut(BaseModel):
    repo_slug: str
    status: PrStatus
    status_label: str
    pull_requests: list[PullRequestOut]
    branches: list[BranchOut]
    review: ReviewProgressOut | None = None


class PrLinkOut(BaseModel):
    """Um PR que o badge abre no Bitbucket."""

    repo_slug: str
    id: int
    title: str
    status: PrStatus
    status_label: str
    url: str
    review: ReviewProgressOut | None = None


class IssuePrSummaryOut(BaseModel):
    issue_key: str
    status: PrStatus
    status_label: str
    pr_count: int
    open_pr_count: int
    build_failed: bool
    last_activity: datetime | None
    repos: list[RepoPrStatusOut]
    links: list[PrLinkOut] = []
    review: ReviewProgressOut | None = None


class PrTimelineEntryOut(BaseModel):
    """`kind` é `comment` ou o `kind` do evento (`pr_commit`, `pr_approved`, …)."""

    kind: str
    at: datetime
    actor_name: str | None
    actor_is_me: bool
    # `body` é o markdown cru do Bitbucket. A tela renderiza como texto — nunca HTML.
    body: str | None
    comment_id: int | None
    parent_id: int | None
    inline_path: str | None
    inline_from: int | None
    inline_to: int | None
    is_deleted: bool
    commit: str | None
    build: str | None
    after_changes_requested: bool


class PrTimelineOut(BaseModel):
    repo_slug: str
    pr_id: int
    title: str
    url: str | None
    # Ajuste pedido e ainda sem commit depois dele.
    pending_review: bool
    # Revisor pedindo ajuste, mas o pedido é anterior ao histórico local.
    request_before_history: bool
    entries: list[PrTimelineEntryOut]


class PrStatusBadgeOut(BaseModel):
    """Versão enxuta para os cards da árvore."""

    status: PrStatus
    status_label: str
    pr_count: int
    open_pr_count: int
    build_failed: bool
    # Do PR que decide o status para o resto: com um, o badge é o link; com vários, abre
    # a lista para escolher.
    links: list[PrLinkOut] = []
    review: ReviewProgressOut | None = None


class PrStatusBatchIn(BaseModel):
    keys: list[str] = Field(min_length=1, max_length=2000)

    @field_validator("keys")
    @classmethod
    def _normalize(cls, value: list[str]) -> list[str]:
        import re

        pattern = re.compile(ISSUE_KEY_PATTERN)
        keys = sorted({k.strip().upper() for k in value})
        invalid = [k for k in keys if not pattern.match(k)]
        if invalid:
            raise ValueError(f"Chaves inválidas: {', '.join(invalid[:5])}")
        return keys
