import pytz
from datetime import datetime
ZONA = pytz.timezone('Australia/Perth')
import time
import threading

import requests
import yfinance as yf
import pandas as pd
from datetime import datetime
from ta.momentum import RSIIndicator, StochasticOscillator
from ta.trend import EMAIndicator, CCIIndicator, ADXIndicator, MACD

# ================= CONFIGURACIÓN FINAL: 7 DIVISAS | 4:00 PM - 10:00 PM PERTH =================
PERFILES = {
    # GRUPO 1: Sin Alligator (Estrategia Original de Impulso intacta)
    "EURJPY=X": {"grupo": "G1_ORIGINAL",  "dir": "AMBOS",       "rsi_c": (50.0, 68.0), "rsi_v": (39.5, 47.5), "adx": (22.0, 46.0)},
    "GBPAUD=X": {"grupo": "G1_ORIGINAL",  "dir": "SOLO_VENTA",  "rsi_c": (0, 0),       "rsi_v": (39.5, 47.0), "adx": (30.0, 40.0)},
    "GBPJPY=X": {"grupo": "G1_ORIGINAL",  "dir": "AMBOS",       "rsi_c": (50.0, 62.0), "rsi_v": (39.5, 46.5), "adx": (23.0, 40.0)},
    "EURUSD=X": {"grupo": "G1_ORIGINAL",  "dir": "SOLO_COMPRA", "rsi_c": (51.0, 59.5), "rsi_v": (0, 0),       "adx": (32.0, 46.0)},
    "USDJPY=X": {"grupo": "G1_ORIGINAL",  "dir": "AMBOS",       "rsi_c": (51.0, 63.0), "rsi_v": (39.5, 47.0), "adx": (22.0, 42.0)},

    # GRUPO 2: Con Alligator (13,8,5) + Fractal (2)
    "AUDUSD=X": {"grupo": "G2_ALLIGATOR", "dir": "AMBOS",       "rsi_c": (52.0, 65.0), "rsi_v": (35.0, 46.0), "adx": (22.0, 40.0)},
    "USDCHF=X": {"grupo": "G2_ALLIGATOR", "dir": "AMBOS",       "rsi_c": (52.0, 65.0), "rsi_v": (35.0, 46.0), "adx": (22.0, 40.0)}
}

ACTIVOS = list(PERFILES.keys())
TOKEN = "9006268395:AAGcYN6nSSm6Vgu7Ir0wQcFpPC8YE3MKGwk"
CHAT_ID = "8084918023"
HORA_INICIO = 16              # 4:00 PM Perth
HORA_FIN = 22                 # 10:00 PM Perth
TIEMPOS = [2, 3]              # Expiraciones óptimas (2 min y 3 min)
ENFRIAMIENTO_SEG = 600        # 10 minutos de pausa entre señales del mismo par
ARCHIVO_REPORTE = r"C:\BotTrading\reporte_final_pocket.txt"
# ===============================================================================================

activas = set()
ult_vela = {}
ult_disp = {}
pre_env = set()
tablas = {t: {"lote": [], "g": 0, "p": 0, "e": 0, "num": 1} for t in TIEMPOS}
lock = threading.Lock()

def smma(series, period):
    return series.ewm(alpha=1.0 / period, adjust=False).mean()

def calcular_alligator_y_fractales(df):
    median_price = (df["High"] + df["Low"]) / 2.0
    jaw = smma(median_price, 13).shift(8)
    teeth = smma(median_price, 8).shift(5)
    lips = smma(median_price, 5).shift(3)

    highs, lows = df["High"], df["Low"]
    frac_up = (highs == highs.rolling(5, center=True).max())
    frac_down = (lows == lows.rolling(5, center=True).min())
    return jaw, teeth, lips, highs.where(frac_up).ffill(), lows.where(frac_down).ffill()

def tg(msg, html=False):
    print("\n" + "="*60 + "\n" + msg + "\n" + "="*60, flush=True)
    url = "/".join(["https:/", "api.telegram.org", "bot" + TOKEN, "sendMessage"])
    data = {"chat_id": CHAT_ID, "text": msg}
    if html:
        data["parse_mode"] = "HTML"
    try:
        requests.post(url, data=data, timeout=8)
    except Exception as e:
        print(f"[Error Telegram]: {e}", flush=True)

def reporte(mins, num, lote, g, p, e):
    tot = g + p
    pct = (g / tot * 100) if tot else 0.0
    L = [
        f"📊 TABLA FINAL POCKET {mins} MIN (#{num}) | {tot} OPS (16:00-22:00)",
        "# |DIVISA|G |D|INI  |FIN  |RES |RSI |ADX",
        "-"*46
    ]
    for i, x in enumerate(lote, 1):
        L.append(f"{i:<2}|{x['div']:<6}|{x['grp']}|{x['d']}|{x['ini']}|{x['fin']}|{x['res']}|{x['rsi']:<4.1f}|{x['adx']:<4.1f}")
    L.append("-"*46)
    L.append(f"🏆 RESUMEN {mins}M (#{num}): {g}G / {p}P / {e}E ({pct:.1f}%)")

    bloque = "\n".join(L)
    print("\n" + bloque + "\n", flush=True)
    try:
        with open(ARCHIVO_REPORTE, mode="a", encoding="utf-8") as f:
            f.write(bloque + "\n\n")
    except Exception as ex:
        print(f"Error guardando TXT: {ex}", flush=True)

    tg(f"<pre>{chr(10).join(L[:28])}</pre>", True)
    time.sleep(1)
    tg(f"<pre>{chr(10).join(L[28:])}</pre>", True)

def auditar(sim, nom, grp_c, dir_op, ent, h_ini, rsi_v, adx_v):
    mult = 100 if "JPY" in nom else 10000
    parc = []
    seg_ant = 0
    try:
        for m in TIEMPOS:
            time.sleep((m * 60) - seg_ant)
            seg_ant = m * 60
            h_fin = datetime.now(ZONA).strftime("%H:%M")

            df = yf.download(tickers=sim, period="1d", interval="1m", progress=False)
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            fin = float(df["Close"].iloc[-1])
            pips = ((fin - ent) if dir_op == "COMPRA" else (ent - fin)) * mult

            cerrar, copia, gs, ps, es, ns = False, [], 0, 0, 0, 0
            with lock:
                rt = tablas[m]
                if abs(pips) < 0.05:
                    rt["e"] += 1; rc, ic = "EMP", "⚖️"
                elif pips > 0:
                    rt["g"] += 1; rc, ic = "GAN", "✅"
                else:
                    rt["p"] += 1; rc, ic = "PER", "❌"

                if rc in ("GAN", "PER"):
                    rt["lote"].append({
                        "div": nom, "grp": grp_c, "d": dir_op[0],
                        "ini": h_ini, "fin": h_fin, "res": rc,
                        "rsi": rsi_v, "adx": adx_v
                    })

                gs, ps, es, ns = rt["g"], rt["p"], rt["e"], rt["num"]
                tt = gs + ps
                parc.append(f"{ic} {m}m ({h_fin}): {pips:+.2f} pips | {gs}G/{ps}P ({(gs/tt*100 if tt else 0):.1f}%)")

                if tt >= 50:
                    cerrar, copia = True, list(rt["lote"])
                    rt["lote"].clear()
                    rt["g"] = rt["p"] = rt["e"] = 0
                    rt["num"] += 1

            if cerrar:
                reporte(m, ns, copia, gs, ps, es)

        tg(
            f"⏱️ RESULTADO (2m y 3m) | {nom} [{grp_c}] ({dir_op})\n"
            f"Inicio: {h_ini} ➔ Fin 3m: {datetime.now(ZONA).strftime('%H:%M:%S')} | Entrada: {ent:.5f}\n"
            + "\n".join(parc)
        )
    except Exception as e:
        print(f"Error auditando {nom}: {e}", flush=True)
    finally:
        activas.discard(sim)

def analizar(sim, df, pre=False):
    if sim in activas:
        return
    nom = sim.replace("=X", "")
    if (time.time() - ult_disp.get(sim, 0)) < ENFRIAMIENTO_SEG:
        return

    cfg = PERFILES[sim]
    df = df.dropna()
    if len(df) < 300:
        return

    df5 = df.resample("5min").agg({"Open": "first", "High": "max", "Low": "min", "Close": "last"}).dropna()
    if len(df5) < 55:
        return

    ema50 = float(EMAIndicator(df5["Close"], 50).ema_indicator().iloc[-2])
    adx5 = float(ADXIndicator(df5["High"], df5["Low"], df5["Close"], 14).adx().iloc[-2])
    c5 = float(df5["Close"].iloc[-2])

    if not (cfg["adx"][0] <= adx5 <= cfg["adx"][1]):
        return

    idx = -1 if pre else -2
    mv = df.index[idx]
    if not pre and ult_vela.get(sim) == mv:
        return

    cl, hi, lo, op = df["Close"], df["High"], df["Low"], df["Open"]
    e9 = float(EMAIndicator(cl, 9).ema_indicator().iloc[idx])
    e21 = float(EMAIndicator(cl, 21).ema_indicator().iloc[idx])
    rsi = float(RSIIndicator(cl, 14).rsi().iloc[idx])
    cci = float(CCIIndicator(hi, lo, cl, 20).cci().iloc[idx])
    md = MACD(cl).macd_diff()
    ma, mp = float(md.iloc[idx]), float(md.iloc[idx - 1])
    st = StochasticOscillator(hi, lo, cl, 14, 3)
    sk, sd = float(st.stoch().iloc[idx]), float(st.stoch_signal().iloc[idx])
    o, c, h, l = float(op.iloc[idx]), float(cl.iloc[idx]), float(hi.iloc[idx]), float(lo.iloc[idx])
    pa = float(cl.iloc[-1])

    señal_dir = None
    puntaje = 0
    grp_etiqueta = cfg["grupo"][:2]

    # ================= GRUPO 1: SIN ALLIGATOR (ESTRATEGIA ORIGINAL) =================
    if cfg["grupo"] == "G1_ORIGINAL":
        alc = (c5 > ema50) and cfg["dir"] in ("AMBOS", "SOLO_COMPRA")
        baj = (c5 < ema50) and cfg["dir"] in ("AMBOS", "SOLO_VENTA")

        if alc:
            r0, r1 = cfg["rsi_c"]
            if (r0 <= rsi <= r1) and (65 <= cci <= 135):
                pts = sum([
                    (c > e9 and e9 >= e21 * 0.9997),
                    (r0 <= rsi <= r1),
                    (ma > mp),
                    (sk > sd and 30 <= sk <= 78),
                    (65 <= cci <= 135),
                    (c > o)
                ])
                if pts >= 4:
                    señal_dir, puntaje = "COMPRA", pts

        elif baj:
            r0, r1 = cfg["rsi_v"]
            if (r0 <= rsi <= r1) and (-135 <= cci <= -65):
                pts = sum([
                    (c < e9 and e9 <= e21 * 1.0003),
                    (r0 <= rsi <= r1),
                    (ma < mp),
                    (sk < sd and 22 <= sk <= 70),
                    (-135 <= cci <= -65),
                    (c < o)
                ])
                if pts >= 5:
                    señal_dir, puntaje = "VENTA", pts

    # ================= GRUPO 2: CON ALLIGATOR (13,8,5) + FRACTAL (2) =================
    elif cfg["grupo"] == "G2_ALLIGATOR":
        jaw, teeth, lips, f_up, f_down = calcular_alligator_y_fractales(df)
        j_v, t_v, l_v = float(jaw.iloc[idx]), float(teeth.iloc[idx]), float(lips.iloc[idx])
        fu_v = float(f_up.iloc[idx - 2]) if pd.notna(f_up.iloc[idx - 2]) else h
        fd_v = float(f_down.iloc[idx - 2]) if pd.notna(f_down.iloc[idx - 2]) else l

        allig_alc = (l_v > t_v > j_v) and (c > l_v)
        allig_baj = (l_v < t_v < j_v) and (c < l_v)

        if allig_alc and (c5 > ema50):
            r0, r1 = cfg["rsi_c"]
            if (r0 <= rsi <= r1) and (65 <= cci <= 135):
                pts = sum([
                    allig_alc,
                    (c > fu_v),
                    (r0 <= rsi <= r1),
                    (sk > sd and 30 <= sk <= 78),
                    (65 <= cci <= 135),
                    (c > o)
                ])
                if pts >= 5:
                    señal_dir, puntaje = "COMPRA", pts

        elif allig_baj and (c5 < ema50):
            r0, r1 = cfg["rsi_v"]
            if (r0 <= rsi <= r1) and (-135 <= cci <= -65):
                pts = sum([
                    allig_baj,
                    (c < fd_v),
                    (r0 <= rsi <= r1),
                    (sk < sd and 22 <= sk <= 70),
                    (-135 <= cci <= -65),
                    (c < o)
                ])
                if pts >= 5:
                    señal_dir, puntaje = "VENTA", pts

    if pre:
        if señal_dir:
            kp = f"{sim}_{mv}"
            if kp not in pre_env:
                pre_env.add(kp)
                tg(f"⚠️ PREPÁRATE (20s): {nom} [{cfg['grupo']}] ({señal_dir} {puntaje} pts) — {datetime.now(ZONA).strftime('%H:%M:%S')}")
        return

    if señal_dir:
        hi_s = datetime.now(ZONA).strftime("%H:%M")
        activas.add(sim)
        ult_vela[sim] = mv
        ult_disp[sim] = time.time()

        pass
        tg(
            f"{'🟢' if señal_dir == 'COMPRA' else '🔴'} ENTRAR {señal_dir} AHORA (2m / 3m) | {nom} [{cfg['grupo']}]\n"
            f"Hora: {datetime.now(ZONA).strftime('%H:%M:%S')} | Precio: {pa:.5f}\n"
            f"RSI: {rsi:.1f} | CCI: {cci:.0f} | ADX(5m): {adx5:.1f}"
        )
        threading.Thread(
            target=auditar,
            args=(sim, nom, grp_etiqueta, señal_dir, pa, hi_s, rsi, adx5),
            daemon=True
        ).start()
    else:
        print(f"[{nom:7}|{grp_etiqueta}] {pa:9.5f} | RSI:{rsi:4.1f} | CCI:{cci:5.0f} | ADX:{adx5:4.1f}", flush=True)

tg("🏆 Bot Final Pocket Option (>75%) ACTIVO | 5 Sin Alligator + 2 Con Alligator/Fractal | 4:00 PM - 10:00 PM | 2m y 3m.")

while True:
    hora_actual = datetime.now(ZONA).hour
    if not (HORA_INICIO <= hora_actual < HORA_FIN):
        print(f"💤 Fuera de horario ({datetime.now(ZONA).strftime('%H:%M:%S')}). Esperando ventana 16:00 - 22:00 Perth...", flush=True)
        time.sleep(60)
        continue

    s = datetime.now(ZONA).second
    if s < 2:
        time.sleep(2 - s)
        pre = False
    elif s < 40:
        time.sleep(40 - s)
        pre = True
    else:
        time.sleep((60 - s) + 2)
        pre = False

    print(f"\n--- {'⚠️ PRE-ALERTA (:40)' if pre else '🏆 DISPARO (:02)'} | {datetime.now(ZONA).strftime('%H:%M:%S')} | Tablas [2m:{len(tablas[2]['lote'])} 3m:{len(tablas[3]['lote'])}]/50 ---", flush=True)
    try:
        db = yf.download(tickers=ACTIVOS, period="2d", interval="1m", group_by="ticker", threads=True, progress=False)
        for a in ACTIVOS:
            if a in db.columns.get_level_values(0):
                analizar(a, db[a], pre)
    except Exception as e:
        print(f"Error en descarga: {e}", flush=True)

