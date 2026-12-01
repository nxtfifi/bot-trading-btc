import json
import sqlite3
from datetime import datetime, timezone

from . import config

ESQUEMA = """
CREATE TABLE IF NOT EXISTS velas_procesadas (fecha_vela TEXT PRIMARY KEY, cierre REAL NOT NULL, procesada_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS decisiones (id INTEGER PRIMARY KEY AUTOINCREMENT, fecha_vela TEXT NOT NULL, cierre REAL NOT NULL,
    pronostico REAL NOT NULL, distancia_sma20 REAL, volatilidad20 REAL, senal TEXT NOT NULL, accion_llm TEXT, justificacion TEXT,
    latencia_llm REAL, accion_propuesta TEXT NOT NULL, accion_final TEXT NOT NULL, estado_riesgo TEXT NOT NULL, motivo_riesgo TEXT,
    posicion_final TEXT NOT NULL, rendimiento_siguiente REAL, acierto INTEGER, acierto_modelo INTEGER,
    modelo_version TEXT NOT NULL, creada_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ordenes (id INTEGER PRIMARY KEY AUTOINCREMENT, fecha_vela TEXT NOT NULL, lado TEXT NOT NULL,
    precio_referencia REAL, precio_ejecucion REAL, cantidad REAL, monto REAL, costo REAL, estado TEXT NOT NULL, motivo TEXT,
    creada_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS patrimonio (fecha_vela TEXT PRIMARY KEY, efectivo REAL NOT NULL, btc REAL NOT NULL, precio REAL NOT NULL, total REAL NOT NULL);
CREATE TABLE IF NOT EXISTS errores (id INTEGER PRIMARY KEY AUTOINCREMENT, etapa TEXT NOT NULL, mensaje TEXT NOT NULL, creado_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS eventos (id INTEGER PRIMARY KEY AUTOINCREMENT, tipo TEXT NOT NULL, detalle TEXT, creado_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS estado (clave TEXT PRIMARY KEY, valor TEXT NOT NULL);
"""


def ahora():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def conectar(ruta=None):
    ruta = ruta or config.DB_PATH
    ruta.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(ruta, timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript(ESQUEMA)
    for columna in ("tamano_usd REAL", "stop_loss REAL", "take_profit REAL", "salida TEXT"):  # migración v0.3: plan de cada operación
        try:
            con.execute(f"ALTER TABLE decisiones ADD COLUMN {columna}")
        except sqlite3.OperationalError:
            pass
    return con


def leer_estado(con):
    fila = con.execute("SELECT valor FROM estado WHERE clave='cartera'").fetchone()
    if fila:
        return json.loads(fila["valor"])
    return {"efectivo": config.CAPITAL_INICIAL, "btc": 0.0, "modo": "detenido", "motivo_modo": "estado inicial"}


def guardar_estado(con, cartera):
    con.execute("INSERT INTO estado VALUES ('cartera', ?) ON CONFLICT(clave) DO UPDATE SET valor=excluded.valor", (json.dumps(cartera),))


def leer_limites(con):
    fila = con.execute("SELECT valor FROM estado WHERE clave='limites'").fetchone()
    base = {k: getattr(config, k) for k in config.LIMITES_EDITABLES}
    return {**base, **json.loads(fila["valor"])} if fila else base


def guardar_limites(con, limites):
    con.execute("INSERT INTO estado VALUES ('limites', ?) ON CONFLICT(clave) DO UPDATE SET valor=excluded.valor", (json.dumps(limites),))


def registrar_error(con, etapa, mensaje):
    con.execute("INSERT INTO errores (etapa, mensaje, creado_utc) VALUES (?,?,?)", (etapa, str(mensaje)[:500], ahora()))
    con.commit()


def registrar_evento(con, tipo, detalle=""):
    con.execute("INSERT INTO eventos (tipo, detalle, creado_utc) VALUES (?,?,?)", (tipo, str(detalle)[:500], ahora()))
    con.commit()
