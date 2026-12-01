"""REPLAY histórico: repite el ciclo real del agente vela por vela (5 min) sobre datos pasados de Alpaca.

Sus resultados se guardan aparte (resultados/replay/) y nunca se mezclan con la operación en vivo.
Cada vela usa solo la historia cerrada hasta ese momento y se ejecuta a la apertura de la vela siguiente,
comprando al precio de venta y vendiendo al de compra (diferencial supuesto: 0.04 %) y pagando la comisión
de Alpaca (0.25 % por lado, config.COSTO). Aplica el mismo stop loss / take profit que el bot en vivo.

Uso: python replay.py --desde 2026-11-12T20:15 --hasta 2026-11-30T17:50 [--sin-llm]
"""
import argparse
import time

import numpy as np
import pandas as pd

from app import alpaca, ciclo, config, db
from app.modelo import Modelo

SALIDA = config.RAIZ / "resultados" / "replay"
MEDIO_DIFERENCIAL = 0.0002


def correr(nombre, velas, idx, usar_llm, modelo, reglas):
    SALIDA.mkdir(parents=True, exist_ok=True)
    ruta = SALIDA / f"{nombre}.db"
    ruta.unlink(missing_ok=True)
    con = db.conectar(ruta)
    cartera = db.leer_estado(con)
    cartera.update(modo="activo", motivo_modo="replay")
    db.guardar_estado(con, cartera)
    con.commit()
    db.registrar_evento(con, "replay", f"{nombre}: {len(idx)} velas, usar_llm={usar_llm}")
    pausas, t0 = 0, time.time()
    for k, i in enumerate(idx):
        ahora = pd.Timestamp(int(velas.close_time[i]) + 30_000, unit="ms", tz="UTC").to_pydatetime()
        apertura = float(velas.open[i + 1])
        cot = {"compra": apertura * (1 - MEDIO_DIFERENCIAL), "venta": apertura * (1 + MEDIO_DIFERENCIAL), "medio": apertura}
        r = ciclo.correr_ciclo(con, modelo, reglas, velas=velas.iloc[max(0, i - 60): i + 1], ahora=ahora, cotizacion=cot, usar_llm=usar_llm)
        if r["resultado"] == "pausado":
            pausas += 1
            cartera = db.leer_estado(con)
            cartera.update(modo="activo", motivo_modo="replay: reanudado tras pausa registrada")
            db.guardar_estado(con, cartera)
            con.commit()
        if k % 250 == 0:
            print(f"  {nombre}: {k + 1}/{len(idx)} velas, {time.time() - t0:.0f} s", flush=True)
    ciclo.calificar_aciertos(con, velas.iloc[max(0, idx[-1] - 2): idx[-1] + 2])
    con.commit()
    resumen = metricas(con, nombre, pausas, float(velas.close[idx[-1] + 1]))
    con.close()
    return resumen


def metricas(con, nombre, pausas, ultimo):
    pat = pd.read_sql("SELECT * FROM patrimonio ORDER BY fecha_vela", con)
    dec = pd.read_sql("SELECT * FROM decisiones ORDER BY fecha_vela", con)
    ords = pd.read_sql("SELECT * FROM ordenes WHERE estado='ejecutada_paper' ORDER BY id", con)
    cartera = db.leer_estado(con)
    final = cartera["efectivo"] + cartera["btc"] * ultimo * (1 - MEDIO_DIFERENCIAL)
    serie = pd.concat([pat.total, pd.Series([final])], ignore_index=True)
    ganancias, entrada = [], None
    for o in ords.itertuples():
        if o.lado == "comprar":
            entrada = o.monto + o.costo
        elif entrada is not None:
            ganancias.append(o.monto - o.costo - entrada)
            entrada = None
    if entrada is not None:
        ganancias.append(cartera["btc"] * ultimo * (1 - MEDIO_DIFERENCIAL) - entrada)
    dec.to_csv(SALIDA / f"{nombre}_decisiones.csv", index=False)
    cal = dec.dropna(subset=["acierto"])
    cierres_dia = pat.assign(dia=pat.fecha_vela.str[:10]).groupby("dia").total.last().reset_index(drop=True)
    diario = pd.concat([pd.Series([config.CAPITAL_INICIAL]), cierres_dia], ignore_index=True).pct_change().dropna()
    salidas = dec.salida.value_counts().to_dict()
    return {"estrategia": nombre, "inicio": dec.fecha_vela.iloc[0], "fin": dec.fecha_vela.iloc[-1], "ciclos": len(dec),
            "aciertos": float(cal.acierto.mean()), "calificadas": len(cal), "aciertos_del_modelo": float(cal.acierto_modelo.mean()),
            "rendimiento_neto": final / config.CAPITAL_INICIAL - 1, "max_drawdown": float((serie / serie.cummax() - 1).min()),
            "operaciones": len(ords) + (1 if cartera["btc"] > 0 else 0), "win_rate": float(np.mean([g > 0 for g in ganancias])) if ganancias else None,
            "acciones_rechazadas": int((dec.estado_riesgo == "rechazada").sum()), "pausas": pausas,
            "costos_usd": float(ords.costo.sum()), "dias_positivos": float((diario > 0).mean()), "peor_dia": float(diario.min()),
            "salidas_senal": salidas.get("senal", 0), "salidas_stop": salidas.get("stop_loss", 0), "salidas_take": salidas.get("take_profit", 0),
            "latencia_llm_media_s": float(dec.latencia_llm.mean()) if dec.latencia_llm.notna().any() else None}


def referencias(velas, idx):
    """Aciertos de las referencias ingenuas sobre las mismas velas, y comprar y mantener con el mismo diferencial."""
    r = (velas.close.shift(-1) / velas.close - 1).iloc[idx]
    contigua = (velas.open_time.shift(-1) - velas.open_time).iloc[idx] == alpaca.VELA_MS
    r = r[contigua & (r != 0)]
    entrada = float(velas.open[idx[0] + 1]) * (1 + MEDIO_DIFERENCIAL) * (1 + config.COSTO)
    serie = config.CAPITAL_INICIAL / entrada * velas.close.iloc[idx[0] + 1: idx[-1] + 2].reset_index(drop=True)
    serie.iloc[-1] *= (1 - MEDIO_DIFERENCIAL) * (1 - config.COSTO)
    base = {"inicio": velas.fecha_vela[idx[0]], "fin": velas.fecha_vela[idx[-1]], "ciclos": len(idx), "calificadas": len(r)}
    return [{"estrategia": "siempre_en_efectivo", **base, "aciertos": float((r < 0).mean()), "rendimiento_neto": 0.0, "max_drawdown": 0.0, "operaciones": 0},
            {"estrategia": "comprar_y_mantener", **base, "aciertos": float((r > 0).mean()), "rendimiento_neto": serie.iloc[-1] / config.CAPITAL_INICIAL - 1,
             "max_drawdown": float((serie / serie.cummax() - 1).min()), "operaciones": 2}]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--desde", required=True)
    p.add_argument("--hasta", required=True)
    p.add_argument("--sin-llm", action="store_true", help="solo corre la estrategia del modelo sin LLM")
    a = p.parse_args()
    velas = alpaca.velas_cerradas(config.SIMBOLO, desde=config.HISTORIA_DESDE)
    velas["fecha_vela"] = velas.fecha.dt.strftime("%Y-%m-%dT%H:%M")
    idx = velas.index[(velas.fecha_vela >= a.desde) & (velas.fecha_vela <= a.hasta)]
    idx = [i for i in idx if i + 1 < len(velas)]
    modelo, reglas = Modelo(), alpaca.REGLAS_RESPALDO
    print(f"REPLAY {a.desde} a {a.hasta} ({len(idx)} velas de 5 min) | modelo {modelo.version} | costo {config.COSTO:.2%} | diferencial {2 * MEDIO_DIFERENCIAL:.2%}")
    filas = [correr("modelo_sin_llm", velas, idx, False, modelo, reglas)]
    if not a.sin_llm:
        filas.append(correr("agente_con_llm", velas, idx, True, modelo, reglas))
    filas += referencias(velas, idx)
    res = pd.DataFrame(filas)
    res.to_csv(SALIDA / f"resumen_{a.desde[:10]}_{a.hasta[:10]}.csv", index=False)
    with pd.option_context("display.width", 250, "display.max_columns", 20):
        print(res.to_string(index=False, float_format=lambda x: f"{x:.4f}"))


if __name__ == "__main__":
    main()
