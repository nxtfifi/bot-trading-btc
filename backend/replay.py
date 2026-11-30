"""REPLAY histórico: repite el ciclo real del agente vela por vela sobre datos pasados de MEXC.

Sus resultados se guardan aparte (resultados/replay/) y nunca se mezclan con la conexión en vivo.
Cada vela usa solo la historia cerrada hasta ese día y se ejecuta a la apertura del día siguiente.

Uso: python replay.py --desde 2025-10-27 --hasta 2026-11-28 [--sin-llm]
"""
import argparse
import time
from datetime import timedelta

import numpy as np
import pandas as pd

from app import ciclo, config, db, mexc
from app.modelo import Modelo

SALIDA = config.RAIZ / "resultados" / "replay"


def correr(nombre, velas, desde, hasta, usar_llm, modelo, reglas):
    SALIDA.mkdir(parents=True, exist_ok=True)
    ruta = SALIDA / f"{nombre}.db"
    ruta.unlink(missing_ok=True)
    con = db.conectar(ruta)
    cartera = db.leer_estado(con)
    cartera.update(modo="activo", motivo_modo="replay")
    db.guardar_estado(con, cartera)
    con.commit()
    db.registrar_evento(con, "replay", f"{nombre}: {desde} a {hasta}, usar_llm={usar_llm}")
    dias = velas.index[(velas.fecha.dt.strftime("%Y-%m-%d") >= desde) & (velas.fecha.dt.strftime("%Y-%m-%d") <= hasta)]
    pausas, t0 = 0, time.time()
    for k, i in enumerate(dias):
        if i + 1 >= len(velas):
            break
        ahora = pd.Timestamp(velas.close_time[i] + 60_000, unit="ms", tz="UTC").to_pydatetime()
        r = ciclo.correr_ciclo(con, modelo, reglas, velas=velas.iloc[: i + 1], ahora=ahora,
                               precio_ejecucion=float(velas.open[i + 1]), usar_llm=usar_llm)
        if r["resultado"] == "pausado":
            pausas += 1
            cartera = db.leer_estado(con)
            cartera.update(modo="activo", motivo_modo="replay: reanudado tras pausa registrada")
            db.guardar_estado(con, cartera)
            con.commit()
        if k % 25 == 0:
            print(f"  {nombre}: {k + 1}/{len(dias)} velas, {time.time() - t0:.0f} s", flush=True)
    resumen = metricas(con, nombre, pausas)
    con.close()
    return resumen


def metricas(con, nombre, pausas):
    pat = pd.read_sql("SELECT * FROM patrimonio ORDER BY fecha_vela", con)
    dec = pd.read_sql("SELECT * FROM decisiones ORDER BY fecha_vela", con)
    ords = pd.read_sql("SELECT * FROM ordenes WHERE estado='ejecutada_paper' ORDER BY id", con)
    cartera = db.leer_estado(con)
    ultimo = pat.precio.iloc[-1]
    final = cartera["efectivo"] + cartera["btc"] * ultimo * (1 - config.DESLIZAMIENTO) * (1 - config.COSTO)
    serie = pd.concat([pat.total.iloc[:-1], pd.Series([final])], ignore_index=True)
    ganancias, entrada = [], None
    for o in ords.itertuples():
        if o.lado == "comprar":
            entrada = o.monto + o.costo
        elif entrada is not None:
            ganancias.append(o.monto - o.costo - entrada)
            entrada = None
    if entrada is not None:
        ganancias.append(cartera["btc"] * ultimo * (1 - config.DESLIZAMIENTO) * (1 - config.COSTO) - entrada)
    dec.merge(pat, on="fecha_vela").to_csv(SALIDA / f"{nombre}_decisiones.csv", index=False)
    return {"estrategia": nombre, "inicio": pat.fecha_vela.iloc[0], "fin": pat.fecha_vela.iloc[-1], "ciclos": len(dec),
            "rendimiento_neto": final / config.CAPITAL_INICIAL - 1, "max_drawdown": float((serie / serie.cummax() - 1).min()),
            "operaciones": len(ords) + (1 if cartera["btc"] > 0 else 0), "operaciones_cerradas": len(ganancias),
            "win_rate": float(np.mean([g > 0 for g in ganancias])) if ganancias else None,
            "acciones_rechazadas": int((dec.estado_riesgo == "rechazada").sum()), "pausas": pausas,
            "latencia_llm_media_s": float(dec.latencia_llm.mean()) if dec.latencia_llm.notna().any() else None,
            "patrimonio_final": final}


def comprar_y_mantener(velas, desde, hasta):
    v = velas[(velas.fecha.dt.strftime("%Y-%m-%d") >= desde) & (velas.fecha.dt.strftime("%Y-%m-%d") <= hasta)]
    i0 = v.index[0]
    entrada = float(velas.open[i0 + 1]) * (1 + config.DESLIZAMIENTO) * (1 + config.COSTO)
    btc = config.CAPITAL_INICIAL / entrada
    serie = btc * v.close.iloc[1:].reset_index(drop=True)
    final = serie.iloc[-1] * (1 - config.DESLIZAMIENTO) * (1 - config.COSTO)
    serie.iloc[-1] = final
    return {"estrategia": "comprar_y_mantener", "inicio": v.fecha.iloc[0].strftime("%Y-%m-%d"), "fin": v.fecha.iloc[-1].strftime("%Y-%m-%d"),
            "ciclos": len(v), "rendimiento_neto": final / config.CAPITAL_INICIAL - 1, "max_drawdown": float((serie / serie.cummax() - 1).min()),
            "operaciones": 2, "operaciones_cerradas": 1, "win_rate": float(final > config.CAPITAL_INICIAL), "acciones_rechazadas": 0,
            "pausas": 0, "latencia_llm_media_s": None, "patrimonio_final": final}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--desde", required=True)
    p.add_argument("--hasta", required=True)
    p.add_argument("--sin-llm", action="store_true", help="solo corre la estrategia del modelo sin LLM")
    a = p.parse_args()
    velas = mexc.velas_cerradas(config.SIMBOLO)
    modelo, reglas = Modelo(), mexc.reglas_par(config.SIMBOLO)
    print(f"REPLAY {a.desde} a {a.hasta} | modelo {modelo.version} | costo {config.COSTO:.2%} | deslizamiento {config.DESLIZAMIENTO:.2%}")
    filas = [correr("modelo_sin_llm", velas, a.desde, a.hasta, False, modelo, reglas)]
    if not a.sin_llm:
        filas.append(correr("agente_con_llm", velas, a.desde, a.hasta, True, modelo, reglas))
    filas.append(comprar_y_mantener(velas, a.desde, a.hasta))
    res = pd.DataFrame(filas)
    sufijo = f"{a.desde}_{a.hasta}"
    res.to_csv(SALIDA / f"resumen_{sufijo}.csv", index=False)
    with pd.option_context("display.width", 200, "display.max_columns", 20):
        print(res.drop(columns=["patrimonio_final"]).to_string(index=False, float_format=lambda x: f"{x:.4f}"))


if __name__ == "__main__":
    main()
