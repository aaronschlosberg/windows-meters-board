#!/usr/bin/env python3
"""
Master Meter: RAM, CPU, GPU, VRAM, GPU power and system power as small meters beside the Windows clock.

Every meter you tick gets its own icon, so you can glance down and see two or more at once.
Hover, left-click, double-click, middle-click and right-click all do something. The right-click
menu has everything, and what each click does can be changed there.

How it is built: the windows (graph, options) live on the main thread. Each tray icon has a
thread of its own, and one more thread takes the readings. They hand work to the main thread
through App.do(), because windows may only be touched from there.
"""
import ctypes
import json
import logging
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from collections import defaultdict, deque
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tkinter import ttk

import psutil
import pystray
from PIL import Image, ImageDraw, ImageFont

try:
    import pynvml
except ImportError:
    pynvml = None  # no NVIDIA tools: the RAM and CPU meters still work

VERSION = "2.1"
HOME = Path(os.environ.get("MASTER_METER_HOME")
            or Path(os.environ.get("APPDATA", Path.home())) / "WindowsMasterMeter")
SCRIPT = Path(__file__).resolve()
log = logging.getLogger("master_meter")

METERS = ["RAM", "CPU", "GPU", "VRAM", "GPU Power", "System Power", "System Total"]
NEEDS_CARD = {"GPU", "VRAM", "GPU Power"}
POWER = {"GPU Power", "System Power"}   # these show watts; their "value" is a percent of a scale, for dial and graph
RENAMED = {"Wattage": "GPU Power"}      # names used by version 2.0, for settings saved then
SHORT = {"RAM": "RAM", "CPU": "CPU", "GPU": "GPU", "VRAM": "VRM", "GPU Power": "GPW", "System Power": "SYS",
         "System Total": "MAX"}
LINE = {"RAM": "#4da3ff", "CPU": "#ff79c6", "GPU": "#50fa7b", "VRAM": "#8be9fd", "GPU Power": "#ffb86c",
        "System Power": "#f1fa8c"}
FACE = {"RAM": "#12304f", "CPU": "#4a1d3a", "GPU": "#12401f", "VRAM": "#14414a", "GPU Power": "#4a3010",
        "System Power": "#45421a", "System Total": "#303030"}
STYLES = {"dial": "Dial with number", "label": "Name and number", "number": "Big number only"}
ACTIONS = {"graph": "Show or hide the graph", "apps": "What's using it?", "taskmgr": "Open Task Manager",
           "next": "Switch to the next meter", "copy": "Copy the readings", "options": "Open Options",
           "nothing": "Do nothing"}
CLICKS = {"left": "Left-click", "double": "Double-click", "middle": "Middle-click"}
SPANS = [60, 300, 900, 3600]
SPEEDS = [0.5, 1.0, 2.0, 4.0]

DEFAULTS = {
    "shown": ["RAM", "GPU"],            # one tray icon each
    "style": "dial",
    "refresh": 1.0,                     # seconds between readings
    "limits": [70, 90],                 # percent: green below the first, red from the second
    "watt_limits": [200, 350],          # GPU power, watts
    "system_watt_limits": [400, 700],   # system power, watts
    "other_watts": 60,                  # board, RAM, drives, fans: added to CPU + GPU for the system estimate
    "system_scale": 1000,               # watts for a full dial and the top of the graph
    "hover_all": True,                  # hover shows every meter, not only this one
    "clicks": {"left": "graph", "double": "taskmgr", "middle": "next"},
    "graph_lines": ["RAM", "CPU", "GPU", "VRAM"],
    "graph_span": 300,                  # seconds across the graph
    "graph_on_top": True,
    "graph_place": None,                # window size and position, remembered
    "free_below": 10,                   # "GPU is free" = below this percent ...
    "free_for": 60,                     # ... for this many seconds
}


# ---------------------------------------------------------------- settings
def load_settings(path):
    settings = json.loads(json.dumps(DEFAULTS))
    try:
        saved = json.loads(path.read_text(encoding="utf-8-sig"))  # -sig: some editors add a mark at the start
    except (OSError, ValueError):
        return settings
    for key, value in saved.items():
        if key in ("shown", "graph_lines") and isinstance(value, list):
            value = [RENAMED.get(m, m) for m in value]
        if key == "clicks":
            settings["clicks"].update({k: v for k, v in value.items() if k in CLICKS and v in ACTIONS})
        elif key in DEFAULTS:
            settings[key] = value
    settings["shown"] = [m for m in dict.fromkeys(settings["shown"]) if m in METERS] or list(DEFAULTS["shown"])
    settings["graph_lines"] = [m for m in settings["graph_lines"] if m in LINE]
    if settings["style"] not in STYLES:
        settings["style"] = DEFAULTS["style"]
    return settings


def save_settings(path, settings):
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = path.with_suffix(".new")  # write beside it and swap, so a crash can't leave half a file
    fresh.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    fresh.replace(path)


# ---------------------------------------------------------------- CPU power
class CpuPower:
    """The processor's own power reading (Intel RAPL), which Windows offers as the "Energy Meter" counter.

    No administrator rights or extra driver are needed. Where Windows has no such counter (some AMD
    processors, older Windows), read() gives None and the system estimate says it cannot see the CPU.
    """
    PATH = r"\Energy Meter(RAPL_Package0_PKG)\Power"   # milliwatts

    class Value(ctypes.Structure):
        _fields_ = [("status", ctypes.c_ulong), ("double", ctypes.c_double)]

    def __init__(self):
        self.query = self.counter = None
        try:
            pdh = self.pdh = ctypes.WinDLL("pdh")
            query, counter = ctypes.c_void_p(), ctypes.c_void_p()
            if pdh.PdhOpenQueryW(None, None, ctypes.byref(query)):
                return
            if pdh.PdhAddEnglishCounterW(query, self.PATH, None, ctypes.byref(counter)):
                pdh.PdhCloseQuery(query)
                log.info("Windows has no CPU power counter here")
                return
            self.query, self.counter = query, counter
            pdh.PdhCollectQueryData(query)
        except (OSError, AttributeError) as exc:
            log.info("CPU power not readable: %s", exc)

    def read(self):
        if self.query is None:
            return None
        value = self.Value()
        if self.pdh.PdhCollectQueryData(self.query) or self.pdh.PdhGetFormattedCounterValue(
                self.counter, 0x200, None, ctypes.byref(value)) or value.status not in (0, 1):  # 0x200 = as a double
            return None
        watts = value.double / 1000
        return watts if 0 < watts < 1000 else None


# ---------------------------------------------------------------- readings
class Readings:
    """Takes the measurements and remembers the last hour."""

    def __init__(self):
        self.card = None
        self.card_limit = None
        self.next_try = 0.0
        self.cpu = deque(maxlen=4)
        self.now = {}            # meter -> {"value": percent, "big": number on the icon, "text": for people}
        self.history = deque()   # (time, {meter: percent})
        self.peak = {}           # meter -> (percent, text)
        self.watt_hours = {}     # power meter -> energy since start or reset
        self.last_power = {}     # power meter -> (time, watts)
        self.cpu_power = CpuPower()
        self.lock = threading.Lock()
        psutil.cpu_percent(interval=None)  # the first answer is always 0, so ask once now

    def find_card(self):
        if pynvml is None or self.card is not None or time.monotonic() < self.next_try:
            return
        self.next_try = time.monotonic() + 15  # a sleeping or restarting driver: try again later
        try:
            pynvml.nvmlInit()
            card = pynvml.nvmlDeviceGetHandleByIndex(0)
            try:
                self.card_limit = pynvml.nvmlDeviceGetEnforcedPowerLimit(card) / 1000
            except pynvml.NVMLError:
                self.card_limit = None
            self.card = card
        except pynvml.NVMLError as exc:
            log.info("no NVIDIA card found: %s", exc)

    def read_card(self):
        memory = pynvml.nvmlDeviceGetMemoryInfo(self.card)
        busy = pynvml.nvmlDeviceGetUtilizationRates(self.card).gpu
        try:
            heat = f" {pynvml.nvmlDeviceGetTemperature(self.card, pynvml.NVML_TEMPERATURE_GPU)}°C"
        except pynvml.NVMLError:
            heat = ""
        try:
            watts = pynvml.nvmlDeviceGetPowerUsage(self.card) / 1000
        except pynvml.NVMLError:
            watts = None
        share = 100 * memory.used / memory.total
        out = {"GPU": {"value": busy, "big": busy, "text": f"{busy:.0f}%{heat}"},
               "VRAM": {"value": share, "big": share,
                        "text": f"{share:.0f}% {memory.used / 2**30:.1f}/{memory.total / 2**30:.0f} GB"}}
        if watts is not None:
            out["GPU Power"] = {"value": 100 * watts / (self.card_limit or 300), "big": watts, "watts": watts,
                                "text": f"{watts:.0f} W"}
        return out

    def take(self, now=None, settings=DEFAULTS):
        now = now or time.time()
        memory = psutil.virtual_memory()
        self.cpu.append(psutil.cpu_percent(interval=None))
        cpu = sum(self.cpu) / len(self.cpu)  # a short average, so one spike doesn't make it jump
        out = {"RAM": {"value": memory.percent, "big": memory.percent,
                       "text": f"{memory.percent:.0f}% {memory.used / 2**30:.0f}/{memory.total / 2**30:.0f} GB"},
               "CPU": {"value": cpu, "big": cpu, "text": f"{cpu:.0f}%"}}
        cpu_watts = self.cpu_power.read()
        if cpu_watts is not None:
            out["CPU"]["text"] += f" {cpu_watts:.0f} W"
        self.find_card()
        if self.card is not None:
            try:
                out.update(self.read_card())
            except pynvml.NVMLError as exc:
                log.warning("lost the card, will look again: %s", exc)
                self.card = None
        if cpu_watts is not None:
            out["System Power"] = system_power(cpu_watts, out.get("GPU Power", {}).get("watts"), settings)
        top = max((m for m in ("RAM", "CPU", "GPU", "VRAM") if m in out), key=lambda m: out[m]["value"])
        out["System Total"] = {"value": out[top]["value"], "big": out[top]["value"], "top": top,
                               "text": f"{top} {out[top]['value']:.0f}% (busiest)"}
        for meter in POWER:
            self.count_energy(now, out.get(meter, {}).get("watts"), meter)
        with self.lock:
            self.now = out
            self.history.append((now, {m: r["value"] for m, r in out.items()}))
            while self.history[0][0] < now - SPANS[-1]:
                self.history.popleft()
            for meter, reading in out.items():
                if reading["value"] >= self.peak.get(meter, (-1, ""))[0]:
                    self.peak[meter] = (reading["value"], reading["text"])
        return out

    def count_energy(self, now, watts, meter="GPU Power"):
        last = self.last_power.get(meter)
        if watts is not None and last and 0 < now - last[0] < 30:  # skip time asleep
            self.watt_hours[meter] = self.watt_hours.get(meter, 0.0) + (watts + last[1]) / 2 * (now - last[0]) / 3600
        self.last_power[meter] = None if watts is None else (now, watts)

    def since(self, seconds):
        with self.lock:
            start = time.time() - seconds
            return [point for point in self.history if point[0] >= start]

    def reset(self):
        with self.lock:
            self.peak = {}
            self.watt_hours = {}

    def summary(self):
        lines = [f"{m}: {self.now[m]['text']}" for m in LINE if m in self.now]
        for meter, wh in self.watt_hours.items():
            lines.append(f"{meter} energy so far: {wh:.1f} Wh")
        return "\n".join(lines)


def system_power(cpu, gpu, settings):
    """An estimate: Windows cannot see the power at the wall without a smart power supply or meter."""
    other = settings["other_watts"]
    watts = cpu + (gpu or 0) + other
    gpu_part = f"GPU {gpu:.0f}" if gpu is not None else "no GPU reading"
    return {"value": 100 * watts / settings["system_scale"], "big": watts, "watts": watts,
            "text": f"{watts:.0f} W est. (CPU {cpu:.0f} + {gpu_part} + other {other:g})"}


def hover_text(now, meter, everything=True):
    """This meter's own line first, then the others. Windows shows at most 127 letters."""
    name = {"System Total": "Busiest", "System Power": "System"}
    others = [m for m in ("GPU", "RAM", "VRAM", "CPU", "GPU Power", "System Power")
              if m in now and m != meter] if everything else []
    lines = [f"{name.get(m, m)} {now[m]['text'] if m in now else 'not available'}" for m in [meter, *others]]
    while len("\n".join(lines)) > 127:
        lines.pop()
    return "\n".join(lines)


# ---------------------------------------------------------------- the picture beside the clock
def font(size):
    try:
        return ImageFont.truetype("segoeuib.ttf", size)
    except OSError:
        return ImageFont.load_default(size)


def level_colour(meter, reading, settings):
    if meter in POWER:
        value = reading["watts"]
        limits = settings["watt_limits"] if meter == "GPU Power" else settings["system_watt_limits"]
    else:
        value, limits = reading["value"], settings["limits"]
    return "#35d04a" if value < limits[0] else "#ffb020" if value < limits[1] else "#ff4040"


def draw_icon(meter, reading, settings):
    """64x64, drawn bold because Windows shrinks it to about 16 to 24."""
    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    text = f"{reading['big']:.0f}" if reading else "–"
    colour = level_colour(meter, reading, settings) if reading else "#888888"

    def centre(y, words, size, fill):
        draw.text((32, y), words, font=font(size), fill=fill, anchor="mm")

    if settings["style"] == "number":
        draw.rounded_rectangle((0, 0, 63, 63), 10, fill=FACE[meter])
        centre(31, text, 54 if len(text) < 3 else 36, colour)
    elif settings["style"] == "label":
        draw.rounded_rectangle((0, 0, 63, 63), 10, fill=FACE[meter])
        centre(13, SHORT[reading.get("top", meter) if reading else meter], 24, "#ffffff")
        centre(43, text, 42 if len(text) < 3 else 34, colour)
    else:
        draw.ellipse((1, 1, 62, 62), fill=FACE[meter], outline="#777777", width=2)
        if reading:
            sweep = 360 * min(100, max(0, reading["value"])) / 100
            draw.arc((1, 1, 62, 62), -90, -90 + sweep, fill=colour, width=10)
        centre(31, text, 34 if len(text) < 3 else 23, "#ffffff")
    return image


class TrayIcon(pystray.Icon):
    """pystray's icon plus middle-click, double-click, and a menu that is fresh every time it opens."""
    LEFT_UP, RIGHT_UP, MIDDLE_UP = 0x0202, 0x0205, 0x0208

    def __init__(self, app, slot, meter):
        self.app, self.slot, self.meter = app, slot, meter
        super().__init__(f"MasterMeter{slot}", draw_icon(meter, None, app.settings), "Master Meter",
                         pystray.Menu(lambda: app.menu(self)))

    def _on_notify(self, wparam, lparam):
        if lparam == self.LEFT_UP:
            self.app.do(self.app.left_up, self)
        elif lparam == self.MIDDLE_UP:
            self.app.do(self.app.click, "middle", self)
        elif lparam == self.RIGHT_UP:
            self._update_menu()
            super()._on_notify(wparam, lparam)

    def refresh(self, now):
        self.icon = draw_icon(self.meter, now.get(self.meter), self.app.settings)
        self.title = hover_text(now, self.meter, self.app.settings["hover_all"])


# ---------------------------------------------------------------- the graph
def span_name(seconds):
    return "1 hour" if seconds == 3600 else f"{seconds // 60} minute{'s' if seconds != 60 else ''}"


class Graph:
    """The last minutes as lines. Move the mouse over it to read any moment."""

    def __init__(self, app):
        self.app, self.mouse, self.ticks = app, None, []
        self.window = window = tk.Toplevel(app.root, bg="#1e1e1e")
        window.title("Master Meter")
        window.minsize(320, 170)
        window.geometry(self.place())
        window.attributes("-topmost", app.settings["graph_on_top"])
        self.canvas = canvas = tk.Canvas(window, bg="#1e1e1e", highlightthickness=0, cursor="crosshair")
        canvas.pack(fill="both", expand=True)
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.bind("<Escape>", lambda e: self.close())
        window.bind("<Control-c>", lambda e: app.copy())
        window.bind("<MouseWheel>", lambda e: self.zoom(-1 if e.delta > 0 else 1))
        canvas.bind("<Motion>", lambda e: self.point(e.x))
        canvas.bind("<Leave>", lambda e: self.point(None))
        canvas.bind("<Double-Button-1>", self.double)
        canvas.bind("<Button-3>", self.menu)
        canvas.bind("<Configure>", lambda e: self.draw())
        window.focus_force()

    def place(self):
        """Where it was last time, if that is still on a screen; otherwise above the clock."""
        saved, root = self.app.settings["graph_place"], self.app.root
        left, top, wide, high = (ctypes.windll.user32.GetSystemMetrics(i) for i in (76, 77, 78, 79))  # all screens
        if saved:
            w, h, x, y = saved
            if left <= x + w / 2 <= left + wide and top <= y + 20 <= top + high:
                return f"{w}x{h}+{x}+{y}"
        return f"520x280+{root.winfo_screenwidth() - 540}+{root.winfo_screenheight() - 380}"

    def close(self):
        w = self.window
        self.app.settings["graph_place"] = [w.winfo_width(), w.winfo_height(), w.winfo_x(), w.winfo_y()]
        self.app.save()
        self.app.graph = None
        w.destroy()

    def zoom(self, step):
        here = min(range(len(SPANS)), key=lambda i: abs(SPANS[i] - self.app.settings["graph_span"]))
        self.span(SPANS[max(0, min(len(SPANS) - 1, here + step))])

    def span(self, seconds):
        self.app.settings["graph_span"] = seconds
        self.app.save()
        self.draw()

    def point(self, x):
        self.mouse = x
        self.draw()

    def toggle(self, meter):
        lines = self.app.settings["graph_lines"]
        if meter in lines:
            lines.remove(meter)
        else:
            lines.append(meter)
        self.app.save()
        self.draw()

    def double(self, event):
        if event.y > 32:  # the names at the top have their own click
            self.app.act("taskmgr")

    def on_top(self):
        self.app.settings["graph_on_top"] = not self.app.settings["graph_on_top"]
        self.window.attributes("-topmost", self.app.settings["graph_on_top"])
        self.app.save()

    def menu(self, event):
        self.build_menu().tk_popup(event.x_root, event.y_root)

    def build_menu(self):
        app, settings = self.app, self.app.settings
        menu, lines, spans = (tk.Menu(self.window, tearoff=0) for _ in range(3))
        self.ticks = []  # tkinter drops a tick mark when its variable is thrown away, so keep them
        for meter in self.meters():
            tick = tk.BooleanVar(value=meter in settings["graph_lines"])
            self.ticks.append(tick)
            lines.add_checkbutton(label=meter, variable=tick, command=lambda m=meter: self.toggle(m))
        chosen, top = tk.IntVar(value=settings["graph_span"]), tk.BooleanVar(value=settings["graph_on_top"])
        self.ticks += [chosen, top]
        for seconds in SPANS:
            spans.add_radiobutton(label=span_name(seconds), variable=chosen, value=seconds,
                                  command=lambda s=seconds: self.span(s))
        menu.add_cascade(label="Lines", menu=lines)
        menu.add_cascade(label="Time shown", menu=spans)
        menu.add_checkbutton(label="Keep on top", variable=top, command=self.on_top)
        menu.add_separator()
        menu.add_command(label="What's using it?", command=lambda: app.act("apps"))
        menu.add_command(label="Open Task Manager", command=lambda: app.act("taskmgr"))
        menu.add_command(label="Copy the readings", command=app.copy, accelerator="Ctrl+C")
        menu.add_command(label="Reset peaks and energy", command=app.readings.reset)
        menu.add_separator()
        menu.add_command(label="Options...", command=lambda: app.act("options"))
        menu.add_command(label="Close", command=self.close, accelerator="Esc")
        return menu

    def meters(self):
        return [m for m in LINE if m in self.app.readings.now]

    def draw(self):
        c, app = self.canvas, self.app
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 50 or h < 50:
            return
        small = ("Segoe UI", 8)
        span, now = app.settings["graph_span"], time.time()
        points = app.readings.since(span)
        left, right, top, bottom = 38, w - 12, 40, h - 22

        def x_of(t):
            return right - (now - t) / span * (right - left)

        def y_of(value):
            return bottom - min(100, max(0, value)) / 100 * (bottom - top)

        for v in (0, 25, 50, 75, 100):
            c.create_line(left, y_of(v), right, y_of(v), fill="#333333")
            c.create_text(left - 5, y_of(v), text=f"{v}%", fill="#999999", anchor="e", font=small)
        for limit, colour in zip(app.settings["limits"], ("#806020", "#803030")):
            c.create_line(left, y_of(limit), right, y_of(limit), fill=colour, dash=(3, 4))
        c.create_text(left, h - 10, text=f"{span_name(span)} ago", fill="#999999", anchor="w", font=small)
        c.create_text(right, h - 10, text="now", fill="#999999", anchor="e", font=small)

        wanted = [m for m in self.meters() if m in app.settings["graph_lines"]]
        for meter in wanted:
            peaks = {}  # at most one point per pixel, keeping the highest
            for t, values in points:
                if meter in values:
                    x = round(x_of(t))
                    peaks[x] = max(peaks.get(x, 0), values[meter])
            if len(peaks) > 1:
                c.create_line([n for x, v in sorted(peaks.items()) for n in (x, y_of(v))], fill=LINE[meter], width=2)
        if len(points) < 2:
            c.create_text(w / 2, h / 2, text="Collecting...", fill="#999999")

        # the names at the top show this moment, or the moment under the mouse
        looking = None
        if self.mouse is not None and points and left <= self.mouse <= right:
            looking = min(points, key=lambda p: abs(x_of(p[0]) - self.mouse))
            x = x_of(looking[0])
            c.create_line(x, top, x, bottom, fill="#aaaaaa")
            c.create_text(x, h - 10, text=time.strftime("%H:%M:%S", time.localtime(looking[0])),
                          fill="#ffffff", font=small)
        x = left
        for meter in self.meters():
            value = looking[1].get(meter) if looking else app.readings.now[meter]["value"]
            if value is None:
                words = f"{meter} –"
            elif meter == "GPU Power":
                words = f"GPU {value / 100 * (app.readings.card_limit or 300):.0f} W"
            elif meter == "System Power":
                words = f"System {value / 100 * app.settings['system_scale']:.0f} W"
            else:
                words = f"{meter} {value:.0f}%"
            item = c.create_text(x, 18, text=words, anchor="w", font=("Segoe UI", 10, "bold"),
                                 fill=LINE[meter] if meter in wanted else "#666666")
            c.tag_bind(item, "<Button-1>", lambda e, m=meter: self.toggle(m))
            x = c.bbox(item)[2] + 12


# ---------------------------------------------------------------- what's using it
def busiest_programs():
    """Memory and processor use per program. Copies of one program are added together."""
    found = defaultdict(lambda: {"ram": 0, "cpu": 0.0, "copies": 0, "path": ""})
    for process in psutil.process_iter(["name", "memory_info", "cpu_percent", "exe"]):
        info = process.info
        if process.pid == 0 or not info["name"]:  # 0 is Windows' "doing nothing" entry
            continue
        row = found[info["name"]]
        row["ram"] += info["memory_info"].rss if info["memory_info"] else 0
        row["cpu"] += (info["cpu_percent"] or 0) / (psutil.cpu_count() or 1)
        row["copies"] += 1
        row["path"] = row["path"] or info["exe"] or ""
    return [{"name": name, **row} for name, row in found.items()]


class Apps:
    SORTS = {"#0": lambda r: r["name"].lower(), "ram": lambda r: -r["ram"], "cpu": lambda r: -r["cpu"],
             "copies": lambda r: -r["copies"]}

    def __init__(self, app):
        self.app, self.sort, self.rows = app, "ram", []
        self.window = window = tk.Toplevel(app.root)
        window.title("What's using it?")
        window.geometry("480x440")
        window.attributes("-topmost", True)
        ttk.Label(window, text="Click a heading to sort. Right-click a program for more.\n"
                               "Graphics memory per program is in Task Manager, on the Details page.",
                  padding=6).pack(side="bottom", fill="x")
        self.table = table = ttk.Treeview(window, columns=("ram", "cpu", "copies"))
        for column, words, width in (("#0", "Program", 220), ("ram", "Memory", 90), ("cpu", "CPU", 60),
                                     ("copies", "Copies", 60)):
            table.heading(column, text=words, command=lambda c=column: self.sort_by(c))
            table.column(column, width=width, anchor="w" if column == "#0" else "e")
        table.pack(fill="both", expand=True)
        table.bind("<Button-3>", self.menu)
        table.bind("<Double-Button-1>", lambda e: self.open_folder() if table.identify_row(e.y) else None)
        window.bind("<Escape>", lambda e: self.close())
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.focus_force()
        self.look()

    def close(self):
        self.app.apps = None
        self.window.destroy()

    def look(self):
        """Asking every program takes a moment, so it happens on the side."""
        threading.Thread(target=lambda: self.app.do(self.got, busiest_programs()), daemon=True).start()

    def got(self, rows):
        if self.app.apps is self:  # it may have been closed meanwhile
            self.rows = rows
            self.fill()
            self.window.after(2000, self.look)

    def sort_by(self, column):
        self.sort = column
        self.fill()

    def fill(self):
        chosen, where = self.table.selection(), self.table.yview()[0]
        self.table.delete(*self.table.get_children())
        for row in sorted(self.rows, key=self.SORTS[self.sort]):
            self.table.insert("", "end", iid=row["name"], text=row["name"], values=(
                f"{row['ram'] / 2**30:.2f} GB", f"{row['cpu']:.0f}%", row["copies"]))
        self.table.selection_set([c for c in chosen if self.table.exists(c)])
        self.table.yview_moveto(where)

    def picked(self):
        name = (self.table.selection() or [None])[0]
        return next((r for r in self.rows if r["name"] == name), None)

    def open_folder(self):
        row = self.picked()
        if row and row["path"]:
            subprocess.Popen(f'explorer /select,"{row["path"]}"')

    def menu(self, event):
        name = self.table.identify_row(event.y)
        if not name:
            return
        self.table.selection_set(name)
        row, menu = self.picked(), tk.Menu(self.window, tearoff=0)
        menu.add_command(label="Open its folder", command=self.open_folder,
                         state="normal" if row and row["path"] else "disabled")
        menu.add_command(label="Copy its name", command=lambda: self.app.copy(name))
        menu.add_command(label="Open Task Manager", command=lambda: self.app.act("taskmgr"))
        menu.tk_popup(event.x_root, event.y_root)


# ---------------------------------------------------------------- options
class Options:
    FIELDS = [("limits", 0, "Turns yellow at (%)"), ("limits", 1, "Turns red at (%)"),
              ("watt_limits", 0, "GPU power turns yellow at (watts)"),
              ("watt_limits", 1, "GPU power turns red at (watts)"),
              ("system_watt_limits", 0, "System power turns yellow at (watts)"),
              ("system_watt_limits", 1, "System power turns red at (watts)"),
              ("other_watts", None, "System estimate: board, RAM, drives, fans (watts)"),
              ("system_scale", None, "System power: full dial at (watts)"),
              ("refresh", None, "Seconds between readings"),
              ("free_below", None, "GPU counts as free below (%)"), ("free_for", None, "... for this many seconds")]

    def __init__(self, app):
        self.app, self.values = app, {}
        self.window = window = tk.Toplevel(app.root)
        window.title("Master Meter Options")
        window.resizable(False, False)
        window.attributes("-topmost", True)
        box = ttk.Frame(window, padding=14)
        box.pack()
        for row, (key, part, words) in enumerate(self.FIELDS):
            now = app.settings[key] if part is None else app.settings[key][part]
            self.values[key, part] = value = tk.StringVar(value=f"{now:g}")
            ttk.Label(box, text=words).grid(row=row, column=0, sticky="w", pady=3, padx=(0, 12))
            ttk.Entry(box, textvariable=value, width=8).grid(row=row, column=1)
        self.hover = tk.BooleanVar(value=app.settings["hover_all"])
        self.startup = tk.BooleanVar(value=starts_with_windows())
        ttk.Checkbutton(box, text="Hover shows every meter", variable=self.hover).grid(columnspan=2, sticky="w", pady=(8, 0))
        ttk.Checkbutton(box, text="Start with Windows", variable=self.startup).grid(columnspan=2, sticky="w")
        self.message = ttk.Label(box, text="Meters, icon style and mouse clicks\nare in the right-click menu.")
        self.message.grid(columnspan=2, pady=8, sticky="w")
        buttons = ttk.Frame(box)
        buttons.grid(columnspan=2)
        ttk.Button(buttons, text="Save", command=self.apply).pack(side="left", padx=4)
        ttk.Button(buttons, text="Cancel", command=self.close).pack(side="left", padx=4)
        window.bind("<Return>", lambda e: self.apply())
        window.bind("<Escape>", lambda e: self.close())
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.focus_force()

    def close(self):
        self.app.options = None
        self.window.destroy()

    def apply(self):
        try:
            values = {field: float(text.get()) for field, text in self.values.items()}
        except ValueError:
            self.message.config(text="Please use numbers only.", foreground="#c00000")
            return
        if values["refresh", None] <= 0 or values["system_scale", None] <= 0 or values["other_watts", None] < 0:
            self.message.config(text="Seconds and full dial must be more than 0,\nand watts can't be below 0.",
                                foreground="#c00000")
            return
        for (key, part), value in values.items():
            if part is None:
                self.app.settings[key] = value
            else:
                self.app.settings[key][part] = value
        self.app.settings["hover_all"] = self.hover.get()
        if self.startup.get() != starts_with_windows():
            self.app.startup(self.startup.get())
        self.app.changed()
        self.close()


# ---------------------------------------------------------------- starting with Windows
def startup_link():
    return Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/Startup/Master Meter.lnk"


def starts_with_windows():
    return startup_link().exists()


def set_startup(on):
    if not on:
        startup_link().unlink(missing_ok=True)
        return

    def quote(words):
        return "'" + str(words).replace("'", "''") + "'"

    program = Path(sys.executable).with_name("pythonw.exe")
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut({quote(startup_link())}); "
                    f"$s.TargetPath = {quote(program)}; $s.Arguments = [char]34 + {quote(SCRIPT)} + [char]34; "
                    f"$s.WorkingDirectory = {quote(SCRIPT.parent)}; $s.Save()"],
                   check=True, creationflags=subprocess.CREATE_NO_WINDOW, capture_output=True)


# ---------------------------------------------------------------- the app
HELP = """On a meter beside the clock
   Hover: the readings
   Left-click: {left}
   Double-click: {double}
   Middle-click (press the wheel): {middle}
   Right-click: the menu
   Drag: move it, or bring it out from behind the ^ arrow

On the graph
   Move the mouse: read any moment
   Wheel: more or less time
   Click a name at the top: show or hide that line
   Double-click: Task Manager
   Right-click: the graph's own menu
   Esc: close      Ctrl+C: copy the readings

To change what the clicks do: right-click a meter, then Mouse clicks."""


class App:
    def __init__(self, settings_path=None):
        self.path = settings_path or HOME / "settings.json"
        self.settings = load_settings(self.path)
        self.readings = Readings()
        self.todo = queue.Queue()
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.icons = []
        self.graph = self.apps = self.options = None
        self.pending = None       # a left-click waiting to see whether it becomes a double-click
        self.watch_free = False   # "tell me when the GPU is free"
        self.quiet_since = None
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.report_callback_exception = lambda *problem: log.error("window problem", exc_info=problem)

    # ---- running
    def do(self, work, *args):
        """Hand work to the main thread. Every other thread must go through here."""
        self.todo.put((work, args))

    def pump(self):
        while not self.todo.empty():
            work, args = self.todo.get()
            try:
                work(*args)
            except Exception:
                log.exception("problem in %s", getattr(work, "__name__", work))
        if not self.stop.is_set():
            self.root.after(30, self.pump)

    def run(self):
        self.readings.take(settings=self.settings)
        self.sync_icons()
        threading.Thread(target=self.measure, daemon=True).start()
        self.pump()
        self.root.mainloop()

    def measure(self):
        while not self.stop.is_set():
            try:
                now = self.readings.take(settings=self.settings)
                for icon in list(self.icons):
                    if icon.visible:
                        icon.refresh(now)
                self.check_free(now, time.monotonic())
                self.do(self.redraw)
            except Exception:
                log.exception("problem while reading")
            self.wake.wait(self.settings["refresh"])
            self.wake.clear()

    def redraw(self):
        if self.graph:
            self.graph.draw()

    def check_free(self, now, clock):
        if not self.watch_free or "GPU" not in now:
            return
        if now["GPU"]["value"] >= self.settings["free_below"]:
            self.quiet_since = None
        elif self.quiet_since is None:
            self.quiet_since = clock
        elif clock - self.quiet_since >= self.settings["free_for"]:
            self.watch_free, self.quiet_since = False, None
            self.icons[0].notify(f"It has been quiet for {self.settings['free_for']:g} seconds.", "The GPU is free")

    def sync_icons(self):
        """Make the tray icons match the list of meters: one icon per place in the list."""
        shown = self.settings["shown"]
        while len(self.icons) > len(shown):
            self.icons.pop().stop()
        for icon, meter in zip(self.icons, shown):
            icon.meter = meter
        while len(self.icons) < len(shown):
            icon = TrayIcon(self, len(self.icons), shown[len(self.icons)])
            self.icons.append(icon)
            icon.run_detached()
            for _ in range(100):  # one after the other, so they stand in the same order every time
                if icon.visible:
                    break
                time.sleep(0.01)

    def save(self):
        try:
            save_settings(self.path, self.settings)
        except OSError:
            log.exception("could not save the settings")

    def changed(self):
        self.sync_icons()
        self.save()
        self.wake.set()  # show it right away

    def quit(self):
        if self.graph:
            self.graph.close()
        self.stop.set()
        self.wake.set()
        for icon in self.icons:
            icon.stop()
        self.root.quit()

    # ---- clicks
    def left_up(self, icon):
        """A double-click is two left-clicks within the time set in Windows' mouse settings."""
        if self.pending is not None:
            self.root.after_cancel(self.pending)
            self.pending = None
            self.click("double", icon)
        elif self.settings["clicks"]["double"] == "nothing":
            self.click("left", icon)  # nothing to wait for
        else:
            self.pending = self.root.after(ctypes.windll.user32.GetDoubleClickTime(), self.single, icon)

    def single(self, icon):
        self.pending = None
        self.click("left", icon)

    def click(self, which, icon):
        self.act(self.settings["clicks"][which], icon)

    def act(self, action, icon=None):
        if action == "graph":
            if self.graph:
                self.graph.close()
            else:
                if icon and icon.meter in LINE and icon.meter not in self.settings["graph_lines"]:
                    self.settings["graph_lines"].append(icon.meter)
                self.graph = Graph(self)
        elif action == "apps":
            if self.apps:
                self.apps.close()
            else:
                self.apps = Apps(self)
        elif action == "options":
            if self.options:
                self.options.window.lift()
            else:
                self.options = Options(self)
        elif action == "taskmgr":
            os.startfile("taskmgr.exe", arguments="/7")  # 7 = the Performance page, where Windows supports it
        elif action == "next":
            free = [m for m in METERS if m in self.readings.now and (m == icon.meter or m not in self.settings["shown"])]
            here = free.index(icon.meter) if icon.meter in free else -1
            self.show_here(icon, free[(here + 1) % len(free)])
        elif action == "copy":
            self.copy()

    def copy(self, text=None):
        self.root.clipboard_clear()
        self.root.clipboard_append(text or self.readings.summary())

    def show_here(self, icon, meter):
        shown = self.settings["shown"]
        if meter in shown:  # it has an icon already: swap the two
            shown[shown.index(meter)] = icon.meter
        shown[icon.slot] = meter
        self.changed()

    def toggle_meter(self, meter):
        shown = self.settings["shown"]
        if meter not in shown:
            shown.append(meter)
        elif len(shown) > 1:  # the last icon stays, or there would be nothing left to click
            shown.remove(meter)
        self.changed()

    def choose(self, key, value):
        self.settings[key] = value
        self.changed()

    def choose_click(self, which, action):
        self.settings["clicks"][which] = action
        self.save()

    def toggle_free(self):
        self.watch_free, self.quiet_since = not self.watch_free, None

    def startup(self, on):
        try:
            set_startup(on)
        except (OSError, subprocess.SubprocessError):
            log.exception("could not change the start-up shortcut")
            self.icons[0].notify("Windows did not let me change it.", "Start with Windows")

    def help(self):
        clicks = {k: ACTIONS[v][0].lower() + ACTIONS[v][1:] for k, v in self.settings["clicks"].items()}
        window = tk.Toplevel(self.root)
        window.title(f"Master Meter {VERSION}: what the clicks do")
        window.attributes("-topmost", True)
        ttk.Label(window, text=HELP.format(**clicks), padding=16, font=("Segoe UI", 10)).pack()
        window.bind("<Escape>", lambda e: window.destroy())
        window.focus_force()

    def menu(self, icon):
        """Built again every time it opens, so ticks and numbers are always right."""
        Item, Sub, line = pystray.MenuItem, pystray.Menu, pystray.Menu.SEPARATOR
        now, s, peak = self.readings.now, self.settings, self.readings.peak.get(icon.meter)

        def go(work, *args):
            return lambda *_: self.do(work, *args)

        def tick(value):
            return lambda item: value  # the library wants a function here

        def words(text):
            return Item(text, None, enabled=False)

        def able(meter):
            return meter in now  # a card, or the CPU power counter, may be missing

        clicks = [Item(name, Sub(*[Item(ACTIONS[a], go(self.choose_click, which, a), radio=True,
                                        checked=tick(s["clicks"][which] == a)) for a in ACTIONS]))
                  for which, name in CLICKS.items()]
        startup = starts_with_windows()
        return [
            words(f"{icon.meter}: {now[icon.meter]['text'] if icon.meter in now else 'not available'}"),
            words(f"Highest so far: {peak[1] if peak else '–'}"),
            *([words(f"Energy so far: {self.readings.watt_hours.get(icon.meter, 0):.1f} Wh")]
              if icon.meter in POWER else []),
            *([words("Estimate: CPU + GPU + other parts (Options)")] if icon.meter == "System Power" else []),
            line,
            Item("Hide the graph" if self.graph else "Show the graph", go(self.act, "graph", icon)),
            Item("What's using it?", go(self.act, "apps")),
            Item("Open Task Manager", go(self.act, "taskmgr")),
            Item("Tell me when the GPU is free", go(self.toggle_free), checked=tick(self.watch_free),
                 enabled="GPU" in now),
            line,
            Item("Meters beside the clock", Sub(*[
                Item(m, go(self.toggle_meter, m), checked=tick(m in s["shown"]),
                     enabled=m in s["shown"] and len(s["shown"]) > 1 or m not in s["shown"] and able(m))
                for m in METERS])),
            Item("This meter shows", Sub(*[
                Item(m, go(self.show_here, icon, m), radio=True, checked=tick(m == icon.meter), enabled=able(m))
                for m in METERS])),
            Item("Icon style", Sub(*[
                Item(name, go(self.choose, "style", k), radio=True, checked=tick(s["style"] == k))
                for k, name in STYLES.items()])),
            Item("Update every", Sub(*[
                Item(f"{v:g} second{'' if v == 1 else 's'}", go(self.choose, "refresh", v), radio=True,
                     checked=tick(s["refresh"] == v)) for v in sorted({*SPEEDS, s["refresh"]})])),
            Item("Mouse clicks", Sub(*clicks)),
            line,
            Item("Copy the readings", go(self.copy)),
            Item("Reset peaks and energy", go(self.readings.reset)),
            Item("Options...", go(self.act, "options")),
            Item("Start with Windows", go(self.startup, not startup), checked=tick(startup)),
            Item("What do the clicks do?", go(self.help)),
            line,
            Item("Quit", go(self.quit)),
        ]


def already_running():
    """Windows keeps a named lock until this program ends, so a second copy can see the first."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW(None, False, "MasterMeter-" + str(HOME).replace("\\", "/"))
    return ctypes.get_last_error() == 183


def main():
    HOME.mkdir(parents=True, exist_ok=True)
    keep = RotatingFileHandler(HOME / "master_meter.log", maxBytes=200_000, backupCount=1, encoding="utf-8")
    keep.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.setLevel(logging.INFO)
    log.addHandler(keep)
    if "--install" in sys.argv:  # used by install.bat
        set_startup(True)
    if already_running():
        return
    ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp windows on big screens
    log.info("Master Meter %s started", VERSION)
    try:
        App().run()
    except Exception:
        log.exception("stopped by a problem")
        raise


if __name__ == "__main__":
    main()
