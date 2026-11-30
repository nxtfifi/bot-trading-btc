# Agente de trading BTC/USDT — v0.1.0

Agente financiero de **paper trading** sobre BTC/USDT diario. En cada vela cerrada de MEXC repite el mismo ciclo:

1. **Observa** los datos.
2. **Consulta** un modelo predictivo congelado.
3. **Pide una propuesta** a un **LLM local (Ollama)**.
4. Pasa la propuesta por **controles de riesgo deterministas**.
5. **Simula** la orden en un motor Paper propio.
6. **Registra** todo en SQLite.

El bot nunca envía órdenes reales.

Autor: Felix García · Ciencia de Datos Aplicada a la Economía, IBERO León.

## Tecnologías en uso

| Capa | Tecnología | Uso |
|---|---|---|
| Backend | Python 3.11, FastAPI, Uvicorn | API autenticada y ciclo programado |
| Datos | API pública spot de MEXC (`klines`, `ticker/price`, `exchangeInfo`) | Velas diarias cerradas, precio de ejecución y reglas del par |
| Modelo | pandas, NumPy, scikit-learn | Regresión lineal con 20 rezagos, versionada con contrato y hash |
| IA | Ollama 0.40 + `llama3.2:3b` (Q4_K_M) en GPU local RTX 3050 | Propone comprar / mantener / vender con justificación en JSON |
| Persistencia | SQLite | Velas procesadas, decisiones, órdenes, patrimonio, errores y eventos |
| UI | Vue 3, Vite, TypeScript | Panel con controles; Vue fue la recomendación del profesor del 17-nov |
| Pruebas | pytest, httpx | Nueve errores del protocolo y controles de riesgo |

## Arquitectura

```
UI (Vue + TS) ──proxy de Vite con X-API-Key del servidor──► FastAPI (clave obligatoria)
                                                             │
     MEXC (solo lectura) ◄── velas cerradas, precio, reglas ─┤
     Modelo congelado (modelos/<versión>) ◄── pronóstico ────┤
     Ollama local 127.0.0.1 ◄── datos estructurados ─────────┤  (sin claves, sin herramientas)
     Riesgo determinista ◄── propuesta validada ─────────────┤  (el LLM no puede saltarlo)
     Motor Paper + SQLite ◄── orden aprobada ────────────────┘
```

## Modelo (`backend/entrenar.py`)

- **Datos:** BTCUSDT diario de MEXC desde agosto de 2019. Objetivo: `close[t+1]/close[t] − 1`.
- **Particiones por fecha del objetivo:**

  | Conjunto | Proporción | Periodo | Ejemplos |
  |---|---|---|---|
  | TR | 70 % | 22-ago-2019 a 22-sep-2024 | 1,859 |
  | VA | 15 % | 23-sep-2024 a 26-oct-2025 | 399 |
  | TE | 15 % | 27-oct-2025 a 29-nov-2026 | 399 |

- **Ajuste:** el escalador y los coeficientes se ajustan **solo con TR**.
- **Selección con VA:**
  - Por RMSE de VA ganó la lineal con rezagos (0.022781), contra 0.022788 de la lineal con indicadores y 0.022888 del pronóstico cero.
  - La regla de señal se eligió con el rendimiento neto de VA (costo 0.10 %): umbral 0 y sin filtro SMA20.
- **TE se evaluó una sola vez** con la configuración congelada. En `resultados/` están el detalle de las particiones, los experimentos, las reglas probadas, las predicciones de TE, la simulación y el pronóstico futuro.
- **Artefactos:** `modelos/lineal-20-rezagos-v2/` guarda `modelo.json`, `escalador.json` y `contrato.json`. El contrato registra variables, regla, particiones, métricas, entorno y el hash SHA-256 de cada archivo. El backend se niega a arrancar si un archivo no coincide con su hash.
- **Modelos profundos:** el MLP y la LSTM entrenados en T4 durante los avances (capítulo 8) no superaron a la regresión lineal en VA. Por eso el agente usa la lineal, como permite el protocolo. Esa comparación vive en los entregables del equipo.

## Ciclo del agente (`backend/app/ciclo.py`)

1. **Datos.** Toma solo velas **cerradas** y valida que el conjunto no esté vacío, que no haya duplicados ni desorden, que los precios sean positivos, que la frecuencia sea diaria, que no haya huecos y que no se cuele una vela abierta. Revisa además la antigüedad del dato.
2. **Variables y pronóstico.** Calcula las variables con la misma función del entrenamiento (`modelo.variables`) y obtiene el pronóstico del modelo congelado.
3. **Propuesta del LLM.** Ollama recibe datos estructurados y debe responder JSON con `accion`, `simbolo`, `fecha_vela` y `justificacion`.
   - Se valida la acción contra la lista blanca y se exige que el símbolo y la fecha coincidan y que haya justificación.
   - Hay reintentos limitados con espera creciente. Si el LLM sigue sin responder o respondiendo mal, el bot se **pausa** sin operar.
4. **Riesgo.** Aplica las reglas en este orden:
   - bot no activo;
   - pérdida diaria máxima;
   - exposición máxima;
   - saldo insuficiente;
   - venta sin posición (no hay cortos ni apalancamiento).
5. **Paper.** Ejecuta al precio de mercado posterior al cierre. Respeta el paso de cantidad (0.000001 BTC) y el monto mínimo (1 USDT) que publica MEXC en `exchangeInfo`. Aplica costo de 0.0 % y un deslizamiento supuesto de 0.05 %. Las órdenes rechazadas también se registran.
6. **Registro.** Guarda decisión, orden, patrimonio y la vela procesada en una sola transacción. **Una vela nunca se procesa dos veces**, ni siquiera después de reiniciar el backend.

**Límites:**
- Capital inicial: 50,000 USDT.
- Exposición máxima: 100 % del patrimonio.
- Pérdida diaria máxima: 5 %.
- Antigüedad máxima del dato: 36 h.

Viven en la configuración del servidor. Solo se cambian con `PUT /config` (que pide la clave y tiene rangos permitidos) y el LLM no tiene acceso a ellos. **Detener no liquida**: bloquea órdenes nuevas y deja la posición como está. Para cerrar la posición hay una acción aparte, `POST /posicion/liquidar`.

## Seguridad

- **El LLM no recibe claves ni herramientas.** Solo ve datos de mercado y de cartera, con la instrucción de tratarlos como datos. Corre en `127.0.0.1` y `GET /llm/info` muestra la versión, el modelo, la cuantización, la memoria de GPU usada y la latencia, como evidencia de que no hay inferencia en la nube.
- **Ollama no trae autenticación propia.** Solo escucha en `127.0.0.1`, y la única vía de acceso desde fuera es el backend, que exige `X-API-Key`. La clave se compara en tiempo constante y se rechaza si falta o es incorrecta (401).
- **La clave vive solo en `backend/.env`,** que está en `.gitignore`. El repo incluye `.env.example` sin valores reales. La UI no guarda la clave: el proxy de Vite la agrega del lado del servidor, así que no aparece en el bundle ni en variables `VITE_`.
- **Solo lectura en MEXC:** el código no tiene ninguna ruta de órdenes reales ni usa claves de MEXC.

## Resultados

### REPLAY histórico (`backend/replay.py`)

Corre el ciclo real del agente vela por vela sobre el periodo TE, del 27-oct-2025 al 28-nov-2026 (398 ciclos). Cada vela usa solo la historia disponible hasta ese día y se ejecuta a la apertura del día siguiente. Las tres estrategias usan el mismo periodo, capital, costo (0 %) y deslizamiento (0.05 %). Es una **repetición histórica**: sus resultados se guardan aparte de la operación en vivo.

| Estrategia | Rendimiento neto | Máx. drawdown | Operaciones | Win Rate | Acciones rechazadas | Latencia LLM |
|---|---|---|---|---|---|---|
| Modelo sin LLM | −53.5 % | −53.6 % | 182 | 50.5 % | 0 | — |
| **Agente con LLM** | **−39.5 %** | −42.0 % | 42 | 42.9 % | 357 | 1.35 s |
| Comprar y mantener | −48.0 % | −48.1 % | 2 | — | 0 | — |

**Cómo leer estos números:**
- **Contexto del mercado.** En el periodo TE, BTC cayó de unos 115 mil a 60 mil USDT. Sin posiciones cortas, ninguna estrategia de solo compra podía ganar dinero de forma sistemática.
- **Aporte del LLM.** El agente perdió 14 puntos menos que el modelo solo y 8.5 puntos menos que comprar y mantener, porque operó mucho menos (42 operaciones contra 182). Es un resultado de un solo periodo bajista, no una prueba de que el LLM agregue valor en general.
- **Acciones rechazadas.** La mayoría son propuestas de "comprar" cuando la posición ya estaba completa. El riesgo las bloquea por el límite de exposición, y eso demuestra que el LLM no puede saltarse las reglas.
- **Pronóstico.** En TE, el modelo tuvo RMSE de 0.02332 (el pronóstico cero, 0.02306) y precisión direccional de 46.4 %. **No supera a pronosticar cero fuera de muestra**: el rendimiento diario de BTC es casi impredecible con sus propios rezagos.

### Operación en vivo

El backend corre con `INTERVALO_SEGUNDOS=300` y procesa cada vela diaria nueva en cuanto cierra (00:00 UTC). El primer ciclo en vivo procesó la vela del 29-nov-2026: pronóstico +0.076 %, el LLM propuso comprar, riesgo aprobó y la orden se ejecutó en Paper. La frecuencia diaria no se acelera artificialmente.

## Cómo correrlo

```bash
# 1. Backend
cd backend
python -m venv .venv && .venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env               # cambia BOT_API_KEY por una clave larga
python entrenar.py                   # opcional: regenera el modelo (ya viene versionado)
python -m pytest -q                  # 14 pruebas de controles
uvicorn app.main:app --port 8000     # documentación en http://127.0.0.1:8000/docs

# 2. LLM local
ollama pull llama3.2:3b

# 3. UI
cd frontend
npm install
npm run dev                          # http://localhost:5173

# 4. Replay (opcional)
cd backend
python replay.py --desde 2025-10-27 --hasta 2026-11-28
```

| Método | Ruta | Para qué sirve |
|---|---|---|
| GET | `/salud` | Disponibilidad y versión (no pide clave) |
| GET | `/estado` | Cartera, límites, última decisión, órdenes, patrimonio, errores y eventos |
| POST | `/control/iniciar` · `/pausar` · `/detener` | Cambiar el modo (detener no liquida) |
| POST | `/posicion/liquidar` | Vender toda la posición en Paper |
| GET / PUT | `/config` | Ver o cambiar límites dentro de rangos permitidos |
| POST | `/ciclo` | Correr un ciclo manual |
| GET | `/llm/info` | Evidencia de Ollama local |

## Errores demostrados (`backend/tests/test_controles.py`)

| # | Escenario | Respuesta del agente |
|---|---|---|
| 1 | MEXC sin respuesta o con límite 429 | 3 intentos con espera de 2 s y 4 s; después se pausa sin operar |
| 2 | Dato atrasado | Se pausa con el motivo y la antigüedad en horas |
| 3 | Ollama detenido | Se pausa y registra el error `llm` |
| 4 | JSON inválido, acción o símbolo no permitido | Se rechaza, se pausa y no opera |
| 5 | Clave incorrecta o ausente | 401 en todas las rutas protegidas, incluidas iniciar, detener y configuración |
| 6 | Saldo insuficiente | Compra rechazada |
| 7 | Evento duplicado | `sin_cambios`; no hay segunda orden |
| 8 | Reinicio del backend | El estado se recupera de SQLite sin duplicar órdenes |
| 9 | Botón detener | Bloquea órdenes y conserva la posición |

## Historial de commits / versiones

| Versión | Commit | Qué incluye | Tecnologías |
|---|---|---|---|
| 0.0.1 | `chore: estructura inicial del bot` | Carpetas, `.gitignore`, dependencias, `.env.example` | Git, Python |
| 0.0.1 | `feat: datos de MEXC y modelo lineal de 20 rezagos` | Descarga paginada de velas cerradas, validación y pronóstico | MEXC API, pandas, scikit-learn |
| 0.0.1 | `feat: ciclo paper con riesgo, LLM local y API` | Motor Paper, controles de riesgo, cliente Ollama, SQLite, endpoints con clave | FastAPI, SQLite, Ollama |
| 0.0.1 | `feat: panel en Vue + Vite + TypeScript` | Panel de estado y botones, proxy con la clave del lado del servidor | Vue 3, Vite, TypeScript |
| 0.0.1 | `docs: README de la versión 0.0.1` | Primer README | Markdown |
| 0.1.0 | `feat: modelo versionado con contrato, seleccionado con VA y evaluado una vez en TE` | `entrenar.py`, artefactos con hash, resultados de TE | scikit-learn, JSON, SHA-256 |
| 0.1.0 | `feat: agente con reglas del par MEXC, deslizamiento, reintentos, pausa automática, liquidación explícita y configuración protegida` | Ciclo completo del agente según el protocolo | FastAPI, MEXC API, Ollama, SQLite |
| 0.1.0 | `test: nueve errores del protocolo y controles de riesgo automatizados` | 14 pruebas | pytest, httpx |
| 0.1.0 | `feat: panel con pronóstico, indicadores, estado de riesgo, límites y registros` | UI completa del agente | Vue 3, Vite, TypeScript |
| 0.1.0 | `feat: replay histórico y README de la versión 0.1.0` | Comparación modelo, agente y comprar y mantener | pandas, Ollama |

## Límites conocidos

- **El modelo no le gana al pronóstico cero en TE.** La estrategia no es rentable en un mercado bajista sin poder vender en corto.
- **Una sola configuración:** hay un solo activo y un solo periodo de prueba. Los resultados del replay no garantizan nada sobre el futuro.
- **Deslizamiento fijo:** el 0.05 % es un supuesto; no se modeló la profundidad del libro.
