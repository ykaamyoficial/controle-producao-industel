"""Lote Nomus preparado no servidor: um pedido sincrono por bloco de ate 20 numeros, nada e gravado.

A busca, a repeticao e a parada por erro de chave sao as do desktop (`pipeline/nomus_batch_import.py`).
O navegador divide a lista em blocos, remove repetidos entre blocos e grava proposta por proposta.
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial

import anyio
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.modules.nomus_integration import service as nomus_integration_service
from api.app.modules.nomus_integration.pipeline.nomus_api_client import NomusApiClient
from api.app.modules.nomus_integration.pipeline.nomus_api_importer import NomusApiImporter
from api.app.modules.nomus_integration.pipeline.nomus_batch_import import (
    NomusBatchImportService,
    NomusBatchTargetResult,
    NomusBatchTargetState,
)
from api.app.modules.proposal_import.cadastro import preparar_cadastro
from api.app.modules.proposals.number_lookup import number_in_use

# shortcut: o gateway corta em 120 s; o que sobrar volta como falha para tentar de novo. Fila so se 20 nao couberem.
TEMPO_MAXIMO_SEGUNDOS = 90

_MENSAGENS = {
    "READY": "Dados prontos para conferencia.",
    "DUPLICATE_INPUT": "Numero repetido na lista.",
    "ALREADY_EXISTS": "Proposta ja cadastrada.",
    "NOT_FOUND": "Proposta nao encontrada no Nomus.",
    "FAILED": "Nao foi possivel preparar esta proposta.",
}


class _ClienteComPrazo:
    """Nenhuma consulta passa do prazo do pedido, nem a que trava ou chega a conta-gotas."""

    def __init__(self, cliente: NomusApiClient, limite: float):
        self.cliente, self.limite = cliente, limite

    def get(self, endpoint: str, params: dict | None = None):
        restante = self.limite - time.monotonic()
        if restante <= 0:
            raise TimeoutError
        # a consulta abandonada morre sozinha pelo timeout de socket do cliente
        executor = ThreadPoolExecutor(max_workers=1)
        try:
            return executor.submit(self.cliente.get, endpoint, params=params).result(timeout=restante)
        finally:
            executor.shutdown(wait=False)


async def preparar_lote(session: AsyncSession, identifiers: list[str], *, batch_id: str) -> dict:
    base_url, api_key = await nomus_integration_service.configuracao_ativa(session)
    limite = time.monotonic() + TEMPO_MAXIMO_SEGUNDOS
    importer = NomusApiImporter(_ClienteComPrazo(NomusApiClient(base_url=base_url, api_key=api_key), limite))

    # O servico roda em thread e nao pode usar a sessao async: as ja cadastradas sao consultadas antes.
    cadastradas = set()
    for alvo in NomusBatchImportService(importer).preview_targets(identifiers):
        if alvo.state is NomusBatchTargetState.PENDING and await number_in_use(session, alvo.canonical_identifier):
            cadastradas.add(alvo.canonical_identifier)

    servico = NomusBatchImportService(importer, exists_checker=cadastradas.__contains__)
    resultado = await anyio.to_thread.run_sync(
        partial(servico.prepare_batch, identifiers, batch_id=batch_id, is_cancelled=lambda: time.monotonic() > limite)
    )
    erro_geral = resultado.metrics.global_error
    return {
        "batch_id": batch_id,
        "targets": [_alvo(alvo, batch_id=batch_id, erro_geral=erro_geral) for alvo in resultado.targets],
        "global_error": erro_geral,
    }


def _alvo(alvo: NomusBatchTargetResult, *, batch_id: str, erro_geral: str | None) -> dict:
    estado, mensagem, pronto = alvo.state.value, alvo.error, {}
    # Como no desktop, o lote so procura em `propostas` e o alvo nao achado termina em LOCATING.
    if alvo.state is NomusBatchTargetState.LOCATING:
        estado = "NOT_FOUND"
    if alvo.state is NomusBatchTargetState.CANCELLED:
        estado, mensagem = "FAILED", "Tempo esgotado antes de preparar esta proposta. Tente de novo."
    if estado == "FAILED" and erro_geral:
        mensagem = erro_geral
    if alvo.ready:
        try:
            pronto = preparar_cadastro(alvo.prepared_result.to_dict(), origem="NOMUS_API", batch_id=batch_id)
        except ValueError as exc:
            estado, mensagem = "FAILED", str(exc)
    return {
        "raw_input": alvo.raw_input,
        "identifier": alvo.canonical_identifier,
        "state": estado,
        "message": mensagem or _MENSAGENS[estado],
        "cadastro": pronto.get("cadastro"),
        "pendencias": pronto.get("pendencias", []),
        "avisos": pronto.get("avisos", []),
    }
