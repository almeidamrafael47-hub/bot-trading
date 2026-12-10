"""
Bot de alertas y ejecucion DEMO en Pocket Option -> Telegram [v6_demo_otc_normales]

- Divisas OTC (24h) + Divisas Normales (solo de 17:00 a 20:00 Perth)
- Payout minimo >= 85% en tiempo real
- FADE (2 min): ADX <= 55 + freno real en FADE COMPRA (RSI <= 43 y cuerpo1 <= cuerpo2 * 0.85)
- TEND (3 min): ADX >= 42 + RSI fresco (50-58 compra / 42-50 venta)
- REV5 (5 min) y REV10 (10 min): muros reales M5/M15 + RSI extremo (sin exigir Bollinger simultaneo)
- Ejecucion automatica directa en Cuenta DEMO (con verificacion isDemo y freno de seguridad)
"""
import asyncio
import html
import json
import math
import os
import re
import time
import warnings
import urllib.parse
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from BinaryOptionsToolsV2.pocketoption import PocketOptionAsync

warnings.filterwarnings("ignore", category=DeprecationWarning)

# ----------------------------- CONFIGURACION -----------------------------
VERSION_ESTRATEGIA = "v6_demo_otc_normales"   # Resetea tablas a 0 al cambiar version

SSID = (os.environ.get("PO_SSID") or r'PEGA_AQUI_TU_SSID').strip()
_m = re.search(r"\d{8,12}:[A-Za-z0-9_-]{35}", os.environ.get("TELEGRAM_TOKEN", ""))
TOKEN = _m.group(0) if _m else "".join(os.environ.get("TELEGRAM_TOKEN", "").split())
CHAT_ID = "".join(os.environ.get("TELEGRAM_CHAT_ID", "").split())

# Ejecucion automatica en Cuenta DEMO
EJECUTAR_DEMO = True              # True = abre operaciones reales en cuenta DEMO; False = solo alertas
MONTO_DEMO = 1.0                  # Monto en dolares demo por operacion
SOLO_SI_ES_DEMO = True            # Bloqueo de seguridad: exige "isDemo":1 en el SSID para operar
MAX_PERDIDAS_SEGUIDAS = 5         # Pausa ordenes automaticas tras 5 perdidas seguidas

PARES_OTC = [
    "CHFJPY_otc", "AUDJPY_otc", "GBPAUD_otc", "USDCHF_otc", "USDCAD_otc",
    "GBPJPY_otc", "EURJPY_otc", "CADJPY_otc", "EURGBP_otc", "GBPUSD_otc",
    "AUDCAD_otc", "EURCHF_otc", "GBPCHF_otc", "EURAUD_otc", "EURCAD_otc",
    "GBPCAD_otc", "NZDJPY_otc", "CADCHF_otc", "NZDCAD_otc", "NZDCHF_otc",
    "USDJPY_otc",
]

# Divisas normales (mercado real): operan SOLO de 17:00 a 20:00 (5 PM a 8 PM Perth)
PARES_NORMALES = [
    "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD",
    "EURJPY", "GBPJPY", "EURGBP", "AUDJPY", "EURAUD", "EURCAD", "GBPAUD",
]
HORA_NORMALES_INI = 17            # 5:00 PM Perth
HORA_NORMALES_FIN = 20            # 8:00 PM Perth

TODOS_ACTIVOS = PARES_OTC + PARES_NORMALES

TZ = ZoneInfo("Australia/Perth")
HORA_INICIO = 0                   # 24 horas activo para OTC
HORA_FIN = 24
DIAS_ACTIVOS = {0, 1, 2, 3, 4, 5, 6}

TIEMPOS = (2, 3, 5, 10)
PAYOUT_MIN = 85                   # Payout minimo requerido (>= 85%)
MAX_ALERTAS_MIN = 1               # Maximo 1 entrada por minuto
COOLDOWN_WIN_SEG = 180            # 3 min de descanso por activo tras ganar
BLOQUEO_DIVISA_SEG = 900          # 15 min de congelamiento por moneda tras perder

HISTORIAL_M1_SEG = 3600
HISTORIAL_M5_SEG = 60000
HISTORIAL_M15_SEG = 90000
MAX_VELAS_M1 = 120
MAX_VELAS_M5 = 220
MAX_VELAS_M15 = 120

LOTE = 50
ESTADO_ARCH = "estado.json"
PUNTO_EQUILIBRIO = 52.1

# Filtros Tendencia / Fade (2 y 3 min)
RSI_COMPRA = (50.0, 67.0)
RSI_VENTA = (33.0, 50.0)
ADX_MIN_TEND = 30.0

# Filtros Reversion M5 (5 min)
RSI_REV5_VENTA = 67.0
RSI_REV5_COMPRA = 33.0
ADX_MAX_REV5 = 55.0

# Filtros Reversion Macro M15 (10 min)
RSI_REV10_VENTA = 68.0
RSI_REV10_COMPRA = 32.0
ADX_MAX_REV10 = 52.0

EN_GITHUB = os.environ.get("GITHUB_ACTIONS") == "true"
MAX_RUN_SEG = 21300

# ------------------------------ INDICADORES ------------------------------
def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()

def rsi(close, n=14):
    d = close.diff()
    up = d.clip(lower=0)
    dn = -d.clip(upper=0)
    ru = up.ewm(alpha=1 / n, adjust=False).mean()
    rd = dn.ewm(alpha=1 / n, adjust=False).mean()
    rs = ru / rd.replace(0, np.nan)
    return 100 - 100 / (1 + rs)

def macd_hist(close):
    m = ema(close, 12) - ema(close, 26)
    return m - ema(m, 9)

def stoch(h, l, c, k=14, smooth=3, d=3):
    ll = l.rolling(k).min()
    hh = h.rolling(k).max()
    raw = 100 * (c - ll) / (hh - ll).replace(0, np.nan)
    kk = raw.rolling(smooth).mean()
    return kk, kk.rolling(d).mean()

def cci(h, l, c, n=20):
    tp = (h + l + c) / 3
    sma = tp.rolling(n).mean()
    md = tp.rolling(n).apply(lambda x: np.abs(x - x.mean()).mean(), raw=True)
    return (tp - sma) / (0.015 * md.replace(0, np.nan))

def atr_serie(h, l, c, n=14):
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()

def adx_serie(h, l, c, n=7):
    up = h.diff()
    dn = -l.diff()
    plus = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=h.index)
    minus = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=h.index)
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / n, adjust=False).mean()
    pdi = 100 * plus.ewm(alpha=1 / n, adjust=False).mean() / atr
    mdi = 100 * minus.ewm(alpha=1 / n, adjust=False).mean() / atr
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return dx.ewm(alpha=1 / n, adjust=False).mean()

def bollinger(close, n=20, k=2.0):
    mid = close.rolling(n).mean()
    std = close.rolling(n).std()
    return mid + k * std, mid, mid - k * std

# ---------------------- CACHE DE PAYOUTS Y ACTIVO ------------------------
activos_invalidos = set()
payouts_cache = {}

def es_normal(activo):
    return not activo.endswith("_otc")

def horario_activo_ok(activo, dt_perth):
    if es_normal(activo):
        return dt_perth.weekday() < 5 and (HORA_NORMALES_INI <= dt_perth.hour < HORA_NORMALES_FIN)
    return True

async def consultar_payout_activo(api, activo):
    for nombre_metodo in ("payout", "get_payout"):
        fn = getattr(api, nombre_metodo, None)
        if fn is not None:
            val = await asyncio.wait_for(fn(activo), 10)
            if isinstance(val, dict):
                val = val.get("payout") or val.get("profit") or val.get("value")
            if val is not None:
                return int(float(val))
    return None

async def tarea_actualizar_payouts(api):
    while True:
        try:
            dt_perth = datetime.now(TZ)
            for activo in TODOS_ACTIVOS:
                if activo in activos_invalidos:
                    continue
                if es_normal(activo) and not horario_activo_ok(activo, dt_perth):
                    continue
                try:
                    p_val = await consultar_payout_activo(api, activo)
                    if p_val is not None:
                        payouts_cache[activo] = p_val
                except Exception as e:
                    if "Invalid asset" in str(e):
                        activos_invalidos.add(activo)
                await asyncio.sleep(0.2)
        except Exception as e:
            print("Error actualizando cache de payouts:", e)
        await asyncio.sleep(60)
# -------------------- TECHOS Y PISOS REALES (M5 Y M15) -------------------
velas_m1 = {a: {} for a in TODOS_ACTIVOS}
velas_m5 = {a: {} for a in TODOS_ACTIVOS}
velas_m15 = {a: {} for a in TODOS_ACTIVOS}

sr_m5_cache = {a: {"ultimo": 0, "techos": [], "pisos": [], "atr": 0.0} for a in TODOS_ACTIVOS}
sr_m15_cache = {a: {"ultimo": 0, "techos": [], "pisos": [], "atr": 0.0} for a in TODOS_ACTIVOS}

def a_df(velas):
    df = pd.DataFrame(velas)
    df["dt"] = pd.to_datetime(df["time"], unit="s", utc=True)
    df = df.drop_duplicates("time").sort_values("time").set_index("dt")
    return df[["time", "open", "high", "low", "close"]].astype(float)

def recalcular_muros(bucket, cache_dict, activo, periodo_seg, max_velas, sep_velas):
    if len(bucket) < 25:
        return
    ts_actual = int(time.time()) // periodo_seg * periodo_seg
    cerradas = [v for t, v in sorted(bucket.items()) if t < ts_actual][-max_velas:]
    if len(cerradas) < 20:
        return

    ultimo_ts = cerradas[-1]["time"]
    if cache_dict[activo]["ultimo"] == ultimo_ts:
        return

    df = a_df(cerradas)
    highs = df["high"].values
    lows = df["low"].values
    closes = df["close"].values
    atr_val = float(atr_serie(df["high"], df["low"], df["close"], n=14).iloc[-1])
    if np.isnan(atr_val) or atr_val <= 0:
        atr_val = float(np.mean(highs - lows))

    tol_agrup = max(0.25 * atr_val, 1e-6)
    n = len(df)

    picos = []
    valles = []
    for i in range(2, n - 2):
        if highs[i] >= highs[i - 1] and highs[i] >= highs[i - 2] and highs[i] >= highs[i + 1] and highs[i] >= highs[i + 2]:
            picos.append((i, float(highs[i])))
        if lows[i] <= lows[i - 1] and lows[i] <= lows[i - 2] and lows[i] <= lows[i + 1] and lows[i] <= lows[i + 2]:
            valles.append((i, float(lows[i])))

    def construir_muros(puntos, es_techo):
        muros = []
        for idx, precio in puntos:
            asignado = False
            for m in muros:
                if abs(precio - m["precio"]) <= tol_agrup:
                    if idx - m["ultimo_idx"] >= sep_velas:
                        m["precio"] = (m["precio"] * m["toques"] + precio) / (m["toques"] + 1)
                        m["toques"] += 1
                        m["ultimo_idx"] = idx
                    asignado = True
                    break
            if not asignado:
                muros.append({"precio": precio, "toques": 1, "ultimo_idx": idx})

        validos = []
        for m in muros:
            if m["toques"] < 2:
                continue
            roto = False
            for j in range(m["ultimo_idx"] + 1, n):
                if es_techo and closes[j] > m["precio"] + 0.15 * atr_val:
                    roto = True
                    break
                if (not es_techo) and closes[j] < m["precio"] - 0.15 * atr_val:
                    roto = True
                    break
            if not roto:
                validos.append(m)
        return validos

    cache_dict[activo] = {
        "ultimo": ultimo_ts,
        "techos": construir_muros(picos, es_techo=True),
        "pisos": construir_muros(valles, es_techo=False),
        "atr": atr_val,
    }

def consultar_muro(cache_dict, activo, precio, mult_zona):
    info = cache_dict[activo]
    atr_val = info["atr"]
    if atr_val <= 0:
        return False, False, 999.0, 999.0

    zona = mult_zona * atr_val
    techos = info["techos"]
    pisos = info["pisos"]

    en_techo = any(abs(precio - m["precio"]) <= zona for m in techos)
    en_piso = any(abs(precio - m["precio"]) <= zona for m in pisos)

    techos_arriba = [m["precio"] for m in techos if m["precio"] >= precio - zona]
    pisos_abajo = [m["precio"] for m in pisos if m["precio"] <= precio + zona]

    dist_techo_atr = ((min(techos_arriba) - precio) / atr_val) if techos_arriba else 999.0
    dist_piso_atr = ((precio - max(pisos_abajo)) / atr_val) if pisos_abajo else 999.0
    return en_piso, en_techo, dist_piso_atr, dist_techo_atr

# ------------------------------- DATOS -----------------------------------
async def descargar_historial_inicial(api, activo):
    if activo in activos_invalidos:
        return
    try:
        v15 = await asyncio.wait_for(api.get_candles(activo, 900, HISTORIAL_M15_SEG), 25)
        df15 = a_df(v15)
        if not df15.empty:
            for _, row in df15.tail(MAX_VELAS_M15).iterrows():
                t15 = int(row["time"])
                velas_m15[activo][t15] = {
                    "time": t15, "open": row["open"], "high": row["high"],
                    "low": row["low"], "close": row["close"],
                }
            recalcular_muros(velas_m15[activo], sr_m15_cache, activo, 900, MAX_VELAS_M15, sep_velas=6)
    except Exception as e:
        if "Invalid asset" in str(e):
            activos_invalidos.add(activo)
            return

    try:
        v5 = await asyncio.wait_for(api.get_candles(activo, 300, HISTORIAL_M5_SEG), 25)
        df5 = a_df(v5)
        if not df5.empty:
            for _, row in df5.tail(MAX_VELAS_M5).iterrows():
                t5 = int(row["time"])
                velas_m5[activo][t5] = {
                    "time": t5, "open": row["open"], "high": row["high"],
                    "low": row["low"], "close": row["close"],
                }
            recalcular_muros(velas_m5[activo], sr_m5_cache, activo, 300, MAX_VELAS_M5, sep_velas=8)
    except Exception as e:
        if "Invalid asset" in str(e):
            activos_invalidos.add(activo)
            return

    try:
        v1 = await asyncio.wait_for(api.get_candles(activo, 60, HISTORIAL_M1_SEG), 20)
        df1 = a_df(v1)
        if not df1.empty and (time.time() - df1["time"].iloc[-1] <= 150):
            for _, row in df1.tail(MAX_VELAS_M1).iterrows():
                t1 = int(row["time"])
                velas_m1[activo][t1] = {
                    "time": t1, "open": row["open"], "high": row["high"],
                    "low": row["low"], "close": row["close"],
                }
    except Exception as e:
        if "Invalid asset" in str(e):
            activos_invalidos.add(activo)

async def escuchar_activo(api, activo):
    while True:
        if activo in activos_invalidos:
            return
        try:
            stream = await api.subscribe_symbol(activo)
            async for tick in stream:
                precio = float(tick.get("price") or tick.get("close") or tick.get("value"))
                ts = float(tick.get("time") or tick.get("timestamp") or time.time())
                if ts > 1e12:
                    ts /= 1000.0

                m1 = int(ts) // 60 * 60
                b1 = velas_m1[activo]
                if m1 not in b1:
                    b1[m1] = {"time": m1, "open": precio, "high": precio, "low": precio, "close": precio}
                    if len(b1) > MAX_VELAS_M1:
                        for viejo in sorted(b1.keys())[:-MAX_VELAS_M1]:
                            del b1[viejo]
                else:
                    v = b1[m1]
                    v["high"] = max(v["high"], precio)
                    v["low"] = min(v["low"], precio)
                    v["close"] = precio

                m5 = int(ts) // 300 * 300
                b5 = velas_m5[activo]
                if m5 not in b5:
                    b5[m5] = {"time": m5, "open": precio, "high": precio, "low": precio, "close": precio}
                    if len(b5) > MAX_VELAS_M5:
                        for viejo in sorted(b5.keys())[:-MAX_VELAS_M5]:
                            del b5[viejo]
                    recalcular_muros(b5, sr_m5_cache, activo, 300, MAX_VELAS_M5, sep_velas=8)
                else:
                    v5 = b5[m5]
                    v5["high"] = max(v5["high"], precio)
                    v5["low"] = min(v5["low"], precio)
                    v5["close"] = precio

                m15 = int(ts) // 900 * 900
                b15 = velas_m15[activo]
                if m15 not in b15:
                    b15[m15] = {"time": m15, "open": precio, "high": precio, "low": precio, "close": precio}
                    if len(b15) > MAX_VELAS_M15:
                        for viejo in sorted(b15.keys())[:-MAX_VELAS_M15]:
                            del b15[viejo]
                    recalcular_muros(b15, sr_m15_cache, activo, 900, MAX_VELAS_M15, sep_velas=6)
                else:
                    v15 = b15[m15]
                    v15["high"] = max(v15["high"], precio)
                    v15["low"] = min(v15["low"], precio)
                    v15["close"] = precio
        except Exception as e:
            if "Invalid asset" in str(e):
                activos_invalidos.add(activo)
                return
            await asyncio.sleep(3)

def obtener_df_m1(activo, cerradas):
    bucket = velas_m1[activo]
    if not bucket:
        return pd.DataFrame()
    df = a_df(list(bucket.values()))
    minuto = int(time.time()) // 60 * 60
    return df[df["time"] < minuto] if cerradas else df[df["time"] <= minuto]

def obtener_df_m5_cerradas(activo):
    bucket = velas_m5[activo]
    if not bucket:
        return pd.DataFrame()
    df = a_df(list(bucket.values()))
    m5_actual = int(time.time()) // 300 * 300
    return df[df["time"] < m5_actual]

async def precio_actual(api, activo):
    bucket = velas_m1[activo]
    if bucket:
        ultimo_m = max(bucket.keys())
        if time.time() - ultimo_m <= 75:
            return float(bucket[ultimo_m]["close"])
    v = await asyncio.wait_for(api.get_candles(activo, 60, 180), 20)
    return float(a_df(v)["close"].iloc[-1])

def calcular(activo, df1, df5):
    if len(df1) < 30 or len(df5) < 15:
        return None

    c = df1["close"]
    o = df1["open"]
    h = df1["high"]
    l = df1["low"]

    mh = macd_hist(c)
    k, d = stoch(h, l, c)
    adx5_s = adx_serie(df5["high"], df5["low"], df5["close"], n=7)
    bb_up, bb_mid, bb_low = bollinger(c, 20, 2.0)

    c1, c2, c3 = c.iloc[-1], c.iloc[-2], c.iloc[-3]
    o1, o2, o3 = o.iloc[-1], o.iloc[-2], o.iloc[-3]
    h1, l1 = h.iloc[-1], l.iloc[-1]
    h2, l2 = h.iloc[-2], l.iloc[-2]
    rango1 = max(h1 - l1, 1e-9)
    cuerpo1 = abs(c1 - o1)
    cuerpo2 = abs(c2 - o2)
    cuerpo3 = abs(c3 - o3)
    cuerpo_prom = (cuerpo1 + cuerpo2 + cuerpo3) / 3.0

    mecha_sup = h1 - max(c1, o1)
    mecha_inf = min(c1, o1) - l1

    consec_verdes = 0
    for i in range(1, min(9, len(c))):
        if c.iloc[-i] > o.iloc[-i]:
            consec_verdes += 1
        else:
            break

    consec_rojas = 0
    for i in range(1, min(9, len(c))):
        if c.iloc[-i] < o.iloc[-i]:
            consec_rojas += 1
        else:
            break

    prev_verdes = 0
    for i in range(2, min(10, len(c))):
        if c.iloc[-i] > o.iloc[-i]:
            prev_verdes += 1
        else:
            break

    prev_rojas = 0
    for i in range(2, min(10, len(c))):
        if c.iloc[-i] < o.iloc[-i]:
            prev_rojas += 1
        else:
            break

    en_piso5, en_techo5, dist_piso5, dist_techo5 = consultar_muro(sr_m5_cache, activo, c1, mult_zona=0.30)
    en_piso15, en_techo15, _, _ = consultar_muro(sr_m15_cache, activo, c1, mult_zona=0.35)
    rsi_s = rsi(c)
    sin_vela_gigante = cuerpo1 <= cuerpo_prom * 1.9

    out = {
        "close": c1, "open": o1,
        "h1": h1, "l1": l1, "h2": h2, "l2": l2,
        "cuerpo1": cuerpo1, "cuerpo2": cuerpo2,
        "mecha_sup": mecha_sup, "mecha_inf": mecha_inf,
        "rango1": rango1,
        "consec_verdes": consec_verdes,
        "consec_rojas": consec_rojas,
        "prev_verdes": prev_verdes,
        "prev_rojas": prev_rojas,
        "en_piso5": en_piso5, "en_techo5": en_techo5,
        "dist_piso5": dist_piso5, "dist_techo5": dist_techo5,
        "en_piso15": en_piso15, "en_techo15": en_techo15,
        "sin_vela_gigante": sin_vela_gigante,
        "ema9": ema(c, 9).iloc[-1],
        "ema21": ema(c, 21).iloc[-1],
        "rsi": rsi_s.iloc[-1],
        "rsi_prev": rsi_s.iloc[-2],
        "macd_hist": mh.iloc[-1],
        "macd_hist_prev": mh.iloc[-2],
        "k": k.iloc[-1],
        "k_prev": k.iloc[-2],
        "d": d.iloc[-1],
        "cci": cci(h, l, c).iloc[-1],
        "adx5": adx5_s.iloc[-1],
        "adx5_prev": adx5_s.iloc[-2],
        "ema10_5m": ema(df5["close"], 10).iloc[-1],
        "bb_up": bb_up.iloc[-1],
        "bb_low": bb_low.iloc[-1],
    }
    if any(pd.isna(v) for v in out.values() if isinstance(v, (int, float))):
        return None
    return out

def evaluar(c, hora_perth):
    resultados = []

    # --- 1. FADE 2M BLINDADO (ADX <= 55) Y TEND 3M CORREGIDO (ADX >= 42 + RSI FRESCO) ---
    adx_base_ok = (c["adx5"] >= ADX_MIN_TEND) and (c["adx5"] >= c["adx5_prev"])
    rsi_comp_ok = RSI_COMPRA[0] <= c["rsi"] <= RSI_COMPRA[1]
    rsi_vent_ok = RSI_VENTA[0] <= c["rsi"] <= RSI_VENTA[1]

    vela_comp_ok = (
        c["consec_verdes"] == 2
        and c["dist_techo5"] >= 0.30
        and c["mecha_sup"] <= c["rango1"] * 0.35
        and c["sin_vela_gigante"]
        and c["close"] < c["bb_up"]
    )
    vela_vent_ok = (
        c["consec_rojas"] == 2
        and c["dist_piso5"] >= 0.30
        and c["mecha_inf"] <= c["rango1"] * 0.35
        and c["sin_vela_gigante"]
        and c["close"] > c["bb_low"]
    )

    if adx_base_ok and rsi_comp_ok and vela_comp_ok:
        pts_c = sum([
            c["close"] > c["ema9"] > c["ema21"],
            rsi_comp_ok,
            c["macd_hist"] > c["macd_hist_prev"],
            c["k"] > c["d"] and 35 <= c["k"] <= 75,
            60 <= c["cci"] <= 130,
            vela_comp_ok,
            adx_base_ok,
            c["close"] > c["ema10_5m"],
        ])
        if pts_c >= 7 and c["adx5"] >= 42.0 and 50.0 <= c["rsi"] <= 58.0:
            resultados.append(("TEND", "COMPRA", pts_c, 8, (3,)))
        elif 5 <= pts_c <= 6 and c["adx5"] <= 55.0:
            resultados.append(("FADE", "VENTA", pts_c, 8, (2,)))

    if adx_base_ok and rsi_vent_ok and vela_vent_ok:
        pts_v = sum([
            c["close"] < c["ema9"] < c["ema21"],
            rsi_vent_ok,
            c["macd_hist"] < c["macd_hist_prev"],
            c["k"] < c["d"] and 25 <= c["k"] <= 65,
            -130 <= c["cci"] <= -60,
            vela_vent_ok,
            adx_base_ok,
            c["close"] < c["ema10_5m"],
        ])
        if pts_v >= 7 and c["adx5"] >= 42.0 and 42.0 <= c["rsi"] <= 50.0:
            resultados.append(("TEND", "VENTA", pts_v, 8, (3,)))
        elif 5 <= pts_v <= 6 and c["adx5"] <= 55.0 and c["rsi"] <= 43.0 and c["cuerpo1"] <= c["cuerpo2"] * 0.85:
            resultados.append(("FADE", "COMPRA", pts_v, 8, (2,)))

    # --- 2. REVERSION M5 DESTRABADA (5 MIN — MURO M5 + RSI 67/33) ---
    if c["adx5"] <= ADX_MAX_REV5:
        pts_min_rev5 = 3 if (18 <= hora_perth < 24) else 2

        if (c["close"] < c["open"] and c["prev_verdes"] >= 2 and c["en_techo5"]
                and (c["rsi"] >= RSI_REV5_VENTA or c["rsi_prev"] >= RSI_REV5_VENTA)):
            conf = sum([
                c["cuerpo1"] >= c["cuerpo2"] * 0.60,
                c["mecha_sup"] >= c["rango1"] * 0.18,
                c["rsi"] < c["rsi_prev"],
            ])
            if conf >= pts_min_rev5:
                resultados.append(("REV5", "VENTA", conf, 3, (5,)))

        if (c["close"] > c["open"] and c["prev_rojas"] >= 2 and c["en_piso5"]
                and (c["rsi"] <= RSI_REV5_COMPRA or c["rsi_prev"] <= RSI_REV5_COMPRA)):
            conf = sum([
                c["cuerpo1"] >= c["cuerpo2"] * 0.60,
                c["mecha_inf"] >= c["rango1"] * 0.18,
                c["rsi"] > c["rsi_prev"],
            ])
            if conf >= pts_min_rev5:
                resultados.append(("REV5", "COMPRA", conf, 3, (5,)))

    # --- 3. REVERSION MACRO M15 DESTRABADA (10 MIN — MURO M15 + RSI 68/32) ---
    if c["adx5"] <= ADX_MAX_REV10:
        if (c["close"] < c["open"] and c["prev_verdes"] >= 2 and c["en_techo15"]
                and (c["rsi"] >= RSI_REV10_VENTA or c["rsi_prev"] >= RSI_REV10_VENTA)):
            conf10 = sum([
                c["cuerpo1"] >= c["cuerpo2"] * 0.60,
                c["mecha_sup"] >= c["rango1"] * 0.18,
                c["k"] >= 70 and c["k"] < c["k_prev"],
            ])
            if conf10 >= 2:
                resultados.append(("REV10", "VENTA", conf10, 3, (10,)))

        if (c["close"] > c["open"] and c["prev_rojas"] >= 2 and c["en_piso15"]
                and (c["rsi"] <= RSI_REV10_COMPRA or c["rsi_prev"] <= RSI_REV10_COMPRA)):
            conf10 = sum([
                c["cuerpo1"] >= c["cuerpo2"] * 0.60,
                c["mecha_inf"] >= c["rango1"] * 0.18,
                c["k"] <= 30 and c["k"] > c["k_prev"],
            ])
            if conf10 >= 2:
                resultados.append(("REV10", "COMPRA", conf10, 3, (10,)))

    return resultados
# -------------------------------- HORARIO --------------------------------
def en_ventana(ts=None):
    dt = datetime.fromtimestamp(ts if ts is not None else time.time(), TZ)
    return dt.weekday() in DIAS_ACTIVOS and HORA_INICIO <= dt.hour < HORA_FIN

def ventana_terminada(ts):
    if HORA_INICIO == 0 and HORA_FIN == 24:
        return False
    dt = datetime.fromtimestamp(ts, TZ)
    return dt.hour >= HORA_FIN or dt.weekday() not in DIAS_ACTIVOS

def franja_horaria(hora_str):
    try:
        h = int(hora_str.split()[1].split(":")[0])
        if 0 <= h < 6:
            return "00-06h"
        if 6 <= h < 12:
            return "06-12h"
        if 12 <= h < 18:
            return "12-18h"
        return "18-24h"
    except Exception:
        return "N/A"

# ------------------------------- TELEGRAM --------------------------------
def _enviar(texto):
    if not TOKEN or not CHAT_ID:
        return
    dominio = "api." + "telegram.org"
    tok = TOKEN.split("/")[-1].lstrip("bot")
    url = f"https://{dominio}/bot{tok}/sendMessage"
    data = urllib.parse.urlencode(
        {"chat_id": CHAT_ID, "text": texto, "parse_mode": "HTML"}
    ).encode()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for intento in range(3):
        try:
            req = urllib.request.Request(url, data=data, headers={"Connection": "close"})
            opener.open(req, timeout=10).read()
            return
        except Exception as e:
            if intento == 2:
                print("Error Telegram tras 3 intentos:", e)
            else:
                time.sleep(1.0)

async def enviar(texto):
    print(texto)
    await asyncio.to_thread(_enviar, texto)

# ---------------- EJECUCION AUTOMATICA EN CUENTA DEMO --------------------
perdidas_seguidas = 0

def ssid_es_demo():
    return ('"isDemo":1' in SSID) or ('"isDemo": 1' in SSID)

async def ejecutar_orden_demo(api, activo, direc, minutos):
    """Abre la operacion real en cuenta DEMO si esta habilitado y seguro."""
    if not EJECUTAR_DEMO:
        return "SOLO ALERTA"
    if SOLO_SI_ES_DEMO and not ssid_es_demo():
        return "BLOQUEADO (SSID no es Demo)"
    if perdidas_seguidas >= MAX_PERDIDAS_SEGUIDAS:
        return f"PAUSADO ({perdidas_seguidas} LOS seguidas)"
    try:
        duracion_seg = int(minutos * 60)
        if direc == "COMPRA":
            await asyncio.wait_for(api.buy(MONTO_DEMO, activo, duracion_seg), 10)
        else:
            await asyncio.wait_for(api.sell(MONTO_DEMO, activo, duracion_seg), 10)
        return f"DEMO ${MONTO_DEMO:.2f} EJECUTADA"
    except Exception as e:
        return f"ERROR DEMO: {str(e)[:50]}"

# ---------------- ESTADO, BLOQUEOS CRUZADOS Y DEDUPLICACION ----------------
estado = {a: {"ultimo": 0.0, "activo": False} for a in TODOS_ACTIVOS}
divisas_bloqueadas = {}

def monedas_de(activo):
    base = activo.replace("_otc", "")
    return (base[:3], base[3:])

def activo_desbloqueado(activo):
    ahora = time.time()
    m1, m2 = monedas_de(activo)
    return divisas_bloqueadas.get(m1, 0.0) <= ahora and divisas_bloqueadas.get(m2, 0.0) <= ahora

def bloquear_divisas_activo(activo):
    hasta = time.time() + BLOQUEO_DIVISA_SEG
    m1, m2 = monedas_de(activo)
    divisas_bloqueadas[m1] = max(divisas_bloqueadas.get(m1, 0.0), hasta)
    divisas_bloqueadas[m2] = max(divisas_bloqueadas.get(m2, 0.0), hasta)

def lote_vacio():
    return {"g": 0, "p": 0, "ctl_g": 0, "ctl_p": 0, "ids": [], "filas": []}

lotes = {t: lote_vacio() for t in TIEMPOS}

def guardar_estado():
    try:
        payload = {"version": VERSION_ESTRATEGIA}
        for k, v in lotes.items():
            payload[str(k)] = v
        with open(ESTADO_ARCH, "w", encoding="utf-8") as f:
            json.dump(payload, f)
    except Exception as e:
        print("No se pudo guardar el estado:", e)

def cargar_estado():
    try:
        with open(ESTADO_ARCH, encoding="utf-8") as f:
            data = json.load(f)
        if data.get("version") != VERSION_ESTRATEGIA:
            print(f"Nueva estrategia ({VERSION_ESTRATEGIA}): reseteando tablas a 0.")
            guardar_estado()
            return
        for k, v in data.items():
            if k == "version":
                continue
            t = int(k)
            if t in lotes:
                lotes[t] = {
                    "g": v.get("g", 0),
                    "p": v.get("p", 0),
                    "ctl_g": v.get("ctl_g", 0),
                    "ctl_p": v.get("ctl_p", 0),
                    "ids": v.get("ids", []),
                    "filas": v.get("filas", []),
                }
        print("Estado restaurado:", {k: (v["g"], v["p"]) for k, v in lotes.items()})
    except FileNotFoundError:
        guardar_estado()
    except Exception as e:
        print("No se pudo leer el estado:", e)

# ------------------------------ AUDITORIA --------------------------------
def hora(ts):
    return datetime.fromtimestamp(ts, TZ).strftime("%d/%m %H:%M:%S")

def pip_de(activo):
    return 0.01 if "JPY" in activo else 0.0001

def calcular_z(g, total, p0=0.50):
    if total == 0:
        return 0.0
    p_hat = g / total
    se = math.sqrt(p0 * (1 - p0) / total)
    return (p_hat - p0) / se if se > 0 else 0.0

async def reportar_lote(minutos):
    lt = lotes[minutos]
    total = lt["g"] + lt["p"]
    pct = 100 * lt["g"] / total if total else 0
    ctl_tot = lt["ctl_g"] + lt["ctl_p"]
    ctl_pct = 100 * lt["ctl_g"] / ctl_tot if ctl_tot else 0
    z_azar = calcular_z(lt["g"], total, 0.50)

    por_pts = {}
    por_franja = {}
    for fila in lt["filas"]:
        partes = fila.split()
        if len(partes) >= 10:
            fr = franja_horaria(f"{partes[0]} {partes[1]}")
            pts_tok = partes[7]
            res_tok = partes[8]
            por_pts.setdefault(pts_tok, [0, 0])
            por_franja.setdefault(fr, [0, 0])
            if res_tok == "WIN":
                por_pts[pts_tok][0] += 1
                por_franja[fr][0] += 1
            else:
                por_pts[pts_tok][1] += 1
                por_franja[fr][1] += 1

    resumen_pts = " | ".join(
        f"{k}: {v[0]}/{v[0]+v[1]} ({100*v[0]/(v[0]+v[1]):.0f}%)"
        for k, v in sorted(por_pts.items())
    )
    resumen_fr = " | ".join(
        f"{k}: {v[0]}/{v[0]+v[1]} ({100*v[0]/(v[0]+v[1]):.0f}%)"
        for k, v in sorted(por_franja.items())
    )

    await enviar(
        f"📊 <b>TABLA POCKET {minutos} MIN</b> ({VERSION_ESTRATEGIA})\n"
        f"Señal: <b>{lt['g']}G / {lt['p']}P ({pct:.1f}%)</b> vs Control azar: {ctl_pct:.1f}%\n"
        f"Equilibrio: {PUNTO_EQUILIBRIO}% | Valor Z vs azar: <b>{z_azar:+.2f}</b>\n"
        f"Por PTS: {resumen_pts}\n"
        f"Por Horario: {resumen_fr}"
    )
    encabezado = "INICIO       FIN         ACTIVO     DIR ESTR  PTS RES CTL RSI  ADX\n"
    filas = [html.escape(f) for f in lt["filas"]]
    tercio = max(1, (len(filas) + 2) // 3)
    for trozo in (filas[:tercio], filas[tercio:2*tercio], filas[2*tercio:]):
        if trozo:
            await enviar("<pre>" + encabezado + "\n".join(trozo) + "</pre>")
    lotes[minutos] = lote_vacio()
    guardar_estado()

async def auditar(api, activo, modo, direc, pts_txt, tiempos_op, precio, ts_ent, rsi_v, adx_v):
    global perdidas_seguidas
    pip = pip_de(activo)
    id_op = f"{activo}_{ts_ent}"
    dir_ctl = "COMPRA" if os.urandom(1)[0] % 2 == 0 else "VENTA"
    try:
        for minutos in tiempos_op:
            espera = ts_ent + minutos * 60 - time.time()
            if espera > 0:
                await asyncio.sleep(espera)
            pf = await precio_actual(api, activo)
            mov = (pf - precio) / pip * (1 if direc == "COMPRA" else -1)
            mov_ctl = (pf - precio) / pip * (1 if dir_ctl == "COMPRA" else -1)

            if abs(mov) < 1e-9:
                res, icono = "EMP", "➖"
            elif mov > 0:
                res, icono = "WIN", "✅"
            else:
                res, icono = "LOS", "❌"

            res_ctl = "WIN" if mov_ctl > 0 else ("LOS" if mov_ctl < 0 else "EMP")

            if res == "LOS":
                perdidas_seguidas += 1
                bloquear_divisas_activo(activo)
            elif res == "WIN":
                perdidas_seguidas = 0
                estado[activo]["ultimo"] = time.time()

            lt = lotes[minutos]
            if res != "EMP" and id_op not in lt["ids"]:
                lt["ids"].append(id_op)
                lt["g" if res == "WIN" else "p"] += 1
                if res_ctl != "EMP":
                    lt["ctl_g" if res_ctl == "WIN" else "ctl_p"] += 1
                lt["filas"].append(
                    f"{hora(ts_ent)} {hora(time.time())} {activo:<10} "
                    f"{direc[:3]} {modo:<5} {pts_txt:<3} {res} {res_ctl} {rsi_v:4.1f} {adx_v:4.1f}"
                )
                guardar_estado()

            tot = lt["g"] + lt["p"]
            pct = 100 * lt["g"] / tot if tot else 0
            ctl_tot = lt["ctl_g"] + lt["ctl_p"]
            ctl_pct = 100 * lt["ctl_g"] / ctl_tot if ctl_tot else 0
            extra = " (Divisas congeladas 15m)" if res == "LOS" else ""
            await enviar(
                f"{icono} {html.escape(activo)} {direc} [{modo} {pts_txt}] a {minutos} min: {mov:+.1f} pips{extra}\n"
                f"Acumulado {minutos} min: {lt['g']}/{tot} ({pct:.1f}%) | Azar: {ctl_pct:.1f}%"
            )
            if tot >= LOTE:
                await reportar_lote(minutos)
    except Exception as e:
        print(f"Error auditando {activo}: {e}")
    finally:
        estado[activo]["activo"] = False

# --------------------------------- BUCLE ---------------------------------
def disponible(activo, dt_perth):
    if activo in activos_invalidos:
        return False
    if not horario_activo_ok(activo, dt_perth):
        return False
    if not activo_desbloqueado(activo):
        return False
    e = estado[activo]
    return (not e["activo"]) and (time.time() - e["ultimo"] >= COOLDOWN_WIN_SEG)

def hay_activos():
    return any(e["activo"] for e in estado.values())

async def analizar_todos(cerradas, dt_perth):
    activos = [a for a in TODOS_ACTIVOS if disponible(a, dt_perth)]
    if not activos:
        return []
    senales = []
    for activo in activos:
        pay = payouts_cache.get(activo, 0)
        if pay < PAYOUT_MIN:
            continue
        df1 = obtener_df_m1(activo, cerradas)
        df5 = obtener_df_m5_cerradas(activo)
        if df1.empty or (time.time() - df1["time"].iloc[-1] > 150):
            continue
        c = calcular(activo, df1, df5)
        if c is None:
            continue
        for modo, direc, pts, max_pts, tiempos_op in evaluar(c, dt_perth.hour):
            ratio = pts / max_pts
            senales.append((activo, modo, direc, pts, max_pts, ratio, tiempos_op, pay, c))

    senales.sort(key=lambda x: (x[5], x[7]), reverse=True)
    return senales[:MAX_ALERTAS_MIN]

async def main():
    if "PEGA_AQUI" in SSID:
        print("Falta el SSID (variable PO_SSID o editar el script).")
        return
    cargar_estado()
    api = PocketOptionAsync(SSID)
    await asyncio.sleep(5)
    try:
        bal = await asyncio.wait_for(api.balance(), 30)
        if not EN_GITHUB:
            print("Balance:", bal)
    except Exception as e:
        await enviar(
            "⚠️ No pude conectar con Pocket Option. Posible SSID caducado.\n"
            f"Detalle: {html.escape(str(e)[:150])}"
        )
        return

    await asyncio.gather(*(descargar_historial_inicial(api, a) for a in TODOS_ACTIVOS))
    asyncio.create_task(tarea_actualizar_payouts(api))
    for a in TODOS_ACTIVOS:
        if a not in activos_invalidos:
            asyncio.create_task(escuchar_activo(api, a))

    otc_ok = sum(1 for a in PARES_OTC if a not in activos_invalidos)
    norm_ok = sum(1 for a in PARES_NORMALES if a not in activos_invalidos)
    modo_demo_txt = f"DEMO ON (${MONTO_DEMO})" if (EJECUTAR_DEMO and (not SOLO_SI_ES_DEMO or ssid_es_demo())) else "SOLO ALERTAS"

    await enviar(
        f"🤖 <b>Bot OTC v6 activo ({modo_demo_txt})</b>\n"
        f"• Activos: {otc_ok} OTC (24h) + {norm_ok} Normales ({HORA_NORMALES_INI}:00-{HORA_NORMALES_FIN}:00 Perth)\n"
        f"• Payout mín: {PAYOUT_MIN}% | 2m: FADE blindado | 3m: TEND (ADX&gt;=42)\n"
        f"• 5m: REV5 (M5) | 10m: REV10 (M15) destrabados"
    )

    inicio = time.time()
    hechos = set()
    while True:
        try:
            ahora = time.time()
            if EN_GITHUB and ahora - inicio > MAX_RUN_SEG:
                break
            if EN_GITHUB and ventana_terminada(ahora) and not hay_activos():
                break

            dt_perth = datetime.fromtimestamp(ahora, TZ)
            seg = int(ahora) % 60
            minuto = int(ahora) // 60

            if (2 <= seg <= 5 and ("ent", minuto) not in hechos
                    and en_ventana(ahora - 5)):
                hechos.add(("ent", minuto))
                for activo, modo, direc, pts, max_pts, _, tiempos_op, pay, c in await analizar_todos(cerradas=True, dt_perth=dt_perth):
                    if not disponible(activo, dt_perth):
                        continue
                    ts = int(time.time())
                    estado[activo]["ultimo"] = time.time()
                    estado[activo]["activo"] = True
                    t_str = " y ".join(str(t) for t in tiempos_op)
                    pts_txt = f"{pts}/{max_pts}"
                    estado_demo = await ejecutar_orden_demo(api, activo, direc, tiempos_op[0])

                    etiquetas = {
                        "TEND": "🟢 ENTRAR COMPRA [TEND 3M]" if direc == "COMPRA" else "🔴 ENTRAR VENTA [TEND 3M]",
                        "FADE": "⚡ ENTRAR COMPRA [FADE 2M]" if direc == "COMPRA" else "⚡ ENTRAR VENTA [FADE 2M]",
                        "REV5": "🔄 ENTRAR COMPRA [REBOTE M5]" if direc == "COMPRA" else "🔄 ENTRAR VENTA [REBOTE M5]",
                        "REV10": "🏛️ ENTRAR COMPRA [REBOTE M15]" if direc == "COMPRA" else "🏛️ ENTRAR VENTA [REBOTE M15]",
                    }
                    icono = etiquetas.get(modo, direc)

                    await enviar(
                        f"{icono}\n{activo} ({pts_txt}) | Payout: {pay}% | Tiempo: {t_str} min\n"
                        f"Precio {c['close']:.5f} | RSI {c['rsi']:.1f} | ADX(5m) {c['adx5']:.1f}\n"
                        f"Orden: <b>{estado_demo}</b>"
                    )
                    asyncio.create_task(
                        auditar(api, activo, modo, direc, pts_txt, tiempos_op, c["close"], ts, c["rsi"], c["adx5"])
                    )

            if len(hechos) > 20:
                hechos = {h for h in hechos if h[1] >= minuto - 2}
        except Exception as e:
            print("Error en el ciclo:", e)
            await asyncio.sleep(5)
        await asyncio.sleep(0.25)

    guardar_estado()
    resumen = "\n".join(
        f"{t} min: {lotes[t]['g']}G/{lotes[t]['p']}P "
        f"(lote {lotes[t]['g'] + lotes[t]['p']}/{LOTE})"
        for t in TIEMPOS
    )
    await enviar(f"🔚 Sesión terminada (relevo 6h)\n{resumen}")

if __name__ == "__main__":
    asyncio.run(main())
