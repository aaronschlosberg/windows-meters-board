# Master Meter

Small meters beside the Windows clock: **RAM, CPU, GPU, VRAM, GPU Power, System Power**, and **System Total** (whichever is busiest right now). Glance down and know.

Every meter you tick gets its own icon, so you can keep two or more in view at once. One small program runs them all.

## Install

1. Download this repository (green **Code** button, **Download ZIP**) and unpack it somewhere it can stay, such as `Documents\Master Meter`.
2. Double-click `install.bat`. It installs Python 3.12 if you have none, adds the parts it needs, and starts the meters now and with Windows.
3. New icons often start behind the **^** arrow. Drag them next to the clock to keep them in view.

If you have the older single meters, the installer offers to stop them from starting with Windows.

## Updating a computer that already has it

1. Right-click any meter, **Quit**.
2. Get the new files: in the Master Meter folder run `git pull`, or download the ZIP again and unpack it over the old folder.
3. Double-click `install.bat`. Your settings are kept; a 2.0 "Wattage" meter becomes "GPU Power".

New meters start hidden. Turn them on with right-click, **Meters beside the clock**.

## The power meters

- **GPU Power**: the real watts the NVIDIA driver reports for the graphics card.
- **System Power**: an **estimate**. Windows cannot see the power at the wall unless the power supply or a plug-in meter reports it. Master Meter adds the processor's own power reading, the graphics card's, and a fixed allowance for the board, memory, drives and fans (60 W; change it under Options). The hover shows each part. Power at the wall is about 10% higher again, lost in the power supply.

The processor reading comes from Windows itself (the "Energy Meter" counter, from Intel's RAPL), so no administrator rights or extra program are needed. Where Windows has no such counter, as on some AMD processors, the CPU meter shows no watts and System Power is not offered. The menu of each power meter also shows the energy used since start (Wh).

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
- Options: when colours change (percent and watts), the system estimate's allowance, how quiet counts as "free"

## Needs

- Windows 10 or 11
- An NVIDIA card for GPU, VRAM and GPU Power. RAM and CPU work without one.
- For System Power: a processor Windows can read the power of (Intel 12th gen and many others).

Settings and a small problem log are kept in `%APPDATA%\WindowsMasterMeter`. Nothing is sent anywhere.

## For developers

`python -m pip install pytest`, then `python -m pytest`. The tests make real tray icons for a few seconds.
`meters_board.py` is the earlier version, kept for reference.
