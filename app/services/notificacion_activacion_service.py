import logging
import io
import base64
import socket
import qrcode
import httpx
from typing import Dict, Any, Optional, Tuple
from app.core.db_config import get_php_bridge_secret, get_php_bridge_url

logger = logging.getLogger("notificacion_activacion")


def generar_qr_base64(hash_sha256: str) -> str:
    """
    Genera el código QR canónico que codifica el hash SHA-256 de la tarjeta
    y lo retorna en Base64 puro (sin prefijo `data:image/png;base64,` para evitar bloqueos WAF).
    """
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=2
    )
    qr.add_data(str(hash_sha256).strip())
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


async def resolver_url_puente_nx9(client_id: Optional[int] = None) -> Tuple[str, Optional[str]]:
    """
    Resuelve la URL base del puente de TarjetasDigitales en NX9 desde `tn_tarjetavirtual_config` (`DOMINIO`),
    adaptándose tanto dentro de contenedores Docker (host.docker.internal) como en ejecuciones
    locales directas de Windows/Laragon (127.0.0.1).
    """
    bridge_base, host_header = await get_php_bridge_url(client_id=client_id)
    if "host.docker.internal" in bridge_base:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(0.5)
            s.connect(("host.docker.internal", 80))
            s.close()
        except Exception:
            bridge_base = bridge_base.replace("host.docker.internal", "127.0.0.1")

    return bridge_base, host_header


def _es_primera_vez(tipo_asociado: Optional[str]) -> bool:
    """
    Determina si el tipo_asociado en BD corresponde a Primera vez (contador o sociedad).
    Los demás casos (duplicado, modificación, sustitución, renovación, etc.) retornan False.
    """
    raw = str(tipo_asociado or "").strip()
    if not raw:
        return True
    norm = (
        raw.lower()
        .replace("á", "a")
        .replace("é", "e")
        .replace("í", "i")
        .replace("ó", "o")
        .replace("ú", "u")
        .replace(" ", "")
        .replace("_", "")
        .replace("-", "")
    )
    return norm.startswith("primeravez")


async def despachar_correo_activacion(
    correo: str,
    nombre: str,
    hash_sha256: str,
    tipo_asociado: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Genera el QR del hash y despacha la petición al endpoint de NX9:
    POST /api/TarjetasDigitales/enviarActivacion
    (El endpoint toma el correo_control directamente de sx_vars del módulo TarjetasDigitales en NX9).
    """
    if not correo or "@" not in correo:
        logger.warning(f"[NotificacionActivacion] Correo inválido '{correo}', se omite despacho.")
        return {"status": "omitted", "reason": "invalid_email"}

    if not hash_sha256:
        logger.warning(f"[NotificacionActivacion] Hash vacío para '{nombre}', se omite despacho.")
        return {"status": "omitted", "reason": "empty_hash"}

    qr_base64 = generar_qr_base64(hash_sha256)
    bridge_base, host_header = await resolver_url_puente_nx9()
    url_enviar_activacion = f"{bridge_base}/enviarActivacion"

    headers_bridge = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    }
    if host_header:
        headers_bridge["Host"] = host_header
    bridge_secret = await get_php_bridge_secret()
    if bridge_secret:
        headers_bridge["X-Bridge-Secret"] = bridge_secret

    payload = {
        "correo": correo.strip(),
        "nombre": nombre.strip() if nombre else "Usuario",
        "qr_base64": qr_base64,
        "tipo_asociado": str(tipo_asociado or "").strip(),
        "es_primera_vez": _es_primera_vez(tipo_asociado),
    }

    try:
        logger.info(f"[NotificacionActivacion] Despachando correo de activación a puente NX9: {url_enviar_activacion} (Destino real: {correo})...")
        async with httpx.AsyncClient(timeout=20.0, verify=False) as client:
            resp = await client.post(url_enviar_activacion, json=payload, headers=headers_bridge)
            if resp.status_code == 200:
                data = resp.json()
                logger.info(
                    f"[NotificacionActivacion] Correo activación despachado con éxito -> Destino: {data.get('destinatario')} "
                    f"(Original: {data.get('correo_original')}, Controlado: {data.get('es_controlado')})"
                )
                return data
            else:
                logger.warning(f"[NotificacionActivacion] NX9 retornó HTTP {resp.status_code}: {resp.text}")
                return {"status": "error", "code": resp.status_code, "text": resp.text}
    except Exception as e:
        logger.error(f"[NotificacionActivacion] Excepción al enviar correo de activación: {e!r}")
        return {"status": "error", "message": repr(e)}


async def despachar_correo_constancia_activacion(
    correo: str,
    nombre: str,
    pdf_bytes: bytes,
    filename: str = "constancia_activacion.pdf",
    numero_soporte: str = "",
) -> Dict[str, Any]:
    """
    Envía por correo el PDF de la constancia de activación al titular (contador o sociedad)
    cuando su tarjeta pasa de estado Emitida a Activa, a través del puente NX9:
    POST /api/TarjetasDigitales/enviarConstanciaActivacion
    """
    if not correo or "@" not in correo:
        logger.warning(f"[NotificacionActivacion] Correo inválido '{correo}', se omite envío de constancia.")
        return {"status": "omitted", "reason": "invalid_email"}

    if not pdf_bytes:
        logger.warning(f"[NotificacionActivacion] PDF vacío para '{nombre}', se omite envío de constancia.")
        return {"status": "omitted", "reason": "empty_pdf"}

    pdf_base64 = base64.b64encode(pdf_bytes).decode("ascii")
    bridge_base, host_header = await resolver_url_puente_nx9()
    url_enviar = f"{bridge_base}/enviarConstanciaActivacion"

    headers_bridge = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    }
    if host_header:
        headers_bridge["Host"] = host_header
    bridge_secret = await get_php_bridge_secret()
    if bridge_secret:
        headers_bridge["X-Bridge-Secret"] = bridge_secret

    payload = {
        "correo": correo.strip(),
        "nombre": nombre.strip() if nombre else "Titular",
        "pdf_base64": pdf_base64,
        "filename": filename or "constancia_activacion.pdf",
        "numero_soporte": numero_soporte or "",
    }

    try:
        logger.info(f"[NotificacionActivacion] Despachando constancia de activación a puente NX9: {url_enviar} (Destino: {correo})...")
        async with httpx.AsyncClient(timeout=25.0, verify=False) as client:
            resp = await client.post(url_enviar, json=payload, headers=headers_bridge)
            if resp.status_code == 200:
                return resp.json()
            logger.warning(f"[NotificacionActivacion] NX9 retornó HTTP {resp.status_code} en constancia: {resp.text}")
            return {"status": "error", "code": resp.status_code, "text": resp.text}
    except Exception as e:
        logger.error(f"[NotificacionActivacion] Excepción al enviar constancia de activación: {e!r}")
        return {"status": "error", "message": repr(e)}
