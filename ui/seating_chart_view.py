"""
ui/seating_chart_view.py - Classroom & concert seating chart generator.

Pick a class period (or combine ensembles for a concert), choose how many seats
are in each row and how to sort, and the tool lays students out in color-coded
rows (matching velcro carpet markers) or concert arcs.  Supports "keep apart"
conflicts, IEP/504 row placement, manual click-to-swap, and copy-to-clipboard
as an image.
"""

import functools
import json
import os
import random
import tkinter as tk
import ttkbootstrap as ttk
from ttkbootstrap.constants import *
from ttkbootstrap.dialogs import Messagebox

import seating_chart as sc
import seating_render as sr
from ui.ensembles import ensembles_for, PERIOD_OPTIONS
from ui.names import display_first_of, display_full
from ui.theme import muted_fg, fs
from ui.theme import WrapBar

SORT_LABELS = [
    ("alphabetical", "Alphabetical (by last name)"),
    ("sections", "Like instruments together (whole sections)"),
    ("small_groups", "Like-instrument small groups (2–3)"),
    ("full_shuffle", "Full shuffle (mix instruments)"),
]
SORT_LABEL_TO_KEY = {v: k for k, v in SORT_LABELS}
SORT_KEY_TO_LABEL = {k: v for k, v in SORT_LABELS}


def _default_config(chart_type="concert"):
    return {
        "chart_type": chart_type,
        "groups": [],                   # [{"ensemble":..., "period": "all"|"N"}]
        "ensembles": [],                # legacy (kept for old saved charts)
        "scope": "all",                 # legacy
        "extra_students": [],           # [{"name":..., "instrument":...}] cross-ensemble adds
        # Four rows of ten and no color: a plain room, not a copy of Meagan's.
        # Her own 8/10/12/13 and row colors are a click away in Configuration,
        # and whatever a teacher sets last becomes their default (see
        # _remembered_layout).
        "row_caps": "10,10,10,10",
        "sort_mode": "sections",
        "color_mode": "none",            # "row" | "section" | "none"
        "name_display": "first",        # "first" | "last_initial" | "last_full"
        "show_instrument": True,
        "separate_percussion": True,
        "view": "rows",
        "flip": False,                  # True == front at bottom
        "center_tuba": True,
        "instrument_overrides": {},         # {str(student_id): "Flute"}
        "section_order": [],                # custom instrument ordering (blank = family default)
        "shuffle_members": False,           # randomize who sits by whom within a section
        "shuffle_sections": False,          # randomize which section is placed where
        "together": [],                     # [[nameA, nameB], ...] seat these side by side
        "zones": {},                        # {instrument: [1-based row numbers]} lock section to rows
        "side_zones": {},                   # {instrument: "left"|"right"} stage side (audience view)
        "section_zones": {},                # {instrument: zone} — see sc.zone_cells
        "zone_scheme": 9,                   # migrates charts saved with six
        "close_gaps": True,                 # no empty chairs inside the ensemble
        "bass_corner": True,                # orchestra: string basses in the back corner
        "bass_corner_side": "right",        # which corner (audience view)
        "numbered_parts": False,            # orchestra: offer Violin 1 / Violin 2 (MS/HS)
        "jazz_mode": False,                 # seat by jazz PART, rebuilt every draw
        "piano": False,                     # orchestra: rare, so it is its own toggle
        "seed": 1,
    }


def _program_type(base_dir):
    try:
        from ui.settings_dialog import load_settings
        return (load_settings(base_dir).get("teacher") or {}).get("program_type", "band")
    except Exception:
        return "band"


def _undoable(method):
    """Mark a chart action as one step the Undo button can take back.  Takes the
    picture before it runs; a dialog cancelled along the way changes nothing, and
    a step that changed nothing is dropped rather than wasting a click."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        self._checkpoint()
        try:
            return method(self, *args, **kwargs)
        finally:
            self._sync_undo()
    return wrapper


class SeatingChartView(ttk.Frame):
    def __init__(self, parent, db, main_db, base_dir):
        super().__init__(parent)
        self.db = db
        self.main_db = main_db
        self.base_dir = base_dir
        self.program_type = _program_type(base_dir)
        self._chart_id = None
        self._cfg = _default_config()
        self._apply_remembered_layout()
        self._apply_program_defaults()
        self._rows = []
        self._perc = []
        self._unseated = []
        self._unresolved = []
        self._auto_added = []
        self._bank = []           # on the roster, deliberately not in a chair
        self._bank_pick = None
        self._flags_on = False
        self._flagged = {}
        self._press = None
        self._ghost = None
        self._image = None
        self._photo = None
        self._seat_boxes = {}
        self._swap_first = None
        self._dirty = False
        self._zoom = 1.0
        self._fit = True          # keep the whole chart in view until they zoom
        self._redraw_after = None
        self._undo_stack = []
        self._notes = []
        self._build()
        self._sync_program_ui()
        self._refresh_chart_list()
        self._update_roster_label()
        self._regenerate()
        self._mark_clean()

    # ── unsaved-chart check ──────────────────────────────────────────────────
    # Compared, not flagged: the arrangement (and name) as last saved, loaded
    # or freshly generated, against what's on screen now.  A chart saved ten
    # seconds ago matches and never prompts; one hand-arranged since does,
    # however the change was made.

    def _signature(self):
        try:
            return json.dumps({"layout": self._layout_ids(),
                               "name": self._name_var.get().strip()},
                              sort_keys=True, default=str)
        except Exception:
            return None

    def _mark_clean(self):
        self._clean_sig = self._signature()

    def has_unsaved_changes(self):
        """True when a chart with people in it differs from its last save
        (or, for a chart never saved, from how it was first generated)."""
        base = getattr(self, "_clean_sig", None)
        if base is None or not self._has_arrangement():
            return False
        return self._signature() != base

    def save_before_closing(self):
        """Offer to save an unsaved chart.  False means stay open (Cancel,
        or the save didn't happen)."""
        if not self.has_unsaved_changes():
            return True
        name = self._name_var.get().strip() or "Untitled Chart"
        ans = Messagebox.yesnocancel(
            f"Do you want to save the seating chart “{name}” before leaving?",
            title="Unsaved Seating Chart", parent=self)
        if ans == "Yes":
            self._save_chart()
            return not self.has_unsaved_changes()
        return ans == "No"

    # ─────────────────────────────────────────────────────────────── build ────

    def _build(self):
        self._chart_var = tk.StringVar()
        self._build_ribbon()

        body = ttk.Panedwindow(self, orient=HORIZONTAL)
        body.pack(fill=BOTH, expand=True)
        right = ttk.Frame(body)
        body.add(right, weight=1)
        self._build_canvas(right)

        self._bank_frame = ttk.Frame(body, width=186)
        self._bank_frame.pack_propagate(False)
        body.add(self._bank_frame, weight=0)
        self._build_bank(self._bank_frame)

    # ─────────────────────────────────────────────────────────── ribbon ────
    # Everything used to live in a column down the left side: 310 pixels the
    # chart could not have, a scroll bar of its own on a small laptop, and the
    # student rules a window deep behind "Set Up".  It is a ribbon now: one
    # band across the top, in named groups, every action one click away.  The
    # groups wrap onto a second line when the window is narrow.

    def _group(self, _caption):
        """One group of the ribbon; returns the frame its buttons go in.

        No caption under it: the buttons say what they are, and a line of
        small gray words under every group made the ribbon harder to read,
        not easier.  A divider between groups is all the grouping needs."""
        row = ttk.Frame(self._bar)
        row.pack(side=LEFT, padx=(6, 3), pady=4)
        ttk.Separator(self._bar, orient=VERTICAL).pack(
            side=LEFT, fill=Y, pady=1)
        return row

    _SORT_CHOICES = [("sections", "By section"),
                     ("small_groups", "In groups of 2–3"),
                     ("alphabetical", "Alpha by last name"),
                     ("alphabetical_first", "Alpha by first name")]

    def _build_ribbon(self):
        # Two lines on purpose, not just when the window is narrow.  The top
        # one is what the chart IS: its name, who is on it, how the room is
        # set up, how they are grouped.  The second is what you do to it.
        self._ribbon = self._bar = WrapBar(self)
        self._ribbon.pack(fill=X)
        self._ribbon2 = WrapBar(self)
        self._ribbon2.pack(fill=X)
        ttk.Separator(self, orient=HORIZONTAL).pack(fill=X)

        def btn(parent, text, command, style=(PRIMARY, OUTLINE), **kw):
            # Tighter than the theme's buttons: on a 1366-wide laptop that is
            # the difference between two lines of ribbon and three.
            b = ttk.Button(parent, text=text, bootstyle=style, command=command,
                           padding=(7, 4), **kw)
            b.pack(side=LEFT, padx=1)
            return b

        # ── Chart ──
        g = self._group("Chart")
        self._name_var = tk.StringVar(value="Untitled Chart")
        ttk.Entry(g, textvariable=self._name_var, width=17).pack(
            side=LEFT, padx=2)
        # Save is the one solid green button on the ribbon, and says what it
        # saves: there is a "save" for the picture further along, and the two
        # read as the same button.
        btn(g, "New", self._new_chart)
        btn(g, "💾 Save Chart", self._save_chart, SUCCESS)
        btn(g, "Load", self._load_dialog)
        self._undo_btn = btn(g, "↩ Undo", self._undo, (WARNING, OUTLINE),
                             state=DISABLED)

        # ── Class and room ──
        g = self._group("Class")
        btn(g, "👥 Choose Class(es)…", self._edit_group, PRIMARY)
        btn(g, "⚙ Configuration…", self._open_configuration, PRIMARY)

        # ── Arrange ──
        g = self._group("Arrange")
        self._sort_var = tk.StringVar(value=self._cfg["sort_mode"])
        self._shuffle_btn = btn(g, "🔀 Shuffle…", self._shuffle_prompt,
                                (SUCCESS, OUTLINE))
        self._sort_box = ttk.Combobox(
            g, state="readonly", width=15,
            values=[label for _k, label in self._SORT_CHOICES])
        self._sort_box.pack(side=LEFT, padx=2)
        self._sort_box.bind("<<ComboboxSelected>>", self._on_sort_pick)
        self._sort_var.trace_add("write", lambda *_a: self._show_sort())
        self._show_sort()
        # These two come and go with the chart (see _sync_split_button and
        # _sync_program_ui): a button that can do nothing is clutter.  Jazz
        # is a concert-band idea, and splitting needs more than one class.
        self._split_btn = ttk.Button(
            g, text="✂ Split by Class…", bootstyle=(SUCCESS, OUTLINE),
            command=self._split_by_class, padding=(7, 4))
        self._jazz_btn = ttk.Button(g, text="🎷 Jazz Setup…",
                                    bootstyle=(INFO, OUTLINE),
                                    command=self._jazz_setup, padding=(7, 4))
        self._jazz_btn.pack(side=LEFT, padx=1)

        # ════ second line ════
        self._bar = self._ribbon2

        # ── Room ──
        g = self._group("Room")
        # On the ribbon on purpose: combining two bands for one concert is
        # the moment you need it.
        btn(g, "✨ Optimize", self._optimize, (SUCCESS, OUTLINE))
        btn(g, "⇄ Rows / Arcs", self._toggle_view)
        btn(g, "⇅ Flip Front", self._toggle_flip)
        from colorsys import hsv_to_rgb
        from math import atan2, pi
        from PIL import Image, ImageDraw, ImageTk
        icon_size = 24
        scale = 4
        wheel = Image.new("RGBA", (icon_size * scale, icon_size * scale),
                          (0, 0, 0, 0))
        pixels = wheel.load()
        center = (wheel.width - 1) / 2
        radius = center - scale
        for py in range(wheel.height):
            for px in range(wheel.width):
                dx, dy = px - center, py - center
                distance = (dx * dx + dy * dy) ** 0.5
                if distance <= radius:
                    hue = (0.5 - atan2(dy, dx) / (2 * pi)) % 1.0
                    saturation = min(1.0, distance / (radius * 0.55))
                    red, green, blue = hsv_to_rgb(hue, saturation, 1.0)
                    pixels[px, py] = (int(red * 255), int(green * 255),
                                      int(blue * 255), 255)
        draw = ImageDraw.Draw(wheel)
        draw.ellipse((scale, scale, wheel.width - scale - 1,
                      wheel.height - scale - 1),
                     outline="#555555", width=scale)
        wheel = wheel.resize((icon_size, icon_size), Image.LANCZOS)
        self._colors_icon = ImageTk.PhotoImage(wheel, master=self)
        self._colors_btn = ttk.Button(
            g, image=self._colors_icon, bootstyle=(INFO, OUTLINE),
            command=self._show_colors, padding=(5, 4))
        self._colors_btn.pack(side=LEFT, padx=1)
        from ttkbootstrap.widgets import ToolTip
        ToolTip(self._colors_btn, text="Colors: choose row, section, or none")

        # ── Students ──  (these three were inside a "Set Up" window)
        g = self._group("Students")
        btn(g, "🚫 Keep Apart…", self._edit_conflicts, (WARNING, OUTLINE))
        btn(g, "♿ Accommodations…", self._edit_pins, (WARNING, OUTLINE))
        btn(g, "🎺 Instruments…", self._edit_instruments)
        btn(g, "🚩 Check for Problems", self._check_problems, (DANGER, OUTLINE))

        # ── Assistant ──
        g = self._group("Assistant")
        btn(g, "🤖 AI Assist…", self._ai_assistant, INFO)

        # ── Picture ──
        g = self._group("Picture")
        btn(g, "📋 Copy Image", self._copy_image, (INFO, OUTLINE))
        btn(g, "🖼 Save Image…", self._save_image, (INFO, OUTLINE))

    def _show_sort(self):
        labels = dict(self._SORT_CHOICES)
        try:
            self._sort_box.set(labels.get(self._sort_var.get(), "Shuffled"))
        except (tk.TclError, AttributeError):
            pass

    def _on_sort_pick(self, _event=None):
        by_label = {label: key for key, label in self._SORT_CHOICES}
        key = by_label.get(self._sort_box.get())
        self._sort_box.selection_clear()
        if key:
            self._sort_var.set(key)
            self._apply_and_regen()

    def _build_bank(self, parent):
        """The students who are on the roster and not in a chair.

        Two jobs: a place to pull names FROM when a chart is being built by
        hand, and a place where it is obvious who still needs a seat."""
        self._bank_head = ttk.Label(parent, text="Not seated",
                                    font=("Segoe UI", fs(10), "bold"),
                                    bootstyle=PRIMARY)
        self._bank_head.pack(anchor=W, padx=8, pady=(8, 2))
        ttk.Label(parent, text="Drag a name onto a chair, or a student "
                               "from the chart to here.",
                  font=("Segoe UI", fs(8)), foreground=muted_fg(),
                  wraplength=165, justify=LEFT).pack(anchor=W, padx=8)
        bot = ttk.Frame(parent)
        bot.pack(side=BOTTOM, fill=X, padx=8, pady=8)
        self._seat_rest_btn = ttk.Button(
            bot, text="Seat the rest", bootstyle=(SUCCESS, OUTLINE),
            command=self._seat_the_rest)
        self._seat_rest_btn.pack(fill=X)
        ttk.Button(bot, text="Empty all chairs", bootstyle=(PRIMARY, OUTLINE),
                   command=self._empty_all_chairs).pack(fill=X, pady=(4, 0))
        wrap = ttk.Frame(parent)
        wrap.pack(fill=BOTH, expand=True, padx=(8, 0), pady=(6, 0))
        from ui.theme import thick_scrollbar
        self._bank_tree = ttk.Treeview(wrap, columns=("name", "inst"), show="",
                                       selectmode="browse")
        self._bank_tree.column("name", width=84, stretch=True)
        self._bank_tree.column("inst", width=74, stretch=False)
        sb = thick_scrollbar(wrap, self._bank_tree.yview)
        self._bank_tree.configure(yscrollcommand=sb.set)
        sb.pack(side=RIGHT, fill=Y)
        self._bank_tree.pack(side=LEFT, fill=BOTH, expand=True)
        self._bank_tree.bind("<<TreeviewSelect>>", self._on_bank_select)
        self._bank_tree.bind("<ButtonPress-1>", self._on_bank_press, add="+")
        self._bank_tree.bind("<B1-Motion>", self._on_drag_motion, add="+")
        self._bank_tree.bind("<ButtonRelease-1>", self._on_bank_release, add="+")

    def _refresh_bank(self):
        tree = self._bank_tree
        keep = self._bank_pick
        tree.delete(*tree.get_children())
        self._bank.sort(key=lambda s: (sc.concert_rank(s.get("instrument")),
                                       (s.get("instrument") or ""),
                                       (s.get("name") or "").lower()))
        for s in self._bank:
            tree.insert("", END, iid=str(s.get("id")),
                        values=(s.get("name") or "?", sr.INSTRUMENT_ABBREV.get(
                            s.get("instrument") or "", s.get("instrument") or "")))
        n = len(self._bank)
        self._bank_head.config(text="Not seated (%d)" % n if n else "Not seated")
        self._seat_rest_btn.config(state=NORMAL if n else DISABLED)
        if keep is not None and tree.exists(str(keep)):
            tree.selection_set(str(keep))
        else:
            self._bank_pick = None

    def _bank_student(self, sid):
        return next((s for s in self._bank if str(s.get("id")) == str(sid)), None)

    def _build_canvas(self, parent):
        # Under the chart: how many are seated, then anything that needs
        # attention in red.
        foot = ttk.Frame(parent)
        foot.pack(side=BOTTOM, fill=X, padx=10, pady=(2, 4))
        self._warn_lbl = ttk.Label(foot, text="", foreground="#d32f2f",
                                   font=("Segoe UI", fs(10), "bold"),
                                   wraplength=1000, justify=LEFT)
        self._warn_lbl.pack(side=BOTTOM, fill=X)
        line = ttk.Frame(foot)
        line.pack(side=TOP, fill=X)
        self._roster_lbl = ttk.Label(line, text="", font=("Segoe UI", fs(9), "bold"))
        self._roster_lbl.pack(side=LEFT, padx=(0, 10))
        self._status = ttk.Label(line, text="", font=("Segoe UI", fs(9)),
                                 justify=LEFT)
        self._status.pack(side=LEFT)
        self._hide_flags_btn = ttk.Button(
            line, text="Hide Flags", bootstyle=(DANGER, OUTLINE),
            padding=(6, 2), command=self._hide_flags)
        # Zoom lives down here, out of the way: the wheel does most of it.
        ttk.Button(line, text="Fit to Screen", bootstyle=(PRIMARY, OUTLINE),
                   padding=(6, 2), command=self._zoom_fit).pack(
            side=RIGHT, padx=(6, 0))
        ttk.Button(line, text="+", width=2, bootstyle=(PRIMARY, OUTLINE),
                   padding=(4, 2),
                   command=lambda: self._zoom_by(self._ZOOM_STEP)).pack(side=RIGHT)
        self._zoom_lbl = ttk.Label(line, text="100%", width=5, anchor="center",
                                   font=("Segoe UI", fs(9)))
        self._zoom_lbl.pack(side=RIGHT)
        ttk.Button(line, text="−", width=2, bootstyle=(PRIMARY, OUTLINE),
                   padding=(4, 2),
                   command=lambda: self._zoom_by(1 / self._ZOOM_STEP)).pack(
            side=RIGHT)
        ttk.Label(line, text="Zoom (or Ctrl + wheel):", font=("Segoe UI", fs(8)),
                  foreground=muted_fg()).pack(side=RIGHT, padx=(0, 4))
        foot.bind("<Configure>", lambda e: self._warn_lbl.config(
            wraplength=max(200, e.width - 10)))

        wrap = ttk.Frame(parent)
        wrap.pack(fill=BOTH, expand=True)
        self._canvas = tk.Canvas(wrap, background="#ffffff", highlightthickness=0)
        vsb = ttk.Scrollbar(wrap, orient=VERTICAL, command=self._canvas.yview)
        hsb = ttk.Scrollbar(wrap, orient=HORIZONTAL, command=self._canvas.xview)
        self._canvas.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        vsb.pack(side=RIGHT, fill=Y)
        hsb.pack(side=BOTTOM, fill=X)
        self._canvas.pack(fill=BOTH, expand=True)
        self._canvas.bind("<ButtonPress-1>", self._on_canvas_press)
        self._canvas.bind("<B1-Motion>", self._on_drag_motion)
        self._canvas.bind("<ButtonRelease-1>", self._on_canvas_release)
        self._canvas.bind("<Button-3>", self._on_canvas_menu)
        self._canvas.bind("<Configure>", self._on_canvas_resize)
        self._canvas.bind("<MouseWheel>", lambda e: self._canvas.yview_scroll(
            int(-e.delta / 120), "units"))
        self._canvas.bind("<Shift-MouseWheel>", lambda e: self._canvas.xview_scroll(
            int(-e.delta / 120), "units"))
        self._canvas.bind("<Control-MouseWheel>", lambda e: self._zoom_by(
            self._ZOOM_STEP if e.delta > 0 else 1 / self._ZOOM_STEP))

    # ─────────────────────────────────────────────────── config plumbing ────

    def _collect_cfg(self):
        # A blank radio value means a full scramble is active — keep it.
        if self._sort_var.get():
            self._cfg["sort_mode"] = self._sort_var.get()
        # Everything else (row_caps, view, flip, colors, display, section
        # placement) is edited in the Set Up dialog and lives in self._cfg.

    @_undoable
    def _apply_and_regen(self):
        self._collect_cfg()
        self._regenerate()

    def _ensure_sections_mode(self):
        """Shuffling and section-order only mean something when grouped by
        section, so switch the sort there (updating the radios too)."""
        if self._cfg.get("sort_mode") != "sections":
            self._cfg["sort_mode"] = "sections"
            self._sort_var.set("sections")

    @_undoable
    def _shuffle_members(self):
        """Shuffle who sits where WITHIN each section — in place.  Sections
        (and every empty/reserved seat) stay exactly where they are; only the
        people inside each section trade seats.  Students with accommodations
        (front/back/edge or a reserved buffer beside them) stay put."""
        rng = random.Random()

        def movable(x):
            return bool(x and not x.get("reserved") and not x.get("pref")
                        and not int(x.get("buffer") or 0))

        for _ in range(8):    # retry if a keep-apart pair lands adjacent
            by_inst = {}
            for ri, row in enumerate(self._rows):
                for ci, x in enumerate(row):
                    if movable(x):
                        by_inst.setdefault(x.get("instrument") or "", []).append((ri, ci))
            for seats in by_inst.values():
                occ = [self._rows[r][c] for r, c in seats]
                rng.shuffle(occ)
                for (r, c), o in zip(seats, occ):
                    self._rows[r][c] = o
            pidx = [i for i, p in enumerate(self._perc or []) if movable(p)]
            pocc = [self._perc[i] for i in pidx]
            rng.shuffle(pocc)
            for i, o in zip(pidx, pocc):
                self._perc[i] = o
            if not self._adjacent_conflicts():
                break
        self._dirty = True
        self._render()

    def _adjacent_conflicts(self):
        """True if any keep-apart pair sits with fewer than 2 students between
        them in the same row (same rule the layout engine enforces)."""
        conf = self._conflict_set()
        if not conf:
            return False
        for row in self._rows:
            named = [(ci, x) for ci, x in enumerate(row)
                     if x and not x.get("reserved")]
            for i in range(len(named)):
                for j in range(i + 1, len(named)):
                    if named[j][0] - named[i][0] >= 3:
                        break
                    pair = frozenset({(named[i][1].get("name") or "").lower(),
                                      (named[j][1].get("name") or "").lower()})
                    if pair in conf:
                        return True
        return False

    @_undoable
    def _shuffle_sections(self):
        """Move whole sections to different parts of the room, at random.

        This used to shuffle the section ORDER, which is not the same thing:
        once sections had zones, reordering the list changed only who was
        seated first and everybody stayed exactly where they were, so the
        button appeared to do nothing.  It now deals the sections out into
        random zones, which is what "move sections somewhere else" means.

        Nothing to do with concert order -- the point is a room the students
        have not seen before.
        """
        caps = sc.parse_row_caps(self._cfg["row_caps"])
        roster = self._resolve_roster()
        sections = self._section_list()
        if not sections:
            Messagebox.show_info("Choose a group first.", title="No Sections",
                                 parent=self)
            return
        counts = {}
        parts = self._jazz_parts_map(roster) if self._cfg.get("jazz_mode") else None
        for st in roster:
            inst = (sc.jazz_section_of(parts.get(st["id"])) if parts
                    else (st.get("instrument") or "").strip())
            if inst:
                counts[inst] = counts.get(inst, 0) + 1
        self._cfg["section_zones"] = sc.random_zone_assignment(
            sections, counts, caps, random.Random())
        self._cfg["shuffle_sections"] = False
        self._ensure_sections_mode()
        self._cfg["seed"] = random.randint(1, 10_000_000)
        self._apply_and_regen()

    @_undoable
    def _optimize(self):
        """Fit the room to the ensemble, in one click.

        Adds chairs and rows when people do not fit -- combining an
        intermediate and an advanced band for one concert doubles the room
        overnight -- and takes away chairs nobody is sitting in, so the
        formation is not full of holes.  The shape of the room is kept, so a
        concert arc stays an arc.
        """
        roster = self._resolve_roster()
        if not roster:
            Messagebox.show_info("Choose a group first.", title="No Students",
                                 parent=self)
            return
        if self._cfg.get("jazz_mode"):
            # A jazz chart already works its own room out from the parts, and
            # the concert sizing pulled the band apart into rows of its own.
            self._regenerate()
            self._status.config(
                text="%d seated by jazz part.  The rows fit the band already; "
                     "change parts in Jazz Band Setup." % len(roster))
            return
        seated = roster
        if self._cfg.get("separate_percussion", True):
            # Percussion has its own row (and wraps on its own), so it must not
            # count toward the width of the rows in front of it.
            seated = [s for s in roster
                      if sc.family(s.get("instrument")) != "Percussion"]
        # Reserved seats beside a student are seats too.
        need = len(seated) + sum(int(s.get("buffer") or 0) for s in seated)

        before = sc.parse_row_caps(self._cfg.get("row_caps") or "8")
        after = sc.optimize_row_caps(need, before)
        self._cfg["row_caps"] = ",".join(str(c) for c in after)
        self._cfg["close_gaps"] = True
        self._regenerate()

        # An exact fit is not always seatable: in 2s and 3s a group will
        # not split across a row, so a room with precisely enough chairs
        # can still leave somebody standing.  Rather than reason about it,
        # add the seats that turned out to be missing and look again.
        for _ in range(4):
            if not self._unseated:
                break
            after = sc.optimize_row_caps(
                sum(after) + len(self._unseated) + 1, after)
            self._cfg["row_caps"] = ",".join(str(c) for c in after)
            self._regenerate()
        self._remember_layout()

        was, now = sum(before), sum(after)
        bits = [f"{len(seated)} to seat."]
        if len(after) != len(before):
            bits.append(f"{len(before)} rows → {len(after)}.")
        bits.append(f"{was} chairs → {now}.")
        if self._unseated:
            bits.append(f"⚠ {len(self._unseated)} still do not fit — "
                        f"the room is capped at {sc.MAX_ROWS} rows.")
        self._status.config(text="  ".join(bits))

    def _jazz_parts_map(self, roster):
        """{student id: part}, from the student records, guessed where blank."""
        parts = {s["id"]: (s.get("jazz_part") or "") for s in roster}
        # A chart of one jazz band uses that band's own parts (set in the
        # Jazz tab's Winds list); the shared part covers anyone it hasn't set.
        bands = {(g.get("ensemble") or "").strip() for g in self._groups()}
        if len(bands) == 1:
            try:
                own = self.main_db.get_jazz_band_parts(next(iter(bands)))
            except Exception:
                own = {}
            for sid, part in own.items():
                if sid in parts and part:
                    parts[sid] = part
        missing = [s for s in roster if not parts.get(s["id"])]
        if missing:
            # The guess must not hand out a chair somebody already has.
            guessed = sc.jazz_auto_parts(missing, taken=parts.values())
            for sid, guess in guessed.items():
                parts[sid] = guess
        return parts

    def _render_jazz(self):
        """Lay the band out by part and draw it."""
        roster = self._resolve_roster()
        self._roster = {s["id"]: s for s in roster}
        if not roster:
            self._rows, self._perc, self._unseated, self._unresolved = [], [], [], []
            self._bank = []
            self._render()
            return
        rows, caps, rhythm = sc.jazz_seating(
            roster, self._jazz_parts_map(roster),
            self._cfg.get("jazz_side", "left"),
            int(self._cfg.get("jazz_high_rows", 1)),
            zones=self._cfg.get("section_zones") or None)
        self._cfg["row_caps"] = ",".join(str(c) for c in caps)
        self._caps = caps
        self._rows = rows
        self._jazz_rhythm = rhythm
        self._perc = []
        self._unseated = []
        self._unresolved = []
        self._bank = []
        self._render()

    @_undoable
    def _shuffle_small_groups(self):
        """Break the room into 2s (and a 3 where a section is odd), mixed up.

        Part independence with training wheels: everybody has a buddy on the
        same part nearby, but the section as a block is gone.
        """
        self._cfg["sort_mode"] = "small_groups"
        self._sort_var.set("small_groups")
        self._cfg["seed"] = random.randint(1, 10_000_000)
        self._cfg["shuffle_members"] = False
        self._cfg["shuffle_sections"] = False
        self._regenerate()

    @_undoable
    def _shuffle_all(self):
        """True scramble: everyone gets a new seat and new neighbors, every
        click (fresh random seed each time; ignores section grouping)."""
        self._cfg["seed"] = random.randint(1, 10_000_000)
        self._cfg["shuffle_members"] = False
        self._cfg["shuffle_sections"] = False
        self._cfg["sort_mode"] = "full_shuffle"
        self._sort_var.set("")   # no radio lit while fully scrambled
        self._regenerate()

    def _shuffle_prompt(self):
        _ShufflePrompt(self.winfo_toplevel(), self._shuffle_all,
                       self._shuffle_members, self._shuffle_sections,
                       self._shuffle_small_groups,
                       self._clear_concert_setup,
                       has_setup=bool(self._cfg.get("section_order")
                                      or self._cfg.get("section_zones")
                                      or self._cfg.get("zones")
                                      or self._cfg.get("side_zones")))

    @_undoable
    def _clear_concert_setup(self):
        self._cfg["section_order"] = []
        self._cfg["section_zones"] = {}
        self._cfg["zones"] = {}
        self._cfg["side_zones"] = {}

    def _reset_shuffle(self):
        self._cfg["shuffle_members"] = False
        self._cfg["shuffle_sections"] = False
        self._apply_and_regen()

    # ─────────────────────────────────────────────────────── data + render ────

    def _year(self):
        base = os.path.basename(self.db.db_path)
        if base.startswith("lesson_plans_") and base.endswith(".db"):
            return base[len("lesson_plans_"):-len(".db")]
        return None

    def _student_year(self):
        """Rosters follow the hub's selected school year (matching how the
        concert program picks students); fall back to the newest year."""
        years = self.main_db.get_school_years()
        hub_year = self._year()
        if hub_year and hub_year in years:
            return hub_year
        return years[0] if years else None

    @staticmethod
    def _row_value(row, key):
        """One column off a student row, or "" if this database predates it."""
        try:
            return (row[key] or "").strip()
        except (KeyError, IndexError, TypeError):
            return ""

    def _effective_instrument(self, student_id, primary, secondary,
                              jazz_instrument=""):
        """Which instrument to seat a student by.

        A per-student override for THIS chart wins.  Then, on a jazz chart,
        what they play in jazz band -- the Student Manager has had a "Jazz Band
        Instrument" box for exactly this since long before the jazz chart did,
        and a horn player who covers guitar was still being seated as a horn.
        Otherwise their primary instrument.
        """
        override = (self._cfg.get("instrument_overrides") or {}).get(str(student_id))
        if override:
            return override
        if jazz_instrument and self._is_jazz_chart():
            return jazz_instrument
        return (primary or "").strip()

    def _is_jazz_chart(self):
        """Is this chart for a jazz band?

        True once Jazz Band Setup has been applied, and also when the class
        being seated is a jazz class -- so the jazz instrument is used from the
        first draw rather than only after a trip through the setup window.
        """
        if self._cfg.get("jazz_mode"):
            return True
        try:
            import class_registry as cr
            labels = [g.get("ensemble") for g in self._groups() if g.get("ensemble")]
            if not labels:
                return False
            classes = cr.load_classes(self.base_dir, self.program_type)
            for label in labels:
                for k in classes:
                    if cr.same_class(k.get("label"), label):
                        if k.get("template") == "jazz":
                            return True
                if "jazz" in (label or "").lower():
                    return True
        except Exception:
            pass
        return False

    def _groups(self):
        """Normalized selection list [{'ensemble':.., 'period': 'all'|'N'}].
        Migrates the legacy ensembles+scope config on the fly."""
        groups = self._cfg.get("groups")
        if groups:
            return groups
        ens = self._cfg.get("ensembles") or []
        if ens:
            scope = self._cfg.get("scope", "all")
            return [{"ensemble": e, "period": scope} for e in ens]
        return []

    def _resolve_roster(self):
        year = self._student_year()
        groups = self._groups()
        seen = {}
        classes = {}
        # No group chosen -> start blank (you'd never seat every student at once).
        for g in groups:
            e = g.get("ensemble")
            p = g.get("period", "all")
            period = None if p in ("all", "", None) else str(p)
            found = self.main_db.get_students_for_email(
                school_year=year, ensemble=e, period=period)
            # Which class each student comes to, so a chart of the whole
            # band can still be told apart by period.
            real = [period] if period else self._real_periods(e, found)
            for r in found:
                seen[r["id"]] = r
                mine = {x.strip() for x in
                        (self._row_value(r, "class_periods")).split(",")}
                # An ensemble that meets as one class is one class, whatever
                # period it is.  In one that meets in several, a student whose
                # record names none of them has no class to be split into.
                tags = ([(e, q) for q in real if q in mine]
                        if len(real) > 1 else [(e, period or "all")])
                for tag in tags:
                    if tag not in classes.setdefault(r["id"], []):
                        classes[r["id"]].append(tag)
        studs = []
        for r in seen.values():
            base = display_first_of(r)
            studs.append({
                "id": r["id"], "base": base, "name": base,
                "classes": classes.get(r["id"], []),
                "first": r["first_name"] or "", "last": r["last_name"] or "",
                "primary": (r["primary_instrument"] or "").strip(),
                "secondary": (r["secondary_instrument"] or "").strip(),
                "jazz_instrument": self._row_value(r, "jazz_instrument"),
                "jazz_part": self._row_value(r, "jazz_part"),
                "instrument": self._effective_instrument(
                    r["id"], r["primary_instrument"], r["secondary_instrument"],
                    self._row_value(r, "jazz_instrument")),
            })
        # Extra students typed in from another ensemble (rare concert combos).
        for i, ex in enumerate(self._cfg.get("extra_students") or []):
            nm = (ex.get("name") or "").strip()
            if not nm:
                continue
            xid = f"x{i}"
            inst = (self._cfg.get("instrument_overrides") or {}).get(xid) or (ex.get("instrument") or "").strip()
            studs.append({"id": xid, "base": nm, "name": nm, "first": nm, "last": nm,
                          "primary": inst, "secondary": "", "instrument": inst})

        self._apply_name_display(studs, self._cfg.get("name_display", "first"))

        # Apply accommodations (pins) by final (disambiguated) display name.
        pins = {p["student_name"]: p for p in self.db.get_seating_pins(self._year())}
        for s in studs:
            pin = pins.get(s["name"])
            s["pref"] = (pin["pref"] if pin else None)
            s["note"] = (pin["note"] if pin else "")
            s["buffer"] = (self._pin_buffer(pin) if pin else 0)
        return studs

    @staticmethod
    def _real_periods(ensemble, studs):
        """An ensemble's genuine class periods, from its own students.

        A period is kept only if it holds at least half as many of the
        ensemble's students as its biggest section, which drops the stray
        periods that come from a student's OTHER classes.  Jazz ensembles
        meet before school as a club, so they have none."""
        from collections import Counter
        if "jazz" in (ensemble or "").lower():
            return []
        cnt = Counter()
        for r in studs:
            for p in (r["class_periods"] or "").split(","):
                p = p.strip()
                if p:
                    cnt[p] += 1
        if not cnt:
            return []
        mx = max(cnt.values())
        return sorted([p for p, c in cnt.items() if c >= mx * 0.5],
                      key=lambda x: (len(x), x))

    @staticmethod
    def _class_label(tag):
        """("Entry Band", "1") -> "Entry P1"."""
        import class_registry as cr
        ensemble, period = tag
        lab = cr.short_class_label(ensemble)
        return lab if period in ("all", "", None) else f"{lab} P{period}"

    @staticmethod
    def _pin_buffer(pin):
        try:
            return int(pin["buffer"] or 0)
        except (KeyError, TypeError, IndexError):
            return 0

    @staticmethod
    def _apply_name_display(studs, mode):
        """Set each student's display ``name``.

        mode 'last_initial'  -> "First L." for everyone
        mode 'last_full'     -> "First Last" for everyone
        mode 'first' (default) -> just the first name, adding a last initial (or
        full last name) ONLY where several students share a first name.
        """
        if mode == "last_full":
            for s in studs:
                s["name"] = f"{s['base']} {s['last']}".strip()
            return
        if mode == "last_initial":
            for s in studs:
                li = (s["last"][:1] or "").upper()
                s["name"] = f"{s['base']} {li}." if li else s["base"]
            return
        # 'first' — disambiguate only on collision, per student: two Andrews
        # become "Andrew K." and "Andrew S.", and only students whose last
        # INITIALS also collide (Andrew Kim / Andrew Kam) escalate to the full
        # last name.  A third Andrew with a unique initial keeps "Andrew S." —
        # the escalation never spreads past the students who actually need it.
        from collections import defaultdict
        groups = defaultdict(list)
        for s in studs:
            groups[s["base"]].append(s)
        for base, members in groups.items():
            if len(members) < 2:
                members[0]["name"] = base
                continue
            inits = [(m["last"][:1] or "").upper() for m in members]
            for m, ini in zip(members, inits):
                if ini and inits.count(ini) == 1:
                    m["name"] = f"{base} {ini}."
                else:
                    m["name"] = f"{base} {m['last']}".strip()

    # What a new chart inherits from the last one they set up.  Room shape and
    # appearance only -- never a placement, which belongs to the group being
    # seated, and never the group itself.
    _REMEMBERED_KEYS = ("row_caps", "view", "flip", "color_mode",
                        "show_instrument", "name_display",
                        "separate_percussion", "center_tuba",
                        "bass_corner", "bass_corner_side",
                        "numbered_parts", "piano", "close_gaps")

    def _remember_layout(self):
        """Keep the room they just described, so the next new chart opens as
        their room rather than as the built-in default."""
        try:
            from ui.settings_dialog import load_settings, save_settings
            cfg = load_settings(self.base_dir) or {}
            cfg.setdefault("seating", {})["layout"] = {
                k: self._cfg.get(k) for k in self._REMEMBERED_KEYS
                if k in self._cfg}
            save_settings(self.base_dir, cfg)
        except Exception:
            pass

    def _apply_remembered_layout(self):
        """The saved room shape, over the built-in default, on a NEW chart."""
        try:
            from ui.settings_dialog import load_settings
            saved = ((load_settings(self.base_dir).get("seating") or {})
                     .get("layout") or {})
        except Exception:
            saved = {}
        for k in self._REMEMBERED_KEYS:
            if k in saved and saved[k] is not None:
                self._cfg[k] = saved[k]

    def _sync_program_ui(self):
        """Show only what this chart's program can use.

        Called whenever the chosen class changes, because the answer changes
        with it: the same window is a band chart one minute and a 5th grade
        strings chart the next.
        """
        program, _level = self._chart_program()
        try:
            if program == "band":
                self._jazz_btn.pack(side=LEFT, padx=1)
            else:
                self._jazz_btn.pack_forget()
            self._ribbon._schedule()
        except Exception:
            pass

    def _chart_program(self):
        """``(program, level)`` for the class this chart is seating.

        Not the profile's program type: a teacher can run a 5th grade strings
        class at one building and a concert band at another, and the chart in
        front of them belongs to exactly one of those.  Everything that used to
        read ``self.program_type`` -- the instrument list, which placement
        options appear, whether Jazz Setup is offered -- reads this instead.

        A chart seating two classes at once (a combined concert) only gets one
        answer, so when the groups disagree the profile's own program is used
        rather than picking one class's program for all of them.
        """
        from ui.ensembles import class_program
        groups = [g.get("ensemble") for g in self._groups() if g.get("ensemble")]
        answers = []
        for label in groups:
            try:
                answers.append(class_program(self.main_db, label, self.base_dir,
                                             self.program_type))
            except Exception:
                pass
        if answers and all(a == answers[0] for a in answers):
            return answers[0]
        if self.program_type in ("band", "orchestra", "choir"):
            return (self.program_type, "secondary")
        if self.program_type == "elementary":
            # Every school they have is elementary; the program still has to
            # come from a school, so use one only when they all agree.
            try:
                progs = {(dict(s).get("program") or "").lower()
                         for s in self.main_db.get_sites()
                         if (dict(s).get("program") or "").strip()}
            except Exception:
                progs = set()
            if len(progs) == 1:
                return (progs.pop(), "elementary")
            return ("band", "elementary")
        return ("band", "secondary")

    def _zones_0based(self, caps):
        """Convert cfg zones {instrument: [1-based rows]} to {instrument:
        [0-based indices]} within the current row count."""
        n = len(caps)
        out = {}
        for inst, rows in (self._cfg.get("zones") or {}).items():
            idxs = sorted({int(r) - 1 for r in rows if 1 <= int(r) <= n})
            if idxs:
                out[inst] = idxs
        return out or None

    # How a roster might spell the basses.  Only consulted for an ORCHESTRA
    # chart, so plain "Bass" is safe here — in a choir it is a voice part.
    _BASS_NAMES = ("String Bass", "Double Bass", "Upright Bass", "Bass")

    # The standard string layout, in zone numbers, off a normal orchestra
    # chart: firsts front on stage right, seconds just behind them, the violas
    # as the middle wedge (where she says they go, and where the chart puts
    # them), cellos stage left.  The basses are not here -- they have their own
    # check box, because they are the one section a director nearly always wants
    # pinned whatever else they have done.
    _ORCHESTRA_DEFAULT_ZONES = {
        "Violin": 1, "Violin 1": 1,
        "Violin 2": 4,
        "Viola": 2, "Viola 1": 2, "Viola 2": 2,
        "Cello": 3, "Cello 1": 3, "Cello 2": 3,
    }

    # A SYMPHONY orchestra -- strings with winds, brass and percussion behind
    # them -- off the standard chart.  The strings keep the front: firsts stage
    # right, seconds beside them, violas the middle wedge, cellos stage left,
    # basses behind the cellos.  Woodwinds sit in the middle across the centre,
    # horns / trumpets / low brass line the back, and the percussion has its own
    # row further back still.  Harp and piano stand at the stage-right edge.
    _SYMPHONY_DEFAULT_ZONES = {
        # front: the string body
        "Violin": 1, "Violin 1": 1, "Violin 2": 1,
        "Viola": 2, "Viola 1": 2, "Viola 2": 2,
        "Cello": 3, "Cello 1": 3, "Cello 2": 3,
        # middle: keyboards and harp at the edge, winds across the centre,
        # basses standing behind the cellos
        "Harp": 4, "Piano": 4,
        "Flute": 5, "Piccolo": 5, "Oboe": 5, "English Horn": 5,
        "Clarinet": 5, "Bass Clarinet": 5, "Bassoon": 5, "Contrabassoon": 5,
        "Alto Sax": 5, "Tenor Sax": 5, "Bari Sax": 5,
        "String Bass": 6, "Double Bass": 6, "Upright Bass": 6,
        # back: brass
        "French Horn": 7,
        "Trumpet": 8,
        "Trombone": 9, "Tuba": 9,
        "Baritone BC": 9, "Baritone TC": 9,
        "Euphonium BC": 9, "Euphonium TC": 9, "Baritone/Euphonium": 9,
    }

    _BOWED = ("Violin", "Viola", "Cello")

    def _is_symphony(self, roster=None):
        """Bowed strings AND winds on the same chart, whichever program owns it.

        A string orchestra fills the stage with strings; a symphony pushes them
        forward and stacks the winds, brass and percussion behind.  The roster
        says which one this is, so there is nothing to ask -- and it works both
        ways around: an orchestra that gains winds AND a band that gains a
        string section both read as a symphony.  A lone string bass does not
        count as a string section; jazz bands carry one, and so do some
        concert bands.
        """
        if self._cfg.get("jazz_mode") or self._is_jazz_chart():
            return False
        try:
            roster = self._resolve_roster() if roster is None else roster
        except Exception:
            return False
        bowed = wind = False
        for x in roster:
            inst = (x.get("instrument") or "")
            if any(inst.startswith(b) for b in self._BOWED):
                bowed = True
            elif sc.family(inst) in ("Woodwind", "Brass", "Percussion"):
                wind = True
        return bowed and wind

    def _orchestra_defaults(self, roster=None):
        return (self._SYMPHONY_DEFAULT_ZONES if self._is_symphony(roster)
                else self._ORCHESTRA_DEFAULT_ZONES)

    def _effective_placement(self, caps):
        """(zones, side_zones) to seat by, in the layout engine's terms.

        Three sources, narrowest last:

          * the program's default layout, while the teacher has placed nothing
          * the six zones they assigned in Configuration
          * the string-bass corner checkbox, which holds whatever else they do

        Zones are stored as the NUMBER (1-6), not as rows and a side, so they
        keep meaning the same thing when the room grows a row or gets turned
        around.  They are turned into rows and sides here, against the row
        count actually in force.
        """
        n = len(caps)
        zones = self._zones_0based(caps) or {}
        sides = dict(self._cfg.get("side_zones") or {})
        assigned = dict(self._cfg.get("section_zones") or {})
        program, _level = self._chart_program()
        customized = bool(zones or sides or assigned
                          or self._cfg.get("section_order"))

        if not customized and (program == "orchestra" or self._is_symphony()):
            # An orchestra gets its string layout; ANY chart that has become a
            # symphony -- an orchestra that gained winds, or a band that gained
            # a string section for one concert -- gets the symphony layout.
            for inst, z in self._orchestra_defaults().items():
                assigned.setdefault(inst, z)

        cols = {}
        for inst, z in assigned.items():
            cells = sc.zone_cells(z, n)
            if cells:
                zones[inst] = sc.cells_rows(cells)
                sides[inst] = sc.cells_side(cells)
                # A zone is a set of boxes on the room, not whole rows: which
                # seats it covers depends on the row (see sc.zone_cells).
                cols[inst] = (lambda cc: (
                    lambda cap, r: sc.cells_columns(cc, cap, r)))(cells)

        anchors = {}
        if program == "orchestra" and self._cfg.get("bass_corner", True):
            corner = self._cfg.get("bass_corner_side", "right")
            for b in self._BASS_NAMES:
                if n > 1:
                    zones.setdefault(b, [n - 1])
                sides.setdefault(b, corner)
                # The one placement that hugs the wall even in a half-empty
                # room, because the teacher asked for a CORNER.
                anchors[b] = corner
        return (zones or None), (sides or None), (cols or None), (anchors or None)

    def _conflict_set(self):
        out = set()
        for c in self.db.get_seating_conflicts(self._year()):
            out.add(frozenset({(c["name_a"] or "").lower(), (c["name_b"] or "").lower()}))
        return out

    def _pad(self, rows, caps):
        out = []
        for r, row in enumerate(rows):
            cap = sc.row_capacity(caps, r)
            rr = list(row) + [None] * (cap - len(row))
            out.append(rr[:cap] if cap < len(rr) else rr)
        return out

    def _regenerate(self, from_layout=None):
        caps = sc.parse_row_caps(self._cfg["row_caps"])
        self._caps = caps
        roster = self._resolve_roster()
        self._roster = {s["id"]: s for s in roster}
        zones, side_zones, zone_cols, anchors = self._effective_placement(caps)
        self._unseated = []
        self._auto_added = []
        self._notes = []

        self._jazz_rhythm = []
        if self._cfg.get("jazz_mode") and from_layout is None:
            # Rebuilt from the parts every time, not stamped once and hoped
            # for.  Applying it as a fixed layout meant anything that redrew
            # the chart -- Optimize, a sort radio, reopening it -- threw the
            # band back into concert rows.
            self._render_jazz()
            return

        if from_layout is not None:
            rows_data = from_layout.get("rows", []) if isinstance(from_layout, dict) else from_layout
            perc_data = from_layout.get("perc", []) if isinstance(from_layout, dict) else []

            # A student holds one seat.  A chart saved while a shrunk room was
            # seating people twice still has both copies stored, so the second
            # one becomes an empty chair when it is opened.
            seen = set()

            def seat(sid):
                if sid is None:
                    return None
                if sid == "R":     # reserved (empty-beside) seat
                    return {"reserved": True, "name": "", "instrument": "", "pref": None}
                if sid in seen:
                    return None
                seen.add(sid)
                return self._roster.get(sid)

            rows = [[seat(sid) for sid in row] for row in rows_data]
            # The room may have changed shape since this arrangement was made
            # — a longer row, an extra row.  Reflow instead of truncating:
            # every seat that still exists keeps its occupant, new seats
            # appear empty, and nobody is silently dropped.
            while len(rows) < len(caps):
                rows.append([])
            rows = rows[:len(caps)]
            fitted = []
            for r, row in enumerate(rows):
                cap = sc.row_capacity(caps, r)
                fitted.append(list(row[:cap]) + [None] * max(0, cap - len(row)))
            self._rows = fitted
            self._perc = [q for q in (seat(sid) for sid in perc_data) if q]
            # Students the teacher took off the chart on purpose stay off it:
            # they are waiting in the Not Seated list, not new to the class.
            bank_data = (from_layout.get("bank", [])
                         if isinstance(from_layout, dict) else [])
            self._bank = [q for q in (seat(sid) for sid in bank_data
                                      if sid not in (None, "R")) if q]
            self._unresolved = []
            # Anyone without a seat now — a student who joined the class after
            # the chart was made, or someone bumped by a smaller room — goes
            # into an empty seat for the teacher to swap into place.  Everyone
            # already placed stays exactly where they are.
            placed = ({x.get("id") for row in self._rows for x in row if x}
                      | {q.get("id") for q in self._perc if q}
                      | {q.get("id") for q in self._bank})
            newcomers = [s for s in roster if s.get("id") not in placed]
            self._extended_rows = []
            if self._cfg.get("jazz_mode"):
                # The rhythm section is never in the rows, so a saved jazz
                # chart rebuilds it from the parts: whoever covers Piano,
                # Bass or Drums stands beside the band, newcomers included.
                parts = self._jazz_parts_map(roster)
                rhythm = sc.jazz_seating(
                    roster, parts, self._cfg.get("jazz_side", "left"),
                    int(self._cfg.get("jazz_high_rows", 1)))[2]
                self._jazz_rhythm = [q for q in rhythm
                                     if q.get("id") not in placed]
                skip = {q.get("id") for q in self._jazz_rhythm}
                newcomers = [s for s in newcomers if s.get("id") not in skip]

                def section_of(st):
                    return sc.jazz_section_of(parts.get(st.get("id")))
            else:
                def section_of(st):
                    return (st.get("instrument") or "").strip()
            # Anyone this arrangement doesn't know -- a student who joined
            # the class after the chart was saved, or someone bumped by a
            # smaller room -- is seated beside their own section if it has
            # room, else in the first empty seat, else on one more chair at
            # the end of their section's row.  They must APPEAR on the
            # chart: swapping one person into place is easy, rebuilding the
            # room for them is what this replaces.
            for s in newcomers:
                r, c = self._seat_for_newcomer(s, section_of)
                self._rows[r][c] = s
                self._auto_added.append(s.get("name") or "?")
            self._unseated = []
        else:
            built, unresolved, perc, unseated = sc.build_chart(
                roster, self._cfg["sort_mode"], caps, concert=True,
                conflicts=self._conflict_set(),
                center_tuba=self._cfg["center_tuba"], seed=self._cfg["seed"],
                separate_percussion=self._cfg.get("separate_percussion", True),
                section_order=self._cfg.get("section_order") or None,
                shuffle_members=self._cfg.get("shuffle_members", False),
                shuffle_sections=self._cfg.get("shuffle_sections", False),
                together=self._cfg.get("together") or None,
                zones=zones, side_zones=side_zones, zone_cols=zone_cols,
                close_gaps=self._cfg.get("close_gaps", True), anchors=anchors)
            self._rows = self._pad(built, caps)
            self._perc = list(perc)
            self._unresolved = unresolved
            self._unseated = unseated
            # Nobody is ever just missing: whoever did not fit waits in the
            # Not Seated list.
            self._bank = list(unseated)
        self._swap_first = None
        self._render()

    def _seat_for_newcomer(self, s, section_of):
        """An empty seat for a student the saved arrangement does not know.

        Beside their own section when it has a free chair (the nearest one),
        otherwise the first empty seat front to back, otherwise one more
        chair on the end of their section's row -- or the back row when they
        have no section on the chart yet.  Growing a row changes row_caps,
        so the chair is still there when the chart is saved again."""
        want = section_of(s)
        rows = self._rows
        by_row = {}
        for r, row in enumerate(rows):
            for c, x in enumerate(row):
                if x and not x.get("reserved") and want and section_of(x) == want:
                    by_row.setdefault(r, []).append(c)
        target = max(by_row, key=lambda r: len(by_row[r])) if by_row else None
        if target is not None:
            free = [c for c, x in enumerate(rows[target]) if x is None]
            if free:
                anchor = by_row[target]
                return target, min(free, key=lambda c: (
                    min(abs(c - a) for a in anchor), c))
        for r, row in enumerate(rows):
            for c, x in enumerate(row):
                if x is None:
                    return r, c
        caps = list(self._caps or [])
        if not rows:
            rows.append([])
            caps.append(0)
        r = target if target is not None else len(rows) - 1
        rows[r].append(None)
        while len(caps) < len(rows):
            caps.append(0)
        caps[r] = len(rows[r])
        self._caps = caps
        self._cfg["row_caps"] = ",".join(str(c) for c in caps)
        if (r + 1) not in self._extended_rows:
            self._extended_rows.append(r + 1)
        return r, len(rows[r]) - 1

    def _draw_chart(self, zoom=1.0, fit=None):
        """The chart as a picture, at any scale.  Copy and Save always take it
        at normal size, whatever the screen happens to be zoomed to."""
        perc = [p for p in (self._perc or []) if p] or None
        color_mode = self._cfg.get("color_mode", "row")
        show_inst = self._cfg.get("show_instrument", True)
        flip = self._cfg.get("flip", False)
        front = "FRONT OF THE ROOM"
        rhythm = list(getattr(self, "_jazz_rhythm", None) or [])
        side = self._cfg.get("jazz_side", "left")
        if self._cfg.get("view") == "arcs":
            return sr.render_arcs(
                self._rows, self._caps, flip=flip, percussion=perc,
                show_instrument=show_inst, color_mode=color_mode,
                front_label=front, jazz_rhythm=rhythm, rhythm_side=side,
                zoom=zoom, fit=fit)
        return sr.render_rows(
            self._rows, self._caps, flip=flip, percussion=perc,
            front_label=front, show_instrument=show_inst,
            color_mode=color_mode, jazz_rhythm=rhythm,
            rhythm_side=side, zoom=zoom, fit=fit)

    def _render(self):
        cw, ch = self._canvas.winfo_width(), self._canvas.winfo_height()
        # Not on screen yet (a tab not opened): the resize when it appears
        # draws the real fit.
        fit = ((cw - 8 - 2 * self._EDGE_ROOM, ch - 8)
               if self._fit and cw > 1 else None)
        # What the middle of the window is looking at, as a share of the chart,
        # so zooming stays on the seats they were working on.
        old = self._image
        mid = None
        if old is not None and cw > 1:
            mid = (self._canvas.canvasx(cw / 2) / old.width,
                   self._canvas.canvasy(ch / 2) / old.height)
        try:
            img, boxes = self._draw_chart(self._zoom, fit)
        except Exception as e:
            self._status.config(text=f"Render error: {e}")
            return
        self._image = img
        self._seat_boxes = boxes
        self._zoom = img.info["zoom"]
        self._zoom_lbl.config(text=f"{round(self._zoom * 100)}%")
        from PIL import ImageTk
        self._photo = ImageTk.PhotoImage(img)
        self._canvas.delete("all")
        self._canvas.create_image(0, 0, anchor="nw", image=self._photo)
        # A chart narrower than the window sits in the middle of it.  Canvas
        # coordinates still start at the picture's corner, so clicks are
        # unaffected.
        ox = max(0, (cw - img.width) // 2)
        self._draw_overlays()
        # The row controls hang off the ends, outside the picture.
        bx0, by0, bx1, by1 = self._canvas.bbox("all") or (0, 0, 0, 0)
        x_lo, x_hi = min(-ox, bx0 - 4), max(img.width + ox, bx1 + 4)
        y_lo, y_hi = min(0, by0 - 4), max(img.height, by1 + 4)
        self._canvas.config(scrollregion=(x_lo, y_lo, x_hi, y_hi))
        if mid is not None:
            self._canvas.xview_moveto(
                (mid[0] * img.width - cw / 2 - x_lo) / (x_hi - x_lo))
            self._canvas.yview_moveto(
                (mid[1] * img.height - ch / 2 - y_lo) / (y_hi - y_lo))
        if self._swap_first is not None:
            self._highlight(self._swap_first)
        self._refresh_bank()
        self._sync_split_button()
        self._update_status()
        self._sync_undo()

    # ───────────────────────────────────────── drawn over the picture ───
    # Screen only: none of this is in the image that Copy and Save produce.

    _EDGE_ROOM = 38          # space kept beside the chart for the row controls

    def _seat_center(self, key):
        x0, y0, x1, y1 = self._seat_boxes[key]
        return (x0 + x1) / 2.0, (y0 + y1) / 2.0

    def _draw_overlays(self):
        c = self._canvas
        z = max(0.6, min(1.4, self._zoom))
        rad = 9 * z
        for r, row in enumerate(self._rows):
            n = len(row)
            if not n or (r, 0) not in self._seat_boxes:
                continue
            for end in ("first", "last"):
                col = 0 if end == "first" else n - 1
                x0, y0, x1, y1 = self._seat_boxes[(r, col)]
                cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
                if n > 1:
                    px, py = self._seat_center((r, 1 if end == "first" else n - 2))
                    dx, dy = cx - px, cy - py
                else:
                    dx = (-1 if end == "first" else 1) * (
                        -1 if self._cfg.get("flip") else 1)
                    dy = 0
                d = (dx * dx + dy * dy) ** 0.5 or 1.0
                ux, uy = dx / d, dy / d
                reach = (abs(ux) * (x1 - x0) / 2 + abs(uy) * (y1 - y0) / 2
                         + rad + 5)
                bx, by = cx + ux * reach, cy + uy * reach
                seat_col = 0 if end == "first" else n - 1
                for sign, offset, fill, ink in (
                    ("+", -(rad + 2), "#e8f5e9", "#2e7d32"),
                    ("−", rad + 2, "#ffebee", "#c62828"),
                ):
                    cx, cy = bx, by + offset
                    tag = "%s_%d_%s" % (
                        "plus" if sign == "+" else "minus", r, end)
                    c.create_oval(cx - rad, cy - rad, cx + rad, cy + rad,
                                  fill=fill, outline=ink, width=1,
                                  tags=("ovl_btn", tag))
                    c.create_text(cx, cy - 1, text=sign, fill=ink,
                                  font=("Segoe UI", max(7, int(11 * z)), "bold"),
                                  tags=("ovl_btn", tag))
                    if sign == "+":
                        c.tag_bind(
                            tag, "<Button-1>",
                            lambda e, r=r, end=end: self._add_chair(r, end))
                    else:
                        c.tag_bind(
                            tag, "<Button-1>",
                            lambda e, key=(r, seat_col): self._remove_chair(key))
                    c.tag_bind(tag, "<Enter>", lambda e: c.config(cursor="hand2"))
                    c.tag_bind(tag, "<Leave>", lambda e: c.config(cursor=""))
        self._flagged = {}
        if self._flags_on:
            for p in self._problems():
                for key in p["seats"]:
                    self._flagged.setdefault(key, []).append(p["text"])
            for key, reasons in self._flagged.items():
                box = self._seat_boxes.get(key)
                if not box:
                    continue
                x0, y0, x1, y1 = box
                tag = "flag_%s_%s" % key
                c.create_rectangle(x0, y0, x1, y1, outline="#d32f2f", width=3,
                                   tags=("flag", tag))
                fx, fy, f = x1 - 7 * z, y0 - 7 * z, 7 * z
                c.create_line(fx, fy, fx, fy + 2.4 * f, fill="#7f0000",
                              width=2, tags=("flag", tag))
                c.create_polygon(fx, fy, fx + 1.6 * f, fy + 0.6 * f,
                                 fx, fy + 1.2 * f, fill="#d32f2f",
                                 outline="#7f0000", tags=("flag", tag))
                c.tag_bind(tag, "<Enter>",
                           lambda e, t="   ".join(reasons):
                           self._warn_lbl.config(text="🚩 " + t))
                c.tag_bind(tag, "<Leave>", lambda e: self._update_status())
        try:
            if self._flags_on != bool(self._hide_flags_btn.winfo_manager()):
                if self._flags_on:
                    self._hide_flags_btn.pack(side=LEFT, padx=(10, 0))
                else:
                    self._hide_flags_btn.pack_forget()
        except tk.TclError:
            pass

    # ──────────────────────────────────────────────────────────────── undo ───
    # Each step is the whole chart as it stood before an action, kept as text:
    # the settings, who sits where, and the keep-apart pairs and accommodations,
    # which live in the database rather than on the chart.  Which chart is open
    # is held apart from that, because only New and Load change it -- undoing a
    # swap must not also undo having saved the chart since.

    _UNDO_LIMIT = 50

    def _rule_state(self):
        year = self._year()
        return {
            "conflicts": sorted([c["name_a"], c["name_b"]]
                                for c in self.db.get_seating_conflicts(year)),
            "pins": [[p["student_name"], p["pref"], p["note"], self._pin_buffer(p)]
                     for p in self.db.get_seating_pins(year)],
        }

    def _undo_state(self):
        return json.dumps({"cfg": self._cfg, "layout": self._layout_ids(),
                           "rules": self._rule_state()},
                          sort_keys=True, default=str)

    def _checkpoint(self, switching=False):
        state = self._undo_state()
        chart = None
        if switching:
            chart = (self._chart_id, self._name_var.get(), self._chart_var.get(),
                     getattr(self, "_clean_sig", None))
        if self._undo_stack and self._undo_stack[-1][0] == state:
            if chart:
                self._undo_stack[-1] = (state, chart)
            return
        self._undo_stack.append((state, chart))
        del self._undo_stack[:-self._UNDO_LIMIT]

    def _sync_undo(self):
        """Forget steps that turned out to change nothing, and light the button
        only when there is something to take back."""
        if self._undo_stack:
            state = self._undo_state()
            while self._undo_stack and self._undo_stack[-1][0] == state:
                self._undo_stack.pop()
        self._undo_btn.config(state=NORMAL if self._undo_stack else DISABLED)

    def _undo(self):
        self._sync_undo()
        if not self._undo_stack:
            return
        state, chart = self._undo_stack.pop()
        saved = json.loads(state)
        self._restore_rules(saved["rules"])
        self._cfg = saved["cfg"]
        self._sort_var.set(self._cfg.get("sort_mode", ""))
        if chart:
            self._chart_id = chart[0]
            self._name_var.set(chart[1])
            self._chart_var.set(chart[2])
        self._sync_program_ui()
        self._update_roster_label()
        self._regenerate(from_layout=saved["layout"])
        if chart:
            self._clean_sig = chart[3]
        self._dirty = True
        self._status.config(text="Undid the last change.  "
                                 + self._status.cget("text"))

    def _restore_rules(self, rules):
        now = self._rule_state()
        year = self._year()
        if rules["conflicts"] != now["conflicts"]:
            for c in self.db.get_seating_conflicts(year):
                self.db.delete_seating_conflict(c["id"])
            for a, b in rules["conflicts"]:
                self.db.add_seating_conflict(year, a, b)
        if rules["pins"] != now["pins"]:
            for name, *_ in now["pins"]:
                self.db.clear_seating_pin(year, name)
            for name, pref, note, buffer in rules["pins"]:
                self.db.set_seating_pin(year, name, pref, note, buffer=buffer)

    # ──────────────────────────────────────────────────────────────── zoom ───

    _ZOOM_STEP = 1.25

    def _zoom_by(self, factor):
        self._fit = False
        self._zoom = max(sr.MIN_ZOOM, min(sr.MAX_ZOOM, self._zoom * factor))
        self._zoom_lbl.config(text=f"{round(self._zoom * 100)}%")
        self._redraw_soon(80)

    def _zoom_fit(self):
        self._fit = True
        self._render()

    def _on_canvas_resize(self, _event):
        self._redraw_soon(150)

    def _redraw_soon(self, ms):
        # A wheel spin or a dragged window edge fires many events in a row, and
        # a big chart takes a moment to draw; draw once it settles.
        if self._redraw_after is not None:
            self.after_cancel(self._redraw_after)
        self._redraw_after = self.after(ms, self._redraw_now)

    def _redraw_now(self):
        self._redraw_after = None
        if self._image is not None:
            self._render()

    def _update_status(self):
        n = (sum(1 for row in self._rows for x in row if x and not x.get("reserved"))
             + len([p for p in (self._perc or []) if p and not p.get("reserved")])
             + len([p for p in (getattr(self, "_jazz_rhythm", None) or []) if p]))
        if n == 0 and not self._groups() and not (self._cfg.get("extra_students")):
            self._status.config(text="Click “Choose Class(es)…” to begin.")
        else:
            waiting = len(self._bank)
            self._status.config(
                text=f"{n} seated." + (f"  {waiting} not seated."
                                       if waiting else ""))
        # Problems go in the red banner under the chart.
        warns = []
        in_bank = {q.get("id") for q in self._bank}
        unseated = [s for s in self._unseated if s.get("id") in in_bank]
        if unseated:
            who = ", ".join(s["name"] for s in unseated[:8])
            more = "…" if len(unseated) > 8 else ""
            warns.append(f"⚠ {len(unseated)} students don't fit the "
                         f"current rows and are waiting under Not Seated — "
                         f"click Optimize Seats, or change row capacity with "
                         f"the +/− controls ({who}{more}).")
        if self._flags_on:
            n_flag = len(self._flagged)
            warns.append(f"🚩 {n_flag} flagged — point at a flag to see why."
                         if n_flag else "🚩 No problems found.")
        if self._unresolved:
            pairs = "; ".join(f"{a} & {b}" for a, b in self._unresolved[:4])
            warns.append(f"⚠ Couldn't keep these apart: {pairs}.")
        if getattr(self, "_auto_added", None):
            who = ", ".join(self._auto_added[:6])
            more = "…" if len(self._auto_added) > 6 else ""
            grew = getattr(self, "_extended_rows", None) or []
            where = ("placed in empty seats" if not grew else
                     "seated on an added chair in row "
                     + ", ".join(str(r) for r in grew))
            warns.append(f"➕ New to this chart: {who}{more} — {where}; "
                         "click two seats to swap them into place.")
        warns.extend(self._notes)
        self._warn_lbl.config(text="   ".join(warns))

    # ─────────────────────────────────────────────────────── canvas clicks ────

    def _seat_get(self, key):
        r, c = key
        if r == "P":
            return self._perc[c] if c < len(self._perc) else None
        if r == "J":
            rh = getattr(self, "_jazz_rhythm", None) or []
            return rh[c] if c < len(rh) else None
        return self._rows[r][c] if c < len(self._rows[r]) else None

    def _seat_set(self, key, val):
        r, c = key
        if r == "P":
            while len(self._perc) <= c:
                self._perc.append(None)
            self._perc[c] = val
        elif r == "J":
            rh = getattr(self, "_jazz_rhythm", None) or []
            if c < len(rh):
                rh[c] = val
        else:
            self._rows[r][c] = val

    def _seat_at(self, x, y):
        for key, (x0, y0, x1, y1) in self._seat_boxes.items():
            if x0 <= x <= x1 and y0 <= y <= y1:
                return key
        return None

    # A press that moves is a drag; one that does not is a click.  Both the
    # chart and the Not Seated list start drags, and either can be the target.

    _DRAG_SLOP = 6

    def _on_canvas_press(self, event):
        self._press = None
        if "ovl_btn" in self._canvas.gettags("current"):
            return                       # a + sign: its own binding handles it
        seat = self._seat_at(self._canvas.canvasx(event.x),
                             self._canvas.canvasy(event.y))
        if seat is not None:
            self._press = {"from": seat, "x": event.x_root, "y": event.y_root,
                           "drag": False}

    def _on_bank_press(self, event):
        self._press = None
        iid = self._bank_tree.identify_row(event.y)
        if iid:
            self._press = {"from": ("B", iid), "x": event.x_root,
                           "y": event.y_root, "drag": False}

    def _drag_label(self, source):
        if source[0] == "B":
            s = self._bank_student(source[1])
        else:
            s = self._seat_get(source)
        if not s or s.get("reserved"):
            return None
        return s.get("name") or "?"

    def _on_drag_motion(self, event):
        pr = self._press
        if not pr:
            return
        if not pr["drag"]:
            if (abs(event.x_root - pr["x"]) < self._DRAG_SLOP
                    and abs(event.y_root - pr["y"]) < self._DRAG_SLOP):
                return
            label = self._drag_label(pr["from"])
            if label is None:
                self._press = None
                return
            pr["drag"] = True
            self._swap_first = None
            self._canvas.delete("hl")
            g = tk.Toplevel(self)
            g.overrideredirect(True)
            try:
                g.attributes("-topmost", True)
                g.attributes("-alpha", 0.9)
            except tk.TclError:
                pass
            tk.Label(g, text=label, bg="#1a73e8", fg="#ffffff", padx=8, pady=3,
                     font=("Segoe UI", fs(10), "bold")).pack()
            self._ghost = g
        if self._ghost is not None:
            # Beside the pointer, not under it, so the chair being pointed
            # at is still the thing under the mouse.
            self._ghost.geometry("+%d+%d" % (event.x_root + 14, event.y_root + 12))
        target = self._drop_target(event.x_root, event.y_root)
        self._canvas.delete("hl")
        if isinstance(target, tuple) and target[0] != "B":
            self._highlight(target)

    def _end_drag(self):
        if self._ghost is not None:
            try:
                self._ghost.destroy()
            except tk.TclError:
                pass
            self._ghost = None
        self._canvas.delete("hl")

    def _drop_target(self, x_root, y_root):
        """A seat key, ("B", None) for the Not Seated list, or None."""
        w = self.winfo_containing(x_root, y_root)
        if w is None:
            return None
        if w is self._canvas:
            x = self._canvas.canvasx(x_root - self._canvas.winfo_rootx())
            y = self._canvas.canvasy(y_root - self._canvas.winfo_rooty())
            return self._seat_at(x, y)
        if str(w).startswith(str(self._bank_frame)):
            return ("B", None)
        return None

    def _on_canvas_release(self, event):
        pr, self._press = self._press, None
        if not pr:
            return
        if pr["drag"]:
            self._end_drag()
            self._drop(pr["from"], self._drop_target(event.x_root, event.y_root))
            return
        self._on_canvas_click(pr["from"])

    def _on_bank_release(self, event):
        pr, self._press = self._press, None
        if pr and pr["drag"]:
            self._end_drag()
            self._drop(pr["from"], self._drop_target(event.x_root, event.y_root))

    def _on_bank_select(self, _event=None):
        sel = self._bank_tree.selection()
        self._bank_pick = sel[0] if sel else None
        if self._bank_pick is not None:
            self._swap_first = None
            self._canvas.delete("hl")

    def _drop(self, source, target):
        if target is None or target == source:
            return
        if source[0] == "B":
            if target[0] != "B":
                self._place_from_bank(source[1], target)
        elif target[0] == "B":
            self._send_to_bank(source)
        else:
            self._swap_seats(source, target)

    def _swap_seats(self, a, b):
        if a == b:
            return
        self._checkpoint()
        va, vb = self._seat_get(a), self._seat_get(b)
        self._seat_set(a, vb)
        self._seat_set(b, va)
        self._swap_first = None
        self._dirty = True
        self._render()

    def _place_from_bank(self, sid, key):
        """Seat a waiting student.  Whoever was in the chair goes back to the
        Not Seated list, where they can be seen, rather than somewhere else on
        the chart where they would have to be hunted for."""
        s = self._bank_student(sid)
        if s is None or key[0] == "J":
            return
        self._checkpoint()
        self._bank = [q for q in self._bank if q is not s]
        if key[0] == "P":
            self._perc.insert(min(key[1], len(self._perc)), s)
        else:
            was = self._seat_get(key)
            self._seat_set(key, s)
            if was and not was.get("reserved"):
                self._bank.append(was)
        self._bank_pick = None
        self._swap_first = None
        self._dirty = True
        self._render()

    def _send_to_bank(self, key):
        s = self._seat_get(key)
        if not s or s.get("reserved") or key[0] == "J":
            return
        self._checkpoint()
        if key[0] == "P":
            self._perc = [q for q in self._perc if q is not s]
        else:
            self._seat_set(key, None)
        self._bank.append(s)
        self._swap_first = None
        self._dirty = True
        self._render()

    def _empty_all_chairs(self):
        """Start from an empty room: everybody into the Not Seated list."""
        seated = [x for row in self._rows for x in row
                  if x and not x.get("reserved")]
        if not seated:
            return
        if Messagebox.yesno(
                "Take all %d students out of their chairs?\n\nThe room keeps "
                "its rows and chairs, and everyone waits under Not Seated for "
                "you to place. The percussion row is left as it is."
                % len(seated), title="Empty All Chairs",
                parent=self) != "Yes":
            return
        self._checkpoint()
        self._rows = [[None] * len(row) for row in self._rows]
        self._bank.extend(seated)
        self._swap_first = None
        self._dirty = True
        self._render()

    def _seat_the_rest(self):
        """Seat everyone still waiting, beside their own section where it has
        a free chair."""
        if not self._bank:
            return
        self._checkpoint()
        self._extended_rows = []
        parts = (self._jazz_parts_map(list(self._roster.values()))
                 if self._cfg.get("jazz_mode") else None)

        def section_of(st):
            if parts is not None:
                return sc.jazz_section_of(parts.get(st.get("id")))
            return (st.get("instrument") or "").strip()

        waiting, self._bank = list(self._bank), []
        for s in waiting:
            if (parts is None and self._cfg.get("separate_percussion")
                    and sc.family(s.get("instrument")) == "Percussion"):
                self._perc.append(s)
                continue
            r, c = self._seat_for_newcomer(s, section_of)
            self._rows[r][c] = s
        self._dirty = True
        self._render()

    # ─────────────────────────────────────────── chairs, view, flip ────

    def _write_caps(self):
        self._caps = [len(row) for row in self._rows]
        self._cfg["row_caps"] = ",".join(str(n) for n in self._caps)

    def _add_chair(self, r, end="last"):
        if not (0 <= r < len(self._rows)):
            return
        self._checkpoint()
        self._press = None
        if end == "first":
            self._rows[r].insert(0, None)
        else:
            self._rows[r].append(None)
        self._write_caps()
        self._swap_first = None
        self._dirty = True
        self._render()

    def _remove_chair(self, key):
        r, c = key
        if (not isinstance(r, int) or not 0 <= r < len(self._rows)
                or not 0 <= c < len(self._rows[r]) or len(self._rows[r]) <= 1):
            return
        self._checkpoint()
        self._press = None
        occupant = self._rows[r][c]
        del self._rows[r][c]
        if occupant and not occupant.get("reserved"):
            self._bank.append(occupant)
        self._write_caps()
        self._swap_first = None
        self._dirty = True
        self._render()

    def _toggle_view(self):
        self._checkpoint()
        self._cfg["view"] = "rows" if self._cfg.get("view") == "arcs" else "arcs"
        self._remember_layout()
        self._swap_first = None
        self._render()

    def _toggle_flip(self):
        self._checkpoint()
        self._cfg["flip"] = not self._cfg.get("flip", False)
        self._remember_layout()
        self._swap_first = None
        self._render()

    def _show_colors(self):
        menu = tk.Menu(self._colors_btn, tearoff=0)
        mode = tk.StringVar(value=self._cfg.get("color_mode", "none"))
        self._color_menu_mode = mode
        for label, value in (("By row", "row"),
                             ("By section", "section"),
                             ("None", "none")):
            menu.add_radiobutton(
                label=label, variable=mode, value=value,
                command=lambda selected=value: self._set_color_mode(selected))
        self._colors_menu = menu
        menu.tk_popup(self._colors_btn.winfo_rootx(),
                      self._colors_btn.winfo_rooty()
                      + self._colors_btn.winfo_height())
        menu.grab_release()

    @_undoable
    def _set_color_mode(self, mode):
        if mode not in ("row", "section", "none"):
            return
        if mode == self._cfg.get("color_mode", "none"):
            return
        keep = self._layout_ids() if self._has_arrangement() else None
        self._cfg["color_mode"] = mode
        self._remember_layout()
        if keep is None:
            self._regenerate()
        else:
            self._regenerate(from_layout=keep)

    def _on_canvas_menu(self, event):
        seat = self._seat_at(self._canvas.canvasx(event.x),
                             self._canvas.canvasy(event.y))
        if seat is None or seat[0] == "J":
            return
        who = self._seat_get(seat)
        menu = tk.Menu(self, tearoff=0)
        if who and not who.get("reserved"):
            menu.add_command(
                label="Take %s off the chart (to Not Seated)" % who.get("name"),
                command=lambda: self._send_to_bank(seat))
            why = self._flagged.get(seat)
            if why:
                menu.add_separator()
                for line in why:
                    menu.add_command(label="🚩 " + line, state=DISABLED)
        elif isinstance(seat[0], int):
            if who and who.get("reserved"):
                menu.add_command(label="Make this an ordinary empty chair",
                                 command=lambda: self._swap_reserved(seat, None))
            else:
                menu.add_command(label="Mark this chair reserved",
                                 command=lambda: self._swap_reserved(
                                     seat, sc._reserved()))
                if len(self._rows[seat[0]]) > 1:
                    menu.add_command(label="Remove this chair",
                                     command=lambda: self._remove_chair(seat))
        if menu.index(END) is None:
            return
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _swap_reserved(self, seat, value):
        self._checkpoint()
        self._seat_set(seat, value)
        self._dirty = True
        self._render()

    def _on_canvas_click(self, seat):
        occupant = self._seat_get(seat)
        if self._bank_pick is not None and self._swap_first is None:
            # A name chosen in the Not Seated list, then a chair.
            self._place_from_bank(self._bank_pick, seat)
            return
        if self._swap_first is None:
            if occupant is None:
                return
            self._swap_first = seat
            self._highlight(seat)
        else:
            self._swap_seats(self._swap_first, seat)
            self._swap_first = None
            self._canvas.delete("hl")

    # ─────────────────────────────────────────────── check for problems ───

    def _behind_map(self):
        centers = {k: self._seat_center(k) for k in self._seat_boxes
                   if isinstance(k[0], int)}
        return sc.seats_behind(centers)

    def _problems(self):
        return sc.seating_problems(
            self._rows, self._perc, self._conflict_set(),
            together=self._cfg.get("together") or None,
            behind=self._behind_map())

    def _pin_notes(self):
        """Accommodations that carry a note: nothing a program can check, so
        they are listed for the teacher to look at."""
        on_chart = {x.get("name"): x for row in self._rows for x in row
                    if x and not x.get("reserved")}
        on_chart.update({x.get("name"): x for x in self._perc if x})
        return ["%s: %s" % (n, x.get("note")) for n, x in sorted(on_chart.items())
                if (x.get("note") or "").strip()]

    def _check_problems(self):
        if not self._has_arrangement():
            Messagebox.show_info("Choose a group first.", title="Nothing to Check",
                                 parent=self)
            return
        self._flags_on = True
        self._render()
        dlg = _ProblemsDialog(self.winfo_toplevel(), self)
        self.wait_window(dlg)
        if not self._flagged and not dlg.keep_flags:
            self._flags_on = False
        self._render()

    def _hide_flags(self):
        self._flags_on = False
        self._render()

    def _fix_problems(self):
        """Mend what can be mended, moving as few students as possible.
        Returns (fixed, [problems left])."""
        before = self._problems()
        if not before:
            return 0, []
        self._checkpoint()
        rows = self._rows
        by_kind = {}
        for p in before:
            by_kind.setdefault(p["kind"], []).append(p)

        def ids_of(kinds):
            out = set()
            for k in kinds:
                for p in by_kind.get(k, []):
                    for seat in p["seats"]:
                        x = self._seat_get(seat)
                        if x:
                            out.add(x.get("id"))
            return out

        row_ids = ids_of(("front", "back"))
        if row_ids:
            sc.apply_row_pins(rows, self._caps, only=row_ids)
        for p in by_kind.get("edge", []):
            self._fix_edge(p["names"][0])
        if by_kind.get("together"):
            sc.apply_together(rows, self._cfg.get("together") or [])
        for row in rows:
            for x in [x for x in row if x and not x.get("reserved")
                      and int(x.get("buffer") or 0) > 0]:
                c = next(i for i, y in enumerate(row) if y is x)
                want = int(x.get("buffer") or 0)
                if sc.empty_beside(row, c) < min(want, 2):
                    sc.open_seats_beside(row, c, want)
        self._write_caps()
        # Who is behind whom is read off the picture, so draw the room as it
        # now stands before pulling the keep-apart pairs apart.
        self._render()
        sc.separate_by_swaps(rows, self._conflict_set(), self._behind_map())
        self._dirty = True
        self._flags_on = True
        self._render()
        left = self._problems()
        return max(0, len(before) - len(left)), left

    def _fix_edge(self, name):
        """Trade an end-of-row student with whoever sits at the nearer end of
        their own row, so they stay with their section's row."""
        for row in self._rows:
            c = next((i for i, x in enumerate(row)
                      if x and not x.get("reserved") and x.get("name") == name),
                     None)
            if c is None:
                continue
            occupied = [i for i, x in enumerate(row) if x and not x.get("reserved")]
            for e in sorted((occupied[0], occupied[-1]), key=lambda e: abs(e - c)):
                other = row[e]
                if e != c and not other.get("pref") and not int(
                        other.get("buffer") or 0):
                    row[c], row[e] = row[e], row[c]
                    return
            return

    # ─────────────────────────────────────────── split into class charts ───

    def _class_tags(self):
        """The classes on this chart, in the order they were chosen, each with
        the ids of its students."""
        tags = {}
        for s in self._roster.values():
            for tag in s.get("classes") or []:
                tags.setdefault(tuple(tag), set()).add(s["id"])
        return tags

    def _sync_split_button(self):
        try:
            want = len(self._class_tags()) > 1
            if want != bool(self._split_btn.winfo_manager()):
                if want:
                    self._split_btn.pack(side=LEFT, padx=1,
                                         after=self._sort_box)
                else:
                    self._split_btn.pack_forget()
                self._ribbon._schedule()
        except (tk.TclError, AttributeError):
            pass

    def _split_by_class(self):
        tags = self._class_tags()
        if len(tags) < 2:
            Messagebox.show_info(
                "This chart has one class in it. Splitting is for a chart "
                "that combines class periods or ensembles.",
                title="One Class", parent=self)
            return
        base = self._name_var.get().strip() or "Untitled Chart"
        choices = [(tag, self._class_label(tag), len(ids),
                    len(sc.split_layout(self._rows, ids)))
                   for tag, ids in tags.items()]
        orphans = sorted(s["name"] for s in self._roster.values()
                         if not s.get("classes"))
        self._refresh_chart_list()
        taken = {(c["name"] or "").strip().lower() for c in self._charts}
        dlg = _SplitDialog(self.winfo_toplevel(), base, choices, taken,
                           orphans)
        self.wait_window(dlg)
        if not dlg.result:
            return
        made = []
        try:
            for tag, name, n_rows in dlg.result:
                made.append(self._save_class_chart(tag, tags[tag], name, n_rows))
        except Exception as e:
            Messagebox.show_error(f"Could not make the class charts:\n{e}",
                                  title="Split Failed", parent=self)
            return
        self._refresh_chart_list()
        Messagebox.show_info(
            "Made %d chart%s:\n\n%s\n\nThis combined chart is unchanged. "
            "Open a class chart with Load."
            % (len(made), "" if len(made) == 1 else "s",
               "\n".join("•  " + m for m in made)),
            title="Class Charts Made", parent=self)

    def _save_class_chart(self, tag, ids, name, n_rows=None):
        """One class's chart, saved under ``name``: the combined chart with
        everybody else's chairs taken out, in ``n_rows`` rows if fewer were
        asked for."""
        rows = sc.split_layout(self._rows, ids, n_rows=n_rows)

        def sid(x):
            return None if not x else ("R" if x.get("reserved") else x.get("id"))

        cfg = json.loads(json.dumps(self._cfg, default=str))
        cfg["groups"] = [{"ensemble": tag[0], "period": tag[1]}]
        cfg["ensembles"] = []
        cfg["extra_students"] = []
        cfg["row_caps"] = ",".join(str(len(r)) for r in rows) or "8"
        cfg["together"] = [
            pair for pair in (cfg.get("together") or [])
            if all(any(s.get("name") == n and s["id"] in ids
                       for s in self._roster.values()) for n in pair[:2])]
        layout = {
            "rows": [[sid(x) for x in row] for row in rows],
            "perc": [p.get("id") for p in self._perc if p and p.get("id") in ids],
            "bank": [q.get("id") for q in self._bank if q.get("id") in ids],
        }
        data = {
            "school_year": self._year(),
            "name": name,
            "chart_type": "concert" if cfg.get("view") == "arcs" else "class",
            "config_json": json.dumps(cfg),
            "layout_json": json.dumps(layout),
        }
        existing = next((c for c in self.db.get_seating_charts(None)
                         if (c["name"] or "").strip().lower() == name.lower()),
                        None)
        if existing:
            self.db.update_seating_chart(existing["id"], data)
        else:
            self.db.add_seating_chart(data)
        return name

    def _highlight(self, seat):
        box = self._seat_boxes.get(seat)
        if not box:
            return
        x0, y0, x1, y1 = box
        self._canvas.create_rectangle(x0, y0, x1, y1, outline="#1a73e8", width=3, tags="hl")

    # ─────────────────────────────────────────────────────── group / setup ───

    def _roster_ensembles(self, year):
        """The classes this chart can be built from — the ones the ROSTER uses.

        Offering only the class-registry labels means a roster imported with
        different names ("Entry Band" vs "MS Band (Entry)") produces an empty
        picker and a chart that can never be built.  Shared with every other
        class picker in the app — see ui.ensembles.selectable_ensembles."""
        from ui.ensembles import selectable_ensembles
        return selectable_ensembles(self.main_db, year, self.program_type)

    def _ensemble_periods(self):
        """{ensemble: [real class periods]} for ensembles that have students.

        Only the ensemble's genuine section periods are returned (a period is
        kept only if it holds at least half as many of the ensemble's students
        as its biggest section — this drops stray periods that come from a
        student's OTHER classes).  Jazz ensembles meet before school as a club,
        so they get an empty period list (whole-ensemble only)."""
        year = self._student_year()
        out = {}
        for e in self._roster_ensembles(year):
            studs = self.main_db.get_students_for_email(school_year=year, ensemble=e)
            if not studs:
                continue
            out[e] = self._real_periods(e, studs)
        return out

    def _roster_diagnostic(self):
        """Why the class picker might be empty, in the teacher's terms."""
        year = self._student_year()
        try:
            all_years = self.main_db.get_school_years()
        except Exception:
            all_years = []
        try:
            # level=None: this is a COUNT of the teacher's own roster, not a
            # contact list.  Left at the secondary default it told an
            # elementary teacher their year had 0 students while four of
            # their 5th graders sat in it -- the one message on the screen
            # whose whole job is to say where the students went.
            n = len(self.main_db.get_students_for_email(school_year=year,
                                                        level=None))
        except Exception:
            n = 0
        bits = [f"Looking at the {year or 'current'} school year, "
                f"which has {n} student{'' if n == 1 else 's'}."]
        if not n:
            other = [y for y in all_years if y != year]
            if other:
                bits.append("Your students are recorded under: "
                            + ", ".join(other) + ".  Switch the Year at the top "
                            "of Teacher Tools, or run New School Year on the "
                            "main menu to bring them forward.")
            else:
                bits.append("Add or import students in Manage Students first.")
        else:
            bits.append("Those students have no class/ensemble set. Open "
                        "Manage Students, check the students, and use "
                        "“🏷️ Assign” to put them in a class.")
        return "  ".join(bits)

    @_undoable
    def _edit_group(self):
        dlg = _GroupDialog(self.winfo_toplevel(), self._ensemble_periods(),
                           self._groups(), self._cfg.get("extra_students") or [],
                           diagnostic=self._roster_diagnostic())
        self.wait_window(dlg)
        if dlg.result is None:
            return
        self._cfg["groups"] = dlg.result["groups"]
        self._cfg["ensembles"] = []       # supersede legacy
        self._cfg["extra_students"] = dlg.result["extra"]
        # The class decides the program, so choosing one can change which
        # options apply -- a band chart pointed at a strings class keeps
        # "percussion in a back row" on until this runs.
        self._apply_program_defaults()
        self._sync_program_ui()
        self._update_roster_label()
        self._regenerate()

    def _update_roster_label(self):
        groups = self._groups()
        extra = self._cfg.get("extra_students") or []
        if not groups and not extra:
            self._roster_lbl.config(text="")
            return
        import class_registry as cr
        parts = [f"{cr.short_class_label(g['ensemble'])}"
                 + ("" if g.get('period', 'all') in ('all', '', None) else f" · P{g['period']}")
                 for g in groups]
        txt = "; ".join(parts) if parts else "Added students"
        if extra:
            txt += f"  (+{len(extra)} added)"
        n = len(self._resolve_roster())
        self._roster_lbl.config(text=f"{txt}  ({n} students)")

    def _section_list(self):
        """The instrument sections on this chart, in their placement order.

        On a jazz chart the sections are the rows of the standard big band
        (Saxes, Trombones, Trumpets) plus anyone listed as their own
        instrument -- a flute section -- since those are what a zone moves."""
        roster = self._resolve_roster()
        if self._cfg.get("jazz_mode"):
            parts = self._jazz_parts_map(roster)
            present = {sc.jazz_section_of(parts.get(st["id"])) for st in roster}
            present.discard("")
            present.discard("Rhythm Section")
            core = [lab for lab in sc.JAZZ_SECTION_ORDER if lab in present]
            extras = sorted((lab for lab in present
                             if lab not in sc.JAZZ_SECTION_ORDER),
                            key=sc.jazz_extra_rank)
            return core + extras
        seen, uniq = set(), []
        for s in roster:
            inst = (s.get("instrument") or "").strip()
            if inst and inst not in seen:
                seen.add(inst)
                uniq.append(inst)
        cur = self._cfg.get("section_order") or []
        uniq.sort(key=lambda i: (cur.index(i) if i in cur else 999,
                                 sc.concert_rank(i), i))
        return uniq

    # Configuration settings that change WHERE people sit.  Everything else
    # in that dialog — flip, arcs/rows, colors, name display, row sizes —
    # changes how the SAME arrangement is drawn, and must never scrap
    # hand-placed seating.
    _PLACEMENT_KEYS = ("separate_percussion", "center_tuba", "bass_corner",
                       "bass_corner_side", "close_gaps", "piano",
                       "section_order", "section_zones")

    @_undoable
    def _open_configuration(self):
        program, level = self._chart_program()
        dlg = _ConfigurationDialog(
            self.winfo_toplevel(), self._cfg, program, level,
            sections=self._section_list(),
            jazz=bool(self._cfg.get("jazz_mode")))
        self.wait_window(dlg)
        if dlg.result is None:
            return
        before = {k: self._cfg.get(k) for k in self._PLACEMENT_KEYS}
        keep = self._layout_ids() if self._has_arrangement() else None
        self._cfg.update(dlg.result)
        self._remember_layout()
        # Flipping the room, recoloring, or resizing rows keeps every student
        # exactly where the teacher put them; only a placement change asks
        # for seats to be rebuilt.
        placement_changed = any(self._cfg.get(k) != before[k]
                                for k in self._PLACEMENT_KEYS)
        # Zones and section order only mean anything grouped by section.
        # Switch the sort only when they actually placed something, so
        # opening Configuration to change a color does not silently
        # re-sort the chart.
        if placement_changed and (self._cfg.get("section_order")
                                  or self._cfg.get("section_zones")
                                  or before["section_order"]):
            self._ensure_sections_mode()
        if placement_changed or keep is None:
            self._regenerate()
        else:
            self._regenerate(from_layout=keep)

    # ─────────────────────────────────────────────────────── chart CRUD ───────

    def _refresh_chart_list(self):
        # Each school year already has its own lesson-plans database file, so
        # list every chart in this year's file — filtering again by the stored
        # year label could hide charts if the label was ever stamped oddly.
        self._charts = list(self.db.get_seating_charts(None))

    def _load_dialog(self):
        self._refresh_chart_list()
        if not self._charts:
            Messagebox.show_info("No saved charts yet.", title="Load Chart", parent=self)
            return
        dlg = _LoadDialog(self.winfo_toplevel(), self._charts)
        self.wait_window(dlg)
        if dlg.action == "load" and dlg.chart_id is not None:
            self._load_chart(dlg.chart_id)
        elif dlg.action == "delete" and dlg.chart_id is not None:
            self.db.delete_seating_chart(dlg.chart_id)
            if self._chart_id == dlg.chart_id:
                self._chart_id = None
            self._refresh_chart_list()

    def _load_chart(self, chart_id):
        chart = self.db.get_seating_chart(chart_id)
        if not chart:
            return
        self._checkpoint(switching=True)
        self._chart_id = chart["id"]
        try:
            self._cfg = json.loads(chart["config_json"]) if chart["config_json"] else _default_config()
        except Exception:
            self._cfg = _default_config()
        migrate = ("zone_scheme" not in self._cfg
                   and bool(self._cfg.get("section_zones")))
        for k, v in _default_config().items():
            self._cfg.setdefault(k, v)
        if migrate:
            # Six zones were front HALF (1-3) and back half (4-6).  With nine
            # the back three are 7-9, so a saved chart keeps the placement it
            # was saved with instead of silently sliding into the middle.
            self._cfg["section_zones"] = {
                inst: sc.ZONE_MIGRATION_6_TO_9.get(int(z), int(z))
                for inst, z in (self._cfg.get("section_zones") or {}).items()}
        self._name_var.set(chart["name"])
        self._sort_var.set(self._cfg.get("sort_mode", "alphabetical"))
        self._chart_var.set(chart["name"])
        # A saved chart carries its own class, so the program can differ from
        # the one on screen a moment ago.
        self._apply_program_defaults()
        self._sync_program_ui()
        self._update_roster_label()
        layout = None
        try:
            layout = json.loads(chart["layout_json"]) if chart["layout_json"] else None
        except Exception:
            layout = None
        self._regenerate(from_layout=layout)
        self._dirty = False
        self._mark_clean()

    def _apply_program_defaults(self):
        """Turn off the options that belong to another program.

        'Keep percussion in a back row' and 'center the tuba' are concert band
        and nothing else — a strings class has no percussion section and no
        tuba, and a choir has neither.  They are not offered to those programs
        at all now, so leaving them ON would apply a band rule invisibly.
        """
        program, _level = self._chart_program()
        if self._is_symphony():
            # Timpani and the rest stand behind the brass on every symphony
            # chart, which is exactly what the separate percussion row draws --
            # and the tuba belongs with the back brass, not centered by the
            # concert-band rule.  True for a band that gained strings too.
            self._cfg["separate_percussion"] = True
            self._cfg["center_tuba"] = False
        elif program != "band":
            self._cfg["separate_percussion"] = False
            self._cfg["center_tuba"] = False

    def _new_chart(self):
        self._checkpoint(switching=True)
        self._chart_id = None
        self._cfg = _default_config()
        self._apply_remembered_layout()
        self._apply_program_defaults()
        self._sync_program_ui()
        self._name_var.set("Untitled Chart")
        self._sort_var.set(self._cfg["sort_mode"])
        self._chart_var.set("")
        self._update_roster_label()
        self._regenerate()
        self._mark_clean()

    def _has_arrangement(self):
        """Is anybody actually seated?  An empty grid has nothing to keep."""
        return (any(x for row in (self._rows or []) for x in row)
                or any(p for p in (self._perc or []))
                or bool(self._bank))

    def _layout_ids(self):
        def sid(x):
            if not x:
                return None
            if x.get("reserved"):
                return "R"                 # reserved (empty-beside) seat marker
            return x.get("id")
        return {
            "rows": [[sid(x) for x in row] for row in self._rows],
            "perc": [p.get("id") for p in (self._perc or [])
                     if p and not p.get("reserved")],
            "bank": [q.get("id") for q in self._bank],
        }

    def _save_chart(self):
        try:
            self._collect_cfg()
            name = self._name_var.get().strip() or "Untitled Chart"
            data = {
                "school_year": self._year(),
                "name": name,
                # Kept for the column's sake, but derived rather than fixed:
                # a chart drawn in arcs is a concert chart, one in rows is a
                # classroom chart.  It used to be the constant "concert".
                "chart_type": ("concert"
                               if self._cfg.get("view") == "arcs" else "class"),
                "config_json": json.dumps(self._cfg),
                "layout_json": json.dumps(self._layout_ids()),
            }
            # The chart NAME is its identity: saving under a name that already
            # exists overwrites that chart; saving under a new name creates a
            # new chart (so "rename then Save" works like Save As and never
            # clobbers the original).
            self._refresh_chart_list()
            existing = next((c for c in self._charts
                             if (c["name"] or "").strip().lower() == name.lower()), None)
            if existing and existing["id"] != self._chart_id:
                # About to clobber a DIFFERENT saved chart — confirm first.
                if Messagebox.yesno(
                        f"A chart named “{name}” is already saved.\n"
                        f"Overwrite it with this one?",
                        title="Overwrite Chart?", parent=self) != "Yes":
                    return
            if existing:
                self._chart_id = existing["id"]
                self.db.update_seating_chart(self._chart_id, data)
            else:
                self._chart_id = self.db.add_seating_chart(data)
        except Exception as e:
            Messagebox.show_error(f"Could not save the chart:\n{e}",
                                  title="Save Failed", parent=self)
            return
        self._dirty = False
        self._mark_clean()
        self._refresh_chart_list()
        self._chart_var.set(name)
        Messagebox.show_info("Seating chart saved.", title="Saved", parent=self)

    def _copy_image(self):
        if self._image is None:
            Messagebox.show_warning(
                "There's no chart to copy yet — generate a seating chart first.",
                title="Nothing to Copy", parent=self)
            return
        ok = sr.copy_image_to_clipboard(self._draw_chart()[0])
        if ok:
            Messagebox.show_info("Seating chart copied — paste into PowerPoint, Word, or OneNote.",
                                 title="Copied", parent=self)
        else:
            Messagebox.show_warning(
                "Could not copy the image — another program is holding the "
                "clipboard.\n\nClose any clipboard manager and try again, or "
                "use “Save Image…” to write the chart to a file instead.",
                title="Copy Failed", parent=self)

    def _save_image(self):
        if self._image is None:
            Messagebox.show_warning(
                "There's no chart to save yet — generate a seating chart first.",
                title="Nothing to Save", parent=self)
            return
        from tkinter import filedialog
        name = (self._chart_var.get() or "seating_chart").strip()
        safe = "".join(c for c in name if c.isalnum() or c in " _-").strip()
        path = filedialog.asksaveasfilename(
            parent=self, defaultextension=".png",
            initialfile=f"{safe or 'seating_chart'}.png",
            filetypes=[("PNG image", "*.png"), ("All files", "*.*")],
            title="Save Seating Chart")
        if not path:
            return
        try:
            self._draw_chart()[0].save(path)
        except Exception as e:
            Messagebox.show_error(f"Could not save the image:\n{e}",
                                  title="Save Failed", parent=self)
            return
        Messagebox.show_info(f"Saved to:\n{path}", title="Saved", parent=self)

    # ─────────────────────────────────────────────── conflicts & pins dlgs ────

    def _roster_names(self):
        return sorted({s["name"] for s in self._resolve_roster()})

    # Set Up changes one thing about one student, so these keep the arrangement
    # and make only that change.  They used to rebuild the whole chart, which
    # threw away every hand placement for the sake of one keep-apart pair.

    def _student_rules(self):
        """What Set Up can change: {id: (instrument, pref, buffer)} plus the
        keep-apart pairs, to compare against afterward."""
        return ({s["id"]: (s.get("instrument"), s.get("pref"), s.get("buffer"))
                 for s in self._resolve_roster()}, self._conflict_set())

    def _apply_student_changes(self, before):
        """Carry a Set Up change onto the chart, moving as few people as it can."""
        if not self._has_arrangement():
            self._regenerate()
            return
        old_students, old_conflicts = before
        self._regenerate(from_layout=self._layout_ids())
        changed = [s for sid, s in self._roster.items()
                   if (s.get("instrument"), s.get("pref"), s.get("buffer"))
                   != old_students.get(sid, (s.get("instrument"), s.get("pref"),
                                             s.get("buffer")))]
        if not changed and self._conflict_set() == old_conflicts:
            return
        notes = []
        for s in changed:
            was = old_students[s["id"]]
            if s.get("instrument") != was[0]:
                self._apply_instrument_change(s, notes)
        rows = self._rows
        pinned = {s["id"] for s in changed
                  if s.get("pref") != old_students[s["id"]][1]}
        if pinned:
            sc.apply_row_pins(rows, self._caps, only=pinned)
            sc.apply_edge_pins(rows, only=pinned)
        for s in changed:
            self._apply_buffer_change(s, old_students[s["id"]][2], notes)
        conflicts = self._conflict_set()
        new_pairs = conflicts - old_conflicts
        if new_pairs:
            # A pair already sitting close was placed there by hand, so it is
            # left alone; the rest are included so that no repair swap breaks
            # them.
            guard = new_pairs | (old_conflicts & conflicts
                                 - sc.conflicts_too_close(rows, old_conflicts))
            _rows, self._unresolved = sc.separate_conflicts(rows, guard)
        self._notes = notes
        self._dirty = True
        self._render()

    def _apply_instrument_change(self, s, notes):
        """A new instrument keeps the student's seat, for the teacher to swap if
        they want, unless it takes them into or out of the percussion row: that
        row is drawn apart from the band, without instrument labels."""
        drums = (self._cfg.get("separate_percussion")
                 and not self._cfg.get("jazz_mode")
                 and sc.family(s.get("instrument")) == "Percussion")
        in_back_row = any(p and p.get("id") == s["id"] for p in self._perc)
        if drums and not in_back_row:
            for row in self._rows:
                for c, x in enumerate(row):
                    if x and x.get("id") == s["id"]:
                        row[c] = None
            self._perc.append(s)
            notes.append(f"{s['name']} moved to the percussion row.")
        elif in_back_row and not drums:
            self._perc = [p for p in self._perc if p.get("id") != s["id"]]
            r, c = self._seat_for_newcomer(
                s, lambda st: (st.get("instrument") or "").strip())
            self._rows[r][c] = s
            notes.append(f"{s['name']} moved out of the percussion row, "
                         f"to row {r + 1}.")
        else:
            notes.append(f"{s['name']} now plays {s.get('instrument')} and kept "
                         "the same seat; click two seats to move them.")

    def _apply_buffer_change(self, s, was, notes):
        """Add or take away the reserved seats beside one student.  The rest of
        the row slides over rather than being rearranged, gaining a chair if it
        has no empty one to slide into."""
        want = int(s.get("buffer") or 0)
        if want == int(was or 0):
            return
        for r, row in enumerate(self._rows):
            c = next((i for i, x in enumerate(row)
                      if x and x.get("id") == s["id"]), None)
            if c is None:
                continue
            for i in sc.reserved_beside(row, c)[want:]:
                row[i] = None
            chairs = len(row)
            sc.open_seats_beside(row, c, want)
            if len(row) > chairs:
                self._caps[r] = len(row)
                self._cfg["row_caps"] = ",".join(str(n) for n in self._caps)
                notes.append(f"Added a chair to row {r + 1} to make room beside "
                             f"{s['name']}.")

    @_undoable
    def _edit_conflicts(self):
        before = self._student_rules()
        dlg = _ConflictsDialog(self.winfo_toplevel(), self.db, self._year(),
                               self._roster_names())
        self.wait_window(dlg)
        self._apply_student_changes(before)

    @_undoable
    def _edit_pins(self):
        before = self._student_rules()
        dlg = _PinsDialog(self.winfo_toplevel(), self.db, self._year(),
                          self._roster_names())
        self.wait_window(dlg)
        self._apply_student_changes(before)

    @_undoable
    def _edit_instruments(self):
        roster = self._resolve_roster()
        if not roster:
            Messagebox.show_info("Choose students first.", title="No Students", parent=self)
            return
        from ui.ensembles import seating_instruments
        program, level = self._chart_program()
        options = seating_instruments(program, level,
                                      self._cfg.get("numbered_parts", False),
                                      self._cfg.get("piano", False))
        if self._is_symphony() and program == "band":
            # A band that has become a symphony seats strings too, so the
            # override dialog has to be able to name them.
            options = (options[:-1]
                       + seating_instruments("orchestra", level,
                                             self._cfg.get("numbered_parts", False))
                       )
        dlg = _InstrumentDialog(self.winfo_toplevel(), roster,
                                self._cfg.get("instrument_overrides") or {}, options)
        self.wait_window(dlg)
        if dlg.result is not None:
            before = self._student_rules()
            self._cfg["instrument_overrides"] = dlg.result
            self._apply_student_changes(before)

    @_undoable
    def _jazz_setup(self):
        """Seat a jazz band by PART, as close to the standard chart as the
        players allow.

        Instrument grouping cannot produce a jazz chart: the front row reads
        T1 A2 A1 T2 B, three instruments interleaved by part.  So the parts are
        assigned (guessed, then corrected by the teacher) and the seats come
        from those -- saxes across the front, bass-clef players on the trombone
        parts behind them, trumpets and high winds at the back, with part 1 of
        each row lined up behind the lead alto.
        """
        roster = self._resolve_roster()
        if not roster:
            Messagebox.show_info("Choose a group first.", title="No Students",
                                 parent=self)
            return
        # Read from the students, so what was set last time is still there.
        by_id = self._jazz_parts_map(roster)
        parts = {str(k): v for k, v in by_id.items()}

        dlg = _JazzSetupDialog(self.winfo_toplevel(), roster=roster, parts=parts,
                               side=self._cfg.get("jazz_side", "left"),
                               high_rows=int(self._cfg.get("jazz_high_rows", 1)),
                               view=self._cfg.get("view", "rows"))
        self.wait_window(dlg)
        if dlg.result is None:
            return

        self._cfg["jazz_side"] = dlg.result["side"]
        self._cfg["jazz_high_rows"] = dlg.result["high_rows"]
        self._cfg["view"] = dlg.result["view"]
        # A jazz chart is placed by part, so most of the concert machinery
        # is switched off: no percussion back row (the drummer is IN the
        # band), no tuba centring, and the gaps on the far side are the
        # point.  Zones stay: they are how a section is moved off the
        # standard layout (the trumpets to the middle, the flutes to a side).
        self._cfg["section_order"] = []
        self._cfg["separate_percussion"] = False
        self._cfg["center_tuba"] = False
        self._cfg["close_gaps"] = False
        self._cfg["jazz_mode"] = True
        self._regenerate()
        self._dirty = True


    # ─────────────────────────────────────────────────────── AI assistant ────

    def _ai_assistant(self):
        if not self._resolve_roster():
            Messagebox.show_info("Choose students first.", title="No Students", parent=self)
            return
        _AIDialog(self.winfo_toplevel(), self.base_dir, self._ai_context,
                  self._apply_ai)

    def _ai_context(self):
        """The chart as it stands, in words, for the assistant to read: it can
        only move a student sensibly if it can see where everybody is."""
        def tag(x):
            bits = [x.get("instrument") or "?"]
            if len(self._class_tags()) > 1:
                bits += [self._class_label(t) for t in x.get("classes") or []]
            return "%s (%s)" % (x.get("name"), ", ".join(bits))

        def cell(i, x):
            if not x:
                return "%d: empty" % (i + 1)
            if x.get("reserved"):
                return "%d: reserved" % (i + 1)
            return "%d: %s" % (i + 1, tag(x))

        cfg = self._cfg
        lines = ["ROOM", "Drawn as %s, front of the room at the %s. Seat 1 of "
                 "each row is stage right (the audience's left)."
                 % ("arcs" if cfg.get("view") == "arcs" else "straight rows",
                    "bottom" if cfg.get("flip") else "top"),
                 "Students are grouped: %s." % _SORT_WORDS.get(
                     cfg.get("sort_mode") or "", "fully shuffled"),
                 "", "CHART (front row first)"]
        for r, row in enumerate(self._rows):
            lines.append("Row %d (%d chairs): %s" % (
                r + 1, len(row), "; ".join(cell(i, x) for i, x in enumerate(row))))
        perc = [x for x in self._perc if x]
        if perc:
            lines.append("Percussion row (behind the last row): "
                         + "; ".join(tag(x) for x in perc))
        rhythm = [x for x in (getattr(self, "_jazz_rhythm", None) or []) if x]
        if rhythm:
            lines.append("Rhythm section (beside the band): "
                         + "; ".join(tag(x) for x in rhythm))
        lines += ["", "NOT SEATED: " + ("; ".join(tag(x) for x in self._bank)
                                        or "nobody")]
        tags = self._class_tags()
        if len(tags) > 1:
            lines.append("CLASSES ON THIS CHART: " + "; ".join(
                "%s (%d students)" % (self._class_label(t), len(ids))
                for t, ids in tags.items()))
        year = self._year()
        on_chart = {s["name"] for s in self._roster.values()}
        pairs = ["%s & %s" % (c["name_a"], c["name_b"])
                 for c in self.db.get_seating_conflicts(year)
                 if c["name_a"] in on_chart and c["name_b"] in on_chart]
        lines.append("KEEP APART: " + ("; ".join(pairs) or "none"))
        pins = []
        for s in self._roster.values():
            bits = []
            if s.get("pref") and s.get("pref") != "none":
                bits.append({"front": "front row", "back": "back row",
                             "edge": "end of a row"}.get(s["pref"], s["pref"]))
            if int(s.get("buffer") or 0):
                bits.append("%d empty beside" % int(s["buffer"]))
            if s.get("note"):
                bits.append("note: " + s["note"])
            if bits:
                pins.append("%s (%s)" % (s["name"], ", ".join(bits)))
        lines.append("ACCOMMODATIONS: " + ("; ".join(pins) or "none"))
        together = ["%s & %s" % (a, b) for a, b in
                    (p[:2] for p in cfg.get("together") or [] if len(p) >= 2)]
        if together:
            lines.append("SEAT TOGETHER: " + "; ".join(together))
        problems = self._problems()
        lines.append("PROBLEMS RIGHT NOW: " + (
            " ".join(p["text"] for p in problems) or "none"))
        n = len(self._rows)
        areas = []
        for inst, z in (cfg.get("section_zones") or {}).items():
            cells = sc.zone_cells(z, n)
            if cells:
                areas.append("%s: %s" % (inst, _ConfigurationDialog._zone_words(
                    set(cells))))
        lines.append("SECTION AREAS: " + ("; ".join(areas) or "none set"))
        lines.append("SECTIONS: " + ", ".join(self._section_list()))
        return "\n".join(lines)

    @_undoable
    def _apply_ai(self, data):
        """Carry out what the assistant asked for.  Returns a summary of what
        was actually done, in the teacher's words."""
        if not isinstance(data, dict):
            return "The assistant didn't return anything usable."
        before = self._student_rules()
        rebuild = False
        names = {n.lower(): n for n in self._roster_names()}
        applied = []
        year = self._year()

        def who(raw):
            """A roster name from whatever the assistant wrote: exact first,
            then with a trailing "(Flute)" or the like dropped."""
            key = str(raw or "").strip().lower()
            if key in names:
                return names[key]
            return names.get(key.split("(")[0].strip())

        def pairs_of(key):
            for pair in data.get(key) or []:
                if isinstance(pair, (list, tuple)) and len(pair) >= 2:
                    a, b = who(pair[0]), who(pair[1])
                    if a and b and a != b:
                        yield a, b

        # ── rules about particular students ──
        existing = {frozenset({c["name_a"], c["name_b"]}): c["id"]
                    for c in self.db.get_seating_conflicts(year)}
        for a, b in pairs_of("keep_apart"):
            if frozenset({a, b}) not in existing:
                self.db.add_seating_conflict(year, a, b)
            applied.append(f"keep {a} & {b} apart")
        for a, b in pairs_of("remove_keep_apart"):
            cid = existing.get(frozenset({a, b}))
            if cid is not None:
                self.db.delete_seating_conflict(cid)
                applied.append(f"{a} & {b} may sit together again")

        for p in data.get("placements") or []:
            if not isinstance(p, dict):
                continue
            nm = who(p.get("name"))
            if not nm:
                continue
            row = str(p.get("row") or "none").lower()
            row = row if row in ("front", "back", "edge") else "none"
            try:
                eb = max(0, min(2, int(p.get("empty_beside") or 0)))
            except (TypeError, ValueError):
                eb = 0
            note = str(p.get("note") or "")
            if row == "none" and eb == 0 and not note:
                self.db.clear_seating_pin(year, nm)
                applied.append(f"{nm}: accommodation removed")
            else:
                self.db.set_seating_pin(year, nm, row, note, buffer=eb)
                applied.append(f"{nm}: {row}" + (f" +{eb} empty" if eb else ""))

        together = [[a, b] for a, b in pairs_of("seat_together")]
        if together:
            self._cfg["together"] = together
            applied.extend(f"seat {a} by {b}" for a, b in together)

        # ── things that rebuild the whole chart ──
        known = {(s.get("instrument") or "") for s in self._resolve_roster()}
        sections = set(self._section_list()) | known
        so = [i for i in (data.get("section_order") or []) if i in sections]
        if so:
            self._cfg["section_order"] = so
            self._ensure_sections_mode()
            rebuild = True
            applied.append("section order updated")

        n_rows = len(sc.parse_row_caps(self._cfg.get("row_caps") or "8"))
        areas = data.get("section_areas")
        if isinstance(areas, dict) and areas:
            zones = dict(self._cfg.get("section_zones") or {})
            for inst, spec in areas.items():
                if inst not in sections:
                    continue
                if not spec:
                    zones.pop(inst, None)
                    continue
                if not isinstance(spec, dict):
                    continue
                cells = set()
                slices = spec.get("slices") or list(range(1, sc.ZONE_SLICES + 1))
                for r in spec.get("rows") or []:
                    for k in slices:
                        try:
                            r0, k0 = int(r) - 1, int(k) - 1
                        except (TypeError, ValueError):
                            continue
                        if 0 <= r0 < n_rows and 0 <= k0 < sc.ZONE_SLICES:
                            cells.add((r0, k0))
                if cells:
                    zones[inst] = sc.cells_to_value(cells)
            self._cfg["section_zones"] = zones
            self._ensure_sections_mode()
            rebuild = True
            applied.append("section areas updated")

        group_by = str(data.get("group_by") or "").lower()
        if group_by in _SORT_WORDS:
            self._cfg["sort_mode"] = group_by
            self._sort_var.set(group_by)
            self._cfg["shuffle_members"] = False
            rebuild = True
            applied.append("grouped " + _SORT_WORDS[group_by])

        shuffle = data.get("shuffle")
        if shuffle is True or data.get("shuffle_neighbors"):
            shuffle = "within_sections"
        shuffle = str(shuffle or "").lower()

        if data.get("optimize"):
            # Does its own rebuild, fitting the chairs to the students.
            self._optimize()
            rebuild = False
            applied.append("chairs fitted to the group")
        elif rebuild:
            self._regenerate()
        else:
            self._apply_student_changes(before)
            if together:
                sc.apply_together(self._rows, together)

        if shuffle == "everyone":
            self._shuffle_all()
            applied.append("shuffled everyone")
        elif shuffle == "sections":
            self._shuffle_sections()
            applied.append("moved the sections around")
        elif shuffle == "small_groups":
            self._shuffle_small_groups()
            applied.append("shuffled into 2s and 3s")
        elif shuffle == "within_sections":
            self._shuffle_members()
            applied.append("shuffled within sections")

        # ── chairs ──
        sizes = data.get("row_sizes")
        if isinstance(sizes, list) and sizes:
            caps = []
            for v in sizes[:sc.MAX_ROWS]:
                try:
                    if int(v) > 0:
                        caps.append(int(v))
                except (TypeError, ValueError):
                    pass
            if caps:
                self._cfg["row_caps"] = ",".join(str(c) for c in caps)
                self._regenerate(from_layout=self._layout_ids())
                applied.append("rows set to " + ", ".join(str(c) for c in caps))
        for item in data.get("add_chairs") or []:
            if not isinstance(item, dict):
                continue
            try:
                r = int(item.get("row")) - 1
                count = max(1, min(10, int(item.get("count") or 1)))
            except (TypeError, ValueError):
                continue
            if 0 <= r < len(self._rows):
                for _ in range(count):
                    if str(item.get("end") or "").lower() in ("left", "first",
                                                              "stage right"):
                        self._rows[r].insert(0, None)
                    else:
                        self._rows[r].append(None)
                self._write_caps()
                applied.append(f"{count} chair{'s' if count > 1 else ''} "
                               f"added to row {r + 1}")

        # ── a whole new arrangement ──
        arrangement = data.get("arrangement")
        if isinstance(arrangement, dict):
            arrangement = arrangement.get("rows")
        if isinstance(arrangement, list) and arrangement:
            applied.append(self._apply_ai_arrangement(arrangement, who))

        # ── single students ──
        for m in data.get("moves") or []:
            if not isinstance(m, dict):
                continue
            nm = who(m.get("name"))
            try:
                r, c = int(m.get("row")) - 1, int(m.get("seat")) - 1
            except (TypeError, ValueError):
                continue
            if nm and self._move_by_name(nm, r, c):
                applied.append(f"{nm} to row {r + 1}, seat {c + 1}")
        for a, b in pairs_of("swaps"):
            if self._swap_by_name(a, b):
                applied.append(f"swapped {a} and {b}")
        for raw in data.get("unseat") or []:
            nm = who(raw)
            seat = self._find_seat_by_name(nm) if nm else None
            if seat and seat[0] != "J":
                s = self._seat_get(seat)
                if seat[0] == "P":
                    self._perc = [q for q in self._perc if q is not s]
                else:
                    self._seat_set(seat, None)
                self._bank.append(s)
                applied.append(f"{nm} taken off the chart")

        # ── how it is drawn ──
        view = str(data.get("view") or "").lower()
        if view in ("rows", "arcs") and view != self._cfg.get("view"):
            self._cfg["view"] = view
            applied.append("drawn as " + view)
        front = str(data.get("front") or "").lower()
        if front in ("top", "bottom") and (front == "bottom") != bool(
                self._cfg.get("flip")):
            self._cfg["flip"] = front == "bottom"
            applied.append("front of the room at the " + front)
        colors = str(data.get("colors") or "").lower()
        if colors in ("row", "section", "none"):
            self._cfg["color_mode"] = colors
            applied.append("colors: " + colors)
        shown = str(data.get("names") or "").lower()
        if shown in ("first", "last_initial", "last_full"):
            self._cfg["name_display"] = shown
            self._regenerate(from_layout=self._layout_ids())
            applied.append("names changed")
        if isinstance(data.get("show_instrument"), bool):
            self._cfg["show_instrument"] = data["show_instrument"]
            applied.append("instrument labels "
                           + ("on" if data["show_instrument"] else "off"))

        self._dirty = True
        self._render()

        if data.get("fix_problems"):
            fixed, left = self._fix_problems()
            applied.append("fixed %d problem%s%s" % (
                fixed, "" if fixed == 1 else "s",
                (", %d left for you" % len(left)) if left else ""))
        elif data.get("check"):
            self._flags_on = True
            self._render()
            n = len(self._problems())
            applied.append("%d problem%s flagged on the chart"
                           % (n, "" if n == 1 else "s") if n
                           else "checked: no problems")
        if data.get("split_by_class"):
            self.after(50, self._split_by_class)
            applied.append("opening Split into Class Charts")

        return "; ".join(a for a in applied if a) if applied else ""

    def _apply_ai_arrangement(self, spec, who):
        """Seat the room exactly as listed.  Anyone left out is not dropped:
        they wait under Not Seated, where a slip by the assistant is obvious."""
        by_name = {s["name"]: s for s in self._roster.values()}
        used = set()
        rows = []
        for line in spec[:sc.MAX_ROWS]:
            if not isinstance(line, list):
                continue
            row = []
            for cell in line:
                text = str(cell or "").strip()
                nm = who(text) if text else None
                if text.lower() == "reserved":
                    row.append(sc._reserved())
                elif nm and nm not in used:
                    used.add(nm)
                    row.append(by_name[nm])
                else:
                    row.append(None)
            if row:
                rows.append(row)
        if not rows:
            return ""
        self._rows = rows
        self._write_caps()
        self._perc = [q for q in self._perc if q and q.get("name") not in used]
        aside = ({q.get("id") for q in self._perc}
                 | {q.get("id") for q in (getattr(self, "_jazz_rhythm", None)
                                          or []) if q})
        self._bank = [s for s in self._roster.values()
                      if s["name"] not in used and s["id"] not in aside]
        self._unseated = []
        self._auto_added = []
        return "seated %d students as listed%s" % (
            len(used), (" (%d left under Not Seated)" % len(self._bank))
            if self._bank else "")

    def _move_by_name(self, name, r, c):
        """Put one student in one chair.  Whoever was there takes the seat
        the student left, or waits under Not Seated if they came from there."""
        if not (0 <= r < len(self._rows)) or c < 0:
            return False
        row = self._rows[r]
        if c >= len(row):
            if c - len(row) >= 4:
                return False
            row.extend([None] * (c + 1 - len(row)))
            self._write_caps()
        src = self._find_seat_by_name(name)
        if src == (r, c):
            return True
        was = row[c]
        if src is None:
            s = next((q for q in self._bank if q.get("name") == name), None)
            if s is None:
                return False
            self._bank = [q for q in self._bank if q is not s]
            row[c] = s
            if was and not was.get("reserved"):
                self._bank.append(was)
            return True
        if src[0] == "J":
            return False
        s = self._seat_get(src)
        if src[0] == "P":
            self._perc = [q for q in self._perc if q is not s]
            if was and not was.get("reserved"):
                self._bank.append(was)
        else:
            self._seat_set(src, was)
        row[c] = s
        return True

    def _find_seat_by_name(self, name):
        for r, row in enumerate(self._rows):
            for c, x in enumerate(row):
                if x and x.get("name") == name:
                    return (r, c)
        for c, x in enumerate(self._perc or []):
            if x and x.get("name") == name:
                return ("P", c)
        for c, x in enumerate(getattr(self, "_jazz_rhythm", None) or []):
            if x and x.get("name") == name:
                return ("J", c)
        return None

    def _swap_by_name(self, a, b):
        if not a or not b:
            return False
        pa = self._find_seat_by_name(a)
        pb = self._find_seat_by_name(b)
        if pa and pb:
            va, vb = self._seat_get(pa), self._seat_get(pb)
            self._seat_set(pa, vb)
            self._seat_set(pb, va)
            return True
        return False

    def refresh(self):
        # Roster changes picked up here aren't the teacher's edits: a chart
        # that was clean before the refresh stays clean after it.
        was_clean = not self.has_unsaved_changes()
        self._refresh_chart_list()
        # Coming back to this tab must not scrap hand-placed seating.  The
        # arrangement on screen reflows exactly as it is, picking up roster
        # additions as newcomers in empty seats instead of starting over.
        # A jazz chart that is saved, or that the teacher has swapped
        # seats on, keeps its seating as well; a fresh one is rebuilt from
        # the parts so a change in the Winds list shows up here.
        keep = self._has_arrangement() and (
            not self._cfg.get("jazz_mode") or self._chart_id is not None
            or self._dirty)
        if keep:
            self._regenerate(from_layout=self._layout_ids())
        else:
            self._regenerate()
        if was_clean:
            self._mark_clean()


# ══════════════════════════════════════════════════════════════ dialogs ══════

class _JazzSetupDialog(ttk.Toplevel):
    """The jazz STAGE: which side the rhythm section is on, how many rows the
    trumpets use, straight rows or arcs.

    Who covers which part is deliberately NOT here.  Assigning lead trumpet in
    a seating chart window read as confusing, so the parts live where the rest
    of the jazz machinery does -- the Winds list on the Jazz tab -- and
    this chart simply reads what is set there (guessing from instruments for
    anyone not yet assigned).
    """

    def __init__(self, parent, roster=None, parts=None, side="left",
                 high_rows=1, view="rows"):
        super().__init__(master=parent)
        self.result = None
        self._roster = list(roster or [])
        self._parts = dict(parts or {})
        self.title("Jazz Band Setup")
        self.grab_set()
        self.lift()

        hdr = ttk.Frame(self, bootstyle=INFO)
        hdr.pack(fill=X)
        ttk.Label(hdr, text="🎷  Jazz Band Setup", font=("Segoe UI", 12, "bold"),
                  bootstyle=(INVERSE, INFO)).pack(pady=10, padx=16, anchor=W)

        btn = ttk.Frame(self)
        btn.pack(side=BOTTOM, fill=X, padx=16, pady=12)
        ttk.Button(btn, text="Cancel", bootstyle=(SECONDARY, OUTLINE),
                   command=self.destroy).pack(side=RIGHT, padx=4)
        ttk.Button(btn, text="Apply", bootstyle=SUCCESS,
                   command=self._ok).pack(side=RIGHT, padx=4)

        body = ttk.Frame(self)
        body.pack(fill=BOTH, expand=True, padx=16, pady=10)
        ttk.Label(body,
                  text="Saxes across the front in part order, bass-clef players "
                       "behind them on the trombone parts, trumpets at the back "
                       "with any flutes, clarinets or strings beside them as "
                       "their own sections. Part 1 of each row lines up behind "
                       "the lead alto. To move a section (trumpets to the "
                       "middle, flutes to a side), give it a zone in "
                       "Configuration.",
                  font=("Segoe UI", 9), wraplength=420,
                  justify=LEFT).pack(anchor=W)

        assigned = sum(1 for s in self._roster
                       if (self._parts.get(str(s.get("id"))) or "").strip())
        ttk.Label(body,
                  text="%d of %d players have a part. Who covers which part "
                       "is set in the Winds list on the Jazz tab, and "
                       "anyone without one is seated by a guess from their "
                       "instrument." % (assigned, len(self._roster)),
                  font=("Segoe UI", 8), foreground=muted_fg(),
                  wraplength=420, justify=LEFT).pack(anchor=W, pady=(4, 0))

        ttk.Label(body, text="Rhythm section on:",
                  font=("Segoe UI", 9, "bold")).pack(anchor=W, pady=(10, 0))
        self._side = tk.StringVar(value=side if side in ("left", "right") else "left")
        srow = ttk.Frame(body)
        srow.pack(fill=X)
        ttk.Radiobutton(srow, text="Left side", value="left",
                        variable=self._side).pack(side=LEFT, padx=(0, 12))
        ttk.Radiobutton(srow, text="Right side", value="right",
                        variable=self._side).pack(side=LEFT)
        ttk.Label(body, text="(Flip this if the chart comes out mirrored from "
                             "your room.)",
                  font=("Segoe UI", 8), foreground=muted_fg(),
                  wraplength=420, justify=LEFT).pack(anchor=W)

        ttk.Label(body, text="Trumpet parts use:",
                  font=("Segoe UI", 9, "bold")).pack(anchor=W, pady=(10, 0))
        self._high = tk.IntVar(value=2 if int(high_rows or 1) >= 2 else 1)
        hrow = ttk.Frame(body)
        hrow.pack(fill=X)
        ttk.Radiobutton(hrow, text="One row", value=1,
                        variable=self._high).pack(side=LEFT, padx=(0, 12))
        ttk.Radiobutton(hrow, text="Two rows", value=2,
                        variable=self._high).pack(side=LEFT)

        ttk.Label(body, text="Shape:", font=("Segoe UI", 9, "bold")).pack(
            anchor=W, pady=(10, 0))
        self._view = tk.StringVar(value=view if view in ("rows", "arcs") else "rows")
        vrow = ttk.Frame(body)
        vrow.pack(fill=X)
        ttk.Radiobutton(vrow, text="Straight rows (jazz)", value="rows",
                        variable=self._view).pack(side=LEFT, padx=(0, 12))
        ttk.Radiobutton(vrow, text="Concert arcs", value="arcs",
                        variable=self._view).pack(side=LEFT)

        from ui.theme import fit_window
        fit_window(self, 480, 440)

    def _ok(self):
        self.result = {
            "side": self._side.get(),
            "high_rows": int(self._high.get()),
            "view": self._view.get(),
        }
        self.destroy()



class _StudentPicker(ttk.Toplevel):
    def __init__(self, parent, program_type, selected, scope, extra):
        super().__init__(master=parent)
        self.result = None
        self.title("Choose Students")
        self.grab_set()
        self.lift()

        hdr = ttk.Frame(self, bootstyle=PRIMARY)
        hdr.pack(fill=X)
        ttk.Label(hdr, text="Choose Students", font=("Segoe UI", 12, "bold"),
                  bootstyle=(INVERSE, PRIMARY)).pack(pady=10, padx=16, anchor=W)

        # Pin the action buttons to the bottom FIRST so they can never be pushed
        # off-screen when the "add students" box appears.
        btn = ttk.Frame(self)
        btn.pack(side=BOTTOM, fill=X, padx=16, pady=12)
        ttk.Button(btn, text="Cancel", bootstyle=(SECONDARY, OUTLINE),
                   command=self.destroy).pack(side=RIGHT, padx=4)
        ttk.Button(btn, text="OK", bootstyle=SUCCESS, command=self._ok).pack(side=RIGHT, padx=4)

        body = ttk.Frame(self)
        body.pack(fill=BOTH, expand=True, padx=16, pady=10)

        # Ensemble(s) — the program's own ensembles.
        ttk.Label(body, text="Ensemble(s)", font=("Segoe UI", 9, "bold")).pack(anchor=W)
        self._vars = {}
        for e in ensembles_for(program_type):
            v = tk.BooleanVar(value=e in selected)
            self._vars[e] = v
            ttk.Checkbutton(body, text=e, variable=v, bootstyle=INFO).pack(anchor=W, padx=(10, 0))
        ttk.Label(body, text="Leave unchecked to use the whole current roster.",
                  font=("Segoe UI", 8), foreground=muted_fg()).pack(anchor=W, pady=(2, 0))

        # Scope — all sections (whole ensemble / concert) or one class period.
        ttk.Label(body, text="Which students", font=("Segoe UI", 9, "bold")).pack(anchor=W, pady=(10, 0))
        self._scope = tk.StringVar(value="all" if scope in ("all", "", None) else "period")
        srow = ttk.Frame(body)
        srow.pack(fill=X)
        ttk.Radiobutton(srow, text="All sections (full ensemble)", value="all",
                        variable=self._scope).pack(anchor=W)
        prow = ttk.Frame(body)
        prow.pack(fill=X)
        ttk.Radiobutton(prow, text="Only class period:", value="period",
                        variable=self._scope).pack(side=LEFT)
        self._period = tk.StringVar(value=(str(scope) if scope not in ("all", "", None) else "1"))
        ttk.Combobox(prow, textvariable=self._period, values=PERIOD_OPTIONS,
                     width=4, state="readonly").pack(side=LEFT, padx=(6, 0))

        # Rare: add students from another ensemble (choir/orchestra combos).
        self._extra_on = tk.BooleanVar(value=bool(extra))
        ttk.Checkbutton(body, text="Add students from another ensemble",
                        variable=self._extra_on, bootstyle=INFO,
                        command=self._toggle_extra).pack(anchor=W, pady=(10, 0))
        self._extra_frame = ttk.Frame(body)
        ttk.Label(self._extra_frame, text="One per line — “Name” or “Name, Instrument”:",
                  font=("Segoe UI", 8), foreground=muted_fg()).pack(anchor=W)
        self._extra_text = tk.Text(self._extra_frame, height=5, width=34, relief="solid", bd=1)
        self._extra_text.pack(fill=X)
        if extra:
            self._extra_text.insert("1.0", "\n".join(
                (f"{e.get('name')}, {e.get('instrument')}" if e.get("instrument") else e.get("name", ""))
                for e in extra))
        self._toggle_extra()

        self.resizable(True, True)
        from ui.theme import fit_window
        fit_window(self, 380, 640)

    def _toggle_extra(self):
        if self._extra_on.get():
            self._extra_frame.pack(fill=X, pady=(4, 0))
        else:
            self._extra_frame.pack_forget()

    def _ok(self):
        ens = [e for e, v in self._vars.items() if v.get()]
        scope = "all" if self._scope.get() == "all" else self._period.get().strip()
        extra = []
        if self._extra_on.get():
            for line in self._extra_text.get("1.0", "end").splitlines():
                line = line.strip()
                if not line:
                    continue
                if "," in line:
                    nm, inst = line.split(",", 1)
                    extra.append({"name": nm.strip(), "instrument": inst.strip()})
                else:
                    extra.append({"name": line, "instrument": ""})
        self.result = {"ensembles": ens, "scope": scope, "extra": extra}
        self.destroy()


class _ConflictsDialog(ttk.Toplevel):
    def __init__(self, parent, db, year, names):
        super().__init__(master=parent)
        self.db = db
        self.year = year
        self.names = names
        self.title("Keep-Apart Pairs")
        self.grab_set()
        self.lift()

        hdr = ttk.Frame(self, bootstyle=WARNING)
        hdr.pack(fill=X)
        ttk.Label(hdr, text="🚫 Students Who Can't Sit Together",
                  font=("Segoe UI", 12, "bold"), bootstyle=(INVERSE, WARNING)).pack(pady=10, padx=16, anchor=W)

        body = ttk.Frame(self)
        body.pack(fill=BOTH, expand=True, padx=16, pady=10)
        add = ttk.Frame(body)
        add.pack(fill=X)
        self._a = tk.StringVar()
        self._b = tk.StringVar()
        ttk.Combobox(add, textvariable=self._a, values=names, width=16, state="readonly").pack(side=LEFT)
        ttk.Label(add, text=" ✕ ").pack(side=LEFT)
        ttk.Combobox(add, textvariable=self._b, values=names, width=16, state="readonly").pack(side=LEFT)
        ttk.Button(add, text="Add", bootstyle=SUCCESS, command=self._add).pack(side=LEFT, padx=6)

        # exportselection=False everywhere a list shares a window with a box
        # you type in: otherwise the list loses its highlight to the box and
        # "Remove Selected" quietly removes nothing.
        self._list = tk.Listbox(body, height=8, exportselection=False)
        self._list.pack(fill=BOTH, expand=True, pady=(8, 4))
        ttk.Button(body, text="Remove Selected", bootstyle=(DANGER, OUTLINE),
                   command=self._remove).pack(anchor=W)

        ttk.Button(self, text="Close", bootstyle=(SECONDARY, OUTLINE),
                   command=self.destroy).pack(side=RIGHT, padx=16, pady=(0, 12))
        self._fill()
        from ui.theme import fit_window
        fit_window(self, 460, 380)

    def _fill(self):
        self._list.delete(0, END)
        self._rows = list(self.db.get_seating_conflicts(self.year))
        for c in self._rows:
            self._list.insert(END, f"{c['name_a']}  ✕  {c['name_b']}")

    def _add(self):
        a, b = self._a.get().strip(), self._b.get().strip()
        if a and b and a != b:
            self.db.add_seating_conflict(self.year, a, b)
            self._a.set(""); self._b.set(""); self._fill()

    def _remove(self):
        sel = self._list.curselection()
        if sel:
            self.db.delete_seating_conflict(self._rows[sel[0]]["id"])
            self._fill()


class _PinsDialog(ttk.Toplevel):
    def __init__(self, parent, db, year, names):
        super().__init__(master=parent)
        self.db = db
        self.year = year
        self.names = names
        self.title("Special Accommodations")
        self.grab_set()
        self.lift()

        hdr = ttk.Frame(self, bootstyle=WARNING)
        hdr.pack(fill=X)
        ttk.Label(hdr, text="♿ Special Accommodations",
                  font=("Segoe UI", 12, "bold"), bootstyle=(INVERSE, WARNING)).pack(pady=10, padx=16, anchor=W)

        body = ttk.Frame(self)
        body.pack(fill=BOTH, expand=True, padx=16, pady=10)
        add = ttk.Frame(body)
        add.pack(fill=X)
        self._student = tk.StringVar()
        ttk.Combobox(add, textvariable=self._student, values=names, width=15, state="readonly").pack(side=LEFT)
        ttk.Label(add, text="row:").pack(side=LEFT, padx=(6, 1))
        self._pref = tk.StringVar(value="none")
        ttk.Combobox(add, textvariable=self._pref, values=["none", "front", "back", "edge"],
                     width=6, state="readonly").pack(side=LEFT)
        ttk.Label(add, text="empty beside:").pack(side=LEFT, padx=(6, 1))
        self._buffer = tk.StringVar(value="0")
        ttk.Combobox(add, textvariable=self._buffer, values=["0", "1", "2"],
                     width=3, state="readonly").pack(side=LEFT)
        ttk.Button(add, text="Set", bootstyle=SUCCESS, command=self._set).pack(side=LEFT, padx=(6, 0))

        note_row = ttk.Frame(body)
        note_row.pack(fill=X, pady=(4, 0))
        ttk.Label(note_row, text="Note:").pack(side=LEFT)
        self._note = tk.StringVar()
        ttk.Entry(note_row, textvariable=self._note, width=34).pack(side=LEFT, padx=(4, 0))

        ttk.Label(body, text="Row: front = first row, back = last row, edge = outside end of a row.  "
                             "Empty beside = reserved seats for a 1:1 para or a buffer around a "
                             "distractible student.",
                  font=("Segoe UI", 8), foreground=muted_fg(), wraplength=460,
                  justify=LEFT).pack(anchor=W, pady=(4, 0))

        self._list = tk.Listbox(body, height=8, exportselection=False)
        self._list.pack(fill=BOTH, expand=True, pady=(8, 4))
        ttk.Button(body, text="Remove Selected", bootstyle=(DANGER, OUTLINE),
                   command=self._remove).pack(anchor=W)

        ttk.Button(self, text="Close", bootstyle=(SECONDARY, OUTLINE),
                   command=self.destroy).pack(side=RIGHT, padx=16, pady=(0, 12))
        self._fill()
        from ui.theme import fit_window
        fit_window(self, 560, 400)

    def _buffer_of(self, p):
        try:
            return int(p["buffer"] or 0)
        except (KeyError, TypeError, IndexError):
            return 0

    def _fill(self):
        self._list.delete(0, END)
        self._rows = list(self.db.get_seating_pins(self.year))
        for p in self._rows:
            bits = []
            if p["pref"] and p["pref"] != "none":
                bits.append(p["pref"])
            b = self._buffer_of(p)
            if b:
                bits.append(f"{b} empty seat{'s' if b > 1 else ''} beside")
            if p["note"]:
                bits.append(p["note"])
            self._list.insert(END, f"{p['student_name']}: {', '.join(bits) or '—'}")

    def _set(self):
        name = self._student.get().strip()
        if not name:
            return
        pref = self._pref.get()
        try:
            buf = int(self._buffer.get())
        except ValueError:
            buf = 0
        if pref == "none" and buf == 0 and not self._note.get().strip():
            self.db.clear_seating_pin(self.year, name)
        else:
            self.db.set_seating_pin(self.year, name, pref, self._note.get().strip(), buffer=buf)
        self._note.set("")
        self._buffer.set("0")
        self._fill()

    def _remove(self):
        sel = self._list.curselection()
        if sel:
            self.db.clear_seating_pin(self.year, self._rows[sel[0]]["student_name"])
            self._fill()


class _InstrumentDialog(ttk.Toplevel):
    """Per-student instrument override for this chart (for kids who play more
    than one and need a specific instrument for a particular concert)."""

    def __init__(self, parent, roster, overrides, options):
        super().__init__(master=parent)
        self.result = None
        self._roster = roster
        self._overrides = dict(overrides or {})
        self._options = options
        self.title("Adjust Instruments")
        self.grab_set()
        self.lift()

        hdr = ttk.Frame(self, bootstyle=PRIMARY)
        hdr.pack(fill=X)
        ttk.Label(hdr, text="🎺 Instrument per student (this chart)",
                  font=("Segoe UI", 12, "bold"), bootstyle=(INVERSE, PRIMARY)).pack(
            pady=10, padx=16, anchor=W)
        ttk.Label(self, text="Blank = use the student's primary/secondary as set by the toggle.",
                  font=("Segoe UI", 8), foreground=muted_fg()).pack(anchor=W, padx=16, pady=(6, 0))

        # Scrollable list of students with an editable instrument combobox.
        canvas = tk.Canvas(self, highlightthickness=0, height=360)
        sb = ttk.Scrollbar(self, orient=VERTICAL, command=canvas.yview)
        canvas.configure(yscrollcommand=sb.set)
        sb.pack(side=RIGHT, fill=Y)
        canvas.pack(fill=BOTH, expand=True, padx=(16, 0), pady=8)
        inner = ttk.Frame(canvas)
        cw = canvas.create_window((0, 0), window=inner, anchor=NW)
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfig(cw, width=e.width))
        from ui.theme import wheel_scrolls
        wheel_scrolls(canvas)

        self._vars = {}
        for s in sorted(roster, key=lambda x: (x["last"].lower(), x["name"].lower())):
            row = ttk.Frame(inner)
            row.pack(fill=X, pady=1)
            base = s.get("primary") or ""
            sec = s.get("secondary") or ""
            hint = base + (f" / {sec}" if sec else "")
            ttk.Label(row, text=s["name"], width=16, anchor=W).pack(side=LEFT)
            ttk.Label(row, text=hint or "—", width=18, anchor=W,
                      foreground=muted_fg(), font=("Segoe UI", 8)).pack(side=LEFT)
            var = tk.StringVar(value=self._overrides.get(str(s["id"]), ""))
            self._vars[str(s["id"])] = var
            ttk.Combobox(row, textvariable=var, values=[""] + list(options),
                         width=16).pack(side=LEFT, padx=(4, 8))

        btn = ttk.Frame(self)
        btn.pack(fill=X, padx=16, pady=12)
        ttk.Button(btn, text="Cancel", bootstyle=(SECONDARY, OUTLINE),
                   command=self.destroy).pack(side=RIGHT, padx=4)
        ttk.Button(btn, text="Apply", bootstyle=SUCCESS, command=self._ok).pack(side=RIGHT, padx=4)

        from ui.theme import fit_window
        fit_window(self, 520, 520)

    def _ok(self):
        out = {}
        for sid, var in self._vars.items():
            val = var.get().strip()
            if val:
                out[sid] = val
        self.result = out
        self.destroy()


_SORT_WORDS = {
    "alphabetical_first": "alpha by first name",
    "alphabetical": "alpha by last name",
    "small_groups": "small groups",
    "sections": "by section",
}


def _chart_label(c):
    """One line describing a saved chart: what it is for, how it was sorted,
    and when it was saved."""
    name = (c["name"] or "Untitled Chart").strip()
    bits = []
    try:
        cfg = json.loads(c["config_json"] or "{}")
    except Exception:
        cfg = {}
    try:
        import class_registry as cr
        groups = cfg.get("groups") or []
        classes = []
        for g in groups:
            lab = cr.short_class_label(g.get("ensemble") or "")
            per = g.get("period", "all")
            if per not in ("all", "", None):
                lab += f" P{per}"
            if lab and lab not in classes:
                classes.append(lab)
        if classes:
            bits.append(", ".join(classes))
    except Exception:
        pass
    word = _SORT_WORDS.get(cfg.get("sort_mode") or "")
    if word:
        bits.append(word)
    when = (c["updated_at"] or c["created_at"] or "")[:10] if (
        "updated_at" in c.keys() or "created_at" in c.keys()) else ""
    if when:
        bits.append(when)
    return f"{name}   ({' · '.join(bits)})" if bits else name


class _LoadDialog(ttk.Toplevel):
    def __init__(self, parent, charts):
        super().__init__(master=parent)
        self.action = None
        self.chart_id = None
        self._charts = charts
        self.title("Load Chart")
        self.grab_set()
        self.lift()
        ttk.Label(self, text="Saved seating charts", font=("Segoe UI", 12, "bold"),
                  bootstyle=PRIMARY).pack(anchor=W, padx=16, pady=(12, 6))
        self._list = tk.Listbox(self, height=10, width=40, font=("Segoe UI", 10))
        self._list.pack(fill=BOTH, expand=True, padx=16)
        for c in charts:
            self._list.insert(END, _chart_label(c))
        self._list.bind("<Double-1>", lambda e: self._do("load"))
        btn = ttk.Frame(self)
        btn.pack(fill=X, padx=16, pady=12)
        ttk.Button(btn, text="Close", bootstyle=(SECONDARY, OUTLINE),
                   command=self.destroy).pack(side=RIGHT, padx=4)
        ttk.Button(btn, text="Load", bootstyle=SUCCESS,
                   command=lambda: self._do("load")).pack(side=RIGHT, padx=4)
        ttk.Button(btn, text="Delete", bootstyle=(DANGER, OUTLINE),
                   command=lambda: self._do("delete")).pack(side=LEFT, padx=4)
        from ui.theme import fit_window
        fit_window(self, 380, 380)

    def _do(self, action):
        sel = self._list.curselection()
        if not sel:
            return
        self.action = action
        self.chart_id = self._charts[sel[0]]["id"]
        self.destroy()


class _ShufflePrompt(ttk.Toplevel):
    """The four kinds of shuffle, which are four different questions.

    Each stands alone.  "Shuffle within sections" shuffles inside every section
    wherever that section currently sits -- the default concert layout, a zone
    set by hand, or one a section shuffle landed on; it never needs another
    shuffle run first.  That is also what lets the two chain: shuffle the
    sections into new parts of the room, then shuffle within them, and you get
    an arrangement nobody has sat in before.
    """

    def __init__(self, parent, on_all, on_members, on_sections, on_groups=None,
                 on_clear_setup=None, has_setup=False):
        super().__init__(master=parent)
        self.title("Shuffle")
        self.grab_set()
        self.lift()
        ttk.Label(self, text="\U0001f500  Shuffle", font=("Segoe UI", 13, "bold"),
                  bootstyle=PRIMARY).pack(anchor=W, padx=16, pady=(14, 4))
        ttk.Label(self, text="What would you like to shuffle?",
                  font=("Segoe UI", 10)).pack(anchor=W, padx=16)
        body = ttk.Frame(self)
        body.pack(fill=BOTH, expand=True, padx=16, pady=10)

        self._clear = tk.BooleanVar(value=False)

        def run(cb):
            if self._clear.get() and on_clear_setup:
                on_clear_setup()
            cb()
            self.destroy()

        def make(text, desc, cb):
            f = ttk.Frame(body)
            f.pack(fill=X, pady=4)
            ttk.Button(f, text=text, bootstyle=SUCCESS, width=26,
                       command=lambda: run(cb)).pack(side=LEFT, anchor=N)
            ttk.Label(f, text=desc, font=("Segoe UI", 9), wraplength=300,
                      justify=LEFT).pack(side=LEFT, padx=8)

        make("Shuffle everyone",
             "A brand new seat and new neighbours for every student, every "
             "click. Keep-apart pairs and accommodations are still obeyed.",
             on_all)
        make("Shuffle section placement",
             "Move whole sections to different parts of the room, at random. "
             "The people inside each section stay in their order.",
             on_sections)
        make("Shuffle within sections",
             "Change who sits by whom INSIDE each section, leaving every "
             "section exactly where it is — wherever that is. Use it on "
             "its own, or after the one above to re-mix the people without "
             "disturbing the room you just made.",
             on_members)
        if on_groups is not None:
            make("Shuffle into 2s and 3s",
                 "Break the band into pairs of the same part (a three only "
                 "where a section is odd), spread around the room so no "
                 "section re-forms. A section of one buddies up with the "
                 "nearest sound \u2014 a lone bassoon with a lone tuba.",
                 on_groups)

        if has_setup:
            ttk.Separator(body).pack(fill=X, pady=(8, 4))
            ttk.Checkbutton(body, text="Start from standard concert seating "
                                       "(drop the zones first)",
                            variable=self._clear, bootstyle=WARNING).pack(anchor=W)
            ttk.Label(body, text="Otherwise a section with a zone stays in it "
                                 "and everything else moves around it.  There "
                                 "is a \u201cStandard concert seating\u201d "
                                 "button in Configuration too, if that is all "
                                 "you want.",
                      font=("Segoe UI", 8), foreground=muted_fg(),
                      wraplength=430, justify=LEFT).pack(anchor=W, pady=(2, 0))

        ttk.Button(self, text="Cancel", bootstyle=(SECONDARY, OUTLINE),
                   command=self.destroy).pack(side=RIGHT, padx=16, pady=(0, 12))
        from ui.theme import fit_window
        fit_window(self, 620, 480 if has_setup else 420)



class _GroupDialog(ttk.Toplevel):
    """Pick ensemble × class-period combinations (multi-select for concerts),
    plus optional add-ins from another ensemble."""

    def __init__(self, parent, ensemble_periods, current, extra,
                 diagnostic=""):
        super().__init__(master=parent)
        self.result = None
        self._ep = ensemble_periods
        cur = {(g.get("ensemble"), str(g.get("period", "all"))) for g in (current or [])}
        self.title("Choose Group")
        self.grab_set()
        self.lift()

        hdr = ttk.Frame(self, bootstyle=PRIMARY)
        hdr.pack(fill=X)
        ttk.Label(hdr, text="Choose Group", font=("Segoe UI", 12, "bold"),
                  bootstyle=(INVERSE, PRIMARY)).pack(pady=10, padx=16, anchor=W)

        btn = ttk.Frame(self)
        btn.pack(side=BOTTOM, fill=X, padx=16, pady=12)
        ttk.Button(btn, text="Cancel", bootstyle=(SECONDARY, OUTLINE),
                   command=self.destroy).pack(side=RIGHT, padx=4)
        ttk.Button(btn, text="OK", bootstyle=SUCCESS, command=self._ok).pack(side=RIGHT, padx=4)

        body = ttk.Frame(self)
        body.pack(fill=BOTH, expand=True, padx=16, pady=10)
        ttk.Label(body, text="Check a whole ensemble, or specific class periods. "
                             "Check several to combine for a concert.",
                  font=("Segoe UI", 9), wraplength=340, justify=LEFT).pack(anchor=W)

        self._all_vars = {}
        self._period_vars = {}
        if not ensemble_periods:
            # An empty picker used to say only "none found", which gives the
            # teacher nothing to act on.  Say which year was searched and how
            # many students are in it — that's what tells them whether the
            # problem is the year, the import, or the class names.
            ttk.Label(body, text="No classes with students found.",
                      font=("Segoe UI", 9, "bold"), bootstyle=WARNING,
                      wraplength=340, justify=LEFT).pack(anchor=W, pady=(8, 2))
            if diagnostic:
                ttk.Label(body, text=diagnostic, font=("Segoe UI", 8),
                          foreground=muted_fg(), wraplength=340,
                          justify=LEFT).pack(anchor=W)
        import class_registry as cr
        display = cr.display_map(list(ensemble_periods))
        for e, periods in ensemble_periods.items():
            disp = display.get(e, e)
            self._period_vars[e] = {}
            if len(periods) <= 1:
                # Meets all together, all the time — one box is enough.
                checked = (e, "all") in cur or any((e, p) in cur for p in periods)
                av = tk.BooleanVar(value=checked)
                self._all_vars[e] = av
                ttk.Checkbutton(body, text=disp, variable=av,
                                bootstyle=INFO).pack(anchor=W, pady=(8, 0))
            else:
                ef = ttk.Labelframe(body, text=disp, padding=6)
                ef.pack(fill=X, pady=(8, 0))
                av = tk.BooleanVar(value=(e, "all") in cur)
                self._all_vars[e] = av
                ttk.Checkbutton(ef, text="All periods", variable=av,
                                bootstyle=INFO).pack(anchor=W)
                prow = ttk.Frame(ef)
                prow.pack(fill=X)
                for p in periods:
                    pv = tk.BooleanVar(value=(e, p) in cur)
                    self._period_vars[e][p] = pv
                    ttk.Checkbutton(prow, text=f"Period {p}", variable=pv).pack(side=LEFT, padx=(0, 10))

        self._extra_on = tk.BooleanVar(value=bool(extra))
        ttk.Checkbutton(body, text="Add students from another ensemble",
                        variable=self._extra_on, bootstyle=INFO,
                        command=self._toggle_extra).pack(anchor=W, pady=(12, 0))
        self._extra_frame = ttk.Frame(body)
        ttk.Label(self._extra_frame, text="One per line — “Name” or “Name, Instrument”:",
                  font=("Segoe UI", 8), foreground=muted_fg()).pack(anchor=W)
        self._extra_text = tk.Text(self._extra_frame, height=4, width=36, relief="solid", bd=1)
        self._extra_text.pack(fill=X)
        if extra:
            self._extra_text.insert("1.0", "\n".join(
                (f"{e.get('name')}, {e.get('instrument')}" if e.get("instrument") else e.get("name", ""))
                for e in extra))
        self._toggle_extra()

        self.resizable(True, True)
        from ui.theme import fit_window
        fit_window(self, 400, 620)

    def _toggle_extra(self):
        if self._extra_on.get():
            self._extra_frame.pack(fill=X, pady=(4, 0))
        else:
            self._extra_frame.pack_forget()

    def _ok(self):
        groups = []
        for e in self._ep:
            if self._all_vars[e].get():
                groups.append({"ensemble": e, "period": "all"})
            else:
                for p, v in self._period_vars[e].items():
                    if v.get():
                        groups.append({"ensemble": e, "period": p})
        extra = []
        if self._extra_on.get():
            for line in self._extra_text.get("1.0", "end").splitlines():
                line = line.strip()
                if not line:
                    continue
                if "," in line:
                    nm, inst = line.split(",", 1)
                    extra.append({"name": nm.strip(), "instrument": inst.strip()})
                else:
                    extra.append({"name": line, "instrument": ""})
        self.result = {"groups": groups, "extra": extra}
        self.destroy()


class _ConfigurationDialog(ttk.Toplevel):
    """Everything about the CHART, in one window, in two columns.

    This was three windows: "Set Up" (view, rows, colors), "Concert Setup"
    (section order and row zones) and half of "Student Set Up" (names).  Three
    buttons with near-identical names sat within an inch of each other and
    nothing said which was which.

    Two columns rather than one long scroll, because the concert seating was
    below the fold in a single column and a teacher who did not think to scroll
    concluded it had been taken away.  Nothing here is worth hiding.

    What is offered depends on the class being seated.  A strings class is not
    shown 'keep percussion in a back row' -- it has no percussion section, and
    an option that cannot apply is worse than a missing one.
    """

    def __init__(self, parent, cfg, program, level, sections=None,
                 jazz=False):
        super().__init__(master=parent)
        self.result = None
        self._program = program
        self._level = level
        self._jazz = bool(jazz)
        self.title("Configuration")
        self.grab_set()
        self.lift()

        hdr = ttk.Frame(self, bootstyle=PRIMARY)
        hdr.pack(fill=X)
        ttk.Label(hdr, text="⚙  Configuration", font=("Segoe UI", 12, "bold"),
                  bootstyle=(INVERSE, PRIMARY)).pack(pady=10, padx=16, anchor=W)

        btn = ttk.Frame(self)
        btn.pack(side=BOTTOM, fill=X, padx=16, pady=12)
        ttk.Button(btn, text="Cancel", bootstyle=(SECONDARY, OUTLINE),
                   command=self.destroy).pack(side=RIGHT, padx=4)
        ttk.Button(btn, text="Apply", bootstyle=SUCCESS,
                   command=self._ok).pack(side=RIGHT, padx=4)

        cols = ttk.Frame(self)
        cols.pack(fill=BOTH, expand=True, padx=16, pady=(10, 0))
        left = ttk.Frame(cols)
        left.pack(side=LEFT, fill=BOTH, expand=True, anchor=N)
        ttk.Separator(cols, orient=VERTICAL).pack(side=LEFT, fill=Y, padx=14)
        right = ttk.Frame(cols)
        right.pack(side=LEFT, fill=BOTH, expand=True, anchor=N)

        def head(parent, t, top=12):
            ttk.Label(parent, text=t, font=("Segoe UI", 10, "bold")).pack(
                anchor=W, pady=(top, 2))

        # -- LEFT: how the chart looks -----------------------------------
        head(left, "Layout", top=0)
        self._view = tk.StringVar(value=cfg.get("view", "rows"))
        vf = ttk.Frame(left); vf.pack(fill=X)
        ttk.Radiobutton(vf, text="Rows", value="rows",
                        variable=self._view).pack(side=LEFT)
        ttk.Radiobutton(vf, text="Arcs", value="arcs",
                        variable=self._view).pack(side=LEFT, padx=(12, 0))

        ttk.Label(left, text="Front of the room is",
                  font=("Segoe UI", 9)).pack(anchor=W, pady=(8, 0))
        self._front = tk.StringVar(value="bottom" if cfg.get("flip") else "top")
        ff = ttk.Frame(left); ff.pack(fill=X)
        ttk.Radiobutton(ff, text="Top", value="top",
                        variable=self._front).pack(side=LEFT)
        ttk.Radiobutton(ff, text="Bottom", value="bottom",
                        variable=self._front).pack(side=LEFT, padx=(12, 0))

        ttk.Label(left, text="Seats in each row (front → back)",
                  font=("Segoe UI", 9)).pack(anchor=W, pady=(8, 0))
        ttk.Label(left, text="Leave a box blank to remove that row.",
                  font=("Segoe UI", 8), foreground=muted_fg()).pack(anchor=W)
        caps = sc.parse_row_caps(cfg.get("row_caps") or "8")
        self._rows = []
        rowsf = ttk.Frame(left); rowsf.pack(fill=X, pady=(2, 0))
        # Two per line: six stacked boxes were most of the window's height.
        line = None
        for i in range(6):
            if i % 2 == 0:
                line = ttk.Frame(rowsf); line.pack(fill=X, pady=1)
            ttk.Label(line, text="Row %d:" % (i + 1), width=7).pack(side=LEFT)
            v = tk.StringVar(value=str(caps[i]) if i < len(caps) else "")
            self._rows.append(v)
            ttk.Entry(line, textvariable=v, width=5).pack(side=LEFT, padx=(0, 12))

        head(left, "Colors and names")
        self._color = tk.StringVar(value=cfg.get("color_mode", "none"))
        cf = ttk.Frame(left); cf.pack(fill=X)
        ttk.Radiobutton(cf, text="By row", value="row",
                        variable=self._color).pack(side=LEFT)
        ttk.Radiobutton(cf, text="By section", value="section",
                        variable=self._color).pack(side=LEFT, padx=(12, 0))
        ttk.Radiobutton(cf, text="None", value="none",
                        variable=self._color).pack(side=LEFT, padx=(12, 0))

        self._showinst = tk.BooleanVar(value=cfg.get("show_instrument", True))
        ttk.Checkbutton(left, text="Show instrument under each name",
                        variable=self._showinst,
                        bootstyle=INFO).pack(anchor=W, pady=(6, 0))
        self._name_display = tk.StringVar(value=cfg.get("name_display", "first"))
        for val, txt in [
                ("first", "First name only (last initial only if two share it)"),
                ("last_initial", "Show all last-name initials"),
                ("last_full", "Show full last names")]:
            ttk.Radiobutton(left, text=txt, value=val,
                            variable=self._name_display).pack(anchor=W)

        head(left, "Section placement")
        self._close = tk.BooleanVar(value=cfg.get("close_gaps", True))
        ttk.Checkbutton(left, text="No empty chairs inside the ensemble",
                        variable=self._close, bootstyle=INFO).pack(anchor=W)
        ttk.Label(left, text="Closes up gaps between sections and leaves the "
                             "spare chairs at the outside ends and the back.",
                  font=("Segoe UI", 8),
                  foreground=muted_fg()).pack(anchor=W, pady=(0, 4))
        self._perc = tk.BooleanVar(value=cfg.get("separate_percussion", True))
        self._tuba = tk.BooleanVar(value=cfg.get("center_tuba", True))
        self._bass = tk.BooleanVar(value=cfg.get("bass_corner", True))
        self._bass_side = tk.StringVar(value=cfg.get("bass_corner_side", "right"))
        self._parts = tk.BooleanVar(value=cfg.get("numbered_parts", False))
        self._piano = tk.BooleanVar(value=cfg.get("piano", False))

        if program == "band":
            ttk.Checkbutton(left, text="Keep percussion in a back row",
                            variable=self._perc, bootstyle=INFO).pack(anchor=W)
            ttk.Checkbutton(left, text="Keep tuba in the middle of the back row",
                            variable=self._tuba, bootstyle=INFO).pack(anchor=W)
        elif program == "orchestra":
            bf = ttk.Frame(left); bf.pack(fill=X)
            ttk.Checkbutton(bf, text="Keep string basses in the back corner",
                            variable=self._bass, bootstyle=INFO).pack(side=LEFT)
            ttk.Combobox(bf, textvariable=self._bass_side, width=6,
                         state="readonly",
                         values=["right", "left"]).pack(side=LEFT, padx=(8, 0))
            ttk.Label(left, text="Which corner, as the audience sees it. "
                                 "Right is the usual one.",
                      font=("Segoe UI", 8),
                      foreground=muted_fg()).pack(anchor=W)
            if level != "elementary":
                ttk.Checkbutton(left, text="Expand to Violin 1 / Violin 2",
                                variable=self._parts,
                                bootstyle=INFO).pack(anchor=W, pady=(6, 0))
            ttk.Checkbutton(left, text="This group has a piano",
                            variable=self._piano, bootstyle=INFO).pack(anchor=W)
        else:
            ttk.Label(left, text="A choir seats by voice part; there are no "
                                 "extra placement rules.",
                      font=("Segoe UI", 8),
                      foreground=muted_fg()).pack(anchor=W)

        # -- RIGHT: concert seating --------------------------------------
        head(right, "Jazz seating" if self._jazz else "Concert seating", top=0)
        self._sections = list(sections or [])
        # {section: {(row, slice)}} -- see sc.zone_cells.  Charts saved with
        # the nine numbered zones read as the same seats they always were.
        n_now = len(caps)
        self._zones = {
            i: set(sc.zone_cells((cfg.get("section_zones") or {}).get(i), n_now))
            for i in self._sections}
        self._last_sel = None
        self._touched = False
        self._cleared = False

        self._zone_legend(right)

        if not self._sections:
            ttk.Label(right, text="Choose a group first, and the sections in it "
                                  "appear here to place.",
                      font=("Segoe UI", 9), foreground=muted_fg(),
                      wraplength=300, justify=LEFT).pack(anchor=W, pady=(8, 0))
            self._list = None
        else:
            ttk.Label(right, text=(
                          "1. Click a section below.   2. Click (or drag "
                          "across) the boxes of the room it should sit in. "
                          "Sections with no boxes keep the standard big-band "
                          "rows."
                          if self._jazz else
                          "1. Click a section below.   2. Click (or drag "
                          "across) the boxes of the room it should sit in. "
                          "Sections with no boxes flow in around the others; "
                          "top of the list is seated first, nearest the "
                          "front."),
                      font=("Segoe UI", 8), foreground=muted_fg(),
                      wraplength=330, justify=LEFT).pack(anchor=W, pady=(6, 2))
            sec = ttk.Frame(right); sec.pack(fill=BOTH, expand=True)
            # exportselection=False: with Tk's default the list DROPS its
            # selection the moment a box beside it takes focus, which is why
            # setting a zone used to do nothing at all.
            self._list = tk.Listbox(sec, height=7, activestyle="dotbox",
                                    exportselection=False, width=34)
            self._list.pack(side=LEFT, fill=BOTH, expand=True)
            self._list.bind("<<ListboxSelect>>", lambda e: self._on_select())
            side = ttk.Frame(sec); side.pack(side=LEFT, fill=Y, padx=(8, 0))
            ttk.Button(side, text="▲ Up", bootstyle=(SECONDARY, OUTLINE),
                       command=lambda: self._move(-1)).pack(fill=X, pady=2)
            ttk.Button(side, text="▼ Down", bootstyle=(SECONDARY, OUTLINE),
                       command=lambda: self._move(1)).pack(fill=X, pady=2)
            ttk.Button(side, text="Clear boxes", bootstyle=(SECONDARY, OUTLINE),
                       command=self._clear_zone).pack(fill=X, pady=(10, 0))
            ttk.Button(right, text="\u21ba  Standard %s seating"
                                   % ("jazz" if self._jazz else "concert"),
                       bootstyle=(INFO, OUTLINE),
                       command=self._clear_placement).pack(anchor=W, pady=(8, 2))
            ttk.Label(right, text=("Removes every zone, so the standard "
                                   "big-band rows apply again."
                                   if self._jazz else
                                   "Puts every section back in normal concert "
                                   "order, front to back, and removes the zones "
                                   "above."),
                      font=("Segoe UI", 8), foreground=muted_fg(),
                      wraplength=300, justify=LEFT).pack(anchor=W)
            self._refresh_list(0)
        for v in self._rows:
            v.trace_add("write", lambda *_a: self._draw_zone_grid())
        self._draw_zone_grid()

        from ui.theme import fit_window
        fit_window(self, 920, 560)

    # The room, drawn: one band per row of the chart, six boxes across.  A
    # section's place is set by clicking the boxes themselves.  These were
    # nine numbered toggle buttons, which the theme drew in pale gray on gray
    # until one was pressed -- they read as switched off, and the whole tool
    # as having lost its buttons.

    _CELL_W, _CELL_H, _GRID_LEFT, _GRID_TOP = 50, 26, 52, 20
    _SEL, _SEL_EDGE, _USED = "#1a73e8", "#0d47a1", "#dbe9fb"

    def _zone_legend(self, parent):
        box = ttk.Labelframe(parent, text=" Where each section sits ", padding=8)
        box.pack(fill=X)
        ttk.Label(box, text="The room as the audience sees it, front at the "
                            "top. Each band is a row of the chart.",
                  font=("Segoe UI", 8), foreground=muted_fg(),
                  wraplength=330, justify=LEFT).pack(anchor=W, pady=(0, 4))
        self._zc = tk.Canvas(
            box, highlightthickness=0, background="#ffffff",
            width=self._GRID_LEFT + sc.ZONE_SLICES * self._CELL_W + 4,
            height=self._GRID_TOP + sc.MAX_ROWS * self._CELL_H + 4)
        self._zc.pack(anchor=W)
        self._zc.bind("<ButtonPress-1>", self._zone_press)
        self._zc.bind("<B1-Motion>", self._zone_drag)
        self._zc.bind("<Motion>", self._zone_hover)
        self._zc.bind("<Leave>", lambda e: self._zc.delete("hover"))
        self._zone_paint = None

    @staticmethod
    def _short(inst):
        words = (inst or "").replace("/", " ").split()
        if len(words) > 1:
            return "".join(w[0] for w in words[:3]).upper()
        return (inst or "")[:3]

    def _zone_cell_at(self, x, y):
        k = int((x - self._GRID_LEFT) // self._CELL_W)
        r = int((y - self._GRID_TOP) // self._CELL_H)
        if 0 <= k < sc.ZONE_SLICES and 0 <= r < self._n_rows():
            return r, k
        return None

    def _cells_now(self, inst):
        """A section's boxes, pulled into the rows the room has right now."""
        n = self._n_rows()
        return {(min(r, n - 1), k) for r, k in (self._zones.get(inst) or ())}

    def _draw_zone_grid(self):
        zc = getattr(self, "_zc", None)
        if zc is None:
            return
        zc.delete("all")
        n = self._n_rows()
        W, H, L, T = self._CELL_W, self._CELL_H, self._GRID_LEFT, self._GRID_TOP
        for i, t in enumerate(("stage right", "center", "stage left")):
            zc.create_text(L + (2 * i + 1) * W, T - 10, text=t,
                           font=("Segoe UI", 8), fill="#555555")
        i = self._selected() if self._list is not None else None
        current = self._sections[i] if i is not None else None
        mine = self._cells_now(current) if current else set()
        others = {}
        for inst in self._sections:
            if inst == current:
                continue
            for cell in self._cells_now(inst):
                others.setdefault(cell, []).append(self._short(inst))
        for r in range(n):
            zc.create_text(L - 6, T + r * H + H / 2, text="Row %d" % (r + 1),
                           anchor="e", font=("Segoe UI", 8, "bold"),
                           fill="#333333")
            for k in range(sc.ZONE_SLICES):
                x0, y0 = L + k * W, T + r * H
                names = others.get((r, k), [])
                if (r, k) in mine:
                    fill, edge, ink = self._SEL, self._SEL_EDGE, "#ffffff"
                    label = "✓ " + self._short(current)
                else:
                    fill = self._USED if names else "#ffffff"
                    edge, ink = "#5f6b7a", "#1f3a5f"
                    label = " ".join(names[:2]) + (
                        " +%d" % (len(names) - 2) if len(names) > 2 else "")
                zc.create_rectangle(x0 + 1, y0 + 1, x0 + W - 1, y0 + H - 1,
                                    fill=fill, outline=edge, width=1)
                if label:
                    zc.create_text(x0 + W / 2, y0 + H / 2, text=label, fill=ink,
                                   font=("Segoe UI", 7, "bold"
                                         if (r, k) in mine else "normal"))
        # The room is split down the middle and into thirds, faintly.
        for k in (2, 4):
            zc.create_line(L + k * W, T, L + k * W, T + n * H,
                           fill="#5f6b7a", width=2)

    def _zone_hover(self, event):
        self._zc.delete("hover")
        cell = self._zone_cell_at(event.x, event.y)
        self._zc.config(cursor="hand2" if cell else "")
        if cell:
            r, k = cell
            x0 = self._GRID_LEFT + k * self._CELL_W
            y0 = self._GRID_TOP + r * self._CELL_H
            self._zc.create_rectangle(
                x0 + 1, y0 + 1, x0 + self._CELL_W - 1, y0 + self._CELL_H - 1,
                outline=self._SEL, width=3, tags="hover")

    def _zone_press(self, event):
        self._zone_paint = None
        cell = self._zone_cell_at(event.x, event.y)
        if cell is None:
            return
        i = self._selected() if self._list is not None else None
        if i is None:
            return self._need_selection()
        inst = self._sections[i]
        self._zones[inst] = self._cells_now(inst)
        # The first box decides what the drag does: starting on an empty box
        # adds every box crossed, starting on a filled one takes them away.
        self._zone_paint = cell not in self._zones[inst]
        self._zone_apply(inst, cell, i)

    def _zone_drag(self, event):
        if self._zone_paint is None:
            return
        cell = self._zone_cell_at(event.x, event.y)
        i = self._selected()
        if cell is None or i is None:
            return
        self._zone_apply(self._sections[i], cell, i)

    def _zone_apply(self, inst, cell, i):
        cells = self._zones.setdefault(inst, set())
        if self._zone_paint == (cell in cells):
            return
        if self._zone_paint:
            cells.add(cell)
        else:
            cells.discard(cell)
        self._mark()
        self._refresh_list(i)

    @staticmethod
    def _zone_words(cells):
        """A section's boxes in a few words, for the list."""
        if not cells:
            return ""
        rows = sorted({r + 1 for r, _k in cells})
        runs, start, prev = [], rows[0], rows[0]
        for r in rows[1:] + [None]:
            if r is not None and r == prev + 1:
                prev = r
                continue
            runs.append(str(start) if start == prev else "%d-%d" % (start, prev))
            start = prev = r
        where = ("row " if len(rows) == 1 else "rows ") + ", ".join(runs)
        per_row = {}
        for r, k in cells:
            per_row.setdefault(r, set()).add(k)
        shapes = {frozenset(v) for v in per_row.values()}
        names = {frozenset({0, 1}): "stage right", frozenset({2, 3}): "center",
                 frozenset({4, 5}): "stage left", frozenset({0}): "far stage right",
                 frozenset({5}): "far stage left",
                 frozenset({0, 1, 2}): "stage right half",
                 frozenset({3, 4, 5}): "stage left half",
                 frozenset(range(6)): "all the way across"}
        if len(shapes) == 1 and next(iter(shapes)) in names:
            return "%s, %s" % (where, names[next(iter(shapes))])
        return "%s, %d box%s" % (where, len(cells), "" if len(cells) == 1 else "es")

    # -- section list helpers --------------------------------------------
    def _n_rows(self):
        """How many rows there are RIGHT NOW - read from the boxes, not from
        the config, so a zone means the layout being edited."""
        n = len([v for v in self._rows
                 if v.get().strip().isdigit() and int(v.get()) > 0])
        return n or 1

    def _selected(self):
        """The section being edited, falling back to the last one clicked: a
        listbox can lose its highlight to whatever takes focus next, and losing
        the highlight must not mean losing the click."""
        sel = self._list.curselection() if self._list else ()
        if sel:
            self._last_sel = sel[0]
            return sel[0]
        if self._last_sel is not None and self._last_sel < len(self._sections):
            return self._last_sel
        return None

    def _need_selection(self):
        Messagebox.show_info("Click a section in the list first.",
                             title="No Section Chosen", parent=self)

    def _refresh_list(self, select_idx=None):
        self._list.delete(0, END)
        for inst in self._sections:
            words = self._zone_words(self._cells_now(inst))
            self._list.insert(END, inst + ("   →  " + words if words else ""))
        self._list.selection_clear(0, END)
        if select_idx is not None and 0 <= select_idx < len(self._sections):
            self._list.selection_set(select_idx)
            self._list.activate(select_idx)
            self._list.see(select_idx)
            self._last_sel = select_idx
        self._draw_zone_grid()

    def _on_select(self):
        sel = self._list.curselection()
        if not sel:
            return
        self._last_sel = sel[0]
        self._draw_zone_grid()

    def _mark(self):
        self._touched = True
        self._cleared = False

    def _move(self, delta):
        i = self._selected()
        if i is None:
            return self._need_selection()
        j = i + delta
        if j < 0 or j >= len(self._sections):
            return
        self._sections[i], self._sections[j] = self._sections[j], self._sections[i]
        self._mark()
        self._refresh_list(j)

    def _clear_zone(self):
        i = self._selected()
        if i is None:
            return self._need_selection()
        self._zones[self._sections[i]] = set()
        self._mark()
        self._refresh_list(i)

    def _clear_placement(self):
        """Back to standard concert seating: sections in their normal
        front-to-back order and no zones on any of them."""
        if not self._jazz:
            self._sections.sort(key=lambda i: (sc.concert_rank(i), i))
        self._zones = {i: set() for i in self._sections}
        self._touched = True
        self._cleared = True
        self._refresh_list(0)

    def _ok(self):
        caps = [v.get().strip() for v in self._rows
                if v.get().strip().isdigit() and int(v.get()) > 0]
        out = {
            "view": self._view.get(),
            "flip": self._front.get() == "bottom",
            "row_caps": ",".join(caps) if caps else "8",
            "color_mode": self._color.get(),
            "show_instrument": self._showinst.get(),
            "name_display": self._name_display.get(),
            # Not offered off a band chart, so these hold what the chart already
            # had: a symphony keeps the percussion row it was given.
            "separate_percussion": self._perc.get(),
            "center_tuba": self._tuba.get(),
            "bass_corner": self._bass.get(),
            "bass_corner_side": self._bass_side.get(),
            "numbered_parts": self._parts.get(),
            "piano": self._piano.get(),
            "close_gaps": self._close.get(),
        }
        # Only write a placement if they changed one.  Opening Configuration to
        # change a color must not stamp an order on the chart: "the teacher has
        # placed sections themselves" is what switches off a program's default
        # layout, so an order nobody asked for would quietly take an orchestra's
        # violins off stage right.  Writing back one they already had is no
        # better: it reads as a placement change, and that rebuilds the seating.
        if self._list is not None and self._touched:
            if self._cleared:
                out["section_order"] = []
                out["section_zones"] = {}
            else:
                out["section_order"] = list(self._sections)
                out["section_zones"] = {
                    i: sc.cells_to_value(self._cells_now(i))
                    for i in self._sections if self._cells_now(i)}
        self.result = out
        self.destroy()



def _extract_json_object(text):
    """Parse a JSON OBJECT from an LLM reply (tolerant of code fences / prose).
    Unlike the generic extractor, this always returns the object, not an inner
    array."""
    import json
    import re
    if not text:
        return None
    t = text.strip()
    m = re.search(r"```(?:json)?\s*([\s\S]+?)```", t)
    if m:
        t = m.group(1).strip()
    try:
        v = json.loads(t)
        if isinstance(v, dict):
            return v
    except Exception:
        pass
    i, j = t.find("{"), t.rfind("}")
    if i != -1 and j != -1 and j > i:
        try:
            v = json.loads(t[i:j + 1])
            if isinstance(v, dict):
                return v
        except Exception:
            pass
    return None


_AI_SYSTEM = (
    "You are the seating assistant inside a music teacher's seating chart "
    "program (band, orchestra or choir). The teacher types a request; you "
    "answer with ONE JSON object that the program carries out on the chart. "
    "You are shown the whole chart as it stands, so you can place particular "
    "students in particular chairs, rearrange the room, and answer questions "
    "about it. Use student names EXACTLY as they appear in the chart. Output "
    "ONLY the JSON object: no markdown, no text outside it."
)

_AI_ACTIONS = """Return a JSON object. Always include "reply"; add only the other keys the request needs.

"reply": one to three plain sentences to the teacher: what you did, the answer to their question, or what you could not do and why. No em dashes.

MOVING STUDENTS (keeps everyone else exactly where they are)
"moves": [{"name": "...", "row": 2, "seat": 5}]  put a student in that chair (rows count from the front, seats from stage right, both starting at 1). Whoever was there takes the mover's old chair.
"swaps": [["A", "B"]]  two students trade chairs.
"unseat": ["A"]  take a student off the chart into the Not Seated list.
"arrangement": [["A", "B", null, "reserved"], ["C", ...]]  the WHOLE room, front row first, each row listed from seat 1; null is an empty chair. Use it when most of the room changes (for example seating one class on each side, or ordering every section by last name). List every student who should have a chair; anyone left out goes to Not Seated. The percussion row and rhythm section stay as they are unless you name those students in a row.

CHAIRS AND ROWS
"row_sizes": [9, 12, 12, 14]  chairs per row, front to back (at most 6 rows). Students keep their seats.
"add_chairs": [{"row": 3, "count": 2, "end": "right"}]  "left" is the stage right end, "right" the stage left end.
"optimize": true  fit the number of chairs and rows to the group. REBUILDS the seating.

RULES ABOUT STUDENTS (saved, and checked from then on)
"keep_apart": [["A", "B"]]      "remove_keep_apart": [["A", "B"]]
"seat_together": [["A", "B"]]
"placements": [{"name": "...", "row": "front"|"back"|"edge"|"none", "empty_beside": 0|1|2, "note": ""}]  an accommodation; "edge" is the end of a row; row "none" with 0 and no note removes it.
"check": true  flag every rule the chart breaks.
"fix_problems": true  mend them, moving as few students as possible.

WHERE SECTIONS SIT (each of these REBUILDS the seating and discards hand placement; use only when asked to arrange or move whole sections)
"group_by": "sections"|"small_groups"|"alphabetical"|"alphabetical_first"
"section_order": ["Flute", "Clarinet", ...]  every section, front to back.
"section_areas": {"Flute": {"rows": [1, 2], "slices": [1, 2]}, "Tuba": null}  a row is cut into 6 slices across: 1-2 stage right, 3-4 center, 5-6 stage left. Leave "slices" out for the whole row. null removes a section's area.
"shuffle": "everyone"|"sections"|"within_sections"|"small_groups"

HOW IT IS DRAWN (nobody moves)
"view": "rows"|"arcs"     "front": "top"|"bottom"
"colors": "row"|"section"|"none"     "names": "first"|"last_initial"|"last_full"     "show_instrument": true|false

OTHER
"split_by_class": true  open the tool that makes one chart per class from this combined chart.

If the request is only a question, answer in "reply" and change nothing. If you cannot tell which student is meant, ask in "reply" and change nothing. Prefer "moves" and "swaps" over rebuilding."""


def _ai_user_prompt(context, instructions, history=""):
    return (
        f"{context}\n\n"
        + (f"EARLIER IN THIS CONVERSATION\n{history}\n\n" if history else "")
        + f"TEACHER'S REQUEST\n{instructions}\n\n{_AI_ACTIONS}"
    )


class _AIDialog(ttk.Toplevel):
    """Ask for a change in plain English; see what the assistant said and
    what was actually done.  Stays open, so one request can follow another
    while the chart updates behind it."""

    def __init__(self, parent, base_dir, context_fn, on_apply):
        super().__init__(master=parent)
        self.base_dir = base_dir
        self.context_fn = context_fn
        self.on_apply = on_apply
        self._busy = False
        self._history = []
        self.title("AI Seating Assistant")
        self.lift()

        hdr = ttk.Frame(self, bootstyle=INFO)
        hdr.pack(fill=X)
        ttk.Label(hdr, text="🤖 AI Seating Assistant", font=("Segoe UI", 12, "bold"),
                  bootstyle=(INVERSE, INFO)).pack(pady=10, padx=16, anchor=W)

        btn = ttk.Frame(self)
        btn.pack(side=BOTTOM, fill=X, padx=16, pady=12)
        ttk.Button(btn, text="Close", bootstyle=(SECONDARY, OUTLINE),
                   command=self.destroy).pack(side=RIGHT, padx=4)
        self._apply_btn = ttk.Button(btn, text="Send", bootstyle=INFO,
                                     command=self._run)
        self._apply_btn.pack(side=RIGHT, padx=4)
        ttk.Label(btn, text="↩ Undo on the chart takes back a change.",
                  font=("Segoe UI", 8), foreground=muted_fg()).pack(side=LEFT)

        body = ttk.Frame(self)
        body.pack(fill=BOTH, expand=True, padx=16, pady=10)
        ttk.Label(body, text="Say what you want in plain English. It can see "
                             "the chart, so it can move particular students, "
                             "rearrange the room, add chairs, set rules, check "
                             "for problems, or answer a question.",
                  font=("Segoe UI", 9), wraplength=500, justify=LEFT).pack(anchor=W)
        ttk.Label(body, text="e.g. “Put the period 1 kids on stage right and "
                             "period 2 on stage left, keeping sections "
                             "together.”  “Move Leo to the front row next to "
                             "Ava.”  “Add two chairs to row 3.”  “Who is "
                             "sitting near Rafi?”  “Keep Jaden and Marcus "
                             "apart, then fix any problems.”",
                  font=("Segoe UI", 8), foreground=muted_fg(), wraplength=500,
                  justify=LEFT).pack(anchor=W, pady=(2, 6))
        self._text = tk.Text(body, height=5, width=60, relief="solid", bd=1, wrap=WORD,
                             font=("Segoe UI", 10))
        self._text.pack(fill=X)
        self._text.focus_set()
        self._text.bind("<Control-Return>", lambda e: (self._run(), "break")[1])

        self._status = ttk.Label(body, text="", font=("Segoe UI", 8),
                                 foreground=muted_fg(), wraplength=500, justify=LEFT)
        self._status.pack(anchor=W, pady=(6, 2))
        # Not a second box to type in: the conversation so far, as plain
        # text on the window, shown once there is something to show.
        self._log = tk.Text(body, height=9, width=60, relief="flat", bd=0,
                            highlightthickness=0, wrap=WORD, cursor="arrow",
                            font=("Segoe UI", 10), state="disabled",
                            takefocus=0, background=self.cget("background"))
        self._log.tag_configure("you", foreground="#555555")
        self._log.tag_configure("done", foreground="#1b5e20")
        self._log.tag_configure("none", foreground="#b26a00")

        from ui.theme import fit_window
        fit_window(self, 560, 520)

    def _say(self, text, tag=None):
        if not self._log.winfo_manager():
            self._log.pack(fill=BOTH, expand=True, pady=(4, 0))
            from ui.theme import fit_window
            fit_window(self, 560, 520)      # grow to make room for it
        self._log.config(state="normal")
        self._log.insert("end", text + "\n", tag or ())
        self._log.see("end")
        self._log.config(state="disabled")

    def _run(self):
        if self._busy:
            return
        instructions = self._text.get("1.0", "end").strip()
        if not instructions:
            self._status.config(text="Type what you would like first.")
            return
        self._busy = True
        self._apply_btn.config(state="disabled")
        self._status.config(text="Thinking…")
        try:
            context = self.context_fn()
        except Exception as e:
            context = f"(The chart could not be read: {e})"
        history = "\n".join(self._history[-6:])

        import threading
        import llm_client

        def worker():
            result = {}
            try:
                raw = llm_client.query(
                    self.base_dir,
                    _ai_user_prompt(context, instructions, history),
                    system_prompt=_AI_SYSTEM,
                    on_retry=lambda *a, **k: self.after(0, lambda: self._status.config(
                        text="Rate-limited, retrying…")),
                    max_tokens=4000)
                self._raw = raw
                result = _extract_json_object(raw)
                if result is None:
                    # Not JSON: most likely a plain answer.  Show it rather
                    # than calling it an error.
                    result = {"reply": (raw or "").strip()[:1200]
                              or "The assistant sent back nothing."}
            except Exception as e:
                result = {"__error__": str(e)}
            self.after(0, lambda: self._finish(instructions, result))

        threading.Thread(target=worker, daemon=True).start()

    def _finish(self, instructions, result):
        self._busy = False
        if not self.winfo_exists():
            return
        self._apply_btn.config(state="normal")
        if isinstance(result, dict) and result.get("__error__"):
            self._status.config(text=f"Error: {result['__error__']}")
            return
        try:
            summary = self.on_apply(result)
        except Exception as e:
            self._status.config(text=f"Could not apply: {e}")
            return
        reply = str(result.get("reply") or "").strip()
        self._status.config(text="")
        self._say("You: " + instructions, "you")
        if reply:
            self._say(reply)
        if summary:
            self._say("✔ Done: " + summary, "done")
        elif not reply:
            self._say("Nothing on the chart was changed.", "none")
        else:
            self._say("(Nothing on the chart was changed.)", "none")
        self._say("")
        self._history.append("Teacher: " + instructions)
        self._history.append("You: " + (reply or summary or "(no change)"))
        self._text.delete("1.0", "end")
        self.lift()


class _ProblemsDialog(ttk.Toplevel):
    """What Check for Problems found, and the choice of who mends it."""

    def __init__(self, parent, view):
        super().__init__(master=parent)
        self._view = view
        self.keep_flags = False
        self.title("Check for Problems")
        self.grab_set()
        self.lift()

        hdr = ttk.Frame(self, bootstyle=DANGER)
        hdr.pack(fill=X)
        ttk.Label(hdr, text="🚩  Check for Problems", font=("Segoe UI", 12, "bold"),
                  bootstyle=(INVERSE, DANGER)).pack(pady=10, padx=16, anchor=W)

        btn = ttk.Frame(self)
        btn.pack(side=BOTTOM, fill=X, padx=16, pady=12)
        self._close_btn = ttk.Button(btn, text="Close", bootstyle=(SECONDARY, OUTLINE),
                                     command=self.destroy)
        self._close_btn.pack(side=RIGHT, padx=4)
        self._fix_btn = ttk.Button(btn, text="Fix Automatically", bootstyle=SUCCESS,
                                   command=self._fix)
        self._fix_btn.pack(side=RIGHT, padx=4)

        body = ttk.Frame(self)
        body.pack(fill=BOTH, expand=True, padx=16, pady=10)
        self._summary = ttk.Label(body, text="", font=("Segoe UI", 10, "bold"),
                                  wraplength=480, justify=LEFT)
        self._summary.pack(anchor=W)
        self._list = tk.Text(body, height=11, width=62, relief="solid", bd=1,
                             wrap=WORD, font=("Segoe UI", 9), state="disabled")
        self._list.pack(fill=BOTH, expand=True, pady=(6, 4))
        self._list.tag_configure("flag", foreground="#b71c1c")
        self._list.tag_configure("head", font=("Segoe UI", 9, "bold"))
        self._list.tag_configure("muted", foreground="#555555")
        self._hint = ttk.Label(body, text="", font=("Segoe UI", 8),
                               foreground=muted_fg(), wraplength=480, justify=LEFT)
        self._hint.pack(anchor=W)
        self._fill()
        from ui.theme import fit_window
        fit_window(self, 540, 420)

    def _fill(self, fixed=None):
        v = self._view
        problems = v._problems()
        n = len(problems)
        lead = "" if fixed is None else "Fixed %d.  " % fixed
        if n:
            self._summary.config(text=lead + "%d problem%s, flagged on the chart."
                                 % (n, "" if n == 1 else "s"))
        else:
            self._summary.config(text=lead + "No problems found.")
        t = self._list
        t.config(state="normal")
        t.delete("1.0", "end")
        for p in problems:
            t.insert("end", "🚩  " + p["text"] + "\n", "flag")
        if v._bank:
            t.insert("end", "\nNot seated yet\n", "head")
            t.insert("end", ", ".join(s.get("name") or "?" for s in v._bank) + "\n")
        notes = v._pin_notes()
        if notes:
            t.insert("end", "\nNotes to check by eye\n", "head")
            for line in notes:
                t.insert("end", line + "\n", "muted")
        if not problems and not v._bank and not notes:
            t.insert("end", "Every keep-apart pair and accommodation on this "
                            "chart is satisfied.", "muted")
        t.config(state="disabled")
        self._fix_btn.config(state=NORMAL if n else DISABLED)
        if n and fixed is None:
            self._hint.config(
                text="Fix Automatically moves as few students as it can, and "
                     "keeps them in their own section. Or close this and move "
                     "them yourself: the flags stay on the chart and clear as "
                     "you go.")
        elif n:
            self._hint.config(
                text="What is left has no fix that keeps students in their own "
                     "section. Close this and move them by hand; the flags "
                     "stay on the chart.")
        else:
            self._hint.config(text="")
        self._close_btn.config(text="I'll Fix Them Myself" if n and fixed is None
                               else "Close")

    def _fix(self):
        fixed, _left = self._view._fix_problems()
        self._fill(fixed=fixed)


class _SplitDialog(ttk.Toplevel):
    """Which classes to make a chart for, and what to call each one."""

    def __init__(self, parent, base, choices, taken, orphans=()):
        super().__init__(master=parent)
        self.result = None
        self._base = base.strip().lower()
        self._taken = taken
        self.title("Split into Class Charts")
        self.grab_set()
        self.lift()

        hdr = ttk.Frame(self, bootstyle=SUCCESS)
        hdr.pack(fill=X)
        ttk.Label(hdr, text="✂  Split into Class Charts",
                  font=("Segoe UI", 12, "bold"),
                  bootstyle=(INVERSE, SUCCESS)).pack(pady=10, padx=16, anchor=W)

        btn = ttk.Frame(self)
        btn.pack(side=BOTTOM, fill=X, padx=16, pady=12)
        ttk.Button(btn, text="Cancel", bootstyle=(SECONDARY, OUTLINE),
                   command=self.destroy).pack(side=RIGHT, padx=4)
        ttk.Button(btn, text="Make Charts", bootstyle=SUCCESS,
                   command=self._ok).pack(side=RIGHT, padx=4)

        body = ttk.Frame(self)
        body.pack(fill=BOTH, expand=True, padx=16, pady=10)
        ttk.Label(body, text="Makes a chart for each class from this combined "
                             "one. Every student keeps their row and their "
                             "place across it, and the chairs the other class "
                             "sat in are taken out, so each class rehearses in "
                             "a smaller copy of the concert seating. Choose "
                             "fewer rows for a class and its two smallest "
                             "neighboring rows are folded into one.",
                  font=("Segoe UI", 9), wraplength=480, justify=LEFT).pack(anchor=W)
        ttk.Label(body, text="This chart is not changed.",
                  font=("Segoe UI", 8), foreground=muted_fg()).pack(
            anchor=W, pady=(2, 8))
        self._rows = []
        for tag, label, count, n_rows in choices:
            line = ttk.Frame(body)
            line.pack(fill=X, pady=2)
            on = tk.BooleanVar(value=True)
            ttk.Checkbutton(line, text="%s  (%d)" % (label, count), variable=on,
                            bootstyle=INFO, width=18).pack(side=LEFT)
            rows_var = tk.StringVar(value=str(n_rows))
            ttk.Combobox(line, textvariable=rows_var, width=3, state="readonly",
                         values=[str(i) for i in range(n_rows, 0, -1)]).pack(
                side=RIGHT)
            ttk.Label(line, text="Rows:").pack(side=RIGHT, padx=(8, 3))
            name = tk.StringVar(value="%s - %s" % (base, label))
            ttk.Entry(line, textvariable=name, width=30).pack(
                side=LEFT, fill=X, expand=True, padx=(6, 0))
            self._rows.append((tag, on, name, rows_var))
        if orphans:
            ttk.Label(body, text="Not in any of these (no matching class "
                                 "period on their student record, or added "
                                 "by hand): " + ", ".join(orphans) + ".",
                      font=("Segoe UI", 8), foreground=muted_fg(),
                      wraplength=440, justify=LEFT).pack(anchor=W, pady=(8, 0))
        self._msg = ttk.Label(body, text="", bootstyle=DANGER,
                              font=("Segoe UI", 9), wraplength=440, justify=LEFT)
        self._msg.pack(anchor=W, pady=(8, 0))
        from ui.theme import fit_window
        fit_window(self, 540, 300)

    def _ok(self):
        picked = [(tag, name.get().strip(), int(rows_var.get()))
                  for tag, on, name, rows_var in self._rows if on.get()]
        if not picked:
            self._msg.config(text="Check at least one class.")
            return
        names = [n.lower() for _t, n, _r in picked]
        if any(not n for n in names):
            self._msg.config(text="Every chart needs a name.")
            return
        if len(set(names)) != len(names) or self._base in names:
            self._msg.config(text="Each class chart needs its own name, "
                                  "different from the combined chart's.")
            return
        clash = [n for _t, n, _r in picked if n.lower() in self._taken]
        if clash and Messagebox.yesno(
                "Already saved:\n\n%s\n\nReplace %s with the new one?"
                % ("\n".join("•  " + c for c in clash),
                   "it" if len(clash) == 1 else "them"),
                title="Replace Saved Charts?", parent=self) != "Yes":
            return
        self.result = picked
        self.destroy()
