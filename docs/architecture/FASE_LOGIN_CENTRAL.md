# Fase — Login central pelo Almox+ (fusão, Fase 2)

## Objetivo

O Almox+ passa a mandar nos usuários e senhas dos dois sistemas. A produção mantém o próprio `/login` e as
próprias sessões, e pergunta ao Almox+ se a senha confere. Tudo atrás de `ALMOX_LOGIN_ENABLED` (padrão
`false`). Sem migration na produção. Só ambiente de desenvolvimento; SERVIDOR e produção não foram tocados.

## Implementação

- `api/app/modules/almox_integration/`: `login_client.py` (conferência da senha, sem queda local),
  `service_auth.py` (credencial entre servidores, recusa pedido vindo de proxy), `signing.py` (assinatura por
  método e caminho), rotas `/token` e `/users/{id}/revoke-sessions`.
- `api/app/modules/auth/`: login conferido no Almox+ com a flag ligada, token de serviço, revogação de sessões;
  troca de senha local recusada com `PASSWORD_MANAGED_BY_ALMOX` (409). `API_VERSION = "0.15.0"`.
- `scripts/exportar_usuarios_almox.py`: exportação dos usuários para a importação no Almox+.
- `docker-compose.integracao.yml` (rede externa `industel_integracao`, alias `producao-api`); variáveis
  `ALMOX_*` em `docker-compose.dev.yml`, `docker-compose.prod.yml` e `api/.env.example`.
- Rotas, assinatura e rotação do segredo: `ALMOX_INTEGRATION.md`, seção "Login central".

## Garantias

1. Com a flag ligada, a senha local da produção não abre sessão. A volta atrás é desligar a flag.
2. Almox+ fora do ar: sessão aberta continua e renova; login novo responde 503.
3. Usuário desativado ou com senha trocada no Almox+ perde as sessões da produção; com a produção fora, o
   pedido fica na fila e é repetido até confirmar.
4. As rotas de serviço respondem 404 a pedido vindo de proxy e exigem assinatura.
5. Usuários nunca são ligados pelo nome de login; o vínculo fica no Almox+.

## Validação

### Prova ponta a ponta em desenvolvimento (04/12/2026)

Duas APIs neste PC, na rede `industel_integracao`; bancos, frontend e túnel fora dela (nenhum túnel foi
ligado). Só usuários sintéticos com senhas aleatórias. O banco de dev da produção estava vazio e foi migrado até
`20261123_0048`; o do Almox+ subiu de `20261128_0120` para `20261204_0121`. Antes, os dois foram copiados e a
restauração conferida em banco temporário (`C:\Users\Industel\almox-backups\*-antes-f2t14-20261204.dump`).

| Passo | Resultado |
|---|---|
| 4. Exportar, ensaiar, aplicar, repetir | Aprovado. 2 usuários exportados; ensaio e aplicação: 1 criado, 1 vinculado, 0 falhas; repetição: 2 já feitos |
| 4. Ida e volta do hash | Aprovado. Login web no Almox+ com a senha da produção: 200; login na produção com a flag ligada: 200 |
| 4. Sentido Almox+ para produção | Aprovado. Senha do Almox+: 200; senha local antiga: 401 `INVALID_CREDENTIALS` |
| 5. Rota de serviço pelo frontend | Aprovado. `POST http://localhost:3000/api/v1/integracoes/producao/credenciais`: 404 (direto na 8010 sem assinatura: 401) |
| 6. CA5, `backend` do Almox+ parado, access token de 1 min | Aprovado por HTTP. `/auth/me` e `/users/me`: 200; token vencido: 401 `TOKEN_EXPIRED`; `refresh`: 200; login novo (3 vezes): 503 `AUTH_SERVICE_UNAVAILABLE`, "Servico de login indisponivel. Tente novamente."; religado: 200 |
| 7. CA6, desativar em Acessos | Aprovado. Revogação confirmada em 1,5 s; `refresh` guardado: 401 `TOKEN_REVOKED` (2,4 s no total) |
| 7. CA6, com a `api` parada | Aprovado. Linha pendente com `tentativas` 1 (15 s) e 3 (60 s), `SEM_CONEXAO`; confirmada assim que a `api` voltou saudável; `refresh`: 401 |
| 8. Troca de senha no Almox+ | Aprovado por HTTP. 204; revogação em 4 s; sessão antiga (access e `refresh`): 401 `TOKEN_REVOKED`; senha velha: 401; nova: 200; "alterar senha" na produção: 409 `PASSWORD_MANAGED_BY_ALMOX`, "A senha agora e alterada no Almox+." |
| 9. Vazamento nos logs | Aprovado. Logs das duas APIs, dos dois bancos e do frontend: 0 senhas de teste, 0 `$argon2`, 0 `sha256=`, 0 segredo |
| 9. Voltar ao login local | Aprovado. Flag `false` e access token de 15 min; login local com a senha que veio do Almox+: 200 |

Os comandos dos cabeçalhos de `exportar_usuarios_almox.py` e `importar_usuarios_producao.py` foram ensaiados nos
contêineres de dev (com os arquivos de compose da dev). O arquivo exportado foi apagado e conferido: contêiner da
produção, contêiner do Almox+ e pasta fora do repositório.

### Suíte da API

`python -m pytest api/tests -q` com `APP_ENV=test` e `POSTGRES_TEST_DATABASE_URL` em
`127.0.0.1:55433/controle_producao_t14_test` (banco novo, apagado depois): **1647 passaram, 3 falharam,
2 pulados**, saída 1, 1h32. As 3 falhas são as já conhecidas de Docker release/rollback
(`test_deployment_rollback_integration.py`, 2; `test_docker_release_integration.py`, 1). Também:
`tests/test_dev_secrets_hygiene.py` e os dois testes de compose de release, 31 passaram.

Duas rodadas anteriores não valem: no banco antigo `controle_producao_test`, linhas deixadas em
`chat_notifications` impedem o downgrade (596 erros de `CheckViolationError`); com `localhost` na URL, a
conexão TCP para a porta 55433 neste PC trava depois de algumas conexões seguidas e o teste
`test_refresh_e_revogacao_simultaneos_nao_deixam_sessao_viva` estoura os 120 s. Com `127.0.0.1` ele passou
três vezes seguidas isolado (cerca de 30 s) e na suíte.

## Pendência encontrada

- Telas do Desktop não conferidas (passos 6 e 8 feitos com chamadas HTTP equivalentes): mensagem exibida no
  login com o Almox+ fora do ar, queda da sessão aberta e mensagem do 409 em "Alterar senha".
- Telas web do Almox+ (Acessos e troca de senha) exercitadas pela API, não pelo navegador.
- O cabeçalho da exportação apaga o JSON, mas deixa o script copiado em `/tmp` do contêiner (sem segredo).
- Fora desta fase: rede e variáveis no SERVIDOR (Fase 5, com autorização do dono).
