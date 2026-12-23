"""
Servicio transversal de auditoría para certificados digitales:
- Entradas desde MyJCC (POST /certificados/procesar)
- Consumos salientes hacia CamerCloud (token OAuth2, consulta de certificados,
  creación de firma, ejecución de firma y descarga de PDF firmado).
"""

import contextvars
import json
import logging
import re
import uuid
from typing import Any, Dict, Optional

from app.constants import DEFAULT_CLIENT_ID
from app.core.database import get_client_connection

logger = logging.getLogger("auditoria_certificados")

CREATE_AUDITORIA_CERTIFICADOS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS `tn_tarjetavirtual_auditoria_certificados` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `client_id` int(11) NOT NULL DEFAULT 20001,
  `fecha_creacion` timestamp NULL DEFAULT current_timestamp(),
  `canal` varchar(40) NOT NULL,
  `operacion` varchar(80) NOT NULL,
  `numero_certificado` varchar(120) DEFAULT NULL,
  `tipo_persona` varchar(40) DEFAULT NULL,
  `endpoint` varchar(255) NOT NULL,
  `metodo` varchar(15) NOT NULL,
  `codigo_http` int(11) NOT NULL DEFAULT 200,
  `duracion_ms` int(11) DEFAULT NULL,
  `correlation_id` varchar(100) DEFAULT NULL,
  `signature_code` varchar(150) DEFAULT NULL,
  `url` varchar(500) NOT NULL,
  `parametros_peticion` longtext DEFAULT NULL,
  `cuerpo_respuesta_peticion` longtext DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_aud_cert_client_fecha` (`client_id`, `fecha_creacion`),
  KEY `idx_aud_cert_canal` (`canal`),
  KEY `idx_aud_cert_operacion` (`operacion`),
  KEY `idx_aud_cert_numero` (`numero_certificado`),
  KEY `idx_aud_cert_http` (`codigo_http`),
  KEY `idx_aud_cert_corr` (`correlation_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
"""

SENSITIVE_KEYS_RE = re.compile(
    r"^(authorization|access_token|refresh_token|client_secret|secret|password|bearer|api_key)$",
    re.IGNORECASE,
)
BINARY_B64_KEYS_RE = re.compile(
    r"^(bytesb64|documentb64|pdf_b64|pdf_bytes|firma_director)$",
    re.IGNORECASE,
)
BASE64_DATA_URI_RE = re.compile(r"^data:[^;]+;base64,", re.IGNORECASE)
MAX_JSON_STORAGE_CHARS = 65000

_ctx_correlation_id: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "cert_audit_correlation_id", default=None
)
_ctx_numero_certificado: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "cert_audit_numero_certificado", default=None
)
_ctx_tipo_persona: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "cert_audit_tipo_persona", default=None
)
_ctx_client_id: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar(
    "cert_audit_client_id", default=None
)

_table_ready_clients: set = set()


def set_audit_context(
    *,
    correlation_id: Optional[str] = None,
    numero_certificado: Optional[str] = None,
    tipo_persona: Optional[str] = None,
    client_id: Optional[int] = None,
) -> Dict[str, contextvars.Token]:
    corr = correlation_id or str(uuid.uuid4())
    return {
        "correlation_id": _ctx_correlation_id.set(corr),
        "numero_certificado": _ctx_numero_certificado.set(numero_certificado),
        "tipo_persona": _ctx_tipo_persona.set(tipo_persona),
        "client_id": _ctx_client_id.set(client_id),
    }


def reset_audit_context(tokens: Dict[str, contextvars.Token]) -> None:
    if not tokens:
        return
    if "correlation_id" in tokens:
        _ctx_correlation_id.reset(tokens["correlation_id"])
    if "numero_certificado" in tokens:
        _ctx_numero_certificado.reset(tokens["numero_certificado"])
    if "tipo_persona" in tokens:
        _ctx_tipo_persona.reset(tokens["tipo_persona"])
    if "client_id" in tokens:
        _ctx_client_id.reset(tokens["client_id"])


def get_current_correlation_id() -> str:
    return _ctx_correlation_id.get() or str(uuid.uuid4())


def get_current_numero_certificado() -> Optional[str]:
    return _ctx_numero_certificado.get()


def get_current_tipo_persona() -> Optional[str]:
    return _ctx_tipo_persona.get()


def get_current_client_id() -> Optional[int]:
    return _ctx_client_id.get()


def _sanitize_value(data: Any) -> Any:
    if data is None:
        return None
    if isinstance(data, dict):
        sanitized: Dict[str, Any] = {}
        for k, v in data.items():
            key_str = str(k)
            if SENSITIVE_KEYS_RE.match(key_str):
                sanitized[key_str] = "********************"
            elif BINARY_B64_KEYS_RE.match(key_str):
                if isinstance(v, (bytes, bytearray)):
                    size_kb = round(len(v) / 1024, 1)
                    sanitized[key_str] = f"[binario omitido - {size_kb} KB]"
                elif isinstance(v, str) and len(v) > 64:
                    size_kb = round((len(v) * 3 / 4) / 1024, 1)
                    sanitized[key_str] = f"[base64 omitido - ~{size_kb} KB]"
                else:
                    sanitized[key_str] = v
            else:
                sanitized[key_str] = _sanitize_value(v)
        return sanitized
    if isinstance(data, list):
        return [_sanitize_value(item) for item in data]
    if isinstance(data, (bytes, bytearray)):
        size_kb = round(len(data) / 1024, 1)
        return f"[binario omitido - {size_kb} KB]"
    if isinstance(data, str):
        if BASE64_DATA_URI_RE.match(data) and len(data) > 200:
            size_kb = round((len(data) * 3 / 4) / 1024, 1)
            return f"[base64 data-uri omitido - ~{size_kb} KB]"
        if len(data) > 8000:
            return data[:8000] + f"... [truncado, total {len(data)} caracteres]"
    return data


def _serialize_json(payload: Any) -> Optional[str]:
    if payload is None:
        return None
    try:
        sanitized = _sanitize_value(payload)
        raw = json.dumps(sanitized, ensure_ascii=False, default=str)
        if len(raw) > MAX_JSON_STORAGE_CHARS:
            return json.dumps(
                {
                    "_truncado": True,
                    "longitud_original": len(raw),
                    "vista_previa": raw[: MAX_JSON_STORAGE_CHARS - 200],
                },
                ensure_ascii=False,
            )
        return raw
    except Exception as exc:
        logger.warning("[AuditoriaCertificados] No se pudo serializar payload: %s", exc)
        return None


async def _ensure_table(conn, cid: int) -> None:
    if cid in _table_ready_clients:
        return
    async with conn.cursor() as cursor:
        await cursor.execute(CREATE_AUDITORIA_CERTIFICADOS_TABLE_SQL)
        await conn.commit()
    _table_ready_clients.add(cid)


async def registrar_auditoria_certificado(
    *,
    canal: str,
    operacion: str,
    metodo: str,
    endpoint: str,
    url: str,
    codigo_http: int,
    duracion_ms: Optional[int] = None,
    numero_certificado: Optional[str] = None,
    tipo_persona: Optional[str] = None,
    correlation_id: Optional[str] = None,
    signature_code: Optional[str] = None,
    parametros_peticion: Any = None,
    cuerpo_respuesta_peticion: Any = None,
    client_id: Optional[int] = None,
) -> None:
    cid = client_id or get_current_client_id() or DEFAULT_CLIENT_ID
    corr = correlation_id or get_current_correlation_id()
    n_cert = numero_certificado if numero_certificado is not None else get_current_numero_certificado()
    t_pers = tipo_persona if tipo_persona is not None else get_current_tipo_persona()

    req_json = _serialize_json(parametros_peticion)
    res_json = _serialize_json(cuerpo_respuesta_peticion)

    conn = None
    try:
        conn = await get_client_connection(cid)
        await _ensure_table(conn, cid)
        async with conn.cursor() as cursor:
            await cursor.execute(
                """
                INSERT INTO tn_tarjetavirtual_auditoria_certificados (
                    client_id,
                    canal,
                    operacion,
                    numero_certificado,
                    tipo_persona,
                    endpoint,
                    metodo,
                    codigo_http,
                    duracion_ms,
                    correlation_id,
                    signature_code,
                    url,
                    parametros_peticion,
                    cuerpo_respuesta_peticion
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    cid,
                    str(canal or "MYJCC_IN")[:40],
                    str(operacion or "otro")[:80],
                    str(n_cert).strip()[:120] if n_cert else None,
                    str(t_pers).strip().lower()[:40] if t_pers else None,
                    str(endpoint or "")[:255],
                    str(metodo or "POST").upper()[:15],
                    int(codigo_http or 0),
                    int(duracion_ms) if duracion_ms is not None else None,
                    str(corr)[:100] if corr else None,
                    str(signature_code).strip()[:150] if signature_code else None,
                    str(url or "")[:500],
                    req_json,
                    res_json,
                ),
            )
            await conn.commit()
    except Exception as exc:
        logger.warning(
            "[AuditoriaCertificados] Error registrando auditoría (%s / %s): %s",
            canal,
            operacion,
            exc,
        )
    finally:
        if conn is not None:
            conn.close()
