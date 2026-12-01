<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'

interface Decision {
  fecha_vela: string
  cierre: number
  pronostico: number
  distancia_sma20: number
  volatilidad20: number
  senal: string
  accion_llm: string | null
  justificacion: string | null
  latencia_llm: number | null
  accion_propuesta: string
  accion_final: string
  estado_riesgo: string
  motivo_riesgo: string
  modelo_version: string
}
interface Punto { fecha_vela: string; efectivo: number; btc: number; precio: number; total: number }
interface Registro { etapa?: string; tipo?: string; mensaje?: string; detalle?: string; creado_utc: string }
interface Estado {
  version: string
  simbolo: string
  modelo: string
  regla: { umbral: number; filtro_sma20: boolean }
  cartera: { efectivo: number; btc: number; modo: string; motivo_modo?: string
    plan?: { entrada: number; tamano_usd: number; cantidad: number; fecha: string; stop_loss: number; take_profit: number } }
  limites: Record<string, number>
  costo: number
  frecuencia: string
  tipo_modelo: string
  alpaca_paper: boolean
  aciertos: { decisiones: number; calificadas: number; aciertos: number; tasa: number | null; tasa_modelo: number | null }
  decisiones: { fecha_vela: string; senal: string; accion_propuesta: string; accion_final: string; estado_riesgo: string; posicion_final: string; salida: string | null; rendimiento_siguiente: number | null; acierto: number | null }[]
  ultima_decision: Decision | null
  patrimonio: Punto[]
  errores: Registro[]
  eventos: Registro[]
}

const estado = ref<Estado | null>(null)
const error = ref('')
const aviso = ref('')
const ocupado = ref(false)
let timer: number | undefined

async function cargar() {
  try {
    const r = await fetch('/api/estado')
    if (!r.ok) throw new Error(r.status === 401 ? 'clave rechazada (401)' : `HTTP ${r.status}`)
    estado.value = await r.json()
    error.value = ''
  } catch (e) {
    error.value = `No se pudo leer el estado del backend: ${(e as Error).message}`
  }
}

async function enviar(ruta: string, etiqueta: string) {
  ocupado.value = true
  aviso.value = ''
  try {
    const r = await fetch(`/api${ruta}`, { method: 'POST' })
    const cuerpo = await r.json().catch(() => ({}))
    if (!r.ok) throw new Error(cuerpo.detail ?? `HTTP ${r.status}`)
    aviso.value = `${etiqueta}: ${cuerpo.resultado ?? cuerpo.modo ?? 'ok'}${cuerpo.mensaje ? ' — ' + cuerpo.mensaje : ''}`
    await cargar()
  } catch (e) {
    error.value = `${etiqueta} falló: ${(e as Error).message}`
  } finally {
    ocupado.value = false
  }
}

const ultimo = computed(() => estado.value?.patrimonio.at(-1))
const total = computed(() => ultimo.value?.total ?? estado.value?.cartera.efectivo ?? 0)
const usd = (n: number) => n.toLocaleString('es-MX', { style: 'currency', currency: 'USD' })
const pct = (n: number, d = 2) => `${(n * 100).toFixed(d)} %`

onMounted(() => {
  cargar()
  timer = window.setInterval(cargar, 15000)
})
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <main>
    <header>
      <div>
        <h1>Agente {{ estado?.simbolo ?? 'BTC/USD' }} <small>v{{ estado?.version ?? '—' }} · velas de {{ estado?.frecuencia ?? '5 min' }} · Alpaca {{ estado?.alpaca_paper ? 'paper conectado' : 'sin llaves (simulador local)' }}</small></h1>
        <p class="sub" v-if="estado">Modelo {{ estado.modelo }} · compra si P(sube) &gt; {{ pct(0.5 + estado.regla.umbral, 1) }} · costo {{ pct(estado.costo) }} · compra al ask, vende al bid</p>
      </div>
      <span class="modo" :data-modo="estado?.cartera.modo" :title="estado?.cartera.motivo_modo">{{ estado?.cartera.modo ?? '...' }}</span>
    </header>

    <p v-if="error" class="error">{{ error }}</p>
    <p v-if="aviso" class="aviso">{{ aviso }}</p>
    <p v-if="estado?.cartera.motivo_modo && estado.cartera.modo !== 'activo'" class="aviso">Motivo: {{ estado.cartera.motivo_modo }}</p>

    <section class="controles">
      <button :disabled="ocupado" @click="enviar('/control/iniciar', 'Iniciar')">Iniciar</button>
      <button :disabled="ocupado" @click="enviar('/control/pausar', 'Pausar')">Pausar</button>
      <button :disabled="ocupado" @click="enviar('/control/detener', 'Detener')">Detener</button>
      <button :disabled="ocupado" @click="enviar('/ciclo', 'Ciclo')">Correr ciclo ahora</button>
      <button :disabled="ocupado || !estado?.cartera.btc" class="peligro" @click="enviar('/posicion/liquidar', 'Liquidar')">Liquidar posición</button>
    </section>

    <section v-if="estado" class="tarjetas">
      <div class="destacada"><h2>Aciertos</h2><p>{{ estado.aciertos.tasa === null ? '—' : pct(estado.aciertos.tasa, 1) }}</p>
        <small>{{ estado.aciertos.aciertos }} de {{ estado.aciertos.calificadas }} calificadas · modelo {{ estado.aciertos.tasa_modelo === null ? '—' : pct(estado.aciertos.tasa_modelo, 1) }}</small></div>
      <div><h2>Patrimonio</h2><p>{{ usd(total) }}</p></div>
      <div><h2>Efectivo</h2><p>{{ usd(estado.cartera.efectivo) }}</p></div>
      <div><h2>Posición BTC</h2><p>{{ estado.cartera.btc.toFixed(6) }}</p></div>
      <div><h2>Último cierre</h2><p>{{ ultimo ? usd(ultimo.precio) : '—' }}</p></div>
    </section>

    <section v-if="estado" class="bloque">
      <h2>Plan de la operación abierta (se fija al entrar)</h2>
      <dl v-if="estado.cartera.plan">
        <dt>Entrada</dt><dd>{{ usd(estado.cartera.plan.entrada) }} · vela {{ estado.cartera.plan.fecha }}</dd>
        <dt>Tamaño</dt><dd>{{ usd(estado.cartera.plan.tamano_usd) }} ({{ estado.cartera.plan.cantidad.toFixed(6) }} BTC)</dd>
        <dt>Stop loss</dt><dd class="rechazada">{{ usd(estado.cartera.plan.stop_loss) }}</dd>
        <dt>Take profit</dt><dd class="aprobada">{{ usd(estado.cartera.plan.take_profit) }}</dd>
      </dl>
      <p v-else class="sub">Sin posición abierta. Al comprar se fijan tamaño, stop loss ({{ pct(estado.limites.STOP_LOSS, 1) }}) y take profit ({{ pct(estado.limites.TAKE_PROFIT, 1) }}).</p>
    </section>

    <section v-if="estado?.ultima_decision" class="bloque">
      <h2>Última decisión · vela del {{ estado.ultima_decision.fecha_vela }} (UTC, cerrada)</h2>
      <dl>
        <dt>{{ estado.tipo_modelo === 'logistica' ? 'P(sube) siguiente vela' : 'Pronóstico t+1' }}</dt><dd>{{ pct(estado.ultima_decision.pronostico, estado.tipo_modelo === 'logistica' ? 1 : 3) }}</dd>
        <dt>Distancia SMA20</dt><dd>{{ pct(estado.ultima_decision.distancia_sma20) }}</dd>
        <dt>Volatilidad 20 velas</dt><dd>{{ pct(estado.ultima_decision.volatilidad20) }}</dd>
        <dt>Señal del modelo</dt><dd>{{ estado.ultima_decision.senal }}</dd>
        <dt>Propuesta LLM</dt><dd>{{ estado.ultima_decision.accion_llm ?? 'sin LLM' }}<span v-if="estado.ultima_decision.latencia_llm"> ({{ estado.ultima_decision.latencia_llm }} s)</span></dd>
        <dt>Motivo</dt><dd>{{ estado.ultima_decision.justificacion }}</dd>
        <dt>Riesgo</dt><dd :class="estado.ultima_decision.estado_riesgo">{{ estado.ultima_decision.estado_riesgo }} — {{ estado.ultima_decision.motivo_riesgo }}</dd>
        <dt>Acción final</dt><dd><strong>{{ estado.ultima_decision.accion_final }}</strong></dd>
      </dl>
    </section>
    <p v-else-if="estado">Aún no hay decisiones. Inicia el bot y corre un ciclo.</p>

    <section v-if="estado?.decisiones.length" class="bloque">
      <h2>Últimas decisiones (acierto = quedó comprado y subió, o en efectivo y bajó)</h2>
      <div class="tabla"><table>
        <thead><tr><th>Vela (UTC)</th><th>Señal</th><th>Propuesta</th><th>Final</th><th>Salida</th><th>Posición</th><th>Vela siguiente</th><th>Acierto</th></tr></thead>
        <tbody><tr v-for="d in estado.decisiones" :key="d.fecha_vela">
          <td>{{ d.fecha_vela.slice(5).replace('T', ' ') }}</td><td>{{ d.senal }}</td><td>{{ d.accion_propuesta }}</td>
          <td :class="d.estado_riesgo">{{ d.accion_final }}</td><td>{{ d.salida ? { senal: 'señal', stop_loss: 'stop loss', take_profit: 'take profit' }[d.salida] : '' }}</td><td>{{ d.posicion_final }}</td>
          <td>{{ d.rendimiento_siguiente === null ? 'pendiente' : pct(d.rendimiento_siguiente, 3) }}</td>
          <td>{{ d.acierto === null ? '—' : d.acierto ? '✔' : '✘' }}</td>
        </tr></tbody>
      </table></div>
    </section>

    <section v-if="estado" class="bloque">
      <h2>Límites de riesgo (solo el servidor los cambia)</h2>
      <dl>
        <dt>Exposición máxima</dt><dd>{{ pct(estado.limites.EXPOSICION_MAX, 0) }} del patrimonio</dd>
        <dt>Pérdida diaria máxima</dt><dd>{{ pct(estado.limites.PERDIDA_DIARIA_MAX, 1) }}</dd>
        <dt>Antigüedad máxima del dato</dt><dd>{{ estado.limites.ANTIGUEDAD_MAX_HORAS }} h</dd>
        <dt>Stop loss por operación</dt><dd>{{ pct(estado.limites.STOP_LOSS, 1) }} bajo la entrada</dd>
        <dt>Take profit por operación</dt><dd>{{ pct(estado.limites.TAKE_PROFIT, 1) }} sobre la entrada</dd>
        <dt>Dirección</dt><dd>solo largo (Alpaca no permite cortos en cripto)</dd>
        <dt>Comisión</dt><dd>{{ pct(estado.costo) }} por lado (Alpaca, taker)</dd>
      </dl>
    </section>

    <section v-if="estado?.errores.length || estado?.eventos.length" class="bloque registros">
      <div>
        <h2>Errores recientes</h2>
        <ul><li v-for="(e, i) in estado?.errores" :key="i"><b>{{ e.etapa }}</b> {{ e.creado_utc }}: {{ e.mensaje }}</li></ul>
      </div>
      <div>
        <h2>Eventos</h2>
        <ul><li v-for="(e, i) in estado?.eventos" :key="i"><b>{{ e.tipo }}</b> {{ e.creado_utc }}: {{ e.detalle }}</li></ul>
      </div>
    </section>
  </main>
</template>

<style scoped>
main { max-width: 920px; margin: 0 auto; padding: 24px 16px; }
header { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
h1 { font-size: 1.4rem; margin: 0; }
h1 small { font-weight: 400; color: #888; font-size: .85rem; }
.sub { margin: 4px 0 0; color: #888; font-size: .85rem; }
h2 { font-size: .8rem; text-transform: uppercase; letter-spacing: .04em; color: #888; margin: 0 0 8px; }
.modo { padding: 4px 10px; border-radius: 999px; background: #555; color: #fff; font-size: .85rem; white-space: nowrap; }
.modo[data-modo='activo'] { background: #1baf7a; }
.modo[data-modo='pausado'] { background: #eb6834; }
.controles { display: flex; flex-wrap: wrap; gap: 8px; margin: 20px 0; }
button { padding: 8px 14px; border-radius: 8px; border: 1px solid #2a78d6; background: transparent; color: inherit; cursor: pointer; }
button:hover:not(:disabled) { background: #2a78d6; color: #fff; }
button.peligro { border-color: #eb6834; }
button.peligro:hover:not(:disabled) { background: #eb6834; }
button:disabled { opacity: .5; cursor: not-allowed; }
.tarjetas { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; }
.tarjetas div, .bloque { border: 1px solid #8884; border-radius: 10px; padding: 14px; }
.tarjetas p { font-size: 1.3rem; margin: 0; font-variant-numeric: tabular-nums; }
.bloque { margin-top: 16px; }
dl { display: grid; grid-template-columns: max-content 1fr; gap: 6px 16px; margin: 0; }
dt { color: #888; }
dd { margin: 0; overflow-wrap: anywhere; }
.rechazada { color: #eb6834; }
.aprobada { color: #1baf7a; }
.registros { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 16px; }
ul { margin: 0; padding-left: 18px; font-size: .85rem; }
li { margin-bottom: 4px; overflow-wrap: anywhere; }
.destacada { border-color: #2a78d6 !important; }
.tarjetas small { color: #888; font-size: .75rem; }
.tabla { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: .85rem; font-variant-numeric: tabular-nums; }
th, td { text-align: left; padding: 4px 8px; border-bottom: 1px solid #8883; white-space: nowrap; }
th { color: #888; font-weight: 500; }
.error { color: #eb6834; }
.aviso { color: #2a78d6; }
</style>
