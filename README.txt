ARAKNIS NETWORK DIAGNOSTIC  -  version 0.0.6b (beta)
=====================================================

BETA: PLEASE READ
  This is an early beta. Backups, the spanning-tree summary, the port view and monitor
  mode are working well. The ANALYSIS (Diagnostics > 4 "Check for problems" and
  Diagnostics > 5 "Review suggested fixes") and the NETWORK / APPLY PLAN screens
  (Actions > 1-3) are still being perfected:
    * a finding can be wrong, missing or ranked too high or too low,
    * a suggested fix may not be the right fix for your network.
  Treat the findings as pointers, not verdicts. Check the plan and the exact commands
  (Actions > 2, dry run) yourself before you apply anything, and keep a config backup
  exported from each switch's web page or OvrC. Please report anything that looks wrong.

Screenshots of every main screen are in the "screenshots" folder (made with a demo site
and made-up switches).

A menu-driven tool for checking Araknis switch networks for spanning-tree and VLAN
problems, the usual cause of AV-over-IP dropouts and devices that randomly go offline.

What it does
  * Backs up everything each switch reports (ports, VLANs, spanning tree, LLDP
    neighbours, PoE, logs) into a folder on your computer.
  * Reads the Araknis access points the switches see (uptime, firmware, Wi-Fi channels,
    Ethernet errors), using status pages only.
  * Shows how many spanning-tree topology changes each switch has had, which switch
    is the root, and what the logs say.
  * Shows every port's link, VLANs and spanning-tree / edge settings.
  * Flags likely problems and explains each one in plain English.
  * Suggests fixes. You approve the ones you want, and they go into an "apply plan".
  * Applies the plan from a separate Actions menu, one switch at a time, with
    warnings, the exact commands shown first, and a typed CONFIRM.
  * Reads each switch's processor (CPU) load and memory, and flags a busy switch.
  * Reads every AP's list of connected Wi-Fi clients (band, SSID, name, IP, signal) and
    counts the site's devices: Wi-Fi clients by SSID plus wired devices.
  * Monitor mode: watches spanning tree, switch CPU and ARP/broadcast load live, logs
    every change, and records every reading to an evidence file you can hand to support.
  * Draws a network diagram (opens in your web browser; print it to PDF) with each
    switch's access points beside it, PoE per port, and a timeline of everything monitor
    mode has seen.
  * Fixes the common "VPN to an Araknis router stalls on big transfers" problem on
    your own computer (VPN profile MTU).

Works with
  * Araknis AN-220 / AN-320 / AN-420 switches
  * Araknis AN-210 / AN-310 switches (firmware 1.3.x, ports named gi1, gi2 ...):
    READ-ONLY. The tool checks them but never changes them, and doesn't read their
    event log. Edge is what the port is doing now, not its setting.
  * Araknis AN-9xx (including newer AN-920 firmware) and Netgear M4250 / M4350 switches
  * Araknis access points (AN-830, AN-520 and others with the Araknis SSH menu).
    Optional: switches are checked without them.
  * SSH (preferred) or Telnet has to be turned on in each switch, and SSH in each AP
    you want included.
  * PoE readings: Araknis AN-9xx / Netgear (FASTPATH) PoE switches. Not yet on
    AN-220/320/420 PoE models.
  * Mac, Windows or Linux, with Python 3.8 or newer (the installer checks this).


1. INSTALL AND START
--------------------
Unzip the folder anywhere (your Desktop is fine), then:

  Mac:      double-click  "START HERE - Mac.command"
            If the Mac says it can't be opened because it's from an unidentified
            developer: right-click the file, choose Open, then Open again.
  Windows:  double-click  "START HERE - Windows.bat"
            If Windows SmartScreen appears: click "More info", then "Run anyway".
  Linux:    in a terminal:  bash start-linux.sh

The first time, it will:
  * check that Python is installed (and tell you how to get it if it isn't),
  * ask where to keep its working folder (press Enter for Documents/Araknis-NetDiag),
  * copy itself there and install the one extra library it needs (paramiko, for SSH).
    This needs an internet connection and takes about a minute.

After that, double-clicking the same START HERE file goes straight to the menu.
(To repair or move the install, start it and type R or W at the first question.)

Your computer must be on the same network as the switches: plugged in on site, or
connected over VPN.


2. FIRST TIME ON A NETWORK
--------------------------
  1. Choose "New site" and give it a name (for example the customer's name).
  2. Say how many switches there are, then type each one's IP address and a name.
  3. Enter the switch login (username and password). If they're all the same, say so
     and type it once. The password is hidden as you type. You can let the tool remember
     it on this computer, or be asked again each time.
  4. "Test the logins" connects to each switch and identifies what kind it is.

Default usernames: Araknis switches usually use "araknis"; Netgear usually uses "admin".


3. FINDING THE PROBLEM  (Main menu > 2 Diagnostics - nothing here changes anything)
-------------------------------------------------------------------------------------
  1  Back up configuration and logs  ...  always start here. Reads every switch, then every
                                    access point the switches see (see "Access points" below).
  2  Spanning-tree summary  .........  topology changes, root switch, root history, logs.
  3  Ports, VLANs, spanning tree  ...  one switch, port by port.
  4  Check for problems  ............  plain-English list, most serious first, then the most
                                    recent. Each shows when it last happened (your computer's
                                    local time), or says it's a setting or a count with no time.
  5  Review suggested fixes  ........  approve fixes into the apply plan.
  6  Monitor spanning tree live  ....  leave it running; press Q (or Enter) to stop and
                                    go back to the menu, or give it a time limit in minutes
                                    when it starts (0 = no limit). Also shows each switch's CPU and the
                                    broadcasts (ARP) coming from the router, and records every
                                    reading to an evidence file. Its events also appear in the diagram.
  7  Network diagram  ...............  opens in your browser. APs appear beside the switch they
                                    are plugged into, with port, link speed, PoE watts, link
                                    drops, uptime and channels; switch boxes show total PoE
                                    and CPU.
  8  Previous backups and reports
  9  ARP / broadcast storm check ..  broadcasts per second on every port, measured live,
                                    and where they come into the network

What the severities mean
  HIGH     very likely causing problems now. Deal with it.
  MEDIUM   a real weakness that will cause problems at some point.
  LOW      worth tidying up.
  INFO     for your information; usually nothing to do.


4. FIXING  (Main menu > 3 Actions - THESE CHANGE THE SWITCHES)
--------------------------------------------------------------
Actions are kept in their own menu behind a warning. Before using it:
  * Run a fresh backup in Diagnostics.
  * Export a config backup from each switch's web page or OvrC. Araknis switches can't
    export their configuration over the command line, so this tool's backup is a record
    of the settings, not a file you can restore.
  * Work when the customer isn't using the system.

Then:
  1  Review the apply plan  ......  what you approved in Diagnostics > 5
  2  Preview (dry run)  ..........  the exact commands, nothing is sent
  3  Apply  ......................  one switch at a time; shows the commands, waits for you
                                    to type CONFIRM, saves a before/after copy, checks the result
  4  Add a change by hand  .......  edge ports, switch links, VLANs, priority, BPDU Guard, port bounce
  5  Save configuration  .........  makes the switch keep its changes after a reboot
  6  Remove items from the plan

Changes are live as soon as they're applied but are only saved permanently when you say
so. Until then, rebooting the switch undoes them.

The tool refuses some changes outright, even if you ask:
  * making a link to another switch an edge port, bouncing it, or changing its VLANs
    in a way that could cut off everything behind it
  * removing a port from VLAN 1
  * VLAN changes for a VLAN that doesn't exist on that switch yet (create it in the web
    page first)


5. GOOD TO KNOW
---------------
  * Araknis only applies a new edge (PortFast) setting after the port's link goes down
    and up again, for example when the device on it reboots. The tool can "bounce" the
    port for you, but if the device is powered by the switch (PoE) it will reboot.
  * Access points and MOTU AVB switches are left as non-edge ports on purpose, so the check
    doesn't suggest PortFast for them. APs are recognised by LLDP and MOTU by its MAC address.
  * A brand-new or factory-reset Araknis AN-320 has its ports set to "Admit Only
    Untagged". A link between switches that carries tagged VLANs then silently drops
    them. The check flags this.
  * Many Araknis switches only log "Critical" events, so their logs show no spanning-tree
    changes. The tool uses the switches' own counters instead.
  * If a backup says a session "stalled" and you're on a VPN, the VPN is probably dropping
    large packets. See section 6.
  * On some Araknis firmware the command-line "--More--" pager drops the rest of a long
    listing. The tool works around this by reading one port and one VLAN at a time.

Access points and PoE
  * Finding APs: after reading the switches, the backup reads every AP the switches see
    over LLDP. Nothing to set up. To give them friendly names (or add an AP the switches
    don't report), add an "aps" list to the site's site.json:
        "aps": [{"name": "Living-Room-AP", "ip": "192.0.2.11"}, ...]
  * Login: an AP uses its own saved login if there is one, otherwise the switch login.
    Araknis installs usually share one admin login, so there's normally nothing to enter.
  * Turn on SSH in each AP's web page. APs without SSH are listed as "not read" and the
    switch checks still run.
  * Read-only: the tool walks the AP's status pages only (uptime, Ethernet counters,
    channels, model, firmware). It never sends reboot, kick-client or management commands.
  * Uptime: the AP's menu reports it in whole days ("up 2 days"), so times based on it
    are approximate.
  * Some outdoor APs (AN-520-AP-O) report an internal address over LLDP. The tool
    matches APs by MAC address, so they still appear on the right switch port.
  * New checks: all APs restarted at about the same time (a "reboot all APs" command,
    a PoE reset or a switch reboot), Ethernet errors on an AP's uplink, PoE close to the
    switch's budget, and PoE faults on a port.
  * PoE comes from the switch ("show poe" and "show poe port info all"): watts per port,
    PoE class, fault status, and the switch's total against its budget.

  * Wi-Fi clients: each backup also reads every AP's connected-client list over the AP's
    web API (the same list as its "Wi-Fi Status" page; read-only, same login as SSH). Saved
    as AP_<name>.clients.json. The diagram shows the count on each AP, a Wi-Fi clients
    column in the AP table and a Devices card (clients by SSID and band, wired device count,
    weakest clients). Flagged: 3 or more devices on one AP at -75 dBm or weaker.
    The AP's web login expires after about 10-15 minutes; the tool renews it only when
    needed, so the AP's log doesn't fill with logins.

Switch CPU and memory
  * Every backup reads each switch's processor load and memory (read-only):
      AN-9xx / Netgear: "show process cpu" - true 5 s, 1 minute and 5 minute averages,
                        plus the busiest tasks.
      AN-2xx/3xx/4xx:   "show system utilization" - only an instant reading, so the backup
                        takes 5 readings 3 s apart and averages them. Single readings jump a
                        lot (10% then 75%), partly from the tool's own login; use the average.
  * Shown on each switch box in the diagram ("CPU 35%") and in the switch's port card.
  * A busy switch processor can miss spanning-tree messages, which looks like root flips.
    Flagged from 60% (AN-9xx, 5-minute average) or 50% (AN-3xx, average of readings).
    Memory is flagged at 95% used.

Monitor mode: CPU, ARP and the evidence file
  * Every poll reads spanning tree; once a minute it also reads each switch's CPU and
    memory and the broadcast counter on the switch port the router is plugged into
    (on these networks broadcasts are nearly all the router's ARP).
  * ARP over a VPN: it can't be captured on your computer. A VPN is a routed tunnel and
    only carries traffic addressed to you, never the site's broadcasts. So the monitor
    measures ARP at the site instead:
      - the router-port broadcast counter (always on, nothing to set up), and
      - optional: the ARP counters of a Mac at the site, e.g. the Savant host, over SSH
        with your key ("netstat -s -p arp", no sudo, nothing installed). Monitor mode asks
        for it (user@ip, '-' for none) and remembers it per site ("arp_host" in site.json).
        It needs key-based SSH; with a password prompt it is skipped.
    The Mac's reading can swing between samples (e.g. 50 then 90 a second) because
    Araknis routers send their ARP in bursts; look at the average.
  * Wi-Fi clients: monitor mode asks whether to track the APs' clients too. Once a minute it
    reads every AP's client list and records each change:
      JOIN / LEAVE   a device connected / disconnected (AP, band, SSID, last signal)
      ROAM           moved to another AP (from and to, with the signal on each)
      BAND           switched 2.4 / 5 / 6 GHz on the same AP;  IP  got a new address
    If an AP doesn't answer, its devices are kept as last seen (not reported as gone).
    Written to monitor/wifi_<date>.log and to the evidence file (kind = wifi). Resolution is
    the polling interval: a drop shorter than a minute can be missed. iPhones and Android
    phones use a private (random) Wi-Fi address per network, so find them by name or IP.
  * Evidence file: every run writes monitor/evidence_<date>_<time>.csv. It has a header
    (site, switch models, firmware, IPs, router ports, ARP host, polling interval) and one
    row per reading: spanning-tree root, root port, topology-change count, CPU, memory,
    broadcasts per second, ARP per second, plus every event. It opens in Excel or Numbers.
    This is the file to give a remote Araknis/Snap One technician.
  * CPU spikes are also logged as events: AN-9xx 1-minute average 80% or more, AN-3xx
    instant reading 95% or more.


6. VPN FIX  (Main menu > 7 - changes this computer only)
--------------------------------------------------------
When you work over an Araknis router's VPN, big transfers can stall or crawl: switch backups,
the router's and switches' web pages, FTP. The router's OpenVPN tunnel drops full-size packets.
The fix is to make the tunnel use smaller packets (MTU 1200).

Main menu > 7 does it for you:
  * shows the VPN tunnels connected right now and their size (MTU),
  * lists the OpenVPN profiles on this computer (OpenVPN Connect's stored copies, Tunnelblick,
    and .ovpn files in Downloads); Araknis ones are marked,
  * adds two lines to the profiles you choose, after backing each one up:
        tun-mtu 1200
        mssfix 1160
Then disconnect the VPN and connect it again. Come back to Main menu > 7 and the tunnel
should show MTU 1200. Backups of the original profiles are in <working folder>/vpn-profile-backups.

If you import a fresh copy of a profile later, run it again for that copy. To do it by
hand instead, open the .ovpn file in a text editor and add those two lines near the top
(above the <ca> section).


7. ADVANCED: DRIVING IT FROM THE TERMINAL
-----------------------------------------
The tool reads every answer as an ordinary line of text, so you can pipe or script the
menu answers in, for example to take a backup every night. Each line answers the next
question, exactly as if you had typed it and pressed Enter.

Run the installed copy directly (the START HERE launchers ask their own question first):
  Mac / Linux:  "<working folder>/program/.venv/bin/python" "<working folder>/program/netdiag.py"
  Windows:      "<working folder>\program\.venv\Scripts\python.exe" "<working folder>\program\netdiag.py"
Below, PY stands for the first part and NETDIAG for the second.

Example: back up every switch of the first site, without showing the problem check:
  printf '1\n1\n2\n1\nn\n\nb\nq\n' | "$PY" "$NETDIAG" > backup-log.txt
The answers, in order:
  1   use the saved working folder     (start-up menu)
  1   the first site in the list       (site menu; sites are listed by name)
  2   Diagnostics
  1   Back up configuration and logs
  n   "Show the problem check now?"    (only asked if at least one switch was read)
  ""  Press Enter to continue
  b   back to the main menu
  q   quit

The same thing as a here-document, which is easier to read and edit:
  "$PY" "$NETDIAG" > backup-log.txt <<'ANSWERS'
  1
  1
  2
  1
  n

  b
  q
  ANSWERS

Other useful paths: 2 = spanning-tree summary, 4 = problem check (both followed by an
empty line for "Press Enter"). Every run also writes its report to the site's reports
folder, so you can read the result there.

What to watch for
  * Run it once by hand first and write down the questions it asks. The order changes
    with what's on disk: if no working folder is saved yet, the first question is the
    folder path instead of the start-up menu; if a backup fails for every switch, the
    "Show the problem check now?" question is skipped.
  * Menus ignore anything that isn't an option and ask again, so a spare blank line is
    harmless there. A question with a default (shown in [brackets]) takes the default on
    an empty line.
  * When the input runs out: a menu quits (or goes back), a question with a default takes
    the default, yes/no questions take their default, and a question with no default
    stops the program with "Input ended before this question was answered: ...".
  * Passwords: the password prompt does NOT read from the pipe when you run it in a
    terminal (Mac/Linux read it straight from the keyboard; Windows always does). So
    don't put the password in your answers: it would be taken as the answer to the next
    question. For unattended runs, let the tool save the passwords for that site
    (Site setup), so it doesn't ask. Only when there is no terminal at all (cron,
    a scheduled task) does Mac/Linux read the password line from the pipe, with a
    warning that it may be echoed.
  * Send the output to a file or another program (> file, | tee file, | less). When the
    output goes to the screen, long screens stop at "Enter = more, Q = stop" and each of
    those stops uses up one of your answer lines. When the output isn't a screen, colours,
    screen clearing, the NETDIAG start-up banner and the "more" stops are all turned
    off (NO_COLOR=1 also turns colours off). The screen width comes from the terminal,
    or from the COLUMNS variable.
  * Monitor mode and the storm check measure live. Monitor mode asks for a time limit
    (minutes, 0 = none) after the polling interval, so an unattended run stops by itself.
    With piped input it also stops on the next line it reads (e.g. "q" sent later) on
    Mac/Linux; when the input runs out it keeps going until the time limit. Ctrl+C
    also stops it, but ends the program too.
  * The Actions menu still needs the typed YES and CONFIRM. Piping those in works, but
    while the tool is in beta, please apply changes by hand only, watching each step.
  * Command-line options: netdiag.py --selftest runs a quick offline self-check and
    exits. The START HERE launchers accept --repair (reinstall the program and its
    library). There are no other options; everything else goes through the menus.


8. WHERE YOUR FILES ARE
-----------------------
  <working folder>/sites/<site name>/
      backups/<date>/   everything each switch reported (.txt), parsed data, session logs;
                        each AP as AP_<name>.txt (what it said) and AP_<name>.ap.json
      reports/          problem checks (.txt) and network diagrams (.html)
      plans/            the apply plan and its history
      changes/          before/after copies and full session logs of every change
      monitor/          monitor-mode event logs (monitor_<date>.log), Wi-Fi client changes
                        (wifi_<date>.log) and one evidence file per run (evidence_<date>_<time>.csv)
      credentials.json  saved passwords, ONLY if you chose to save them (plain text;
                        delete it, or use Site setup > Forget saved passwords)

  <working folder>/program/                the tool itself
  <working folder>/vpn-profile-backups/    original VPN profiles, if you used the VPN fix
