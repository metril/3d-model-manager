#!/usr/bin/env python3
"""Ask one X window to close, like a click on its title bar's close button (stdlib ctypes).

usage: orca_xclose.py WINDOW_ID
Sends the EWMH ``_NET_CLOSE_WINDOW`` client message to the root window (the window manager then
sends WM_DELETE_WINDOW). xdotool 3.2016 has no polite close (``windowclose`` destroys the
window under the toolkit, ``windowkill`` kills the client), and this touches neither the
pointer nor the keyboard.
"""

import ctypes
import ctypes.util
import sys


class ClientMessage(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("message_type", ctypes.c_ulong),
        ("format", ctypes.c_int),
        ("data", ctypes.c_long * 5),
    ]


def main() -> int:
    wid = int(sys.argv[1])
    x = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
    x.XOpenDisplay.restype = ctypes.c_void_p
    x.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x.XDefaultRootWindow.restype = ctypes.c_ulong
    x.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    x.XInternAtom.restype = ctypes.c_ulong
    x.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    x.XSendEvent.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_int,
        ctypes.c_long,
        ctypes.c_void_p,
    ]
    x.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
    d = x.XOpenDisplay(None)
    if not d:
        return 1
    ev = ClientMessage()
    ev.type = 33  # ClientMessage
    ev.send_event = 1
    ev.display = d
    ev.window = wid
    ev.message_type = x.XInternAtom(d, b"_NET_CLOSE_WINDOW", 0)
    ev.format = 32
    ev.data[0] = 0  # CurrentTime
    ev.data[1] = 2  # source indication: pager / direct user action
    mask = (1 << 20) | (1 << 19)  # SubstructureRedirect | SubstructureNotify
    ok = x.XSendEvent(d, x.XDefaultRootWindow(d), 0, mask, ctypes.byref(ev))
    x.XSync(d, 0)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
