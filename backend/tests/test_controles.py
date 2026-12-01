"""Pruebas automatizadas de los nueve errores que exige el protocolo y de los controles de riesgo.

Uso: cd backend && python -m pytest -q
No tocan Alpaca ni Ollama reales: se sustituyen por dobles controlados.
"""
import json
import urllib.error
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app import alpaca, ciclo, config, db, llm
from app.modelo import Modelo

REGLAS = alpaca.REGLAS_RESPALDO
AHORA = datetime(2026, 11, 30, 18, 0, 30, tzinfo=timezone.utc)
COT = {"compra": 59_990.0, "venta": 60_010.0, "medio": 60_000.0}


def velas_sinteticas(n=120, fin=AHORA):
    ultima = pd.Timestamp(fin).floor("5min") - pd.Timedelta("5min")
    fechas = pd.date_range(end=ultima, periods=n, freq="5min", tz="UTC")
    close = 60_000 * np.cumprod(1 + np.random.default_rng(0).normal(0, 0.001, n))
    ot = np.array([int(f.timestamp()) * 1000 for f in fechas], dtype="int64")
    return pd.DataFrame({"open": close, "high": close * 1.001, "low": close * 0.999, "close": close, "volume": 1.0, "vwap": close,
                         "operaciones": 5, "fecha": fechas, "open_time": ot, "close_time": ot + alpaca.VELA_MS - 1})


@pytest.fixture
def entorno(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "bot.db")
    monkeypatch.setattr(alpaca.time, "sleep", lambda s: None)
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


def correr(con, modelo, velas=None, ahora=AHORA, **kw):
    return ciclo.correr_ciclo(con, modelo, REGLAS, velas=velas_sinteticas() if velas is None else velas, ahora=ahora, cotizacion=COT, **kw)


# 1. API sin respuesta o con límite de solicitudes: reintentos limitados con espera creciente y pausa.
def test_1_api_limite_de_solicitudes_reintenta_y_pausa(entorno, monkeypatch):
    con, modelo = entorno
    esperas, llamadas = [], []
    monkeypatch.setattr(alpaca.time, "sleep", esperas.append)

    def falla(req, timeout):
        llamadas.append(1)
        raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, None)
    monkeypatch.setattr(alpaca.urllib.request, "urlopen", falla)
    r = ciclo.correr_ciclo(con, modelo, REGLAS, ahora=AHORA)
    assert r["resultado"] == "pausado" and "429" in r["mensaje"]
    assert len(llamadas) == config.REINTENTOS and esperas == [2, 4]
    assert db.leer_estado(con)["modo"] == "pausado" and ordenes(con) == 0


# 2. Dato atrasado: no se opera y se pausa.
def test_2_dato_atrasado(entorno, monkeypatch):
    con, modelo = entorno
    monkeypatch.setattr(llm, "proponer", llm_ok())
    r = correr(con, modelo, velas=velas_sinteticas(fin=AHORA - timedelta(hours=1)))
    assert r["resultado"] == "pausado" and "atrasado" in r["mensaje"] and ordenes(con) == 0


# 3. Ollama detenido: se pausa sin operar.
def test_3_ollama_detenido(entorno, monkeypatch):
    con, modelo = entorno
    monkeypatch.setattr(config, "OLLAMA_URL", "http://127.0.0.1:9")
    r = correr(con, modelo)
    assert r["resultado"] == "pausado" and r["etapa"] == "llm" and ordenes(con) == 0
    assert con.execute("SELECT COUNT(*) FROM errores WHERE etapa='llm'").fetchone()[0] == 1


# 4. JSON inválido o acción/símbolo no permitido: se rechaza y no se opera.
@pytest.mark.parametrize("respuesta", ["no soy json", json.dumps({"accion": "vender_en_corto", "simbolo": "BTC/USD", "fecha_vela": "x", "justificacion": "y"}),
                                       json.dumps({"accion": "comprar", "simbolo": "ETH/USD", "fecha_vela": "x", "justificacion": "y"})])
def test_4_json_invalido(entorno, monkeypatch, respuesta):
    con, modelo = entorno
    monkeypatch.setattr(llm, "_post", lambda ruta, cuerpo, timeout=300: {"response": respuesta})
    r = correr(con, modelo)
    assert r["resultado"] == "pausado" and r["etapa"] == "llm_json" and ordenes(con) == 0


# 5. Clave incorrecta o ausente: 401 en todas las rutas protegidas, incluidas iniciar, detener y cambiar configuración.
def test_5_clave_incorrecta(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "bot.db")
    monkeypatch.setattr(config, "API_KEY", "clave-correcta")
    monkeypatch.setattr(alpaca, "reglas_par", lambda s: REGLAS)
    from app.main import app
    with TestClient(app) as c:
        for metodo, ruta in [("get", "/estado"), ("post", "/control/iniciar"), ("post", "/control/detener"), ("put", "/config"),
                             ("post", "/ciclo"), ("get", "/llm/info"), ("post", "/posicion/liquidar"), ("get", "/alpaca/cuenta")]:
            assert getattr(c, metodo)(ruta).status_code == 401
            assert getattr(c, metodo)(ruta, headers={"X-API-Key": "otra"}).status_code == 401
        assert c.get("/estado", headers={"X-API-Key": "clave-correcta"}).status_code == 200
        assert c.put("/config", headers={"X-API-Key": "clave-correcta"}, json={"EXPOSICION_MAX": 3}).status_code == 422


# 6. Saldo insuficiente: la compra se rechaza.
def test_6_saldo_insuficiente(entorno, monkeypatch):
    con, modelo = entorno
    cartera = db.leer_estado(con)
    cartera["efectivo"] = 0.5
    db.guardar_estado(con, cartera)
    con.commit()
    monkeypatch.setattr(llm, "proponer", llm_ok("comprar"))
    r = correr(con, modelo)
    assert r["estado_riesgo"] == "rechazada" and "saldo insuficiente" in r["motivo"] and ordenes(con) == 0


# 7. Evento duplicado: la misma vela no se procesa dos veces.
def test_7_vela_duplicada(entorno, monkeypatch):
    con, modelo = entorno
    monkeypatch.setattr(llm, "proponer", llm_ok("comprar"))
    v = velas_sinteticas()
    assert correr(con, modelo, velas=v)["resultado"] == "procesada"
    assert correr(con, modelo, velas=v)["resultado"] == "sin_cambios"
    assert ordenes(con) == 1 and con.execute("SELECT COUNT(*) FROM decisiones").fetchone()[0] == 1


# 8. Reinicio del backend: el estado se recupera de SQLite sin duplicar operaciones.
def test_8_reinicio_recupera_estado(entorno, monkeypatch):
    con, modelo = entorno
    monkeypatch.setattr(llm, "proponer", llm_ok("comprar"))
    v = velas_sinteticas()
    correr(con, modelo, velas=v)
    antes = db.leer_estado(con)
    con.close()
    con2 = db.conectar()
    assert db.leer_estado(con2) == antes and antes["btc"] > 0
    assert correr(con2, Modelo(), velas=v)["resultado"] == "sin_cambios"
    assert ordenes(con2) == 1
    con2.close()


# 9. Botón de detención: bloquea nuevas órdenes y no liquida la posición.
def test_9_detener(entorno, monkeypatch):
    con, modelo = entorno
    monkeypatch.setattr(llm, "proponer", llm_ok("comprar"))
    v = velas_sinteticas()
    correr(con, modelo, velas=v.iloc[:-1], ahora=AHORA - timedelta(minutes=5))
    cartera = db.leer_estado(con)
    cartera["modo"] = "detenido"
    db.guardar_estado(con, cartera)
    con.commit()
    r = correr(con, modelo, velas=v)
    assert r["resultado"] == "detenido" and ordenes(con) == 1 and db.leer_estado(con)["btc"] == cartera["btc"] > 0


# Controles adicionales
def test_llm_no_salta_riesgo_venta_sin_posicion(entorno, monkeypatch):
    con, modelo = entorno
    monkeypatch.setattr(llm, "proponer", llm_ok("vender"))
    r = correr(con, modelo)
    assert r["estado_riesgo"] == "rechazada" and "cortos" in r["motivo"] and ordenes(con) == 0


def test_exposicion_precio_ask_y_paso_del_par(entorno, monkeypatch):
    con, modelo = entorno
    db.guardar_limites(con, {**db.leer_limites(con), "EXPOSICION_MAX": 0.5})
    monkeypatch.setattr(llm, "proponer", llm_ok("comprar"))
    correr(con, modelo)
    o = dict(con.execute("SELECT * FROM ordenes").fetchone())
    assert o["monto"] <= 25_000 + 1e-6 and o["precio_ejecucion"] == COT["venta"]
    assert abs(o["cantidad"] / REGLAS["paso_base"] - round(o["cantidad"] / REGLAS["paso_base"])) < 1e-6


def test_orden_rechazada_por_alpaca_no_mueve_la_cartera(entorno, monkeypatch):
    con, modelo = entorno
    monkeypatch.setattr(llm, "proponer", llm_ok("comprar"))

    def rechaza(lado, cantidad, id_cliente):
        raise alpaca.OrdenRechazada("Alpaca respondió 403: insufficient balance")
    r = correr(con, modelo, broker=rechaza)
    assert r["estado_riesgo"] == "rechazada" and ordenes(con) == 0 and ordenes(con, "rechazada") == 1
    assert db.leer_estado(con)["btc"] == 0


def test_compra_en_alpaca_toma_la_posicion_real_tras_comision(entorno, monkeypatch):
    con, modelo = entorno
    monkeypatch.setattr(llm, "proponer", llm_ok("comprar"))
    lleno = lambda lado, cantidad, id_cliente: {"id": "x", "precio": 60_010.0, "cantidad": cantidad, "posicion": round(cantidad * 0.9975, 9)}
    correr(con, modelo, broker=lleno)
    o = dict(con.execute("SELECT * FROM ordenes").fetchone())
    cartera = db.leer_estado(con)
    assert cartera["btc"] == round(o["cantidad"] * 0.9975, 9) and abs(o["costo"] - o["monto"] * 0.0025) < 0.01


def test_aciertos_se_califican_con_la_vela_siguiente(entorno, monkeypatch):
    con, modelo = entorno
    monkeypatch.setattr(llm, "proponer", llm_ok("comprar"))
    v = velas_sinteticas()
    correr(con, modelo, velas=v.iloc[:-1], ahora=AHORA - timedelta(minutes=5))
    correr(con, modelo, velas=v)
    d = dict(con.execute("SELECT * FROM decisiones ORDER BY id LIMIT 1").fetchone())
    subio = v.close.iloc[-1] > v.close.iloc[-2]
    assert d["posicion_final"] == "comprado" and d["acierto"] == int(subio)


def test_datos_con_duplicados_vacio_y_vela_abierta():
    v = velas_sinteticas()
    with pytest.raises(alpaca.DatosInvalidos, match="duplicadas"):
        alpaca.validar_velas(pd.concat([v, v.iloc[[-1]]]), AHORA)
    with pytest.raises(alpaca.DatosInvalidos, match="vacío"):
        alpaca.validar_velas(v.iloc[0:0], AHORA)
    with pytest.raises(alpaca.DatosInvalidos, match="abierta"):
        alpaca.validar_velas(v, AHORA - timedelta(minutes=3))


def test_plan_de_la_operacion_se_fija_al_entrar(entorno, monkeypatch):
    con, modelo = entorno
    monkeypatch.setattr(llm, "proponer", llm_ok("comprar"))
    correr(con, modelo)
    plan, lim = db.leer_estado(con)["plan"], db.leer_limites(con)
    d = dict(con.execute("SELECT * FROM decisiones").fetchone())
    assert plan["entrada"] == COT["venta"] and plan["tamano_usd"] > 0
    assert plan["stop_loss"] == round(COT["venta"] * (1 - lim["STOP_LOSS"]), 2) and plan["take_profit"] == round(COT["venta"] * (1 + lim["TAKE_PROFIT"]), 2)
    assert d["stop_loss"] == plan["stop_loss"] and d["take_profit"] == plan["take_profit"] and d["tamano_usd"] == plan["tamano_usd"]


@pytest.mark.parametrize("factor, salida", [(0.99, "stop_loss"), (1.02, "take_profit")])
def test_stop_loss_y_take_profit_tienen_prioridad_sobre_el_llm(entorno, monkeypatch, factor, salida):
    con, modelo = entorno
    monkeypatch.setattr(llm, "proponer", llm_ok("comprar"))
    v = velas_sinteticas()
    correr(con, modelo, velas=v.iloc[:-1], ahora=AHORA - timedelta(minutes=5))
    llamadas = []
    monkeypatch.setattr(llm, "proponer", lambda datos: llamadas.append(1) or llm_ok("mantener")(datos))
    cot = {k: p * factor for k, p in COT.items()}
    r = ciclo.correr_ciclo(con, modelo, REGLAS, velas=v, ahora=AHORA, cotizacion=cot)
    assert r["accion_final"] == "vender" and r["salida"] == salida and llamadas == []
    assert db.leer_estado(con)["btc"] == 0 and "plan" not in db.leer_estado(con)


def test_sin_tocar_stop_ni_objetivo_decide_el_llm(entorno, monkeypatch):
    con, modelo = entorno
    monkeypatch.setattr(llm, "proponer", llm_ok("comprar"))
    v = velas_sinteticas()
    correr(con, modelo, velas=v.iloc[:-1], ahora=AHORA - timedelta(minutes=5))
    monkeypatch.setattr(llm, "proponer", llm_ok("mantener"))
    r = correr(con, modelo, velas=v)
    assert r["accion_final"] == "mantener" and r["salida"] is None and db.leer_estado(con)["btc"] > 0


def test_url_distinta_a_paper_bloqueada():
    with pytest.raises(alpaca.OrdenRechazada, match="no permitida"):
        alpaca._pedir("https://api.alpaca.markets/v2/orders", "POST", {})
