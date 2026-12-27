,n
# -*- coding: utf-8 -*-
"""
Radar v15_regulado_demo -> MERCADO REAL MULTI-ACTIVO + SELECTOR ADX + EJECUCION CONTINUA EN DEMO

ACTIVOS CUBIERTOS (0% OTC, autodescubrimiento seguro de simbolos validos en Pocket Option):
  - Divisas reguladas (21 pares mayores y cruces)
  - Criptomonedas reales (BTC, ETH, SOL, XRP, LTC, ADA, DOT, DOGE, AVAX, LINK, BNB, MATIC)
  - Materias primas (Oro XAUUSD, Plata XAGUSD, Platino, Petroleo WTI / Brent, Gas Natural)
  - Empresas e Indices (AAPL, MSFT, NVDA, TSLA, AMZN, GOOGL, META, NFLX, AMD, INTC, BA, JPM, etc.)

REGLAS DE ENTRADA (mismas reglas v14 + filtro de regimen por ADX):
  - RANGO (ADX < 26)     : N1 (5m), RV-M5 (5m), N4 (2m)
  - TENDENCIA (ADX >= 26): N2 (10m, 15m) [Retroceso Fibonacci 38.2%-61.8%]
  - Pausa automatica     : 10:00 - 14:30 AWST (zona muerta previa a Londres)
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
VERSION_ESTRATEGIA = "v15_regulado_demo"
DIR_DATOS = os.environ.get("RADAR_DIR", ".")
ESTADO_ARCH = os.path.join(DIR_DATOS, "estado_v15.json")
RESULTADOS_CSV = os.path.join(DIR_DATOS, "resultados_v15.csv")

SSID = (os.environ.get("PO_SSID") or r'PEGA_AQUI_TU_SSID').strip()
_m = re.search(r"\d{8,12}:[A-Za-z0-9_-]{35}", os.environ.get("TELEGRAM_TOKEN", ""))
TOKEN = _m.group(0) if _m else "".join(os.environ.get("TELEGRAM_TOKEN", "").split())
CHAT_ID = "".join(os.environ.get("TELEGRAM_CHAT_ID", "").split())

# ------------------- EJECUCION CONTINUA EN CUENTA DEMO -------------------
ABRIR_ORDENES_DEMO = True
MONTO_DEMO = 1.0                  # importe fijo por operacion en cuenta demo ($1.00)
ORDENES_DEMO_COMBOS = {
    ("N1", 300),                  # N1 en 5m
    ("RV-M5", 300),               # RV-M5 en 5m
    ("N4", 120),                  # N4 en 2m
    ("N2", 600),                  # N2 en 10m
    ("N2", 900),                  # N2 en 15m
}

# ----------------------- UNIVERSO MULTI-ACTIVO REAL ----------------------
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

# 0% OTC: el bot filtra automaticamente los simbolos que el servidor tenga activos
TODOS_ACTIVOS = DIVISAS_REALES + CRIPTOS_REALES + MATERIAS_PRIMAS + EMPRESAS_INDICES

TZ = ZoneInfo("Australia/Perth")
PAYOUT_MIN = 80                   # umbral minimo de rentabilidad para abrir senal/orden
PUNTO_EQUILIBRIO = round(100 / (1 + PAYOUT_MIN / 100), 1)   # 55.6% para payout 80%
LOCK_SEG = 300                    # 5 min minimo entre senales del mismo (activo, set)
LOTE = 10
MENSAJE_ENTRADA = True
MATRIZ_CADA_SEG = 3600
INTERVALO_TG = 1.5
PUSH_CADA_SEG = 600

# Umbrales del Selector de Regimen por ADX
ADX_MAX_RANGO = 26.0              # N1, RV-M5 y N4 solo disparan con ADX < 26
ADX_MIN_TENDENCIA = 26.0          # N2 solo dispara con ADX >= 26

# Filtro horario (AWST Perth): bloquea 10:00 - 14:30 AWST (zona muerta pre-Londres)
BLOQUEAR_ZONA_MUERTA = True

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

DURS_POR_SET = {
    "N1": (300,),                 # 5m
    "RV-M5": (300,),              # 5m
    "N4": (120,),                 # 2m
    "N2": (600, 900),             # 10m y 15m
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
    if activo in MATERIAS_PRIMAS:
        return 0.01
    if activo in EMPRESAS_INDICES:
        return 0.01
    return 0.01 if "JPY" in activo else 0.0001


def fmt_duracion(seg):
    m, s = divmod(int(seg), 60)
    return f"{m}m{s:02d}s" if s else f"{m}m"


def horario_permitido(dt_perth, activo):
    # Criptos operan 24/7; divisas/materias/empresas respetan cierre de fin de semana
    if activo not in CRIPTOS_REALES and dt_perth.weekday() >= 5:
        return False
    if BLOQUEAR_ZONA_MUERTA:
        minutos_dia = dt_perth.hour * 60 + dt_perth.minute
        if 600 <= minutos_dia < 870:  # 10:00 a 14:30 AWST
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

    c1, c2 = c.iloc[-1], c.iloc[-2]
    o1, o2 = o.iloc[-1], o.iloc[-2]
    h1, l1 = h.iloc[-1], l.iloc[-1]
    rango1 = max(h1 - l1, 1e-9)
    cuerpo1, cuerpo2 = abs(c1 - o1), abs(c2 - o2)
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

    tend5_alc = tend5_baj = tend15_alc = tend15_baj = False
    if len(df5) >= 52:
        e20, e50 = float(ema(df5["close"], 20).iloc[-1]), float(ema(df5["close"], 50).iloc[-1])
        tend5_alc, tend5_baj = bool(e20 > e50), bool(e20 < e50)
    if len(df15) >= 52:
        e20, e50 = float(ema(df15["close"], 20).iloc[-1]), float(ema(df15["close"], 50).iloc[-1])
        tend15_alc, tend15_baj = bool(e20 > e50), bool(e20 < e50)

    en_piso5, en_techo5, _, _ = consultar_muro(sr_m5_cache, activo, c1, 0.45, 2)
    en_piso15_50, en_techo15_50, _, _ = consultar_muro(sr_m15_cache, activo, c1, 0.50, 1)

    fib_up_ok, fib_dn_ok, fib_ratio = info_fibo(df5, c1)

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
        "prev_verdes": prev_verdes, "prev_rojas": prev_rojas,
        "cascada_baj": bool(cascada_baj), "cascada_alc": bool(cascada_alc),
        "pos_canal60": float(pos_canal60),
        "tend5_alc": tend5_alc, "tend5_baj": tend5_baj, "tend15_alc": tend15_alc, "tend15_baj": tend15_baj,
        "en_piso5": en_piso5, "en_techo5": en_techo5,
        "en_piso15_50": en_piso15_50, "en_techo15_50": en_techo15_50,
        "fib_up_ok": bool(fib_up_ok), "fib_dn_ok": bool(fib_dn_ok), "fib_ratio": float(fib_ratio),
        "toca_bb_low": toca_bb_low, "toca_bb_up": toca_bb_up,
        "hammer": hammer, "star": star, "engulf_alc": engulf_alc, "engulf_baj": engulf_baj,
        "rsi": float(rsi_s.iloc[-1]), "rsi_prev": float(rsi_s.iloc[-2]),
        "macd_hist": float(mh.iloc[-1]), "macd_hist_prev": float(mh.iloc[-2]),
        "k": float(k.iloc[-1]), "k_prev": float(k.iloc[-2]), "d": float(d.iloc[-1]),
        "adx5": float(adx5_s.iloc[-1]),
    }
    if any(isinstance(v, float) and math.isnan(v) for v in out.values()):
        return None
    return out


# ============================ SETS DE PARAMETROS ===========================
def set_rv_m5(c, hora):
    out = []
    if c["adx5"] >= ADX_MAX_RANGO:
        return out
    muro_techo = c["en_techo5"] or c["pos_canal60"] >= 0.80
    muro_piso = c["en_piso5"] or c["pos_canal60"] <= 0.20
    z_techo, z_piso = c["pos_canal60"] >= 0.75, c["pos_canal60"] <= 0.25
    pts_min = 3 if (18 <= hora < 24) else 2

    if (c["close"] < c["open"] and c["prev_verdes"] >= 2 and muro_techo and z_techo
            and (c["rsi"] >= 67.0 or c["rsi_prev"] >= 67.0)):
        crit = [("CUERPO", c["cuerpo1"] >= c["cuerpo2"] * 0.60),
                ("MECHA_SUP", c["mecha_sup"] >= c["rango1"] * 0.18),
                ("RSI_GIRO", c["rsi"] < c["rsi_prev"])]
        act = [n for n, ok in crit if ok]
        if len(act) >= pts_min:
            out.append(("VENTA", len(act), 3, pts_min, "RVM5_TECHO+" + ",".join(act)))

    if (c["close"] > c["open"] and c["prev_rojas"] >= 2 and muro_piso and z_piso
            and (c["rsi"] <= 33.0 or c["rsi_prev"] <= 33.0)):
        crit = [("CUERPO", c["cuerpo1"] >= c["cuerpo2"] * 0.60),
                ("MECHA_INF", c["mecha_inf"] >= c["rango1"] * 0.18),
                ("RSI_GIRO", c["rsi"] > c["rsi_prev"])]
        act = [n for n, ok in crit if ok]
        if len(act) >= pts_min:
            out.append(("COMPRA", len(act), 3, pts_min, "RVM5_PISO+" + ",".join(act)))
    return out


def set_n1(c, hora):
    out = []
    if c["adx5"] >= ADX_MAX_RANGO:
        return out
    if (not c["cascada_baj"]) and c["toca_bb_low"] and (c["hammer"] or c["engulf_alc"]):
        crit = [("BB_TOQUE", True), ("RECHAZO", True),
                ("RSI_BAJO", c["rsi"] <= 35.0 or c["rsi_prev"] <= 30.0),
                ("STOCH_GIRO", c["k"] <= 30 and c["k"] > c["k_prev"]),
                ("ADX_RANGO", c["adx5"] < ADX_MAX_RANGO),
                ("MURO", c["en_piso5"] or c["pos_canal60"] <= 0.25)]
        act = [n for n, ok in crit if ok]
        if len(act) >= 4:
            out.append(("COMPRA", len(act), 6, 4, "N1_BB_UP+" + ",".join(act)))

    if (not c["cascada_alc"]) and c["toca_bb_up"] and (c["star"] or c["engulf_baj"]):
        crit = [("BB_TOQUE", True), ("RECHAZO", True),
                ("RSI_ALTO", c["rsi"] >= 65.0 or c["rsi_prev"] >= 70.0),
                ("STOCH_GIRO", c["k"] >= 70 and c["k"] < c["k_prev"]),
                ("ADX_RANGO", c["adx5"] < ADX_MAX_RANGO),
                ("MURO", c["en_techo5"] or c["pos_canal60"] >= 0.75)]
        act = [n for n, ok in crit if ok]
        if len(act) >= 4:
            out.append(("VENTA", len(act), 6, 4, "N1_BB_DN+" + ",".join(act)))
    return out


def set_n4(c, hora):
    out = []
    if c["adx5"] >= ADX_MAX_RANGO:
        return out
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


def set_n2(c, hora):
    out = []
    if c["adx5"] < ADX_MIN_TENDENCIA:
        return out
    if c["fib_up_ok"] and c["close"] > c["open"] and c["prev_rojas"] >= 1:
        crit = [("FIBO", True), ("CONF", True), ("TEND_M5", c["tend5_alc"]), ("TEND_M15", c["tend15_alc"]),
                ("RSI_ZONA", 35.0 <= c["rsi"] <= 58.0), ("MACD+", c["macd_hist"] > c["macd_hist_prev"]),
                ("STOCH+", c["k"] > c["d"] and c["k"] <= 70)]
        act = [n for n, ok in crit if ok]
        if len(act) >= 5:
            out.append(("COMPRA", len(act), 7, 5, f"N2_FIB_UP({c['fib_ratio']:.2f})+" + ",".join(act)))

    if c["fib_dn_ok"] and c["close"] < c["open"] and c["prev_verdes"] >= 1:
        crit = [("FIBO", True), ("CONF", True), ("TEND_M5", c["tend5_baj"]), ("TEND_M15", c["tend15_baj"]),
                ("RSI_ZONA", 42.0 <= c["rsi"] <= 65.0), ("MACD-", c["macd_hist"] < c["macd_hist_prev"]),
                ("STOCH-", c["k"] < c["d"] and c["k"] >= 30)]
        act = [n for n, ok in crit if ok]
        if len(act) >= 5:
            out.append(("VENTA", len(act), 7, 5, f"N2_FIB_DN({c['fib_ratio']:.2f})+" + ",".join(act)))
    return out


# ------------------------------ REGISTRO ----------------------------------
SETS = {}


def registrar_set(sid, familia, fn, desc):
    SETS[sid] = {"familia": familia, "fn": fn, "desc": desc}


registrar_set("N1", "RANGO", set_n1, "N1 FILTRADO (ADX<26): Bollinger(20,2) + rechazo + RSI/Stoch, 4/6 [5m]")
registrar_set("RV-M5", "RANGO", set_rv_m5, "RV-M5 FILTRADO (ADX<26): muro M5 0.45 o canal, 2/3 (3/3 18-24h) [5m]")
registrar_set("N4", "RANGO", set_n4, "N4 FILTRADO (ADX<26): S/R M15-M5 + rechazo + giro Stoch, 5/7 [2m]")
registrar_set("N2", "TENDENCIA", set_n2, "N2 FILTRADO (ADX>=26): retroceso Fibonacci 38-62% a favor tendencia, 5/7 [10m/15m]")

COMBOS = [(sid, dur) for sid in SETS for dur in DURS_POR_SET[sid]]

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
# ------------------------------- TELEGRAM --------------------------------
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
            req = urllib.request.Request(url, data=urllib.parse.urlencode(datos).encode(),
                                         headers={"Connection": "close"})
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


# ---------------------- ESTADO, TABLAS Y PERSISTENCIA --------------------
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
        payload = {
            "version": VERSION_ESTRATEGIA,
            "guardado": datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"),
            "acum": {_k(k): v for k, v in acum.items()},
            "lotes": {_k(k): v for k, v in lotes.items() if v["filas"]},
            "demo_stats": demo_stats,
        }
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
        r = git("commit", "-m", "estado v15 " + datetime.now(TZ).strftime("%d/%m %H:%M"))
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
                f.write("entrada,salida,activo,categoria,dir,set,regimen,duracion,pts,req,res,pips,ctl,rsi,adx,indicadores\n")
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
    lineas = ["SET (DUR)".ljust(14) + "REGIMEN".ljust(11) + "ACIERTO".rjust(14) + "Z-SCORE".rjust(10)]
    for sid, dur in COMBOS:
        ac = acum[(sid, dur)]
        t = ac["g"] + ac["p"]
        etq = f"{sid} {fmt_duracion(dur)}".ljust(14)
        reg = SETS[sid]["familia"].ljust(11)
        if t == 0:
            lineas.append(etq + reg + "-".rjust(14) + "-".rjust(10))
            continue
        pct = 100 * ac["g"] / t
        z_ac = calcular_z(ac["g"], t, PUNTO)
        marca = "▲" if (t >= 20 and pct >= PUNTO_EQUILIBRIO) else " "
        lineas.append(etq + reg + f"{ac['g']}/{t} {pct:.1f}%{marca}".rjust(14) + f"{z_ac:+.2f}".rjust(10))
    demo_tot = demo_stats["ganadas"] + demo_stats["perdidas"]
    demo_txt = (f"DEMO: {demo_stats['ganadas']}G/{demo_stats['perdidas']}P "
                f"({100 * demo_stats['ganadas'] / demo_tot:.1f}%)" if demo_tot else f"DEMO: {demo_stats['abiertas']} abiertas")
    return [f"📈 <b>RESUMEN {VERSION_ESTRATEGIA}</b> | equilibrio {PUNTO_EQUILIBRIO}% | {demo_txt}\n<pre>"
            + html.escape("\n".join(lineas)) + "</pre>"]


def enviar_matriz():
    for b in texto_matriz():
        enviar(b)


# --------------------------- AUDITORIA POR PRECIO ------------------------
async def auditar_multi(api, sid, activo, direc, pts_txt, req_txt, inds, precio, ts_ent, rsi_v, adx_v, durs_con_demo):
    pip = pip_de(activo)
    dir_ctl = "COMPRA" if os.urandom(1)[0] % 2 == 0 else "VENTA"
    for dur in DURS_POR_SET[sid]:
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


# --------------------------- ORDENES DEMO --------------------------------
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
        if not horario_permitido(dt_perth, activo):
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
                for dur in DURS_POR_SET[sid]:
                    if (sid, dur) in ORDENES_DEMO_COMBOS:
                        ok = await abrir_demo(api, activo, direc, dur)
                        if ok:
                            durs_con_demo.add(dur)
                            ordenes_ejecutadas.append(f"{sid} {fmt_duracion(dur)}")
            lanzar_audit(auditar_multi(api, sid, activo, direc, f"{pts}/{max_pts}", f"{req}/{max_pts}",
                                       inds, precio, ts, c["rsi"], c["adx5"], durs_con_demo))
            grupos.setdefault(direc, []).append(f"{sid} {pts}/{max_pts}")
        if MENSAJE_ENTRADA:
            regimen_txt = "RANGO" if c["adx5"] < ADX_MAX_RANGO else "TENDENCIA"
            cat = categoria_activo(activo)
            demo_badge = f" | 💰 DEMO: {', '.join(ordenes_ejecutadas)}" if ordenes_ejecutadas else ""
            for direc, lista in grupos.items():
                enviar(f"📡 <b>[{cat}] {html.escape(activo)} {direc}</b> {datetime.fromtimestamp(ts, TZ).strftime('%H:%M:%S')} "
                       f"| {regimen_txt} ADX {c['adx5']:.1f} | RSI {c['rsi']:.1f} | Payout {pay}%\n"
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
        modo_txt = (f"ORDENES DEMO CONTINUAS (${MONTO_DEMO:.2f}/op en {len(ORDENES_DEMO_COMBOS)} combos)"
                    if ssid_es_demo() else "⛔ SSID no es demo: SOLO simulacion por precio")
    else:
        modo_txt = "SIMULACION por precio (sin ordenes)"
    total_prev = sum(v["g"] + v["p"] for v in acum.values())
    enviar(f"🤖 <b>Radar {VERSION_ESTRATEGIA} activo</b> | {modo_txt}\n"
           f"• Activos reales válidos en broker: <b>{len(validos)}/{len(TODOS_ACTIVOS)}</b> (0% OTC)\n"
           f"• RANGO (ADX&lt;26): N1(5m), RV-M5(5m), N4(2m) | TENDENCIA (ADX&gt;=26): N2(10m,15m)\n"
           f"• Resultados restaurados: <b>{total_prev}</b>" + ("" if restaurado else " (arranque limpio)") + "\n"
           f"• Payout mín: {PAYOUT_MIN}% | Equilibrio: {PUNTO_EQUILIBRIO}% | Pausa diaria: 10:00-14:30 AWST")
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
