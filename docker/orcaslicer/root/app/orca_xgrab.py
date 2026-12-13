#!/usr/bin/env python3
"""Grab a horizontal strip of one X window (stdlib ctypes + libX11).

usage: orca_xgrab.py WINDOW_ID Y0 Y1 [X0 X1]  -> stdout: "W H BYTES_PER_LINE\\n" + BGRA rows
Unlike ``xwd`` this reads only the strip, so a GL child window elsewhere in the window (the 3D
canvas) cannot make the request fail with BadMatch.
"""

import ctypes
import ctypes.util
import sys


class XImage(ctypes.Structure):
    _fields_ = [
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("xoffset", ctypes.c_int),
        ("format", ctypes.c_int),
        ("data", ctypes.c_void_p),
        ("byte_order", ctypes.c_int),
        ("bitmap_unit", ctypes.c_int),
        ("bitmap_bit_order", ctypes.c_int),
        ("bitmap_pad", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("bytes_per_line", ctypes.c_int),
        ("bits_per_pixel", ctypes.c_int),
    ]


def main() -> int:
    wid, y0, y1 = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
    x = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
    x.XOpenDisplay.restype = ctypes.c_void_p
    x.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x.XGetImage.restype = ctypes.POINTER(XImage)
    x.XGetImage.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_ulong,
        ctypes.c_int,
    ]
    x.XGetGeometry.argtypes = [ctypes.c_void_p, ctypes.c_ulong] + [ctypes.c_void_p] * 7
    x.XSetErrorHandler.restype = ctypes.c_void_p
    handler = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)(lambda d, e: 0)
    x.XSetErrorHandler(handler)
    d = x.XOpenDisplay(None)
    if not d:
        return 1
    root, gx, gy, gw, gh, bw, depth = (
        ctypes.c_ulong(),
        ctypes.c_int(),
        ctypes.c_int(),
        ctypes.c_uint(),
        ctypes.c_uint(),
        ctypes.c_uint(),
        ctypes.c_uint(),
    )
    if not x.XGetGeometry(d, wid, *[ctypes.byref(v) for v in (root, gx, gy, gw, gh, bw, depth)]):
        return 1
    x0 = int(sys.argv[4]) if len(sys.argv) > 5 else 0
    w = (int(sys.argv[5]) + 1 if len(sys.argv) > 5 else gw.value) - x0
    img = x.XGetImage(d, wid, x0, y0, w, y1 - y0 + 1, 0xFFFFFFFF, 2)  # ZPixmap
    if not img:
        return 1
    im = img.contents
    if im.bits_per_pixel != 32 or im.byte_order != 0:
        return 1
    sys.stdout.buffer.write(f"{im.width} {im.height} {im.bytes_per_line}\n".encode())
    sys.stdout.buffer.write(ctypes.string_at(im.data, im.bytes_per_line * im.height))
    return 0


if __name__ == "__main__":
    sys.exit(main())
