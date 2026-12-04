from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from api.app.audit import service as audit_service
from api.app.core.config import API_STAGE, API_VERSION, SERVICE_NAME, get_settings
from api.app.core.client_version_middleware import ClientVersionMiddleware
from api.app.core.exceptions import install_exception_handlers
from api.app.core.logging import AccessLogMiddleware, configure_logging
from api.app.core.versioning import get_api_contract_version, get_database_schema_version
from api.app.database.session import dispose_engine
from api.app.health.checks.database import run_database_and_schema_checks
from api.app.maintenance.middleware import MaintenanceMiddleware
from api.app.maintenance.service import build_default_service as build_default_maintenance_service
from api.app.modules.almox_integration import tracker as almox_tracker
from api.app.modules.almox_integration.dispatcher import AlmoxDispatcher
from api.app.modules.almox_integration.router import router as almox_router
from api.app.modules.auth.router import router as auth_router
from api.app.modules.channels.router import router as channels_router
from api.app.modules.chat.router import router as chat_router
from api.app.modules.health.router import router as health_router
from api.app.modules.inspection.router import router as inspection_router
from api.app.modules.logistics.router import router as logistics_router
from api.app.modules.maintenance.router import router as maintenance_admin_router
from api.app.modules.roles.router import router as roles_router
from api.app.modules.nomus_integration.router import router as nomus_integration_router
from api.app.modules.notifications.router import router as notifications_router
from api.app.modules.proposal_attachments.router import router as proposal_attachments_router
from api.app.modules.proposal_import.router import router as proposal_import_router
from api.app.modules.proposals.router import router as proposals_router
from api.app.modules.provisioning.router import router as provisioning_router
from api.app.modules.reports.router import router as reports_router
from api.app.modules.security_events.router import router as security_events_router
from api.app.modules.sync.router import router as sync_router
from api.app.modules.system.router import router as system_router
from api.app.modules.update_audit.router import router as update_audit_router
from api.app.modules.users.router import router as users_router
from api.app.shared.request_context import RequestIdMiddleware
from api.app.modules.auth.bootstrap import ensure_default_admin, sync_official_permissions
from api.app.updates import service as update_distribution_service
from api.app.updates.router import router as updates_router

def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings)

    @asynccontextmanager
    async def lifespan(_application: FastAPI):
        logging.getLogger("api.lifecycle").info(
            "api_started service=%s version=%s stage=%s contract=%s schema=%s env=%s commit=%s build_time=%s",
            SERVICE_NAME,
            API_VERSION,
            API_STAGE,
            get_api_contract_version(),
            get_database_schema_version(),
            settings.app_env,
            settings.build_commit_sha,
            settings.build_time_utc or "unknown",
        )
        # Fase 1 - Servidor e Endereco Oficial da API (Secao 13): registra onde o
        # processo esta de fato escutando, para diferenciar no log um bind local
        # (127.0.0.1, so a propria maquina) de um bind acessivel pela LAN
        # (0.0.0.0, publicado pelo host conforme docker-compose.prod.yml).
        logging.getLogger("api.lifecycle").info(
            "api_listening host=%s port=%s", settings.api_host, settings.api_port,
        )
        try:
            _database_result, _schema_result, raw_check = await run_database_and_schema_checks()
            logging.getLogger("api.lifecycle").info(
                "api_postgresql_status status=%s", raw_check.status,
            )
        except Exception:
            logging.getLogger("api.lifecycle").exception("api_postgresql_status_check_failed")

        await sync_official_permissions()
        await ensure_default_admin()
        # Expedicao/Fiscal: derivados (ExpeditionItem/FiscalRecord) nao sao mais
        # gerados por GET; o backfill idempotente cobre dados ja existentes.
        try:
            from api.app.modules.proposals.derived_sync import backfill_derived_state

            await backfill_derived_state()
        except Exception:
            logging.getLogger("api.lifecycle").exception("derived_backfill_on_startup_failed")
        recovered = update_distribution_service.recover_incomplete_staging()
        if recovered:
            logging.getLogger("api.updates").warning("release_staging_recovered_on_startup count=%s", len(recovered))
        # Maintenance Mode (Fase 14, Secao 9): carrega o estado persistido no
        # startup -- nunca assume OFF por default. Se o arquivo indicar
        # ACTIVE/RECOVERY, a operacao de negocio continua bloqueada apos o
        # reinicio; se estiver corrompido, MaintenanceService ja aplica o
        # fallback conservador (ACTIVE) e registra MAINTENANCE_STATE_LOAD_FAILED.
        maintenance_state = build_default_maintenance_service().get_state()
        logging.getLogger("api.maintenance").info(
            "MAINTENANCE_STATE_LOADED_ON_STARTUP | state=%s | maintenance_id=%s",
            maintenance_state.state.value, maintenance_state.maintenance_id,
        )

        # Auditoria de atualizacoes (Fase 16, Secao 18): drena o spool local
        # assim que o processo sobe (cobre eventos gravados enquanto a API
        # estava fora do ar/em migration) e continua drenando perto de
        # tempo real por um timer periodico -- nunca perde
        # MAINTENANCE/DEPLOYMENT_FAILED so porque o Postgres estava
        # indisponivel no momento exato do evento.
        audit_log = logging.getLogger("api.audit")
        try:
            drained_on_startup = await audit_service.drain_spool_to_database()
            if drained_on_startup:
                audit_log.info("AUDIT_SPOOL_DRAINED_ON_STARTUP count=%s", drained_on_startup)
        except Exception:
            audit_log.exception("AUDIT_SPOOL_DRAIN_ON_STARTUP_FAILED")

        async def _periodic_drain() -> None:
            interval = settings.audit_drain_interval_seconds
            while True:
                try:
                    await asyncio.sleep(interval)
                    drained = await audit_service.drain_spool_to_database()
                    if drained:
                        audit_log.info("AUDIT_SPOOL_DRAINED count=%s", drained)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    audit_log.exception("AUDIT_SPOOL_PERIODIC_DRAIN_FAILED")

        drain_task = asyncio.create_task(_periodic_drain())

        # Notificacoes multicanal (Fase 10): worker unico de entrega de e-mail
        # (urgentes quase em tempo real + digest diario). So sobe quando o
        # canal esta configurado -- sem SMTP, as NotificationDelivery de
        # e-mail ficam so registradas.
        notifications_delivery_task = None
        if settings.notifications_email_ready:
            from api.app.modules.notifications.delivery_worker import run_delivery_loop

            notifications_delivery_task = asyncio.create_task(run_delivery_loop())
        else:
            logging.getLogger("api.notifications").info("notifications_email_worker_desligado | motivo=sem_smtp_configurado")

        # Retencao de dados de autenticacao: uma passada por dia, em lotes.
        retention_task = None
        if settings.auth_retention_enabled:
            from api.app.modules.auth.retention import run_retention_loop

            retention_task = asyncio.create_task(run_retention_loop())
        else:
            logging.getLogger("api.retention").info("auth_retention_desligada | motivo=AUTH_RETENTION_ENABLED=false")

        yield

        drain_task.cancel()
        try:
            await drain_task
        except asyncio.CancelledError:
            pass
        if retention_task is not None:
            retention_task.cancel()
            try:
                await retention_task
            except asyncio.CancelledError:
                pass
        if notifications_delivery_task is not None:
            notifications_delivery_task.cancel()
            try:
                await notifications_delivery_task
            except asyncio.CancelledError:
                pass
        await dispose_engine()
        logging.getLogger("api.lifecycle").info("api_stopped service=%s", SERVICE_NAME)

    application = FastAPI(
        title="Controle de Producao API",
        version=API_VERSION,
        description="Fundacao da API do Sistema de Controle de Producao.",
        lifespan=lifespan,
        # Auditoria 05 achado 3: em producao a documentacao interativa e o schema nao ficam publicos.
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url="/redoc" if settings.docs_enabled else None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
    )

    if settings.cors_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
        )

    # MaintenanceMiddleware/ClientVersionMiddleware ficam DENTRO de
    # AccessLog/RequestId (adicionados primeiro -- Starlette empilha o
    # ULTIMO add_middleware como o mais externo): RequestId ja preencheu
    # request.state.request_id e o AccessLog ainda registra a requisicao
    # mesmo quando bloqueada por manutencao (Fase 14, Secao 15) ou por
    # versao de cliente desatualizada (Fase 6, Secao 10/11).
    application.add_middleware(MaintenanceMiddleware)
    application.add_middleware(ClientVersionMiddleware)
    application.add_middleware(AccessLogMiddleware)
    application.add_middleware(RequestIdMiddleware)
    install_exception_handlers(application)

    # Avisa o Almox+ quando uma proposta e liberada, retirada ou concluida (so com URL e segredo).
    almox_dispatcher = AlmoxDispatcher(settings.almox_webhook_url, settings.almox_integration_secret)
    if almox_dispatcher.ativo:
        almox_tracker.instalar(almox_dispatcher)
    application.include_router(system_router, prefix="/api/v1")
    application.include_router(health_router, prefix="/api/v1")
    application.include_router(maintenance_admin_router, prefix="/api/v1")
    application.include_router(channels_router, prefix="/api/v1")
    application.include_router(auth_router, prefix="/api/v1")
    application.include_router(users_router, prefix="/api/v1")
    application.include_router(roles_router, prefix="/api/v1")
    application.include_router(security_events_router, prefix="/api/v1")
    application.include_router(proposals_router, prefix="/api/v1")
    application.include_router(reports_router, prefix="/api/v1")
    application.include_router(proposal_attachments_router, prefix="/api/v1")
    application.include_router(chat_router, prefix="/api/v1")
    application.include_router(notifications_router, prefix="/api/v1")
    application.include_router(sync_router, prefix="/api/v1")
    application.include_router(proposal_import_router, prefix="/api/v1")
    application.include_router(nomus_integration_router, prefix="/api/v1")
    application.include_router(almox_router, prefix="/api/v1")
    application.include_router(inspection_router, prefix="/api/v1")
    application.include_router(logistics_router, prefix="/api/v1")
    application.include_router(provisioning_router, prefix="/api/v1")
    application.include_router(updates_router, prefix="/api/v1")
    application.include_router(update_audit_router, prefix="/api/v1")

    return application


app = create_app()
