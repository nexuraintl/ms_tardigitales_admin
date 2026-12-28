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

-- 5. Verificación: revisar si quedaron registros ambiguos pendientes por clasificar
SELECT id, tarjeta_id, tipo_tarjeta, estado, descripcion, fecha, realizado_por
FROM tn_tarjetavirtual_estados_historial
WHERE tipo_tarjeta IS NULL
ORDER BY tarjeta_id, id;
