import os
from enum import StrEnum


class TipoTarjeta(StrEnum):
    CONTADORES = "contadores"
    SOCIEDADES = "sociedades"


DEFAULT_PAGE_SIZE = 10
MAX_PAGE_SIZE = 100

# =============================================================================
# IDENTIFICADORES DE ENTIDAD (BOOTSTRAP DE CONEXIÓN Y CORE AUTH)
# - DEFAULT_CLIENT_ID (20001): BD de negocio (tablas tn_tarjetavirtual_*).
# - AUTH_CLIENT_ID (20060): ID de cliente para permisos en Core Auth (en el futuro se unificará con DEFAULT_CLIENT_ID).
# =============================================================================
DEFAULT_CLIENT_ID: int = 20001
AUTH_CLIENT_ID: int = 20060

# =============================================================================
# ENTORNO DE EJECUCIÓN (local | development | preproduccion | production)
# Todas las configuraciones operativas y secretos viven en `tn_tarjetavirtual_config` (`app.core.db_config`).
# =============================================================================
APP_ENV: str = os.getenv("APP_ENV", "development").lower().strip()

# =============================================================================
# SEGURIDAD CRIPTOGRÁFICA Y GENERACIÓN DE HASHES (UAE JCC)
# Semilla estática fija (no depende de .env ni se pierde en CI/CD)
# =============================================================================
CARD_SECURITY_SALT: str = "JCC_TARDIGITALES_SECURE_SALT_KEY_2026_NEXURA"
