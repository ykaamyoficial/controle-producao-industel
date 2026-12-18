# Desktop 2.10.3 (junto da F0, API 0.14.0) - relatorio

Data: 2026-12-17. Branch `publicacao-f0`, worktree `wt-f0-p`. Nada foi enviado ao SERVIDOR; nada foi publicado.

## O que mudou

- `APP_VERSION` 2.10.2 -> 2.10.3 em `app/version.py`; `MyAppVersion` e `OutputBaseFilename` nos dois `.iss` (`installer/ControleProducao.iss`, `installer/ControleProducaoTeste.iss`); default de `-NewVersion` em `scripts/validar_activate_sem_admin.ps1`.
- Correcoes ja trazidas por cherry-pick: `ffcbdd6` (editar proposta com itens travados apagava os itens), `140d9f5` (peso total do Nomus era gravado como peso unitario), `95cc427` (quantidade zero ou fracionada era inventada/cortada na importacao).
- Teste novo: `tests/test_importacao_peso_quantidade.py` (6 testes: peso por peca Nomus x PDF, quantidade fracionada, texto da quantidade na tabela).
- `MINIMUM_API_VERSION` do Desktop continua 0.12.0; `API_CONTRACT_VERSION` v1. Updater, Launcher e specs nao mudaram desde `v2.10.2` (sem diff em `app/updater`, `app/launcher`, `installer`, `*.spec`).

## Compatibilidade (VERSIONING.md)

- Desktop 2.10.3 x API 0.14.0: contrato `v1` igual; `MINIMUM_API_VERSION` 0.12.0 <= 0.14.0; `MINIMUM_DESKTOP_VERSION` da API 0.14.0 e 2.10.0 <= 2.10.3. Compativel.
- `RECOMMENDED_DESKTOP_VERSION` da API segue 2.10.0 (nao alterado; subir para 2.10.3 e decisao posterior, opcional, e muda politica persistida).
- Manifest gerado com `--minimum-server-version 0.12.0`, `--api-contract-version v1`.

## Notas da versao (texto do manifest)

Corrige: editar uma proposta com itens travados nao apaga mais os itens. Importacao do Nomus: o peso total do item nao e mais gravado como peso unitario. Importacao: quantidade zero ou fracionada nao e mais inventada nem cortada.

## Testes

PostgreSQL descartavel `postgres:16-alpine`, porta 55491, banco `cp_test_2103`, container `cp_f0p_pg_2103` (removido no fim). Python 3.14 (PATH) para as suites; PyInstaller com Python 3.11 (o do runbook).

Desktop (`python -m pytest tests`, sem `tests/test_logistics_reports.py`):
- 2574 passed, 21 skipped, 5 failed.
- 5 falhas = todas conhecidas na base: `test_nomus_batch_import_dialog` (4) e benchmark Nomus `test_nomus_phase6_performance` (1). Nenhuma falha nova.
- `tests/test_logistics_reports.py` TRAVA sem fim no Python 3.14 (QImage/QTextDocument dentro do PDF, o timeout de 25 s so imprime a pilha e o processo continua). No Python 3.11 passa: 39 passed, 1 skipped (68 s). Problema de ambiente, nao da 2.10.3.
- Testes das 3 correcoes + novos: `test_importacao_peso_quantidade`, `test_editar_proposta_sem_itens`, `test_nomus_form_transfer`: 26 passed.

API (`api/tests`, `-o timeout=120`):
- 427 passed + 1 skipped (ate `test_deployment_pipeline_*` e `test_deployment_rollback_service`), 0 falhas.
- 152 passed + 1 skipped de `test_deployment_schema_compatibility` ate `test_inspection_entry`, 0 falhas.
- Alvo (155 passed, 0 falhas): `test_proposal_desktop_save`, `test_system_compatibility`, `test_updates_service/router/policy/manifest_schema`, `test_sync_release_to_server_cli`, `test_release_compose_policy`, `test_release_workflows_policy`.
- NAO executados por inteiro (tempo: cada teste com banco leva de 10 s a 1 min; a API toda passa de 2 h aqui): restante alfabetico depois de `test_inspection_entry` (inclui `test_proposals_integration`, `test_logistics`, `test_stage_*`, `test_warehouse_*`), `test_chat_integration.py` (cada teste de websocket leva cerca de 1 min), `test_docker_release_integration.py` e `test_deployment_rollback_integration.py` (docker real; o ultimo estourou o timeout e matou a execucao, conhecido). A API nao foi alterada nesta tarefa (so a versao do Desktop e um teste do Desktop).
- Comando oficial junto (`tests api/tests` numa invocacao) funciona no Python 3.14; no 3.11 nao (falta alembic/jwt e ha um pacote `tests` em site-packages).

Nao feito: `scripts/validar_activate_sem_admin.ps1` (Updater/Launcher nao mudaram desde a 2.10.2, que o validou; nao ha app de mentira pronto); instalacao em maquina limpa; atualizacao real 2.10.2 -> 2.10.3 pelo botao.

## Arquivos gerados

Pasta: `C:\temp\controle-producao-release-2.10.3` (copia de `release\` do worktree, ignorado pelo git; build com Python 3.11 `%LOCALAPPDATA%\Programs\Python\Python311`, `--clean`, specs Updater, ControleProducao, Launcher; ISCC 7).

| Arquivo | SHA-256 | Tamanho |
|---|---|---|
| `ControleProducaoSetup-2.10.3.exe` | `35db9d27c8dc37427278c2a74c26ea0ba4a0eb7b25998a5105da2ce06fbcc678` | 121,4 MB |
| `ControleProducao-2.10.3-update.zip` | `9397fafb12b17f507f04189b4abac20aa0df2673ebacec8bc531a1a38eeb2521` (bate com `manifest.json`, 162.361.961 bytes) | 154,8 MB |
| `manifest.json` | `4536c52e872dc6a2862468bd230f0dac6eda9bf8a5b906be64a1b352250df468` | 731 B |
| `ControleProducaoSetup-2.10.3.sha256` | `5f78019283f2f31a4e5428403c3e8d56ad66e002236be405f263b3bd37a44a7a` | 100 B |
| `latest.json` | `a8def367bb5d73db8706ff9c7f96799349c8781e2aae736ee3175755b3cfa1e0` | 599 B |

Assinatura: o processo oficial nao usa chave privada; manifest e pacote sao so SHA-256 (runbook, secao 8: "nao sao assinados"). Instalador sem assinatura de codigo (SmartScreen pode avisar). Nenhum segredo foi tocado.

## Passo a passo para publicar no SERVIDOR (so com autorizacao, [AUT])

Base: `docs/deploy/RUNBOOK_DEPLOY_DESKTOP.md` secoes 5 a 7 e `RUNBOOK_DEPLOY_API.md`.

Ordem: **API 0.14.0 primeiro, depois a release do Desktop 2.10.3.** Motivo: a F0 muda o login (sessao revogada responde 503 para o Desktop 2.10.2+) e o Desktop novo exige API >= 0.12.0; o feed de atualizacao fica na API, entao a API precisa estar no ar e saudavel antes de oferecer a 2.10.3. Como o Desktop 2.10.x aceita API 0.12 a 0.14, a ordem inversa tambem funcionaria, mas nao e a recomendada.

1. Backup do banco e conferencia previa (runbook da API). Subir a API 0.14.0 (migrations incluidas na imagem) e confirmar `GET /api/v1/system/compatibility`: `server_version` 0.14.0, revisao `20261123_0048`.
2. Arquivar a release atual (2.10.2: `manifest.json`, `.exe`, `-update.zip`) como base de rollback, como na secao 2 do runbook.
3. Conferir os hashes da pasta `C:\temp\controle-producao-release-2.10.3` (tabela acima) antes de copiar.
4. Copiar `manifest.json`, `ControleProducao-2.10.3-update.zip` e `scripts\sync_release_to_server.py` para o SERVIDOR (`scp`, pasta `C:/ControleProducao/release_2.10.3/`), conferir `Get-FileHash` la.
5. No SERVIDOR: `docker cp` dos tres arquivos para `controle_producao_api:/tmp/` e
   `docker exec -e PYTHONPATH=/app controle_producao_api python /tmp/sync_release_to_server.py --manifest /tmp/manifest.json --package /tmp/ControleProducao-2.10.3-update.zip --source manual`
   (sem `--authorize` para ficar em `READY`; com `--authorize` publica direto para todos). Esperado: `OK: release 2.10.3 sincronizada`. Limpar `/tmp` do container.
6. Decidir piloto ou direto (secao 5 do runbook). Como a 2.10.2 e a 2.10.3 ja satisfazem o minimo da API (2.10.0), nao ha frota travada: o piloto e seguro (1 a 3 PCs: `POST /api/v1/channels/installations/{id}/assign`, `.../pilot/2.10.3/authorize`, validar, `approve`, `promote`).
7. Politica: `PUT /api/v1/updates/policy` com `{"enforcement": "NONE", "authorized_release_version": "2.10.3", "grace_until": null, "message": ""}` e conferir `authorized_update_version` = 2.10.3 em `/system/compatibility?desktop_version=2.10.2`.
8. Verificar: `GET /api/v1/updates/desktop` com `version` 2.10.3; baixar o `package_url` e recalcular SHA-256 == manifest; um PC em 2.10.2 enxerga "Atualizar agora", atualiza (UAC no `--stage`) e confirma o handshake; abrir uma proposta, editar com itens travados e importar um Nomus com peso e quantidade fracionada.
9. PCs novos: `ControleProducaoSetup-2.10.3.exe` (local de distribuicao ainda indefinido). PCs em 2.8.x ou menos: reinstalar pelo Setup.
10. Rollback: `POST /api/v1/updates/desktop/2.10.3/revoke` so para de oferecer; quem atualizou nao volta (Updater recusa downgrade): corrigir para frente com 2.10.4. Rollback da API: `RUNBOOK_DEPLOY_API.md`.
11. Opcional depois de estavel: tag `v2.10.3` e subir `RECOMMENDED_DESKTOP_VERSION` (ambos [AUT]).
