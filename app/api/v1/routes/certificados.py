import time
import uuid
from fastapi import APIRouter, Depends, Query, Path, HTTPException, Request, status, Response
from typing import Optional
from app.schemas.certificados import ProcesarCertificadoRequest, CertificadosListResponse, CertificadoItemResponse
from app.services.auditoria_certificados_service import (
    registrar_auditoria_certificado,
    reset_audit_context,
    set_audit_context,
)
from app.services.certificados_service import CertificadosService
from app.services.certificado_pdf_service import CertificadoPdfService
from app.core.permissions import PERMISSIONS, require_permission

router = APIRouter()
certificados_service = CertificadosService()
certificado_pdf_service = CertificadoPdfService()

@router.get(
    "",
    response_model=CertificadosListResponse,
    summary="Listar certificados unificados para el MFE",
    dependencies=[Depends(require_permission(PERMISSIONS.CERT_LISTADO))],
)
async def listar_certificados(
    search: Optional[str] = Query(None, description="Término de búsqueda: certificado, NIT, documento o nombre"),
    tipo: Optional[str] = Query("todos", description="Filtro de titular: todos, contador, sociedad"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100)
):
    result = await certificados_service.listar_certificados(
        search=search,
        tipo=tipo,
        page=page,
        page_size=page_size
    )
    return result

@router.post(
    "/procesar",
    deprecated=True,
    summary="[DEPRECADO] Recepción y procesamiento de certificados desde MyJCC (migrar a /user/certificados/procesar)",
)
async def procesar_certificado_deprecated(request: Request, req: ProcesarCertificadoRequest):
    started_at = time.perf_counter()
    data = req.dict()
    n_cert = str(req.N_CERTIFICADO or "").strip()
    tipo_persona = str(data.get("tipo") or "").strip().lower() or None
    correlation_id = (
        request.headers.get("x-correlation-id")
        or request.headers.get("x-request-id")
        or str(uuid.uuid4())
    )
    endpoint_canonical = "/apig/tardigitales/certificados/procesar"
    full_url = str(request.url)
    ctx_tokens = set_audit_context(
        correlation_id=correlation_id,
        numero_certificado=n_cert,
        tipo_persona=tipo_persona,
    )
    try:
        guardado = await certificados_service.procesar_solicitud_myjcc(data)
        pdf_bytes = guardado.get("pdf_bytes") or certificado_pdf_service.generar_pdf(data)
        sig_code = str(guardado["signature_code"]) if guardado.get("signature_code") else None

        headers = {
            "Content-Disposition": f'attachment; filename="certificado-{req.N_CERTIFICADO}.pdf"',
            "X-Numero-Certificado": req.N_CERTIFICADO,
            "X-Origen-Documento": guardado.get("origen", "GENERADO"),
            "X-Firma-Camercloud": "FIRMADO" if sig_code else "PENDIENTE",
            "X-Correlation-Id": correlation_id,
            "Deprecation": "true",
            "X-Successor-Endpoint": "/apig/tardigitales/user/certificados/procesar",
        }
        if sig_code:
            headers["X-Signature-Code"] = sig_code

        duracion_ms = int((time.perf_counter() - started_at) * 1000)
        await registrar_auditoria_certificado(
            canal="MYJCC_IN",
            operacion="procesar_certificado",
            metodo="POST",
            endpoint=endpoint_canonical,
            url=full_url,
            codigo_http=200,
            duracion_ms=duracion_ms,
            numero_certificado=n_cert,
            tipo_persona=tipo_persona,
            correlation_id=correlation_id,
            signature_code=sig_code,
            parametros_peticion=data,
            cuerpo_respuesta_peticion={
                "tipo_respuesta": "application/pdf",
                "archivo": f"certificado-{req.N_CERTIFICADO}.pdf",
                "tamano_bytes": len(pdf_bytes) if pdf_bytes else 0,
                "tamano_kb": round((len(pdf_bytes) / 1024), 2) if pdf_bytes else 0,
                "origen_documento": guardado.get("origen", "GENERADO"),
                "firma_camercloud": "FIRMADO" if sig_code else "PENDIENTE",
                "signature_code": sig_code,
            },
        )

        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers=headers,
        )
    except HTTPException as http_exc:
        duracion_ms = int((time.perf_counter() - started_at) * 1000)
        await registrar_auditoria_certificado(
            canal="MYJCC_IN",
            operacion="procesar_certificado",
            metodo="POST",
            endpoint=endpoint_canonical,
            url=full_url,
            codigo_http=http_exc.status_code,
            duracion_ms=duracion_ms,
            numero_certificado=n_cert,
            tipo_persona=tipo_persona,
            correlation_id=correlation_id,
            parametros_peticion=data,
            cuerpo_respuesta_peticion={"detail": http_exc.detail},
        )
        raise
    except Exception as exc:
        duracion_ms = int((time.perf_counter() - started_at) * 1000)
        await registrar_auditoria_certificado(
            canal="MYJCC_IN",
            operacion="procesar_certificado",
            metodo="POST",
            endpoint=endpoint_canonical,
            url=full_url,
            codigo_http=500,
            duracion_ms=duracion_ms,
            numero_certificado=n_cert,
            tipo_persona=tipo_persona,
            correlation_id=correlation_id,
            parametros_peticion=data,
            cuerpo_respuesta_peticion={"error": str(exc)},
        )
        raise
    finally:
        reset_audit_context(ctx_tokens)

@router.get(
    "/{n_certificado}",
    response_model=CertificadoItemResponse,
    summary="Obtener detalle de un certificado",
    dependencies=[Depends(require_permission(PERMISSIONS.CERT_DETALLE, PERMISSIONS.CERT_LISTADO))],
)
async def obtener_detalle(n_certificado: str = Path(..., description="Número único de certificado")):
    cert = await certificados_service.obtener_por_numero(n_certificado)
    if not cert:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Certificado no encontrado")
    return cert

@router.get(
    "/{n_certificado}/pdf",
    summary="Descargar PDF oficial del certificado",
    dependencies=[Depends(require_permission(PERMISSIONS.CERT_DESCARGAR))],
)
async def descargar_pdf(n_certificado: str = Path(..., description="Número único de certificado")):
    pdf_bytes, origen_doc, sig_code = await certificados_service.obtener_pdf_certificado(n_certificado)
    headers = {
        "Content-Disposition": f'attachment; filename="certificado-{n_certificado}.pdf"',
        "X-Numero-Certificado": n_certificado,
        "X-Origen-Documento": origen_doc,
        "X-Firma-Camercloud": "FIRMADO" if sig_code else "PENDIENTE",
    }
    if sig_code:
        headers["X-Signature-Code"] = str(sig_code)

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers=headers,
    )

