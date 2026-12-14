import traceback
import pymysql
import aiomysql
from fastapi import FastAPI, APIRouter, Request, status
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from app.api.v1.routes import tarjetas, colas, notificaciones, certificados

from app.core.exceptions import PipelineException

app = FastAPI(
    title="Microservicio Tarjetas Digitales Admin",
    description="API Gateway Multitenant para Tarjetas Digitales",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url="/tardigitales/openapi.json"
)

# Manejador global para Excepciones por Etapas (PipelineException)
@app.exception_handler(PipelineException)
async def pipeline_exception_handler(request: Request, exc: PipelineException):
    print(f"[PipelineException] Etapa '{exc.etapa}': {exc.mensaje} | Detalle: {exc.detalle_tecnico}")
    return JSONResponse(
        status_code=exc.status_code,
        content=exc.to_dict()
    )

# Manejadores globales de errores no capturados de Base de Datos MySQL
@app.exception_handler(pymysql.Error)
async def pymysql_exception_handler(request: Request, exc: pymysql.Error):
    error_cls = type(exc).__name__
    print(f"[Global DB Handler] Error de MySQL no capturado ({error_cls}): {exc}")
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "status": "error",
            "code": 500,
            "error": {
                "codigo_error": 3899,
                "etapa": "ERROR_DESCONOCIDO_MYSQL",
                "mensaje": "Se produjo un error no controlado en la base de datos MySQL.",
                "detalle_tecnico": str(exc),
                "tipo_excepcion": error_cls
            }
        },
    )

@app.exception_handler(aiomysql.Error)
async def aiomysql_exception_handler(request: Request, exc: aiomysql.Error):
    error_cls = type(exc).__name__
    print(f"[Global DB Handler] Error de aiomysql no capturado ({error_cls}): {exc}")
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "status": "error",
            "code": 500,
            "error": {
                "codigo_error": 3899,
                "etapa": "ERROR_DESCONOCIDO_MYSQL",
                "mensaje": "Se produjo un error no controlado en la base de datos MySQL asíncrona.",
                "detalle_tecnico": str(exc),
                "tipo_excepcion": error_cls
            }
        },
    )

@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    error_cls = type(exc).__name__
    print(f"[Global Handler] Error interno no controlado ({error_cls}) en {request.method} {request.url.path}: {exc}")
    traceback.print_exc()
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "status": "error",
            "code": 500,
            "error": {
                "codigo_error": 3898,
                "etapa": "ERROR_INTERNO_NO_CONTROLADO",
                "mensaje": "Se produjo un error interno no controlado en el microservicio.",
                "detalle_tecnico": str(exc),
                "tipo_excepcion": error_cls
            }
        },
    )

# Configuración de CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/tardigitales/docs", include_in_schema=False)
async def custom_swagger_ui():
    return get_swagger_ui_html(
        openapi_url="/apig/tardigitales/openapi.json",
        title="Tarjetas Digitales API - Swagger Docs"
    )

# -------------------------------------------------------------
# ROUTER ADMINISTRATIVO CENTRAL: /tardigitales/admin
# -------------------------------------------------------------
admin_router = APIRouter(prefix="/tardigitales/admin")

admin_router.include_router(tarjetas.router, prefix="/tarjetas", tags=["Admin - Tarjetas Digitales"])
admin_router.include_router(colas.router, tags=["Admin - Colas y Procesos"])
admin_router.include_router(colas.cron_router, tags=["Admin - Colas y Procesos"])
admin_router.include_router(notificaciones.router, prefix="/notificaciones", tags=["Admin - Notificaciones"])
admin_router.include_router(certificados.router, prefix="/certificados", tags=["Admin - Certificados"])

app.include_router(admin_router)

# -------------------------------------------------------------
# WORKER CONTINUO DE PROCESAMIENTO DE COLAS (DATABASE POLLING CONSUMER)
# -------------------------------------------------------------
async def _iniciar_queue_worker():
    from app.services.queue_worker_service import queue_worker
    await queue_worker.iniciar_worker()

# HU-JCC-005: Tarea programada recurrente (Background Task Loop)
async def _iniciar_tarea_programada_recurrente():
    from app.config.queue_config import queue_config
    from app.constants import DEFAULT_CLIENT_ID
    import asyncio

    client_id = DEFAULT_CLIENT_ID
    from app.services.scheduler_service import scheduler_service
    
    await asyncio.sleep(10)
    while True:
        if not queue_config.SCHEDULER_ENABLED:
            await asyncio.sleep(60)
            continue

        try:
            print(f"[Scheduler] Ejecutando ciclo recurrente de emisión HU-JCC-005 (Intervalo DB: {queue_config.SCHEDULER_INTERVAL_SECONDS}s)...")
            await scheduler_service.ejecutar_emision_recurrente(client_id=client_id)
        except Exception as e:
            print(f"[Scheduler] Error en ciclo de emisión recurrente: {e}")

        await asyncio.sleep(queue_config.SCHEDULER_INTERVAL_SECONDS)

# Watchdog supervisor: garantiza auto-recuperación de las tareas en segundo plano
async def _supervisor_background_tasks():
    import asyncio
    await asyncio.sleep(30)
    while True:
        try:
            from app.config.queue_config import queue_config
            from app.services.queue_worker_service import queue_worker
            from app.core.task_tracker import is_task_alive, create_tracked_task

            # 1. Supervisar QueueWorker
            if queue_config.WORKER_ENABLED:
                if not is_task_alive("queue_worker") or not queue_worker.running:
                    print("[Supervisor] Detectada inactividad o caída del QueueWorker. Reactivando automáticamente...")
                    queue_worker.detener_worker()
                    await asyncio.sleep(1)
                    create_tracked_task(_iniciar_queue_worker(), name="queue_worker")

            # 2. Supervisar Scheduler
            if queue_config.SCHEDULER_ENABLED:
                if not is_task_alive("scheduler_recurrente"):
                    print("[Supervisor] Detectada inactividad del Scheduler. Reactivando...")
                    create_tracked_task(_iniciar_tarea_programada_recurrente(), name="scheduler_recurrente")

        except Exception as e:
            print(f"[Supervisor] Error en ciclo de supervisión: {e}")

        await asyncio.sleep(30)

@app.on_event("startup")
async def startup_event():
    from app.config.queue_config import queue_config
    from app.constants import DEFAULT_CLIENT_ID
    from app.repositories.tarjetas_repository import TarjetasRepository
    from app.core.task_tracker import create_tracked_task
    from app.core.db_config import preload_config_cache

    # 1. Cargar configuración dinámica de colas y parámetros globales desde la Base de Datos
    try:
        cid = DEFAULT_CLIENT_ID
        loaded_vars = await preload_config_cache(cid)
        print(f"[Config] {loaded_vars} variables cargadas desde MySQL (tn_tarjetavirtual_config) para cliente {cid}.")
        repo = TarjetasRepository()
        try:
            await repo.ensure_new_requirements_schema(cid)
        except Exception as e_schema:
            print(f"[Schema] Advertencia en migración de esquema de nuevos requerimientos: {e_schema}")
        config_db = await repo.get_queue_config(cid)
        if config_db:
            queue_config.load_from_db(config_db)
            print(f"[Config] Configuración de colas cargada desde MySQL (tn_tarjetavirtual_config_colas) para cliente {cid}.")
    except Exception as e:
        print(f"[Config] Usando configuración por defecto de colas en memoria ({e})")

    # 2. Iniciar tareas en segundo plano protegidas contra recolección de basura
    create_tracked_task(_iniciar_queue_worker(), name="queue_worker")
    create_tracked_task(_iniciar_tarea_programada_recurrente(), name="scheduler_recurrente")
    create_tracked_task(_supervisor_background_tasks(), name="task_supervisor")

# Ruta informativa raíz
@app.get("/", include_in_schema=False)
@app.get("/tardigitales", include_in_schema=False)
async def root():
    return {
        "status": "online",
        "service": "Microservicio Tarjetas Digitales y Notificaciones",
        "architecture": "Layered (Controller - Service - Repository - Schema)",
        "admin_prefix": "/tardigitales/admin",
        "docs": "/apig/tardigitales/docs"
    }

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)

