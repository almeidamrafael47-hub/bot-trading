# -*- coding: utf-8 -*-
"""Radar v16_matriz_hibrida (corregido). SOLO CUENTA DEMO (ordenes binarias) + seguimiento y forex simulado.
Resultados en resultados_v161_demo.csv (se conservan al reiniciar en el mismo equipo)."""
import asyncio
import csv
import datetime as dt
import json
import math
import os
import re
import urllib.error
import urllib.parse
import uuid
import subprocess
import time
import urllib.request
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

try:
    from BinaryOptionsToolsV2.pocketoption import PocketOptionAsync
except ImportError:
    PocketOptionAsync = None

VERSION = "v16.1_ventana_dorada"
# --- Telegram (limpieza del token y chat igual que en v15) ---
_crudo = os.environ.get("TELEGRAM_TOKEN", "")
_m = re.search(r"\d{8,12}:[A-Za-z0-9_-]{35}", _crudo)
TG_TOKEN = _m.group(0) if _m else "".join(_crudo.split()).split("/")[-1].removeprefix("bot")
TG_CHAT = "".join(os.environ.get("TELEGRAM_CHAT_ID", "").split())
TZ = ZoneInfo("Australia/Perth")

MONTO = 1.0                 # importe de cada operacion en la cuenta DEMO
PAYOUT_MIN = 80
EQUILIBRIO = 100 / (1 + PAYOUT_MIN / 100)
LOTE = 10

# --- Seguimiento de cada operacion (solo anota; no abre ni cierra nada) ---
MINUTOS = (1, 2, 3, 4, 5, 7, 10, 15)   # minutos despues de la entrada que se revisan
USD_POR_PIP = 1.0      # forex simulado: 0.1 lotes, aprox. 1 dolar por pip
SPREAD_PIPS = 1.2      # costo supuesto del spread
PERDIDA_MAX = 10.0     # stop inicial: -10 dolares
ACTIVAR = 10.0         # al ganar +10 dolares empieza a subir el stop
DISTANCIA = 5.0        # el stop queda 5 dolares por detras
PASO = 5.0             # sube por escalones: +10 -> +5, +15 -> +10, +20 -> +15
MINUTO = 60
ARCHIVO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "resultados_v161_demo.csv")
CAMPOS = ["inicio", "activo", "set", "dir", "dur", "res", "entrada", "salida", "payout", "rsi", "adx", "orden"]

PARES = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "EURJPY", "GBPJPY", "AUDJPY",
         "CADJPY", "CHFJPY", "EURGBP", "GBPAUD", "GBPCAD", "AUDCAD"]
PARES_N1 = {"EURUSD", "GBPUSD", "USDJPY", "USDCAD", "USDCHF", "EURJPY", "EURGBP", "AUDJPY", "AUDUSD", "CADJPY"}
PRIORIDAD = {"RV-M5": 1, "N1": 2, "N2": 3, "TD12": 4}
DURACIONES = {"RV-M5": list((300,)), "N1": list((300,)), "N2": list((600,)), "TD12": list((120,))}




def _post(texto):
    url = "https://" + "api.telegram.org" + "/bot" + TG_TOKEN + "/sendMessage"
    datos = urllib.parse.urlencode({"chat_id": TG_CHAT, "text": texto[:3900]}).encode()
    abridor = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for intento in range(6):
        try:
            req = urllib.request.Request(url, data=datos, headers={"Connection": "close"})
            abridor.open(req, timeout=15).read()
            return
        except urllib.error.HTTPError as e:
            if e.code != 429:   # 401 = token malo, 400 = chat equivocado
                print("Error Telegram HTTP", e.code)
                return
            try:
                espera = json.loads(e.read().decode())["parameters"]["retry_after"]
            except Exception:
                espera = 5
            time.sleep(min(int(espera) + 1, 60))
        except Exception as e:
            if intento == 5:
                print("Error Telegram:", type(e).__name__)
            time.sleep(1.5)


_turno_tg = None


async def avisar(texto):
    global _turno_tg
    texto = "[DEMO] " + texto
    print(texto)
    if not TG_TOKEN or not TG_CHAT:
        return
    _turno_tg = _turno_tg or asyncio.Lock()
    async with _turno_tg:       # de uno en uno, para que Telegram no los rechace
        await asyncio.to_thread(_post, texto)
        await asyncio.sleep(1.5)


# ------------------------------- INDICADORES -------------------------------
def indicadores(df, minimo=35):
    if df is None or len(df) < minimo:
        return None
    c, h, l, o = (df[x].astype(float) for x in ("close", "high", "low", "open"))
    suave = lambda s: s.ewm(alpha=1 / 14, adjust=False).mean()
    d = c.diff()
    rsi = 100 - 100 / (1 + suave(d.clip(lower=0)) / suave(-d.clip(upper=0)).replace(0, np.nan))
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    atr = suave(tr)
    up, dn = h.diff(), -l.diff()
    pdi = 100 * suave(pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)) / atr
    mdi = 100 * suave(pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)) / atr
    adx = suave(100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan))
    sma, std = c.rolling(20).mean(), c.rolling(20).std()
    sup, inf = sma + 2 * std, sma - 2 * std
    ancho = (sup - inf) / sma
    bajo14, alto14 = l.rolling(14).min(), h.rolling(14).max()
    k = 100 * (c - bajo14) / (alto14 - bajo14).replace(0, np.nan)
    ema = lambda n: float(c.ewm(span=n, adjust=False).mean().iloc[-1])
    num = lambda v, defecto: float(v) if not pd.isna(v) else defecto
    cf, of, hf, lf = float(c.iloc[-1]), float(o.iloc[-1]), float(h.iloc[-1]), float(l.iloc[-1])
    swing_hi, swing_lo = float(h.iloc[-25:-1].max()), float(l.iloc[-25:-1].min())
    return {
        "c": cf, "o": of, "h": hf, "l": lf, "c_prev": float(c.iloc[-2]), "o_prev": float(o.iloc[-2]),
        "cuerpo": abs(cf - of), "mecha_sup": hf - max(cf, of), "mecha_inf": min(cf, of) - lf,
        "rsi": num(rsi.iloc[-1], 50.0), "adx": num(adx.iloc[-1], 20.0),
        "adx_sube": bool(adx.iloc[-1] > adx.iloc[-2]),
        "pdi": float(pdi.iloc[-1]), "mdi": float(mdi.iloc[-1]),
        "bb_sup": float(sup.iloc[-1]), "bb_inf": float(inf.iloc[-1]),
        "compresion": bool(ancho.iloc[-1] < ancho.iloc[-5]),
        "don_hi": float(h.iloc[-21:-1].max()), "don_lo": float(l.iloc[-21:-1].min()),
        "e9": ema(9), "e21": ema(21), "e50": ema(50), "k": num(k.iloc[-1], 50.0),
        "swing_hi": swing_hi, "swing_lo": swing_lo,
    }


# -------------------------------- MOTORES ----------------------------------
def motores(activo, m, m5):
    out = []
    c, o, rsi, adx = m["c"], m["o"], m["rsi"], m["adx"]

    def add(s, d, r=rsi, a=adx):
        out.append({"activo": activo, "set": s, "dir": d, "rsi": r, "adx": a})

    if m5:  # RV-M5
        mecha = m5["cuerpo"] * 0.35
        if m5["h"] >= m5["bb_sup"] and m5["rsi"] >= 64 and m5["mecha_sup"] >= mecha:
            add("RV-M5", "VEN", m5["rsi"], m5["adx"])
        elif m5["l"] <= m5["bb_inf"] and m5["rsi"] <= 36 and m5["mecha_inf"] >= mecha:
            add("RV-M5", "COM", m5["rsi"], m5["adx"])

    if activo in PARES_N1:  # N1
        envol_alc = c > o and m["c_prev"] < m["o_prev"] and c >= m["o_prev"]
        envol_baj = c < o and m["c_prev"] > m["o_prev"] and c <= m["o_prev"]
        com = (2 * (m["l"] <= m["bb_inf"]) + 2 * (m["mecha_inf"] >= m["cuerpo"] * 1.1 or envol_alc)
               + (rsi <= 36) + (m["k"] <= 22))
        ven = (2 * (m["h"] >= m["bb_sup"]) + 2 * (m["mecha_sup"] >= m["cuerpo"] * 1.1 or envol_baj)
               + (rsi >= 64) + (m["k"] >= 78))
        if com >= 4:
            add("N1", "COM")
        if ven >= 4:
            add("N1", "VEN")

    rango = m["swing_hi"] - m["swing_lo"]
    if rango > 0:  # N2
        if m["e9"] > m["e21"] and c > m["e50"]:
            if c > o and m["swing_hi"] - 0.65 * rango <= c <= m["swing_hi"] - 0.35 * rango:
                add("N2", "COM")
        elif m["e9"] < m["e21"] and c < m["e50"]:
            if c < o and m["swing_lo"] + 0.35 * rango <= c <= m["swing_lo"] + 0.65 * rango:
                add("N2", "VEN")

    if adx >= 24 and m["mdi"] > m["pdi"] and c < o and c < m["e9"] < m["e21"]:  # TD12
        add("TD12", "VEN")
    return out


def pasa_vetos(s, ahora_utc):
    nombre, d, rsi, adx = s["set"], s["dir"], s["rsi"], s["adx"]
    minutos = ahora_utc.hour * 60 + ahora_utc.minute
    if not 750 <= minutos <= 990:  # ventana ampliada 12:30-16:30 UTC (20:30-00:30 Perth)
        return False
    if nombre == "RV-M5":
        return adx <= 42
    if nombre == "N1":
        return adx <= 38 and (rsi <= 38 if d == "COM" else rsi >= 62)
    if nombre == "N2":
        return adx >= 28
    return d == "VEN" and rsi >= 30  # TD12


# --------------------------------- DATOS -----------------------------------
MAX_VELAS = 300
buckets = {(a, p): {} for a in PARES for p in (60, 300)}
ultimo_precio = {}


def _recortar(b):
    for viejo in sorted(b)[:-MAX_VELAS]:
        del b[viejo]


def _tick(activo, ts, px):
    ultimo_precio[activo] = (px, time.time())
    for sim in simulaciones.get(activo, []):
        _avanzar(sim, px)
    for periodo in (60, 300):
        b = buckets[(activo, periodo)]
        t = int(ts) // periodo * periodo
        if t not in b:
            b[t] = {"time": t, "open": px, "high": px, "low": px, "close": px}
            _recortar(b)
        else:
            v = b[t]
            v["high"], v["low"], v["close"] = max(v["high"], px), min(v["low"], px), px


# --------------------------- SEGUIMIENTO Y FOREX ---------------------------
simulaciones = {}      # operaciones forex simuladas que siguen abiertas
CAMPOS_SEG = (["inicio", "activo", "set", "dir", "entrada"] + [f"min{m}" for m in MINUTOS]
              + [f"pips{m}" for m in MINUTOS])
CAMPOS_FX = ["inicio", "activo", "set", "dir", "entrada", "fin", "resultado_usd", "max_usd", "min_usd",
             "minutos", "hubo_corte"]


def archivo_seg():
    return ARCHIVO.replace("resultados_", "seguimiento_")


def archivo_fx():
    return ARCHIVO.replace("resultados_", "forex_")


def archivo_abiertas():
    return archivo_fx().replace(".csv", "_abiertas.json")


def _pips(sim, px):
    """Pips a favor de la operacion (negativo = en contra)."""
    return (px - sim["entrada"]) / sim["pip"] * sim["lado"]


def _avanzar(sim, px):
    if sim["cerrada"]:
        return
    usd = (_pips(sim, px) - SPREAD_PIPS) * USD_POR_PIP
    sim["ultimo"] = usd
    sim["max_usd"] = max(sim["max_usd"], usd)
    sim["min_usd"] = min(sim["min_usd"], usd)
    if usd <= sim["stop"]:
        sim["cerrada"] = True
        return
    if sim["max_usd"] >= ACTIVAR:
        sim["stop"] = max(sim["stop"], math.floor(sim["max_usd"] / PASO) * PASO - DISTANCIA)


def abrir_forex(op):
    sim = {k: op[k] for k in ("inicio", "activo", "set", "dir", "entrada")}
    sim.update(id=uuid.uuid4().hex, pip=0.01 if "JPY" in op["activo"] else 0.0001,
               lado=1 if op["dir"] == "COM" else -1, t0=time.time(), stop=-PERDIDA_MAX,
               ultimo=-SPREAD_PIPS * USD_POR_PIP, max_usd=0.0, min_usd=0.0, cerrada=False, hubo_corte="no")
    simulaciones.setdefault(op["activo"], []).append(sim)


def guardar_abiertas():
    todas = [s for lista in simulaciones.values() for s in lista]
    with open(archivo_abiertas(), "w", encoding="utf-8") as f:
        json.dump(todas, f)


def cargar_abiertas():
    """Recupera las operaciones simuladas que quedaron abiertas en el turno anterior."""
    try:
        with open(archivo_abiertas(), encoding="utf-8") as f:
            for sim in json.load(f):
                sim["hubo_corte"] = "si"
                simulaciones.setdefault(sim["activo"], []).append(sim)
    except (FileNotFoundError, ValueError):
        pass


def _anotar(ruta, campos, fila):
    nuevo = not os.path.exists(ruta)
    with open(ruta, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=campos)
        if nuevo:
            w.writeheader()
        w.writerow(fila)


async def cerrar_forex():
    """Anota las simulaciones que ya tocaron su stop."""
    for activo, lista in list(simulaciones.items()):
        for sim in [x for x in lista if x["cerrada"]]:
            lista.remove(sim)
            fila = {k: sim[k] for k in ("inicio", "activo", "set", "dir", "entrada", "hubo_corte")}
            fila.update(fin=dt.datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"),
                        resultado_usd=round(sim["ultimo"], 2), max_usd=round(sim["max_usd"], 2),
                        min_usd=round(sim["min_usd"], 2), minutos=round((time.time() - sim["t0"]) / 60, 1))
            _anotar(archivo_fx(), CAMPOS_FX, fila)
            await avisar(f"FOREX CERRADA {activo} {sim['dir']} {sim['set']} ({sim['inicio'][11:]})\n"
                         f"Resultado {fila['resultado_usd']:+.2f} USD | llego a {fila['max_usd']:+.2f} USD | "
                         f"{fila['minutos']} min")


async def vigilar_forex():
    ultimo = 0
    while True:
        await cerrar_forex()
        if time.time() - ultimo > 30:
            ultimo = time.time()
            guardar_abiertas()
        await asyncio.sleep(1)


async def seguir(api, op):
    a = op["activo"]
    abrir_forex(op)
    t0, pip = time.time(), 0.01 if "JPY" in a else 0.0001
    fila = {k: op[k] for k in ("inicio", "activo", "set", "dir", "entrada")}
    for m in MINUTOS:
        await asyncio.sleep(max(0, t0 + m * MINUTO - time.time()))
        px = await precio(api, a)
        if px is None:
            continue
        mov = round((px - op["entrada"]) / pip * (1 if op["dir"] == "COM" else -1), 1)
        fila[f"pips{m}"] = mov
        fila[f"min{m}"] = "WIN" if mov > 0 else ("LOS" if mov < 0 else "EMP")
    _anotar(archivo_seg(), CAMPOS_SEG, fila)
    minutos = " | ".join(f"{m}m {fila.get(f'min{m}', '-')} ({fila.get(f'pips{m}', '-')})" for m in MINUTOS)
    await avisar(f"SEGUIMIENTO {a} {op['dir']} {op['set']} ({fila['inicio'][11:]})\n{minutos}")


def _leer_csv(ruta):
    try:
        with open(ruta, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))
    except FileNotFoundError:
        return []


def texto_seguimiento():
    """Acumulado: aciertos por minuto y resultado forex de cada estrategia."""
    filas, fx = _leer_csv(archivo_seg()), _leer_csv(archivo_fx())
    abiertas_fx = [s for lista in simulaciones.values() for s in lista]
    lineas = ["", "ACIERTO SEGUN EL MINUTO DE CIERRE"]
    for st in DURACIONES:
        g = [r for r in filas if r["set"] == st]
        partes = []
        for m in MINUTOS:
            v = [r[f"min{m}"] for r in g if r[f"min{m}"] in ("WIN", "LOS")]
            if v:
                partes.append(f"{m}m {v.count('WIN')}/{len(v)}")
        if partes:
            lineas.append(f"{st}: " + ", ".join(partes))
    lineas += ["", "FOREX SIMULADO (cerradas)"]
    for st in DURACIONES:
        v = [float(r["resultado_usd"]) for r in fx if r["set"] == st]
        if v:
            lineas.append(f"{st}: {len(v)} ops, {sum(x > 0 for x in v)} ganadas, {sum(v):+.2f} USD")
    lineas.append(f"FOREX AUN ABIERTAS: {len(abiertas_fx)}")
    lineas += [f"{s['activo']} {s['dir']} {s['set']}: va {s['ultimo']:+.2f} USD, stop en {s['stop']:+.2f}"
               for s in abiertas_fx]
    return lineas


async def escuchar(api, activo):
    while True:
        try:
            async for tick in await api.subscribe_symbol(activo):
                px = float(tick.get("price") or tick.get("close") or tick.get("value"))
                ts = float(tick.get("time") or tick.get("timestamp") or time.time())
                _tick(activo, ts / 1000 if ts > 1e12 else ts, px)
        except Exception as e:
            print(f"Sin precio en vivo {activo}: {type(e).__name__}")
        await asyncio.sleep(5)


async def cargar_historial(api):
    """Si el historial no responde, vuelve a intentarlo cada 10 minutos."""
    while not await _historial(api):
        await asyncio.sleep(600)


async def _historial(api):
    fallos = 0
    for activo in PARES:
        for periodo, segundos in ((60, 18000), (300, 60000)):
            try:
                datos = await asyncio.wait_for(api.get_candles(activo, periodo, segundos), 20)
                for v in datos:
                    fila = {k: float(v[k]) for k in ("open", "high", "low", "close")}
                    fila["time"] = int(float(v["time"]))
                    buckets[(activo, periodo)].setdefault(fila["time"], fila)
                _recortar(buckets[(activo, periodo)])
                fallos = 0
            except Exception:
                fallos += 1
            if fallos >= 4:
                print("El historial no responde: las velas se arman en vivo.")
                return False
    return True


def velas(activo, periodo):
    """Velas cerradas, o None si no hay datos recientes."""
    b = buckets[(activo, periodo)]
    cerradas = [b[t] for t in sorted(b) if t < int(time.time()) // periodo * periodo]
    if not cerradas or time.time() - cerradas[-1]["time"] > periodo * 2 + 30:
        return None
    return pd.DataFrame(cerradas)


async def precio(api, activo):
    px, visto = ultimo_precio.get(activo, (None, 0))
    return px if time.time() - visto <= 15 else None


async def pago(api, activo):
    try:
        fn = getattr(api, "payout", None) or getattr(api, "get_payout")
        v = await asyncio.wait_for(fn(activo), 10)
        return float(v)
    except Exception:
        return 0.0


# ------------------------------- RESULTADOS --------------------------------
def leer():
    try:
        with open(ARCHIVO, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))
    except FileNotFoundError:
        return []


def guardar(fila):
    nuevo = not os.path.exists(ARCHIVO)
    with open(ARCHIVO, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CAMPOS)
        if nuevo:
            w.writeheader()
        w.writerow(fila)


def tabla(historial, s, dur):
    filas = [r for r in historial if r["set"] == s and r["dur"] == str(dur) and r["res"] != "EMP"]
    if not filas or len(filas) % LOTE:
        return None
    g_lote = sum(r["res"] == "WIN" for r in filas[-LOTE:])
    g, n, p = sum(r["res"] == "WIN" for r in filas), len(filas), EQUILIBRIO / 100
    z = (g / n - p) / math.sqrt(p * (1 - p) / n)
    return (f"TABLA {s} {dur // 60}m ({VERSION})\nLote: {g_lote}G / {LOTE - g_lote}P\n"
            f"Acumulado: {g}/{n} ({100 * g / n:.1f}%) | Equilibrio {EQUILIBRIO:.1f}% | Z {z:+.2f}")


async def resumen(historial, desde, titulo):
    """Envia todas las tablas acumuladas y las operaciones de este turno."""
    lineas = [f"{titulo} ({VERSION})", "", "ACUMULADO POR ESTRATEGIA"]
    for st, durs in DURACIONES.items():
        for dur in durs:
            f = [r for r in historial if r["set"] == st and r["dur"] == str(dur) and r["res"] != "EMP"]
            g = sum(r["res"] == "WIN" for r in f)
            pct = f"{100 * g / len(f):.1f}%" if f else "-"
            lineas.append(f"{st} {dur // 60}m: {g}G / {len(f) - g}P ({pct})")
    lineas += texto_seguimiento()
    turno = [r for r in historial if r["inicio"] >= desde]
    lineas += ["", f"OPERACIONES DE ESTE TURNO: {len(turno)}"]
    lineas += [f"{r['inicio'][11:]} {r['activo']} {r['dir']} {r['set']} {int(r['dur']) // 60}m {r['res']}"
               for r in turno]
    bloque = ""
    for linea in lineas:
        if len(bloque) + len(linea) > 3800:
            await avisar(bloque)
            bloque = ""
        bloque += linea + "\n"
    await avisar(bloque)


def subir():
    """Guarda los CSV en el repositorio para el siguiente turno."""
    archivos = [f for f in (ARCHIVO, archivo_seg(), archivo_fx(), archivo_abiertas()) if os.path.exists(f)]
    if not archivos:
        return
    git = lambda *a: subprocess.run(["git", *a], capture_output=True, text=True, timeout=90)
    git("config", "user.name", "radar-bot")
    git("config", "user.email", "radar-bot@https://github.com")
    git("add", *archivos)
    if git("commit", "-m", "resultados v16.1 demo").returncode == 0:
        git("pull", "--rebase", "--autostash")
    r = git("push")
    if r.returncode != 0:
        print("git push fallo:", r.stderr[-200:])


# ---------------------------------- BUCLE ----------------------------------
async def main():
    global MONTO, ARCHIVO
    if PocketOptionAsync is None:
        print("Falta BinaryOptionsToolsV2 (usa C:\\pocket\\venv\\Scripts\\python.exe).")
        return
    en_github = os.environ.get("GITHUB_ACTIONS") == "true"
    ssid = os.environ.get("PO_SSID", "").strip()
    if not ssid and not en_github:
        ssid = input("Pega el SSID DEMO: ").strip()
    if '"isDemo":1' not in ssid.replace(" ", ""):
        await avisar('Este bot solo opera en DEMO: pon un SSID con "isDemo":1 en PO_SSID.')
        raise SystemExit(1)
    cuenta = "DEMO"
    ARCHIVO = ARCHIVO.replace("_real", "_demo").replace("v16_", "v161_")
    if not TG_TOKEN or not TG_CHAT:
        print("AVISO: faltan TELEGRAM_TOKEN o TELEGRAM_CHAT_ID; no llegaran mensajes.")
    if en_github:
        MONTO = float(os.environ.get("MONTO") or MONTO)
    else:
        MONTO = float(input("Importe por operacion: ").strip().replace(",", "."))
        if input(f"Escribe {cuenta} para empezar: ").strip() != cuenta:
            return
    api = PocketOptionAsync(ssid)
    await asyncio.sleep(5)
    try:
        saldo = await asyncio.wait_for(api.balance(), 30)
    except Exception as e:
        await avisar(f"No pude conectar con Pocket Option: {type(e).__name__}")
        raise SystemExit(1)
    await avisar(f"Radar {VERSION} activo en CUENTA {cuenta} | saldo {saldo} | {MONTO} por operacion | sin limite de perdidas")

    historial, abiertas = leer(), []
    ult_activo, ult_divisa = {}, {}
    ult_minuto = None
    inicio = time.time()

    async def liquidar(op):
        await asyncio.sleep(max(0, op["fin"] - time.time()))
        salida = await precio(api, op["activo"])
        if salida is None:
            print(f"Sin precio de cierre para {op['activo']}; no se cuenta.")
        else:
            mov = (salida - op["entrada"]) * (1 if op["dir"] == "COM" else -1)
            res = "EMP" if mov == 0 else ("WIN" if mov > 0 else "LOS")
            fila = {k: op.get(k) for k in CAMPOS}
            fila.update(res=res, salida=salida, dur=str(op["dur"]))
            guardar(fila)
            historial.append({k: str(v) for k, v in fila.items()})
            texto = tabla(historial, op["set"], op["dur"]) if res != "EMP" else None
            if texto:
                await avisar(texto)
        abiertas.remove(op)

    fondo = [asyncio.create_task(escuchar(api, a)) for a in PARES]
    fondo.append(asyncio.create_task(cargar_historial(api)))
    cargar_abiertas()
    fondo.append(asyncio.create_task(vigilar_forex()))
    tareas = set()
    ult_subida = time.time()
    desde = dt.datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")
    resumen_enviado = False
    while not en_github or time.time() - inicio < 5.5 * 3600:
        ahora = time.time()
        minuto = int(ahora) // 60
        if minuto == ult_minuto or int(ahora) % 60 < 2:
            await asyncio.sleep(0.5)
            continue
        ult_minuto = minuto
        if en_github and not resumen_enviado and time.time() - inicio >= 5.5 * 3600 - 600:
            resumen_enviado = True
            await resumen(historial, desde, "FALTAN 10 MINUTOS PARA CERRAR EL TURNO")
        if en_github and time.time() - ult_subida > 600:
            ult_subida = time.time()
            await asyncio.to_thread(subir)
        utc = dt.datetime.fromtimestamp(ahora, dt.timezone.utc)

        senales, listos = [], 0
        for activo in PARES:
            m = indicadores(velas(activo, 60))
            if not m:
                continue
            listos += 1
            m5 = indicadores(velas(activo, 300), 22) if utc.minute % 5 == 0 else None
            senales += [s for s in motores(activo, m, m5) if pasa_vetos(s, utc)]
        if utc.minute % 5 == 0:
            n = max(len(buckets[(a, 60)]) for a in PARES)
            print(f"{dt.datetime.now(TZ):%H:%M} | pares analizando: {listos}/{len(PARES)} | velas M1: {n}")

        for s in sorted(senales, key=lambda x: PRIORIDAD[x["set"]]):
            a = s["activo"]
            monedas = (a[:3], a[3:])
            if time.time() - ult_activo.get(a, 0) < 600:
                continue
            if any(time.time() - ult_divisa.get(x, 0) < 600 for x in monedas):
                continue
            pct = await pago(api, a)
            if pct < PAYOUT_MIN:
                continue
            for dur in DURACIONES[s["set"]]:
                entrada = await precio(api, a)
                if entrada is None:
                    break
                try:
                    enviar_orden = api.buy if s["dir"] == "COM" else api.sell
                    await asyncio.wait_for(enviar_orden(a, MONTO, dur), 10)
                except Exception as e:
                    print(f"Error de orden {a}: {type(e).__name__}: {str(e)[:80]}")
                    continue
                op = dict(s, dur=dur, entrada=entrada, payout=pct, orden="si", fin=time.time() + dur,
                          inicio=dt.datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"))
                abiertas.append(op)
                t = asyncio.create_task(liquidar(op))
                tareas.add(t)
                t.add_done_callback(tareas.discard)
                sg = asyncio.create_task(seguir(api, op))
                tareas.add(sg)
                sg.add_done_callback(tareas.discard)
                ult_activo[a] = time.time()
                for x in monedas:
                    ult_divisa[x] = time.time()
                await avisar(f"{a} {s['dir']} {s['set']} {dur // 60}m | pago {pct:.0f}%")

    if tareas:
        await asyncio.gather(*tareas)
    await cerrar_forex()
    guardar_abiertas()
    await resumen(historial, desde, "CIERRE DEL TURNO")
    if en_github:
        await asyncio.to_thread(subir)


if __name__ == "__main__":
    asyncio.run(main())
