# Fase — Porta de entrada pelo Almox+ (fusão, Fase 3)

## Objetivo

Abrir a produção dentro do Almox+: gateway no backend do Almox+, área "Produção" no front e administração dos
acessos da produção na tela de Acessos. Rotas e contrato: `ALMOX_INTEGRATION.md`, seção "Porta de entrada". Só
ambiente de desenvolvimento; SERVIDOR, produção e URL pública não foram tocados.

## Prova ponta a ponta em desenvolvimento (04-05/12/2026)

Duas APIs neste PC na rede `industel_integracao`, front em `http://localhost:3000`. Só pessoas e proposta
fictícias, com senhas aleatórias; contas desativadas ao fim.

| Passo | Resultado |
|---|---|
| Subida (migration de dev até `20261204_0049`) e vínculo pelo script de importação | Aprovado |
| CA2, um login só para estoque e `/producao` | Aprovado, por tela (navegador sem interface) |
| CA3, perfil só com "Ver propostas e itens" | Aprovado, perfil e usuário criados pela tela; `GET` 200, anexo 403; ação retirada: `GET` 403 |
| Upload e download de 60 MB pelo `:3000` | Falhou na primeira rodada (500, o Next cortava o corpo em 10 MB); corrigido no Almox+; repetido: 201 e arquivo idêntico. Memória do backend estável |
| Upload de 101 MB | Aprovado direto no backend do Almox+ (413). Pelo `:3000` o 413 não chega ao cliente (conexão reiniciada ou sem resposta) |
| API pausada | Pausada antes do envio: 504 em 8 s, nada enviado (o upload sempre pede token novo). Pausada no meio do envio: 504 "resultado desconhecido" em 124 s |
| API parada | Aprovado. Só a área Produção falha; início, estoque e Acessos (lado Almox+) funcionam |
| Manutenção ligada | Aprovado. 503 `MAINTENANCE_MODE_ACTIVE` com a mensagem; sessão indisponível |
| WebSocket pelo Next | Aprovado. `gateway.ready`, `sync.head`, 4401 em 300 s; usuário desativado: 4401 em 55 s |
| Rotas de serviço e token forjado | Aprovado. 404, 404 e 401 |
| Vazamento nos logs das duas aplicações | Aprovado. 0 senha, segredo, token ou assinatura |
| URL pública temporária (`cloudflared`) | Não executado (sem autorização). Pendência da Fase 5 |

## Pendências para a Fase 5

- Provar o WebSocket e o upload através do `cloudflared`.
- Rede e variáveis no SERVIDOR.
- Upload acima do teto pelo Next: o 413 não chega ao navegador; a tela de anexo deve conferir o tamanho antes.
- O Next guarda o corpo do upload na memória do contêiner do front (768 MB; pico de 150 MiB com 60 MB).

## Suíte da API

`pytest` em `127.0.0.1:55433` (banco descartável), em grupos e depois arquivo por arquivo. A suíte não fechou verde.

- `api/tests`: 2191 passaram, 2 falharam (rollback Docker, já conhecidas), 1 não rodou (release Docker, já conhecida), 2 pulados.
- `tests`: 2607 passaram, 1 falhou (`test_nomus_phase6_performance`, limite de tempo de 5 s: levou 7,2 s), 22 pulados.
- Nesta máquina vários testes de `api/tests` passam do teto de 120 s do `conftest.py` (o maior levou 129 s). Os arquivos
  afetados passaram ao rodar de novo, quatro deles com o teto elevado só para a prova.
