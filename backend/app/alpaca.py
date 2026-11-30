"""Alpaca: datos de cripto (públicos) y órdenes en la cuenta de PAPER trading.

Las llaves viven solo en backend/.env. Este módulo se niega a usar cualquier URL que no sea la de paper.
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import pandas as pd

from . import config

DATOS = "https://data.alpaca.markets/v1beta3/crypto/us"
PAPER = "https://paper-api.alpaca.markets"
MINUTOS = 5
VELA_MS = MINUTOS * 60_000


class DatosInvalidos(Exception):
    pass


class OrdenRechazada(Exception):
    pass


def _cabeceras():
    h = {"User-Agent": "bot-trading-btc", "Accept": "application/json"}
    if config.ALPACA_API_KEY and config.ALPACA_SECRET_KEY:
        h.update({"APCA-API-KEY-ID": config.ALPACA_API_KEY, "APCA-API-SECRET-KEY": config.ALPACA_SECRET_KEY})
    return h


def _pedir(url, metodo="GET", cuerpo=None):
    if not url.startswith((DATOS, PAPER)):
        raise OrdenRechazada(f"URL no permitida: solo datos públicos y la cuenta de paper ({url[:40]})")
    for intento in range(1, config.REINTENTOS + 1):
        try:
            req = urllib.request.Request(url, method=metodo, headers={**_cabeceras(), "Content-Type": "application/json"},
                                         data=json.dumps(cuerpo).encode() if cuerpo is not None else None)
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except urllib.error.HTTPError as exc:
            detalle = exc.read().decode(errors="replace")[:200]
            if exc.code in (401, 403):
                raise DatosInvalidos(f"Alpaca rechazó las llaves ({exc.code}); revise ALPACA_API_KEY y ALPACA_SECRET_KEY en .env") from exc
            if 400 <= exc.code < 500 and exc.code != 429:
                error = DatosInvalidos if url.startswith(DATOS) else OrdenRechazada
                raise error(f"Alpaca respondió {exc.code}: {detalle}") from exc
            if intento == config.REINTENTOS:
                raise DatosInvalidos(f"Alpaca respondió {exc.code} tras {intento} intento(s); se pausan nuevas decisiones") from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            if intento == config.REINTENTOS:
                raise DatosInvalidos(f"Alpaca sin respuesta tras {intento} intentos ({exc}); revise la conexión") from exc
        time.sleep(2 ** intento)


def validar_velas(df, ahora):
    if df.empty:
        raise DatosInvalidos("Conjunto vacío: Alpaca no devolvió velas")
    if df.open_time.duplicated().any():
        raise DatosInvalidos(f"Fechas duplicadas: {int(df.open_time.duplicated().sum())} vela(s)")
    if not df.open_time.is_monotonic_increasing:
        raise DatosInvalidos("Velas desordenadas")
    precios = df[["open", "high", "low", "close", "vwap"]]
    if precios.isna().any().any() or (precios <= 0).any().any():
        raise DatosInvalidos("Precios no positivos o faltantes")
    if (df.open_time % VELA_MS != 0).any():
        raise DatosInvalidos(f"Hay velas que no empiezan en múltiplos de {MINUTOS} min; la frecuencia no coincide")
    if (df.close_time >= ahora.timestamp() * 1000).any():
        raise DatosInvalidos("Se recibió una vela aún abierta")


def velas_cerradas(simbolo, desde=None, ahora=None):
    """Velas de 5 min cerradas. Un intervalo sin operaciones no genera vela: no se inventa ni se rellena."""
    ahora = ahora or datetime.now(timezone.utc)
    inicio = datetime.fromisoformat(desde).replace(tzinfo=timezone.utc) if desde else ahora - timedelta(days=2)
    filas, token = [], None
    while True:
        q = {"symbols": simbolo, "timeframe": f"{MINUTOS}Min", "start": inicio.strftime("%Y-%m-%dT%H:%M:%SZ"),
             "end": ahora.strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": 10000, "sort": "asc"}
        if token:
            q["page_token"] = token
        d = _pedir(f"{DATOS}/bars?" + urllib.parse.urlencode(q))
        filas += (d.get("bars") or {}).get(simbolo, [])
        token = d.get("next_page_token")
        if not token:
            break
    if not filas:
        raise DatosInvalidos(f"Conjunto vacío: Alpaca no devolvió velas para {simbolo}")
    df = pd.DataFrame(filas).rename(columns={"o": "open", "h": "high", "l": "low", "c": "close", "v": "volume", "vw": "vwap", "n": "operaciones"})
    df["fecha"] = pd.to_datetime(df.t, utc=True)
    df["open_time"] = (df.fecha - pd.Timestamp(0, tz="UTC")) // pd.Timedelta(milliseconds=1)
    df["close_time"] = df.open_time + VELA_MS - 1
    df = df[df.close_time < ahora.timestamp() * 1000].drop(columns="t").reset_index(drop=True)
    validar_velas(df, ahora)
    return df


def cotizacion(simbolo):
    q = _pedir(f"{DATOS}/latest/quotes?" + urllib.parse.urlencode({"symbols": simbolo}))["quotes"][simbolo]
    if q["bp"] <= 0 or q["ap"] <= 0 or q["ap"] < q["bp"]:
        raise DatosInvalidos(f"Cotización inválida: compra {q['bp']} venta {q['ap']}")
    return {"compra": float(q["bp"]), "venta": float(q["ap"]), "medio": (q["bp"] + q["ap"]) / 2}


def precio_actual(simbolo):
    return cotizacion(simbolo)["medio"]


REGLAS_RESPALDO = {"paso_base": 0.000000001, "minimo_base": 0.0001, "minimo_cotizado": 1.0, "maximo_cotizado": 200_000.0}


def reglas_par(simbolo):
    if not config.ALPACA_API_KEY:
        return REGLAS_RESPALDO
    a = _pedir(f"{PAPER}/v2/assets/{urllib.parse.quote(simbolo, safe='')}")
    if not a.get("tradable"):
        raise DatosInvalidos(f"Alpaca no permite operar {simbolo}")
    return {"paso_base": float(a.get("min_trade_increment") or REGLAS_RESPALDO["paso_base"]),
            "minimo_base": float(a.get("min_order_size") or REGLAS_RESPALDO["minimo_base"]),
            "minimo_cotizado": 1.0, "maximo_cotizado": 200_000.0}


def hay_llaves():
    return bool(config.ALPACA_API_KEY and config.ALPACA_SECRET_KEY)


def enviar_orden(simbolo, lado, cantidad, id_cliente):
    """Orden de mercado en la cuenta PAPER. Devuelve el precio y la cantidad realmente llenados."""
    cuerpo = {"symbol": simbolo, "qty": f"{cantidad:.9f}".rstrip("0").rstrip("."), "side": "buy" if lado == "comprar" else "sell",
              "type": "market", "time_in_force": "gtc", "client_order_id": id_cliente[:48]}
    try:
        orden = _pedir(f"{PAPER}/v2/orders", "POST", cuerpo)
    except OrdenRechazada as exc:
        if "client_order_id" in str(exc):  # la misma vela ya se envió: se recupera, no se duplica
            orden = _pedir(f"{PAPER}/v2/orders:by_client_order_id?" + urllib.parse.urlencode({"client_order_id": id_cliente[:48]}))
        else:
            raise
    for _ in range(15):
        if orden["status"] == "filled":
            return {"id": orden["id"], "precio": float(orden["filled_avg_price"]), "cantidad": float(orden["filled_qty"]),
                    "posicion": posicion(simbolo)}
        if orden["status"] in ("canceled", "expired", "rejected"):
            raise OrdenRechazada(f"Alpaca dejó la orden en estado {orden['status']}")
        time.sleep(1)
        orden = _pedir(f"{PAPER}/v2/orders/{orden['id']}")
    raise OrdenRechazada(f"La orden {orden['id']} no se llenó en 15 s (estado {orden['status']})")


def posicion(simbolo):
    """Cantidad real en la cuenta de paper. Alpaca descuenta su comisión de cripto del activo recibido."""
    try:
        return float(_pedir(f"{PAPER}/v2/positions/{simbolo.replace('/', '')}")["qty"])
    except OrdenRechazada:  # 404: sin posición
        return 0.0


def cuenta():
    a = _pedir(f"{PAPER}/v2/account")
    return {"efectivo": float(a["cash"]), "patrimonio": float(a["equity"]), "btc": posicion(config.SIMBOLO), "estado": a["status"]}
