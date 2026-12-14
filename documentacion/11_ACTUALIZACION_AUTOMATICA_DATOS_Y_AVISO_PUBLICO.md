# Endpoint 11: Actualización Automática de Datos Personales y Aviso Público

> **Servicio:** `ms_tardigitales_admin` (`app/api/v1/routes/colas.py`) y `ms_tardigitales_user` (`app/repositories/tarjetas_repository.py`)  
> **Ruta Gateway (APIG):** `POST /apig/tardigitales/admin/colas/actualizar-datos-cron`  
> **Autenticación:** Header `X-Scheduler-Secret` (sin sesión `nexuraSID`, para invocación por Cron / Cloud Scheduler)  
> **Servicio externo consumido:** `POST https://apitarjetas.jcc.gov.co/consultasall/`  
> **Tabla de trazabilidad y fuente única del aviso:** `tn_tarjetavirtual_actualizaciones_historial`

---

## 1. Propósito

Ejecutar periódicamente (tarea programada) la actualización de datos personales de **contadores** y **sociedades** contra el servicio `consultasall` de MYJCC, aplicando la misma comparación de campos que la acción manual (`POST /apig/tardigitales/admin/tarjetas/{id}/actualizar-datos-personales`) y activando de forma permanente el **aviso informativo azul** en la validación pública (`mfe_tardigitales_user`) cuando cambie al menos uno de los **7 campos visibles** de la tarjeta.

---

## 2. Endpoint Cron: Actualización masiva de datos personales

### Definición HTTP

- **Método:** `POST`
- **Ruta microservicio:** `/tardigitales/admin/colas/actualizar-datos-cron`
- **Ruta API Gateway:** `/apig/tardigitales/admin/colas/actualizar-datos-cron`
- **Headers requeridos:**
  - `X-Scheduler-Secret: <SCHEDULER_SECRET>` *(si existe configurado en BD)*
- **Status Code exitoso:** `200 OK`

### Parámetros

#### Query Params
| Parámetro | Tipo | Obligatorio | Descripción |
| :--- | :--- | :--- | :--- |
| `client_id` | `integer` | No | ID de la entidad cliente (default: `20001`). |
| `tipo_tarjeta` | `string` | No | Filtro opcional: `contadores` o `sociedades`. Si se omite procesa ambos. |
| `limit` | `integer` | No | Límite opcional de registros por tipo (1–50000). |

### Ejemplo de petición (`curl`)

```bash
curl --location --request POST \
  "https://<dominio>/apig/tardigitales/admin/colas/actualizar-datos-cron?client_id=20001" \
  --header "X-Scheduler-Secret: <SCHEDULER_SECRET>"
```

### Respuesta (`200 OK`)

```json
{
  "status": "success",
  "message": "Cron de actualización de datos completado: 120 consultadas, 3 actualizadas (2 con aviso público), 0 errores.",
  "data": {
    "fecha_ejecucion": "2026-12-08T20:15:00.123456",
    "origen": "CRON",
    "contadores_consultados": 100,
    "sociedades_consultadas": 20,
    "total_consultados": 120,
    "actualizados": 3,
    "actualizados_con_aviso_publico": 2,
    "sin_cambio": 117,
    "no_encontrados": 0,
    "documentos_invalidos": 0,
    "errores": 0,
    "errores_detalle": [],
    "actualizaciones": [
      {
        "tarjeta_id": 45,
        "tipo_tarjeta": "contadores",
        "documento": "1067836421",
        "hubo_cambio_publico": true,
        "campos_modificados": ["universidad"]
      }
    ],
    "duracion_ms": 14520,
    "estado": "EXITOSO"
  }
}
```

---

## 3. Reglas de negocio aplicadas

1. **Campos que activan el aviso público (`hubo_cambio_publico = 1`):**
   - **Contadores (7):** `no_tarjeta` (Tarjeta profesional), `fecha_resolucion`, `resolucion`, `nombres` / `primer_apellido` / `segundo_apellido` (Nombre completo), `no_documento` (Cédula de ciudadanía), `universidad` (IES) y `no_expd` (Número de expediente).
   - **Sociedades (7):** `inscripcion` (Número de registro), `fecha_resolucion`, `no_expd`, `razon_social`, `nit`, `tipo_sociedad` (Tipo de registro) y `resolucion`.
   - Se actualizan todos los campos no vacíos que cambien (incluida `foto` si llega con contenido), pero únicamente los 7 campos listados activan el aviso público.
2. **Historial interno (`tn_tarjetavirtual_actualizaciones_historial`):**
   - **Ejecución automática (`origen = 'AUTOMATICO'`):** solo inserta registro cuando se confirman y guardan cambios reales. Ejecuciones sin cambios o fallidas no generan entradas en el historial del titular.
   - **Ejecución manual (`origen = 'MANUAL'`):** conserva el registro en el historial interno incluso cuando no detecta cambios.
3. **Validación pública (`ms_tardigitales_user` + `mfe_tardigitales_user`):**
   - `GET /apig/tardigitales/user/tarjetas/verificar` expone `"datos_actualizados": true | false` evaluando `EXISTS(SELECT 1 FROM tn_tarjetavirtual_actualizaciones_historial WHERE tarjeta_id = t.id AND tipo_tarjeta = ... AND hubo_cambio_publico = 1)`.
   - Cuando es `true`, `mfe_tardigitales_user` muestra permanentemente el bloque informativo azul encima de la tarjeta sin botón de cierre ni vencimiento.
