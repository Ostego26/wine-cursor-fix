# wine-cursor-fix

A small X11 daemon that brings the plain arrow pointer back over WebView2
content in Wine apps. It is a **stopgap** for
[WineHQ bug 58922](https://bugs.winehq.org/show_bug.cgi?id=58922) until a fix
lands in Wine, and it works on **X11 only**.

The real fix belongs in Wine's X11 driver: brandow posted a patch for that on the
bug ([comment 3](https://bugs.winehq.org/show_bug.cgi?id=58922#c3), attachment
81604). If you can build Wine, that patch is the better route. This daemon is for
people running a stock Wine package. See also [Related](#related).

## Problem

Some Windows desktop apps are a thin native shell around a Microsoft Edge
WebView2 page. The Stamps.com desktop app is one of them. Under Wine, once
WebView2 renders, the pointer goes **invisible** whenever it is over the page.

The cause, as brandow explains in
[comment 3 on the bug](https://bugs.winehq.org/show_bug.cgi?id=58922#c3): the
page is drawn by a separate process (`msedgewebview2.exe`), and the cursors it
sets belong to that process. When Wine's X11 driver tries to turn such a
cross-process cursor handle into an X cursor for the app's window, it cannot
(Wine's debug log says the cursor is "from other process"), and the window ends up
with a blank cursor. brandow's patch makes the driver fall back to the standard
X11 arrow in that case; this daemon produces the same visible result from
outside Wine.

## Install

Requirements: an X11 session (not native Wayland), Python 3 (standard library
only), and `libX11`, `libXfixes` and `libXcursor`, which a normal X desktop
already has.

```bash
mkdir -p ~/.local/bin ~/.config/systemd/user
install -m 755 wine-cursor-fix.py ~/.local/bin/wine-cursor-fix.py
install -m 644 wine-cursor-fix.service ~/.config/systemd/user/
systemctl --user daemon-reload
```

If your display is not `:0`, edit `DISPLAY=` in the unit.

### Recommended: start it with the app, not at login

The daemon only matters while the WebView2 app is open, so the recommended setup is
to leave the unit **disabled** and have the app's launcher start and stop it:

```bash
#!/bin/bash
systemctl --user start wine-cursor-fix.service 2>/dev/null   # before Wine starts
wine 'C:\Program Files\Your App\App.exe' "$@"
rc=$?
wineserver -w        # wait for every process in the prefix (WebView2 runs as child processes)
systemctl --user stop wine-cursor-fix.service 2>/dev/null
exit $rc
```

Why this shape:
- `wineserver -w` waits until every Wine process in that prefix has exited. Waiting
  only for `wine` is not enough when the host app hands off to `msedgewebview2.exe`
  children, and stopping the daemon early would bring the blank pointer back.
- Running it as a user service, rather than in the background of the script, keeps
  systemd's restart-on-failure and puts its log in `journalctl --user -u wine-cursor-fix`.
- If the unit is not installed, both `systemctl` calls fail quietly and the app
  still starts.
- The Stamps.com companion guide's `stamps.sh` launcher does exactly this.

The limit: anything that starts the app without the launcher (an installer-made
desktop shortcut, for example) does not start the daemon. Point those entries at
the launcher.

### Alternative: always on, from login

```bash
systemctl --user enable --now wine-cursor-fix.service
```

This works too, and costs nothing while idle (it sleeps until the cursor changes),
but it runs all session long for an app you may open once a week, and it catches
launches that bypass a launcher. Pick one; don't combine a login-enabled unit with
a launcher that stops it, or the first app exit turns it off for the rest of the
session.

## Usage

Run it in the foreground to try it out:

```bash
wine-cursor-fix.py -v
```

Options (each one can also be set from the environment):

| Option | Env | Default | Meaning |
|---|---|---|---|
| `--targets` | `WINE_CURSOR_FIX_TARGETS` | `stamps.exe,msedgewebview2.exe` | Comma-separated WM_CLASS names or classes to fix |
| `--cursor` | `WINE_CURSOR_FIX_CURSOR` | `left_ptr` | Cursor-theme name to apply |
| `--display` | `DISPLAY` | `$DISPLAY` | X display |
| `--once` | | off | Exit on error instead of reconnecting |
| `-v` | | off | Log each fix to stderr |

For another WebView2 app, find its class with `xprop WM_CLASS` (click the app's
window) and add it to `--targets`. Wine sets the class to the `.exe` name.

## How it works

1. The daemon subscribes to XFixes `CursorNotify` on the root window, so it only
   wakes when the displayed cursor changes. When nothing changes it uses no CPU.
2. On each change it reads the current cursor image (`XFixesGetCursorImage`). If
   every pixel is fully transparent, the cursor is blank.
3. It walks from the root down to the deepest window under the pointer, then
   back up through that window's ancestors, checking each `WM_CLASS`.
4. If one of them matches a target, it calls `XDefineCursor` with the theme's
   `left_ptr` (or the core X arrow if the theme lacks one) on the deepest window.

Wine's own real cursors, such as the text beam and resize arrows, are not
blank, so the daemon never touches them. It also ignores every other app.

## Gotchas

- **X11 only.** XFixes cursor tracking doesn't exist for native Wayland clients.
  Under XWayland it may or may not see the change. This has only been tested on X.
  One report on the bug ([comment 4](https://bugs.winehq.org/show_bug.cgi?id=58922#c4),
  Proton) describes the problem outside a plain X11 setup; this daemon has not been
  tried there.
- **It patches the symptom.** The page still can't set its own cursors, so you get
  the plain arrow everywhere over the page. You won't see a hand on links or a
  text beam in fields.
- **Free X strings with `XFree`.** If you adapt the code, keep the `WM_CLASS` hint
  fields declared as raw pointers. If you declare them as `c_char_p`, ctypes
  returns Python copies, and calling `XFree` on a copy crashes the daemon. An
  earlier version crash-looped hundreds of times for exactly this reason.
- **X errors are ignored on purpose.** A window can close while the tree walk is
  in progress, which raises `BadWindow`. The daemon installs a no-op error
  handler, and it reconnects if the X server goes away.
- The unit sets `DISPLAY=:0`. If it seems to do nothing, make sure that matches
  your session, and check `systemctl --user status wine-cursor-fix` while the app
  is open (with the recommended setup it is meant to be inactive otherwise).

## Related

- **brandow's patch** on [bug 58922](https://bugs.winehq.org/show_bug.cgi?id=58922)
  (comment 3, attachment 81604): changes Wine's X11 driver to fall back to the
  standard arrow when a cross-process cursor cannot be created. Same visible result,
  at the right layer; needs a Wine rebuild. Comment 4 on the bug also describes a
  helper-app trick.
- [TheMisterPanek/proton-cursor-fix](https://github.com/TheMisterPanek/proton-cursor-fix):
  an `LD_PRELOAD` library that intercepts Xlib cursor calls and swaps Wine's fully
  transparent cursor for the desktop cursor. Written for a Proton game; I don't know
  whether it covers bug 58922.
- [F4SH4RP/wine-disappearing-cursor-bug-fix](https://github.com/F4SH4RP/wine-disappearing-cursor-bug-fix):
  an `LD_PRELOAD` workaround for a different disappearing-cursor problem, which
  stops the cursor from being changed.

**Why a daemon and not a preload.** A preload has to be injected into every Wine
process at launch, so it needs a wrapper around each way the app can start
(desktop entry, menu, protocol links). A daemon watching XFixes needs no change to
how the app is launched, touches nothing inside Wine, and is limited to the window
classes you name, so other programs that hide the cursor on purpose (games, video
players) are left alone. The cost is that it reacts after the cursor has changed
rather than intercepting the call.

- *Stamps.com on Linux with Wine*: the companion guide for getting that app to
  render at all (WebView2 Fixed Version runtime, a `win7` AppDefault for
  `msedgewebview2.exe` from WineHQ bug 58921, no DXVK). It links here for the
  pointer. **[link added when published]**

## License

MIT. See [LICENSE](LICENSE). Copyright (c) 2026 Rolice International LLC (dba Rolice Labs).

---

Copyright © 2026 Rolice International LLC (dba Rolice Labs). Licensed under the MIT License; see [LICENSE](LICENSE).
