"""Pruebas automatizadas de los nueve errores que exige el protocolo y de los controles de riesgo.

Uso: cd backend && python -m pytest -q
No tocan MEXC ni Ollama reales: se sustituyen por dobles controlados.
"""
import json
import urllib.error
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app import ciclo, config, db, llm, mexc
from app.modelo import Modelo

REGLAS = mexc.REGLAS_RESPALDO
AHORA = datetime(2026, 11, 30, 1, 0, tzinfo=timezone.utc)


def velas_sinteticas(n=120, fin=AHORA, subida=True):
    dias = pd.date_range(end=(fin - timedelta(days=1)).date(), periods=n, freq="D", tz="UTC")
    rng = np.random.default_rng(0)
    close = 60_000 * np.cumprod(1 + rng.normal(0.002 if subida else -0.002, 0.01, n))
    ot = np.array([int(d.timestamp()) * 1000 for d in dias], dtype="int64")
    return pd.DataFrame({"open_time": ot, "open": close, "high": close * 1.01, "low": close * 0.99, "close": close,
                         "volume": 1.0, "close_time": ot + 86_399_999, "volume_quote": 1.0, "fecha": dias})


@pytest.fixture
def entorno(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "bot.db")
    monkeypatch.setattr(mexc.time, "sleep", lambda s: None)
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    con = db.conectar()
    cartera = db.leer_estado(con)
    cartera["modo"] = "activo"
    db.guardar_estado(con, cartera)
    con.commit()
    yield con, Modelo()
    con.close()


def llm_ok(accion="comprar"):
    return lambda datos: {"accion": accion, "justificacion": "prueba", "latencia_s": 0.1, "intentos": 1}


def ordenes(con, estado="ejecutada_paper"):
    return con.execute("SELECT COUNT(*) FROM ordenes WHERE estado=?", (estado,)).fetchone()[0]


# 1. API sin respuesta o con límite de solicitudes: reintentos limitados con espera creciente y pausa.
def test_1_mexc_limite_de_solicitudes_reintenta_y_pausa(entorno, monkeypatch):
    con, modelo = entorno
    esperas, llamadas = [], []
    monkeypatch.setattr(mexc.time, "sleep", esperas.append)

    def falla(req, timeout):
        llamadas.append(1)
        raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, None)
    monkeypatch.setattr(mexc.urllib.request, "urlopen", falla)
    r = ciclo.correr_ciclo(con, modelo, REGLAS, ahora=AHORA)
    assert r["resultado"] == "pausado" and "429" in r["mensaje"]
    assert len(llamadas) == config.REINTENTOS and esperas == [2, 4]
    assert db.leer_estado(con)["modo"] == "pausado" and ordenes(con) == 0


# 2. Dato atrasado: no se opera y se pausa.
def test_2_dato_atrasado(entorno, monkeypatch):
    con, modelo = entorno
    monkeypatch.setattr(llm, "proponer", llm_ok())
    r = ciclo.correr_ciclo(con, modelo, REGLAS, velas=velas_sinteticas(fin=AHORA - timedelta(days=3)), ahora=AHORA, precio_ejecucion=60_000)
    assert r["resultado"] == "pausado" and "atrasado" in r["mensaje"] and ordenes(con) == 0


# 3. Ollama detenido: se pausa sin operar.
def test_3_ollama_detenido(entorno, monkeypatch):
    con, modelo = entorno
    monkeypatch.setattr(config, "OLLAMA_URL", "http://127.0.0.1:9")
    r = ciclo.correr_ciclo(con, modelo, REGLAS, velas=velas_sinteticas(), ahora=AHORA, precio_ejecucion=60_000)
    assert r["resultado"] == "pausado" and r["etapa"] == "llm" and ordenes(con) == 0
    assert con.execute("SELECT COUNT(*) FROM errores WHERE etapa='llm'").fetchone()[0] == 1


# 4. JSON inválido o acción no permitida: se rechaza y no se opera.
@pytest.mark.parametrize("respuesta", ["no soy json", json.dumps({"accion": "vender_en_corto", "simbolo": "BTCUSDT", "fecha_vela": "x", "justificacion": "y"}),
                                       json.dumps({"accion": "comprar", "simbolo": "ETHUSDT", "fecha_vela": "x", "justificacion": "y"})])
def test_4_json_invalido(entorno, monkeypatch, respuesta):
    con, modelo = entorno
    monkeypatch.setattr(llm, "_post", lambda ruta, cuerpo, timeout=90: {"response": respuesta})
    r = ciclo.correr_ciclo(con, modelo, REGLAS, velas=velas_sinteticas(), ahora=AHORA, precio_ejecucion=60_000)
    assert r["resultado"] == "pausado" and r["etapa"] == "llm_json" and ordenes(con) == 0


# 5. Clave incorrecta o ausente: 401 en todos los endpoints protegidos, incluidos iniciar, detener y cambiar configuración.
def test_5_clave_incorrecta(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "bot.db")
    monkeypatch.setattr(config, "API_KEY", "clave-correcta")
    monkeypatch.setattr(mexc, "reglas_par", lambda s: REGLAS)
    from app.main import app
    with TestClient(app) as c:
        for metodo, ruta in [("get", "/estado"), ("post", "/control/iniciar"), ("post", "/control/detener"), ("put", "/config"),
                             ("post", "/ciclo"), ("get", "/llm/info"), ("post", "/posicion/liquidar")]:
            assert getattr(c, metodo)(ruta).status_code == 401
            assert getattr(c, metodo)(ruta, headers={"X-API-Key": "otra"}).status_code == 401
        assert c.get("/estado", headers={"X-API-Key": "clave-correcta"}).status_code == 200
        r = c.put("/config", headers={"X-API-Key": "clave-correcta"}, json={"EXPOSICION_MAX": 3})
        assert r.status_code == 422


# 6. Saldo insuficiente: la compra se rechaza.
def test_6_saldo_insuficiente(entorno, monkeypatch):
    con, modelo = entorno
    cartera = db.leer_estado(con)
    cartera["efectivo"] = 0.5
    db.guardar_estado(con, cartera)
    con.commit()
    monkeypatch.setattr(llm, "proponer", llm_ok("comprar"))
    r = ciclo.correr_ciclo(con, modelo, REGLAS, velas=velas_sinteticas(), ahora=AHORA, precio_ejecucion=60_000)
    assert r["estado_riesgo"] == "rechazada" and "saldo insuficiente" in r["motivo"] and ordenes(con) == 0


# 7. Evento duplicado: la misma vela no se procesa dos veces.
def test_7_vela_duplicada(entorno, monkeypatch):
    con, modelo = entorno
    monkeypatch.setattr(llm, "proponer", llm_ok("comprar"))
    v = velas_sinteticas()
    assert ciclo.correr_ciclo(con, modelo, REGLAS, velas=v, ahora=AHORA, precio_ejecucion=60_000)["resultado"] == "procesada"
    assert ciclo.correr_ciclo(con, modelo, REGLAS, velas=v, ahora=AHORA, precio_ejecucion=60_000)["resultado"] == "sin_cambios"
    assert ordenes(con) == 1 and con.execute("SELECT COUNT(*) FROM decisiones").fetchone()[0] == 1


# 8. Reinicio del backend: el estado se recupera de SQLite sin duplicar operaciones.
def test_8_reinicio_recupera_estado(entorno, monkeypatch):
    con, modelo = entorno
    monkeypatch.setattr(llm, "proponer", llm_ok("comprar"))
    v = velas_sinteticas()
    ciclo.correr_ciclo(con, modelo, REGLAS, velas=v, ahora=AHORA, precio_ejecucion=60_000)
    antes = db.leer_estado(con)
    con.close()
    con2 = db.conectar()
    assert db.leer_estado(con2) == antes and antes["btc"] > 0
    assert ciclo.correr_ciclo(con2, Modelo(), REGLAS, velas=v, ahora=AHORA, precio_ejecucion=60_000)["resultado"] == "sin_cambios"
    assert ordenes(con2) == 1
    con2.close()


# 9. Botón de detención: bloquea nuevas órdenes y no liquida la posición.
def test_9_detener(entorno, monkeypatch):
    con, modelo = entorno
    monkeypatch.setattr(llm, "proponer", llm_ok("comprar"))
    v = velas_sinteticas()
    ciclo.correr_ciclo(con, modelo, REGLAS, velas=v.iloc[:-1], ahora=AHORA - timedelta(days=1), precio_ejecucion=60_000)
    cartera = db.leer_estado(con)
    cartera["modo"] = "detenido"
    db.guardar_estado(con, cartera)
    con.commit()
    r = ciclo.correr_ciclo(con, modelo, REGLAS, velas=v, ahora=AHORA, precio_ejecucion=60_000)
    assert r["resultado"] == "detenido" and ordenes(con) == 1 and db.leer_estado(con)["btc"] == cartera["btc"] > 0


# Controles adicionales
def test_llm_no_salta_riesgo_venta_sin_posicion(entorno, monkeypatch):
    con, modelo = entorno
    monkeypatch.setattr(llm, "proponer", llm_ok("vender"))
    r = ciclo.correr_ciclo(con, modelo, REGLAS, velas=velas_sinteticas(), ahora=AHORA, precio_ejecucion=60_000)
    assert r["estado_riesgo"] == "rechazada" and "cortos" in r["motivo"] and ordenes(con) == 0


def test_exposicion_y_precision_del_par(entorno, monkeypatch):
    con, modelo = entorno
    db.guardar_limites(con, {**db.leer_limites(con), "EXPOSICION_MAX": 0.5})
    monkeypatch.setattr(llm, "proponer", llm_ok("comprar"))
    ciclo.correr_ciclo(con, modelo, REGLAS, velas=velas_sinteticas(), ahora=AHORA, precio_ejecucion=60_000)
    o = dict(con.execute("SELECT * FROM ordenes").fetchone())
    assert o["monto"] <= 25_000 + 1e-6 and abs(o["cantidad"] / REGLAS["paso_base"] - round(o["cantidad"] / REGLAS["paso_base"])) < 1e-6


def test_datos_con_huecos_y_duplicados():
    v = velas_sinteticas()
    with pytest.raises(mexc.DatosInvalidos, match="duplicadas"):
        mexc.validar_velas(pd.concat([v, v.iloc[[-1]]]), AHORA)
    with pytest.raises(mexc.DatosInvalidos, match="huecos"):
        mexc.validar_velas(v.drop(index=50), AHORA)
    with pytest.raises(mexc.DatosInvalidos, match="vacío"):
        mexc.validar_velas(v.iloc[0:0], AHORA)
