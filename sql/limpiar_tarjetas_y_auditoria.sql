-- =====================================================================
-- Script de Limpieza: Tarjetas, Certificados, Lotes, Historial y Auditoría
-- Base de datos: producto9_base
-- =====================================================================
-- NOTA: Este script preserva intactas las tablas de configuración:
-- - tn_tarjetavirtual_config
-- - tn_tarjetavirtual_configuracion_branding
-- - tn_tarjetavirtual_configuracion_institucional
-- - tn_tarjetavirtual_config_colas
-- - tn_tarjetavirtual_config_columnas_filtro_tarjetas
-- - tn_tarjetavirtual_config_validador
-- - tn_tarjetavirtual_plantillas_activacion
-- =====================================================================

SET FOREIGN_KEY_CHECKS = 0;

-- 1. Limpieza de tarjetas, dispositivos, lecturas QR e historiales
TRUNCATE TABLE tn_tarjetavirtual_dispositivos;
TRUNCATE TABLE tn_tarjetavirtual_lecturas_historial;
TRUNCATE TABLE tn_tarjetavirtual_actualizaciones_historial;
TRUNCATE TABLE tn_tarjetavirtual_estados_historial;
TRUNCATE TABLE tn_tarjetavirtual_contadores;
TRUNCATE TABLE tn_tarjetavirtual_sociedades;

-- 2. Limpieza de certificados expedidos
TRUNCATE TABLE tn_tarjetavirtual_certificados_expedidos;

-- 3. Limpieza de lotes de emisión masiva y sus ítems de cola
TRUNCATE TABLE tn_tarjetavirtual_emision_lote_items;
TRUNCATE TABLE tn_tarjetavirtual_emision_lotes;

-- 4. Limpieza de registros de auditoría y logs de sincronización
TRUNCATE TABLE tn_tarjetavirtual_auditoria_api;
TRUNCATE TABLE tn_tarjetavirtual_sincronizacion_logs;

-- 5. Limpieza de historial de notificaciones
TRUNCATE TABLE tn_tarjetavirtual_notificaciones;

SET FOREIGN_KEY_CHECKS = 1;

-- Verificación de registros restantes (debe dar 0 en todas)
SELECT 'tn_tarjetavirtual_dispositivos' AS tabla, COUNT(*) AS total FROM tn_tarjetavirtual_dispositivos
UNION ALL
SELECT 'tn_tarjetavirtual_lecturas_historial', COUNT(*) FROM tn_tarjetavirtual_lecturas_historial
UNION ALL
SELECT 'tn_tarjetavirtual_actualizaciones_historial', COUNT(*) FROM tn_tarjetavirtual_actualizaciones_historial
UNION ALL
SELECT 'tn_tarjetavirtual_estados_historial', COUNT(*) FROM tn_tarjetavirtual_estados_historial
UNION ALL
SELECT 'tn_tarjetavirtual_contadores', COUNT(*) FROM tn_tarjetavirtual_contadores
UNION ALL
SELECT 'tn_tarjetavirtual_sociedades', COUNT(*) FROM tn_tarjetavirtual_sociedades
UNION ALL
SELECT 'tn_tarjetavirtual_certificados_expedidos', COUNT(*) FROM tn_tarjetavirtual_certificados_expedidos
UNION ALL
SELECT 'tn_tarjetavirtual_emision_lote_items', COUNT(*) FROM tn_tarjetavirtual_emision_lote_items
UNION ALL
SELECT 'tn_tarjetavirtual_emision_lotes', COUNT(*) FROM tn_tarjetavirtual_emision_lotes
UNION ALL
SELECT 'tn_tarjetavirtual_auditoria_api', COUNT(*) FROM tn_tarjetavirtual_auditoria_api
UNION ALL
SELECT 'tn_tarjetavirtual_sincronizacion_logs', COUNT(*) FROM tn_tarjetavirtual_sincronizacion_logs
UNION ALL
SELECT 'tn_tarjetavirtual_notificaciones', COUNT(*) FROM tn_tarjetavirtual_notificaciones;
