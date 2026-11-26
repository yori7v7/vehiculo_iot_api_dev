-- Esquema sintético limitado a las tablas legadas y SP que usa el laboratorio 4.3.
CREATE DATABASE vehiculo_iot CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
USE vehiculo_iot;
CREATE TABLE vehiculos (
 id_vehiculo INT AUTO_INCREMENT PRIMARY KEY, nombre VARCHAR(80) NOT NULL, modelo VARCHAR(80),
 descripcion VARCHAR(255), microcontrolador VARCHAR(50), fecha_registro DATETIME DEFAULT CURRENT_TIMESTAMP, activo BOOLEAN NOT NULL DEFAULT TRUE
) ENGINE=InnoDB;
CREATE TABLE comandos (
 id_comando INT AUTO_INCREMENT PRIMARY KEY, id_vehiculo INT NOT NULL, nombre VARCHAR(60) NOT NULL,
 codigo INT NOT NULL, descripcion VARCHAR(255), activo BOOLEAN NOT NULL DEFAULT TRUE,
 UNIQUE(id_vehiculo,codigo), UNIQUE(id_vehiculo,nombre), FOREIGN KEY(id_vehiculo) REFERENCES vehiculos(id_vehiculo)
) ENGINE=InnoDB;
CREATE TABLE estado_vehiculo (
 id_estado INT AUTO_INCREMENT PRIMARY KEY, id_vehiculo INT NOT NULL UNIQUE, id_comando INT, conectado BOOLEAN NOT NULL DEFAULT FALSE,
 fecha_actualizacion DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6),
 FOREIGN KEY(id_vehiculo) REFERENCES vehiculos(id_vehiculo), FOREIGN KEY(id_comando) REFERENCES comandos(id_comando)
) ENGINE=InnoDB;
CREATE TABLE historial_comandos (
 id_historial BIGINT AUTO_INCREMENT PRIMARY KEY, id_vehiculo INT NOT NULL, id_comando INT, origen VARCHAR(20),
 fecha_hora DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6),
 FOREIGN KEY(id_vehiculo) REFERENCES vehiculos(id_vehiculo), FOREIGN KEY(id_comando) REFERENCES comandos(id_comando)
) ENGINE=InnoDB;
CREATE TABLE demos (
 id_demo INT AUTO_INCREMENT PRIMARY KEY, id_vehiculo INT NOT NULL, nombre VARCHAR(80) NOT NULL,
 descripcion VARCHAR(255), activo BOOLEAN NOT NULL DEFAULT TRUE, FOREIGN KEY(id_vehiculo) REFERENCES vehiculos(id_vehiculo)
) ENGINE=InnoDB;
CREATE TABLE demo_movimientos (
 id_demo_movimiento INT AUTO_INCREMENT PRIMARY KEY, id_demo INT NOT NULL, id_comando INT NOT NULL, orden INT NOT NULL,
 duracion_ms INT NOT NULL, pausa_ms INT NOT NULL, FOREIGN KEY(id_demo) REFERENCES demos(id_demo),
 FOREIGN KEY(id_comando) REFERENCES comandos(id_comando)
) ENGINE=InnoDB;
CREATE PROCEDURE sp_obtener_vehiculo(IN vehicle_id INT)
 SELECT * FROM vehiculos WHERE id_vehiculo=vehicle_id;
CREATE PROCEDURE sp_obtener_vehiculos()
 SELECT * FROM vehiculos ORDER BY id_vehiculo;
CREATE PROCEDURE sp_obtener_estado(IN vehicle_id INT)
 SELECT v.id_vehiculo,v.nombre AS vehiculo,e.id_comando,c.nombre AS comando,c.codigo,e.conectado,e.fecha_actualizacion
 FROM estado_vehiculo e JOIN vehiculos v USING(id_vehiculo) LEFT JOIN comandos c USING(id_comando)
 WHERE v.id_vehiculo=vehicle_id;
CREATE PROCEDURE sp_actualizar_estado(IN vehicle_id INT, IN command_id INT, IN is_connected BOOLEAN)
 INSERT INTO estado_vehiculo(id_vehiculo,id_comando,conectado) VALUES(vehicle_id,command_id,is_connected)
 ON DUPLICATE KEY UPDATE id_comando=command_id,conectado=is_connected,fecha_actualizacion=CURRENT_TIMESTAMP(6);
