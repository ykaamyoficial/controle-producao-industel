# Integração com o Almox+ (estoque)

O Almox+ é o sistema de controle de estoque industrial. Ele precisa saber **quais propostas estão
liberadas para a produção** para somar, por material, a demanda de matéria-prima. A produção é
a fonte dessa informação; esta integração só **informa** (nunca recebe ordens do Almox+).

Duas vias, as duas assinadas com o mesmo segredo:

1. **Webhook (produção → Almox+)**: a cada mudança de estado de uma proposta.
2. **Conciliação (Almox+ → produção)**: o Almox+ consulta o estado quando quiser (rotina horária e
   ao abrir a tela). Corrige qualquer webhook que se perdeu — por isso o webhook não precisa de fila.

Desligada por padrão: sem `ALMOX_INTEGRATION_SECRET` a conciliação responde 503; sem
`ALMOX_WEBHOOK_URL` nenhum webhook é enviado.

## Estados

| Estado | Quando | Efeito no Almox+ |
|---|---|---|
| `LIBERADA` | a proposta saiu de `AGUARDANDO_LIBERACAO` e a produção ainda não terminou | soma na demanda |
| `CONCLUIDA` | `production_status = FINALIZADO` ou `is_completed` | sai da demanda |
| `RETIRADA` | proposta cancelada (`is_cancelled` ou `CANCELADA`) | sai da demanda |
| *(nenhum)* | aguardando liberação, ou proposta **parcial** | não conta |

Propostas parciais (`is_partial`) ficam de fora: o pai já está na demanda. A regra única está em
`api/app/modules/almox_integration/state.py`. "Concluída" é o **fim da produção**, não a entrega:
é nesse ponto que o material deixa de ser demanda.

## Webhook

`POST ${ALMOX_WEBHOOK_URL}` (hoje: `/api/v1/integracoes/producao/webhook` do Almox+).

```json
{
  "event_id": "9f0c...",
  "tipo": "LIBERADA",
  "numero_proposta_nomus": "CP 05637",
  "ocorrido_em": "2026-10-16T12:00:00+00:00"
}
```

- `tipo`: `LIBERADA`, `RETIRADA` ou `CONCLUIDA`.
- `event_id`: único por evento e **o mesmo em todas as tentativas** de envio; o Almox+ ignora repetição.
- `ocorrido_em`: horário (UTC) em que a transição foi detectada; o Almox+ usa a ordem por esse
  horário, não a de chegada.
- Cabeçalhos: `X-Timestamp` (segundos Unix) e `X-Signature` (`sha256=<hex>`).
- Até 3 tentativas (1 s, 2 s de espera). Falha final só vai para o log: o Almox+ se corrige na conciliação.
- Só é enviado o que **mudou de estado** na transação (edição sem mudança e rollback não enviam).

## Conciliação

`GET /api/v1/integrations/almox/proposals` com **um** dos filtros:

- `estado=LIBERADA|RETIRADA|CONCLUIDA`: propostas nesse estado (até 5.000, mais recentes primeiro);
- `numero=CP 05637` (repetível, até 200): estado de cada número — `DESCONHECIDA` se a produção não
  tem a proposta, `NAO_LIBERADA` se ainda não foi liberada.

```json
{"gerado_em": "...", "items": [{"numero_proposta_nomus": "CP 05637", "numero_oficial": "CP 05637", "estado": "LIBERADA", "atualizado_em": "..."}]}
```

O número casa pela chave canônica (`CP 5637`, `cp05637` e `5637` são a mesma proposta) e a resposta traz **um
item por número pedido**: `numero_proposta_nomus` repete o número como foi pedido (contrato anterior) e
`numero_oficial` (campo aditivo) é o número gravado na proposta achada, ou `null` quando `DESCONHECIDA`. Só o
mesmo texto pedido de novo (sem caixa nem espaços nas pontas) vira um item só; `CP 5530` e `CP05530` são dois itens. Se a chave casa com mais de uma proposta (duplicata antiga),
vale a viva sobre a cancelada e, ainda empatadas, a de texto idêntico ao pedido; sem uma só vencedora, `DESCONHECIDA`. Na consulta por `estado`, `numero_oficial` é igual a
`numero_proposta_nomus`.

Sem permissão de usuário: quem chama é o outro sistema, autenticado pela assinatura. O caminho
`/api/v1/integrations/almox` é isento da checagem de versão do cliente Desktop.

## Assinatura

`X-Signature = "sha256=" + HMAC_SHA256(segredo, X-Timestamp + "." + corpo)`.

- Webhook: `corpo` = bytes exatos do JSON enviado.
- Conciliação: `corpo` = **query string crua** (para a assinatura valer só para aquele filtro).
- Mensagem fora de ±300 s do relógio do receptor é recusada, mesmo com assinatura válida.
- Comparação em tempo constante. Segredo só no `.env` (`ALMOX_INTEGRATION_SECRET`), mínimo
  recomendado de 32 caracteres; o **mesmo valor** nos dois sistemas.

## Como funciona o gancho

`tracker.py` escuta `after_flush`/`after_commit`/`after_rollback` da `Session`. No flush compara o
estado da proposta antes e depois (pelo histórico do ORM); no commit envia, em segundo plano, só as
transições líquidas. Nenhum arquivo de `proposals/` foi alterado e **não há migration**.

## Desfazer a liberação

Desfazer a última ação de uma proposta (`POST /proposals/{id}/undo`) pode voltar a proposta de `LIBERADA` para
`AGUARDANDO_LIBERACAO`. Isso **não envia webhook**: o gancho só envia transição *para* `LIBERADA`, `RETIRADA` ou
`CONCLUIDA`, e voltar para "sem estado" nunca gera evento. Então o Almox+ continua somando a proposta na demanda
até a próxima conciliação horária (ou ao abrir a tela). O diálogo de desfazer avisa isso em `side_effects`
(`ALMOX_NOT_NOTIFIED`: "O Almox+ nao e avisado; a conciliacao horaria acerta."). Desfazer o início, a pausa ou a
retomada da produção não muda o estado do Almox+ (continua `LIBERADA`). Nenhum arquivo de `almox_integration/`
foi alterado por esse recurso.

## Limites conhecidos

- Sem fila persistente: um webhook perdido (processo reiniciado entre o commit e o envio) só é
  corrigido pela conciliação do Almox+.
- O horário `ocorrido_em` é o da detecção, não o do evento de negócio original.
- O Almox+ identifica a proposta pelo número Nomus; propostas com numeração diferente da do Nomus
  aparecem lá como "sem proposta importada".

## Ativação

```
ALMOX_INTEGRATION_SECRET=<mesmo segredo do Almox+>
ALMOX_WEBHOOK_URL=https://almox.ykora.com.br/api/v1/integracoes/producao/webhook
```

Reiniciar a API (a imagem Docker precisa conter este código). Testes: `api/tests/test_almox_integration.py`.

## Login central (rotas de serviço)

O Almox+ manda nos usuários e senhas. A produção continua com o próprio `/login` e as próprias sessões; só a
conferência da senha vai para o Almox+. Desligado por padrão (`ALMOX_LOGIN_ENABLED=false`); sem queda para a
senha local com a flag ligada, e a volta atrás é desligar a flag. Com a flag ligada, a API não sobe sem `ALMOX_INTERNAL_BASE_URL`
(`http` ou `https`) e `ALMOX_SERVICE_SECRET`. Fechamento: `FASE_LOGIN_CENTRAL.md`.

| Rota | Quem chama | Para quê |
|---|---|---|
| `POST /api/v1/integracoes/producao/credenciais` (no Almox+) | produção | a senha confere? `{producao_user_id, password}`; resposta `{resultado, bloqueado_ate}` com `OK`, `INVALIDA`, `BLOQUEADA`, `INATIVO` ou `SEM_VINCULO` |
| `POST /api/v1/integrations/almox/token` | Almox+ | token curto (300 s) para agir como um usuário da produção |
| `POST /api/v1/integrations/almox/users/{id}/revoke-sessions` | Almox+ | encerra as sessões; `motivo`: `usuario_desativado`, `senha_alterada` ou `vinculo_removido` |

Assinatura das três: `X-Timestamp` e `X-Signature = "sha256=" + HMAC_SHA256(segredo, X-Timestamp + "." +
"POST " + caminho + "\n" + corpo)`, com a janela de ±300 s. Pedido com cabeçalho de proxy (`X-Forwarded-*`,
`CF-*`) responde 404 antes de conferir a assinatura: as rotas só valem na rede interna
(`industel_integracao`, `docker-compose.integracao.yml` nos dois repositórios; aliases `almox-backend` e
`producao-api`).

Revogação: o Almox+ grava o pedido na mesma transação da mudança e repete até confirmar (espera crescente, no
máximo 5 minutos).

### Variáveis

| Produção | Almox+ |
|---|---|
| `ALMOX_INTERNAL_BASE_URL=http://almox-backend:8000` | `PRODUCAO_INTERNAL_BASE_URL=http://producao-api:8000` |
| `ALMOX_SERVICE_SECRET` | `PRODUCAO_SERVICE_SECRET` (mesmo valor) |
| `ALMOX_SERVICE_SECRET_PREVIOUS` | `PRODUCAO_SERVICE_SECRET_PREVIOUS` |
| `ALMOX_LOGIN_ENABLED` | — |

Segredo com 32 caracteres ou mais e diferente de `ALMOX_INTEGRATION_SECRET`:
`python -c "import secrets; print(secrets.token_urlsafe(48))"`. Só em arquivo de ambiente fora do Git.

### Rotação do segredo

1. Gerar o novo. Nos dois sistemas, pôr o novo na variável atual e o velho na `_PREVIOUS`.
2. Recriar os dois contêineres (um de cada vez). Quem ainda assina com o velho continua aceito pelo lado já
   atualizado, mas o lado ainda não atualizado recusa o novo: nesse intervalo login e revogação falham (o login
   responde 503 e a revogação é repetida sozinha).
3. Depois de conferir um login e uma revogação, esvaziar `_PREVIOUS` e recriar de novo.

## Porta de entrada pelo Almox+ (gateway)

`Navegador -> Next (/api/*) -> FastAPI do Almox+ -> rede interna, token de serviço -> API da produção`. A
produção continua validando o corpo e cobrando as permissões. Não há proxy genérico: só passam as rotas da tabela
`backend/app/core/producao_rotas.py` do Almox+ (liberar uma rota nova é uma linha lá), em
`/api/v1/producao/api/<caminho da produção sem /api/v1>`. Fora dela: 404 ou 405. As rotas de serviço
(`/integrations/almox/*`) e `/notifications/devices` ficam fora.

| No Almox+ | Para quê |
|---|---|
| `GET /api/v1/producao/sessao` | sempre 200: vínculo, produção disponível, usuário e permissões |
| `/api/v1/producao/api/...` | repasse em nome do usuário ligado (o vínculo é lido a cada pedido) |
| `WS /api/v1/producao/ws/{chat,sync}` | tempo real; primeira mensagem `{"type":"auth","token":...}`; `CORS_ORIGINS` precisa conter a origem |
| `/api/v1/access/producao/...` e `/api/v1/access/users/{id}/producao/...` | usuários, vínculos, perfis e ações na tela de Acessos |

Rotas novas na produção para isso: `GET /api/v1/permissions/actions` (catálogo de ações) e
`PUT /api/v1/roles/{id}/permissions` (substitui o conjunto de permissões do perfil).

Erros: 401 da produção nunca chega ao navegador; sem vínculo 403 `PRODUCAO_SEM_VINCULO`; fora do ar 503
`PRODUCAO_INDISPONIVEL`; sem resposta 504 `PRODUCAO_SEM_RESPOSTA` (em escrita já enviada: "resultado
desconhecido"). Conexão 3 s, leitura e escrita 25 s, rotas longas e upload 120 s; só `GET` é repetido, uma vez.
Upload até 100000000 bytes (`PRODUCAO_MAX_UPLOAD_BYTES` no Almox+); no Next, `proxyTimeout` 130000 ms e
`middlewareClientMaxBodySize` 110000000. Fechamento: `FASE_PORTA_ALMOX.md`.
