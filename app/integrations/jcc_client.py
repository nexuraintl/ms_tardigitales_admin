import os
import time
import logging
import httpx
from typing import Dict, Any, Optional, List
from app.services.auditoria_service import AuditoriaService
from app.repositories.tarjetas_repository import TarjetasRepository
from app.constants import DEFAULT_CLIENT_ID
from app.core.db_config import get_config_secret, get_jcc_api_base_url, get_php_bridge_secret, get_php_bridge_url

logger = logging.getLogger("jcc_client")



class JccClient:

    def __init__(self, auditoria_service: Optional[AuditoriaService] = None):
        self.last_url: str = ""
        self.last_metodo: str = "POST"
        self.auditoria = auditoria_service or AuditoriaService(TarjetasRepository())

    def _normalizar_respuesta(self, data: Dict[str, Any]) -> Dict[str, Any]:
        if "data" in data and isinstance(data["data"], dict):
            inner_data = data["data"]
            if "respuesta" in inner_data and isinstance(inner_data["respuesta"], dict):
                return inner_data["respuesta"]
        return data

    def _normalizar_foto_b64(self, raw_foto: Any) -> Optional[str]:
        """
        Normaliza una cadena de foto/PDF en Base64 retornada por la API JCC.
        Solo descarta mensajes de error/inexistencia en cadenas cortas para evitar
        falsos positivos al buscar la subcadena 'error' dentro de un Base64 válido.
        """
        if not raw_foto:
            return None
        foto_str = str(raw_foto).strip()
        if not foto_str:
            return None
        if foto_str.startswith("data:"):
            comma_idx = foto_str.find(",")
            payload = foto_str[comma_idx + 1:].strip() if comma_idx >= 0 else ""
            if not payload:
                return None
            if len(payload) < 200:
                lower = payload.lower()
                if "no existe" in lower or "error" in lower:
                    return None
            return foto_str
        if len(foto_str) < 200:
            lower = foto_str.lower()
            if "no existe" in lower or "error" in lower:
                return None
        return f"data:image/jpeg;base64,{foto_str}"

    def _limpiar_documento(self, documento: str, tipo_tarjeta: str) -> str:
        """
        Limpia el documento según el tipo de tarjeta.
        - Contadores: Solo alfanuméricos (quita guiones, puntos, espacios).
        - Sociedades: Extrae únicamente la raíz del NIT antes del guion (-),
          ya que la API de la JCC rechaza el dígito de verificación en la consulta individual.
        """
        if not documento:
            return ""
        doc_str = str(documento).strip()
        if tipo_tarjeta == "sociedades":
            if "-" in doc_str:
                doc_str = doc_str.split("-")[0].strip()
            clean_digits = "".join(c for c in doc_str if c.isalnum())
            if len(clean_digits) == 10 and clean_digits.isdigit():
                clean_digits = clean_digits[:9]
            return clean_digits
        else:
            return "".join(c for c in doc_str if c.isalnum())

    async def consultar_registro(
        self,
        documento: str,
        tipo_tarjeta: str = "contadores",
        tipo: str = "",
        client_id: Optional[int] = None,
        cambiar_estado: bool = False
    ) -> Dict[str, Any]:
        documento_limpio = self._limpiar_documento(documento, tipo_tarjeta) if documento else ""

        resolved_client_id = client_id or DEFAULT_CLIENT_ID
        base_url, host_header = await get_jcc_api_base_url(resolved_client_id)
        bearer_token = (await get_config_secret("JCC_API_BEARER_TOKEN", resolved_client_id) or "").strip()
        prod_endpoint = "/sociedades/" if tipo_tarjeta == "sociedades" else "/contadores/"
        url = f"{base_url}{prod_endpoint}"
        self.last_url = url
        self.last_metodo = "POST"

        tipo_final = tipo if tipo else ("modificacion" if tipo_tarjeta == "sociedades" else "primeraVez")

        payload = {
            "tipo": tipo_final,
            "documento": documento_limpio,
            "cambiarEstado": bool(cambiar_estado)
        }

        headers = {
            "Authorization": f"Bearer {bearer_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
        }
        if host_header:
            headers["Host"] = host_header
        if "/api/TarjetasDigitales" in base_url:
            bridge_secret = await get_php_bridge_secret(resolved_client_id)
            if bridge_secret:
                headers["X-Bridge-Secret"] = bridge_secret

        start_time = time.perf_counter()

        try:
            async with httpx.AsyncClient(timeout=120.0, verify=False) as client:
                response = await client.post(url, json=payload, headers=headers)

            duracion_ms = int((time.perf_counter() - start_time) * 1000)

            # Extraer cuerpo para auditoría
            try:
                cuerpo_audit = response.json() if response.status_code == 200 else {"http_status": response.status_code, "body": response.text}
            except Exception:
                cuerpo_audit = {"http_status": response.status_code, "raw": response.text}

            # Registro automático e incondicional de auditoría API (Obligación Contractual)
            try:
                await self.auditoria.registrar(
                    client_id=resolved_client_id,
                    tipo_tarjeta=tipo_tarjeta,
                    tipo=tipo_final,
                    metodo="POST",
                    url=url,
                    parametros_peticion=payload,
                    cuerpo_respuesta=cuerpo_audit,
                    duracion_ms=duracion_ms,
                    codigo_http=response.status_code
                )
            except Exception as audit_err:
                logger.error(f"[JccClient] Error al registrar auditoría API: {audit_err}")

            if response.status_code == 200:
                raw_data = response.json()
                data = self._normalizar_respuesta(raw_data)

                if "error" in data and data["error"]:
                    return {
                        "encontrado": False,
                        "data": None,
                        "disponibles": [],
                        "es_error_conexion": False,
                        "error": data["error"]
                    }
                
                disponibles = data.get("disponibles", [])
                pdf = data.get("pdf")
                
                if not disponibles and not pdf:
                    return {
                        "encontrado": False,
                        "data": None,
                        "disponibles": [],
                        "es_error_conexion": False
                    }

                disponibles_limpios = []
                for raw_item in (disponibles if disponibles else [{}]):
                    raw_foto = pdf or raw_item.get("PDF") or raw_item.get("pdf") or raw_item.get("FOTO") or raw_item.get("foto") or ""
                    foto_b64 = self._normalizar_foto_b64(raw_foto)

                    clean_record = {
                        "no_tarjeta": raw_item.get("NO_TARJETA") or raw_item.get("no_tarjeta", ""),
                        "nombres": raw_item.get("NOMBRES") or raw_item.get("nombres", ""),
                        "primer_apellido": raw_item.get("PRIMER_APELLIDO") or raw_item.get("primer_apellido", ""),
                        "segundo_apellido": raw_item.get("SEGUNDO_APELLIDO") or raw_item.get("segundo_apellido", ""),
                        "no_expd": raw_item.get("NO_EXPD") or raw_item.get("EXPEDIENTE") or raw_item.get("no_expd", 0),
                        "tipo_documento": raw_item.get("TIPO_DOCUMENTO") or raw_item.get("tipo_documento", "CC"),
                        "no_documento": str(raw_item.get("NO_DOCUMENTO") or raw_item.get("no_documento") or documento_limpio),
                        "raw_no_documento": raw_item.get("NO_DOCUMENTO") or raw_item.get("no_documento"),
                        "universidad": raw_item.get("UNIVERSIDAD") or raw_item.get("universidad", ""),
                        "estado_contador": raw_item.get("ESTADO_CONTADOR") or raw_item.get("estado_contador", "ACTIVO"),
                        "resolucion": raw_item.get("RESOLUCION") or raw_item.get("resolucion", ""),
                        "fecha_estado": raw_item.get("FECHA_ESTADO") or raw_item.get("fecha_estado"),
                        "fecha_radicacion": raw_item.get("FECHA_RADICACION") or raw_item.get("fecha_radicacion"),
                        "fecha_resolucion": raw_item.get("FECH_RESOLU") or raw_item.get("FECHA_RESOLUCION") or raw_item.get("fecha_resolucion"),
                        "acta_jcc": raw_item.get("ACTA_JCC") or raw_item.get("acta_jcc"),
                        "fecha_grado": raw_item.get("FECHA_GRADO") or raw_item.get("fecha_grado"),
                        "seccional": raw_item.get("SECCIONAL") or raw_item.get("seccional", ""),
                        "correo": raw_item.get("EMAIL") or raw_item.get("correo", ""),
                        "razon_social": raw_item.get("RAZON_SOCIAL") or raw_item.get("razon_social", ""),
                        "nit": str(raw_item.get("NIT") or raw_item.get("nit") or documento_limpio),
                        "raw_nit": raw_item.get("NIT") or raw_item.get("nit"),
                        "tipo_sociedad": raw_item.get("TIPO_SOCIEDAD") or raw_item.get("tipo_sociedad", "SOCIEDAD DE CONTADORES"),
                        "inscripcion": raw_item.get("INSCRIPCION") or raw_item.get("inscripcion"),
                        "estado_sociedad": raw_item.get("ESTADO_SOCIEDAD") or raw_item.get("estado_sociedad", "ACTIVO"),
                        "estado_solicitud": raw_item.get("ESTADO_SOLICITUD") or raw_item.get("estado_solicitud"),
                        "tipo_solicitud": raw_item.get("TIPO_SOLICITUD") or raw_item.get("tipo_solicitud"),
                        "representante_legal": raw_item.get("REPRESENTANTE_LEGAL") or raw_item.get("representante_legal", ""),
                        "foto": foto_b64,
                        "pdf": foto_b64
                    }
                    disponibles_limpios.append(clean_record)

                return {
                    "encontrado": True,
                    "es_error_conexion": False,
                    "data": disponibles_limpios[0] if disponibles_limpios else None,
                    "disponibles": disponibles_limpios
                }
            else:
                es_servidor = response.status_code >= 500
                return {
                    "encontrado": False,
                    "es_error_conexion": es_servidor,
                    "data": None,
                    "error": f"Error de comunicación HTTP {response.status_code} desde la API JCC"
                }

        except Exception as e:
            duracion_ms = int((time.perf_counter() - start_time) * 1000)
            err_detail = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
            try:
                await self.auditoria.registrar(
                    client_id=resolved_client_id,
                    tipo_tarjeta=tipo_tarjeta,
                    tipo=tipo_final,
                    metodo="POST",
                    url=url,
                    parametros_peticion=payload,
                    cuerpo_respuesta={"error_conexion": err_detail},
                    duracion_ms=duracion_ms,
                    codigo_http=502
                )
            except Exception as audit_err:
                logger.error(f"[JccClient] Error al registrar auditoría API tras fallo de red: {audit_err}")

            return {
                "encontrado": False,
                "es_error_conexion": True,
                "data": None,
                "error": f"Error de conexión con la API de la JCC (posible VPN inactiva o servicio inaccesible): {err_detail}"
            }

    async def consultar_all(
        self,
        no_expd: Any,
        tipo_tarjeta: str = "contadores",
        client_id: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        Consulta el endpoint /consultasall/ de la API JCC (a través del puente PHP VPN si está activo).
        A diferencia de /contadores/ y /sociedades/, este endpoint retorna los datos actualizados
        incluso cuando la tarjeta digital ya fue activada.
        Payload esperado por JCC (la clave JSON sigue siendo "documento", pero recibe el número de expediente):
          {"tipo": "contador" | "sociedad", "documento": "<no_expd>"}
        Respuesta esperada de JCC:
          {"resultado": [{...}], "pdf": "<base64 | mensaje>"}
        """
        tipo_norm = "sociedades" if (tipo_tarjeta and "sociedad" in str(tipo_tarjeta).lower()) else "contadores"
        tipo_payload = "sociedad" if tipo_norm == "sociedades" else "contador"
        no_expd_limpio = "".join(c for c in str(no_expd).strip() if c.isdigit()) if no_expd is not None else ""

        resolved_client_id = client_id or DEFAULT_CLIENT_ID
        base_url, host_header = await get_jcc_api_base_url(resolved_client_id)
        bearer_token = (await get_config_secret("JCC_API_BEARER_TOKEN", resolved_client_id) or "").strip()
        url = f"{base_url}/consultasall/"
        self.last_url = url
        self.last_metodo = "POST"

        payload = {
            "tipo": tipo_payload,
            "documento": no_expd_limpio
        }

        headers = {
            "Authorization": f"Bearer {bearer_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
        }
        if host_header:
            headers["Host"] = host_header
        if "/api/TarjetasDigitales" in base_url:
            bridge_secret = await get_php_bridge_secret(resolved_client_id)
            if bridge_secret:
                headers["X-Bridge-Secret"] = bridge_secret

        start_time = time.perf_counter()

        try:
            async with httpx.AsyncClient(timeout=120.0, verify=False) as client:
                response = await client.post(url, json=payload, headers=headers)

            duracion_ms = int((time.perf_counter() - start_time) * 1000)

            try:
                cuerpo_audit = response.json() if response.status_code == 200 else {"http_status": response.status_code, "body": response.text}
            except Exception:
                cuerpo_audit = {"http_status": response.status_code, "raw": response.text}

            try:
                await self.auditoria.registrar(
                    client_id=resolved_client_id,
                    tipo_tarjeta=tipo_norm,
                    tipo="consultasall",
                    metodo="POST",
                    url=url,
                    parametros_peticion=payload,
                    cuerpo_respuesta=cuerpo_audit,
                    duracion_ms=duracion_ms,
                    codigo_http=response.status_code
                )
            except Exception as audit_err:
                logger.error(f"[JccClient] Error al registrar auditoría API (consultasall): {audit_err}")

            if response.status_code == 200:
                raw_data = response.json()
                data = self._normalizar_respuesta(raw_data)

                if isinstance(data, dict) and data.get("error"):
                    return {
                        "encontrado": False,
                        "data": None,
                        "disponibles": [],
                        "es_error_conexion": False,
                        "error": data["error"]
                    }

                resultados = data.get("resultado") if isinstance(data, dict) else []
                if isinstance(resultados, dict):
                    resultados = [resultados]
                elif not isinstance(resultados, list):
                    resultados = []

                if not resultados:
                    return {
                        "encontrado": False,
                        "data": None,
                        "disponibles": [],
                        "es_error_conexion": False
                    }

                root_foto = (
                    data.get("FOTO") or data.get("foto") or data.get("PDF") or data.get("pdf") or ""
                    if isinstance(data, dict) else ""
                )
                registros_limpios = []
                for raw_item in resultados:
                    if not isinstance(raw_item, dict):
                        continue

                    raw_foto = (
                        raw_item.get("FOTO") or raw_item.get("foto")
                        or raw_item.get("PDF") or raw_item.get("pdf")
                        or root_foto
                    )
                    foto_b64 = self._normalizar_foto_b64(raw_foto)

                    raw_no_doc = raw_item.get("NO_DOCUMENTO") if raw_item.get("NO_DOCUMENTO") is not None else raw_item.get("no_documento")
                    raw_nit = raw_item.get("NIT") if raw_item.get("NIT") is not None else raw_item.get("nit")

                    clean_record = {
                        "no_tarjeta": raw_item.get("NO_TARJETA") or raw_item.get("no_tarjeta"),
                        "nombres": raw_item.get("NOMBRES") or raw_item.get("nombres"),
                        "primer_apellido": raw_item.get("PRIMER_APELLIDO") or raw_item.get("primer_apellido"),
                        "segundo_apellido": raw_item.get("SEGUNDO_APELLIDO") or raw_item.get("segundo_apellido"),
                        "no_expd": raw_item.get("NO_EXPD") or raw_item.get("EXPEDIENTE") or raw_item.get("no_expd") or no_expd_limpio,
                        "tipo_documento": raw_item.get("TIPO_DOCUMENTO") or raw_item.get("tipo_documento"),
                        "no_documento": str(raw_no_doc) if raw_no_doc is not None else None,
                        "raw_no_documento": raw_no_doc,
                        "universidad": raw_item.get("UNIVERSIDAD") or raw_item.get("universidad"),
                        "estado_contador": raw_item.get("ESTADO_CONTADOR") or raw_item.get("estado_contador"),
                        "resolucion": raw_item.get("RESOLUCION") or raw_item.get("resolucion"),
                        "fecha_estado": raw_item.get("FECHA_ESTADO") or raw_item.get("fecha_estado"),
                        "fecha_radicacion": raw_item.get("FECHA_RADICACION") or raw_item.get("fecha_radicacion"),
                        "fecha_resolucion": raw_item.get("FECH_RESOLU") or raw_item.get("FECHA_RESOLUCION") or raw_item.get("fecha_resolucion"),
                        "acta_jcc": raw_item.get("ACTA_JCC") or raw_item.get("acta_jcc"),
                        "fecha_grado": raw_item.get("FECHA_GRADO") or raw_item.get("fecha_grado"),
                        "seccional": raw_item.get("SECCIONAL") or raw_item.get("seccional"),
                        "correo": raw_item.get("EMAIL") or raw_item.get("CORREO") or raw_item.get("correo"),
                        "razon_social": raw_item.get("RAZON_SOCIAL") or raw_item.get("razon_social"),
                        "nit": str(raw_nit) if raw_nit is not None else None,
                        "raw_nit": raw_nit,
                        "tipo_sociedad": raw_item.get("TIPO_SOCIEDAD") or raw_item.get("tipo_sociedad"),
                        "inscripcion": raw_item.get("INSCRIPCION") or raw_item.get("inscripcion"),
                        "estado_sociedad": raw_item.get("ESTADO_SOCIEDAD") or raw_item.get("estado_sociedad"),
                        "estado_solicitud": raw_item.get("ESTADO_SOLICITUD") or raw_item.get("estado_solicitud"),
                        "tipo_solicitud": raw_item.get("TIPO_SOLICITUD") or raw_item.get("tipo_solicitud"),
                        "tipo_tarjeta": raw_item.get("TIPO_TARJETA") or raw_item.get("tipo_tarjeta"),
                        "representante_legal": raw_item.get("REPRESENTANTE_LEGAL") or raw_item.get("representante_legal"),
                        "foto": foto_b64,
                        "pdf": foto_b64
                    }
                    registros_limpios.append(clean_record)

                if not registros_limpios:
                    return {
                        "encontrado": False,
                        "data": None,
                        "disponibles": [],
                        "es_error_conexion": False
                    }

                return {
                    "encontrado": True,
                    "es_error_conexion": False,
                    "data": registros_limpios[0],
                    "disponibles": registros_limpios
                }
            else:
                es_servidor = response.status_code >= 500
                return {
                    "encontrado": False,
                    "es_error_conexion": es_servidor,
                    "data": None,
                    "error": f"Error de comunicación HTTP {response.status_code} desde la API JCC (/consultasall/)"
                }

        except Exception as e:
            duracion_ms = int((time.perf_counter() - start_time) * 1000)
            try:
                await self.auditoria.registrar(
                    client_id=resolved_client_id,
                    tipo_tarjeta=tipo_norm,
                    tipo="consultasall",
                    metodo="POST",
                    url=url,
                    parametros_peticion=payload,
                    cuerpo_respuesta={"error_conexion": str(e)},
                    duracion_ms=duracion_ms,
                    codigo_http=502
                )
            except Exception as audit_err:
                logger.error(f"[JccClient] Error al registrar auditoría API (consultasall) tras fallo de red: {audit_err}")

            return {
                "encontrado": False,
                "es_error_conexion": True,
                "data": None,
                "error": f"Error de conexión con la API de la JCC (/consultasall/): {str(e)}"
            }

    async def consultar_estados_lote(
        self,
        documentos: List[str],
        tipo_tarjeta: str = "contadores",
        client_id: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        Consulta el estado real en lote mediante POST /consultas/ de la API JCC
        (a través del puente PHP VPN si está activo).
        - Para sociedades envía únicamente la raíz numérica del NIT (sin dígito de verificación).
        - Payload esperado por JCC:
          {"tipo": "contadores" | "sociedades", "documento": "[890212160, 63492487]"}
        - Respuesta esperada de JCC (posicional 1 a 1):
          {"resultado": [{"estado": "ACTIVO"}, {"estado": "FALLECIDO"}]}
        """
        tipo_norm = "sociedades" if (tipo_tarjeta and "sociedad" in str(tipo_tarjeta).lower()) else "contadores"

        docs_validos: List[str] = []
        docs_invalidos: List[str] = []
        vistos = set()

        for raw_doc in documentos:
            limpio = self._limpiar_documento(str(raw_doc or ""), tipo_norm)
            if not limpio or not limpio.isdigit():
                docs_invalidos.append(str(raw_doc or ""))
                continue
            if limpio not in vistos:
                vistos.add(limpio)
                docs_validos.append(limpio)

        if not docs_validos:
            return {
                "ok": True,
                "es_error_conexion": False,
                "estados": {},
                "invalidos": docs_invalidos,
                "error": None
            }

        resolved_client_id = client_id or DEFAULT_CLIENT_ID
        base_url, host_header = await get_jcc_api_base_url(resolved_client_id)
        bearer_token = (await get_config_secret("JCC_API_BEARER_TOKEN", resolved_client_id) or "").strip()
        url = f"{base_url}/consultas/"
        self.last_url = url
        self.last_metodo = "POST"

        payload = {
            "tipo": tipo_norm,
            "documento": "[" + ", ".join(docs_validos) + "]"
        }

        headers = {
            "Authorization": f"Bearer {bearer_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
        }
        if host_header:
            headers["Host"] = host_header
        if "/api/TarjetasDigitales" in base_url:
            bridge_secret = await get_php_bridge_secret(resolved_client_id)
            if bridge_secret:
                headers["X-Bridge-Secret"] = bridge_secret

        start_time = time.perf_counter()

        try:
            async with httpx.AsyncClient(timeout=120.0, verify=False) as client:
                response = await client.post(url, json=payload, headers=headers)

            duracion_ms = int((time.perf_counter() - start_time) * 1000)

            try:
                cuerpo_audit = response.json() if response.status_code == 200 else {"http_status": response.status_code, "body": response.text}
            except Exception:
                cuerpo_audit = {"http_status": response.status_code, "raw": response.text}

            try:
                await self.auditoria.registrar(
                    client_id=resolved_client_id,
                    tipo_tarjeta=tipo_norm,
                    tipo="consultas",
                    metodo="POST",
                    url=url,
                    parametros_peticion=payload,
                    cuerpo_respuesta=cuerpo_audit,
                    duracion_ms=duracion_ms,
                    codigo_http=response.status_code
                )
            except Exception as audit_err:
                logger.error(f"[JccClient] Error al registrar auditoría API (consultas): {audit_err}")

            if response.status_code != 200:
                return {
                    "ok": False,
                    "es_error_conexion": response.status_code >= 500,
                    "estados": {},
                    "invalidos": docs_invalidos,
                    "error": f"Error de comunicación HTTP {response.status_code} desde la API JCC (/consultas/)"
                }

            raw_data = response.json()
            data = self._normalizar_respuesta(raw_data) if isinstance(raw_data, dict) else {}

            if isinstance(data, dict) and data.get("error"):
                return {
                    "ok": False,
                    "es_error_conexion": False,
                    "estados": {},
                    "invalidos": docs_invalidos,
                    "error": f"Error reportado por API JCC (/consultas/): {data.get('error')}"
                }

            resultados = data.get("resultado") if isinstance(data, dict) else None
            if not isinstance(resultados, list):
                return {
                    "ok": False,
                    "es_error_conexion": False,
                    "estados": {},
                    "invalidos": docs_invalidos,
                    "error": "Respuesta inválida de API JCC (/consultas/): falta el arreglo 'resultado'."
                }

            if len(resultados) != len(docs_validos):
                return {
                    "ok": False,
                    "es_error_conexion": False,
                    "estados": {},
                    "invalidos": docs_invalidos,
                    "error": f"Desalineación en respuesta de /consultas/: enviados {len(docs_validos)}, recibidos {len(resultados)}."
                }

            estados_map: Dict[str, str] = {}
            for doc_key, item in zip(docs_validos, resultados):
                if isinstance(item, dict):
                    val = item.get("estado")
                    estados_map[doc_key] = "" if val is None else str(val).strip()
                else:
                    estados_map[doc_key] = ""

            return {
                "ok": True,
                "es_error_conexion": False,
                "estados": estados_map,
                "invalidos": docs_invalidos,
                "error": None
            }

        except Exception as e:
            duracion_ms = int((time.perf_counter() - start_time) * 1000)
            err_detail = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
            try:
                await self.auditoria.registrar(
                    client_id=resolved_client_id,
                    tipo_tarjeta=tipo_norm,
                    tipo="consultas",
                    metodo="POST",
                    url=url,
                    parametros_peticion=payload,
                    cuerpo_respuesta={"error_conexion": err_detail},
                    duracion_ms=duracion_ms,
                    codigo_http=502
                )
            except Exception as audit_err:
                logger.error(f"[JccClient] Error al registrar auditoría API (consultas) tras fallo de red: {audit_err}")

            return {
                "ok": False,
                "es_error_conexion": True,
                "estados": {},
                "invalidos": docs_invalidos,
                "error": f"Error de conexión con la API de la JCC (/consultas/): {err_detail}"
            }

    async def obtener_novedades(self, client_id: Optional[int] = None) -> Dict[str, Any]:
        """
        Consulta las novedades del bloque dinámico (bloqueDynamic) desde el CMS nx9.
        Endpoint puente: GET /api/TarjetasDigitales/infoBloqueNovedades
        """
        resolved_client_id = client_id or DEFAULT_CLIENT_ID
        try:
            base_url, host_header = await get_php_bridge_url(resolved_client_id)
            url = f"{base_url}/infoBloqueNovedades"
            self.last_url = url
            self.last_metodo = "GET"

            headers = {
                "Accept": "application/json",
                "User-Agent": "ms_tardigitales_admin/2.0",
            }
            if host_header:
                headers["Host"] = host_header

            async with httpx.AsyncClient(timeout=10.0, verify=False, follow_redirects=True) as client:
                response = await client.get(url, headers=headers)

            if response.status_code == 200:
                try:
                    return response.json()
                except ValueError as json_err:
                    logger.error(f"[JccClient] Respuesta no JSON del CMS nx9 al consultar novedades: {json_err}")
                    return {
                        "status": "error",
                        "code": 502,
                        "message": "El servidor CMS nx9 devolvió una respuesta inválida al consultar novedades.",
                        "detalle_tecnico": str(json_err),
                        "data": [],
                    }
            elif response.status_code == 404:
                return {
                    "status": "error",
                    "code": 404,
                    "message": "Bloque de novedades no encontrado o no configurado en el CMS nx9.",
                    "data": [],
                }
            elif response.status_code == 422:
                try:
                    err_data = response.json() if "application/json" in response.headers.get("content-type", "") else {}
                except ValueError:
                    err_data = {}
                msg = err_data.get("message", "El bloque configurado en nx9 no es de tipo bloqueDynamic o su formato es inválido.")
                return {
                    "status": "error",
                    "code": 422,
                    "message": msg,
                    "data": [],
                }
            else:
                return {
                    "status": "error",
                    "code": response.status_code,
                    "message": f"Error del servidor CMS nx9 al consultar novedades (HTTP {response.status_code}).",
                    "data": [],
                }
        except Exception as e:
            logger.error(f"[JccClient] Error de conexión al consultar novedades en CMS nx9: {e}")
            return {
                "status": "error",
                "code": 503,
                "message": f"No fue posible conectar con el servidor CMS nx9 para obtener las novedades: {str(e)}",
                "detalle_tecnico": str(e),
                "data": [],
            }

