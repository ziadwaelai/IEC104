#!/bin/sh
# virtual screen -> VNC -> noVNC (browser), then the simulator window on that screen
Xvfb :0 -screen 0 1280x720x24 -nolisten tcp &
export DISPLAY=:0
sleep 1
fluxbox >/dev/null 2>&1 &          # window manager: gives the window keyboard focus
x11vnc -display :0 -forever -shared -nopw -quiet -bg -rfbport 5900
websockify --web /usr/share/novnc 6080 localhost:5900 >/dev/null 2>&1 &
cd /sim
exec python3 /opt/iec104rs/iec104rs.py -i iec104rs.csv
