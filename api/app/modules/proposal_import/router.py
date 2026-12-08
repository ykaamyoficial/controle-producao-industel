from __future__ import annotations

import hashlib
import io
import tempfile
import threading
import uuid
from pathlib import Path, PureWindowsPath

import anyio
import fitz
import pdfplumber
from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.core import error_codes
from api.app.core.exceptions import ApiError
from api.app.database.session import get_db_session
from api.app.modules.auth.dependencies import require_all_permissions, require_permission
from api.app.modules.auth.models import User
from api.app.modules.auth.permissions import NOMUS_READ, PROPOSALS_CREATE, PROPOSALS_IMPORT
from api.app.modules.nomus_integration import service as nomus_integration_service
from api.app.modules.nomus_integration.lote import preparar_lote
from api.app.modules.nomus_integration.schemas import NomusBatchRequest, NomusImportRequest
from api.app.modules.product_catalog import service as product_catalog_service
from api.app.modules.proposal_import.cadastro import mascarar_valores, preparar_cadastro
from api.app.modules.proposal_import.legacy_pdf_parser import parse_nomus_pdf as parse_nomus_pdf_antigo
from api.app.modules.proposal_import.pipeline import import_nomus_pdf

router = APIRouter(tags=["proposal_import"])

_MAX_UPLOAD_BYTES = 25 * 1024 * 1024
# Contar paginas e barato; ler cada uma nao (50 paginas: 20 s e 470 MB).
_MAX_PAGINAS_PDF = 30
# O PyMuPDF nao suporta uso por varias threads ao mesmo tempo: um PDF por vez.
_TRAVA_PDF = threading.Lock()
_AVISO_LEITOR_ANTIGO = (
    "A importação híbrida não interpretou totalmente este PDF; foi usado o leitor anterior como fallback. "
    "Revise os dados manualmente."
)


def preparar_pdf(path: Path, nome_arquivo: str) -> dict:
    """Leitura do PDF mais o cadastro pronto. `ValueError` quando nenhum leitor entende o arquivo."""
    with _TRAVA_PDF:
        _recusar_pdf_grande(path)
        try:
            payload = import_nomus_pdf(path).to_dict()
        except Exception:
            payload = parse_nomus_pdf_antigo(path).to_dict()
            payload["warnings"] = [_AVISO_LEITOR_ANTIGO, *payload["warnings"]]
    payload.update(
        preparar_cadastro(
            payload,
            origem="NOMUS_PDF",
            # So vai para os metadados; no disco o nome e sempre fixo.
            nome_arquivo=PureWindowsPath(nome_arquivo).name[:200],
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        )
    )
    return mascarar_valores(payload)


def _recusar_pdf_grande(path: Path) -> None:
    try:
        # Pelos bytes: aberto pelo caminho, um arquivo recusado fica preso no Windows.
        conteudo = path.read_bytes()
        with fitz.open(stream=conteudo, filetype="pdf") as documento:
            paginas = documento.page_count
    except Exception as exc:
        raise ValueError("Nao foi possivel ler o PDF informado.") from exc
    # O PyMuPDF confia no /Count declarado; o pdfplumber, que faz a leitura pesada, percorre as paginas reais.
    # So quando o declarado passa no limite: contar um PDF enorme leva minutos com a trava presa.
    if paginas <= _MAX_PAGINAS_PDF:
        try:
            with pdfplumber.open(io.BytesIO(conteudo)) as pdf:
                paginas = len(pdf.pages)
        except Exception:
            pass  # o que o pdfplumber nao abre ele tambem nao le
    if paginas > _MAX_PAGINAS_PDF:
        raise ValueError(f"O PDF tem {paginas} páginas; o limite da importação é {_MAX_PAGINAS_PDF}.")


@router.post("/proposals/import/pdf")
async def import_proposal_pdf(
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_db_session),
    _actor: User = Depends(require_all_permissions(PROPOSALS_CREATE, PROPOSALS_IMPORT)),
) -> JSONResponse:
    if not (file.filename or "").lower().endswith(".pdf"):
        raise ApiError(error_codes.PROPOSAL_IMPORT_PDF_INVALID, "Envie um arquivo PDF.", status_code=422)

    content = await file.read(_MAX_UPLOAD_BYTES + 1)
    if not content:
        raise ApiError(error_codes.PROPOSAL_IMPORT_PDF_INVALID, "Arquivo PDF vazio.", status_code=422)
    if len(content) > _MAX_UPLOAD_BYTES:
        raise ApiError(error_codes.PROPOSAL_IMPORT_PDF_INVALID, "Arquivo PDF excede o tamanho maximo permitido (25MB).", status_code=422)

    with tempfile.TemporaryDirectory(prefix="proposal_import_") as tmp_dir:
        tmp_path = Path(tmp_dir) / "upload.pdf"
        tmp_path.write_bytes(content)
        try:
            payload = await anyio.to_thread.run_sync(preparar_pdf, tmp_path, file.filename or "")
        except ValueError as exc:
            raise ApiError(error_codes.PROPOSAL_IMPORT_PDF_INVALID, str(exc), status_code=422) from exc

    payload["weight_preview"] = await _weight_preview(session, payload["cadastro"])
    return JSONResponse(content=payload)


async def _weight_preview(session: AsyncSession, cadastro: dict) -> dict:
    """Peso nunca vem do texto do PDF: pre-visualiza o peso oficial (Nomus, via
    pedido/proposta) para os codigos extraidos, sem persistir nada ainda. A
    resolucao definitiva e feita de novo pelo backend na criacao da proposta
    (POST /proposals), que e a fonte de verdade."""
    proposal_number = cadastro["proposal_number"] or None
    codes = [item["product_code"] for item in cadastro["items"] if item["product_code"] != "-"]
    if not codes:
        return {}
    resolved = await product_catalog_service.resolve_weights(session, proposal_number=proposal_number, codes=codes)
    return {
        code: {
            "net_unit_weight": str(weight.net_unit_weight) if weight.net_unit_weight is not None else None,
            "status": weight.status,
            "source": weight.source,
        }
        for code, weight in resolved.items()
    }


@router.post("/proposals/import/nomus")
async def import_proposal_from_nomus(
    payload: NomusImportRequest,
    session: AsyncSession = Depends(get_db_session),
    _actor: User = Depends(require_all_permissions(PROPOSALS_CREATE, PROPOSALS_IMPORT, NOMUS_READ)),
) -> JSONResponse:
    result = await nomus_integration_service.fetch_proposal_from_nomus(session, payload.identifier)
    content = result.to_dict()
    content.update(preparar_cadastro(content, origem="NOMUS_API"))
    return JSONResponse(content=mascarar_valores(content))


@router.post("/proposals/import/nomus/batch")
async def import_proposals_from_nomus_batch(
    payload: NomusBatchRequest,
    session: AsyncSession = Depends(get_db_session),
    _actor: User = Depends(require_all_permissions(PROPOSALS_CREATE, PROPOSALS_IMPORT, NOMUS_READ)),
) -> dict:
    return await preparar_lote(session, payload.identifiers, batch_id=uuid.uuid4().hex[:12])


@router.get("/proposals/import/status")
async def import_status(
    session: AsyncSession = Depends(get_db_session),
    _actor: User = Depends(require_permission(PROPOSALS_IMPORT)),
) -> dict:
    motivo = nomus_integration_service.motivo_indisponivel(await nomus_integration_service.load_settings(session))
    return {"nomus_disponivel": motivo is None, "motivo": motivo}
