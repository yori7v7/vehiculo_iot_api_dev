"""Catálogo efectivo por unidad para control directo y DEMOS de 4.3."""
from .security import COMMAND_CODES, all_rows

DIAGONALS = {5: (1, 4), 6: (2, 4), 9: (1, 8), 10: (2, 8)}


def command_catalog(cursor, row, role):
    commands = {
        item["codigo"]: item
        for item in all_rows(cursor, """
            SELECT c.id_comando,c.id_vehiculo,c.nombre,c.codigo,c.descripcion,c.activo,
                   a.habilitada,a.invitado
            FROM comandos c JOIN iot_capacidad a ON c.codigo=a.codigo AND c.nombre=a.nombre
            WHERE c.id_vehiculo=%s AND a.modelo=%s AND c.activo
            ORDER BY c.id_comando
        """, (row["vehiculo"], row["modelo"]))
    }
    if role == "invitado":
        return {code: item for code, item in commands.items()
                if code == 0 or (item["invitado"] and code not in (64, 128))}

    enabled = {code for code, item in commands.items() if code == 0 or item["habilitada"]}
    return {code: item for code, item in commands.items()
            if code in enabled and all(component in enabled for component in DIAGONALS.get(code, ()))}


def permits_original(commands):
    # Q6 activa una secuencia interna que el servidor no puede inspeccionar ni limitar.
    # Exigir el catálogo completo también conserva CLAXON para solicitar la interrupción.
    return COMMAND_CODES <= commands.keys()
