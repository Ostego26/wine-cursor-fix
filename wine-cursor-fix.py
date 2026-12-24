#!/usr/bin/env python3
# Copyright (c) 2026 Rolice International LLC (dba Rolice Labs).
# SPDX-License-Identifier: MIT
"""wine-cursor-fix: put the arrow pointer back where Wine leaves a blank cursor.

A stopgap for WineHQ bug 58922: the mouse pointer goes invisible over WebView2
content (for example the Stamps.com desktop app). The page is drawn by another
process (msedgewebview2.exe), and Wine's X11 driver cannot create an X cursor
from that process's cursor handles ("from other process"), so the window is left
with a blank cursor (see brandow's analysis and patch in comment 3 on the bug;
that patch is the real fix).

This daemon listens for X cursor changes (XFixes CursorNotify, so it is
event-driven and idle otherwise). When the cursor turns blank while the pointer
is over a window whose WM_CLASS name or class matches one of the targets, it
defines the cursor theme's normal arrow on that window. Real cursors (text beam,
resize) are not blank, so they are left alone.

X11 only. Needs libX11, libXfixes and libXcursor. MIT licensed.
"""
import argparse
import ctypes
import ctypes.util
import os
import sys
import time

DEFAULT_TARGETS = "stamps.exe,msedgewebview2.exe"
XC_LEFT_PTR = 68                      # core X font cursor fallback if the theme has no left_ptr


def _lib(name, fallback):
    path = ctypes.util.find_library(name) or fallback
    try:
        return ctypes.CDLL(path)
    except OSError:
        sys.exit(f"wine-cursor-fix: cannot load {path} (install the lib{name} runtime package)")


X = _lib("X11", "libX11.so.6")
XF = _lib("Xfixes", "libXfixes.so.3")
XC = _lib("Xcursor", "libXcursor.so.1")
ul, c_p = ctypes.c_ulong, ctypes.c_void_p


class CursorImage(ctypes.Structure):
    _fields_ = [("x", ctypes.c_short), ("y", ctypes.c_short),
                ("width", ctypes.c_ushort), ("height", ctypes.c_ushort),
                ("xhot", ctypes.c_ushort), ("yhot", ctypes.c_ushort),
                ("cursor_serial", ul), ("pixels", ctypes.POINTER(ul)),
                ("atom", ul), ("name", ctypes.c_char_p)]


class ClassHint(ctypes.Structure):
    # Raw pointers on purpose: XGetClassHint allocates these strings and they must be
    # released with XFree. Declaring them c_char_p makes ctypes hand back a Python copy,
    # and XFree on that crashes the process.
    _fields_ = [("res_name", c_p), ("res_class", c_p)]


X.XOpenDisplay.restype = c_p; X.XOpenDisplay.argtypes = [ctypes.c_char_p]
X.XDefaultRootWindow.restype = ul; X.XDefaultRootWindow.argtypes = [c_p]
X.XNextEvent.argtypes = [c_p, c_p]; X.XFlush.argtypes = [c_p]
X.XQueryPointer.argtypes = ([c_p, ul] + [ctypes.POINTER(ul)] * 2
                            + [ctypes.POINTER(ctypes.c_int)] * 4 + [ctypes.POINTER(ctypes.c_uint)])
X.XQueryTree.argtypes = [c_p, ul, ctypes.POINTER(ul), ctypes.POINTER(ul),
                         ctypes.POINTER(c_p), ctypes.POINTER(ctypes.c_uint)]
X.XGetClassHint.argtypes = [c_p, ul, ctypes.POINTER(ClassHint)]
X.XDefineCursor.argtypes = [c_p, ul, ul]; X.XFree.argtypes = [c_p]
X.XSetErrorHandler.argtypes = [c_p]
X.XCreateFontCursor.restype = ul; X.XCreateFontCursor.argtypes = [c_p, ctypes.c_uint]
XF.XFixesQueryExtension.argtypes = [c_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
XF.XFixesSelectCursorInput.argtypes = [c_p, ul, ul]
XF.XFixesGetCursorImage.restype = ctypes.POINTER(CursorImage); XF.XFixesGetCursorImage.argtypes = [c_p]
XC.XcursorLibraryLoadCursor.restype = ul; XC.XcursorLibraryLoadCursor.argtypes = [c_p, ctypes.c_char_p]

XFIXES_DISPLAY_CURSOR_NOTIFY_MASK = 1
XFIXES_CURSOR_NOTIFY = 1              # offset from the extension's event base

# Ignore X errors (typically BadWindow from a window that closed mid-walk).
_ERROR_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int, c_p, c_p)(lambda d, e: 0)


def cursor_is_blank(dpy):
    """True if the current cursor image has no visible pixels."""
    img = XF.XFixesGetCursorImage(dpy)
    if not img:
        return False
    c = img.contents
    n = c.width * c.height
    blank = n <= 1 or not any((c.pixels[i] >> 24) & 0xFF for i in range(n))
    X.XFree(img)
    return blank


def _class_of(dpy, win):
    h = ClassHint()
    if not X.XGetClassHint(dpy, win, ctypes.byref(h)):
        return None
    name = ctypes.string_at(h.res_name).lower() if h.res_name else b""
    cls = ctypes.string_at(h.res_class).lower() if h.res_class else b""
    if h.res_name:
        X.XFree(h.res_name)
    if h.res_class:
        X.XFree(h.res_class)
    return name, cls


def target_under_pointer(dpy, root, targets):
    """Deepest window under the pointer, if it or an ancestor matches a target class."""
    r, child = ul(), ul()
    i, m = ctypes.c_int(), ctypes.c_uint()
    win, deepest = root, None
    while X.XQueryPointer(dpy, win, ctypes.byref(r), ctypes.byref(child), ctypes.byref(i),
                          ctypes.byref(i), ctypes.byref(i), ctypes.byref(i), ctypes.byref(m)):
        if not child.value:
            break
        win = deepest = child.value
    win = deepest
    while win and win != root:
        hint = _class_of(dpy, win)
        if hint and (hint[0] in targets or hint[1] in targets):
            return deepest
        rr, parent, kids, nkids = ul(), ul(), c_p(), ctypes.c_uint()
        if not X.XQueryTree(dpy, win, ctypes.byref(rr), ctypes.byref(parent),
                            ctypes.byref(kids), ctypes.byref(nkids)):
            break
        if kids:
            X.XFree(kids)
        win = parent.value
    return None


def run(display, targets, cursor_name, verbose):
    dpy = X.XOpenDisplay(display.encode() if display else None)
    if not dpy:
        raise ConnectionError(f"cannot open X display {display or os.environ.get('DISPLAY', '(unset)')}")
    X.XSetErrorHandler(ctypes.cast(_ERROR_HANDLER, c_p))
    ev_base, err_base = ctypes.c_int(), ctypes.c_int()
    if not XF.XFixesQueryExtension(dpy, ctypes.byref(ev_base), ctypes.byref(err_base)):
        sys.exit("wine-cursor-fix: X server has no XFixes extension")
    root = X.XDefaultRootWindow(dpy)
    arrow = XC.XcursorLibraryLoadCursor(dpy, cursor_name.encode()) or X.XCreateFontCursor(dpy, XC_LEFT_PTR)
    XF.XFixesSelectCursorInput(dpy, root, XFIXES_DISPLAY_CURSOR_NOTIFY_MASK)
    if verbose:
        print(f"wine-cursor-fix: watching for {sorted(t.decode() for t in targets)}", file=sys.stderr)
    event = ctypes.create_string_buffer(256)      # larger than sizeof(XEvent)
    while True:
        X.XNextEvent(dpy, event)
        if ctypes.c_int.from_buffer(event).value != ev_base.value + XFIXES_CURSOR_NOTIFY:
            continue
        if cursor_is_blank(dpy):
            win = target_under_pointer(dpy, root, targets)
            if win:
                X.XDefineCursor(dpy, win, arrow)
                X.XFlush(dpy)
                if verbose:
                    print(f"wine-cursor-fix: restored arrow on window 0x{win:x}", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser(description="Restore the arrow cursor where Wine leaves it blank (WineHQ bug 58922).")
    ap.add_argument("--targets", default=os.environ.get("WINE_CURSOR_FIX_TARGETS", DEFAULT_TARGETS),
                    help="comma-separated WM_CLASS names/classes to fix (env WINE_CURSOR_FIX_TARGETS; "
                         f"default {DEFAULT_TARGETS})")
    ap.add_argument("--cursor", default=os.environ.get("WINE_CURSOR_FIX_CURSOR", "left_ptr"),
                    help="cursor theme name to apply (env WINE_CURSOR_FIX_CURSOR; default left_ptr)")
    ap.add_argument("--display", default=None, help="X display (default: $DISPLAY)")
    ap.add_argument("--once", action="store_true", help="exit on error instead of reconnecting")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    targets = {t.strip().lower().encode() for t in a.targets.split(",") if t.strip()}
    if not targets:
        sys.exit("wine-cursor-fix: no targets given")
    while True:                                   # survive X restarts and display hiccups
        try:
            run(a.display, targets, a.cursor, a.verbose)
        except KeyboardInterrupt:
            return
        except SystemExit:
            if a.once:
                raise
            time.sleep(10)
        except Exception as e:                    # noqa: BLE001 - keep the daemon alive
            print(f"wine-cursor-fix: {e}", file=sys.stderr)
            if a.once:
                sys.exit(1)
            time.sleep(5)


if __name__ == "__main__":
    main()
