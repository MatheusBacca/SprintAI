"""PRs do GitHub (WeON Studio) no mesmo espelho dos do Bitbucket."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx

from integrations.github_client import GitHubClient
from repositories import bitbucket_repo
from services.sync.github_sync import GitHubSyncer
from services.sync.mappers import github_pull_request_row
from services.sync.scope import GitHubScope, SyncScope

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
REPO = "rogerio-weon/agent-builder-weon"
SLUG = "agent-builder-weon"


def _actor(login: str, name: str | None = None) -> dict:
    return {"login": login, "name": name or login, "avatarUrl": f"https://a/{login}.png"}


def github_pr(
    number: int,
    branch: str,
    *,
    state: str = "OPEN",
    updated: str = "2026-12-01T10:00:00Z",
    author: str = "MatheusBacca-weon",
    reviews: list[tuple[str, str]] = (),
    requested: list[str] = (),
    comments: int = 0,
    rollup: str | None = "SUCCESS",
    head: str = "abc",
    draft: bool = False,
) -> dict:
    return {
        "id": f"PR_{number}",
        "number": number,
        "title": f"{branch} título",
        "body": None,
        "state": state,
        "isDraft": draft,
        "url": f"https://github.com/{REPO}/pull/{number}",
        "createdAt": "2026-11-30T10:00:00Z",
        "updatedAt": updated,
        "author": _actor(author),
        "headRefName": branch,
        "headRefOid": head,
        "baseRefName": "main",
        "comments": {"totalCount": comments},
        "reviews": {
            "totalCount": len(reviews),
            "nodes": [
                {"state": s, "submittedAt": f"2026-12-01T0{i}:00:00Z", "author": _actor(login)}
                for i, (login, s) in enumerate(reviews)
            ],
        },
        "reviewRequests": {"nodes": [{"requestedReviewer": _actor(r)} for r in requested]},
        "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": rollup}}}]},
    }


class FakeGitHub:
    def __init__(self) -> None:
        self.prs: list[dict] = []
        self.branches: list[dict] = []
        self.issue_comments: dict[int, list[dict]] = {}
        self.pushed_at = "2026-12-01T10:00:00Z"

    def _graphql(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        query, variables = body["query"], body["variables"]
        if "pullRequests(" in query:
            states = set(variables.get("states") or [])
            nodes = [p for p in self.prs if not states or p["state"] in states]
            nodes.sort(key=lambda p: p["updatedAt"], reverse=True)
            page = {"pageInfo": {"hasNextPage": False}, "nodes": nodes}
            return httpx.Response(200, json={"data": {"repository": {"pullRequests": page}}})
        if "refs(" in query:
            wanted = variables.get("query") or ""
            nodes = [b for b in self.branches if wanted in b["name"]]
            refs = {"pageInfo": {"hasNextPage": False}, "nodes": nodes}
            return httpx.Response(200, json={"data": {"repository": {"refs": refs}}})
        repo = {
            "name": "agent-builder-weon",
            "nameWithOwner": REPO,
            "isPrivate": True,
            "pushedAt": self.pushed_at,
            "updatedAt": self.pushed_at,
            "owner": {"login": "rogerio-weon"},
            "defaultBranchRef": {"name": "main"},
        }
        return httpx.Response(200, json={"data": {"repository": repo}})

    def mount(self, router: respx.MockRouter) -> None:
        router.get("https://api.github.com/user").mock(
            return_value=httpx.Response(200, json={"login": "MatheusBacca-weon", "name": "Matheus"})
        )
        router.post("https://api.github.com/graphql").mock(side_effect=self._graphql)
        router.get(url__regex=r".*/issues/(?P<n>\d+)/comments.*").mock(
            side_effect=lambda request, n: httpx.Response(
                200, json=self.issue_comments.get(int(n), [])
            )
        )
        router.get(url__regex=r".*/pulls/\d+/(comments|reviews).*").mock(
            return_value=httpx.Response(200, json=[])
        )


async def _run(fake, db_pool, *, now=NOW, my_keys=(), other=(), **scope):
    scope = {"repos": [REPO], "pr_scope": "all", **scope}
    with respx.mock(assert_all_called=False) as router:
        fake.mount(router)
        async with GitHubClient.create(api_token="ghp_" + "x" * 36, repos=scope["repos"]) as gh:
            syncer = GitHubSyncer(
                gh,
                db_pool,
                GitHubScope(**scope),
                project_keys=["WAI"],
                my_issue_keys=list(my_keys),
                other_repo_slugs=list(other),
                now=lambda: now,
            )
            return await syncer.run()


def test_pr_do_github_vira_a_linha_do_bitbucket():
    raw = github_pr(
        164,
        "feat/WAI-11003-slack-app",
        state="CLOSED",
        reviews=[("saulo", "COMMENTED"), ("saulo", "CHANGES_REQUESTED"), ("ana", "APPROVED")],
        requested=["willian"],
        comments=2,
        rollup="FAILURE",
    )
    row = github_pull_request_row(SLUG, raw, project_keys=["WAI"])

    assert row["state"] == "DECLINED"
    assert row["issue_keys"] == ["WAI-11003"]
    assert row["build_status"] == "FAILED"
    assert row["comment_count"] == 5  # 2 da conversa + 3 reviews
    by_id = {p["account_id"]: p for p in row["participants"]}
    assert by_id["saulo"]["state"] == "changes_requested"
    assert by_id["ana"]["approved"] is True
    # Pedido e ainda sem review: reviewer pendente, como no Bitbucket.
    assert by_id["willian"] == {**by_id["willian"], "role": "REVIEWER", "approved": False}
    assert "MatheusBacca-weon" not in by_id


def test_review_descartada_limpa_o_pedido_de_ajuste():
    raw = github_pr(1, "WAI-1-x", reviews=[("saulo", "CHANGES_REQUESTED"), ("saulo", "DISMISSED")])
    (saulo,) = github_pull_request_row(SLUG, raw, project_keys=["WAI"])["participants"]
    assert (saulo["state"], saulo["approved"]) == (None, False)


def test_repo_com_o_mesmo_nome_no_bitbucket_e_no_github_e_recusado():
    with pytest.raises(ValueError, match="Mesmo nome"):
        SyncScope.model_validate(
            {"bitbucket": {"repo_slugs": ["monitoria"]}, "github": {"repos": ["x/Monitoria"]}}
        )
    with pytest.raises(ValueError, match="dono/repo"):
        GitHubScope(repos=["agent-builder-weon"])


async def test_primeira_carga_espelha_pr_branch_e_repo_do_github(db_pool):
    fake = FakeGitHub()
    fake.prs.append(github_pr(166, "fix/WAI-11103-noa", reviews=[("saulo", "APPROVED")]))
    fake.branches.append(
        {"name": "fix/WAI-11103-noa", "target": {"oid": "abc", "committedDate": "2026-12-01T09:00:00Z"}}
    )

    stats = await _run(fake, db_pool)

    assert (stats.repositories, stats.pull_requests, stats.branches) == (1, 1, 1)
    repo = await db_pool.fetchrow("SELECT * FROM bb_repository WHERE slug = $1", SLUG)
    assert (repo["provider"], repo["full_name"], repo["main_branch"]) == ("github", REPO, "main")
    pr = await db_pool.fetchrow("SELECT * FROM bb_pull_request WHERE repo_slug = $1", SLUG)
    assert (pr["id"], pr["build_status"], pr["issue_keys"]) == (166, "SUCCESSFUL", ["WAI-11103"])
    # Primeira carga não despeja o histórico no feed.
    assert await db_pool.fetchval("SELECT count(*) FROM activity_event") == 0


async def test_aprovacao_no_segundo_ciclo_vira_evento_do_github(db_pool):
    fake = FakeGitHub()
    fake.prs.append(github_pr(166, "fix/WAI-11103-noa", requested=["saulo"]))
    await _run(fake, db_pool)

    fake.prs[0] = github_pr(
        166, "fix/WAI-11103-noa", reviews=[("saulo", "APPROVED")], updated="2026-12-02T11:59:00Z"
    )
    await _run(fake, db_pool, now=NOW + timedelta(minutes=5))

    rows = await db_pool.fetch("SELECT source, kind, dedupe_key FROM activity_event")
    assert [(r["source"], r["kind"]) for r in rows] == [("github", "pr_approved")]
    assert rows[0]["dedupe_key"].startswith("gh:pr:agent-builder-weon:166:")


async def test_so_os_meus_filtra_pelo_login_e_pelas_tarefas(db_pool):
    fake = FakeGitHub()
    fake.prs += [
        github_pr(1, "WAI-1-meu"),
        github_pr(2, "WAI-2-de-outro", author="rogerio"),
        github_pr(3, "WAI-3-tarefa-minha", author="rogerio"),
    ]
    stats = await _run(fake, db_pool, pr_scope="mine", my_keys=["WAI-3"])

    ids = [r["id"] for r in await db_pool.fetch("SELECT id FROM bb_pull_request ORDER BY id")]
    assert ids == [1, 3]
    assert stats.skipped_not_mine == 1


async def test_poda_de_um_provedor_nao_leva_os_prs_do_outro(db_pool):
    fake = FakeGitHub()
    fake.prs.append(github_pr(166, "fix/WAI-11103-noa", author="rogerio"))
    await _run(fake, db_pool)

    # O sync do Bitbucket, só com "os meus" e sem conhecer o login do GitHub, não apaga o PR
    # do Studio: ele é de outro provedor e está entre os repos escolhidos.
    await bitbucket_repo.prune(
        db_pool,
        repo_slugs=["monitoria"],
        my_identities=["{bb-uuid}"],
        my_issue_keys=[],
        other_slugs=[SLUG],
    )
    assert await db_pool.fetchval("SELECT count(*) FROM bb_pull_request") == 1
    assert await db_pool.fetchval("SELECT provider FROM bb_repository") == "github"

    # Tirado da configuração, sai.
    await bitbucket_repo.prune(
        db_pool, repo_slugs=["monitoria"], my_identities=None, my_issue_keys=[], other_slugs=[]
    )
    assert await db_pool.fetchval("SELECT count(*) FROM bb_pull_request") == 0


async def test_comentario_novo_da_conversa_e_baixado_quando_a_contagem_muda(db_pool):
    fake = FakeGitHub()
    fake.prs.append(github_pr(166, "fix/WAI-11103-noa"))
    await _run(fake, db_pool)

    fake.prs[0] = github_pr(166, "fix/WAI-11103-noa", comments=1, updated="2026-12-02T11:59:00Z")
    fake.issue_comments[166] = [
        {
            "id": 9001,
            "user": {"login": "saulo"},
            "body": "Faltou o teste do encerramento",
            "created_at": "2026-12-02T11:58:00Z",
            "updated_at": "2026-12-02T11:58:00Z",
        }
    ]
    stats = await _run(fake, db_pool, now=NOW + timedelta(minutes=5))

    assert stats.pr_comments == 1
    comment = await db_pool.fetchrow("SELECT * FROM bb_pr_comment")
    assert (comment["id"], comment["author_account_id"]) == (9001, "saulo")
    kinds = [r["kind"] for r in await db_pool.fetch("SELECT kind FROM activity_event")]
    assert kinds == ["pr_comment"]
