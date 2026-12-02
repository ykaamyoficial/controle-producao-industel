# Fusao, Fase 0 — correcoes de seguranca (API 0.14.0)

Branch `fusao-producao`. Plano: `docs/fusao-producao/plano/fase-0-seguranca.md` no repositorio do Almox+. Tudo em desenvolvimento e no banco de teste; **nada foi publicado no SERVIDOR** (isso e a F0-T10) e nada recebeu push.

## Objetivo

Fechar na API da producao as falhas de sessao, troca de senha, sincronizacao de usuarios e anexo antes de expor a producao ao Almox+, sem exigir Desktop novo.

## Implementacao

- **Sessao (F0-T4, `bc96680`):** `ensure_session_active` em `auth/dependencies.py` e `session_family_active`/`revoke_session_families` em `auth/repository.py`. Token de acesso morre junto com a familia da sessao (401 `TOKEN_REVOKED`), inclusive no WebSocket, em `system/service.py::is_authenticated_bearer` e em `updates/router.py`. Logout revoga pelo `sid` e pelo refresh token.
- **Troca de senha (F0-T5, `4d59610`):** usuario marcado recebe 403 `PASSWORD_CHANGE_REQUIRED` fora de `/auth/*`, `/users/me` e `/users/me/change-password`.
- **Sincronizacao em lote (F0-T7, `08b5b0c`):** o lote nao aceita mais senha inicial; cada usuario novo recebe senha aleatoria que nao e devolvida nem registrada.
- **Anexo (F0-T8, `b79006a`):** enviar anexo exige uma das cinco permissoes de escrita.
- **Versao (F0-T9, `a5694a6`):** `API_VERSION = "0.14.0"`. `MINIMUM_DESKTOP_VERSION` continua `2.10.0`. Sem migration, sem mudanca em `SUPPORTED_FEATURES`.
- **Tela de troca no Desktop (F0-T6):** cancelada. O Desktop nao muda.

## Garantias

1. Token de acesso de sessao encerrada ou revogada nao e aceito.
2. Usuario ativo marcado para troca nao alcanca rota de negocio.
3. Nenhum usuario novo do lote nasce com senha conhecida ou compartilhada.
4. Perfil so de leitura nao envia anexo.
5. O Desktop 2.10.2 continua entrando e operando sem atualizacao.

## Validacao

PostgreSQL de teste (`controle_producao_fase0_test`, porta 55433), `APP_ENV=test`:

```
python -m pytest api/tests/test_api_foundation.py api/tests/test_auth_integration.py api/tests/test_legacy_sync_integration.py api/tests/test_proposal_attachment_permissions.py api/tests/test_deployment_pipeline_precheck.py api/tests/test_deployment_pipeline_validate_tag.py api/tests/test_deployment_pipeline_maintenance_integration.py -q -rs -p no:cacheprovider -o timeout=300
69 passed, 0 skipped
python scripts/check_migration_checksums.py   -> Checksums das migrations OK.
python scripts/check_migration_safety.py      -> Politica de risco das migrations OK.
python -m compileall -q api/app               -> sem erro
```

`test_f0_versions` falhou antes da mudanca (`'0.13.0' != '0.14.0'`) e passa depois. As suites completas (`tests` e `api/tests`) nao foram rodadas nesta tarefa.

## Ensaio com o Desktop 2.10.2

Codigo da tag `v2.10.2` (`d52d025`) em worktree temporaria, sem alteracao, Qt offscreen, contra a API desta branch (uvicorn local em `127.0.0.1:8799`, banco de teste recriado e sem propostas). O roteiro foi automatizado: os campos e botoes reais de login e do perfil foram acionados; "Alterar senha" foi chamado pelo callback da barra de titulo; dialogos modais, registro do Windows, processos filhos e agente de avisos foram interceptados; conexao a outro host era bloqueada (nenhuma tentativa). Duas rodadas: token de 1 minuto com 300 s de navegacao, e token de 15 minutos (padrao) com navegacao curta.

| Passo | Resultado |
| --- | --- |
| 1. Entrar e abrir o menu (15 telas, Chats, Configuracoes) | Compatibilidade `(True, None)`. Todas carregam; unico erro: 404 do avatar inexistente. |
| 2. Navegar 5 minutos (token de 1 minuto) | 167 requisicoes, 81 renovacoes 200, nenhum erro, sem voltar ao login. Chat em tempo real caiu e reconectou varias vezes e terminou conectado. |
| 3. Sair e entrar de novo | Funciona; menu sem erro. |
| 4. "Alterar senha" | "Dados do perfil atualizados com sucesso."; a sessao continua, menu sem erro. |
| 5. Administrador redefine a senha de usuario logado | A proxima acao falha (15 min: 401 `TOKEN_REVOKED` e depois refresh 401; 1 min: refresh 401). A sessao local e limpa. Depois de sair e entrar com a senha nova, tudo volta. **Diferenca do esperado:** as caixas de Controle Geral e Producao dizem "Nao foi possivel concluir a operacao agora. Tente novamente."; "Sua sessao expirou" aparece no log, nao nessas caixas. |
| 6. Usuario marcado para troca | A janela abre; as telas que consultam a API recebem 403 `PASSWORD_CHANGE_REQUIRED`, com erro generico ou "sem permissao". Em "Relatorios operacionais" sobe um `AppError` nao tratado e o programa segue aberto. "Alterar senha" funciona; na mesma sessao o menu inteiro volta sem erro, o chat conecta, e o novo login com a senha trocada funciona. |

## Nao comprovado

- Executavel instalado e janela visivel com clique de mouse (o ensaio foi offscreen, pelo codigo-fonte da tag).
- Telas com dados reais ou propostas cadastradas, envio de anexo pelo Desktop e avisos do Windows.
- Imagem Docker 0.14.0: o ensaio usou uvicorn local, e nao `docker compose ... up --build` como no plano.
- Comparacao lado a lado com a API 0.13.0.

## Pendencias

- Antes da F0-T10: zero usuarios ativos marcados para troca (inclui `admin` e a conta do teste de fumaca).
- `docs/deploy/RUNBOOK_DEPLOY_API.md` e `docs/deploy/CHECKLIST_ANTES_DE_RODAR.md` ainda dizem que `password_must_change` nao e imposto; atualizar na F0-T10.
- Pelo codigo de `auth/service.py::refresh`, o refresh de uma sessao revogada por redefinicao de senha registra `TOKEN_REUSE_DETECTED`; considerar isso ao ler a contagem da F0-T10.
