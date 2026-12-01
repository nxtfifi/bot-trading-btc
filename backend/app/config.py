import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parents[1]
load_dotenv(RAIZ / ".env")


def _num(nombre, defecto):
    return float(os.getenv(nombre, defecto))


VERSION = "0.3.0"
API_KEY = os.getenv("BOT_API_KEY", "")
SIMBOLO = os.getenv("SIMBOLO", "BTC/USD")
ALPACA_API_KEY = os.getenv("ALPACA_API_KEY", "")
ALPACA_SECRET_KEY = os.getenv("ALPACA_SECRET_KEY", "")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")
OLLAMA_MODELO = os.getenv("OLLAMA_MODELO", "llama3.2:3b")
DB_PATH = Path(os.getenv("DB_PATH", RAIZ / "data" / "bot.db"))
MODELO_DIR = RAIZ / os.getenv("MODELO_DIR", "modelos/logistica-5min-v1")
HISTORIA_DESDE = os.getenv("HISTORIA_DESDE", "2026-08-01")

# Límites de riesgo: se leen de la configuración del servidor; el LLM no puede cambiarlos.
CAPITAL_INICIAL = _num("CAPITAL_INICIAL", 50_000)
COMISION_ALPACA = _num("COMISION_ALPACA", 0.0025)  # comisión taker de cripto en Alpaca; se registra como costo real
COSTO = _num("COSTO", COMISION_ALPACA)  # el simulador local cobra lo mismo que Alpaca, para que backtest y vivo coincidan
EXPOSICION_MAX = _num("EXPOSICION_MAX", 1.0)
PERDIDA_DIARIA_MAX = _num("PERDIDA_DIARIA_MAX", 0.05)
# Salidas por operación, fijadas al entrar contra el precio de compra. Se revisan al cierre de cada vela, antes del LLM.
STOP_LOSS = _num("STOP_LOSS", 0.006)
TAKE_PROFIT = _num("TAKE_PROFIT", 0.012)
ANTIGUEDAD_MAX_HORAS = _num("ANTIGUEDAD_MAX_HORAS", 0.25)
INTERVALO_SEGUNDOS = int(_num("INTERVALO_SEGUNDOS", 20))
REINTENTOS = int(_num("REINTENTOS", 3))
# Paro automático para la demostración: al tener META_INTENTOS decisiones calificadas, se detiene si la tasa de aciertos
# es >= META_TASA; si no, sigue hasta alcanzarla. META_INTENTOS=0 lo desactiva. Detener no liquida la posición.
META_INTENTOS = int(_num("META_INTENTOS", 10))
META_TASA = _num("META_TASA", 0.20)

LIMITES_EDITABLES = {"EXPOSICION_MAX": (0.0, 1.0), "PERDIDA_DIARIA_MAX": (0.0, 0.5), "ANTIGUEDAD_MAX_HORAS": (0.1, 96.0),
                     "STOP_LOSS": (0.001, 0.1), "TAKE_PROFIT": (0.001, 0.2)}
