# Documentación de Cron Jobs y Tareas Programadas (`ms_tardigitales_admin`)

> **Servicio:** `ms_tardigitales_admin` (FastAPI)  
> **Gateway Local:** `http://local-jcc.nexura.com.co`  
> **Gateway Preproducción:** `https://preproduccion9-jcc.nexura.com.co`  
> **Tenant / Cliente por defecto:** `20001` (UAE Junta Central de Contadores - JCC)

Este documento centraliza todos los endpoints diseñados para ser invocados por **Cron / Google Cloud Scheduler** en el ecosistema de Tarjetas Digitales. Cada vez que se agregue una nueva tarea programada en el sistema, debe registrarse aquí.

---

## 1. Seguridad y Autenticación de Cron Jobs

Todos los endpoints de Cron están expuestos **sin requerir sesión de usuario** (JWT/Bearer de Core Auth) y validan acceso mediante un secreto compartido en base de datos:

- **Header obligatorio:** `X-Scheduler-Secret: <valor>`
- **Validación:** se compara contra la variable `SCHEDULER_SECRET` consultada mediante `get_config_var("SCHEDULER_SECRET", client_id)`.
- **Si `SCHEDULER_SECRET` está configurado y el header no coincide o falta:** responde `HTTP 401 Unauthorized`.

---

## 2. Inventario de Cron Jobs del Sistema

| # | Nombre del Cron | Método y Ruta (Gateway) | Frecuencia sugerida | Propósito principal |
|---|-----------------|-------------------------|---------------------|---------------------|
| **01** | Notificaciones programadas | `POST /apig/tardigitales/admin/notificaciones/procesar-programadas` | Cada 5–15 minutos | Despacha notificaciones programadas vencidas (FCM / internas) respetando ventana horaria, máximo diario y recurrencias. |
| **02** | Sincronización de estados MYJCC | `POST /apig/tardigitales/admin/colas/sincronizar-estados-cron` | 1 vez al día (ej. madrugada) | Valida en lotes contra `POST /consultas/` el estado real de todas las tarjetas `Activa` y `Emitida` (contadores y sociedades) y cancela las que pasen a `CANCELADO` o `FALLECIDO`. |

---

## 3. Detalle por Cron Job

### 3.1. Cron #01 — Procesamiento de notificaciones programadas

- **Endpoint:** `POST /apig/tardigitales/admin/notificaciones/procesar-programadas`
- **Archivo fuente:** `app/api/v1/routes/notificaciones.py` (`procesar_notificaciones_programadas`)
- **Servicio:** `app/services/notificaciones_service.py` (`NotificacionesService.procesar_notificaciones_programadas`)

#### Parámetros
| Ubicación | Nombre | Tipo | Requerido | Default | Descripción |
|-----------|--------|------|:---------:|---------|-------------|
| Header | `X-Scheduler-Secret` | `string` | Sí* | — | Secreto de autenticación contra `SCHEDULER_SECRET` en BD. |
| Query | `client_id` | `int` | No | `20001` | ID de la entidad cliente. |

*\*Obligatorio cuando `SCHEDULER_SECRET` tiene valor configurado en BD.*

#### Comportamiento
1. Reserva atómicamente (`En proceso`) las notificaciones en estado `Programada` cuya fecha/hora programada ya venció.
2. Respeta el rango horario permitido, el límite diario configurado y reprograma las que tengan recurrencia.
3. Despacha los mensajes hacia FCM / canal configurado y actualiza el estado final (`Entregada` o `Fallida`).

#### Ejemplo de invocación
```bash
curl -X POST "https://preproduccion9-jcc.nexura.com.co/apig/tardigitales/admin/notificaciones/procesar-programadas?client_id=20001" \
  -H "X-Scheduler-Secret: <SCHEDULER_SECRET>" \
  -H "Accept: application/json"
```

---

### 3.2. Cron #02 — Sincronización masiva de estados de tarjetas contra MYJCC

- **Endpoint:** `POST /apig/tardigitales/admin/colas/sincronizar-estados-cron`
- **Disparador manual equivalente (Admin autenticado):** `POST /apig/tardigitales/admin/colas/sincronizar-estados`
- **Archivos fuente:**
  - Ruta: `app/api/v1/routes/colas.py` (`sincronizar_estados_cron`)
  - Orquestador: `app/services/scheduler_service.py` (`SchedulerService.ejecutar_sincronizacion_estados`)
  - Cliente API JCC: `app/integrations/jcc_client.py` (`JccClient.consultar_estados_lote`)
  - Repositorio: `app/repositories/tarjetas_repository.py` (`get_active_or_emitted_tarjetas`, `actualizar_estado_por_novedad_jcc`)
  - Puente PHP VPN (`nx9`): `mod/TarjetasDigitales/Api.php` (`POST /api/TarjetasDigitales/consultas` $\rightarrow$ `POST https://apitarjetas.jcc.gov.co/consultas/`)

#### Parámetros
| Ubicación | Nombre | Tipo | Requerido | Default | Descripción |
|-----------|--------|------|:---------:|---------|-------------|
| Header | `X-Scheduler-Secret` | `string` | Sí* | — | Secreto de autenticación contra `SCHEDULER_SECRET` en BD. |
| Query | `client_id` | `int` | No | `20001` | ID de la entidad cliente. |
| Query | `chunk_size` | `int` | No | `100` | Cantidad de documentos por bloque enviado a `/consultas/` (rango `1–500`). |

#### Funcionamiento (una sola ejecución del Cron)
1. El Cron invoca el endpoint **una sola vez**.
2. El servicio obtiene todas las tarjetas en estado **`Activa`** y **`Emitida`** de `tn_tarjetavirtual_contadores` y `tn_tarjetavirtual_sociedades`.
3. Limpia los identificadores (en sociedades envía únicamente la **raíz numérica del NIT sin dígito de verificación**, que es el formato exigido por `/consultas/`).
4. Divide los documentos en bloques de `chunk_size` y ejecuta secuencialmente todos los bloques contra `POST /consultas/` dentro de la misma llamada:
   ```json
   {
     "tipo": "contadores",
     "documento": "[890212160, 63492487, 10240419]"
   }
   ```
5. Valida correspondencia 1 a 1 entre la cantidad enviada y `resultado` devuelto por JCC antes de aplicar cambios.
6. Incluye bloqueo en memoria (`sincronizando_estados_ahora`) para evitar ejecuciones simultáneas.

#### Regla de negocio aplicada
- Si JCC retorna **`CANCELADO`** o **`FALLECIDO`**:
  - `estado` (`estado_tarjeta`) pasa a **`'Cancelada'`**.
  - `estado_contador` / `estado_sociedad` (`estado_registro`) pasa a **`'Cancelada'`**.
  - Se registra el movimiento en `tn_tarjetavirtual_estados_historial` con estado `'Cancelada'` y descripción informativa:
    - `"Cancelada por cambio de estado de registro en MYJCC a CANCELADO"`
    - `"Cancelada por cambio de estado de registro en MYJCC a FALLECIDO"`
  - Se marcan como `'inactivo'` los dispositivos vinculados en `tn_tarjetavirtual_dispositivos`.
- Si JCC retorna **`ACTIVO`** o **`"false"`**: no se modifica la tarjeta.
- Al finalizar, persiste el resumen de ejecución en `tn_tarjetavirtual_sincronizacion_logs` (origen `ESTADOS_CRON`) y registra cada llamada HTTP en la auditoría API (`AuditoriaService`).

#### Ejemplo de invocación
```bash
curl -X POST "https://preproduccion9-jcc.nexura.com.co/apig/tardigitales/admin/colas/sincronizar-estados-cron?client_id=20001&chunk_size=100" \
  -H "X-Scheduler-Secret: <SCHEDULER_SECRET>" \
  -H "Accept: application/json"
```

#### Ejemplo de respuesta (`HTTP 200`)
```json
{
  "status": "success",
  "message": "Cron de sincronización de estados completado: 240 consultadas, 2 cancelada(s).",
  "data": {
    "fecha_ejecucion": "2026-12-03T23:45:00.123456",
    "origen": "CRON",
    "chunk_size": 100,
    "contadores_consultados": 180,
    "sociedades_consultadas": 60,
    "total_consultados": 240,
    "chunks_ejecutados": 3,
    "canceladas": 2,
    "canceladas_contadores": 1,
    "canceladas_sociedades": 1,
    "canceladas_por_cancelado": 1,
    "canceladas_por_fallecido": 1,
    "sin_cambio": 235,
    "no_encontrados_false": 3,
    "documentos_invalidos": 0,
    "errores": 0,
    "errores_detalle": [],
    "actualizaciones": [
      {
        "tarjeta_id": 45,
        "tipo_tarjeta": "contadores",
        "documento": "10240419",
        "estado_anterior": "Activa",
        "estado_nuevo": "Cancelada",
        "motivo_jcc": "FALLECIDO"
      }
    ],
    "duracion_ms": 1840,
    "estado": "EXITOSO"
  }
}
```

---

## 4. Convención para agregar nuevos Cron Jobs

1. Definir el endpoint en un router **sin** dependencia de sesión de usuario (`get_auth_context`).
2. Validar el header `X-Scheduler-Secret` contra `get_config_var("SCHEDULER_SECRET", cid)`.
3. Garantizar idempotencia y protección contra ejecuciones concurrentes.
4. Registrar trazabilidad/auditoría en base de datos.
5. Agregar la entrada correspondiente en la tabla de la sección 2 y su ficha técnica en la sección 3 de este archivo.
