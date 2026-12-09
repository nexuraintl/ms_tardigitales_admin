# Endpoint 10: Consulta de Dispositivo Activo y Control de Cambio de Dispositivo

> **Servicio:** `ms_tardigitales_user` (`app/api/v1/routes/tarjetas.py`)  
> **Ruta Gateway (APIG):** `/apig/tardigitales/user/tarjetas/dispositivo-activo/{hash}`  
> **Autenticación:** Bearer Token (Gateway)  
> **Tabla satélite:** `tn_tarjetavirtual_dispositivos`  
> **Tabla de trazabilidad:** `tn_tarjetavirtual_estados_historial`

---

## 1. Propósito

Garantizar que una tarjeta digital únicamente pueda operar en **un dispositivo móvil activo a la vez** y ofrecer a la App Móvil un mecanismo directo para validar si el equipo actual sigue siendo el dispositivo habilitado para la tarjeta.

---

## 2. Endpoint: Consultar último dispositivo habilitado

### Definición HTTP

- **Método:** `GET`
- **Ruta microservicio:** `/tardigitales/user/tarjetas/dispositivo-activo/{hash}`
- **Ruta API Gateway:** `/apig/tardigitales/user/tarjetas/dispositivo-activo/{hash}`
- **Headers requeridos:**
  - `Authorization: Bearer <token>`
- **Status Code exitoso:** `200 OK`

### Parámetros

#### Path Params
| Parámetro | Tipo | Obligatorio | Descripción |
| :--- | :--- | :--- | :--- |
| `hash` | `string` (10–64 caracteres) | Sí | Hash público de la tarjeta (`token_verificacion`). Mantiene fallback a `hash_sha256` para tarjetas legacy. |

#### Query Params
| Parámetro | Tipo | Obligatorio | Descripción |
| :--- | :--- | :--- | :--- |
| `device_id` | `string` | No | Identificador único del dispositivo móvil que realiza la consulta. Si se suministra, el backend evalúa y retorna `es_dispositivo_valido` (`true` o `false`). |
| `tipo_tarjeta` | `string` | No | Filtro opcional: `contadores` o `sociedades`. |
| `client_id` | `integer` | No | ID de la entidad cliente (default: `20001`). |

### Ejemplo de petición (`curl`)

```bash
curl --location --request GET \
  "https://<dominio>/apig/tardigitales/user/tarjetas/dispositivo-activo/<hash_publico>?device_id=abc-123&client_id=20001" \
  --header "Authorization: Bearer <TOKEN_GATEWAY>"
```

### Respuestas

#### `200 OK` — Dispositivo coincide con el último habilitado (con `device_id`)
```json
{
  "success": true,
  "estado_tarjeta": "Activa",
  "tipo_tarjeta": "contadores",
  "tiene_dispositivo_activo": true,
  "es_dispositivo_valido": true,
  "dispositivo_activo": {
    "id": 12,
    "tarjeta_id": 45,
    "tipo_tarjeta": "contadores",
    "device_id": "abc-123",
    "device_os": "android",
    "device_modelo": "Samsung Galaxy S23",
    "app_version": "1.0.2",
    "estado": "activo",
    "fecha_activacion": "2026-12-08 15:30:00",
    "fecha_ultimo_acceso": "2026-12-08 15:35:00"
  }
}
```

#### `200 OK` — Dispositivo desactivado por cambio de equipo (con `device_id` anterior)
```json
{
  "success": true,
  "estado_tarjeta": "Activa",
  "tipo_tarjeta": "contadores",
  "tiene_dispositivo_activo": true,
  "es_dispositivo_valido": false,
  "dispositivo_activo": {
    "id": 15,
    "tarjeta_id": 45,
    "tipo_tarjeta": "contadores",
    "device_id": "xyz-999",
    "device_os": "ios",
    "device_modelo": "iPhone 15",
    "app_version": "1.0.2",
    "estado": "activo",
    "fecha_activacion": "2026-12-08 16:10:00",
    "fecha_ultimo_acceso": "2026-12-08 16:10:00"
  }
}
```

#### `200 OK` — Sin enviar `device_id`
`es_dispositivo_valido` retorna `null` y `dispositivo_activo` entrega el objeto del último dispositivo habilitado (o `null` si la tarjeta aún no tiene dispositivo activo).

#### `404 Not Found` — Hash público inexistente
```json
{
  "status": "error",
  "code": 404,
  "error": {
    "etapa": "DISPOSITIVO_ACTIVO",
    "mensaje": "Tarjeta digital no encontrada con el hash público suministrado."
  }
}
```

> **Nota de seguridad:** Por privacidad, este endpoint no expone `fcm_token`.

---

## 3. Regla de negocio: Cambio de dispositivo en `POST /activar-movil`

Cuando la App Móvil invoca `POST /apig/tardigitales/user/tarjetas/activar-movil` con un nuevo `device_id`:

1. **Desactivación automática de equipos previos:** Todos los registros previos de la misma tarjeta `(tarjeta_id, tipo_tarjeta)` en `tn_tarjetavirtual_dispositivos` con `estado = 'activo'` y `device_id` diferente al entrante se marcan como `estado = 'inactivo'`.
2. **Limpieza de suscripciones FCM (sin push):** Los `fcm_token` de los dispositivos desactivados se desuscriben de los topics de Firebase (`jcc_todos`, `jcc_contadores` / `jcc_sociedades`). No se envía notificación push al dispositivo anterior.
3. **Trazabilidad en historial (`tn_tarjetavirtual_estados_historial`):**
   - Se conserva `estado = 'Activa'` y `realizado_por = 'App Móvil'`.
   - En `descripcion` se registra el detalle exacto del cambio:
     ```text
     Cambio de dispositivo: se desactivó el dispositivo anterior (<OS - Modelo | ID>) y se activó el nuevo dispositivo (<OS - Modelo | ID>)
     ```
   - Si se trata de la misma sesión/dispositivo ya activo, se registra como `"Sincronización de dispositivo móvil (...)"`.
4. **Respuesta ampliada de `POST /activar-movil`:**
   ```json
   "dispositivo": {
     "device_id": "xyz-999",
     "device_os": "ios",
     "device_modelo": "iPhone 15",
     "fcm_token_registrado": true,
     "cambio_dispositivo": true,
     "dispositivos_desactivados": 1
   }
   ```

---

## 4. Flujo recomendado para la App Móvil

1. Al abrir la aplicación o consultar la tarjeta almacenada localmente, invocar:
   `GET /apig/tardigitales/user/tarjetas/dispositivo-activo/{hash_publico}?device_id={mi_device_id}&client_id=20001`
2. Validar la respuesta:
   - Si `es_dispositivo_valido === false` o `estado_tarjeta !== "Activa"`, cerrar la sesión local / remover la tarjeta de la billetera en ese equipo e informar al usuario que la tarjeta fue activada en otro dispositivo o cambió de estado.
