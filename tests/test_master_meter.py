"""Checks for Master Meter. Run with: python -m pytest

Most use made-up readings. The last group makes real tray icons and sends them the same messages
Windows sends for mouse clicks. Settings go to a temporary folder, never to yours.
"""
import ctypes
import json
import sys
import threading
import time
import types
from pathlib import Path

import pytest
from pystray._util import win32

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import master_meter as mm  # noqa: E402

NOW = {"RAM": {"value": 41, "big": 41, "text": "41% 52/128 GB"},
       "CPU": {"value": 12, "big": 12, "text": "12% 30 W"},
       "GPU": {"value": 95, "big": 95, "text": "95% 64°C"},
       "VRAM": {"value": 83, "big": 83, "text": "83% 19.9/24 GB"},
       "GPU Power": {"value": 60, "big": 271, "watts": 271, "text": "271 W"},
       "System Power": {"value": 36, "big": 361, "watts": 361, "text": "361 W est. (CPU 30 + GPU 271 + other 60)"},
       "System Total": {"value": 95, "big": 95, "top": "GPU", "text": "GPU 95% (busiest)"}}


# ------------------------------------------------------------ settings
def test_settings_come_back_as_saved(tmp_path):
    settings = mm.load_settings(tmp_path / "none.json")
    settings["shown"] = ["GPU", "VRAM", "CPU"]
    settings["clicks"]["middle"] = "copy"
    mm.save_settings(tmp_path / "sub" / "s.json", settings)
    assert mm.load_settings(tmp_path / "sub" / "s.json") == settings


@pytest.mark.parametrize("text", ["", "{broken", '{"shown": ["Nonsense"], "style": "x", "clicks": {"left": "x"}}'])
def test_a_damaged_settings_file_gives_the_defaults(tmp_path, text):
    (tmp_path / "s.json").write_text(text)
    assert mm.load_settings(tmp_path / "s.json") == mm.DEFAULTS


def test_settings_from_version_2_0_keep_the_power_meter(tmp_path):
    (tmp_path / "s.json").write_text(json.dumps({"shown": ["RAM", "Wattage"], "graph_lines": ["GPU", "Wattage"]}))
    settings = mm.load_settings(tmp_path / "s.json")
    assert settings["shown"] == ["RAM", "GPU Power"] and settings["graph_lines"] == ["GPU", "GPU Power"]


def test_settings_saved_by_notepad_or_powershell_are_read(tmp_path):
    (tmp_path / "s.json").write_text(json.dumps({"shown": ["CPU"]}), encoding="utf-8-sig")
    assert mm.load_settings(tmp_path / "s.json")["shown"] == ["CPU"]


# ------------------------------------------------------------ readings
def test_energy_is_counted_and_sleep_is_skipped():
    readings = mm.Readings()
    for t in range(0, 3601, 10):
        readings.count_energy(1000 + t, 100)
        readings.count_energy(1000 + t, 400, "System Power")
    assert readings.watt_hours["GPU Power"] == pytest.approx(100)
    assert readings.watt_hours["System Power"] == pytest.approx(400)
    readings.count_energy(1000 + 9000, 100)  # woke up much later
    assert readings.watt_hours["GPU Power"] == pytest.approx(100)


def test_system_power_is_cpu_plus_gpu_plus_the_rest():
    reading = mm.system_power(30, 271, mm.DEFAULTS)
    assert reading["watts"] == 361 and reading["value"] == pytest.approx(36.1) and "est." in reading["text"]
    assert mm.system_power(30, None, mm.DEFAULTS)["watts"] == 90


def test_the_cpu_power_counter_gives_watts_or_nothing():
    power = mm.CpuPower()
    time.sleep(0.5)
    watts = power.read()
    assert watts is None or 1 < watts < 400


def test_without_the_cpu_power_counter_there_is_no_system_power(monkeypatch):
    readings = mm.Readings()
    monkeypatch.setattr(readings.cpu_power, "read", lambda: None)
    now = readings.take()
    assert "System Power" not in now and now["CPU"]["text"].endswith("%")


def test_real_readings_make_sense():
    readings = mm.Readings()
    now = readings.take()
    assert 0 < now["RAM"]["value"] <= 100 and 0 <= now["CPU"]["value"] <= 100
    assert now["System Total"]["value"] == max(now[m]["value"] for m in ("RAM", "CPU", "GPU", "VRAM") if m in now)


def test_without_a_graphics_card_the_rest_still_works(monkeypatch):
    monkeypatch.setattr(mm, "pynvml", None)
    assert set(mm.Readings().take()) - {"System Power"} == {"RAM", "CPU", "System Total"}


def test_a_card_that_disappears_is_looked_for_again(monkeypatch):
    class Lost(Exception):
        pass
    monkeypatch.setattr(mm, "pynvml", types.SimpleNamespace(NVMLError=Lost, nvmlInit=lambda: (_ for _ in ()).throw(Lost())))
    readings = mm.Readings()
    readings.card = "gone"
    monkeypatch.setattr(readings, "read_card", lambda: (_ for _ in ()).throw(Lost("driver restarted")))
    assert "GPU" not in readings.take() and readings.card is None
    readings.take()


def test_only_the_last_hour_is_kept():
    readings = mm.Readings()
    start = time.time() - 7200
    for t in range(0, 7201, 60):
        readings.take(start + t)
    assert 59 <= len(readings.history) <= 62


@pytest.mark.parametrize("meter", mm.METERS)
def test_hover_fits_and_starts_with_its_own_meter(meter):
    text = mm.hover_text(NOW, meter)
    assert len(text) <= 127 and text.splitlines()[0].endswith(NOW[meter]["text"])
    assert len(mm.hover_text(NOW, meter, everything=False).splitlines()) == 1


# ------------------------------------------------------------ the picture
@pytest.mark.parametrize("style", mm.STYLES)
@pytest.mark.parametrize("meter", mm.METERS)
def test_every_style_draws_every_meter(style, meter):
    settings = mm.DEFAULTS | {"style": style}
    full, empty = mm.draw_icon(meter, NOW[meter], settings), mm.draw_icon(meter, None, settings)
    assert full.size == (64, 64) and full.tobytes() != empty.tobytes()


@pytest.mark.parametrize("value, colour", [(69, "#35d04a"), (70, "#ffb020"), (89, "#ffb020"), (90, "#ff4040")])
def test_colours_follow_the_limits(value, colour):
    assert mm.level_colour("GPU", {"value": value}, mm.DEFAULTS) == colour


# ------------------------------------------------------------ the whole app, with real icons
@pytest.fixture(scope="module")
def running(tmp_path_factory):
    """One app for all tests below: Windows' window library dislikes being started many times."""
    app = mm.App(tmp_path_factory.mktemp("meter") / "settings.json")
    app.did = []
    real = app.act
    app.act = lambda action, icon=None: app.did.append(action) if action == "taskmgr" else real(action, icon)
    app.root.clipboard_clear = app.root.clipboard_append = lambda *text: None  # leave your clipboard alone
    app.sync_icons()
    threading.Thread(target=app.measure, daemon=True).start()
    app.pump()
    spin(app, lambda: all(i.visible for i in app.icons) and app.readings.now)
    yield app
    app.quit()
    app.root.destroy()


def spin(app, until, seconds=5):
    end = time.time() + seconds
    while time.time() < end:
        app.root.update()
        if until():
            return True
        time.sleep(0.01)
    return False


def mouse(icon, message):
    """What Windows sends to the icon for a click."""
    ctypes.windll.user32.PostMessageW(ctypes.c_void_p(icon._hwnd), win32.WM_NOTIFY, 0, message)


def entries(menu):
    return {item.text: item for item in menu}


def test_two_meters_are_visible_at_once(running):
    assert [i.meter for i in running.icons] == ["RAM", "GPU"] and all(i.visible for i in running.icons)
    assert spin(running, lambda: all(i.title.startswith(i.meter) for i in running.icons))


def test_left_click_shows_and_hides_the_graph(running):
    mouse(running.icons[0], 0x0202)
    assert spin(running, lambda: running.graph)
    mouse(running.icons[0], 0x0202)
    assert spin(running, lambda: not running.graph)
    assert running.settings["graph_place"]


def test_double_click_opens_task_manager_and_not_the_graph(running):
    running.did.clear()
    for message in (0x0202, 0x0203, 0x0202):  # up, double-click, up
        mouse(running.icons[0], message)
    assert spin(running, lambda: running.did)
    spin(running, lambda: False, 0.8)
    assert running.did == ["taskmgr"] and not running.graph


def test_middle_click_moves_to_a_meter_without_an_icon(running):
    before = list(running.settings["shown"])
    mouse(running.icons[0], 0x0208)
    assert spin(running, lambda: running.settings["shown"] != before)
    assert len(set(running.settings["shown"])) == 2
    assert running.settings["shown"][1] == before[1]
    running.show_here(running.icons[0], before[0])


def test_every_menu_entry_works(running):
    """Opens every menu and sub-menu entry, except the ones that leave the app or change Windows."""
    skip = {"Start with Windows", "Quit"}

    def walk(menu, path=()):
        for item in menu:
            if item is mm.pystray.Menu.SEPARATOR or item.text in skip:
                continue
            if item.submenu:
                yield from walk(item.submenu, (*path, item.text))
            elif item.enabled:
                yield (*path, item.text)

    problems = []
    running_log = mm.logging.Handler()
    running_log.emit = lambda record: problems.append(record.getMessage())
    running_log.setLevel(mm.logging.WARNING)
    mm.log.addHandler(running_log)
    paths = list(walk(running.icons[0].menu))
    assert len(paths) > 40
    for path in paths:
        menu = running.icons[0].menu
        for step in path[:-1]:
            menu = entries(menu)[step].submenu
        item = entries(menu).get(path[-1])
        if item is None or not item.enabled:  # an earlier choice changed the menu
            continue
        item(running.icons[0])
        spin(running, running.todo.empty)
    spin(running, lambda: False, 0.5)
    mm.log.removeHandler(running_log)
    assert problems == []
    running.settings.update(json.loads(json.dumps(mm.DEFAULTS)))
    running.changed()
    for window in (running.graph, running.apps, running.options):
        if window:
            window.close()


def test_meters_can_be_added_and_removed_but_one_stays(running):
    running.settings["shown"] = ["RAM"]
    running.changed()
    assert len(running.icons) == 1
    assert not entries(entries(running.icons[0].menu)["Meters beside the clock"].submenu)["RAM"].enabled
    running.toggle_meter("RAM")
    assert running.settings["shown"] == ["RAM"]
    running.toggle_meter("CPU")
    assert spin(running, lambda: len(running.icons) == 2 and running.icons[1].visible)
    assert json.loads(running.path.read_text())["shown"] == ["RAM", "CPU"]


def test_the_graph_reads_the_moment_under_the_mouse(running):
    running.act("graph")
    graph = running.graph
    t = time.time()
    with running.readings.lock:
        running.readings.history.clear()
        running.readings.history.extend((t - 300 + i, {m: NOW[m]["value"] for m in mm.LINE}) for i in range(300))
        running.readings.history[150][1]["GPU"] = 7
    running.settings["graph_span"] = 300
    spin(running, lambda: graph.canvas.winfo_width() > 100)
    middle = 38 + (graph.canvas.winfo_width() - 12 - 38) * 150 / 300
    graph.point(round(middle))
    words = [graph.canvas.itemcget(i, "text") for i in graph.canvas.find_all() if graph.canvas.type(i) == "text"]
    assert "GPU 7%" in words and "RAM 41%" in words
    graph.zoom(1)
    assert running.settings["graph_span"] == 900
    graph.toggle("GPU")
    assert "GPU" not in running.settings["graph_lines"]
    graph.build_menu()
    graph.close()


def test_options_refuse_nonsense_and_save_numbers(running):
    running.act("options")
    window = running.options
    window.values["limits", 0].set("abc")
    window.apply()
    assert running.options is window and running.settings["limits"][0] == 70
    window.values["limits", 0].set("55")
    window.apply()
    assert running.options is None and running.settings["limits"][0] == 55


def test_whats_using_it_lists_programs(running):
    running.act("apps")
    assert spin(running, lambda: running.apps.rows, 15)
    assert any("python" in r["name"].lower() for r in running.apps.rows)
    for column in ("cpu", "copies", "#0", "ram"):
        running.apps.sort_by(column)
    running.apps.close()


def test_told_once_when_the_gpu_is_free():
    said = []
    icon = types.SimpleNamespace(notify=lambda *words: said.append(words))
    app = types.SimpleNamespace(watch_free=True, quiet_since=None, settings=mm.DEFAULTS, icons=[icon])
    quiet, busy = {"GPU": {"value": 2}}, {"GPU": {"value": 80}}
    for reading, clock in ((quiet, 1), (quiet, 50), (busy, 55), (quiet, 60), (quiet, 110)):
        mm.App.check_free(app, reading, clock)
    assert said == []
    for clock in (121, 130, 300):
        mm.App.check_free(app, quiet, clock)
    assert len(said) == 1 and not app.watch_free
