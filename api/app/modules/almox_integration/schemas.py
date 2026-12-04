from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from api.app.modules.auth.schemas import UserOut


class TokenPedido(BaseModel):
    producao_user_id: int = Field(ge=1)


class TokenServicoOut(BaseModel):
    access_token: str
    expires_in: int = 300
    user: UserOut


class RevogacaoPedido(BaseModel):
    motivo: Literal["usuario_desativado", "senha_alterada", "vinculo_removido"]
