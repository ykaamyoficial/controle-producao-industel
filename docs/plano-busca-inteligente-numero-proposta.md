# Plano: busca inteligente pelo número da proposta + Almoxarifado sem "Sem almoxarifado"

Data: 2026-11-23. Branch: `logistica-melhorias`. Autorização do Henrique: executar até o fim (implementar, auditar, commitar, push, deploy no SERVIDOR).

## 1. Problema

1. `CP 5252` e `CP5252` (ou `cp 05252`) não são reconhecidos como a mesma proposta. Hoje, na entrada do Almoxarifado, só vale o texto idêntico ao `proposal_number` (comparação `lower(proposal_number) IN (...)`).
2. Já existiu proposta duplicada no banco: `CP 05252` e `CP05252` viram duas propostas, porque a unique `uq_proposals_proposal_number` é sobre o texto exato.
3. A busca de todo o sistema é por substring literal (`ilike` / `strpos`), então espaço, zero à esquerda, hífen ou erro de digitação quebram o resultado.
4. Na aba Almoxarifado ainda aparecem as propostas marcadas `SEM_PARAFUSOS` ("Sem almoxarifado"). Devem sair da aba.

## 2. Estado atual do código (levantado)

- Comparações exatas de número: `proposals/service.py` `enter_warehouse_by_numbers` (~l.663), `almox_integration/repository.py::_por_numeros` (l.57), `inspection/service.py::proposal_lookup` (l.281, único que já ignora espaço/caixa, mas não zero à esquerda), `remanagement_rows.py` (l.360) e `service.py` (l.5651) para número de parcial `{mãe}-{n}`.
- Buscas por substring: `proposals/service.py` l.435, 460, 599, 4465, `_proposal_search_clause` (l.1066, usado em itens do almoxarifado, expedição, fiscal), `logistics/service.py` l.215/232, `inspection/service.py` l.392/404, `nomus_proposal_locator.py` (desktop).
- Constraint: `uq_proposals_proposal_number` (exata) + índice `ix_proposals_proposal_number`.
- Criação/importação de proposta: `proposal_import/`, `nomus_integration/`, `sync/`, criação manual em `proposals/service.py`. Cada um precisa respeitar a chave canônica.
- Aba Almoxarifado: `_warehouse_visible_clause` e `WAREHOUSE_VISIBLE_STATUSES = ("EM_SEPARACAO","SEPARADO","ALMOXARIFADO_ENTREGUE_PARCIAL","SEM_PARAFUSOS")` em `proposals/service.py` l.217. Teste que usa a constante: `api/tests/test_list_query_optimizations.py:249`.

## 3. Decisões de projeto

**D1. Chave canônica do número** (função pura única, na API; espelho no Desktop sem regra duplicada divergente).
`canonical_proposal_key(text)`: maiúsculas; remove espaços, `.`, `_`, `/`, `\`, e hífen entre o prefixo e os dígitos; `CP` + dígitos com zeros à esquerda removidos; sufixo de parcial `-n` preservado (`CP 05252-1` → `CP5252-1`).
- `CP 5252`, `cp5252`, `CP05252`, `CP-5252`, ` cp 05252 ` → `CP5252`.
- Só dígitos (`5252`, `05252`) → assume prefixo `CP` (o padrão do Henrique é CP).
- Prefixo diferente de CP (ex.: outro prefixo existente nos dados) é mantido como veio, sem inventar `CP`.
- Entrada vazia ou sem dígito → chave vazia (não casa nada).
- Antes de implementar, o time lista os prefixos reais existentes na dev para validar a regra.

**D2. Coluna `proposal_number_key`** (migration ADDITIVE/DATA_MIGRATION) na tabela `proposals`, `String(80)`, com backfill pela mesma função e índice **não único** `ix_proposals_proposal_number_key`. Mantida em toda criação/edição de `proposal_number` (listener/helper no model ou no ponto único de escrita). Unique só depois de zerar colisões (D4).

**D3. Todas as buscas por número usam a chave.**
- Casamento exato (entrada do Almoxarifado, Almox+, lookup da Inspeção, Logística, chaves de parcial): compara `proposal_number_key` com a chave canônica da entrada.
- Busca livre (listas, itens, expedição, fiscal, inspeção, logística, desktop): o texto digitado casa por substring no haystack original **ou** pela chave canônica (`CP5252` achando `CP 05252`). Texto não numérico (cliente, projeto, lote, item) continua como hoje.
- Busca tolerante a erro: se não achar nada, sugere "Você quis dizer…?" com até 5 números de chave parecida (distância de edição ≤ 1 nos dígitos, ou dígitos trocados/faltando). Sugestão nunca entra sozinha: o usuário confirma. Implementação em Python sobre as chaves ativas (poucos milhares) ou `pg_trgm`/`levenshtein` se já estiver habilitado; decisão do time, sem nova extensão obrigatória.

**D4. Duplicatas existentes.**
- Script somente leitura `scripts/relatorio_propostas_duplicadas.py`: agrupa por chave e lista os grupos (id, número, cliente, status, itens, movimentos).
- **Nenhuma fusão automática** de propostas (risco de perder histórico/estoque). O relatório vai para o Henrique; se existir grupo, fica registrado como pendência.
- Para a migration não quebrar: o índice da chave é não único. Se na produção não houver colisão, o time pode propor a unique como migration seguinte (não nesta entrega, a menos que a conferência na produção mostre zero colisões e o runbook permita).

**D5. Impedir novas duplicatas.** Em todo ponto que cria ou renomeia proposta (importação de PDF, Nomus, sync, criação manual, remanejamento/parcial, correção administrativa), checar a chave antes de gravar. Se existir outra proposta ativa com a mesma chave e número diferente no texto: erro 409 claro (`PROPOSAL_NUMBER_DUPLICATE`) citando a proposta existente. Se o texto for idêntico, segue o fluxo atual (atualiza). Registrar o código de erro no catálogo de erros da API.

**D6. Entrada do Almoxarifado.** `WarehouseEnterRequest` continua aceitando texto livre; o dedupe de repetidos passa a ser pela chave (`CP 5252` e `cp05252` digitados juntos viram um só). Cada resultado devolve o número que o usuário digitou, o número oficial da proposta e, quando for `NAO_ENCONTRADA`, a lista `suggestions`. Se a chave casar com mais de uma proposta ativa (duplicata antiga), resultado novo `AMBIGUA` listando os números; nada entra. Desktop mostra a sugestão com botão para entrar com o número sugerido.

**D7. Sair da aba Almoxarifado quem está em `SEM_PARAFUSOS`.** Remover `SEM_PARAFUSOS` de `WAREHOUSE_VISIBLE_STATUSES`; ajustar texto de doc/ajuda, o filtro de status do Desktop (tirar a opção), o teste em `test_list_query_optimizations.py` e `_warehouse_support.py`. Os dados não mudam (status continua gravado; relatórios e Action Center continuam enxergando). Se alguém digitar o número de uma proposta `SEM_PARAFUSOS` na entrada: hoje cai em `JA_NA_ABA`; passa a ter resultado `SEM_ALMOXARIFADO` com mensagem "Marcada como sem almoxarifado" (não reabre sozinha; reabrir é pelo Action Center/histórico).

**D8. Sem mudança de visual** além da mensagem de sugestão (manter identidade atual, padrão `qt-industrial-ui`).

## 4. Ordem de execução e papéis (equipe via `maestro`)

1. **Reconhecimento (investigador, read-only)**: listar prefixos reais, formatos reais de `proposal_number` na dev, todos os pontos de criação/renome e de busca por número no `api/` e `app/`.
2. **Backend núcleo (implementador)**: módulo `api/app/modules/proposals/number_key.py` (função pura + sugestões), migration + `migration_risk_registry.json`, backfill, manutenção da coluna, testes unitários da função (tabela de casos de D1, incluindo zeros, hífen, parcial, vazio, só dígitos, prefixo estranho).
3. **Backend integração (implementador)**: D3 casamento exato nos 5 pontos; D5 guarda de duplicata; D6 entrada do Almoxarifado; D7 visibilidade; Almox+ por chave; testes de API (entrar com `CP 5252`/`cp05252`/`CP5252` e achar a mesma; ambígua; sugestão; SEM_PARAFUSOS fora da lista e do contador; duplicata nova bloqueada).
4. **Busca livre e tolerante (implementador)**: `_proposal_search_clause` e demais buscas (D3), sugestão "Você quis dizer".
5. **Desktop (implementador)**: busca e caixa de entrada do Almoxarifado usando a nova resposta (sugestões, AMBIGUA, SEM_ALMOXARIFADO); remover filtro `SEM_PARAFUSOS` da aba; `nomus_proposal_locator.py` alinhado; testes Qt com `QMessageBox` mockado no módulo certo.
6. **Relatório de duplicatas (implementador)**: script D4; rodar na dev e (somente leitura) conferir a produção no momento do deploy.
7. **Auditoria (revisores independentes, modelo forte)**: (a) correção/SQL/performance (índice usado, sem varredura nova em lista grande), (b) cobertura de pontos de busca esquecidos (grep final por `proposal_number` com `ilike`/`==`/`lower`), (c) migration segura (`scripts/check_migration_safety.py`), (d) suíte completa `python -m pytest tests api/tests -q` (com timeout; falha de teste não é mascarada com pipe).
8. **Doc de fechamento**: `docs/architecture/FASE18_BUSCA_NUMERO_PROPOSTA.md` (skill `fase-report`).
9. **Commits por subsistema**, em português, locais, ao fim de cada pedaço; arquivos `.claude/agents/*` modificados antes desta tarefa **não** entram nos commits desta entrega. Depois da auditoria verde: push da branch.
10. **Deploy no SERVIDOR** (autorizado), seguindo `docs/deploy/RUNBOOK_DEPLOY_API.md`, `CHECKLIST_ANTES_DE_RODAR.md` e `docs/architecture/CI_CD_PIPELINE.md`: PRECHECK → backup do banco antes da migration → imagem com tag == `API_VERSION` (bump de versão conforme `VERSIONING.md`) → DEPLOY → VERIFY (saúde, login, contagem de propostas igual, `alembic_version` novo, backfill sem chaves vazias, entrada `CP 5252` em proposta de teste só leitura) → plano de ROLLBACK escrito antes. Desktop novo só publica pelo runbook do Desktop se o time confirmar que o Desktop mudou e o fluxo estiver verde.

## 5. Critérios de aceite

- `CP 5252`, `cp5252`, `CP05252`, `5252` entram a mesma proposta no Almoxarifado, uma única vez.
- Dois números com a mesma chave digitados juntos viram um resultado.
- Busca por qualquer variante acha a proposta em todas as listas; erro de um dígito mostra sugestão.
- Proposta nova com chave já existente é recusada com mensagem clara.
- `SEM_PARAFUSOS` não aparece na aba Almoxarifado (lista, itens e contador).
- Migration passa em `check_migration_safety.py`; backfill sem chave vazia; índice usado nas consultas exatas.
- Suíte oficial verde (ou falhas pré-existentes isoladas e documentadas), auditoria sem item crítico aberto.
- Produção: contagem de propostas idêntica antes/depois, API saudável, rollback pronto.

## 6. Riscos

- Duplicatas antigas: ficam como estão; só relatório (D4).
- Prefixo diferente de CP em dados antigos: validar no passo 1 antes de fixar D1.
- Migration em produção: backup e janela curta; coluna nova é aditiva e reversível.
- `SEM_PARAFUSOS` fora da aba pode esconder proposta que alguém ainda procure ali: ela continua nas demais telas/relatórios.
