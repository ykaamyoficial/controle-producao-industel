# Fase 18 — Busca inteligente pelo número da proposta

Plano: `docs/plano-busca-inteligente-numero-proposta.md` (decisões D1 a D8). Branch `logistica-melhorias`. Desenvolvido e testado só na API de dev e no banco de teste (porta 55700); **nada foi aplicado na API oficial (8000) nem no SERVIDOR**. Nada foi enviado com push.

## Objetivo

`CP 5252`, `cp05252`, `CP-5252`, `5252` e `CP5252` são o mesmo número. Todo ponto que casa, busca ou cria proposta pelo número passa a usar uma chave canônica, com sugestão "Você quis dizer...?" quando nada é achado e guarda contra novas duplicatas. `SEM_PARAFUSOS` sai da aba Almoxarifado.

## O que mudou

- **API, chave (D1, D2):** `api/app/modules/proposals/number_key.py` (`canonical_proposal_key`, `match_key`, `suggest_similar_keys`). Migration `20261123_0048_proposal_number_key.py` (DATA_MIGRATION): coluna `proposals.proposal_number_key` (String 80) com backfill e índice **não único** `ix_proposals_proposal_number_key`; listener no model mantém a coluna em toda escrita de `proposal_number`.
- **API, casamento e busca (D3):** `api/app/modules/proposals/number_lookup.py` (`number_match_clause`, `number_search_clause`, `number_search_matches`, `resolve_candidates`, `ensure_number_not_duplicate`). Listas, itens, expedição, fiscal, inspeção e logística casam o texto digitado por substring no original **ou** pela chave (`CP5252` acha `CP 05252` e a parcial `CP 05252-1`; não acha `CP 52520`).
- **API, sugestões (D3, D6):** `GET /proposals/number-suggestions?q=` devolve até 5 números oficiais de chave parecida (distância ≤ 1 nos dígitos). Só considera proposta-mãe ativa **e não cancelada**. Aceito também com `inspection.view` ou `logistics.view`. A entrada do Almoxarifado devolve `suggestions` em cada `NAO_ENCONTRADA`.
- **API, entrada do Almoxarifado (D6, D7):** `enter_warehouse_by_numbers` dedupa pela chave, devolve o número digitado e o oficial, e tem os resultados `AMBIGUA` e `SEM_ALMOXARIFADO`. `SEM_PARAFUSOS` saiu de `WAREHOUSE_VISIBLE_STATUSES` (dado não muda).
- **API, duplicata antiga (correção desta rodada):** `enter_warehouse_by_numbers` e `inspection.proposal_lookup` usam `resolve_candidates`: descarta canceladas e inativas se sobrar ao menos uma viva; depois prefere o texto idêntico ao digitado (strip, sem caixa); só então `AMBIGUA` (Almoxarifado) ou 409 (inspeção).
- **API, guarda de duplicata (D5):** `ensure_number_not_duplicate` recusa (409 `PROPOSAL_NUMBER_DUPLICATE`) número novo cuja chave é de outra proposta **ativa e não cancelada** com texto diferente. Antes do SELECT toma `pg_advisory_xact_lock(hashtext(chave))`, preso até o fim da transação, o que serializa checagem e INSERT de criações simultâneas da mesma chave. Aplicado em `create_proposal` (único caminho de criação da API: criação manual e importação de PDF/Nomus pelo Desktop passam por ele) e no sync (proposta nova ou renomeada). Parcial/remanejamento só geram `{mãe}-{n}` livre pela chave (`number_in_use`); correção administrativa não renomeia número. O dry-run do sync (`_simulate`) aplica o mesmo guarda e também rejeita, dentro do lote, duas variantes da mesma chave.
- **API, Almox+ (aditivo):** `GET /api/v1/integrations/almox` devolve **um item por número pedido**. `numero_proposta_nomus` repete o número como foi pedido (contrato anterior); `numero_oficial` (novo, aditivo) é o número da proposta achada, ou `null` quando `DESCONHECIDA`. `numero_consultado` deixou de existir. Detalhes em `docs/architecture/ALMOX_INTEGRATION.md`.
- **Busca livre (formato do número):** `_NUMBER_SHAPE` em `number_lookup.py` decide o que "parece número inteiro". Regex final exata: `^[A-Za-z]*[\s._/\\-]*[0-9]+(?:\s*-\s*[Pp]?[0-9]+)?$`. Aceita `CP5252-P1`, `CP 5252 - 1`, `CP 5252 -1`, `CP5252- 1`, coerente com `canonical_proposal_key` (que remove espaços e preserva o sufixo). O espelho do Desktop (`app/services/proposal_number_key.py`) recebeu o mesmo regex em commit à parte.
- **Relatório de duplicatas (D4):** `scripts/relatorio_propostas_duplicadas.py`, somente leitura.
- **Desktop:** linha "Você quis dizer", filtros locais pela chave, `AMBIGUA` e `SEM_ALMOXARIFADO` na entrada do Almoxarifado (commits anteriores desta fase).

## Decisões D1 a D8 e desvios

| Decisão | Estado |
|---|---|
| D1 chave canônica | Como o plano. |
| D2 coluna e índice | Como o plano. Índice **não único**. |
| D3 buscas pela chave | Como o plano; endpoint próprio `number-suggestions` (desvio: o plano previa sugestão só na resposta da entrada). |
| D4 duplicatas existentes | Relatório somente leitura; **unique na chave NÃO criada**: a dev tem 2 grupos (CP5530 e CP5531), então a unique falharia. Nenhuma fusão automática. |
| D5 guarda de duplicata | **Desvio:** ignora propostas canceladas e inativas (o plano falava só em "ativa"; a cancelada guarda o histórico mas não ocupa o número). Com lock consultivo por chave (sem condição de corrida entre checagem e INSERT). |
| D6 entrada do Almoxarifado | Como o plano, mais a regra de desempate de duplicata antiga descrita acima. |
| D7 `SEM_PARAFUSOS` fora da aba | Como o plano. |
| D8 sem mudança de visual | Respeitado. |

Outros desvios e limites:

- **`match_key` para número sem dígito:** `canonical_proposal_key` devolve vazio sem dígito; `match_key` cai no texto sem espaços em minúsculas, para continuar achando números de teste ou dado antigo sem dígito (`number_match_clause` usa `regexp_replace` nesse caso: varredura, mas só ocorre com entrada sem dígito).
- **Limitação do casamento:** a chave remove `/` e `.` **no meio** do número e não entende `nº`/`n°` colado ao prefixo. `CP 5.252` vira `CP5252`; `Nº 5252` vira prefixo `N`.
- **Almox+ por número pedido:** duas chaves iguais no mesmo pedido viram um item só (vale o primeiro).
- Duplicata antiga no Almox+ continua `DESCONHECIDA` sem texto idêntico (não aplica o descarte de canceladas do Almoxarifado/Inspeção).

## Garantias

1. A mesma chave nunca escolhe uma proposta "a esmo": duplicata antiga sem desempate é `AMBIGUA` (Almoxarifado), 409 (inspeção) ou `DESCONHECIDA` (Almox+).
2. Cancelada e inativa nunca ocupam o número (D5) e nunca entram nas sugestões; só perdem para a viva no desempate.
3. Duas criações simultâneas da mesma chave com textos diferentes não passam as duas (lock consultivo por chave).
4. O dry-run do sync rejeita o mesmo que a rodada real rejeitaria; dry-run não grava.
5. Duplicata antiga reenviada pelo sync com o mesmo texto não quebra o lote.
6. `numero_proposta_nomus` do Almox+ continua sendo o número pedido; só se acrescenta `numero_oficial`.
7. Nenhum dado de proposta foi fundido, renomeado ou apagado.

## Riscos

- Migration 0048 faz backfill de todas as propostas (poucos milhares): rápido, mas é `DATA_MIGRATION`; conferir o tempo no deploy.
- `numero_consultado` do Almox+ sumiu: consumidor que o lia precisa passar a ler `numero_oficial`/`numero_proposta_nomus` (conferir com o Almox+ antes do deploy).
- Sem unique na chave, a proteção contra duplicata depende do lock consultivo e do guarda na aplicação; escrita direta no banco pode criar duplicata.
- Grupos de duplicatas da dev continuam abertos (abaixo); a produção precisa ser conferida (somente leitura) no deploy.
- Limitações `/`, `.` no meio e `nº` acima.

## Grupos de duplicatas na dev (só ids e números)

Relatório rodado na base de dev (`controle_producao_dev`), 2 grupos:

- Chave `CP5530`: id 193 (`CP 05530`) e id 212 (`CP05530`).
- Chave `CP5531`: id 195 (`CP 05531`) e id 213 (`CP05531`).

## Ambiente

- A porta 55432 está excluída pelo Windows (`WinError 10013` ao dar bind em `127.0.0.1:55432`). Três testes que sobem Postgres em Docker só passam com a porta ajustada; com a porta padrão falham por ambiente, não por código.
- Postgres de dev/teste em `127.0.0.1:55700` (`docker-compose.dev.yml`). Integração com `APP_ENV=test` e `POSTGRES_TEST_DATABASE_URL` apontando para `controle_producao_test`.

## Plano de rollback

- A imagem da API **0.12.0** (anterior à migration 0048) deve ser preservada antes do deploy.
- A imagem antiga **recusa** banco na revisão 0048. Para voltar: com a imagem **NOVA** ainda ativa, rodar `alembic downgrade 20261109_0047` (remove índice e coluna `proposal_number_key`), e só então subir a imagem antiga.
- Alternativa: restaurar o dump de banco tirado imediatamente antes da migration (perde o que foi gravado depois).

## Validação

Comandos (um arquivo por vez, `APP_ENV=test`, banco de teste na porta 55700, `--timeout=240`):

```
python -m pytest api/tests/<arquivo>.py -q -p no:cacheprovider --timeout=240
```

Resultado real (todos com `passed`, 0 falhas, 0 skips; tempo entre parênteses):

| Arquivo | Resultado |
|---|---|
| `test_proposal_number_lookup_integration.py` | 20 passed (1m52) |
| `test_proposal_number_search_integration.py` | 15 passed (1m26) |
| `test_proposal_number_key.py` | 12 passed |
| `test_proposal_number_key_integration.py` | 2 passed |
| `test_warehouse_enter.py` | 9 passed (1m10) |
| `test_almox_integration.py` (único arquivo de Almox+) | 30 passed |
| `test_inspection.py` | 22 passed (2m00) |
| `test_inspection_entry.py` | 19 passed (1m46) |
| `test_sync_integration.py` | 18 passed (2m01) |
| `test_sync_service.py` | 11 passed |
| `test_legacy_sync_integration.py` | 7 passed (39 s) |
| `test_proposals_integration.py` | 84 passed (9m04) |

Suíte completa `api/tests` e suíte do Desktop **não** foram rodadas nesta etapa de fechamento.

## Deploy/VERIFY em produção

Deploy da API 0.13.0 em 2026-12-01, autorizado, imagem `local/controle-producao-api:0.13.0` (commit `1302c3d`).

- Antes: `check_migration_checksums.py` e `check_migration_safety.py` OK; `test_release_compose_policy.py` 23 passed. A suíte completa e a do Desktop foram puladas por decisão do dono do projeto.
- Ensaio local com dump de produção: 0047 para 0048, 418 propostas, 0 chaves vazias, 2 grupos duplicados (CP5530: ids 193 e 212; CP5531: ids 195 e 213).
- Produção: API parada de 11:57:13 a 11:57:40; revisão `20261123_0048`; 418 propostas, 0 chaves vazias; smoke interno PASS; smoke público (`--skip-auth`) OK; 0 Traceback e 0 ERROR no log logo após a subida.
- Almox+: integração sem variáveis no `.env` de produção; o código do Almox+ lê só `numero_proposta_nomus`.
- Dump de rollback: `pre_0.13.0_final_20261201_1157.dump` (SERVIDOR e `backups-producao` neste PC). Imagem 0.12.0 mantida no SERVIDOR.
- Não feito: smoke autenticado, teste de tela no Desktop, publicação de Desktop novo (produção segue autorizando o 2.10.2).
