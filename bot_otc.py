"""
Bot de alertas OTC (Pocket Option) -> Telegram [v3_sr_24h_z]

- Opera 24 horas diarias (00:00 a 24:00 Perth)
- 15 divisas OTC en tiempo real (stream subscribe_symbol)
- Estrategia TEND (2 y 3 min): min 5/8 pts + ADX 5m >= 35 subiendo + 2-3 velas + espacio libre S/R
- Estrategia REV (5 y 10 min): Contra-tendencia en Soporte/Resistencia + vela de giro real (PTS 1-3)
- Control al azar (CTL), valor Z vs equilibrio (52.1%), analisis por puntaje y por franja horaria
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
VERSION_ESTRATEGIA = "v3_sr_24h_z"     # Resetea tablas a 0 al cambiar de version

SSID = (os.environ.get("PO_SSID") or r'PEGA_AQUI_TU_SSID').strip()
_m = re.search(r"\d{8,12}:[A-Za-z0-9_-]{35}", os.environ.get("TELEGRAM_TOKEN", ""))
TOKEN = _m.group(0) if _m else "".join(os.environ.get("TELEGRAM_TOKEN", "").split())
CHAT_ID = "".join(os.environ.get("TELEGRAM_CHAT_ID", "").split())

PARES = [
    "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "EURJPY",
    "GBPJPY", "GBPAUD", "CHFJPY", "EURGBP", "AUDCAD",
    "AUDJPY", "CADJPY", "USDCAD", "USDCHF", "NZDUSD",
]

TZ = ZoneInfo("Australia/Perth")
HORA_INICIO = 0                   # 24 horas activo
HORA_FIN = 24                     # 24 horas activo
DIAS_ACTIVOS = {0, 1, 2, 3, 4, 5, 6}

TIEMPOS = (2, 3, 5, 10)
MIN_PUNTOS_TEND = 5               # Bajado a 5/8 para mayor volumen de datos
MAX_ALERTAS_MIN = 3               # Hasta 3 alertas por minuto
COOLDOWN_SEG = 480                # 8 min de descanso por par tras operar
HISTORIAL_SEG = 3600
LOTE = 50
ESTADO_ARCH = "estado.json"
PUNTO_EQUILIBRIO = 52.1           # Payout promedio 92% -> equilibrio ~52.1%

# Filtros Tendencia (2 y 3 min)
RSI_COMPRA = (50.0, 68.0)
RSI_VENTA = (32.0, 50.0)
ADX_MIN = 35.0                    # Equilibrio entre volumen y fuerza de tendencia

# Filtros Reversion / Contra-tendencia (5 y 10 min)
RSI_REV_VENTA = 68.0              # Sobrecompra -> espera vela roja de giro
RSI_REV_COMPRA = 32.0             # Sobreventa -> espera vela verde de giro

EN_GITHUB = os.environ.get("GITHUB_ACTIONS") == "true"
MAX_RUN_SEG = 21300               # 5h 55m por sesion continua de GitHub Actions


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


# ------------------------------- DATOS -----------------------------------
velas_vivo = {p: {} for p in PARES}


def a_df(velas):
    df = pd.DataFrame(velas)
    df["dt"] = pd.to_datetime(df["time"], unit="s", utc=True)
    df = df.drop_duplicates("time").sort_values("time").set_index("dt")
    return df[["time", "open", "high", "low", "close"]].astype(float)


async def escuchar_par(api, par):
    try:
        v = await asyncio.wait_for(api.get_candles(f"{par}_otc", 60, HISTORIAL_SEG), 20)
        df = a_df(v)
        if not df.empty and (time.time() - df["time"].iloc[-1] <= 150):
            for _, row in df.iterrows():
                m = int(row["time"])
                velas_vivo[par][m] = {
                    "time": m, "open": row["open"], "high": row["high"],
                    "low": row["low"], "close": row["close"],
                }
    except Exception:
        pass

    while True:
        try:
            stream = await api.subscribe_symbol(f"{par}_otc")
            async for tick in stream:
                precio = float(tick.get("price") or tick.get("close") or tick.get("value"))
                ts = float(tick.get("time") or tick.get("timestamp") or time.time())
                if ts > 1e12:
                    ts /= 1000.0
                m = int(ts) // 60 * 60
                bucket = velas_vivo[par]
                if m not in bucket:
                    bucket[m] = {
                        "time": m, "open": precio, "high": precio,
                        "low": precio, "close": precio,
                    }
                    if len(bucket) > 120:
                        for viejo in sorted(bucket.keys())[:-120]:
                            del bucket[viejo]
                else:
                    v_actual = bucket[m]
                    v_actual["high"] = max(v_actual["high"], precio)
                    v_actual["low"] = min(v_actual["low"], precio)
                    v_actual["close"] = precio
        except Exception as e:
            if "Invalid asset" in str(e):
                print(f"Activo no disponible en Pocket Option: {par}_otc")
                return
            print(f"Reconectando stream {par}: {e}")
            await asyncio.sleep(3)


def obtener_df_vivo(par, cerradas):
    bucket = velas_vivo[par]
    if not bucket:
        return pd.DataFrame()
    df = a_df(list(bucket.values()))
    minuto = int(time.time()) // 60 * 60
    return df[df["time"] < minuto] if cerradas else df[df["time"] <= minuto]


async def precio_actual(api, par):
    """Si el stream lleva mas de 75s sin actualizar, pide precio fresco a la API."""
    bucket = velas_vivo[par]
    if bucket:
        ultimo_m = max(bucket.keys())
        if time.time() - ultimo_m <= 75:
            return float(bucket[ultimo_m]["close"])
    v = await asyncio.wait_for(api.get_candles(f"{par}_otc", 60, 180), 20)
    return float(a_df(v)["close"].iloc[-1])


def calcular(df):
    if len(df) < 35:
        return None
    d5 = df.resample("5min").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}
    ).dropna()
    if len(d5) < 12:
        return None

    c = df["close"]
    o = df["open"]
    h = df["high"]
    l = df["low"]

    mh = macd_hist(c)
    k, d = stoch(h, l, c)
    adx5_s = adx_serie(d5["high"], d5["low"], d5["close"], n=7)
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

    # Velas consecutivas actuales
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

    # Velas previas antes de la vela de giro actual (para detectar reversion tras impulso)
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

    # Soportes y Resistencias de la ultima hora (60 velas de 1m)
    ventana_sr = min(60, len(df))
    resistencia = h.iloc[-ventana_sr:].max()
    soporte = l.iloc[-ventana_sr:].min()
    amplitud_sr = max(resistencia - soporte, 1e-9)
    dist_soporte = (c1 - soporte) / amplitud_sr
    dist_resistencia = (resistencia - c1) / amplitud_sr

    rsi_s = rsi(c)
    sin_vela_gigante = cuerpo1 <= cuerpo_prom * 1.9

    out = {
        "close": c1, "open": o1,
        "c2": c2, "o2": o2,
        "h1": h1, "l1": l1, "h2": h2, "l2": l2,
        "cuerpo1": cuerpo1, "cuerpo2": cuerpo2,
        "mecha_sup": mecha_sup, "mecha_inf": mecha_inf,
        "rango1": rango1,
        "consec_verdes": consec_verdes,
        "consec_rojas": consec_rojas,
        "prev_verdes": prev_verdes,
        "prev_rojas": prev_rojas,
        "dist_soporte": dist_soporte,
        "dist_resistencia": dist_resistencia,
        "sin_vela_gigante": sin_vela_gigante,
        "ema9": ema(c, 9).iloc[-1],
        "ema21": ema(c, 21).iloc[-1],
        "rsi": rsi_s.iloc[-1],
        "rsi_prev": rsi_s.iloc[-2],
        "macd_hist": mh.iloc[-1],
        "macd_hist_prev": mh.iloc[-2],
        "k": k.iloc[-1],
        "d": d.iloc[-1],
        "cci": cci(h, l, c).iloc[-1],
        "adx5": adx5_s.iloc[-1],
        "adx5_prev": adx5_s.iloc[-2],
        "ema10_5m": ema(d5["close"], 10).iloc[-1],
        "bb_up": bb_up.iloc[-1],
        "bb_low": bb_low.iloc[-1],
    }
    if any(pd.isna(v) for v in out.values() if isinstance(v, (int, float))):
        return None
    return out


def evaluar(c):
    """
    Devuelve (modo, direc, pts, max_pts, tiempos_op):
    - TEND (2 y 3 min): min 5/8 pts + ADX >= 35 subiendo + 2-3 velas + espacio libre S/R
    - REV (5 y 10 min): Contra-tendencia en S/R + vela de giro confirmada (PTS de 1 a 3)
    """
    resultados = []

    # --- 1. ESTRATEGIA TENDENCIA (PARA 2 Y 3 MIN) ---
    adx_fuerte = (c["adx5"] >= ADX_MIN) and (c["adx5"] >= c["adx5_prev"])
    rsi_comp_ok = RSI_COMPRA[0] <= c["rsi"] <= RSI_COMPRA[1]
    rsi_vent_ok = RSI_VENTA[0] <= c["rsi"] <= RSI_VENTA[1]

    vela_comp_ok = (
        2 <= c["consec_verdes"] <= 3
        and c["dist_resistencia"] >= 0.18
        and c["mecha_sup"] <= c["rango1"] * 0.35
        and c["sin_vela_gigante"]
        and c["close"] < c["bb_up"]
    )
    vela_vent_ok = (
        2 <= c["consec_rojas"] <= 3
        and c["dist_soporte"] >= 0.18
        and c["mecha_inf"] <= c["rango1"] * 0.35
        and c["sin_vela_gigante"]
        and c["close"] > c["bb_low"]
    )

    if adx_fuerte and rsi_comp_ok and vela_comp_ok:
        pts_c = sum([
            c["close"] > c["ema9"] > c["ema21"],
            rsi_comp_ok,
            c["macd_hist"] > c["macd_hist_prev"],
            c["k"] > c["d"] and 35 <= c["k"] <= 75,
            60 <= c["cci"] <= 130,
            vela_comp_ok,
            adx_fuerte,
            c["close"] > c["ema10_5m"],
        ])
        if pts_c >= MIN_PUNTOS_TEND:
            resultados.append(("TEND", "COMPRA", pts_c, 8, (2, 3)))

    if adx_fuerte and rsi_vent_ok and vela_vent_ok:
        pts_v = sum([
            c["close"] < c["ema9"] < c["ema21"],
            rsi_vent_ok,
            c["macd_hist"] < c["macd_hist_prev"],
            c["k"] < c["d"] and 25 <= c["k"] <= 65,
            -130 <= c["cci"] <= -60,
            vela_vent_ok,
            adx_fuerte,
            c["close"] < c["ema10_5m"],
        ])
        if pts_v >= MIN_PUNTOS_TEND:
            resultados.append(("TEND", "VENTA", pts_v, 8, (2, 3)))

    # --- 2. ESTRATEGIA CONTRA-TENDENCIA / REVERSION CON VELA DE GIRO (5 Y 10 MIN) ---
    giro_bajista = (
        c["close"] < c["open"]
        and c["prev_verdes"] >= 3
        and c["dist_resistencia"] <= 0.22
        and (c["rsi"] >= RSI_REV_VENTA or c["rsi_prev"] >= RSI_REV_VENTA)
        and (c["close"] >= c["bb_up"] or c["h2"] >= c["bb_up"])
    )
    if giro_bajista:
        conf_b = sum([
            c["cuerpo1"] >= c["cuerpo2"] * 0.65,
            c["mecha_sup"] >= c["rango1"] * 0.20,
            c["rsi"] < c["rsi_prev"],
        ])
        resultados.append(("REV", "VENTA", max(1, conf_b), 3, (5, 10)))

    giro_alcista = (
        c["close"] > c["open"]
        and c["prev_rojas"] >= 3
        and c["dist_soporte"] <= 0.22
        and (c["rsi"] <= RSI_REV_COMPRA or c["rsi_prev"] <= RSI_REV_COMPRA)
        and (c["close"] <= c["bb_low"] or c["l2"] <= c["bb_low"])
    )
    if giro_alcista:
        conf_a = sum([
            c["cuerpo1"] >= c["cuerpo2"] * 0.65,
            c["mecha_inf"] >= c["rango1"] * 0.20,
            c["rsi"] > c["rsi_prev"],
        ])
        resultados.append(("REV", "COMPRA", max(1, conf_a), 3, (5, 10)))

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
    try:
        opener.open(urllib.request.Request(url, data=data), timeout=10).read()
    except Exception as e:
        print("Error Telegram:", e)


async def enviar(texto):
    print(texto)
    await asyncio.to_thread(_enviar, texto)


# ------------------------------- ESTADO ----------------------------------
estado = {p: {"ultimo": 0.0, "activo": False} for p in PARES}


def lote_vacio():
    return {"g": 0, "p": 0, "ctl_g": 0, "ctl_p": 0, "filas": []}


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


def pip_de(par):
    return 0.01 if "JPY" in par else 0.0001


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
    encabezado = "INICIO       FIN         PAR     DIR ESTR PTS RES CTL RSI  ADX\n"
    filas = [html.escape(f) for f in lt["filas"]]
    mitad = (len(filas) + 1) // 2
    for trozo in (filas[:mitad], filas[mitad:]):
        if trozo:
            await enviar("<pre>" + encabezado + "\n".join(trozo) + "</pre>")
    lotes[minutos] = lote_vacio()
    guardar_estado()


async def auditar(api, par, modo, direc, pts_txt, tiempos_op, precio, ts_ent, rsi_v, adx_v):
    pip = pip_de(par)
    dir_ctl = "COMPRA" if os.urandom(1)[0] % 2 == 0 else "VENTA"
    try:
        for minutos in tiempos_op:
            espera = ts_ent + minutos * 60 - time.time()
            if espera > 0:
                await asyncio.sleep(espera)
            pf = await precio_actual(api, par)
            mov = (pf - precio) / pip * (1 if direc == "COMPRA" else -1)
            mov_ctl = (pf - precio) / pip * (1 if dir_ctl == "COMPRA" else -1)

            if abs(mov) < 1e-9:
                res, icono = "EMP", "➖"
            elif mov > 0:
                res, icono = "WIN", "✅"
            else:
                res, icono = "LOS", "❌"

            res_ctl = "WIN" if mov_ctl > 0 else ("LOS" if mov_ctl < 0 else "EMP")

            lt = lotes[minutos]
            if res != "EMP":
                lt["g" if res == "WIN" else "p"] += 1
                if res_ctl != "EMP":
                    lt["ctl_g" if res_ctl == "WIN" else "ctl_p"] += 1
                lt["filas"].append(
                    f"{hora(ts_ent)} {hora(time.time())} {par:<7} "
                    f"{direc[:3]} {modo:<4} {pts_txt:<3} {res} {res_ctl} {rsi_v:4.1f} {adx_v:4.1f}"
                )
                guardar_estado()

            tot = lt["g"] + lt["p"]
            pct = 100 * lt["g"] / tot if tot else 0
            ctl_tot = lt["ctl_g"] + lt["ctl_p"]
            ctl_pct = 100 * lt["ctl_g"] / ctl_tot if ctl_tot else 0
            await enviar(
                f"{icono} {html.escape(par)} {direc} [{modo} {pts_txt}] a {minutos} min: {mov:+.1f} pips\n"
                f"Acumulado {minutos} min: {lt['g']}/{tot} ({pct:.1f}%) | Azar: {ctl_pct:.1f}%"
            )
            if tot >= LOTE:
                await reportar_lote(minutos)
    except Exception as e:
        print(f"Error auditando {par}: {e}")
    finally:
        estado[par]["activo"] = False


# --------------------------------- BUCLE ---------------------------------
def disponible(par):
    e = estado[par]
    return (not e["activo"]) and (time.time() - e["ultimo"] >= COOLDOWN_SEG)


def hay_activos():
    return any(e["activo"] for e in estado.values())


async def analizar_todos(cerradas):
    pares = [p for p in PARES if disponible(p)]
    if not pares:
        return []
    senales = []
    for par in pares:
        df_rec = obtener_df_vivo(par, cerradas)
        if df_rec.empty or (time.time() - df_rec["time"].iloc[-1] > 150):
            continue
        c = calcular(df_rec)
        if c is None:
            continue
        for modo, direc, pts, max_pts, tiempos_op in evaluar(c):
            ratio = pts / max_pts
            senales.append((par, modo, direc, pts, max_pts, ratio, tiempos_op, c))

    senales.sort(key=lambda x: x[5], reverse=True)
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

    for p in PARES:
        asyncio.create_task(escuchar_par(api, p))

    await enviar(
        f"🤖 <b>Bot OTC v3 activo (24h | Tablas en 0)</b>: {len(PARES)} divisas\n"
        f"• 2 y 3 min: Tendencia (&gt;= {MIN_PUNTOS_TEND}/8 pts, ADX5m &gt;= {ADX_MIN}, filtro S/R)\n"
        f"• 5 y 10 min: Rebote con vela de giro en S/R (PTS 1-3)\n"
        f"• Control al azar (CTL) + Valor Z activo | Máx {MAX_ALERTAS_MIN} alertas/min"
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

            seg = int(ahora) % 60
            minuto = int(ahora) // 60

            if (40 <= seg < 50 and ("pre", minuto) not in hechos
                    and en_ventana(ahora)):
                hechos.add(("pre", minuto))
                for par, modo, direc, pts, max_pts, _, tiempos_op, c in await analizar_todos(cerradas=False):
                    t_str = " y ".join(str(t) for t in tiempos_op)
                    etiqueta = "TENDENCIA" if modo == "TEND" else "REBOTE GIRO"
                    await enviar(
                        f"⚠️ PREPÁRATE 20s [{etiqueta}]\n"
                        f"{par} {direc} ({pts}/{max_pts}) -&gt; {t_str} min"
                    )

            if (2 <= seg < 12 and ("ent", minuto) not in hechos
                    and en_ventana(ahora - 10)):
                hechos.add(("ent", minuto))
                for par, modo, direc, pts, max_pts, _, tiempos_op, c in await analizar_todos(cerradas=True):
                    if not disponible(par):
                        continue
                    ts = int(time.time())
                    estado[par]["ultimo"] = time.time()
                    estado[par]["activo"] = True
                    t_str = " y ".join(str(t) for t in tiempos_op)
                    pts_txt = f"{pts}/{max_pts}"
                    if modo == "TEND":
                        icono = "🟢 ENTRAR COMPRA [TENDENCIA]" if direc == "COMPRA" else "🔴 ENTRAR VENTA [TENDENCIA]"
                    else:
                        icono = "🔄 ENTRAR COMPRA [REBOTE]" if direc == "COMPRA" else "🔄 ENTRAR VENTA [REBOTE]"

                    await enviar(
                        f"{icono}\n{par} OTC ({pts_txt}) | Tiempos: {t_str} min\n"
                        f"Precio {c['close']:.5f} | RSI {c['rsi']:.1f} | ADX(5m) {c['adx5']:.1f}"
                    )
                    asyncio.create_task(
                        auditar(api, par, modo, direc, pts_txt, tiempos_op, c["close"], ts, c["rsi"], c["adx5"])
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
