import asyncio
import logging
from datetime import datetime
from typing import Dict, Any, List, Optional
from app.integrations.jcc_client import JccClient
from app.repositories.tarjetas_repository import TarjetasRepository
from app.schemas.tarjetas_schema import EstadoTarjetaEnum

logger = logging.getLogger("emision_engine")

class EmisionEngineService:
    def __init__(self, repository: Optional[TarjetasRepository] = None, jcc_client: Optional[JccClient] = None):
        self.repository = repository or TarjetasRepository()
        self.jcc_client = jcc_client or JccClient()

    async def procesar_duplicado_existente(
        self,
        documento_o_nit: str,
        tipo_tarjeta: str = "contadores",
        item_jcc: Optional[Dict[str, Any]] = None,
        client_id: Optional[int] = None,
        usuario: str = "Sistema Programado",
        ip: Optional[str] = "127.0.0.1",
        origen: str = "AUTOMATICO",
        tipo_destino: str = "duplicado",
        no_expd: Optional[Any] = None
    ) -> Dict[str, Any]:
        """
        HU Actualización de tipo en registros existentes desde MyJCC:
        - Contadores: primeraVez -> duplicado | sustitucion -> duplicado
        - Sociedades: primeraVez -> duplicado | duplicado -> modificacion
        1. Valida elegibilidad previa por no_expd (fallback doc/NIT) con estado='Activa'.
        2. Obtiene los datos completos (incluyendo foto si faltaba) con cambiarEstado=False.
        3. Guarda atómicamente tipo, datos, historial de actualizaciones y Historial tipo.
        4. SOLO tras COMMIT exitoso confirma a MyJCC con cambiarEstado=True.
        """
        tipo_norm = "sociedades" if (tipo_tarjeta and "sociedad" in str(tipo_tarjeta).lower()) else "contadores"
        doc_raw = str(documento_o_nit or "").strip()
        expd_val = no_expd
        if (expd_val is None or str(expd_val).strip() == "") and isinstance(item_jcc, dict):
            expd_val = item_jcc.get("no_expd") or item_jcc.get("NO_EXPD") or item_jcc.get("EXPEDIENTE")
        destino_canon = self.repository._normalizar_tipo_asociado_canon(tipo_destino or "duplicado")
        if not doc_raw and not expd_val:
            return {"actualizado": False, "motivo": "documento_invalido"}

        elegibilidad = await self.repository.consultar_estado_elegibilidad_duplicado(
            documento_o_nit=doc_raw,
            tipo_tarjeta=tipo_norm,
            client_id=client_id,
            tipo_destino=destino_canon,
            no_expd=expd_val,
            data_jcc=item_jcc
        )
        if not elegibilidad.get("encontrada"):
            return {"actualizado": False, "encontrada": False, "motivo": "no_existe"}

        if elegibilidad.get("ya_es_duplicado") or elegibilidad.get("ya_tiene_tipo_destino"):
            return {
                "actualizado": False,
                "encontrada": True,
                "tarjeta_id": elegibilidad.get("tarjeta_id"),
                "ya_es_duplicado": True,
                "ya_tiene_tipo_destino": True,
                "estado_actual": elegibilidad.get("estado_actual"),
                "tipo_actual": elegibilidad.get("tipo_actual"),
                "tipo_destino": destino_canon,
                "motivo": f"ya_es_{destino_canon.lower()}"
            }

        if not elegibilidad.get("elegible"):
            return {
                "actualizado": False,
                "encontrada": True,
                "tarjeta_id": elegibilidad.get("tarjeta_id"),
                "ya_es_duplicado": False,
                "ya_tiene_tipo_destino": False,
                "estado_actual": elegibilidad.get("estado_actual"),
                "tipo_actual": elegibilidad.get("tipo_actual"),
                "tipo_destino": destino_canon,
                "motivo": "no_cumple_condicion"
            }

        # Paso 1: Asegurar datos completos y fotografía ANTES de guardar y confirmar (cambiarEstado=False)
        datos_combinados: Dict[str, Any] = dict(item_jcc) if isinstance(item_jcc, dict) else {}
        foto_existente = datos_combinados.get("pdf") or datos_combinados.get("foto")
        requiere_consulta_individual = (not datos_combinados) or (not foto_existente or len(str(foto_existente).strip()) <= 50)

        if requiere_consulta_individual and doc_raw:
            consulta_ind = await self.jcc_client.consultar_registro(
                documento=doc_raw,
                tipo_tarjeta=tipo_norm,
                tipo=destino_canon,
                client_id=client_id,
                cambiar_estado=False
            )
            if consulta_ind and consulta_ind.get("es_error_conexion"):
                if not datos_combinados:
                    return {
                        "actualizado": False,
                        "encontrada": True,
                        "tarjeta_id": elegibilidad.get("tarjeta_id"),
                        "es_error_conexion": True,
                        "error": consulta_ind.get("error") or f"Error de conexión con MyJCC al consultar {destino_canon}.",
                        "motivo": "error_conexion"
                    }
            elif consulta_ind and consulta_ind.get("encontrado") and consulta_ind.get("data"):
                ind_data = consulta_ind["data"]
                for k, v in ind_data.items():
                    if v is not None and str(v).strip() != "":
                        datos_combinados[k] = v
            elif not datos_combinados:
                return {
                    "actualizado": False,
                    "encontrada": True,
                    "tarjeta_id": elegibilidad.get("tarjeta_id"),
                    "motivo": "no_encontrado_en_myjcc",
                    "error": (consulta_ind.get("error") if consulta_ind else None) or f"No se encontró registro tipo {destino_canon} en MyJCC."
                }

        # Paso 2: Guardado atómico en BD (tipo, datos, historial actualizaciones e Historial tipo)
        res_guardado = await self.repository.actualizar_primera_vez_a_duplicado(
            documento_o_nit=doc_raw,
            tipo_tarjeta=tipo_norm,
            data_jcc=datos_combinados,
            usuario=usuario,
            ip=ip,
            client_id=client_id,
            origen=origen,
            tipo_destino=destino_canon,
            no_expd=expd_val
        )

        if not res_guardado.get("actualizado"):
            return res_guardado

        # Paso 3: SOLO tras COMMIT exitoso, confirmar a MyJCC con cambiarEstado=True
        confirmado_myjcc = False
        error_confirmacion = None
        if doc_raw:
            try:
                resp_conf = await self.jcc_client.consultar_registro(
                    documento=doc_raw,
                    tipo_tarjeta=tipo_norm,
                    tipo=destino_canon,
                    client_id=client_id,
                    cambiar_estado=True
                )
                if resp_conf and not resp_conf.get("es_error_conexion") and not resp_conf.get("error"):
                    confirmado_myjcc = True
                else:
                    error_confirmacion = (resp_conf.get("error") if resp_conf else "Sin respuesta al confirmar")
                    logger.warning(
                        f"[EmisionEngine] Guardado {destino_canon} OK para {tipo_norm} {doc_raw} (#{res_guardado.get('tarjeta_id')}), "
                        f"pero MyJCC reportó novedad al confirmar cambiarEstado=true: {error_confirmacion}"
                    )
            except Exception as conf_err:
                error_confirmacion = str(conf_err)
                logger.error(
                    f"[EmisionEngine] Guardado {destino_canon} OK para {tipo_norm} {doc_raw} (#{res_guardado.get('tarjeta_id')}), "
                    f"pero falló la confirmación cambiarEstado=true en MyJCC: {conf_err}"
                )

        res_guardado["confirmado_myjcc"] = confirmado_myjcc
        res_guardado["error_confirmacion"] = error_confirmacion
        return res_guardado

    async def emitir_contador_individual(
        self,
        documento: str,
        tipo_tramite: str = "primeraVez",
        client_id: Optional[int] = None,
        item_precargado: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Emisión atómica y unificada de tarjeta de Contador (HU-JCC-005, HU-JCC-006, HU-JCC-007).
        """
        doc_limpio = "".join(c for c in str(documento).strip() if c.isalnum())
        if not doc_limpio:
            return {
                "resultado": "error",
                "documento": documento,
                "mensaje": "Número de identificación vacío o inválido."
            }

        cid = client_id

        # 1. Control estricto de duplicados en BD (con soporte HU Primera vez -> Duplicado)
        existe = await self.repository.exists_accountant(doc_limpio, cid)
        if existe:
            tipo_tramite_canon = self.repository._normalizar_tipo_asociado_canon(tipo_tramite)
            if tipo_tramite_canon == "duplicado":
                expd_precargado = (item_precargado.get("no_expd") or item_precargado.get("NO_EXPD")) if item_precargado else None
                res_dup = await self.procesar_duplicado_existente(
                    documento_o_nit=doc_limpio,
                    tipo_tarjeta="contadores",
                    item_jcc=item_precargado,
                    client_id=cid,
                    usuario="Sistema Programado",
                    ip="127.0.0.1",
                    origen="AUTOMATICO",
                    tipo_destino="duplicado",
                    no_expd=expd_precargado
                )
                if res_dup.get("actualizado"):
                    return {
                        "resultado": "emitido_exitosamente",
                        "id": res_dup.get("tarjeta_id"),
                        "documento": doc_limpio,
                        "actualizado_duplicado": True,
                        "confirmado_myjcc": res_dup.get("confirmado_myjcc", False),
                        "mensaje": "Registro existente actualizado de Primera vez a Duplicado exitosamente."
                    }
                if res_dup.get("es_error_conexion"):
                    return {
                        "resultado": "error_conexion",
                        "documento": doc_limpio,
                        "mensaje": res_dup.get("error") or "Fallo de conexión con la API externa de la JCC."
                    }
                if res_dup.get("motivo") == "no_encontrado_en_myjcc":
                    return {
                        "resultado": "no_encontrado",
                        "documento": doc_limpio,
                        "mensaje": res_dup.get("error") or "No se encontró registro tipo Duplicado en MyJCC."
                    }
            return {
                "resultado": "omitido_duplicado",
                "documento": doc_limpio,
                "mensaje": f"El contador con identificación {doc_limpio} ya cuenta con tarjeta registrada en el sistema."
            }

        # 2. Obtener datos de la JCC (precargados o consulta vía JccClient con auditoría automática)
        item = item_precargado
        if not item:
            consulta = await self.jcc_client.consultar_registro(
                documento=doc_limpio,
                tipo_tarjeta="contadores",
                tipo=tipo_tramite,
                client_id=cid
            )
            # A. Falla técnica / infraestructura (VPN desconectada, timeout, error de red o servidor)
            if consulta and consulta.get("es_error_conexion"):
                return {
                    "resultado": "error_conexion",
                    "documento": doc_limpio,
                    "mensaje": consulta.get("error") or "Fallo de conexión con la API externa de la JCC (Verifique VPN o disponibilidad del servicio)."
                }

            # B. Respuesta de negocio: JCC respondió pero la cédula no existe o no es apta
            if not consulta or not consulta.get("encontrado") or not consulta.get("data"):
                error_msg = consulta.get("error") if consulta else "Registro no encontrado en los servicios de la JCC."
                return {
                    "resultado": "no_encontrado",
                    "documento": doc_limpio,
                    "mensaje": error_msg or "No se encontró registro oficial activo en la JCC."
                }
            item = consulta["data"]

        # 3. Resolución de fotografía Base64 si no vino incluida
        foto_b64 = item.get("pdf") or item.get("foto")
        if not foto_b64:
            try:
                consulta_foto = await self.jcc_client.consultar_registro(
                    documento=doc_limpio,
                    tipo_tarjeta="contadores",
                    tipo=tipo_tramite,
                    client_id=cid
                )
                if consulta_foto and consulta_foto.get("data"):
                    foto_b64 = consulta_foto["data"].get("pdf") or consulta_foto["data"].get("foto")
            except Exception as e:
                logger.warning(f"[EmisionEngine] No fue posible obtener foto complementaria para {doc_limpio}: {e}")

        # 4. Construcción y persistencia con estado inicial 'Emitida'
        contador_data = {
            "no_tarjeta": item.get("no_tarjeta", ""),
            "nombres": item.get("nombres", ""),
            "primer_apellido": item.get("primer_apellido", ""),
            "segundo_apellido": item.get("segundo_apellido", ""),
            "no_expd": item.get("no_expd", 0),
            "tipo_documento": item.get("tipo_documento", "CC"),
            "no_documento": item.get("no_documento", doc_limpio),
            "universidad": item.get("universidad", ""),
            "estado_contador": item.get("estado_contador", "ACTIVO"),
            "resolucion": item.get("resolucion", ""),
            "fecha_estado": item.get("fecha_estado"),
            "fecha_radicacion": item.get("fecha_radicacion"),
            "fecha_resolucion": item.get("fecha_resolucion"),
            "acta_jcc": item.get("acta_jcc"),
            "fecha_grado": item.get("fecha_grado"),
            "seccional": item.get("seccional", ""),
            "correo": item.get("correo", ""),
            "tipo_asociado": tipo_tramite,
            "estado": EstadoTarjetaEnum.EMITIDA.value,
            "foto": foto_b64
        }

        try:
            new_id = await self.repository.create_contadores(contador_data, cid)
            return {
                "resultado": "emitido_exitosamente",
                "id": new_id,
                "documento": doc_limpio,
                "estado_inicial": EstadoTarjetaEnum.EMITIDA.value,
                "mensaje": "Tarjeta digital de contador emitida exitosamente."
            }
        except Exception as e:
            logger.error(f"[EmisionEngine] Error al insertar contador {doc_limpio}: {e}")
            return {
                "resultado": "error",
                "documento": doc_limpio,
                "mensaje": f"Error en base de datos al guardar contador: {str(e)}"
            }

    async def sincronizar_foto_contador(
        self,
        documento: str,
        tipo_tramite: str = "primeraVez",
        client_id: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        HU-JCC-005 / HU-JCC-006: Hidratación asíncrona de fotografía para tarjetas ya persistidas.
        Si la tarjeta aún no existe en el sistema (ej. lote manual CSV con solo identificaciones),
        delega en emitir_contador_individual para realizar la creación completa.
        """
        doc_limpio = "".join(c for c in str(documento).strip() if c.isalnum())
        if not doc_limpio:
            return {
                "resultado": "error",
                "documento": documento,
                "mensaje": "Número de identificación vacío o inválido."
            }

        cid = client_id

        # 1. Verificar si la tarjeta ya existe en BD
        tarjeta = await self.repository.get_contador_by_documento(doc_limpio, cid)
        if not tarjeta:
            # Flujo alternativo: No existe en BD (ej. carga manual de lote CSV con solo identificaciones)
            return await self.emitir_contador_individual(
                documento=doc_limpio,
                tipo_tramite=tipo_tramite,
                client_id=cid
            )

        # 2. Si ya tiene foto en BD, no gastar llamadas a la API externa
        foto_actual = tarjeta.get("foto")
        if foto_actual and len(str(foto_actual).strip()) > 50:
            return {
                "resultado": "foto_ya_presente",
                "id": tarjeta["id"],
                "documento": doc_limpio,
                "mensaje": "La tarjeta ya cuenta con fotografía cargada en el sistema."
            }

        # 3. Consultar a la JCC para obtener la foto en Base64
        consulta = await self.jcc_client.consultar_registro(
            documento=doc_limpio,
            tipo_tarjeta="contadores",
            tipo=tipo_tramite,
            client_id=cid
        )

        if consulta and consulta.get("es_error_conexion"):
            return {
                "resultado": "error_conexion",
                "id": tarjeta["id"],
                "documento": doc_limpio,
                "mensaje": consulta.get("error") or "Fallo de conexión externa al consultar fotografía en la JCC."
            }

        foto_b64 = None
        if consulta and consulta.get("data"):
            foto_b64 = consulta["data"].get("pdf") or consulta["data"].get("foto")

        if foto_b64 and len(str(foto_b64).strip()) > 50:
            await self.repository.update_foto_contador(doc_limpio, foto_b64, cid)
            return {
                "resultado": "emitido_exitosamente",
                "id": tarjeta["id"],
                "documento": doc_limpio,
                "mensaje": "Fotografía sincronizada y actualizada exitosamente en la tarjeta."
            }
        else:
            return {
                "resultado": "sin_foto_en_origen",
                "id": tarjeta["id"],
                "documento": doc_limpio,
                "mensaje": "La JCC respondió pero no reporta fotografía para este registro."
            }

    async def emitir_sociedad_individual(
        self,
        nit: str,
        tipo_tramite: str = "primeraVez",
        client_id: Optional[int] = None,
        item_precargado: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Emisión atómica y unificada de tarjeta de Sociedad (HU-JCC-005, HU-JCC-006, HU-JCC-007).
        """
        raw_nit = str(nit).strip()
        nit_base = raw_nit.split("-")[0].strip() if "-" in raw_nit else raw_nit
        nit_limpio = "".join(c for c in nit_base if c.isalnum())
        if not nit_limpio:
            return {
                "resultado": "error",
                "nit": nit,
                "mensaje": "NIT de sociedad vacío o inválido."
            }

        cid = client_id

        # 1. Control estricto de duplicados en BD (Nivel 1 con NIT y expediente si está precargado)
        expd_precargado = (item_precargado.get("no_expd") or item_precargado.get("NO_EXPD")) if item_precargado else None
        existe = await self.repository.exists_society(raw_nit, cid, no_expd=expd_precargado)
        if existe:
            tipo_tramite_canon = self.repository._normalizar_tipo_asociado_canon(tipo_tramite)
            if tipo_tramite_canon in ("duplicado", "modificacion"):
                res_dup = await self.procesar_duplicado_existente(
                    documento_o_nit=raw_nit,
                    tipo_tarjeta="sociedades",
                    item_jcc=item_precargado,
                    client_id=cid,
                    usuario="Sistema Programado",
                    ip="127.0.0.1",
                    origen="AUTOMATICO",
                    tipo_destino=tipo_tramite_canon,
                    no_expd=expd_precargado
                )
                if res_dup.get("actualizado"):
                    return {
                        "resultado": "emitido_exitosamente",
                        "id": res_dup.get("tarjeta_id"),
                        "nit": raw_nit,
                        "actualizado_duplicado": True,
                        "confirmado_myjcc": res_dup.get("confirmado_myjcc", False),
                        "mensaje": f"Registro existente actualizado a {tipo_tramite_canon} exitosamente."
                    }
                if res_dup.get("es_error_conexion"):
                    return {
                        "resultado": "error_conexion",
                        "nit": nit_limpio,
                        "mensaje": res_dup.get("error") or "Fallo de conexión con la API externa de la JCC."
                    }
                if res_dup.get("motivo") == "no_encontrado_en_myjcc":
                    return {
                        "resultado": "no_encontrado",
                        "nit": nit_limpio,
                        "mensaje": res_dup.get("error") or "No se encontró registro tipo Duplicado en MyJCC."
                    }
            return {
                "resultado": "omitido_duplicado",
                "nit": raw_nit,
                "mensaje": f"La sociedad con NIT {raw_nit} ya cuenta con tarjeta registrada en el sistema."
            }

        # 2. Obtener datos de la JCC (precargados o consulta vía JccClient con auditoría automática)
        item = item_precargado
        if not item:
            consulta = await self.jcc_client.consultar_registro(
                documento=nit_limpio,
                tipo_tarjeta="sociedades",
                tipo=tipo_tramite,
                client_id=cid
            )
            # A. Falla técnica / infraestructura (VPN desconectada, timeout, error de red o servidor)
            if consulta and consulta.get("es_error_conexion"):
                return {
                    "resultado": "error_conexion",
                    "nit": nit_limpio,
                    "mensaje": consulta.get("error") or "Fallo de conexión con la API externa de la JCC (Verifique VPN o disponibilidad del servicio)."
                }

            # B. Respuesta de negocio: JCC respondió pero la sociedad no existe o no es apta
            if not consulta or not consulta.get("encontrado") or not consulta.get("data"):
                error_msg = consulta.get("error") if consulta else "Sociedad no encontrada en los servicios de la JCC."
                return {
                    "resultado": "no_encontrado",
                    "nit": nit_limpio,
                    "mensaje": error_msg or "No se encontró registro oficial activo de sociedad en la JCC."
                }
            item = consulta["data"]

        # 3. Resolución de fotografía Base64 si no vino incluida
        foto_b64 = item.get("pdf") or item.get("foto")
        if not foto_b64:
            try:
                consulta_foto = await self.jcc_client.consultar_registro(
                    documento=nit_limpio,
                    tipo_tarjeta="sociedades",
                    tipo=tipo_tramite,
                    client_id=cid
                )
                if consulta_foto and consulta_foto.get("data"):
                    foto_b64 = consulta_foto["data"].get("pdf") or consulta_foto["data"].get("foto")
            except Exception as e:
                logger.warning(f"[EmisionEngine] No fue posible obtener foto complementaria para sociedad {nit_limpio}: {e}")

        # Control estricto de duplicados en BD (Nivel 2 con NIT canónico y expediente confirmados por JCC)
        confirmed_nit = item.get("nit") or item.get("NIT") or raw_nit
        confirmed_expd = item.get("no_expd") or item.get("NO_EXPD")
        existe_confirmado = await self.repository.exists_society(confirmed_nit, cid, no_expd=confirmed_expd)
        if existe_confirmado:
            return {
                "resultado": "omitido_duplicado",
                "nit": confirmed_nit,
                "mensaje": f"La sociedad con NIT {confirmed_nit} (Exp. {confirmed_expd}) ya cuenta con tarjeta registrada en el sistema."
            }

        # 4. Construcción y persistencia con estado inicial 'Emitida'
        sociedad_data = {
            "no_expd": item.get("no_expd", 0),
            "razon_social": item.get("razon_social", ""),
            "nit": confirmed_nit,
            "tipo_sociedad": item.get("tipo_sociedad", "SOCIEDAD DE CONTADORES"),
            "inscripcion": item.get("inscripcion"),
            "fecha_radicacion": item.get("fecha_radicacion"),
            "estado_sociedad": item.get("estado_sociedad", "ACTIVO"),
            "resolucion": item.get("resolucion", ""),
            "fecha_resolucion": item.get("fecha_resolucion"),
            "acta_jcc": str(item.get("acta_jcc")) if item.get("acta_jcc") is not None else None,
            "estado_solicitud": item.get("estado_solicitud"),
            "tipo_solicitud": item.get("tipo_solicitud"),
            "correo": item.get("correo", ""),
            "representante_legal": item.get("representante_legal", ""),
            "tipo_asociado": tipo_tramite,
            "estado": EstadoTarjetaEnum.EMITIDA.value,
            "foto": foto_b64
        }

        try:
            new_id = await self.repository.create_sociedades(sociedad_data, cid)
            return {
                "resultado": "emitido_exitosamente",
                "id": new_id,
                "nit": item.get("nit") or raw_nit,
                "estado_inicial": EstadoTarjetaEnum.EMITIDA.value,
                "mensaje": "Tarjeta digital de sociedad emitida exitosamente."
            }
        except Exception as e:
            logger.error(f"[EmisionEngine] Error al insertar sociedad {raw_nit}: {e}")
            return {
                "resultado": "error",
                "nit": raw_nit,
                "mensaje": f"Error en base de datos al guardar sociedad: {str(e)}"
            }

    async def procesar_lote_emision(
        self,
        identificaciones: List[str],
        tipo_tarjeta: str = "contadores",
        tipo_tramite: str = "primeraVez",
        client_id: Optional[int] = None,
        lote_id: Optional[int] = None,
        items_precargados_map: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Orquesta el procesamiento iterativo de un lote de emisión (HU-JCC-006).
        Si se suministra lote_id, actualiza el progreso en la tabla de lotes.
        """
        cid = client_id
        items_precargados_map = items_precargados_map or {}

        resumen = {
            "lote_id": lote_id,
            "total_recibidos": len(identificaciones),
            "procesados": 0,
            "creados": 0,
            "omitidos_duplicados": 0,
            "no_encontrados": 0,
            "no_aptos": 0,
            "errores_conexion": 0,
            "errores": 0,
            "abortado_por_conexion": False,
            "detalles": []
        }

        consecutive_conn_errors = 0
        CIRCUIT_BREAKER_LIMIT = 3
        abortado = False

        for idx, doc_raw in enumerate(identificaciones):
            doc = str(doc_raw).strip()
            if not doc:
                continue

            item_precargado = items_precargados_map.get(doc)

            if tipo_tarjeta == "sociedades":
                res = await self.emitir_sociedad_individual(
                    nit=doc,
                    tipo_tramite=tipo_tramite,
                    client_id=cid,
                    item_precargado=item_precargado
                )
            else:
                res = await self.emitir_contador_individual(
                    documento=doc,
                    tipo_tramite=tipo_tramite,
                    client_id=cid,
                    item_precargado=item_precargado
                )

            resumen["procesados"] += 1
            resultado_key = res.get("resultado")

            if resultado_key == "emitido_exitosamente":
                resumen["creados"] += 1
                consecutive_conn_errors = 0
            elif resultado_key == "omitido_duplicado":
                resumen["omitidos_duplicados"] += 1
            elif resultado_key in ("no_encontrado", "no_apto"):
                resumen["no_encontrados"] += 1
                resumen["no_aptos"] += 1
                consecutive_conn_errors = 0
            elif resultado_key == "error_conexion":
                resumen["errores_conexion"] += 1
                consecutive_conn_errors += 1
            else:
                resumen["errores"] += 1

            resumen["detalles"].append(res)

            # Actualizar progreso en base de datos si existe lote_id
            if lote_id:
                await self.repository.update_emision_lote_item(
                    lote_id=lote_id,
                    documento=doc,
                    resultado=resultado_key,
                    tarjeta_id=res.get("id"),
                    mensaje_detalle=res.get("mensaje"),
                    client_id=cid
                )

                # Actualizar cabecera del lote cada 10 registros o al final
                if (idx + 1) % 10 == 0 or (idx + 1) == len(identificaciones):
                    fallos_totales = resumen["no_aptos"] + resumen["errores"] + resumen["errores_conexion"]
                    await self.repository.update_emision_lote_progress(
                        lote_id=lote_id,
                        procesados=resumen["procesados"],
                        exitosos=resumen["creados"],
                        duplicados=resumen["omitidos_duplicados"],
                        fallidos=fallos_totales,
                        estado="PROCESANDO" if (idx + 1) < len(identificaciones) else "FINALIZADO",
                        mensaje=f"{resumen['procesados']}/{resumen['total_recibidos']} procesados.",
                        finalizado=(idx + 1) == len(identificaciones),
                        client_id=cid
                    )

            # Circuit breaker: Si se acumulan 3 fallas consecutivas de red/VPN, abortar inmediatamente el lote
            if consecutive_conn_errors >= CIRCUIT_BREAKER_LIMIT:
                logger.error(
                    f"[EmisionEngine] Circuit Breaker activado en Lote #{lote_id}: {consecutive_conn_errors} fallos consecutivos de red con JCC. "
                    f"Abortando procesamiento del lote para evitar esperas y timeouts innecesarios."
                )
                abortado = True
                resumen["abortado_por_conexion"] = True

                # Marcar los registros restantes del lote como abortados
                restantes = identificaciones[idx + 1:]
                for remaining_doc in restantes:
                    rem_doc = str(remaining_doc).strip()
                    if not rem_doc:
                        continue
                    res_abort = {
                        "resultado": "error_conexion",
                        "documento": rem_doc,
                        "mensaje": "Lote abortado: Falla recurrente de conectividad con la API externa de JCC (Verifique VPN o disponibilidad del servicio)."
                    }
                    resumen["detalles"].append(res_abort)
                    resumen["procesados"] += 1
                    resumen["errores_conexion"] += 1
                    if lote_id:
                        await self.repository.update_emision_lote_item(
                            lote_id=lote_id,
                            documento=rem_doc,
                            resultado="error_conexion",
                            tarjeta_id=None,
                            mensaje_detalle=res_abort["mensaje"],
                            client_id=cid
                        )
                break

            # Pausa microscópica para ceder el event loop
            if (idx + 1) % 25 == 0:
                await asyncio.sleep(0.05)

        if lote_id:
            estado_final = "FALLIDO" if abortado else "FINALIZADO"
            msg_final = (
                f"Lote abortado por falla crítica de conexión externa con JCC (VPN desconectada o servicio inalcanzable)."
                if abortado
                else f"Lote finalizado: {resumen['creados']} credenciales emitidas."
            )
            fallos_totales = resumen["no_aptos"] + resumen["errores"] + resumen["errores_conexion"]
            await self.repository.update_emision_lote_progress(
                lote_id=lote_id,
                procesados=resumen["procesados"],
                exitosos=resumen["creados"],
                duplicados=resumen["omitidos_duplicados"],
                fallidos=fallos_totales,
                estado=estado_final,
                mensaje=msg_final,
                finalizado=True,
                client_id=cid
            )

        return resumen


    async def sincronizar_estado_tarjeta_individual(
        self,
        documento_o_nit: str,
        tipo_tarjeta: str = "contadores",
        client_id: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        HU-JCC-015: Consulta en tiempo real el estado en MYJCC y aplica novedades
        (inhabilitación, suspensión, cancelación o fallecimiento).
        """
        doc_limpio = "".join(c for c in str(documento_o_nit).strip() if c.isalnum())
        if not doc_limpio:
            return {"resultado": "error", "mensaje": "Identificación vacía o inválida."}

        # 1. Obtener registro local
        local_card = await self.repository.get_tarjeta_by_documento_or_nit(
            documento_o_nit=str(documento_o_nit).strip(),
            tipo_tarjeta=tipo_tarjeta,
            client_id=client_id
        )
        if not local_card:
            return {
                "resultado": "no_encontrado_local",
                "documento": doc_limpio,
                "mensaje": f"Tarjeta {tipo_tarjeta} no existe localmente en BD."
            }

        tarjeta_id = local_card["id"]
        estado_actual = local_card.get("estado", "Emitida")

        # 2. Consultar estado oficial en MYJCC
        consulta = await self.jcc_client.consultar_registro(
            documento=doc_limpio,
            tipo_tarjeta=tipo_tarjeta,
            tipo="modificacion" if tipo_tarjeta == "sociedades" else "primeraVez",
            client_id=client_id
        )

        if consulta and consulta.get("es_error_conexion"):
            return {
                "resultado": "error_conexion",
                "id": tarjeta_id,
                "documento": doc_limpio,
                "mensaje": consulta.get("error") or "Fallo de conexión externa con la API JCC."
            }

        if not consulta or not consulta.get("encontrado") or not consulta.get("data"):
            return {
                "resultado": "sin_novedad",
                "id": tarjeta_id,
                "documento": doc_limpio,
                "mensaje": "Titular sin novedades reportadas en JCC."
            }

        data_jcc = consulta["data"]
        estado_jcc = (
            data_jcc.get("estado_sociedad") if tipo_tarjeta == "sociedades" else data_jcc.get("estado_contador")
        ) or "ACTIVO"
        estado_jcc_upper = str(estado_jcc).strip().upper()
        resolucion = data_jcc.get("resolucion")

        # Novedades que inhabilitan la credencial
        novedades_inactivantes = ["CANCELADO", "SANCIONADO", "SUSPENDIDO", "FALLECIDO", "INACTIVO", "INHABILITADO", "RETIRADO"]

        es_novedad = any(nov in estado_jcc_upper for nov in novedades_inactivantes)

        if es_novedad:
            nuevo_estado = "Cancelada" if any(k in estado_jcc_upper for k in ["CANCELADO", "FALLECIDO"]) else "Inactiva"
            if estado_actual != nuevo_estado:
                await self.repository.actualizar_estado_por_novedad_jcc(
                    tarjeta_id=tarjeta_id,
                    tipo_tarjeta=tipo_tarjeta,
                    nuevo_estado=nuevo_estado,
                    novedad_jcc=estado_jcc_upper,
                    resolucion=resolucion,
                    client_id=client_id
                )
                logger.warning(f"[HU-JCC-015] Tarjeta #{tarjeta_id} ({doc_limpio}) actualizada a '{nuevo_estado}' por novedad JCC: {estado_jcc_upper}")
                return {
                    "resultado": "estado_actualizado",
                    "id": tarjeta_id,
                    "documento": doc_limpio,
                    "mensaje": f"Novedad aplicada: Credencial cambiada a '{nuevo_estado}' (Causa: {estado_jcc_upper})"
                }
            else:
                return {
                    "resultado": "sin_novedad",
                    "id": tarjeta_id,
                    "documento": doc_limpio,
                    "mensaje": f"Credencial ya se encontraba en estado '{nuevo_estado}'"
                }

        # Estado continúa Activo / Vigente
        return {
            "resultado": "sin_novedad",
            "id": tarjeta_id,
            "documento": doc_limpio,
            "mensaje": "Estado confirmado activo y vigente en MYJCC"
        }
