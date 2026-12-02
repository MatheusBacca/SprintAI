"""Cliente do GitHub (REST v3 + GraphQL v4), para os repos que não estão no Bitbucket.

Os cards do WeON Studio têm os PRs no GitHub. O espelho é o mesmo do Bitbucket, então este
cliente devolve o PR **cru do GitHub** e o `mappers` o converte para a linha de sempre.

Leitura sai quase toda pelo GraphQL: uma página de PRs já traz reviews, reviewers pedidos,
contagem de comentários e o resultado dos checks do último commit — no REST isso seria uma
chamada por PR. Os comentários (REST) só são baixados quando a contagem muda, como no
Bitbucket.

Escreve duas coisas, cada uma confirmada pelo dev na tela: o **merge** (o "Concluir" do
card, `idempotent=False`) e o **rascunho** (pôr ou liberar). Reviewers do GitHub ainda se
mexem no próprio GitHub.

O repo é chamado pelo `slug` do espelho (o nome em minúsculas); o cliente guarda o mapa
`slug → dono/nome` dos repos escolhidos na configuração.
"""

from collections.abc import AsyncIterator, Iterable
from datetime import datetime
from typing import Any

import httpx

from integrations.errors import IntegrationError, PermissionDenied, ResourceNotFound
from integrations.http import ApiTransport, BearerAuth

SERVICE = "GitHub"
GITHUB_API = "https://api.github.com"
# Os estados do GraphQL; o mapper traduz para os do Bitbucket (CLOSED → DECLINED).
PR_STATES = ("OPEN", "MERGED", "CLOSED")
# A estratégia do Concluir é a do Bitbucket; o GitHub chama o fast-forward de "rebase".
MERGE_METHODS = {"merge_commit": "merge", "squash": "squash", "fast_forward": "rebase"}

# O token clássico diz os escopos no `x-oauth-scopes`; o fine-grained não diz nada.
REQUIRED_SCOPES: dict[str, str] = {
    "repo": "ler PRs, comentários e checks dos repos privados, mergear e pôr em rascunho",
}

_ACTOR = """
    login
    avatarUrl
    ... on User { name }
"""

_PR_FIELDS = f"""
    id
    number
    title
    body
    state
    isDraft
    url
    createdAt
    updatedAt
    author {{ {_ACTOR} }}
    headRefName
    headRefOid
    baseRefName
    comments {{ totalCount }}
    reviews(last: 100) {{
        totalCount
        nodes {{ state submittedAt author {{ {_ACTOR} }} }}
    }}
    reviewRequests(first: 50) {{
        nodes {{
            requestedReviewer {{
                ... on User {{ login name avatarUrl }}
                ... on Team {{ slug name avatarUrl }}
            }}
        }}
    }}
    commits(last: 1) {{ nodes {{ commit {{ statusCheckRollup {{ state }} }} }} }}
"""

_PULL_REQUESTS_QUERY = f"""
query($owner: String!, $name: String!, $states: [PullRequestState!], $after: String,
      $first: Int!) {{
  repository(owner: $owner, name: $name) {{
    pullRequests(first: $first, after: $after, states: $states,
                 orderBy: {{field: UPDATED_AT, direction: DESC}}) {{
      pageInfo {{ hasNextPage endCursor }}
      nodes {{ {_PR_FIELDS} }}
    }}
  }}
}}
"""

_PULL_REQUEST_QUERY = f"""
query($owner: String!, $name: String!, $number: Int!) {{
  repository(owner: $owner, name: $name) {{
    pullRequest(number: $number) {{ {_PR_FIELDS} }}
  }}
}}
"""

_REPOSITORY_QUERY = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    name
    nameWithOwner
    isPrivate
    pushedAt
    updatedAt
    owner { login }
    defaultBranchRef { name }
  }
}
"""

_BRANCHES_QUERY = """
query($owner: String!, $name: String!, $query: String, $after: String) {
  repository(owner: $owner, name: $name) {
    refs(refPrefix: "refs/heads/", query: $query, first: 100, after: $after,
         orderBy: {field: TAG_COMMIT_DATE, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes { name target { oid ... on Commit { committedDate } } }
    }
  }
}
"""

_DRAFT_MUTATIONS = {
    True: """
mutation($id: ID!) {
  convertPullRequestToDraft(input: {pullRequestId: $id}) { pullRequest { isDraft } }
}
""",
    False: """
mutation($id: ID!) {
  markPullRequestReadyForReview(input: {pullRequestId: $id}) { pullRequest { isDraft } }
}
""",
}


def split_full_name(full_name: str) -> tuple[str, str]:
    owner, _, name = full_name.partition("/")
    return owner, name


class GitHubClient:
    def __init__(self, transport: ApiTransport, repos: Iterable[str] = ()) -> None:
        self._http = transport
        # slug do espelho → "dono/nome".
        self.repos = {split_full_name(r)[1].lower(): r for r in repos}

    @classmethod
    def create(
        cls,
        *,
        api_token: str,
        repos: Iterable[str] = (),
        client: httpx.AsyncClient | None = None,
        **transport_kwargs: Any,
    ) -> "GitHubClient":
        transport = ApiTransport(
            service=SERVICE,
            base_url=GITHUB_API,
            auth=BearerAuth(api_token),
            client=client,
            accept="application/vnd.github+json",
            **transport_kwargs,
        )
        return cls(transport, repos)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> "GitHubClient":
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self.aclose()

    def full_name(self, repo_slug: str) -> str:
        full = self.repos.get(repo_slug.lower())
        if not full:
            raise ResourceNotFound(
                SERVICE, f"GitHub: o repositório {repo_slug} não está entre os escolhidos.", 404
            )
        return full

    # --- Conta --------------------------------------------------------------------

    async def current_user(self) -> dict[str, Any]:
        return await self._http.get("/user")

    async def current_user_with_scopes(self) -> tuple[dict[str, Any], set[str] | None]:
        """A conta e os escopos do token clássico (`x-oauth-scopes`). `None` no token
        fine-grained, que não declara escopos."""
        response = await self._http.get("/user", raw=True)
        header = response.headers.get("x-oauth-scopes")
        scopes = {s.strip() for s in header.split(",") if s.strip()} if header else None
        return (response.json() if response.content else {}), scopes

    # --- Repositórios -------------------------------------------------------------

    async def iter_user_repositories(self) -> AsyncIterator[dict[str, Any]]:
        """Os repos que o token enxerga: os dele, os em que colabora e os das organizações."""
        async for repo in self._iter_rest(
            "/user/repos",
            {
                "per_page": 100,
                "sort": "updated",
                "affiliation": "owner,collaborator,organization_member",
            },
        ):
            yield repo

    async def repository(self, full_name: str) -> dict[str, Any] | None:
        owner, name = split_full_name(full_name)
        data = await self.graphql(_REPOSITORY_QUERY, {"owner": owner, "name": name})
        return (data or {}).get("repository")

    # --- Pull requests ------------------------------------------------------------

    async def iter_pull_requests(
        self,
        repo_slug: str,
        *,
        states: Iterable[str] = PR_STATES,
        updated_since: datetime | None = None,
        page_size: int = 50,
    ) -> AsyncIterator[dict[str, Any]]:
        """PRs do mais recente para o mais antigo (por `updatedAt`), até o `updated_since`.

        O GraphQL não filtra por data: a lista vem ordenada, e a leitura para no primeiro PR
        mais velho que o cursor.
        """
        owner, name = split_full_name(self.full_name(repo_slug))
        after = None
        while True:
            data = await self.graphql(
                _PULL_REQUESTS_QUERY,
                {
                    "owner": owner,
                    "name": name,
                    "states": list(states),
                    "after": after,
                    "first": page_size,
                },
            )
            page = ((data or {}).get("repository") or {}).get("pullRequests") or {}
            for pr in page.get("nodes") or []:
                if updated_since and _parse(pr.get("updatedAt")) < updated_since:
                    return
                yield pr
            info = page.get("pageInfo") or {}
            if not info.get("hasNextPage"):
                return
            after = info.get("endCursor")

    async def get_pull_request(self, repo_slug: str, number: int) -> dict[str, Any]:
        owner, name = split_full_name(self.full_name(repo_slug))
        data = await self.graphql(
            _PULL_REQUEST_QUERY, {"owner": owner, "name": name, "number": number}
        )
        pr = ((data or {}).get("repository") or {}).get("pullRequest")
        if not pr:
            raise ResourceNotFound(SERVICE, f"GitHub: PR #{number} não encontrado.", 404)
        return pr

    async def iter_pull_request_comments(
        self, repo_slug: str, number: int
    ) -> AsyncIterator[dict[str, Any]]:
        """Conversa, comentários de código e o texto das reviews, com `kind` marcando a origem
        (`issue`, `review_comment`, `review`), do mais antigo para o mais novo."""
        full = self.full_name(repo_slug)
        items: list[dict[str, Any]] = []
        async for raw in self._iter_rest(f"/repos/{full}/issues/{number}/comments", {}):
            items.append({**raw, "kind": "issue"})
        async for raw in self._iter_rest(f"/repos/{full}/pulls/{number}/comments", {}):
            items.append({**raw, "kind": "review_comment"})
        async for raw in self._iter_rest(f"/repos/{full}/pulls/{number}/reviews", {}):
            # Review sem texto (só aprovação) não é comentário: a aprovação já está no PR.
            if (raw.get("body") or "").strip():
                items.append({**raw, "kind": "review"})
        items.sort(key=lambda c: c.get("created_at") or c.get("submitted_at") or "")
        for item in items:
            yield item

    async def merge_pull_request(
        self, repo_slug: str, number: int, *, strategy: str, close_source_branch: bool
    ) -> dict[str, Any]:
        """Mergeia e devolve `{"state": "MERGED"}`. Não repete: um 5xx pode ter mergeado.

        O GitHub não apaga a branch no merge; com `close_source_branch` ela sai depois — e a
        falha dela não desfaz o merge, que já entrou.
        """
        method = MERGE_METHODS.get(strategy)
        if method is None:
            raise ValueError(f"Estratégia de merge desconhecida: {strategy}")
        full = self.full_name(repo_slug)
        pr = await self._http.get(f"/repos/{full}/pulls/{number}")
        result = await self._http.put(
            f"/repos/{full}/pulls/{number}/merge",
            json={"merge_method": method, "sha": (pr.get("head") or {}).get("sha")},
            idempotent=False,
        )
        if not (result or {}).get("merged"):
            raise IntegrationError(SERVICE, "GitHub: o merge não entrou.", 409)
        head = pr.get("head") or {}
        same_repo = ((head.get("repo") or {}).get("full_name") or "").lower() == full.lower()
        if close_source_branch and same_repo and head.get("ref"):
            try:
                await self._http.delete(f"/repos/{full}/git/refs/heads/{head['ref']}")
            except IntegrationError:
                pass  # branch protegida ou já apagada: o merge vale do mesmo jeito
        return {"state": "MERGED"}

    async def set_draft(self, repo_slug: str, number: int, draft: bool) -> dict[str, Any]:
        """Põe em rascunho ou libera para review (só existe no GraphQL). Repetir dá o mesmo PR."""
        pr = await self.get_pull_request(repo_slug, number)
        if bool(pr.get("isDraft")) == draft:
            return {"draft": draft}
        data = await self.graphql(_DRAFT_MUTATIONS[draft], {"id": pr["id"]})
        payload = next(iter((data or {}).values()), {}) or {}
        return {"draft": bool((payload.get("pullRequest") or {}).get("isDraft"))}

    # --- Branches -----------------------------------------------------------------

    async def iter_branches(
        self, repo_slug: str, *, name_contains: str | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        """Branches do commit mais recente para o mais antigo, filtradas pelo nome."""
        owner, name = split_full_name(self.full_name(repo_slug))
        after = None
        while True:
            data = await self.graphql(
                _BRANCHES_QUERY,
                {"owner": owner, "name": name, "query": name_contains, "after": after},
            )
            refs = ((data or {}).get("repository") or {}).get("refs") or {}
            for ref in refs.get("nodes") or []:
                yield ref
            info = refs.get("pageInfo") or {}
            if not info.get("hasNextPage"):
                return
            after = info.get("endCursor")

    # --- Transporte ---------------------------------------------------------------

    async def graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        """Consulta (ou mutação) GraphQL. Erro do GraphQL chega com HTTP 200 e vira exceção
        aqui — sem o texto dele, que pode citar o que foi enviado."""
        is_mutation = query.lstrip().startswith("mutation")
        body = await self._http.post(
            "/graphql",
            json={"query": query, "variables": variables},
            idempotent=not is_mutation,
        )
        errors = (body or {}).get("errors") or []
        if errors:
            kinds = {e.get("type") for e in errors}
            if "NOT_FOUND" in kinds:
                raise ResourceNotFound(SERVICE, "GitHub: repositório ou PR não encontrado.", 404)
            if "FORBIDDEN" in kinds or "INSUFFICIENT_SCOPES" in kinds:
                raise PermissionDenied(
                    SERVICE, "GitHub: token sem permissão — confira os escopos.", 403
                )
            raise IntegrationError(SERVICE, "GitHub: a consulta foi recusada.", None)
        return (body or {}).get("data") or {}

    async def _iter_rest(
        self, path: str, params: dict[str, Any]
    ) -> AsyncIterator[dict[str, Any]]:
        """Paginação do REST pelo cabeçalho `Link` (`rel="next"`)."""
        response = await self._http.get(path, params={"per_page": 100, **params}, raw=True)
        while True:
            for item in response.json() if response.content else []:
                yield item
            next_url = (response.links.get("next") or {}).get("url")
            if not next_url:
                return
            response = await self._http.get(next_url, raw=True)


def _parse(value: str | None) -> datetime:
    return datetime.fromisoformat((value or "1970-01-01T00:00:00Z").replace("Z", "+00:00"))
