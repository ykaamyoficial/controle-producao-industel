"""Assinatura HMAC-SHA256 das mensagens entre a produção e o Almox+.

A assinatura cobre ``"<timestamp>." + corpo``; nas consultas GET o "corpo" é a query string
crua (para uma assinatura valer só para aquele filtro). Mensagem fora da janela de
``MAX_SKEW_SECONDS`` é recusada mesmo com assinatura válida (proteção contra repetição).
"""

from __future__ import annotations

import hashlib
import hmac
import time
from collections.abc import Sequence

MAX_SKEW_SECONDS = 300
PREFIXO = "sha256="


def sign(secret: str, timestamp: int | str, body: bytes) -> str:
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return f"{PREFIXO}{mac.hexdigest()}"


def verify(
    secret: str, timestamp: str, signature: str, body: bytes, *, agora: float | None = None
) -> bool:
    if not secret or not signature.startswith(PREFIXO):
        return False
    try:
        instante = int(timestamp)
    except (TypeError, ValueError):
        return False
    referencia = time.time() if agora is None else agora
    # comparar em vez de subtrair: um inteiro gigante nao cabe em float (viraria 500)
    if not referencia - MAX_SKEW_SECONDS <= instante <= referencia + MAX_SKEW_SECONDS:
        return False
    # bytes: compare_digest levanta TypeError para str com caractere fora do ASCII (viraria 500)
    return hmac.compare_digest(sign(secret, instante, body).encode(), signature.encode())


def _corpo_de_servico(method: str, path: str, body: bytes) -> bytes:
    return f"{method.upper()} {path}\n".encode() + body


def sign_service(secret: str, method: str, path: str, timestamp: int, body: bytes) -> dict[str, str]:
    """Cabeçalhos das rotas de serviço: a assinatura vale só para aquele método e caminho."""
    return {
        "X-Timestamp": str(timestamp),
        "X-Signature": sign(secret, timestamp, _corpo_de_servico(method, path, body)),
    }


def verify_service(
    secrets: Sequence[str],
    method: str,
    path: str,
    timestamp: str,
    signature: str,
    body: bytes,
    *,
    agora: float | None = None,
) -> bool:
    """Aceita qualquer um dos segredos (atual ou anterior, na rotação)."""
    assinado = _corpo_de_servico(method, path, body)
    return any(verify(secret, timestamp, signature, assinado, agora=agora) for secret in secrets)
