# Araknis Network Diagnostic

A menu-driven terminal tool for finding the spanning-tree, VLAN and broadcast problems behind AV-over-IP dropouts and devices that randomly drop offline on Araknis switch networks.

Point it at your switches, back them up, and it tells you in plain English what looks wrong, how recently it happened, and what to do about it. Everything in **Diagnostics** is read-only. Changes live in a separate **Actions** menu behind a warning, and nothing is sent to a switch until you've seen the exact commands and typed `CONFIRM`.

> **Beta 0.0.6b.** Backups, the spanning-tree summary, the port view and monitor mode work well. The **analysis** (problem check and suggested fixes) and the **network / apply plan** screens are still being perfected: a finding can be wrong, missing or ranked too high or too low, and a suggested fix may not suit your network. Treat findings as pointers, check the plan and the exact commands (Actions > 2, dry run) yourself before applying anything, and please open an issue for anything that looks wrong.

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
- **Switch CPU and memory**: every backup reads each switch's processor load (AN-9xx / Netgear: 5 s, 1 minute and 5 minute averages plus the busiest tasks; AN-3xx: averaged instant readings) and flags a busy switch, which can miss spanning-tree messages.
- **Access points and PoE**: reads every Araknis AP the switches see over LLDP (SSH status pages only: uptime, Ethernet errors, channels) and its connected **Wi-Fi clients** (band, SSID, name, IP, signal) over the AP's web API, read-only. PoE watts per port and per switch against its budget. The diagram shows APs beside their switch and a Devices card (clients by SSID, wired device count, weakest clients).
- **ARP / broadcast storm check**: measures broadcasts per second on every port, live, and shows where they enter the network (router, AP or device).
- **Monitor mode**: watches spanning tree on every switch live and logs every root change, topology change and switch that stops answering. Once a minute it also reads each switch's CPU, the broadcasts (ARP) entering from the router port and, optionally, the ARP counters of a Mac at the site over SSH (ARP can't be captured over a VPN). It can track Wi-Fi clients too: every join, leave, roam, band and IP change, with signal. **Every run writes an evidence file** (CSV) with every reading and event, ready to hand to a support technician. Press Q to go back to the menu, or give it a time limit in minutes when it starts.
- **Network diagram**: an HTML map with findings, port tables and a timeline of everything monitor mode has seen. Print it to PDF from your browser.
- **Suggested fixes and an apply plan**: approve fixes in Diagnostics, then apply them one switch at a time from Actions, with before/after copies and a check of the result. It refuses changes that could cut off a switch, such as making an uplink an edge port.
- **VPN fix**: Araknis routers' OpenVPN tunnel often drops full-size packets, so big transfers stall. The tool can set MTU 1200 in the VPN profiles on your computer.

## Screenshots

These were made with a demo site and made-up switches (documentation IP addresses), not a real network.

**Main menu**

![Main menu](screenshots/main-menu.png)

**Diagnostics menu** (everything here is read-only)

![Diagnostics menu](screenshots/diagnostics-menu.png)

**Problem check** (beta: still being perfected)

![Problem check](screenshots/problem-check.png)

**Spanning-tree summary**

![Spanning-tree summary](screenshots/spanning-tree-summary.png)

**Ports, VLANs and spanning tree for one switch**

![Port view](screenshots/port-view.png)

**Review suggested fixes** (beta)

![Review suggested fixes](screenshots/approve-fixes.png)

**Actions: the warning, then the menu**

![Actions warning](screenshots/actions-warning.png)

![Actions menu](screenshots/actions-menu.png)

**Apply plan and dry run** (beta: check every command before applying)

![Apply plan](screenshots/apply-plan.png)

![Dry run](screenshots/dry-run.png)

## Works with

- Araknis AN-220 / AN-320 / AN-420 switches
- Araknis AN-210 / AN-310 switches (firmware 1.3.x, ports named gi1, gi2 ...): **read-only**. NetDiag checks them but never changes them, and doesn't read their event log
- Araknis AN-9xx (including newer AN-920 firmware) and Netgear M4250 / M4350
- Araknis access points (AN-830, AN-820-AP-I, AN-520-AP-O and others with the Araknis SSH menu), optional
- SSH (preferred) or Telnet turned on in each switch, and SSH in each AP you want included
- macOS, Windows or Linux with Python 3.8 or newer

## Install on a Mac (one line)

Open Terminal, paste this and press Return:

```bash
curl -fsSL https://raw.githubusercontent.com/jwheeler188/araknis-netdiag/main/install-mac.sh | bash
```

It installs the program with its own private Python and puts **Araknis NetDiag** on the Desktop to double-click. No admin password, Homebrew or Xcode tools needed. Run the same line again to update; your sites, backups and reports are left alone.

## Install and run (any system)

1. Download this repository (green **Code** button > **Download ZIP**) and unzip it anywhere.
2. Start it:
   - **Mac:** double-click `START HERE - Mac.command`. If macOS blocks it, right-click > Open > Open.
   - **Windows:** double-click `START HERE - Windows.bat`. If SmartScreen appears, click More info > Run anyway.
   - **Linux:** `bash start-linux.sh`
3. The first run checks for Python, asks where to keep its working folder, copies itself there and installs its one extra library (paramiko, for SSH). This needs an internet connection and takes about a minute.

After that, the same START HERE file goes straight to the menu. Your computer must be on the switches' network, on site or over VPN.

The full guide is in [README.txt](README.txt) and in the tool's Help menu.

## Advanced: driving it from the terminal

Every answer is read as an ordinary line of text, so you can pipe or script the menu answers, for example for a nightly backup. Each line answers the next question as if you had typed it and pressed Enter.

Run the installed copy directly; the START HERE launchers ask a question of their own first:

```bash
# Mac / Linux
PY="$HOME/Documents/Araknis-NetDiag/program/.venv/bin/python"
NETDIAG="$HOME/Documents/Araknis-NetDiag/program/netdiag.py"
# Windows: <working folder>\program\.venv\Scripts\python.exe and <working folder>\program\netdiag.py
```

Back up every switch of the first site, without showing the problem check:

```bash
printf '1\n1\n2\n1\nn\n\nb\nq\n' | "$PY" "$NETDIAG" > backup-log.txt
```

| Answer | Question |
|---|---|
| `1` | Use the saved working folder (start-up menu) |
| `1` | The first site in the list (sites are listed by name) |
| `2` | Diagnostics |
| `1` | Back up configuration and logs |
| `n` | "Show the problem check now?" (only asked if at least one switch was read) |
| *(empty)* | Press Enter to continue |
| `b` | Back to the main menu |
| `q` | Quit |

The same answers as a here-document, which is easier to read and edit:

```bash
"$PY" "$NETDIAG" > backup-log.txt <<'ANSWERS'
1
1
2
1
n

b
q
ANSWERS
```

In Diagnostics, `2` is the spanning-tree summary and `4` the problem check; follow each with an empty line for "Press Enter". Every problem check is also saved in the site's `reports` folder.

**What to watch for**

- **Run it once by hand first** and note the questions. The order depends on what's on disk: with no saved working folder the first question is the folder path, and if a backup fails for every switch the "Show the problem check now?" question is skipped.
- **Menus re-ask** on anything that isn't an option, so a spare blank line is harmless there. A question with a default (shown in `[brackets]`) takes it on an empty line.
- **When the input runs out**, a menu quits or goes back, questions with a default take the default, and a question with no default stops the program with `Input ended before this question was answered: ...`.
- **Passwords are not read from the pipe when you're in a terminal.** The password prompt reads the keyboard directly (always on Windows; on Mac/Linux whenever a terminal is attached), so a password line in your answers would be taken as the answer to the next question. For unattended runs, let the tool save that site's passwords (Site setup). Only with no terminal at all (cron, a scheduled task) does Mac/Linux read the password from the pipe, with a warning that it may be echoed.
- **Send the output somewhere** (`> file`, `| tee file`, `| less`). When the output is a screen, long screens stop at `Enter = more, Q = stop` and each stop uses up one answer line. When it isn't, colours, screen clearing, the NETDIAG start-up banner and those stops are turned off. `NO_COLOR=1` also turns colours off, and `COLUMNS` sets the width.
- **Monitor mode and the storm check are live.** Monitor mode asks for a time limit (minutes, 0 = none) right after the polling interval, so an unattended run stops by itself. With piped input it also stops on the next line it reads (for example a `q` sent later) on Mac/Linux; when the input runs out it keeps going until the time limit. Ctrl+C also stops it, but ends the program too.
- **Actions still need the typed `YES` and `CONFIRM`.** Piping them in works, but while the tool is in beta please apply changes by hand only, watching each step.
- **Command-line options:** `netdiag.py --selftest` runs an offline self-check and exits; the START HERE launchers accept `--repair` to reinstall. Everything else goes through the menus.

## Things worth knowing

- On some Araknis firmware (seen on 1.0.24), the SSH `--More--` pager drops the rest of a long listing. The tool works around it by reading one port and one VLAN at a time.
- Araknis switches can't export their configuration over the command line, so the tool's backup is a record of the settings, not a restorable file. Export a config backup from the web page or OvrC before changing anything.
- Araknis only applies a new PortFast setting after the port's link bounces.
- Saved passwords, if you choose to save them, are stored in plain text in the site's folder on your computer.

## License

MIT. See [LICENSE](LICENSE).
