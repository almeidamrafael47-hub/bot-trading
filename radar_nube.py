borraresto
"""
Bot Hibrido OTC (24h) + Mercado Normal (16:00-22:00 Perth) -> Telegram + REAL/DEMO [v12_recoleccion + modo real COP]

Cambios v12 respecto a v11:
- Tablas por (modo, duracion): cada modo tiene su propia tabla (antes se mezclaban por duracion)
- Columna REQ en las tablas y en la alerta: puntos minimos exigidos para activar la senal
- Tablas cada 10 operaciones en REV5, REV10, REV15, TREND5 y TREND10 (25 en NORM y TEND2)
- TEND2 COMPRA mas estricta: ADX5>=28 y creciente, ruptura de 5 velas, distancia al techo M5>=0.30 ATR, min 5/8
  (TEND2 VENTA sin cambios)
- REV5: muro mas suave (zona 0.45 ATR y se acepta el extremo del canal 60 velas como muro)
- REV10: zona del muro M15 mas ancha (0.80 ATR)
- REV15: mismos filtros que REV10 (muro M15), expira a 15m (senal gemela de REV10, no independiente)
- Modos nuevos TREND5 (5m) y TREND10 (10m): entrada en retroceso a favor de la tendencia
- Embudo tambien para NORM y para TREND5/TREND10; payout actual de cada par en el embudo horario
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
VERSION_ESTRATEGIA = "v12_recoleccion"    # Resetea tablas a 0 al cambiar version

SSID = (os.environ.get("PO_SSID") or r'PEGA_AQUI_TU_SSID').strip()
_m = re.search(r"\d{8,12}:[A-Za-z0-9_-]{35}", os.environ.get("TELEGRAM_TOKEN", ""))
TOKEN = _m.group(0) if _m else "".join(os.environ.get("TELEGRAM_TOKEN", "").split())
CHAT_ID = "".join(os.environ.get("TELEGRAM_CHAT_ID", "").split())

# Ejecucion automatica de ordenes (REAL en COP o DEMO)
EJECUTAR_ORDENES = True           # False = solo alertas (no abre ninguna orden)
MODO_REAL = True                  # True = cuenta REAL (SSID con "isDemo":0) | False = cuenta DEMO (SSID con "isDemo":1)
MONTO_REAL = 5000                 # COP por operacion en la cuenta real
MONTO_MINIMO_REAL = 4000          # minimo que acepta la plataforma (COP)
MONTO_DEMO = 1.0                  # monto por operacion si MODO_REAL = False

# Modos que NO generan senales ni ordenes (pausados)
MODOS_PAUSADOS = {"REV10"}
# Modos que abren orden REAL (los demas solo envian alerta y se auditan)
MODOS_REAL = {"NORM", "TEND2", "REV5", "REV15", "TREND5", "TREND10"}

# Topes de seguridad para dinero real (se calculan con el resultado auditado de cada orden real)
MAX_PERDIDAS_SEGUIDAS = 3         # tras N perdidas seguidas, deja de abrir ordenes reales hasta el dia siguiente (hora Perth)
PERDIDA_MAX_DIA = 15000           # COP: si la perdida neta del dia llega a este valor, deja de abrir ordenes reales
MAX_SENALES_REAL_SIMULTANEAS = 3  # maximo de senales reales abiertas a la vez (una senal TEND2/NORM abre 2 ordenes)
# Freno de emergencia: poner la variable de entorno PARAR_REAL=1 y reiniciar el bot

# 1. Divisas OTC (24 horas)
PARES_OTC = [
    "CHFJPY_otc", "AUDJPY_otc", "GBPAUD_otc", "USDCHF_otc", "USDCAD_otc",
    "GBPJPY_otc", "EURJPY_otc", "CADJPY_otc", "EURGBP_otc", "GBPUSD_otc",
    "AUDCAD_otc", "EURCHF_otc", "GBPCHF_otc", "EURAUD_otc", "EURCAD_otc",
    "GBPCAD_otc", "NZDJPY_otc", "CADCHF_otc", "NZDCAD_otc", "NZDCHF_otc",
    "USDJPY_otc",
    "EURUSD_otc", "AUDUSD_otc", "NZDUSD_otc",
]

# 2. Perfiles calibrados Mercado Normal (16:00 - 22:00 Perth, Lunes a Viernes)
PERFILES_NORMALES = {
    "EURJPY": {"grupo": "G1_ORIGINAL",  "dir": "AMBOS",       "rsi_c": (50.0, 68.0), "rsi_v": (39.5, 47.5), "adx": (16.0, 52.0)},
    "GBPAUD": {"grupo": "G1_ORIGINAL",  "dir": "SOLO_VENTA",  "rsi_c": (0, 0),       "rsi_v": (39.5, 47.0), "adx": (24.0, 46.0)},
    "GBPJPY": {"grupo": "G1_ORIGINAL",  "dir": "AMBOS",       "rsi_c": (50.0, 62.0), "rsi_v": (39.5, 46.5), "adx": (17.0, 46.0)},
    "EURUSD": {"grupo": "G1_ORIGINAL",  "dir": "SOLO_COMPRA", "rsi_c": (51.0, 59.5), "rsi_v": (0, 0),       "adx": (26.0, 52.0)},
    "USDJPY": {"grupo": "G1_ORIGINAL",  "dir": "AMBOS",       "rsi_c": (51.0, 63.0), "rsi_v": (39.5, 47.0), "adx": (16.0, 48.0)},
    "AUDUSD": {"grupo": "G2_ALLIGATOR", "dir": "AMBOS",       "rsi_c": (52.0, 65.0), "rsi_v": (35.0, 46.0), "adx": (16.0, 46.0)},
    "USDCHF": {"grupo": "G2_ALLIGATOR", "dir": "AMBOS",       "rsi_c": (52.0, 65.0), "rsi_v": (35.0, 46.0), "adx": (16.0, 46.0)},
}
PARES_NORMALES = list(PERFILES_NORMALES.keys())
HORA_NORMALES_INI = 16            # 4:00 PM Perth
HORA_NORMALES_FIN = 22            # 10:00 PM Perth

TODOS_ACTIVOS = PARES_OTC + PARES_NORMALES

TZ = ZoneInfo("Australia/Perth")
HORA_INICIO = 0                   # 24 horas activo para OTC
HORA_FIN = 24
DIAS_ACTIVOS = {0, 1, 2, 3, 4, 5, 6}

PAYOUT_MIN = 85                   # Payout minimo requerido (cambialo a 80 si quieres mas pares)
MAX_ALERTAS_MIN = 8               # Maximo de senales por minuto
COOLDOWN_WIN_SEG = 180            # 3 min de descanso por (activo, modo) tras ganar
BLOQUEO_DIVISA_SEG = 300          # 5 min de bloqueo por (par, modo) tras perder
MIN_SEGUIMIENTO_POST = 15         # Minutos extra de rastreo tras cada cierre (WIN y LOS)

HISTORIAL_M1_SEG = 18000          # 5 horas M1 inicial
HISTORIAL_M5_SEG = 60000          # 200 velas M5 (~16.6h)
HISTORIAL_M15_SEG = 90000         # 100 velas M15 (25h)
HISTORIAL_M30_SEG = 90000         # 50 velas M30 (25h)
MAX_VELAS_M1 = 320
MAX_VELAS_M5 = 220
MAX_VELAS_M15 = 120
MAX_VELAS_M30 = 60

# Tablas: una por (modo, duracion)
COMBOS = [
    ("NORM", 120), ("NORM", 180),
    ("TEND2", 120), ("TEND2", 130),
    ("REV5", 300), ("REV10", 600), ("REV15", 900),
    ("TREND5", 300), ("TREND10", 600),
]
LOTE = 25                         # Lote por defecto (NORM y TEND2)
LOTE_POR_MODO = {"REV5": 10, "REV10": 10, "REV15": 10, "TREND5": 10, "TREND10": 10}
ESTADO_ARCH = "estado_v12.json"
PUNTO_EQUILIBRIO = round(100 / (1 + PAYOUT_MIN / 100), 1)   # 54.1% con payout 85

# Filtros OTC TEND2 (2m y 2m 10s)
RSI_COMPRA_OTC = (48.0, 70.0)
RSI_VENTA_OTC = (30.0, 52.0)
ADX_MIN_TEND2 = 24.0              # VENTA
ADX_MIN_TEND2_C = 28.0            # COMPRA v12 (ademas debe ser creciente)
DIST_TECHO_TEND2_C = 0.30         # COMPRA v12

# Filtros REV5
RSI_REV5_VENTA = 67.0
RSI_REV5_COMPRA = 33.0
ADX_MAX_REV5 = 55.0

# Filtros REV10 (REV15 usa los mismos)
RSI_REV10_VENTA = 62.0
RSI_REV10_COMPRA = 38.0
ADX_MAX_REV10 = 60.0

# Filtros TREND5 / TREND10
ADX_MIN_TREND = 25.0
DIST_MURO_TREND = 0.30
RSI_TREND_COMPRA = (40.0, 55.0)
RSI_TREND_VENTA = (45.0, 60.0)
REQ_TREND = 3                     # puntos minimos de 5

EN_GITHUB = os.environ.get("GITHUB_ACTIONS") == "true"
MAX_RUN_SEG = 21300

def fmt_duracion(seg):
    m, s = divmod(int(seg), 60)
    return f"{m}m {s:02d}s" if s else f"{m}m"

def lote_objetivo(modo):
    return LOTE_POR_MODO.get(modo, LOTE)

# ------------------------------ INDICADORES ------------------------------
def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()

def smma(s, n):
    return s.ewm(alpha=1.0 / n, adjust=False).mean()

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

def calcular_alligator_y_fractales(df):
    median_price = (df["high"] + df["low"]) / 2.0
    jaw = smma(median_price, 13).shift(8)
    teeth = smma(median_price, 8).shift(5)
    lips = smma(median_price, 5).shift(3)

    highs, lows = df["high"], df["low"]
    frac_up = (highs.shift(2) == highs.rolling(5).max())
    frac_down = (lows.shift(2) == lows.rolling(5).min())
    return jaw, teeth, lips, highs.shift(2).where(frac_up).ffill(), lows.shift(2).where(frac_down).ffill()

# ---------------------------- EMBUDO (DIAGNOSTICO) ------------------------
embudo = {}

def marca(clave, etapa):
    embudo[(clave, etapa)] = embudo.get((clave, etapa), 0) + 1

def embudo_paso(clave, condiciones):
    """Cuenta en cadena cuantas veces pasa cada condicion (para ver donde se atasca un modo)."""
    marca(clave, "0_eval")
    for i, (nombre, ok) in enumerate(condiciones, 1):
        if not ok:
            return
        marca(clave, f"{i}_{nombre}")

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

def texto_payouts():
    items = []
    for a in TODOS_ACTIVOS:
        if a in activos_invalidos:
            continue
        p = payouts_cache.get(a)
        if p is None:
            items.append(f"{a.replace('_otc', '')} ?")
        else:
            items.append(f"{a.replace('_otc', '')} {p}%{'' if p >= PAYOUT_MIN else ' X'}")
    return ", ".join(items)

# -------------------- TECHOS Y PISOS REALES (M5, M15 Y M30) --------------
velas_m1 = {a: {} for a in TODOS_ACTIVOS}
velas_m5 = {a: {} for a in TODOS_ACTIVOS}
velas_m15 = {a: {} for a in TODOS_ACTIVOS}
velas_m30 = {a: {} for a in TODOS_ACTIVOS}

sr_m5_cache = {a: {"ultimo": 0, "techos": [], "pisos": [], "atr": 0.0} for a in TODOS_ACTIVOS}
sr_m15_cache = {a: {"ultimo": 0, "techos": [], "pisos": [], "atr": 0.0} for a in TODOS_ACTIVOS}
sr_m30_cache = {a: {"ultimo": 0, "techos": [], "pisos": [], "atr": 0.0} for a in TODOS_ACTIVOS}

def a_df(velas):
    df = pd.DataFrame(velas)
    df["dt"] = pd.to_datetime(df["time"], unit="s", utc=True)
    df = df.drop_duplicates("time").sort_values("time").set_index("dt")
    return df[["time", "open", "high", "low", "close"]].astype(float)

def recalcular_muros(bucket, cache_dict, activo, periodo_seg, max_velas, sep_velas, min_toques=2):
    if periodo_seg >= 900:
        min_toques = 1   # en M15 y M30 un solo pico sin romper ya cuenta como muro
    if len(bucket) < 20:
        return
    ts_actual = int(time.time()) // periodo_seg * periodo_seg
    cerradas = [v for t, v in sorted(bucket.items()) if t < ts_actual][-max_velas:]
    if len(cerradas) < 16:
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

    tol_agrup = max(0.28 * atr_val, 1e-6)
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
            if m["toques"] < min_toques:
                continue
            roto = False
            for j in range(m["ultimo_idx"] + 1, n):
                if es_techo and closes[j] > m["precio"] + 0.18 * atr_val:
                    roto = True
                    break
                if (not es_techo) and closes[j] < m["precio"] - 0.18 * atr_val:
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
        v30 = await asyncio.wait_for(api.get_candles(activo, 1800, HISTORIAL_M30_SEG), 25)
        df30 = a_df(v30)
        if not df30.empty:
            for _, row in df30.tail(MAX_VELAS_M30).iterrows():
                t30 = int(row["time"])
                velas_m30[activo][t30] = {
                    "time": t30, "open": row["open"], "high": row["high"],
                    "low": row["low"], "close": row["close"],
                }
            recalcular_muros(velas_m30[activo], sr_m30_cache, activo, 1800, 48, sep_velas=4, min_toques=2)
    except Exception as e:
        if "Invalid asset" in str(e):
            activos_invalidos.add(activo)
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
            recalcular_muros(velas_m15[activo], sr_m15_cache, activo, 900, MAX_VELAS_M15, sep_velas=5, min_toques=2)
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
            recalcular_muros(velas_m5[activo], sr_m5_cache, activo, 300, MAX_VELAS_M5, sep_velas=8, min_toques=2)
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
                    recalcular_muros(b5, sr_m5_cache, activo, 300, MAX_VELAS_M5, sep_velas=8, min_toques=2)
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
                    recalcular_muros(b15, sr_m15_cache, activo, 900, MAX_VELAS_M15, sep_velas=5, min_toques=2)
                else:
                    v15 = b15[m15]
                    v15["high"] = max(v15["high"], precio)
                    v15["low"] = min(v15["low"], precio)
                    v15["close"] = precio

                m30 = int(ts) // 1800 * 1800
                b30 = velas_m30[activo]
                if m30 not in b30:
                    b30[m30] = {"time": m30, "open": precio, "high": precio, "low": precio, "close": precio}
                    if len(b30) > MAX_VELAS_M30:
                        for viejo in sorted(b30.keys())[:-MAX_VELAS_M30]:
                            del b30[viejo]
                    recalcular_muros(b30, sr_m30_cache, activo, 1800, 48, sep_velas=4, min_toques=2)
                else:
                    v30 = b30[m30]
                    v30["high"] = max(v30["high"], precio)
                    v30["low"] = min(v30["low"], precio)
                    v30["close"] = precio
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

def obtener_df_m15_cerradas(activo):
    bucket = velas_m15[activo]
    if not bucket:
        return pd.DataFrame()
    df = a_df(list(bucket.values()))
    m15_actual = int(time.time()) // 900 * 900
    return df[df["time"] < m15_actual]

async def precio_actual(api, activo):
    bucket = velas_m1[activo]
    if bucket:
        ultimo_m = max(bucket.keys())
        if time.time() - ultimo_m <= 75:
            return float(bucket[ultimo_m]["close"])
    v = await asyncio.wait_for(api.get_candles(activo, 60, 180), 20)
    return float(a_df(v)["close"].iloc[-1])

# -------------------- EVALUACION MERCADO NORMAL (7 PERFILES) -------------
# Cada resultado: (modo, direccion, pts, max_pts, tiempos, inds, rsi, adx, req)
def evaluar_mercado_normal(activo, df1, df5):
    if len(df1) < 60 or len(df5) < 52:
        return []

    marca("NORM", "0_eval")
    cfg = PERFILES_NORMALES[activo]
    ema50_5m = float(ema(df5["close"], 50).iloc[-1])
    adx14_5m = float(adx_serie(df5["high"], df5["low"], df5["close"], n=14).iloc[-1])
    c5 = float(df5["close"].iloc[-1])

    if pd.isna(ema50_5m) or pd.isna(adx14_5m):
        return []
    if not (cfg["adx"][0] <= adx14_5m <= cfg["adx"][1]):
        return []
    marca("NORM", "1_adx")

    cl, hi, lo, op = df1["close"], df1["high"], df1["low"], df1["open"]
    e9 = float(ema(cl, 9).iloc[-1])
    e21 = float(ema(cl, 21).iloc[-1])
    rsi_v = float(rsi(cl, 14).iloc[-1])
    cci_v = float(cci(hi, lo, cl, 20).iloc[-1])
    md = macd_hist(cl)
    ma, mp = float(md.iloc[-1]), float(md.iloc[-2])
    sk_s, sd_s = stoch(hi, lo, cl, 14, 3, 3)
    sk, sd = float(sk_s.iloc[-1]), float(sd_s.iloc[-1])
    o, c, h, l = float(op.iloc[-1]), float(cl.iloc[-1]), float(hi.iloc[-1]), float(lo.iloc[-1])

    if any(pd.isna(x) for x in (e9, e21, rsi_v, cci_v, ma, mp, sk, sd)):
        return []

    resultados = []

    if cfg["grupo"] == "G1_ORIGINAL":
        alc = (c5 > ema50_5m) and cfg["dir"] in ("AMBOS", "SOLO_COMPRA")
        baj = (c5 < ema50_5m) and cfg["dir"] in ("AMBOS", "SOLO_VENTA")
        if alc or baj:
            marca("NORM", "2_tend")

        if alc:
            r0, r1 = cfg["rsi_c"]
            if (r0 <= rsi_v <= r1) and (50 <= cci_v <= 200):
                marca("NORM", "3_rsi_cci")
                crit = [
                    ("EMA9>21", c > e9 and e9 >= e21 * 0.9997),
                    ("RSI_CFG", r0 <= rsi_v <= r1),
                    ("MACD+", ma > mp),
                    ("STOCH+", sk > sd and 30 <= sk <= 78),
                    ("CCI+", 50 <= cci_v <= 200),
                    ("VELA_VERDE", c > o),
                ]
                act = [nom for nom, ok in crit if ok]
                if len(act) >= 4:
                    marca("NORM", "4_puntos")
                    inds = "N_G1+" + ",".join(act)
                    resultados.append(("NORM", "COMPRA", len(act), 6, (120, 180), inds, rsi_v, adx14_5m, 4))

        elif baj:
            r0, r1 = cfg["rsi_v"]
            if (r0 <= rsi_v <= r1) and (-200 <= cci_v <= -50):
                marca("NORM", "3_rsi_cci")
                crit = [
                    ("EMA9<21", c < e9 and e9 <= e21 * 1.0003),
                    ("RSI_CFG", r0 <= rsi_v <= r1),
                    ("MACD-", ma < mp),
                    ("STOCH-", sk < sd and 22 <= sk <= 70),
                    ("CCI-", -200 <= cci_v <= -50),
                    ("VELA_ROJA", c < o),
                ]
                act = [nom for nom, ok in crit if ok]
                if len(act) >= 5:
                    marca("NORM", "4_puntos")
                    inds = "N_G1+" + ",".join(act)
                    resultados.append(("NORM", "VENTA", len(act), 6, (120, 180), inds, rsi_v, adx14_5m, 5))

    elif cfg["grupo"] == "G2_ALLIGATOR":
        jaw, teeth, lips, f_up, f_down = calcular_alligator_y_fractales(df1)
        j_v, t_v, l_v = float(jaw.iloc[-1]), float(teeth.iloc[-1]), float(lips.iloc[-1])
        fu_v = float(f_up.iloc[-1]) if pd.notna(f_up.iloc[-1]) else h
        fd_v = float(f_down.iloc[-1]) if pd.notna(f_down.iloc[-1]) else l
        if any(pd.isna(x) for x in (j_v, t_v, l_v)):
            return []

        allig_alc = (l_v > t_v > j_v) and (c > l_v)
        allig_baj = (l_v < t_v < j_v) and (c < l_v)

        if allig_alc and (c5 > ema50_5m):
            marca("NORM", "2_tend")
            r0, r1 = cfg["rsi_c"]
            if (r0 <= rsi_v <= r1) and (50 <= cci_v <= 200):
                marca("NORM", "3_rsi_cci")
                crit = [
                    ("ALLIGATOR+", allig_alc),
                    ("FRACTAL_UP", c > fu_v),
                    ("RSI_CFG", r0 <= rsi_v <= r1),
                    ("STOCH+", sk > sd and 30 <= sk <= 78),
                    ("CCI+", 50 <= cci_v <= 200),
                    ("VELA_VERDE", c > o),
                ]
                act = [nom for nom, ok in crit if ok]
                if len(act) >= 5:
                    marca("NORM", "4_puntos")
                    inds = "N_G2+" + ",".join(act)
                    resultados.append(("NORM", "COMPRA", len(act), 6, (120, 180), inds, rsi_v, adx14_5m, 5))

        elif allig_baj and (c5 < ema50_5m):
            marca("NORM", "2_tend")
            r0, r1 = cfg["rsi_v"]
            if (r0 <= rsi_v <= r1) and (-200 <= cci_v <= -50):
                marca("NORM", "3_rsi_cci")
                crit = [
                    ("ALLIGATOR-", allig_baj),
                    ("FRACTAL_DN", c < fd_v),
                    ("RSI_CFG", r0 <= rsi_v <= r1),
                    ("STOCH-", sk < sd and 22 <= sk <= 70),
                    ("CCI-", -200 <= cci_v <= -50),
                    ("VELA_ROJA", c < o),
                ]
                act = [nom for nom, ok in crit if ok]
                if len(act) >= 5:
                    marca("NORM", "4_puntos")
                    inds = "N_G2+" + ",".join(act)
                    resultados.append(("NORM", "VENTA", len(act), 6, (120, 180), inds, rsi_v, adx14_5m, 5))

    return resultados

# -------------------- EVALUACION MERCADO OTC (ONDAS + EXTREMOS) ----------
def calcular_otc(activo, df1, df5, df15):
    if len(df1) < 35 or len(df5) < 22:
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

    # Canal de 60 velas M1 (0.0 = piso absoluto, 1.0 = techo absoluto)
    vent60 = min(60, len(df1))
    max60 = float(h.iloc[-vent60:].max())
    min60 = float(l.iloc[-vent60:].min())
    amplitud60 = max(max60 - min60, 1e-9)
    pos_canal60 = (c1 - min60) / amplitud60

    # Rupturas de estructura: 6 velas (solo etiqueta V10+), 5 velas (TEND2 compra), 4 velas (TEND2 venta)
    max6_prev = float(h.iloc[-7:-1].max())
    min6_prev = float(l.iloc[-7:-1].min())
    rompe_arriba6 = c1 > max6_prev
    rompe_abajo6 = c1 < min6_prev
    max5_prev = float(h.iloc[-6:-1].max())
    rompe_arriba5 = c1 > max5_prev
    max4_prev = float(h.iloc[-5:-1].max())
    min4_prev = float(l.iloc[-5:-1].min())
    rompe_arriba = c1 > max4_prev
    rompe_abajo = c1 < min4_prev

    # Onda macro de 5 minutos (Close 5m vs EMA 20 de 5m)
    close_5m = float(df5["close"].iloc[-1])
    ema20_5m = float(ema(df5["close"], 20).iloc[-1])
    onda_alcista_5m = close_5m > ema20_5m
    onda_bajista_5m = close_5m < ema20_5m

    # Tendencia M5 y M15 (EMA20 vs EMA50) para TREND5 / TREND10
    tend5_alc = tend5_baj = tend15_alc = tend15_baj = False
    if len(df5) >= 52:
        e20_5 = float(ema(df5["close"], 20).iloc[-1])
        e50_5 = float(ema(df5["close"], 50).iloc[-1])
        tend5_alc = bool(e20_5 > e50_5)
        tend5_baj = bool(e20_5 < e50_5)
    if len(df15) >= 52:
        e20_15 = float(ema(df15["close"], 20).iloc[-1])
        e50_15 = float(ema(df15["close"], 50).iloc[-1])
        tend15_alc = bool(e20_15 > e50_15)
        tend15_baj = bool(e20_15 < e50_15)

    # Distancias a muros M5 (zona 0.30 como en v11) y flags de muro M5 mas suaves (zona 0.45) para REV5
    _, _, dist_piso5, dist_techo5 = consultar_muro(sr_m5_cache, activo, c1, mult_zona=0.30)
    en_piso5, en_techo5, _, _ = consultar_muro(sr_m5_cache, activo, c1, mult_zona=0.45)
    en_piso15, en_techo15, dist_piso15, dist_techo15 = consultar_muro(sr_m15_cache, activo, c1, mult_zona=0.80)

    rsi_s = rsi(c)
    sin_vela_gigante = cuerpo1 <= cuerpo_prom * 1.9

    out = {
        "close": c1, "open": o1,
        "cuerpo1": cuerpo1, "cuerpo2": cuerpo2,
        "mecha_sup": mecha_sup, "mecha_inf": mecha_inf,
        "rango1": rango1,
        "consec_verdes": consec_verdes,
        "consec_rojas": consec_rojas,
        "prev_verdes": prev_verdes,
        "prev_rojas": prev_rojas,
        "pos_canal60": pos_canal60,
        "rompe_arriba": bool(rompe_arriba),
        "rompe_abajo": bool(rompe_abajo),
        "rompe_arriba5": bool(rompe_arriba5),
        "rompe_arriba6": bool(rompe_arriba6),
        "rompe_abajo6": bool(rompe_abajo6),
        "onda_alcista_5m": bool(onda_alcista_5m),
        "onda_bajista_5m": bool(onda_bajista_5m),
        "tend5_alc": tend5_alc, "tend5_baj": tend5_baj,
        "tend15_alc": tend15_alc, "tend15_baj": tend15_baj,
        "en_piso5": en_piso5, "en_techo5": en_techo5,
        "dist_piso5": dist_piso5, "dist_techo5": dist_techo5,
        "en_piso15": en_piso15, "en_techo15": en_techo15,
        "dist_piso15": dist_piso15, "dist_techo15": dist_techo15,
        "sin_vela_gigante": bool(sin_vela_gigante),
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

def evaluar_otc(c, hora_perth):
    resultados = []

    # --- 1. CARRIL TENDENCIA (TEND2: 2m y 2m 10s) ---
    # COMPRA v12 mas estricta: ADX>=28 creciente, ruptura 5 velas, techo M5 >= 0.30 ATR, min 5/8
    # VENTA sin cambios respecto a v11
    adx_c_ok = c["adx5"] >= ADX_MIN_TEND2_C and c["adx5"] >= c["adx5_prev"]
    adx_v_ok = c["adx5"] >= ADX_MIN_TEND2
    rsi_comp_ok = RSI_COMPRA_OTC[0] <= c["rsi"] <= RSI_COMPRA_OTC[1]
    rsi_vent_ok = RSI_VENTA_OTC[0] <= c["rsi"] <= RSI_VENTA_OTC[1]

    vela_comp_ok = (
        2 <= c["consec_verdes"] <= 4
        and c["dist_techo5"] >= DIST_TECHO_TEND2_C
        and c["mecha_sup"] <= c["rango1"] * 0.45
        and c["sin_vela_gigante"]
        and c["close"] < c["bb_up"]
    )
    vela_vent_ok = (
        2 <= c["consec_rojas"] <= 4
        and c["dist_piso5"] >= 0.20
        and c["mecha_inf"] <= c["rango1"] * 0.45
        and c["sin_vela_gigante"]
        and c["close"] > c["bb_low"]
    )

    # Reglas estrictas de v10: si la senal tambien las cumple se etiqueta V10+, si no REL+
    estricto_c = (
        c["consec_verdes"] == 2 and c["dist_techo5"] >= 0.30
        and c["mecha_sup"] <= c["rango1"] * 0.35
        and c["adx5"] >= 28.0 and c["adx5"] >= c["adx5_prev"]
        and 50.0 <= c["rsi"] <= 67.0 and c["rompe_arriba6"]
    )
    estricto_v = (
        c["consec_rojas"] == 2 and c["dist_piso5"] >= 0.30
        and c["mecha_inf"] <= c["rango1"] * 0.35
        and c["adx5"] >= 28.0 and c["adx5"] >= c["adx5_prev"]
        and 33.0 <= c["rsi"] <= 50.0 and c["rompe_abajo6"]
    )
    etq_c = "V10+" if estricto_c else "REL+"
    etq_v = "V10+" if estricto_v else "REL+"

    embudo_paso("TEND2-C", [("adx", adx_c_ok), ("rsi", rsi_comp_ok), ("vela", vela_comp_ok),
                            ("onda", c["onda_alcista_5m"]), ("rompe", c["rompe_arriba5"])])
    embudo_paso("TEND2-V", [("adx", adx_v_ok), ("rsi", rsi_vent_ok), ("vela", vela_vent_ok),
                            ("onda", c["onda_bajista_5m"]), ("rompe", c["rompe_abajo"])])

    if adx_c_ok and rsi_comp_ok and vela_comp_ok and c["onda_alcista_5m"] and c["rompe_arriba5"]:
        crit_c = [
            ("EMA9>21", c["close"] > c["ema9"] > c["ema21"]),
            ("RSI_OK", rsi_comp_ok),
            ("MACD+", c["macd_hist"] > c["macd_hist_prev"]),
            ("STOCH+", c["k"] > c["d"] and 35 <= c["k"] <= 75),
            ("CCI+", 60 <= c["cci"] <= 130),
            ("VELA2", vela_comp_ok),
            ("ADX5+", adx_c_ok),
            ("EMA10_5m", c["close"] > c["ema10_5m"]),
        ]
        act = [nom for nom, ok in crit_c if ok]
        if len(act) >= 5:
            resultados.append(("TEND2", "COMPRA", len(act), 8, (120, 130), etq_c + "ONDA_UP+" + ",".join(act), c["rsi"], c["adx5"], 5))

    if adx_v_ok and rsi_vent_ok and vela_vent_ok and c["onda_bajista_5m"] and c["rompe_abajo"]:
        crit_v = [
            ("EMA9<21", c["close"] < c["ema9"] < c["ema21"]),
            ("RSI_OK", rsi_vent_ok),
            ("MACD-", c["macd_hist"] < c["macd_hist_prev"]),
            ("STOCH-", c["k"] < c["d"] and 25 <= c["k"] <= 65),
            ("CCI-", -130 <= c["cci"] <= -60),
            ("VELA2", vela_vent_ok),
            ("ADX5-", adx_v_ok),
            ("EMA10_5m", c["close"] < c["ema10_5m"]),
        ]
        act = [nom for nom, ok in crit_v if ok]
        if len(act) >= 5:
            resultados.append(("TEND2", "VENTA", len(act), 8, (120, 130), etq_v + "ONDA_DN+" + ",".join(act), c["rsi"], c["adx5"], 5))

    # --- 2. CARRIL EXTREMOS M5 (REV5: 5m) - muro mas suave en v12 ---
    en_zona_techo = c["pos_canal60"] >= 0.75
    en_zona_piso = c["pos_canal60"] <= 0.25
    en_zona_techo_m = c["pos_canal60"] >= 0.70   # zona 30% para REV10
    en_zona_piso_m = c["pos_canal60"] <= 0.30
    pts_min_rev5 = 3 if (18 <= hora_perth < 24) else 2

    # v12: se acepta el extremo del canal de 60 velas como "muro" aunque no haya muro M5 formal
    muro_techo5 = c["en_techo5"] or c["pos_canal60"] >= 0.80
    muro_piso5 = c["en_piso5"] or c["pos_canal60"] <= 0.20

    embudo_paso("REV5-V", [("adx", c["adx5"] <= ADX_MAX_REV5),
                           ("vela", c["close"] < c["open"] and c["prev_verdes"] >= 2),
                           ("muro", muro_techo5), ("zona", en_zona_techo),
                           ("rsi", c["rsi"] >= RSI_REV5_VENTA or c["rsi_prev"] >= RSI_REV5_VENTA)])
    embudo_paso("REV5-C", [("adx", c["adx5"] <= ADX_MAX_REV5),
                           ("vela", c["close"] > c["open"] and c["prev_rojas"] >= 2),
                           ("muro", muro_piso5), ("zona", en_zona_piso),
                           ("rsi", c["rsi"] <= RSI_REV5_COMPRA or c["rsi_prev"] <= RSI_REV5_COMPRA)])

    if c["adx5"] <= ADX_MAX_REV5:
        if (c["close"] < c["open"] and c["prev_verdes"] >= 2 and muro_techo5 and en_zona_techo
                and (c["rsi"] >= RSI_REV5_VENTA or c["rsi_prev"] >= RSI_REV5_VENTA)):
            crit = [
                ("CUERPO", c["cuerpo1"] >= c["cuerpo2"] * 0.60),
                ("MECHA_SUP", c["mecha_sup"] >= c["rango1"] * 0.18),
                ("RSI_GIRO", c["rsi"] < c["rsi_prev"]),
            ]
            act = [nom for nom, ok in crit if ok]
            if len(act) >= pts_min_rev5:
                resultados.append(("REV5", "VENTA", len(act), 3, (300,), "TECHO_M5+" + ",".join(act), c["rsi"], c["adx5"], pts_min_rev5))

        if (c["close"] > c["open"] and c["prev_rojas"] >= 2 and muro_piso5 and en_zona_piso
                and (c["rsi"] <= RSI_REV5_COMPRA or c["rsi_prev"] <= RSI_REV5_COMPRA)):
            crit = [
                ("CUERPO", c["cuerpo1"] >= c["cuerpo2"] * 0.60),
                ("MECHA_INF", c["mecha_inf"] >= c["rango1"] * 0.18),
                ("RSI_GIRO", c["rsi"] > c["rsi_prev"]),
            ]
            act = [nom for nom, ok in crit if ok]
            if len(act) >= pts_min_rev5:
                resultados.append(("REV5", "COMPRA", len(act), 3, (300,), "PISO_M5+" + ",".join(act), c["rsi"], c["adx5"], pts_min_rev5))

    # --- 3. CARRIL EXTREMOS M15 (REV10: 10m) y su gemela REV15 (15m, mismos filtros) ---
    embudo_paso("REV10-V", [("adx", c["adx5"] <= ADX_MAX_REV10),
                            ("vela", c["close"] < c["open"] and c["prev_verdes"] >= 1),
                            ("muro", c["en_techo15"]), ("zona", en_zona_techo_m),
                            ("rsi", c["rsi"] >= RSI_REV10_VENTA or c["rsi_prev"] >= RSI_REV10_VENTA)])
    embudo_paso("REV10-C", [("adx", c["adx5"] <= ADX_MAX_REV10),
                            ("vela", c["close"] > c["open"] and c["prev_rojas"] >= 1),
                            ("muro", c["en_piso15"]), ("zona", en_zona_piso_m),
                            ("rsi", c["rsi"] <= RSI_REV10_COMPRA or c["rsi_prev"] <= RSI_REV10_COMPRA)])

    rev10 = []
    if c["adx5"] <= ADX_MAX_REV10:
        if (c["close"] < c["open"] and c["prev_verdes"] >= 1 and c["en_techo15"] and en_zona_techo_m
                and (c["rsi"] >= RSI_REV10_VENTA or c["rsi_prev"] >= RSI_REV10_VENTA)):
            crit10 = [
                ("CUERPO", c["cuerpo1"] >= c["cuerpo2"] * 0.45),
                ("MECHA_SUP", c["mecha_sup"] >= c["rango1"] * 0.12),
                ("STOCH_GIRO", c["k"] >= 62 and c["k"] < c["k_prev"]),
            ]
            act10 = [nom for nom, ok in crit10 if ok]
            if len(act10) >= 1:
                rev10.append(("VENTA", len(act10), "TECHO_M15+" + ",".join(act10)))

        if (c["close"] > c["open"] and c["prev_rojas"] >= 1 and c["en_piso15"] and en_zona_piso_m
                and (c["rsi"] <= RSI_REV10_COMPRA or c["rsi_prev"] <= RSI_REV10_COMPRA)):
            crit10 = [
                ("CUERPO", c["cuerpo1"] >= c["cuerpo2"] * 0.45),
                ("MECHA_INF", c["mecha_inf"] >= c["rango1"] * 0.12),
                ("STOCH_GIRO", c["k"] <= 38 and c["k"] > c["k_prev"]),
            ]
            act10 = [nom for nom, ok in crit10 if ok]
            if len(act10) >= 1:
                rev10.append(("COMPRA", len(act10), "PISO_M15+" + ",".join(act10)))

    for direc, pts, inds in rev10:
        resultados.append(("REV10", direc, pts, 3, (600,), inds, c["rsi"], c["adx5"], 1))
        resultados.append(("REV15", direc, pts, 3, (900,), inds, c["rsi"], c["adx5"], 1))

    # --- 4. CARRIL TENDENCIA LARGA: TREND5 (5m) y TREND10 (10m), entrada en retroceso ---
    adx_tr_ok = c["adx5"] >= ADX_MIN_TREND
    rsi_tr_c = RSI_TREND_COMPRA[0] <= c["rsi"] <= RSI_TREND_COMPRA[1]
    rsi_tr_v = RSI_TREND_VENTA[0] <= c["rsi"] <= RSI_TREND_VENTA[1]
    vela_cont_c = c["close"] > c["open"] and c["prev_rojas"] >= 1
    vela_cont_v = c["close"] < c["open"] and c["prev_verdes"] >= 1

    def puntos_trend_c():
        return [nom for nom, ok in [
            ("MACD+", c["macd_hist"] > c["macd_hist_prev"]),
            ("STOCH+", c["k"] > c["d"]),
            ("EMA21", c["close"] > c["ema21"]),
            ("EMA10_5m", c["close"] > c["ema10_5m"]),
            ("ADX_UP", c["adx5"] >= c["adx5_prev"]),
        ] if ok]

    def puntos_trend_v():
        return [nom for nom, ok in [
            ("MACD-", c["macd_hist"] < c["macd_hist_prev"]),
            ("STOCH-", c["k"] < c["d"]),
            ("EMA21", c["close"] < c["ema21"]),
            ("EMA10_5m", c["close"] < c["ema10_5m"]),
            ("ADX_UP", c["adx5"] >= c["adx5_prev"]),
        ] if ok]

    # TREND5: tendencia M5, sin muro M5 enfrente
    t5c = c["tend5_alc"] and adx_tr_ok and rsi_tr_c and vela_cont_c and c["dist_techo5"] >= DIST_MURO_TREND
    t5v = c["tend5_baj"] and adx_tr_ok and rsi_tr_v and vela_cont_v and c["dist_piso5"] >= DIST_MURO_TREND
    embudo_paso("TREND5-C", [("tend", c["tend5_alc"]), ("adx", adx_tr_ok), ("rsi", rsi_tr_c),
                             ("vela", vela_cont_c), ("muro", c["dist_techo5"] >= DIST_MURO_TREND)])
    embudo_paso("TREND5-V", [("tend", c["tend5_baj"]), ("adx", adx_tr_ok), ("rsi", rsi_tr_v),
                             ("vela", vela_cont_v), ("muro", c["dist_piso5"] >= DIST_MURO_TREND)])
    if t5c:
        act = puntos_trend_c()
        if len(act) >= REQ_TREND:
            resultados.append(("TREND5", "COMPRA", len(act), 5, (300,), "TREND_M5+" + ",".join(act), c["rsi"], c["adx5"], REQ_TREND))
    if t5v:
        act = puntos_trend_v()
        if len(act) >= REQ_TREND:
            resultados.append(("TREND5", "VENTA", len(act), 5, (300,), "TREND_M5+" + ",".join(act), c["rsi"], c["adx5"], REQ_TREND))

    # TREND10: tendencia M15 y M5 alineadas, sin muro M15 enfrente
    t10_alc = c["tend15_alc"] and c["tend5_alc"]
    t10_baj = c["tend15_baj"] and c["tend5_baj"]
    t10c = t10_alc and adx_tr_ok and rsi_tr_c and vela_cont_c and c["dist_techo15"] >= DIST_MURO_TREND
    t10v = t10_baj and adx_tr_ok and rsi_tr_v and vela_cont_v and c["dist_piso15"] >= DIST_MURO_TREND
    embudo_paso("TREND10-C", [("tend", t10_alc), ("adx", adx_tr_ok), ("rsi", rsi_tr_c),
                              ("vela", vela_cont_c), ("muro", c["dist_techo15"] >= DIST_MURO_TREND)])
    embudo_paso("TREND10-V", [("tend", t10_baj), ("adx", adx_tr_ok), ("rsi", rsi_tr_v),
                              ("vela", vela_cont_v), ("muro", c["dist_piso15"] >= DIST_MURO_TREND)])
    if t10c:
        act = puntos_trend_c()
        if len(act) >= REQ_TREND:
            resultados.append(("TREND10", "COMPRA", len(act), 5, (600,), "TREND_M15+" + ",".join(act), c["rsi"], c["adx5"], REQ_TREND))
    if t10v:
        act = puntos_trend_v()
        if len(act) >= REQ_TREND:
            resultados.append(("TREND10", "VENTA", len(act), 5, (600,), "TREND_M15+" + ",".join(act), c["rsi"], c["adx5"], REQ_TREND))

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

async def enviar_embudo():
    if not embudo:
        return
    lineas = []
    for cl in sorted({k[0] for k in embudo}):
        etapas = sorted(e for (k, e) in embudo if k == cl)
        lineas.append(cl + ": " + " > ".join(f"{e.split('_', 1)[1]} {embudo[(cl, e)]}" for e in etapas))
    await enviar("🔎 <b>EMBUDO (acumulado)</b>\n<pre>" + html.escape("\n".join(lineas)) + "</pre>")
    await enviar("💰 <b>Payouts ahora</b> (X = bajo el mínimo {0}%)\n".format(PAYOUT_MIN) + html.escape(texto_payouts()))

# ---------------- EJECUCION AUTOMATICA (REAL o DEMO) ----------------------
def ssid_es_demo():
    return ('"isDemo":1' in SSID) or ('"isDemo": 1' in SSID)

def ssid_es_real():
    return ('"isDemo":0' in SSID) or ('"isDemo": 0' in SSID)

real_estado = {"fecha": "", "pnl": 0.0, "seguidas": 0, "parado": False, "motivo": ""}
real_abiertas = 0     # senales reales en curso

def real_revisar_dia():
    fecha = datetime.now(TZ).strftime("%Y-%m-%d")
    if real_estado["fecha"] != fecha:
        real_estado.update({"fecha": fecha, "pnl": 0.0, "seguidas": 0, "parado": False, "motivo": ""})

def motivo_sin_orden(modo):
    """None si se puede abrir orden; si no, el texto de por que solo se envia alerta."""
    if not EJECUTAR_ORDENES:
        return "SOLO ALERTA"
    if MODO_REAL:
        if os.environ.get("PARAR_REAL") == "1":
            return "SOLO ALERTA (PARAR_REAL activo)"
        if not ssid_es_real():
            return "BLOQUEADO (el SSID no es de cuenta real)"
        if MONTO_REAL < MONTO_MINIMO_REAL:
            return f"BLOQUEADO (monto menor al minimo {MONTO_MINIMO_REAL})"
        if modo not in MODOS_REAL:
            return "SOLO ALERTA (modo no real)"
        real_revisar_dia()
        if real_estado["parado"]:
            return f"SOLO ALERTA (tope: {real_estado['motivo']})"
        if real_abiertas >= MAX_SENALES_REAL_SIMULTANEAS:
            return "SOLO ALERTA (maximo de senales reales simultaneas)"
    else:
        if not ssid_es_demo():
            return "BLOQUEADO (el SSID no es Demo)"
    return None

async def ejecutar_ordenes(api, activo, modo, direc, tiempos_seg):
    """Abre ordenes (REAL o DEMO). Devuelve (texto, precio_vivo, duraciones_reales_abiertas)."""
    global real_abiertas
    motivo = motivo_sin_orden(modo)
    if motivo is not None:
        precio_vivo = await precio_actual(api, activo)
        return motivo, precio_vivo, set()
    monto = MONTO_REAL if MODO_REAL else MONTO_DEMO
    etiqueta = f"REAL {monto:.0f} COP" if MODO_REAL else f"DEMO ${monto:.2f}"
    resultados_orden = []
    abiertas_ok = set()
    for dur_seg in tiempos_seg:
        etq = fmt_duracion(dur_seg)
        try:
            if direc == "COMPRA":
                await asyncio.wait_for(api.buy(activo, monto, int(dur_seg)), 10)
            else:
                await asyncio.wait_for(api.sell(activo, monto, int(dur_seg)), 10)
            resultados_orden.append(f"{etiqueta} OK ({etq})")
            abiertas_ok.add(dur_seg)
        except Exception as e:
            resultados_orden.append(f"ERR {etq}: {str(e)[:35]}")
    precio_vivo = await precio_actual(api, activo)
    if MODO_REAL and abiertas_ok:
        real_abiertas += 1
        return " | ".join(resultados_orden), precio_vivo, abiertas_ok
    return " | ".join(resultados_orden), precio_vivo, set()

async def registrar_resultado_real(res, pay):
    """Actualiza P&L y rachas del dia con una orden real cerrada y aplica los topes."""
    real_revisar_dia()
    if res == "WIN":
        real_estado["pnl"] += MONTO_REAL * pay / 100.0
        real_estado["seguidas"] = 0
    else:
        real_estado["pnl"] -= MONTO_REAL
        real_estado["seguidas"] += 1
    if not real_estado["parado"]:
        motivo = None
        if real_estado["seguidas"] >= MAX_PERDIDAS_SEGUIDAS:
            motivo = f"{MAX_PERDIDAS_SEGUIDAS} perdidas seguidas"
        elif real_estado["pnl"] <= -PERDIDA_MAX_DIA:
            motivo = f"perdida del dia {real_estado['pnl']:.0f} COP"
        if motivo:
            real_estado["parado"] = True
            real_estado["motivo"] = motivo
            await enviar(
                f"⛔ <b>TOPE REAL ALCANZADO</b>: {html.escape(motivo)}\n"
                f"No se abren mas ordenes reales hasta el proximo dia (hora Perth). "
                f"Las senales siguen como alerta y auditoria."
            )
    guardar_estado()

# ---------------- ESTADO, BLOQUEOS Y DEDUPLICACION ----------------
estado = {}
divisas_bloqueadas = {}   # clave = (activo, modo)

def bloquear_divisas_activo(activo, modo):
    divisas_bloqueadas[(activo, modo)] = time.time() + BLOQUEO_DIVISA_SEG

def lote_vacio():
    return {"g": 0, "p": 0, "ctl_g": 0, "ctl_p": 0, "win_ajust": 0, "ids": [], "filas": []}

lotes = {combo: lote_vacio() for combo in COMBOS}   # clave = (modo, duracion_seg)

def guardar_estado():
    try:
        payload = {"version": VERSION_ESTRATEGIA}
        for (modo, dur), v in lotes.items():
            payload[f"{modo}|{dur}"] = v
        payload["real"] = real_estado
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
            if k == "real":
                real_estado.update({
                    "fecha": v.get("fecha", ""),
                    "pnl": v.get("pnl", 0.0),
                    "seguidas": v.get("seguidas", 0),
                    "parado": v.get("parado", False),
                    "motivo": v.get("motivo", ""),
                })
                continue
            try:
                modo, dur = k.split("|")
                clave = (modo, int(dur))
            except Exception:
                continue
            if clave in lotes:
                lotes[clave] = {
                    "g": v.get("g", 0),
                    "p": v.get("p", 0),
                    "ctl_g": v.get("ctl_g", 0),
                    "ctl_p": v.get("ctl_p", 0),
                    "win_ajust": v.get("win_ajust", 0),
                    "ids": v.get("ids", []),
                    "filas": v.get("filas", []),
                }
        print("Estado restaurado:", {f"{m} {fmt_duracion(d)}": (v["g"], v["p"]) for (m, d), v in lotes.items()})
    except FileNotFoundError:
        guardar_estado()
    except Exception as e:
        print("No se pudo leer el estado:", e)

# ------------------------------ AUDITORIA Y RASTREO +15M -----------------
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

async def rastrear_post_cierre(api, activo, modo, direc, dur_label, res_inicial, precio_ent, pip):
    """
    Vigila el precio hasta +15 min tras cerrar:
    - Si cerro en LOS: reporta en que minuto posterior habria ganado.
    - Si cerro en WIN: reporta en que minuto posterior habria pasado a perderse.
    """
    try:
        for extra_min in range(1, MIN_SEGUIMIENTO_POST + 1):
            await asyncio.sleep(60)
            pf = await precio_actual(api, activo)
            mov = (pf - precio_ent) / pip * (1 if direc == "COMPRA" else -1)
            if res_inicial == "LOS" and mov > 0:
                await enviar(
                    f"⏱️ <b>Recuperación LOS {html.escape(activo)} [{modo} {dur_label}]</b>: "
                    f"habría ganado al minuto <b>+{extra_min}</b> ({mov:+.1f} pips)"
                )
                return
            if res_inicial == "WIN" and mov <= 0:
                await enviar(
                    f"⏱️ <b>Giro WIN {html.escape(activo)} [{modo} {dur_label}]</b>: "
                    f"habría pasado a perder al minuto <b>+{extra_min}</b> ({mov:+.1f} pips)"
                )
                return
        if res_inicial == "LOS":
            await enviar(
                f"⏱️ <b>Recuperación LOS {html.escape(activo)} [{modo} {dur_label}]</b>: "
                f"no recuperó en +{MIN_SEGUIMIENTO_POST} min"
            )
        else:
            await enviar(
                f"⏱️ <b>Solidez WIN {html.escape(activo)} [{modo} {dur_label}]</b>: "
                f"se mantuvo ganada durante los +{MIN_SEGUIMIENTO_POST} min"
            )
    except Exception as e:
        print(f"Error rastreando post-cierre {activo}: {e}")

async def reportar_lote(modo, dur_seg):
    lt = lotes[(modo, dur_seg)]
    dur_label = f"{modo} {fmt_duracion(dur_seg).upper()}"
    total = lt["g"] + lt["p"]
    pct = 100 * lt["g"] / total if total else 0
    ctl_tot = lt["ctl_g"] + lt["ctl_p"]
    ctl_pct = 100 * lt["ctl_g"] / ctl_tot if ctl_tot else 0
    z_azar = calcular_z(lt["g"], total, 0.50)
    win_holg = lt["g"] - lt["win_ajust"]

    por_pts = {}
    por_franja = {}
    for fila in lt["filas"]:
        partes = fila.split()
        # Columnas: 0-1 inicio | 2-3 fin | 4 activo | 5 dir | 6 modo | 7 pts | 8 req | 9 res | 10 pips | 11 ctl | 12 rsi | 13 adx
        if len(partes) >= 14:
            fr = franja_horaria(f"{partes[0]} {partes[1]}")
            pts_tok = partes[7]
            res_tok = partes[9]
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
        f"📊 <b>TABLA POCKET {dur_label}</b> ({VERSION_ESTRATEGIA})\n"
        f"Señal: <b>{lt['g']}G / {lt['p']}P ({pct:.1f}%)</b> vs Control azar: {ctl_pct:.1f}%\n"
        f"Ganadas &lt;= 2.5 pips: <b>{lt['win_ajust']}</b> | Holgadas (&gt;2.5 pips): <b>{win_holg}</b>\n"
        f"Equilibrio: {PUNTO_EQUILIBRIO}% | Valor Z vs azar: <b>{z_azar:+.2f}</b>\n"
        f"Por PTS: {resumen_pts}\n"
        f"Por Horario: {resumen_fr}"
    )
    encabezado = "INICIO       FIN         ACTIVO     DIR ESTR   PTS  REQ  RES   PIPS CTL RSI  ADX\n"
    filas = [html.escape(f) for f in lt["filas"]]
    mitad = (len(filas) + 1) // 2
    for trozo in (filas[:mitad], filas[mitad:]):
        if trozo:
            await enviar("<pre>" + encabezado + "\n".join(trozo) + "</pre>")
    lotes[(modo, dur_seg)] = lote_vacio()
    guardar_estado()

async def auditar(api, activo, modo, direc, pts_txt, req_txt, inds_txt, tiempos_seg, precio, ts_ent, rsi_v, adx_v, pay=0, durs_real=frozenset()):
    global real_abiertas
    pip = pip_de(activo)
    id_op = f"{activo}_{modo}_{ts_ent}"
    dir_ctl = "COMPRA" if os.urandom(1)[0] % 2 == 0 else "VENTA"
    hora_ent_str = datetime.fromtimestamp(ts_ent, TZ).strftime("%H:%M:%S")
    clave_estado = (activo, modo)
    try:
        for dur_seg in tiempos_seg:
            dur_label = fmt_duracion(dur_seg)
            espera = ts_ent + dur_seg - time.time()
            if espera > 0:
                await asyncio.sleep(espera)
            ts_sal = time.time()
            hora_sal_str = datetime.fromtimestamp(ts_sal, TZ).strftime("%H:%M:%S")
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

            real_este = dur_seg in durs_real
            tag_real = " 💵REAL" if real_este else ""
            if real_este and res in ("WIN", "LOS"):
                await registrar_resultado_real(res, pay)

            if res == "LOS":
                bloquear_divisas_activo(activo, modo)
            elif res == "WIN":
                estado.setdefault(clave_estado, {"ultimo": 0.0, "activo": False})["ultimo"] = time.time()

            if dur_seg == tiempos_seg[-1] and res in ("WIN", "LOS"):
                asyncio.create_task(rastrear_post_cierre(api, activo, modo, direc, dur_label, res, precio, pip))

            lt = lotes.setdefault((modo, dur_seg), lote_vacio())
            if res != "EMP" and id_op not in lt["ids"]:
                lt["ids"].append(id_op)
                if res == "WIN":
                    lt["g"] += 1
                    if mov <= 2.5:
                        lt["win_ajust"] += 1
                else:
                    lt["p"] += 1
                if res_ctl != "EMP":
                    lt["ctl_g" if res_ctl == "WIN" else "ctl_p"] += 1
                lt["filas"].append(
                    f"{hora(ts_ent)} {hora(ts_sal)} {activo:<10} "
                    f"{direc[:3]} {modo:<6} {pts_txt:<4} {req_txt:<4} {res} {mov:+6.1f} {res_ctl} {rsi_v:4.1f} {adx_v:4.1f}"
                )
                guardar_estado()

            tot = lt["g"] + lt["p"]
            pct = 100 * lt["g"] / tot if tot else 0
            ctl_tot = lt["ctl_g"] + lt["ctl_p"]
            ctl_pct = 100 * lt["ctl_g"] / ctl_tot if ctl_tot else 0
            extra = f" (Bloqueado {BLOQUEO_DIVISA_SEG // 60}m este par+modo)" if res == "LOS" else ""
            await enviar(
                f"{icono} {html.escape(activo)} {direc} [{modo} {pts_txt} | REQ {req_txt}] a {dur_label}{tag_real}: {mov:+.1f} pips{extra}\n"
                f"Entrada: {hora_ent_str} | Salida: {hora_sal_str}\n"
                f"Indicadores: {html.escape(inds_txt)}\n"
                f"Acumulado {modo} {dur_label}: {lt['g']}/{tot} ({pct:.1f}%) | Azar: {ctl_pct:.1f}%"
            )
            if tot >= lote_objetivo(modo):
                await reportar_lote(modo, dur_seg)
    except Exception as e:
        print(f"Error auditando {activo} [{modo}]: {e}")
    finally:
        if durs_real:
            real_abiertas = max(0, real_abiertas - 1)
        estado.setdefault(clave_estado, {"ultimo": 0.0, "activo": False})["activo"] = False

# --------------------------------- BUCLE ---------------------------------
def activo_base_ok(activo, dt_perth):
    if activo in activos_invalidos:
        return False
    if not horario_activo_ok(activo, dt_perth):
        return False
    return True

def modo_disponible(activo, modo):
    e = estado.setdefault((activo, modo), {"ultimo": 0.0, "activo": False})
    if divisas_bloqueadas.get((activo, modo), 0.0) > time.time():
        return False
    return (not e["activo"]) and (time.time() - e["ultimo"] >= COOLDOWN_WIN_SEG)

def hay_activos():
    return any(e["activo"] for e in estado.values())

async def analizar_todos(cerradas, dt_perth):
    activos = [a for a in TODOS_ACTIVOS if activo_base_ok(a, dt_perth)]
    if not activos:
        return []
    senales = []
    for activo in activos:
        pay = payouts_cache.get(activo, 0)
        if pay < PAYOUT_MIN:
            marca("PAYOUT<min", f"1_{activo}")
            continue
        df1 = obtener_df_m1(activo, cerradas)
        df5 = obtener_df_m5_cerradas(activo)
        if df1.empty or (time.time() - df1["time"].iloc[-1] > 150):
            marca("SIN_DATOS", f"1_{activo}")
            continue

        if es_normal(activo):
            ops = evaluar_mercado_normal(activo, df1, df5)
        else:
            df15 = obtener_df_m15_cerradas(activo)
            c = calcular_otc(activo, df1, df5, df15)
            ops = evaluar_otc(c, dt_perth.hour) if c is not None else []

        for modo, direc, pts, max_pts, tiempos_seg, inds_txt, rsi_v, adx_v, req in ops:
            if modo in MODOS_PAUSADOS:
                continue
            if not modo_disponible(activo, modo):
                continue
            ratio = pts / max_pts
            senales.append((activo, modo, direc, pts, max_pts, ratio, tiempos_seg, pay, inds_txt, rsi_v, adx_v, req))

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
    if not EJECUTAR_ORDENES:
        modo_demo_txt = "SOLO ALERTAS"
    elif MODO_REAL:
        if ssid_es_real() and MONTO_REAL >= MONTO_MINIMO_REAL:
            modo_demo_txt = f"💵 REAL {MONTO_REAL} COP | topes: {MAX_PERDIDAS_SEGUIDAS} seguidas / {PERDIDA_MAX_DIA} COP al dia"
        else:
            modo_demo_txt = "⛔ REAL BLOQUEADO (revisa SSID y monto) - SOLO ALERTAS"
    else:
        modo_demo_txt = f"DEMO ON (${MONTO_DEMO})" if ssid_es_demo() else "⛔ DEMO BLOQUEADO (el SSID no es demo) - SOLO ALERTAS"

    inval_txt = ", ".join(sorted(activos_invalidos)) or "ninguno"
    await enviar(
        f"🤖 <b>Bot Híbrido v12 activo ({modo_demo_txt})</b>\n"
        f"• OTC (24h): {otc_ok} divisas | TEND2 2m+2m10s | REV5 5m | REV10 10m | REV15 15m | TREND5 5m | TREND10 10m\n"
        f"• Normales ({HORA_NORMALES_INI}:00-{HORA_NORMALES_FIN}:00 Perth): {norm_ok} divisas (3m)\n"
        f"• Tablas: cada {LOTE_POR_MODO['REV5']} ops en REV/TREND, cada {LOTE} en NORM y TEND2\n"
        f"• Modos con orden real: {', '.join(sorted(MODOS_REAL)) if MODO_REAL else 'n/a (demo)'} | Pausados: {', '.join(sorted(MODOS_PAUSADOS)) or 'ninguno'}\n"
        f"• Payout mín: {PAYOUT_MIN}% | Bloqueo por par+modo: {BLOQUEO_DIVISA_SEG}s\n"
        f"• Pares inválidos: {html.escape(inval_txt)}"
    )

    await asyncio.sleep(30)
    await enviar("💰 <b>Payouts al arrancar</b> (X = bajo el mínimo {0}%)\n".format(PAYOUT_MIN) + html.escape(texto_payouts()))

    inicio = time.time()
    ultimo_embudo = time.time()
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
            if ahora - ultimo_embudo >= 3600:
                ultimo_embudo = ahora
                await enviar_embudo()

            if (2 <= seg <= 5 and ("ent", minuto) not in hechos
                    and en_ventana(ahora - 5)):
                hechos.add(("ent", minuto))
                for activo, modo, direc, pts, max_pts, _, tiempos_seg, pay, inds_txt, rsi_v, adx_v, req in await analizar_todos(cerradas=True, dt_perth=dt_perth):
                    if not (activo_base_ok(activo, dt_perth) and modo_disponible(activo, modo)):
                        continue
                    clave_estado = (activo, modo)
                    estado[clave_estado]["ultimo"] = time.time()
                    estado[clave_estado]["activo"] = True
                    t_str = " y ".join(fmt_duracion(s) for s in tiempos_seg)
                    pts_txt = f"{pts}/{max_pts}"
                    req_txt = f"{req}/{max_pts}"
                    estado_demo, precio_vivo, durs_real = await ejecutar_ordenes(api, activo, modo, direc, tiempos_seg)
                    ts = int(time.time())
                    hora_ent_str = datetime.fromtimestamp(ts, TZ).strftime("%H:%M:%S")

                    etiquetas = {
                        "NORM": "🏆 ENTRAR COMPRA [NORMAL]" if direc == "COMPRA" else "🏆 ENTRAR VENTA [NORMAL]",
                        "TEND2": "🟢 ENTRAR COMPRA [ONDA 2M + 2M10S]" if direc == "COMPRA" else "🔴 ENTRAR VENTA [ONDA 2M + 2M10S]",
                        "REV5": "🔄 ENTRAR COMPRA [PISO M5]" if direc == "COMPRA" else "🔄 ENTRAR VENTA [TECHO M5]",
                        "REV10": "🏛️ ENTRAR COMPRA [PISO M15]" if direc == "COMPRA" else "🏛️ ENTRAR VENTA [TECHO M15]",
                        "REV15": "🏰 ENTRAR COMPRA [PISO M15 - 15M]" if direc == "COMPRA" else "🏰 ENTRAR VENTA [TECHO M15 - 15M]",
                        "TREND5": "📈 ENTRAR COMPRA [TREND 5M]" if direc == "COMPRA" else "📉 ENTRAR VENTA [TREND 5M]",
                        "TREND10": "📈 ENTRAR COMPRA [TREND 10M]" if direc == "COMPRA" else "📉 ENTRAR VENTA [TREND 10M]",
                    }
                    icono = etiquetas.get(modo, direc)

                    await enviar(
                        f"{icono}\n{activo} ({pts_txt} | REQ {req_txt}) | Payout: {pay}% | Tiempo: {t_str}\n"
                        f"Hora Entrada: {hora_ent_str} | Precio Vivo {precio_vivo:.5f}\n"
                        f"RSI {rsi_v:.1f} | ADX(5m) {adx_v:.1f}\n"
                        f"Indicadores: {html.escape(inds_txt)}\n"
                        f"Orden: <b>{html.escape(estado_demo)}</b>"
                    )
                    asyncio.create_task(
                        auditar(api, activo, modo, direc, pts_txt, req_txt, inds_txt, tiempos_seg, precio_vivo, ts, rsi_v, adx_v, pay, durs_real)
                    )

            if len(hechos) > 20:
                hechos = {h for h in hechos if h[1] >= minuto - 2}
        except Exception as e:
            print("Error en el ciclo:", e)
            await asyncio.sleep(5)
        await asyncio.sleep(0.25)

    guardar_estado()
    resumen = "\n".join(
        f"{modo} {fmt_duracion(dur)}: {lotes[(modo, dur)]['g']}G/{lotes[(modo, dur)]['p']}P "
        f"(lote {lotes[(modo, dur)]['g'] + lotes[(modo, dur)]['p']}/{lote_objetivo(modo)})"
        for (modo, dur) in COMBOS
    )
    await enviar(f"🔚 Sesión terminada (relevo 6h)\n{resumen}")

if __name__ == "__main__":
    asyncio.run(main())
