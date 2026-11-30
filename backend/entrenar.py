"""Entrena, selecciona con VA, congela y evalúa TE una sola vez. Genera el modelo versionado que carga el agente.

Uso: python entrenar.py
"""
import hashlib
import json
import platform
import sys
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import sklearn
from sklearn.linear_model import LinearRegression
from sklearn.preprocessing import StandardScaler

from app import config, mexc
from app.modelo import INDICADORES, LAGS, objetivo, variables

VERSION = config.MODELO_DIR.name
SALIDA = config.RAIZ / "resultados"
UMBRALES = [0.0, 0.001, 0.002, 0.003, 0.005]
COSTO_PRACTICA = 0.001


def simular(t, senal, costo, capital=100_000.0):
    """Señal al cierre de t, ejecución en la apertura de t+1, valoración al cierre de t+1.
    Sin cortos ni apalancamiento; costo solo cuando cambia la posición; se liquida al último cierre."""
    efectivo, btc, filas, cerradas, entrada, ops = capital, 0.0, [], [], None, 0
    for i, fila in enumerate(t.itertuples()):
        precio, costo_dia = fila.open_sig, 0.0
        if senal[i] and btc == 0:
            btc = efectivo / (precio * (1 + costo))
            costo_dia = btc * precio * costo
            entrada, efectivo, ops = efectivo, 0.0, ops + 1
        elif not senal[i] and btc > 0:
            bruto = btc * precio
            costo_dia = bruto * costo
            efectivo, btc, ops = bruto - costo_dia, 0.0, ops + 1
            cerradas.append(efectivo - entrada)
        if i == len(t) - 1 and btc > 0:
            bruto = btc * fila.close_sig
            costo_dia += bruto * costo
            efectivo, btc, ops = bruto - bruto * costo, 0.0, ops + 1
            cerradas.append(efectivo - entrada)
        total = efectivo + btc * fila.close_sig
        filas.append({"fecha_ejecucion": fila.fecha_obj, "precio_ejecucion": precio, "senal": "comprar" if senal[i] else "efectivo",
                      "posicion_btc": btc, "efectivo": efectivo, "costos": costo_dia, "patrimonio": total})
    sim = pd.DataFrame(filas)
    pat = sim.patrimonio
    return sim, {"rendimiento_neto": pat.iloc[-1] / capital - 1, "max_drawdown": float((pat / pat.cummax() - 1).min()),
                 "operaciones": ops, "operaciones_cerradas": len(cerradas),
                 "win_rate": (np.mean([g > 0 for g in cerradas]) if cerradas else None), "costos_totales": float(sim.costos.sum())}


def metricas(pred, real):
    err = pred - real
    no_cero = (real != 0) & (pred != 0)
    return {"MAE": float(np.mean(np.abs(err))), "RMSE": float(np.sqrt(np.mean(err ** 2))),
            "precision_direccional": float(np.mean(np.sign(pred[no_cero]) == np.sign(real[no_cero]))) if no_cero.any() else None}


def main():
    t0 = time.time()
    df = mexc.velas_cerradas(config.SIMBOLO)
    datos = pd.concat([df[["fecha", "open", "close"]], variables(df), objetivo(df).rename("y")], axis=1)
    datos["open_sig"], datos["close_sig"] = df.open.shift(-1), df.close.shift(-1)
    datos["fecha_obj"] = df.fecha.shift(-1)
    futura = datos.iloc[[-1]]
    datos = datos.dropna().reset_index(drop=True)
    n = len(datos)
    a, b = int(n * 0.70), int(n * 0.85)
    tr, va, te = datos.iloc[:a], datos.iloc[a:b], datos.iloc[b:]
    assert tr.fecha_obj.max() < va.fecha_obj.min() and va.fecha_obj.max() < te.fecha_obj.min(), "Particiones traslapadas"
    particiones = pd.DataFrame([{"conjunto": k, "ejemplos": len(v), "primera_emision": v.fecha.min().date(), "ultima_emision": v.fecha.max().date(),
                                 "primer_objetivo": v.fecha_obj.min().date(), "ultimo_objetivo": v.fecha_obj.max().date()}
                                for k, v in (("TR", tr), ("VA", va), ("TE", te))])

    candidatos = {"cero": None, "lineal_rezagos": LAGS, "lineal_indicadores": LAGS + INDICADORES}
    exp, ajustes = [], {}
    for nombre, cols in candidatos.items():
        if cols is None:
            preds = {k: np.zeros(len(v)) for k, v in (("TR", tr), ("VA", va))}
        else:
            esc = StandardScaler().fit(tr[cols])
            mod = LinearRegression().fit(esc.transform(tr[cols]), tr.y)
            ajustes[nombre] = (cols, esc, mod)
            preds = {k: mod.predict(esc.transform(v[cols])) for k, v in (("TR", tr), ("VA", va))}
        for k, v in (("TR", tr), ("VA", va)):
            exp.append({"capitulo": "agente", "modelo": nombre, "conjunto": k, "variables": "cero" if cols is None else "+".join(["20 rezagos"] + [c for c in cols if c in INDICADORES]),
                        "semilla": "no aplica", "dispositivo": "CPU", **metricas(preds[k], v.y.to_numpy())})
    exp = pd.DataFrame(exp)
    va_rmse = exp[(exp.conjunto == "VA") & (exp.modelo != "cero")].set_index("modelo").RMSE
    elegido = va_rmse.idxmin()
    cols, esc, mod = ajustes[elegido]

    # Regla de señal: umbral y filtro SMA20 elegidos con el rendimiento neto de VA (empate: menor drawdown).
    pred_va = mod.predict(esc.transform(va[cols]))
    reglas = []
    for u in UMBRALES:
        for filtro in (False, True):
            senal = (pred_va > u) & ((va.distancia_sma20 > 0).to_numpy() if filtro else True)
            _, m = simular(va, senal, COSTO_PRACTICA)
            reglas.append({"umbral": u, "filtro_sma20": filtro, **{f"VA_{k}": v for k, v in m.items()}})
    reglas = pd.DataFrame(reglas).sort_values(["VA_rendimiento_neto", "VA_max_drawdown"], ascending=[False, False])
    regla = reglas.iloc[0]
    umbral, filtro = float(regla.umbral), bool(regla.filtro_sma20)

    # Configuración congelada. Desde aquí se abre TE una sola vez.
    carpeta = config.MODELO_DIR
    carpeta.mkdir(parents=True, exist_ok=True)
    (carpeta / "modelo.json").write_text(json.dumps({"columnas": cols, "coef": mod.coef_.tolist(), "intercepto": float(mod.intercept_)}, indent=1), encoding="utf-8")
    (carpeta / "escalador.json").write_text(json.dumps({"columnas": cols, "media": esc.mean_.tolist(), "escala": esc.scale_.tolist(),
                                                         "ajustado_con": "TR"}, indent=1), encoding="utf-8")

    pred_te = mod.predict(esc.transform(te[cols]))
    senal_te = (pred_te > umbral) & ((te.distancia_sma20 > 0).to_numpy() if filtro else True)
    m_te = metricas(pred_te, te.y.to_numpy())
    resultados_te = {}
    for costo in (COSTO_PRACTICA, config.COSTO):
        sim, m = simular(te, senal_te, costo)
        _, bh = simular(te, np.ones(len(te), bool), costo)
        resultados_te[f"costo_{costo:.4f}"] = {"estrategia": m, "comprar_y_mantener": bh}
        if costo == COSTO_PRACTICA:
            SALIDA.mkdir(exist_ok=True)
            sim.to_csv(SALIDA / "simulacion_TE.csv", index=False)

    exp = pd.concat([exp, pd.DataFrame([{"capitulo": "agente", "modelo": elegido, "conjunto": "TE", "variables": "configuración final congelada",
                                         "semilla": "no aplica", "dispositivo": "CPU", **m_te}])])
    exp.to_csv(SALIDA / "experimentos.csv", index=False)
    reglas.to_csv(SALIDA / "reglas_VA.csv", index=False)
    particiones.to_csv(SALIDA / "particiones.csv", index=False)
    pd.DataFrame({"fecha_emision": te.fecha.dt.date, "fecha_objetivo": te.fecha_obj.dt.date, "real": te.y, "estimado": pred_te,
                  "error": pred_te - te.y, "senal": np.where(senal_te, "comprar", "efectivo")}).to_csv(SALIDA / "predicciones_TE.csv", index=False)
    pf = float(mod.predict(esc.transform(futura[cols]))[0])
    sf = pf > umbral and (not filtro or float(futura.distancia_sma20.iloc[0]) > 0)
    pd.DataFrame([{"fecha_corte": futura.fecha.iloc[0].date(), "proximo_periodo": (futura.fecha.iloc[0] + pd.Timedelta(days=1)).date(),
                   "rendimiento_estimado": pf, "senal": "comprar" if sf else "efectivo", "real": None}]).to_csv(SALIDA / "prediccion_futura.csv", index=False)

    datos_hash = hashlib.sha256(pd.util.hash_pandas_object(df[["open_time", "close"]]).values.tobytes()).hexdigest()
    contrato = {"version": VERSION, "simbolo": config.SIMBOLO, "frecuencia": "1d", "fuente": "MEXC /api/v3/klines",
                "objetivo": "close[t+1]/close[t] - 1", "variables": cols, "modelo": "LinearRegression (elegido con RMSE de VA)",
                "regla": {"umbral": umbral, "filtro_sma20": filtro, "criterio": "rendimiento neto de VA con costo 0.10%"},
                "particiones": json.loads(particiones.to_json(orient="records", date_format="iso")),
                "rmse_va": va_rmse.to_dict(), "te": {"metricas": m_te, "simulacion": resultados_te},
                "datos_sha256": datos_hash, "entrenado_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "entorno": {"python": sys.version.split()[0], "sklearn": sklearn.__version__, "pandas": pd.__version__,
                            "plataforma": platform.platform()}, "segundos": round(time.time() - t0, 1),
                "sha256": {f: hashlib.sha256((carpeta / f).read_bytes()).hexdigest() for f in ("modelo.json", "escalador.json")}}
    (carpeta / "contrato.json").write_text(json.dumps(contrato, indent=1, ensure_ascii=False, default=str), encoding="utf-8")

    print(particiones.to_string(index=False))
    print("\nRMSE VA:", va_rmse.round(6).to_dict(), "| cero:", round(exp[(exp.modelo == "cero") & (exp.conjunto == "VA")].RMSE.iloc[0], 6))
    print(f"Elegido: {elegido} | regla: umbral={umbral} filtro_sma20={filtro} | VA neto {regla.VA_rendimiento_neto:+.2%}")
    print("TE:", {k: round(v, 5) if isinstance(v, float) else v for k, v in m_te.items()})
    for k, v in resultados_te.items():
        print(f"TE {k}: estrategia {v['estrategia']['rendimiento_neto']:+.2%} (DD {v['estrategia']['max_drawdown']:.1%}, "
              f"ops {v['estrategia']['operaciones']}) | comprar y mantener {v['comprar_y_mantener']['rendimiento_neto']:+.2%}")
    print("Pronóstico futuro:", round(pf, 5), "comprar" if sf else "efectivo")


if __name__ == "__main__":
    main()
