from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


API_VERSION = "0.15.0"
API_STAGE = "official-fiscal"
API_CONTRACT_VERSION = "v1"
SERVICE_NAME = "controle-producao-api"
EXPECTED_DATABASE_REVISION = "20261208_0050"
# Revisao mais antiga que este server_version ainda consegue operar (Fase 04, Secao 19).
# Hoje e igual a EXPECTED_DATABASE_REVISION porque esta release depende da
# hierarquia mae/filhas e nao possui tolerancia retroativa deliberada -- sera
# reduzida (apontando para uma revisao mais
# antiga) somente quando uma release futura publicar uma migration puramente aditiva que
# o servidor comprovadamente sabe operar antes E depois de aplicada.
MINIMUM_DATABASE_REVISION = EXPECTED_DATABASE_REVISION
# 2.10.0: a aba Almoxarifado passou a listar so propostas que "entraram por numero" e a
# baixa de estoque tem rotas novas (migration 0044); o Desktop 2.9.0 ou anterior nao tem a
# tela de entrada e ve a aba vazia/travada. Continua sendo so preflight enquanto
# CLIENT_VERSION_ENFORCEMENT_ENABLED estiver desligado.
MINIMUM_DESKTOP_VERSION = "2.10.0"
RECOMMENDED_DESKTOP_VERSION = "2.10.0"
MAXIMUM_DESKTOP_VERSION: str | None = None
SUPPORTED_FEATURES = ["auth", "auth_me", "permissions_read", "refresh", "logout", "proposals_read", "proposal_items_read", "proposals_write", "proposal_items_write", "production_official", "galvanization_official", "expedition_official", "compensated_remanagement", "fiscal_official", "notifications_multichannel", "inspection", "logistics", "warehouse_entry", "warehouse_stock_deduction", "proposal_undo", "fiscal_cancel", "almox_login", "almox_gateway"]


class Settings(BaseSettings):
    app_env: str = Field(default="development", alias="APP_ENV")
    api_host: str = Field(default="127.0.0.1", alias="API_HOST")
    api_port: int = Field(default=8000, ge=1, le=65535, alias="API_PORT")
    api_log_level: str = Field(default="INFO", alias="API_LOG_LEVEL")

    database_url: str = Field(default="", alias="DATABASE_URL")
    database_pool_size: int = Field(default=5, ge=1, alias="DATABASE_POOL_SIZE")
    database_max_overflow: int = Field(default=10, ge=0, alias="DATABASE_MAX_OVERFLOW")
    database_connect_timeout: int = Field(default=10, ge=1, alias="DATABASE_CONNECT_TIMEOUT")
    database_pool_timeout: int = Field(default=30, ge=1, alias="DATABASE_POOL_TIMEOUT")
    database_pool_recycle: int = Field(default=1800, ge=1, alias="DATABASE_POOL_RECYCLE")
    database_echo: bool = Field(default=False, alias="DATABASE_ECHO")

    secret_key: str = Field(default="", alias="SECRET_KEY")
    access_token_expire_minutes: int = Field(default=15, ge=1, alias="ACCESS_TOKEN_EXPIRE_MINUTES")
    refresh_token_expire_days: int = Field(default=7, ge=1, alias="REFRESH_TOKEN_EXPIRE_DAYS")
    notifier_device_expire_days: int = Field(default=90, ge=1, alias="NOTIFIER_DEVICE_EXPIRE_DAYS")
    login_max_failed_attempts: int = Field(default=5, ge=1, alias="LOGIN_MAX_FAILED_ATTEMPTS")
    login_lock_minutes: int = Field(default=15, ge=1, alias="LOGIN_LOCK_MINUTES")
    # Limite de falhas de login por IP numa janela deslizante (0 desliga). Ver auth/ip_rate_limit.py.
    login_ip_max_failures: int = Field(default=20, ge=0, alias="LOGIN_IP_MAX_FAILURES")
    login_ip_window_seconds: int = Field(default=300, ge=1, alias="LOGIN_IP_WINDOW_SECONDS")
    password_min_length: int = Field(default=10, ge=4, alias="PASSWORD_MIN_LENGTH")
    password_max_length: int = Field(default=256, ge=32, alias="PASSWORD_MAX_LENGTH")
    jwt_issuer: str = Field(default="controle-producao-api", alias="JWT_ISSUER")
    jwt_audience: str = Field(default="controle-producao-clients", alias="JWT_AUDIENCE")
    provisioning_secret: str = Field(default="", alias="PROVISIONING_SECRET")
    # Senha inicial do usuario `admin`, usada so quando ele ainda nao existe
    # (api/app/modules/auth/bootstrap.py). Vazia = nao cria. Nunca vai para log.
    bootstrap_admin_password: str = Field(default="", alias="BOOTSTRAP_ADMIN_PASSWORD")
    operational_instance_id: str = Field(default="", alias="OPERATIONAL_INSTANCE_ID")
    operational_company_id: str = Field(default="", alias="OPERATIONAL_COMPANY_ID")
    operational_company_code: str = Field(default="local-dev", alias="OPERATIONAL_COMPANY_CODE")
    operational_company_name: str = Field(default="Empresa Local", alias="OPERATIONAL_COMPANY_NAME")
    operational_environment_type: str = Field(default="production", alias="OPERATIONAL_ENVIRONMENT_TYPE")

    cors_allowed_origins: str = Field(default="", alias="CORS_ALLOWED_ORIGINS")

    # Fase 6 - Compatibilidade de Versoes (Secao 11): segunda barreira de
    # protecao, independente do preflight do Desktop. Default seguro
    # (desligado): so habilitar depois de confirmar que a frota suportada
    # ja envia X-Client-Version corretamente (rollout controlado).
    client_version_enforcement_enabled: bool = Field(default=False, alias="CLIENT_VERSION_ENFORCEMENT_ENABLED")

    # Remanejamento por linhas (lotes fisicos) e parciais - plano em
    # docs/architecture/REMANEJAMENTO_PARCIAIS_PLANO.md. Default desligado (segue o motor de transferencias);
    # a dev liga por variavel de ambiente ate o plano ser aprovado para a API oficial.
    remanagement_by_rows_enabled: bool = Field(default=False, alias="REMANAGEMENT_BY_ROWS_ENABLED")

    nomus_encryption_key: str = Field(default="", alias="NOMUS_ENCRYPTION_KEY")

    # Integracao com o Almox+ (estoque) -- ver docs/architecture/ALMOX_INTEGRATION.md. Default
    # desligado: sem segredo a conciliacao responde 503; sem URL nenhum webhook e enviado.
    almox_integration_secret: str = Field(default="", alias="ALMOX_INTEGRATION_SECRET")
    almox_webhook_url: str = Field(default="", alias="ALMOX_WEBHOOK_URL")

    # Login central no Almox+ (fusao, Fase 2). O segredo de servico permite agir como qualquer usuario:
    # e outro que o da integracao acima. _PREVIOUS so existe durante a troca do segredo.
    almox_internal_base_url: str = Field(default="", alias="ALMOX_INTERNAL_BASE_URL")
    almox_service_secret: str = Field(default="", alias="ALMOX_SERVICE_SECRET")
    almox_service_secret_previous: str = Field(default="", alias="ALMOX_SERVICE_SECRET_PREVIOUS")
    almox_login_enabled: bool = Field(default=False, alias="ALMOX_LOGIN_ENABLED")

    # Backup pre-deployment (Fase 05) -- ver api/app/backup/ e docs/architecture/BACKUP_PRE_DEPLOYMENT.md
    backup_dir: str = Field(default="backups/predeployment", alias="BACKUP_DIR")
    pg_dump_path: str = Field(default="pg_dump", alias="PG_DUMP_PATH")
    pg_restore_path: str = Field(default="pg_restore", alias="PG_RESTORE_PATH")
    backup_timeout_seconds: int = Field(default=900, ge=1, alias="BACKUP_TIMEOUT_SECONDS")
    backup_min_free_space_mb: int = Field(default=500, ge=0, alias="BACKUP_MIN_FREE_SPACE_MB")
    backup_lock_timeout_seconds: int = Field(default=1800, ge=1, alias="BACKUP_LOCK_TIMEOUT_SECONDS")
    backup_retention_keep_last_successful: int = Field(default=10, ge=1, alias="BACKUP_RETENTION_KEEP_LAST_SUCCESSFUL")
    backup_retention_minimum_age_days: int = Field(default=7, ge=0, alias="BACKUP_RETENTION_MINIMUM_AGE_DAYS")

    # Identidade de build da imagem Docker (Fase 07) -- preenchidos via ENV pelo
    # Dockerfile a partir de --build-arg (ver docs/architecture/DOCKER_RELEASE_IMAGES.md).
    # Nunca contem secret; ausencia (build local/dev) nao altera regra funcional alguma,
    # so aparece como "unknown"/vazio no log de startup e em /health/ready.
    build_commit_sha: str = Field(default="unknown", alias="BUILD_COMMIT_SHA")
    build_time_utc: str = Field(default="", alias="BUILD_TIME_UTC")

    # Rollback seguro do servidor (Fase 08) -- ver api/app/deployment/ e
    # docs/architecture/ROLLBACK_SEGURO.md. Nao reaproveita backup_lock_timeout_seconds
    # porque backup e deployment/rollback sao operacoes concorrentes independentes
    # (podem legitimamente rodar em paralelo com timeouts distintos).
    deployment_state_dir: str = Field(default="deployments/state", alias="DEPLOYMENT_STATE_DIR")
    deployment_lock_timeout_seconds: int = Field(default=1800, ge=1, alias="DEPLOYMENT_LOCK_TIMEOUT_SECONDS")
    deployment_container_name: str = Field(default="controle_producao_api", alias="DEPLOYMENT_CONTAINER_NAME")
    deployment_docker_network: str = Field(default="", alias="DEPLOYMENT_DOCKER_NETWORK")
    deployment_health_base_url: str = Field(default="http://127.0.0.1:8000", alias="DEPLOYMENT_HEALTH_BASE_URL")
    deployment_validation_timeout_seconds: float = Field(default=60.0, ge=1, alias="DEPLOYMENT_VALIDATION_TIMEOUT_SECONDS")

    # Servidor distribuidor de atualizacoes do Desktop (Fase 12) -- ver
    # api/app/updates/ e docs/architecture/UPDATE_DISTRIBUTION_SERVICE.md.
    # Repositorio persistente fora da camada gravavel efemera do container.
    update_repository_dir: str = Field(default="data/updates/desktop", alias="UPDATE_REPOSITORY_DIR")
    update_lock_timeout_seconds: int = Field(default=600, ge=1, alias="UPDATE_LOCK_TIMEOUT_SECONDS")
    update_download_grant_expire_seconds: int = Field(default=1800, ge=60, alias="UPDATE_DOWNLOAD_GRANT_EXPIRE_SECONDS")

    # Maintenance Mode (Fase 14) -- ver api/app/maintenance/ e
    # docs/architecture/MAINTENANCE_MODE.md. Estado de infraestrutura fora do
    # PostgreSQL operacional (Secao 8): precisa continuar legivel mesmo com o
    # banco indisponivel ou em migration, entao nunca compartilha diretorio
    # com algo que dependa do banco para existir.
    maintenance_state_dir: str = Field(default="data/system_state", alias="MAINTENANCE_STATE_DIR")
    maintenance_lock_timeout_seconds: int = Field(default=120, ge=1, alias="MAINTENANCE_LOCK_TIMEOUT_SECONDS")
    maintenance_default_retry_after_seconds: int = Field(default=30, ge=1, alias="MAINTENANCE_DEFAULT_RETRY_AFTER_SECONDS")

    # Auditoria de atualizacoes (Fase 16) -- ver api/app/audit/. Spool local
    # append-only fora do PostgreSQL (Secao 18/19): eventos criticos
    # (MAINTENANCE/DEPLOYMENT_FAILED) nunca podem se perder so porque o
    # banco estava indisponivel/em migration.
    audit_spool_dir: str = Field(default="data/audit_spool", alias="AUDIT_SPOOL_DIR")
    audit_drain_interval_seconds: float = Field(default=15.0, ge=1, alias="AUDIT_DRAIN_INTERVAL_SECONDS")
    audit_retention_debug_days: int = Field(default=7, ge=1, alias="AUDIT_RETENTION_DEBUG_DAYS")
    audit_retention_technical_days: int = Field(default=30, ge=1, alias="AUDIT_RETENTION_TECHNICAL_DAYS")
    audit_retention_audit_days: int = Field(default=730, ge=1, alias="AUDIT_RETENTION_AUDIT_DAYS")

    # Anexos do chat (Fase 1): raiz local controlada pela API. O banco guarda
    # apenas metadados/caminhos relativos; upload/download entram em fase futura.
    chat_storage_root: str = Field(default="data/storage", alias="CHAT_STORAGE_ROOT")
    chat_max_image_mb: int = Field(default=20, ge=1, alias="CHAT_MAX_IMAGE_MB")
    chat_max_document_mb: int = Field(default=50, ge=1, alias="CHAT_MAX_DOCUMENT_MB")
    chat_max_video_mb: int = Field(default=200, ge=1, alias="CHAT_MAX_VIDEO_MB")
    chat_max_attachments_per_message: int = Field(default=10, ge=1, alias="CHAT_MAX_ATTACHMENTS_PER_MESSAGE")
    chat_max_total_attachment_mb: int = Field(default=300, ge=1, alias="CHAT_MAX_TOTAL_ATTACHMENT_MB")
    chat_storage_min_free_mb: int = Field(default=0, ge=0, alias="CHAT_STORAGE_MIN_FREE_MB")
    chat_attachment_deleted_retention_days: int = Field(default=30, ge=1, alias="CHAT_ATTACHMENT_DELETED_RETENTION_DAYS")

    # Anexos de proposta (fotos de evidencia em acoes de producao/galvanizacao/
    # expedicao/fiscal/controle geral). Reusa o mesmo storage local do chat
    # (CHAT_STORAGE_ROOT), sob um namespace proprio ("proposals/").
    proposal_attachment_max_image_mb: int = Field(default=20, ge=1, alias="PROPOSAL_ATTACHMENT_MAX_IMAGE_MB")
    proposal_attachment_max_video_mb: int = Field(default=100, ge=1, alias="PROPOSAL_ATTACHMENT_MAX_VIDEO_MB")
    proposal_attachment_max_per_proposal: int = Field(default=30, ge=1, alias="PROPOSAL_ATTACHMENT_MAX_PER_PROPOSAL")

    # Notificacoes multicanal (Fase 10) -- ver api/app/modules/notifications/.
    # O canal e-mail so e ativado quando NOTIFICATIONS_EMAIL_ENABLED=true E
    # SMTP_HOST esta preenchido; sem isso o worker de entrega/digest nem sobe
    # (as NotificationDelivery de e-mail ficam registradas, mas nao sao enviadas).
    notifications_email_enabled: bool = Field(default=False, alias="NOTIFICATIONS_EMAIL_ENABLED")
    notifications_delivery_interval_seconds: float = Field(default=45.0, ge=5, alias="NOTIFICATIONS_DELIVERY_INTERVAL_SECONDS")
    notifications_digest_hour: int = Field(default=7, ge=0, le=23, alias="NOTIFICATIONS_DIGEST_HOUR")
    notifications_email_max_attempts: int = Field(default=5, ge=1, alias="NOTIFICATIONS_EMAIL_MAX_ATTEMPTS")
    # Relatorio diario em HTML (substitui o digest em texto quando ligado).
    # REDIRECT_TO: enquanto preenchido, so o relatorio global (superusuario) e
    # gerado e vai inteiro para este endereco -- ninguem mais recebe nada.
    notifications_daily_report_enabled: bool = Field(default=False, alias="NOTIFICATIONS_DAILY_REPORT_ENABLED")
    notifications_daily_report_redirect_to: str = Field(default="", alias="NOTIFICATIONS_DAILY_REPORT_REDIRECT_TO")
    # Retencao de dados de autenticacao (api/app/modules/auth/retention.py).
    # Sessoes ja EXPIRADAS e eventos de token (renovacao/reuso) sao apagados apos
    # estes prazos; logins, trocas de senha e acoes de negocio nunca sao apagados.
    auth_retention_enabled: bool = Field(default=True, alias="AUTH_RETENTION_ENABLED")
    auth_session_retention_days: int = Field(default=30, ge=7, alias="AUTH_SESSION_RETENTION_DAYS")
    security_token_event_retention_days: int = Field(default=30, ge=1, alias="SECURITY_TOKEN_EVENT_RETENTION_DAYS")
    auth_retention_interval_hours: float = Field(default=24.0, ge=1, alias="AUTH_RETENTION_INTERVAL_HOURS")
    smtp_host: str = Field(default="", alias="SMTP_HOST")
    smtp_port: int = Field(default=587, ge=1, le=65535, alias="SMTP_PORT")
    smtp_user: str = Field(default="", alias="SMTP_USER")
    smtp_password: str = Field(default="", alias="SMTP_PASSWORD")
    smtp_from: str = Field(default="", alias="SMTP_FROM")
    smtp_starttls: bool = Field(default=True, alias="SMTP_STARTTLS")
    smtp_timeout_seconds: float = Field(default=20.0, ge=1, alias="SMTP_TIMEOUT_SECONDS")

    model_config = SettingsConfigDict(
        env_file=str(Path(__file__).resolve().parents[2] / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
        # erro de configuracao vai para o log de subida: sem isto o pydantic imprime os valores
        hide_input_in_errors=True,
    )

    @model_validator(mode="after")
    def check_service_secrets(self) -> "Settings":
        for secret in (self.almox_service_secret, self.almox_service_secret_previous):
            if secret and (len(secret) < 32 or secret == self.almox_integration_secret):
                raise ValueError("ALMOX_SERVICE_SECRET(_PREVIOUS): minimo 32 caracteres e diferente de ALMOX_INTEGRATION_SECRET.")
        # sem destino ou sem segredo todo login daria 503: melhor nem subir
        if self.almox_login_enabled and (
            not self.almox_internal_base_url.startswith(("http://", "https://")) or not self.almox_service_secret
        ):
            raise ValueError("ALMOX_LOGIN_ENABLED exige ALMOX_INTERNAL_BASE_URL (http ou https) e ALMOX_SERVICE_SECRET.")
        return self

    @field_validator("api_log_level", mode="before")
    @classmethod
    def normalize_log_level(cls, value: str) -> str:
        level = str(value or "INFO").upper()
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        if level not in allowed:
            raise ValueError("API_LOG_LEVEL invalido.")
        return level

    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.cors_allowed_origins.split(",") if origin.strip()]

    @property
    def docs_enabled(self) -> bool:
        # Fail-closed: /docs, /redoc e /openapi.json so abrem em ambiente sabidamente de dev/teste;
        # qualquer outro APP_ENV ("prod", "staging", erro de digitacao) fecha.
        return self.app_env.strip().lower() in {"development", "dev", "test", "local"}

    @property
    def auth_ready(self) -> bool:
        return bool(self.secret_key and len(self.secret_key) >= 32)

    @property
    def nomus_encryption_ready(self) -> bool:
        return bool(self.nomus_encryption_key)

    @property
    def notifications_email_ready(self) -> bool:
        return bool(self.notifications_email_enabled and self.smtp_host and self.smtp_from)


@lru_cache
def get_settings() -> Settings:
    return Settings()
