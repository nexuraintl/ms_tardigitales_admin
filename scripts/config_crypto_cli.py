"""
Utilitario CLI para cifrar y descifrar secretos destinados a `tn_tarjetavirtual_config`
usando el esquema autenticado AES-256-GCM (`enc:v2:...`) de `app.core.crypto`.

Ejemplos de uso:
  python scripts/config_crypto_cli.py encrypt --var JCC_API_BEARER_TOKEN --value "mi-token"
  python scripts/config_crypto_cli.py decrypt --value "enc:v2:..."
  python scripts/config_crypto_cli.py sql --var SCHEDULER_SECRET --value "mi-secreto"
"""

import argparse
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


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Cifrado reversible AES-256-GCM (enc:v2) para tn_tarjetavirtual_config."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_enc = sub.add_parser("encrypt", help="Cifra un valor en texto plano -> enc:v2:...")
    p_enc.add_argument("--value", required=True, help="Valor en texto plano a cifrar")

    p_dec = sub.add_parser("decrypt", help="Descifra un valor enc:v2:... -> texto plano")
    p_dec.add_argument("--value", required=True, help="Valor cifrado (enc:v2:...)")

    p_sql = sub.add_parser("sql", help="Genera sentencia SQL INSERT/UPDATE con el valor cifrado")
    p_sql.add_argument("--var", required=True, help="Nombre de la variable en tn_tarjetavirtual_config")
    p_sql.add_argument("--value", required=True, help="Valor en texto plano a cifrar")

    args = parser.parse_args()

    if args.cmd == "encrypt":
        print(encrypt_config_value(args.value))
        return 0
    if args.cmd == "decrypt":
        plain = decrypt_config_value(args.value)
        if plain is None:
            print("ERROR: No fue posible descifrar el valor.", file=sys.stderr)
            return 1
        print(plain)
        return 0
    if args.cmd == "sql":
        enc = encrypt_config_value(args.value)
        print(_build_upsert_sql(args.var, enc))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
