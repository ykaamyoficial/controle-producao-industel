"""Catalogo de acoes em linguagem de gente, para a tela de Acessos do Almox+ (fusao, F3-T2).

Cada codigo de `OFFICIAL_PERMISSIONS` entra em exatamente uma acao; o teste cobra isso.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from typing import Literal

from api.app.modules.auth import permissions as p


@dataclass(frozen=True)
class ActionDef:
    key: str
    label: str
    description: str
    area: str
    layer: Literal["area", "tab", "action"]
    tab: str | None
    codes: tuple[str, ...]
    requires: tuple[str, ...] = ()


MODULE_LABELS: dict[str, str] = {
    "proposals": "Propostas",
    "production": "Produção",
    "galvanization": "Galvanização",
    "expedition": "Expedição",
    "fiscal": "Fiscal",
    "inspection": "Inspeção",
    "logistics": "Logística",
    "reports": "Relatórios",
    "chat": "Chat",
    "notifications": "Avisos",
    "users": "Usuários",
    "roles": "Perfis",
    "audit": "Auditoria",
    "system": "Sistema",
    "updates": "Atualizações",
}


def _ver(area: str, label: str, description: str, *codes: str) -> ActionDef:
    return ActionDef(f"{area}.ver", label, description, area, "area", None, codes)


def _acao(area: str, slug: str, label: str, description: str, *codes: str) -> ActionDef:
    return ActionDef(f"{area}.{slug}", label, description, area, "action", None, codes, (f"{area}.ver",))


ACTIONS: tuple[ActionDef, ...] = (
    _ver("proposals", "Ver propostas e itens", "Libera consultar as propostas e os itens delas.", p.PROPOSALS_VIEW, p.PROPOSAL_ITEMS_VIEW),
    _acao("proposals", "editar", "Cadastrar e editar propostas e itens", "Libera cadastrar e alterar propostas e itens.", p.PROPOSALS_CREATE, p.PROPOSALS_UPDATE, p.PROPOSAL_ITEMS_CREATE, p.PROPOSAL_ITEMS_UPDATE),
    _acao("proposals", "status", "Mudar o status", "Libera mudar o status de uma proposta.", p.PROPOSALS_CHANGE_STATUS),
    _acao("proposals", "cancelar", "Cancelar propostas", "Libera cancelar propostas.", p.PROPOSALS_CANCEL),
    _acao("proposals", "excluir", "Desativar propostas e remover itens", "Libera desativar propostas e remover itens delas.", p.PROPOSALS_DELETE, p.PROPOSAL_ITEMS_DELETE),
    ActionDef(
        key="proposals.importar_pdf", label="Importar proposta por PDF", description="Libera preparar o cadastro de uma proposta a partir do PDF.",
        area="proposals", layer="action", tab=None, codes=(p.PROPOSALS_IMPORT,), requires=("proposals.editar",),
    ),
    ActionDef(
        key="proposals.importar_nomus", label="Importar do Nomus", description="Libera consultar o Nomus para preparar o cadastro de propostas.",
        area="proposals", layer="action", tab=None, codes=(p.NOMUS_READ,), requires=("proposals.importar_pdf",),
    ),
    _ver("production", "Ver a produção", "Libera consultar o andamento da produção.", p.PRODUCTION_VIEW),
    _acao("production", "editar", "Registrar produção", "Libera registrar o que foi produzido.", p.PRODUCTION_UPDATE),
    _ver("galvanization", "Ver a galvanização", "Libera consultar o andamento da galvanização.", p.GALVANIZATION_VIEW),
    _acao("galvanization", "editar", "Registrar galvanização", "Libera registrar o andamento da galvanização.", p.GALVANIZATION_UPDATE),
    _ver("expedition", "Ver a expedição", "Libera consultar o andamento da expedição.", p.EXPEDITION_VIEW),
    _acao("expedition", "editar", "Registrar separação e retirada", "Libera registrar separações e retiradas.", p.EXPEDITION_UPDATE),
    _ver("fiscal", "Ver o fiscal", "Libera consultar a área fiscal.", p.FISCAL_VIEW),
    _acao("fiscal", "emitir", "Registrar emissão", "Libera registrar a emissão fiscal.", p.FISCAL_REGISTER_EMISSION),
    _acao("fiscal", "cancelar_vinculo", "Cancelar vínculo fiscal", "Libera cancelar um vínculo fiscal.", p.FISCAL_CANCEL_LINK),
    _ver("inspection", "Ver inspeções", "Libera consultar as inspeções.", p.INSPECTION_VIEW),
    _acao("inspection", "editar", "Registrar inspeções", "Libera registrar o andamento das inspeções.", p.INSPECTION_EDIT),
    _ver("logistics", "Ver a logística", "Libera consultar a logística.", p.LOGISTICS_VIEW),
    _acao("logistics", "editar", "Registrar LOGs e cargas", "Libera registrar LOGs e cargas de entrega.", p.LOGISTICS_EDIT),
    _ver("chat", "Ver conversas", "Libera ler as conversas do chat.", p.CHAT_VIEW),
    _acao("chat", "enviar", "Enviar mensagens", "Libera enviar mensagens no chat.", p.CHAT_SEND),
    _acao("chat", "finalizadas", "Ver conversas finalizadas", "Libera ler conversas já finalizadas.", p.CHAT_VIEW_FINALIZED),
    _acao("chat", "administrar", "Administrar o chat", "Libera administrar o chat, inclusive remover anexos de outras pessoas.", p.CHAT_ADMIN),
    _ver("notifications", "Ver avisos", "Libera ver a central de avisos.", p.NOTIFICATIONS_VIEW),
    _ver("users", "Ver usuários", "Libera consultar os usuários.", p.USERS_VIEW),
    _acao("users", "editar", "Criar e editar usuários", "Libera criar e alterar usuários.", p.USERS_CREATE, p.USERS_UPDATE),
    _acao("users", "desativar", "Ativar e desativar usuários", "Libera ativar e desativar usuários.", p.USERS_DISABLE),
    _acao("users", "acessos", "Definir perfis e permissões de pessoas", "Libera definir o que cada pessoa pode fazer.", p.USERS_MANAGE_PERMISSIONS),
    _ver("roles", "Ver perfis e permissões", "Libera consultar perfis e permissões.", p.ROLES_VIEW, p.PERMISSIONS_VIEW),
    _acao("roles", "editar", "Criar e editar perfis", "Libera criar perfis e mudar o que cada um permite.", p.ROLES_CREATE, p.ROLES_UPDATE, p.ROLES_MANAGE_PERMISSIONS),
    _ver("audit", "Ver o histórico", "Libera consultar o histórico das propostas e das atualizações. A auditoria de segurança é só do administrador.", p.AUDIT_VIEW),
    ActionDef("system.administrar", "Administrar a API e o Nomus", "Libera administrar a API e a ligação com o Nomus.", "system", "area", None, (p.SYSTEM_ADMIN,)),
    ActionDef("system.manutencao", "Ligar o modo de manutenção", "Libera ligar e desligar o modo de manutenção.", "system", "action", None, (p.SYSTEM_MAINTENANCE_MANAGE,)),
    ActionDef("updates.administrar", "Publicar atualizações do desktop", "Libera publicar atualizações do programa de computador.", "updates", "area", None, (p.UPDATES_MANAGE,)),
    ActionDef(
        key="reports.exportar", label="Exportar listas e relatórios", description="Baixar CSV e PDF das listas e relatórios.",
        area="reports", layer="action", tab=None, codes=(p.REPORTS_EXPORT,),
    ),
)

ACTION_CODES: frozenset[str] = frozenset(code for action in ACTIONS for code in action.codes)


def action_catalog(active_codes: Iterable[str]) -> list[dict]:
    """Acoes agrupadas por area, so com os codigos ativos; acao ou area vazia nao sai."""
    active = set(active_codes)
    areas: dict[str, dict] = {}
    for action in ACTIONS:
        codes = [code for code in action.codes if code in active]
        if not codes:
            continue
        area = areas.setdefault(action.area, {"key": action.area, "label": MODULE_LABELS[action.area], "actions": []})
        area["actions"].append({**asdict(action), "codes": codes, "requires": list(action.requires)})
    return list(areas.values())
