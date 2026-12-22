import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse

from app.constants import APP_ENV, DEFAULT_CLIENT_ID
from app.core.crypto import decrypt_config_value, encrypt_config_value, is_encrypted_config_value
from app.core.database import get_client_connection

logger = logging.getLogger("db_config")

_CACHE_TTL_SECONDS = 300.0
_cache: Dict[Tuple[int, str], Tuple[float, Optional[str]]] = {}

_DEFAULT_LOCAL_DOMINIO = "https://local-jcc.nexura.com.co"
_DEFAULT_REMOTE_DOMINIO = "https://preproduccion9-jcc.nexura.com.co"
_DEFAULT_PROD_DOMINIO = "https://jccdigital.jcc.gov.co"
_DEFAULT_OFFICIAL_JCC_API_URL = "https://apitarjetas.jcc.gov.co"

DEV_EMAILS_CONFIG_VAR = "CORREOS_DESARROLLO"
_EMAIL_RE = re.compile(r"^[^@\s;]+@[^@\s;]+\.[^@\s;]+$")
_VAR_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{2,100}$")


def _default_dominio() -> str:
    if APP_ENV == "local":
        return _DEFAULT_LOCAL_DOMINIO
    if APP_ENV in ("production", "prod"):
        return _DEFAULT_PROD_DOMINIO
    return _DEFAULT_REMOTE_DOMINIO


def _normalize_base_url(raw: Optional[str], fallback: str) -> str:
    val = (raw or "").strip().rstrip("/")
    if not val:
        return fallback.rstrip("/")
    if not val.startswith(("http://", "https://")):
        val = f"https://{val}"
    return val.rstrip("/")


async def preload_config_cache(client_id: Optional[int] = None) -> int:
    """
    Precarga en memoria todas las variables activas de `tn_tarjetavirtual_config`
    en una sola consulta SQL (usado al iniciar la aplicación).
    """
    cid_raw = client_id or DEFAULT_CLIENT_ID
    if not cid_raw:
        return 0
    cid = int(cid_raw)
    now = time.monotonic()
    loaded = 0
    conn = None
    try:
        conn = await get_client_connection(cid)
        async with conn.cursor() as cursor:
            await cursor.execute(
                """
                SELECT variable, valor
                FROM tn_tarjetavirtual_config
                WHERE activo = 1
                """
            )
            rows = await cursor.fetchall()
            for var_name, raw_val in rows or []:
                if not var_name:
                    continue
                val_str = decrypt_config_value(raw_val)
                _cache[(cid, str(var_name).strip())] = (
                    now + _CACHE_TTL_SECONDS,
                    val_str,
                )
                loaded += 1
    except Exception as e:
        logger.warning("[db_config] No se pudo precargar tn_tarjetavirtual_config: %s", e)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return loaded


def get_cached_config_var(
    variable: str,
    client_id: Optional[int] = None,
    default: Optional[str] = None,
) -> Optional[str]:
    """
    Lectura síncrona desde la caché en memoria (para flujos síncronos como generación de PDF).
    """
    cid_raw = client_id or DEFAULT_CLIENT_ID
    if cid_raw:
        cid = int(cid_raw)
        entry = _cache.get((cid, variable))
        if entry and entry[1] is not None:
            return entry[1]
    env_val = os.getenv(variable)
    if env_val is not None and env_val.strip() != "":
        return env_val.strip()
    return default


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
    cid_raw = client_id or DEFAULT_CLIENT_ID
    if not cid_raw:
        env_val = os.getenv(variable)
        if env_val is not None and env_val.strip() != "":
            return env_val.strip()
        return default
    cid = int(cid_raw)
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
                WHERE variable = %s AND activo = 1
                LIMIT 1
                """,
                (variable,),
            )
            row = await cursor.fetchone()
            if row and row[0] is not None:
                val = decrypt_config_value(row[0])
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


async def get_config_secret(
    variable: str,
    client_id: Optional[int] = None,
    use_cache: bool = True,
) -> Optional[str]:
    """
    Obtiene un secreto desde `tn_tarjetavirtual_config` (descifrado automáticamente si usa `enc:v2:`).
    NO hace fallback a variables de entorno (`.env`) para evitar secretos expuestos fuera de BD.
    """
    cid_raw = client_id or DEFAULT_CLIENT_ID
    if not cid_raw:
        return None
    cid = int(cid_raw)
    key = (cid, variable)
    now = time.monotonic()

    if use_cache and key in _cache:
        exp, cached_val = _cache[key]
        if now < exp:
            return cached_val

    val: Optional[str] = None
    conn = None
    try:
        conn = await get_client_connection(cid)
        async with conn.cursor() as cursor:
            await cursor.execute(
                """
                SELECT valor
                FROM tn_tarjetavirtual_config
                WHERE variable = %s AND activo = 1
                LIMIT 1
                """,
                (variable,),
            )
            row = await cursor.fetchone()
            if row and row[0] is not None:
                val = decrypt_config_value(row[0])
    except Exception as e:
        logger.warning("[db_config] No se pudo leer secreto '%s' desde tn_tarjetavirtual_config: %s", variable, e)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    _cache[key] = (now + _CACHE_TTL_SECONDS, val)
    return val


async def get_config_bool(
    variable: str,
    client_id: Optional[int] = None,
    default: bool = False,
    use_cache: bool = True,
) -> bool:
    raw = await get_config_var(variable, client_id=client_id, default=None, use_cache=use_cache)
    if raw is None:
        return default
    return str(raw).strip().lower() in ("true", "1", "yes", "si", "on")


async def get_config_int(
    variable: str,
    client_id: Optional[int] = None,
    default: int = 0,
    use_cache: bool = True,
) -> int:
    raw = await get_config_var(variable, client_id=client_id, default=None, use_cache=use_cache)
    if raw is None:
        return default
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return default


async def get_dominio(client_id: Optional[int] = None) -> str:
    """Retorna el dominio base canónico de la plataforma desde `tn_tarjetavirtual_config` (`DOMINIO`)."""
    raw = await get_config_var("DOMINIO", client_id=client_id, default=_default_dominio())
    return _normalize_base_url(raw, _default_dominio())


def get_dominio_cached(client_id: Optional[int] = None) -> str:
    """Versión síncrona (desde caché) del dominio base canónico de la plataforma."""
    raw = get_cached_config_var("DOMINIO", client_id=client_id, default=_default_dominio())
    return _normalize_base_url(raw, _default_dominio())


def get_dominio_host(dominio: str) -> str:
    """Extrae el hostname (sin esquema ni puerto) de una URL de dominio."""
    parsed = urlparse(_normalize_base_url(dominio, _default_dominio()))
    return (parsed.hostname or "").strip()


async def get_php_bridge_url(client_id: Optional[int] = None) -> Tuple[str, Optional[str]]:
    """
    Resuelve la URL base del puente PHP NX9 (`/api/TarjetasDigitales`) y el header `Host` requerido.
    - En `APP_ENV == "local"`: usa `http://host.docker.internal/api/TarjetasDigitales` con `Host` derivado de `DOMINIO`.
    - En otros entornos: usa `{DOMINIO}/api/TarjetasDigitales` directamente.
    """
    dominio = await get_dominio(client_id=client_id)
    if APP_ENV == "local":
        return "http://host.docker.internal/api/TarjetasDigitales", get_dominio_host(dominio)
    return f"{dominio}/api/TarjetasDigitales", None


async def get_php_bridge_secret(client_id: Optional[int] = None) -> str:
    """
    Retorna el secreto compartido `NX9_BRIDGE_SECRET` desde `tn_tarjetavirtual_config`
    para autenticar peticiones hacia `/api/TarjetasDigitales/*` con el header `X-Bridge-Secret`.
    """
    return (await get_config_secret("NX9_BRIDGE_SECRET", client_id=client_id) or "").strip()


async def get_config_json(
    variable: str,
    client_id: Optional[int] = None,
    default: Optional[Dict[str, Any]] = None,
    use_cache: bool = True,
) -> Dict[str, Any]:
    """
    Lee una variable JSON agrupada por dominio desde `tn_tarjetavirtual_config`
    y la fusiona sobre `default` para garantizar que todas las claves esperadas existan.
    """
    base: Dict[str, Any] = dict(default or {})
    raw = await get_config_var(variable, client_id=client_id, default=None, use_cache=use_cache)
    if not raw:
        return base
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            base.update(parsed)
    except Exception as e:
        logger.warning("[db_config] JSON inválido en '%s' de tn_tarjetavirtual_config: %s", variable, e)
    return base


async def get_otp_config(client_id: Optional[int] = None) -> Dict[str, Any]:
    cfg = await get_config_json(
        "OTP_CONFIG",
        client_id=client_id,
        default={
            "base_url": "https://preproduccion-microservicios.nexura.com",
            "auth_name": "otpjcc",
            "time_validate": 5,
            "blocking_attempts": 10,
            "simulation_mode": False,
        },
    )
    return {
        "base_url": str(cfg.get("base_url") or "https://preproduccion-microservicios.nexura.com").strip().rstrip("/"),
        "auth_name": str(cfg.get("auth_name") or "otpjcc").strip(),
        "time_validate": int(cfg.get("time_validate") or 5),
        "blocking_attempts": int(cfg.get("blocking_attempts") or 10),
        "simulation_mode": str(cfg.get("simulation_mode", False)).strip().lower() in ("true", "1", "yes", "si"),
    }


async def get_auth_config(client_id: Optional[int] = None) -> Dict[str, Any]:
    cfg = await get_config_json(
        "AUTH_CONFIG",
        client_id=client_id,
        default={
            "module_name": "TarjetasDigitales",
            "cache_ttl_seconds": 60,
        },
    )
    return {
        "module_name": str(cfg.get("module_name") or "TarjetasDigitales").strip(),
        "cache_ttl_seconds": int(cfg.get("cache_ttl_seconds") or 60),
    }


async def get_camercloud_config(client_id: Optional[int] = None) -> Dict[str, Any]:
    cfg = await get_config_json(
        "CAMERCLOUD_CONFIG",
        client_id=client_id,
        default={
            "enabled": True,
            "base_url": "https://camercloud.camerfirma.com/fortress",
            "client_id": "CAMERFIRMACOLOMBIACAMERCLOUD",
            "redirect_uri": "*",
            "timeout_seconds": 30,
            "fallback_unsigned": True,
        },
    )
    return {
        "enabled": str(cfg.get("enabled", True)).strip().lower() in ("true", "1", "yes", "si"),
        "base_url": str(cfg.get("base_url") or "https://camercloud.camerfirma.com/fortress").strip().rstrip("/"),
        "client_id": str(cfg.get("client_id") or "CAMERFIRMACOLOMBIACAMERCLOUD").strip(),
        "redirect_uri": str(cfg.get("redirect_uri") or "*").strip() or "*",
        "timeout_seconds": int(cfg.get("timeout_seconds") or 30),
        "fallback_unsigned": str(cfg.get("fallback_unsigned", True)).strip().lower() in ("true", "1", "yes", "si"),
    }


async def get_certificados_config(client_id: Optional[int] = None) -> Dict[str, Any]:
    cfg = await get_config_json(
        "CERTIFICADOS_CONFIG",
        client_id=client_id,
        default={
            "allow_expired_download": True,
            "vigencia_meses": 3,
            "require_onac_signature": False,
        },
    )
    return {
        "allow_expired_download": str(cfg.get("allow_expired_download", True)).strip().lower() in ("true", "1", "yes", "si"),
        "vigencia_meses": int(cfg.get("vigencia_meses") or 3),
        "require_onac_signature": str(cfg.get("require_onac_signature", False)).strip().lower() in ("true", "1", "yes", "si"),
    }


async def get_jcc_api_base_url(client_id: Optional[int] = None) -> Tuple[str, Optional[str]]:
    """
    Resuelve el destino para consultas a la API JCC según `JCC_API_CONFIG` en `tn_tarjetavirtual_config`:
    - `use_php_vpn_bridge = true`: puente PHP NX9 (`get_php_bridge_url`).
    - `use_php_vpn_bridge = false`: conexión directa a `official_api_url`.
    """
    jcc_cfg = await get_config_json(
        "JCC_API_CONFIG",
        client_id=client_id,
        default={
            "use_php_vpn_bridge": True,
            "official_api_url": _DEFAULT_OFFICIAL_JCC_API_URL,
        },
    )
    use_bridge = str(jcc_cfg.get("use_php_vpn_bridge", True)).strip().lower() in ("true", "1", "yes", "si")
    if use_bridge:
        return await get_php_bridge_url(client_id=client_id)
    official_url = str(jcc_cfg.get("official_api_url") or _DEFAULT_OFFICIAL_JCC_API_URL)
    return _normalize_base_url(official_url, _DEFAULT_OFFICIAL_JCC_API_URL), None


async def get_public_cert_verify_url(client_id: Optional[int] = None) -> str:
    dominio = await get_dominio(client_id=client_id)
    return f"{dominio}/tarjetas-digitales/certificados/verificar"


def get_public_cert_verify_url_cached(client_id: Optional[int] = None) -> str:
    dominio = get_dominio_cached(client_id=client_id)
    return f"{dominio}/tarjetas-digitales/certificados/verificar"


def get_public_tarjeta_verify_url_cached(client_id: Optional[int] = None) -> str:
    dominio = get_dominio_cached(client_id=client_id)
    return f"{dominio}/tarjetas-digitales/verificar"


def clear_config_cache(variable: Optional[str] = None) -> None:
    if variable is None:
        _cache.clear()
        return
    for k in list(_cache.keys()):
        if k[1] == variable:
            _cache.pop(k, None)


def parse_dev_emails(raw_value: Optional[str]) -> List[str]:
    """Normaliza una lista de correos separados por `;` en minúsculas sin duplicados."""
    if not raw_value:
        return []
    seen: Set[str] = set()
    result: List[str] = []
    for part in str(raw_value).split(";"):
        email = part.strip().lower()
        if email and email not in seen:
            seen.add(email)
            result.append(email)
    return result


async def get_dev_emails(
    client_id: Optional[int] = None,
    use_cache: bool = True,
) -> Set[str]:
    """
    Obtiene estrictamente desde `tn_tarjetavirtual_config` (`CORREOS_DESARROLLO`, `activo = 1`)
    el conjunto de correos autorizados para paneles de desarrollo.
    Sin fallback en código ni variables de entorno: si no existe en BD, retorna conjunto vacío.
    """
    cid_raw = client_id or DEFAULT_CLIENT_ID
    if not cid_raw:
        return set()
    cid = int(cid_raw)
    key = (cid, DEV_EMAILS_CONFIG_VAR)
    now = time.monotonic()

    if use_cache and key in _cache:
        exp, cached_val = _cache[key]
        if now < exp:
            return set(parse_dev_emails(cached_val))

    val: Optional[str] = None
    conn = None
    try:
        conn = await get_client_connection(cid)
        async with conn.cursor() as cursor:
            await cursor.execute(
                """
                SELECT valor
                FROM tn_tarjetavirtual_config
                WHERE variable = %s AND activo = 1
                LIMIT 1
                """,
                (DEV_EMAILS_CONFIG_VAR,),
            )
            row = await cursor.fetchone()
            if row and row[0] is not None:
                val = decrypt_config_value(row[0])
    except Exception as e:
        logger.warning("[db_config] No se pudo leer %s desde tn_tarjetavirtual_config: %s", DEV_EMAILS_CONFIG_VAR, e)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    _cache[key] = (now + _CACHE_TTL_SECONDS, val)
    return set(parse_dev_emails(val))


async def is_dev_email(
    email: Optional[str],
    client_id: Optional[int] = None,
) -> bool:
    normalized = (email or "").strip().lower()
    if not normalized:
        return False
    allowed = await get_dev_emails(client_id=client_id)
    return normalized in allowed


async def list_system_config_vars(client_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """
    Lista todas las variables de `tn_tarjetavirtual_config` para el panel administrativo
    de desarrollo. Los valores cifrados (`enc:v2:`) nunca se exponen en texto plano.
    """
    cid = int(client_id or DEFAULT_CLIENT_ID)
    conn = None
    items: List[Dict[str, Any]] = []
    try:
        conn = await get_client_connection(cid)
        async with conn.cursor() as cursor:
            await cursor.execute(
                """
                SELECT variable, valor, activo
                FROM tn_tarjetavirtual_config
                ORDER BY variable ASC
                """
            )
            rows = await cursor.fetchall()
            for var_name, raw_val, activo in rows or []:
                if not var_name:
                    continue
                encrypted = is_encrypted_config_value(raw_val)
                items.append(
                    {
                        "variable": str(var_name).strip(),
                        "valor": "" if encrypted else str(raw_val or ""),
                        "activo": bool(activo),
                        "is_encrypted": encrypted,
                    }
                )
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return items


async def upsert_system_config_var(
    variable: str,
    valor: Optional[str],
    activo: bool = True,
    encrypt: bool = False,
    keep_existing_secret: bool = False,
    client_id: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Crea o actualiza una variable en `tn_tarjetavirtual_config` e invalida la caché en memoria.
    """
    var_name = (variable or "").strip()
    if not _VAR_NAME_RE.match(var_name):
        raise ValueError(
            "El nombre de la variable debe tener entre 2 y 100 caracteres (letras, números, '_', '-' o '.')."
        )

    raw_input = "" if valor is None else str(valor).strip()

    if var_name == DEV_EMAILS_CONFIG_VAR:
        if not activo:
            raise ValueError(f"La variable {DEV_EMAILS_CONFIG_VAR} debe permanecer activa.")
        emails = parse_dev_emails(raw_input)
        if not emails:
            raise ValueError(f"Debe registrar al menos un correo autorizado en {DEV_EMAILS_CONFIG_VAR}.")
        invalid = [e for e in emails if not _EMAIL_RE.match(e)]
        if invalid:
            raise ValueError(f"Formato de correo inválido: {', '.join(invalid)}.")
        raw_input = ";".join(emails)
        encrypt = False

    cid = int(client_id or DEFAULT_CLIENT_ID)
    conn = None
    try:
        conn = await get_client_connection(cid)
        async with conn.cursor() as cursor:
            await cursor.execute(
                """
                SELECT valor
                FROM tn_tarjetavirtual_config
                WHERE variable = %s
                LIMIT 1
                """,
                (var_name,),
            )
            existing_row = await cursor.fetchone()
            exists = existing_row is not None
            existing_val = existing_row[0] if exists else None
            existing_encrypted = is_encrypted_config_value(existing_val)

            if exists and existing_encrypted and keep_existing_secret and not raw_input:
                stored_val = str(existing_val)
                final_encrypted = True
            else:
                should_encrypt = bool(encrypt or (existing_encrypted and var_name != DEV_EMAILS_CONFIG_VAR))
                if should_encrypt:
                    if not raw_input:
                        raise ValueError("Debe ingresar un valor para guardar una variable cifrada.")
                    stored_val = encrypt_config_value(raw_input)
                    final_encrypted = True
                else:
                    stored_val = raw_input
                    final_encrypted = is_encrypted_config_value(stored_val)

            activo_int = 1 if activo else 0
            if exists:
                await cursor.execute(
                    """
                    UPDATE tn_tarjetavirtual_config
                    SET valor = %s, activo = %s
                    WHERE variable = %s
                    """,
                    (stored_val, activo_int, var_name),
                )
            else:
                await cursor.execute(
                    """
                    INSERT INTO tn_tarjetavirtual_config (variable, valor, activo)
                    VALUES (%s, %s, %s)
                    """,
                    (var_name, stored_val, activo_int),
                )
            await conn.commit()
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    clear_config_cache(var_name)
    return {
        "variable": var_name,
        "valor": "" if final_encrypted else stored_val,
        "activo": bool(activo),
        "is_encrypted": final_encrypted,
    }
