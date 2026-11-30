# Agente de trading BTC/USD — v0.2.0

Agente financiero de **paper trading** sobre BTC/USD con **velas de 5 minutos de Alpaca**. En cada vela cerrada repite el mismo ciclo:

1. **Observa** los datos.
2. **Consulta** un modelo predictivo congelado.
3. **Pide una propuesta** a un **LLM local (Ollama)**.
4. Pasa la propuesta por **controles de riesgo deterministas**.
5. **Ejecuta la orden en Paper**: en el simulador propio y, si hay llaves, también en la cuenta de *paper trading* de Alpaca.
6. **Registra** todo y **califica cada decisión** como acierto o error cuando cierra la vela siguiente.

El bot nunca envía órdenes reales: el código se niega a usar cualquier URL de Alpaca que no sea la de paper.

Autor: Felix García · Ciencia de Datos Aplicada a la Economía, IBERO León.

> **Cambio de la v0.1 a la v0.2.** El profesor pidió usar Alpaca y evaluar por **aciertos de las acciones**, no por ganancia. Por eso se pasó de velas diarias de MEXC (una decisión al día) a velas de 5 minutos de Alpaca, que dan cientos de decisiones medibles. La v0.1.0 diaria sigue en el historial de commits.

## Tecnologías en uso

| Capa | Tecnología | Uso |
|---|---|---|
| Backend | Python 3.11, FastAPI, Uvicorn | API autenticada y ciclo programado cada 20 s (actúa solo al cerrar una vela nueva) |
| Datos y broker | Alpaca: datos cripto v1beta3 (públicos) y API de *paper trading* (`paper-api.alpaca.markets`) | Velas de 5 min, cotización compra/venta, reglas del par y órdenes en paper |
| Modelo | pandas, NumPy, scikit-learn | Regresión logística con 20 rezagos: probabilidad de que la siguiente vela suba |
| IA | Ollama 0.40 + `llama3.2:3b` (Q4_K_M) en GPU local RTX 3050 | Propone comprar / mantener / vender con justificación en JSON |
| Persistencia | SQLite | Velas procesadas, decisiones con su acierto, órdenes, patrimonio, errores y eventos |
| UI | Vue 3, Vite, TypeScript | Panel con marcador de aciertos, última decisión, tabla de decisiones y controles |
| Pruebas | pytest, httpx | 17 pruebas: los nueve errores del protocolo y controles extra |

## Qué cuenta como acierto

Cuando cierra la vela siguiente, cada decisión se califica según la posición en que dejó al bot:

- **Acierto:** quedó **comprado** y la vela siguiente **subió**, o quedó **en efectivo** y la vela siguiente **bajó**.
- **Error:** el caso contrario.
- **Sin calificar:** la vela siguiente cerró al mismo precio (no hay dirección que acertar) o hubo un intervalo sin operaciones.

El panel también muestra los **aciertos del modelo**, que son la señal antes de pasar por el LLM y el riesgo. Así se ve qué aporta cada capa.

## Modelo (`backend/entrenar.py`)

**Datos:** BTC/USD de 5 minutos de Alpaca, del 1-ago al 30-nov-2026 (35,012 velas). Un intervalo sin operaciones no genera vela; **no se rellena**. Se descartan los ejemplos cuya ventana de 21 velas o cuya vela objetivo cruza un hueco (651 de 35 mil).

**Particiones por fecha del objetivo:**

| Conjunto | Proporción | Periodo (UTC) | Ejemplos | % de velas que suben |
|---|---|---|---|---|
| TR | 70 % | 1-ago a 25-oct | 24,060 | 49.7 % |
| VA | 15 % | 25-oct a 12-nov | 5,156 | 49.4 % |
| TE | 15 % | 12-nov a 30-nov | 5,156 | 48.5 % |

**Ajuste y selección:**
- El escalador y los coeficientes se ajustan **solo con TR**.
- Candidatos: lineal con 20 rezagos, lineal más SMA20 y volatilidad, logística con 20 rezagos, y logística con rezagos, indicadores y microestructura (distancia al VWAP, rango y número de operaciones).
- **Selección con la precisión direccional de VA:** ganó la **logística con 20 rezagos** (52.0 % en VA).
- La regla "comprar si P(sube) > 0.5 + umbral" se eligió con los aciertos de VA. El umbral elegido fue 0.

**Resultado en TE, evaluado una sola vez:**

| | Aciertos en TE |
|---|---|
| **Modelo elegido** | **51.7 %** |
| Siempre en efectivo | 51.5 % |
| Siempre comprado | 48.5 % |

**Hay que leerlo con cuidado.** La ventaja del modelo sobre "quedarse en efectivo" es de dos décimas en TE. El rendimiento a 5 minutos de BTC es casi aleatorio. La ventaja en VA y TR (de 1 a 2 puntos) viene sobre todo de que los precios tienden a revertirse un poco de una vela a otra en un mercado con pocas operaciones.

**Artefactos:** `modelos/logistica-5min-v1/` guarda `modelo.json`, `escalador.json` y `contrato.json`. El contrato registra variables, regla, particiones, métricas, entorno y el SHA-256 de cada archivo, y el backend se niega a arrancar si un archivo no coincide con su hash.

**Archivos en `resultados/`:** detalle de las particiones, experimentos, reglas probadas en VA, predicciones de TE y los datos originales (`datos_btcusd_5min.csv.gz`).

## Ciclo del agente (`backend/app/ciclo.py`)

1. **Datos.** Toma solo velas **cerradas** y valida que no estén vacías, duplicadas ni desordenadas, que los precios sean positivos, la frecuencia sea de 5 min y no se cuele una vela abierta. Si la ventana de 21 velas tiene un hueco, no opera en esa vela y espera la siguiente. Si el dato tiene más de 15 min, se pausa.
2. **Variables y pronóstico.** Usa la misma función del entrenamiento y obtiene la probabilidad de subida del modelo congelado.
3. **Propuesta del LLM.** Ollama recibe datos estructurados y debe responder JSON con `accion`, `simbolo`, `fecha_vela` y `justificacion`.
   - Se valida la acción contra la lista blanca y se exige que el símbolo y la fecha coincidan.
   - Hay reintentos limitados con espera creciente. Si sigue fallando, el bot se **pausa** sin operar.
4. **Riesgo.** Aplica las reglas en este orden:
   - bot no activo;
   - saldo insuficiente o exposición máxima;
   - pérdida diaria máxima (contra el patrimonio al inicio del día UTC);
   - venta sin posición (no hay cortos ni apalancamiento).
5. **Paper.**
   - El simulador propio compra al precio de venta (ask) y vende al de compra (bid) de la cotización en vivo, y respeta el mínimo de 0.0001 BTC.
   - Si hay llaves, envía la misma orden de mercado a la cuenta de paper de Alpaca con un `client_order_id` por vela, para que un reintento no duplique la orden. Registra el precio real de llenado.
   - Las órdenes rechazadas, sean del simulador o de Alpaca, también quedan registradas.
6. **Registro y calificación.** Guarda decisión, orden, patrimonio y vela procesada en una sola transacción. **Una vela nunca se procesa dos veces**, ni siquiera después de reiniciar el backend. En el ciclo siguiente se califica el acierto de la decisión anterior.

**Límites:**
- Capital inicial: 50,000 USD.
- Exposición máxima: 100 %.
- Pérdida diaria máxima: 5 %.
- Antigüedad máxima del dato: 15 min.

Viven en la configuración del servidor. Solo se cambian con `PUT /config`, que pide la clave y tiene rangos permitidos. El LLM no tiene acceso a ellos. **Detener no liquida la posición**; para cerrarla está la acción aparte `POST /posicion/liquidar`.

## Seguridad: no se le pasa ninguna API a la IA

- **El LLM no recibe claves ni herramientas.** Solo ve datos de mercado y de cartera, con la instrucción de tratarlos como datos. Corre en `127.0.0.1`. `GET /llm/info` muestra la versión, el modelo, la cuantización, la memoria de GPU usada y la latencia, como evidencia de que no hay inferencia en la nube.
- **Llaves de Alpaca y del bot solo en `backend/.env`,** que está en `.gitignore`. El repo incluye `.env.example` sin valores reales. Las llaves no aparecen en logs, en la UI ni en el prompt.
- **El backend exige `X-API-Key` en todas las rutas salvo `/salud`.** La clave se compara en tiempo constante y se rechaza si falta o es incorrecta (401). La UI no guarda la clave: el proxy de Vite la agrega del lado del servidor, así que no hay variables `VITE_`.
- **Solo paper:** `alpaca._pedir` rechaza cualquier URL que no sea la de datos públicos o la de paper. Una prueba automática lo verifica.

## Resultados

### Replay histórico (`backend/replay.py`)

Corre el ciclo real del agente vela por vela sobre TE, del 12-nov al 30-nov-2026 (5,156 velas de 5 min). Ejecuta a la apertura de la vela siguiente con un diferencial de compra-venta de 0.04 % y guarda sus resultados aparte de la operación en vivo.

| Estrategia | Aciertos | Aciertos del modelo | Rendimiento neto | Operaciones | Acciones rechazadas |
|---|---|---|---|---|---|
| Modelo sin LLM | 51.5 % | 51.7 % | −41.3 % | 2,304 | 108 |
| Agente con LLM | *en curso* | | | | |
| Siempre en efectivo | 51.5 % | — | 0 % | 0 | — |
| Comprar y mantener | 48.5 % | — | −17.7 % | 2 | — |

**Cómo leer estos números:**
- **Aciertos:** el agente acierta igual que la referencia más simple. A 5 minutos, ganarle claramente a "quedarse en efectivo" no es realista con estos datos.
- **Dinero:** entrar y salir cada pocos minutos paga el diferencial miles de veces. Por eso la estrategia pierde dinero aunque acierte un poco más de la mitad de las veces. Es la razón por la que la evaluación del profesor cuenta aciertos y no ganancia, pero también es una advertencia: un acierto de 51 % no paga los costos de operar.
- **Rechazos:** las 108 acciones rechazadas son compras bloqueadas por el límite de pérdida diaria. Demuestran que el riesgo actúa.

### Operación en vivo

El backend revisa cada 20 s si cerró una vela nueva. La primera decisión en vivo fue la vela de las 18:10 UTC del 30-nov-2026: P(sube) 50.2 %, el LLM propuso comprar, riesgo aprobó y la orden se ejecutó en Paper. El marcador de aciertos en vivo está en el panel y en `GET /estado`.

## Cómo correrlo

```bash
# 1. Backend
cd backend
python -m venv .venv && .venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env         # pon BOT_API_KEY y, si tienes, las llaves de PAPER de Alpaca
python -m pytest -q            # 17 pruebas
python entrenar.py             # opcional: regenera el modelo (ya viene versionado)
uvicorn app.main:app --port 8000   # documentación en http://127.0.0.1:8000/docs

# 2. LLM local
ollama pull llama3.2:3b

# 3. UI
cd frontend
npm install
npm run dev                    # http://localhost:5173

# 4. Replay (opcional)
cd backend
python replay.py --desde 2026-11-12T20:15 --hasta 2026-11-30T17:50
```

**Llaves de Alpaca (opcional):** en alpaca.markets, cambia a *Paper Trading* → *API Keys* → *Generate New Keys*, y copia la Key ID y el Secret a `ALPACA_API_KEY` y `ALPACA_SECRET_KEY` en `backend/.env`. Sin llaves, el bot usa los datos públicos de Alpaca y solo el simulador local.

| Método | Ruta | Para qué sirve |
|---|---|---|
| GET | `/salud` | Disponibilidad y versión (no pide clave) |
| GET | `/estado` | Cartera, aciertos, última decisión, decisiones, órdenes, patrimonio, errores y eventos |
| POST | `/control/iniciar` · `/pausar` · `/detener` | Cambiar el modo (detener no liquida) |
| POST | `/posicion/liquidar` | Vender toda la posición en Paper |
| GET / PUT | `/config` | Ver o cambiar límites dentro de rangos permitidos |
| POST | `/ciclo` | Correr un ciclo manual |
| GET | `/llm/info` | Evidencia de Ollama local |
| GET | `/alpaca/cuenta` | Conciliación con la cuenta de paper de Alpaca |

## Errores demostrados (`backend/tests/test_controles.py`)

| # | Escenario | Respuesta del agente |
|---|---|---|
| 1 | API de Alpaca sin respuesta o con límite 429 | 3 intentos con espera de 2 s y 4 s; después se pausa sin operar |
| 2 | Dato atrasado | Se pausa con el motivo y la antigüedad |
| 3 | Ollama detenido | Se pausa y registra el error `llm` |
| 4 | JSON inválido, acción o símbolo no permitido | Se rechaza, se pausa y no opera |
| 5 | Clave incorrecta o ausente | 401 en todas las rutas protegidas, incluidas iniciar, detener y configuración |
| 6 | Saldo insuficiente | Compra rechazada |
| 7 | Evento duplicado | `sin_cambios`; no hay segunda orden |
| 8 | Reinicio del backend | El estado se recupera de SQLite sin duplicar órdenes |
| 9 | Botón detener | Bloquea órdenes y conserva la posición |

Pruebas extra:
- el LLM no puede vender sin posición;
- la orden respeta exposición, precio ask y paso del par;
- una orden rechazada por Alpaca no mueve la cartera;
- los aciertos se califican con la vela siguiente;
- se detectan datos duplicados, vacíos o con vela abierta;
- cualquier URL que no sea la de paper se bloquea.

## Historial de commits / versiones

| Versión | Commit | Qué incluye | Tecnologías |
|---|---|---|---|
| 0.0.1 | `chore: estructura inicial del bot` | Carpetas, `.gitignore`, dependencias, `.env.example` | Git, Python |
| 0.0.1 | `feat: datos de MEXC y modelo lineal de 20 rezagos` | Descarga paginada de velas cerradas, validación y pronóstico | MEXC API, pandas, scikit-learn |
| 0.0.1 | `feat: ciclo paper con riesgo, LLM local y API` | Motor Paper, riesgo, cliente Ollama, SQLite, endpoints con clave | FastAPI, SQLite, Ollama |
| 0.0.1 | `feat: panel en Vue + Vite + TypeScript` | Panel y controles, proxy con la clave del lado del servidor | Vue 3, Vite, TypeScript |
| 0.0.1 | `docs: README de la versión 0.0.1` | Primer README | Markdown |
| 0.1.0 | `feat: modelo versionado con contrato, seleccionado con VA y evaluado una vez en TE` | `entrenar.py`, artefactos con hash | scikit-learn, JSON, SHA-256 |
| 0.1.0 | `feat: agente con reglas del par MEXC, deslizamiento, reintentos, pausa automática, liquidación explícita y configuración protegida` | Ciclo completo según el protocolo (diario, MEXC) | FastAPI, MEXC API, Ollama, SQLite |
| 0.1.0 | `test: nueve errores del protocolo y controles de riesgo automatizados` | 14 pruebas | pytest, httpx |
| 0.1.0 | `feat: panel con pronóstico, indicadores, estado de riesgo, límites y registros` | UI completa del agente | Vue 3, Vite, TypeScript |
| 0.1.0 | `feat: replay histórico y README de la versión 0.1.0` | Comparación diaria: modelo, agente y comprar y mantener | pandas, Ollama |
| 0.2.0 | `feat: Alpaca a 5 minutos con paper trading y calificación de aciertos` | Fuente Alpaca, broker paper, modelo logístico de 5 min, aciertos por decisión, 17 pruebas, panel de aciertos, replay a 5 min | Alpaca API, scikit-learn, FastAPI, Vue 3, Ollama |

## Límites conocidos

- **Ventaja mínima:** a 5 min, el modelo apenas supera a "quedarse en efectivo" en aciertos (TE: 51.7 % contra 51.5 %). Con cientos de decisiones en vivo, el resultado puede caer entre 48 % y 55 % solo por azar.
- **Costos de operar:** operar cada 5 min con el diferencial de Alpaca pierde dinero.
- **Mercado delgado:** el mercado cripto de Alpaca tiene pocas operaciones (mediana de 2 por vela), y su precio puede diferir del de otros exchanges.
- **Un solo activo y un periodo de prueba corto** (18 días).
