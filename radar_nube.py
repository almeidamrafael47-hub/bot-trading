# -*- coding: utf-8 -*-
"""
Radar v15_matriz_real_demo -> 14 SETS COMPLETOS EN MERCADO REAL + CUENTA DEMO ($1.00 SIN TOPES)
  - 14 sets reactivados: TD10*, TD11*, TD12, TD13, RV11*, RV-M5, RV-M15L, RV-M15S, TR-M5, TR-M15, N1, N2, N3, N4
  - 0% OTC: Divisas reales, Criptomonedas, Materias Primas (Oro, Plata, Petroleo) y Empresas/Indices
  - Cuenta DEMO continua: $1.00 por operacion, sin limite de perdidas diarias ni por racha
"""
import asyncio
import html
import json
import math
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import warnings
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

try:
    from BinaryOptionsToolsV2.pocketoption import PocketOptionAsync
except Exception:
    PocketOptionAsync = None

warnings.filterwarnings("ignore", category=DeprecationWarning)
warnings.filterwarnings("ignore", category=FutureWarning)

# ----------------------------- CONFIGURACION -----------------------------
VERSION_ESTRATEGIA = "v15_matriz_real_demo"
DIR_DATOS = os.environ.get("RADAR_DIR", ".")
ESTADO_ARCH = os.path.join(DIR_DATOS, "estado_v15_real.json")
RESULTADOS_CSV = os.path.join(DIR_DATOS, "resultados_v15_real.csv")

SSID = (os.environ.get("PO_SSID") or r'PEGA_AQUI_TU_SSID').strip()

# Si quieres fijar un grupo de Telegram distinto al de las variables de entorno, pegalo aqui:
TOKEN_GRUPO_CUSTOM = ""           # ejemplo: "123456789:AAH..." (si queda vacio usa TELEGRAM_TOKEN)
CHAT_ID_GRUPO_CUSTOM = ""         # ejemplo: "-1001234567890" (si queda vacio usa TELEGRAM_CHAT_ID)

_raw_tok = TOKEN_GRUPO_CUSTOM.strip() or os.environ.get("TELEGRAM_TOKEN", "")
_m = re.search(r"\d{8,12}:[A-Za-z0-9_-]{35}", _raw_tok)
TOKEN = _m.group(0) if _m else "".join(_raw_tok.split())
CHAT_ID = "".join((CHAT_ID_GRUPO_CUSTOM.strip() or os.environ.get("TELEGRAM_CHAT_ID", "")).split())

# ------------------- EJECUCION EN CUENTA DEMO ($1.00 SIN TOPES) ----------
ABRIR_ORDENES_DEMO = True
MONTO_DEMO = 1.0                  # $1.00 por operacion en cuenta DEMO, sin limite de perdidas
ORDENES_DEMO_COMBOS = {
    ("TD10*", 120), ("TD11*", 130), ("TD12", 120), ("TD13", 120),
    ("RV11*", 300), ("RV-M5", 300), ("RV-M15L", 600), ("RV-M15S", 600),
    ("TR-M5", 300), ("TR-M15", 600),
    ("N1", 300), ("N2", 600), ("N2", 900), ("N3", 120), ("N4", 120),
}

# ----------------------- UNIVERSO MULTI-ACTIVO REAL (0% OTC) -------------
DIVISAS_REALES = [
    "EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD",
    "EURJPY", "GBPJPY", "EURGBP", "EURAUD", "EURCAD", "EURCHF",
    "GBPAUD", "GBPCAD", "GBPCHF", "AUDJPY", "CADJPY", "CHFJPY", "NZDJPY", "AUDCAD",
]

CRIPTOS_REALES = [
    "BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD", "LTCUSD", "ADAUSD",
    "DOTUSD", "DOGEUSD", "AVAXUSD", "LINKUSD", "BNBUSD", "MATICUSD",
]

MATERIAS_PRIMAS = [
    "XAUUSD", "XAGUSD", "XPTUSD", "USCrude", "UKBrent", "WTI", "BRENT", "NATGAS",
]

EMPRESAS_INDICES = [
    "AAPL", "MSFT", "NVDA", "TSLA", "AMZN", "GOOGL", "META", "NFLX",
    "AMD", "INTC", "BA", "JPM", "V", "KO", "MCD", "DIS", "NKE",
    "SPY", "QQQ", "US30", "NAS100", "SPX500",
]

TODOS_ACTIVOS = DIVISAS_REALES + CRIPTOS_REALES + MATERIAS_PRIMAS + EMPRESAS_INDICES

TZ = ZoneInfo("Australia/Perth")
PAYOUT_MIN = 80
PUNTO_EQUILIBRIO = round(100 / (1 + PAYOUT_MIN / 100), 1)
LOCK_SEG = 300
LOTE = 10
MENSAJE_ENTRADA = True
MATRIZ_CADA_SEG = 3600
INTERVALO_TG = 1.5
PUSH_CADA_SEG = 600

HISTORIAL_M1_SEG = 18000
HISTORIAL_M5_SEG = 60000
HISTORIAL_M15_SEG = 90000
HISTORIAL_M30_SEG = 90000
MAX_VELAS_M1 = 320
MAX_VELAS_M5 = 220
MAX_VELAS_M15 = 120
MAX_VELAS_M30 = 60

EN_GITHUB = os.environ.get("GITHUB_ACTIONS") == "true"
MAX_RUN_SEG = 21300
CIERRE_ENTRADAS_SEG = 960

DURS = {
    "TEND": (120, 130, 300, 600, 900),
    "REV": (120, 300, 600, 900),
    "TREND": (120, 130, 300, 600, 900),
    "NEW": (120, 130, 300, 600, 900),
}

def categoria_activo(activo):
    if activo in CRIPTOS_REALES:
        return "CRIPTO"
    if activo in MATERIAS_PRIMAS:
        return "MATERIA"
    if activo in EMPRESAS_INDICES:
        return "EMPRESA"
    return "DIVISA"

def pip_de(activo):
    if activo in CRIPTOS_REALES:
        if "BTC" in activo:
            return 1.0
        if "ETH" in activo or "BNB" in activo or "SOL" in activo:
            return 0.1
        return 0.001
    if activo in MATERIAS_PRIMAS or activo in EMPRESAS_INDICES:
        return 0.01
    return 0.01 if "JPY" in activo else 0.0001

def fmt_duracion(seg):
    m, s = divmod(int(seg), 60)
    return f"{m}m{s:02d}s" if s else f"{m}m"

def mercado_abierto(dt_perth, activo):
    if activo not in CRIPTOS_REALES and dt_perth.weekday() >= 5:
        return False
    return True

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

# ---------------------- CACHE DE PAYOUTS Y ACTIVOS -----------------------
activos_invalidos = set()
payouts_cache = {}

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
            for activo in TODOS_ACTIVOS:
                if activo in activos_invalidos:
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
    picos, valles = [], []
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

def consultar_muro(cache_dict, activo, precio, mult_zona, min_toques=1):
    info = cache_dict[activo]
    atr_val = info["atr"]
    if atr_val <= 0:
        return False, False, 999.0, 999.0
    zona = mult_zona * atr_val
    techos = [m for m in info["techos"] if m["toques"] >= min_toques]
    pisos = [m for m in info["pisos"] if m["toques"] >= min_toques]
    en_techo = any(abs(precio - m["precio"]) <= zona for m in techos)
    en_piso = any(abs(precio - m["precio"]) <= zona for m in pisos)
    techos_arriba = [m["precio"] for m in techos if m["precio"] >= precio - zona]
    pisos_abajo = [m["precio"] for m in pisos if m["precio"] <= precio + zona]
    dist_techo_atr = ((min(techos_arriba) - precio) / atr_val) if techos_arriba else 999.0
    dist_piso_atr = ((precio - max(pisos_abajo)) / atr_val) if pisos_abajo else 999.0
    return en_piso, en_techo, dist_piso_atr, dist_techo_atr

# ------------------------------- DATOS -----------------------------------
def _cargar_bucket(bucket, df, tail):
    for _, row in df.tail(tail).iterrows():
        t = int(row["time"])
        bucket[t] = {"time": t, "open": row["open"], "high": row["high"], "low": row["low"], "close": row["close"]}

async def descargar_historial_inicial(api, activo):
    if activo in activos_invalidos:
        return
    try:
        df30 = a_df(await asyncio.wait_for(api.get_candles(activo, 1800, HISTORIAL_M30_SEG), 20))
        if not df30.empty:
            _cargar_bucket(velas_m30[activo], df30, MAX_VELAS_M30)
            recalcular_muros(velas_m30[activo], sr_m30_cache, activo, 1800, 48, sep_velas=4, min_toques=1)
    except Exception as e:
        if "Invalid asset" in str(e):
            activos_invalidos.add(activo)
            return
    try:
        df15 = a_df(await asyncio.wait_for(api.get_candles(activo, 900, HISTORIAL_M15_SEG), 20))
        if not df15.empty:
            _cargar_bucket(velas_m15[activo], df15, MAX_VELAS_M15)
            recalcular_muros(velas_m15[activo], sr_m15_cache, activo, 900, MAX_VELAS_M15, sep_velas=5, min_toques=1)
    except Exception as e:
        if "Invalid asset" in str(e):
            activos_invalidos.add(activo)
            return
    try:
        df5 = a_df(await asyncio.wait_for(api.get_candles(activo, 300, HISTORIAL_M5_SEG), 20))
        if not df5.empty:
            _cargar_bucket(velas_m5[activo], df5, MAX_VELAS_M5)
            recalcular_muros(velas_m5[activo], sr_m5_cache, activo, 300, MAX_VELAS_M5, sep_velas=8, min_toques=2)
    except Exception as e:
        if "Invalid asset" in str(e):
            activos_invalidos.add(activo)
            return
    try:
        df1 = a_df(await asyncio.wait_for(api.get_candles(activo, 60, HISTORIAL_M1_SEG), 15))
        if not df1.empty and (time.time() - df1["time"].iloc[-1] <= 180):
            _cargar_bucket(velas_m1[activo], df1, MAX_VELAS_M1)
    except Exception as e:
        if "Invalid asset" in str(e):
            activos_invalidos.add(activo)

def _actualizar_vela(bucket, periodo, ts, precio, max_velas, tras_nueva=None):
    t = int(ts) // periodo * periodo
    if t not in bucket:
        bucket[t] = {"time": t, "open": precio, "high": precio, "low": precio, "close": precio}
        if len(bucket) > max_velas:
            for viejo in sorted(bucket.keys())[:-max_velas]:
                del bucket[viejo]
        if tras_nueva:
            tras_nueva()
    else:
        v = bucket[t]
        v["high"] = max(v["high"], precio)
        v["low"] = min(v["low"], precio)
        v["close"] = precio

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
                _actualizar_vela(velas_m1[activo], 60, ts, precio, MAX_VELAS_M1)
                _actualizar_vela(velas_m5[activo], 300, ts, precio, MAX_VELAS_M5,
                                 lambda: recalcular_muros(velas_m5[activo], sr_m5_cache, activo, 300, MAX_VELAS_M5, 8, 2))
                _actualizar_vela(velas_m15[activo], 900, ts, precio, MAX_VELAS_M15,
                                 lambda: recalcular_muros(velas_m15[activo], sr_m15_cache, activo, 900, MAX_VELAS_M15, 5, 1))
                _actualizar_vela(velas_m30[activo], 1800, ts, precio, MAX_VELAS_M30,
                                 lambda: recalcular_muros(velas_m30[activo], sr_m30_cache, activo, 1800, 48, 4, 1))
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
    return df[df["time"] < int(time.time()) // 300 * 300]

def obtener_df_m15_cerradas(activo):
    bucket = velas_m15[activo]
    if not bucket:
        return pd.DataFrame()
    df = a_df(list(bucket.values()))
    return df[df["time"] < int(time.time()) // 900 * 900]

async def precio_actual(api, activo):
    bucket = velas_m1[activo]
    if bucket:
        ultimo_m = max(bucket.keys())
        if time.time() - ultimo_m <= 75:
            return float(bucket[ultimo_m]["close"])
    v = await asyncio.wait_for(api.get_candles(activo, 60, 180), 15)
    return float(a_df(v)["close"].iloc[-1])
# ----------------------- INDICADORES COMUNES POR PAR ----------------------
def info_fibo(df5, precio):
    n = min(36, len(df5))
    if n < 12:
        return False, False, 9.0
    sub = df5.iloc[-n:]
    hs, ls = sub["high"].values, sub["low"].values
    ihi, ilo = int(hs.argmax()), int(ls.argmin())
    hi, lo = float(hs[ihi]), float(ls[ilo])
    rng = hi - lo
    atr5 = float(atr_serie(df5["high"], df5["low"], df5["close"], n=14).iloc[-1])
    if rng <= 0 or np.isnan(atr5) or rng < 1.5 * atr5:
        return False, False, 9.0
    if ilo < ihi:
        ratio = (hi - precio) / rng
        return (0.382 <= ratio <= 0.618), False, float(ratio)
    if ihi < ilo:
        ratio = (precio - lo) / rng
        return False, (0.382 <= ratio <= 0.618), float(ratio)
    return False, False, 9.0

def calcular_indicadores(activo, df1, df5, df15):
    if len(df1) < 35 or len(df5) < 22:
        return None

    c, o, h, l = df1["close"], df1["open"], df1["high"], df1["low"]
    mh = macd_hist(c)
    k, d = stoch(h, l, c)
    adx5_s = adx_serie(df5["high"], df5["low"], df5["close"], n=7)
    bb_up, bb_mid, bb_low = bollinger(c, 20, 2.0)

    c1, c2, c3 = c.iloc[-1], c.iloc[-2], c.iloc[-3]
    o1, o2, o3 = o.iloc[-1], o.iloc[-2], o.iloc[-3]
    h1, l1 = h.iloc[-1], l.iloc[-1]
    rango1 = max(h1 - l1, 1e-9)
    cuerpo1, cuerpo2, cuerpo3 = abs(c1 - o1), abs(c2 - o2), abs(c3 - o3)
    cuerpo_prom = (cuerpo1 + cuerpo2 + cuerpo3) / 3.0
    mecha_sup = h1 - max(c1, o1)
    mecha_inf = min(c1, o1) - l1

    def racha(inicio, verde):
        n = 0
        for i in range(inicio, min(inicio + 8, len(c) + 1)):
            if i > len(c):
                break
            if (c.iloc[-i] > o.iloc[-i]) if verde else (c.iloc[-i] < o.iloc[-i]):
                n += 1
            else:
                break
        return n

    consec_verdes, consec_rojas = racha(1, True), racha(1, False)
    prev_verdes, prev_rojas = racha(2, True), racha(2, False)

    vent20 = min(20, len(df1))
    rojas20 = int((c.iloc[-vent20:] < o.iloc[-vent20:]).sum())
    verdes20 = int((c.iloc[-vent20:] > o.iloc[-vent20:]).sum())
    atr1 = float(atr_serie(h, l, c, n=14).iloc[-1])
    impulso20 = abs(float(c1 - c.iloc[-vent20])) / max(atr1, 1e-9)
    cascada_baj = (rojas20 >= 13) or (c1 < c.iloc[-vent20] and impulso20 >= 4.0)
    cascada_alc = (verdes20 >= 13) or (c1 > c.iloc[-vent20] and impulso20 >= 4.0)

    vent60 = min(60, len(df1))
    max60, min60 = float(h.iloc[-vent60:].max()), float(l.iloc[-vent60:].min())
    pos_canal60 = (c1 - min60) / max(max60 - min60, 1e-9)

    rompe_arriba6 = bool(c1 > float(h.iloc[-7:-1].max()))
    rompe_abajo6 = bool(c1 < float(l.iloc[-7:-1].min()))
    rompe_arriba5 = bool(c1 > float(h.iloc[-6:-1].max()))
    rompe_arriba = bool(c1 > float(h.iloc[-5:-1].max()))
    rompe_abajo = bool(c1 < float(l.iloc[-5:-1].min()))
    don_hi = float(h.iloc[-21:-1].max())
    don_lo = float(l.iloc[-21:-1].min())

    ema20_5m = float(ema(df5["close"], 20).iloc[-1])
    close_5m = float(df5["close"].iloc[-1])
    tend5_alc = tend5_baj = tend15_alc = tend15_baj = False
    if len(df5) >= 52:
        e20, e50 = float(ema(df5["close"], 20).iloc[-1]), float(ema(df5["close"], 50).iloc[-1])
        tend5_alc, tend5_baj = bool(e20 > e50), bool(e20 < e50)
    if len(df15) >= 52:
        e20, e50 = float(ema(df15["close"], 20).iloc[-1]), float(ema(df15["close"], 50).iloc[-1])
        tend15_alc, tend15_baj = bool(e20 > e50), bool(e20 < e50)

    _, _, dist_piso5, dist_techo5 = consultar_muro(sr_m5_cache, activo, c1, 0.30, 2)
    en_piso5, en_techo5, _, _ = consultar_muro(sr_m5_cache, activo, c1, 0.45, 2)
    en_piso5_30, en_techo5_30, _, _ = consultar_muro(sr_m5_cache, activo, c1, 0.30, 2)
    en_piso15_v13, en_techo15_v13, _, _ = consultar_muro(sr_m15_cache, activo, c1, 0.45, 2)
    en_piso15, en_techo15, dist_piso15, dist_techo15 = consultar_muro(sr_m15_cache, activo, c1, 0.80, 1)
    en_piso15_50, en_techo15_50, _, _ = consultar_muro(sr_m15_cache, activo, c1, 0.50, 1)

    fib_up_ok, fib_dn_ok, fib_ratio = info_fibo(df5, c1)

    bw = (bb_up - bb_low) / bb_mid.replace(0, np.nan)
    bw100 = bw.iloc[-100:].dropna()
    min15 = bw.iloc[-16:-1].min()
    sq_rank = float((bw100 <= min15).mean()) if (len(bw100) >= 30 and not pd.isna(min15)) else 1.0

    toca_bb_low = bool((l.iloc[-3:] <= bb_low.iloc[-3:]).any())
    toca_bb_up = bool((h.iloc[-3:] >= bb_up.iloc[-3:]).any())

    hammer = bool(cuerpo1 <= 0.35 * rango1 and mecha_inf >= 0.55 * rango1 and (c1 - l1) / rango1 >= 0.6)
    star = bool(cuerpo1 <= 0.35 * rango1 and mecha_sup >= 0.55 * rango1 and (h1 - c1) / rango1 >= 0.6)
    engulf_alc = bool(c2 < o2 and c1 > o1 and c1 >= o2 and o1 <= c2 and cuerpo1 > cuerpo2)
    engulf_baj = bool(c2 > o2 and c1 < o1 and c1 <= o2 and o1 >= c2 and cuerpo1 > cuerpo2)

    rsi_s = rsi(c)
    out = {
        "close": float(c1), "open": float(o1),
        "cuerpo1": float(cuerpo1), "cuerpo2": float(cuerpo2),
        "mecha_sup": float(mecha_sup), "mecha_inf": float(mecha_inf), "rango1": float(rango1),
        "consec_verdes": consec_verdes, "consec_rojas": consec_rojas,
        "prev_verdes": prev_verdes, "prev_rojas": prev_rojas,
        "cascada_baj": bool(cascada_baj), "cascada_alc": bool(cascada_alc),
        "pos_canal60": float(pos_canal60),
        "rompe_arriba": rompe_arriba, "rompe_abajo": rompe_abajo,
        "rompe_arriba5": rompe_arriba5, "rompe_arriba6": rompe_arriba6, "rompe_abajo6": rompe_abajo6,
        "rompe_don_up": bool(c1 > don_hi), "rompe_don_dn": bool(c1 < don_lo),
        "onda_alcista_5m": bool(close_5m > ema20_5m), "onda_bajista_5m": bool(close_5m < ema20_5m),
        "tend5_alc": tend5_alc, "tend5_baj": tend5_baj, "tend15_alc": tend15_alc, "tend15_baj": tend15_baj,
        "en_piso5": en_piso5, "en_techo5": en_techo5,
        "en_piso5_30": en_piso5_30, "en_techo5_30": en_techo5_30,
        "dist_piso5": float(dist_piso5), "dist_techo5": float(dist_techo5),
        "en_piso15_v13": en_piso15_v13, "en_techo15_v13": en_techo15_v13,
        "en_piso15": en_piso15, "en_techo15": en_techo15,
        "en_piso15_50": en_piso15_50, "en_techo15_50": en_techo15_50,
        "dist_piso15": float(dist_piso15), "dist_techo15": float(dist_techo15),
        "sin_vela_gigante": bool(cuerpo1 <= cuerpo_prom * 1.9),
        "fib_up_ok": bool(fib_up_ok), "fib_dn_ok": bool(fib_dn_ok), "fib_ratio": float(fib_ratio),
        "sq_rank": sq_rank, "toca_bb_low": toca_bb_low, "toca_bb_up": toca_bb_up,
        "hammer": hammer, "star": star, "engulf_alc": engulf_alc, "engulf_baj": engulf_baj,
        "ema9": float(ema(c, 9).iloc[-1]), "ema21": float(ema(c, 21).iloc[-1]), "ema50": float(ema(c, 50).iloc[-1]),
        "rsi": float(rsi_s.iloc[-1]), "rsi_prev": float(rsi_s.iloc[-2]),
        "macd_hist": float(mh.iloc[-1]), "macd_hist_prev": float(mh.iloc[-2]),
        "k": float(k.iloc[-1]), "k_prev": float(k.iloc[-2]), "d": float(d.iloc[-1]),
        "cci": float(cci(h, l, c).iloc[-1]),
        "adx5": float(adx5_s.iloc[-1]), "adx5_prev": float(adx5_s.iloc[-2]),
        "ema10_5m": float(ema(df5["close"], 10).iloc[-1]),
        "bb_up": float(bb_up.iloc[-1]), "bb_low": float(bb_low.iloc[-1]),
    }
    if any(isinstance(v, float) and math.isnan(v) for v in out.values()):
        return None
    return out

# ============================ LOS 14 SETS COMPLETOS ========================
def _acts8_c(c, rsi_ok, vela_ok, adx_ok):
    crit = [("EMA9>21", c["close"] > c["ema9"] > c["ema21"]), ("RSI_OK", rsi_ok),
            ("MACD+", c["macd_hist"] > c["macd_hist_prev"]),
            ("STOCH+", c["k"] > c["d"] and 35 <= c["k"] <= 75),
            ("CCI+", 60 <= c["cci"] <= 130), ("VELA2", vela_ok), ("ADX5+", adx_ok),
            ("EMA10_5m", c["close"] > c["ema10_5m"])]
    return [n for n, ok in crit if ok]

def _acts8_v(c, rsi_ok, vela_ok, adx_ok):
    crit = [("EMA9<21", c["close"] < c["ema9"] < c["ema21"]), ("RSI_OK", rsi_ok),
            ("MACD-", c["macd_hist"] < c["macd_hist_prev"]),
            ("STOCH-", c["k"] < c["d"] and 25 <= c["k"] <= 65),
            ("CCI-", -130 <= c["cci"] <= -60), ("VELA2", vela_ok), ("ADX5-", adx_ok),
            ("EMA10_5m", c["close"] < c["ema10_5m"])]
    return [n for n, ok in crit if ok]

def _estrictos_v10(c):
    est_c = (c["consec_verdes"] == 2 and c["dist_techo5"] >= 0.30
             and c["mecha_sup"] <= c["rango1"] * 0.35
             and c["adx5"] >= 28.0 and c["adx5"] >= c["adx5_prev"]
             and 50.0 <= c["rsi"] <= 67.0 and c["rompe_arriba6"])
    est_v = (c["consec_rojas"] == 2 and c["dist_piso5"] >= 0.30
             and c["mecha_inf"] <= c["rango1"] * 0.35
             and c["adx5"] >= 28.0 and c["adx5"] >= c["adx5_prev"]
             and 33.0 <= c["rsi"] <= 50.0 and c["rompe_abajo6"])
    return est_c, est_v

def _tend_venta_v12(c):
    adx_ok = c["adx5"] >= 24.0
    rsi_ok = 30.0 <= c["rsi"] <= 52.0
    vela_ok = (2 <= c["consec_rojas"] <= 4 and c["dist_piso5"] >= 0.20
               and c["mecha_inf"] <= c["rango1"] * 0.45 and c["sin_vela_gigante"] and c["close"] > c["bb_low"])
    if not (adx_ok and rsi_ok and vela_ok and c["onda_bajista_5m"] and c["rompe_abajo"]):
        return None
    act = _acts8_v(c, rsi_ok, vela_ok, adx_ok)
    return act if len(act) >= 5 else None

def _tend_compra_v12(c):
    adx_ok = c["adx5"] >= 28.0 and c["adx5"] >= c["adx5_prev"]
    rsi_ok = 48.0 <= c["rsi"] <= 70.0
    vela_ok = (2 <= c["consec_verdes"] <= 4 and c["dist_techo5"] >= 0.30
               and c["mecha_sup"] <= c["rango1"] * 0.45 and c["sin_vela_gigante"] and c["close"] < c["bb_up"])
    if not (adx_ok and rsi_ok and vela_ok and c["onda_alcista_5m"] and c["rompe_arriba5"]):
        return None
    act = _acts8_c(c, rsi_ok, vela_ok, adx_ok)
    return act if len(act) >= 5 else None

def _tend_compra_v11(c):
    adx_ok = c["adx5"] >= 24.0
    rsi_ok = 48.0 <= c["rsi"] <= 70.0
    vela_ok = (2 <= c["consec_verdes"] <= 4 and c["dist_techo5"] >= 0.20
               and c["mecha_sup"] <= c["rango1"] * 0.45 and c["sin_vela_gigante"] and c["close"] < c["bb_up"])
    if not (adx_ok and rsi_ok and vela_ok and c["onda_alcista_5m"] and c["rompe_arriba"]):
        return None
    act = _acts8_c(c, rsi_ok, vela_ok, adx_ok)
    return act if len(act) >= 5 else None

def set_td12(c, hora):
    out = []
    a = _tend_compra_v12(c)
    if a:
        out.append(("COMPRA", len(a), 8, 5, "TD12_UP+" + ",".join(a)))
    a = _tend_venta_v12(c)
    if a:
        out.append(("VENTA", len(a), 8, 5, "TD12_DN+" + ",".join(a)))
    return out

def set_td10(c, hora):
    est_c, est_v = _estrictos_v10(c)
    out = []
    if est_c:
        a = _tend_compra_v12(c)
        if a:
            out.append(("COMPRA", len(a), 8, 5, "TD10_UP+" + ",".join(a)))
    if est_v:
        a = _tend_venta_v12(c)
        if a:
            out.append(("VENTA", len(a), 8, 5, "TD10_DN+" + ",".join(a)))
    return out

def set_td11(c, hora):
    out = []
    a = _tend_compra_v11(c)
    if a:
        out.append(("COMPRA", len(a), 8, 5, "TD11_UP+" + ",".join(a)))
    a = _tend_venta_v12(c)
    if a:
        out.append(("VENTA", len(a), 8, 5, "TD11_DN+" + ",".join(a)))
    return out

def set_td13(c, hora):
    out = []
    adx_ok = c["adx5"] >= 28.0 and c["adx5"] >= c["adx5_prev"]
    rsi_c = 50.0 <= c["rsi"] <= 66.0
    rsi_v = 34.0 <= c["rsi"] <= 50.0
    vela_c = (1 <= c["consec_verdes"] <= 2 and c["dist_techo5"] >= 0.35
              and c["mecha_sup"] <= c["rango1"] * 0.35 and c["sin_vela_gigante"] and c["close"] < c["bb_up"])
    vela_v = (1 <= c["consec_rojas"] <= 2 and c["dist_piso5"] >= 0.35
              and c["mecha_inf"] <= c["rango1"] * 0.35 and c["sin_vela_gigante"] and c["close"] > c["bb_low"])
    if adx_ok and rsi_c and vela_c and c["onda_alcista_5m"] and c["rompe_arriba5"]:
        crit = [("EMA9>21", c["close"] > c["ema9"] > c["ema21"]), ("MACD+", c["macd_hist"] > c["macd_hist_prev"]),
                ("STOCH+", c["k"] > c["d"] and 35 <= c["k"] <= 72), ("CCI+", 60 <= c["cci"] <= 130),
                ("EMA10_5m", c["close"] > c["ema10_5m"])]
        act = [n for n, ok in crit if ok]
        if len(act) >= 4:
            out.append(("COMPRA", len(act), 5, 4, "TD13_UP+" + ",".join(act)))
    if adx_ok and rsi_v and vela_v and c["onda_bajista_5m"] and c["rompe_abajo"]:
        crit = [("EMA9<21", c["close"] < c["ema9"] < c["ema21"]), ("MACD-", c["macd_hist"] < c["macd_hist_prev"]),
                ("STOCH-", c["k"] < c["d"] and 28 <= c["k"] <= 65), ("CCI-", -130 <= c["cci"] <= -60),
                ("EMA10_5m", c["close"] < c["ema10_5m"])]
        act = [n for n, ok in crit if ok]
        if len(act) >= 4:
            out.append(("VENTA", len(act), 5, 4, "TD13_DN+" + ",".join(act)))
    return out

def _rev_m5(c, hora, nombre, zona30=False):
    out = []
    if c["adx5"] > 55.0:
        return out
    if zona30:
        muro_techo, muro_piso, pts_min = c["en_techo5_30"], c["en_piso5_30"], 3
        z_techo, z_piso = c["pos_canal60"] >= 0.75, c["pos_canal60"] <= 0.25
    else:
        muro_techo = c["en_techo5"] or c["pos_canal60"] >= 0.80
        muro_piso = c["en_piso5"] or c["pos_canal60"] <= 0.20
        z_techo, z_piso = c["pos_canal60"] >= 0.75, c["pos_canal60"] <= 0.25
        pts_min = 3 if (18 <= hora < 24) else 2
    if (c["close"] < c["open"] and c["prev_verdes"] >= 2 and muro_techo and z_techo
            and (c["rsi"] >= 67.0 or c["rsi_prev"] >= 67.0)):
        crit = [("CUERPO", c["cuerpo1"] >= c["cuerpo2"] * 0.60), ("MECHA_SUP", c["mecha_sup"] >= c["rango1"] * 0.18),
                ("RSI_GIRO", c["rsi"] < c["rsi_prev"])]
        act = [n for n, ok in crit if ok]
        if len(act) >= pts_min:
            out.append(("VENTA", len(act), 3, pts_min, nombre + "_TECHO+" + ",".join(act)))
    if (c["close"] > c["open"] and c["prev_rojas"] >= 2 and muro_piso and z_piso
            and (c["rsi"] <= 33.0 or c["rsi_prev"] <= 33.0)):
        crit = [("CUERPO", c["cuerpo1"] >= c["cuerpo2"] * 0.60), ("MECHA_INF", c["mecha_inf"] >= c["rango1"] * 0.18),
                ("RSI_GIRO", c["rsi"] > c["rsi_prev"])]
        act = [n for n, ok in crit if ok]
        if len(act) >= pts_min:
            out.append(("COMPRA", len(act), 3, pts_min, nombre + "_PISO+" + ",".join(act)))
    return out

def set_rv_m5(c, hora):
    return _rev_m5(c, hora, "RVM5")

def set_rv11(c, hora):
    return _rev_m5(c, hora, "RV11", zona30=True)

def set_rv_m15l(c, hora):
    out = []
    if c["adx5"] > 60.0:
        return out
    z_techo, z_piso = c["pos_canal60"] >= 0.70, c["pos_canal60"] <= 0.30
    if (c["close"] < c["open"] and c["prev_verdes"] >= 1 and c["en_techo15"] and z_techo
            and (c["rsi"] >= 62.0 or c["rsi_prev"] >= 62.0)):
        crit = [("CUERPO", c["cuerpo1"] >= c["cuerpo2"] * 0.45), ("MECHA_SUP", c["mecha_sup"] >= c["rango1"] * 0.12),
                ("STOCH_GIRO", c["k"] >= 62 and c["k"] < c["k_prev"])]
        act = [n for n, ok in crit if ok]
        if len(act) >= 1:
            out.append(("VENTA", len(act), 3, 1, "M15L_TECHO+" + ",".join(act)))
    if (c["close"] > c["open"] and c["prev_rojas"] >= 1 and c["en_piso15"] and z_piso
            and (c["rsi"] <= 38.0 or c["rsi_prev"] <= 38.0)):
        crit = [("CUERPO", c["cuerpo1"] >= c["cuerpo2"] * 0.45), ("MECHA_INF", c["mecha_inf"] >= c["rango1"] * 0.12),
                ("STOCH_GIRO", c["k"] <= 38 and c["k"] > c["k_prev"])]
        act = [n for n, ok in crit if ok]
        if len(act) >= 1:
            out.append(("COMPRA", len(act), 3, 1, "M15L_PISO+" + ",".join(act)))
    return out

def set_rv_m15s(c, hora):
    out = []
    if c["adx5"] >= 32.0:
        return out
    z_techo, z_piso = c["pos_canal60"] >= 0.78, c["pos_canal60"] <= 0.22
    if (not c["cascada_alc"] and c["close"] < c["open"] and c["prev_verdes"] >= 2
            and c["en_techo15_v13"] and z_techo and c["rsi"] >= 66.0):
        crit = [("CUERPO", c["cuerpo1"] >= c["cuerpo2"] * 0.55), ("MECHA_SUP", c["mecha_sup"] >= c["rango1"] * 0.16),
                ("STOCH_GIRO", c["k"] >= 65 and c["k"] < c["k_prev"])]
        act = [n for n, ok in crit if ok]
        if len(act) >= 2:
            out.append(("VENTA", len(act), 3, 2, "M15S_TECHO+" + ",".join(act)))
    if (not c["cascada_baj"] and c["close"] > c["open"] and c["prev_rojas"] >= 2
            and c["en_piso15_v13"] and z_piso and c["rsi"] <= 34.0):
        crit = [("CUERPO", c["cuerpo1"] >= c["cuerpo2"] * 0.55), ("MECHA_INF", c["mecha_inf"] >= c["rango1"] * 0.16),
                ("STOCH_GIRO", c["k"] <= 35 and c["k"] > c["k_prev"])]
        act = [n for n, ok in crit if ok]
        if len(act) >= 2:
            out.append(("COMPRA", len(act), 3, 2, "M15S_PISO+" + ",".join(act)))
    return out
def _trend(c, tf):
    out = []
    adx_ok = c["adx5"] >= 25.0
    rsi_c, rsi_v = 40.0 <= c["rsi"] <= 55.0, 45.0 <= c["rsi"] <= 60.0
    vela_c = c["close"] > c["open"] and c["prev_rojas"] >= 1
    vela_v = c["close"] < c["open"] and c["prev_verdes"] >= 1
    if tf == "M5":
        alc, baj, d_t, d_p, etq = c["tend5_alc"], c["tend5_baj"], c["dist_techo5"], c["dist_piso5"], "TRM5"
    else:
        alc = c["tend15_alc"] and c["tend5_alc"]
        baj = c["tend15_baj"] and c["tend5_baj"]
        d_t, d_p, etq = c["dist_techo15"], c["dist_piso15"], "TRM15"
    if alc and adx_ok and rsi_c and vela_c and d_t >= 0.30:
        act = [n for n, ok in [("MACD+", c["macd_hist"] > c["macd_hist_prev"]), ("STOCH+", c["k"] > c["d"]),
                               ("EMA21", c["close"] > c["ema21"]), ("EMA10_5m", c["close"] > c["ema10_5m"]),
                               ("ADX_UP", c["adx5"] >= c["adx5_prev"])] if ok]
        if len(act) >= 3:
            out.append(("COMPRA", len(act), 5, 3, etq + "_UP+" + ",".join(act)))
    if baj and adx_ok and rsi_v and vela_v and d_p >= 0.30:
        act = [n for n, ok in [("MACD-", c["macd_hist"] < c["macd_hist_prev"]), ("STOCH-", c["k"] < c["d"]),
                               ("EMA21", c["close"] < c["ema21"]), ("EMA10_5m", c["close"] < c["ema10_5m"]),
                               ("ADX_UP", c["adx5"] >= c["adx5_prev"])] if ok]
        if len(act) >= 3:
            out.append(("VENTA", len(act), 5, 3, etq + "_DN+" + ",".join(act)))
    return out

def set_tr_m5(c, hora):
    return _trend(c, "M5")

def set_tr_m15(c, hora):
    return _trend(c, "M15")

def set_n1(c, hora):
    out = []
    if (not c["cascada_baj"]) and c["toca_bb_low"] and (c["hammer"] or c["engulf_alc"]):
        crit = [("BB_TOQUE", True), ("RECHAZO", True),
                ("RSI_BAJO", c["rsi"] <= 35.0 or c["rsi_prev"] <= 30.0),
                ("STOCH_GIRO", c["k"] <= 30 and c["k"] > c["k_prev"]),
                ("ADX_BAJO", c["adx5"] < 30.0),
                ("MURO", c["en_piso5"] or c["pos_canal60"] <= 0.25)]
        act = [n for n, ok in crit if ok]
        if len(act) >= 4:
            out.append(("COMPRA", len(act), 6, 4, "N1_BB_UP+" + ",".join(act)))
    if (not c["cascada_alc"]) and c["toca_bb_up"] and (c["star"] or c["engulf_baj"]):
        crit = [("BB_TOQUE", True), ("RECHAZO", True),
                ("RSI_ALTO", c["rsi"] >= 65.0 or c["rsi_prev"] >= 70.0),
                ("STOCH_GIRO", c["k"] >= 70 and c["k"] < c["k_prev"]),
                ("ADX_BAJO", c["adx5"] < 30.0),
                ("MURO", c["en_techo5"] or c["pos_canal60"] >= 0.75)]
        act = [n for n, ok in crit if ok]
        if len(act) >= 4:
            out.append(("VENTA", len(act), 6, 4, "N1_BB_DN+" + ",".join(act)))
    return out

def set_n2(c, hora):
    out = []
    if c["fib_up_ok"] and c["adx5"] >= 20.0 and c["close"] > c["open"] and c["prev_rojas"] >= 1:
        crit = [("FIBO", True), ("CONF", True), ("TEND_M5", c["tend5_alc"]), ("TEND_M15", c["tend15_alc"]),
                ("RSI_ZONA", 35.0 <= c["rsi"] <= 58.0), ("MACD+", c["macd_hist"] > c["macd_hist_prev"]),
                ("STOCH+", c["k"] > c["d"] and c["k"] <= 70)]
        act = [n for n, ok in crit if ok]
        if len(act) >= 5:
            out.append(("COMPRA", len(act), 7, 5, f"N2_FIB_UP({c['fib_ratio']:.2f})+" + ",".join(act)))
    if c["fib_dn_ok"] and c["adx5"] >= 20.0 and c["close"] < c["open"] and c["prev_verdes"] >= 1:
        crit = [("FIBO", True), ("CONF", True), ("TEND_M5", c["tend5_baj"]), ("TEND_M15", c["tend15_baj"]),
                ("RSI_ZONA", 42.0 <= c["rsi"] <= 65.0), ("MACD-", c["macd_hist"] < c["macd_hist_prev"]),
                ("STOCH-", c["k"] < c["d"] and c["k"] >= 30)]
        act = [n for n, ok in crit if ok]
        if len(act) >= 5:
            out.append(("VENTA", len(act), 7, 5, f"N2_FIB_DN({c['fib_ratio']:.2f})+" + ",".join(act)))
    return out

def set_n3(c, hora):
    out = []
    if c["rompe_don_up"] and c["adx5"] >= 22.0:
        crit = [("DON_BREAK", True), ("SQUEEZE", c["sq_rank"] <= 0.30),
                ("EMA_STACK", c["close"] > c["ema9"] > c["ema21"] > c["ema50"]),
                ("ADX", c["adx5"] >= 22.0),
                ("CUERPO", c["cuerpo1"] >= 0.6 * c["rango1"] and c["sin_vela_gigante"]),
                ("SIN_MURO", c["dist_techo5"] >= 0.30), ("MACD+", c["macd_hist"] > c["macd_hist_prev"])]
        act = [n for n, ok in crit if ok]
        if len(act) >= 5:
            out.append(("COMPRA", len(act), 7, 5, "N3_DON_UP+" + ",".join(act)))
    if c["rompe_don_dn"] and c["adx5"] >= 22.0:
        crit = [("DON_BREAK", True), ("SQUEEZE", c["sq_rank"] <= 0.30),
                ("EMA_STACK", c["close"] < c["ema9"] < c["ema21"] < c["ema50"]),
                ("ADX", c["adx5"] >= 22.0),
                ("CUERPO", c["cuerpo1"] >= 0.6 * c["rango1"] and c["sin_vela_gigante"]),
                ("SIN_MURO", c["dist_piso5"] >= 0.30), ("MACD-", c["macd_hist"] < c["macd_hist_prev"])]
        act = [n for n, ok in crit if ok]
        if len(act) >= 5:
            out.append(("VENTA", len(act), 7, 5, "N3_DON_DN+" + ",".join(act)))
    return out

def set_n4(c, hora):
    out = []
    if (not c["cascada_baj"]) and (c["hammer"] or c["engulf_alc"]) and (c["en_piso15_50"] or c["en_piso5"]):
        crit = [("PATRON", True), ("MURO", True), ("MURO_M15", c["en_piso15_50"]), ("MURO_M5", c["en_piso5"]),
                ("RSI_BAJO", c["rsi"] <= 42.0), ("STOCH_GIRO", c["k"] <= 40 and c["k"] > c["k_prev"]),
                ("ZONA_CANAL", c["pos_canal60"] <= 0.30)]
        act = [n for n, ok in crit if ok]
        if len(act) >= 5:
            out.append(("COMPRA", len(act), 7, 5, "N4_SR_UP+" + ",".join(act)))
    if (not c["cascada_alc"]) and (c["star"] or c["engulf_baj"]) and (c["en_techo15_50"] or c["en_techo5"]):
        crit = [("PATRON", True), ("MURO", True), ("MURO_M15", c["en_techo15_50"]), ("MURO_M5", c["en_techo5"]),
                ("RSI_ALTO", c["rsi"] >= 58.0), ("STOCH_GIRO", c["k"] >= 60 and c["k"] < c["k_prev"]),
                ("ZONA_CANAL", c["pos_canal60"] >= 0.70)]
        act = [n for n, ok in crit if ok]
        if len(act) >= 5:
            out.append(("VENTA", len(act), 7, 5, "N4_SR_DN+" + ",".join(act)))
    return out

SETS = {}

def registrar_set(sid, familia, fn, desc, aprox=False):
    SETS[sid] = {"familia": familia, "fn": fn, "desc": desc, "aprox": aprox}

registrar_set("TD10*", "TEND", set_td10, "v10 APROX: TEND2 v12 + reglas estrictas V10+ (2 velas, ADX>=28 creciente, ruptura 6)", True)
registrar_set("TD11*", "TEND", set_td11, "v11 RECONSTRUIDA: compra simetrica (ADX>=24, techo>=0.20, ruptura 4)", True)
registrar_set("TD12", "TEND", set_td12, "v12: compra ADX>=28 creciente + ruptura 5 + techo>=0.30; venta ADX>=24; 5/8")
registrar_set("TD13", "TEND", set_td13, "v13: 1-2 velas, ADX>=28 creciente, muro>=0.35, 4/5 sin puntos duplicados")
registrar_set("RV11*", "REV", set_rv11, "v11 RECONSTRUIDA: REV5 muro M5 zona 0.30, sin extremo de canal, 3/3", True)
registrar_set("RV-M5", "REV", set_rv_m5, "v12=v13: REV5 muro M5 0.45 o extremo canal, 2/3 (3/3 de 18 a 24h)")
registrar_set("RV-M15L", "REV", set_rv_m15l, "v12 REV10 = REV15 v13: muro M15 0.80, RSI 62/38, 1/3")
registrar_set("RV-M15S", "REV", set_rv_m15s, "v13 REV10: muro M15 2 toques 0.45, RSI 66/34, ADX<32, sin cascada, 2/3")
registrar_set("TR-M5", "TREND", set_tr_m5, "v12=v13 TREND5: tendencia M5, ADX>=25, retroceso, 3/5")
registrar_set("TR-M15", "TREND", set_tr_m15, "v12=v13 TREND10: tendencia M15+M5, muro M15, ADX>=25, 3/5")
registrar_set("N1", "NEW", set_n1, "NUEVO N1: Bollinger(20,2) + martillo/envolvente + RSI/Stoch extremos, 4/6")
registrar_set("N2", "NEW", set_n2, "NUEVO N2: retroceso Fibonacci 38-62% a favor de tendencia M5/M15, 5/7")
registrar_set("N3", "NEW", set_n3, "NUEVO N3: ruptura Donchian(20) tras compresion Bollinger + pila EMA, 5/7")
registrar_set("N4", "NEW", set_n4, "NUEVO N4: S/R M15-M5 + martillo/envolvente + giro Stoch, 5/7")

COMBOS = [(sid, dur) for sid, s in SETS.items() for dur in DURS[s["familia"]]]
_errores_set = set()

def evaluar_sets(c, hora):
    res = []
    for sid, s in SETS.items():
        try:
            for (direc, pts, max_pts, req, inds) in s["fn"](c, hora):
                res.append((sid, direc, pts, max_pts, req, inds))
        except Exception as e:
            if sid not in _errores_set:
                _errores_set.add(sid)
                print(f"Error evaluando set {sid}: {e}")
    return res
cola_tg = None

def _enviar_raw(texto):
    if not TOKEN or not CHAT_ID:
        return
    dominio = "api." + "telegram.org"
    tok = TOKEN.split("/")[-1].removeprefix("bot")
    url = f"https://{dominio}/bot{tok}/sendMessage"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    datos = {"chat_id": CHAT_ID, "text": texto, "parse_mode": "HTML"}
    for intento in range(6):
        try:
            req = urllib.request.Request(url, data=urllib.parse.urlencode(datos).encode(), headers={"Connection": "close"})
            opener.open(req, timeout=15).read()
            return
        except urllib.error.HTTPError as e:
            if e.code == 429:
                try:
                    espera = json.loads(e.read().decode()).get("parameters", {}).get("retry_after", 5)
                except Exception:
                    espera = 5
                time.sleep(min(int(espera) + 1, 60))
                continue
            if e.code == 400 and "parse_mode" in datos:
                datos = {"chat_id": CHAT_ID, "text": html.unescape(re.sub(r"<[^>]+>", "", texto))}
                continue
            print("Error Telegram HTTP", e.code)
            return
        except Exception as e:
            if intento == 5:
                print("Error Telegram:", e)
            time.sleep(1.5)

def enviar(texto):
    print(texto)
    if cola_tg is not None:
        cola_tg.put_nowait(texto)

async def tarea_telegram():
    while True:
        texto = await cola_tg.get()
        try:
            await asyncio.to_thread(_enviar_raw, texto)
        except Exception as e:
            print("Error en el trabajador de Telegram:", e)
        finally:
            cola_tg.task_done()
        await asyncio.sleep(INTERVALO_TG)

def lote_vacio():
    return {"g": 0, "p": 0, "ctl_g": 0, "ctl_p": 0, "win_ajust": 0, "filas": []}

def acum_vacio():
    return {"g": 0, "p": 0, "ctl_g": 0, "ctl_p": 0, "win_ajust": 0, "lotes": 0}

lotes = {k: lote_vacio() for k in COMBOS}
acum = {k: acum_vacio() for k in COMBOS}
bloqueos = {}
tareas_audit = set()
estado_sucio = False
PUNTO = PUNTO_EQUILIBRIO / 100.0
demo_stats = {"abiertas": 0, "ganadas": 0, "perdidas": 0}

def marcar_sucio():
    global estado_sucio
    estado_sucio = True

def _k(key):
    return f"{key[0]}|{key[1]}"

def guardar_estado():
    global estado_sucio
    try:
        payload = {"version": VERSION_ESTRATEGIA, "guardado": datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"),
                   "acum": {_k(k): v for k, v in acum.items()}, "lotes": {_k(k): v for k, v in lotes.items() if v["filas"]},
                   "demo_stats": demo_stats}
        tmp = ESTADO_ARCH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp, ESTADO_ARCH)
        estado_sucio = False
    except Exception as e:
        print("No se pudo guardar el estado:", e)

def cargar_estado():
    try:
        with open(ESTADO_ARCH, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return False
    except Exception as e:
        print("Estado ilegible, se conserva copia .bad y se empieza vacio:", e)
        try:
            os.replace(ESTADO_ARCH, ESTADO_ARCH + ".bad")
        except Exception:
            pass
        return False
    for nombre, destino, base in (("acum", acum, acum_vacio), ("lotes", lotes, lote_vacio)):
        for ks, v in data.get(nombre, {}).items():
            try:
                sid, dur = ks.rsplit("|", 1)
                key = (sid, int(dur))
            except Exception:
                continue
            if key in destino:
                nuevo = base()
                nuevo.update({kk: vv for kk, vv in v.items() if kk in nuevo})
                destino[key] = nuevo
    if "demo_stats" in data and isinstance(data["demo_stats"], dict):
        demo_stats.update({k: v for k, v in data["demo_stats"].items() if k in demo_stats})
    total = sum(v["g"] + v["p"] for v in acum.values())
    print(f"Estado restaurado: {total} resultados acumulados.")
    return True

def _git_push():
    try:
        def git(*a):
            return subprocess.run(["git", *a], capture_output=True, text=True, timeout=90)
        git("config", "user.name", "radar-bot")
        git("config", "user.email", "radar-bot@https://github.com")
        git("add", ESTADO_ARCH, RESULTADOS_CSV)
        r = git("commit", "-m", "estado v15_real " + datetime.now(TZ).strftime("%d/%m %H:%M"))
        if r.returncode != 0:
            return
        git("pull", "--rebase", "--autostash")
        r = git("push")
        if r.returncode != 0:
            print("git push fallo:", r.stderr[-200:])
    except Exception as e:
        print("Error subiendo el estado:", e)

async def tarea_persistencia():
    ultimo_push = time.time()
    while True:
        await asyncio.sleep(20)
        if estado_sucio:
            guardar_estado()
        if EN_GITHUB and time.time() - ultimo_push >= PUSH_CADA_SEG:
            ultimo_push = time.time()
            await asyncio.to_thread(_git_push)

def hora(ts):
    return datetime.fromtimestamp(ts, TZ).strftime("%d/%m %H:%M:%S")

def calcular_z(g, total, p0):
    if total == 0:
        return 0.0
    se = math.sqrt(p0 * (1 - p0) / total)
    return ((g / total) - p0) / se if se > 0 else 0.0

def franja_horaria(ts):
    h = datetime.fromtimestamp(ts, TZ).hour
    return "00-06h" if h < 6 else "06-12h" if h < 12 else "12-18h" if h < 18 else "18-24h"

def _csv_agregar(sid, dur, fila, inds):
    try:
        nuevo = not os.path.exists(RESULTADOS_CSV)
        with open(RESULTADOS_CSV, "a", encoding="utf-8") as f:
            if nuevo:
                f.write("entrada,salida,activo,categoria,dir,set,familia,duracion,pts,req,res,pips,ctl,rsi,adx,indicadores\n")
            f.write(",".join(str(x) for x in (
                hora(fila["te"]), hora(fila["ts"]), fila["a"], categoria_activo(fila["a"]), fila["d"], sid,
                SETS[sid]["familia"], fmt_duracion(dur), fila["pts"], fila["req"], fila["res"], fila["mov"],
                fila["ctl"], fila["rsi"], fila["adx"], inds.replace(",", ";"))) + "\n")
    except Exception as e:
        print("No se pudo escribir el CSV:", e)

def _linea(fila, sid, dur):
    return (f"{hora(fila['te'])} {hora(fila['ts'])} {fila['a']:<10} {fila['d']} {sid:<7} "
            f"{fmt_duracion(dur):<6} {fila['pts']:<4} {fila['req']:<4} {fila['res']} {fila['mov']:+6.1f} "
            f"{fila['ctl']} {fila['rsi']:4.1f} {fila['adx']:4.1f}")

ENCABEZADO = ("INICIO         FIN            ACTIVO     DIR SET     DUR    PTS  REQ  RES   PIPS CTL  RSI  ADX")

def registrar_resultado(sid, dur, activo, direc, ts_ent, ts_sal, pts_txt, req_txt, res, mov, res_ctl, rsi_v, adx_v, inds, con_orden_demo=False):
    if res == "EMP":
        return
    key = (sid, dur)
    lt, ac = lotes[key], acum[key]
    for tabla in (lt, ac):
        if res == "WIN":
            tabla["g"] += 1
            if mov <= 2.5:
                tabla["win_ajust"] += 1
        else:
            tabla["p"] += 1
        if res_ctl == "WIN":
            tabla["ctl_g"] += 1
        elif res_ctl == "LOS":
            tabla["ctl_p"] += 1
    if con_orden_demo:
        if res == "WIN":
            demo_stats["ganadas"] += 1
        else:
            demo_stats["perdidas"] += 1
    fila = {"te": int(ts_ent), "ts": int(ts_sal), "a": activo, "d": direc[:3], "res": res,
            "mov": round(float(mov), 1), "ctl": res_ctl, "rsi": round(float(rsi_v), 1),
            "adx": round(float(adx_v), 1), "pts": pts_txt, "req": req_txt}
    lt["filas"].append(fila)
    _csv_agregar(sid, dur, fila, inds)
    marcar_sucio()
    if lt["g"] + lt["p"] >= LOTE:
        reportar_lote(key)

def _porc(g, t):
    return f"{g}/{t} ({100 * g / t:.0f}%)" if t else "-"

def reportar_lote(key):
    sid, dur = key
    s = SETS[sid]
    lt, ac = lotes[key], acum[key]
    tot = lt["g"] + lt["p"]
    ctl_tot = lt["ctl_g"] + lt["ctl_p"]
    a_tot = ac["g"] + ac["p"]
    z = calcular_z(lt["g"], tot, PUNTO)
    z_ac = calcular_z(ac["g"], a_tot, PUNTO)
    por_dir, por_fr, por_pts, por_cat = {}, {}, {}, {}
    for f in lt["filas"]:
        for dic, clave in ((por_dir, f["d"]), (por_fr, franja_horaria(f["te"])),
                           (por_pts, f["pts"]), (por_cat, categoria_activo(f["a"]))):
            dic.setdefault(clave, [0, 0])[0 if f["res"] == "WIN" else 1] += 1
    def resumen(dic):
        return " | ".join(f"{k}: {_porc(v[0], v[0] + v[1])}" for k, v in sorted(dic.items()))
    enviar(
        f"📊 <b>TABLA {html.escape(sid)} · {s['familia']} {fmt_duracion(dur)}</b> ({VERSION_ESTRATEGIA})\n"
        f"Estrategia: {html.escape(s['desc'])}\n"
        f"Lote: <b>{lt['g']}G / {lt['p']}P ({100 * lt['g'] / tot:.1f}%)</b> | Azar: "
        f"{(100 * lt['ctl_g'] / ctl_tot) if ctl_tot else 0:.1f}% | Z vs equilibrio: {z:+.2f}\n"
        f"Ganadas &lt;= 2.5 pips: {lt['win_ajust']} | Holgadas: {lt['g'] - lt['win_ajust']}\n"
        f"Acumulado {sid} {fmt_duracion(dur)}: <b>{ac['g']}/{a_tot} ({100 * ac['g'] / a_tot:.1f}%)</b> "
        f"| Equilibrio {PUNTO_EQUILIBRIO}% | Z {z_ac:+.2f} | Lotes: {ac['lotes'] + 1}\n"
        f"Por mercado: {resumen(por_cat)}\n"
        f"Por dirección: {resumen(por_dir)} | Por PTS: {resumen(por_pts)}\n"
        f"Por horario: {resumen(por_fr)}"
    )
    filas = [html.escape(_linea(f, sid, dur)) for f in lt["filas"]]
    enviar("<pre>" + ENCABEZADO + "\n" + "\n".join(filas) + "</pre>")
    ac["lotes"] += 1
    lotes[key] = lote_vacio()
    marcar_sucio()

def texto_matriz():
    bloques = []
    titulos = {"TEND": "TEND", "REV": "REV", "TREND": "TREND", "NEW": "NUEVOS N1-N4"}
    for fam in ("TEND", "REV", "TREND", "NEW"):
        sids = [sid for sid, s in SETS.items() if s["familia"] == fam]
        if not sids:
            continue
        durs = DURS[fam]
        lineas = ["SET".ljust(8) + "".join(fmt_duracion(d).rjust(13) for d in durs)]
        for sid in sids:
            celdas = []
            for d in durs:
                ac = acum[(sid, d)]
                t = ac["g"] + ac["p"]
                if t == 0:
                    celdas.append("-".rjust(13))
                    continue
                pct = 100 * ac["g"] / t
                marca = "▲" if (t >= 30 and pct >= PUNTO_EQUILIBRIO) else " "
                celdas.append(f"{ac['g']}/{t} {pct:.0f}%{marca}".rjust(13))
            lineas.append(sid.ljust(8) + "".join(celdas))
        bloques.append(f"📈 <b>MATRIZ {titulos[fam]}</b> (ganadas/total %) | equilibrio {PUNTO_EQUILIBRIO}% | "
                       f"▲ = sobre equilibrio con 30+ señales\n<pre>" + html.escape("\n".join(lineas)) + "</pre>")
    return bloques

def enviar_matriz():
    for b in texto_matriz():
        enviar(b)

# --------------------------- AUDITORIA POR PRECIO ------------------------
async def auditar_multi(api, sid, activo, direc, pts_txt, req_txt, inds, precio, ts_ent, rsi_v, adx_v, durs_con_demo):
    pip = pip_de(activo)
    dir_ctl = "COMPRA" if os.urandom(1)[0] % 2 == 0 else "VENTA"
    for dur in DURS[SETS[sid]["familia"]]:
        try:
            espera = ts_ent + dur - time.time()
            if espera > 0:
                await asyncio.sleep(espera)
            ts_sal = time.time()
            pf = await precio_actual(api, activo)
            mov = (pf - precio) / pip * (1 if direc == "COMPRA" else -1)
            mov_ctl = (pf - precio) / pip * (1 if dir_ctl == "COMPRA" else -1)
            res = "EMP" if abs(mov) < 1e-9 else ("WIN" if mov > 0 else "LOS")
            res_ctl = "WIN" if mov_ctl > 0 else ("LOS" if mov_ctl < 0 else "EMP")
            registrar_resultado(sid, dur, activo, direc, ts_ent, ts_sal, pts_txt, req_txt, res, mov, res_ctl,
                                rsi_v, adx_v, inds, con_orden_demo=(dur in durs_con_demo))
        except Exception as e:
            print(f"Error auditando {activo} [{sid} {dur}]: {e}")

def lanzar_audit(coro):
    t = asyncio.create_task(coro)
    tareas_audit.add(t)
    t.add_done_callback(tareas_audit.discard)

def set_disponible(activo, sid):
    return bloqueos.get((activo, sid), 0.0) <= time.time()

# --------------------------- ORDENES DEMO ($1.00 SIN TOPES) --------------
def ssid_es_demo():
    return ('"isDemo":1' in SSID) or ('"isDemo": 1' in SSID)

async def abrir_demo(api, activo, direc, dur):
    if not ssid_es_demo():
        print("Orden demo bloqueada: el SSID no es de cuenta demo.")
        return False
    try:
        if direc == "COMPRA":
            await asyncio.wait_for(api.buy(activo, MONTO_DEMO, int(dur)), 10)
        else:
            await asyncio.wait_for(api.sell(activo, MONTO_DEMO, int(dur)), 10)
        demo_stats["abiertas"] += 1
        marcar_sucio()
        return True
    except Exception as e:
        print(f"Error abriendo orden demo {activo} {dur}: {str(e)[:80]}")
        return False

# --------------------------------- BUCLE ---------------------------------
async def procesar_minuto(api, dt_perth):
    ahora = time.time()
    for activo in TODOS_ACTIVOS:
        await asyncio.sleep(0)
        if activo in activos_invalidos:
            continue
        if not mercado_abierto(dt_perth, activo):
            continue
        pay = payouts_cache.get(activo, 0)
        if pay < PAYOUT_MIN:
            continue
        df1 = obtener_df_m1(activo, True)
        if df1.empty or ahora - df1["time"].iloc[-1] > 150:
            continue
        c = calcular_indicadores(activo, df1, obtener_df_m5_cerradas(activo), obtener_df_m15_cerradas(activo))
        if c is None:
            continue
        senales = [s for s in evaluar_sets(c, dt_perth.hour) if set_disponible(activo, s[0])]
        if not senales:
            continue
        precio = await precio_actual(api, activo)
        ts = int(time.time())
        grupos = {}
        ordenes_ejecutadas = []
        for sid, direc, pts, max_pts, req, inds in senales:
            bloqueos[(activo, sid)] = time.time() + LOCK_SEG
            durs_con_demo = set()
            if ABRIR_ORDENES_DEMO:
                for dur in DURS[SETS[sid]["familia"]]:
                    if (sid, dur) in ORDENES_DEMO_COMBOS:
                        ok = await abrir_demo(api, activo, direc, dur)
                        if ok:
                            durs_con_demo.add(dur)
                            ordenes_ejecutadas.append(f"{sid} {fmt_duracion(dur)}")
            lanzar_audit(auditar_multi(api, sid, activo, direc, f"{pts}/{max_pts}", f"{req}/{max_pts}",
                                       inds, precio, ts, c["rsi"], c["adx5"], durs_con_demo))
            grupos.setdefault(direc, []).append(f"{sid} {pts}/{max_pts}")
        if MENSAJE_ENTRADA:
            cat = categoria_activo(activo)
            demo_badge = f" | 💰 DEMO $1: {', '.join(ordenes_ejecutadas)}" if ordenes_ejecutadas else ""
            for direc, lista in grupos.items():
                enviar(f"📡 <b>[{cat}] {html.escape(activo)} {direc}</b> {datetime.fromtimestamp(ts, TZ).strftime('%H:%M:%S')} "
                       f"| RSI {c['rsi']:.1f} | ADX(5m) {c['adx5']:.1f} | Payout {pay}%\n"
                       f"Sets: {html.escape(', '.join(lista))}{html.escape(demo_badge)}")

async def main():
    global cola_tg
    if PocketOptionAsync is None:
        print("Falta instalar BinaryOptionsToolsV2.")
        return
    if "PEGA_AQUI" in SSID:
        print("Falta el SSID (variable PO_SSID o editar el script).")
        return
    cola_tg = asyncio.Queue()
    asyncio.create_task(tarea_telegram())
    restaurado = cargar_estado()

    api = PocketOptionAsync(SSID)
    await asyncio.sleep(5)
    try:
        bal = await asyncio.wait_for(api.balance(), 30)
        if not EN_GITHUB:
            print("Balance:", bal)
    except Exception as e:
        enviar("⚠️ No pude conectar con Pocket Option. Posible SSID caducado.\n"
               f"Detalle: {html.escape(str(e)[:150])}")
        await cola_tg.join()
        return

    await asyncio.gather(*(descargar_historial_inicial(api, a) for a in TODOS_ACTIVOS))
    asyncio.create_task(tarea_actualizar_payouts(api))
    asyncio.create_task(tarea_persistencia())
    validos = [a for a in TODOS_ACTIVOS if a not in activos_invalidos]
    for a in validos:
        asyncio.create_task(escuchar_activo(api, a))

    if ABRIR_ORDENES_DEMO:
        modo_txt = (f"ORDENES DEMO $1.00 SIN TOPES ({len(ORDENES_DEMO_COMBOS)} combos activos)"
                    if ssid_es_demo() else "⛔ SSID no es demo: SOLO simulacion por precio")
    else:
        modo_txt = "SIMULACION por precio (sin ordenes)"
    total_prev = sum(v["g"] + v["p"] for v in acum.values())
    enviar(f"🤖 <b>Radar {VERSION_ESTRATEGIA} activo</b> | {modo_txt}\n"
           f"• Sets activos: <b>{len(SETS)}</b> | Tablas: <b>{len(COMBOS)}</b> | Lote: {LOTE}\n"
           f"• Activos reales válidos en broker: <b>{len(validos)}/{len(TODOS_ACTIVOS)}</b> (0% OTC)\n"
           f"• Resultados restaurados: <b>{total_prev}</b>" + ("" if restaurado else " (arranque limpio)") + "\n"
           f"• Payout mín: {PAYOUT_MIN}% | Equilibrio: {PUNTO_EQUILIBRIO}%")
    await asyncio.sleep(30)
    enviar_matriz()

    inicio = time.time()
    ultima_matriz = time.time()
    hechos = set()
    entradas_activas = True
    while True:
        try:
            ahora = time.time()
            if EN_GITHUB:
                if ahora - inicio > MAX_RUN_SEG:
                    break
                if ahora - inicio > MAX_RUN_SEG - CIERRE_ENTRADAS_SEG:
                    if entradas_activas:
                        entradas_activas = False
                        enviar("⏳ Cierre de turno: no se abren señales nuevas, se terminan las que están en curso.")
                    if not tareas_audit:
                        break
            dt_perth = datetime.fromtimestamp(ahora, TZ)
            seg, minuto = int(ahora) % 60, int(ahora) // 60
            if ahora - ultima_matriz >= MATRIZ_CADA_SEG:
                ultima_matriz = ahora
                enviar_matriz()
            if entradas_activas and 2 <= seg <= 5 and ("ent", minuto) not in hechos:
                hechos.add(("ent", minuto))
                await procesar_minuto(api, dt_perth)
            if len(hechos) > 20:
                hechos = {h for h in hechos if h[1] >= minuto - 2}
        except Exception as e:
            print("Error en el ciclo:", e)
            await asyncio.sleep(5)
        await asyncio.sleep(0.25)

    guardar_estado()
    enviar_matriz()
    enviar("🔚 Sesión terminada (relevo 6h). Estado guardado; el siguiente turno continúa desde aquí.")
    try:
        await asyncio.wait_for(cola_tg.join(), 180)
    except Exception:
        pass
    if EN_GITHUB:
        await asyncio.to_thread(_git_push)

if __name__ == "__main__":
    asyncio.run(main())
