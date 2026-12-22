# Gestión de secretos y configuración en `tn_tarjetavirtual_config`

Toda la configuración operativa y los secretos de `ms_tardigitales_admin` y `ms_tardigitales_user` viven en la tabla MySQL `tn_tarjetavirtual_config` (sin depender de variables personalizadas en `.env`).

---

## 1. Esquema criptográfico (`enc:v2:`)

Implementado de forma idéntica en `app/core/crypto.py` de ambos microservicios (`ms_tardigitales_admin` y `ms_tardigitales_user`):

| Parámetro | Valor |
| :--- | :--- |
| Algoritmo | **AES-256-GCM** (cifrado autenticado reversible) |
| Derivación de llave | **HKDF-SHA256** (32 bytes / 256 bits) |
| Material semilla (IKM) | `CARD_SECURITY_SALT` definido en `app/constants.py` |
| HKDF Salt | `JCC_TARDIGITALES_CONFIG_HKDF_SALT_V1` |
| HKDF Info | `TN_CONFIG_SECRET_V1` |
| Nonce | 12 bytes aleatorios (`os.urandom(12)`) por cada cifrado |
| Associated Data (AAD) | `tn_tarjetavirtual_config` |
| Formato almacenado | `enc:v2:<base64url(nonce \|\| ciphertext \|\| tag)>` |

- Al leer desde `tn_tarjetavirtual_config`, `decrypt_config_value()` detecta automáticamente el prefijo `enc:v2:` y lo descifra. Si el valor no tiene prefijo, se retorna en texto plano.
- Cada ejecución de `encrypt` genera un **nonce distinto**, por lo que cifrar dos veces el mismo texto produce cadenas diferentes pero ambas descifran al mismo valor original.
- **Caché en memoria:** `db_config.py` mantiene los valores en caché durante **5 minutos** (`_CACHE_TTL_SECONDS = 300.0`). Al actualizar un secreto en BD, el cambio toma efecto automáticamente en máximo 5 minutos (o inmediatamente al reiniciar la instancia).

---

## 2. Catálogo de variables en `tn_tarjetavirtual_config`

### A. Secretos (DEBEN guardarse cifrados con `enc:v2:`)

| Variable | Uso | Microservicios |
| :--- | :--- | :--- |
| `JCC_API_BEARER_TOKEN` | Token Bearer de autenticación contra la API de MyJCC | `admin`, `user` |
| `CAMERCLOUD_CLIENT_SECRET` | Secreto OAuth2 para firma digital PAdES en Camercloud | `admin`, `user` |
| `FIREBASE_SERVICE_ACCOUNT_JSON` | JSON completo de la Service Account de Firebase (FCM Push) | `admin`, `user` |
| `OTP_AUTH_PASSWORD` | Contraseña de autenticación contra el servicio OTP Nexura | `user` |
| `RECAPTCHA_SECRET_KEY` | Clave privada de Google reCAPTCHA v3 (verificación de certificados) | `user` |
| `SCHEDULER_SECRET` | Secreto compartido para el header `X-Scheduler-Secret` de los endpoints Cron | `admin` |
| `NX9_BRIDGE_SECRET` | Secreto compartido para el header `X-Bridge-Secret` hacia el puente PHP NX9 (`/api/TarjetasDigitales/*`) | `admin`, `user`, `nx9` |

### B. Constantes y bloques JSON (texto plano)

| Variable | Tipo | Uso | Microservicios |
| :--- | :--- | :--- | :--- |
| `DOMINIO` | Texto | Dominio base de la plataforma (ej. `https://preproduccion9-jcc.nexura.com.co`) | `admin`, `user` |
| `FCM_USE_TOPICS` | Texto (`true`/`false`) | Habilita envío Push por topics FCM | `admin` |
| `AUTH_CONFIG` | JSON | URLs y parámetros de validación JWT / Core Auth | `admin`, `user` |
| `JCC_API_CONFIG` | JSON | URL base y timeouts de la API MyJCC | `admin`, `user` |
| `CAMERCLOUD_CONFIG` | JSON | URL base, `client_id` y parámetros de firma digital | `admin`, `user` |
| `CERTIFICADOS_CONFIG` | JSON | Configuración de consulta/emisión de certificados | `admin`, `user` |
| `OTP_CONFIG` | JSON | URL, usuario y parámetros del servicio OTP | `admin`, `user` |
| `RECAPTCHA_CONFIG` | JSON | Configuración de reCAPTCHA (`enabled`, `min_score`, `verify_url`, etc.) | `user` |

---

## 3. Uso del utilitario CLI (`scripts/config_crypto_cli.py`)

Requisito: Python 3.10+ con la librería `cryptography` instalada (`pip install cryptography`).
Ejecutar siempre desde la raíz de `ms_tardigitales_admin`:

### Generar el SQL listo para ejecutar en phpMyAdmin / MySQL

```powershell
# 1. Pasando el valor por argumento:
python scripts/config_crypto_cli.py sql --var JCC_API_BEARER_TOKEN --value "NUEVO_TOKEN_AQUI"

# 2. Modo seguro (pide el secreto oculto sin dejarlo en el historial de consola):
python scripts/config_crypto_cli.py sql --var RECAPTCHA_SECRET_KEY

# 3. Desde un archivo (ideal para JSON largos como FIREBASE_SERVICE_ACCOUNT_JSON):
python scripts/config_crypto_cli.py sql --var FIREBASE_SERVICE_ACCOUNT_JSON --file .\firebase-sa.json
```

La salida es una sentencia lista para pegar en MySQL / phpMyAdmin:

```sql
INSERT INTO `tn_tarjetavirtual_config` (`variable`, `valor`, `activo`)
VALUES ('RECAPTCHA_SECRET_KEY', 'enc:v2:...', 1)
ON DUPLICATE KEY UPDATE `valor` = VALUES(`valor`), `activo` = 1;
```

### Solo cifrar o verificar descifrado

```powershell
# Cifrar texto plano -> enc:v2:...
python scripts/config_crypto_cli.py encrypt --value "mi-secreto"

# Descifrar enc:v2:... -> texto plano (para auditar o verificar integridad)
python scripts/config_crypto_cli.py decrypt --value "enc:v2:..."
```

---

## 4. Procedimiento para rotar un secreto en preproducción o producción

1. Generar el SQL cifrado con `scripts/config_crypto_cli.py sql --var <NOMBRE_VARIABLE>`.
2. Verificar opcionalmente el valor cifrado con `scripts/config_crypto_cli.py decrypt --value "enc:v2:..."` para confirmar que coincide carácter por carácter con el secreto original.
3. Ejecutar el `INSERT ... ON DUPLICATE KEY UPDATE` en la base de datos del cliente (`tn_tarjetavirtual_config`).
4. Esperar hasta **5 minutos** para que expire la caché en memoria de Cloud Run (o reiniciar la revisión si se necesita efecto inmediato).
5. **No** modificar `.env` ni commitear secretos en texto plano al repositorio.
