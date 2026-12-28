-- ============================================================================
-- Script SQL de hallazgos para Producción — Tarjetas Digitales JCC
-- Fecha: 2026-12-28
-- Seguro / Idempotente: valida existencia antes de aplicar ALTER TABLE.
-- ============================================================================
-- Contenido:
--   1. tn_tarjetavirtual_configuracion_branding: asegurar PRIMARY KEY y
--      AUTO_INCREMENT en `id` (evita Error 1364 al guardar nuevas versiones).
--   2. tn_tarjetavirtual_estados_historial: agregar `tipo_tarjeta` + índice
--      y clasificar registros históricos (contadores vs sociedades).
--   3. Consultas finales de verificación.
-- ============================================================================


-- ============================================================================
-- HALLAZGO 1: PRIMARY KEY y AUTO_INCREMENT en tn_tarjetavirtual_configuracion_branding
-- ============================================================================

-- 1.1 Agregar PRIMARY KEY (id) solo si la tabla no tiene PRIMARY KEY
SET @has_pk_branding = (
    SELECT COUNT(*)
    FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'tn_tarjetavirtual_configuracion_branding'
      AND CONSTRAINT_TYPE = 'PRIMARY KEY'
);

SET @sql_pk_branding = IF(
    @has_pk_branding = 0,
    'ALTER TABLE tn_tarjetavirtual_configuracion_branding ADD PRIMARY KEY (id)',
    'SELECT "PRIMARY KEY ya existe en tn_tarjetavirtual_configuracion_branding" AS info'
);
PREPARE stmt_pk_branding FROM @sql_pk_branding;
EXECUTE stmt_pk_branding;
DEALLOCATE PREPARE stmt_pk_branding;

-- 1.2 Asegurar AUTO_INCREMENT en `id`
SET @has_ai_branding = (
    SELECT COUNT(*)
    FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'tn_tarjetavirtual_configuracion_branding'
      AND COLUMN_NAME = 'id'
      AND EXTRA LIKE '%auto_increment%'
);

SET @sql_ai_branding = IF(
    @has_ai_branding = 0,
    'ALTER TABLE tn_tarjetavirtual_configuracion_branding MODIFY COLUMN id INT(10) UNSIGNED NOT NULL AUTO_INCREMENT',
    'SELECT "AUTO_INCREMENT ya existe en tn_tarjetavirtual_configuracion_branding.id" AS info'
);
PREPARE stmt_ai_branding FROM @sql_ai_branding;
EXECUTE stmt_ai_branding;
DEALLOCATE PREPARE stmt_ai_branding;


-- ============================================================================
-- HALLAZGO 2: Separación de historial por tipo_tarjeta (contadores / sociedades)
-- ============================================================================

-- 2.1 Agregar columna tipo_tarjeta solo si no existe
SET @has_col_tipo = (
    SELECT COUNT(*)
    FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'tn_tarjetavirtual_estados_historial'
      AND COLUMN_NAME = 'tipo_tarjeta'
);

SET @sql_col_tipo = IF(
    @has_col_tipo = 0,
    'ALTER TABLE tn_tarjetavirtual_estados_historial ADD COLUMN tipo_tarjeta VARCHAR(50) NULL AFTER tarjeta_id',
    'SELECT "Columna tipo_tarjeta ya existe en tn_tarjetavirtual_estados_historial" AS info'
);
PREPARE stmt_col_tipo FROM @sql_col_tipo;
EXECUTE stmt_col_tipo;
DEALLOCATE PREPARE stmt_col_tipo;

-- 2.2 Agregar índice compuesto (tipo_tarjeta, tarjeta_id) solo si no existe
SET @has_idx_tipo = (
    SELECT COUNT(*)
    FROM INFORMATION_SCHEMA.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'tn_tarjetavirtual_estados_historial'
      AND INDEX_NAME = 'idx_estados_historial_tipo'
);

SET @sql_idx_tipo = IF(
    @has_idx_tipo = 0,
    'ALTER TABLE tn_tarjetavirtual_estados_historial ADD KEY idx_estados_historial_tipo (tipo_tarjeta, tarjeta_id)',
    'SELECT "Indice idx_estados_historial_tipo ya existe" AS info'
);
PREPARE stmt_idx_tipo FROM @sql_idx_tipo;
EXECUTE stmt_idx_tipo;
DEALLOCATE PREPARE stmt_idx_tipo;

-- 2.3 Backfill: registros cuyo tarjeta_id existe SOLO en contadores
UPDATE tn_tarjetavirtual_estados_historial teh
SET teh.tipo_tarjeta = 'contadores'
WHERE teh.tipo_tarjeta IS NULL
  AND EXISTS (
      SELECT 1 FROM tn_tarjetavirtual_contadores ttc WHERE ttc.id = teh.tarjeta_id
  )
  AND NOT EXISTS (
      SELECT 1 FROM tn_tarjetavirtual_sociedades tts WHERE tts.id = teh.tarjeta_id
  );

-- 2.4 Backfill: registros cuyo tarjeta_id existe SOLO en sociedades
UPDATE tn_tarjetavirtual_estados_historial teh
SET teh.tipo_tarjeta = 'sociedades'
WHERE teh.tipo_tarjeta IS NULL
  AND EXISTS (
      SELECT 1 FROM tn_tarjetavirtual_sociedades tts WHERE tts.id = teh.tarjeta_id
  )
  AND NOT EXISTS (
      SELECT 1 FROM tn_tarjetavirtual_contadores ttc WHERE ttc.id = teh.tarjeta_id
  );

-- 2.5 Backfill para IDs en ambas tablas: cruzar con dispositivos por device_id
UPDATE tn_tarjetavirtual_estados_historial teh
INNER JOIN tn_tarjetavirtual_dispositivos d
    ON d.tarjeta_id = teh.tarjeta_id
   AND d.device_id IS NOT NULL
   AND d.device_id <> ''
   AND teh.descripcion LIKE CONCAT('%', d.device_id, '%')
SET teh.tipo_tarjeta = d.tipo_tarjeta
WHERE teh.tipo_tarjeta IS NULL;

-- 2.6 Backfill por fecha_emision contra contadores (hora igual o desfase -5h UTC/Colombia)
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
  AND tts.id IS NULL;

-- 2.7 Backfill por fecha_emision contra sociedades (hora igual o desfase -5h UTC/Colombia)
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
  AND ttc.id IS NULL;

-- 2.8 Backfill de eventos 'Activa' por fecha_activacion contra dispositivos (hora igual o desfase -5h)
UPDATE tn_tarjetavirtual_estados_historial teh
INNER JOIN tn_tarjetavirtual_dispositivos d
    ON d.tarjeta_id = teh.tarjeta_id
   AND (
       ABS(TIMESTAMPDIFF(SECOND, teh.fecha, d.fecha_activacion)) <= 5
       OR ABS(TIMESTAMPDIFF(SECOND, teh.fecha, DATE_SUB(d.fecha_activacion, INTERVAL 5 HOUR))) <= 5
   )
SET teh.tipo_tarjeta = d.tipo_tarjeta
WHERE teh.tipo_tarjeta IS NULL
  AND teh.estado = 'Activa';


-- ============================================================================
-- VERIFICACIÓN FINAL
-- ============================================================================

-- Verificar estado de `id` en tn_tarjetavirtual_configuracion_branding
SHOW COLUMNS FROM tn_tarjetavirtual_configuracion_branding LIKE 'id';

-- Verificar resumen de clasificación en tn_tarjetavirtual_estados_historial
SELECT
    COALESCE(teh.tipo_tarjeta,
        CASE WHEN ttc.id IS NULL AND tts.id IS NULL THEN 'NULL_HUERFANO' ELSE 'NULL_AMBIGUO' END
    ) AS estado_clasificacion,
    COUNT(*) AS total
FROM tn_tarjetavirtual_estados_historial teh
LEFT JOIN tn_tarjetavirtual_contadores ttc ON ttc.id = teh.tarjeta_id
LEFT JOIN tn_tarjetavirtual_sociedades tts ON tts.id = teh.tarjeta_id
GROUP BY estado_clasificacion;
