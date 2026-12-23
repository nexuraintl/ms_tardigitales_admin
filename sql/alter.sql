-- =============================================================================
-- BITÁCORA INCREMENTAL DE AJUSTES DE BASE DE DATOS (PREPRODUCCIÓN)
-- Microservicio: Tarjetas Digitales Admin (`ms_tardigitales_admin`)
-- Regla: Cada ajuste debe incluir fecha (YYYY-MM-DD) y breve descripción.
-- =============================================================================

SET NAMES utf8mb4;

-- [2026-10-27] Tabla satélite de dispositivos móviles vinculados para notificaciones push FCM (HU-JCC-014 / HU-JCC-023)
CREATE TABLE IF NOT EXISTS `tn_tarjetavirtual_dispositivos` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `client_id` int(11) NOT NULL DEFAULT 20001,
  `tarjeta_id` int(11) NOT NULL,
  `tipo_tarjeta` enum('contadores','sociedades') NOT NULL DEFAULT 'contadores',
  `fcm_token` varchar(500) DEFAULT NULL,
  `device_id` varchar(150) DEFAULT NULL,
  `device_os` varchar(50) DEFAULT NULL,
  `device_modelo` varchar(100) DEFAULT NULL,
  `app_version` varchar(50) DEFAULT NULL,
  `estado` enum('activo','inactivo') NOT NULL DEFAULT 'activo',
  `fecha_activacion` datetime NOT NULL DEFAULT current_timestamp(),
  `fecha_ultimo_acceso` datetime NOT NULL DEFAULT current_timestamp() ON UPDATE current_timestamp(),
  PRIMARY KEY (`id`),
  KEY `idx_disp_tarjeta` (`client_id`,`tarjeta_id`,`tipo_tarjeta`),
  KEY `idx_disp_device` (`device_id`),
  KEY `idx_disp_fcm` (`fcm_token`(255))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- [2026-10-28] Configuración de columna "Fecha de activación" en el selector de columnas (consultada desde tn_tarjetavirtual_estados_historial) (Bug 26893)
INSERT INTO `tn_tarjetavirtual_config_columnas_filtro_tarjetas`
  (`tipo_tarjeta`, `key_name`, `label`, `visible_defecto`, `es_filtrable`, `orden`, `tipo_dato`)
SELECT 'contadores', 'fecha_activacion', 'Fecha de activación', 1, 1, 8, 'date'
FROM DUAL
WHERE NOT EXISTS (
  SELECT 1 FROM `tn_tarjetavirtual_config_columnas_filtro_tarjetas`
  WHERE `tipo_tarjeta` = 'contadores' AND `key_name` = 'fecha_activacion'
);

INSERT INTO `tn_tarjetavirtual_config_columnas_filtro_tarjetas`
  (`tipo_tarjeta`, `key_name`, `label`, `visible_defecto`, `es_filtrable`, `orden`, `tipo_dato`)
SELECT 'sociedades', 'fecha_activacion', 'Fecha de activación', 1, 1, 8, 'date'
FROM DUAL
WHERE NOT EXISTS (
  SELECT 1 FROM `tn_tarjetavirtual_config_columnas_filtro_tarjetas`
  WHERE `tipo_tarjeta` = 'sociedades' AND `key_name` = 'fecha_activacion'
);

-- [2026-10-28] Columna de observación obligatoria al publicar versiones de Branding (Contadores, Sociedades e Institucional)
ALTER TABLE `tn_tarjetavirtual_configuracion_branding`
  ADD COLUMN IF NOT EXISTS `observacion` TEXT NULL DEFAULT NULL;

ALTER TABLE `tn_tarjetavirtual_configuracion_institucional`
  ADD COLUMN IF NOT EXISTS `observacion` TEXT NULL DEFAULT NULL;

-- [2026-10-29] Tabla de historial de lecturas y auditoría QR (HU: Gestión de Registro y Consulta de Auditoría)
CREATE TABLE IF NOT EXISTS `tn_tarjetavirtual_lecturas_historial` (
  `id` INT(11) NOT NULL AUTO_INCREMENT,
  `documento_consultado` VARCHAR(50) NOT NULL,
  `documento_consultor` VARCHAR(50) NULL,
  `origen` ENUM('Dispositivo móvil', 'Navegador web') NOT NULL,
  `ip` VARCHAR(45) NULL,
  `fecha` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_lect_consultado` (`documento_consultado`, `fecha`),
  KEY `idx_lect_consultor` (`documento_consultor`, `fecha`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- [2026-11-05] Tabla oficial de certificados expedidos estandarizada con prefijo tn_tarjetavirtual
CREATE TABLE IF NOT EXISTS `tn_tarjetavirtual_certificados_expedidos` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `client_id` int(11) NOT NULL DEFAULT 20001,
  `n_certificado` varchar(100) NOT NULL,
  `tipo` enum('contador','sociedad') NOT NULL,
  `documento` varchar(50) NOT NULL,
  `nombre_titular` varchar(255) NOT NULL,
  `fecha_generacion` date NOT NULL,
  `fecha_firma_onac` datetime DEFAULT NULL,
  `estado` varchar(50) NOT NULL DEFAULT 'ACTIVO',
  `payload_detalles` longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL COMMENT 'Metadata de MyJCC y arreglo de ANTECEDENTES' CHECK (json_valid(`payload_detalles`)),
  `ruta_pdf` varchar(500) DEFAULT NULL,
  `hash_sha256` varchar(64) DEFAULT NULL,
  `origen` varchar(50) NOT NULL DEFAULT 'GENERADO',
  `created_at` timestamp NULL DEFAULT current_timestamp(),
  `updated_at` timestamp NULL DEFAULT current_timestamp() ON UPDATE current_timestamp(),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_n_certificado` (`n_certificado`),
  KEY `idx_cert_client_tipo` (`client_id`,`tipo`),
  KEY `idx_cert_doc` (`documento`),
  KEY `idx_cert_fecha` (`fecha_generacion`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- [2026-11-08] Desacoplamiento de seguridad: Token público de verificación independiente para QR del PDF
ALTER TABLE `tn_tarjetavirtual_contadores`
  ADD COLUMN IF NOT EXISTS `token_verificacion` VARCHAR(64) NULL DEFAULT NULL AFTER `hash_sha256`,
  ADD KEY IF NOT EXISTS `idx_contadores_token_verif` (`token_verificacion`);

ALTER TABLE `tn_tarjetavirtual_sociedades`
  ADD COLUMN IF NOT EXISTS `token_verificacion` VARCHAR(64) NULL DEFAULT NULL AFTER `hash_sha256`,
  ADD KEY IF NOT EXISTS `idx_sociedades_token_verif` (`token_verificacion`);

-- [2026-11-08] Soporte de lecturas QR offline e idempotencia (id_lectura UUID y fecha_sincronizacion)
ALTER TABLE tn_tarjetavirtual_lecturas_historial
  ADD COLUMN IF NOT EXISTS id_lectura VARCHAR(64) NULL DEFAULT NULL AFTER id,
  ADD COLUMN IF NOT EXISTS fecha_sincronizacion DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP AFTER fecha,
  ADD UNIQUE KEY IF NOT EXISTS uk_lect_id_lectura (id_lectura);

-- [2026-11-11] Consecutivo oficial para Soporte de Activación de Tarjeta Digital (HU Constancias de activación)
ALTER TABLE `tn_tarjetavirtual_contadores`
  ADD COLUMN IF NOT EXISTS `consecutivo_soporte_activacion` INT(11) NULL DEFAULT NULL AFTER `token_verificacion`;

ALTER TABLE `tn_tarjetavirtual_sociedades`
  ADD COLUMN IF NOT EXISTS `consecutivo_soporte_activacion` INT(11) NULL DEFAULT NULL AFTER `token_verificacion`;

-- [2026-12-01] Token público opaco de verificación QR para certificados expedidos (HU Verificación Pública de Certificados Parte 2)
ALTER TABLE `tn_tarjetavirtual_certificados_expedidos`
  ADD COLUMN IF NOT EXISTS `token_verificacion` VARCHAR(64) NULL DEFAULT NULL AFTER `hash_sha256`,
  ADD UNIQUE KEY IF NOT EXISTS `uk_cert_token_verif` (`token_verificacion`);

-- [2026-12-02] Código cifrado del certificado de firma digital (CamerCloud) en configuración institucional
ALTER TABLE `tn_tarjetavirtual_configuracion_institucional`
  ADD COLUMN IF NOT EXISTS `codigo_certificado_firma` TEXT NULL DEFAULT NULL AFTER `firma_director`;

-- [2026-12-04] Centralización de configuraciones por dominio en tn_tarjetavirtual_config
-- Nota: Ajustar DOMINIO según el entorno (local: https://local-jcc.nexura.com.co | preprod: https://preproduccion9-jcc.nexura.com.co)
INSERT INTO `tn_tarjetavirtual_config` (`variable`, `valor`, `activo`)
SELECT 'DOMINIO', 'https://preproduccion9-jcc.nexura.com.co', 1
FROM DUAL
WHERE NOT EXISTS (
  SELECT 1 FROM `tn_tarjetavirtual_config` WHERE `variable` = 'DOMINIO'
);

INSERT INTO `tn_tarjetavirtual_config` (`variable`, `valor`, `activo`)
SELECT 'JCC_API_CONFIG', '{"use_php_vpn_bridge":true,"official_api_url":"https://apitarjetas.jcc.gov.co"}', 1
FROM DUAL
WHERE NOT EXISTS (
  SELECT 1 FROM `tn_tarjetavirtual_config` WHERE `variable` = 'JCC_API_CONFIG'
);

INSERT INTO `tn_tarjetavirtual_config` (`variable`, `valor`, `activo`)
SELECT 'OTP_CONFIG', '{"base_url":"https://preproduccion-microservicios.nexura.com","auth_name":"otpjcc","time_validate":5,"blocking_attempts":10,"simulation_mode":false}', 1
FROM DUAL
WHERE NOT EXISTS (
  SELECT 1 FROM `tn_tarjetavirtual_config` WHERE `variable` = 'OTP_CONFIG'
);

INSERT INTO `tn_tarjetavirtual_config` (`variable`, `valor`, `activo`)
SELECT 'AUTH_CONFIG', '{"module_name":"TarjetasDigitales","cache_ttl_seconds":60}', 1
FROM DUAL
WHERE NOT EXISTS (
  SELECT 1 FROM `tn_tarjetavirtual_config` WHERE `variable` = 'AUTH_CONFIG'
);

INSERT INTO `tn_tarjetavirtual_config` (`variable`, `valor`, `activo`)
SELECT 'CAMERCLOUD_CONFIG', '{"enabled":true,"base_url":"https://camercloud.camerfirma.com/fortress","client_id":"CAMERFIRMACOLOMBIACAMERCLOUD","redirect_uri":"*","timeout_seconds":30,"fallback_unsigned":true}', 1
FROM DUAL
WHERE NOT EXISTS (
  SELECT 1 FROM `tn_tarjetavirtual_config` WHERE `variable` = 'CAMERCLOUD_CONFIG'
);

INSERT INTO `tn_tarjetavirtual_config` (`variable`, `valor`, `activo`)
SELECT 'CERTIFICADOS_CONFIG', '{"allow_expired_download":true,"vigencia_meses":3,"require_onac_signature":false}', 1
FROM DUAL
WHERE NOT EXISTS (
  SELECT 1 FROM `tn_tarjetavirtual_config` WHERE `variable` = 'CERTIFICADOS_CONFIG'
);

-- [2026-12-08] HU Actualización automática de datos y aviso público: columnas de origen, bandera de cambio público y campos modificados en historial de actualizaciones
ALTER TABLE `tn_tarjetavirtual_actualizaciones_historial`
  ADD COLUMN IF NOT EXISTS `origen` VARCHAR(20) NOT NULL DEFAULT 'MANUAL' AFTER `tipo_tarjeta`,
  ADD COLUMN IF NOT EXISTS `hubo_cambio_publico` TINYINT(1) NOT NULL DEFAULT 0 AFTER `origen`,
  ADD COLUMN IF NOT EXISTS `campos_modificados` LONGTEXT NULL DEFAULT NULL AFTER `hubo_cambio_publico`,
  ADD KEY IF NOT EXISTS `idx_act_hist_publico` (`tarjeta_id`, `tipo_tarjeta`, `hubo_cambio_publico`);

-- [2026-12-08] HU Actualización de Primera vez a Duplicado desde MyJCC: tabla de historial de tipo por tarjeta
CREATE TABLE IF NOT EXISTS `tn_tarjetavirtual_tipos_historial` (
  `id` INT(11) NOT NULL AUTO_INCREMENT,
  `tarjeta_id` INT(11) NOT NULL,
  `tipo_tarjeta` ENUM('contadores','sociedades') NOT NULL DEFAULT 'contadores',
  `tipo_asociado` VARCHAR(50) NOT NULL,
  `fecha` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `origen` VARCHAR(30) NOT NULL DEFAULT 'MYJCC',
  `referencia_myjcc` VARCHAR(120) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_tipo_hist_tarjeta` (`tarjeta_id`, `tipo_tarjeta`, `tipo_asociado`),
  UNIQUE KEY `uk_tipo_hist_ref` (`tarjeta_id`, `tipo_tarjeta`, `tipo_asociado`, `referencia_myjcc`),
  KEY `idx_tipo_hist_fecha` (`tarjeta_id`, `tipo_tarjeta`, `fecha`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- [2026-12-17] Soporte de múltiples Duplicados (Duplicado -> Duplicado y Modificación -> Duplicado) con idempotencia por referencia_myjcc
ALTER TABLE `tn_tarjetavirtual_tipos_historial`
  ADD COLUMN IF NOT EXISTS `referencia_myjcc` VARCHAR(120) NULL DEFAULT NULL AFTER `origen`,
  ADD KEY IF NOT EXISTS `idx_tipo_hist_tarjeta` (`tarjeta_id`, `tipo_tarjeta`, `tipo_asociado`),
  DROP INDEX IF EXISTS `uk_tipo_hist_tarjeta`,
  ADD UNIQUE KEY IF NOT EXISTS `uk_tipo_hist_ref` (`tarjeta_id`, `tipo_tarjeta`, `tipo_asociado`, `referencia_myjcc`);

-- [2026-12-16] Tabla de auditoría de peticiones entrantes de la aplicación móvil hacia los microservicios
CREATE TABLE IF NOT EXISTS `tn_tarjetavirtual_auditoria_movil` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `client_id` int(11) NOT NULL DEFAULT 20001,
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

-- [2026-12-22] Tabla de auditoría de certificados digitales (entradas MyJCC POST /certificados/procesar y consumos salientes CamerCloud)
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





