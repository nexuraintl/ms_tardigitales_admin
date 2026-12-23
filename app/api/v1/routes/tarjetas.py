from fastapi import APIRouter, Depends, Request, Response, Query, HTTPException, Path, Body, Form, File, UploadFile, BackgroundTasks, status
from urllib.parse import urlsplit
from typing import List, Dict, Any, Optional
from app.constants import DEFAULT_CLIENT_ID
from app.services.tarjetas_service import TarjetasService
from app.utils.image_utils import ImageUtils
from app.core.permissions import AuthContext, PERMISSIONS, get_auth_context, require_permission
from app.schemas.tarjetas_schema import (
    ActivacionMovilRequestSchema,
    RegistroLecturaRequestSchema,
    ConsultaHistorialLecturasResponseSchema,
    TarjetaCreateSchema,
    ValidadorConfigSchema,
    BrandingCredentialsCreateSchema,
    BrandingCredentialsUpdateSchema,
    ConsultaTarjetaSchema,
    EmisionMasivaRequestSchema,
    InstitucionalConfigCreateSchema,
    InstitucionalConfigUpdateSchema
)

router = APIRouter()
service = TarjetasService()

@router.get("/list")
async def list_tarjetas(
    tipo_tarjeta: Optional[str] = Query(None, description="Filtrar por 'contadores' o 'sociedades'"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    page: int = Query(1, ge=1, description="Número de página a consultar"),
    page_size: int = Query(10, ge=1, le=50000, description="Cantidad de registros por página (máx 50000)"),
    texto: Optional[str] = Query(None, description="Búsqueda general por nombre completo, tarjeta profesional, expediente, documento o correo"),
    filtro_documento: Optional[str] = Query(None, description="Documento (contadores) o NIT (sociedades)"),
    filtro_expediente: Optional[str] = Query(None, description="Número de expediente"),
    filtro_resolucion: Optional[str] = Query(None, description="Número de resolución"),
    filtro_acta_jcc: Optional[str] = Query(None, description="Número de acta JCC"),
    filtro_no_tarjeta: Optional[str] = Query(None, description="Número de tarjeta (solo contadores)"),
    filtro_inscripcion: Optional[str] = Query(None, description="Inscripción (solo sociedades)"),
    filtro_correo: Optional[str] = Query(None, description="Correo electrónico"),
    order_by: Optional[str] = Query(None, description="Campo por el cual ordenar (ej: nombre_completo, fecha_emision)"),
    order_dir: str = Query("DESC", pattern="^(ASC|DESC)$", description="Dirección del ordenamiento: ASC o DESC"),
    fecha_resolucion_desde: Optional[str] = Query(None, description="Fecha de resolución inicial (YYYY-MM-DD)"),
    fecha_resolucion_hasta: Optional[str] = Query(None, description="Fecha de resolución final (YYYY-MM-DD)"),
    fecha_emision_desde: Optional[str] = Query(None, description="Fecha de emisión inicial (YYYY-MM-DD)"),
    fecha_emision_hasta: Optional[str] = Query(None, description="Fecha de emisión final (YYYY-MM-DD)"),
    fecha_radicacion_desde: Optional[str] = Query(None, description="Fecha de radicación inicial (YYYY-MM-DD)"),
    fecha_radicacion_hasta: Optional[str] = Query(None, description="Fecha de radicación final (YYYY-MM-DD)"),
    fecha_estado_desde: Optional[str] = Query(None, description="Fecha de estado inicial (YYYY-MM-DD)"),
    fecha_estado_hasta: Optional[str] = Query(None, description="Fecha de estado final (YYYY-MM-DD)"),
    fecha_grado_desde: Optional[str] = Query(None, description="Fecha de grado inicial (YYYY-MM-DD)"),
    fecha_grado_hasta: Optional[str] = Query(None, description="Fecha de grado final (YYYY-MM-DD)"),
    fecha_activacion_desde: Optional[str] = Query(None, description="Fecha de activación inicial (YYYY-MM-DD)"),
    fecha_activacion_hasta: Optional[str] = Query(None, description="Fecha de activación final (YYYY-MM-DD)"),
    estado_tarjeta: Optional[str] = Query(None, description="Estado de la tarjeta"),
    estado_contador: Optional[str] = Query(None, description="Estado del contador"),
    estado_sociedad: Optional[str] = Query(None, description="Estado de la sociedad"),
    tipo_asociado: Optional[str] = Query(None, description="Tipo de trámite / asociado"),
    tipo_documento: Optional[str] = Query(None, description="Tipo de documento (CC, CE, PPT) solo contadores"),
    version_firma: Optional[str] = Query(None, description="Versión de firma institucional"),
    auth_ctx: AuthContext = Depends(get_auth_context),
):
    if (tipo_tarjeta or "").lower() in ("sociedades", "sociedad", "society"):
        auth_ctx.ensure_any_permission(PERMISSIONS.SOC_LISTADO, PERMISSIONS.REP_SOC_LISTADO_CSV)
    elif (tipo_tarjeta or "").lower() in ("contadores", "contador", "accountant"):
        auth_ctx.ensure_any_permission(PERMISSIONS.CONT_LISTADO, PERMISSIONS.REP_CONT_LISTADO_CSV)
    else:
        auth_ctx.ensure_any_permission(
            PERMISSIONS.CONT_LISTADO,
            PERMISSIONS.REP_CONT_LISTADO_CSV,
            PERMISSIONS.SOC_LISTADO,
            PERMISSIONS.REP_SOC_LISTADO_CSV,
        )
    
    filtros = {
        "texto": texto,
        "documento": filtro_documento,
        "expediente": filtro_expediente,
        "resolucion": filtro_resolucion,
        "acta_jcc": filtro_acta_jcc,
        "no_tarjeta": filtro_no_tarjeta,
        "inscripcion": filtro_inscripcion,
        "correo": filtro_correo,
        "fecha_resolucion_desde": fecha_resolucion_desde,
        "fecha_resolucion_hasta": fecha_resolucion_hasta,
        "fecha_emision_desde": fecha_emision_desde,
        "fecha_emision_hasta": fecha_emision_hasta,
        "fecha_radicacion_desde": fecha_radicacion_desde,
        "fecha_radicacion_hasta": fecha_radicacion_hasta,
        "fecha_estado_desde": fecha_estado_desde,
        "fecha_estado_hasta": fecha_estado_hasta,
        "fecha_grado_desde": fecha_grado_desde,
        "fecha_grado_hasta": fecha_grado_hasta,
        "fecha_activacion_desde": fecha_activacion_desde,
        "fecha_activacion_hasta": fecha_activacion_hasta,
        "estado_tarjeta": estado_tarjeta,
        "estado_contador": estado_contador,
        "estado_sociedad": estado_sociedad,
        "tipo_asociado": tipo_asociado,
        "tipo_documento": tipo_documento,
        "version_firma": version_firma
    }
    
    return await service.list_tarjetas(
        tipo_tarjeta=tipo_tarjeta,
        client_id=client_id,
        page=page,
        page_size=page_size,
        filtros=filtros,
        order_by=order_by,
        order_dir=order_dir
    )

@router.get("/consult-registry")
async def consult_registry(
    documento: str = Query(..., min_length=3, description="Número de documento de identidad o NIT a consultar (obligatorio)"),
    tipo_tarjeta: str = Query("contadores", description="Tipo de registro ('contadores' o 'sociedades')"),
    tipo: Optional[str] = Query("", description="Tipo de consulta ('primeraVez', 'modificacion', etc.)"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    auth_ctx: AuthContext = Depends(get_auth_context),
):
    if (tipo_tarjeta or "").lower() in ("sociedades", "sociedad", "society"):
        auth_ctx.ensure_any_permission(
            PERMISSIONS.SOC_NUEVA_TARJETA,
            PERMISSIONS.SOC_REGENERAR,
            PERMISSIONS.REP_SOC_REGENERAR,
        )
    else:
        auth_ctx.ensure_any_permission(
            PERMISSIONS.CONT_NUEVA_TARJETA,
            PERMISSIONS.CONT_REGENERAR,
            PERMISSIONS.REP_CONT_REGENERAR,
        )
    return await service.consult_registry(documento, tipo_tarjeta, tipo, client_id)


@router.get(
    "/get/{id}",
    dependencies=[
        Depends(
            require_permission(
                PERMISSIONS.CONT_DETALLES,
                PERMISSIONS.CONT_VER_TARJETA,
                PERMISSIONS.REP_CONT_DETALLES,
                PERMISSIONS.REP_CONT_VER_TARJETA,
                PERMISSIONS.SOC_DETALLES,
                PERMISSIONS.SOC_VER_TARJETA,
                PERMISSIONS.REP_SOC_DETALLES,
                PERMISSIONS.REP_SOC_VER_TARJETA,
            )
        )
    ],
)
async def get_tarjeta(
    request: Request,
    id: int = Path(..., description="ID de la tarjeta"),
    tipo_tarjeta: Optional[str] = Query(None, description="Filtrar por 'contadores' o 'sociedades'"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
):
    return await service.get_tarjeta(id, tipo_tarjeta, client_id)


@router.get(
    "/pdf/{id}",
    dependencies=[
        Depends(
            require_permission(
                PERMISSIONS.CONT_EXPORTAR_TARJETA,
                PERMISSIONS.REP_CONT_EXPORTAR,
                PERMISSIONS.SOC_EXPORTAR_TARJETA,
                PERMISSIONS.REP_SOC_EXPORTAR,
            )
        )
    ],
)
@router.get(
    "/get/{id}/pdf",
    dependencies=[
        Depends(
            require_permission(
                PERMISSIONS.CONT_EXPORTAR_TARJETA,
                PERMISSIONS.REP_CONT_EXPORTAR,
                PERMISSIONS.SOC_EXPORTAR_TARJETA,
                PERMISSIONS.REP_SOC_EXPORTAR,
            )
        )
    ],
)
async def export_tarjeta_pdf(
    request: Request,
    id: int = Path(..., description="ID de la tarjeta"),
    tipo_tarjeta: Optional[str] = Query(None, description="Filtrar por 'contadores' o 'sociedades'"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    base_url: Optional[str] = Query(None, description="URL base del portal frontend para el código QR"),
    download: bool = Query(True, description="Si es True fuerza la descarga como attachment")
):
    pdf_bytes, filename = await service.generar_pdf_tarjeta(id, tipo_tarjeta, client_id, base_url=base_url or request.headers.get("origin") or request.headers.get("referer"))
    disposition = "attachment" if download else "inline"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": _build_content_disposition(filename, disposition),
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0"
        }
    )


@router.get(
    "/{id}/constancia-activacion",
    dependencies=[
        Depends(
            require_permission(
                PERMISSIONS.CONT_EXPORTAR_TARJETA,
                PERMISSIONS.REP_CONT_EXPORTAR,
                PERMISSIONS.SOC_EXPORTAR_TARJETA,
                PERMISSIONS.REP_SOC_EXPORTAR,
            )
        )
    ],
)
@router.get(
    "/get/{id}/constancia-activacion",
    dependencies=[
        Depends(
            require_permission(
                PERMISSIONS.CONT_EXPORTAR_TARJETA,
                PERMISSIONS.REP_CONT_EXPORTAR,
                PERMISSIONS.SOC_EXPORTAR_TARJETA,
                PERMISSIONS.REP_SOC_EXPORTAR,
            )
        )
    ],
)
async def export_constancia_activacion_pdf(
    request: Request,
    id: int = Path(..., description="ID de la tarjeta"),
    tipo_tarjeta: Optional[str] = Query(None, description="Filtrar por 'contadores' o 'sociedades'"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    download: bool = Query(True, description="Si es True fuerza la descarga como attachment")
):
    pdf_bytes, filename = await service.generar_constancia_activacion(id, tipo_tarjeta, client_id)
    disposition = "attachment" if download else "inline"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": _build_content_disposition(filename, disposition),
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0"
        }
    )



@router.post(
    "/create",
    dependencies=[
        Depends(
            require_permission(
                PERMISSIONS.CONT_NUEVA_TARJETA,
                PERMISSIONS.CONT_REGENERAR,
                PERMISSIONS.REP_CONT_REGENERAR,
                PERMISSIONS.SOC_NUEVA_TARJETA,
                PERMISSIONS.SOC_REGENERAR,
                PERMISSIONS.REP_SOC_REGENERAR,
            )
        )
    ],
)
async def create_tarjeta(
    data: TarjetaCreateSchema = Body(...),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente")
):
    return await service.create_tarjeta(data, client_id)

@router.get(
    "/historial/{id}",
    dependencies=[
        Depends(
            require_permission(
                PERMISSIONS.CONT_HISTORIAL,
                PERMISSIONS.REP_CONT_HISTORIAL,
                PERMISSIONS.SOC_HISTORIAL,
                PERMISSIONS.REP_SOC_HISTORIAL,
            )
        )
    ],
)
async def get_historial(
    request: Request,
    id: int = Path(..., description="ID de la tarjeta"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    tipo: Optional[str] = Query(None, description="Tipo de tarjeta ('contador' o 'sociedad')")
):
    return await service.get_historial(id, client_id, tipo)

@router.get("/validador-qr/get-config")
async def get_validador_config(
    tipo_tarjeta: str = Query("contadores", description="Tipo de tarjeta ('contadores' o 'sociedades')"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    auth_ctx: AuthContext = Depends(get_auth_context),
):
    if str(tipo_tarjeta).lower() in ("sociedades", "sociedad", "society"):
        auth_ctx.ensure_permission(PERMISSIONS.VAL_QR_SOCIEDADES)
    else:
        auth_ctx.ensure_permission(PERMISSIONS.VAL_QR_CONTADORES)
    return await service.get_validador_config(tipo_tarjeta, client_id)

@router.post("/validador-qr/update-config")
async def update_validador_config(
    data: ValidadorConfigSchema = Body(...),
    tipo_tarjeta: Optional[str] = Query(None, description="Tipo de tarjeta ('contadores' o 'sociedades')"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    auth_ctx: AuthContext = Depends(get_auth_context),
):
    tipo = tipo_tarjeta or getattr(data, 'tipo_tarjeta', None) or "contadores"
    if str(tipo).lower() in ("sociedades", "sociedad", "society"):
        auth_ctx.ensure_permission(PERMISSIONS.VAL_QR_SOCIEDADES)
    else:
        auth_ctx.ensure_permission(PERMISSIONS.VAL_QR_CONTADORES)
    return await service.save_validador_config(data, tipo, client_id)

@router.get(
    "/columns-config",
    dependencies=[
        Depends(
            require_permission(
                PERMISSIONS.CONT_LISTADO,
                PERMISSIONS.REP_CONT_LISTADO_CSV,
                PERMISSIONS.SOC_LISTADO,
                PERMISSIONS.REP_SOC_LISTADO_CSV,
            )
        )
    ],
)
async def get_columns_config(
    tipo_tarjeta: str = Query("contadores", description="Tipo de tarjeta ('contadores' o 'sociedades')"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente")
):
    return await service.get_columns_config(tipo_tarjeta, client_id)


# Branding de credenciales
@router.post("/branding-credentials/create")
async def create_branding_credentials(
    idCliente: Optional[int] = Form(None),
    version_actual: int = Form(1),
    version_publicada: Optional[int] = Form(None),
    logo: Optional[UploadFile] = File(None),
    patron: Optional[UploadFile] = File(None),
    logo_impresion: Optional[UploadFile] = File(None),
    logo_impresion_base64: Optional[str] = Form(None),
    patron_impresion: Optional[UploadFile] = File(None),
    patron_impresion_base64: Optional[str] = Form(None),
    firma_director: Optional[UploadFile] = File(None),
    nombre_director: Optional[str] = Form(None),
    firma_director_base64: Optional[str] = Form(None),
    observacion: Optional[str] = Form(None),
    color_fondo: str = Form(...),
    color_letra: str = Form(...),
    color_letra_impresion: str = Form("#0f172a"),
    usuario_creacion_id: int = Form(...),
    tipo_id: int = Form(...),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    auth_ctx: AuthContext = Depends(get_auth_context),
):
    if int(tipo_id) == 2:
        auth_ctx.ensure_permission(PERMISSIONS.BRAND_SOC_GUARDAR)
    else:
        auth_ctx.ensure_permission(PERMISSIONS.BRAND_CONT_GUARDAR)
    logo_base64 = await ImageUtils.upload_to_base64(logo)
    patron_base64 = await ImageUtils.upload_to_base64(patron)
    logo_imp_b64 = await ImageUtils.upload_to_base64(logo_impresion) if logo_impresion else logo_impresion_base64
    patron_imp_b64 = await ImageUtils.upload_to_base64(patron_impresion) if patron_impresion else patron_impresion_base64
    if firma_director:
        firma_base64 = await ImageUtils.upload_to_base64(
            firma_director,
            allowed_extensions={".png"},
            allowed_content_types={"image/png"},
        )
    elif firma_director_base64:
        try:
            firma_base64 = ImageUtils.validate_png_base64(firma_director_base64)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
    else:
        firma_base64 = None

    data = BrandingCredentialsCreateSchema(
        idCliente=idCliente,
        version_actual=version_actual,
        version_publicada=version_publicada,
        logo=logo_base64,
        patron=patron_base64,
        logo_impresion=logo_imp_b64,
        patron_impresion=patron_imp_b64,
        color_fondo=color_fondo,
        color_letra=color_letra,
        color_letra_impresion=color_letra_impresion,
        nombre_director=nombre_director,
        firma_director=firma_base64,
        observacion=observacion,
        usuario_creacion_id=usuario_creacion_id,
        tipo_id=tipo_id,
    )

    return await service.create_or_update_branding_credentials(data, client_id)

@router.put(
    "/branding-credentials/update/change-version/{id}",
    dependencies=[
        Depends(
            require_permission(
                PERMISSIONS.BRAND_CONT_PUBLICAR,
                PERMISSIONS.BRAND_SOC_PUBLICAR,
            )
        )
    ],
)
async def update_branding_credentials(
    id: int = Path(..., description="ID único del Branding credentials"),
    data: BrandingCredentialsUpdateSchema = Body(...),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente")
):
    return await service.update_branding_credentials_change_version(id, data, client_id)

@router.get(
    "/branding-credentials/info/{id}",
    dependencies=[Depends(get_auth_context)],
)
async def get_branding_credentials(
    id: int = Path(..., description="ID único del Branding credentials"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente")
):
    return await service.get_branding_credentials(id, client_id)

@router.get(
    "/branding-credentials/info-published/{id}",
    dependencies=[Depends(get_auth_context)],
)
async def get_branding_credentials_published(
    id: int = Path(..., description="ID único del Branding credentials"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente")
):
    return await service.get_branding_credentials_publish(id, client_id)

@router.get("/branding-credentials/list-history-versions/{id}")
async def list_history_branding_credentials(
    id: int = Path(..., description="ID Branding credentials"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    page: int = Query(1, ge=1, description="Número de página a consultar"),
    page_size: int = Query(10, ge=1, le=100, description="Cantidad de registros por página (máx 100)"),
    auth_ctx: AuthContext = Depends(get_auth_context),
):
    if int(id) == 2:
        auth_ctx.ensure_permission(PERMISSIONS.BRAND_SOC_VER)
    else:
        auth_ctx.ensure_permission(PERMISSIONS.BRAND_CONT_VER)
    return await service.list_history_branding_credentials(id, client_id, page, page_size)

# =============================================================================
# BRANDING INSTITUCIONAL (GLOBAL - DIRECTOR GENERAL Y FIRMA OFICIAL)
# =============================================================================
@router.get(
    "/branding-credentials/institucional/info-published",
    dependencies=[Depends(get_auth_context)],
)
@router.get(
    "/branding-institucional/info-published",
    dependencies=[Depends(get_auth_context)],
)
async def get_institucional_published(
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente")
):
    return await service.get_institucional_published(client_id)


@router.get(
    "/branding-credentials/institucional/version/{version}",
    dependencies=[Depends(get_auth_context)],
)
@router.get(
    "/branding-institucional/version/{version}",
    dependencies=[Depends(get_auth_context)],
)
@router.get(
    "/firma-institucional/{version}",
    dependencies=[Depends(get_auth_context)],
)
async def get_institucional_by_version(
    version: int = Path(..., ge=1, description="Versión de la firma institucional"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente")
):
    return await service.get_institucional_by_version(version, client_id)


@router.post("/{id}/actualizar-datos-personales")
@router.post("/actualizar-datos-personales/{id}")
async def actualizar_datos_personales(
    request: Request,
    id: int = Path(..., ge=1, description="ID del registro de tarjeta"),
    tipo_tarjeta: str = Query("contadores", description="Tipo de tarjeta ('contadores' o 'sociedades')"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    auth_ctx: AuthContext = Depends(get_auth_context),
):
    if (tipo_tarjeta or "").lower() in ("sociedades", "sociedad", "society"):
        auth_ctx.ensure_any_permission(
            PERMISSIONS.SOC_ACTUALIZAR_DATOS,
            PERMISSIONS.REP_SOC_ACTUALIZAR_DATOS,
        )
    else:
        auth_ctx.ensure_any_permission(
            PERMISSIONS.CONT_ACTUALIZAR_DATOS,
            PERMISSIONS.REP_CONT_ACTUALIZAR_DATOS,
        )

    user_obj = auth_ctx.user or {}
    usuario_login = (
        user_obj.get("login")
        or user_obj.get("username")
        or user_obj.get("nombre")
        or "admin"
    )
    ip = request.headers.get("x-forwarded-for") or (request.client.host if request.client else "127.0.0.1")
    if ip and "," in ip:
        ip = ip.split(",")[0].strip()

    return await service.actualizar_datos_personales(
        tarjeta_id=id,
        tipo_tarjeta=tipo_tarjeta,
        usuario=str(usuario_login),
        ip=ip,
        client_id=client_id,
    )


@router.post("/{id}/regenerar")
@router.post("/regenerar/{id}")
async def regenerar_tarjeta(
    id: int = Path(..., ge=1, description="ID del registro de tarjeta"),
    tipo_tarjeta: str = Query("contadores", description="Tipo de tarjeta ('contadores' o 'sociedades')"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    auth_ctx: AuthContext = Depends(get_auth_context),
):
    if (tipo_tarjeta or "").lower() in ("sociedades", "sociedad", "society"):
        auth_ctx.ensure_any_permission(
            PERMISSIONS.SOC_REGENERAR,
            PERMISSIONS.REP_SOC_REGENERAR,
        )
    else:
        auth_ctx.ensure_any_permission(
            PERMISSIONS.CONT_REGENERAR,
            PERMISSIONS.REP_CONT_REGENERAR,
        )

    user_obj = auth_ctx.user or {}
    usuario_login = (
        user_obj.get("login")
        or user_obj.get("username")
        or user_obj.get("nombre")
        or "admin"
    )

    return await service.regenerar_tarjeta(
        tarjeta_id=id,
        tipo_tarjeta=tipo_tarjeta,
        usuario=str(usuario_login),
        client_id=client_id,
    )

@router.post(
    "/branding-credentials/institucional/create",
    dependencies=[Depends(require_permission(PERMISSIONS.BRAND_FIRMA_GUARDAR))],
)
@router.post(
    "/branding-institucional/create",
    dependencies=[Depends(require_permission(PERMISSIONS.BRAND_FIRMA_GUARDAR))],
)
async def create_institucional_version(
    data: InstitucionalConfigCreateSchema = Body(...),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente")
):
    return await service.create_institucional_version(data, client_id)

@router.get(
    "/branding-credentials/institucional/list-history-versions",
    dependencies=[Depends(require_permission(PERMISSIONS.BRAND_FIRMA_VER))],
)
@router.get(
    "/branding-institucional/list-history-versions",
    dependencies=[Depends(require_permission(PERMISSIONS.BRAND_FIRMA_VER))],
)
async def list_institucional_history(
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    page: int = Query(1, ge=1, description="Número de página a consultar"),
    page_size: int = Query(10, ge=1, le=100, description="Cantidad de registros por página (máx 100)")
):
    return await service.list_institucional_history(client_id, page, page_size)

@router.put(
    "/branding-credentials/institucional/update/change-version/{id}",
    dependencies=[Depends(require_permission(PERMISSIONS.BRAND_FIRMA_PUBLICAR))],
)
@router.put(
    "/branding-institucional/update/change-version/{id}",
    dependencies=[Depends(require_permission(PERMISSIONS.BRAND_FIRMA_PUBLICAR))],
)
async def publish_institucional_version(
    id: int = Path(..., description="ID de la versión institucional a publicar"),
    data: Optional[InstitucionalConfigUpdateSchema] = Body(None),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente")
):
    observacion = data.observacion if data else None
    return await service.publish_institucional_version(id, client_id, observacion=observacion)


# Auditoria API
@router.get(
    "/audit-api/list",
    response_model=Dict[str, Any],
    dependencies=[Depends(require_permission(PERMISSIONS.AUDITORIA_API_REG))],
)
@router.get(
    "/auditoria-api/list",
    response_model=Dict[str, Any],
    dependencies=[Depends(require_permission(PERMISSIONS.AUDITORIA_API_REG))],
)
async def list_auditoria_api(
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    page: int = Query(1, ge=1, description="Número de página a consultar"),
    page_size: int = Query(10, ge=1, le=50000, description="Cantidad de registros por página (máx 50000)"),
    fecha_desde: Optional[str] = Query(None, description="Fecha y hora desde (YYYY-MM-DD HH:MM)"),
    fecha_hasta: Optional[str] = Query(None, description="Fecha y hora hasta (YYYY-MM-DD HH:MM)"),
    endpoint: Optional[str] = Query(None, description="Filtro por endpoint (contadores, sociedades)"),
    tipo: Optional[str] = Query(None, description="Filtro por tipo de operación (primeraVez,duplicado,sustitucion,modificacion)"),
    texto: Optional[str] = Query(None, description="Texto a buscar en petición o respuesta"),
    cambiar_estado: Optional[str] = Query(None, description="Filtro por cambiarEstado (true, false)"),
):
    return await service.list_auditoria_api(
        client_id=client_id,
        page=page,
        page_size=page_size,
        fecha_desde=fecha_desde,
        fecha_hasta=fecha_hasta,
        endpoint=endpoint,
        tipo=tipo,
        texto=texto,
        cambiar_estado=cambiar_estado,
    )


# Auditoría móvil (peticiones entrantes desde App Móvil a MS User)
@router.get(
    "/auditoria-movil/list",
    response_model=Dict[str, Any],
    dependencies=[Depends(require_permission(PERMISSIONS.AUDITORIA_MOVIL_REG))],
)
async def list_auditoria_movil(
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    page: int = Query(1, ge=1, description="Número de página a consultar"),
    page_size: int = Query(10, ge=1, le=50000, description="Cantidad de registros por página (máx 50000)"),
    fecha_desde: Optional[str] = Query(None, description="Fecha y hora desde (YYYY-MM-DD HH:MM)"),
    fecha_hasta: Optional[str] = Query(None, description="Fecha y hora hasta (YYYY-MM-DD HH:MM)"),
    servicio: Optional[str] = Query(None, description="Clave del servicio móvil"),
    metodo: Optional[str] = Query(None, description="Método HTTP (GET, POST)"),
    codigo_http: Optional[str] = Query(None, description="Grupo HTTP (2, 4, 5, 0) o código exacto"),
    tipo_tarjeta: Optional[str] = Query(None, description="Tipo de tarjeta (contadores, sociedades, no_identificado)"),
    texto: Optional[str] = Query(None, description="Texto a buscar en petición, respuesta o correlación"),
    sort_dir: str = Query("desc", description="Orden por fecha y hora (asc o desc)"),
):
    return await service.list_auditoria_movil(
        client_id=client_id,
        page=page,
        page_size=page_size,
        fecha_desde=fecha_desde,
        fecha_hasta=fecha_hasta,
        servicio=servicio,
        metodo=metodo,
        codigo_http=codigo_http,
        tipo_tarjeta=tipo_tarjeta,
        texto=texto,
        sort_dir=sort_dir,
    )

@router.get(
    "/auditoria-certificados/list",
    response_model=Dict[str, Any],
    dependencies=[Depends(require_permission(PERMISSIONS.AUDITORIA_CERTIFICADOS_REG))],
)
async def list_auditoria_certificados(
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    page: int = Query(1, ge=1, description="Número de página a consultar"),
    page_size: int = Query(10, ge=1, le=50000, description="Cantidad de registros por página (máx 50000)"),
    fecha_desde: Optional[str] = Query(None, description="Fecha y hora desde (YYYY-MM-DD HH:MM)"),
    fecha_hasta: Optional[str] = Query(None, description="Fecha y hora hasta (YYYY-MM-DD HH:MM)"),
    canal: Optional[str] = Query(None, description="Canal (MYJCC_IN, CAMERCLOUD_OUT)"),
    operacion: Optional[str] = Query(None, description="Operación específica"),
    metodo: Optional[str] = Query(None, description="Método HTTP (GET, POST)"),
    codigo_http: Optional[str] = Query(None, description="Grupo HTTP (2, 4, 5, 0) o código exacto"),
    texto: Optional[str] = Query(None, description="Texto a buscar en certificado, correlación, firma, petición o respuesta"),
    sort_dir: str = Query("desc", description="Orden por fecha y hora (asc o desc)"),
):
    return await service.list_auditoria_certificados(
        client_id=client_id,
        page=page,
        page_size=page_size,
        fecha_desde=fecha_desde,
        fecha_hasta=fecha_hasta,
        canal=canal,
        operacion=operacion,
        metodo=metodo,
        codigo_http=codigo_http,
        texto=texto,
        sort_dir=sort_dir,
    )

# Contador creacion
@router.post(
    '/contador/create',
    dependencies=[
        Depends(
            require_permission(
                PERMISSIONS.CONT_NUEVA_TARJETA,
                PERMISSIONS.CONT_REGENERAR,
                PERMISSIONS.REP_CONT_REGENERAR,
            )
        )
    ],
)
@router.post(
    '/accountant/create',
    dependencies=[
        Depends(
            require_permission(
                PERMISSIONS.CONT_NUEVA_TARJETA,
                PERMISSIONS.CONT_REGENERAR,
                PERMISSIONS.REP_CONT_REGENERAR,
            )
        )
    ],
)
async def create_tarjeta_contador(
    data: ConsultaTarjetaSchema = Body(...),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente")
):
    return await service.create_tarjeta_contador(
        documento=data.documento,
        tipo=data.tipo,
        client_id=client_id,
    )

# society creacion
@router.post(
    '/sociedad/create',
    dependencies=[
        Depends(
            require_permission(
                PERMISSIONS.SOC_NUEVA_TARJETA,
                PERMISSIONS.SOC_REGENERAR,
                PERMISSIONS.REP_SOC_REGENERAR,
            )
        )
    ],
)
@router.post(
    '/society/create',
    dependencies=[
        Depends(
            require_permission(
                PERMISSIONS.SOC_NUEVA_TARJETA,
                PERMISSIONS.SOC_REGENERAR,
                PERMISSIONS.REP_SOC_REGENERAR,
            )
        )
    ],
)
async def create_tarjeta_sociedad(
    data: ConsultaTarjetaSchema = Body(...),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente")
):
    return await service.create_tarjeta_sociedad(
        documento=data.documento,
        tipo=data.tipo,
        client_id=client_id,
    )

# HU-JCC-005: Tarea programada de emision recurrente bajo demanda
@router.post(
    '/emision-recurrente/ejecutar',
    dependencies=[
        Depends(
            require_permission(
                PERMISSIONS.CONT_EMISION_MASIVA,
                PERMISSIONS.SOC_EMISION_MASIVA,
            )
        )
    ],
)
async def ejecutar_emision_recurrente(
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente")
):
    from app.services.scheduler_service import SchedulerService
    scheduler = SchedulerService()
    return await scheduler.ejecutar_emision_recurrente(client_id=client_id)

# HU-JCC-006: Emisión Masiva y Procesamiento de Lotes (Síncrono y Cola Asíncrona)
@router.post("/emision-masiva")
async def emision_masiva(
    payload: EmisionMasivaRequestSchema = Body(...),
    background_tasks: BackgroundTasks = None,
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    auth_ctx: AuthContext = Depends(get_auth_context),
):
    if (payload.tipo_tarjeta or "").lower() in ("sociedades", "sociedad", "society"):
        auth_ctx.ensure_permission(PERMISSIONS.SOC_EMISION_MASIVA)
    else:
        auth_ctx.ensure_permission(PERMISSIONS.CONT_EMISION_MASIVA)
    from app.services.emision_engine_service import EmisionEngineService
    from app.repositories.tarjetas_repository import TarjetasRepository
    import os

    cid = client_id or DEFAULT_CLIENT_ID
    docs = [str(d).strip() for d in payload.identificaciones if str(d).strip()]
    if not docs:
        raise HTTPException(status_code=400, detail="La lista de identificaciones no contiene registros válidos.")

    repo = TarjetasRepository()
    engine = EmisionEngineService(repo)

    # 1. Registrar cabecera del lote e ítems en BD
    lote_id = await repo.create_emision_lote(
        client_id=cid,
        tipo_tarjeta=payload.tipo_tarjeta,
        tipo_tramite=payload.tipo_tramite or "primeraVez",
        total_registros=len(docs),
        archivo_nombre=payload.archivo_nombre,
        creado_por=payload.creado_por or "Administrador"
    )
    await repo.insert_emision_lote_items(lote_id=lote_id, documentos=docs, client_id=cid)

    from app.config.queue_config import queue_config

    # 2. Despacho: los lotes masivos quedan encolados en BD para el Cron externo (procesar_cola).
    # Solo se ejecuta síncrono inmediato para lotes pequeños cuando el usuario lo solicita explícitamente
    # y el procesamiento de colas está deshabilitado.
    reg_label = f"{len(docs)} registro" if len(docs) == 1 else f"{len(docs)} registros"
    if queue_config.WORKER_ENABLED or payload.asincrono or len(docs) > 10:
        return {
            "status": "accepted",
            "asincrono": True,
            "lote_id": lote_id,
            "total": len(docs),
            "mensaje": f"Archivo con {reg_label} recibido correctamente. La información será procesada por la cola programada.",
            "configuracion": queue_config.to_dict()
        }
    else:
        resumen = await engine.procesar_lote_emision(
            identificaciones=docs,
            tipo_tarjeta=payload.tipo_tarjeta,
            tipo_tramite=payload.tipo_tramite or "primeraVez",
            client_id=cid,
            lote_id=lote_id
        )
        return {
            "status": "success",
            "asincrono": False,
            "lote_id": lote_id,
            "resumen": resumen
        }

@router.get(
    "/emision-masiva/configuracion",
    dependencies=[
        Depends(
            require_permission(
                PERMISSIONS.CONT_EMISION_MASIVA,
                PERMISSIONS.SOC_EMISION_MASIVA,
            )
        )
    ],
)
async def get_configuracion_colas():
    from app.config.queue_config import queue_config
    return {
        "status": "success",
        "data": queue_config.to_dict()
    }

@router.get(
    "/emision-masiva/lote/{lote_id}",
    dependencies=[
        Depends(
            require_permission(
                PERMISSIONS.CONT_EMISION_MASIVA,
                PERMISSIONS.SOC_EMISION_MASIVA,
            )
        )
    ],
)
async def get_estado_lote(
    lote_id: int = Path(..., description="ID del lote"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente")
):
    from app.repositories.tarjetas_repository import TarjetasRepository
    import os
    cid = client_id or DEFAULT_CLIENT_ID
    repo = TarjetasRepository()
    lote = await repo.get_emision_lote(lote_id, cid)
    if not lote:
        raise HTTPException(status_code=404, detail=f"Lote #{lote_id} no encontrado.")
    items = await repo.get_emision_lote_items(lote_id, cid, limit=200)
    return {
        "status": "success",
        "lote": lote,
        "items": items
    }


@router.get(
    "/reportes/dashboard",
    dependencies=[Depends(require_permission(PERMISSIONS.REP_DASHBOARD_GEN))],
)
async def get_reportes_dashboard(
    fecha_desde: Optional[str] = Query(None, description="Fecha inicial YYYY-MM-DD"),
    fecha_hasta: Optional[str] = Query(None, description="Fecha final YYYY-MM-DD"),
    segmento: str = Query("all", description="all, accountants, companies"),
    tipo_reporte: str = Query("general", description="general, cards, notifications"),
    estado: Optional[str] = Query(None, description="Estado de filtro anidado"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente")
):
    return await service.get_reportes_dashboard(
        fecha_desde=fecha_desde,
        fecha_hasta=fecha_hasta,
        segmento=segmento,
        tipo_reporte=tipo_reporte,
        estado=estado,
        client_id=client_id
    )


# =============================================================================
# PLANTILLA DE ACTIVACIÓN (CONTADORES Y SOCIEDADES)
# =============================================================================
def _validar_permiso_plantilla(auth_ctx: AuthContext, tipo_tarjeta: str) -> None:
    if "sociedad" in str(tipo_tarjeta or "").lower():
        auth_ctx.ensure_any_permission(PERMISSIONS.PLANT_ACT_SOCIEDADES)
    else:
        auth_ctx.ensure_any_permission(PERMISSIONS.PLANT_ACT_CONTADORES)


def _build_content_disposition(filename: str, disposition: str = "attachment") -> str:
    """Construye un header Content-Disposition RFC 5987 seguro para nombres con tildes o Unicode."""
    import unicodedata
    from urllib.parse import quote

    clean = (
        str(filename or "archivo")
        .replace("\r", "")
        .replace("\n", "")
        .replace('"', "")
        .strip()
        or "archivo"
    )
    ascii_norm = unicodedata.normalize("NFKD", clean).encode("ascii", "ignore").decode("ascii")
    ascii_fallback = (
        "".join(c if (32 <= ord(c) < 127 and c not in '\\/"') else "_" for c in ascii_norm).strip(" _")
        or "archivo"
    )
    utf8_encoded = quote(clean, safe="")
    return f'{disposition}; filename="{ascii_fallback}"; filename*=UTF-8\'\'{utf8_encoded}'


@router.get("/plantilla-activacion/palabras-clave")
async def get_palabras_clave_plantilla_activacion(
    tipo_tarjeta: str = Query("contadores", description="Tipo de plantilla ('contadores' o 'sociedades')"),
    auth_ctx: AuthContext = Depends(get_auth_context),
):
    _validar_permiso_plantilla(auth_ctx, tipo_tarjeta)
    return service.obtener_palabras_clave_plantilla(tipo_tarjeta)


@router.get("/plantilla-activacion/formato-ejemplo")
async def descargar_formato_ejemplo_plantilla_activacion(
    tipo_tarjeta: str = Query("contadores", description="Tipo de plantilla ('contadores' o 'sociedades')"),
    auth_ctx: AuthContext = Depends(get_auth_context),
):
    _validar_permiso_plantilla(auth_ctx, tipo_tarjeta)
    docx_bytes, filename = service.descargar_formato_ejemplo_plantilla(tipo_tarjeta)
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": _build_content_disposition(filename, "attachment"),
            "Cache-Control": "no-cache, no-store, must-revalidate",
        },
    )


@router.get("/plantilla-activacion/historial")
async def listar_historial_plantillas_activacion(
    tipo_tarjeta: str = Query("contadores", description="Tipo de plantilla ('contadores' o 'sociedades')"),
    page: int = Query(1, ge=1, description="Página actual"),
    page_size: int = Query(5, ge=1, le=100, description="Registros por página"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    auth_ctx: AuthContext = Depends(get_auth_context),
):
    _validar_permiso_plantilla(auth_ctx, tipo_tarjeta)
    return await service.listar_plantillas_activacion(
        tipo_tarjeta=tipo_tarjeta,
        page=page,
        page_size=page_size,
        client_id=client_id,
    )


@router.get("/plantilla-activacion/{id}/descargar")
async def descargar_plantilla_activacion_por_id(
    id: int = Path(..., ge=1, description="ID de la plantilla en el historial"),
    tipo_tarjeta: str = Query("contadores", description="Tipo de plantilla ('contadores' o 'sociedades')"),
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    auth_ctx: AuthContext = Depends(get_auth_context),
):
    _validar_permiso_plantilla(auth_ctx, tipo_tarjeta)
    docx_bytes, filename = await service.descargar_plantilla_activacion(id, client_id=client_id)
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": _build_content_disposition(filename, "attachment"),
            "Cache-Control": "no-cache, no-store, must-revalidate",
        },
    )


@router.post("/plantilla-activacion/guardar")
async def guardar_plantilla_activacion(
    request: Request,
    client_id: Optional[int] = Query(None, description="ID de la entidad cliente"),
    auth_ctx: AuthContext = Depends(get_auth_context),
):
    import base64

    content_type = (request.headers.get("content-type") or "").lower()
    titulo = ""
    tipo_tarjeta = "contadores"
    nombre_archivo = ""
    contenido_docx = b""

    if "multipart/form-data" in content_type:
        form = await request.form()
        titulo = str(form.get("titulo") or form.get("nombre") or "").strip()
        tipo_tarjeta = str(form.get("tipo_tarjeta") or "contadores").strip()
        archivo_obj = form.get("archivo") or form.get("file")
        if archivo_obj is not None and hasattr(archivo_obj, "read"):
            nombre_archivo = str(getattr(archivo_obj, "filename", "") or "plantilla.docx")
            contenido_docx = await archivo_obj.read()
    else:
        body = await request.json()
        titulo = str(body.get("titulo") or body.get("nombre") or "").strip()
        tipo_tarjeta = str(body.get("tipo_tarjeta") or "contadores").strip()
        nombre_archivo = str(body.get("nombre_archivo") or body.get("filename") or "").strip()
        b64_str = str(body.get("archivo_base64") or body.get("contenido_base64") or "").strip()
        if "," in b64_str:
            b64_str = b64_str.split(",", 1)[1]
        if b64_str:
            try:
                contenido_docx = base64.b64decode(b64_str)
            except Exception:
                contenido_docx = b""

    _validar_permiso_plantilla(auth_ctx, tipo_tarjeta)

    user_obj = auth_ctx.user or {}
    usuario_login = (
        user_obj.get("login")
        or user_obj.get("username")
        or user_obj.get("nombre")
        or "admin.jcc"
    )

    guardada = await service.guardar_plantilla_activacion(
        tipo_tarjeta=tipo_tarjeta,
        titulo=titulo,
        nombre_archivo=nombre_archivo,
        contenido_docx=contenido_docx,
        usuario=str(usuario_login),
        client_id=client_id,
    )
    return {
        "status": "success",
        "mensaje": f"«{guardada['titulo']}» quedó activa. La plantilla anterior pasó a Inactiva.",
        "data": guardada,
    }


