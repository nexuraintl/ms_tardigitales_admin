-- ============================================================================
-- Migración: Separación de historial por tipo_tarjeta (contadores / sociedades)
-- Tabla: tn_tarjetavirtual_estados_historial
-- Fecha: 2026-12-27
-- ============================================================================
-- Orden recomendado de despliegue:
--   1. Ejecutar este script en QA / Preproducción y verificar la consulta final.
--   2. Desplegar ms_tardigitales_user y ms_tardigitales_admin.
--   (El código nuevo ya escribe tipo_tarjeta en todas las inserciones y tolera
--    filas con tipo_tarjeta IS NULL mientras se resuelven casos ambiguos).
-- ============================================================================

-- 1. Agregar columna tipo_tarjeta e índice compuesto
ALTER TABLE tn_tarjetavirtual_estados_historial
    ADD COLUMN tipo_tarjeta VARCHAR(50) NULL AFTER tarjeta_id,
    ADD KEY idx_estados_historial_tipo (tipo_tarjeta, tarjeta_id);

-- 2. Backfill: registros cuyo tarjeta_id existe SOLO en contadores
UPDATE tn_tarjetavirtual_estados_historial teh
SET teh.tipo_tarjeta = 'contadores'
WHERE teh.tipo_tarjeta IS NULL
  AND EXISTS (
      SELECT 1 FROM tn_tarjetavirtual_contadores ttc WHERE ttc.id = teh.tarjeta_id
  )
  AND NOT EXISTS (
      SELECT 1 FROM tn_tarjetavirtual_sociedades tts WHERE tts.id = teh.tarjeta_id
  );

-- 3. Backfill: registros cuyo tarjeta_id existe SOLO en sociedades
UPDATE tn_tarjetavirtual_estados_historial teh
SET teh.tipo_tarjeta = 'sociedades'
WHERE teh.tipo_tarjeta IS NULL
  AND EXISTS (
      SELECT 1 FROM tn_tarjetavirtual_sociedades tts WHERE tts.id = teh.tarjeta_id
  )
  AND NOT EXISTS (
      SELECT 1 FROM tn_tarjetavirtual_contadores ttc WHERE ttc.id = teh.tarjeta_id
  );

-- 4. Backfill para IDs que existen en ambas tablas: cruzar con dispositivos por device_id
UPDATE tn_tarjetavirtual_estados_historial teh
INNER JOIN tn_tarjetavirtual_dispositivos d
    ON d.tarjeta_id = teh.tarjeta_id
   AND d.device_id IS NOT NULL
   AND d.device_id <> ''
   AND teh.descripcion LIKE CONCAT('%', d.device_id, '%')
SET teh.tipo_tarjeta = d.tipo_tarjeta
WHERE teh.tipo_tarjeta IS NULL;

-- 5. Backfill por fecha_emision contra contadores (hora igual o desfase -5h UTC/Colombia)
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

-- 6. Backfill por fecha_emision contra sociedades (hora igual o desfase -5h UTC/Colombia)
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

-- 7. Backfill de eventos 'Activa' por fecha_activacion contra dispositivos (hora igual o desfase -5h)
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

-- 8. Verificación: revisar si quedaron registros pendientes por clasificar
SELECT
    CASE WHEN ttc.id IS NULL AND tts.id IS NULL THEN 'HUERFANO' ELSE 'PENDIENTE_AMBIGUO' END AS tipo,
    COUNT(*) AS total
FROM tn_tarjetavirtual_estados_historial teh
LEFT JOIN tn_tarjetavirtual_contadores ttc ON ttc.id = teh.tarjeta_id
LEFT JOIN tn_tarjetavirtual_sociedades tts ON tts.id = teh.tarjeta_id
WHERE teh.tipo_tarjeta IS NULL
GROUP BY tipo;
