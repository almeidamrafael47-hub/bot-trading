# -*- coding: utf-8 -*-
"""Robot DEMO: prueba reglas fijas de patrones con velas nuevas. No cambiar las reglas a mitad de semana."""
import asyncio
import csv
import io
import os
import subprocess
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

try:
    from BinaryOptionsToolsV2.pocketoption import PocketOptionAsync
except ImportError:
    PocketOptionAsync = None

SSID = os.environ.get("PO_SSID", "").strip()
TG_TOKEN = "".join(os.environ.get("TELEGRAM_TOKEN", "").split())
TG_CHAT = "".join(os.environ.get("TELEGRAM_CHAT_ID", "").split())
TZ = ZoneInfo("Australia/Perth")
MONTO = 1.0
ARCHIVO = "patrones_demo.csv"
HISTORIA = "https://githubusercontent.com{}.csv"

CAMPOS = ["inicio", "regla", "par", "minutos", "apuesta", "entrada", "salida", "res", "orden"]

# (nombre, par, temporalidades en minutos, apuesta, patron)
# Estrategias depuradas: cada patron amarrado a su unico minuto ganador (>= 69% prueba)
REGLAS = [
    ("USDMXN tamano Rm Vp baja [2m]", "USDMXN_otc", [2], "baja", "tamano Rm Vp baja"),
    ("CHFJPY tamano Rp VG sube [2m]", "CHFJPY_otc", [2], "sube", "tamano Rp VG sube"),
    ("CHFNOK canal bajista RV [4m]", "CHFNOK_otc", [4], "sube", "canal bajista RV"),
    ("UAHUSD canal bajista RV [4m]", "UAHUSD_otc", [4], "sube", "canal bajista RV"),
    ("CHFJPY color RRRVV [4m]", "CHFJPY_otc", [4], "sube", "color RRRVV"),
    ("CADCHF color VVRVR [4m]", "CADCHF_otc", [4], "sube", "color VVRVR"),
    ("CHFNOK color VRVVV [4m]", "CHFNOK_otc", [4], "baja", "color VRVVV"),
    ("AEDCNY mecha RVR llena [5m]", "AEDCNY_otc", [5], "sube", "mecha RVR llena"),
    ("ZARUSD mecha VVV llena [5m]", "ZARUSD_otc", [5], "baja", "mecha VVV llena"),
    ("CHFJPY color RVVRR [5m]", "CHFJPY_otc", [5], "sube", "color RVVRR"),
    ("EURNZD color RVRVV [5m]", "EURNZD_otc", [5], "baja", "color RVRVV"),
    ("USDDZD color RRVVV [6m]", "USDDZD_otc", [6], "sube", "color RRVVV"),
    ("AEDCNY color+tendencia VVV baja [7m]", "AEDCNY_otc", [7], "baja", "color+tendencia VVV baja"),
    ("EURNZD color+tendencia VVR baja [7m]", "EURNZD_otc", [7], "baja", "color+tendencia VVR baja"),
    ("UAHUSD color RRRR [7m]", "UAHUSD_otc", [7], "sube", "color RRRR"),
    ("USDMXN mecha RVR normal [8m]", "USDMXN_otc", [8], "baja", "mecha RVR normal"),
    ("LBPUSD color VRRR [8m]", "LBPUSD_otc", [8], "sube", "color VRRR"),
    ("USDCNH color RVRR [9m]", "USDCNH_otc", [9], "sube", "color RVRR"),
    ("GBPAUD color RVVR [9m]", "GBPAUD_otc", [9], "baja", "color RVVR"),
    ("ZARUSD color+tendencia VRR baja [9m]", "ZARUSD_otc", [9], "sube", "color+tendencia VRR baja"),
    ("AUDCHF color VVVR [10m]", "AUDCHF_otc", [10], "baja", "color VVVR"),
    ("AUDCHF mecha VVR normal [10m]", "AUDCHF_otc", [10], "baja", "mecha VVR normal"),
]
velas = {r[1]: {} for r in REGLAS}


cola = []


def avisar(texto):
    print(texto)
    cola.append(texto)


def enviar_cola():
    if not cola:
        return
    texto = "[PATRONES DEMO]\n" + "\n".join(cola)
    cola.clear()
    if TG_TOKEN and TG_CHAT:
        try:
            datos = urllib.parse.urlencode({"chat_id": TG_CHAT, "text": texto[:3900]}).encode()
            urllib.request.urlopen(f"https://telegram.org{TG_TOKEN}/sendMessage", datos, timeout=15)

        except Exception as e:
            print("Error Telegram:", type(e).__name__)


def agregar(par, filas):
    for v in filas:
        try:
            crudo = v.get("time", v.get("timestamp"))
            try:
                t = int(float(crudo))
            except ValueError:
                t = int(datetime.fromisoformat(str(crudo).replace("Z", "+00:00")).timestamp())
            if t + 60 <= time.time():  # solo velas cerradas
                velas[par][t] = tuple(float(v[k]) for k in ("open", "high", "low", "close"))
        except Exception:
            pass


def historia(par):
    try:
        texto = urllib.request.urlopen(HISTORIA.format(par), timeout=60).read().decode()
        agregar(par, csv.DictReader(io.StringIO(texto)))
    except Exception as e:
        print("Sin historial guardado", par, type(e).__name__)


vivas = {}      # minuto que se esta formando: par -> [t, open, high, low, close]
ultimo_tick = {}
ultimo_precio = {}


async def escuchar(api, par):
    """Arma las velas de 1 minuto con el precio en vivo (igual que radar_nube)."""
    primera = None
    while True:
        try:
            async for tick in await api.subscribe_symbol(par):
                px = float(tick.get("price") or tick.get("close") or tick.get("value"))
                ahora = time.time()
                ultimo_precio[par] = px
                ts = float(tick.get("time") or tick.get("timestamp") or ahora)
                ts = ts / 1000 if ts > 1e12 else ts
                ts -= round((ts - ahora) / 3600) * 3600   # por si el servidor usa otra zona horaria
                t = int(ts) // 60 * 60
                primera = primera or t
                ultimo_tick[par] = ahora
                v = vivas.get(par)
                if v is None or t > v[0]:
                    v = vivas[par] = [t, px, px, px, px]
                elif t == v[0]:
                    v[2], v[3], v[4] = max(v[2], px), min(v[3], px), px
                else:
                    continue
                if t > primera:          # el primer minuto llega incompleto
                    velas[par][t] = tuple(v[1:])
        except Exception as e:
            print("Sin precio en vivo", par, type(e).__name__)
        await asyncio.sleep(5)


def agrupar(par, tf):
    d = pd.DataFrame.from_dict(velas[par], orient="index", columns=list("ohlc")).sort_index()
    d = d[d.index < int(time.time()) // 60 * 60]   # solo minutos ya cerrados
    g = d.groupby(d.index // (tf * 60)).agg(n=("c", "size"), o=("o", "first"), h=("h", "max"),
                                           l=("l", "min"), c=("c", "last"))
    return g[g.n >= max(1, int(round(tf * 0.9)))]


def claves(g):
    """Todas las descripciones de la ultima vela, igual que en el analisis."""
    o, c = g.o.values, g.c.values
    cuerpo = np.abs(c - o)
    promedio = pd.Series(cuerpo).rolling(20).mean().shift(1).values
    color = ["V" if x > y else "R" if x < y else "D" for x, y in zip(c, o)]
    tam = ["p" if a < 0.7 * m else "G" if a > 1.5 * m else "m" for a, m in zip(cuerpo, promedio)]
    ema = pd.Series(c).ewm(span=20, adjust=False).mean().values
    t = "sube" if ema[-1] > ema[-6] else "baja"
    s = "".join(color[-5:])
    out = {"color " + s[-n:] for n in (2, 3, 4, 5) if "D" not in s[-n:]}
    w = c[-10:]
    x = np.arange(10) - 4.5
    b = (x * w).sum() / 82.5
    res = w - w.mean() - b * x
    var = ((w - w.mean()) ** 2).sum()
    if var > 0 and 1 - (res * res).sum() / var >= 0.75 and "D" not in s[-2:]:
        out.add(f"canal {'alcista' if b > 0 else 'bajista'} {s[-2:]}")
    if "D" not in s[-3:]:
        lleno = cuerpo[-1] / max(g.h.values[-1] - g.l.values[-1], 1e-12)
        tipo = "llena" if lleno >= 0.7 else "mechas" if lleno <= 0.35 else "normal"
        out |= {f"color+tendencia {s[-3:]} {t}", f"tamano {color[-2]}{tam[-2]} {color[-1]}{tam[-1]} {t}",
                f"mecha {s[-3:]} {tipo}"}
        if cuerpo[-1] > cuerpo[-2] > cuerpo[-3]:
            out.add(f"crecientes {s[-3:]} {t}")
    return out


def hay_senal(par, tf, k, patron):
    """True si la vela k (recien cerrada) completa el patron."""
    g = agrupar(par, tf)
    if len(g) < 26 or g.index[-1] != k or k - g.index[-6] != 5:
        return False
    return patron in claves(g)


def filas_guardadas():
    try:
        with open(ARCHIVO, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))
    except FileNotFoundError:
        return []


def anotar(fila):
    nuevo = not os.path.exists(ARCHIVO)
    with open(ARCHIVO, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CAMPOS)
        if nuevo:
            w.writeheader()
        w.writerow(fila)


def resumen():
    filas = filas_guardadas()
    lineas = ["ACUMULADO"]
    for nombre, *_ in REGLAS:
        v = [r for r in filas if r["regla"] == nombre and r["res"] in ("WIN", "LOS")]
        g = sum(r["res"] == "WIN" for r in v)
        lineas.append(f"{nombre}: {g}/{len(v)}" + (f" ({100 * g / len(v):.1f}%)" if v else ""))
    avisar("\n".join(lineas))


def subir():
    if not os.path.exists(ARCHIVO) or os.environ.get("GITHUB_ACTIONS") != "true":
        return
    git = lambda *a: subprocess.run(["git", *a], capture_output=True, text=True, timeout=90)
    git("config", "user.name", "patrones-bot")
    git("config", "user.email", "patrones-bot@https://github.com")
    git("add", ARCHIVO)
    if git("commit", "-m", "patrones demo").returncode == 0:
        git("pull", "--rebase", "--autostash")
        r = git("push")
        if r.returncode != 0:
            print("git push fallo:", r.stderr[-200:])


async def operar(api, nombre, par, tf, apuesta, k):
    precio_senal = ultimo_precio.get(par, agrupar(par, tf).c.iloc[-1])
    inicio = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")
    orden = "si"
    t_entrada = time.time()
    try:
        enviar = api.buy if apuesta == "sube" else api.sell
        resp = await asyncio.wait_for(enviar(par, MONTO, tf * 60), 15)
        t_entrada = time.time()
        if isinstance(resp, dict) and resp.get("openPrice"):
            precio_senal = float(resp["openPrice"])
        else:
            precio_senal = ultimo_precio.get(par, precio_senal)
    except Exception as e:
        orden = "no"
        print("Error de orden", par, type(e).__name__, str(e)[:80])
    avisar(f"{par} {apuesta.upper()} {tf}m | {nombre} | orden: {orden}")
    # Espera la duracion exacta desde la entrada real para evitar falsos WIN por desfase
    await asyncio.sleep(max(1.0, (t_entrada + tf * 60) - time.time()))
    salida = ultimo_precio.get(par)
    if salida is None:
        g = agrupar(par, tf)
        if k + 1 not in g.index:
            print("Sin vela de resultado", par, tf)
            return
        salida = g.c.loc[k + 1]
    mov = (salida - precio_senal) * (1 if apuesta == "sube" else -1)
    res = "EMP" if mov == 0 else ("WIN" if mov > 0 else "LOS")
    anotar(dict(inicio=inicio, regla=nombre, par=par, minutos=tf, apuesta=apuesta,
                entrada=precio_senal, salida=salida, res=res, orden=orden))
    avisar(f"{res} {par} {tf}m")


async def main():
    if PocketOptionAsync is None or '"isDemo":1' not in SSID.replace(" ", ""):
        avisar('Falta un SSID DEMO ("isDemo":1). Este robot no opera en cuenta real.')
        enviar_cola()
        raise SystemExit(1)
    api = PocketOptionAsync(SSID)
    await asyncio.sleep(5)
    saldo = await asyncio.wait_for(api.balance(), 30)
    for par in velas:
        historia(par)
    fondo = [asyncio.create_task(escuchar(api, p)) for p in velas]
    await asyncio.sleep(20)
    avisar(f"Robot de patrones activo | saldo demo {saldo} | {MONTO} por orden | "
           + f"{sum(time.time() - ultimo_tick.get(p, 0) < 30 for p in velas)}/{len(velas)} pares con precio en vivo")
    enviar_cola()
    inicio, ultimo, tareas = time.time(), None, set()
    while time.time() - inicio < 5.5 * 3600:
        minuto = int(time.time()) // 60
        if minuto == ultimo or time.time() % 60 < 1.5:
            await asyncio.sleep(0.3)
            continue
        ultimo = minuto
        if minuto % 10 == 0:
            vivos = sum(time.time() - ultimo_tick.get(p, 0) < 90 for p in velas)
            print(f"{datetime.now(TZ):%H:%M} | pares con precio en vivo: {vivos}/{len(velas)} | ordenes en curso: "
                  f"{sum(not t.done() for t in tareas)}")
        for nombre, par, tfs, apuesta, patron in REGLAS:
            for tf in tfs:
                # la vela de tf minutos acaba de cerrar y quedan 30 min de turno
                if minuto % tf or time.time() - inicio > 5.5 * 3600 - 1800:
                    continue
                k = minuto // tf - 1
                if minuto * 60 - 60 in velas[par] and hay_senal(par, tf, k, patron):
                    t = asyncio.create_task(operar(api, nombre, par, tf, apuesta, k))
                    tareas.add(t)
        if minuto % 60 == 0:
            resumen()
            await asyncio.to_thread(subir)
        await asyncio.to_thread(enviar_cola)
    if tareas:
        await asyncio.gather(*tareas, return_exceptions=True)
    resumen()
    enviar_cola()
    subir()


if __name__ == "__main__":
    asyncio.run(main())
