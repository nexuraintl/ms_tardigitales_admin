import logging
import os
import time
from typing import Dict, Optional, Tuple
from app.core.database import get_client_connection
from app.constants import DEFAULT_CLIENT_ID

logger = logging.getLogger("db_config")

_CACHE_TTL_SECONDS = 300.0
_cache: Dict[Tuple[int, str], Tuple[float, Optional[str]]] = {}


async def get_config_var(
    variable: str,
    client_id: Optional[int] = None,
    default: Optional[str] = None,
    use_cache: bool = True,
) -> Optional[str]:
    """
    Obtiene una variable de configuración desde `tn_tarjetavirtual_config` (por client_id y variable).
    Si no existe en BD o falla la consulta, hace fallback a variable de entorno (`os.getenv`) y luego a `default`.
    """
    cid = int(client_id or DEFAULT_CLIENT_ID)
    key = (cid, variable)
    now = time.monotonic()

    if use_cache and key in _cache:
        exp, cached_val = _cache[key]
        if now < exp:
            return cached_val if cached_val is not None else (os.getenv(variable) or default)

    val: Optional[str] = None
    conn = None
    try:
        conn = await get_client_connection(cid)
        async with conn.cursor() as cursor:
            await cursor.execute(
                """
                SELECT valor
                FROM tn_tarjetavirtual_config
                WHERE variable = %s AND activo = 1 AND client_id IN (%s, 0)
                ORDER BY (client_id = %s) DESC
                LIMIT 1
                """,
                (variable, cid, cid),
            )
            row = await cursor.fetchone()
            if row and row[0] is not None:
                raw = str(row[0]).strip()
                val = raw if raw != "" else None
    except Exception as e:
        logger.warning("[db_config] No se pudo leer variable '%s' desde tn_tarjetavirtual_config: %s", variable, e)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    _cache[key] = (now + _CACHE_TTL_SECONDS, val)
    if val is not None:
        return val
    env_val = os.getenv(variable)
    if env_val is not None and env_val.strip() != "":
        return env_val.strip()
    return default


def clear_config_cache(variable: Optional[str] = None) -> None:
    if variable is None:
        _cache.clear()
        return
    for k in list(_cache.keys()):
        if k[1] == variable:
            _cache.pop(k, None)
