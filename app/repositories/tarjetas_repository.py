import aiomysql
import json
import math
import hashlib
import secrets
from app.constants import CARD_SECURITY_SALT, DEFAULT_CLIENT_ID
from app.core.crypto import encrypt_secret
from datetime import datetime, timezone, timedelta

COLOMBIA_TZ = timezone(timedelta(hours=-5))
from typing import List, Dict, Any, Optional, Tuple
from app.core.database import get_client_connection

def extraer_partes_nit(nit: Any) -> Tuple[str, str, str]:
    """
    Descompone cualquier representación de NIT en:
    1. raw_nit: cadena original limpia (ej: '900.540.865-5' o '9005408655')
    2. nit_raiz: dígitos base de la persona jurídica (ej: '900540865')
    3. nit_full_digits: todos los dígitos concatenados (ej: '9005408655')
    """
    if not nit:
        return ("", "", "")
    raw = str(nit).strip()
    if "-" in raw:
        partes = raw.split("-")
        raiz_str = partes[0]
        dv_str = partes[1] if len(partes) > 1 else ""
        raiz = "".join(c for c in raiz_str if c.isdigit())
        dv = "".join(c for c in dv_str if c.isdigit())
        full_digits = f"{raiz}{dv}"
    else:
        all_digits = "".join(c for c in raw if c.isdigit())
        if len(all_digits) == 10:
            raiz = all_digits[:9]
            full_digits = all_digits
        else:
            raiz = all_digits
            full_digits = all_digits
    return (raw, raiz, full_digits)


class TarjetasRepository:

    async def ensure_new_requirements_schema(self, client_id: Optional[int] = None) -> None:
        """
        Asegura que las tablas y columnas requeridas por los nuevos ajustes JCC existan en la BD:
        - Columna `version_firma` en `tn_tarjetavirtual_contadores` y `tn_tarjetavirtual_sociedades`
        - Columna `version_firma` en `tn_tarjetavirtual_config_columnas_filtro_tarjetas`
        - Tabla `tn_tarjetavirtual_actualizaciones_historial` para trazabilidad de actualización de datos personales
        - Permisos granulares `contActualizarDatos`, `socActualizarDatos`, `repContActualizarDatos`, `repSocActualizarDatos`
        """
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                # 1. Resolver versión institucional publicada actual para inicializar tarjetas existentes
                version_activa = 1
                try:
                    await cursor.execute(
                        """
                        SELECT version
                        FROM tn_tarjetavirtual_configuracion_institucional
                        WHERE publicado = 1
                        ORDER BY version DESC
                        LIMIT 1
                        """
                    )
                    r_ver = await cursor.fetchone()
                    if r_ver and r_ver.get("version"):
                        version_activa = int(r_ver["version"])
                except Exception:
                    version_activa = 1

                # 2. Columna version_firma en contadores y sociedades
                for tabla in ("tn_tarjetavirtual_contadores", "tn_tarjetavirtual_sociedades"):
                    try:
                        await cursor.execute(f"SHOW COLUMNS FROM {tabla} LIKE 'version_firma'")
                        col_exists = await cursor.fetchone()
                        if not col_exists:
                            await cursor.execute(
                                f"ALTER TABLE {tabla} ADD COLUMN version_firma INT NOT NULL DEFAULT {version_activa}"
                            )
                    except Exception as e_col:
                        print(f"[SchemaMigration] Advertencia al verificar version_firma en {tabla}: {e_col}")

                # 3. Configuración dinámica de columna 'version_firma'
                for tipo_t in ("contadores", "sociedades"):
                    try:
                        await cursor.execute(
                            """
                            SELECT id FROM tn_tarjetavirtual_config_columnas_filtro_tarjetas
                            WHERE tipo_tarjeta = %s AND key_name = 'version_firma'
                            LIMIT 1
                            """,
                            (tipo_t,)
                        )
                        cfg_col = await cursor.fetchone()
                        if not cfg_col:
                            await cursor.execute(
                                """
                                INSERT INTO tn_tarjetavirtual_config_columnas_filtro_tarjetas
                                    (tipo_tarjeta, key_name, label, visible_defecto, es_filtrable, orden, tipo_dato)
                                VALUES (%s, 'version_firma', 'Versión firma', 1, 1, 76, 'number')
                                """,
                                (tipo_t,)
                            )
                    except Exception as e_cfg:
                        print(f"[SchemaMigration] Advertencia al registrar columna version_firma ({tipo_t}): {e_cfg}")

                # 3b. Configuración dinámica de columna 'tipo_documento' (exclusiva de contadores) y label 'Documento'
                try:
                    await cursor.execute(
                        """
                        SELECT id FROM tn_tarjetavirtual_config_columnas_filtro_tarjetas
                        WHERE tipo_tarjeta = 'contadores' AND key_name = 'tipo_documento'
                        LIMIT 1
                        """
                    )
                    cfg_tdoc = await cursor.fetchone()
                    if not cfg_tdoc:
                        await cursor.execute(
                            """
                            INSERT INTO tn_tarjetavirtual_config_columnas_filtro_tarjetas
                                (tipo_tarjeta, key_name, label, visible_defecto, es_filtrable, orden, tipo_dato)
                            VALUES ('contadores', 'tipo_documento', 'Tipo documento', 1, 1, 6, 'string')
                            """
                        )
                    await cursor.execute(
                        """
                        UPDATE tn_tarjetavirtual_config_columnas_filtro_tarjetas
                        SET label = 'Documento'
                        WHERE tipo_tarjeta = 'contadores' AND key_name = 'no_documento' AND label <> 'Documento'
                        """
                    )
                except Exception as e_tdoc:
                    print(f"[SchemaMigration] Advertencia al registrar columna tipo_documento (contadores): {e_tdoc}")

                # 4. Tabla tn_tarjetavirtual_actualizaciones_historial
                try:
                    await cursor.execute(
                        """
                        CREATE TABLE IF NOT EXISTS tn_tarjetavirtual_actualizaciones_historial (
                            id INT AUTO_INCREMENT PRIMARY KEY,
                            tarjeta_id INT NOT NULL,
                            tipo_tarjeta VARCHAR(30) NOT NULL DEFAULT 'contadores',
                            usuario VARCHAR(150) NOT NULL,
                            ip VARCHAR(64) DEFAULT NULL,
                            fecha DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                            INDEX idx_tarjeta_tipo (tarjeta_id, tipo_tarjeta),
                            INDEX idx_fecha (fecha)
                        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                        """
                    )
                except Exception as e_tbl:
                    print(f"[SchemaMigration] Advertencia creando tn_tarjetavirtual_actualizaciones_historial: {e_tbl}")

                # 4.1. Tabla tn_tarjetavirtual_tipos_historial (HU Primera vez -> Duplicado / Modificación / múltiples Duplicados)
                try:
                    await cursor.execute(
                        """
                        CREATE TABLE IF NOT EXISTS tn_tarjetavirtual_tipos_historial (
                            id INT AUTO_INCREMENT PRIMARY KEY,
                            tarjeta_id INT NOT NULL,
                            tipo_tarjeta ENUM('contadores','sociedades') NOT NULL DEFAULT 'contadores',
                            tipo_asociado VARCHAR(50) NOT NULL,
                            fecha DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                            origen VARCHAR(30) NOT NULL DEFAULT 'MYJCC',
                            referencia_myjcc VARCHAR(120) NULL DEFAULT NULL,
                            KEY idx_tipo_hist_tarjeta (tarjeta_id, tipo_tarjeta, tipo_asociado),
                            UNIQUE KEY uk_tipo_hist_ref (tarjeta_id, tipo_tarjeta, tipo_asociado, referencia_myjcc),
                            KEY idx_tipo_hist_fecha (tarjeta_id, tipo_tarjeta, fecha)
                        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                        """
                    )
                    # Migrar tablas existentes si todavía tienen el índice único antiguo sin referencia_myjcc
                    await cursor.execute("SHOW COLUMNS FROM tn_tarjetavirtual_tipos_historial LIKE 'referencia_myjcc'")
                    if not await cursor.fetchone():
                        await cursor.execute(
                            "ALTER TABLE tn_tarjetavirtual_tipos_historial ADD COLUMN referencia_myjcc VARCHAR(120) NULL DEFAULT NULL AFTER origen"
                        )
                    await cursor.execute("SHOW INDEX FROM tn_tarjetavirtual_tipos_historial WHERE Key_name = 'idx_tipo_hist_tarjeta'")
                    if not await cursor.fetchone():
                        await cursor.execute(
                            "ALTER TABLE tn_tarjetavirtual_tipos_historial ADD KEY idx_tipo_hist_tarjeta (tarjeta_id, tipo_tarjeta, tipo_asociado)"
                        )
                    await cursor.execute("SHOW INDEX FROM tn_tarjetavirtual_tipos_historial WHERE Key_name = 'uk_tipo_hist_tarjeta'")
                    if await cursor.fetchone():
                        await cursor.execute(
                            "ALTER TABLE tn_tarjetavirtual_tipos_historial DROP INDEX uk_tipo_hist_tarjeta"
                        )
                    await cursor.execute("SHOW INDEX FROM tn_tarjetavirtual_tipos_historial WHERE Key_name = 'uk_tipo_hist_ref'")
                    if not await cursor.fetchone():
                        await cursor.execute(
                            "ALTER TABLE tn_tarjetavirtual_tipos_historial ADD UNIQUE KEY uk_tipo_hist_ref (tarjeta_id, tipo_tarjeta, tipo_asociado, referencia_myjcc)"
                        )
                except Exception as e_th:
                    print(f"[SchemaMigration] Advertencia creando/migrando tn_tarjetavirtual_tipos_historial: {e_th}")

                # 4.5. Tabla tn_tarjetavirtual_plantillas_activacion y semilla inicial
                try:
                    await cursor.execute(
                        """
                        CREATE TABLE IF NOT EXISTS tn_tarjetavirtual_plantillas_activacion (
                            id INT AUTO_INCREMENT PRIMARY KEY,
                            tipo_tarjeta VARCHAR(30) NOT NULL DEFAULT 'contadores',
                            titulo VARCHAR(150) NOT NULL,
                            nombre_archivo VARCHAR(255) NOT NULL,
                            tamano_bytes INT NOT NULL DEFAULT 0,
                            contenido_docx LONGBLOB NOT NULL,
                            estado VARCHAR(20) NOT NULL DEFAULT 'Activa',
                            usuario VARCHAR(150) NOT NULL DEFAULT 'admin',
                            fecha_modificacion DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                            INDEX idx_tipo_estado (tipo_tarjeta, estado),
                            INDEX idx_fecha_modificacion (fecha_modificacion)
                        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                        """
                    )
                    from app.services.constancia_activacion_pdf_service import ConstanciaActivacionPdfService
                    pdf_svc = ConstanciaActivacionPdfService()
                    for t_plant, lbl_plant in (("contadores", "Contadores"), ("sociedades", "Sociedades")):
                        await cursor.execute(
                            "SELECT COUNT(*) AS cnt FROM tn_tarjetavirtual_plantillas_activacion WHERE tipo_tarjeta = %s",
                            (t_plant,),
                        )
                        r_cnt = await cursor.fetchone()
                        if not r_cnt or not r_cnt.get("cnt"):
                            import base64
                            docx_b, fname = pdf_svc.generar_docx_ejemplo(t_plant)
                            docx_b64 = base64.b64encode(docx_b).decode("ascii")
                            fecha_seed = datetime.now(COLOMBIA_TZ).strftime("%Y-%m-%d %H:%M:%S")
                            await cursor.execute(
                                """
                                INSERT INTO tn_tarjetavirtual_plantillas_activacion
                                    (tipo_tarjeta, titulo, nombre_archivo, tamano_bytes, contenido_docx, estado, usuario, fecha_modificacion)
                                VALUES (%s, %s, %s, %s, %s, 'Activa', 'sistema', %s)
                                """,
                                (
                                    t_plant,
                                    f"Soporte de activación – {lbl_plant} v1",
                                    fname,
                                    len(docx_b),
                                    docx_b64,
                                    fecha_seed,
                                ),
                            )
                except Exception as e_plant:
                    print(f"[SchemaMigration] Advertencia creando tn_tarjetavirtual_plantillas_activacion: {e_plant}")

                # 5. Asignar nuevos permisos a usuarios que ya tienen permisos sobre el módulo TarjetasDigitales
                try:
                    await cursor.execute(
                        """
                        SELECT DISTINCT uid
                        FROM tn_user_permsmod
                        WHERE modulo = 'TarjetasDigitales'
                        """
                    )
                    uids_rows = await cursor.fetchall() or []
                    nuevos_permisos = (
                        "contActualizarDatos",
                        "socActualizarDatos",
                        "repContActualizar",
                        "repSocActualizar",
                        "plantActContadores",
                        "plantActSociedades",
                    )
                    for u_row in uids_rows:
                        u_id = u_row.get("uid")
                        if not u_id:
                            continue
                        for perm in nuevos_permisos:
                            await cursor.execute(
                                """
                                SELECT 1 FROM tn_user_permsmod
                                WHERE uid = %s AND modulo = 'TarjetasDigitales' AND opcion = %s
                                LIMIT 1
                                """,
                                (u_id, perm),
                            )
                            if not await cursor.fetchone():
                                await cursor.execute(
                                    """
                                    INSERT INTO tn_user_permsmod (uid, modulo, opcion)
                                    VALUES (%s, 'TarjetasDigitales', %s)
                                    """,
                                    (u_id, perm),
                                )
                except Exception as e_perm:
                    print(f"[SchemaMigration] Advertencia sincronizando permisos en tn_user_permsmod: {e_perm}")

                # 6. Migración de hallazgos 2026-12-28 (idempotente, con lock y reporte en tn_tarjetavirtual_config)
                try:
                    mig_var_name = "MIGRACION_BD_20261228_RESULTADO"
                    await cursor.execute(
                        "SELECT valor FROM tn_tarjetavirtual_config WHERE variable = %s LIMIT 1",
                        (mig_var_name,),
                    )
                    mig_row = await cursor.fetchone()
                    ya_ejecutada = bool(mig_row and str(mig_row.get("valor") or "").startswith("OK |"))

                    if not ya_ejecutada:
                        await cursor.execute("SELECT GET_LOCK('nx_mig_hallazgos_20261228', 15) AS locked")
                        lock_row = await cursor.fetchone()
                        got_lock = bool(lock_row and lock_row.get("locked") == 1)
                        if got_lock:
                            errores_mig: List[str] = []
                            st_pk = "SKIP"
                            st_ai = "SKIP"
                            st_col = "SKIP"
                            st_idx = "SKIP"
                            upd_counts = {"cont": 0, "soc": 0, "dev": 0, "fc": 0, "fs": 0, "fa": 0}
                            totales_str = ""
                            try:
                                # 6.1 PRIMARY KEY y AUTO_INCREMENT en tn_tarjetavirtual_configuracion_branding.id
                                try:
                                    await cursor.execute(
                                        """
                                        SELECT COUNT(*) AS cnt
                                        FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS
                                        WHERE TABLE_SCHEMA = DATABASE()
                                          AND TABLE_NAME = 'tn_tarjetavirtual_configuracion_branding'
                                          AND CONSTRAINT_TYPE = 'PRIMARY KEY'
                                        """
                                    )
                                    r_pk = await cursor.fetchone()
                                    if not r_pk or not r_pk.get("cnt"):
                                        await cursor.execute(
                                            "ALTER TABLE tn_tarjetavirtual_configuracion_branding ADD PRIMARY KEY (id)"
                                        )
                                        st_pk = "ADDED"
                                    else:
                                        st_pk = "OK"
                                except Exception as e_pk:
                                    st_pk = "ERR"
                                    errores_mig.append(f"branding_pk:{e_pk}")

                                try:
                                    await cursor.execute(
                                        """
                                        SELECT COUNT(*) AS cnt
                                        FROM INFORMATION_SCHEMA.COLUMNS
                                        WHERE TABLE_SCHEMA = DATABASE()
                                          AND TABLE_NAME = 'tn_tarjetavirtual_configuracion_branding'
                                          AND COLUMN_NAME = 'id'
                                          AND EXTRA LIKE '%auto_increment%'
                                        """
                                    )
                                    r_ai = await cursor.fetchone()
                                    if not r_ai or not r_ai.get("cnt"):
                                        await cursor.execute(
                                            "ALTER TABLE tn_tarjetavirtual_configuracion_branding MODIFY COLUMN id INT(10) UNSIGNED NOT NULL AUTO_INCREMENT"
                                        )
                                        st_ai = "ADDED"
                                    else:
                                        st_ai = "OK"
                                except Exception as e_ai:
                                    st_ai = "ERR"
                                    errores_mig.append(f"branding_ai:{e_ai}")

                                # 6.2 Columna tipo_tarjeta e índice en tn_tarjetavirtual_estados_historial
                                try:
                                    await cursor.execute(
                                        "SHOW COLUMNS FROM tn_tarjetavirtual_estados_historial LIKE 'tipo_tarjeta'"
                                    )
                                    if not await cursor.fetchone():
                                        await cursor.execute(
                                            "ALTER TABLE tn_tarjetavirtual_estados_historial ADD COLUMN tipo_tarjeta VARCHAR(50) NULL AFTER tarjeta_id"
                                        )
                                        st_col = "ADDED"
                                    else:
                                        st_col = "OK"
                                except Exception as e_col:
                                    st_col = "ERR"
                                    errores_mig.append(f"col_tipo:{e_col}")

                                try:
                                    await cursor.execute(
                                        "SHOW INDEX FROM tn_tarjetavirtual_estados_historial WHERE Key_name = 'idx_estados_historial_tipo'"
                                    )
                                    if not await cursor.fetchone():
                                        await cursor.execute(
                                            "ALTER TABLE tn_tarjetavirtual_estados_historial ADD KEY idx_estados_historial_tipo (tipo_tarjeta, tarjeta_id)"
                                        )
                                        st_idx = "ADDED"
                                    else:
                                        st_idx = "OK"
                                except Exception as e_idx:
                                    st_idx = "ERR"
                                    errores_mig.append(f"idx_tipo:{e_idx}")

                                # 6.3 Backfill de tipo_tarjeta en tn_tarjetavirtual_estados_historial
                                if st_col in ("ADDED", "OK"):
                                    try:
                                        await cursor.execute(
                                            """
                                            UPDATE tn_tarjetavirtual_estados_historial teh
                                            SET teh.tipo_tarjeta = 'contadores'
                                            WHERE teh.tipo_tarjeta IS NULL
                                              AND EXISTS (SELECT 1 FROM tn_tarjetavirtual_contadores ttc WHERE ttc.id = teh.tarjeta_id)
                                              AND NOT EXISTS (SELECT 1 FROM tn_tarjetavirtual_sociedades tts WHERE tts.id = teh.tarjeta_id)
                                            """
                                        )
                                        upd_counts["cont"] = max(cursor.rowcount or 0, 0)

                                        await cursor.execute(
                                            """
                                            UPDATE tn_tarjetavirtual_estados_historial teh
                                            SET teh.tipo_tarjeta = 'sociedades'
                                            WHERE teh.tipo_tarjeta IS NULL
                                              AND EXISTS (SELECT 1 FROM tn_tarjetavirtual_sociedades tts WHERE tts.id = teh.tarjeta_id)
                                              AND NOT EXISTS (SELECT 1 FROM tn_tarjetavirtual_contadores ttc WHERE ttc.id = teh.tarjeta_id)
                                            """
                                        )
                                        upd_counts["soc"] = max(cursor.rowcount or 0, 0)

                                        await cursor.execute(
                                            """
                                            UPDATE tn_tarjetavirtual_estados_historial teh
                                            INNER JOIN tn_tarjetavirtual_dispositivos d
                                                ON d.tarjeta_id = teh.tarjeta_id
                                               AND d.device_id IS NOT NULL
                                               AND d.device_id <> ''
                                               AND teh.descripcion LIKE CONCAT('%', d.device_id, '%')
                                            SET teh.tipo_tarjeta = d.tipo_tarjeta
                                            WHERE teh.tipo_tarjeta IS NULL
                                            """
                                        )
                                        upd_counts["dev"] = max(cursor.rowcount or 0, 0)

                                        await cursor.execute(
                                            """
                                            UPDATE tn_tarjetavirtual_estados_historial teh
                                            INNER JOIN tn_tarjetavirtual_contadores ttc
                                                ON ttc.id = teh.tarjeta_id
                                               AND (
                                                   ABS(TIMESTAMPDIFF(SECOND, teh.fecha, ttc.fecha_emision)) <= 5
                                                   OR ABS(TIMESTAMPDIFF(SECOND, teh.fecha, DATE_SUB(ttc.fecha_emision, INTERVAL 5 HOUR))) <= 5
                                               )
                                            LEFT JOIN tn_tarjetavirtual_sociedades tts
                                                ON tts.id = teh.tarjeta_id
                                               AND (
                                                   ABS(TIMESTAMPDIFF(SECOND, teh.fecha, tts.fecha_emision)) <= 5
                                                   OR ABS(TIMESTAMPDIFF(SECOND, teh.fecha, DATE_SUB(tts.fecha_emision, INTERVAL 5 HOUR))) <= 5
                                               )
                                            SET teh.tipo_tarjeta = 'contadores'
                                            WHERE teh.tipo_tarjeta IS NULL
                                              AND tts.id IS NULL
                                            """
                                        )
                                        upd_counts["fc"] = max(cursor.rowcount or 0, 0)

                                        await cursor.execute(
                                            """
                                            UPDATE tn_tarjetavirtual_estados_historial teh
                                            INNER JOIN tn_tarjetavirtual_sociedades tts
                                                ON tts.id = teh.tarjeta_id
                                               AND (
                                                   ABS(TIMESTAMPDIFF(SECOND, teh.fecha, tts.fecha_emision)) <= 5
                                                   OR ABS(TIMESTAMPDIFF(SECOND, teh.fecha, DATE_SUB(tts.fecha_emision, INTERVAL 5 HOUR))) <= 5
                                               )
                                            LEFT JOIN tn_tarjetavirtual_contadores ttc
                                                ON ttc.id = teh.tarjeta_id
                                               AND (
                                                   ABS(TIMESTAMPDIFF(SECOND, teh.fecha, ttc.fecha_emision)) <= 5
                                                   OR ABS(TIMESTAMPDIFF(SECOND, teh.fecha, DATE_SUB(ttc.fecha_emision, INTERVAL 5 HOUR))) <= 5
                                               )
                                            SET teh.tipo_tarjeta = 'sociedades'
                                            WHERE teh.tipo_tarjeta IS NULL
                                              AND ttc.id IS NULL
                                            """
                                        )
                                        upd_counts["fs"] = max(cursor.rowcount or 0, 0)

                                        await cursor.execute(
                                            """
                                            UPDATE tn_tarjetavirtual_estados_historial teh
                                            INNER JOIN tn_tarjetavirtual_dispositivos d
                                                ON d.tarjeta_id = teh.tarjeta_id
                                               AND (
                                                   ABS(TIMESTAMPDIFF(SECOND, teh.fecha, d.fecha_activacion)) <= 5
                                                   OR ABS(TIMESTAMPDIFF(SECOND, teh.fecha, DATE_SUB(d.fecha_activacion, INTERVAL 5 HOUR))) <= 5
                                               )
                                            SET teh.tipo_tarjeta = d.tipo_tarjeta
                                            WHERE teh.tipo_tarjeta IS NULL
                                              AND teh.estado = 'Activa'
                                            """
                                        )
                                        upd_counts["fa"] = max(cursor.rowcount or 0, 0)

                                        await cursor.execute(
                                            """
                                            SELECT
                                                COALESCE(teh.tipo_tarjeta,
                                                    CASE WHEN ttc.id IS NULL AND tts.id IS NULL THEN 'NULL_HUERFANO' ELSE 'NULL_AMBIGUO' END
                                                ) AS est,
                                                COUNT(*) AS total
                                            FROM tn_tarjetavirtual_estados_historial teh
                                            LEFT JOIN tn_tarjetavirtual_contadores ttc ON ttc.id = teh.tarjeta_id
                                            LEFT JOIN tn_tarjetavirtual_sociedades tts ON tts.id = teh.tarjeta_id
                                            GROUP BY est
                                            """
                                        )
                                        tot_rows = await cursor.fetchall() or []
                                        totales_str = ",".join(
                                            f"{r.get('est')}={r.get('total')}" for r in tot_rows
                                        )
                                    except Exception as e_bf:
                                        errores_mig.append(f"backfill:{e_bf}")

                                # 6.4 Guardar resultado visible en Desarrollo -> Configuración del sistema
                                fecha_mig = datetime.now(COLOMBIA_TZ).strftime("%Y-%m-%d %H:%M:%S")
                                estado_global = "ERROR" if errores_mig else "OK"
                                bf_str = ",".join(f"{k}={v}" for k, v in upd_counts.items())
                                resumen_mig = (
                                    f"{estado_global} | {fecha_mig} | "
                                    f"branding(pk={st_pk},ai={st_ai}) | "
                                    f"historial(col={st_col},idx={st_idx}) | "
                                    f"backfill({bf_str}) | "
                                    f"totales({totales_str})"
                                )
                                if errores_mig:
                                    resumen_mig += " | err=" + "; ".join(errores_mig)[:350]

                                await cursor.execute(
                                    "SELECT 1 FROM tn_tarjetavirtual_config WHERE variable = %s LIMIT 1",
                                    (mig_var_name,),
                                )
                                if await cursor.fetchone():
                                    await cursor.execute(
                                        "UPDATE tn_tarjetavirtual_config SET valor = %s, activo = 1 WHERE variable = %s",
                                        (resumen_mig, mig_var_name),
                                    )
                                else:
                                    await cursor.execute(
                                        "INSERT INTO tn_tarjetavirtual_config (variable, valor, activo) VALUES (%s, %s, 1)",
                                        (mig_var_name, resumen_mig),
                                    )
                                print(f"[SchemaMigration] {mig_var_name}: {resumen_mig}")
                            finally:
                                try:
                                    await cursor.execute("SELECT RELEASE_LOCK('nx_mig_hallazgos_20261228')")
                                except Exception:
                                    pass
                except Exception as e_mig:
                    print(f"[SchemaMigration] Advertencia en migración de hallazgos 2026-12-28: {e_mig}")

                await conn.commit()
        finally:
            conn.close()

    async def get_all(
        self, 
        tipo_tarjeta: Optional[str] = None, 
        client_id: Optional[int] = None, 
        page: int = 1, 
        page_size: int = 10,
        texto: Optional[str] = None,               # Búsqueda general (nombre / razón social, tarjeta/inscripción, expediente, documento/nit, correo)
        filtro_documento: Optional[str] = None,    # Documento (contadores) / NIT (sociedades)
        filtro_expediente: Optional[str] = None,   # No. Expediente
        filtro_resolucion: Optional[str] = None,   # Resolución
        filtro_acta_jcc: Optional[str] = None,     # Acta JCC
        filtro_no_tarjeta: Optional[str] = None,   # Número de tarjeta (solo contadores)
        filtro_inscripcion: Optional[str] = None,  # Inscripción (solo sociedades)
        filtro_correo: Optional[str] = None,       # Correo electrónico
        order_by: Optional[str] = None,
        order_dir: str = "DESC",
        extra_filters: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:

        page_size = min(max(page_size, 1), 50000)
        page = max(page, 1)
        
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                if tipo_tarjeta not in ["contadores", "sociedades"]:
                    return {"data": [], "total": 0, "page": page, "page_size": page_size, "total_pages": 0}

                offset = (page - 1) * page_size
                order_dir = "ASC" if order_dir.upper() == "ASC" else "DESC"

                # ==========================================
                # CONSTRUCCIÓN DINÁMICA DE FILTROS Y ORDEN
                # ==========================================
                if tipo_tarjeta == "contadores":
                    base_from = "FROM tn_tarjetavirtual_contadores ttc"
                    
                    # Whitelist de columnas permitidas para ordenar (evita SQL Injection)
                    columnas_permitidas = {
                        "id": "ttc.id",
                        "no_tarjeta": "ttc.no_tarjeta",
                        "nombre_completo": "nombre_completo",
                        "tipo_documento": "ttc.tipo_documento",
                        "no_documento": "ttc.no_documento",
                        "documento": "ttc.no_documento",
                        "no_expd": "ttc.no_expd",
                        "resolucion": "ttc.resolucion",
                        "acta_jcc": "ttc.acta_jcc",
                        "correo": "ttc.correo",
                        "fecha_emision": "ttc.fecha_emision",
                        "fecha_activacion": "fecha_activacion",
                        "version_firma": "ttc.version_firma"
                    }
                    
                    # Condiciones WHERE dinámicas
                    conditions = ["1=1"]
                    params = []
                    
                    if texto:
                        term = f"%{texto}%"
                        conditions.append("""(
                            CONCAT(IFNULL(ttc.nombres, ''), ' ', IFNULL(ttc.primer_apellido, ''), ' ', IFNULL(ttc.segundo_apellido, '')) LIKE %s
                            OR ttc.no_tarjeta LIKE %s
                            OR CAST(ttc.no_expd AS CHAR) LIKE %s
                            OR ttc.no_documento LIKE %s
                            OR CONCAT(IFNULL(ttc.tipo_documento, ''), ' ', IFNULL(ttc.no_documento, '')) LIKE %s
                            OR ttc.correo LIKE %s
                        )""")
                        params.extend([term, term, term, term, term, term])
                    if filtro_documento:
                        term_doc = f"%{filtro_documento}%"
                        conditions.append("(ttc.no_documento LIKE %s OR CONCAT(IFNULL(ttc.tipo_documento, ''), ' ', IFNULL(ttc.no_documento, '')) LIKE %s)")
                        params.extend([term_doc, term_doc])
                    if filtro_expediente:
                        conditions.append("CAST(ttc.no_expd AS CHAR) LIKE %s")
                        params.append(f"%{filtro_expediente}%")
                    if filtro_resolucion:
                        conditions.append("ttc.resolucion LIKE %s")
                        params.append(f"%{filtro_resolucion}%")
                    if filtro_acta_jcc:
                        conditions.append("ttc.acta_jcc LIKE %s")
                        params.append(f"%{filtro_acta_jcc}%")
                    if filtro_no_tarjeta:
                        conditions.append("ttc.no_tarjeta LIKE %s")
                        params.append(f"%{filtro_no_tarjeta}%")
                    if filtro_correo:
                        conditions.append("ttc.correo LIKE %s")
                        params.append(f"%{filtro_correo}%")

                    extra = extra_filters or {}
                    if extra.get("fecha_resolucion_desde"):
                        conditions.append("DATE(ttc.fecha_resolucion) >= %s")
                        params.append(extra["fecha_resolucion_desde"])
                    if extra.get("fecha_resolucion_hasta"):
                        conditions.append("DATE(ttc.fecha_resolucion) <= %s")
                        params.append(extra["fecha_resolucion_hasta"])
                    if extra.get("fecha_emision_desde"):
                        conditions.append("DATE(ttc.fecha_emision) >= %s")
                        params.append(extra["fecha_emision_desde"])
                    if extra.get("fecha_emision_hasta"):
                        conditions.append("DATE(ttc.fecha_emision) <= %s")
                        params.append(extra["fecha_emision_hasta"])
                    if extra.get("fecha_radicacion_desde"):
                        conditions.append("DATE(ttc.fecha_radicacion) >= %s")
                        params.append(extra["fecha_radicacion_desde"])
                    if extra.get("fecha_radicacion_hasta"):
                        conditions.append("DATE(ttc.fecha_radicacion) <= %s")
                        params.append(extra["fecha_radicacion_hasta"])
                    if extra.get("fecha_estado_desde"):
                        conditions.append("DATE(ttc.fecha_estado) >= %s")
                        params.append(extra["fecha_estado_desde"])
                    if extra.get("fecha_estado_hasta"):
                        conditions.append("DATE(ttc.fecha_estado) <= %s")
                        params.append(extra["fecha_estado_hasta"])
                    if extra.get("fecha_grado_desde"):
                        conditions.append("DATE(ttc.fecha_grado) >= %s")
                        params.append(extra["fecha_grado_desde"])
                    if extra.get("fecha_grado_hasta"):
                        conditions.append("DATE(ttc.fecha_grado) <= %s")
                        params.append(extra["fecha_grado_hasta"])
                    if extra.get("estado_tarjeta"):
                        conditions.append("LOWER(ttc.estado) = LOWER(%s)")
                        params.append(extra["estado_tarjeta"])
                    if extra.get("estado_contador"):
                        conditions.append("LOWER(ttc.estado_contador) = LOWER(%s)")
                        params.append(extra["estado_contador"])
                    if extra.get("tipo_asociado"):
                        raw_t = extra["tipo_asociado"].strip()
                        norm_t = raw_t.lower().replace("ó", "o").replace("í", "i").replace("á", "a").replace("é", "e").replace("ú", "u")
                        tipo_map = {
                            "primera vez": "primeraVez",
                            "primera_vez": "primeraVez",
                            "primeravez": "primeraVez",
                            "sustitucion": "sustitucion",
                            "duplicado": "duplicado",
                            "modificacion": "modificacion",
                            "renovacion": "renovacion",
                        }
                        t_asoc = tipo_map.get(norm_t, raw_t)
                        conditions.append("(LOWER(ttc.tipo_asociado) = LOWER(%s) OR (%s = 'primeraVez' AND (ttc.tipo_asociado IS NULL OR ttc.tipo_asociado = '')))")
                        params.extend([t_asoc, t_asoc])
                    if extra.get("tipo_documento"):
                        conditions.append("UPPER(TRIM(COALESCE(ttc.tipo_documento, 'CC'))) = UPPER(TRIM(%s))")
                        params.append(str(extra["tipo_documento"]).strip())
                    if extra.get("version_firma") is not None and str(extra.get("version_firma")).strip() != "":
                        try:
                            v_int = int(str(extra["version_firma"]).lower().replace("v", "").strip())
                            conditions.append("ttc.version_firma = %s")
                            params.append(v_int)
                        except ValueError:
                            pass

                    where_clause = " WHERE " + " AND ".join(conditions)
                    
                    # Columna de ordenamiento
                    order_column = columnas_permitidas.get(order_by, "ttc.id")

                elif tipo_tarjeta == "sociedades":
                    base_from = "FROM tn_tarjetavirtual_sociedades tts"
                    
                    columnas_permitidas = {
                        "id": "tts.id",
                        "razon_social": "tts.razon_social",
                        "nit": "tts.nit",
                        "no_expd": "tts.no_expd",
                        "inscripcion": "tts.inscripcion",
                        "resolucion": "tts.resolucion",
                        "acta_jcc": "tts.acta_jcc",
                        "fecha_emision": "tts.fecha_emision",
                        "fecha_activacion": "fecha_activacion",
                        "version_firma": "tts.version_firma"
                    }
                    
                    conditions = ["1=1"]
                    params = []
                    
                    if texto:
                        term = f"%{texto}%"
                        conditions.append("""(
                            tts.razon_social LIKE %s
                            OR tts.nit LIKE %s
                            OR CAST(tts.no_expd AS CHAR) LIKE %s
                            OR tts.inscripcion LIKE %s
                            OR tts.resolucion LIKE %s
                        )""")
                        params.extend([term, term, term, term, term])
                    if filtro_documento:
                        conditions.append("tts.nit LIKE %s")
                        params.append(f"%{filtro_documento}%")
                    if filtro_expediente:
                        conditions.append("CAST(tts.no_expd AS CHAR) LIKE %s")
                        params.append(f"%{filtro_expediente}%")
                    if filtro_resolucion:
                        conditions.append("tts.resolucion LIKE %s")
                        params.append(f"%{filtro_resolucion}%")
                    if filtro_acta_jcc:
                        conditions.append("tts.acta_jcc LIKE %s")
                        params.append(f"%{filtro_acta_jcc}%")
                    if filtro_inscripcion:
                        conditions.append("tts.inscripcion LIKE %s")
                        params.append(f"%{filtro_inscripcion}%")

                    extra = extra_filters or {}
                    if extra.get("fecha_resolucion_desde"):
                        conditions.append("DATE(tts.fecha_resolucion) >= %s")
                        params.append(extra["fecha_resolucion_desde"])
                    if extra.get("fecha_resolucion_hasta"):
                        conditions.append("DATE(tts.fecha_resolucion) <= %s")
                        params.append(extra["fecha_resolucion_hasta"])
                    if extra.get("fecha_emision_desde"):
                        conditions.append("DATE(tts.fecha_emision) >= %s")
                        params.append(extra["fecha_emision_desde"])
                    if extra.get("fecha_emision_hasta"):
                        conditions.append("DATE(tts.fecha_emision) <= %s")
                        params.append(extra["fecha_emision_hasta"])
                    if extra.get("fecha_radicacion_desde"):
                        conditions.append("DATE(tts.fecha_radicacion) >= %s")
                        params.append(extra["fecha_radicacion_desde"])
                    if extra.get("fecha_radicacion_hasta"):
                        conditions.append("DATE(tts.fecha_radicacion) <= %s")
                        params.append(extra["fecha_radicacion_hasta"])
                    if extra.get("estado_tarjeta"):
                        conditions.append("LOWER(tts.estado) = LOWER(%s)")
                        params.append(extra["estado_tarjeta"])
                    if extra.get("estado_sociedad"):
                        conditions.append("LOWER(tts.estado_sociedad) = LOWER(%s)")
                        params.append(extra["estado_sociedad"])
                    if extra.get("tipo_asociado"):
                        raw_t = extra["tipo_asociado"].strip()
                        norm_t = raw_t.lower().replace("ó", "o").replace("í", "i").replace("á", "a").replace("é", "e").replace("ú", "u")
                        tipo_map = {
                            "primera vez": "primeraVez",
                            "primera_vez": "primeraVez",
                            "primeravez": "primeraVez",
                            "sustitucion": "sustitucion",
                            "duplicado": "duplicado",
                            "modificacion": "modificacion",
                            "renovacion": "renovacion",
                        }
                        t_asoc = tipo_map.get(norm_t, raw_t)
                        conditions.append("(LOWER(tts.tipo_asociado) = LOWER(%s) OR (%s = 'primeraVez' AND (tts.tipo_asociado IS NULL OR tts.tipo_asociado = '')))")
                        params.extend([t_asoc, t_asoc])
                    if extra.get("tipo_documento"):
                        conditions.append("UPPER(TRIM(COALESCE(ttc.tipo_documento, 'CC'))) = UPPER(TRIM(%s))")
                        params.append(str(extra["tipo_documento"]).strip())
                    if extra.get("version_firma") is not None and str(extra.get("version_firma")).strip() != "":
                        try:
                            v_int = int(str(extra["version_firma"]).lower().replace("v", "").strip())
                            conditions.append("tts.version_firma = %s")
                            params.append(v_int)
                        except ValueError:
                            pass

                    where_clause = " WHERE " + " AND ".join(conditions)
                    order_column = columnas_permitidas.get(order_by, "tts.id")

                # ==========================================
                # 1. CONSULTA DE CONTEO (CON FILTROS)
                # ==========================================
                count_query = f"SELECT COUNT(*) as total {base_from} {where_clause}"
                await cursor.execute(count_query, tuple(params))
                count_result = await cursor.fetchone()
                total_records = count_result['total'] if count_result else 0

                total_pages = math.ceil(total_records / page_size) if total_records > 0 else 0

                if total_records == 0:
                    return {"data": [], "total": 0, "page": page, "page_size": page_size, "total_pages": 0}

                # ==========================================
                # 2. CONSULTA DE DATOS (CON FILTROS, ORDEN Y PAGINACIÓN)
                # ==========================================
                if tipo_tarjeta == "contadores":
                    select_fields = """
                        SELECT ttc.id,
                            ttc.no_tarjeta,
                            CONCAT(IFNULL(ttc.nombres,''), ' ', IFNULL(ttc.primer_apellido,''), ' ', IFNULL(ttc.segundo_apellido,'')) AS nombre_completo,
                            ttc.nombres,
                            ttc.primer_apellido,
                            ttc.segundo_apellido,
                            ttc.no_expd,
                            ttc.tipo_asociado,
                            DATE_FORMAT(ttc.fecha_emision, '%%Y-%%m-%%d %%H:%%i:%%s') AS fecha_emision,
                            ttc.tipo_documento,
                            ttc.no_documento,
                            ttc.correo,
                            ttc.universidad,
                            ttc.estado AS estado_tarjeta,
                            ttc.estado_contador,
                            ttc.resolucion,
                            DATE_FORMAT(ttc.fecha_estado, '%%Y-%%m-%%d %%H:%%i:%%s') AS fecha_estado,
                            DATE_FORMAT(ttc.fecha_radicacion, '%%Y-%%m-%%d %%H:%%i:%%s') AS fecha_radicacion,
                            DATE_FORMAT(ttc.fecha_resolucion, '%%Y-%%m-%%d') AS fecha_resolucion,
                            ttc.acta_jcc,
                            DATE_FORMAT(ttc.fecha_grado, '%%Y-%%m-%%d') AS fecha_grado,
                            ttc.seccional,
                            ttc.foto,
                            ttc.hash_sha256,
                            ttc.token_verificacion,
                            ttc.consecutivo_soporte_activacion,
                            COALESCE(ttc.version_firma, 1) AS version_firma,
                            (SELECT DATE_FORMAT(MIN(teh.fecha), '%%Y-%%m-%%d %%H:%%i:%%s') FROM tn_tarjetavirtual_estados_historial teh WHERE teh.tarjeta_id = ttc.id AND (teh.tipo_tarjeta = 'contadores' OR teh.tipo_tarjeta IS NULL) AND teh.estado = 'Activa') AS fecha_activacion
                    """
                else:
                    select_fields = """
                        SELECT tts.id,
                            tts.no_expd,
                            tts.razon_social,
                            tts.nit,
                            tts.tipo_asociado,
                            DATE_FORMAT(tts.fecha_emision, '%%Y-%%m-%%d %%H:%%i:%%s') AS fecha_emision,
                            tts.tipo_sociedad,
                            tts.inscripcion,
                            tts.correo,
                            DATE_FORMAT(tts.fecha_radicacion, '%%Y-%%m-%%d %%H:%%i:%%s') AS fecha_radicacion,
                            tts.estado AS estado_tarjeta,
                            tts.estado_sociedad,
                            tts.resolucion,
                            DATE_FORMAT(tts.fecha_resolucion, '%%Y-%%m-%%d') AS fecha_resolucion,
                            tts.acta_jcc,
                            tts.estado_solicitud,
                            tts.tipo_solicitud,
                            tts.representante_legal,
                            tts.foto,
                            tts.hash_sha256,
                            tts.token_verificacion,
                            tts.consecutivo_soporte_activacion,
                            COALESCE(tts.version_firma, 1) AS version_firma,
                            (SELECT DATE_FORMAT(MIN(teh.fecha), '%%Y-%%m-%%d %%H:%%i:%%s') FROM tn_tarjetavirtual_estados_historial teh WHERE teh.tarjeta_id = tts.id AND (teh.tipo_tarjeta = 'sociedades' OR teh.tipo_tarjeta IS NULL) AND teh.estado = 'Activa') AS fecha_activacion
                    """

                data_query = f"""
                    {select_fields}
                    {base_from}
                    {where_clause}
                    ORDER BY {order_column} {order_dir}
                    LIMIT %s OFFSET %s
                """
                
                # Importante: los parámetros del LIMIT y OFFSET van al final
                data_params = params + [page_size, offset]
                await cursor.execute(data_query, tuple(data_params))
                rows = await cursor.fetchall()

                return {
                    "data": rows,
                    "total": total_records,
                    "page": page,
                    "page_size": page_size,
                    "total_pages": total_pages
                }
                
        except Exception as e:
            print(f"Error al obtener el listado de tarjetas: {e}")
            raise e
        finally:
            conn.close()

    _SQL_SELECT_CONTADOR = """
        SELECT ttc.id,
            ttc.no_tarjeta,
            CONCAT(ttc.nombres, ' ', ttc.primer_apellido, ' ', IFNULL(ttc.segundo_apellido,'')) AS nombre_completo,
            ttc.nombres,
            ttc.primer_apellido,
            ttc.segundo_apellido,
            ttc.no_expd,
            ttc.tipo_asociado,
            DATE_FORMAT(ttc.fecha_emision, '%%Y-%%m-%%d %%H:%%i:%%s') AS fecha_emision,
            ttc.tipo_documento,
            ttc.no_documento,
            ttc.correo,
            ttc.universidad,
            ttc.estado AS estado_tarjeta,
            ttc.estado_contador,
            ttc.resolucion,
            DATE_FORMAT(ttc.fecha_estado, '%%Y-%%m-%%d %%H:%%i:%%s') AS fecha_estado,
            DATE_FORMAT(ttc.fecha_radicacion, '%%Y-%%m-%%d %%H:%%i:%%s') AS fecha_radicacion,
            DATE_FORMAT(ttc.fecha_resolucion, '%%Y-%%m-%%d') AS fecha_resolucion,
            ttc.acta_jcc,
            DATE_FORMAT(ttc.fecha_grado, '%%Y-%%m-%%d') AS fecha_grado,
            ttc.seccional,
            ttc.foto,
            ttc.hash_sha256,
            ttc.token_verificacion,
            ttc.consecutivo_soporte_activacion,
            COALESCE(ttc.version_firma, 1) AS version_firma,
            (SELECT DATE_FORMAT(MIN(teh.fecha), '%%Y-%%m-%%d %%H:%%i:%%s') FROM tn_tarjetavirtual_estados_historial teh WHERE teh.tarjeta_id = ttc.id AND (teh.tipo_tarjeta = 'contadores' OR teh.tipo_tarjeta IS NULL) AND teh.estado = 'Activa') AS fecha_activacion
        FROM tn_tarjetavirtual_contadores ttc
    """

    _SQL_SELECT_SOCIEDAD = """
        SELECT tts.id,
            tts.no_expd,
            tts.razon_social,
            tts.nit,
            tts.tipo_asociado,
            DATE_FORMAT(tts.fecha_emision, '%%Y-%%m-%%d %%H:%%i:%%s') AS fecha_emision,
            tts.tipo_sociedad,
            tts.inscripcion,
            tts.correo,
            DATE_FORMAT(tts.fecha_radicacion, '%%Y-%%m-%%d %%H:%%i:%%s') AS fecha_radicacion,
            tts.estado AS estado_tarjeta,
            tts.estado_sociedad,
            tts.resolucion,
            DATE_FORMAT(tts.fecha_resolucion, '%%Y-%%m-%%d') AS fecha_resolucion,
            tts.acta_jcc,
            tts.estado_solicitud,
            tts.tipo_solicitud,
            tts.representante_legal,
            tts.foto,
            tts.hash_sha256,
            tts.token_verificacion,
            tts.consecutivo_soporte_activacion,
            COALESCE(tts.version_firma, 1) AS version_firma,
            (SELECT DATE_FORMAT(MIN(teh.fecha), '%%Y-%%m-%%d %%H:%%i:%%s') FROM tn_tarjetavirtual_estados_historial teh WHERE teh.tarjeta_id = tts.id AND (teh.tipo_tarjeta = 'sociedades' OR teh.tipo_tarjeta IS NULL) AND teh.estado = 'Activa') AS fecha_activacion
        FROM tn_tarjetavirtual_sociedades tts
    """

    async def _query_single_tarjeta(
        self,
        cursor,
        field_name: str,
        field_value: Any,
        tipo_tarjeta: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """Busca una tarjeta individual por un campo (id o hash_sha256) sin duplicar sentencias SQL."""
        if tipo_tarjeta == "contadores":
            await cursor.execute(
                f"{self._SQL_SELECT_CONTADOR} WHERE ttc.{field_name} = %s ORDER BY ttc.id DESC LIMIT 1",
                (field_value,)
            )
            row = await cursor.fetchone()
            if row:
                row["tipo_tarjeta"] = "contadores"
            return row
        elif tipo_tarjeta == "sociedades":
            await cursor.execute(
                f"{self._SQL_SELECT_SOCIEDAD} WHERE tts.{field_name} = %s ORDER BY tts.id DESC LIMIT 1",
                (field_value,)
            )
            row = await cursor.fetchone()
            if row:
                row["tipo_tarjeta"] = "sociedades"
            return row
        else:
            # Si no se especifica tipo_tarjeta, buscar primero en contadores
            await cursor.execute(
                f"{self._SQL_SELECT_CONTADOR} WHERE ttc.{field_name} = %s ORDER BY ttc.id DESC LIMIT 1",
                (field_value,)
            )
            row = await cursor.fetchone()
            if row:
                row["tipo_tarjeta"] = "contadores"
                return row
            # Si no se encuentra en contadores, buscar en sociedades
            await cursor.execute(
                f"{self._SQL_SELECT_SOCIEDAD} WHERE tts.{field_name} = %s ORDER BY tts.id DESC LIMIT 1",
                (field_value,)
            )
            row = await cursor.fetchone()
            if row:
                row["tipo_tarjeta"] = "sociedades"
                return row
            return None

    async def get_by_id(self, tarjeta_id: int, tipo_tarjeta: Optional[str] = None, client_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                return await self._query_single_tarjeta(cursor, "id", tarjeta_id, tipo_tarjeta)
        finally:
            conn.close()

    async def get_by_hash(self, hash_sha256: str, tipo_tarjeta: Optional[str] = None, client_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Busca estrictamente por hash_sha256 canónico (usado para activación privada y OTP)."""
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                return await self._query_single_tarjeta(cursor, "hash_sha256", hash_sha256, tipo_tarjeta)
        finally:
            conn.close()

    async def get_by_verification_token(
        self,
        token: str,
        tipo_tarjeta: Optional[str] = None,
        client_id: Optional[int] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Busca una tarjeta para la vista de verificación pública (/admin/tardigitales/verificar).
        Prioriza la búsqueda por 'token_verificacion' y mantiene fallback a 'hash_sha256'
        para compatibilidad con tarjetas generadas antes del desacoplamiento de seguridad.
        """
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                # 1. Búsqueda por token_verificacion (QR público)
                tarjeta = await self._query_single_tarjeta(cursor, "token_verificacion", token, tipo_tarjeta)
                if tarjeta:
                    return tarjeta
                # 2. Fallback a hash_sha256 para tarjetas legacy
                return await self._query_single_tarjeta(cursor, "hash_sha256", token, tipo_tarjeta)
        finally:
            conn.close()

    async def get_historial(self, tarjeta_id: int, client_id: Optional[int] = None, tipo: Optional[str] = None) -> Dict[str, Any]:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                # 1. Obtener datos básicos de la tarjeta para determinar el tipo real (contadores o sociedades)
                tarjeta = None
                tipo_resuelto: Optional[str] = None
                if tipo and (tipo.lower() == 'sociedad' or tipo.lower() == 'sociedades'):
                    await cursor.execute(
                        """
                        SELECT 
                            tts.id, 
                            tts.no_expd, 
                            tts.no_expd AS expediente, 
                            tts.nit, 
                            tts.nit AS documento, 
                            tts.razon_social, 
                            tts.razon_social AS solicitante, 
                            tts.inscripcion, 
                            tts.inscripcion AS matricula,
                            tts.representante_legal, 
                            tts.representante_legal AS representante, 
                            tts.estado AS estado_tarjeta, 
                            tts.estado AS tarjeta, 
                            tts.tipo_asociado,
                            DATE_FORMAT(tts.fecha_emision, '%%Y-%%m-%%d %%H:%%i:%%s') AS fecha_emision, 
                            tts.foto
                        FROM tn_tarjetavirtual_sociedades tts 
                        WHERE tts.id = %s
                        """,
                        (tarjeta_id,)
                    )
                    tarjeta = await cursor.fetchone()
                    if tarjeta:
                        tipo_resuelto = "sociedades"
                
                if not tarjeta:
                    await cursor.execute(
                        """
                        SELECT 
                            ttc.id, 
                            ttc.no_expd, 
                            ttc.no_expd AS expediente, 
                            CONCAT(IFNULL(ttc.tipo_documento,''), ' ', IFNULL(ttc.no_documento,'')) AS documento, 
                            ttc.no_documento,
                            ttc.tipo_documento,
                            CONCAT(IFNULL(ttc.nombres,''), ' ', IFNULL(ttc.primer_apellido,''), ' ', IFNULL(ttc.segundo_apellido,'')) AS nombre_completo, 
                            CONCAT(IFNULL(ttc.nombres,''), ' ', IFNULL(ttc.primer_apellido,''), ' ', IFNULL(ttc.segundo_apellido,'')) AS solicitante, 
                            ttc.no_tarjeta, 
                            ttc.no_tarjeta AS matricula, 
                            ttc.estado AS estado_tarjeta, 
                            ttc.estado AS tarjeta, 
                            ttc.tipo_asociado,
                            ttc.correo, 
                            ttc.universidad, 
                            DATE_FORMAT(ttc.fecha_emision, '%%Y-%%m-%%d %%H:%%i:%%s') AS fecha_emision, 
                            ttc.foto
                        FROM tn_tarjetavirtual_contadores ttc 
                        WHERE ttc.id = %s
                        """,
                        (tarjeta_id,)
                    )
                    tarjeta = await cursor.fetchone()
                    if tarjeta:
                        tipo_resuelto = "contadores"

                if not tarjeta:
                    await cursor.execute(
                        """
                        SELECT 
                            tts.id, 
                            tts.no_expd, 
                            tts.no_expd AS expediente, 
                            tts.nit, 
                            tts.nit AS documento, 
                            tts.razon_social, 
                            tts.razon_social AS solicitante, 
                            tts.inscripcion, 
                            tts.inscripcion AS matricula,
                            tts.representante_legal, 
                            tts.representante_legal AS representante, 
                            tts.estado AS estado_tarjeta, 
                            tts.estado AS tarjeta, 
                            tts.tipo_asociado,
                            DATE_FORMAT(tts.fecha_emision, '%%Y-%%m-%%d %%H:%%i:%%s') AS fecha_emision, 
                            tts.foto
                        FROM tn_tarjetavirtual_sociedades tts 
                        WHERE tts.id = %s
                        """,
                        (tarjeta_id,)
                    )
                    tarjeta = await cursor.fetchone()
                    if tarjeta:
                        tipo_resuelto = "sociedades"

                if not tipo_resuelto and tipo:
                    tipo_resuelto = "sociedades" if tipo.lower() in ("sociedad", "sociedades") else "contadores"

                # 2. Obtener estados de la tarjeta filtrados por tipo_tarjeta
                if tipo_resuelto:
                    await cursor.execute(
                        """
                        SELECT
                            id,
                            tarjeta_id,
                            estado,
                            descripcion,
                            DATE_FORMAT(fecha, '%%Y-%%m-%%d %%H:%%i') AS fecha,
                            realizado_por
                        FROM tn_tarjetavirtual_estados_historial
                        WHERE tarjeta_id = %s
                          AND (tipo_tarjeta = %s OR tipo_tarjeta IS NULL)
                        ORDER BY id DESC
                        """,
                        (tarjeta_id, tipo_resuelto)
                    )
                else:
                    await cursor.execute(
                        """
                        SELECT
                            id,
                            tarjeta_id,
                            estado,
                            descripcion,
                            DATE_FORMAT(fecha, '%%Y-%%m-%%d %%H:%%i') AS fecha,
                            realizado_por
                        FROM tn_tarjetavirtual_estados_historial
                        WHERE tarjeta_id = %s
                        ORDER BY id DESC
                        """,
                        (tarjeta_id,)
                    )
                estados = await cursor.fetchall()

                # 3. Obtener lecturas QR según documento del titular
                lecturas = []
                try:
                    doc_consultado = str(tarjeta.get("no_documento") or tarjeta.get("nit") or "") if tarjeta else ""
                    if doc_consultado:
                        await cursor.execute(
                            """
                            SELECT
                                id,
                                documento_consultado,
                                documento_consultor,
                                origen,
                                origen AS dispositivo,
                                ip,
                                DATE_FORMAT(fecha, '%%Y-%%m-%%d %%H:%%i') AS fecha
                            FROM tn_tarjetavirtual_lecturas_historial
                            WHERE documento_consultado = %s
                            ORDER BY id DESC
                            LIMIT 50
                            """,
                            (doc_consultado,)
                        )
                        lecturas = await cursor.fetchall()
                except Exception as e_lec:
                    print(f"[TarjetasRepository] Error consultando lecturas QR para {tarjeta_id}: {e_lec}")
                    lecturas = []

                # 4. Obtener historial de actualizaciones de datos personales
                actualizaciones = []
                try:
                    tipo_hist = "sociedades" if (
                        (tipo and "sociedad" in tipo.lower())
                        or (tarjeta and tarjeta.get("nit") and not tarjeta.get("no_documento"))
                    ) else "contadores"
                    await cursor.execute(
                        """
                        SELECT
                            id,
                            tarjeta_id,
                            tipo_tarjeta,
                            usuario,
                            ip,
                            DATE_FORMAT(fecha, '%%Y-%%m-%%d %%H:%%i') AS fecha
                        FROM tn_tarjetavirtual_actualizaciones_historial
                        WHERE tarjeta_id = %s AND tipo_tarjeta = %s
                        ORDER BY fecha DESC, id DESC
                        """,
                        (tarjeta_id, tipo_hist)
                    )
                    actualizaciones = await cursor.fetchall()
                except Exception as e_act:
                    print(f"[TarjetasRepository] Error consultando actualizaciones de datos personales para {tarjeta_id}: {e_act}")
                    actualizaciones = []

                # 5. Obtener historial de tipo (Primera vez -> Duplicado)
                tipos = []
                tipo_labels_map = {
                    "primeravez": "Primera vez",
                    "primera vez": "Primera vez",
                    "duplicado": "Duplicado",
                    "sustitucion": "Sustitución",
                    "sustitución": "Sustitución",
                    "modificacion": "Modificación",
                    "modificación": "Modificación",
                }
                try:
                    tipo_hist = "sociedades" if (
                        (tipo and "sociedad" in tipo.lower())
                        or (tarjeta and tarjeta.get("nit") and not tarjeta.get("no_documento"))
                    ) else "contadores"
                    await cursor.execute(
                        """
                        SELECT
                            id,
                            tarjeta_id,
                            tipo_tarjeta,
                            tipo_asociado,
                            origen,
                            DATE_FORMAT(fecha, '%%Y-%%m-%%d %%H:%%i') AS fecha
                        FROM tn_tarjetavirtual_tipos_historial
                        WHERE tarjeta_id = %s AND tipo_tarjeta = %s
                        ORDER BY fecha ASC, id ASC
                        """,
                        (tarjeta_id, tipo_hist)
                    )
                    rows_tipos = await cursor.fetchall()
                    for rt in (rows_tipos or []):
                        raw_t = str(rt.get("tipo_asociado") or "").strip()
                        lbl_t = tipo_labels_map.get(raw_t.lower(), raw_t or "Primera vez")
                        tipos.append({
                            "id": rt.get("id"),
                            "tipo_asociado": raw_t,
                            "tipo_label": lbl_t,
                            "fecha": rt.get("fecha"),
                            "origen": rt.get("origen")
                        })
                except Exception as e_tip:
                    print(f"[TarjetasRepository] Error consultando historial de tipo para {tarjeta_id}: {e_tip}")
                    tipos = []

                if not tipos and tarjeta:
                    raw_t = str(tarjeta.get("tipo_asociado") or "primeraVez").strip()
                    lbl_t = tipo_labels_map.get(raw_t.lower(), raw_t or "Primera vez")
                    fecha_em = str(tarjeta.get("fecha_emision") or "").strip()
                    fecha_em_ui = fecha_em[:16] if len(fecha_em) >= 16 else (fecha_em or "")
                    if fecha_em_ui:
                        tipos = [{
                            "id": 0,
                            "tipo_asociado": raw_t,
                            "tipo_label": lbl_t,
                            "fecha": fecha_em_ui,
                            "origen": "EMISION"
                        }]

                # Si no hay estados explícitos aún para este ID, generar registro inicial de emisión
                if not estados:
                    estados = [
                        {
                            "id": 1,
                            "tarjeta_id": tarjeta_id,
                            "estado": "Emitida",
                            "descripcion": "Credencial generada correctamente.",
                            "fecha": "Recientemente",
                            "realizado_por": "Sistema JCC"
                        }
                    ]

                return {
                    "tarjeta": tarjeta,
                    "estados": estados or [],
                    "lecturas": lecturas or [],
                    "actualizaciones": actualizaciones or [],
                    "tipos": tipos or []
                }
        finally:
            conn.close()

    async def get_validador_config(self, tipo_tarjeta: str = "contadores", client_id: Optional[int] = None) -> Dict[str, Any]:
        conn = await get_client_connection(client_id)
        tipo_normalizado = "sociedades" if tipo_tarjeta and "sociedad" in str(tipo_tarjeta).lower() else "contadores"
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    """
                    SELECT
                        id,
                        client_id,
                        tipo_tarjeta,
                        val_tarjeta_profesional,
                        val_fecha_resolucion,
                        val_resolucion,
                        val_nombre,
                        val_cedula,
                        val_institucion,
                        val_expediente,
                        val_numero_registro,
                        val_razon_social,
                        val_nit,
                        val_tipo_registro,
                        val_codigo_tarjeta,
                        val_foto,
                        val_estado
                    FROM tn_tarjetavirtual_config_validador
                    WHERE client_id = %s AND tipo_tarjeta = %s
                    LIMIT 1
                    """,
                    (client_id, tipo_normalizado)
                )
                row = await cursor.fetchone()
                if row:
                    for k in row:
                        if k.startswith("val_"):
                            row[k] = bool(row[k])
                    # Compatibilidad con nombres antiguos
                    row["val_nombres"] = row.get("val_nombre", True)
                    row["val_matricula"] = row.get("val_tarjeta_profesional", True)
                    row["val_numero_identificacion"] = row.get("val_cedula", True)
                    return row

                # Fallback por defecto si no existe registro
                return {
                    "client_id": client_id,
                    "tipo_tarjeta": tipo_normalizado,
                    "val_tarjeta_profesional": True,
                    "val_fecha_resolucion": True,
                    "val_resolucion": True,
                    "val_nombre": True,
                    "val_cedula": True,
                    "val_institucion": True,
                    "val_expediente": True,
                    "val_numero_registro": True,
                    "val_razon_social": True,
                    "val_nit": True,
                    "val_tipo_registro": True,
                    "val_codigo_tarjeta": True,
                    "val_foto": True,
                    "val_estado": True,
                    "val_nombres": True,
                    "val_matricula": True,
                    "val_numero_identificacion": True
                }
        finally:
            conn.close()

    async def save_validador_config(self, config_data: Dict[str, Any], tipo_tarjeta: str = "contadores", client_id: Optional[int] = None) -> bool:
        conn = await get_client_connection(client_id)
        tipo_normalizado = "sociedades" if tipo_tarjeta and "sociedad" in str(tipo_tarjeta).lower() else "contadores"
        try:
            async with conn.cursor() as cursor:
                # Helper para extraer booleano con fallback
                def b(key: str, fallback_key: str = None, default: int = 1) -> int:
                    val = config_data.get(key)
                    if val is None and fallback_key:
                        val = config_data.get(fallback_key)
                    if val is None:
                        return default
                    return 1 if bool(val) else 0

                # Campos Contadores
                v_tp = b("val_tarjeta_profesional", "val_matricula", 1)
                v_fr = b("val_fecha_resolucion", None, 1)
                v_res = b("val_resolucion", None, 1)
                v_nom = b("val_nombre", "val_nombres", 1)
                v_ced = b("val_cedula", "val_numero_identificacion", 1)
                v_inst = b("val_institucion", None, 1)
                v_exp = b("val_expediente", None, 1)
                v_est = b("val_estado", None, 1)

                # Campos Sociedades
                v_reg = b("val_numero_registro", "val_matricula", 1)
                v_rs = b("val_razon_social", "val_nombres", 1)
                v_nit = b("val_nit", "val_numero_identificacion", 1)
                v_tr = b("val_tipo_registro", None, 1)

                # Comunes
                v_cod = b("val_codigo_tarjeta", None, 1)
                v_foto = b("val_foto", None, 1)

                await cursor.execute(
                    """
                    INSERT INTO tn_tarjetavirtual_config_validador (
                        client_id, tipo_tarjeta,
                        val_tarjeta_profesional, val_fecha_resolucion, val_resolucion,
                        val_nombre, val_nombres, val_cedula, val_numero_identificacion, val_institucion, val_expediente,
                        val_numero_registro, val_matricula, val_razon_social, val_nit, val_tipo_registro,
                        val_codigo_tarjeta, val_foto, val_estado
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        val_tarjeta_profesional = VALUES(val_tarjeta_profesional),
                        val_matricula = VALUES(val_matricula),
                        val_fecha_resolucion = VALUES(val_fecha_resolucion),
                        val_resolucion = VALUES(val_resolucion),
                        val_nombre = VALUES(val_nombre),
                        val_nombres = VALUES(val_nombres),
                        val_cedula = VALUES(val_cedula),
                        val_numero_identificacion = VALUES(val_numero_identificacion),
                        val_institucion = VALUES(val_institucion),
                        val_expediente = VALUES(val_expediente),
                        val_numero_registro = VALUES(val_numero_registro),
                        val_razon_social = VALUES(val_razon_social),
                        val_nit = VALUES(val_nit),
                        val_tipo_registro = VALUES(val_tipo_registro),
                        val_codigo_tarjeta = VALUES(val_codigo_tarjeta),
                        val_foto = VALUES(val_foto),
                        val_estado = VALUES(val_estado),
                        fecha_actualizacion = CURRENT_TIMESTAMP
                    """,
                    (
                        client_id, tipo_normalizado,
                        v_tp, v_fr, v_res,
                        v_nom, v_nom, v_ced, v_ced, v_inst, v_exp,
                        v_reg, v_reg, v_rs, v_nit, v_tr,
                        v_cod, v_foto, v_est
                    )
                )
                return True
        finally:
            conn.close()

    async def get_columns_config(self, tipo_tarjeta: str = "contadores", client_id: Optional[int] = None) -> List[Dict[str, Any]]:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    """
                    SELECT
                        key_name AS `key`,
                        label,
                        visible_defecto,
                        es_filtrable,
                        orden,
                        tipo_dato
                    FROM tn_tarjetavirtual_config_columnas_filtro_tarjetas
                    WHERE tipo_tarjeta = %s
                    ORDER BY orden ASC
                    """,
                    (tipo_tarjeta,)
                )
                rows = await cursor.fetchall()
                for row in rows:
                    row["visible_defecto"] = bool(row["visible_defecto"])
                    row["es_filtrable"] = bool(row["es_filtrable"])
                if tipo_tarjeta == "contadores" and not any(r.get("key") == "tipo_documento" for r in rows):
                    idx_doc = next((i for i, r in enumerate(rows) if r.get("key") == "no_documento"), len(rows))
                    rows.insert(idx_doc, {
                        "key": "tipo_documento",
                        "label": "Tipo documento",
                        "visible_defecto": True,
                        "es_filtrable": True,
                        "orden": 6,
                        "tipo_dato": "string"
                    })
                if not any(r.get("key") == "fecha_activacion" for r in rows):
                    rows.append({
                        "key": "fecha_activacion",
                        "label": "Fecha activación",
                        "visible_defecto": True,
                        "es_filtrable": True,
                        "orden": 75,
                        "tipo_dato": "datetime"
                    })
                if not any(r.get("key") == "version_firma" for r in rows):
                    rows.append({
                        "key": "version_firma",
                        "label": "Versión firma",
                        "visible_defecto": True,
                        "es_filtrable": True,
                        "orden": 76,
                        "tipo_dato": "number"
                    })
                return rows
        finally:
            conn.close()

    # Buscar por tipo y cliente (Tabla Única Unificada)
    async def get_by_cliente_and_tipo(self, id_cliente: Optional[int], tipo_id: int, client_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        cid = client_id or id_cliente
        conn = await get_client_connection(cid)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    """
                    SELECT
                        id, tipo_id, version, publicado,
                        version AS version_actual,
                        CASE WHEN publicado = 1 THEN version ELSE NULL END AS version_publicada,
                        logo, patron, logo_impresion, patron_impresion,
                        color_fondo, color_letra, color_letra_impresion,
                        nombre_director, firma_director, observacion,
                        usuario_creacion_id,
                        DATE_FORMAT(created_at, '%%Y-%%m-%%d %%H:%%i') AS created_at_formatted
                    FROM tn_tarjetavirtual_configuracion_branding
                    WHERE tipo_id = %s
                    ORDER BY publicado DESC, version DESC
                    LIMIT 1
                    """,
                    (tipo_id,),
                )
                return await cursor.fetchone()
        finally:
            conn.close()

    async def create_branding_credentials(self, branding_credencials_data: Dict[str, Any], client_id: Optional[int] = None) -> int:
        cid = client_id or branding_credencials_data.get("idCliente") or DEFAULT_CLIENT_ID
        tipo_id = int(branding_credencials_data.get("tipo_id", 1))
        conn = await get_client_connection(cid)
        cursor = None
        try:
            cursor = await conn.cursor()
            await cursor.execute("START TRANSACTION")
            
            await cursor.execute(
                "SELECT COALESCE(MAX(version), 0) FROM tn_tarjetavirtual_configuracion_branding WHERE tipo_id = %s",
                (tipo_id,)
            )
            max_row = await cursor.fetchone()
            next_version = (max_row[0] if max_row else 0) + 1
            
            is_published = 0
            pub_v = branding_credencials_data.get("version_publicada")
            if pub_v is not None and int(pub_v) == next_version:
                is_published = 1
                await cursor.execute(
                    "UPDATE tn_tarjetavirtual_configuracion_branding SET publicado = 0 WHERE tipo_id = %s",
                    (tipo_id,)
                )

            await cursor.execute(
                """
                INSERT INTO tn_tarjetavirtual_configuracion_branding (
                    tipo_id, version, publicado, logo, patron, logo_impresion, patron_impresion,
                    color_fondo, color_letra, color_letra_impresion, nombre_director, firma_director, observacion, usuario_creacion_id
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    tipo_id,
                    next_version,
                    is_published,
                    branding_credencials_data.get("logo"),
                    branding_credencials_data.get("patron"),
                    branding_credencials_data.get("logo_impresion"),
                    branding_credencials_data.get("patron_impresion"),
                    branding_credencials_data.get("color_fondo"),
                    branding_credencials_data.get("color_letra"),
                    branding_credencials_data.get("color_letra_impresion", "#0f172a"),
                    branding_credencials_data.get("nombre_director"),
                    branding_credencials_data.get("firma_director"),
                    branding_credencials_data.get("observacion"),
                    branding_credencials_data.get("usuario_creacion_id")
                )
            )
            
            branding_id = cursor.lastrowid
            await cursor.execute("COMMIT")
            return branding_id
            
        except Exception as e:
            if cursor:
                await cursor.execute("ROLLBACK")
            print(f"Error en create_branding_credentials: {e}")
            raise e
        finally:
            if cursor:
                await cursor.close()
            if conn:
                conn.close()

    async def get_by_id_branding_credencials(self, branding_credential_id: int, client_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    """
                    SELECT
                        id, tipo_id, version, publicado,
                        version AS version_actual,
                        CASE WHEN publicado = 1 THEN version ELSE NULL END AS version_publicada,
                        logo, patron, logo_impresion, patron_impresion,
                        color_fondo, color_letra, color_letra_impresion,
                        nombre_director, firma_director, observacion,
                        usuario_creacion_id,
                        DATE_FORMAT(created_at, '%%Y-%%m-%%d %%H:%%i') AS created_at_formatted
                    FROM tn_tarjetavirtual_configuracion_branding
                    WHERE id = %s OR tipo_id = %s
                    ORDER BY publicado DESC, version DESC
                    LIMIT 1
                    """,
                    (branding_credential_id, branding_credential_id)
                )
                row = await cursor.fetchone()
                return row
        finally:
            conn.close()

    async def get_branding_credentials_publish(self, branding_credential_id: int, client_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    """
                    SELECT
                        id, tipo_id, version, publicado,
                        version AS version_publicada,
                        logo, patron, logo_impresion, patron_impresion,
                        color_fondo, color_letra, color_letra_impresion,
                        nombre_director, firma_director, observacion,
                        usuario_creacion_id,
                        DATE_FORMAT(created_at, '%%Y-%%m-%%d %%H:%%i') AS created_at_formatted
                    FROM tn_tarjetavirtual_configuracion_branding
                    WHERE (tipo_id = %s OR id = %s) AND publicado = 1
                    ORDER BY version DESC
                    LIMIT 1
                    """,
                    (branding_credential_id, branding_credential_id)
                )
                row = await cursor.fetchone()
                
                if not row:
                    await cursor.execute(
                        """
                        SELECT
                            id, tipo_id, version, publicado,
                            version AS version_publicada,
                            logo, patron, logo_impresion, patron_impresion,
                            color_fondo, color_letra, color_letra_impresion,
                            nombre_director, firma_director, observacion,
                            usuario_creacion_id,
                            DATE_FORMAT(created_at, '%%Y-%%m-%%d %%H:%%i') AS created_at_formatted
                        FROM tn_tarjetavirtual_configuracion_branding
                        WHERE tipo_id = %s OR id = %s
                        ORDER BY version DESC
                        LIMIT 1
                        """,
                        (branding_credential_id, branding_credential_id)
                    )
                    row = await cursor.fetchone()
                    
                return row
        except Exception as e:
            print(f"Error al obtener branding publicado: {e}")
            raise e
        finally:
            conn.close()

    async def update_branding_credentials(self, branding_id: int, update_data: Dict[str, Any], client_id: Optional[int] = None) -> bool:
        return await self.create_branding_credentials(update_data, client_id) > 0

    async def validate_version_exists(self, branding_id: int, version: int, client_id: Optional[int] = None) -> bool:
        """Valida si una versión específica existe en la tabla de branding"""
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    """
                    SELECT COUNT(*) as count
                    FROM tn_tarjetavirtual_configuracion_branding
                    WHERE (tipo_id = %s OR id = %s) AND version = %s
                    """,
                    (branding_id, branding_id, version)
                )
                result = await cursor.fetchone()
                return result['count'] > 0
        finally:
            conn.close()

    async def update_branding_credentials_change_version(self, branding_id: int, data: Dict[str, Any], client_id: Optional[int] = None) -> None:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                version_to_publish = data.get('version_publicada')
                observacion = data.get('observacion')

                if version_to_publish is None:
                    raise ValueError("Debe especificar la versión a publicar.")

                if not await self.validate_version_exists(branding_id, version_to_publish, client_id):
                    raise ValueError(f"La versión {version_to_publish} no existe en el registro (MS-3858)")

                await cursor.execute(
                    """
                    SELECT
                        MAX(version) AS max_version,
                        MAX(CASE WHEN publicado = 1 THEN version ELSE NULL END) AS published_version
                    FROM tn_tarjetavirtual_configuracion_branding
                    WHERE tipo_id = %s OR id = %s
                    """,
                    (branding_id, branding_id)
                )
                meta = await cursor.fetchone() or {}
                max_version = meta.get("max_version")
                published_version = meta.get("published_version")

                if max_version is not None and int(version_to_publish) != int(max_version):
                    raise ValueError(
                        f"Solo se permite publicar la última versión guardada (v{max_version}). No es posible publicar versiones anteriores."
                    )

                if published_version is not None and int(version_to_publish) == int(published_version):
                    raise ValueError(f"La versión v{version_to_publish} ya se encuentra publicada.")

                await cursor.execute(
                    """
                    UPDATE tn_tarjetavirtual_configuracion_branding
                    SET publicado = 0
                    WHERE tipo_id = %s OR id = %s
                    """,
                    (branding_id, branding_id)
                )

                await cursor.execute(
                    """
                    UPDATE tn_tarjetavirtual_configuracion_branding
                    SET publicado = 1, observacion = %s, updated_at = NOW()
                    WHERE (tipo_id = %s OR id = %s) AND version = %s
                    """,
                    (observacion, branding_id, branding_id, version_to_publish)
                )
        finally:
            conn.close()

    async def list_history_branding_credentials(
        self,
        branding_id: int,
        client_id: Optional[int] = None,
        page: int = 1,
        page_size: int = 10,
    ) -> Dict[str, Any]:

        page_size = min(max(page_size, 1), 50000)
        page = max(page, 1)
        offset = (page - 1) * page_size

        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    """
                    SELECT COUNT(*) AS total
                    FROM tn_tarjetavirtual_configuracion_branding
                    WHERE tipo_id = %s OR id = %s
                    """,
                    (branding_id, branding_id)
                )
                total_row = await cursor.fetchone()
                total = total_row["total"] if total_row else 0
                total_pages = math.ceil(total / page_size) if total > 0 else 0

                await cursor.execute(
                    """
                    SELECT
                        id,
                        tipo_id,
                        version,
                        publicado,
                        logo,
                        patron,
                        logo_impresion,
                        patron_impresion,
                        color_fondo,
                        color_letra,
                        color_letra_impresion,
                        nombre_director,
                        firma_director,
                        observacion,
                        DATE_FORMAT(created_at, '%%Y-%%m-%%d %%H:%%i') AS created_at_formatted
                    FROM tn_tarjetavirtual_configuracion_branding
                    WHERE tipo_id = %s OR id = %s
                    ORDER BY version DESC
                    LIMIT %s OFFSET %s
                    """,
                    (branding_id, branding_id, page_size, offset)
                )
                rows = await cursor.fetchall()

                return {
                    "data": rows,
                    "total": total,
                    "page": page,
                    "page_size": page_size,
                    "total_pages": total_pages
                }
        finally:
            conn.close()

    # =========================================================================
    # FIRMA Y DIRECCIÓN INSTITUCIONAL (GLOBAL PARA TODA LA ENTIDAD)
    # =========================================================================
    async def get_institucional_published(self, client_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    """
                    SELECT
                        id,
                        nombre_director,
                        cargo_director,
                        firma_director,
                        codigo_certificado_firma,
                        version,
                        publicado,
                        observacion,
                        usuario_creacion_id,
                        DATE_FORMAT(created_at, '%%Y-%%m-%%d %%H:%%i') AS created_at_formatted
                    FROM tn_tarjetavirtual_configuracion_institucional
                    WHERE publicado = 1
                    ORDER BY version DESC
                    LIMIT 1
                    """
                )
                row = await cursor.fetchone()
                if not row:
                    await cursor.execute(
                        """
                        SELECT
                            id,
                            nombre_director,
                            cargo_director,
                            firma_director,
                            codigo_certificado_firma,
                            version,
                            publicado,
                            observacion,
                            usuario_creacion_id,
                            DATE_FORMAT(created_at, '%%Y-%%m-%%d %%H:%%i') AS created_at_formatted
                        FROM tn_tarjetavirtual_configuracion_institucional
                        ORDER BY version DESC
                        LIMIT 1
                        """
                    )
                    row = await cursor.fetchone()
                return row
        finally:
            conn.close()

    async def get_institucional_by_version(self, version: int, client_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    """
                    SELECT
                        id,
                        nombre_director,
                        cargo_director,
                        firma_director,
                        codigo_certificado_firma,
                        version,
                        publicado,
                        observacion,
                        usuario_creacion_id,
                        DATE_FORMAT(created_at, '%%Y-%%m-%%d %%H:%%i') AS created_at_formatted
                    FROM tn_tarjetavirtual_configuracion_institucional
                    WHERE version = %s
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (int(version),)
                )
                return await cursor.fetchone()
        finally:
            conn.close()

    async def _get_active_version_firma(self, cursor) -> int:
        try:
            await cursor.execute(
                """
                SELECT version
                FROM tn_tarjetavirtual_configuracion_institucional
                WHERE publicado = 1
                ORDER BY version DESC
                LIMIT 1
                """
            )
            row = await cursor.fetchone()
            if row:
                val = row.get("version") if isinstance(row, dict) else row[0]
                if val:
                    return int(val)
            await cursor.execute(
                """
                SELECT version
                FROM tn_tarjetavirtual_configuracion_institucional
                ORDER BY version DESC
                LIMIT 1
                """
            )
            row = await cursor.fetchone()
            if row:
                val = row.get("version") if isinstance(row, dict) else row[0]
                if val:
                    return int(val)
        except Exception as e:
            print(f"[TarjetasRepository] Advertencia consultando version_firma activa: {e}")
        return 1

    async def create_institucional_version(self, data: Dict[str, Any], client_id: Optional[int] = None) -> int:
        cid = client_id or data.get("client_id") or DEFAULT_CLIENT_ID
        conn = await get_client_connection(cid)
        cursor = None
        try:
            cursor = await conn.cursor()
            await cursor.execute("START TRANSACTION")

            await cursor.execute("SELECT COALESCE(MAX(version), 0) FROM tn_tarjetavirtual_configuracion_institucional")
            max_row = await cursor.fetchone()
            next_version = (max_row[0] if max_row else 0) + 1

            is_published = 0
            if data.get("publicar_inmediato"):
                is_published = 1
                await cursor.execute("UPDATE tn_tarjetavirtual_configuracion_institucional SET publicado = 0")

            raw_cert_code = (data.get("codigo_certificado_firma") or "").strip()
            encrypted_cert_code: Optional[str] = None

            if raw_cert_code:
                encrypted_cert_code = encrypt_secret(raw_cert_code)
            else:
                version_base = data.get("version_base")
                if version_base is not None:
                    await cursor.execute(
                        """
                        SELECT codigo_certificado_firma
                        FROM tn_tarjetavirtual_configuracion_institucional
                        WHERE version = %s AND codigo_certificado_firma IS NOT NULL AND codigo_certificado_firma != ''
                        ORDER BY id DESC
                        LIMIT 1
                        """,
                        (int(version_base),)
                    )
                    base_row = await cursor.fetchone()
                    if base_row and base_row[0]:
                        encrypted_cert_code = base_row[0]

                if not encrypted_cert_code:
                    await cursor.execute(
                        """
                        SELECT codigo_certificado_firma
                        FROM tn_tarjetavirtual_configuracion_institucional
                        WHERE codigo_certificado_firma IS NOT NULL AND codigo_certificado_firma != ''
                        ORDER BY publicado DESC, version DESC
                        LIMIT 1
                        """
                    )
                    prev_row = await cursor.fetchone()
                    if prev_row and prev_row[0]:
                        encrypted_cert_code = prev_row[0]

            if not encrypted_cert_code:
                raise ValueError("El código del certificado de firma es obligatorio para registrar la configuración institucional.")

            await cursor.execute(
                """
                INSERT INTO tn_tarjetavirtual_configuracion_institucional (
                    nombre_director, cargo_director, firma_director, codigo_certificado_firma,
                    version, publicado, observacion, usuario_creacion_id
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    data.get("nombre_director"),
                    data.get("cargo_director", "DIRECTOR GENERAL"),
                    data.get("firma_director"),
                    encrypted_cert_code,
                    next_version,
                    is_published,
                    data.get("observacion"),
                    data.get("usuario_creacion_id", 141)
                )
            )
            new_id = cursor.lastrowid
            await cursor.execute("COMMIT")
            return new_id
        except Exception as e:
            if cursor:
                await cursor.execute("ROLLBACK")
            print(f"Error en create_institucional_version: {e}")
            raise e
        finally:
            if cursor:
                await cursor.close()
            if conn:
                conn.close()

    async def list_institucional_history(
        self,
        client_id: Optional[int] = None,
        page: int = 1,
        page_size: int = 10,
    ) -> Dict[str, Any]:
        page_size = min(max(page_size, 1), 50000)
        page = max(page, 1)
        offset = (page - 1) * page_size

        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute("SELECT COUNT(*) AS total FROM tn_tarjetavirtual_configuracion_institucional")
                total_row = await cursor.fetchone()
                total = total_row["total"] if total_row else 0
                total_pages = math.ceil(total / page_size) if total > 0 else 0

                await cursor.execute(
                    """
                    SELECT
                        id,
                        nombre_director,
                        cargo_director,
                        firma_director,
                        codigo_certificado_firma,
                        version,
                        publicado,
                        observacion,
                        DATE_FORMAT(created_at, '%%Y-%%m-%%d %%H:%%i') AS created_at_formatted
                    FROM tn_tarjetavirtual_configuracion_institucional
                    ORDER BY version DESC
                    LIMIT %s OFFSET %s
                    """,
                    (page_size, offset)
                )
                rows = await cursor.fetchall()

                return {
                    "data": rows,
                    "total": total,
                    "page": page,
                    "page_size": page_size,
                    "total_pages": total_pages
                }
        finally:
            conn.close()

    async def publish_institucional_version(self, version_id: int, client_id: Optional[int] = None, observacion: Optional[str] = None) -> None:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    """
                    SELECT id, version, publicado
                    FROM tn_tarjetavirtual_configuracion_institucional
                    WHERE version = %s OR id = %s
                    ORDER BY (version = %s) DESC, id DESC
                    LIMIT 1
                    """,
                    (version_id, version_id, version_id)
                )
                target = await cursor.fetchone()
                if not target:
                    raise ValueError(f"La versión institucional {version_id} no existe.")

                target_version = int(target["version"])

                await cursor.execute(
                    "SELECT COALESCE(MAX(version), 0) AS max_version FROM tn_tarjetavirtual_configuracion_institucional"
                )
                max_row = await cursor.fetchone() or {}
                max_version = int(max_row.get("max_version") or 0)

                if target_version != max_version:
                    raise ValueError(
                        f"Solo se permite publicar la última versión guardada (v{max_version}). No es posible publicar versiones anteriores."
                    )

                if bool(target.get("publicado")):
                    raise ValueError(f"La versión v{target_version} ya se encuentra publicada.")

                await cursor.execute("UPDATE tn_tarjetavirtual_configuracion_institucional SET publicado = 0")
                await cursor.execute(
                    """
                    UPDATE tn_tarjetavirtual_configuracion_institucional
                    SET publicado = 1, observacion = %s, updated_at = NOW()
                    WHERE version = %s
                    """,
                    (observacion, target_version)
                )
        finally:
            conn.close()

    async def exists_society(
        self,
        nit: str,
        client_id: Optional[int] = None,
        no_expd: Optional[int] = None,
    ) -> bool:
        if not nit and not no_expd:
            return False

        raw_nit, nit_raiz, nit_full_digits = extraer_partes_nit(nit)
        expd_int = int(no_expd) if (no_expd and str(no_expd).isdigit() and int(no_expd) > 0) else 0

        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    """
                    SELECT 1
                    FROM tn_tarjetavirtual_sociedades
                    WHERE (
                        nit = %s
                        OR (%s != '' AND REPLACE(REPLACE(REPLACE(nit, '-', ''), '.', ''), ' ', '') = %s)
                        OR (%s != '' AND REPLACE(REPLACE(SUBSTRING_INDEX(nit, '-', 1), '.', ''), ' ', '') = %s)
                        OR (%s != '' AND LEFT(REPLACE(REPLACE(REPLACE(nit, '-', ''), '.', ''), ' ', ''), 9) = %s)
                        OR (%s > 0 AND no_expd = %s)
                    )
                    LIMIT 1
                    """,
                    (
                        raw_nit,
                        nit_full_digits, nit_full_digits,
                        nit_raiz, nit_raiz,
                        nit_raiz, nit_raiz,
                        expd_int, expd_int
                    ),
                )
                result = await cursor.fetchone()
                return result is not None
        finally:
            conn.close()

    async def filter_unregistered_accountants(
        self,
        documentos: List[str],
        client_id: Optional[int] = None
    ) -> List[str]:
        """
        Filtra y devuelve únicamente los documentos de contadores que NO existen en la base de datos.
        """
        if not documentos:
            return []
        clean_docs = [str(d).strip() for d in documentos if str(d).strip()]
        if not clean_docs:
            return []
        
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                format_strings = ','.join(['%s'] * len(clean_docs))
                await cursor.execute(
                    f"SELECT no_documento FROM tn_tarjetavirtual_contadores WHERE no_documento IN ({format_strings})",
                    tuple(clean_docs)
                )
                rows = await cursor.fetchall()
                existentes = {str(r["no_documento"]).strip() for r in rows if r.get("no_documento")}
                return [d for d in clean_docs if d not in existentes]
        finally:
            conn.close()

    async def filter_unregistered_societies(
        self,
        disponibles: List[Dict[str, Any]],
        client_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """
        Filtra y devuelve únicamente las sociedades de JCC que NO cuentan con tarjeta previa en el sistema,
        evaluando coincidencia por raíz de NIT, formato completo o número de expediente.
        """
        if not disponibles:
            return []
        
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute("SELECT nit, no_expd FROM tn_tarjetavirtual_sociedades")
                rows = await cursor.fetchall()
                
                existing_nits_raw = set()
                existing_roots = set()
                existing_full_digits = set()
                existing_expds = set()

                for r in rows:
                    n_val = r.get("nit")
                    if n_val:
                        raw_n, raiz_n, full_n = extraer_partes_nit(n_val)
                        if raw_n: existing_nits_raw.add(raw_n)
                        if raiz_n: existing_roots.add(raiz_n)
                        if full_n: existing_full_digits.add(full_n)
                    e_val = r.get("no_expd")
                    if e_val and int(e_val) > 0:
                        existing_expds.add(int(e_val))

                no_registrados = []
                for item in disponibles:
                    n_item = item.get("nit") or item.get("NIT")
                    e_item = item.get("no_expd") or item.get("NO_EXPD")
                    
                    e_int = int(e_item) if (e_item and str(e_item).isdigit() and int(e_item) > 0) else None
                    if e_int and e_int in existing_expds:
                        continue

                    if n_item:
                        raw_i, raiz_i, full_i = extraer_partes_nit(n_item)
                        if raw_i in existing_nits_raw or (raiz_i and raiz_i in existing_roots) or (full_i and full_i in existing_full_digits):
                            continue

                    no_registrados.append(item)

                return no_registrados
        finally:
            conn.close()


    async def exists_accountant(
            self,
            no_documento: str,
            client_id: Optional[int] = None,
        ) -> bool:
            conn = await get_client_connection(client_id)
            try:
                async with conn.cursor(aiomysql.DictCursor) as cursor:
                    await cursor.execute(
                        """
                        SELECT 1
                        FROM tn_tarjetavirtual_contadores
                        WHERE no_documento = %s
                        LIMIT 1
                        """,
                        (no_documento,),
                    )
                    result = await cursor.fetchone()
                    return result is not None
            finally:
                conn.close()

    async def get_contador_by_documento(
        self,
        no_documento: str,
        client_id: Optional[int] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Obtiene un contador por su número de documento con todos sus campos y foto.
        """
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    f"{self._SQL_SELECT_CONTADOR} WHERE ttc.no_documento = %s ORDER BY ttc.id DESC LIMIT 1",
                    (str(no_documento).strip(),)
                )
                row = await cursor.fetchone()
                if row:
                    row["tipo_tarjeta"] = "contadores"
                return row
        finally:
            conn.close()

    async def update_foto_contador(
        self,
        no_documento: str,
        foto: str,
        client_id: Optional[int] = None
    ) -> bool:
        """
        Actualiza asíncronamente la fotografía en Base64 de un contador ya emitido.
        """
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor() as cursor:
                await cursor.execute(
                    """
                    UPDATE tn_tarjetavirtual_contadores
                    SET foto = %s
                    WHERE no_documento = %s
                    """,
                    (foto, str(no_documento).strip())
                )
                await conn.commit()
                return cursor.rowcount > 0
        finally:
            conn.close()

    async def create_contadores(self, data: Dict[str, Any], client_id: Optional[int] = None) -> int:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor() as cursor:
                version_firma = int(data.get("version_firma") or await self._get_active_version_firma(cursor))
                query = """
                    INSERT INTO tn_tarjetavirtual_contadores (
                        no_tarjeta,
                        nombres,
                        primer_apellido,
                        segundo_apellido,
                        no_expd,
                        tipo_documento,
                        no_documento,
                        universidad,
                        estado_contador,
                        resolucion,
                        fecha_estado,
                        fecha_radicacion,
                        fecha_resolucion,
                        acta_jcc,
                        fecha_grado,
                        seccional,
                        correo,
                        fecha_emision,
                        tipo_asociado,
                        estado,
                        foto,
                        hash_sha256,
                        token_verificacion,
                        version_firma
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s, NOW(), %s, %s,
                        %s, %s, %s, %s
                    )
                """
                
                # 1. Token de verificación público (exclusivo para QR del PDF / vista /verificar)
                token_verif = secrets.token_hex(32)

                # 2. Hash de activación privado con CSPRNG y sal del servidor (para correo y app móvil)
                entropia_privada = secrets.token_hex(32)
                raw_activacion = f"{data.get('no_tarjeta')}|{data.get('no_documento')}|{data.get('no_expd')}|{CARD_SECURITY_SALT}|{entropia_privada}"
                hash_calc = hashlib.sha256(raw_activacion.encode('utf-8')).hexdigest()

                values = (
                    data.get("no_tarjeta"),
                    data.get("nombres"),
                    data.get("primer_apellido"),
                    data.get("segundo_apellido"),
                    data.get("no_expd"),
                    data.get("tipo_documento"),
                    data.get("no_documento"),
                    data.get("universidad"),
                    data.get("estado_contador", "ACTIVO"),
                    data.get("resolucion"),
                    data.get("fecha_estado"),
                    data.get("fecha_radicacion"),
                    data.get("fecha_resolucion"),
                    data.get("acta_jcc"),
                    data.get("fecha_grado"),
                    data.get("seccional"),
                    data.get("correo"),
                    data.get("tipo_asociado") or data.get("tipo_asociado_id") or "Contador Público",
                    data.get("estado") or data.get("estado_tarjeta") or "Emitida",
                    data.get("foto"),
                    hash_calc,
                    token_verif,
                    version_firma
                )
                
                await cursor.execute(query, values)
                new_id = cursor.lastrowid
                
                try:
                    hist_query = """
                        INSERT INTO tn_tarjetavirtual_estados_historial (tarjeta_id, tipo_tarjeta, estado, descripcion, realizado_por)
                        VALUES (%s, %s, %s, %s, %s)
                    """
                    await cursor.execute(hist_query, (new_id, "contadores", "Emitida", "Credencial generada correctamente.", "Sistema JCC"))
                except Exception as e_hist:
                    print(f"[TarjetasRepository] Warning: No se pudo crear historial inicial: {e_hist}")

                await conn.commit()

                # Despacho automático de correo de activación si el estado es 'Emitida'
                estado_creado = data.get("estado") or data.get("estado_tarjeta") or "Emitida"
                if str(estado_creado).strip().lower() == "emitida":
                    correo_tit = data.get("correo")
                    nombre_tit = f"{data.get('nombres') or ''} {data.get('primer_apellido') or ''}".strip() or "Contador Público"
                    try:
                        import asyncio
                        from app.services.notificacion_activacion_service import despachar_correo_activacion
                        await asyncio.wait_for(
                            despachar_correo_activacion(
                                correo=correo_tit,
                                nombre=nombre_tit,
                                hash_sha256=hash_calc,
                                tipo_asociado=data.get("tipo_asociado")
                            ),
                            timeout=15.0
                        )
                    except Exception as e_mail:
                        print(f"[TarjetasRepository] Warning: No se pudo despachar correo de activación para contador {new_id}: {e_mail}")

                return new_id
                
        except Exception as e:
            print(f"[TarjetasRepository] Error al crear contador: {e}")
            raise
        finally:
            conn.close()

    async def create_sociedades(self, data: Dict[str, Any], client_id: Optional[int] = None) -> int:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor() as cursor:
                version_firma = int(data.get("version_firma") or await self._get_active_version_firma(cursor))
                query = """
                    INSERT INTO tn_tarjetavirtual_sociedades (
                        no_expd,
                        razon_social,
                        nit,
                        tipo_sociedad,
                        inscripcion,
                        correo,
                        fecha_radicacion,
                        estado_sociedad,
                        resolucion,
                        fecha_resolucion,
                        acta_jcc,
                        estado_solicitud,
                        tipo_solicitud,
                        fecha_emision,
                        tipo_asociado,
                        estado,
                        foto,
                        representante_legal,
                        hash_sha256,
                        token_verificacion,
                        version_firma
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, NOW(), %s, %s, %s, %s, %s, %s, %s
                    )
                """
                
                # 1. Token de verificación público (exclusivo para QR del PDF / vista /verificar)
                token_verif = secrets.token_hex(32)

                # 2. Hash de activación privado con CSPRNG y sal del servidor (para correo y app móvil)
                entropia_privada = secrets.token_hex(32)
                raw_activacion = f"{data.get('nit')}|{data.get('no_expd')}|{CARD_SECURITY_SALT}|{entropia_privada}"
                hash_calc = hashlib.sha256(raw_activacion.encode('utf-8')).hexdigest()

                values = (
                    data.get("no_expd") or 0,
                    data.get("razon_social") or "Sin Razón Social",
                    data.get("nit") or "",
                    data.get("tipo_sociedad") or "SOCIEDAD DE CONTADORES",
                    data.get("inscripcion"),
                    data.get("correo"),
                    data.get("fecha_radicacion"),
                    data.get("estado_sociedad") or "ACTIVO",
                    data.get("resolucion"),
                    data.get("fecha_resolucion"),
                    str(data.get("acta_jcc")) if data.get("acta_jcc") is not None else None,
                    data.get("estado_solicitud"),
                    data.get("tipo_solicitud"),
                    data.get("tipo_asociado") or data.get("tipo_asociado_id") or "Sociedad de Contadores Públicos",
                    data.get("estado") or data.get("estado_tarjeta") or "Emitida",
                    data.get("foto"),
                    data.get("representante_legal") or data.get("representante"),
                    hash_calc,
                    token_verif,
                    version_firma
                )
                
                await cursor.execute(query, values)
                new_id = cursor.lastrowid
                
                try:
                    hist_query = """
                        INSERT INTO tn_tarjetavirtual_estados_historial (tarjeta_id, tipo_tarjeta, estado, descripcion, realizado_por)
                        VALUES (%s, %s, %s, %s, %s)
                    """
                    await cursor.execute(hist_query, (new_id, "sociedades", "Emitida", "Credencial generada correctamente.", "Sistema JCC"))
                except Exception as e_hist:
                    print(f"[TarjetasRepository] Warning: No se pudo crear historial inicial: {e_hist}")

                await conn.commit()

                # Despacho automático de correo de activación si el estado es 'Emitida'
                estado_creado = data.get("estado") or data.get("estado_tarjeta") or "Emitida"
                if str(estado_creado).strip().lower() == "emitida":
                    correo_tit = data.get("correo")
                    nombre_tit = str(data.get("razon_social") or "Sociedad de Contadores").strip()
                    try:
                        import asyncio
                        from app.services.notificacion_activacion_service import despachar_correo_activacion
                        await asyncio.wait_for(
                            despachar_correo_activacion(
                                correo=correo_tit,
                                nombre=nombre_tit,
                                hash_sha256=hash_calc,
                                tipo_asociado=data.get("tipo_asociado")
                            ),
                            timeout=15.0
                        )
                    except Exception as e_mail:
                        print(f"[TarjetasRepository] Warning: No se pudo despachar correo de activación para sociedad {new_id}: {e_mail}")

                return new_id
                
        except Exception as e:
            print(f"[TarjetasRepository] Error al crear sociedad: {e}")
            raise
        finally:
            conn.close()

    async def actualizar_datos_personales_tarjeta(
        self,
        tarjeta_id: int,
        tipo_tarjeta: str,
        data_jcc: Dict[str, Any],
        usuario: str,
        ip: Optional[str] = None,
        client_id: Optional[int] = None,
        origen: str = "MANUAL"
    ) -> Dict[str, Any]:
        """
        HU Actualización automática de datos y aviso público:
        - Compara atómicamente (SELECT ... FOR UPDATE) los valores actuales vs. los retornados por MYJCC.
        - Actualiza todos los campos no vacíos que hayan cambiado sin sobrescribir con nulos ni vacíos.
        - Evalúa si cambió al menos uno de los 7 campos públicos de la tarjeta (hubo_cambio_publico).
        - Reglas de historial en tn_tarjetavirtual_actualizaciones_historial:
          * MANUAL: siempre registra la ejecución (conforme al comportamiento vigente), incluso sin cambios.
          * AUTOMATICO: solo registra cuando se confirman cambios reales guardados en BD.
        """
        tipo_norm = "sociedades" if (tipo_tarjeta and "sociedad" in str(tipo_tarjeta).lower()) else "contadores"
        tabla = "tn_tarjetavirtual_sociedades" if tipo_norm == "sociedades" else "tn_tarjetavirtual_contadores"
        origen_norm = "AUTOMATICO" if str(origen or "").strip().upper() in ("AUTOMATICO", "CRON", "PROGRAMADO") else "MANUAL"

        def clean_val(val: Any) -> Optional[str]:
            if val is None:
                return None
            s = str(val).strip()
            return s if s != "" else None

        DATE_COLS = {"fecha_resolucion", "fecha_grado"}
        DATETIME_COLS = {"fecha_estado", "fecha_radicacion"}
        INT_COLS = {"no_expd", "no_documento"}

        def norm_for_compare(col: str, val: Any) -> str:
            if val is None:
                return ""
            if hasattr(val, "strftime"):
                if col in DATE_COLS:
                    return val.strftime("%Y-%m-%d")
                return val.strftime("%Y-%m-%d %H:%M:%S")
            s = " ".join(str(val).strip().split())
            if not s:
                return ""
            if col in DATE_COLS:
                return s[:10]
            if col in DATETIME_COLS:
                if len(s) == 10:
                    return s
                return s[:19].replace("T", " ")
            if col in INT_COLS:
                digits = "".join(c for c in s if c.isdigit())
                if digits:
                    return str(int(digits))
                return s
            return s

        def values_differ(col: str, current_val: Any, incoming_val: str) -> bool:
            cur_n = norm_for_compare(col, current_val)
            inc_n = norm_for_compare(col, incoming_val)
            if not inc_n:
                return False
            if col in DATETIME_COLS and len(inc_n) == 10 and len(cur_n) >= 10:
                return cur_n[:10] != inc_n
            return cur_n != inc_n

        if tipo_norm == "contadores":
            # 7 campos visibles de la tarjeta pública (Contadores):
            # 1. Tarjeta profesional (no_tarjeta)
            # 2. Fecha resolución de inscripción (fecha_resolucion)
            # 3. Resolución de inscripción (resolucion)
            # 4. Nombre completo (nombres, primer_apellido, segundo_apellido)
            # 5. Cédula de ciudadanía (no_documento)
            # 6. Institución de educación superior - IES (universidad)
            # 7. Número de expediente (no_expd)
            campos_publicos = {
                "no_tarjeta",
                "fecha_resolucion",
                "resolucion",
                "nombres",
                "primer_apellido",
                "segundo_apellido",
                "tipo_documento",
                "no_documento",
                "universidad",
                "no_expd",
            }
            campos_mapeo = [
                "no_tarjeta",
                "no_expd",
                "no_documento",
                "nombres",
                "primer_apellido",
                "segundo_apellido",
                "tipo_documento",
                "universidad",
                "estado_contador",
                "resolucion",
                "fecha_estado",
                "fecha_radicacion",
                "fecha_resolucion",
                "acta_jcc",
                "fecha_grado",
                "seccional",
                "correo",
            ]
        else:
            # 7 campos visibles de la tarjeta pública (Sociedades):
            # 1. Número de registro (inscripcion)
            # 2. Fecha resolución de inscripción (fecha_resolucion)
            # 3. Número de expediente (no_expd)
            # 4. Razón social (razon_social)
            # 5. NIT (nit)
            # 6. Tipo de registro (tipo_sociedad)
            # 7. Resolución de inscripción (resolucion)
            campos_publicos = {
                "inscripcion",
                "fecha_resolucion",
                "no_expd",
                "razon_social",
                "nit",
                "tipo_sociedad",
                "resolucion",
            }
            campos_mapeo = [
                "inscripcion",
                "no_expd",
                "nit",
                "razon_social",
                "tipo_sociedad",
                "correo",
                "fecha_radicacion",
                "estado_sociedad",
                "resolucion",
                "fecha_resolucion",
                "acta_jcc",
                "estado_solicitud",
                "tipo_solicitud",
                "representante_legal",
            ]

        ahora_dt = datetime.now(COLOMBIA_TZ)
        fecha_sql = ahora_dt.strftime("%Y-%m-%d %H:%M:%S")
        fecha_ui = ahora_dt.strftime("%Y-%m-%d %H:%M")
        usuario_limpio = (str(usuario).strip() if usuario else ("Sistema Programado" if origen_norm == "AUTOMATICO" else "admin")) or "admin"
        ip_limpia = (str(ip).strip() if ip else "127.0.0.1") or "127.0.0.1"

        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute("START TRANSACTION")
                try:
                    await cursor.execute(
                        f"SELECT * FROM {tabla} WHERE id = %s FOR UPDATE",
                        (tarjeta_id,)
                    )
                    actual = await cursor.fetchone()
                    if not actual:
                        await cursor.execute("ROLLBACK")
                        return {
                            "tarjeta": None,
                            "auditoria": None,
                            "hubo_cambio": False,
                            "hubo_cambio_publico": False,
                            "campos_modificados": []
                        }

                    set_clauses: List[str] = []
                    params: List[Any] = []
                    campos_modificados: List[str] = []

                    for col in campos_mapeo:
                        if col == "no_documento":
                            raw_val = data_jcc.get("raw_no_documento")
                            val = clean_val(raw_val)
                        elif col == "nit":
                            raw_val = data_jcc.get("raw_nit")
                            val = clean_val(raw_val)
                        else:
                            val = clean_val(data_jcc.get(col))

                        if val is None:
                            continue

                        if col in INT_COLS:
                            digits = "".join(c for c in val if c.isdigit())
                            if not digits:
                                continue
                            val_to_save: Any = int(digits)
                        else:
                            val_to_save = val

                        if values_differ(col, actual.get(col), str(val_to_save)):
                            set_clauses.append(f"{col} = %s")
                            params.append(val_to_save)
                            campos_modificados.append(col)

                    foto_val = clean_val(data_jcc.get("foto") or data_jcc.get("pdf"))
                    if foto_val is not None and len(foto_val) > 50:
                        actual_foto = clean_val(actual.get("foto")) or ""
                        if foto_val != actual_foto:
                            set_clauses.append("foto = %s")
                            params.append(foto_val)
                            campos_modificados.append("foto")

                    # Regla de negocio: si el estado del registro (contador/sociedad) es CANCELADO o FALLECIDO,
                    # el estado de la tarjeta debe pasar automáticamente a 'Cancelada'.
                    col_estado_reg = "estado_sociedad" if tipo_norm == "sociedades" else "estado_contador"
                    estado_reg_efectivo = (
                        clean_val(data_jcc.get(col_estado_reg))
                        or clean_val(actual.get(col_estado_reg))
                        or ""
                    ).upper()
                    es_registro_cancelado_o_fallecido = (
                        "CANCELAD" in estado_reg_efectivo or "FALLEC" in estado_reg_efectivo
                    )
                    estado_tarjeta_actual = (clean_val(actual.get("estado")) or "").strip()
                    se_cancelo_tarjeta = False
                    if es_registro_cancelado_o_fallecido and estado_tarjeta_actual.lower() != "cancelada":
                        set_clauses.append("estado = %s")
                        params.append("Cancelada")
                        campos_modificados.append("estado")
                        se_cancelo_tarjeta = True

                    hubo_cambio = len(campos_modificados) > 0
                    hubo_cambio_publico = any(c in campos_publicos for c in campos_modificados)

                    if set_clauses:
                        version_firma = int(await self._get_active_version_firma(cursor))
                        set_clauses.append("version_firma = %s")
                        params.append(version_firma)
                        update_sql = f"UPDATE {tabla} SET {', '.join(set_clauses)} WHERE id = %s"
                        await cursor.execute(update_sql, tuple(params + [tarjeta_id]))

                    if se_cancelo_tarjeta:
                        novedad_label = "FALLECIDO" if "FALLEC" in estado_reg_efectivo else "CANCELADO"
                        desc_cancel = f"Cancelada por cambio de estado de registro en MYJCC a {novedad_label}"
                        await cursor.execute(
                            """
                            INSERT INTO tn_tarjetavirtual_estados_historial
                                (tarjeta_id, tipo_tarjeta, estado, descripcion, fecha, realizado_por)
                            VALUES (%s, %s, %s, %s, %s, %s)
                            """,
                            (tarjeta_id, tipo_norm, "Cancelada", desc_cancel, fecha_sql, usuario_limpio),
                        )

                    hist_id = None
                    auditoria_resp = None
                    debe_registrar_historial = (origen_norm == "MANUAL") or hubo_cambio

                    if debe_registrar_historial:
                        campos_json = json.dumps(campos_modificados, ensure_ascii=False) if campos_modificados else None
                        await cursor.execute(
                            """
                            INSERT INTO tn_tarjetavirtual_actualizaciones_historial
                                (tarjeta_id, tipo_tarjeta, origen, hubo_cambio_publico, campos_modificados, usuario, ip, fecha)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                tarjeta_id,
                                tipo_norm,
                                origen_norm,
                                1 if hubo_cambio_publico else 0,
                                campos_json,
                                usuario_limpio,
                                ip_limpia,
                                fecha_sql
                            )
                        )
                        hist_id = cursor.lastrowid
                        auditoria_resp = {
                            "id": hist_id,
                            "tarjeta_id": tarjeta_id,
                            "tipo_tarjeta": tipo_norm,
                            "origen": origen_norm,
                            "hubo_cambio_publico": hubo_cambio_publico,
                            "campos_modificados": campos_modificados,
                            "usuario": usuario_limpio,
                            "ip": ip_limpia,
                            "fecha": fecha_ui
                        }

                    await cursor.execute("COMMIT")
                except Exception:
                    await cursor.execute("ROLLBACK")
                    raise

                tarjeta_actualizada = await self._query_single_tarjeta(cursor, "id", tarjeta_id, tipo_norm)
                return {
                    "tarjeta": tarjeta_actualizada,
                    "auditoria": auditoria_resp,
                    "hubo_cambio": hubo_cambio,
                    "hubo_cambio_publico": hubo_cambio_publico,
                    "campos_modificados": campos_modificados
                }
        finally:
            conn.close()

    def _preparar_actualizacion_campos_jcc(
        self,
        tipo_norm: str,
        actual: Dict[str, Any],
        data_jcc: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Compara los campos actuales de BD contra los recibidos de MyJCC sin sobrescribir
        con nulos ni vacíos, y evalúa si cambió al menos uno de los 7 campos visibles
        de la tarjeta pública (HU Actualización automática de datos y aviso público).
        """
        def clean_val(val: Any) -> Optional[str]:
            if val is None:
                return None
            s = str(val).strip()
            return s if s != "" else None

        DATE_COLS = {"fecha_resolucion", "fecha_grado"}
        DATETIME_COLS = {"fecha_estado", "fecha_radicacion"}
        INT_COLS = {"no_expd", "no_documento"}

        def norm_for_compare(col: str, val: Any) -> str:
            if val is None:
                return ""
            if hasattr(val, "strftime"):
                if col in DATE_COLS:
                    return val.strftime("%Y-%m-%d")
                return val.strftime("%Y-%m-%d %H:%M:%S")
            s = " ".join(str(val).strip().split())
            if not s:
                return ""
            if col in DATE_COLS:
                return s[:10]
            if col in DATETIME_COLS:
                if len(s) == 10:
                    return s
                return s[:19].replace("T", " ")
            if col in INT_COLS:
                digits = "".join(c for c in s if c.isdigit())
                if digits:
                    return str(int(digits))
                return s
            return s

        def values_differ(col: str, current_val: Any, incoming_val: str) -> bool:
            cur_n = norm_for_compare(col, current_val)
            inc_n = norm_for_compare(col, incoming_val)
            if not inc_n:
                return False
            if col in DATETIME_COLS and len(inc_n) == 10 and len(cur_n) >= 10:
                return cur_n[:10] != inc_n
            return cur_n != inc_n

        if tipo_norm == "contadores":
            campos_publicos = {
                "no_tarjeta",
                "fecha_resolucion",
                "resolucion",
                "nombres",
                "primer_apellido",
                "segundo_apellido",
                "tipo_documento",
                "no_documento",
                "universidad",
                "no_expd",
            }
            campos_mapeo = [
                "no_tarjeta",
                "no_expd",
                "no_documento",
                "nombres",
                "primer_apellido",
                "segundo_apellido",
                "tipo_documento",
                "universidad",
                "estado_contador",
                "resolucion",
                "fecha_estado",
                "fecha_radicacion",
                "fecha_resolucion",
                "acta_jcc",
                "fecha_grado",
                "seccional",
                "correo",
            ]
        else:
            campos_publicos = {
                "inscripcion",
                "fecha_resolucion",
                "no_expd",
                "razon_social",
                "nit",
                "tipo_sociedad",
                "resolucion",
            }
            campos_mapeo = [
                "inscripcion",
                "no_expd",
                "nit",
                "razon_social",
                "tipo_sociedad",
                "correo",
                "fecha_radicacion",
                "estado_sociedad",
                "resolucion",
                "fecha_resolucion",
                "acta_jcc",
                "estado_solicitud",
                "tipo_solicitud",
                "representante_legal",
            ]

        set_clauses: List[str] = []
        params: List[Any] = []
        campos_modificados: List[str] = []

        for col in campos_mapeo:
            if col == "no_documento":
                raw_val = data_jcc.get("raw_no_documento") if data_jcc.get("raw_no_documento") is not None else data_jcc.get("no_documento")
                val = clean_val(raw_val)
            elif col == "nit":
                raw_val = data_jcc.get("raw_nit") if data_jcc.get("raw_nit") is not None else data_jcc.get("nit")
                val = clean_val(raw_val)
            else:
                val = clean_val(data_jcc.get(col))

            if val is None:
                continue

            if col in INT_COLS:
                digits = "".join(c for c in val if c.isdigit())
                if not digits:
                    continue
                val_to_save: Any = int(digits)
            else:
                val_to_save = val

            if values_differ(col, actual.get(col), str(val_to_save)):
                set_clauses.append(f"{col} = %s")
                params.append(val_to_save)
                campos_modificados.append(col)

        foto_val = clean_val(data_jcc.get("foto") or data_jcc.get("pdf"))
        if foto_val is not None and len(foto_val) > 50:
            actual_foto = clean_val(actual.get("foto")) or ""
            if foto_val != actual_foto:
                set_clauses.append("foto = %s")
                params.append(foto_val)
                campos_modificados.append("foto")

        return {
            "set_clauses": set_clauses,
            "params": params,
            "campos_modificados": campos_modificados,
            "hubo_cambio": len(campos_modificados) > 0,
            "hubo_cambio_publico": any(c in campos_publicos for c in campos_modificados),
        }

    def _limpiar_doc_busqueda(self, documento_o_nit: str, tipo_norm: str) -> str:
        raw = str(documento_o_nit or "").strip()
        if tipo_norm == "sociedades":
            if "-" in raw:
                raw = raw.split("-")[0].strip()
            clean = "".join(c for c in raw if c.isalnum())
            if len(clean) == 10 and clean.isdigit():
                clean = clean[:9]
            return clean
        return "".join(c for c in raw if c.isalnum())

    @staticmethod
    def _normalizar_tipo_asociado_canon(valor: Any) -> str:
        raw = str(valor or "").strip().lower()
        norm = (
            raw.replace("á", "a")
            .replace("é", "e")
            .replace("í", "i")
            .replace("ó", "o")
            .replace("ú", "u")
            .replace(" ", "")
            .replace("_", "")
            .replace("-", "")
        )
        if norm in ("primeravez", "primera"):
            return "primeraVez"
        if norm == "duplicado":
            return "duplicado"
        if norm == "sustitucion":
            return "sustitucion"
        if norm == "modificacion":
            return "modificacion"
        return str(valor or "").strip()

    @staticmethod
    def _extraer_no_expd_int(no_expd: Any = None, data_jcc: Optional[Dict[str, Any]] = None) -> Optional[int]:
        raw = no_expd
        if (raw is None or str(raw).strip() == "") and isinstance(data_jcc, dict):
            raw = data_jcc.get("no_expd") or data_jcc.get("NO_EXPD") or data_jcc.get("EXPEDIENTE")
        if raw is None:
            return None
        digits = "".join(c for c in str(raw).strip() if c.isdigit())
        if not digits:
            return None
        val = int(digits)
        return val if val > 0 else None

    @staticmethod
    def _label_tipo_asociado(valor: Any) -> str:
        canon = TarjetasRepository._normalizar_tipo_asociado_canon(valor)
        labels = {
            "primeraVez": "Primera vez",
            "duplicado": "Duplicado",
            "sustitucion": "Sustitución",
            "modificacion": "Modificación",
        }
        return labels.get(canon, str(valor or "").strip() or "Primera vez")

    @staticmethod
    def _calcular_referencia_myjcc(tipo_destino: str, data_jcc: Optional[Dict[str, Any]]) -> Optional[str]:
        """
        Genera una huella determinística de la solicitud devuelta por MyJCC para soportar
        múltiples entradas del mismo tipo (ej. Duplicado -> Duplicado) conservando idempotencia
        cuando MyJCC reenvía exactamente la misma solicitud.
        """
        if not isinstance(data_jcc, dict) or not data_jcc:
            return None
        partes = [
            str(tipo_destino or "").strip().lower(),
            str(data_jcc.get("fecha_radicacion") or "").strip(),
            str(data_jcc.get("fecha_estado") or "").strip(),
            str(data_jcc.get("resolucion") or "").strip(),
            str(data_jcc.get("fecha_resolucion") or "").strip(),
            str(data_jcc.get("acta_jcc") or "").strip(),
            str(data_jcc.get("estado_solicitud") or "").strip(),
            str(data_jcc.get("tipo_solicitud") or "").strip(),
            str(data_jcc.get("no_tarjeta") or data_jcc.get("inscripcion") or "").strip(),
            str(data_jcc.get("correo") or "").strip().lower(),
        ]
        raw_sig = "|".join(partes)
        return hashlib.sha256(raw_sig.encode("utf-8")).hexdigest()[:40]

    @classmethod
    def _es_transicion_tipo_permitida(cls, tipo_norm: str, tipo_actual: Any, tipo_destino: Any) -> bool:
        """
        Reglas oficiales de la HU:
        - Contadores:
          * primeraVez  -> duplicado
          * sustitucion -> duplicado
          * duplicado   -> duplicado
        - Sociedades:
          * primeraVez   -> duplicado
          * primeraVez   -> modificacion
          * duplicado    -> duplicado
          * duplicado    -> modificacion
          * modificacion -> duplicado
        """
        actual = cls._normalizar_tipo_asociado_canon(tipo_actual)
        destino = cls._normalizar_tipo_asociado_canon(tipo_destino)
        if tipo_norm == "sociedades":
            if destino == "duplicado":
                return actual in ("primeraVez", "duplicado", "modificacion")
            if destino == "modificacion":
                return actual in ("primeraVez", "duplicado")
            return False
        else:
            if destino == "duplicado":
                return actual in ("primeraVez", "sustitucion", "duplicado")
            return False

    async def filter_by_expediente(
        self,
        items: List[Dict[str, Any]],
        tipo_tarjeta: str = "contadores",
        client_id: Optional[int] = None
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """
        Para la sonda (duplicado, modificacion, sustitucion): valida existencia en BD
        exclusivamente mediante no_expd y separa en (pendientes_nuevos, existentes).
        """
        if not items:
            return [], []

        tipo_norm = "sociedades" if (tipo_tarjeta and "sociedad" in str(tipo_tarjeta).lower()) else "contadores"
        tabla = "tn_tarjetavirtual_sociedades" if tipo_norm == "sociedades" else "tn_tarjetavirtual_contadores"

        expds_consulta: List[int] = []
        for it in items:
            expd_int = self._extraer_no_expd_int(None, it)
            if expd_int:
                expds_consulta.append(expd_int)

        existentes_set = set()
        if expds_consulta:
            unique_expds = list(dict.fromkeys(expds_consulta))
            conn = await get_client_connection(client_id)
            try:
                async with conn.cursor() as cursor:
                    placeholders = ", ".join(["%s"] * len(unique_expds))
                    await cursor.execute(
                        f"SELECT DISTINCT no_expd FROM {tabla} WHERE no_expd IN ({placeholders})",
                        tuple(unique_expds)
                    )
                    rows = await cursor.fetchall()
                    for r in (rows or []):
                        if r and r[0] is not None:
                            existentes_set.add(int(r[0]))
            finally:
                conn.close()

        pendientes: List[Dict[str, Any]] = []
        existentes: List[Dict[str, Any]] = []
        for it in items:
            expd_int = self._extraer_no_expd_int(None, it)
            if expd_int and expd_int in existentes_set:
                existentes.append(it)
            else:
                pendientes.append(it)
        return pendientes, existentes

    async def consultar_estado_elegibilidad_duplicado(
        self,
        documento_o_nit: str,
        tipo_tarjeta: str = "contadores",
        client_id: Optional[int] = None,
        tipo_destino: str = "duplicado",
        no_expd: Optional[Any] = None,
        data_jcc: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        Verifica sin bloquear la fila si el titular existe en BD (por no_expd en
        duplicado/modificacion/sustitucion) y evalúa si cumple las condiciones de la HU
        para transicionar al tipo destino con estado='Activa':
        - Contadores: primeraVez -> duplicado | sustitucion -> duplicado | duplicado -> duplicado
        - Sociedades: primeraVez -> duplicado | primeraVez -> modificacion | duplicado -> duplicado | duplicado -> modificacion | modificacion -> duplicado
        """
        tipo_norm = "sociedades" if (tipo_tarjeta and "sociedad" in str(tipo_tarjeta).lower()) else "contadores"
        tabla = "tn_tarjetavirtual_sociedades" if tipo_norm == "sociedades" else "tn_tarjetavirtual_contadores"
        doc_limpio = self._limpiar_doc_busqueda(documento_o_nit, tipo_norm)
        expd_int = self._extraer_no_expd_int(no_expd)
        destino_canon = self._normalizar_tipo_asociado_canon(tipo_destino or "duplicado")
        destino_label = self._label_tipo_asociado(destino_canon)
        validar_estricto_por_expd = destino_canon in ("duplicado", "modificacion", "sustitucion") and bool(expd_int)

        if not expd_int and not doc_limpio:
            return {
                "encontrada": False,
                "elegible": False,
                "mismo_tipo": False,
                "ya_es_duplicado": False,
                "ya_tiene_tipo_destino": False,
                "tipo_destino": destino_canon,
                "tipo_destino_label": destino_label,
                "motivo": "no_existe"
            }

        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                row = None
                if expd_int:
                    await cursor.execute(
                        f"""
                        SELECT id, no_expd, tipo_asociado, estado, fecha_emision
                        FROM {tabla}
                        WHERE no_expd = %s
                        ORDER BY id DESC
                        LIMIT 1
                        """,
                        (expd_int,)
                    )
                    row = await cursor.fetchone()

                if not row and not validar_estricto_por_expd and doc_limpio:
                    if tipo_norm == "sociedades":
                        await cursor.execute(
                            """
                            SELECT id, no_expd, nit, tipo_asociado, estado, fecha_emision
                            FROM tn_tarjetavirtual_sociedades
                            WHERE nit = %s OR SUBSTRING_INDEX(nit, '-', 1) = %s
                            ORDER BY id DESC
                            LIMIT 1
                            """,
                            (str(documento_o_nit).strip(), doc_limpio)
                        )
                    else:
                        await cursor.execute(
                            """
                            SELECT id, no_expd, no_documento, tipo_asociado, estado, fecha_emision
                            FROM tn_tarjetavirtual_contadores
                            WHERE no_documento = %s
                            ORDER BY id DESC
                            LIMIT 1
                            """,
                            (doc_limpio,)
                        )
                    row = await cursor.fetchone()

                if not row:
                    return {
                        "encontrada": False,
                        "elegible": False,
                        "mismo_tipo": False,
                        "ya_es_duplicado": False,
                        "ya_tiene_tipo_destino": False,
                        "tipo_destino": destino_canon,
                        "tipo_destino_label": destino_label,
                        "motivo": "no_existe"
                    }

                tipo_actual_canon = self._normalizar_tipo_asociado_canon(row.get("tipo_asociado"))
                tipo_actual_label = self._label_tipo_asociado(tipo_actual_canon)
                estado_actual = str(row.get("estado") or "").strip().lower()
                transicion_ok = self._es_transicion_tipo_permitida(tipo_norm, tipo_actual_canon, destino_canon)
                es_mismo_tipo_bloqueado = (tipo_actual_canon == destino_canon) and (not transicion_ok)

                # Para Duplicado -> Duplicado: verificar idempotencia por referencia_myjcc
                ya_aplicado_misma_ref = False
                if tipo_actual_canon == destino_canon and transicion_ok:
                    ref_myjcc = self._calcular_referencia_myjcc(destino_canon, data_jcc)
                    if ref_myjcc:
                        await cursor.execute(
                            """
                            SELECT 1 FROM tn_tarjetavirtual_tipos_historial
                            WHERE tarjeta_id = %s AND tipo_tarjeta = %s AND tipo_asociado = %s AND referencia_myjcc = %s
                            LIMIT 1
                            """,
                            (row["id"], tipo_norm, destino_canon, ref_myjcc)
                        )
                        if await cursor.fetchone():
                            ya_aplicado_misma_ref = True

                elegible = transicion_ok and (not ya_aplicado_misma_ref) and estado_actual == "activa"

                if es_mismo_tipo_bloqueado or ya_aplicado_misma_ref:
                    motivo = "mismo_tipo"
                elif elegible:
                    motivo = "elegible"
                elif transicion_ok and estado_actual != "activa":
                    motivo = "estado_no_activo"
                else:
                    motivo = "transicion_no_permitida"

                return {
                    "encontrada": True,
                    "tarjeta_id": row["id"],
                    "no_expd": row.get("no_expd"),
                    "tipo_actual": tipo_actual_canon,
                    "tipo_actual_label": tipo_actual_label,
                    "tipo_destino": destino_canon,
                    "tipo_destino_label": destino_label,
                    "estado_actual": row.get("estado"),
                    "mismo_tipo": es_mismo_tipo_bloqueado or ya_aplicado_misma_ref,
                    "elegible": elegible,
                    "ya_es_duplicado": ya_aplicado_misma_ref or es_mismo_tipo_bloqueado,
                    "ya_tiene_tipo_destino": ya_aplicado_misma_ref or es_mismo_tipo_bloqueado,
                    "motivo": motivo,
                }
        finally:
            conn.close()

    async def actualizar_primera_vez_a_duplicado(
        self,
        documento_o_nit: str,
        tipo_tarjeta: str,
        data_jcc: Dict[str, Any],
        usuario: str = "Sistema Programado",
        ip: Optional[str] = "127.0.0.1",
        client_id: Optional[int] = None,
        origen: str = "AUTOMATICO",
        fecha_obtencion: Optional[datetime] = None,
        tipo_destino: str = "duplicado",
        no_expd: Optional[Any] = None
    ) -> Dict[str, Any]:
        """
        HU Actualización de tipo en registros existentes desde MyJCC:
        - Contadores: primeraVez -> duplicado | sustitucion -> duplicado
        - Sociedades: primeraVez -> duplicado | duplicado -> modificacion
        En una única transacción atómica (SELECT ... FOR UPDATE):
        1. Busca la tarjeta por número de expediente (no_expd) dentro del tipo de titular
           (con fallback por documento/NIT si no llega expediente).
        2. Valida transición permitida y estado == 'Activa'.
           - Si ya tiene el tipo destino, conserva las fechas existentes (idempotente).
           - Si no está 'Activa' o no cumple la transición, conserva el registro intacto.
        3. Actualiza tipo_asociado al tipo destino y los campos recibidos de MyJCC aplicando las
           reglas de la HU de actualización automática y aviso público permanente.
        4. Registra en tn_tarjetavirtual_tipos_historial (INSERT IGNORE):
           - El tipo anterior con la fecha_emision original (si no existía entrada previa).
           - El nuevo tipo destino con la fecha en que se obtuvo desde MyJCC.
        5. Hace COMMIT solo si todo se guardó correctamente; ante cualquier error hace ROLLBACK
           para evitar confirmar cambiarEstado=true a MyJCC.
        """
        tipo_norm = "sociedades" if (tipo_tarjeta and "sociedad" in str(tipo_tarjeta).lower()) else "contadores"
        tabla = "tn_tarjetavirtual_sociedades" if tipo_norm == "sociedades" else "tn_tarjetavirtual_contadores"
        doc_limpio = self._limpiar_doc_busqueda(documento_o_nit, tipo_norm)
        expd_int = self._extraer_no_expd_int(no_expd, data_jcc)
        destino_canon = self._normalizar_tipo_asociado_canon(tipo_destino or "duplicado")
        origen_norm = "AUTOMATICO" if str(origen or "").strip().upper() in ("AUTOMATICO", "CRON", "PROGRAMADO") else "MANUAL"

        if not expd_int and not doc_limpio:
            return {"encontrada": False, "actualizado": False, "motivo": "documento_invalido"}

        ahora_dt = fecha_obtencion or datetime.now(COLOMBIA_TZ)
        fecha_sql = ahora_dt.strftime("%Y-%m-%d %H:%M:%S")
        usuario_limpio = (str(usuario).strip() if usuario else ("Sistema Programado" if origen_norm == "AUTOMATICO" else "admin")) or "admin"
        ip_limpia = (str(ip).strip() if ip else "127.0.0.1") or "127.0.0.1"

        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute("START TRANSACTION")
                try:
                    validar_estricto_por_expd = destino_canon in ("duplicado", "modificacion", "sustitucion") and bool(expd_int)
                    actual = None
                    if expd_int:
                        await cursor.execute(
                            f"""
                            SELECT * FROM {tabla}
                            WHERE no_expd = %s
                            ORDER BY id DESC
                            LIMIT 1
                            FOR UPDATE
                            """,
                            (expd_int,)
                        )
                        actual = await cursor.fetchone()

                    if not actual and not validar_estricto_por_expd and doc_limpio:
                        if tipo_norm == "sociedades":
                            await cursor.execute(
                                """
                                SELECT * FROM tn_tarjetavirtual_sociedades
                                WHERE nit = %s OR SUBSTRING_INDEX(nit, '-', 1) = %s
                                ORDER BY id DESC
                                LIMIT 1
                                FOR UPDATE
                                """,
                                (str(documento_o_nit).strip(), doc_limpio)
                            )
                        else:
                            await cursor.execute(
                                """
                                SELECT * FROM tn_tarjetavirtual_contadores
                                WHERE no_documento = %s
                                ORDER BY id DESC
                                LIMIT 1
                                FOR UPDATE
                                """,
                                (doc_limpio,)
                            )
                        actual = await cursor.fetchone()

                    if not actual:
                        await cursor.execute("ROLLBACK")
                        return {"encontrada": False, "actualizado": False, "motivo": "no_existe"}

                    tarjeta_id = actual["id"]
                    tipo_actual_canon = self._normalizar_tipo_asociado_canon(actual.get("tipo_asociado"))
                    estado_actual = str(actual.get("estado") or "").strip().lower()
                    transicion_ok = self._es_transicion_tipo_permitida(tipo_norm, tipo_actual_canon, destino_canon)
                    ref_myjcc = self._calcular_referencia_myjcc(destino_canon, data_jcc)

                    if tipo_actual_canon == destino_canon and not transicion_ok:
                        await cursor.execute("ROLLBACK")
                        return {
                            "encontrada": True,
                            "tarjeta_id": tarjeta_id,
                            "actualizado": False,
                            "ya_es_duplicado": True,
                            "ya_tiene_tipo_destino": True,
                            "estado_actual": actual.get("estado"),
                            "tipo_actual": actual.get("tipo_asociado"),
                            "tipo_destino": destino_canon,
                            "motivo": f"ya_es_{destino_canon.lower()}"
                        }

                    # Idempotencia para Duplicado -> Duplicado: si esta misma solicitud ya fue aplicada, conservar fechas
                    if tipo_actual_canon == destino_canon and transicion_ok and ref_myjcc:
                        await cursor.execute(
                            """
                            SELECT 1 FROM tn_tarjetavirtual_tipos_historial
                            WHERE tarjeta_id = %s AND tipo_tarjeta = %s AND tipo_asociado = %s AND referencia_myjcc = %s
                            LIMIT 1
                            """,
                            (tarjeta_id, tipo_norm, destino_canon, ref_myjcc)
                        )
                        if await cursor.fetchone():
                            await cursor.execute("ROLLBACK")
                            return {
                                "encontrada": True,
                                "tarjeta_id": tarjeta_id,
                                "actualizado": False,
                                "ya_es_duplicado": True,
                                "ya_tiene_tipo_destino": True,
                                "estado_actual": actual.get("estado"),
                                "tipo_actual": actual.get("tipo_asociado"),
                                "tipo_destino": destino_canon,
                                "motivo": f"ya_es_{destino_canon.lower()}"
                            }

                    if not transicion_ok or estado_actual != "activa":
                        await cursor.execute("ROLLBACK")
                        return {
                            "encontrada": True,
                            "tarjeta_id": tarjeta_id,
                            "actualizado": False,
                            "ya_es_duplicado": False,
                            "ya_tiene_tipo_destino": False,
                            "estado_actual": actual.get("estado"),
                            "tipo_actual": actual.get("tipo_asociado"),
                            "tipo_destino": destino_canon,
                            "motivo": "no_cumple_condicion"
                        }

                    version_firma = int(await self._get_active_version_firma(cursor))
                    diff = self._preparar_actualizacion_campos_jcc(tipo_norm, actual, data_jcc)
                    set_clauses = ["tipo_asociado = %s", "version_firma = %s"] + diff["set_clauses"]
                    params: List[Any] = [destino_canon, version_firma] + diff["params"]

                    update_sql = f"UPDATE {tabla} SET {', '.join(set_clauses)} WHERE id = %s"
                    await cursor.execute(update_sql, tuple(params + [tarjeta_id]))

                    debe_registrar_historial_act = (origen_norm == "MANUAL") or diff["hubo_cambio"]
                    if debe_registrar_historial_act:
                        campos_json = json.dumps(diff["campos_modificados"], ensure_ascii=False) if diff["campos_modificados"] else None
                        await cursor.execute(
                            """
                            INSERT INTO tn_tarjetavirtual_actualizaciones_historial
                                (tarjeta_id, tipo_tarjeta, origen, hubo_cambio_publico, campos_modificados, usuario, ip, fecha)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                tarjeta_id,
                                tipo_norm,
                                origen_norm,
                                1 if diff["hubo_cambio_publico"] else 0,
                                campos_json,
                                usuario_limpio,
                                ip_limpia,
                                fecha_sql
                            )
                        )

                    fecha_emision_raw = actual.get("fecha_emision")
                    if hasattr(fecha_emision_raw, "strftime"):
                        fecha_origen_sql = fecha_emision_raw.strftime("%Y-%m-%d %H:%M:%S")
                    elif fecha_emision_raw:
                        fecha_origen_sql = str(fecha_emision_raw).strip()[:19].replace("T", " ")
                    else:
                        fecha_origen_sql = fecha_sql

                    # Conservar entrada del tipo anterior solo si aún no existe ninguna fila de ese tipo
                    tipo_prev_reg = tipo_actual_canon or "primeraVez"
                    await cursor.execute(
                        """
                        SELECT 1 FROM tn_tarjetavirtual_tipos_historial
                        WHERE tarjeta_id = %s AND tipo_tarjeta = %s AND tipo_asociado = %s
                        LIMIT 1
                        """,
                        (tarjeta_id, tipo_norm, tipo_prev_reg)
                    )
                    if not await cursor.fetchone():
                        await cursor.execute(
                            """
                            INSERT IGNORE INTO tn_tarjetavirtual_tipos_historial
                                (tarjeta_id, tipo_tarjeta, tipo_asociado, fecha, origen, referencia_myjcc)
                            VALUES (%s, %s, %s, %s, 'EMISION', 'ORIGEN')
                            """,
                            (tarjeta_id, tipo_norm, tipo_prev_reg, fecha_origen_sql)
                        )

                    # Registrar entrada del nuevo tipo destino con su fecha y referencia_myjcc (soporta múltiples Duplicados)
                    await cursor.execute(
                        """
                        INSERT IGNORE INTO tn_tarjetavirtual_tipos_historial
                            (tarjeta_id, tipo_tarjeta, tipo_asociado, fecha, origen, referencia_myjcc)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        """,
                        (tarjeta_id, tipo_norm, destino_canon, fecha_sql, origen_norm, ref_myjcc)
                    )

                    await cursor.execute("COMMIT")
                except Exception:
                    await cursor.execute("ROLLBACK")
                    raise

                return {
                    "encontrada": True,
                    "tarjeta_id": tarjeta_id,
                    "actualizado": True,
                    "ya_es_duplicado": False,
                    "ya_tiene_tipo_destino": False,
                    "tipo_anterior": tipo_actual_canon,
                    "tipo_destino": destino_canon,
                    "hubo_cambio_datos": diff["hubo_cambio"],
                    "hubo_cambio_publico": diff["hubo_cambio_publico"],
                    "campos_modificados": diff["campos_modificados"],
                    "motivo": f"actualizado_a_{destino_canon.lower()}"
                }
        finally:
            conn.close()

    async def regenerar_tarjeta(
        self,
        tarjeta_id: int,
        tipo_tarjeta: str = "contadores",
        usuario: str = "admin",
        client_id: Optional[int] = None
    ) -> Optional[Dict[str, Any]]:
        """
        HU-JCC-010: Regenera los tokens criptográficos (hash_sha256 y token_verificacion),
        actualiza la fecha de emisión y versión de firma activa para una credencial en estado 'Emitida',
        y registra el evento en tn_tarjetavirtual_estados_historial.
        """
        tipo_norm = "sociedades" if (tipo_tarjeta and "sociedad" in str(tipo_tarjeta).lower()) else "contadores"
        tabla = "tn_tarjetavirtual_sociedades" if tipo_norm == "sociedades" else "tn_tarjetavirtual_contadores"
        usuario_limpio = (str(usuario).strip() if usuario else "admin") or "admin"

        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                tarjeta_actual = await self._query_single_tarjeta(cursor, "id", tarjeta_id, tipo_norm)
                if not tarjeta_actual:
                    return None

                version_firma = int(await self._get_active_version_firma(cursor))
                token_verif = secrets.token_hex(32)
                entropia_privada = secrets.token_hex(32)

                if tipo_norm == "sociedades":
                    raw_activacion = (
                        f"{tarjeta_actual.get('nit')}|{tarjeta_actual.get('no_expd')}|"
                        f"{CARD_SECURITY_SALT}|{entropia_privada}"
                    )
                else:
                    raw_activacion = (
                        f"{tarjeta_actual.get('no_tarjeta')}|{tarjeta_actual.get('no_documento')}|"
                        f"{tarjeta_actual.get('no_expd')}|{CARD_SECURITY_SALT}|{entropia_privada}"
                    )

                hash_calc = hashlib.sha256(raw_activacion.encode("utf-8")).hexdigest()

                await cursor.execute("START TRANSACTION")
                try:
                    await cursor.execute(
                        f"""
                        UPDATE {tabla}
                        SET hash_sha256 = %s,
                            token_verificacion = %s,
                            version_firma = %s,
                            fecha_emision = NOW()
                        WHERE id = %s
                        """,
                        (hash_calc, token_verif, version_firma, tarjeta_id)
                    )

                    await cursor.execute(
                        """
                        INSERT INTO tn_tarjetavirtual_estados_historial
                            (tarjeta_id, tipo_tarjeta, estado, descripcion, realizado_por)
                        VALUES (%s, %s, %s, %s, %s)
                        """,
                        (
                            tarjeta_id,
                            tipo_norm,
                            "Emitida",
                            "Credencial regenerada y correo de activación reenviado.",
                            usuario_limpio,
                        )
                    )
                    await cursor.execute("COMMIT")
                except Exception:
                    await cursor.execute("ROLLBACK")
                    raise

                tarjeta_actualizada = await self._query_single_tarjeta(cursor, "id", tarjeta_id, tipo_norm)
                return {
                    "tarjeta": tarjeta_actualizada,
                    "hash_sha256": hash_calc,
                }
        finally:
            conn.close()

    async def create_auditoria_api(self, data: Dict[str, Any], client_id: Optional[int] = None) -> int:

        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor() as cursor:
                query = """
                    INSERT INTO tn_tarjetavirtual_auditoria_api (
                        client_id,
                        tipo_tarjeta,
                        metodo,
                        url,
                        fecha_creacion,
                        tipo_asociado,
                        duracion_ms,
                        codigo_http,
                        parametros_peticion,
                        cuerpo_respuesta_peticion
                    ) VALUES (
                        %s, %s, %s, %s, NOW(), %s, %s, %s, %s, %s
                    )
                """
                
                values = (
                    data.get("client_id"),
                    data.get("tipo_tarjeta") or data.get("tipo_id"),
                    data.get("metodo"),
                    data.get("url"),
                    data.get("tipo_asociado") or data.get("tipo_asociado_id"),
                    data.get("duracion_ms"),
                    data.get("codigo_http") or 200,
                    json.dumps(data.get("parametros_peticion")) if data.get("parametros_peticion") else None,
                    json.dumps(data.get("cuerpo_respuesta_peticion")) if data.get("cuerpo_respuesta_peticion") else None
                )
                
                await cursor.execute(query, values)
                await conn.commit()
                return cursor.lastrowid
                
        except Exception as e:
            print(f"[TarjetasRepository] Error al crear auditoría API: {e}")
            raise
        finally:
            conn.close()

    async def get_all_auditoria_api(
        self,
        client_id: Optional[int] = None,
        page: int = 1,
        page_size: int = 10,
        fecha_desde: Optional[str] = None,
        fecha_hasta: Optional[str] = None,
        endpoint: Optional[str] = None,
        tipo: Optional[str] = None,
        texto: Optional[str] = None,
        cambiar_estado: Optional[str] = None,
    ) -> Dict[str, Any]:
        
        page_size = min(max(page_size, 1), 50000)
        page = max(page, 1)
        
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                
                # ============================================
                # Construcción dinámica de filtros WHERE
                # ============================================
                where_conditions = ["tapi.client_id = %s"]
                params = [client_id]
                
                if fecha_desde and fecha_desde.strip():
                    where_conditions.append("tapi.fecha_creacion >= %s")
                    params.append(fecha_desde.strip())
                
                if fecha_hasta and fecha_hasta.strip():
                    where_conditions.append("tapi.fecha_creacion <= %s")
                    params.append(fecha_hasta.strip())
                
                if endpoint and endpoint.strip() and endpoint != "Todos":
                    clean_ep = endpoint.strip().strip('/')
                    where_conditions.append("(tapi.url LIKE %s OR tapi.tipo_tarjeta LIKE %s)")
                    params.extend([f"%{clean_ep}%", f"%{clean_ep}%"])
                
                if tipo and tipo.strip() and tipo != "Todos":
                    clean_tipo = tipo.strip()
                    where_conditions.append("(tapi.tipo_asociado LIKE %s OR tapi.parametros_peticion LIKE %s)")
                    params.extend([f"%{clean_tipo}%", f'%"tipo": "{clean_tipo}"%'])
                
                if texto and texto.strip():
                    t = f"%{texto.strip()}%"
                    where_conditions.append("(tapi.parametros_peticion LIKE %s OR tapi.cuerpo_respuesta_peticion LIKE %s OR tapi.url LIKE %s)")
                    params.extend([t, t, t])

                if cambiar_estado is not None and cambiar_estado.strip() != "" and cambiar_estado != "Todos":
                    st_val = cambiar_estado.strip().lower()
                    if st_val == "true":
                        where_conditions.append("(tapi.parametros_peticion LIKE %s OR JSON_UNQUOTE(JSON_EXTRACT(tapi.parametros_peticion, '$.cambiarEstado')) = 'true')")
                        params.append('%"cambiarEstado": true%')
                    elif st_val == "false":
                        where_conditions.append("(tapi.parametros_peticion LIKE %s OR JSON_UNQUOTE(JSON_EXTRACT(tapi.parametros_peticion, '$.cambiarEstado')) = 'false')")
                        params.append('%"cambiarEstado": false%')
                
                where_clause = " AND ".join(where_conditions)
                
                # ============================================
                # 1. Consulta de conteo total
                # ============================================
                count_query = f"""
                    SELECT COUNT(*) as total
                    FROM tn_tarjetavirtual_auditoria_api tapi
                    WHERE {where_clause};
                """
                await cursor.execute(count_query, tuple(params))
                count_result = await cursor.fetchone()
                total_records = count_result['total'] if count_result else 0
                
                total_pages = math.ceil(total_records / page_size) if total_records > 0 else 0
                
                if total_records == 0:
                    return {
                        "data": [],
                        "total": 0,
                        "page": page,
                        "page_size": page_size,
                        "total_pages": 0
                    }
                
                # ============================================
                # 2. Consulta principal con LIMIT y OFFSET
                # ============================================
                offset = (page - 1) * page_size
                
                data_query = f"""
                    SELECT
                        tapi.id,
                        DATE_FORMAT(tapi.fecha_creacion, '%%Y-%%m-%%d %%H:%%i') AS fecha_hora,
                        tapi.url AS endpoint,
                        tapi.metodo,
                        tapi.tipo_asociado AS tipo,
                        tapi.duracion_ms,
                        tapi.codigo_http,
                        tapi.url,
                        tapi.parametros_peticion,
                        tapi.cuerpo_respuesta_peticion
                    FROM tn_tarjetavirtual_auditoria_api tapi
                    WHERE {where_clause}
                    ORDER BY tapi.fecha_creacion DESC
                    LIMIT %s OFFSET %s;
                """
                
                data_params = tuple(params) + (page_size, offset)
                await cursor.execute(data_query, data_params)
                rows = await cursor.fetchall()
                
                # Parseo de campos JSON
                for item in rows:
                    if item.get('cuerpo_respuesta_peticion'):
                        try:
                            item['cuerpo_respuesta_peticion'] = json.loads(item['cuerpo_respuesta_peticion'])
                        except (json.JSONDecodeError, TypeError):
                            pass
                    
                    if item.get('parametros_peticion'):
                        try:
                            item['parametros_peticion'] = json.loads(item['parametros_peticion'])
                        except (json.JSONDecodeError, TypeError):
                            pass
                
                return {
                    "data": rows,
                    "total": total_records,
                    "page": page,
                    "page_size": page_size,
                    "total_pages": total_pages
                }
                
        except Exception as e:
            print(f"Error al obtener el listado de auditoría API: {e}")
            raise e
        finally:
            conn.close()

    async def get_all_auditoria_movil(
        self,
        client_id: Optional[int] = None,
        page: int = 1,
        page_size: int = 10,
        fecha_desde: Optional[str] = None,
        fecha_hasta: Optional[str] = None,
        servicio: Optional[str] = None,
        metodo: Optional[str] = None,
        codigo_http: Optional[str] = None,
        tipo_tarjeta: Optional[str] = None,
        texto: Optional[str] = None,
        sort_dir: str = "desc",
    ) -> Dict[str, Any]:
        page_size = min(max(page_size, 1), 50000)
        page = max(page, 1)
        order_dir = "ASC" if str(sort_dir).strip().lower() == "asc" else "DESC"

        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS `tn_tarjetavirtual_auditoria_movil` (
                      `id` int(11) NOT NULL AUTO_INCREMENT,
                      `client_id` int(11) NOT NULL,
                      `fecha_creacion` timestamp NULL DEFAULT current_timestamp(),
                      `servicio` varchar(120) NOT NULL,
                      `endpoint` varchar(255) NOT NULL,
                      `metodo` varchar(15) NOT NULL,
                      `tipo_tarjeta` varchar(50) DEFAULT 'no_identificado',
                      `codigo_http` int(11) NOT NULL DEFAULT 200,
                      `duracion_ms` int(11) DEFAULT NULL,
                      `correlation_id` varchar(100) DEFAULT NULL,
                      `url` varchar(500) NOT NULL,
                      `parametros_peticion` text DEFAULT NULL,
                      `cuerpo_respuesta_peticion` longtext DEFAULT NULL,
                      PRIMARY KEY (`id`),
                      KEY `idx_auditoria_movil_client_fecha` (`client_id`, `fecha_creacion`),
                      KEY `idx_auditoria_movil_servicio` (`servicio`),
                      KEY `idx_auditoria_movil_http` (`codigo_http`),
                      KEY `idx_auditoria_movil_tipo` (`tipo_tarjeta`),
                      KEY `idx_auditoria_movil_corr` (`correlation_id`)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
                    """
                )

                where_conditions = ["tam.client_id = %s"]
                params: list = [client_id]

                if fecha_desde and fecha_desde.strip():
                    where_conditions.append("tam.fecha_creacion >= %s")
                    params.append(fecha_desde.strip())

                if fecha_hasta and fecha_hasta.strip():
                    where_conditions.append("tam.fecha_creacion <= %s")
                    params.append(fecha_hasta.strip())

                if servicio and servicio.strip() and servicio != "Todos":
                    where_conditions.append("tam.servicio = %s")
                    params.append(servicio.strip())

                if metodo and metodo.strip() and metodo != "Todos":
                    where_conditions.append("UPPER(tam.metodo) = %s")
                    params.append(metodo.strip().upper())

                if codigo_http is not None and str(codigo_http).strip() != "" and str(codigo_http) != "Todos":
                    http_val = str(codigo_http).strip()
                    if http_val == "2":
                        where_conditions.append("tam.codigo_http BETWEEN 200 AND 299")
                    elif http_val == "4":
                        where_conditions.append("tam.codigo_http BETWEEN 400 AND 499")
                    elif http_val == "5":
                        where_conditions.append("tam.codigo_http BETWEEN 500 AND 599")
                    elif http_val == "0":
                        where_conditions.append("(tam.codigo_http IS NULL OR tam.codigo_http = 0)")
                    elif http_val.isdigit():
                        where_conditions.append("tam.codigo_http = %s")
                        params.append(int(http_val))

                if tipo_tarjeta and tipo_tarjeta.strip() and tipo_tarjeta != "Todos":
                    where_conditions.append("tam.tipo_tarjeta = %s")
                    params.append(tipo_tarjeta.strip())

                if texto and texto.strip():
                    t = f"%{texto.strip()}%"
                    where_conditions.append(
                        "(tam.parametros_peticion LIKE %s OR tam.cuerpo_respuesta_peticion LIKE %s OR tam.url LIKE %s OR tam.endpoint LIKE %s OR tam.correlation_id LIKE %s)"
                    )
                    params.extend([t, t, t, t, t])

                where_clause = " AND ".join(where_conditions)

                count_query = f"""
                    SELECT COUNT(*) as total
                    FROM tn_tarjetavirtual_auditoria_movil tam
                    WHERE {where_clause};
                """
                await cursor.execute(count_query, tuple(params))
                count_result = await cursor.fetchone()
                total_records = count_result['total'] if count_result else 0
                total_pages = math.ceil(total_records / page_size) if total_records > 0 else 0

                if total_records == 0:
                    return {
                        "data": [],
                        "total": 0,
                        "page": page,
                        "page_size": page_size,
                        "total_pages": 0
                    }

                offset = (page - 1) * page_size
                data_query = f"""
                    SELECT
                        tam.id,
                        DATE_FORMAT(tam.fecha_creacion, '%%Y-%%m-%%d %%H:%%i') AS fecha_hora,
                        tam.servicio,
                        tam.endpoint,
                        tam.metodo,
                        tam.tipo_tarjeta,
                        tam.codigo_http,
                        tam.duracion_ms,
                        tam.correlation_id,
                        tam.url,
                        tam.parametros_peticion,
                        tam.cuerpo_respuesta_peticion
                    FROM tn_tarjetavirtual_auditoria_movil tam
                    WHERE {where_clause}
                    ORDER BY tam.fecha_creacion {order_dir}, tam.id {order_dir}
                    LIMIT %s OFFSET %s;
                """
                data_params = tuple(params) + (page_size, offset)
                await cursor.execute(data_query, data_params)
                rows = await cursor.fetchall()

                for item in rows:
                    if item.get('cuerpo_respuesta_peticion'):
                        try:
                            item['cuerpo_respuesta_peticion'] = json.loads(item['cuerpo_respuesta_peticion'])
                        except (json.JSONDecodeError, TypeError):
                            pass
                    if item.get('parametros_peticion'):
                        try:
                            item['parametros_peticion'] = json.loads(item['parametros_peticion'])
                        except (json.JSONDecodeError, TypeError):
                            pass

                return {
                    "data": rows,
                    "total": total_records,
                    "page": page,
                    "page_size": page_size,
                    "total_pages": total_pages
                }
        except Exception as e:
            print(f"Error al obtener el listado de auditoría móvil: {e}")
            raise e
        finally:
            conn.close()

    async def get_all_auditoria_certificados(
        self,
        client_id: Optional[int] = None,
        page: int = 1,
        page_size: int = 10,
        fecha_desde: Optional[str] = None,
        fecha_hasta: Optional[str] = None,
        canal: Optional[str] = None,
        operacion: Optional[str] = None,
        metodo: Optional[str] = None,
        codigo_http: Optional[str] = None,
        texto: Optional[str] = None,
        sort_dir: str = "desc",
    ) -> Dict[str, Any]:
        page_size = min(max(page_size, 1), 50000)
        page = max(page, 1)
        order_dir = "ASC" if str(sort_dir).strip().lower() == "asc" else "DESC"

        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS `tn_tarjetavirtual_auditoria_certificados` (
                      `id` int(11) NOT NULL AUTO_INCREMENT,
                      `client_id` int(11) NOT NULL DEFAULT 20001,
                      `fecha_creacion` timestamp NULL DEFAULT current_timestamp(),
                      `canal` varchar(40) NOT NULL,
                      `operacion` varchar(80) NOT NULL,
                      `numero_certificado` varchar(120) DEFAULT NULL,
                      `tipo_persona` varchar(40) DEFAULT NULL,
                      `endpoint` varchar(255) NOT NULL,
                      `metodo` varchar(15) NOT NULL,
                      `codigo_http` int(11) NOT NULL DEFAULT 200,
                      `duracion_ms` int(11) DEFAULT NULL,
                      `correlation_id` varchar(100) DEFAULT NULL,
                      `signature_code` varchar(150) DEFAULT NULL,
                      `url` varchar(500) NOT NULL,
                      `parametros_peticion` longtext DEFAULT NULL,
                      `cuerpo_respuesta_peticion` longtext DEFAULT NULL,
                      PRIMARY KEY (`id`),
                      KEY `idx_aud_cert_client_fecha` (`client_id`, `fecha_creacion`),
                      KEY `idx_aud_cert_canal` (`canal`),
                      KEY `idx_aud_cert_operacion` (`operacion`),
                      KEY `idx_aud_cert_numero` (`numero_certificado`),
                      KEY `idx_aud_cert_http` (`codigo_http`),
                      KEY `idx_aud_cert_corr` (`correlation_id`)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
                    """
                )

                where_conditions = ["tac.client_id = %s"]
                params: list = [client_id]

                if fecha_desde and fecha_desde.strip():
                    where_conditions.append("tac.fecha_creacion >= %s")
                    params.append(fecha_desde.strip())

                if fecha_hasta and fecha_hasta.strip():
                    where_conditions.append("tac.fecha_creacion <= %s")
                    params.append(fecha_hasta.strip())

                if canal and canal.strip() and canal != "Todos":
                    where_conditions.append("tac.canal = %s")
                    params.append(canal.strip())

                if operacion and operacion.strip() and operacion != "Todos":
                    where_conditions.append("tac.operacion = %s")
                    params.append(operacion.strip())

                if metodo and metodo.strip() and metodo != "Todos":
                    where_conditions.append("UPPER(tac.metodo) = %s")
                    params.append(metodo.strip().upper())

                if codigo_http is not None and str(codigo_http).strip() != "" and str(codigo_http) != "Todos":
                    http_val = str(codigo_http).strip()
                    if http_val == "2":
                        where_conditions.append("tac.codigo_http BETWEEN 200 AND 299")
                    elif http_val == "4":
                        where_conditions.append("tac.codigo_http BETWEEN 400 AND 499")
                    elif http_val == "5":
                        where_conditions.append("tac.codigo_http BETWEEN 500 AND 599")
                    elif http_val == "0":
                        where_conditions.append("(tac.codigo_http IS NULL OR tac.codigo_http = 0)")
                    elif http_val.isdigit():
                        where_conditions.append("tac.codigo_http = %s")
                        params.append(int(http_val))

                if texto and texto.strip():
                    t = f"%{texto.strip()}%"
                    where_conditions.append(
                        "(tac.numero_certificado LIKE %s OR tac.signature_code LIKE %s OR tac.correlation_id LIKE %s OR tac.parametros_peticion LIKE %s OR tac.cuerpo_respuesta_peticion LIKE %s OR tac.url LIKE %s OR tac.endpoint LIKE %s)"
                    )
                    params.extend([t, t, t, t, t, t, t])

                where_clause = " AND ".join(where_conditions)

                count_query = f"""
                    SELECT COUNT(*) as total
                    FROM tn_tarjetavirtual_auditoria_certificados tac
                    WHERE {where_clause};
                """
                await cursor.execute(count_query, tuple(params))
                count_result = await cursor.fetchone()
                total_records = count_result['total'] if count_result else 0
                total_pages = math.ceil(total_records / page_size) if total_records > 0 else 0

                if total_records == 0:
                    return {
                        "data": [],
                        "total": 0,
                        "page": page,
                        "page_size": page_size,
                        "total_pages": 0
                    }

                offset = (page - 1) * page_size
                data_query = f"""
                    SELECT
                        tac.id,
                        DATE_FORMAT(tac.fecha_creacion, '%%Y-%%m-%%d %%H:%%i:%%s') AS fecha_hora,
                        tac.canal,
                        tac.operacion,
                        tac.numero_certificado,
                        tac.tipo_persona,
                        tac.endpoint,
                        tac.metodo,
                        tac.codigo_http,
                        tac.duracion_ms,
                        tac.correlation_id,
                        tac.signature_code,
                        tac.url,
                        tac.parametros_peticion,
                        tac.cuerpo_respuesta_peticion
                    FROM tn_tarjetavirtual_auditoria_certificados tac
                    WHERE {where_clause}
                    ORDER BY tac.fecha_creacion {order_dir}, tac.id {order_dir}
                    LIMIT %s OFFSET %s;
                """
                data_params = tuple(params) + (page_size, offset)
                await cursor.execute(data_query, data_params)
                rows = await cursor.fetchall()

                for item in rows:
                    if item.get('cuerpo_respuesta_peticion'):
                        try:
                            item['cuerpo_respuesta_peticion'] = json.loads(item['cuerpo_respuesta_peticion'])
                        except (json.JSONDecodeError, TypeError):
                            pass
                    if item.get('parametros_peticion'):
                        try:
                            item['parametros_peticion'] = json.loads(item['parametros_peticion'])
                        except (json.JSONDecodeError, TypeError):
                            pass

                return {
                    "data": rows,
                    "total": total_records,
                    "page": page,
                    "page_size": page_size,
                    "total_pages": total_pages
                }
        except Exception as e:
            print(f"Error al obtener el listado de auditoría de certificados: {e}")
            raise e
        finally:
            conn.close()

    # =========================================================================
    # GESTIÓN DE LOTES Y COLA DE EMISIÓN MASIVA (HU-JCC-006)
    # =========================================================================

    async def create_emision_lote(
        self,
        client_id: int,
        tipo_tarjeta: str,
        tipo_tramite: str,
        total_registros: int,
        archivo_nombre: Optional[str] = None,
        creado_por: Optional[str] = None,
    ) -> int:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor() as cursor:
                query = """
                    INSERT INTO tn_tarjetavirtual_emision_lotes (
                        client_id, tipo_tarjeta, tipo_tramite, archivo_nombre,
                        total_registros, procesados, exitosos, duplicados, fallidos,
                        estado, creado_por, fecha_creacion
                    ) VALUES (%s, %s, %s, %s, %s, 0, 0, 0, 0, 'PENDIENTE', %s, NOW())
                """
                await cursor.execute(query, (
                    client_id, tipo_tarjeta, tipo_tramite, archivo_nombre,
                    total_registros, creado_por
                ))
                await conn.commit()
                return cursor.lastrowid
        finally:
            conn.close()

    async def insert_emision_lote_items(
        self,
        lote_id: int,
        documentos: List[str],
        client_id: Optional[int] = None
    ) -> None:
        if not documentos:
            return
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor() as cursor:
                query = """
                    INSERT INTO tn_tarjetavirtual_emision_lote_items (
                        lote_id, documento_o_nit, resultado
                    ) VALUES (%s, %s, 'PENDIENTE')
                """
                values = [(lote_id, doc.strip()) for doc in documentos if doc.strip()]
                if values:
                    await cursor.executemany(query, values)
                    await conn.commit()
        finally:
            conn.close()

    async def update_emision_lote_progress(
        self,
        lote_id: int,
        procesados: int,
        exitosos: int,
        duplicados: int,
        fallidos: int,
        estado: str,
        mensaje: Optional[str] = None,
        finalizado: bool = False,
        client_id: Optional[int] = None
    ) -> None:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor() as cursor:
                if finalizado:
                    query = """
                        UPDATE tn_tarjetavirtual_emision_lotes
                        SET procesados = %s, exitosos = %s, duplicados = %s, fallidos = %s,
                            estado = %s, mensaje = %s, fecha_fin = NOW()
                        WHERE id = %s
                    """
                    await cursor.execute(query, (procesados, exitosos, duplicados, fallidos, estado, mensaje, lote_id))
                else:
                    query = """
                        UPDATE tn_tarjetavirtual_emision_lotes
                        SET procesados = %s, exitosos = %s, duplicados = %s, fallidos = %s,
                            estado = %s, mensaje = %s
                        WHERE id = %s
                    """
                    await cursor.execute(query, (procesados, exitosos, duplicados, fallidos, estado, mensaje, lote_id))
                await conn.commit()
        finally:
            conn.close()

    async def update_emision_lote_item(
        self,
        lote_id: int,
        documento: str,
        resultado: str,
        tarjeta_id: Optional[int] = None,
        mensaje_detalle: Optional[str] = None,
        client_id: Optional[int] = None
    ) -> None:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor() as cursor:
                query = """
                    UPDATE tn_tarjetavirtual_emision_lote_items
                    SET resultado = %s, tarjeta_id = %s, mensaje_detalle = %s
                    WHERE lote_id = %s AND documento_o_nit = %s
                """
                await cursor.execute(query, (resultado, tarjeta_id, mensaje_detalle, lote_id, documento))
                await conn.commit()
        finally:
            conn.close()

    async def get_emision_lote(self, lote_id: int, client_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                query = "SELECT * FROM tn_tarjetavirtual_emision_lotes WHERE id = %s"
                await cursor.execute(query, (lote_id,))
                return await cursor.fetchone()
        finally:
            conn.close()

    async def get_emision_lote_items(
        self,
        lote_id: int,
        client_id: Optional[int] = None,
        limit: int = 200
    ) -> List[Dict[str, Any]]:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                query = """
                    SELECT * FROM tn_tarjetavirtual_emision_lote_items
                    WHERE lote_id = %s
                    ORDER BY id ASC
                    LIMIT %s
                """
                await cursor.execute(query, (lote_id, limit))
                return await cursor.fetchall()
        finally:
            conn.close()

    async def get_pending_queue_items(
        self,
        limit: int = 10,
        client_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                query = """
                    SELECT 
                        i.id,
                        i.lote_id,
                        l.client_id,
                        i.documento_o_nit,
                        i.resultado,
                        l.tipo_tarjeta,
                        l.tipo_tramite
                    FROM tn_tarjetavirtual_emision_lote_items i
                    INNER JOIN tn_tarjetavirtual_emision_lotes l ON i.lote_id = l.id
                    WHERE i.resultado = 'PENDIENTE' AND l.estado IN ('EN_COLA', 'PENDIENTE', 'PROCESANDO')
                    ORDER BY i.id ASC
                    LIMIT %s
                """
                await cursor.execute(query, (limit,))
                return await cursor.fetchall()
        finally:
            conn.close()

    async def recover_stuck_queue_items(
        self,
        timeout_minutes: int = 5,
        client_id: Optional[int] = None
    ) -> int:
        """
        Recupera items que hayan quedado atrapados en estado PROCESANDO por caidas
        o reinicios del worker, regresandolos a PENDIENTE para su reintento ordenado.
        """
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor() as cursor:
                await cursor.execute(
                    """
                    UPDATE tn_tarjetavirtual_emision_lote_items
                    SET resultado = 'PENDIENTE'
                    WHERE resultado = 'PROCESANDO'
                      AND (fecha_proceso IS NULL OR fecha_proceso < DATE_SUB(NOW(), INTERVAL %s MINUTE))
                    """,
                    (timeout_minutes,)
                )
                affected = cursor.rowcount
                await conn.commit()
                return affected
        finally:
            conn.close()

    async def claim_queue_item(
        self,
        item_id: int,
        lote_id: int,
        client_id: Optional[int] = None
    ) -> None:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor() as cursor:
                await cursor.execute(
                    "UPDATE tn_tarjetavirtual_emision_lote_items SET resultado = 'PROCESANDO' WHERE id = %s",
                    (item_id,)
                )
                await cursor.execute(
                    "UPDATE tn_tarjetavirtual_emision_lotes SET estado = 'PROCESANDO' WHERE id = %s AND estado IN ('EN_COLA', 'PENDIENTE')",
                    (lote_id,)
                )
                await conn.commit()
        finally:
            conn.close()

    async def update_queue_item_result(
        self,
        item_id: int,
        lote_id: int,
        resultado: str,
        tarjeta_id: Optional[int] = None,
        mensaje_detalle: Optional[str] = None,
        client_id: Optional[int] = None
    ) -> None:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor() as cursor:
                await cursor.execute(
                    """
                    UPDATE tn_tarjetavirtual_emision_lote_items
                    SET resultado = %s, tarjeta_id = %s, mensaje_detalle = %s, fecha_proceso = NOW()
                    WHERE id = %s
                    """,
                    (resultado, tarjeta_id, mensaje_detalle, item_id)
                )
                col_inc = "exitosos = exitosos + 1" if resultado in ("emitido_exitosamente", "foto_ya_presente", "sin_foto_en_origen", "sin_novedad", "estado_actualizado") else (
                    "duplicados = duplicados + 1" if resultado == "omitido_duplicado" else "fallidos = fallidos + 1"
                )
                await cursor.execute(
                    f"""
                    UPDATE tn_tarjetavirtual_emision_lotes
                    SET procesados = procesados + 1, {col_inc}
                    WHERE id = %s
                    """,
                    (lote_id,)
                )
                await conn.commit()
        finally:
            conn.close()

    async def finalize_lote_if_completed(
        self,
        lote_id: int,
        client_id: Optional[int] = None
    ) -> Optional[str]:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    """
                    SELECT COUNT(*) as pendientes
                    FROM tn_tarjetavirtual_emision_lote_items
                    WHERE lote_id = %s AND resultado IN ('PENDIENTE', 'PROCESANDO')
                    """,
                    (lote_id,)
                )
                res = await cursor.fetchone()
                if res and res["pendientes"] == 0:
                    await cursor.execute(
                        "SELECT total_registros, exitosos, duplicados, fallidos FROM tn_tarjetavirtual_emision_lotes WHERE id = %s",
                        (lote_id,)
                    )
                    lote = await cursor.fetchone()
                    exitosos = lote["exitosos"] if lote else 0
                    duplicados = lote["duplicados"] if lote else 0
                    fallidos = lote["fallidos"] if lote else 0
                    estado_final = "FINALIZADO" if (fallidos == 0 or exitosos > 0 or duplicados > 0) else "FALLIDO"
                    msg = f"Lote completado: {exitosos} emitidos, {duplicados} omitidos por duplicado, {fallidos} no procesados o fallidos."
                    await cursor.execute(
                        """
                        UPDATE tn_tarjetavirtual_emision_lotes
                        SET estado = %s, mensaje = %s, fecha_fin = NOW()
                        WHERE id = %s
                        """,
                        (estado_final, msg, lote_id)
                    )
                    await conn.commit()
                    return estado_final
                return None
        finally:
            conn.close()

    async def finalize_uncompleted_lotes_if_ready(self, client_id: Optional[int] = None) -> list:
        """
        Revisa todos los lotes que permanezcan en PROCESANDO y los finaliza si ya no
        cuentan con items pendientes o en proceso.
        """
        conn = await get_client_connection(client_id)
        finalizados = []
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    """
                    SELECT id FROM tn_tarjetavirtual_emision_lotes
                    WHERE estado = 'PROCESANDO'
                    """
                )
                lotes = await cursor.fetchall()
                for l in lotes:
                    res = await self.finalize_lote_if_completed(lote_id=l["id"], client_id=client_id)
                    if res:
                        finalizados.append(l["id"])
            return finalizados
        finally:
            conn.close()

    async def get_queue_config(self, client_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        conn = await get_client_connection(client_id)
        try:
            cid = client_id or DEFAULT_CLIENT_ID
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                query = "SELECT * FROM tn_tarjetavirtual_config_colas WHERE client_id = %s"
                await cursor.execute(query, (cid,))
                return await cursor.fetchone()
        finally:
            conn.close()

    async def save_queue_config(self, client_id: Optional[int], config_data: Dict[str, Any]) -> Dict[str, Any]:
        conn = await get_client_connection(client_id)
        try:
            cid = client_id or DEFAULT_CLIENT_ID
            async with conn.cursor() as cursor:
                query = """
                    INSERT INTO tn_tarjetavirtual_config_colas (
                        client_id, worker_enabled, poll_interval_seconds, batch_size,
                        item_delay_seconds, circuit_breaker_fail_threshold,
                        circuit_breaker_cooldown_seconds, max_retries_per_item,
                        scheduler_enabled, scheduler_interval_seconds, scheduler_auto_enqueue
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        worker_enabled = VALUES(worker_enabled),
                        poll_interval_seconds = VALUES(poll_interval_seconds),
                        batch_size = VALUES(batch_size),
                        item_delay_seconds = VALUES(item_delay_seconds),
                        circuit_breaker_fail_threshold = VALUES(circuit_breaker_fail_threshold),
                        circuit_breaker_cooldown_seconds = VALUES(circuit_breaker_cooldown_seconds),
                        max_retries_per_item = VALUES(max_retries_per_item),
                        scheduler_enabled = VALUES(scheduler_enabled),
                        scheduler_interval_seconds = VALUES(scheduler_interval_seconds),
                        scheduler_auto_enqueue = VALUES(scheduler_auto_enqueue)
                """
                worker_en = config_data.get("worker_enabled", config_data.get("habilitado", True))
                poll_int = config_data.get("poll_interval_seconds", config_data.get("intervalo_sondeo_segundos", 5.0))
                b_size = config_data.get("batch_size", config_data.get("tamano_lote", 10))
                item_delay = config_data.get("item_delay_seconds", config_data.get("delay_por_item_segundos", 0.05))
                cb_fail = config_data.get("circuit_breaker_fail_threshold", config_data.get("circuit_breaker_max_fallos", 3))
                cb_cool = config_data.get("circuit_breaker_cooldown_seconds", config_data.get("circuit_breaker_cooldown_segundos", 60))
                sched_sec = config_data.get("scheduler_interval_seconds")
                if not sched_sec and "scheduler_intervalo_minutos" in config_data:
                    sched_sec = int(config_data["scheduler_intervalo_minutos"]) * 60
                elif not sched_sec:
                    sched_sec = 3600

                await cursor.execute(query, (
                    cid,
                    1 if worker_en else 0,
                    float(poll_int),
                    int(b_size),
                    float(item_delay),
                    int(cb_fail),
                    int(cb_cool),
                    int(config_data.get("max_retries_per_item", 2)),
                    1 if config_data.get("scheduler_enabled", True) else 0,
                    int(sched_sec),
                    1 if config_data.get("scheduler_auto_enqueue", True) else 0
                ))
                await conn.commit()
            return await self.get_queue_config(cid)
        finally:
            conn.close()

    async def get_emision_lotes_list(
        self,
        client_id: Optional[int] = None,
        page: int = 1,
        page_size: int = 10,
        estado: Optional[str] = None,
        tipo_tarjeta: Optional[str] = None
    ) -> Dict[str, Any]:
        conn = await get_client_connection(client_id)
        try:
            cid = client_id or DEFAULT_CLIENT_ID
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                where_clauses = ["client_id = %s"]
                params: List[Any] = [cid]
                if estado and estado != "TODOS":
                    where_clauses.append("estado = %s")
                    params.append(estado)
                if tipo_tarjeta and tipo_tarjeta != "TODOS":
                    where_clauses.append("tipo_tarjeta = %s")
                    params.append(tipo_tarjeta)

                where_sql = " AND ".join(where_clauses)
                count_query = f"SELECT COUNT(*) as total FROM tn_tarjetavirtual_emision_lotes WHERE {where_sql}"
                await cursor.execute(count_query, tuple(params))
                total = (await cursor.fetchone())["total"]

                offset = (page - 1) * page_size
                query = f"""
                    SELECT 
                        id, client_id, tipo_tarjeta, tipo_tramite, total_registros,
                        procesados, exitosos, duplicados, fallidos, estado, archivo_nombre,
                        mensaje, creado_por,
                        DATE_FORMAT(fecha_creacion, '%%Y-%%m-%%d %%H:%%i:%%s') as fecha_creacion,
                        DATE_FORMAT(fecha_fin, '%%Y-%%m-%%d %%H:%%i:%%s') as fecha_fin,
                        TIMESTAMPDIFF(SECOND, fecha_creacion, fecha_fin) as tiempo_proceso_segundos
                    FROM tn_tarjetavirtual_emision_lotes
                    WHERE {where_sql}
                    ORDER BY id DESC
                    LIMIT %s OFFSET %s
                """
                query_params = list(params) + [page_size, offset]
                await cursor.execute(query, tuple(query_params))
                items = await cursor.fetchall()

                return {
                    "total": total,
                    "page": page,
                    "page_size": page_size,
                    "total_pages": (total + page_size - 1) // page_size if total > 0 else 1,
                    "items": items
                }
        finally:
            conn.close()

    async def get_queue_metrics(self, client_id: Optional[int] = None) -> Dict[str, Any]:
        conn = await get_client_connection(client_id)
        try:
            cid = client_id or DEFAULT_CLIENT_ID
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    """
                    SELECT 
                        COUNT(*) as total_lotes,
                        COALESCE(SUM(CASE WHEN estado IN ('EN_COLA', 'PROCESANDO', 'PENDIENTE') THEN 1 ELSE 0 END), 0) as lotes_activos,
                        COALESCE(SUM(CASE WHEN estado = 'FINALIZADO' THEN 1 ELSE 0 END), 0) as lotes_completados,
                        COALESCE(SUM(CASE WHEN estado = 'FALLIDO' THEN 1 ELSE 0 END), 0) as lotes_fallidos,
                        COALESCE(SUM(total_registros), 0) as total_historico,
                        COALESCE(SUM(exitosos), 0) as total_exitosos,
                        COALESCE(SUM(duplicados), 0) as total_duplicados,
                        COALESCE(SUM(fallidos), 0) as total_fallidos
                    FROM tn_tarjetavirtual_emision_lotes WHERE client_id = %s
                    """,
                    (cid,)
                )
                metricas_lotes = await cursor.fetchone() or {}

                await cursor.execute(
                    """
                    SELECT COUNT(*) as items_pendientes
                    FROM tn_tarjetavirtual_emision_lote_items i
                    INNER JOIN tn_tarjetavirtual_emision_lotes l ON i.lote_id = l.id
                    WHERE l.client_id = %s AND i.resultado = 'PENDIENTE'
                    """,
                    (cid,)
                )
                metricas_items = await cursor.fetchone() or {}

                return {
                    "total_lotes": int(metricas_lotes.get("total_lotes") or 0),
                    "lotes_activos": int(metricas_lotes.get("lotes_activos") or 0),
                    "lotes_completados": int(metricas_lotes.get("lotes_completados") or 0),
                    "lotes_fallidos": int(metricas_lotes.get("lotes_fallidos") or 0),
                    "total_historico_registros": int(metricas_lotes.get("total_historico") or 0),
                    "total_exitosos": int(metricas_lotes.get("total_exitosos") or 0),
                    "total_duplicados": int(metricas_lotes.get("total_duplicados") or 0),
                    "total_fallidos": int(metricas_lotes.get("total_fallidos") or 0),
                    "items_pendientes_en_cola": int(metricas_items.get("items_pendientes") or 0)
                }
        finally:
            conn.close()

    async def create_sincronizacion_log(self, data: Dict[str, Any], client_id: Optional[int] = None) -> int:
        cid = client_id or DEFAULT_CLIENT_ID
        conn = await get_client_connection(cid)
        try:
            duracion_ms = int(data.get("duracion_ms", 0))
            duracion_segundos = max(0, int(duracion_ms / 1000))
            async with conn.cursor() as cursor:
                query = """
                    INSERT INTO tn_tarjetavirtual_sincronizacion_logs (
                        origen, fecha_inicio, fecha_fin, duracion_ms,
                        estado, total_encolados, contadores_encolados, sociedades_encoladas,
                        errores_count, detalle
                    ) VALUES (
                        %s,
                        DATE_SUB(NOW(), INTERVAL %s SECOND),
                        NOW(),
                        %s, %s, %s, %s, %s, %s, %s
                    )
                """
                values = (
                    data.get("origen", "PROGRAMADO"),
                    duracion_segundos,
                    duracion_ms,
                    data.get("estado", "EXITOSO"),
                    int(data.get("total_encolados", 0)),
                    int(data.get("contadores_encolados", 0)),
                    int(data.get("sociedades_encoladas", 0)),
                    int(data.get("errores_count", 0)),
                    (data.get("detalle") or "")[:500]
                )
                await cursor.execute(query, values)
                await conn.commit()
                return cursor.lastrowid
        except Exception as e:
            print(f"[TarjetasRepository] Error al insertar sincronizacion_log: {e}")
            return 0
        finally:
            conn.close()

    async def get_sincronizacion_logs(self, client_id: Optional[int] = None, limit: int = 15) -> List[Dict[str, Any]]:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                query = """
                    SELECT id, origen, fecha_inicio, fecha_fin, duracion_ms,
                           estado, total_encolados, contadores_encolados, sociedades_encoladas,
                           errores_count, detalle, creado_en
                    FROM tn_tarjetavirtual_sincronizacion_logs
                    ORDER BY id DESC
                    LIMIT %s
                """
                await cursor.execute(query, (limit,))
                rows = await cursor.fetchall()
                result = []
                for r in rows:
                    result.append({
                        "id": r["id"],
                        "origen": r["origen"],
                        "fecha_inicio": r["fecha_inicio"].isoformat() if hasattr(r["fecha_inicio"], "isoformat") and r["fecha_inicio"] else str(r["fecha_inicio"]),
                        "fecha_fin": r["fecha_fin"].isoformat() if hasattr(r["fecha_fin"], "isoformat") and r["fecha_fin"] else (str(r["fecha_fin"]) if r["fecha_fin"] else None),
                        "duracion_ms": r["duracion_ms"],
                        "estado": r["estado"],
                        "total_encolados": r["total_encolados"],
                        "contadores_encolados": r["contadores_encolados"],
                        "sociedades_encoladas": r["sociedades_encoladas"],
                        "errores_count": r["errores_count"],
                        "detalle": r["detalle"],
                        "creado_en": r["creado_en"].isoformat() if hasattr(r["creado_en"], "isoformat") and r["creado_en"] else str(r["creado_en"])
                    })
                return result
        finally:
            conn.close()

    async def get_ultima_sincronizacion_log(self, client_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        logs = await self.get_sincronizacion_logs(client_id, limit=1)
        return logs[0] if logs else None


    async def activar_tarjeta_movil(
        self,
        tarjeta_id: int,
        tipo_tarjeta: str,
        fcm_token: Optional[str] = None,
        device_id: Optional[str] = None,
        device_os: Optional[str] = None,
        device_modelo: Optional[str] = None,
        app_version: Optional[str] = None,
        client_id: Optional[int] = None
    ) -> bool:
        tipo_norm = "sociedades" if tipo_tarjeta == "sociedades" else "contadores"
        tabla = "tn_tarjetavirtual_sociedades" if tipo_norm == "sociedades" else "tn_tarjetavirtual_contadores"
        device_id_clean = (device_id or "").strip() or None
        fcm_token_clean = (fcm_token or "").strip() or None
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute("START TRANSACTION")
                try:
                    await cursor.execute(
                        f"SELECT estado FROM {tabla} WHERE id = %s FOR UPDATE",
                        (tarjeta_id,)
                    )
                    fila_actual = await cursor.fetchone() or {}
                    ya_activa = str(fila_actual.get("estado") or "").strip().lower() in ("activa", "activo")

                    # 1. Actualizar estado de la tarjeta a 'Activa' solo si aún no estaba Activa
                    if not ya_activa:
                        if tipo_norm == "sociedades":
                            await cursor.execute(
                                f"""
                                UPDATE {tabla}
                                SET estado = 'Activa',
                                    updated_at = NOW()
                                WHERE id = %s
                                """,
                                (tarjeta_id,)
                            )
                        else:
                            await cursor.execute(
                                f"""
                                UPDATE {tabla}
                                SET estado = 'Activa',
                                    fecha_estado = NOW()
                                WHERE id = %s
                                """,
                                (tarjeta_id,)
                            )

                    # 2. Registrar o actualizar dispositivo satélite en tn_tarjetavirtual_dispositivos
                    mismo_dispositivo_activo = False
                    dispositivos_desactivados = 0
                    if device_id_clean or fcm_token_clean:
                        await cursor.execute(
                            """
                            SELECT id, device_id, fcm_token
                            FROM tn_tarjetavirtual_dispositivos
                            WHERE tarjeta_id = %s
                              AND tipo_tarjeta = %s
                              AND estado = 'activo'
                            """,
                            (tarjeta_id, tipo_norm),
                        )
                        activos_actuales = await cursor.fetchall() or []
                        ids_a_desactivar: List[int] = []
                        for disp in activos_actuales:
                            disp_dev_id = (disp.get("device_id") or "").strip() or None
                            disp_fcm = (disp.get("fcm_token") or "").strip() or None
                            es_mismo = (
                                (device_id_clean is not None and disp_dev_id == device_id_clean)
                                or (device_id_clean is None and fcm_token_clean is not None and disp_fcm == fcm_token_clean)
                            )
                            if es_mismo:
                                mismo_dispositivo_activo = True
                            else:
                                ids_a_desactivar.append(int(disp["id"]))

                        if ids_a_desactivar:
                            dispositivos_desactivados = len(ids_a_desactivar)
                            placeholders = ", ".join(["%s"] * len(ids_a_desactivar))
                            await cursor.execute(
                                f"""
                                UPDATE tn_tarjetavirtual_dispositivos
                                SET estado = 'inactivo',
                                    fecha_ultimo_acceso = NOW()
                                WHERE id IN ({placeholders})
                                """,
                                tuple(ids_a_desactivar),
                            )

                        if device_id_clean:
                            await cursor.execute(
                                """
                                SELECT id FROM tn_tarjetavirtual_dispositivos
                                WHERE tarjeta_id = %s AND tipo_tarjeta = %s AND device_id = %s
                                ORDER BY id DESC
                                LIMIT 1
                                """,
                                (tarjeta_id, tipo_norm, device_id_clean)
                            )
                        else:
                            await cursor.execute(
                                """
                                SELECT id FROM tn_tarjetavirtual_dispositivos
                                WHERE tarjeta_id = %s AND tipo_tarjeta = %s AND fcm_token = %s
                                ORDER BY id DESC
                                LIMIT 1
                                """,
                                (tarjeta_id, tipo_norm, fcm_token_clean)
                            )
                        row = await cursor.fetchone()
                        if row:
                            await cursor.execute(
                                """
                                UPDATE tn_tarjetavirtual_dispositivos
                                SET fcm_token = COALESCE(%s, fcm_token),
                                    device_os = COALESCE(%s, device_os),
                                    device_modelo = COALESCE(%s, device_modelo),
                                    app_version = COALESCE(%s, app_version),
                                    fecha_activacion = CASE WHEN estado = 'inactivo' THEN NOW() ELSE fecha_activacion END,
                                    estado = 'activo',
                                    fecha_ultimo_acceso = NOW()
                                WHERE id = %s
                                """,
                                (fcm_token_clean, device_os, device_modelo, app_version, row["id"])
                            )
                        else:
                            await cursor.execute(
                                """
                                INSERT INTO tn_tarjetavirtual_dispositivos
                                    (client_id, tarjeta_id, tipo_tarjeta, fcm_token, device_id, device_os, device_modelo, app_version, estado, fecha_activacion, fecha_ultimo_acceso)
                                VALUES
                                    (%s, %s, %s, %s, %s, %s, %s, %s, 'activo', NOW(), NOW())
                                """,
                                (client_id or DEFAULT_CLIENT_ID, tarjeta_id, tipo_norm, fcm_token_clean, device_id_clean, device_os, device_modelo, app_version)
                            )

                    # 3. Registrar en historial solo cuando no es sincronización repetida del mismo dispositivo
                    solo_sincronizacion = (
                        ya_activa and mismo_dispositivo_activo and dispositivos_desactivados == 0
                    )
                    if not solo_sincronizacion:
                        desc = f"Activación satisfactoria en dispositivo móvil ({device_os or 'Mobile'} - {device_modelo or 'App'})"
                        await cursor.execute(
                            """
                            INSERT INTO tn_tarjetavirtual_estados_historial
                                (tarjeta_id, tipo_tarjeta, estado, descripcion, fecha, realizado_por)
                            VALUES (%s, %s, 'Activa', %s, NOW(), 'App Móvil')
                            """,
                            (tarjeta_id, tipo_norm, desc)
                        )

                    await conn.commit()
                    return True
                except Exception:
                    await conn.rollback()
                    raise
        finally:
            conn.close()


    async def get_active_or_emitted_tarjetas(
        self,
        tipo_tarjeta: str = "contadores",
        client_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        conn = await get_client_connection(client_id)
        tabla = "tn_tarjetavirtual_sociedades" if tipo_tarjeta == "sociedades" else "tn_tarjetavirtual_contadores"
        doc_col = "nit" if tipo_tarjeta == "sociedades" else "no_documento"
        reg_col = "inscripcion" if tipo_tarjeta == "sociedades" else "no_tarjeta"
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                query = f"""
                    SELECT id, no_expd, {doc_col} AS documento_o_nit, {reg_col} AS matricula_o_inscripcion, estado
                    FROM {tabla}
                    WHERE estado IN ('Activa', 'Emitida')
                    ORDER BY id ASC
                """
                await cursor.execute(query)
                return await cursor.fetchall()
        finally:
            conn.close()

    async def get_tarjeta_by_documento_or_nit(
        self,
        documento_o_nit: str,
        tipo_tarjeta: str = "contadores",
        client_id: Optional[int] = None
    ) -> Optional[Dict[str, Any]]:
        conn = await get_client_connection(client_id)
        tabla = "tn_tarjetavirtual_sociedades" if tipo_tarjeta == "sociedades" else "tn_tarjetavirtual_contadores"
        doc_col = "nit" if tipo_tarjeta == "sociedades" else "no_documento"
        reg_col = "inscripcion" if tipo_tarjeta == "sociedades" else "no_tarjeta"
        doc_limpio = "".join(ch for ch in str(documento_o_nit) if ch.isalnum())
        doc_raiz = documento_o_nit.split("-")[0].strip() if "-" in documento_o_nit else doc_limpio
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                if tipo_tarjeta == "sociedades":
                    query = f"""
                        SELECT id, {doc_col} AS documento_o_nit, {reg_col} AS matricula_o_inscripcion, estado 
                        FROM {tabla} 
                        WHERE {doc_col} = %s 
                           OR REPLACE({doc_col}, '-', '') = %s 
                           OR {doc_col} LIKE %s
                           OR {doc_col} LIKE %s
                        LIMIT 1
                    """
                    patron_guion = f"{doc_raiz}-%"
                    patron_raiz = f"{doc_raiz}%"
                    await cursor.execute(query, (documento_o_nit, doc_limpio, patron_guion, patron_raiz))
                else:
                    query = f"SELECT id, {doc_col} AS documento_o_nit, {reg_col} AS matricula_o_inscripcion, estado FROM {tabla} WHERE {doc_col} = %s LIMIT 1"
                    await cursor.execute(query, (doc_limpio,))
                return await cursor.fetchone()
        finally:
            conn.close()

    async def actualizar_estado_por_novedad_jcc(
        self,
        tarjeta_id: int,
        tipo_tarjeta: str,
        nuevo_estado: str,
        novedad_jcc: str,
        resolucion: Optional[str] = None,
        client_id: Optional[int] = None,
        nuevo_estado_registro: Optional[str] = None
    ) -> bool:
        tabla = "tn_tarjetavirtual_sociedades" if tipo_tarjeta == "sociedades" else "tn_tarjetavirtual_contadores"
        estado_registro_final = nuevo_estado_registro or nuevo_estado
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor() as cursor:
                if tipo_tarjeta == "sociedades":
                    await cursor.execute(
                        f"UPDATE {tabla} SET estado = %s, estado_sociedad = %s, updated_at = NOW() WHERE id = %s",
                        (nuevo_estado, estado_registro_final, tarjeta_id)
                    )
                else:
                    await cursor.execute(
                        f"UPDATE {tabla} SET estado = %s, estado_contador = %s, fecha_estado = NOW() WHERE id = %s",
                        (nuevo_estado, estado_registro_final, tarjeta_id)
                    )
                desc = f"{nuevo_estado} por cambio de estado de registro en MYJCC a {novedad_jcc}"
                if resolucion:
                    desc += f" (Resolución: {resolucion})"
                tipo_norm = "sociedades" if tipo_tarjeta == "sociedades" else "contadores"
                await cursor.execute(
                    """
                    INSERT INTO tn_tarjetavirtual_estados_historial
                        (tarjeta_id, tipo_tarjeta, estado, descripcion, fecha, realizado_por)
                    VALUES (%s, %s, %s, %s, NOW(), 'Sincronización Automática MYJCC')
                    """,
                    (tarjeta_id, tipo_norm, nuevo_estado, desc)
                )
                if nuevo_estado == "Inactiva":
                    await cursor.execute(
                        "UPDATE tn_tarjetavirtual_dispositivos SET estado = 'inactivo' WHERE tarjeta_id = %s AND tipo_tarjeta = %s",
                        (tarjeta_id, tipo_tarjeta)
                    )
                await conn.commit()
                return True
        finally:
            conn.close()

    async def get_reportes_dashboard(
        self,
        fecha_desde: Optional[str] = None,
        fecha_hasta: Optional[str] = None,
        segmento: str = "all",
        tipo_reporte: str = "general",
        estado: Optional[str] = None,
        client_id: Optional[int] = None
    ) -> Dict[str, Any]:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                # 1. Contadores
                where_cont = []
                params_cont = []
                if fecha_desde:
                    where_cont.append("fecha_emision >= %s")
                    params_cont.append(f"{fecha_desde} 00:00:00")
                if fecha_hasta:
                    where_cont.append("fecha_emision <= %s")
                    params_cont.append(f"{fecha_hasta} 23:59:59")
                if estado and estado != "all":
                    where_cont.append("LOWER(estado) = %s")
                    params_cont.append(estado.lower())

                clause_cont = ("WHERE " + " AND ".join(where_cont)) if where_cont else ""
                await cursor.execute(f"""
                    SELECT 
                        COUNT(*) as total,
                        SUM(CASE WHEN LOWER(estado) = 'activa' THEN 1 ELSE 0 END) as activa,
                        SUM(CASE WHEN LOWER(estado) = 'emitida' THEN 1 ELSE 0 END) as emitida,
                        SUM(CASE WHEN LOWER(estado) = 'cancelada' THEN 1 ELSE 0 END) as cancelada,
                        SUM(CASE WHEN LOWER(IFNULL(estado_contador, '')) IN ('activo', 'activa') THEN 1 ELSE 0 END) as reg_activo,
                        SUM(CASE WHEN LOWER(IFNULL(estado_contador, '')) IN ('cancelado', 'cancelada') THEN 1 ELSE 0 END) as reg_cancelada,
                        SUM(CASE WHEN LOWER(IFNULL(estado_contador, '')) IN ('fallecido', 'fallecida') THEN 1 ELSE 0 END) as reg_fallecido,
                        DATE_FORMAT(MAX(fecha_emision), '%%d/%%m/%%Y %%h:%%i %%p') as ultima_fecha
                    FROM tn_tarjetavirtual_contadores
                    {clause_cont}
                """, tuple(params_cont))
                cont = await cursor.fetchone() or {}

                # 2. Sociedades
                where_soc = []
                params_soc = []
                if fecha_desde:
                    where_soc.append("fecha_emision >= %s")
                    params_soc.append(f"{fecha_desde} 00:00:00")
                if fecha_hasta:
                    where_soc.append("fecha_emision <= %s")
                    params_soc.append(f"{fecha_hasta} 23:59:59")
                if estado and estado != "all":
                    where_soc.append("LOWER(estado) = %s")
                    params_soc.append(estado.lower())

                clause_soc = ("WHERE " + " AND ".join(where_soc)) if where_soc else ""
                await cursor.execute(f"""
                    SELECT 
                        COUNT(*) as total,
                        SUM(CASE WHEN LOWER(estado) = 'activa' THEN 1 ELSE 0 END) as activa,
                        SUM(CASE WHEN LOWER(estado) = 'emitida' THEN 1 ELSE 0 END) as emitida,
                        SUM(CASE WHEN LOWER(estado) = 'cancelada' THEN 1 ELSE 0 END) as cancelada,
                        SUM(CASE WHEN LOWER(IFNULL(estado_sociedad, '')) IN ('activo', 'activa') THEN 1 ELSE 0 END) as reg_activo,
                        SUM(CASE WHEN LOWER(IFNULL(estado_sociedad, '')) IN ('cancelado', 'cancelada') THEN 1 ELSE 0 END) as reg_cancelada,
                        0 as reg_fallecido,
                        DATE_FORMAT(MAX(fecha_emision), '%%d/%%m/%%Y %%h:%%i %%p') as ultima_fecha
                    FROM tn_tarjetavirtual_sociedades
                    {clause_soc}
                """, tuple(params_soc))
                soc = await cursor.fetchone() or {}

                # 3. Notificaciones
                where_notif = []
                params_notif = []
                if fecha_desde:
                    where_notif.append("fecha_creacion >= %s")
                    params_notif.append(f"{fecha_desde} 00:00:00")
                if fecha_hasta:
                    where_notif.append("fecha_creacion <= %s")
                    params_notif.append(f"{fecha_hasta} 23:59:59")
                if estado and estado != "all":
                    where_notif.append("LOWER(estado) = %s")
                    params_notif.append(estado.lower())

                clause_notif = ("WHERE " + " AND ".join(where_notif)) if where_notif else ""
                await cursor.execute(f"""
                    SELECT 
                        COUNT(*) as total,
                        SUM(CASE WHEN LOWER(canal) = 'push' THEN 1 ELSE 0 END) as push,
                        SUM(CASE WHEN LOWER(canal) LIKE '%%alerta%%' OR LOWER(canal) = 'estandar' THEN 1 ELSE 0 END) as estandar,
                        SUM(CASE WHEN LOWER(canal) = 'interna' THEN 1 ELSE 0 END) as interna,
                        SUM(CASE WHEN LOWER(estado) IN ('entregada', 'enviado', 'activa') THEN 1 ELSE 0 END) as entregada,
                        SUM(CASE WHEN LOWER(estado) = 'programada' THEN 1 ELSE 0 END) as programada,
                        SUM(CASE WHEN LOWER(estado) = 'fallida' THEN 1 ELSE 0 END) as fallida,
                        DATE_FORMAT(MAX(fecha_creacion), '%%d/%%m/%%Y %%h:%%i %%p') as ultima_fecha
                    FROM tn_tarjetavirtual_notificaciones
                    {clause_notif}
                """, tuple(params_notif))
                notif = await cursor.fetchone() or {}

                c_tot = int(cont.get("total") or 0)
                s_tot = int(soc.get("total") or 0)
                cards_total = c_tot + s_tot

                # Filtrado por segmento
                if segmento == "accountants":
                    c_act = int(cont.get("activa") or 0)
                    c_emi = int(cont.get("emitida") or 0)
                    c_can = int(cont.get("cancelada") or 0)
                    r_act = int(cont.get("reg_activo") or 0)
                    r_can = int(cont.get("reg_cancelada") or 0)
                    r_fal = int(cont.get("reg_fallecido") or 0)
                    total_segmento = c_tot
                elif segmento == "companies":
                    c_act = int(soc.get("activa") or 0)
                    c_emi = int(soc.get("emitida") or 0)
                    c_can = int(soc.get("cancelada") or 0)
                    r_act = int(soc.get("reg_activo") or 0)
                    r_can = int(soc.get("reg_cancelada") or 0)
                    r_fal = 0
                    total_segmento = s_tot
                else:
                    c_act = int(cont.get("activa") or 0) + int(soc.get("activa") or 0)
                    c_emi = int(cont.get("emitida") or 0) + int(soc.get("emitida") or 0)
                    c_can = int(cont.get("cancelada") or 0) + int(soc.get("cancelada") or 0)
                    r_act = int(cont.get("reg_activo") or 0) + int(soc.get("reg_activo") or 0)
                    r_can = int(cont.get("reg_cancelada") or 0) + int(soc.get("reg_cancelada") or 0)
                    r_fal = int(cont.get("reg_fallecido") or 0)
                    total_segmento = cards_total

                n_tot = int(notif.get("total") or 0)
                n_push = int(notif.get("push") or 0)
                n_est = int(notif.get("estandar") or 0)
                n_int = int(notif.get("interna") or 0)
                n_ent = int(notif.get("entregada") or 0)
                n_noent = n_tot - n_ent

                pct_cont = round((c_tot / cards_total * 100), 1) if cards_total > 0 else 0.0
                pct_soc = round((s_tot / cards_total * 100), 1) if cards_total > 0 else 0.0

                consolidado = [
                    {
                        "scope": "cards",
                        "modulo": "Tarjetas digitales",
                        "segmento": "Contadores",
                        "total": c_tot,
                        "activos": int(cont.get("activa") or 0),
                        "emitidos": int(cont.get("emitida") or 0),
                        "ultima_actualizacion": cont.get("ultima_fecha") or "Al día"
                    },
                    {
                        "scope": "cards",
                        "modulo": "Tarjetas digitales",
                        "segmento": "Sociedades",
                        "total": s_tot,
                        "activos": int(soc.get("activa") or 0),
                        "emitidos": int(soc.get("emitida") or 0),
                        "ultima_actualizacion": soc.get("ultima_fecha") or "Al día"
                    },
                    {
                        "scope": "notifications",
                        "modulo": "Notificaciones",
                        "segmento": "Todos",
                        "total": n_tot,
                        "activos": n_ent,
                        "emitidos": n_noent,
                        "ultima_actualizacion": notif.get("ultima_fecha") or "Al día"
                    }
                ]

                return {
                    "cards": {
                        "total": total_segmento,
                        "activa": c_act,
                        "emitida": c_emi,
                        "cancelada": c_can,
                        "fallecido": r_fal,
                        "registro_activo": r_act,
                        "registro_cancelada": r_can,
                        "registro_fallecido": r_fal,
                        "tarjeta_activa": c_act,
                        "tarjeta_cancelada": c_can,
                        "tarjeta_emitida": c_emi,
                        "contadores_total": c_tot,
                        "contadores_pct": pct_cont,
                        "sociedades_total": s_tot,
                        "sociedades_pct": pct_soc
                    },
                    "notifications": {
                        "total": n_tot,
                        "push": n_push,
                        "estandar": n_est,
                        "interna": n_int,
                        "entregada": n_ent,
                        "no_entregada": n_noent
                    },
                    "consolidado": consolidado
                }
        finally:
            conn.close()


    async def get_titular_otp(
        self,
        documento_o_expediente: str,
        tipo_tarjeta: str = "contadores",
        client_id: Optional[int] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Consulta los datos del titular para el flujo de emisión y validación de OTP.
        Busca por número de documento, expediente o número de matrícula/tarjeta.
        """
        conn = await get_client_connection(client_id)
        term = str(documento_o_expediente).strip()
        term_limpio = "".join(ch for ch in term if ch.isalnum())

        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                if tipo_tarjeta == "sociedades":
                    query = """
                        SELECT 
                            tts.id,
                            tts.nit AS documento,
                            tts.inscripcion AS matricula,
                            tts.no_expd AS expediente,
                            tts.razon_social AS nombres,
                            '' AS primer_apellido,
                            '' AS segundo_apellido,
                            tts.correo,
                            tts.estado,
                            tts.hash_sha256 AS token
                        FROM tn_tarjetavirtual_sociedades tts
                        WHERE tts.nit = %s 
                           OR REPLACE(tts.nit, '-', '') = %s
                           OR CAST(tts.no_expd AS CHAR) = %s
                           OR tts.inscripcion = %s
                        ORDER BY tts.id DESC
                        LIMIT 1
                    """
                    await cursor.execute(query, (term, term_limpio, term, term))
                else:
                    query = """
                        SELECT 
                            ttc.id,
                            ttc.no_documento AS documento,
                            ttc.no_tarjeta AS matricula,
                            ttc.no_expd AS expediente,
                            ttc.nombres,
                            ttc.primer_apellido,
                            ttc.segundo_apellido,
                            ttc.correo,
                            ttc.estado,
                            ttc.hash_sha256 AS token
                        FROM tn_tarjetavirtual_contadores ttc
                        WHERE ttc.no_documento = %s
                           OR CAST(ttc.no_expd AS CHAR) = %s
                           OR ttc.no_tarjeta = %s
                        ORDER BY ttc.id DESC
                        LIMIT 1
                    """
                    await cursor.execute(query, (term_limpio, term, term))
                
                return await cursor.fetchone()
        finally:
            conn.close()

    async def registrar_lectura(
        self,
        documento_consultado: str,
        documento_consultor: Optional[str] = None,
        origen: str = "Dispositivo móvil",
        ip: Optional[str] = None,
        client_id: Optional[int] = None,
        id_lectura: Optional[str] = None,
        fecha_lectura: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Registra un evento de lectura QR en el historial (HU: Gestión de Registro y Consulta de Auditoría).
        Soporta sincronización asincrónica offline e idempotencia mediante id_lectura (UUID).
        """
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                # 1. Validación de idempotencia si viene id_lectura
                clean_id_lectura = str(id_lectura).strip() if id_lectura else None
                if clean_id_lectura:
                    await cursor.execute(
                        """
                        SELECT id, id_lectura, documento_consultado, documento_consultor, origen, ip,
                               DATE_FORMAT(fecha, '%%Y-%%m-%%d %%H:%%i:%%s') AS fecha,
                               DATE_FORMAT(fecha_sincronizacion, '%%Y-%%m-%%d %%H:%%i:%%s') AS fecha_sincronizacion
                        FROM tn_tarjetavirtual_lecturas_historial
                        WHERE id_lectura = %s
                        LIMIT 1
                        """,
                        (clean_id_lectura,)
                    )
                    existente = await cursor.fetchone()
                    if existente:
                        return {
                            "id": existente["id"],
                            "id_lectura": existente["id_lectura"],
                            "documento_consultado": existente["documento_consultado"],
                            "documento_consultor": existente.get("documento_consultor"),
                            "origen": existente["origen"],
                            "ip": existente.get("ip"),
                            "fecha": existente["fecha"],
                            "fecha_sincronizacion": existente.get("fecha_sincronizacion"),
                            "ya_registrado": True
                        }

                doc_real = str(documento_consultado).strip()
                # Si el documento parece un hash SHA-256 (>= 32 chars), resolver la cédula o NIT real
                if len(doc_real) >= 32 and not doc_real.isdigit():
                    await cursor.execute(
                        """
                        SELECT no_documento AS doc FROM tn_tarjetavirtual_contadores WHERE hash_sha256 = %s OR token_verificacion = %s
                        UNION
                        SELECT nit AS doc FROM tn_tarjetavirtual_sociedades WHERE hash_sha256 = %s OR token_verificacion = %s
                        LIMIT 1
                        """,
                        (doc_real, doc_real, doc_real, doc_real)
                    )
                    found = await cursor.fetchone()
                    if found and found.get("doc"):
                        doc_real = str(found["doc"])

                # 2. Normalización de fecha real de escaneo (offline) vs sincronización (online)
                fecha_evento = None
                if fecha_lectura and str(fecha_lectura).strip():
                    raw_f = str(fecha_lectura).strip()
                    import re
                    m = re.match(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})", raw_f)
                    if m:
                        fecha_evento = f"{m.group(1)} {m.group(2)}"

                if not fecha_evento:
                    fecha_evento = datetime.now(COLOMBIA_TZ).strftime("%Y-%m-%d %H:%M:%S")

                fecha_sinc = datetime.now(COLOMBIA_TZ).strftime("%Y-%m-%d %H:%M:%S")

                # 3. Inserción atómica con id_lectura y ambas marcas temporales
                await cursor.execute(
                    """
                    INSERT INTO tn_tarjetavirtual_lecturas_historial (
                        id_lectura,
                        documento_consultado,
                        documento_consultor,
                        origen,
                        ip,
                        fecha,
                        fecha_sincronizacion
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """,
                    (clean_id_lectura, doc_real, documento_consultor, origen, ip, fecha_evento, fecha_sinc)
                )
                await conn.commit()
                nuevo_id = cursor.lastrowid
                return {
                    "id": nuevo_id,
                    "id_lectura": clean_id_lectura,
                    "documento_consultado": doc_real,
                    "documento_consultor": documento_consultor,
                    "origen": origen,
                    "ip": ip,
                    "fecha": fecha_evento,
                    "fecha_sincronizacion": fecha_sinc,
                    "ya_registrado": False
                }
        finally:
            conn.close()

    async def get_historial_lecturas_usuario(
        self,
        documento: str,
        filtro: str = "me_consultaron",
        limit: int = 20,
        offset: int = 0,
        client_id: Optional[int] = None
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Consulta el historial de lecturas diferenciando 'me_consultaron' vs 'mis_consultas' (App Móvil)."""
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                campo_filtro = "documento_consultor" if filtro == "mis_consultas" else "documento_consultado"
                
                # 1. Total de registros
                await cursor.execute(
                    f"SELECT COUNT(*) AS total FROM tn_tarjetavirtual_lecturas_historial WHERE {campo_filtro} = %s",
                    (documento,)
                )
                row_total = await cursor.fetchone()
                total = row_total["total"] if row_total else 0

                # 2. Registros paginados
                await cursor.execute(
                    f"""
                    SELECT
                        id,
                        documento_consultado,
                        documento_consultor,
                        origen,
                        ip,
                        DATE_FORMAT(fecha, '%%Y-%%m-%%d %%H:%%i:%%s') AS fecha
                    FROM tn_tarjetavirtual_lecturas_historial
                    WHERE {campo_filtro} = %s
                    ORDER BY fecha DESC
                    LIMIT %s OFFSET %s
                    """,
                    (documento, limit, offset)
                )
                filas = await cursor.fetchall()

                items = []
                for f in filas:
                    items.append({
                        "id": f["id"],
                        "id_lectura": f.get("id_lectura"),
                        "documento_consultado": f["documento_consultado"],
                        "documento_consultor": f.get("documento_consultor"),
                        "origen": f["origen"],
                        "fecha": f["fecha"],
                        "fecha_sincronizacion": f.get("fecha_sincronizacion"),
                        "ip": f.get("ip")
                    })

                return items, total
        finally:
            conn.close()

    async def obtener_o_asignar_consecutivo_activacion(
        self,
        tarjeta_id: int,
        tipo_tarjeta: str = "contadores",
        client_id: Optional[int] = None
    ) -> int:
        tabla = "tn_tarjetavirtual_sociedades" if tipo_tarjeta == "sociedades" else "tn_tarjetavirtual_contadores"
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                # 1. Verificar si ya tiene consecutivo asignado
                await cursor.execute(
                    f"SELECT consecutivo_soporte_activacion FROM {tabla} WHERE id = %s",
                    (tarjeta_id,)
                )
                row = await cursor.fetchone()
                val = row.get("consecutivo_soporte_activacion") if isinstance(row, dict) else (row[0] if row else None)
                if val:
                    return int(val)

                # 2. Asignar nuevo consecutivo global = MAX(consecutivo_soporte_activacion) + 1 entre todas las tarjetas
                await cursor.execute(
                    """
                    SELECT GREATEST(
                        IFNULL((SELECT MAX(consecutivo_soporte_activacion) FROM tn_tarjetavirtual_contadores), 0),
                        IFNULL((SELECT MAX(consecutivo_soporte_activacion) FROM tn_tarjetavirtual_sociedades), 0)
                    ) + 1 AS siguiente
                    """
                )
                res_max = await cursor.fetchone()
                max_val = res_max.get("siguiente") if isinstance(res_max, dict) else (res_max[0] if res_max else 1)
                siguiente = int(max_val) if max_val else 1

                await cursor.execute(
                    f"UPDATE {tabla} SET consecutivo_soporte_activacion = %s WHERE id = %s",
                    (siguiente, tarjeta_id)
                )
                await conn.commit()
                return siguiente
        finally:
            conn.close()

    async def listar_plantillas_activacion(
        self,
        tipo_tarjeta: str = "contadores",
        page: int = 1,
        page_size: int = 5,
        client_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        tipo_norm = "sociedades" if "sociedad" in str(tipo_tarjeta or "").lower() else "contadores"
        page = max(1, int(page or 1))
        page_size = min(max(1, int(page_size or 5)), 100)
        offset = (page - 1) * page_size

        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    "SELECT COUNT(*) AS total FROM tn_tarjetavirtual_plantillas_activacion WHERE tipo_tarjeta = %s",
                    (tipo_norm,),
                )
                row_total = await cursor.fetchone()
                total = int(row_total["total"]) if row_total and row_total.get("total") else 0
                total_pages = math.ceil(total / page_size) if total > 0 else 1

                await cursor.execute(
                    """
                    SELECT
                        id,
                        tipo_tarjeta,
                        titulo,
                        nombre_archivo,
                        tamano_bytes,
                        estado,
                        usuario,
                        DATE_FORMAT(fecha_modificacion, '%%Y-%%m-%%d %%H:%%i:%%s') AS fecha_modificacion
                    FROM tn_tarjetavirtual_plantillas_activacion
                    WHERE tipo_tarjeta = %s
                    ORDER BY fecha_modificacion DESC, id DESC
                    LIMIT %s OFFSET %s
                    """,
                    (tipo_norm, page_size, offset),
                )
                rows = await cursor.fetchall() or []
                return {
                    "data": rows,
                    "total": total,
                    "page": page,
                    "page_size": page_size,
                    "total_pages": total_pages,
                }
        finally:
            conn.close()

    @staticmethod
    def _decode_docx_blob(raw_val: Any) -> bytes:
        import base64
        if not raw_val:
            return b""
        if isinstance(raw_val, bytes):
            if raw_val.startswith(b"PK\x03\x04"):
                return raw_val
            try:
                return base64.b64decode(raw_val)
            except Exception:
                return raw_val
        if isinstance(raw_val, str):
            try:
                return base64.b64decode(raw_val)
            except Exception:
                return raw_val.encode("utf-8")
        return b""

    async def obtener_plantilla_activacion_activa(
        self,
        tipo_tarjeta: str = "contadores",
        client_id: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        tipo_norm = "sociedades" if "sociedad" in str(tipo_tarjeta or "").lower() else "contadores"
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    """
                    SELECT
                        id,
                        tipo_tarjeta,
                        titulo,
                        nombre_archivo,
                        tamano_bytes,
                        contenido_docx,
                        estado,
                        usuario,
                        DATE_FORMAT(fecha_modificacion, '%%Y-%%m-%%d %%H:%%i:%%s') AS fecha_modificacion
                    FROM tn_tarjetavirtual_plantillas_activacion
                    WHERE tipo_tarjeta = %s AND estado = 'Activa'
                    ORDER BY fecha_modificacion DESC, id DESC
                    LIMIT 1
                    """,
                    (tipo_norm,),
                )
                row = await cursor.fetchone()
                if row and "contenido_docx" in row:
                    row["contenido_docx"] = self._decode_docx_blob(row["contenido_docx"])
                return row
        except Exception as e:
            print(f"[TarjetasRepository] Advertencia consultando plantilla activa ({tipo_norm}): {e}")
            return None
        finally:
            conn.close()

    async def obtener_plantilla_activacion_por_id(
        self,
        plantilla_id: int,
        client_id: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    """
                    SELECT
                        id,
                        tipo_tarjeta,
                        titulo,
                        nombre_archivo,
                        tamano_bytes,
                        contenido_docx,
                        estado,
                        usuario,
                        DATE_FORMAT(fecha_modificacion, '%%Y-%%m-%%d %%H:%%i:%%s') AS fecha_modificacion
                    FROM tn_tarjetavirtual_plantillas_activacion
                    WHERE id = %s
                    LIMIT 1
                    """,
                    (plantilla_id,),
                )
                row = await cursor.fetchone()
                if row and "contenido_docx" in row:
                    row["contenido_docx"] = self._decode_docx_blob(row["contenido_docx"])
                return row
        finally:
            conn.close()

    async def guardar_plantilla_activacion(
        self,
        tipo_tarjeta: str,
        titulo: str,
        nombre_archivo: str,
        tamano_bytes: int,
        contenido_docx: bytes,
        usuario: str = "admin",
        client_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        import base64
        tipo_norm = "sociedades" if "sociedad" in str(tipo_tarjeta or "").lower() else "contadores"
        fecha_ahora = datetime.now(COLOMBIA_TZ).strftime("%Y-%m-%d %H:%M:%S")
        docx_b64 = base64.b64encode(contenido_docx).decode("ascii") if isinstance(contenido_docx, bytes) else str(contenido_docx)
        conn = await get_client_connection(client_id)
        try:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    """
                    UPDATE tn_tarjetavirtual_plantillas_activacion
                    SET estado = 'Inactiva'
                    WHERE tipo_tarjeta = %s AND estado = 'Activa'
                    """,
                    (tipo_norm,),
                )
                await cursor.execute(
                    """
                    INSERT INTO tn_tarjetavirtual_plantillas_activacion
                        (tipo_tarjeta, titulo, nombre_archivo, tamano_bytes, contenido_docx, estado, usuario, fecha_modificacion)
                    VALUES (%s, %s, %s, %s, %s, 'Activa', %s, %s)
                    """,
                    (
                        tipo_norm,
                        titulo.strip(),
                        nombre_archivo.strip(),
                        int(tamano_bytes),
                        docx_b64,
                        usuario.strip() or "admin",
                        fecha_ahora,
                    ),
                )
                nuevo_id = cursor.lastrowid
                await conn.commit()
                return {
                    "id": nuevo_id,
                    "tipo_tarjeta": tipo_norm,
                    "titulo": titulo.strip(),
                    "nombre_archivo": nombre_archivo.strip(),
                    "tamano_bytes": int(tamano_bytes),
                    "estado": "Activa",
                    "usuario": usuario.strip() or "admin",
                    "fecha_modificacion": fecha_ahora,
                }
        finally:
            conn.close()

