import asyncio
import datetime
import json
import math
import os
import time
import urllib.request
from collections import defaultdict

import numpy as np
import pandas as pd

try:
    from BinaryOptionsToolsV2.pocketoption import PocketOptionAsync
    TIENE_PO_LIB = True
except ImportError:
    TIENE_PO_LIB = False

# ==============================================================================
# 1. CONFIGURACIÓN GENERAL Y VARIABLES DE ENTORNO (GITHUB SECRETS)
# ==============================================================================
VERSION_BOT = "v16.1_ventana_dorada"
SSID = (os.environ.get("PO_SSID") or "").strip()
TG_TOKEN = (os.environ.get("TELEGRAM_TOKEN") or "").strip()
TG_CHAT_ID = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()

# False = Solo Mercado Real (0% OTC) | True = Permitir OTC (fines de semana)
PERMITIR_OTC = os.environ.get("PERMITIR_OTC", "false").lower() == "true"

# Parámetros estadísticos y de ejecución
PAYOUT_MINIMO = 80.0
EQUILIBRIO_PCT = round(100.0 / (1.0 + (PAYOUT_MINIMO / 100.0)), 1)  # 55.6%
TAMANO_LOTE = 10
HORAS_EJECUCION_MAX = 5.5

# Lista general de pares líquidos
PARES_BASE = [
    "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF",
    "EURJPY", "GBPJPY", "AUDJPY", "CADJPY", "CHFJPY",
    "EURGBP", "GBPAUD", "GBPCAD", "AUDCAD"
]

# Pares líquidos permitidos específicamente para N1 (excluye AUDCHF y GBPCAD)
PARES_LIQUIDOS_N1 = {
    "EURUSD", "GBPUSD", "USDJPY", "USDCAD", "USDCHF",
    "EURJPY", "EURGBP", "AUDJPY", "AUDUSD", "CADJPY"
}

PRIORIDAD_SETS = {
    "RV-M5": 1,
    "N1": 2,
    "N2": 3,
    "TD12": 4,
}

DURACIONES_ACTIVAS = {
    "RV-M5": ["5m"],
    "N1": ["5m"],
    "N2": ["10m"],
    "TD12": ["2m"],
}

SEGUNDOS_DURACION = {
    "2m": 120,
    "5m": 300,
    "10m": 600,
    "15m": 900,
}

# ==============================================================================
# 2. UTILIDADES DE TELEGRAM Y ESTADÍSTICA
# ==============================================================================
def enviar_telegram(texto: str):
    print(texto)
    if not TG_TOKEN or not TG_CHAT_ID:
        return
    base_tg = "https://" + "api.telegram.org" + "/bot"
    url = f"{base_tg}{TG_TOKEN}/sendMessage"
    bloques = [texto[i:i + 3900] for i in range(0, len(texto), 3900)]
    for bloque in bloques:
        try:
            payload = json.dumps({"chat_id": TG_CHAT_ID, "text": bloque}).encode("utf-8")
            req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=10)
        except Exception as e:
            print(f"[Error Telegram] {e}")

def calcular_z_score(ganadas: int, total_validas: int, p0: float = 0.556) -> float:
    if total_validas == 0:
        return 0.0
    p_hat = ganadas / total_validas
    se = math.sqrt((p0 * (1.0 - p0)) / total_validas)
    return (p_hat - p0) / se if se > 0 else 0.0

def obtener_pip_size(activo: str) -> float:
    return 0.01 if "JPY" in activo.upper() else 0.0001

# ==============================================================================
# 3. CÁLCULO DE INDICADORES TÉCNICOS (VELAS M1 Y M5)
# ==============================================================================
def calcular_indicadores(df: pd.DataFrame) -> dict | None:
    if df is None or len(df) < 35:
        return None

    close = df["close"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    open_p = df["open"].astype(float)

    # 1. RSI (14)
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi_series = 100 - (100 / (1 + rs))
    rsi = float(rsi_series.iloc[-1]) if not np.isnan(rsi_series.iloc[-1]) else 50.0

    # 2. ADX (14)
    tr1 = high - low
    tr2 = (high - close.shift(1)).abs()
    tr3 = (low - close.shift(1)).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / 14, adjust=False).mean()

    up_move = high - high.shift(1)
    down_move = low.shift(1) - low
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)

    plus_di = 100 * (pd.Series(plus_dm, index=df.index).ewm(alpha=1 / 14, adjust=False).mean() / atr)
    minus_di = 100 * (pd.Series(minus_dm, index=df.index).ewm(alpha=1 / 14, adjust=False).mean() / atr)
    dx = (100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan))
    adx_series = dx.ewm(alpha=1 / 14, adjust=False).mean()
    adx = float(adx_series.iloc[-1]) if not np.isnan(adx_series.iloc[-1]) else 20.0
    adx_prev = float(adx_series.iloc[-2]) if len(adx_series) > 1 and not np.isnan(adx_series.iloc[-2]) else adx

    # 3. Bandas de Bollinger (20, 2)
    sma20 = close.rolling(20).mean()
    std20 = close.rolling(20).std()
    bb_upper = float((sma20 + 2 * std20).iloc[-1])
    bb_lower = float((sma20 - 2 * std20).iloc[-1])

    # 4. Canal Donchian (20)
    donchian_high = float(high.iloc[-21:-1].max())
    donchian_low = float(low.iloc[-21:-1].min())

    # 5. Pila de EMAs (9, 21, 50)
    ema9 = float(close.ewm(span=9, adjust=False).mean().iloc[-1])
    ema21 = float(close.ewm(span=21, adjust=False).mean().iloc[-1])
    ema50 = float(close.ewm(span=50, adjust=False).mean().iloc[-1])

    # 6. Estocástico (14, 3)
    low14 = low.rolling(14).min()
    high14 = high.rolling(14).max()
    stoch_k = float((100 * (close - low14) / (high14 - low14).replace(0, np.nan)).iloc[-1])

    # 7. Fibonacci sobre último impulso de 25 velas
    swing_high = float(high.iloc[-25:-1].max())
    swing_low = float(low.iloc[-25:-1].min())
    rango_fibo = swing_high - swing_low

    c_act = float(close.iloc[-1])
    o_act = float(open_p.iloc[-1])
    h_act = float(high.iloc[-1])
    l_act = float(low.iloc[-1])
    c_prev = float(close.iloc[-2])
    o_prev = float(open_p.iloc[-2])

    cuerpo = abs(c_act - o_act)
    mecha_sup = h_act - max(c_act, o_act)
    mecha_inf = min(c_act, o_act) - l_act

    return {
        "close": c_act, "open": o_act, "high": h_act, "low": l_act,
        "c_prev": c_prev, "o_prev": o_prev,
        "cuerpo": cuerpo, "mecha_sup": mecha_sup, "mecha_inf": mecha_inf,
        "rsi": rsi, "adx": adx, "adx_creciente": adx > adx_prev,
        "plus_di": float(plus_di.iloc[-1]), "minus_di": float(minus_di.iloc[-1]),
        "bb_upper": bb_upper, "bb_lower": bb_lower,
        "donchian_high": donchian_high, "donchian_low": donchian_low,
        "ema9": ema9, "ema21": ema21, "ema50": ema50,
        "stoch_k": stoch_k if not np.isnan(stoch_k) else 50.0,
        "swing_high": swing_high, "swing_low": swing_low, "rango_fibo": rango_fibo,
    }

# ==============================================================================
# 4. EVALUACIÓN DE LOS 4 MOTORES DE ALTA PRECISIÓN (RV-M5, N1, N2, TD12)
# ==============================================================================
def evaluar_motores_v16_1(activo: str, ind_m1: dict, ind_m5: dict | None) -> list[dict]:
    candidatos = []
    par_limpio = activo.replace("_otc", "").upper()
    c = ind_m1["close"]
    o = ind_m1["open"]
    rsi = ind_m1["rsi"]
    adx = ind_m1["adx"]

    # --- MOTOR 1: RV-M5 (Calibrado para disparar en extremos M5 con rechazo) ---
    if ind_m5 is not None:
        c5, o5 = ind_m5["close"], ind_m5["open"]
        rsi5 = ind_m5["rsi"]
        if (c5 >= ind_m5["bb_upper"] or ind_m5["high"] >= ind_m5["bb_upper"]) and rsi5 >= 64 and ind_m5["mecha_sup"] >= ind_m5["cuerpo"] * 0.35:
            candidatos.append({"activo": activo, "set": "RV-M5", "dir": "VEN", "rsi": rsi5, "adx": ind_m5["adx"], "pts": 6, "req": 5})
        elif (c5 <= ind_m5["bb_lower"] or ind_m5["low"] <= ind_m5["bb_lower"]) and rsi5 <= 36 and ind_m5["mecha_inf"] >= ind_m5["cuerpo"] * 0.35:
            candidatos.append({"activo": activo, "set": "RV-M5", "dir": "COM", "rsi": rsi5, "adx": ind_m5["adx"], "pts": 6, "req": 5})

    # --- MOTOR 2: N1 (Solo pares líquidos mayores) ---
    if par_limpio in PARES_LIQUIDOS_N1:
        pts_n1_com = 0
        if c <= ind_m1["bb_lower"] or ind_m1["low"] <= ind_m1["bb_lower"]:
            pts_n1_com += 2
        if ind_m1["mecha_inf"] >= ind_m1["cuerpo"] * 1.1 or (c > o and ind_m1["c_prev"] < ind_m1["o_prev"] and c >= ind_m1["o_prev"]):
            pts_n1_com += 2
        if rsi <= 36:
            pts_n1_com += 1
        if ind_m1["stoch_k"] <= 22:
            pts_n1_com += 1
        if pts_n1_com >= 4:
            candidatos.append({"activo": activo, "set": "N1", "dir": "COM", "rsi": rsi, "adx": adx, "pts": pts_n1_com, "req": 4})

        pts_n1_ven = 0
        if c >= ind_m1["bb_upper"] or ind_m1["high"] >= ind_m1["bb_upper"]:
            pts_n1_ven += 2
        if ind_m1["mecha_sup"] >= ind_m1["cuerpo"] * 1.1 or (c < o and ind_m1["c_prev"] > ind_m1["o_prev"] and c <= ind_m1["o_prev"]):
            pts_n1_ven += 2
        if rsi >= 64:
            pts_n1_ven += 1
        if ind_m1["stoch_k"] >= 78:
            pts_n1_ven += 1
        if pts_n1_ven >= 4:
            candidatos.append({"activo": activo, "set": "N1", "dir": "VEN", "rsi": rsi, "adx": adx, "pts": pts_n1_ven, "req": 4})

    # --- MOTOR 3: N2 (Retroceso Fibonacci 35%-65% calibrado) ---
    if ind_m1["rango_fibo"] > 0:
        if ind_m1["ema9"] > ind_m1["ema21"] and c > ind_m1["ema50"]:
            nivel_35 = ind_m1["swing_high"] - 0.35 * ind_m1["rango_fibo"]
            nivel_65 = ind_m1["swing_high"] - 0.65 * ind_m1["rango_fibo"]
            if nivel_65 <= c <= nivel_35 and c > o:
                pts_n2 = 5 + (1 if adx >= 28 else 0) + (1 if 40 <= rsi <= 58 else 0)
                candidatos.append({"activo": activo, "set": "N2", "dir": "COM", "rsi": rsi, "adx": adx, "pts": pts_n2, "req": 5})

        elif ind_m1["ema9"] < ind_m1["ema21"] and c < ind_m1["ema50"]:
            nivel_35 = ind_m1["swing_low"] + 0.35 * ind_m1["rango_fibo"]
            nivel_65 = ind_m1["swing_low"] + 0.65 * ind_m1["rango_fibo"]
            if nivel_35 <= c <= nivel_65 and c < o:
                pts_n2 = 5 + (1 if adx >= 28 else 0) + (1 if 42 <= rsi <= 60 else 0)
                candidatos.append({"activo": activo, "set": "N2", "dir": "VEN", "rsi": rsi, "adx": adx, "pts": pts_n2, "req": 5})

    # --- MOTOR 4: TD12 (Tendencia bajista limpia — solo VENTAS) ---
    if adx >= 24 and ind_m1["minus_di"] > ind_m1["plus_di"] and c < o and c < ind_m1["ema9"] < ind_m1["ema21"]:
        pts_td12 = 5
        if ind_m1["adx_creciente"]:
            pts_td12 += 1
        if c < ind_m1["donchian_low"]:
            pts_td12 += 1
        if 32 <= rsi <= 50:
            pts_td12 += 1
        candidatos.append({"activo": activo, "set": "TD12", "dir": "VEN", "rsi": rsi, "adx": adx, "pts": pts_td12, "req": 5})

    return candidatos

# ==============================================================================
# 5. GESTOR CENTRAL V16.1 (VENTANA DORADA + VETOS + DEDUPLICADOR)
# ==============================================================================
class GestorCentralV16_1:
    def __init__(self):
        self.ultimo_trade_activo = {}
        self.ultimo_trade_divisa = {}
        self.cooldown_activo_seg = 600   # 10 min bloqueo por par exacto
        self.cooldown_divisa_seg = 900   # 15 min bloqueo por divisa base

    def es_ventana_dorada(self, dt_utc: datetime.datetime) -> bool:
        """
        Ventana de máxima efectividad comprobada en tus logs:
        13:30 a 16:15 UTC (equivale a 21:30 - 00:15 AWST / 08:30 - 11:15 EST)
        """
        minutos = dt_utc.hour * 60 + dt_utc.minute
        return (13 * 60 + 30) <= minutos <= (16 * 60 + 15)

    def aplicar_vetos(self, sig: dict, dt_utc: datetime.datetime) -> bool:
        if not self.es_ventana_dorada(dt_utc):
            return False

        s = sig["set"]
        d = sig["dir"]
        rsi = sig["rsi"]
        adx = sig["adx"]

        if s == "RV-M5":
            return adx <= 42

        if s == "N1":
            if adx > 38:
                return False
            return (d == "COM" and rsi <= 38) or (d == "VEN" and rsi >= 62)

        if s == "N2":
            return adx >= 28

        if s == "TD12":
            return d == "VEN" and rsi >= 30

        return False

    def filtrar_y_deduplicar(self, candidatos: list[dict], ahora_ts: float) -> list[dict]:
        dt_utc = datetime.datetime.fromtimestamp(ahora_ts, tz=datetime.timezone.utc)
        validos = [sig for sig in candidatos if self.aplicar_vetos(sig, dt_utc)]
        validos.sort(key=lambda x: PRIORIDAD_SETS.get(x["set"], 99))

        aprobadas = []
        for sig in validos:
            par_limpio = sig["activo"].replace("_otc", "").upper()
            base = par_limpio[:3]
            cotizada = par_limpio[3:6]

            if ahora_ts - self.ultimo_trade_activo.get(par_limpio, 0) < self.cooldown_activo_seg:
                continue
            if (ahora_ts - self.ultimo_trade_divisa.get(base, 0) < self.cooldown_divisa_seg or
                ahora_ts - self.ultimo_trade_divisa.get(cotizada, 0) < self.cooldown_divisa_seg):
                continue

            self.ultimo_trade_activo[par_limpio] = ahora_ts
            self.ultimo_trade_divisa[base] = ahora_ts
            self.ultimo_trade_divisa[cotizada] = ahora_ts

            sig["duraciones"] = DURACIONES_ACTIVAS[sig["set"]]
            aprobadas.append(sig)

        return aprobadas

# ==============================================================================
# 6. MONITOR ESTADÍSTICO (CON EMPATES EXCLUIDOS DEL DENOMINADOR)
# ==============================================================================
class MonitorEstadistico:
    def __init__(self):
        self.abiertas = []
        self.historial = defaultdict(list)
        self.lotes_enviados = defaultdict(int)

    def registrar_entrada(self, op: dict, dur: str, precio_entrada: float, ahora_ts: float):
        seg = SEGUNDOS_DURACION[dur]
        self.abiertas.append({
            "inicio_ts": ahora_ts,
            "fin_ts": ahora_ts + seg,
            "activo": op["activo"],
            "dir": op["dir"],
            "set": op["set"],
            "dur": dur,
            "pts": f"{op['pts']}/7" if op["set"] != "TD12" else f"{op['pts']}/8",
            "req": f"{op['req']}/7" if op["set"] != "TD12" else f"{op['req']}/8",
            "precio_in": precio_entrada,
            "rsi": op["rsi"],
            "adx": op["adx"],
        })

    def liquidar_vencidas(self, precios_actuales: dict, ahora_ts: float):
        pendientes = []
        for tr in self.abiertas:
            if ahora_ts < tr["fin_ts"]:
                pendientes.append(tr)
                continue

            precio_out = precios_actuales.get(tr["activo"])
            if precio_out is None:
                pendientes.append(tr)
                continue

            pip_size = obtener_pip_size(tr["activo"])
            diff_pips = (precio_out - tr["precio_in"]) / pip_size
            if tr["dir"] == "VEN":
                diff_pips = -diff_pips

            if abs(diff_pips) < 0.01:
                tr["res"] = "EMP"
                tr["ctl"] = "EMP"
            elif diff_pips > 0:
                tr["res"] = "WIN"
                tr["ctl"] = "LOS"
            else:
                tr["res"] = "LOS"
                tr["ctl"] = "WIN"

            tr["pips"] = diff_pips
            clave = (tr["set"], tr["dur"])
            self.historial[clave].append(tr)

            validas = [r for r in self.historial[clave] if r["res"] != "EMP"]
            if len(validas) > 0 and len(validas) % TAMANO_LOTE == 0 and tr["res"] != "EMP":
                self.lotes_enviados[clave] += 1
                self.imprimir_tabla_lote(clave)

        self.abiertas = pendientes

    def imprimir_tabla_lote(self, clave: tuple):
        set_name, dur = clave
        regs = self.historial[clave]
        lote_actual = regs[-TAMANO_LOTE:]
        num_lote = self.lotes_enviados[clave]

        g_lote = sum(1 for r in lote_actual if r["res"] == "WIN")
        p_lote = sum(1 for r in lote_actual if r["res"] == "LOS")
        tot_lote = g_lote + p_lote
        pct_lote = (g_lote / tot_lote * 100) if tot_lote > 0 else 0.0
        z_lote = calcular_z_score(g_lote, tot_lote, EQUILIBRIO_PCT / 100.0)

        g_acum = sum(1 for r in regs if r["res"] == "WIN")
        p_acum = sum(1 for r in regs if r["res"] == "LOS")
        tot_acum = g_acum + p_acum
        pct_acum = (g_acum / tot_acum * 100) if tot_acum > 0 else 0.0
        z_acum = calcular_z_score(g_acum, tot_acum, EQUILIBRIO_PCT / 100.0)

        lineas = [
            f"📊 TABLA {set_name} · {dur} ({VERSION_BOT})",
            f"Lote #{num_lote}: {g_lote}G / {p_lote}P ({pct_lote:.1f}%) | Z vs eq: {z_lote:+.2f}",
            f"Acumulado {set_name} {dur}: {g_acum}G / {p_acum}P ({pct_acum:.1f}%) | Eq {EQUILIBRIO_PCT}% | Z {z_acum:+.2f}",
            "",
            "INICIO         FIN            ACTIVO     DIR SET   DUR  PTS REQ RES  PIPS  CTL RSI  ADX",
        ]

        for r in lote_actual:
            t_in = datetime.datetime.fromtimestamp(r["inicio_ts"]).strftime("%d/%m %H:%M:%S")
            t_out = datetime.datetime.fromtimestamp(r["fin_ts"]).strftime("%d/%m %H:%M:%S")
            lineas.append(
                f"{t_in} {t_out} {r['activo']:<10} {r['dir']} {r['set']:<5} {r['dur']:<4} "
                f"{r['pts']} {r['req']} {r['res']} {r['pips']:+5.1f} {r['ctl']} {r['rsi']:4.1f} {r['adx']:4.1f}"
            )

        enviar_telegram("\n".join(lineas))

# ==============================================================================
# 7. BUCLE PRINCIPAL DE CONEXIÓN Y ESCANEO (SOLO MODO DEMO)
# ==============================================================================
async def ejecutar_radar():
    inicio_bot = time.time()
    es_demo_valido = '"isDemo":1' in SSID and TIENE_PO_LIB
    api = None

    if TIENE_PO_LIB and SSID != "":
        try:
            api = PocketOptionAsync(SSID)
            await asyncio.sleep(3)
        except Exception as e:
            print(f"[Aviso Conexión PO] {e}")
            api = None

    modo_txt = "✅ Cuenta Demo Real Conectada" if (api and es_demo_valido) else "⛔ SSID no es demo o sin conexión: SOLO simulación por precio"
    activos_activos = [f"{p}_otc" for p in PARES_BASE] if PERMITIR_OTC else PARES_BASE

    gestor = GestorCentralV16_1()
    monitor = MonitorEstadistico()

    resumen_inicio = (
        f"🤖 Radar {VERSION_BOT} activo | {modo_txt}\n"
        f"• Motores activos: 4 (RV-M5, N1-Líquidos, N2-Fibo, TD12-VEN)\n"
        f"• Ventana Dorada: 13:30 a 16:15 UTC (21:30 a 00:15 AWST)\n"
        f"• Deduplicador Central: Activo (10m par / 15m divisa)\n"
        f"• Payout mín: {PAYOUT_MINIMO:.0f}% | Equilibrio: {EQUILIBRIO_PCT}%"
    )
    enviar_telegram(resumen_inicio)

    ultimo_minuto_evaluado = -1

    while (time.time() - inicio_bot) < (HORAS_EJECUCION_MAX * 3600):
        ahora = time.time()
        dt_utc = datetime.datetime.fromtimestamp(ahora, tz=datetime.timezone.utc)

        if dt_utc.second >= 2 and dt_utc.minute != ultimo_minuto_evaluado:
            ultimo_minuto_evaluado = dt_utc.minute
            senales_ciclo = []
            precios_cierre = {}

            for activo in activos_activos:
                if api is None:
                    break
                try:
                    if hasattr(api, "get_candles_live"):
                        velas_m1 = await api.get_candles_live(activo, 60, 60)
                    else:
                        velas_m1 = await api.get_candles(activo, 60, 60)
                    if not velas_m1:
                        continue
                    df_m1 = pd.DataFrame(velas_m1)
                    precios_cierre[activo] = float(df_m1["close"].iloc[-1])

                    ind_m1 = calcular_indicadores(df_m1)
                    if ind_m1 is None:
                        continue

                    ind_m5 = None
                    if dt_utc.minute % 5 == 0:
                        if hasattr(api, "get_candles_live"):
                            velas_m5 = await api.get_candles_live(activo, 300, 40)
                        else:
                            velas_m5 = await api.get_candles(activo, 300, 40)
                        if velas_m5:
                            ind_m5 = calcular_indicadores(pd.DataFrame(velas_m5))

                    candidatos_par = evaluar_motores_v16_1(activo, ind_m1, ind_m5)
                    senales_ciclo.extend(candidatos_par)
                except Exception:
                    continue

            monitor.liquidar_vencidas(precios_cierre, ahora)
            aprobadas = gestor.filtrar_y_deduplicar(senales_ciclo, ahora)

            for op in aprobadas:
                precio_in = precios_cierre.get(op["activo"])
                if precio_in is None:
                    continue

                for dur in op["duraciones"]:
                    monitor.registrar_entrada(op, dur, precio_in, ahora)
                    if api is not None and es_demo_valido:
                        try:
                            accion = "call" if op["dir"] == "COM" else "put"
                            await api.buy(op["activo"], 1.0, accion, SEGUNDOS_DURACION[dur])
                        except Exception as e:
                            print(f"[Error Orden Demo] {e}")

        await asyncio.sleep(0.5)

if __name__ == "__main__":
    asyncio.run(ejecutar_radar())
