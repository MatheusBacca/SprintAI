"""Qual cliente escreve num PR: o do Bitbucket ou o do GitHub, pelo repo do espelho.

O Concluir (merge) e os botões de rascunho falam com "o PR"; quem decide para onde a escrita
vai é o `provider` do repo em `bb_repository`. Os clientes só abrem quando usados: quem não
tem PR no GitHub não precisa da conexão do GitHub para concluir um card do Bitbucket.
"""

from typing import Any

import asyncpg

from integrations import factory
from integrations.bitbucket_client import BitbucketClient
from integrations.github_client import GitHubClient
from repositories import bitbucket_repo
from security.credential_store import CredentialStore
from services.sync.engine import load_scope

SERVICE_NAMES = {"bitbucket": "Bitbucket", "github": "GitHub"}
WRITE_SCOPES = {
    "bitbucket": "o token precisa do escopo write:pullrequest:bitbucket",
    "github": "o token precisa do escopo repo (ou de Pull requests: escrita, no fine-grained)",
}


class PrHosts:
    def __init__(
        self, store: CredentialStore, providers: dict[str, str], github_repos: list[str]
    ) -> None:
        self._store = store
        self._providers = providers
        self._github_repos = github_repos
        self._bitbucket: BitbucketClient | None = None
        self._github: GitHubClient | None = None

    def provider(self, repo_slug: str) -> str:
        return self._providers.get(repo_slug, "bitbucket")

    def service(self, repo_slug: str) -> str:
        return SERVICE_NAMES[self.provider(repo_slug)]

    def write_scope(self, repo_slug: str) -> str:
        return WRITE_SCOPES[self.provider(repo_slug)]

    def _client(self, repo_slug: str) -> BitbucketClient | GitHubClient:
        if self.provider(repo_slug) == "github":
            if self._github is None:
                self._github = factory.github_client(self._store, self._github_repos)
            return self._github
        if self._bitbucket is None:
            self._bitbucket = factory.bitbucket_client(self._store)
        return self._bitbucket

    async def merge_pull_request(
        self, repo_slug: str, pr_id: int, *, strategy: str, close_source_branch: bool
    ) -> dict[str, Any]:
        return await self._client(repo_slug).merge_pull_request(
            repo_slug, pr_id, strategy=strategy, close_source_branch=close_source_branch
        )

    async def set_draft(self, repo_slug: str, pr_id: int, draft: bool) -> dict[str, Any]:
        """Devolve o PR (ou o pedaço dele) com o `draft` como ficou."""
        return await self._client(repo_slug).set_draft(repo_slug, pr_id, draft)

    async def aclose(self) -> None:
        for client in (self._bitbucket, self._github):
            if client is not None:
                await client.aclose()

    async def __aenter__(self) -> "PrHosts":
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self.aclose()


async def open_hosts(pool: asyncpg.Pool, store: CredentialStore) -> PrHosts:
    providers = await bitbucket_repo.repo_providers(pool)
    scope = await load_scope(pool)
    return PrHosts(store, providers, scope.github.repos)


async def provider_of(pool: asyncpg.Pool, repo_slug: str) -> str:
    return (await bitbucket_repo.repo_providers(pool)).get(repo_slug, "bitbucket")
