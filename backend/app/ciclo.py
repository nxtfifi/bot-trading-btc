import math
from datetime import datetime, timezone

from . import alpaca as fuente
from . import config, db, llm
from .modelo import ModeloInvalido, variables, ventana_completa


def pausar(con, cartera, etapa, motivo):
    db.registrar_error(con, etapa, motivo)
    cartera["modo"], cartera["motivo_modo"] = "pausado", f"{etapa}: {motivo}"[:300]
    db.guardar_estado(con, cartera)
    con.commit()
    return {"resultado": "pausado", "etapa": etapa, "mensaje": str(motivo)}


def propuesta_modelo(senal, cartera):
    if senal == "comprar":
        return "mantener" if cartera["btc"] > 0 else "comprar"
    return "vender" if cartera["btc"] > 0 else "mantener"


def calificar_aciertos(con, velas):
    """Cuando ya cerró la vela siguiente, marca si la decisión acertó: quedó comprado y subió, o quedó en efectivo y bajó."""
    f, ot = velas.fecha.dt.strftime("%Y-%m-%dT%H:%M").tolist(), velas.open_time.tolist()
    cierres = dict(zip(f, velas.close))
    siguiente = {f[i]: f[i + 1] for i in range(len(f) - 1) if ot[i + 1] - ot[i] == fuente.VELA_MS}
    for d in con.execute("SELECT id, fecha_vela, cierre, posicion_final, pronostico, senal FROM decisiones WHERE acierto IS NULL AND rendimiento_siguiente IS NULL").fetchall():
        sig = siguiente.get(d["fecha_vela"])
        if sig is None or sig not in cierres:
            continue
        r = cierres[sig] / d["cierre"] - 1
        acierto = None if r == 0 else int((d["posicion_final"] == "comprado") == (r > 0))
        acierto_modelo = None if r == 0 else int((d["senal"] == "comprar") == (r > 0))
        con.execute("UPDATE decisiones SET rendimiento_siguiente=?, acierto=?, acierto_modelo=? WHERE id=?", (r, acierto, acierto_modelo, d["id"]))


def evaluar_riesgo(accion, cartera, precio, total_inicio_dia, limites, reglas):
    """Reglas deterministas. La propuesta del LLM nunca las sustituye."""
    total = cartera["efectivo"] + cartera["btc"] * precio
    if cartera["modo"] != "activo":
        return "mantener", "rechazada", f"bot {cartera['modo']}: nuevas órdenes bloqueadas"
    if accion == "mantener":
        return "mantener", "aprobada", "sin cambio de posición"
    if accion == "comprar" and cartera["btc"] > 0:
        return "mantener", "aprobada", "ya hay posición abierta: se mantiene (posición objetivo 100 % o 0 %)"
    if accion == "comprar":
        disponible = min(cartera["efectivo"], limites["EXPOSICION_MAX"] * total - cartera["btc"] * precio)
        if disponible < reglas["minimo_cotizado"]:
            motivo = "límite de exposición alcanzado" if cartera["btc"] > 0 else "saldo insuficiente"
            return "mantener", "rechazada", f"{motivo} (disponible {disponible:.2f} USD)"
    if accion == "comprar" and total_inicio_dia and (total / total_inicio_dia - 1) < -limites["PERDIDA_DIARIA_MAX"]:
        return "mantener", "rechazada", "pérdida diaria máxima alcanzada; compras bloqueadas hasta el siguiente día UTC"
    if accion == "vender" and cartera["btc"] <= 0:
        return "mantener", "rechazada", "no hay posición que vender (no se permiten cortos)"
    return accion, "aprobada", "aprobada"


def _registrar_orden(con, fecha, lado, precio_ref, precio, cantidad, monto, costo, estado, motivo):
    con.execute("INSERT INTO ordenes (fecha_vela, lado, precio_referencia, precio_ejecucion, cantidad, monto, costo, estado, motivo, creada_utc) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)", (fecha, lado, precio_ref, precio, cantidad, monto, costo, estado, motivo, db.ahora()))


def ejecutar_paper(con, accion, cartera, fecha, precio_ref, cotizacion, limites, reglas, broker=None):
    """Motor Paper propio: compra al precio de venta (ask) y vende al de compra (bid); respeta saldo, paso y mínimos del par.
    Si hay llaves de Alpaca, la orden también se envía a la cuenta de PAPER y se usa su precio real de llenado."""
    paso = reglas["paso_base"]
    if accion == "comprar":
        precio = cotizacion["venta"]
        total = cartera["efectivo"] + cartera["btc"] * cotizacion["medio"]
        monto_max = min(cartera["efectivo"], limites["EXPOSICION_MAX"] * total - cartera["btc"] * cotizacion["medio"], reglas["maximo_cotizado"])
        cantidad = math.floor(monto_max * 0.999 / (precio * (1 + config.COSTO)) / paso) * paso
    else:
        precio = cotizacion["compra"]
        cantidad = math.floor(cartera["btc"] / paso + 1e-3) * paso
    cantidad = round(cantidad, 9)
    if cantidad < reglas["minimo_base"] or cantidad * precio < reglas["minimo_cotizado"]:
        _registrar_orden(con, fecha, accion, precio_ref, precio, cantidad, cantidad * precio, 0.0, "rechazada",
                         f"cantidad {cantidad} menor al mínimo del par ({reglas['minimo_base']} BTC / {reglas['minimo_cotizado']} USD)")
        return False
    motivo, lleno = "simulador local (sin llaves de Alpaca)", None
    if broker:
        try:
            lleno = broker(accion, cantidad, f"bot-{fecha}-{accion}")
            precio, cantidad, motivo = lleno["precio"], lleno["cantidad"], f"Alpaca paper {lleno['id']}"
        except fuente.OrdenRechazada as exc:
            _registrar_orden(con, fecha, accion, precio_ref, precio, cantidad, cantidad * precio, 0.0, "rechazada", str(exc))
            return False
    monto = cantidad * precio
    if accion == "comprar":
        if lleno and lleno.get("posicion") is not None:
            recibido = max(lleno["posicion"] - cartera["btc"], 0.0)  # Alpaca cobra su comisión en BTC
            costo = (cantidad - recibido) * precio
            cartera["efectivo"] -= monto
            cartera["btc"] = round(lleno["posicion"], 9)
        else:
            costo = monto * config.COSTO
            if monto + costo > cartera["efectivo"] + 1e-6:
                _registrar_orden(con, fecha, accion, precio_ref, precio, cantidad, monto, 0.0, "rechazada", "saldo insuficiente al precio de llenado")
                return False
            cartera["efectivo"] -= monto + costo
            cartera["btc"] = round(cartera["btc"] + cantidad, 9)
        # Plan de la operación, fijado al entrar: tamaño, stop loss y take profit contra el precio real de compra.
        cartera["plan"] = {"entrada": precio, "tamano_usd": round(monto, 2), "cantidad": cartera["btc"], "fecha": fecha,
                           "stop_loss": round(precio * (1 - limites["STOP_LOSS"]), 2), "take_profit": round(precio * (1 + limites["TAKE_PROFIT"]), 2)}
        motivo += f" | plan: tamaño {monto:.2f} USD, SL {cartera['plan']['stop_loss']}, TP {cartera['plan']['take_profit']}"
    else:
        costo = monto * (config.COMISION_ALPACA if lleno else config.COSTO)  # en la venta Alpaca cobra en USD
        cartera["efectivo"] += monto - costo
        resto = lleno["posicion"] if lleno and lleno.get("posicion") is not None else round(max(cartera["btc"] - cantidad, 0.0), 9)
        cartera["btc"] = 0.0 if resto < reglas["minimo_base"] else resto  # polvo de redondeo: no es una posición operable
        if cartera["btc"] == 0:
            cartera.pop("plan", None)
    _registrar_orden(con, fecha, accion, precio_ref, precio, cantidad, monto, costo, "ejecutada_paper", motivo)
    return True


def salida_forzada(cartera, cotizacion):
    """Stop loss / take profit: se evalúan con el precio al que se podría vender (bid). Tienen prioridad sobre el modelo y el LLM."""
    plan = cartera.get("plan")
    if cartera["btc"] <= 0 or not plan:
        return None
    if cotizacion["compra"] <= plan["stop_loss"]:
        return "stop_loss", f"stop loss: bid {cotizacion['compra']:.2f} <= {plan['stop_loss']} (entrada {plan['entrada']:.2f})"
    if cotizacion["compra"] >= plan["take_profit"]:
        return "take_profit", f"take profit: bid {cotizacion['compra']:.2f} >= {plan['take_profit']} (entrada {plan['entrada']:.2f})"
    return None


def correr_ciclo(con, modelo, reglas, velas=None, ahora=None, cotizacion=None, usar_llm=True, broker=None, meta=None):
    """Un ciclo: velas cerradas → variables → modelo → LLM → riesgo → Paper → registro.
    velas, ahora y cotizacion solo se inyectan en el replay histórico y en las pruebas."""
    cartera = db.leer_estado(con)
    if cartera["modo"] == "detenido":
        return {"resultado": "detenido", "mensaje": "el bot está detenido; no se generan órdenes"}
    ahora = ahora or datetime.now(timezone.utc)
    try:
        velas = fuente.velas_cerradas(config.SIMBOLO, ahora=ahora) if velas is None else velas
    except fuente.DatosInvalidos as exc:
        return pausar(con, cartera, "datos", exc)
    calificar_aciertos(con, velas)
    con.commit()
    if meta and meta(con):
        return {"resultado": "detenido", "mensaje": db.leer_estado(con)["motivo_modo"]}
    ultima = velas.iloc[-1]
    fecha = ultima.fecha.strftime("%Y-%m-%dT%H:%M")
    if con.execute("SELECT 1 FROM velas_procesadas WHERE fecha_vela=?", (fecha,)).fetchone():
        return {"resultado": "sin_cambios", "mensaje": f"la vela {fecha} ya se procesó; no se repite la operación"}
    edad_h = (ahora.timestamp() * 1000 - ultima.close_time) / 3_600_000
    limites = db.leer_limites(con)
    if edad_h > limites["ANTIGUEDAD_MAX_HORAS"]:
        return pausar(con, cartera, "datos", f"dato atrasado: la última vela cerrada ({fecha} UTC) tiene {edad_h * 60:.0f} min")
    if not ventana_completa(velas, fuente.VELA_MS).iloc[-1]:
        db.registrar_error(con, "datos", f"vela {fecha}: la ventana de 21 velas tiene intervalos sin operaciones; se espera la siguiente")
        return {"resultado": "ventana_incompleta", "mensaje": "faltan velas consecutivas para calcular los rezagos; no se opera"}

    x = variables(velas).iloc[[-1]]
    try:
        pronostico = float(modelo.predecir(x[modelo.columnas])[0])
    except ModeloInvalido as exc:
        return pausar(con, cartera, "modelo", exc)
    precio = float(ultima.close)
    dist, vol = float(x.distancia_sma20.iloc[0]), float(x.volatilidad20.iloc[0])
    senal = modelo.senal(pronostico, dist)

    try:
        cot = cotizacion or fuente.cotizacion(config.SIMBOLO)
    except fuente.DatosInvalidos as exc:
        return pausar(con, cartera, "datos", f"sin cotización para ejecutar: {exc}")
    forzada = salida_forzada(cartera, cot)

    accion_llm = latencia = None
    salida = None
    if forzada:  # la salida pactada al entrar no se negocia: ni el modelo ni el LLM pueden posponerla
        salida, justificacion = forzada
        propuesta = "vender"
    elif usar_llm:
        datos = {"simbolo": config.SIMBOLO, "fecha_vela": fecha, "cierre": round(precio, 2),
                 "probabilidad_sube" if modelo.tipo == "logistica" else "pronostico_rendimiento": round(pronostico, 4),
                 "senal_modelo": senal, "distancia_sma20": round(dist, 5), "volatilidad20": round(vol, 5),
                 "posicion_btc": cartera["btc"], "efectivo_usd": round(cartera["efectivo"], 2)}
        try:
            r = llm.proponer(datos)
        except llm.LLMNoDisponible as exc:
            return pausar(con, cartera, "llm", exc)
        except llm.RespuestaInvalida as exc:
            return pausar(con, cartera, "llm_json", f"respuesta rechazada tras {config.REINTENTOS} intentos: {exc}")
        accion_llm, justificacion, latencia = r["accion"], r["justificacion"], r["latencia_s"]
        propuesta = accion_llm
    else:
        propuesta = propuesta_modelo(senal, cartera)
        justificacion = "estrategia del modelo sin LLM"
    if salida is None and propuesta == "vender" and cartera["btc"] > 0:
        salida = "senal"

    dia = fecha[:10]
    inicio = con.execute("SELECT total FROM patrimonio WHERE fecha_vela < ? ORDER BY fecha_vela DESC LIMIT 1", (dia,)).fetchone()
    accion_final, estado_riesgo, motivo = evaluar_riesgo(propuesta, cartera, cot["medio"], inicio["total"] if inicio else config.CAPITAL_INICIAL, limites, reglas)
    if accion_final != "mantener" and not ejecutar_paper(con, accion_final, cartera, fecha, precio, cot, limites, reglas, broker):
        accion_final, estado_riesgo, motivo = "mantener", "rechazada", "orden rechazada por el simulador o por Alpaca (ver órdenes)"
    total = cartera["efectivo"] + cartera["btc"] * cot["medio"]
    posicion_final = "comprado" if cartera["btc"] > 0 else "efectivo"
    plan = cartera.get("plan") or {}
    con.execute("INSERT INTO decisiones (fecha_vela, cierre, pronostico, distancia_sma20, volatilidad20, senal, accion_llm, justificacion, "
                "latencia_llm, accion_propuesta, accion_final, estado_riesgo, motivo_riesgo, posicion_final, modelo_version, creada_utc, "
                "tamano_usd, stop_loss, take_profit, salida) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (fecha, precio, pronostico, dist, vol, senal, accion_llm, justificacion, latencia, propuesta, accion_final, estado_riesgo,
                 motivo, posicion_final, modelo.version, db.ahora(), plan.get("tamano_usd"), plan.get("stop_loss"), plan.get("take_profit"),
                 salida if accion_final == "vender" else None))
    con.execute("INSERT INTO patrimonio VALUES (?,?,?,?,?) ON CONFLICT(fecha_vela) DO NOTHING", (fecha, cartera["efectivo"], cartera["btc"], cot["medio"], total))
    con.execute("INSERT INTO velas_procesadas VALUES (?,?,?)", (fecha, precio, db.ahora()))
    db.guardar_estado(con, cartera)
    con.commit()
    return {"resultado": "procesada", "fecha_vela": fecha, "pronostico": pronostico, "senal": senal, "accion_llm": accion_llm,
            "accion_propuesta": propuesta, "accion_final": accion_final, "estado_riesgo": estado_riesgo, "motivo": motivo,
            "posicion_final": posicion_final, "salida": salida, "patrimonio": total}
