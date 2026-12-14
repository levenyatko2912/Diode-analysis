# -*- coding: utf-8 -*-
import os
import re
from datetime import datetime
from pathlib import Path
from time import sleep

import numpy as np
import pyvisa

# =====================================================================
#                           НАЛАШТУВАННЯ
# =====================================================================
onlyName = "Creol_exp_1"                    # назва зразка (піде в ім'я файлу)

# КУДИ ЗБЕРІГАТИ .dat  - впишіть свою папку (папку буде створено, якщо її немає):
output_path = r"C:\Users\Lev\Downloads\Creol\Exp_Data"
# output_path = r"C:\my documents\Data\Biridiana\IV"

V_START = -1                              # початкова напруга, В
V_STOP = 5                                 # кінцева напруга, В
V_STEP = 0.1                                # крок, В

CURRENT_LIMIT = 1.0                          # обмеження струму, А
AVERAGES = 2                                 # скільки вимірювань усереднювати в точці
TEMPERATURE_K = 300                       # температура зразка, К (сайт читає її з файлу)

GPIB_ADDRESS = 18
NPLC = 1                                     # час інтегрування (1 = 20 мс при 50 Гц)
SETTLE_TIME = 0.05                           # пауза після зміни напруги, с
TIMEOUT_MS = 20000

PLOT = True                                  # живий графік (потрібен pyqtgraph)
# =====================================================================

INVALID = 1e37   # Keithley повертає 9.91e37 для "недійсного" відліку


# ---------------------------------------------------------------------
def make_biases(start, stop, step):
    """Список напруг від start до stop з кроком step (кінці включено)."""
    step = abs(float(step))
    if step == 0:
        raise ValueError("Крок V_STEP не може дорівнювати нулю.")
    if start == stop:
        return np.array([float(start)])
    sign = 1.0 if stop > start else -1.0
    n = int(np.floor(abs(stop - start) / step + 1e-9))
    biases = start + sign * step * np.arange(n + 1)
    if abs(biases[-1] - stop) > 1e-9:
        biases = np.append(biases, stop)
    return np.round(biases, 9)


# ---------------------------------------------------------------------
class Keithley2460:
    """Мінімальний драйвер: джерело напруги + вимірювання струму (TSP)."""

    def __init__(self, gpib, current_limit, nplc, settle, timeout_ms):
        self.settle = float(settle)
        name = "GPIB0::{}::INSTR".format(gpib)
        rm = pyvisa.ResourceManager()
        try:
            self.inst = rm.open_resource(name)
        except Exception as e:
            try:
                found = rm.list_resources()
            except Exception:
                found = ()
            raise RuntimeError(
                "Не вдалося відкрити {}.\nЗнайдені прилади: {}\n{}".format(name, found, e))

        self.inst.timeout = int(timeout_ms)
        self.inst.write_termination = "\n"
        self.inst.read_termination = "\n"
        try:
            self.inst.clear()
        except Exception:
            pass

        self.idn = self.inst.query("*IDN?").strip()
        lang = self.inst.query("*LANG?").strip().upper()
        if lang != "TSP":
            self.close()
            raise RuntimeError(
                "Прилад у режимі {}, а потрібен TSP.\n"
                "Змініть набір команд на TSP (меню приладу: System > Settings > "
                "Command Set), перезавантажте прилад і запустіть знову.".format(lang))

        self.inst.write("reset()")
        sleep(0.5)
        self.inst.write("errorqueue.clear()")

        w = self.inst.write
        w("smu.source.func = smu.FUNC_DC_VOLTAGE")
        w("smu.measure.func = smu.FUNC_DC_CURRENT")
        w("smu.measure.terminals = smu.TERMINALS_FRONT")
        w("smu.measure.sense = smu.SENSE_2WIRE")
        w("smu.measure.autorange = smu.ON")
        w("smu.measure.nplc = {}".format(nplc))
        w("smu.source.autorange = smu.ON")
        w("smu.source.ilimit.level = {}".format(current_limit))
        w("smu.source.level = 0")
        w("smu.source.output = smu.ON")

    def read_point(self, v, avgs):
        """Задає напругу v і повертає середній струм (А). NaN, якщо відліків немає."""
        self.inst.write("smu.source.level = {:.9g}".format(v))
        sleep(self.settle)
        values = []
        for _ in range(max(1, avgs) * 3):          # кілька спроб, якщо відлік недійсний
            try:
                x = float(self.inst.query("print(smu.measure.read())"))
            except ValueError:
                continue
            if np.isfinite(x) and abs(x) < INVALID:
                values.append(x)
            if len(values) >= avgs:
                break
            sleep(0.02)
        return float(np.mean(values)) if values else float("nan")

    def errors(self):
        """Повертає повідомлення з черги помилок приладу (до 10)."""
        out = []
        for _ in range(10):
            try:
                if int(float(self.inst.query("print(errorqueue.count)"))) == 0:
                    break
                out.append(self.inst.query("print(errorqueue.next())").strip())
            except Exception:
                break
        return out

    def close(self):
        try:
            self.inst.write("smu.source.level = 0")
            self.inst.write("smu.source.output = smu.OFF")
        except Exception:
            pass
        try:
            self.inst.close()
        except Exception:
            pass


# ---------------------------------------------------------------------
_PLOT_KEEPALIVE = []   # щоб вікно графіка не зникло зі збирачем сміття


def make_plot(title):
    """Живий графік. Якщо pyqtgraph/PyQt немає - просто повертає None."""
    if not PLOT:
        return None
    try:
        import pyqtgraph as pg
        from pyqtgraph.Qt import QtWidgets
    except Exception as e:
        print("Графік вимкнено (pyqtgraph/PyQt не знайдено):", e)
        return None

    created = QtWidgets.QApplication.instance() is None
    pg.setConfigOption("background", "w")
    pg.setConfigOption("foreground", "k")
    app = pg.mkQApp()

    win = pg.GraphicsLayoutWidget(title=title)
    win.resize(1000, 420)
    win.show()
    p1 = win.addPlot(row=0, col=0)
    p2 = win.addPlot(row=0, col=1)
    p1.setLabel("left", "Current (A)")
    p1.setLabel("bottom", "Bias (V)")
    p2.setLabel("left", "|Current| (A), log scale")
    p2.setLabel("bottom", "Bias (V)")
    p2.setLogMode(x=False, y=True)
    for p in (p1, p2):
        p.getAxis("left").enableAutoSIPrefix(False)
        p.getAxis("bottom").enableAutoSIPrefix(False)
    style = dict(pen=None, symbol="o", symbolSize=7, symbolBrush="b", symbolPen="b")
    c1 = p1.plot(**style)
    c2 = p2.plot(**style)
    _PLOT_KEEPALIVE.append(win)

    def update(bias, current):
        b, c = np.array(bias), np.array(current)
        ok = np.isfinite(c)
        c1.setData(b[ok], c[ok])
        pos = ok & (np.abs(c) > 0)
        c2.setData(b[pos], np.abs(c[pos]))
        app.processEvents()

    return {"update": update, "app": app, "created": created, "win": win}


# ---------------------------------------------------------------------
def save_dat(path, sample, timestamp, bias, current):
    """Записує .dat у форматі, який читає сайт (дві колонки V та I)."""
    rows = [(v, i) for v, i in zip(bias, current) if np.isfinite(i)]
    if not rows:
        return False
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("Sample:\t{}\n".format(sample))
        f.write("Date/time:\t{}\n".format(timestamp))
        f.write("Current Limit (A):\t{}\n".format(CURRENT_LIMIT))
        f.write("Temperature (K):\t{}\n".format(TEMPERATURE_K))
        f.write("Co-adds at each point:\t{}\n".format(AVERAGES))
        f.write("\n")
        f.write("Bias (V)\tCurrent (A)\n")
        for v, i in rows:
            f.write("{:.6f}\t{:.10e}\n".format(v, i))
    return True


# ---------------------------------------------------------------------
def main():
    now = datetime.now()
    safe_name = re.sub(r'[\\/:*?"<>|\s]+', "_", onlyName).strip("_") or "IV"
    file_name = "{}_{}.dat".format(safe_name, now.strftime("%y%m%d_%H%M%S"))
    folder = output_path
    try:
        Path(folder).mkdir(parents=True, exist_ok=True)
        with open(os.path.join(folder, ".write_test"), "w") as t:
            t.write("ok")
        os.remove(os.path.join(folder, ".write_test"))
    except Exception as e:
        folder = os.path.join(os.path.expanduser("~"), "IV_data")
        Path(folder).mkdir(parents=True, exist_ok=True)
        print("Не вдалося записати в '{}': {}".format(output_path, e))
        print("Зберігаю у резервну папку:", folder)
    path = os.path.join(folder, file_name)

    biases = make_biases(V_START, V_STOP, V_STEP)
    print("Точок: {}  ({} В ... {} В)".format(len(biases), biases[0], biases[-1]))

    plot = make_plot(file_name)
    bias_list, current_list = [], []
    k = None
    try:
        k = Keithley2460(GPIB_ADDRESS, CURRENT_LIMIT, NPLC, SETTLE_TIME, TIMEOUT_MS)
        print("Прилад:", k.idn)
        for n, v in enumerate(biases, 1):
            i = k.read_point(float(v), AVERAGES)
            bias_list.append(float(v))
            current_list.append(i)
            if not np.isfinite(i):
                print("  Увага: немає дійсного відліку при {} В".format(v))
            if plot:
                plot["update"](bias_list, current_list)
        errs = k.errors()
        if errs:
            print("Повідомлення приладу:")
            for e in errs:
                print("  ", e)
    except KeyboardInterrupt:
        print("Перервано користувачем - зберігаю те, що встигли виміряти.")
    finally:
        if k is not None:
            k.close()
        if bias_list:
            if save_dat(path, onlyName, now.strftime("%Y-%m-%d %H:%M:%S"),
                        bias_list, current_list):
                print("Збережено:", path)
            else:
                print("Жодного дійсного відліку - файл не створено.")

    if plot and plot["created"]:
        plot["app"].exec()    # поза Spyder: тримати вікно відкритим до закриття


if __name__ == "__main__":
    main()
