import hashlib
import json

import numpy as np
import pandas as pd

from . import config

VENTANA = 20
LAGS = [f"lag_{k}" for k in range(VENTANA)]
INDICADORES = ["distancia_sma20", "volatilidad20"]


class ModeloInvalido(Exception):
    pass


def variables(df):
    """Mismas variables en entrenamiento y en producción; todas usan solo historia hasta t."""
    r = df.close / df.close.shift(1) - 1
    x = pd.DataFrame({f"lag_{k}": r.shift(k) for k in range(VENTANA)}, index=df.index)
    x["distancia_sma20"] = df.close / df.close.rolling(20).mean() - 1
    x["volatilidad20"] = r.rolling(20).std()
    return x


def objetivo(df):
    return df.close.shift(-1) / df.close - 1


def _sha(ruta):
    return hashlib.sha256(ruta.read_bytes()).hexdigest()


class Modelo:
    """Modelo congelado: coeficientes y escalador ajustados solo con TR, cargados desde disco."""

    def __init__(self, carpeta=None):
        carpeta = carpeta or config.MODELO_DIR
        try:
            self.contrato = json.loads((carpeta / "contrato.json").read_text(encoding="utf-8"))
            pesos = json.loads((carpeta / "modelo.json").read_text(encoding="utf-8"))
            esc = json.loads((carpeta / "escalador.json").read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ModeloInvalido(f"Falta un archivo del modelo en {carpeta}: corra 'python entrenar.py'") from exc
        for nombre, esperado in self.contrato["sha256"].items():
            if _sha(carpeta / nombre) != esperado:
                raise ModeloInvalido(f"{nombre} no coincide con el hash del contrato; el modelo fue modificado")
        self.columnas = self.contrato["variables"]
        if esc["columnas"] != self.columnas or pesos["columnas"] != self.columnas:
            raise ModeloInvalido("Las columnas del escalador o del modelo no coinciden con el contrato")
        self.media = np.array(esc["media"])
        self.escala = np.array(esc["escala"])
        self.coef = np.array(pesos["coef"])
        self.intercepto = float(pesos["intercepto"])
        self.version = self.contrato["version"]
        self.umbral = float(self.contrato["regla"]["umbral"])
        self.filtro_sma = bool(self.contrato["regla"]["filtro_sma20"])

    def predecir(self, x):
        if list(x.columns) != self.columnas:
            raise ModeloInvalido(f"Se esperaban las columnas {self.columnas}, llegaron {list(x.columns)}")
        valores = x.to_numpy(dtype=float)
        if not np.isfinite(valores).all():
            raise ModeloInvalido("Hay variables no finitas; faltan velas previas para calcularlas")
        pred = ((valores - self.media) / self.escala) @ self.coef + self.intercepto
        if not np.isfinite(pred).all():
            raise ModeloInvalido("Pronóstico no finito")
        return pred

    def senal(self, pronostico, distancia_sma20):
        if pronostico > self.umbral and (not self.filtro_sma or distancia_sma20 > 0):
            return "comprar"
        return "vender"
