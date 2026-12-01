import asyncio
import hmac
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

from . import alpaca, ciclo, config, db, llm
from .modelo import Modelo

ESTADO = {}


def requiere_clave(x_api_key: str = Header(default="")):
    if not config.API_KEY or not hmac.compare_digest(x_api_key.encode(), config.API_KEY.encode()):
        raise HTTPException(status_code=401, detail="Clave de API ausente o incorrecta")


def broker():
    """Con llaves, cada orden aprobada también va a la cuenta de PAPER de Alpaca; sin llaves, solo al simulador local."""
    if not alpaca.hay_llaves():
        return None
    return lambda lado, cantidad, id_cliente: alpaca.enviar_orden(config.SIMBOLO, lado, cantidad, id_cliente)


def revisar_meta(con):
    """True (y deja el bot detenido, sin liquidar) si ya hay META_INTENTOS decisiones calificadas con tasa >= META_TASA."""
    if config.META_INTENTOS <= 0:
        return False
    r = resumen_aciertos(con)
    if r["calificadas"] >= config.META_INTENTOS and r["tasa"] is not None and r["tasa"] >= config.META_TASA:
        cartera = db.leer_estado(con)
        cartera["modo"] = "detenido"
        cartera["motivo_modo"] = f"meta alcanzada: {r['aciertos']} aciertos de {r['calificadas']} ({r['tasa']:.0%})"
        db.guardar_estado(con, cartera)
        con.commit()
        db.registrar_evento(con, "meta", f"{cartera['motivo_modo']}; detenido sin liquidar (btc={cartera['btc']})")
        return True
    return False


def correr():
    con = db.conectar()
    try:
        return ciclo.correr_ciclo(con, ESTADO["modelo"], ESTADO["reglas"], broker=broker(), meta=revisar_meta)
    finally:
        con.close()


async def bucle():
    while True:
        con = db.conectar()
        try:
            activo = db.leer_estado(con)["modo"] == "activo"
        finally:
            con.close()
        if activo:
            try:
                await asyncio.to_thread(correr)
            except Exception as exc:  # cualquier fallo no previsto pausa el bot y queda registrado
                con = db.conectar()
                ciclo.pausar(con, db.leer_estado(con), "ciclo", f"{type(exc).__name__}: {exc}")
                con.close()
        await asyncio.sleep(config.INTERVALO_SEGUNDOS)


@asynccontextmanager
async def vida(app):
    if not config.API_KEY:
        raise RuntimeError("Falta BOT_API_KEY en backend/.env (copie .env.example)")
    ESTADO["modelo"] = Modelo()
    con = db.conectar()
    try:
        ESTADO["reglas"] = alpaca.reglas_par(config.SIMBOLO)
    except (alpaca.DatosInvalidos, alpaca.OrdenRechazada) as exc:
        ESTADO["reglas"] = alpaca.REGLAS_RESPALDO
        db.registrar_error(con, "datos", f"sin reglas del par en Alpaca, se usan las de respaldo: {exc}")
    cartera = db.leer_estado(con)
    db.registrar_evento(con, "reinicio", f"backend iniciado; estado recuperado: modo={cartera['modo']}, efectivo={cartera['efectivo']:.2f}, "
                                         f"btc={cartera['btc']}; Alpaca paper: {'conectado' if alpaca.hay_llaves() else 'sin llaves, solo simulador local'}")
    con.close()
    tarea = asyncio.create_task(bucle())
    yield
    tarea.cancel()


app = FastAPI(title="Agente de trading BTC/USD (paper)", version=config.VERSION, lifespan=vida,
              description="Todos los endpoints salvo /salud requieren el encabezado X-API-Key. Solo existe la cuenta de paper; no hay ruta de órdenes reales.")


def resumen_aciertos(con):
    f = con.execute("SELECT COUNT(acierto) n, SUM(acierto) a, COUNT(acierto_modelo) nm, SUM(acierto_modelo) am, COUNT(*) total FROM decisiones").fetchone()
    return {"decisiones": f["total"], "calificadas": f["n"], "aciertos": f["a"] or 0, "tasa": (f["a"] / f["n"]) if f["n"] else None,
            "tasa_modelo": (f["am"] / f["nm"]) if f["nm"] else None}


@app.get("/salud")
def salud():
    return {"ok": True, "version": config.VERSION}


@app.get("/estado", dependencies=[Depends(requiere_clave)])
def estado():
    con = db.conectar()
    try:
        q = lambda sql: [dict(r) for r in con.execute(sql)]
        ultima = q("SELECT * FROM decisiones ORDER BY id DESC LIMIT 1")
        return {"version": config.VERSION, "simbolo": config.SIMBOLO, "frecuencia": "5 min", "modelo": ESTADO["modelo"].version,
                "tipo_modelo": ESTADO["modelo"].tipo, "regla": ESTADO["modelo"].contrato["regla"], "cartera": db.leer_estado(con),
                "limites": db.leer_limites(con), "costo": config.COSTO, "reglas_par": ESTADO["reglas"], "alpaca_paper": alpaca.hay_llaves(),
                "aciertos": resumen_aciertos(con), "ultima_decision": ultima[0] if ultima else None,
                "decisiones": q("SELECT fecha_vela, senal, accion_llm, accion_propuesta, accion_final, estado_riesgo, posicion_final, salida, rendimiento_siguiente, acierto "
                                "FROM decisiones ORDER BY id DESC LIMIT 12"),
                "ordenes": q("SELECT * FROM ordenes ORDER BY id DESC LIMIT 10"),
                "patrimonio": q("SELECT * FROM patrimonio ORDER BY fecha_vela DESC LIMIT 300")[::-1],
                "errores": q("SELECT * FROM errores ORDER BY id DESC LIMIT 8"), "eventos": q("SELECT * FROM eventos ORDER BY id DESC LIMIT 8")}
    finally:
        con.close()


@app.post("/control/{accion}", dependencies=[Depends(requiere_clave)])
def control(accion: str):
    modos = {"iniciar": "activo", "pausar": "pausado", "detener": "detenido"}
    if accion not in modos:
        raise HTTPException(status_code=400, detail="Acción no válida: use iniciar, pausar o detener")
    con = db.conectar()
    try:
        cartera = db.leer_estado(con)
        cartera["modo"], cartera["motivo_modo"] = modos[accion], f"{accion} por el usuario"
        db.guardar_estado(con, cartera)
        con.commit()
        db.registrar_evento(con, accion, f"modo={cartera['modo']}; detener no liquida la posición (btc={cartera['btc']})")
        return {"modo": cartera["modo"], "posicion_btc": cartera["btc"]}
    finally:
        con.close()


@app.post("/posicion/liquidar", dependencies=[Depends(requiere_clave)])
def liquidar():
    """Acción explícita y separada de 'detener': vende toda la posición en Paper al precio actual."""
    con = db.conectar()
    try:
        cartera = db.leer_estado(con)
        if cartera["btc"] <= 0:
            raise HTTPException(status_code=409, detail="No hay posición que liquidar")
        try:
            cot = alpaca.cotizacion(config.SIMBOLO)
        except alpaca.DatosInvalidos as exc:
            raise HTTPException(status_code=503, detail=f"Sin cotización de Alpaca: {exc}") from exc
        ok = ciclo.ejecutar_paper(con, "vender", cartera, "liquidar-" + db.ahora()[:16], cot["medio"], cot, db.leer_limites(con), ESTADO["reglas"], broker())
        db.guardar_estado(con, cartera)
        con.commit()
        db.registrar_evento(con, "liquidar", f"ejecutada={ok} precio_compra={cot['compra']}")
        return {"ejecutada": ok, "cartera": cartera}
    finally:
        con.close()


class Limites(BaseModel):
    EXPOSICION_MAX: float | None = None
    PERDIDA_DIARIA_MAX: float | None = None
    ANTIGUEDAD_MAX_HORAS: float | None = None
    STOP_LOSS: float | None = None
    TAKE_PROFIT: float | None = None


@app.get("/config", dependencies=[Depends(requiere_clave)])
def ver_config():
    con = db.conectar()
    try:
        return {"limites": db.leer_limites(con), "rangos": config.LIMITES_EDITABLES, "costo": config.COSTO,
                "capital_inicial": config.CAPITAL_INICIAL, "intervalo_segundos": config.INTERVALO_SEGUNDOS, "llm": config.OLLAMA_MODELO}
    finally:
        con.close()


@app.put("/config", dependencies=[Depends(requiere_clave)])
def cambiar_config(cambios: Limites):
    con = db.conectar()
    try:
        limites = db.leer_limites(con)
        for clave, valor in cambios.model_dump(exclude_none=True).items():
            lo, hi = config.LIMITES_EDITABLES[clave]
            if not lo <= valor <= hi:
                raise HTTPException(status_code=422, detail=f"{clave} debe estar entre {lo} y {hi}")
            limites[clave] = valor
        db.guardar_limites(con, limites)
        con.commit()
        db.registrar_evento(con, "config", str(limites))
        return {"limites": limites}
    finally:
        con.close()


@app.post("/ciclo", dependencies=[Depends(requiere_clave)])
def ciclo_manual():
    return correr()


@app.get("/llm/info", dependencies=[Depends(requiere_clave)])
def llm_info():
    try:
        return llm.info()
    except llm.LLMNoDisponible as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/alpaca/cuenta", dependencies=[Depends(requiere_clave)])
def alpaca_cuenta():
    """Conciliación: lo que dice la cuenta de paper de Alpaca contra el registro local."""
    if not alpaca.hay_llaves():
        raise HTTPException(status_code=409, detail="Sin llaves de Alpaca en backend/.env; el bot opera solo con el simulador local")
    try:
        return alpaca.cuenta()
    except (alpaca.DatosInvalidos, alpaca.OrdenRechazada) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
