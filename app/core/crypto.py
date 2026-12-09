import base64
import hashlib
import logging
import os
from typing import Optional

from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.constants import CARD_SECURITY_SALT

logger = logging.getLogger("app.core.crypto")

CONFIG_ENC_PREFIX = "enc:v2:"
_GCM_NONCE_SIZE = 12

_FERNET_INSTANCE: Optional[Fernet] = None
_CONFIG_AESGCM_INSTANCE: Optional[AESGCM] = None


def _get_fernet() -> Fernet:
    global _FERNET_INSTANCE
    if _FERNET_INSTANCE is None:
        digest = hashlib.sha256(
            f"{CARD_SECURITY_SALT}:CERT_FIRMA_V1".encode("utf-8")
        ).digest()
        key = base64.urlsafe_b64encode(digest)
        _FERNET_INSTANCE = Fernet(key)
    return _FERNET_INSTANCE


def _get_config_aesgcm() -> AESGCM:
    """
    Deriva una clave simétrica de 256 bits mediante HKDF-SHA256 con dominio dedicado
    (`TN_CONFIG_SECRET_V1`) para cifrado autenticado reversible AES-256-GCM de secretos
    almacenados en `tn_tarjetavirtual_config`.
    """
    global _CONFIG_AESGCM_INSTANCE
    if _CONFIG_AESGCM_INSTANCE is None:
        hkdf = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=b"JCC_TARDIGITALES_CONFIG_HKDF_SALT_V1",
            info=b"TN_CONFIG_SECRET_V1",
        )
        key = hkdf.derive(CARD_SECURITY_SALT.encode("utf-8"))
        _CONFIG_AESGCM_INSTANCE = AESGCM(key)
    return _CONFIG_AESGCM_INSTANCE


def is_encrypted_config_value(value: Optional[str]) -> bool:
    return bool(value and str(value).strip().startswith(CONFIG_ENC_PREFIX))


def encrypt_config_value(plain_text: str) -> str:
    """
    Cifra un valor sensible con AES-256-GCM + nonce aleatorio de 96 bits.
    Retorna `enc:v2:<base64url(nonce || ciphertext || tag)>`.
    """
    value = (plain_text or "").strip()
    if not value:
        raise ValueError("El valor a cifrar no puede estar vacío.")
    if value.startswith(CONFIG_ENC_PREFIX):
        return value
    nonce = os.urandom(_GCM_NONCE_SIZE)
    ct = _get_config_aesgcm().encrypt(nonce, value.encode("utf-8"), associated_data=b"tn_tarjetavirtual_config")
    payload = base64.urlsafe_b64encode(nonce + ct).decode("ascii")
    return f"{CONFIG_ENC_PREFIX}{payload}"


def decrypt_config_value(stored_value: Optional[str]) -> Optional[str]:
    """
    Descifra un valor de `tn_tarjetavirtual_config` si tiene prefijo `enc:v2:`.
    Si el valor está en texto plano (sin prefijo), lo retorna tal cual.
    """
    if stored_value is None:
        return None
    raw = str(stored_value).strip()
    if not raw:
        return None
    if not raw.startswith(CONFIG_ENC_PREFIX):
        return raw

    b64_payload = raw[len(CONFIG_ENC_PREFIX):]
    try:
        blob = base64.urlsafe_b64decode(b64_payload.encode("ascii"))
        if len(blob) <= _GCM_NONCE_SIZE:
            logger.warning("[crypto] Payload cifrado de configuración truncado o inválido.")
            return None
        nonce, ct = blob[:_GCM_NONCE_SIZE], blob[_GCM_NONCE_SIZE:]
        plain = _get_config_aesgcm().decrypt(nonce, ct, associated_data=b"tn_tarjetavirtual_config")
        return plain.decode("utf-8")
    except InvalidTag:
        logger.warning("[crypto] Falló la verificación de integridad AES-GCM al descifrar secreto de configuración.")
        return None
    except Exception as exc:
        logger.warning("[crypto] Error inesperado al descifrar valor de configuración: %s", exc)
        return None


def encrypt_secret(plain_text: str) -> str:
    value = (plain_text or "").strip()
    if not value:
        raise ValueError("El secreto a cifrar no puede estar vacío.")
    token = _get_fernet().encrypt(value.encode("utf-8"))
    return token.decode("utf-8")


def decrypt_secret(encrypted_text: Optional[str]) -> Optional[str]:
    if not encrypted_text:
        return None
    raw = str(encrypted_text).strip()
    if not raw:
        return None
    try:
        return _get_fernet().decrypt(raw.encode("utf-8")).decode("utf-8")
    except InvalidToken:
        logger.warning("[crypto] No fue posible descifrar el secreto almacenado (token inválido).")
        return None
    except Exception as exc:
        logger.warning("[crypto] Error inesperado al descifrar secreto: %s", exc)
        return None


def mask_secret(encrypted_text: Optional[str], visible_end: int = 4) -> Optional[str]:
    plain = decrypt_secret(encrypted_text)
    if not plain:
        return None
    if len(plain) <= visible_end:
        return "*" * len(plain)
    masked_len = min(max(len(plain) - visible_end, 8), 16)
    return ("*" * masked_len) + plain[-visible_end:]
