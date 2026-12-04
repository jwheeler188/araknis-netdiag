ARAKNIS NETWORK DIAGNOSTIC  -  version 1.0
==========================================

A menu-driven tool for checking Araknis switch networks for spanning-tree and VLAN
problems, the usual cause of AV-over-IP dropouts and devices that randomly go offline.

What it does
  * Backs up everything each switch reports (ports, VLANs, spanning tree, LLDP
    neighbours, logs) into a folder on your computer.
  * Shows how many spanning-tree topology changes each switch has had, which switch
    is the root, and what the logs say.
  * Shows every port's link, VLANs and spanning-tree / edge settings.
  * Flags likely problems and explains each one in plain English.
  * Suggests fixes. You approve the ones you want, and they go into an "apply plan".
  * Applies the plan from a separate Actions menu, one switch at a time, with
    warnings, the exact commands shown first, and a typed CONFIRM.
  * Monitor mode: watches spanning tree on every switch live and logs every change.
  * Draws a network diagram (opens in your web browser; print it to PDF), including a
    timeline of everything monitor mode has seen.
  * Fixes the common "VPN to an Araknis router stalls on big transfers" problem on
    your own computer (VPN profile MTU).

Works with
  * Araknis AN-2xx / AN-3xx / AN-4xx switches (AN-310, AN-320, AN-420, ...)
  * Araknis AN-9xx (including newer AN-920 firmware) and Netgear M4250 / M4350 switches
  * SSH (preferred) or Telnet has to be turned on in each switch.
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
  1  Back up configuration and logs  ...  always start here. Reads every switch.
  2  Spanning-tree summary  .........  topology changes, root switch, root history, logs.
  3  Ports, VLANs, spanning tree  ...  one switch, port by port.
  4  Check for problems  ............  plain-English list, most serious first, then the most
                                    recent. Each shows when it last happened (your computer's
                                    local time), or says it's a setting or a count with no time.
  5  Review suggested fixes  ........  approve fixes into the apply plan.
  6  Monitor spanning tree live  ....  leave it running; press Q (or Enter) to stop and
                                    go back to the menu. Its events also appear in the diagram.
  7  Network diagram  ...............  opens in your browser.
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
  4  Add a change by hand  .......  edge ports, VLANs, priority, BPDU Guard, port bounce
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
  * A brand-new or factory-reset Araknis AN-320 has its ports set to "Admit Only
    Untagged". A link between switches that carries tagged VLANs then silently drops
    them. The check flags this.
  * Many Araknis switches only log "Critical" events, so their logs show no spanning-tree
    changes. The tool uses the switches' own counters instead.
  * If a backup says a session "stalled" and you're on a VPN, the VPN is probably dropping
    large packets. See section 6.
  * On some Araknis firmware the command-line "--More--" pager drops the rest of a long
    listing. The tool works around this by reading one port and one VLAN at a time.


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


7. WHERE YOUR FILES ARE
-----------------------
  <working folder>/sites/<site name>/
      backups/<date>/   everything each switch reported (.txt), parsed data, session logs
      reports/          problem checks (.txt) and network diagrams (.html)
      plans/            the apply plan and its history
      changes/          before/after copies and full session logs of every change
      monitor/          monitor-mode logs
      credentials.json  saved passwords, ONLY if you chose to save them (plain text;
                        delete it, or use Site setup > Forget saved passwords)

  <working folder>/program/                the tool itself
  <working folder>/vpn-profile-backups/    original VPN profiles, if you used the VPN fix
