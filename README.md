# Master Meter

Small meters beside the Windows clock: **RAM, CPU, GPU, VRAM, graphics card power**, and **System Total** (whichever is busiest right now). Glance down and know.

Every meter you tick gets its own icon, so you can keep two or more in view at once. One small program runs them all.

## Install

1. Download this repository (green **Code** button, **Download ZIP**) and unpack it somewhere it can stay, such as `Documents\Master Meter`.
2. Double-click `install.bat`. It installs Python 3.12 if you have none, adds the parts it needs, and starts the meters now and with Windows.
3. New icons often start behind the **^** arrow. Drag them next to the clock to keep them in view.

If you have the older single meters, the installer offers to stop them from starting with Windows.

## What the mouse does

| On a meter | |
|---|---|
| Hover | All readings: percent, GB, temperature, watts |
| Left-click | Show or hide the graph |
| Double-click | Open Task Manager |
| Middle-click | Switch this icon to the next meter |
| Right-click | The menu |

| On the graph | |
|---|---|
| Move the mouse | Read any moment |
| Wheel | More or less time, from 1 minute to 1 hour |
| Click a name at the top | Show or hide that line |
| Double-click | Open Task Manager |
| Right-click | The graph's own menu |
| Esc, Ctrl+C | Close, copy the readings |

What left-, double- and middle-click do can be changed under **Mouse clicks** in the menu.

## In the menu

- Show the graph, **What's using it?** (memory and processor per program), Task Manager
- **Tell me when the GPU is free**: one message when the card has been quiet for a minute
- Meters beside the clock, what this meter shows, icon style (dial, name and number, big number), update speed
- Copy the readings, reset peaks and energy, start with Windows
- Options: when colours change, how quiet counts as "free"

## Needs

- Windows 10 or 11
- An NVIDIA card for GPU, VRAM and power. RAM and CPU work without one.

Settings and a small problem log are kept in `%APPDATA%\WindowsMasterMeter`. Nothing is sent anywhere.

## For developers

`python -m pip install pytest`, then `python -m pytest`. The tests make real tray icons for a few seconds.
`meters_board.py` is the earlier version, kept for reference.
