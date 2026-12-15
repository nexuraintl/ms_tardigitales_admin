"""
Utilitario CLI para cifrar y descifrar secretos destinados a `tn_tarjetavirtual_config`
usando el esquema autenticado AES-256-GCM (`enc:v2:...`) de `app.core.crypto`.

Ejemplos de uso:
  python scripts/config_crypto_cli.py encrypt --value "mi-token"
  python scripts/config_crypto_cli.py encrypt --file ./firebase-sa.json
  python scripts/config_crypto_cli.py decrypt --value "enc:v2:..."
  python scripts/config_crypto_cli.py sql --var SCHEDULER_SECRET --value "mi-secreto"
  python scripts/config_crypto_cli.py sql --var FIREBASE_SERVICE_ACCOUNT_JSON --file ./firebase-sa.json
"""

import argparse
import getpass
import os
import sys

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from app.core.crypto import decrypt_config_value, encrypt_config_value  # noqa: E402


def _escape_sql(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _build_upsert_sql(variable: str, encrypted_value: str) -> str:
    var_esc = _escape_sql(variable.strip())
    val_esc = _escape_sql(encrypted_value.strip())
    return (
        f"INSERT INTO `tn_tarjetavirtual_config` (`variable`, `valor`, `activo`)\n"
        f"VALUES ('{var_esc}', '{val_esc}', 1)\n"
        f"ON DUPLICATE KEY UPDATE `valor` = VALUES(`valor`), `activo` = 1;"
    )


def _read_plain_input(value: str | None, file_path: str | None) -> str:
    if file_path:
        with open(file_path, "r", encoding="utf-8") as fh:
            content = fh.read().strip()
        if not content:
            raise ValueError(f"El archivo '{file_path}' está vacío.")
        return content
    if value is not None:
        return value
    return getpass.getpass("Ingrese el secreto en texto plano (oculto): ").strip()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Cifrado reversible AES-256-GCM (enc:v2) para tn_tarjetavirtual_config."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_enc = sub.add_parser("encrypt", help="Cifra un valor en texto plano -> enc:v2:...")
    p_enc.add_argument("--value", help="Valor en texto plano a cifrar (si se omite, se pide oculto)")
    p_enc.add_argument("--file", help="Ruta a archivo UTF-8 cuyo contenido se cifrará (ej. JSON Firebase)")

    p_dec = sub.add_parser("decrypt", help="Descifra un valor enc:v2:... -> texto plano")
    p_dec.add_argument("--value", required=True, help="Valor cifrado (enc:v2:...)")

    p_sql = sub.add_parser("sql", help="Genera sentencia SQL INSERT/UPDATE con el valor cifrado")
    p_sql.add_argument("--var", required=True, help="Nombre de la variable en tn_tarjetavirtual_config")
    p_sql.add_argument("--value", help="Valor en texto plano a cifrar (si se omite, se pide oculto)")
    p_sql.add_argument("--file", help="Ruta a archivo UTF-8 cuyo contenido se cifrará (ej. JSON Firebase)")

    args = parser.parse_args()

    if args.cmd == "encrypt":
        plain = _read_plain_input(args.value, args.file)
        print(encrypt_config_value(plain))
        return 0
    if args.cmd == "decrypt":
        plain = decrypt_config_value(args.value)
        if plain is None:
            print("ERROR: No fue posible descifrar el valor.", file=sys.stderr)
            return 1
        print(plain)
        return 0
    if args.cmd == "sql":
        plain = _read_plain_input(args.value, args.file)
        enc = encrypt_config_value(plain)
        print(_build_upsert_sql(args.var, enc))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
