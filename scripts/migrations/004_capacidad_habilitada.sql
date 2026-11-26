-- Ejecutar una vez sobre el esquema 4.3 existente, antes de actualizar la API.
ALTER TABLE iot_capacidad
 ADD COLUMN habilitada BOOLEAN NOT NULL DEFAULT TRUE,
 ADD CONSTRAINT chk_iot_capacidad_detener CHECK (codigo <> 0 OR habilitada);
