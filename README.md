# Araknis Network Diagnostic

A menu-driven terminal tool for finding the spanning-tree, VLAN and broadcast problems behind AV-over-IP dropouts and devices that randomly drop offline on Araknis switch networks.

Point it at your switches, back them up, and it tells you in plain English what looks wrong, how recently it happened, and what to do about it. Everything in **Diagnostics** is read-only. Changes live in a separate **Actions** menu behind a warning, and nothing is sent to a switch until you've seen the exact commands and typed `CONFIRM`.

> **Not affiliated with Araknis, Snap One or Netgear.** This is an independent tool written by an integrator. Use it at your own risk, and back up your switch configurations before applying any change.

## What it does

- **Backs up every switch**: ports, VLANs, spanning tree, LLDP neighbours, counters and logs, saved on your computer.
- **Spanning-tree summary**: which switch is root, topology-change counts, root history and what the logs say.
- **Port-by-port view**: link, speed, VLANs, edge and spanning-tree state for every port.
- **Problem check**: a list of likely problems, most serious first and then most recent, each with when it last happened (converted to your computer's local time, even when the switch clocks disagree). It checks:
  - root disagreements, root flips and topology-change churn
  - uplinks set as edge ports, and trunks that only accept untagged frames
  - VLAN mismatches across links
  - IGMP querier problems
  - port errors and link drops
  - broadcast (ARP) load
- **ARP / broadcast storm check**: measures broadcasts per second on every port, live, and shows where they enter the network (router, AP or device).
- **Monitor mode**: watches spanning tree on every switch live and logs every root change, topology change and switch that stops answering. Press Q to go back to the menu.
- **Network diagram**: an HTML map with findings, port tables and a timeline of everything monitor mode has seen. Print it to PDF from your browser.
- **Suggested fixes and an apply plan**: approve fixes in Diagnostics, then apply them one switch at a time from Actions, with before/after copies and a check of the result. It refuses changes that could cut off a switch, such as making an uplink an edge port.
- **VPN fix**: Araknis routers' OpenVPN tunnel often drops full-size packets, so big transfers stall. The tool can set MTU 1200 in the VPN profiles on your computer.

## Works with

- Araknis AN-2xx / AN-3xx / AN-4xx switches (AN-310, AN-320, AN-420, ...)
- Araknis AN-9xx (including newer AN-920 firmware) and Netgear M4250 / M4350
- SSH (preferred) or Telnet turned on in each switch
- macOS, Windows or Linux with Python 3.8 or newer

## Install and run

1. Download this repository (green **Code** button > **Download ZIP**) and unzip it anywhere.
2. Start it:
   - **Mac:** double-click `START HERE - Mac.command`. If macOS blocks it, right-click > Open > Open.
   - **Windows:** double-click `START HERE - Windows.bat`. If SmartScreen appears, click More info > Run anyway.
   - **Linux:** `bash start-linux.sh`
3. The first run checks for Python, asks where to keep its working folder, copies itself there and installs its one extra library (paramiko, for SSH). This needs an internet connection and takes about a minute.

After that, the same START HERE file goes straight to the menu. Your computer must be on the switches' network, on site or over VPN.

The full guide is in [README.txt](README.txt) and in the tool's Help menu.

## Things worth knowing

- On some Araknis firmware (seen on 1.0.24), the SSH `--More--` pager drops the rest of a long listing. The tool works around it by reading one port and one VLAN at a time.
- Araknis switches can't export their configuration over the command line, so the tool's backup is a record of the settings, not a restorable file. Export a config backup from the web page or OvrC before changing anything.
- Araknis only applies a new PortFast setting after the port's link bounces.
- Saved passwords, if you choose to save them, are stored in plain text in the site's folder on your computer.

## License

MIT. See [LICENSE](LICENSE).
