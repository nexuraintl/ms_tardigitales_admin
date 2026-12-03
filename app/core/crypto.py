import base64
import hashlib
import logging
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

from app.constants import CARD_SECURITY_SALT

logger = logging.getLogger("app.core.crypto")

_FERNET_INSTANCE: Optional[Fernet] = None


def _get_fernet() -> Fernet:
    global _FERNET_INSTANCE
    if _FERNET_INSTANCE is None:
        digest = hashlib.sha256(
            f"{CARD_SECURITY_SALT}:CERT_FIRMA_V1".encode("utf-8")
        ).digest()
        key = base64.urlsafe_b64encode(digest)
        _FERNET_INSTANCE = Fernet(key)
    return _FERNET_INSTANCE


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
