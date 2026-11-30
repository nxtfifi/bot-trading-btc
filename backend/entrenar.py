"""Entrena, selecciona con VA, congela y evalúa TE una sola vez. Genera el modelo versionado que carga el agente.

Frecuencia: velas de 5 minutos de BTC/USD en Alpaca. Métrica principal: aciertos (precisión direccional).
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
from sklearn.linear_model import LinearRegression, LogisticRegression
from sklearn.preprocessing import StandardScaler

from app import alpaca, config
from app.modelo import INDICADORES, LAGS, MICRO, objetivo, variables, ventana_completa

VERSION = config.MODELO_DIR.name
SALIDA = config.RAIZ / "resultados"
UMBRALES = {"logistica": [0.0, 0.005, 0.01, 0.02, 0.03], "lineal": [0.0, 0.00002, 0.00005, 0.0001, 0.0002]}
DESLIZAMIENTO = 0.0002  # medio diferencial compra-venta observado en Alpaca (~0.04 %)


def aciertos(senal, real):
    """Acierto: quedó comprado y la vela siguiente subió, o quedó en efectivo y bajó. Sin cambio de precio = no se cuenta."""
    valido = real != 0
    ok = np.where(senal, real > 0, real < 0)
    return float(ok[valido].mean())


def direccional(pred, base, real):
    valido = (real != 0) & (pred != base)
    return float(np.mean(np.sign(pred[valido] - base) == np.sign(real[valido])))


def simular(t, senal, capital=50_000.0):
    """Señal al cierre de t, ejecución a la apertura de t+1 con deslizamiento, valoración al cierre de t+1."""
    eq, pos, ops, entrada, cerradas, serie = capital, False, 0, None, [], []
    for i, f in enumerate(t.itertuples()):
        if senal[i] and not pos:
            eq *= (1 - DESLIZAMIENTO) * f.close_sig / f.open_sig
            pos, ops, entrada = True, ops + 1, serie[-1] if serie else capital
        elif senal[i] and pos:
            eq *= f.close_sig / prev
        elif not senal[i] and pos:
            eq *= f.open_sig / prev * (1 - DESLIZAMIENTO)
            pos, ops = False, ops + 1
            cerradas.append(eq - entrada)
        prev = f.close_sig
        serie.append(eq)
    s = pd.Series(serie)
    return {"rendimiento_neto": s.iloc[-1] / capital - 1, "max_drawdown": float((s / s.cummax() - 1).min()), "operaciones": ops,
            "win_rate": float(np.mean([g > 0 for g in cerradas])) if cerradas else None}


def main():
    t0 = time.time()
    df = alpaca.velas_cerradas(config.SIMBOLO, desde=config.HISTORIA_DESDE)
    SALIDA.mkdir(exist_ok=True)
    df.to_csv(SALIDA / "datos_btcusd_5min.csv.gz", index=False)
    datos = pd.concat([df[["fecha", "open", "close"]], variables(df), objetivo(df).rename("y")], axis=1)
    datos["open_sig"], datos["close_sig"], datos["fecha_obj"] = df.open.shift(-1), df.close.shift(-1), df.fecha.shift(-1)
    siguiente_contigua = df.open_time.shift(-1) - df.open_time == alpaca.VELA_MS
    valido = ventana_completa(df, alpaca.VELA_MS) & siguiente_contigua
    descartadas = int((~valido).sum())
    datos = datos[valido].dropna().reset_index(drop=True)
    n = len(datos)
    a, b = int(n * 0.70), int(n * 0.85)
    tr, va, te = datos.iloc[:a], datos.iloc[a:b], datos.iloc[b:]
    assert tr.fecha_obj.max() < va.fecha_obj.min() and va.fecha_obj.max() < te.fecha_obj.min(), "Particiones traslapadas"
    particiones = pd.DataFrame([{"conjunto": k, "ejemplos": len(v), "primera_emision": v.fecha.min(), "ultima_emision": v.fecha.max(),
                                 "primer_objetivo": v.fecha_obj.min(), "ultimo_objetivo": v.fecha_obj.max(),
                                 "proporcion_sube": float((v.y > 0).mean())} for k, v in (("TR", tr), ("VA", va), ("TE", te))])

    candidatos = {"lineal_rezagos": ("lineal", LAGS), "lineal_indicadores": ("lineal", LAGS + INDICADORES),
                  "logistica_rezagos": ("logistica", LAGS), "logistica_completa": ("logistica", LAGS + INDICADORES + MICRO)}
    exp, ajustes = [], {}
    for k, v in (("TR", tr), ("VA", va)):
        exp += [{"modelo": "siempre_efectivo", "conjunto": k, "aciertos": aciertos(np.zeros(len(v), bool), v.y.to_numpy())},
                {"modelo": "siempre_comprado", "conjunto": k, "aciertos": aciertos(np.ones(len(v), bool), v.y.to_numpy())}]
    for nombre, (tipo, cols) in candidatos.items():
        esc = StandardScaler().fit(tr[cols])
        if tipo == "logistica":
            mod = LogisticRegression(max_iter=3000).fit(esc.transform(tr[cols]), tr.y > 0)
            pred = lambda v: mod.predict_proba(esc.transform(v[cols]))[:, 1]
            base = 0.5
        else:
            mod = LinearRegression().fit(esc.transform(tr[cols]), tr.y)
            pred = lambda v: mod.predict(esc.transform(v[cols]))
            base = 0.0
        ajustes[nombre] = (tipo, cols, esc, mod, pred, base)
        for k, v in (("TR", tr), ("VA", va)):
            p = pred(v)
            exp.append({"modelo": nombre, "conjunto": k, "variables": len(cols), "aciertos": aciertos(p > base, v.y.to_numpy()),
                        "precision_direccional": direccional(p, base, v.y.to_numpy()),
                        "RMSE": float(np.sqrt(np.mean((p - v.y) ** 2))) if tipo == "lineal" else None})
    exp = pd.DataFrame(exp)
    va_dir = exp[(exp.conjunto == "VA") & exp.precision_direccional.notna()].set_index("modelo").precision_direccional
    elegido = va_dir.idxmax()
    tipo, cols, esc, mod, pred, base = ajustes[elegido]

    p_va = pred(va)
    reglas = []
    for u in UMBRALES[tipo]:
        s = p_va > base + u
        reglas.append({"umbral": u, "VA_aciertos": aciertos(s, va.y.to_numpy()), "VA_fraccion_comprado": float(s.mean()),
                       **{f"VA_{k}": v for k, v in simular(va, s).items()}})
    reglas = pd.DataFrame(reglas).sort_values(["VA_aciertos", "VA_rendimiento_neto"], ascending=False)
    umbral = float(reglas.iloc[0].umbral)

    # Configuración congelada. Desde aquí se abre TE una sola vez.
    carpeta = config.MODELO_DIR
    carpeta.mkdir(parents=True, exist_ok=True)
    coef = mod.coef_.ravel()
    intercepto = float(np.ravel(mod.intercept_)[0])
    (carpeta / "modelo.json").write_text(json.dumps({"tipo": tipo, "columnas": cols, "coef": coef.tolist(), "intercepto": intercepto}, indent=1), encoding="utf-8")
    (carpeta / "escalador.json").write_text(json.dumps({"columnas": cols, "media": esc.mean_.tolist(), "escala": esc.scale_.tolist(),
                                                         "ajustado_con": "TR"}, indent=1), encoding="utf-8")
    p_te = pred(te)
    s_te = p_te > base + umbral
    te_m = {"aciertos": aciertos(s_te, te.y.to_numpy()), "precision_direccional": direccional(p_te, base, te.y.to_numpy()),
            "aciertos_siempre_efectivo": aciertos(np.zeros(len(te), bool), te.y.to_numpy()),
            "aciertos_siempre_comprado": aciertos(np.ones(len(te), bool), te.y.to_numpy()),
            "fraccion_comprado": float(s_te.mean()), "estrategia": simular(te, s_te), "comprar_y_mantener": simular(te, np.ones(len(te), bool))}
    exp = pd.concat([exp, pd.DataFrame([{"modelo": elegido, "conjunto": "TE", "variables": len(cols), "aciertos": te_m["aciertos"],
                                         "precision_direccional": te_m["precision_direccional"]}])])
    exp.insert(0, "dispositivo", "CPU")
    exp.to_csv(SALIDA / "experimentos.csv", index=False)
    reglas.to_csv(SALIDA / "reglas_VA.csv", index=False)
    particiones.to_csv(SALIDA / "particiones.csv", index=False)
    pd.DataFrame({"emision": te.fecha, "objetivo": te.fecha_obj, "real": te.y, "estimado": p_te, "senal": np.where(s_te, "comprar", "efectivo"),
                  "acierto": np.where(te.y == 0, None, np.where(s_te, te.y > 0, te.y < 0))}).to_csv(SALIDA / "predicciones_TE.csv", index=False)

    contrato = {"version": VERSION, "simbolo": config.SIMBOLO, "frecuencia": "5Min", "fuente": "Alpaca crypto v1beta3 /bars",
                "objetivo": "close[t+1]/close[t] - 1 (vela siguiente de 5 min, solo si es contigua)", "variables": cols,
                "modelo": f"{elegido} (elegido con la precisión direccional de VA)",
                "regla": {"umbral": umbral, "base": base, "filtro_sma20": False, "criterio": "aciertos de VA; empate: rendimiento neto"},
                "particiones": json.loads(particiones.to_json(orient="records", date_format="iso")), "velas_descartadas_por_huecos": descartadas,
                "va_precision_direccional": va_dir.to_dict(), "te": te_m,
                "datos_sha256": hashlib.sha256(pd.util.hash_pandas_object(df[["open_time", "close"]]).values.tobytes()).hexdigest(),
                "entrenado_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "entorno": {"python": sys.version.split()[0], "sklearn": sklearn.__version__, "pandas": pd.__version__, "plataforma": platform.platform()},
                "segundos": round(time.time() - t0, 1),
                "sha256": {f: hashlib.sha256((carpeta / f).read_bytes()).hexdigest() for f in ("modelo.json", "escalador.json")}}
    (carpeta / "contrato.json").write_text(json.dumps(contrato, indent=1, ensure_ascii=False, default=str), encoding="utf-8")

    with pd.option_context("display.width", 200):
        print(particiones.to_string(index=False))
        print(exp.to_string(index=False, float_format=lambda v: f"{v:.4f}"))
        print(reglas.to_string(index=False, float_format=lambda v: f"{v:.4f}"))
    print(f"\nElegido: {elegido} | umbral {umbral} | velas descartadas por huecos: {descartadas}")
    print("TE:", json.dumps(te_m, indent=1, default=str))


if __name__ == "__main__":
    main()
