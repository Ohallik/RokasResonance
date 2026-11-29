"""
ui/theme.py - Global display preferences: theme name, font scale, and accessibility.

Accessibility-first design:
  - "Normal" is sized for comfortable reading on most displays (1.25x base)
  - "Large" is for users who prefer bigger text (1.5x base)
  - "Extra Large" is maximum accessibility for low-vision users (1.85x base)
  - All text colors meet WCAG AA contrast ratio (4.5:1 minimum)
  - Minimum touch/click targets are 44px at all sizes

Apply these at startup (main.py) before any windows are built so that
all widget creation picks up the correct values.
"""

import tkinter as tk
import ttkbootstrap as ttk

# ── Available display themes ──────────────────────────────────────────────────

DISPLAY_THEMES = {
    "Classic":    "litera",     # Clean white, blue accents (default)
    "Warm Earth": "sandstone",  # Tan backgrounds, warm tones
    "Dark Mode":  "darkly",     # Dark charcoal, subtle accents
}

THEME_DESCRIPTIONS = {
    "Classic":    "Light white background with blue accents. Clean and professional.",
    "Warm Earth": "Warm tan tones with earthy accents. Easy on the eyes.",
    "Dark Mode":  "Dark charcoal background. Ideal for low-light environments.",
}

# ── Font scale presets ────────────────────────────────────────────────────────
# These are absolute multipliers applied to all base font sizes in the app.
# The base font sizes in the code (fs(9), fs(10), etc.) represent design-time
# values that get multiplied by the active scale.
#
# WCAG and accessibility guidelines recommend:
#   - Body text minimum 16px for comfortable reading
#   - 12px absolute minimum for any text
#   - High contrast (4.5:1 ratio minimum for normal text)
#
# With Segoe UI at these scales:
#   Normal:      fs(9)=11px, fs(10)=13px, fs(12)=15px — comfortable on 1080p+
#   Large:       fs(9)=14px, fs(10)=15px, fs(12)=18px — easier for accessibility
#   Extra Large: fs(9)=17px, fs(10)=19px, fs(12)=22px — low-vision friendly

NORMAL_FONT_SCALE = 1.25       # was 1.0 — now a comfortable readable default
LARGE_FONT_SCALE = 1.5         # was 1.25 — now a proper large text option
EXTRA_LARGE_FONT_SCALE = 1.85  # was 1.5 — now true maximum accessibility

_DARK_THEMES = {"darkly", "superhero", "cyborg", "vapor", "solar", "slate"}

# ── Runtime state ─────────────────────────────────────────────────────────────

_font_scale: float = NORMAL_FONT_SCALE
_theme_name: str = "litera"


def set_font_scale(scale: float):
    global _font_scale
    _font_scale = scale


def get_font_scale() -> float:
    return _font_scale


def set_theme_name(name: str):
    global _theme_name
    _theme_name = name


def get_theme_name() -> str:
    return _theme_name


def is_dark() -> bool:
    return _theme_name in _DARK_THEMES


# ── Font helpers ──────────────────────────────────────────────────────────────

def fs(base_size: int) -> int:
    """Return base_size scaled by the current font scale setting.

    All UI code should call this rather than using raw pixel sizes.
    Example: font=("Segoe UI", fs(10)) gives 13px at Normal, 15px at Large.
    """
    return max(8, round(base_size * _font_scale))


def pad() -> int:
    """Return a standard padding value scaled for the current size.
    Use this for padx/pady to keep spacing proportional.
    """
    return max(4, round(6 * _font_scale))


def px(width: int) -> int:
    """Scale a pixel measurement the way the fonts are scaled.

    Treeview column widths are raw pixels, so a column sized to fit its text at
    the Normal setting truncates that same text at Large or Extra Large — the
    font grows and the column does not.  Any hard-coded column width should go
    through this.
    """
    return max(1, round(width * (_font_scale / NORMAL_FONT_SCALE)))


def bind_copy_menu(widget) -> None:
    """Attach a right-click 'Copy' context menu to any Label widget."""
    import tkinter as tk

    def _show(event):
        text = widget.cget("text")
        if not text:
            return
        menu = tk.Menu(widget, tearoff=0)
        menu.add_command(
            label="Copy",
            command=lambda: (widget.clipboard_clear(), widget.clipboard_append(text)),
        )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    widget.bind("<Button-3>", _show)


# ── Adaptive color helpers ────────────────────────────────────────────────────
# Colors are chosen to meet WCAG AA contrast ratios:
#   - fg() on white/dark bg: 7:1+ (AAA level)
#   - muted_fg() on white/dark bg: 4.5:1+ (AA level)
#   - subtle_fg() on white/dark bg: 3:1+ (AA for large text only)

def muted_fg() -> str:
    """Muted secondary text — still readable, meets WCAG AA for body text.
    Use for: subtitles, helper text, column headers, descriptions."""
    return "#d0d0d0" if is_dark() else "#505050"


def subtle_fg() -> str:
    """Subtle text — lighter, meets WCAG AA for large text (14px+ bold or 18px+).
    Use for: footers, separators, timestamps, less important labels."""
    return "#aaaaaa" if is_dark() else "#777777"


def fg() -> str:
    """Standard body text color — maximum contrast.
    Use for: all primary content, headings, form labels."""
    return "#e8e8e8" if is_dark() else "#1a1a1a"


def link_fg() -> str:
    """Hyperlink / action label color — meets WCAG AA on both themes."""
    return "#6ab0f5" if is_dark() else "#2563EB"


def file_selected_fg() -> str:
    """Foreground for a selected/filled filename label."""
    return "#e8e8e8" if is_dark() else "#000000"


# ── Startup application ───────────────────────────────────────────────────────

def usable_screen(win):
    """(width, height) of the screen area a window can actually occupy.

    ``winfo_screenheight`` reports the whole panel including the taskbar and
    the window's own title bar, so sizing to it puts the bottom of a dialog —
    which is exactly where Save lives — underneath the taskbar.  On Windows we
    ask for the real work area; everywhere else we subtract a conservative
    allowance."""
    sw = win.winfo_screenwidth()
    sh = win.winfo_screenheight()
    try:
        import ctypes
        import ctypes.wintypes
        rect = ctypes.wintypes.RECT()
        # SPI_GETWORKAREA = 0x0030 — the desktop minus the taskbar.
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0,
                                                      ctypes.byref(rect), 0):
            work_w = rect.right - rect.left
            work_h = rect.bottom - rect.top
            if work_w > 200 and work_h > 200:
                # Leave room for the title bar + a little breathing space.
                return work_w - 16, work_h - 48
    except Exception:
        pass
    return sw - 16, sh - 96


def _reserve_button_bar(win):
    """Give a dialog's button row priority over its body in the packer.

    Tk's packer hands out space in packing order, so a button bar packed LAST
    is the first thing to vanish when a dialog is taller than the screen —
    which is how a teacher on a small district laptop ends up clicking ✕ on a
    form that had a Save button they never saw.  Re-packing the bar at the
    bottom *before* the body makes it non-negotiable: the body shrinks (or
    scrolls) instead, and Save is always on screen.

    Best-effort and silent — any dialog that isn't laid out this way is left
    exactly as it was."""
    try:
        import tkinter as tk
        kids = [k for k in win.winfo_children() if k.winfo_manager() == "pack"]
        if len(kids) < 2:
            return None
        bar = kids[-1]
        if not isinstance(bar, (tk.Frame,)) and "frame" not in bar.winfo_class().lower():
            return None
        # A button bar holds buttons and nothing the user types into, and at
        # least one of them closes the dialog.  Requiring that last part keeps
        # this from grabbing an "Add row" toolbar that merely happens to be the
        # last thing packed and dragging it to the bottom of the window.
        actions = {"save", "ok", "cancel", "close", "apply", "done", "add",
                   "export", "export…", "export...", "finish", "continue"}
        buttons, others, has_action = 0, 0, False
        for w in bar.winfo_children():
            cls = w.winfo_class().lower()
            if "button" in cls and "checkbutton" not in cls and "radiobutton" not in cls:
                buttons += 1
                try:
                    label = str(w.cget("text")).strip().lower()
                except Exception:
                    label = ""
                if label.strip("…. ") in {a.strip("…. ") for a in actions}:
                    has_action = True
            elif cls not in ("tframe", "frame", "tlabel", "label", "tseparator"):
                others += 1
        if buttons < 1 or others or not has_action:
            return None
        bar.pack_configure(side="bottom", fill="x", before=kids[0])
        return bar
    except Exception:
        return None


def scroll_body(parent, **pack_kw):
    """A vertically scrolling frame to put a long form inside.

    Returns the inner frame — pack/grid children into it exactly as if it were
    an ordinary Frame.  Tall dialogs (a field trip, a concert) run past the
    bottom of a small laptop screen; with the body scrolling, every field stays
    reachable instead of being silently cut off.  The mouse wheel works while
    the pointer is over the area.
    """
    import tkinter as tk
    import ttkbootstrap as ttk

    outer = ttk.Frame(parent)
    outer.pack(**({"fill": "both", "expand": True} | pack_kw))
    canvas = tk.Canvas(outer, highlightthickness=0, borderwidth=0)
    sb = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
    inner = ttk.Frame(canvas)
    win_id = canvas.create_window((0, 0), window=inner, anchor="nw")

    def _on_inner(_e=None):
        canvas.configure(scrollregion=canvas.bbox("all"))
        # Only show the scrollbar when the content actually overflows, so
        # short dialogs look exactly as they did before.
        needed = inner.winfo_reqheight() > canvas.winfo_height()
        if needed and not sb.winfo_ismapped():
            sb.pack(side="right", fill="y")
        elif not needed and sb.winfo_ismapped():
            sb.pack_forget()

    inner.bind("<Configure>", _on_inner)
    canvas.bind("<Configure>",
                lambda e: (canvas.itemconfigure(win_id, width=e.width), _on_inner()))
    canvas.configure(yscrollcommand=sb.set)
    canvas.pack(side="left", fill="both", expand=True)
    wheel_scrolls(canvas)
    return inner


def fit_window(win, min_w: int = 200, min_h: int = 200, margin: int = 80):
    """Size a Toplevel to fit its content, then center it in the usable screen
    area.  Uses the larger of the measured required size and min_w/min_h,
    capped so the whole dialog — including its Save/Cancel row — stays on
    screen.  Call this AFTER all widgets have been added.

    Scales minimum sizes by the font scale so dialogs grow with text size.
    """
    # Scale min dimensions proportionally
    scale_factor = _font_scale / NORMAL_FONT_SCALE
    min_w = round(min_w * scale_factor)
    min_h = round(min_h * scale_factor)

    win.withdraw()
    bar = _reserve_button_bar(win)
    win.update_idletasks()
    sw = win.winfo_screenwidth()
    sh = win.winfo_screenheight()
    avail_w, avail_h = usable_screen(win)
    avail_w = min(avail_w, sw)
    avail_h = min(avail_h, sh)
    w = min(max(min_w, win.winfo_reqwidth()), avail_w)
    h = min(max(min_h, win.winfo_reqheight()), avail_h)

    # Never let the user drag the window smaller than "button row + a usable
    # sliver of the form" — resizing is not supposed to be able to hide Save.
    bar_h = 0
    if bar is not None:
        try:
            bar_h = bar.winfo_reqheight()
        except Exception:
            bar_h = 0
    try:
        win.minsize(min(320, w), min(bar_h + round(120 * scale_factor), h))
    except Exception:
        pass

    x = max(0, (sw - w) // 2)
    y = max(0, (avail_h - h) // 2)
    win.geometry(f"{w}x{h}+{x}+{y}")
    win.deiconify()


# ── Toolbars that wrap ────────────────────────────────────────────────────────
# Tk's packer hands out space in packing order and simply cuts off whatever
# does not fit, so on a small district laptop (1366 wide, or 1280 at 125%
# scaling, with the fonts at 1.25x) the last three buttons of a toolbar were
# under the right edge of the window with nothing to say they existed.  A
# WrapBar is a Frame that lays its packed children out in rows instead: pack
# buttons into it exactly as before, and when the window is narrower than the
# buttons need, the overflow moves to a second row.  Widen the window and it
# is one row again.  RIGHT-packed children (the ? button, Close) keep the
# first row's right edge.


class WrapBar(ttk.Frame):
    """A toolbar whose packed children flow onto more rows when they don't fit.

    Drop-in for ``ttk.Frame`` as the parent of a row of buttons: children are
    still created with the bar as their parent and packed with side=LEFT /
    side=RIGHT and any padding; the bar re-lays them into internal row frames
    as its width changes.  Children managed by grid or place are left alone.
    """

    def __init__(self, master=None, **kw):
        super().__init__(master, **kw)
        self._rows = []
        self._known = []          # children in the order they first appeared
        self._opts = {}
        self._sig = None
        self._pending = None
        self.bind("<Configure>", self._schedule, add="+")

    # Anything that changes the bar's size (its window resized, a button added
    # or removed) triggers a reflow, coalesced to one per idle cycle.
    def _schedule(self, _e=None):
        if self._pending is None:
            try:
                self._pending = self.after_idle(self._reflow)
            except tk.TclError:
                pass

    @staticmethod
    def _pad_total(val):
        """Padding on BOTH sides: ``padx=10`` is ten pixels each side, twenty
        in all.  Counting it once let a full row run a few pixels past the
        edge, clipping the last button instead of wrapping it."""
        if isinstance(val, (tuple, list)):
            parts = [int(v) for v in val]
        else:
            try:
                parts = [int(float(v)) for v in str(val).split()]
            except (TypeError, ValueError):
                return 0
        if len(parts) == 1:
            return 2 * parts[0]
        return sum(parts)

    def _children(self):
        """Pack-managed children in the order they first appeared, with their
        pack options remembered from the moment the app packed them.

        winfo_children is STACKING order, and lifting a child above its row
        changes that -- so the order is kept here, not re-read each time."""
        seen = set()
        for w in self.winfo_children():
            if w in self._rows or w in seen:
                continue
            seen.add(w)
            if w not in self._known:
                self._known.append(w)
        self._known = [w for w in self._known if w in seen]
        out = []
        for w in self._known:
            try:
                mgr = w.winfo_manager()
            except tk.TclError:
                continue
            if mgr != "pack":
                self._opts.pop(w, None)          # hidden, or grid/place-managed
                continue
            try:
                info = w.pack_info()
            except tk.TclError:
                continue
            if str(info.get("in")) == str(self) or w not in self._opts:
                self._opts[w] = {k: v for k, v in info.items()
                                 if k not in ("in", "after", "before")}
            out.append(w)
        return out

    def _reflow(self):
        self._pending = None
        try:
            if not self.winfo_exists():
                return
            width = self.winfo_width()
        except tk.TclError:
            return
        if width <= 1:
            return
        kids = self._children()
        if not kids:
            return
        lefts = [w for w in kids if str(self._opts[w].get("side")) != "right"]
        rights = [w for w in kids if str(self._opts[w].get("side")) == "right"]

        def need(w):
            o = self._opts[w]
            try:
                return (w.winfo_reqwidth() + self._pad_total(o.get("padx"))
                        + self._pad_total(o.get("ipadx")))
            except tk.TclError:
                return 0

        rights_w = sum(need(w) for w in rights)

        def layout(first_cap):
            rows, row, used, cap = [], [], 0, first_cap
            for w in lefts:
                n = need(w)
                if row and used + n > cap:
                    rows.append(row)
                    row, used, cap = [], 0, width
                row.append(w)
                used += n
            rows.append(row)
            return rows

        rows = layout(width - rights_w)
        if lefts and rights and need(rows[0][0]) + rights_w > width:
            rows = [[]] + layout(width)          # rights alone on row one
        sig = (width, tuple(tuple(str(w) for w in r) for r in rows),
               tuple(str(w) for w in rights))
        if sig == self._sig:
            return
        self._sig = sig

        self._rows = [f for f in self._rows if f.winfo_exists()]
        style = None
        try:
            style = self.cget("style") or None
        except tk.TclError:
            pass
        while len(self._rows) < len(rows):
            f = ttk.Frame(self, style=style) if style else ttk.Frame(self)
            self._rows.append(f)
        for f in self._rows:
            f.pack_forget()
        for i, members in enumerate(rows):
            f = self._rows[i]
            f.pack(side="top", fill="x")
            # Chained with after= so the row keeps packing order: a bare
            # pack(in_=...) on an already-managed widget lands it at the
            # FRONT of the row, which reversed every toolbar.
            prev = None
            for w in members + (rights if i == 0 else []):
                try:
                    if prev is None:
                        w.pack(in_=f, **self._opts[w])
                    else:
                        w.pack(after=prev, **self._opts[w])
                    w.lift(f)                    # a slave sits above its master
                    prev = w
                except tk.TclError:
                    pass


# ── Navigation button palette ─────────────────────────────────────────────────
# The hub's big navigation buttons are the app's map: a teacher should be able
# to find "Uniforms" by its color before they've read the word.  All-blue-and-
# gray buttons make every destination look the same, so each tool gets its own
# hue, laid out roughly in rainbow order down the page.
#
# Hues only — READABILITY still decides the text color: ``best_fg`` picks black
# or white per swatch, whichever clears WCAG by more, and every pair below is
# verified 4.5:1 or better in both light and dark themes.

_NAV_LIGHT = {
    "red":    "#b3261e",
    "orange": "#b0530b",
    "amber":  "#f0a500",
    "green":  "#16704a",
    "teal":   "#0f6b73",
    "blue":   "#1c5fb0",
    "purple": "#6b3fa0",
    "rose":   "#a3255f",
    "gray":   "#5a6270",
}
# Dark mode wants the same hues carried by LIGHTER fills (a dark button on a
# dark background disappears), with dark text on top.
_NAV_DARK = {
    "red":    "#ef7a72",
    "orange": "#eb9455",
    "amber":  "#f5bf45",
    "green":  "#5cc999",
    "teal":   "#57c1c9",
    "blue":   "#7fb0ec",
    "purple": "#b394e8",
    "rose":   "#f08cb4",
    "gray":   "#a8b0bd",
}


def best_fg(bg: str) -> str:
    """Black or white on ``bg`` — whichever is more readable.  Never guesses:
    the higher measured contrast ratio wins, so a palette tweak can't quietly
    make a button's label unreadable."""
    return ("#ffffff" if contrast_ratio("#ffffff", bg) >= contrast_ratio("#111111", bg)
            else "#111111")


def nav_color(name: str) -> str:
    """The hex fill for a named navigation hue in the active theme."""
    table = _NAV_DARK if is_dark() else _NAV_LIGHT
    return table.get(name, table["blue"])


def _shift(hexcolor: str, factor: float) -> str:
    h = hexcolor.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    r, g, b = (max(0, min(255, int(v * factor))) for v in (r, g, b))
    return f"#{r:02x}{g:02x}{b:02x}"


_last_nav_fonts = (None, None)


def register_custom_nav(token: str, hexcolor: str):
    """A Nav.<token>.TButton in an arbitrary color -- for a school whose
    teacher picked their own, rather than one of the palette hues.  Reuses
    the fonts the palette styles were registered with."""
    import tkinter.ttk as _ttk
    style = _ttk.Style()
    font, small_font = _last_nav_fonts
    bg = hexcolor
    fg = best_fg(bg)
    hover = _shift(bg, 1.14 if is_dark() else 0.86)
    press = _shift(bg, 1.24 if is_dark() else 0.76)
    for prefix, f in (("Nav", font), ("NavSm", small_font)):
        sname = f"{prefix}.{token}.TButton"
        kw = {"background": bg, "foreground": fg, "focuscolor": bg,
              "bordercolor": bg, "lightcolor": bg, "darkcolor": bg,
              "relief": "flat", "anchor": "w"}
        if f:
            kw["font"] = f
        style.configure(sname, **kw)
        style.map(
            sname,
            background=[("pressed", press), ("active", hover)],
            foreground=[("pressed", fg), ("active", fg)],
        )
    return token


def register_nav_styles(font=None, small_font=None):
    """Create ``Nav.<hue>.TButton`` / ``NavSm.<hue>.TButton`` styles for every
    palette hue and return the list of hue names.  Safe to call again after a
    theme change — the styles are simply reconfigured."""
    import tkinter.ttk as _ttk
    global _last_nav_fonts
    _last_nav_fonts = (font, small_font)
    style = _ttk.Style()
    names = []
    for name in (_NAV_DARK if is_dark() else _NAV_LIGHT):
        bg = nav_color(name)
        fg = best_fg(bg)
        hover = _shift(bg, 1.14 if is_dark() else 0.86)
        press = _shift(bg, 1.24 if is_dark() else 0.76)
        for prefix, f in (("Nav", font), ("NavSm", small_font)):
            sname = f"{prefix}.{name}.TButton"
            kw = {"background": bg, "foreground": fg, "focuscolor": bg,
                  "bordercolor": bg, "lightcolor": bg, "darkcolor": bg,
                  "relief": "flat", "anchor": "w"}
            if f:
                kw["font"] = f
            style.configure(sname, **kw)
            style.map(
                sname,
                background=[("pressed", press), ("active", hover),
                            ("disabled", _shift(bg, 1.35 if not is_dark() else 0.7))],
                foreground=[("pressed", fg), ("active", fg),
                            ("disabled", "#f0f0f0" if not is_dark() else "#404040")],
            )
        names.append(name)
    return names


def _rel_luminance(hexcolor: str) -> float:
    """WCAG relative luminance of a #rrggbb color."""
    h = hexcolor.lstrip("#")
    rgb = [int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
    lin = [(v / 12.92) if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
           for v in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast_ratio(c1: str, c2: str) -> float:
    """WCAG contrast ratio between two #rrggbb colors (1.0–21.0)."""
    l1, l2 = _rel_luminance(c1), _rel_luminance(c2)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def _darken_until(hexcolor: str, against: str = "#ffffff",
                  target: float = 4.5) -> str:
    """Scale a color darker until it reaches the target contrast ratio
    against `against` (default: white button text)."""
    h = hexcolor.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    for _ in range(60):
        if contrast_ratio(f"#{r:02x}{g:02x}{b:02x}", against) >= target:
            break
        r, g, b = (max(0, int(v * 0.96)) for v in (r, g, b))
    return f"#{r:02x}{g:02x}{b:02x}"


def apply_contrast_fixes():
    """Make every colored button readable.

    The stock light themes ship accent colors that can't carry white button
    text — litera's amber 'warning' (2.2:1), light-gray 'secondary' (2.3:1),
    and bright-green 'success' (2.4:1); sandstone's lime 'success' is 2.0:1.
    The same pale colors are also unreadable as OUTLINE-button text on a
    white background.  Darkening the theme color fixes both at the source,
    for every widget.

    Patches the ttkbootstrap theme DEFINITIONS in place, so it must run
    before the main window is created; runtime theme switches then inherit
    the fixed palette automatically.  Idempotent.  Dark themes are left
    alone: their bright accents are exactly what makes outline text readable
    on a dark background.
    """
    try:
        from ttkbootstrap.themes.standard import STANDARD_THEMES
    except Exception:
        return
    for theme_id in DISPLAY_THEMES.values():
        spec = STANDARD_THEMES.get(theme_id)
        if not spec or spec.get("type") == "dark":
            continue
        cols = spec.get("colors") or {}
        for name in ("primary", "secondary", "success", "info",
                     "warning", "danger"):
            val = cols.get(name)
            # < 3.0 is unreadable even as large/bold button text; anything
            # above that (litera's primary blue, danger red) is left as
            # designed to avoid changing the app's whole look.
            if val and contrast_ratio("#ffffff", val) < 3.0:
                cols[name] = _darken_until(val)


def apply_global_font_scaling():
    """
    Scale all named tkinter fonts and set the ttkbootstrap style default font.
    Must be called after the Tk root window exists.

    Always runs regardless of scale (since even "Normal" is 1.25x).
    """
    import tkinter.font as tkfont
    for name in tkfont.names():
        try:
            f = tkfont.nametofont(name)
            size = abs(f.cget("size"))
            if size > 0:
                f.configure(size=max(8, round(size * _font_scale)))
        except Exception:
            pass

    # Configure ttkbootstrap default font so ttk widgets (entries, comboboxes,
    # treeview rows) also pick up the larger size.
    try:
        import ttkbootstrap as ttk
        style = ttk.Style()
        base = max(10, round(9 * _font_scale))
        style.configure(".", font=("Segoe UI", base))

        # Also scale treeview row height for readability
        row_height = max(24, round(20 * _font_scale))
        style.configure("Treeview", rowheight=row_height)

        # Scale button padding for larger click targets
        btn_pad = max(4, round(4 * _font_scale))
        style.configure("TButton", padding=(btn_pad * 2, btn_pad))

    except Exception:
        pass


def _natural_key(text):
    """Sort key that puts "Period 2" before "Period 10" and ignores case."""
    import re
    return [(0, int(t)) if t.isdigit() else (1, t.lower())
            for t in re.split(r"(\d+)", str(text or "")) if t != ""]


def make_sortable(tree, columns=None):
    """Click a Treeview column heading to sort by it; click again to reverse.

    Sorts the rows already in the tree, by what the column shows, so any
    list can use it without knowing where its rows came from.  The sorted
    column's heading gets a small arrow.  Call it again after a reload to
    keep the chosen order (``tree._sort_state`` remembers it)."""
    cols = list(columns or tree["columns"])
    titles = {c: tree.heading(c, "text") for c in cols}
    state = getattr(tree, "_sort_state", None) or {"col": None, "rev": False}
    tree._sort_state = state

    def apply():
        col = state["col"]
        if col is None:
            return
        rows = [(tree.set(iid, col), iid) for iid in tree.get_children("")]
        # Blanks last whichever way round.
        rows.sort(key=lambda r: (r[0] == "", _natural_key(r[0])),
                  reverse=state["rev"])
        if state["rev"]:
            rows.sort(key=lambda r: r[0] == "")
        for i, (_v, iid) in enumerate(rows):
            tree.move(iid, "", i)
        for c in cols:
            arrow = ("  ▼" if state["rev"] else "  ▲") if c == col else ""
            tree.heading(c, text=titles[c] + arrow)

    def click(col):
        if state["col"] == col:
            state["rev"] = not state["rev"]
        else:
            state["col"], state["rev"] = col, False
        apply()

    for c in cols:
        tree.heading(c, command=lambda c=c: click(c))
    tree._resort = apply
    return apply


def smooth_wheel(canvas, px_per_notch=None, axis="y"):
    """A <MouseWheel> handler that scrolls ``canvas`` by PIXELS, smoothly.

    The stock handler moved one "unit" per notch -- a tenth of the window --
    so the page lurched, and a touchpad's small deltas rounded to zero until
    they piled up into a jump.  This scrolls in proportion to the actual
    movement, keeps the fractions, and applies a burst of events as ONE move
    per frame (each move redraws every widget on the page, which is where the
    flicker came from).  ``axis="x"`` scrolls sideways (Shift + wheel)."""
    step = px_per_notch or max(40, fs(10) * 5)
    canvas.configure(**{f"{axis}scrollincrement": 1})
    scroll = canvas.yview_scroll if axis == "y" else canvas.xview_scroll
    state = {"px": 0.0, "job": None}

    def flush():
        state["job"] = None
        n = int(state["px"])
        state["px"] -= n
        if n:
            try:
                scroll(n, "units")
            except tk.TclError:
                pass

    def on_wheel(event):
        state["px"] += -event.delta / 120.0 * step
        if state["job"] is None:
            try:
                state["job"] = canvas.after(16, flush)
            except tk.TclError:
                pass
        return "break"
    return on_wheel


# ── one mouse wheel for the whole app ────────────────────────────────────────
# Tk hands the wheel to whatever widget has the keyboard focus, so every
# scrolling pane used to grab the ONE app-wide wheel binding for itself when
# the pointer came in and let go of it when the pointer left.  Thirty panes
# shared that single binding.  A dialog closing, a pane being rebuilt (which
# fires <Destroy>, where several of them unbound it), or the pointer crossing
# from a pane onto the content drawn inside it switched the wheel off for
# whichever pane was still open; a few panes never had the wheel at all.  Now
# there is one binding, installed once, that finds the pane under the pointer
# and scrolls it.  A pane opts in with wheel_scrolls(canvas) and never has to
# unbind anything.

_WHEEL_ROOT = None


def wheel_scrolls(canvas, handler=None, sideways=False):
    """Scroll ``canvas`` with the mouse wheel whenever the pointer is over it
    or over anything drawn inside it.

    ``handler`` replaces the default smooth pixel scrolling; ``sideways``
    adds Shift + wheel for the x axis.  A Text, list or tree inside the pane
    keeps the wheel while it has room to scroll itself; one that fits its
    contents hands the wheel on to the pane, so a form full of one-line boxes
    still scrolls.  Panes nested in panes work the same way, innermost first.
    """
    canvas._wheel = (handler or smooth_wheel(canvas),
                     smooth_wheel(canvas, axis="x") if sideways else None)
    install_wheel(canvas)
    return canvas._wheel[0]


def install_wheel(widget):
    """Bind the app-wide wheel once; any widget reaches the application."""
    global _WHEEL_ROOT
    if _WHEEL_ROOT is not None:
        try:
            if _WHEEL_ROOT.winfo_exists():
                return
        except tk.TclError:
            pass
    _WHEEL_ROOT = widget._root()
    widget.bind_all("<MouseWheel>", lambda e: _wheel_dispatch(e, "y"))
    widget.bind_all("<Shift-MouseWheel>", lambda e: _wheel_dispatch(e, "x"))


def _widget_under(event):
    """The widget under the pointer, or None when that is another program's
    window or one Tk made for itself (a dropdown's list), which tkinter has
    no object for."""
    root = _WHEEL_ROOT
    try:
        name = str(root.tk.call("winfo", "containing", "-displayof", root._w,
                                event.x_root, event.y_root) or "")
        return root.nametowidget(name) if name else None
    except (tk.TclError, KeyError, AttributeError):
        return None


def _can_scroll(w, axis):
    """Whether ``w`` has anything to scroll: a Tk view that fits reads
    exactly (0.0, 1.0)."""
    try:
        a, b = (w.yview() if axis == "y" else w.xview())
        return not (float(a) <= 0.0 and float(b) >= 1.0)
    except (tk.TclError, AttributeError, ValueError, TypeError):
        return False


def _wheel_dispatch(event, axis):
    if axis == "y" and event.state & 0x4:
        return                      # Ctrl + wheel is zoom, someone else's
    seq = "<MouseWheel>" if axis == "y" else "<Shift-MouseWheel>"
    w = _widget_under(event)
    if w is None:
        return
    try:
        grab = w.grab_current()
        if grab is not None and grab.winfo_toplevel() is not w.winfo_toplevel():
            return                  # a dialog is up; what is behind it stays put
    except tk.TclError:
        pass
    while w is not None:
        cls = w.winfo_class()
        if cls in ("Scrollbar", "TScrollbar"):
            return                  # a bar scrolls its own widget
        if cls in ("Text", "Listbox", "Treeview") and _can_scroll(w, axis):
            return                  # it scrolled itself (its binding ran first)
        pair = getattr(w, "_wheel", None)
        if pair is not None:
            h = pair[0 if axis == "y" else 1]
            if h is not None and _can_scroll(w, axis):
                h(event)
                return "break"
        elif w.bind(seq):
            return                  # a pane with a wheel of its own (seating chart)
        w = w.master


def scrollbar_width() -> int:
    """How thick every scrollbar is: wide enough to grab easily."""
    return max(18, fs(14))


def widen_scrollbars():
    """Make every themed scrollbar as wide as the agenda's.

    ttkbootstrap draws the scrollbar thumb as an image whose thickness is a
    module constant (an 8-pixel sliver; the "thin" variant used in dropdown
    lists is 4), and the style ignores any width option.  Setting the
    constants before the window is created widens every scrollbar in the
    app, including the ones inside ScrolledText and other ready-made widgets.
    Must run after the font scale is set and BEFORE the main window exists.
    """
    try:
        from ttkbootstrap.style.builders import scrollbar as _sb
    except Exception:
        return
    _sb._SCROLLBAR_THICKNESS = scrollbar_width()
    _sb._THIN_SCROLLBAR_THICKNESS = scrollbar_width()


def thick_scrollbar(parent, command, orient="vertical"):
    """A scrollbar wide enough to grab easily (the themed one is a fixed
    8-pixel sliver that the theme will not widen).  Scaled for the display
    the same way the themed bars are, so every bar is one width."""
    width = scrollbar_width()
    try:
        from ttkbootstrap.style.scaling import Scaling
        width = Scaling.for_widget(parent).logical(width, minimum=width)
    except Exception:
        pass
    return tk.Scrollbar(parent, orient=orient, command=command, width=width)
