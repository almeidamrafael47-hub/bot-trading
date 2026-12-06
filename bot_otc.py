"""
Bot de alertas OTC (Pocket Option) -> Telegram

- Lee velas de 1 minuto OTC directamente de Pocket Option
- Ventana operativa: 16:00 a 22:00 hora de Perth, TODOS los dias
- 15 divisas, misma logica para todas: alerta con minimo 4 de 8 puntos
- Pre-alerta al segundo :40, entrada oficial al :02, auditoria a 2, 3, 5 y 10 minutos
- Tabla cada 50 operaciones por temporalidad (2, 3, 5 y 10 min)
- Los contadores se guardan en estado.json
"""
import asyncio
import json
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
SSID = os.environ.get("PO_SSID") or r'PEGA_AQUI_TU_SSID'.strip()
_m = re.search(r"\d{8,12}:[A-Za-z0-9_-]{35}", os.environ.get("TELEGRAM_TOKEN", ""))
TOKEN = _m.group(0) if _m else ""
CHAT_ID = "".join(os.environ.get("TELEGRAM_CHAT_ID", "").split())


PARES = [
    "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "EURJPY",
    "GBPJPY", "GBPAUD", "CHFJPY", "EURGBP", "AUDCAD",
    "AUDJPY", "CADJPY", "USDCAD", "USDCHF", "NZDUSD",
]

TZ = ZoneInfo("Australia/Perth")
HORA_INICIO = 00                   # 4 PM Perth
HORA_FIN = 22                     # 10 PM Perth
DIAS_ACTIVOS = {0, 1, 2, 3, 4, 5, 6}   # 0=lunes ... 5=sabado, 6=domingo

TIEMPOS = (2, 3, 5, 10)           # temporalidades de auditoria en minutos
MIN_PUNTOS = 4                    # puntos minimos (de 8) para alertar
COOLDOWN_SEG = 600                # pausa por par despues de una alerta
HISTORIAL_SEG = 3600             # 5 horas de velas de 1m (necesario para EMA50 en 5m)
LOTE = 50                         # operaciones por tabla
ESTADO_ARCH = "estado.json"

# RSI comun para todas las divisas
RSI_COMPRA = (50.0, 68.0)
RSI_VENTA = (32.0, 50.0)
ADX_MIN = 22.0

EN_GITHUB = os.environ.get("GITHUB_ACTIONS") == "true"
MAX_RUN_SEG = 21300               # GitHub corta cada ejecucion a las 6 h; salimos antes y limpio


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


def adx(h, l, c, n=14):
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


# ------------------------------- DATOS -----------------------------------
# ------------------------------- DATOS -----------------------------------
velas_vivo = {p: {} for p in PARES}


def a_df(velas):
    df = pd.DataFrame(velas)
    df["dt"] = pd.to_datetime(df["time"], unit="s", utc=True)
    df = df.drop_duplicates("time").sort_values("time").set_index("dt")
    return df[["time", "open", "high", "low", "close"]].astype(float)


async def escuchar_par(api, par):
    """Recibe ticks en tiempo real de Pocket Option y arma velas de 1m exactas."""
    # Carga historial inicial solo si es fresco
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

    # Stream en vivo tick a tick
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
    bucket = velas_vivo[par]
    if bucket:
        ultimo_m = max(bucket.keys())
        if time.time() - ultimo_m <= 120:
            return float(bucket[ultimo_m]["close"])
    v = await asyncio.wait_for(api.get_candles(f"{par}_otc", 60, 180), 20)
    return float(a_df(v)["close"].iloc[-1])

def calcular(df):
    if len(df) < 30:
        return None
    d5 = df.resample("5min").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}
    ).dropna()
    if len(d5) < 11:
        return None
    c = df["close"]
    mh = macd_hist(c)
    k, d = stoch(df["high"], df["low"], c)
    out = {
        "close": c.iloc[-1],
        "open": df["open"].iloc[-1],
        "ema9": ema(c, 9).iloc[-1],
        "ema21": ema(c, 21).iloc[-1],
        "rsi": rsi(c).iloc[-1],
        "macd_hist": mh.iloc[-1],
        "macd_hist_prev": mh.iloc[-2],
        "k": k.iloc[-1],
        "d": d.iloc[-1],
        "cci": cci(df["high"], df["low"], c).iloc[-1],
        "adx5": adx(d5["high"], d5["low"], d5["close"], n=7).iloc[-1],
        "ema50_5m": ema(d5["close"], 10).iloc[-1],
    }
    if any(pd.isna(v) for v in out.values()):
        return None
    return out


def evaluar(c):
    compra = [
        c["close"] > c["ema9"] >= c["ema21"],
        RSI_COMPRA[0] <= c["rsi"] <= RSI_COMPRA[1],
        c["macd_hist"] > c["macd_hist_prev"],
        c["k"] > c["d"] and 30 <= c["k"] <= 78,
        65 <= c["cci"] <= 135,
        c["close"] > c["open"],
        c["adx5"] > ADX_MIN,
        c["close"] > c["ema50_5m"],
    ]
    venta = [
        c["close"] < c["ema9"] <= c["ema21"],
        RSI_VENTA[0] <= c["rsi"] <= RSI_VENTA[1],
        c["macd_hist"] < c["macd_hist_prev"],
        c["k"] < c["d"] and 22 <= c["k"] <= 70,
        -135 <= c["cci"] <= -65,
        c["close"] < c["open"],
        c["adx5"] > ADX_MIN,
        c["close"] < c["ema50_5m"],
    ]
    pc, pv = sum(compra), sum(venta)
    if pc >= MIN_PUNTOS and pc > pv:
        return "COMPRA", pc
    if pv >= MIN_PUNTOS and pv > pc:
        return "VENTA", pv
    return None, max(pc, pv)

# -------------------------------- HORARIO --------------------------------
def en_ventana(ts=None):
    dt = datetime.fromtimestamp(ts if ts is not None else time.time(), TZ)
    return dt.weekday() in DIAS_ACTIVOS and HORA_INICIO <= dt.hour < HORA_FIN


def ventana_terminada(ts):
    dt = datetime.fromtimestamp(ts, TZ)
    return dt.hour >= HORA_FIN or dt.weekday() not in DIAS_ACTIVOS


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
    return {"g": 0, "p": 0, "filas": []}


lotes = {t: lote_vacio() for t in TIEMPOS}


def guardar_estado():
    try:
        with open(ESTADO_ARCH, "w", encoding="utf-8") as f:
            json.dump({str(k): v for k, v in lotes.items()}, f)
    except Exception as e:
        print("No se pudo guardar el estado:", e)


def cargar_estado():
    try:
        with open(ESTADO_ARCH, encoding="utf-8") as f:
            data = json.load(f)
        for k, v in data.items():
            t = int(k)
            if t in lotes:
                lotes[t] = {"g": v["g"], "p": v["p"], "filas": v["filas"]}
        print("Estado restaurado:", {k: (v["g"], v["p"]) for k, v in lotes.items()})
    except FileNotFoundError:
        pass
    except Exception as e:
        print("No se pudo leer el estado:", e)


# ------------------------------ AUDITORIA --------------------------------
def hora(ts):
    return datetime.fromtimestamp(ts, TZ).strftime("%d/%m %H:%M:%S")


def pip_de(par):
    return 0.01 if "JPY" in par else 0.0001


async def reportar_lote(minutos):
    lt = lotes[minutos]
    total = lt["g"] + lt["p"]
    pct = 100 * lt["g"] / total if total else 0
    await enviar(
        f"📊 TABLA POCKET {minutos} MIN\n"
        f"Ganadas {lt['g']} | Perdidas {lt['p']} | {pct:.1f}%"
    )
    encabezado = "INICIO       FIN         PAR     DIR RES RSI  ADX\n"
    filas = lt["filas"]
    mitad = (len(filas) + 1) // 2
    for trozo in (filas[:mitad], filas[mitad:]):
        if trozo:
            await enviar("<pre>" + encabezado + "\n".join(trozo) + "</pre>")
    lotes[minutos] = lote_vacio()
    guardar_estado()


async def auditar(api, par, direc, precio, ts_ent, rsi_v, adx_v):
    pip = pip_de(par)
    try:
        for minutos in TIEMPOS:
            espera = ts_ent + minutos * 60 - time.time()
            if espera > 0:
                await asyncio.sleep(espera)
            pf = await precio_actual(api, par)
            mov = (pf - precio) / pip * (1 if direc == "COMPRA" else -1)
            if abs(mov) < 1e-9:
                res, icono = "EMP", "➖"
            elif mov > 0:
                res, icono = "WIN", "✅"
            else:
                res, icono = "LOS", "❌"
            lt = lotes[minutos]
            if res != "EMP":
                lt["g" if res == "WIN" else "p"] += 1
                lt["filas"].append(
                    f"{hora(ts_ent)} {hora(time.time())} {par:<7} "
                    f"{direc[:3]} {res} {rsi_v:4.1f} {adx_v:4.1f}"
                )
                guardar_estado()
            tot = lt["g"] + lt["p"]
            pct = 100 * lt["g"] / tot if tot else 0
            await enviar(
                f"{icono} {par} {direc} a {minutos} min: {mov:+.1f} pips\n"
                f"Acumulado {minutos} min: {lt['g']}/{tot} ({pct:.1f}%)"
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
        direc, pts = evaluar(c)
        if direc:
            senales.append((par, direc, pts, c))
    return senales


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
            f"Detalle: {str(e)[:150]}"
        )
        return

    for p in PARES:
        asyncio.create_task(escuchar_par(api, p))

    tiempos_txt = ", ".join(str(t) for t in TIEMPOS)
    await enviar(
        f"🤖 Bot OTC activo (stream en vivo): {len(PARES)} divisas, "
        f"mín {MIN_PUNTOS}/8 puntos, tiempos {tiempos_txt} min | "
        f"{HORA_INICIO}:00-{HORA_FIN}:00 Perth"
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
                for par, direc, pts, c in await analizar_todos(cerradas=False):
                    await enviar(
                        f"⚠️ PREPÁRATE 20s\n{par} {direc} ({pts}/8)\n"
                        f"Abre {par} OTC, tiempos {tiempos_txt} min."
                    )

            if (2 <= seg < 12 and ("ent", minuto) not in hechos
                    and en_ventana(ahora - 10)):
                hechos.add(("ent", minuto))
                for par, direc, pts, c in await analizar_todos(cerradas=True):
                    if not disponible(par):
                        continue
                    ts = int(time.time())
                    estado[par]["ultimo"] = time.time()
                    estado[par]["activo"] = True
                    icono = "🟢 ENTRAR COMPRA" if direc == "COMPRA" else "🔴 ENTRAR VENTA"
                    await enviar(
                        f"{icono}\n{par} OTC ({pts}/8) | {tiempos_txt} min\n"
                        f"Precio {c['close']:.5f} | RSI {c['rsi']:.1f} | "
                        f"CCI {c['cci']:.0f} | ADX(5m) {c['adx5']:.1f}"
                    )
                    asyncio.create_task(
                        auditar(api, par, direc, c["close"], ts, c["rsi"], c["adx5"])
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
    await enviar(f"🔚 Sesión terminada\n{resumen}")


if __name__ == "__main__":
    asyncio.run(main())

