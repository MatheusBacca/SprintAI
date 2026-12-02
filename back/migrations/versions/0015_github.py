"""PRs do GitHub no mesmo espelho dos do Bitbucket.

Os cards do WeON Studio têm os PRs no GitHub (`rogerio-weon/agent-builder-weon`). Em vez de
uma segunda família de tabelas, o repo do GitHub entra em `bb_repository` com `provider =
'github'` e o nome completo (`dono/repo`) — selo, linha do tempo, feed e Concluir leem as
mesmas linhas. O `slug` dele é o nome do repo em minúsculas, como o do Bitbucket; a
configuração recusa um repo do GitHub com o mesmo nome de um do Bitbucket escolhido.

O feed ganha a origem `github`, para o evento não se passar por um do Bitbucket.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-02
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _execute_script(sql: str) -> None:
    for statement in sql.split(";"):
        if statement.strip():
            op.execute(statement)


def upgrade() -> None:
    _execute_script(
        """
        ALTER TABLE bb_repository
            ADD COLUMN provider text NOT NULL DEFAULT 'bitbucket'
                CHECK (provider IN ('bitbucket', 'github')),
            ADD COLUMN full_name text;

        ALTER TABLE activity_event DROP CONSTRAINT activity_event_source_check;
        ALTER TABLE activity_event ADD CONSTRAINT activity_event_source_check
            CHECK (source IN ('jira', 'bitbucket', 'github', 'local'))
        """
    )


def downgrade() -> None:
    _execute_script(
        """
        DELETE FROM activity_event WHERE source = 'github';
        ALTER TABLE activity_event DROP CONSTRAINT activity_event_source_check;
        ALTER TABLE activity_event ADD CONSTRAINT activity_event_source_check
            CHECK (source IN ('jira', 'bitbucket', 'local'));

        DELETE FROM bb_pull_request
            WHERE repo_slug IN (SELECT slug FROM bb_repository WHERE provider = 'github');
        DELETE FROM bb_branch
            WHERE repo_slug IN (SELECT slug FROM bb_repository WHERE provider = 'github');
        DELETE FROM bb_repository WHERE provider = 'github';
        ALTER TABLE bb_repository DROP COLUMN full_name, DROP COLUMN provider
        """
    )
