# SprintAI na nuvem — plano

> Decidido com o Matheus em 02/12/2026. Ainda não implementado: este é o plano para quando
> formos fazer. O SprintAI de hoje (local-first, um dev só) continua valendo até a fase 8.

## Objetivo

Os devs da WeON se cadastram, têm as próprias configurações e usam o SprintAI num servidor
da empresa, sem rodar nada na máquina. A sincronização com Jira, Bitbucket e GitHub roda
**uma vez para a empresa**, e o "só o que é meu" vira filtro na hora de ler, por dev.

## Decisões

| # | Tema | Decisão | Por quê |
|---|---|---|---|
| D1 | Quem usa | **Só devs da WeON** — uma organização, sem multi-empresa | Um sync compartilhado, uma base de clientes, menos risco de LGPD. Multi-empresa (SaaS) fica fora do escopo |
| D2 | Hospedagem | **VPS/servidor da WeON**, com Docker Compose | Controle total dos dados e nada fora da WeON. A Vercel não roda o worker de sync nem o Postgres com pgvector |
| D3 | Login | **Conta Atlassian (OAuth 2.0 3LO)**, aceita só quem é da organização da WeON | Todo dev já tem a conta, e o mesmo consentimento autoriza o Jira |
| D4 | Credenciais | **OAuth por dev** no lugar dos tokens colados: Atlassian (Jira), consumer OAuth do Bitbucket (workspace `weonrepo`) e um **GitHub App** instalado nos repos do Studio | Token colado não se revoga nem se audita direito. Obs.: o OAuth da Atlassian **não** cobre o Bitbucket Cloud, que tem o OAuth dele |
| D5 | Workspace | **Sai do app**: grafo de commits, linha do tempo local, fetch/avançar/apagar/trocar branch, terminais (terminal host/WinPTY), abrir VS Code e Windows Terminal | O servidor não enxerga o disco de quem usa |
| D6 | Harness | **Sai junto do Workspace**: a leitura dos `.md` do disco e a escrita do `PROGRESS-WAI-XXXX.md`. O agente do M8 usa só Jira, PRs e o que o dev escreve no app | Ler o disco exigiria um programa local em cada máquina |
| D7 | Instalação local | **Sai** (`scripts/*.ps1`, `.vbs`, atalhos, início automático). O `docker-compose` fica, só para o ambiente de desenvolvimento do próprio SprintAI | Na nuvem, o deploy é do servidor |
| D8 | Proteção da API | A guarda local (loopback, `X-SprintAI`, `Origin`) e a recusa de `API_HOST` fora do loopback dão lugar a **sessão por cookie** (`HttpOnly`, `Secure`, `SameSite=Lax`), **token CSRF** nas escritas, CORS só da origem do app e limite de requisições por usuário | É o que protege um app exposto na rede |
| D9 | Configurações | `app_setting` se divide em **`org_setting`** (board, squads, projetos Jira, repos do sync, mapa de etapas, regras do Concluir, aprovação mínima) e **`user_setting`** (tema, cores, atalhos, filtros "só os meus", repos e squads que o dev quer ver) | Hoje os padrões são os do Matheus (board 144, Growth, WAI, `weonrepo`) |
| D10 | Sincronização | **Uma vez por empresa**, num **worker** separado da API, com **webhooks** (Jira, Bitbucket, GitHub App) e uma varredura de segurança mais espaçada. "Só os meus" vira filtro na leitura, por dev | Um sync por dev a cada 5 min estoura os limites das APIs |
| D11 | Escrita | Transição, SP, merge, rascunho e reviewers vão com o **OAuth do próprio dev** (o autor no Jira e no Bitbucket é ele), mantendo proposta → confirmação → ação | A regra de hoje continua; só a credencial muda |
| D12 | Tempo real | Avisos pelo **`LISTEN/NOTIFY` do Postgres**, que todas as cópias da API escutam. Cada stream entrega **só os eventos que o usuário pode ver** | O barramento em memória não passa de um processo para outro, e o Postgres já existe (sem Redis) |
| D13 | Dados de clientes | Tratamento de LGPD **antes** de abrir para outros devs (seção própria abaixo) | Descrições e comentários de cards citam clientes |

## O que muda em cada parte

### Some do app
- `back/terminal/`, `back/terminal_host.py`, `routers/workspace.py`, `services/workspace/`
  (git local, grafo, descoberta de `C:\projects`, ações de branch), `security/paths.py`,
  `security/process_env.py` e as telas e stores do Workspace (`WorkspaceView`, `terminals`,
  `gitHeads`, `repoTimeline`, `workspace*`).
- Descoberta do harness e escrita do PROGRESS (`docs/harness/*`, `progress_repo`, discovery
  do disco).
- `security/credential_store.py` (Cofre do Windows) e os scripts de instalação local.
- Menu "WAIs por repositório": ele ficava no Workspace. Se fizer falta, volta lendo só o espelho
  (PR e branch remotos), sem git local.

### Fica, por usuário
Sprint (canvas), Home, Semana, selo e linha do tempo de PR, Concluir, lembretes, contextos,
busca, cores, atalhos e tema. Notas, contextos, `issue_seen`, preferências e feed "visto"
ganham `user_id`. O espelho (`jira_*`, `bb_*`, `activity_event`) é da empresa, um só.

### Muda por dentro
- **Usuário:** tabela `app_user` (Atlassian `account_id`, nome, e-mail, avatar, papel `dev` |
  `admin`, ativo/inativo) e `user_identity` (accountId do Bitbucket, login do GitHub).
  "Minhas" deixa de ser "o `account_id` da conexão" e passa a ser "as identidades do usuário
  logado".
- **Segredos:** os tokens OAuth (com refresh) ficam no banco, **criptografados** com uma chave
  que mora fora dele (arquivo de segredo do servidor montado no container, nunca no git nem no
  `.env` versionado). Erro e log nunca mostram token, a mesma regra de hoje.
- **Sync organizacional:** credenciais de serviço para ler (usuário de serviço do Jira, access
  token do workspace do Bitbucket, token de instalação do GitHub App). Os webhooks gravam um
  "sujou" em fila (tabela `sync_job`, `SELECT … FOR UPDATE SKIP LOCKED`), e o worker rebusca o
  recurso. Deduplicar por recurso mantém o comportamento idempotente. A varredura completa
  (hoje 30 min) fica como rede de segurança.
- **Agendador:** sai de dentro da API e vai para o worker.
- **Escopo:** o admin escolhe boards, squads, projetos e repos do sync da empresa. O dev escolhe
  o que quer ver dentro disso.

## LGPD e dados de clientes

Os cards do WAI e os PRs citam clientes da WeON (nomes, `[CLIENTE]`, às vezes dados de
atendimento nas descrições). Hoje isso fica na máquina do dev. Na nuvem, vira um tratamento de
dados da empresa e precisa disto **antes** de abrir para outros devs:

1. **Inventário e base legal.** Listar o que é guardado (tarefa, descrição, comentário, PR,
   comentário de PR, nome e e-mail de quem atua), para quê (acompanhar o trabalho do time), a
   base legal (legítimo interesse da WeON, a validar com o jurídico/DPO) e quem acessa (só os
   devs logados).
2. **Minimização.** Parar de guardar o payload inteiro (`jira_issue.raw`) e manter só os campos
   que as telas usam. O espelho de PR guarda só o markdown (já é assim). Nada de anexo, imagem
   ou campo de cliente que a tela não mostra.
3. **Acesso.** Só conta Atlassian da organização WeON (domínio verificado), conferida a cada
   login. Usuário desativado no Atlassian perde o acesso no próximo login ou na revalidação
   diária. Papel `admin` só para quem configura o sync.
4. **Isolamento do que é pessoal.** Notas, contextos e lembretes de um dev não aparecem para
   outro, com o filtro no repositório (`user_id` obrigatório) e um teste para cada consulta.
5. **Criptografia.** TLS em tudo (proxy com certificado), disco e backups do Postgres
   criptografados, tokens OAuth criptografados no banco (D4).
6. **Trilha de auditoria.** Tabela `audit_log` sem conteúdo, só os metadados: quem, quando, o
   quê, em qual recurso, resultado. Ela registra login, logout, conexão e desconexão de
   integração, toda escrita no Jira, no Bitbucket e no GitHub, mudança de configuração da
   empresa e exportação ou exclusão de dados. Só cresce, e o app não edita nem apaga.
7. **Retenção.** Sprints fechadas além de N (hoje 6) saem do espelho. O feed já é podado
   (`purge_before`). Backups têm prazo, e as regras são escritas e configuráveis pelo admin.
8. **Saída do dev.** Desativar o usuário apaga os tokens dele e, depois de um prazo, as notas,
   contextos e preferências. O dev pode exportar os próprios dados antes.
9. **Logs.** Nenhum log com descrição, comentário, saída de terminal (que deixa de existir) ou
   token. Erro de integração mostra o HTTP, nunca o corpo (regra de hoje).
10. **Agente (M8) e terceiros.** Mandar contexto para a API da Anthropic é uma transferência de
    dados. Ela só entra com aprovação do jurídico (DPA da Anthropic, retenção zero se
    disponível), com o mínimo de contexto, sem dado de cliente que não seja necessário e com
    registro na auditoria. Nada de analytics ou monitoramento de terceiros no front.
11. **Incidente.** Procedimento escrito: quem avisa, em quanto tempo e como revogar os tokens
    (OAuth e GitHub App) de uma vez.

## Fases

| Fase | Entrega | Pronto quando |
|---|---|---|
| F0 | Infra: VPS, domínio, proxy com TLS, Docker Compose (proxy, front estático, API, worker, Postgres+pgvector), backup criptografado, apps OAuth (Atlassian, Bitbucket) e GitHub App | `https://…/api/health` responde e o backup restaura |
| F1 | Usuário e sessão: `app_user`, `user_identity`, login Atlassian, cookie, CSRF, troca da guarda local | Dois devs logam e cada um vê só o que é dele |
| F2 | Credenciais OAuth por dev (Jira, Bitbucket, GitHub) criptografadas, com refresh. Sai o Cofre do Windows | Escrita no Jira e no Bitbucket sai com o OAuth do dev |
| F3 | Configurações divididas (`org_setting` / `user_setting`) e telas de admin vs dev | O escopo do sync é da empresa e o filtro é do dev |
| F4 | Worker, fila `sync_job`, webhooks dos três e sync organizacional; "só os meus" vira filtro de leitura | Mudança no Jira aparece em segundos sem polling por dev |
| F5 | Tempo real com `LISTEN/NOTIFY` e stream filtrado por usuário | Duas cópias da API e os avisos chegam aos dois devs certos |
| F6 | Remoção de Workspace, terminal, harness, PROGRESS e scripts locais (D5–D7) | Nenhum código lê o disco do dev ou cria processo |
| F7 | LGPD: minimização, auditoria, retenção, saída do dev, exportação, procedimento de incidente | Checklist da seção acima validado com o jurídico |
| F8 | Migração: notas, contextos, lembretes e preferências do banco local do Matheus para o usuário dele na nuvem | O Matheus usa só a nuvem |

Cada fase vira uma Tarefa no Jira quando formos implementar. F0, F1 e F7 são pré-requisitos
para abrir o app a outros devs.

## A confirmar na hora de começar

- Qual servidor da WeON recebe o app, onde ele fica (de preferência no Brasil) e quem cuida do
  sistema operacional e das atualizações.
- Domínio, por exemplo `sprintai.weon.com.br`.
- Quem administra os webhooks do Jira (exige admin do site `weon.atlassian.net`) e o usuário de
  serviço do sync.
- Revisão do jurídico/DPO na seção de LGPD, principalmente o item 10 (agente).
