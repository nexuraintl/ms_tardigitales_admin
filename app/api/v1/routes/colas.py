import os
import logging
from typing import Optional, Dict, Any
from fastapi import APIRouter, Depends, Header, Query, Path, Body, HTTPException, status

logger = logging.getLogger("colas_routes")

from datetime import datetime, timedelta
from app.repositories.tarjetas_repository import TarjetasRepository
from app.services.scheduler_service import scheduler_service
from app.services.queue_worker_service import queue_worker
from app.config.queue_config import queue_config
from app.constants import DEFAULT_CLIENT_ID
from app.core.db_config import (
    DEV_EMAILS_CONFIG_VAR,
    list_system_config_vars,
    upsert_system_config_var,
)
from app.core.permissions import (
    AuthContext,
    check_dev_user,
    ensure_dev_user,
    get_auth_context,
    invalidate_auth_context_cache,
    require_dev_user,
)

router = APIRouter(
    prefix="/colas",
    tags=["Admin - Colas y Procesos"],
    dependencies=[Depends(get_auth_context)],
)
cron_router = APIRouter(
    prefix="/colas",
    tags=["Admin - Colas y Procesos"],
)
global_cron_router = APIRouter(
    prefix="/cron",
    tags=["Admin - Cron y Tareas Programadas"],
)
repo = TarjetasRepository()

# -----------------------------------------------------------------------------
# 1. Monitoreo y Métricas Globales de Colas
# -----------------------------------------------------------------------------
@router.get("/metricas", dependencies=[Depends(require_dev_user)])
async def get_metricas_colas(
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente")
):
    """
    Retorna métricas consolidadas del sistema de colas:
    telemetría del worker en segundo plano, estado del circuit breaker,
    scheduler y conteos de registros y lotes.
    """
    cid = client_id or DEFAULT_CLIENT_ID
    metricas_raw = await repo.get_queue_metrics(cid)
    worker_status = queue_worker.get_status()
    scheduler_status = scheduler_service.get_status()

    # Si en memoria RAM no hay última ejecución (ej. reinicio del contenedor),
    # hidratar desde la tabla física tn_tarjetavirtual_sincronizacion_logs
    if not scheduler_status.get("ultimo_resultado"):
        ultimo_log = await repo.get_ultima_sincronizacion_log(cid)
        if ultimo_log:
            scheduler_status["ultima_ejecucion"] = ultimo_log.get("fecha_inicio")
            scheduler_status["ultimo_resultado"] = {
                "contadores_encolados": ultimo_log.get("contadores_encolados", 0),
                "sociedades_encoladas": ultimo_log.get("sociedades_encoladas", 0),
                "total_encolados": ultimo_log.get("total_encolados", 0),
                "errores": ultimo_log.get("errores_count", 0),
                "ultimo_error": ultimo_log.get("detalle") if ultimo_log.get("estado") in ("FALLIDO", "PARCIAL") else None,
                "duracion_ms": ultimo_log.get("duracion_ms", 0),
                "origen": ultimo_log.get("origen", "PROGRAMADO"),
                "estado": ultimo_log.get("estado")
            }

    return {
        "status": "success",
        "data": {
            "worker_activo": worker_status["activo"],
            "worker_estado": worker_status["estado"],
            "circuit_breaker": {
                "estado": worker_status["circuit_breaker_estado"],
                "fallos_consecutivos": worker_status["fallos_consecutivos"],
                "max_fallos": queue_config.CIRCUIT_BREAKER_FAIL_THRESHOLD,
                "cooldown_segundos": queue_config.CIRCUIT_BREAKER_COOLDOWN_SECONDS
            },
            "scheduler": scheduler_status,
            "metricas_items": {
                "total": metricas_raw.get("total_historico_registros", 0),
                "pendientes": metricas_raw.get("items_pendientes_en_cola", 0),
                "procesando": metricas_raw.get("lotes_activos", 0),
                "exitosos": metricas_raw.get("total_exitosos", 0),
                "fallidos": metricas_raw.get("total_fallidos", 0)
            },
            "metricas_lotes": {
                "total_lotes": metricas_raw.get("total_lotes", 0),
                "completados": metricas_raw.get("lotes_completados", 0),
                "en_proceso": metricas_raw.get("lotes_activos", 0),
                "pendientes": 1 if metricas_raw.get("items_pendientes_en_cola", 0) > 0 else 0
            }
        }
    }

# -----------------------------------------------------------------------------
# 2. Listado Paginado de Lotes de Emisión
# -----------------------------------------------------------------------------
@router.get("/lotes", dependencies=[Depends(require_dev_user)])
async def get_lotes(
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    page: Optional[int] = Query(None, description="Número de página"),
    page_size: Optional[int] = Query(None, description="Registros por página"),
    limit: Optional[int] = Query(None, description="Alias para page_size"),
    offset: Optional[int] = Query(None, description="Offset de registros"),
    estado: Optional[str] = Query(None, description="Filtrar por estado (EN_COLA, PROCESANDO, FINALIZADO, FALLIDO)"),
    tipo_tarjeta: Optional[str] = Query(None, description="Filtrar por tipo (contadores, sociedades)")
):
    """
    Lista todos los lotes de emisión masiva y tareas automáticas con paginación y filtros.
    """
    cid = client_id or DEFAULT_CLIENT_ID
    ps = page_size or limit or 10
    if page is not None:
        p = max(1, page)
    elif offset is not None:
        p = max(1, (offset // ps) + 1)
    else:
        p = 1

    res = await repo.get_emision_lotes_list(
        client_id=cid,
        page=p,
        page_size=ps,
        estado=estado,
        tipo_tarjeta=tipo_tarjeta
    )
    return {
        "status": "success",
        "data": res
    }

# -----------------------------------------------------------------------------
# 3. Detalle de Ítems de un Lote Específico
# -----------------------------------------------------------------------------
@router.get("/lote/{lote_id}", dependencies=[Depends(require_dev_user)])
async def get_lote_detalle(
    lote_id: int = Path(..., description="ID del lote a inspeccionar"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    limit: int = Query(200, ge=1, le=1000, description="Límite de ítems a retornar")
):
    """
    Retorna la cabecera y el detalle individual de cada registro del lote con su estado y mensajes.
    """
    cid = client_id or DEFAULT_CLIENT_ID
    lote = await repo.get_emision_lote(lote_id, cid)
    if not lote:
        raise HTTPException(status_code=404, detail=f"Lote #{lote_id} no encontrado.")

    items = await repo.get_emision_lote_items(lote_id, cid, limit=limit)
    return {
        "status": "success",
        "data": {
            "lote": lote,
            "items": items
        },
        "lote": lote,
        "items": items
    }

# -----------------------------------------------------------------------------
# 4. Parametrización y Configuración Dinámica de Colas y Tareas
# -----------------------------------------------------------------------------
@router.get("/configuracion")
async def get_configuracion(
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    scope: Optional[str] = Query(None, description="Ámbito opcional: colas (default), dev_access, system_config"),
    auth_ctx: AuthContext = Depends(get_auth_context),
):
    """
    Retorna la configuración activa en base de datos para colas o, según `scope`:
    - `dev_access`: verifica si el usuario autenticado está en `CORREOS_DESARROLLO` (no expone la lista).
    - `system_config`: lista las variables de `tn_tarjetavirtual_config` (solo equipo de desarrollo).
    """
    cid = client_id or DEFAULT_CLIENT_ID
    normalized_scope = (scope or "").strip().lower()

    if normalized_scope == "dev_access":
        is_dev = await check_dev_user(auth_ctx, client_id=cid)
        return {
            "status": "success",
            "data": {
                "is_dev": is_dev,
            },
        }

    await ensure_dev_user(auth_ctx, client_id=cid)

    if normalized_scope == "system_config":
        items = await list_system_config_vars(client_id=cid)
        return {
            "status": "success",
            "data": {
                "items": items,
                "dev_emails_var": DEV_EMAILS_CONFIG_VAR,
            },
        }

    config_db = await repo.get_queue_config(cid)
    if not config_db:
        # Fallback a los valores predeterminados de queue_config
        config_db = queue_config.to_dict()
    return {
        "status": "success",
        "data": config_db
    }

@router.put("/configuracion")
async def update_configuracion(
    config_data: Dict[str, Any] = Body(..., description="Nuevos parámetros de colas o variable de configuración"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    scope: Optional[str] = Query(None, description="Ámbito opcional: colas (default) o system_config"),
    auth_ctx: AuthContext = Depends(get_auth_context),
):
    """
    Actualiza parámetros de colas o, cuando `scope=system_config`, crea/actualiza
    variables en `tn_tarjetavirtual_config` (restringido a `CORREOS_DESARROLLO`).
    """
    cid = client_id or DEFAULT_CLIENT_ID
    await ensure_dev_user(auth_ctx, client_id=cid)

    normalized_scope = (scope or "").strip().lower()
    if normalized_scope == "system_config":
        try:
            saved = await upsert_system_config_var(
                variable=str(config_data.get("variable") or ""),
                valor=config_data.get("valor"),
                activo=bool(config_data.get("activo", True)),
                encrypt=bool(config_data.get("encrypt", False)),
                keep_existing_secret=bool(config_data.get("keep_existing_secret", False)),
                client_id=cid,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

        var_upper = saved["variable"].upper()
        if var_upper == "DOMINIO" or var_upper.startswith("AUTH_"):
            invalidate_auth_context_cache()

        return {
            "status": "success",
            "message": f"Variable '{saved['variable']}' actualizada exitosamente.",
            "data": saved,
        }

    nueva_config = await repo.save_queue_config(cid, config_data)
    queue_config.load_from_db(nueva_config)

    return {
        "status": "success",
        "message": "Configuración de colas actualizada exitosamente en base de datos.",
        "data": nueva_config
    }

@router.post("/reiniciar-worker", dependencies=[Depends(require_dev_user)])
async def reiniciar_worker_en_caliente(
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente")
):
    """
    Recarga la configuración desde BD, reinicia el Circuit Breaker y ejecuta una tanda
    inmediata de la cola (el procesamiento periódico opera mediante Cron externo).
    """
    cid = client_id or DEFAULT_CLIENT_ID

    config_db = await repo.get_queue_config(cid)
    if config_db:
        queue_config.load_from_db(config_db)

    queue_worker._circuit_breaker_open = False
    queue_worker._consecutive_network_errors = 0

    resumen_tanda = await queue_worker.procesar_una_tanda(client_id=cid)

    return {
        "status": "success",
        "message": "Configuración recargada, Circuit Breaker reiniciado y tanda de cola ejecutada.",
        "data": {
            "worker": queue_worker.get_status(),
            "tanda": resumen_tanda,
        }
    }

import logging
logger = logging.getLogger("colas_routes")

# -----------------------------------------------------------------------------
# 5. Disparador Manual de la Tarea Automática Recurrente (HU-JCC-005)
# -----------------------------------------------------------------------------
@router.post("/ejecutar-tarea", dependencies=[Depends(require_dev_user)])
async def ejecutar_tarea_manual(
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente")
):
    """
    Dispara de forma manual e inmediata el barrido de JCC para contadores y sociedades,
    encolando los hallazgos en la tabla de lotes para su procesamiento por el Worker.
    """
    cid = client_id or DEFAULT_CLIENT_ID
    try:
        resumen = await scheduler_service.ejecutar_emision_recurrente(client_id=cid, origen="MANUAL")
    except Exception as exc:
        logger.error(f"[Colas] Error inesperado en ejecución manual de tarea: {exc}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Fallo crítico al ejecutar la tarea de sincronización: {str(exc)}"
        )

    total_enc = resumen.get("total_encolados", 0)
    errores = resumen.get("errores", 0)
    ultimo_error = resumen.get("ultimo_error")

    # Si hubo errores y no se pudo encolar ningún registro
    if errores > 0 and total_enc == 0:
        err_msg = ultimo_error or "Se produjeron errores al consultar los registros en la API externa de la JCC."
        logger.warning(f"[Colas] Sincronización fallida: {err_msg}")
        raise HTTPException(
            status_code=502 if any(k in err_msg.lower() for k in ["conexión", "comunicación", "vpn", "timeout"]) else 400,
            detail=f"Fallo en la sincronización con JCC: {err_msg}"
        )

    # Si hubo éxito parcial (se encolaron algunos pero otros fallaron)
    if errores > 0 and total_enc > 0:
        return {
            "status": "warning",
            "message": f"Sincronización completada con advertencias. Se encolaron {total_enc} registros, pero ocurrieron {errores} errores: {ultimo_error}",
            "data": resumen
        }

    # Si todo se ejecutó sin errores pero no habían registros nuevos
    if total_enc == 0:
        return {
            "status": "success",
            "message": "Sincronización completada exitosamente. No se encontraron nuevos trámites pendientes en la JCC.",
            "data": resumen
        }

    # Éxito total con registros encolados
    return {
        "status": "success",
        "message": f"Ciclo de emisión ejecutado exitosamente. Se encolaron {total_enc} registros para procesamiento en segundo plano.",
        "data": resumen
    }

# -----------------------------------------------------------------------------
# 6. Historial de Disparos de Sincronización (Auditoría Persistente en BD)
# -----------------------------------------------------------------------------
@router.get("/sincronizacion/historial", dependencies=[Depends(require_dev_user)])
async def get_sincronizacion_historial(
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    limit: int = Query(15, ge=1, le=100, description="Límite de registros a retornar")
):
    """
    Retorna el historial cronológico de ejecuciones de sincronización desde la tabla
    física tn_tarjetavirtual_sincronizacion_logs, sin depender de la memoria volátil.
    """
    cid = client_id or DEFAULT_CLIENT_ID
    logs = await repo.get_sincronizacion_logs(client_id=cid, limit=limit)
    return {
        "status": "success",
        "data": logs
    }


# -----------------------------------------------------------------------------
# 7. Disparador Manual de Sincronización Automática de Estados (HU-JCC-015)
# -----------------------------------------------------------------------------
@router.post("/sincronizar-estados", dependencies=[Depends(require_dev_user)])
async def sincronizar_estados_manual(
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    chunk_size: int = Query(100, ge=1, le=500, description="Cantidad de documentos por bloque a consultar en /consultas/")
):
    """
    HU-JCC-015: Ejecuta la validación masiva de estados vía POST /consultas/ para todas
    las credenciales Activas y Emitidas contra MYJCC, cancelando registros con estado
    CANCELADO o FALLECIDO.
    """
    cid = client_id or DEFAULT_CLIENT_ID
    try:
        resumen = await scheduler_service.ejecutar_sincronizacion_estados(
            client_id=cid,
            origen="MANUAL",
            chunk_size=chunk_size
        )
        return {
            "status": "success",
            "message": (
                f"Sincronización de estados finalizada: {resumen.get('total_consultados', 0)} tarjeta(s) consultadas "
                f"en {resumen.get('chunks_ejecutados', 0)} bloque(s), {resumen.get('canceladas', 0)} cancelada(s)."
            ),
            "data": resumen
        }
    except Exception as exc:
        logger.error(f"[Colas] Error al ejecutar sincronización de estados: {exc}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Fallo al ejecutar la sincronización de estados: {str(exc)}"
        )


# -----------------------------------------------------------------------------
# Utilidades compartidas para endpoints Cron (Cloud Scheduler)
# -----------------------------------------------------------------------------
CRON_TAREAS_SOPORTADAS = (
    "emision_recurrente",
    "procesar_cola",
    "notificaciones_programadas",
    "sincronizar_estados",
    "actualizar_datos",
)


async def _validar_scheduler_secret(
    x_scheduler_secret: Optional[str],
    cid: int,
) -> None:
    from app.core.db_config import get_config_secret
    expected_secret = (await get_config_secret("SCHEDULER_SECRET", cid) or "").strip()
    if expected_secret and x_scheduler_secret != expected_secret:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Header X-Scheduler-Secret inválido o ausente.",
        )


async def _despachar_tarea_cron(
    tarea: str,
    cid: int,
    chunk_size: int = 100,
    tipo_tarjeta: Optional[str] = None,
    limit: Optional[int] = None,
    batch_size: Optional[int] = None,
) -> Dict[str, Any]:
    key = (tarea or "").strip().lower()

    if key == "emision_recurrente":
        resumen = await scheduler_service.ejecutar_emision_recurrente(client_id=cid, origen="CRON")
        return {
            "status": "success",
            "tarea": key,
            "message": (
                f"Cron de emisión recurrente completado: {resumen.get('creados', 0)} creadas, "
                f"{resumen.get('actualizados_duplicado', 0)} actualizadas, {resumen.get('errores', 0)} errores."
            ),
            "data": resumen,
        }

    if key == "procesar_cola":
        resumen = await queue_worker.procesar_una_tanda(client_id=cid, batch_size=batch_size)
        return {
            "status": "success",
            "tarea": key,
            "message": (
                f"Cron de cola completado ({resumen.get('estado')}): {resumen.get('procesados', 0)} procesados, "
                f"{resumen.get('exitosos', 0)} exitosos, {resumen.get('fallidos', 0)} fallidos."
            ),
            "data": resumen,
        }

    if key == "notificaciones_programadas":
        from app.services.notificaciones_service import NotificacionesService
        notif_service = NotificacionesService()
        resumen = await notif_service.procesar_notificaciones_programadas(cid)
        return {
            "status": "success",
            "tarea": key,
            "message": "Cron de notificaciones programadas ejecutado.",
            "data": resumen,
        }

    if key == "sincronizar_estados":
        resumen = await scheduler_service.ejecutar_sincronizacion_estados(
            client_id=cid,
            origen="CRON",
            chunk_size=chunk_size,
        )
        return {
            "status": "success",
            "tarea": key,
            "message": (
                f"Cron de sincronización de estados completado: {resumen.get('total_consultados', 0)} consultadas, "
                f"{resumen.get('canceladas', 0)} cancelada(s)."
            ),
            "data": resumen,
        }

    if key == "actualizar_datos":
        resumen = await scheduler_service.ejecutar_actualizacion_datos_masiva(
            client_id=cid,
            origen="CRON",
            tipo_tarjeta_filtro=tipo_tarjeta,
            limit=limit,
        )
        return {
            "status": "success",
            "tarea": key,
            "message": (
                f"Cron de actualización de datos completado: {resumen.get('total_consultados', 0)} consultadas, "
                f"{resumen.get('actualizados', 0)} actualizadas ({resumen.get('actualizados_con_aviso_publico', 0)} con aviso público), "
                f"{resumen.get('errores', 0)} errores."
            ),
            "data": resumen,
        }

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=f"Tarea cron no reconocida: '{tarea}'. Tareas válidas: {', '.join(CRON_TAREAS_SOPORTADAS)}.",
    )


# -----------------------------------------------------------------------------
# 8. Alias Global de Cron (Cloud Scheduler) para tareas actuales y futuras
#    Ruta canónica: POST /tardigitales/admin/cron/ejecutar?tarea=<nombre>
# -----------------------------------------------------------------------------
@global_cron_router.post("/ejecutar")
async def ejecutar_cron_global(
    tarea: str = Query(..., description=f"Tarea a ejecutar: {', '.join(CRON_TAREAS_SOPORTADAS)}"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    chunk_size: int = Query(100, ge=1, le=500, description="Bloque para sincronizar_estados"),
    tipo_tarjeta: Optional[str] = Query(None, description="Filtro opcional para actualizar_datos ('contadores' o 'sociedades')"),
    limit: Optional[int] = Query(None, ge=1, le=50000, description="Límite opcional para actualizar_datos"),
    batch_size: Optional[int] = Query(None, ge=1, le=200, description="Tamaño de tanda opcional para procesar_cola"),
    x_scheduler_secret: Optional[str] = Header(None, alias="X-Scheduler-Secret"),
):
    """
    Endpoint alias global para Cloud Scheduler / Cron externo.
    Permite despachar cualquier tarea programada actual o futura mediante ?tarea=<nombre>
    sin requerir nuevas rutas en el API Gateway.
    """
    cid = client_id or DEFAULT_CLIENT_ID
    await _validar_scheduler_secret(x_scheduler_secret, cid)
    try:
        return await _despachar_tarea_cron(
            tarea=tarea,
            cid=cid,
            chunk_size=chunk_size,
            tipo_tarjeta=tipo_tarjeta,
            limit=limit,
            batch_size=batch_size,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"[Colas] Error en cron global (tarea={tarea}): {exc}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Fallo en cron global (tarea='{tarea}'): {str(exc)}",
        )


# -----------------------------------------------------------------------------
# 9. Endpoint Cron (Cloud Scheduler) de Emisión Recurrente (HU-JCC-005)
# -----------------------------------------------------------------------------
@cron_router.post("/emision-recurrente-cron")
async def emision_recurrente_cron(
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    x_scheduler_secret: Optional[str] = Header(None, alias="X-Scheduler-Secret"),
):
    """
    Endpoint invocado periódicamente por Cron / Cloud Scheduler para ejecutar la emisión
    recurrente automática de contadores y sociedades (HU-JCC-005).
    """
    cid = client_id or DEFAULT_CLIENT_ID
    await _validar_scheduler_secret(x_scheduler_secret, cid)
    try:
        return await _despachar_tarea_cron("emision_recurrente", cid)
    except Exception as exc:
        logger.error(f"[Colas] Error en cron de emisión recurrente: {exc}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Fallo en cron de emisión recurrente: {str(exc)}",
        )


# -----------------------------------------------------------------------------
# 10. Endpoint Cron (Cloud Scheduler) de Procesamiento de Cola / Lotes
# -----------------------------------------------------------------------------
@cron_router.post("/procesar-cola-cron")
async def procesar_cola_cron(
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    batch_size: Optional[int] = Query(None, ge=1, le=200, description="Cantidad máxima de ítems a procesar en esta tanda"),
    x_scheduler_secret: Optional[str] = Header(None, alias="X-Scheduler-Secret"),
):
    """
    Endpoint invocado periódicamente por Cron / Cloud Scheduler para consumir una tanda
    acotada de ítems PENDIENTE de la cola (fotos Base64 y emisión masiva CSV), rescatar
    ítems atascados y cerrar lotes finalizados.
    """
    cid = client_id or DEFAULT_CLIENT_ID
    await _validar_scheduler_secret(x_scheduler_secret, cid)
    try:
        return await _despachar_tarea_cron("procesar_cola", cid, batch_size=batch_size)
    except Exception as exc:
        logger.error(f"[Colas] Error en cron de procesamiento de cola: {exc}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Fallo en cron de procesamiento de cola: {str(exc)}",
        )


# -----------------------------------------------------------------------------
# 11. Endpoint Cron (Cloud Scheduler) de Notificaciones Programadas (HU-JCC-020)
# -----------------------------------------------------------------------------
@cron_router.post("/notificaciones-programadas-cron")
async def notificaciones_programadas_cron(
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    x_scheduler_secret: Optional[str] = Header(None, alias="X-Scheduler-Secret"),
):
    """
    Endpoint invocado periódicamente por Cron / Cloud Scheduler (sin JWT, vía X-Scheduler-Secret)
    para despachar notificaciones programadas y recurrentes vencidas (HU-JCC-020).
    """
    cid = client_id or DEFAULT_CLIENT_ID
    await _validar_scheduler_secret(x_scheduler_secret, cid)
    try:
        return await _despachar_tarea_cron("notificaciones_programadas", cid)
    except Exception as exc:
        logger.error(f"[Colas] Error en cron de notificaciones programadas: {exc}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Fallo en cron de notificaciones programadas: {str(exc)}",
        )


# -----------------------------------------------------------------------------
# 12. Endpoint Cron (Cloud Scheduler) de Sincronización de Estados (HU-JCC-015)
# -----------------------------------------------------------------------------
@cron_router.post("/sincronizar-estados-cron")
async def sincronizar_estados_cron(
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    chunk_size: int = Query(100, ge=1, le=500, description="Cantidad de documentos por bloque a consultar en /consultas/"),
    x_scheduler_secret: Optional[str] = Header(None, alias="X-Scheduler-Secret"),
):
    """
    Endpoint invocado periódicamente por Cron / Google Cloud Scheduler para sincronizar
    en una sola ejecución (internamente por bloques) el estado real de todas las tarjetas
    Activas y Emitidas contra POST /consultas/ de la API JCC.
    """
    cid = client_id or DEFAULT_CLIENT_ID
    await _validar_scheduler_secret(x_scheduler_secret, cid)
    try:
        return await _despachar_tarea_cron("sincronizar_estados", cid, chunk_size=chunk_size)
    except Exception as exc:
        logger.error(f"[Colas] Error en cron de sincronización de estados: {exc}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Fallo en cron de sincronización de estados: {str(exc)}",
        )


# -----------------------------------------------------------------------------
# 13. Endpoint Cron (Cloud Scheduler) de Actualización Masiva de Datos Personales
# -----------------------------------------------------------------------------
@cron_router.post("/actualizar-datos-cron")
async def actualizar_datos_cron(
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    tipo_tarjeta: Optional[str] = Query(None, description="Opcional: filtrar por 'contadores' o 'sociedades'"),
    limit: Optional[int] = Query(None, ge=1, le=50000, description="Opcional: límite máximo de registros por tipo"),
    x_scheduler_secret: Optional[str] = Header(None, alias="X-Scheduler-Secret"),
):
    """
    Endpoint invocado periódicamente por Cron / Cloud Scheduler para ejecutar la tarea programada
    de actualización de datos personales vía POST /consultasall/ para contadores y sociedades.
    """
    cid = client_id or DEFAULT_CLIENT_ID
    await _validar_scheduler_secret(x_scheduler_secret, cid)
    try:
        return await _despachar_tarea_cron(
            tarea="actualizar_datos",
            cid=cid,
            tipo_tarjeta=tipo_tarjeta,
            limit=limit,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"[Colas] Error en cron de actualización de datos: {exc}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Fallo en cron de actualización de datos: {str(exc)}",
        )
