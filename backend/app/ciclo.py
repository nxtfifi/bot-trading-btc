import math
from datetime import datetime, timezone

from . import config, db, llm, mexc
from .modelo import ModeloInvalido, variables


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


def evaluar_riesgo(accion, cartera, precio, total_ayer, limites, reglas):
    """Reglas deterministas. La propuesta del LLM nunca las sustituye."""
    total = cartera["efectivo"] + cartera["btc"] * precio
    if cartera["modo"] != "activo":
        return "mantener", "rechazada", f"bot {cartera['modo']}: nuevas órdenes bloqueadas"
    if accion == "mantener":
        return "mantener", "aprobada", "sin cambio de posición"
    if accion == "comprar" and total_ayer and (total / total_ayer - 1) < -limites["PERDIDA_DIARIA_MAX"]:
        return "mantener", "rechazada", "pérdida diaria máxima alcanzada; compras bloqueadas"
    if accion == "comprar":
        disponible = min(cartera["efectivo"], limites["EXPOSICION_MAX"] * total - cartera["btc"] * precio)
        if disponible < reglas["minimo_cotizado"]:
            motivo = "límite de exposición alcanzado" if cartera["btc"] > 0 else "saldo insuficiente"
            return "mantener", "rechazada", f"{motivo} (disponible {disponible:.2f} USDT)"
    if accion == "vender" and cartera["btc"] <= 0:
        return "mantener", "rechazada", "no hay posición que vender (no se permiten cortos)"
    return accion, "aprobada", "aprobada"


def ejecutar_paper(con, accion, cartera, fecha, precio_ref, precio_mercado, limites, reglas):
    """Simulador propio: respeta saldo, paso de cantidad y monto mínimo del par, costo y deslizamiento."""
    paso = reglas["paso_base"]
    if accion == "comprar":
        precio = precio_mercado * (1 + config.DESLIZAMIENTO)
        total = cartera["efectivo"] + cartera["btc"] * precio_mercado
        monto_max = min(cartera["efectivo"], limites["EXPOSICION_MAX"] * total - cartera["btc"] * precio_mercado, reglas["maximo_cotizado"])
        cantidad = math.floor(monto_max / (precio * (1 + config.COSTO)) / paso) * paso
    else:
        precio = precio_mercado * (1 - config.DESLIZAMIENTO)
        cantidad = math.floor(cartera["btc"] / paso + 1e-9) * paso
    cantidad = round(cantidad, 8)
    monto = cantidad * precio
    costo = monto * config.COSTO
    if monto < reglas["minimo_cotizado"] or (accion == "comprar" and monto + costo > cartera["efectivo"] + 1e-9):
        con.execute("INSERT INTO ordenes (fecha_vela, lado, precio_referencia, precio_ejecucion, cantidad, monto, costo, estado, motivo, creada_utc) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)", (fecha, accion, precio_ref, precio, cantidad, monto, 0.0, "rechazada",
                                                     f"monto {monto:.2f} fuera de saldo o menor al mínimo {reglas['minimo_cotizado']}", db.ahora()))
        return False
    if accion == "comprar":
        cartera["efectivo"] -= monto + costo
        cartera["btc"] = round(cartera["btc"] + cantidad, 8)
    else:
        cartera["efectivo"] += monto - costo
        cartera["btc"] = round(cartera["btc"] - cantidad, 8)
    con.execute("INSERT INTO ordenes (fecha_vela, lado, precio_referencia, precio_ejecucion, cantidad, monto, costo, estado, motivo, creada_utc) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)", (fecha, accion, precio_ref, precio, cantidad, monto, costo, "ejecutada_paper",
                                                 f"deslizamiento supuesto {config.DESLIZAMIENTO:.2%}", db.ahora()))
    return True


def correr_ciclo(con, modelo, reglas, velas=None, ahora=None, precio_ejecucion=None, usar_llm=True):
    """Un ciclo: velas cerradas → variables → modelo → LLM → riesgo → Paper → registro.
    velas, ahora y precio_ejecucion solo se inyectan en el replay histórico."""
    cartera = db.leer_estado(con)
    if cartera["modo"] == "detenido":
        return {"resultado": "detenido", "mensaje": "el bot está detenido; no se generan órdenes"}
    ahora = ahora or datetime.now(timezone.utc)
    try:
        velas = mexc.velas_cerradas(config.SIMBOLO, ahora=ahora) if velas is None else velas
    except mexc.DatosInvalidos as exc:
        return pausar(con, cartera, "datos", exc)
    ultima = velas.iloc[-1]
    fecha = ultima.fecha.strftime("%Y-%m-%d")
    if con.execute("SELECT 1 FROM velas_procesadas WHERE fecha_vela=?", (fecha,)).fetchone():
        return {"resultado": "sin_cambios", "mensaje": f"la vela {fecha} ya se procesó; no se repite la operación"}
    edad_h = (ahora.timestamp() * 1000 - ultima.close_time) / 3_600_000
    limites = db.leer_limites(con)
    if edad_h > limites["ANTIGUEDAD_MAX_HORAS"]:
        return pausar(con, cartera, "datos", f"dato atrasado: la última vela cerrada ({fecha}) tiene {edad_h:.0f} h")

    x = variables(velas).iloc[[-1]]
    try:
        pronostico = float(modelo.predecir(x[modelo.columnas])[0])
    except ModeloInvalido as exc:
        return pausar(con, cartera, "modelo", exc)
    precio = float(ultima.close)
    dist, vol = float(x.distancia_sma20.iloc[0]), float(x.volatilidad20.iloc[0])
    senal = modelo.senal(pronostico, dist)

    accion_llm = justificacion = latencia = None
    if usar_llm:
        datos = {"simbolo": config.SIMBOLO, "fecha_vela": fecha, "cierre": round(precio, 2), "pronostico_rendimiento": round(pronostico, 6),
                 "senal_modelo": senal, "distancia_sma20": round(dist, 4), "volatilidad20": round(vol, 4),
                 "posicion_btc": cartera["btc"], "efectivo_usdt": round(cartera["efectivo"], 2)}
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

    # Ejecución y valoración al precio de mercado posterior al cierre (en replay: apertura de t+1).
    try:
        precio_mercado = precio_ejecucion if precio_ejecucion is not None else mexc.precio_actual(config.SIMBOLO)
    except mexc.DatosInvalidos as exc:
        return pausar(con, cartera, "datos", f"sin precio de ejecución: {exc}")
    previo = con.execute("SELECT total FROM patrimonio ORDER BY fecha_vela DESC LIMIT 1").fetchone()
    accion_final, estado_riesgo, motivo = evaluar_riesgo(propuesta, cartera, precio_mercado, previo["total"] if previo else None, limites, reglas)
    if accion_final != "mantener" and not ejecutar_paper(con, accion_final, cartera, fecha, precio, precio_mercado, limites, reglas):
        accion_final, estado_riesgo, motivo = "mantener", "rechazada", "orden rechazada por el simulador (saldo o monto mínimo)"
    total = cartera["efectivo"] + cartera["btc"] * precio_mercado
    con.execute("INSERT INTO decisiones (fecha_vela, cierre, pronostico, distancia_sma20, volatilidad20, senal, accion_llm, justificacion, "
                "latencia_llm, accion_propuesta, accion_final, estado_riesgo, motivo_riesgo, modelo_version, creada_utc) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (fecha, precio, pronostico, dist, vol, senal, accion_llm, justificacion, latencia, propuesta, accion_final, estado_riesgo,
                 motivo, modelo.version, db.ahora()))
    con.execute("INSERT INTO patrimonio VALUES (?,?,?,?,?) ON CONFLICT(fecha_vela) DO NOTHING", (fecha, cartera["efectivo"], cartera["btc"], precio_mercado, total))
    con.execute("INSERT INTO velas_procesadas VALUES (?,?,?)", (fecha, precio, db.ahora()))
    db.guardar_estado(con, cartera)
    con.commit()
    return {"resultado": "procesada", "fecha_vela": fecha, "pronostico": pronostico, "senal": senal, "accion_llm": accion_llm,
            "accion_propuesta": propuesta, "accion_final": accion_final, "estado_riesgo": estado_riesgo, "motivo": motivo, "patrimonio": total}
