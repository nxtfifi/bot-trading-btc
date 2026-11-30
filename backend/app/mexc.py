import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import pandas as pd

from . import config

BASE = "https://api.mexc.com/api/v3"
DIA_MS = 86_400_000

# Solo se usan endpoints públicos de lectura. No hay ninguna ruta de órdenes reales en este código.


class DatosInvalidos(Exception):
    pass


def _get(url):
    for intento in range(1, config.REINTENTOS + 1):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "bot-trading-btc"}), timeout=20) as r:
                return json.load(r)
        except urllib.error.HTTPError as exc:
            if exc.code != 429 or intento == config.REINTENTOS:
                raise DatosInvalidos(f"MEXC respondió {exc.code} tras {intento} intento(s); se pausan nuevas decisiones") from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            if intento == config.REINTENTOS:
                raise DatosInvalidos(f"MEXC sin respuesta tras {intento} intentos ({exc}); revise la conexión") from exc
        time.sleep(2 ** intento)


def validar_velas(df, ahora):
    if df.empty:
        raise DatosInvalidos("Conjunto vacío: MEXC no devolvió velas")
    if df.open_time.duplicated().any():
        raise DatosInvalidos(f"Fechas duplicadas: {int(df.open_time.duplicated().sum())} vela(s)")
    if not df.open_time.is_monotonic_increasing:
        raise DatosInvalidos("Velas desordenadas")
    precios = df[["open", "high", "low", "close"]]
    if precios.isna().any().any() or (precios <= 0).any().any():
        raise DatosInvalidos("Precios no positivos o faltantes")
    if (df.open_time % DIA_MS != 0).any():
        raise DatosInvalidos("Hay velas que no empiezan a las 00:00 UTC; la frecuencia no es diaria")
    if (df.open_time.diff().dropna() != DIA_MS).any():
        raise DatosInvalidos("Hay huecos en el calendario diario")
    if (df.close_time >= ahora.timestamp() * 1000).any():
        raise DatosInvalidos("Se recibió una vela aún abierta")


def velas_cerradas(simbolo, desde=None, ahora=None):
    ahora = ahora or datetime.now(timezone.utc)
    inicio = datetime.fromisoformat(desde or config.HISTORIA_DESDE).replace(tzinfo=timezone.utc)
    velas = {}
    while inicio < ahora:
        fin = min(inicio + timedelta(days=450), ahora)
        for v in _get(f"{BASE}/klines?symbol={simbolo}&interval=1d&startTime={int(inicio.timestamp() * 1000)}&endTime={int(fin.timestamp() * 1000)}&limit=500"):
            velas[v[0]] = v
        inicio = fin
    df = pd.DataFrame([velas[k][:8] for k in sorted(velas)],
                      columns=["open_time", "open", "high", "low", "close", "volume", "close_time", "volume_quote"])
    if df.empty:
        raise DatosInvalidos(f"Conjunto vacío: MEXC no devolvió velas para {simbolo}")
    df[["open", "high", "low", "close", "volume"]] = df[["open", "high", "low", "close", "volume"]].astype(float)
    df = df[df.close_time < ahora.timestamp() * 1000].reset_index(drop=True)
    validar_velas(df, ahora)
    df["fecha"] = pd.to_datetime(df.open_time, unit="ms", utc=True)
    return df


def precio_actual(simbolo):
    return float(_get(f"{BASE}/ticker/price?symbol={simbolo}")["price"])


def reglas_par(simbolo):
    datos = _get(f"{BASE}/exchangeInfo?symbol={simbolo}")
    par = next((s for s in datos.get("symbols", []) if s["symbol"] == simbolo), None)
    if par is None:
        raise DatosInvalidos(f"MEXC no reconoce el par {simbolo}")
    return {"paso_base": float(par["baseSizePrecision"]), "decimales_precio": int(par["quotePrecision"]),
            "minimo_cotizado": float(par["quoteAmountPrecision"]), "maximo_cotizado": float(par["maxQuoteAmount"])}


REGLAS_RESPALDO = {"paso_base": 0.000001, "decimales_precio": 2, "minimo_cotizado": 1.0, "maximo_cotizado": 4_000_000.0}
