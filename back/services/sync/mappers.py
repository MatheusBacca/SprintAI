"""Payloads crus do Jira/Bitbucket → linhas do espelho."""

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from services.discovery_service import squad_from_sprint_name
from utils.adf import adf_to_text
from utils.issue_keys import extract_issue_keys


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    # Jira manda "2026-09-10T10:00:00.000-0300"; fromisoformat aceita a partir do 3.11.
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def parse_date(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


@dataclass
class IssueRows:
    issue: dict[str, Any]
    sprints: list[dict[str, Any]] = field(default_factory=list)
    links: list[dict[str, Any]] = field(default_factory=list)
    comments: list[dict[str, Any]] = field(default_factory=list)
    comments_complete: bool = True


def sprint_row(raw: dict[str, Any], *, board_id: int | None = None) -> dict[str, Any]:
    return {
        "id": raw["id"],
        "board_id": raw.get("originBoardId") or raw.get("boardId") or board_id,
        "name": raw["name"],
        "state": raw["state"],
        "squad": squad_from_sprint_name(raw["name"]),
        "goal": raw.get("goal") or None,
        "start_date": parse_dt(raw.get("startDate")),
        "end_date": parse_dt(raw.get("endDate")),
        "complete_date": parse_dt(raw.get("completeDate")),
    }


def comment_row(issue_key: str, raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": raw["id"],
        "issue_key": issue_key,
        "author_name": (raw.get("author") or {}).get("displayName"),
        "author_account_id": (raw.get("author") or {}).get("accountId"),
        "body_adf": raw.get("body") if isinstance(raw.get("body"), dict) else None,
        "body_text": adf_to_text(raw.get("body")),
        "created_at": parse_dt(raw["created"]),
        "updated_at": parse_dt(raw.get("updated")),
    }


def issue_rows(
    raw: dict[str, Any], *, sprint_field: str | None, story_points_field: str | None
) -> IssueRows:
    f = raw["fields"]
    key = raw["key"]
    issuetype = f.get("issuetype") or {}
    status = f.get("status") or {}
    assignee = f.get("assignee") or {}
    parent = f.get("parent") or {}

    issue = {
        "key": key,
        "id": raw["id"],
        "project_key": key.split("-", 1)[0],
        "issue_type": issuetype.get("name", "?"),
        "is_subtask": bool(issuetype.get("subtask")),
        "summary": f.get("summary") or "",
        "description_adf": f.get("description") if isinstance(f.get("description"), dict) else None,
        "description_text": adf_to_text(f.get("description")),
        "status": status.get("name", "?"),
        "status_category": (status.get("statusCategory") or {}).get("key", "undefined"),
        "priority": (f.get("priority") or {}).get("name"),
        "assignee_account_id": assignee.get("accountId"),
        "assignee_name": assignee.get("displayName"),
        "reporter_name": (f.get("reporter") or {}).get("displayName"),
        "story_points": f.get(story_points_field) if story_points_field else None,
        "due_date": parse_date(f.get("duedate")),
        "parent_key": parent.get("key"),
        "labels": list(f.get("labels") or []),
        "components": [c["name"] for c in f.get("components") or [] if c.get("name")],
        "created_at": parse_dt(f["created"]),
        "updated_at": parse_dt(f["updated"]),
        "resolved_at": parse_dt(f.get("resolutiondate")),
        "raw": raw,
    }

    sprints = [sprint_row(s) for s in (f.get(sprint_field) or [])] if sprint_field else []

    links = []
    for link in f.get("issuelinks") or []:
        link_type = link.get("type") or {}
        if "outwardIssue" in link:
            target, direction, label = link["outwardIssue"], "outward", link_type.get("outward")
        elif "inwardIssue" in link:
            target, direction, label = link["inwardIssue"], "inward", link_type.get("inward")
        else:
            continue
        tf = target.get("fields") or {}
        links.append(
            {
                "id": link["id"],
                "source_key": key,
                "target_key": target["key"],
                "link_type": link_type.get("name", "?"),
                "direction": direction,
                "label": label or link_type.get("name", "?"),
                "target_summary": tf.get("summary"),
                "target_status": (tf.get("status") or {}).get("name"),
                "target_type": (tf.get("issuetype") or {}).get("name"),
            }
        )

    comment_block = f.get("comment") or {}
    raw_comments = comment_block.get("comments") or []
    comments = [comment_row(key, c) for c in raw_comments]
    total = comment_block.get("total")
    complete = total is None or total <= len(raw_comments)

    return IssueRows(
        issue=issue, sprints=sprints, links=links, comments=comments, comments_complete=complete
    )


def repository_row(raw: dict[str, Any]) -> dict[str, Any]:
    project = raw.get("project") or {}
    return {
        "slug": raw["slug"],
        "name": raw.get("name") or raw["slug"],
        "is_private": raw.get("is_private"),
        "main_branch": (raw.get("mainbranch") or {}).get("name"),
        "updated_on": parse_dt(raw.get("updated_on")),
        # O projeto do Bitbucket (OrganIA, weon) segmenta o menu do topo e o Workspace.
        "project_key": project.get("key"),
        "project_name": project.get("name"),
    }


def _bitbucket_identity(user: dict[str, Any] | None) -> str | None:
    user = user or {}
    return user.get("account_id") or user.get("uuid")


def bitbucket_avatar(user: dict[str, Any] | None) -> str | None:
    """Foto do usuário (`links.avatar`), só por https: ela vira `src` de imagem na tela, e um
    esquema qualquer vindo de fora não entra ali."""
    href = (((user or {}).get("links") or {}).get("avatar") or {}).get("href")
    return href if isinstance(href, str) and href.startswith("https://") else None


def pull_request_row(
    repo_slug: str, raw: dict[str, Any], *, project_keys: list[str]
) -> dict[str, Any]:
    source = raw.get("source") or {}
    source_branch = (source.get("branch") or {}).get("name")
    participants = [
        {
            "role": p.get("role"),
            "approved": bool(p.get("approved")),
            "state": p.get("state"),
            "name": (p.get("user") or {}).get("display_name"),
            "account_id": _bitbucket_identity(p.get("user")),
            "avatar_url": bitbucket_avatar(p.get("user")),
        }
        for p in raw.get("participants") or []
    ]
    return {
        "repo_slug": repo_slug,
        "id": raw["id"],
        "title": raw.get("title") or "",
        "description": raw.get("description") or None,
        "state": raw["state"],
        "draft": bool(raw.get("draft")),
        "author_name": (raw.get("author") or {}).get("display_name"),
        "author_account_id": _bitbucket_identity(raw.get("author")),
        "source_branch": source_branch,
        "source_commit": (source.get("commit") or {}).get("hash"),
        "destination_branch": ((raw.get("destination") or {}).get("branch") or {}).get("name"),
        "participants": participants,
        "comment_count": raw.get("comment_count"),
        "task_count": raw.get("task_count"),
        "issue_keys": extract_issue_keys(
            source_branch, raw.get("title"), project_keys=project_keys
        ),
        "url": ((raw.get("links") or {}).get("html") or {}).get("href"),
        "created_on": parse_dt(raw.get("created_on")),
        "updated_on": parse_dt(raw.get("updated_on")),
    }


def pr_comment_row(repo_slug: str, pr_id: int, raw: dict[str, Any]) -> dict[str, Any]:
    """Comentário de PR.

    Guarda só o `raw` (markdown) de `content`. O `html` que o Bitbucket devolve junto
    é conteúdo de terceiro pronto para injeção — a tela renderiza texto, não HTML.
    """
    inline = raw.get("inline") or {}
    return {
        "repo_slug": repo_slug,
        "pr_id": pr_id,
        "id": raw["id"],
        "parent_id": (raw.get("parent") or {}).get("id"),
        "author_name": (raw.get("user") or {}).get("display_name"),
        "author_account_id": _bitbucket_identity(raw.get("user")),
        "body_text": (raw.get("content") or {}).get("raw") or "",
        "inline_path": inline.get("path"),
        "inline_from": inline.get("from"),
        "inline_to": inline.get("to"),
        "is_deleted": bool(raw.get("deleted")),
        "created_on": parse_dt(raw.get("created_on")),
        "updated_on": parse_dt(raw.get("updated_on")),
    }


def branch_row(repo_slug: str, raw: dict[str, Any], *, project_keys: list[str]) -> dict[str, Any]:
    target = raw.get("target") or {}
    return {
        "repo_slug": repo_slug,
        "name": raw["name"],
        "target_hash": target.get("hash"),
        "target_date": parse_dt(target.get("date")),
        "issue_keys": extract_issue_keys(raw["name"], project_keys=project_keys),
    }


def build_status(statuses: list[dict[str, Any]]) -> str | None:
    """Pior estado entre os builds do último commit: FAILED > INPROGRESS > SUCCESSFUL."""
    states = {s.get("state") for s in statuses}
    for state in ("FAILED", "STOPPED", "INPROGRESS", "SUCCESSFUL"):
        if state in states:
            return state
    return None


# --- GitHub -------------------------------------------------------------------------------
# O PR do GitHub vira a mesma linha do Bitbucket: selo, linha do tempo, feed e Concluir leem
# um espelho só. Identidade é o `login` (o mesmo que o `/user` devolve para o dev).

GITHUB_STATES = {"OPEN": "OPEN", "MERGED": "MERGED", "CLOSED": "DECLINED"}
# `statusCheckRollup` → o vocabulário de build do Bitbucket, que o selo já entende.
GITHUB_BUILDS = {
    "SUCCESS": "SUCCESSFUL",
    "FAILURE": "FAILED",
    "ERROR": "FAILED",
    "PENDING": "INPROGRESS",
    "EXPECTED": "INPROGRESS",
}
GITHUB_REVIEW_STATES = {"APPROVED": "approved", "CHANGES_REQUESTED": "changes_requested"}


def _https(url: str | None) -> str | None:
    return url if isinstance(url, str) and url.startswith("https://") else None


def github_repository_row(raw: dict[str, Any]) -> dict[str, Any]:
    owner = (raw.get("owner") or {}).get("login") or raw["nameWithOwner"].split("/", 1)[0]
    return {
        "slug": raw["name"].lower(),
        "name": raw["name"],
        "is_private": raw.get("isPrivate"),
        "main_branch": (raw.get("defaultBranchRef") or {}).get("name"),
        # O `pushedAt` é o que muda com push — o papel do `updated_on` do Bitbucket no sync de
        # branches.
        "updated_on": parse_dt(raw.get("pushedAt") or raw.get("updatedAt")),
        # O dono do repo faz o papel do projeto do Bitbucket (menu e aba do Workspace).
        "project_key": f"github:{owner.lower()}",
        "project_name": f"GitHub · {owner}",
        "provider": "github",
        "full_name": raw["nameWithOwner"],
    }


def _github_participants(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """Revisor com a última review que decide (aprovou / pediu ajuste) — como o participante do
    Bitbucket, que guarda o estado até o revisor mexer de novo. Quem só comentou entra como
    participante; quem foi pedido e ainda não revisou, como reviewer pendente. O autor fica
    fora, como no Bitbucket ele não aprova o próprio PR."""
    author = ((raw.get("author") or {}).get("login") or "").lower()
    people: dict[str, dict[str, Any]] = {}

    def person(actor: dict[str, Any], *, role: str) -> dict[str, Any] | None:
        login = actor.get("login") or actor.get("slug")
        if not login or login.lower() == author:
            return None
        ident = login if actor.get("login") else f"team:{login}"
        entry = people.setdefault(
            ident,
            {
                "role": role,
                "approved": False,
                "state": None,
                "name": actor.get("name") or login,
                "account_id": ident,
                "avatar_url": _https(actor.get("avatarUrl")),
            },
        )
        if role == "REVIEWER":
            entry["role"] = "REVIEWER"
        return entry

    reviews = sorted(
        ((raw.get("reviews") or {}).get("nodes") or []), key=lambda r: r.get("submittedAt") or ""
    )
    for review in reviews:
        state = review.get("state")
        if state == "PENDING":
            continue
        decisive = state in GITHUB_REVIEW_STATES or state == "DISMISSED"
        entry = person(review.get("author") or {}, role="REVIEWER" if decisive else "PARTICIPANT")
        if entry is None or not decisive:
            continue
        entry["state"] = GITHUB_REVIEW_STATES.get(state)
        entry["approved"] = state == "APPROVED"

    for request in (raw.get("reviewRequests") or {}).get("nodes") or []:
        person(request.get("requestedReviewer") or {}, role="REVIEWER")
    return list(people.values())


def github_build_status(raw: dict[str, Any]) -> str | None:
    commits = (raw.get("commits") or {}).get("nodes") or []
    rollup = ((commits[-1] if commits else {}).get("commit") or {}).get("statusCheckRollup")
    return GITHUB_BUILDS.get((rollup or {}).get("state"))


def github_pull_request_row(
    repo_slug: str, raw: dict[str, Any], *, project_keys: list[str]
) -> dict[str, Any]:
    author = raw.get("author") or {}
    source_branch = raw.get("headRefName")
    # A contagem só decide quando rebaixar os comentários: conversa + reviews (cada resposta
    # de código cria uma review, então ela muda junto).
    comment_count = (raw.get("comments") or {}).get("totalCount", 0) + (
        (raw.get("reviews") or {}).get("totalCount", 0)
    )
    return {
        "repo_slug": repo_slug,
        "id": raw["number"],
        "title": raw.get("title") or "",
        "description": raw.get("body") or None,
        "state": GITHUB_STATES.get(raw.get("state"), raw.get("state") or "OPEN"),
        "draft": bool(raw.get("isDraft")),
        "author_name": author.get("name") or author.get("login"),
        "author_account_id": author.get("login"),
        "source_branch": source_branch,
        "source_commit": raw.get("headRefOid"),
        "destination_branch": raw.get("baseRefName"),
        "participants": _github_participants(raw),
        "comment_count": comment_count,
        "task_count": None,
        "build_status": github_build_status(raw),
        "issue_keys": extract_issue_keys(
            source_branch, raw.get("title"), project_keys=project_keys
        ),
        "url": _https(raw.get("url")),
        "created_on": parse_dt(raw.get("createdAt")),
        "updated_on": parse_dt(raw.get("updatedAt")),
    }


def github_comment_row(repo_slug: str, pr_id: int, raw: dict[str, Any]) -> dict[str, Any]:
    """Comentário de PR do GitHub (`kind` diz de onde veio). Guarda só o markdown (`body`)."""
    user = raw.get("user") or {}
    inline = raw.get("kind") == "review_comment"
    line = raw.get("line") or raw.get("original_line")
    return {
        "repo_slug": repo_slug,
        "pr_id": pr_id,
        "id": raw["id"],
        "parent_id": raw.get("in_reply_to_id"),
        "author_name": user.get("login"),
        "author_account_id": user.get("login"),
        "body_text": raw.get("body") or "",
        "inline_path": raw.get("path") if inline else None,
        "inline_from": raw.get("start_line") if inline else None,
        "inline_to": line if inline else None,
        "is_deleted": False,
        "created_on": parse_dt(raw.get("created_at") or raw.get("submitted_at")),
        "updated_on": parse_dt(raw.get("updated_at") or raw.get("submitted_at")),
    }


def github_branch_row(
    repo_slug: str, raw: dict[str, Any], *, project_keys: list[str]
) -> dict[str, Any]:
    target = raw.get("target") or {}
    return {
        "repo_slug": repo_slug,
        "name": raw["name"],
        "target_hash": target.get("oid"),
        "target_date": parse_dt(target.get("committedDate")),
        "issue_keys": extract_issue_keys(raw["name"], project_keys=project_keys),
    }
