"""
Bot de alertas OTC (Pocket Option) -> Telegram [Estrategia Hibrida v2]

- 15 divisas OTC en tiempo real (stream subscribe_symbol)
- Estrategia A (2 y 3 min): Tendencia estricta (min 6/8 puntos + ADX 5m > 42 subiendo + ultimas 3 velas)
- Estrategia B (5 y 10 min): Reversion / Contra-tendencia por agotamiento extremo (RSI + Bollinger + 3 velas)
- Maximo 2 alertas por minuto (priorizando las de mayor puntaje)
- Resetea automaticamente la tabla al detectar esta nueva version de estrategia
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
VERSION_ESTRATEGIA = "v2_estricta_rev"   # Al cambiar esto, resetea las tablas a 0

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
HORA_INICIO = 0                   # Cambiar a 16 si quieres solo 4 PM - 10 PM
HORA_FIN = 22                     # 10 PM Perth
DIAS_ACTIVOS = {0, 1, 2, 3, 4, 5, 6}

TIEMPOS = (2, 3, 5, 10)
MIN_PUNTOS_TEND = 6               # Minimo 6 de 8 puntos para 2 y 3 min
MAX_ALERTAS_MIN = 2               # Maximo 2 alertas por minuto (las mejores)
COOLDOWN_SEG = 600                # 10 min de descanso por par tras operar
HISTORIAL_SEG = 3600
LOTE = 50
ESTADO_ARCH = "estado.json"

# Filtros estrictos Tendencia (2 y 3 min)
RSI_COMPRA = (52.0, 66.0)
RSI_VENTA = (34.0, 48.0)
ADX_MIN = 42.0                    # Exige tendencia muy fuerte y acelerando

# Filtros Reversion / Contra-tendencia (5 y 10 min)
RSI_REV_VENTA = 72.0              # Sobrecompra extrema -> entra VENTA
RSI_REV_COMPRA = 28.0             # Sobreventa extrema -> entra COMPRA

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
    bucket = velas_vivo[par]
    if bucket:
        ultimo_m = max(bucket.keys())
        if time.time() - ultimo_m <= 120:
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

    # Analizar ultimas 3 velas cerradas
    c1, c2, c3 = c.iloc[-1], c.iloc[-2], c.iloc[-3]
    o1, o2, o3 = o.iloc[-1], o.iloc[-2], o.iloc[-3]
    h1, l1 = h.iloc[-1], l.iloc[-1]
    rango1 = max(h1 - l1, 1e-9)
    cuerpo1 = abs(c1 - o1)
    cuerpo2 = abs(c2 - o2)
    cuerpo3 = abs(c3 - o3)
    cuerpo_prom = (cuerpo1 + cuerpo2 + cuerpo3) / 3.0

    # Mechas de rechazo en la ultima vela
    mecha_sup = h1 - max(c1, o1)
    mecha_inf = min(c1, o1) - l1

    # Proyeccion de velas limpias (sin vela gigante exagerada ni mecha en contra > 35%)
    velas_verdes_3 = sum([c1 > o1, c2 > o2, c3 > o3])
    velas_rojas_3 = sum([c1 < o1, c2 < o2, c3 < o3])
    sin_vela_gigante = cuerpo1 <= cuerpo_prom * 1.8

    out = {
        "close": c1,
        "open": o1,
        "c2": c2, "o2": o2,
        "c3": c3, "o3": o3,
        "cuerpo1": cuerpo1, "cuerpo2": cuerpo2,
        "mecha_sup": mecha_sup, "mecha_inf": mecha_inf,
        "rango1": rango1,
        "velas_verdes_3": velas_verdes_3,
        "velas_rojas_3": velas_rojas_3,
        "sin_vela_gigante": sin_vela_gigante,
        "ema9": ema(c, 9).iloc[-1],
        "ema21": ema(c, 21).iloc[-1],
        "rsi": rsi(c).iloc[-1],
        "rsi_prev": rsi(c).iloc[-2],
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
    Devuelve una lista de señales validas para ese par:
    - Estrategia TENDENCIA (2 y 3 min): min 6/8 puntos + ADX > 42 subiendo + proyeccion 3 velas
    - Estrategia REVERSION (5 y 10 min): contra-tendencia cuando subio o cayo demasiado
    """
    resultados = []

    # --- 1. ESTRATEGIA TENDENCIA ESTRICTA (PARA 2 Y 3 MIN) ---
    adx_fuerte = (c["adx5"] >= ADX_MIN) and (c["adx5"] >= c["adx5_prev"])
    rsi_comp_ok = RSI_COMPRA[0] <= c["rsi"] <= RSI_COMPRA[1]
    rsi_vent_ok = RSI_VENTA[0] <= c["rsi"] <= RSI_VENTA[1]

    # Proyeccion de velas para compra: al menos 2 de 3 verdes, sin mecha superior larga, sin vela gigante
    vela_comp_ok = (
        c["close"] > c["open"]
        and c["velas_verdes_3"] >= 2
        and c["mecha_sup"] <= c["rango1"] * 0.35
        and c["sin_vela_gigante"]
        and c["close"] < c["bb_up"]     # Espacio libre antes del techo Bollinger
    )
    vela_vent_ok = (
        c["close"] < c["open"]
        and c["velas_rojas_3"] >= 2
        and c["mecha_inf"] <= c["rango1"] * 0.35
        and c["sin_vela_gigante"]
        and c["close"] > c["bb_low"]    # Espacio libre antes del piso Bollinger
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
            resultados.append(("TEND", "COMPRA", pts_c, (2, 3)))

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
            resultados.append(("TEND", "VENTA", pts_v, (2, 3)))

    # --- 2. ESTRATEGIA CONTRA-TENDENCIA / REVERSION (PARA 5 Y 10 MIN) ---
    sobrecompra_extrema = (
        c["velas_verdes_3"] == 3
        and c["rsi"] >= RSI_REV_VENTA
        and c["close"] >= c["bb_up"]
        and (c["mecha_sup"] >= c["rango1"] * 0.25 or c["cuerpo1"] < c["cuerpo2"] or c["rsi"] < c["rsi_prev"])
    )
    sobreventa_extrema = (
        c["velas_rojas_3"] == 3
        and c["rsi"] <= RSI_REV_COMPRA
        and c["close"] <= c["bb_low"]
        and (c["mecha_inf"] >= c["rango1"] * 0.25 or c["cuerpo1"] < c["cuerpo2"] or c["rsi"] > c["rsi_prev"])
    )

    if sobrecompra_extrema:
        resultados.append(("REV", "VENTA", 7, (5, 10)))
    elif sobreventa_extrema:
        resultados.append(("REV", "COMPRA", 7, (5, 10)))

    return resultados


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
                lotes[t] = {"g": v["g"], "p": v["p"], "filas": v["filas"]}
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


async def reportar_lote(minutos):
    lt = lotes[minutos]
    total = lt["g"] + lt["p"]
    pct = 100 * lt["g"] / total if total else 0
    await enviar(
        f"📊 TABLA POCKET {minutos} MIN ({VERSION_ESTRATEGIA})\n"
        f"Ganadas {lt['g']} | Perdidas {lt['p']} | {pct:.1f}%"
    )
    encabezado = "INICIO       FIN         PAR     DIR ESTR RES RSI  ADX\n"
    filas = lt["filas"]
    mitad = (len(filas) + 1) // 2
    for trozo in (filas[:mitad], filas[mitad:]):
        if trozo:
            await enviar("<pre>" + encabezado + "\n".join(trozo) + "</pre>")
    lotes[minutos] = lote_vacio()
    guardar_estado()


async def auditar(api, par, modo, direc, tiempos_op, precio, ts_ent, rsi_v, adx_v):
    pip = pip_de(par)
    try:
        for minutos in tiempos_op:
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
                    f"{direc[:3]} {modo:<4} {res} {rsi_v:4.1f} {adx_v:4.1f}"
                )
                guardar_estado()
            tot = lt["g"] + lt["p"]
            pct = 100 * lt["g"] / tot if tot else 0
            await enviar(
                f"{icono} {par} {direc} [{modo}] a {minutos} min: {mov:+.1f} pips\n"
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
        for modo, direc, pts, tiempos_op in evaluar(c):
            senales.append((par, modo, direc, pts, tiempos_op, c))

    senales.sort(key=lambda x: x[3], reverse=True)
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
            f"Detalle: {str(e)[:150]}"
        )
        return

    for p in PARES:
        asyncio.create_task(escuchar_par(api, p))

    await enviar(
        f"🤖 Bot OTC v2 activo (Tablas reseteadas a 0): {len(PARES)} divisas\n"
        f"• 2 y 3 min: Tendencia estricta (>= {MIN_PUNTOS_TEND}/8 pts, ADX5m >= {ADX_MIN})\n"
        f"• 5 y 10 min: Reversión contra-tendencia extrema\n"
        f"• Máx {MAX_ALERTAS_MIN} señales/min | {HORA_INICIO}:00-{HORA_FIN}:00 Perth"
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
                for par, modo, direc, pts, tiempos_op, c in await analizar_todos(cerradas=False):
                    t_str = " y ".join(str(t) for t in tiempos_op)
                    etiqueta = "TENDENCIA" if modo == "TEND" else "REBOTE CONTRA-TENDENCIA"
                    await enviar(
                        f"⚠️ PREPÁRATE 20s [{etiqueta}]\n"
                        f"{par} {direc} ({pts}/8) -> {t_str} min"
                    )

            if (2 <= seg < 12 and ("ent", minuto) not in hechos
                    and en_ventana(ahora - 10)):
                hechos.add(("ent", minuto))
                for par, modo, direc, pts, tiempos_op, c in await analizar_todos(cerradas=True):
                    if not disponible(par):
                        continue
                    ts = int(time.time())
                    estado[par]["ultimo"] = time.time()
                    estado[par]["activo"] = True
                    t_str = " y ".join(str(t) for t in tiempos_op)
                    if modo == "TEND":
                        icono = "🟢 ENTRAR COMPRA [TENDENCIA]" if direc == "COMPRA" else "🔴 ENTRAR VENTA [TENDENCIA]"
                    else:
                        icono = "🔄 ENTRAR COMPRA [REBOTE]" if direc == "COMPRA" else "🔄 ENTRAR VENTA [REBOTE]"

                    await enviar(
                        f"{icono}\n{par} OTC ({pts}/8) | Tiempos: {t_str} min\n"
                        f"Precio {c['close']:.5f} | RSI {c['rsi']:.1f} | ADX(5m) {c['adx5']:.1f}"
                    )
                    asyncio.create_task(
                        auditar(api, par, modo, direc, tiempos_op, c["close"], ts, c["rsi"], c["adx5"])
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

