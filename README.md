# Agente de trading BTC/USD — v0.3.0

![versión 0.3.0](https://img.shields.io/badge/versi%C3%B3n-0.3.0-blue?style=flat-square) ![modo solo paper](https://img.shields.io/badge/modo-solo%20paper-red?style=flat-square) ![pruebas 22 passed](https://img.shields.io/badge/pruebas-22%20passed-brightgreen?style=flat-square&logo=pytest&logoColor=white) ![aciertos en vivo 3 de 10, 30 %](https://img.shields.io/badge/aciertos%20en%20vivo-3%20de%2010%20%C2%B7%2030%25-orange?style=flat-square)
![Python 3.11.9](https://img.shields.io/badge/Python-3.11.9-3776AB?style=flat-square&logo=python&logoColor=white) ![FastAPI 0.141.1](https://img.shields.io/badge/FastAPI-0.141.1-009688?style=flat-square&logo=fastapi&logoColor=white) ![Uvicorn 0.34.3](https://img.shields.io/badge/Uvicorn-0.34.3-499848?style=flat-square) ![pandas 3.0.1](https://img.shields.io/badge/pandas-3.0.1-150458?style=flat-square&logo=pandas&logoColor=white) ![NumPy 2.4.1](https://img.shields.io/badge/NumPy-2.4.1-013243?style=flat-square&logo=numpy&logoColor=white) ![scikit-learn 1.8.0](https://img.shields.io/badge/scikit--learn-1.8.0-F7931E?style=flat-square&logo=scikitlearn&logoColor=white) ![SQLite 3.45.1](https://img.shields.io/badge/SQLite-3.45.1-003B57?style=flat-square&logo=sqlite&logoColor=white)
![Alpaca paper API v2](https://img.shields.io/badge/Alpaca-paper%20API%20v2-FCD535?style=flat-square) ![Ollama 0.40.19](https://img.shields.io/badge/Ollama-0.40.19-000000?style=flat-square&logo=ollama&logoColor=white) ![Llama 3.2 3B Q4_K_M](https://img.shields.io/badge/Llama%203.2-3B%20Q4__K__M-0467DF?style=flat-square&logo=meta&logoColor=white) ![NVIDIA RTX 3050](https://img.shields.io/badge/NVIDIA-RTX%203050-76B900?style=flat-square&logo=nvidia&logoColor=white)
![Vue 3.5.45](https://img.shields.io/badge/Vue-3.5.45-4FC08D?style=flat-square&logo=vuedotjs&logoColor=white) ![Vite 8.3.8](https://img.shields.io/badge/Vite-8.3.8-646CFF?style=flat-square&logo=vite&logoColor=white) ![TypeScript 6.0.3](https://img.shields.io/badge/TypeScript-6.0.3-3178C6?style=flat-square&logo=typescript&logoColor=white) ![Node.js 25.2.1](https://img.shields.io/badge/Node.js-25.2.1-339933?style=flat-square&logo=nodedotjs&logoColor=white) ![pytest 9.2.0](https://img.shields.io/badge/pytest-9.2.0-0A9EDC?style=flat-square&logo=pytest&logoColor=white)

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
>
> **v0.3.0** agrega **stop loss y take profit por operación**, fijados junto con el tamaño antes de entrar, y un backtest que cobra la **comisión real de Alpaca (0.25 % por lado)** además del diferencial.

## Pantallas de la aplicación

**Panel (Vue + Vite + TypeScript)** al terminar la corrida en vivo, detenido automáticamente al llegar a la meta de 10 intentos con al menos 20 % de aciertos:

![Panel del agente](docs/img/panel.png)

Qué muestra, de arriba hacia abajo:
- versión, frecuencia, conexión con Alpaca paper y modo del bot (activo, pausado o detenido) con su motivo;
- controles iniciar, pausar, detener, correr ciclo y liquidar;
- marcador de aciertos, patrimonio, efectivo, posición y último precio;
- plan de la operación abierta (entrada, tamaño, stop loss y take profit);
- la última decisión completa: probabilidad del modelo, indicadores, señal, propuesta y justificación del LLM, resultado del riesgo y acción final;
- las últimas decisiones con su motivo de salida y si acertaron:
  - en **Final**, verde = el riesgo aprobó la propuesta y naranja = la rechazó, por ejemplo cuando el LLM quiere vender sin tener BTC;
  - **Posición** es cómo quedó el bot después de decidir: `comprado` (tiene BTC) o `efectivo` (solo dólares);
- los límites de riesgo, errores y eventos.

**API del backend (FastAPI)**. Todas las rutas salvo `/salud` exigen `X-API-Key`, y no existe ninguna ruta de órdenes reales:

![Documentación de la API](docs/img/api-docs.png)

## Arquitectura

```mermaid
flowchart LR
    UI["Vue + Vite<br/>panel"] -->|X-API-Key| API["FastAPI<br/>backend"]
    API --> C{{"Ciclo cada<br/>vela de 5 min"}}
    C --> M["Modelo<br/>logístico"]
    C --> L["Ollama<br/>LLM local"]
    C --> R["Riesgo<br/>+ SL/TP"]
    C --> DB[("SQLite")]
    R --> AP["Alpaca<br/>paper"]
    AP -.-x X["Cuenta real<br/>bloqueada"]
```

<details>
<summary><b>Ciclo de una decisión</b> (clic para ver)</summary>

```mermaid
flowchart LR
    A["Vela<br/>cerrada"] --> B["Valida<br/>datos"] --> C["Modelo<br/>P(sube)"] --> D{"¿Toca<br/>SL/TP?"}
    D -- sí --> V["Vende"]
    D -- no --> E["LLM<br/>propone"] --> F{"Riesgo"}
    V --> F
    F -- aprobada --> G["Orden<br/>paper"] --> H[("Registro")]
    F -- rechazada --> H
```

1. **Datos:** si están viejos o incompletos, se pausa.
2. **SL/TP:** si se tocó el stop loss o el take profit, se vende sin preguntarle al LLM.
3. **LLM:** si no, el LLM local propone la acción y la justifica. Un JSON inválido pausa el bot.
4. **Riesgo:** las reglas deterministas aprueban o rechazan.
5. **Orden y registro:** se envía a Alpaca paper y todo queda en SQLite.

</details>

<details>
<summary><b>Estructura del repositorio</b> (clic para ver)</summary>

```
bot-trading-btc/
├── backend/
│   ├── app/
│   │   ├── main.py        # FastAPI: endpoints, autenticación, bucle y meta de aciertos
│   │   ├── ciclo.py       # ciclo de decisión, riesgo, stop loss / take profit, motor paper
│   │   ├── alpaca.py      # datos de Alpaca y órdenes paper (bloquea URLs reales)
│   │   ├── llm.py         # cliente de Ollama y validación del JSON
│   │   ├── modelo.py      # variables, carga del modelo y verificación SHA-256
│   │   ├── db.py          # esquema y acceso a SQLite
│   │   └── config.py      # parámetros y límites (leídos de .env)
│   ├── modelos/logistica-5min-v1/   # modelo.json, escalador.json, contrato.json
│   ├── resultados/        # particiones, experimentos, predicciones de TE y replay
│   ├── tests/             # 22 pruebas (pytest)
│   ├── entrenar.py        # entrenamiento y selección con TR/VA/TE
│   ├── replay.py          # backtest con el mismo ciclo del bot
│   └── .env.example       # plantilla sin llaves
├── frontend/
│   ├── src/App.vue        # panel
│   └── vite.config.ts     # proxy que agrega la clave del lado del servidor
├── docs/img/              # capturas del README
└── iniciar_bot.ps1        # arranca el backend en segundo plano
```

</details>

<details>
<summary><b>Tecnologías y versiones exactas</b> (clic para ver la tabla)</summary>

| Capa | Tecnología | Versión | Uso |
|---|---|---|---|
| Backend | Python | 3.11.9 | Backend, entrenamiento y replay |
| API | FastAPI | 0.141.1 | Endpoints con `X-API-Key` |
| Servidor | Uvicorn | 0.34.3 | Servidor ASGI y bucle cada 20 s |
| Validación | Pydantic | 2.13.4 | Esquema de `PUT /config` |
| Configuración | python-dotenv | 1.2.2 | Lee `backend/.env` |
| Datos | pandas / NumPy | 3.0.1 / 2.4.1 | Velas, variables y métricas |
| Modelo | scikit-learn | 1.8.0 | Regresión logística y escalador |
| Persistencia | SQLite | 3.45.1 | Decisiones, órdenes, patrimonio, errores y eventos |
| Datos de mercado | Alpaca Market Data | v1beta3 | Velas de 5 min y cotización de BTC/USD |
| Broker | Alpaca Trading (paper) | v2 | Órdenes, posición y cuenta de paper |
| IA local | Ollama | 0.40.19 | Servidor del LLM en `127.0.0.1` |
| LLM | Llama 3.2 3B | Q4_K_M | Propone la acción en JSON |
| GPU | RTX 3050 Laptop 6 GB | driver 610.74 | Inferencia local (~1.3 s) |
| Frontend | Vue / Vite / TypeScript | 3.5.45 / 8.3.8 / 6.0.3 | Panel |
| Tipos | vue-tsc | 3.3.14 | Revisión de tipos |
| Entorno JS | Node.js / npm | 25.2.1 / 11.6.2 | Correr el frontend |
| Pruebas | pytest / httpx | 9.2.0 / 0.28.1 | 22 pruebas |
| Control de versiones | Git | 2.51.0 | Historial por versión |

Fijadas en `backend/requirements.txt` y `frontend/package-lock.json`.

</details>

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
3. **Stop loss / take profit.** Si hay posición abierta y el bid tocó el stop o el objetivo fijados al entrar, se vende sin consultar al LLM.
4. **Propuesta del LLM.** Ollama recibe datos estructurados y debe responder JSON con `accion`, `simbolo`, `fecha_vela` y `justificacion`.
   - Se valida la acción contra la lista blanca y se exige que el símbolo y la fecha coincidan.
   - Hay reintentos limitados con espera creciente. Si sigue fallando, el bot se **pausa** sin operar.
5. **Riesgo.** Aplica las reglas en este orden:
   - bot no activo;
   - saldo insuficiente o exposición máxima;
   - pérdida diaria máxima (contra el patrimonio al inicio del día UTC);
   - venta sin posición (no hay cortos ni apalancamiento).
6. **Paper.**
   - El simulador propio compra al precio de venta (ask) y vende al de compra (bid) de la cotización en vivo, cobra la comisión de 0.25 % y respeta el mínimo de 0.0001 BTC.
   - Si hay llaves, envía la misma orden de mercado a la cuenta de paper de Alpaca con un `client_order_id` por vela, para que un reintento no duplique la orden. Registra el precio real de llenado.
   - Las órdenes rechazadas, sean del simulador o de Alpaca, también quedan registradas.
7. **Registro y calificación.** Guarda decisión, orden, patrimonio y vela procesada en una sola transacción. **Una vela nunca se procesa dos veces**, ni siquiera después de reiniciar el backend. En el ciclo siguiente se califica el acierto de la decisión anterior.

## Reglas de operación

Las mismas reglas corren en vivo y en el backtest (`replay.py` llama a la misma función `correr_ciclo`).

| Regla | Qué hace |
|---|---|
| **Entrada** | Comprar si el bot está en efectivo, el modelo da P(sube) > 50 %, el LLM propone `comprar` y el riesgo aprueba. Se compra al precio de venta (ask). |
| **Tamaño** | Se fija **antes** de enviar la orden: todo el efectivo disponible hasta el límite de exposición (100 %), redondeado al paso del par y con el mínimo de Alpaca. La posición objetivo es 100 % o 0 %; una segunda compra con posición abierta se convierte en `mantener`. |
| **Stop loss** | Al entrar se guarda `entrada × (1 − 0.6 %)`. |
| **Take profit** | Al entrar se guarda `entrada × (1 + 1.2 %)`. |
| **Salida por stop o objetivo** | En cada vela, **antes de consultar al LLM**, se compara el precio de venta (bid) contra el stop y el objetivo. Si se toca uno, se vende y ni el modelo ni el LLM pueden posponerlo. Queda registrado como `salida = stop_loss` o `take_profit`. |
| **Salida por señal** | Si el modelo y el LLM proponen `vender`, se cierra la posición al bid (`salida = senal`). |
| **Dirección** | **Solo largo** (ver abajo). |
| **Invalidación (no se opera)** | Dato con más de 15 min de antigüedad, ventana de 21 velas con huecos, respuesta inválida del LLM, Ollama caído, error de Alpaca, pérdida diaria mayor al 5 % (bloquea compras), saldo insuficiente u orden menor al mínimo. Cada caso pausa o rechaza y deja registro. |

El plan de cada operación (entrada, tamaño, stop y objetivo) queda guardado en la decisión (`tamano_usd`, `stop_loss`, `take_profit`), en el motivo de la orden y en el panel.

**Limitación:** el stop y el objetivo se revisan al cierre de cada vela de 5 min, no dentro de la vela. Si el precio atraviesa el stop entre dos cierres, la venta sale al precio del cierre siguiente y no exactamente en el stop.

### Por qué solo largo

- **Alpaca no permite vender en corto cripto**; en paper tampoco. Un corto tendría que simularse fuera del broker y ya no sería consistente con la cuenta de paper.
- **El modelo no tiene ventaja para la bajada.** En TE, "quedarse en efectivo cuando el modelo dice que baja" ya acierta 51.5 % sin operar. Un corto agregaría comisión y riesgo sin aciertos de más.
- **El riesgo de un largo sin apalancamiento está acotado** al capital invertido. Un corto no tiene pérdida máxima.

### Por qué estos límites

Están calculados con la volatilidad real de BTC/USD a 5 min en los datos de entrenamiento (1-ago a 30-nov-2026):

| Límite | Valor | Justificación |
|---|---|---|
| Stop loss | 0.6 % | Una vela de 5 min se mueve 0.13 % (desviación estándar). El 95 % de los movimientos de 30 min (6 velas) son menores a 0.6 %. Así el stop no salta por ruido normal y solo corta caídas fuera de lo común. Con 100 % de exposición, una operación perdedora cuesta ≈ 0.6 % + 0.54 % de costos ≈ 1.1 % del capital. |
| Take profit | 1.2 % | Relación ganancia/riesgo de 2 a 1. Además, un viaje redondo cuesta 0.54 % (0.25 % de comisión por lado más 0.04 % de diferencial), así que el objetivo tiene que estar muy por encima de eso para valer la pena. |
| Pérdida diaria | 5 % | Equivale a ~4 stops completos en un día, o a ~2.3 veces la volatilidad diaria de BTC (2.2 %). Si se llega ahí, algo está mal con el modelo ese día y se bloquean compras hasta el siguiente día UTC. |
| Exposición | 100 % | La estrategia es binaria (todo en BTC o todo en efectivo), lo que hace que cada decisión se pueda calificar sin ambigüedad como acierto o error. El riesgo se controla con el stop y el límite diario, no con el tamaño. |
| Antigüedad del dato | 15 min | Tres velas. Más que eso significa que Alpaca o la red fallaron, y decidir con datos viejos es decidir a ciegas. |

**Otros parámetros:**
- capital inicial: 50,000 USD;
- comisión: 0.25 % por lado (taker de Alpaca cripto).

Los límites viven en la configuración del servidor. Solo se cambian con `PUT /config`, que pide la clave y tiene rangos permitidos. El LLM no tiene acceso a ellos. **Detener no liquida la posición**; para cerrarla está la acción aparte `POST /posicion/liquidar`.

## Seguridad: no se le pasa ninguna API a la IA

- **El LLM no recibe claves ni herramientas.** Solo ve datos de mercado y de cartera, con la instrucción de tratarlos como datos. Corre en `127.0.0.1`. `GET /llm/info` muestra la versión, el modelo, la cuantización, la memoria de GPU usada y la latencia, como evidencia de que no hay inferencia en la nube.
- **Llaves de Alpaca y del bot solo en `backend/.env`,** que está en `.gitignore`. El repo incluye `.env.example` sin valores reales. Las llaves no aparecen en logs, en la UI ni en el prompt.
- **El backend exige `X-API-Key` en todas las rutas salvo `/salud`.** La clave se compara en tiempo constante y se rechaza si falta o es incorrecta (401). La UI no guarda la clave: el proxy de Vite la agrega del lado del servidor, así que no hay variables `VITE_`.
- **Solo paper:** `alpaca._pedir` rechaza cualquier URL que no sea la de datos públicos o la de paper. Una prueba automática lo verifica.

## Resultados

### Replay histórico (`backend/replay.py`)

Corre el ciclo real del agente vela por vela sobre TE, del 12-nov al 30-nov-2026 (5,156 velas de 5 min, 18 días). Cada orden se ejecuta a la apertura de la vela siguiente con:
- **deslizamiento:** diferencial de compra-venta de 0.04 %;
- **comisión:** la de Alpaca, 0.25 % por lado.

Aplica el mismo stop loss, take profit y límites que el bot en vivo, y guarda sus resultados aparte de la operación en vivo (`resultados/replay/`).

**Con los costos reales de Alpaca (comisión 0.25 % + diferencial 0.04 %):**

| Estrategia | Aciertos | Aciertos del modelo | Rendimiento neto | Pérdida máxima (*drawdown*) | Días positivos | Peor día | Operaciones | Comisiones pagadas |
|---|---|---|---|---|---|---|---|---|
| Modelo sin LLM | 50.9 % | 51.7 % | **−64.9 %** | −64.8 % | 0 de 19 | −6.3 % | 374 | 28,814 USD |
| Siempre en efectivo (referencia) | 51.5 % | — | 0 % | 0 % | — | — | 0 | 0 |
| Comprar y mantener (referencia) | 48.5 % | — | −18.1 % | −22.2 % | — | — | 2 | — |

Salidas del modelo sin LLM: 174 por señal, 13 por stop loss y 0 por take profit. Hubo 2,061 compras bloqueadas por el límite de pérdida diaria.

**Sensibilidad, solo con el diferencial (sin comisión):** el mismo modelo pierde −43.0 % (*drawdown* −43.2 %) en 2,356 operaciones. De esas, gana el 42 %. Hubo 71 salidas por stop y 1 por take profit, y solo 1 de 19 días fue positivo.

**Agente completo con LLM** (último día de TE, 29 al 30-nov, 288 velas, por el tiempo de inferencia):

| Estrategia | Aciertos | Aciertos del modelo | Rendimiento neto | *Drawdown* | Operaciones | Rechazadas por riesgo | Respuestas inválidas del LLM | Latencia media |
|---|---|---|---|---|---|---|---|---|
| **Agente con LLM** | **51.6 %** | 48.4 % | −10.3 % | −10.3 % | 40 | 225 | 0 | 1.35 s |
| Modelo sin LLM | 49.5 % | 48.4 % | −10.3 % | −10.3 % | 40 | 112 | — | — |
| Siempre en efectivo | 49.5 % | — | 0 % | 0 % | 0 | — | — | — |
| Comprar y mantener | 50.5 % | — | −2.4 % | −3.5 % | 2 | — | — | — |

Ese día el LLM subió los aciertos de 49.5 % a 51.6 %: es el único de los cuatro que pasa del 50 %. Aun así, en dinero quedó igual que el modelo solo, porque:
- las dos estrategias tocaron el límite de pérdida diaria de 5 % en los dos días calendario UTC del periodo, y de ahí en adelante el riesgo bloqueó las compras (225 rechazos);
- el día es una muestra pequeña: la diferencia de 2 puntos son ~6 velas.

**Cómo leer estos números:**
- **Aciertos:** el modelo acierta 51.7 % en TE, apenas arriba de "siempre en efectivo" (51.5 %) y claramente arriba de "comprar y mantener" (48.5 %). Fuera de muestra, la ventaja en aciertos es real pero pequeña.
- **Rentabilidad:** **después de costos no le gana a la referencia.** Un viaje redondo cuesta 0.54 % y BTC se mueve 0.13 % por vela, así que ni una ventaja de 1 o 2 puntos en aciertos alcanza a pagar la comisión. Por eso la mejor estrategia financiera en este periodo era no operar.
- **Pérdida máxima y consistencia:** la pérdida diaria de 5 % se tocó prácticamente todos los días con comisión. Las 2,061 compras rechazadas muestran que el límite sí actúa: sin él, la pérdida sería mayor. Ningún día terminó positivo con costos reales: la estrategia **no es consistente** a 5 minutos.
- **Stop loss:** con comisión se activó 13 veces. El take profit casi nunca: el modelo sale por señal antes de que el precio suba 1.2 %, porque decide cada 5 minutos.
- **Qué haría falta para que fuera rentable** (no se aplicó, para no elegir reglas mirando TE):
  - operar menos, solo con P(sube) mucho mayor a 50 %;
  - horizontes más largos, donde el movimiento esperado supere el 0.54 % del viaje redondo;
  - un broker con comisión de *maker* más baja.

### Operación en vivo (Alpaca paper)

El bot corrió en vivo del 30-nov 18:20 UTC al 1-dic 02:10 UTC con la cuenta de paper de Alpaca. Tenía la meta de detenerse solo al tener **10 decisiones calificadas con al menos 20 % de aciertos**.

| Vela (UTC) | Quedó en | Vela siguiente | Acierto |
|---|---|---|---|
| 30-nov 18:20 · 18:25 · 18:30 | comprado | bajó | ✘ ✘ ✘ |
| 1-dic 01:30 | efectivo (vendió) | subió 0.16 % | ✘ |
| 1-dic 01:35 · 01:50 | efectivo | bajó | ✔ ✔ |
| 1-dic 01:55 | comprado | subió 0.31 % | ✔ |
| 1-dic 02:00 · 02:05 · 02:10 | efectivo | subió | ✘ ✘ ✘ |

**Resultado:**
- **3 aciertos de 10 (30 %).** El bot se detuvo solo a las 02:20 UTC, sin tomar una decisión de más.
- **Patrimonio:** terminó en efectivo con 50,285.96 USD (+0.57 %, ya con comisiones). La cuenta de paper de Alpaca cuadra: 100,285.92 USD sobre 100,000.
- **El 30 % no contradice el 51.7 % del backtest:** con solo 10 intentos el azar pesa mucho, y el intervalo de confianza al 95 % de 3/10 va de 7 % a 65 %.

## Cómo correrlo

```bash
# 1. Backend
cd backend
python -m venv .venv && .venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env         # pon BOT_API_KEY y, si tienes, las llaves de PAPER de Alpaca
python -m pytest -q            # 22 pruebas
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
- el plan de la operación (tamaño, stop loss y take profit) se fija al entrar y queda en la decisión;
- el stop loss y el take profit venden **sin consultar al LLM**, aunque el LLM quiera mantener;
- si no se toca ni el stop ni el objetivo, decide el LLM;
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
| 0.2.0 | `fix: concilia la posición con Alpaca…` | La comisión que Alpaca cobra en BTC se toma de la posición real | Alpaca API |
| 0.2.0 | `feat: paro automático al llegar a la meta de aciertos (10 intentos, 20 %)` | Corrida en vivo detenida sola con 3 de 10 aciertos | FastAPI, SQLite |
| 0.3.0 | `feat: stop loss, take profit y backtest con comisión real de Alpaca` | Plan por operación (tamaño, SL, TP) antes de entrar, salidas con prioridad sobre el LLM, replay con 0.25 % de comisión, *drawdown* y consistencia diaria, 22 pruebas, capturas en el README | Python, SQLite, Vue 3, pytest |
| 0.3.0 | `docs: captura del panel con el motivo de salida y leyenda de colores` | Captura actualizada | Playwright |
| 0.3.0 | `docs: diagramas de arquitectura y versiones exactas de las tecnologías` | Diagrama de componentes, ciclo de decisión y estructura del repo; tabla de versiones; `requirements.txt` con versiones fijas | Mermaid, Markdown |
| 0.3.0 | `docs: diagrama de componentes en vertical para que se lea` | Ajuste de diagrama | Mermaid |
| 0.3.0 | `docs: insignias de tecnologías arriba y diagramas compactos` | Insignias con versión y logo de cada tecnología; un diagrama chico de componentes, el resto plegable | shields.io, Mermaid |

## Límites conocidos

- **Ventaja mínima:** a 5 min, el modelo apenas supera a "quedarse en efectivo" en aciertos (TE: 51.7 % contra 51.5 %). Con cientos de decisiones en vivo, el resultado puede caer entre 48 % y 55 % solo por azar.
- **Costos de operar:** con la comisión real de Alpaca (0.25 % por lado) la estrategia pierde 65 % en 18 días. No supera a la referencia después de costos.
- **Stop y objetivo al cierre de vela:** se revisan cada 5 min, no dentro de la vela; la salida puede quedar por debajo del stop.
- **Replay con LLM corto:** el agente completo con LLM se probó en un día de TE (288 velas) por el tiempo de inferencia local (~1.3 s por vela); el modelo sin LLM se probó en todo TE.
- **Mercado delgado:** el mercado cripto de Alpaca tiene pocas operaciones (mediana de 2 por vela), y su precio puede diferir del de otros exchanges.
- **Un solo activo y un periodo de prueba corto** (18 días).
