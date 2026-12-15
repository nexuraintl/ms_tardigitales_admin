import asyncio
import logging
import time
from datetime import datetime
from typing import Optional, Dict, Any
from app.config.queue_config import queue_config
from app.repositories.tarjetas_repository import TarjetasRepository
from app.services.emision_engine_service import EmisionEngineService
from app.constants import DEFAULT_CLIENT_ID

logger = logging.getLogger("queue_worker")

class QueueWorkerService:
    """
    Worker Continuo de Procesamiento de Colas (Database Polling Consumer).
    Garantiza persistencia, tolerancia a fallos y auto-recuperación ante reinicios.
    """

    def __init__(
        self,
        repository: Optional[TarjetasRepository] = None,
        engine: Optional[EmisionEngineService] = None
    ):
        self.repository = repository or TarjetasRepository()
        self.engine = engine or EmisionEngineService(self.repository)
        self.running = False
        self.estado = "INACTIVO"
        self._consecutive_network_errors = 0
        self._circuit_breaker_open = False
        self._wake_event = asyncio.Event()
        self.ultimo_sondeo: Optional[datetime] = None
        self.ultimo_proceso: Optional[datetime] = None

    def despertar(self) -> None:
        """Despierta inmediatamente al worker si se encuentra en reposo o espera."""
        self._wake_event.set()

    def get_status(self) -> dict:
        cb_estado = "CERRADO (NORMAL)"
        if self._circuit_breaker_open:
            cb_estado = "ABIERTO (COOLDOWN)"
        elif self._consecutive_network_errors > 0:
            cb_estado = f"DEGRADADO ({self._consecutive_network_errors} fallos)"

        return {
            "activo": bool(queue_config.WORKER_ENABLED),
            "modo": "CRON_EXTERNO",
            "estado": self.estado if self.estado != "INACTIVO" else ("CRON_ACTIVO" if queue_config.WORKER_ENABLED else "PAUSADO_CONFIGURACION"),
            "circuit_breaker_estado": cb_estado,
            "fallos_consecutivos": self._consecutive_network_errors,
            "ultimo_sondeo": self.ultimo_sondeo.strftime("%Y-%m-%d %H:%M:%S") if self.ultimo_sondeo else None,
            "ultimo_proceso": self.ultimo_proceso.strftime("%Y-%m-%d %H:%M:%S") if self.ultimo_proceso else None
        }

    async def procesar_una_tanda(
        self,
        client_id: Optional[int] = None,
        batch_size: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Ejecuta un único ciclo acotado de consumo de cola (ideal para Cron / Cloud Scheduler):
        1. Recarga configuración desde BD.
        2. Rescata ítems atascados (>5 min).
        3. Reclama y procesa hasta `batch_size` ítems PENDIENTE.
        4. Cierra lotes completados y retorna resumen estructurado.
        """
        cid = int(client_id or DEFAULT_CLIENT_ID)
        t0 = time.perf_counter()

        try:
            config_db = await self.repository.get_queue_config(cid)
            if config_db:
                queue_config.load_from_db(config_db)
        except Exception as cfg_err:
            logger.warning(f"[QueueWorker] No se pudo recargar configuración desde BD: {cfg_err}")

        if not queue_config.WORKER_ENABLED:
            self.estado = "PAUSADO"
            return {
                "estado": "PAUSADO",
                "mensaje": "El procesamiento de colas está deshabilitado en tn_tarjetavirtual_config_colas.",
                "procesados": 0,
                "exitosos": 0,
                "fallidos": 0,
                "lotes_afectados": [],
                "circuit_breaker_abierto": False,
                "duracion_ms": int((time.perf_counter() - t0) * 1000),
            }

        self.ultimo_sondeo = datetime.now()
        limite = int(batch_size or queue_config.BATCH_SIZE or 10)

        # 1. Rescatar ítems huérfanos / atascados
        try:
            await asyncio.wait_for(
                self.repository.recover_stuck_queue_items(timeout_minutes=5, client_id=cid),
                timeout=15.0,
            )
        except Exception as rec_err:
            logger.warning(f"[QueueWorker] Advertencia al rescatar ítems atascados: {rec_err}")

        # 2. Consultar tanda pendiente
        items = await asyncio.wait_for(
            self.repository.get_pending_queue_items(limit=limite, client_id=cid),
            timeout=20.0,
        )

        if not items:
            try:
                await asyncio.wait_for(
                    self.repository.finalize_uncompleted_lotes_if_ready(client_id=cid),
                    timeout=15.0,
                )
            except Exception as fin_err:
                logger.warning(f"[QueueWorker] Advertencia al finalizar lotes pendientes: {fin_err}")

            self.estado = "CRON_ACTIVO"
            return {
                "estado": "SIN_PENDIENTES",
                "mensaje": "No hay ítems pendientes en cola.",
                "procesados": 0,
                "exitosos": 0,
                "fallidos": 0,
                "lotes_afectados": [],
                "circuit_breaker_abierto": False,
                "duracion_ms": int((time.perf_counter() - t0) * 1000),
            }

        self.estado = "PROCESANDO"
        self._consecutive_network_errors = 0
        self._circuit_breaker_open = False

        procesados = 0
        exitosos = 0
        fallidos = 0
        lotes_afectados: Dict[int, int] = {}

        for item in items:
            item_id = item["id"]
            lote_id = item["lote_id"]
            item_cid = item.get("client_id") or cid
            doc = item["documento_o_nit"]
            tipo_tarjeta = item.get("tipo_tarjeta", "contadores")
            tipo_tramite = item.get("tipo_tramite", "primeraVez")
            lotes_afectados[lote_id] = item_cid

            try:
                await self.repository.claim_queue_item(item_id=item_id, lote_id=lote_id, client_id=item_cid)
                res = await asyncio.wait_for(
                    self._procesar_item(tipo_tramite, tipo_tarjeta, doc, item_cid),
                    timeout=60.0,
                )
                resultado_key = res.get("resultado", "error")
                if resultado_key == "error_conexion":
                    self._consecutive_network_errors += 1
                    fallidos += 1
                elif resultado_key in ("exitoso", "creado", "actualizado", "duplicado", "omitido"):
                    self._consecutive_network_errors = 0
                    exitosos += 1
                else:
                    self._consecutive_network_errors = 0
                    fallidos += 1

                await self.repository.update_queue_item_result(
                    item_id=item_id,
                    lote_id=lote_id,
                    resultado=resultado_key,
                    tarjeta_id=res.get("id"),
                    mensaje_detalle=res.get("mensaje"),
                    client_id=item_cid,
                )
                procesados += 1
                self.ultimo_proceso = datetime.now()

            except asyncio.TimeoutError:
                fallidos += 1
                procesados += 1
                self._consecutive_network_errors += 1
                logger.error(f"[QueueWorker] Timeout (60s) procesando item #{item_id} (doc: {doc}).")
                try:
                    await self.repository.update_queue_item_result(
                        item_id=item_id,
                        lote_id=lote_id,
                        resultado="fallido",
                        mensaje_detalle="Tiempo de espera agotado al conectar con el servicio de emisión.",
                        client_id=item_cid,
                    )
                except Exception as up_err:
                    logger.error(f"[QueueWorker] Error marcando timeout en item #{item_id}: {up_err}")

            except Exception as item_err:
                fallidos += 1
                procesados += 1
                logger.error(f"[QueueWorker] Error procesando item #{item_id} (doc: {doc}): {item_err}", exc_info=True)
                try:
                    await self.repository.update_queue_item_result(
                        item_id=item_id,
                        lote_id=lote_id,
                        resultado="fallido",
                        mensaje_detalle=f"Fallo de procesamiento interno: {str(item_err)[:250]}",
                        client_id=item_cid,
                    )
                except Exception as up_err:
                    logger.error(f"[QueueWorker] Error marcando fallo en item #{item_id}: {up_err}")

            if self._consecutive_network_errors >= queue_config.CIRCUIT_BREAKER_FAIL_THRESHOLD:
                logger.warning(
                    f"[QueueWorker] Circuit Breaker activado tras {self._consecutive_network_errors} fallos de red. "
                    f"Deteniendo tanda actual; el próximo disparo del Cron reintentará."
                )
                self._circuit_breaker_open = True
                break

            if queue_config.ITEM_DELAY_SECONDS > 0:
                await asyncio.sleep(queue_config.ITEM_DELAY_SECONDS)

        for lid, lcid in lotes_afectados.items():
            try:
                await self.repository.finalize_lote_if_completed(lote_id=lid, client_id=lcid)
            except Exception as fin_err:
                logger.warning(f"[QueueWorker] Error finalizando lote #{lid}: {fin_err}")

        self.estado = "CIRCUITO_ABIERTO_COOLDOWN" if self._circuit_breaker_open else "CRON_ACTIVO"
        return {
            "estado": "CIRCUITO_ABIERTO" if self._circuit_breaker_open else "COMPLETADO",
            "procesados": procesados,
            "exitosos": exitosos,
            "fallidos": fallidos,
            "lotes_afectados": list(lotes_afectados.keys()),
            "circuit_breaker_abierto": self._circuit_breaker_open,
            "duracion_ms": int((time.perf_counter() - t0) * 1000),
        }

    async def _procesar_item(
        self,
        tipo_tramite: str,
        tipo_tarjeta: str,
        doc: str,
        cid: int
    ) -> Dict[str, Any]:
        """Despacha la emisión individual con timeout estricto de 60s para prevenir bloqueos de red."""
        if tipo_tramite == "sincronizacion_estados":
            return await self.engine.sincronizar_estado_tarjeta_individual(
                documento_o_nit=doc,
                tipo_tarjeta=tipo_tarjeta,
                client_id=cid
            )
        elif tipo_tarjeta == "sociedades":
            return await self.engine.emitir_sociedad_individual(
                nit=doc,
                tipo_tramite=tipo_tramite,
                client_id=cid
            )
        else:
            return await self.engine.sincronizar_foto_contador(
                documento=doc,
                tipo_tramite=tipo_tramite,
                client_id=cid
            )

    async def iniciar_worker(self):
        """
        Bucle continuo del Worker.
        Lee registros en estado 'PENDIENTE' de la base de datos y los despacha ordenadamente.
        """
        self.running = True
        logger.info(
            f"[QueueWorker] Worker continuo de colas INICIADO. "
            f"(batch_size={queue_config.BATCH_SIZE}, poll_interval={queue_config.POLL_INTERVAL_SECONDS}s, "
            f"item_delay={queue_config.ITEM_DELAY_SECONDS}s)"
        )

        while self.running:
            if not queue_config.WORKER_ENABLED:
                self.estado = "PAUSADO"
                await asyncio.sleep(queue_config.POLL_INTERVAL_SECONDS)
                continue

            try:
                self.estado = "EN_ESPERA"
                self.ultimo_sondeo = datetime.now()

                # 1. Extraer paquete de tareas pendientes con timeout defensivo de 20s
                try:
                    items = await asyncio.wait_for(
                        self.repository.get_pending_queue_items(
                            limit=queue_config.BATCH_SIZE,
                            client_id=DEFAULT_CLIENT_ID
                        ),
                        timeout=20.0
                    )
                except asyncio.TimeoutError:
                    logger.warning("[QueueWorker] Timeout al consultar items pendientes de cola. Reintentando...")
                    await asyncio.sleep(queue_config.POLL_INTERVAL_SECONDS)
                    continue

                if not items:
                    # En momentos de reposo, rescatar items huérfanos y finalizar lotes pendientes
                    try:
                        await asyncio.wait_for(
                            self.repository.recover_stuck_queue_items(timeout_minutes=5, client_id=DEFAULT_CLIENT_ID),
                            timeout=15.0
                        )
                        await asyncio.wait_for(
                            self.repository.finalize_uncompleted_lotes_if_ready(client_id=DEFAULT_CLIENT_ID),
                            timeout=15.0
                        )
                    except Exception as clean_err:
                        logger.warning(f"[QueueWorker] Verificación periódica de lotes: {clean_err}")

                    # Reposo dinámico: despierta al instante si entra un lote nuevo o al expirar poll_interval
                    self.estado = "EN_ESPERA"
                    try:
                        await asyncio.wait_for(
                            self._wake_event.wait(),
                            timeout=queue_config.POLL_INTERVAL_SECONDS
                        )
                        self._wake_event.clear()
                    except asyncio.TimeoutError:
                        pass
                    continue

                self.estado = "PROCESANDO"
                logger.info(f"[QueueWorker] Procesando tanda de {len(items)} registros pendientes...")

                lotes_afectados = {}

                for item in items:
                    item_id = item["id"]
                    lote_id = item["lote_id"]
                    cid = item.get("client_id") or DEFAULT_CLIENT_ID
                    doc = item["documento_o_nit"]
                    tipo_tarjeta = item.get("tipo_tarjeta", "contadores")
                    tipo_tramite = item.get("tipo_tramite", "primeraVez")
                    lotes_afectados[lote_id] = cid

                    try:
                        # Reclamar item para evitar procesamiento duplicado
                        await self.repository.claim_queue_item(item_id=item_id, lote_id=lote_id, client_id=cid)

                        # Procesar emisión con protección de timeout de 60 segundos
                        res = await asyncio.wait_for(
                            self._procesar_item(tipo_tramite, tipo_tarjeta, doc, cid),
                            timeout=60.0
                        )

                        resultado_key = res.get("resultado", "error")

                        # Control del Circuit Breaker por fallos de conectividad con JCC
                        if resultado_key == "error_conexion":
                            self._consecutive_network_errors += 1
                        else:
                            self._consecutive_network_errors = 0

                        # Actualizar resultado en base de datos
                        await self.repository.update_queue_item_result(
                            item_id=item_id,
                            lote_id=lote_id,
                            resultado=resultado_key,
                            tarjeta_id=res.get("id"),
                            mensaje_detalle=res.get("mensaje"),
                            client_id=cid
                        )
                        self.ultimo_proceso = datetime.now()

                    except asyncio.TimeoutError:
                        logger.error(f"[QueueWorker] Timeout (60s) procesando item #{item_id} (doc: {doc}). Marcando fallo.")
                        try:
                            await self.repository.update_queue_item_result(
                                item_id=item_id,
                                lote_id=lote_id,
                                resultado="fallido",
                                mensaje_detalle="Tiempo de espera agotado al conectar con el servicio de emisión.",
                                client_id=cid
                            )
                        except Exception as up_err:
                            logger.error(f"[QueueWorker] Error marcando timeout en item #{item_id}: {up_err}")

                    except Exception as item_err:
                        logger.error(f"[QueueWorker] Error procesando item #{item_id} (doc: {doc}): {item_err}", exc_info=True)
                        try:
                            await self.repository.update_queue_item_result(
                                item_id=item_id,
                                lote_id=lote_id,
                                resultado="fallido",
                                mensaje_detalle=f"Fallo de procesamiento interno: {str(item_err)[:250]}",
                                client_id=cid
                            )
                        except Exception as up_err:
                            logger.error(f"[QueueWorker] Error marcando fallo en item #{item_id}: {up_err}")

                    # Si el Circuit Breaker se dispara por caida de VPN / red
                    if self._consecutive_network_errors >= queue_config.CIRCUIT_BREAKER_FAIL_THRESHOLD:
                        logger.warning(
                            f"[QueueWorker] Circuit Breaker activado: {self._consecutive_network_errors} fallos seguidos de red con JCC. "
                            f"Enfriando por {queue_config.CIRCUIT_BREAKER_COOLDOWN_SECONDS} segundos..."
                        )
                        self._circuit_breaker_open = True
                        self.estado = "CIRCUITO_ABIERTO_COOLDOWN"
                        await asyncio.sleep(queue_config.CIRCUIT_BREAKER_COOLDOWN_SECONDS)
                        self._circuit_breaker_open = False
                        self._consecutive_network_errors = 0
                        self.estado = "EN_ESPERA"
                        break

                    # Pausa microscópica parametrizable entre emisiones para proteger la API externa
                    if queue_config.ITEM_DELAY_SECONDS > 0:
                        await asyncio.sleep(queue_config.ITEM_DELAY_SECONDS)

                # Verificar y finalizar los lotes que ya hayan culminado todos sus items
                for lid, lcid in lotes_afectados.items():
                    await self.repository.finalize_lote_if_completed(lote_id=lid, client_id=lcid)

                self.estado = "EN_ESPERA"

            except asyncio.CancelledError:
                logger.info("[QueueWorker] Worker detenido ordenadamente.")
                self.running = False
                self.estado = "DETENIDO"
                break
            except Exception as e:
                logger.error(f"[QueueWorker] Excepción no controlada en bucle de colas: {e}", exc_info=True)
                self.estado = "ERROR"
                await asyncio.sleep(queue_config.POLL_INTERVAL_SECONDS)

    def detener_worker(self):
        self.running = False
        self.estado = "DETENIDO"
        self._wake_event.set()

# Instancia singleton del worker para acceso global y telemetría
queue_worker = QueueWorkerService()

