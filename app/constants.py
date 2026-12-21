import os
from enum import StrEnum
from typing import Optional


class TipoTarjeta(StrEnum):
    CONTADORES = "contadores"
    SOCIEDADES = "sociedades"


DEFAULT_PAGE_SIZE = 10
MAX_PAGE_SIZE = 100


def _load_env_client_id() -> Optional[int]:
    raw = (os.getenv("DB_GESTION_CLIENT_ID") or os.getenv("CLIENT_ID") or "").strip()
    if not raw:
        return None
    try:
        val = int(raw)
        return val if val > 0 else None
    except ValueError:
        return None


# =============================================================================
# IDENTIFICADOR DE ENTIDAD (INYECTADO POR VARIABLE DE ENTORNO — SIN QUEMAR)
# Lee DB_GESTION_CLIENT_ID (o CLIENT_ID) desde el entorno del servicio (Cloud Run / Docker).
# Negocio y Core Auth utilizan el mismo client_id unificado.
# =============================================================================
DEFAULT_CLIENT_ID: Optional[int] = _load_env_client_id()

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
