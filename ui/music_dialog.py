"""
ui/music_dialog.py - Add / Edit sheet music dialog
"""

import os
import re
import threading
import tkinter as tk
import ttkbootstrap as ttk
from ttkbootstrap.constants import *
from ttkbootstrap.dialogs import Messagebox
from tkinter import filedialog
from ui.theme import muted_fg, file_selected_fg
from ui.music_selection import toggle_listbox_selection


GENRE_OPTIONS = [
    "March", "Concert", "Pop/Rock", "Classical", "Jazz", "World",
    "Holiday", "Warm-Up", "Method Book", "Chorale", "Other",
]

ENSEMBLE_OPTIONS = [
    "Band/Choir/Orchestra",   # combined piece all three programs can perform together
    "Concert Band", "Symphonic Band", "Wind Ensemble", "Jazz Band", "Vocal Jazz",
    "Choir", "Symphony Orchestra", "String Orchestra", "Chamber Orchestra",
    "Full Orchestra",
    "Percussion Ensemble", "Small Ensemble", "Solo", "Marching Band", "Other",
]

DIFFICULTY_OPTIONS = [
    "0.5", "1", "1.5", "2", "2.5", "3", "3.5", "4", "4.5", "5",
]

KEY_SIGNATURE_OPTIONS = [
    "C Major", "G Major", "D Major", "A Major", "E Major", "B Major",
    "F Major", "Bb Major", "Eb Major", "Ab Major", "Db Major",
    "A Minor", "E Minor", "B Minor", "F# Minor", "C# Minor",
    "D Minor", "G Minor", "C Minor", "F Minor", "Bb Minor", "Eb Minor",
]

TIME_SIGNATURE_OPTIONS = [
    "4/4", "3/4", "2/4", "6/8", "2/2", "3/8", "5/4", "7/8", "12/8",
]

FILE_TYPES = [
    ("PDF files", "*.pdf"),
    ("Images", "*.png *.jpg *.jpeg *.tiff *.tif *.bmp"),
    ("All files", "*.*"),
]

CHOIR_GENRE_OPTIONS = [
    "Sacred", "Secular", "Gospel", "Folk", "Classical", "Pop/Rock",
    "Holiday", "Show/Musical", "World", "Warm-Up", "Other",
]

VOICING_OPTIONS = [
    "SA", "SATB", "SSA", "SAB", "TTBB", "Unison", "2-Part", "3-Part Mixed",
    "4-Part Mixed", "SSATB", "SSAA", "Other",
]

ACCOMPANIMENT_OPTIONS = [
    "Piano", "A Cappella", "Organ", "Orchestra", "Band", "Guitar", "None",
]


class MusicDialog(ttk.Toplevel):
    def __init__(self, parent, db, base_dir: str, music_id=None, prefill_data=None, mode: str = "band",
                 site_id=None):
        super().__init__(master=parent)
        self.db = db
        self.site_id = site_id   # the school whose library this window is
        self.base_dir = base_dir
        self._mode = mode
        self.music_id = music_id
        self._result = None
        self._source_file = None  # Path selected by user before save

        title = "Edit Sheet Music" if music_id else "Add Sheet Music"
        self.title(title)
        self.resizable(True, True)
        self.grab_set()
        self.lift()

        self._vars = {}
        self._signature_unconfirmed = {
            "key_signature": tk.BooleanVar(value=False),
            "time_signature": tk.BooleanVar(value=False),
        }
        self._signature_confirmation_text = {
            field: tk.StringVar()
            for field in self._signature_unconfirmed
        }
        for field, var in self._signature_unconfirmed.items():
            var.trace_add(
                "write",
                lambda *_args, field=field: self._sync_signature_confirmation_text(field))
            self._sync_signature_confirmation_text(field)
        self._build()

        if music_id:
            self._load(music_id)
        else:
            # Defaults for new entries
            # Where the teacher's music lives, not where Roka was written.
            from ui.settings_dialog import school_name
            self._vars["location"].set(school_name(self.base_dir))
            if prefill_data:
                self._prefill(prefill_data)

        from ui.theme import fit_window
        fit_window(self, 760, 740)

    # ───────────────────────────────────────────────────── Build UI ────────

    def _build(self):
        # Header
        hdr = ttk.Frame(self, bootstyle=INFO)
        hdr.pack(fill=X)
        title = "Edit Sheet Music" if self.music_id else "Add Sheet Music"
        ttk.Label(hdr, text=f"  {title}", font=("Segoe UI", 13, "bold"),
                  bootstyle=(INVERSE, INFO)).pack(pady=12, padx=16, anchor=W)

        # Buttons at bottom
        btn_frame = ttk.Frame(self)
        btn_frame.pack(fill=X, padx=16, pady=10, side=BOTTOM)

        if self.music_id:
            ttk.Button(btn_frame, text="Mark Inactive",
                       bootstyle=(DANGER, OUTLINE),
                       command=self._mark_inactive).pack(side=LEFT, padx=4)
            self._enrich_btn = ttk.Button(
                btn_frame, text="Enrich with LLM",
                bootstyle=(INFO, OUTLINE),
                command=self._enrich_with_llm,
            )
            self._enrich_btn.pack(side=LEFT, padx=4)

        ttk.Button(btn_frame, text="Cancel", bootstyle=(SECONDARY, OUTLINE),
                   command=self.destroy).pack(side=RIGHT, padx=4)
        ttk.Button(btn_frame, text="Save", bootstyle=SUCCESS,
                   command=self._save).pack(side=RIGHT, padx=4)

        # Scrollable content
        canvas = tk.Canvas(self, highlightthickness=0)
        scrollbar = ttk.Scrollbar(self, orient=VERTICAL, command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)

        scrollbar.pack(side=RIGHT, fill=Y)
        canvas.pack(fill=BOTH, expand=True)

        content = ttk.Frame(canvas)
        content_window = canvas.create_window((0, 0), window=content, anchor=NW)

        def _on_configure(event):
            canvas.configure(scrollregion=canvas.bbox("all"))
            canvas.itemconfig(content_window, width=canvas.winfo_width())

        content.bind("<Configure>", _on_configure)
        canvas.bind("<Configure>",
                     lambda e: canvas.itemconfig(content_window, width=e.width))

        from ui.theme import wheel_scrolls
        wheel_scrolls(canvas)
        self.protocol("WM_DELETE_WINDOW", self.destroy)

        self._build_sections(content)

    def _build_sections(self, parent):
        # ── Basic Information ─────────────────────────────────────────────
        self._section(parent, "Basic Information")
        basic = ttk.Frame(parent)
        basic.pack(fill=X, padx=16, pady=(0, 8))

        row0 = ttk.Frame(basic)
        row0.pack(fill=X, pady=2)
        self._field(row0, "Title *", "title", side=LEFT, width=50)

        row1 = ttk.Frame(basic)
        row1.pack(fill=X, pady=2)
        self._field(row1, "Composer", "composer", side=LEFT, width=24)
        self._field(row1, "Arranger", "arranger", side=LEFT, width=24)

        row1b = ttk.Frame(basic)
        row1b.pack(fill=X, pady=2)
        self._field(row1b, "Publisher", "publisher", side=LEFT, width=36)

        # ── Classification ────────────────────────────────────────────────
        self._section(parent, "Classification")
        cls = ttk.Frame(parent)
        cls.pack(fill=X, padx=16, pady=(0, 8))

        if self._mode == "choir":
            row2 = ttk.Frame(cls)
            row2.pack(fill=X, pady=2)
            self._field(row2, "Genre", "genre", widget="combobox",
                        options=CHOIR_GENRE_OPTIONS, side=LEFT, width=18)
            self._field(row2, "Difficulty", "difficulty", widget="combobox",
                        options=DIFFICULTY_OPTIONS, side=LEFT, width=14)

            row2v = ttk.Frame(cls)
            row2v.pack(fill=X, pady=2)
            self._voicing_field(row2v)

            row2b = ttk.Frame(cls)
            row2b.pack(fill=X, pady=2)
            self._field(row2b, "Language", "language", widget="entry", side=LEFT, width=24)
            self._field(row2b, "Accompaniment", "accompaniment", widget="combobox",
                        options=ACCOMPANIMENT_OPTIONS, side=LEFT, width=20)

            row3 = ttk.Frame(cls)
            row3.pack(fill=X, pady=2)
            self._signature_field(
                row3, "Key Signature(s)", "key_signature",
                KEY_SIGNATURE_OPTIONS)
            self._signature_confirmation_row(cls, "key_signature")
        else:
            row2 = ttk.Frame(cls)
            row2.pack(fill=X, pady=2)
            self._field(row2, "Genre", "genre", widget="combobox",
                        options=GENRE_OPTIONS, side=LEFT, width=18)
            self._field(row2, "Ensemble", "ensemble_type", widget="combobox",
                        options=ENSEMBLE_OPTIONS, side=LEFT, width=18)
            self._field(row2, "Difficulty", "difficulty", widget="combobox",
                        options=DIFFICULTY_OPTIONS, side=LEFT, width=14)

            row3 = ttk.Frame(cls)
            row3.pack(fill=X, pady=2)
            self._signature_field(
                row3, "Key Signature(s)", "key_signature",
                KEY_SIGNATURE_OPTIONS)
            self._signature_confirmation_row(cls, "key_signature")

            row4 = ttk.Frame(cls)
            row4.pack(fill=X, pady=2)
            self._signature_field(
                row4, "Time Signature(s)", "time_signature",
                TIME_SIGNATURE_OPTIONS)
            self._signature_confirmation_row(cls, "time_signature")

            # Crossover: a band or orchestra library can hold sung pieces
            # (Vocal Jazz, a combined Band/Choir number).  The voicing
            # checkboxes appear the moment the Ensemble says the piece is
            # vocal, and stay out of the way otherwise.  The value survives
            # while hidden, so switching Ensemble back and forth loses
            # nothing.
            self._voicing_row = ttk.Frame(cls)
            self._voicing_field(self._voicing_row)
            self._vars["ensemble_type"].trace_add(
                "write", self._sync_voicing_visibility)
            self._sync_voicing_visibility()

        # ── Location ────────────────────────────────────────────────────
        self._section(parent, "Location")
        loc_frame = ttk.Frame(parent)
        loc_frame.pack(fill=X, padx=16, pady=(0, 8))

        loc_row = ttk.Frame(loc_frame)
        loc_row.pack(fill=X, pady=2)
        self._field(loc_row, "Location", "location", side=LEFT, width=40)

        # ── Source File ────────────────────────────────────────────────────
        self._section(parent, "Source File (Optional)")
        file_row = ttk.Frame(parent)
        file_row.pack(fill=X, padx=16, pady=(0, 8))

        ttk.Button(file_row, text="Browse...", bootstyle=(PRIMARY, OUTLINE),
                   command=self._browse_file).pack(side=LEFT, padx=(0, 6))
        self._file_label = ttk.Label(
            file_row, text="No file selected",
            font=("Segoe UI", 8), foreground=muted_fg(),
        )
        self._file_label.pack(side=LEFT, fill=X, expand=True)

        # Hidden vars for file_type / num_pages — preserved on save, not shown in UI
        self._vars["file_type"] = tk.StringVar()
        self._vars["num_pages"] = tk.StringVar()

        # ── Comments ──────────────────────────────────────────────────────
        self._section(parent, "Comments")
        notes_frame = ttk.Frame(parent)
        notes_frame.pack(fill=X, padx=16, pady=(0, 8))

        self._notes_text = tk.Text(notes_frame, height=8, font=("Segoe UI", 9),
                                   relief="solid", bd=1, wrap=WORD)
        self._notes_text.pack(fill=X, pady=2)

    def _section(self, parent, title):
        f = ttk.Frame(parent)
        f.pack(fill=X, padx=8, pady=(10, 2))
        ttk.Label(f, text=title, font=("Segoe UI", 10, "bold"),
                  bootstyle=PRIMARY).pack(side=LEFT)
        ttk.Separator(f).pack(side=LEFT, fill=X, expand=True, padx=8)

    def _field(self, parent, label, key, widget="entry", options=None,
               side=LEFT, width=20):
        f = ttk.Frame(parent)
        f.pack(side=side, padx=6, pady=1)
        ttk.Label(f, text=label, font=("Segoe UI", 8)).pack(anchor=W)
        var = tk.StringVar()
        self._vars[key] = var
        if widget == "combobox":
            w = ttk.Combobox(f, textvariable=var, values=options or [], width=width)
            w.pack(anchor=W)
        else:
            w = ttk.Entry(f, textvariable=var, width=width)
            w.pack(anchor=W)
        return w

    def _signature_confirmation_row(self, parent, field):
        row = ttk.Frame(parent)
        row.pack(fill=X, pady=(0, 2))
        self._vars[field].trace_add(
            "write",
            lambda *_args, field=field: self._sync_signature_confirmation_text(field))
        ttk.Checkbutton(
            row,
            textvariable=self._signature_confirmation_text[field],
            variable=self._signature_unconfirmed[field],
            bootstyle=WARNING,
        ).pack(side=LEFT, padx=6)
        # The first sync ran before this field existed, so a blank new piece
        # would otherwise read "Confirmed by user".
        self._sync_signature_confirmation_text(field)

    def _signature_field(self, parent, label, field, options):
        frame = ttk.Frame(parent)
        frame.pack(side=LEFT, padx=6, pady=1)
        ttk.Label(frame, text=label, font=("Segoe UI", 8)).pack(anchor=W)
        value = tk.StringVar()
        self._vars[field] = value
        button = ttk.Button(
            frame, text="Choose...", bootstyle=(PRIMARY, OUTLINE),
            command=lambda f=field: self._open_signature_picker(f),
        )
        button.pack(anchor=W)
        self._signature_fields = getattr(self, "_signature_fields", {})
        self._signature_fields[field] = {
            "button": button,
            "options": list(options),
        }
        value.trace_add(
            "write", lambda *_args, f=field: self._update_signature_button(f))
        self._update_signature_button(field)

    @staticmethod
    def _split_signature_values(value):
        return [part.strip() for part in re.split(r"[,;\n|]+", value or "")
                if part.strip()]

    def _update_signature_button(self, field):
        data = self._signature_fields.get(field)
        if not data:
            return
        values = self._split_signature_values(self._vars[field].get())
        if not values:
            text = "Choose... ▼"
        elif len(values) == 1:
            text = values[0] + " ▼"
        else:
            text = f"{len(values)} selected ▼"
        data["button"].config(text=text)

    def _open_signature_picker(self, field):
        values = self._signature_fields[field]["options"]
        selected = self._split_signature_values(self._vars[field].get())
        options = list(dict.fromkeys([*values, *selected]))
        popup = ttk.Toplevel(master=self)
        popup.title("Choose " + ("key signatures" if field == "key_signature"
                                 else "time signatures"))
        popup.transient(self)
        popup.grab_set()
        popup.bind("<Destroy>", lambda e: self._regrab(e, popup), add="+")
        popup.resizable(False, False)
        ttk.Label(
            popup, text="Ctrl+click to select multiple values.",
            foreground=muted_fg(),
        ).pack(anchor=W, padx=10, pady=(10, 4))

        list_frame = ttk.Frame(popup)
        list_frame.pack(fill=BOTH, expand=True, padx=10)
        listbox = tk.Listbox(
            list_frame, selectmode=tk.EXTENDED, exportselection=False,
            height=min(12, max(4, len(options))),
            width=max(18, min(32, max(map(len, options), default=12) + 2)),
        )
        scrollbar = ttk.Scrollbar(
            list_frame, orient=VERTICAL, command=listbox.yview)
        listbox.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side=RIGHT, fill=Y)
        listbox.pack(side=LEFT, fill=BOTH, expand=True)
        for index, option in enumerate(options):
            listbox.insert(END, option)
            if option in selected:
                listbox.selection_set(index)

        listbox.bind(
            "<Control-Button-1>",
            lambda event: toggle_listbox_selection(event, listbox))

        custom = ttk.Frame(popup)
        custom.pack(fill=X, padx=10, pady=(8, 0))
        custom_value = tk.StringVar()
        custom_entry = ttk.Entry(custom, textvariable=custom_value)
        custom_entry.pack(side=LEFT, fill=X, expand=True)

        def add_custom_value():
            new_values = self._split_signature_values(custom_value.get())
            for new_value in new_values:
                if new_value not in options:
                    options.append(new_value)
                    listbox.insert(END, new_value)
                index = options.index(new_value)
                listbox.selection_set(index)
                listbox.see(index)
            custom_value.set("")

        custom_entry.bind("<Return>", lambda _event: (add_custom_value(), "break")[1])
        ttk.Button(
            custom, text="Add", bootstyle=(SECONDARY, OUTLINE),
            command=add_custom_value,
        ).pack(side=LEFT, padx=(4, 0))
        ttk.Label(
            popup, text="Add a custom value above; separate multiple values with commas.",
            foreground=muted_fg(),
        ).pack(anchor=W, padx=10, pady=(4, 0))

        buttons = ttk.Frame(popup)
        buttons.pack(fill=X, padx=10, pady=10)

        def save_selection():
            add_custom_value()
            chosen = [options[index] for index in listbox.curselection()]
            new_value = ", ".join(chosen)
            if chosen != self._split_signature_values(self._vars[field].get()):
                # She picked these herself, so they are no longer AI guesses.
                self._signature_unconfirmed[field].set(False)
            self._vars[field].set(new_value)
            popup.destroy()

        ttk.Button(
            buttons, text="Clear", bootstyle=(SECONDARY, OUTLINE),
            command=lambda: listbox.selection_clear(0, END),
        ).pack(side=LEFT)
        ttk.Button(
            buttons, text="Cancel", bootstyle=(SECONDARY, OUTLINE),
            command=popup.destroy,
        ).pack(side=RIGHT, padx=(4, 0))
        ttk.Button(
            buttons, text="Done", bootstyle=PRIMARY,
            command=save_selection,
        ).pack(side=RIGHT)
        popup.bind("<Escape>", lambda _event: popup.destroy())
        popup.bind("<Return>", lambda _event: save_selection())
        listbox.focus_set()

    def _regrab(self, event, popup):
        """The picker took the grab; hand it back when it closes so this
        dialog stays modal."""
        if str(event.widget) != str(popup):
            return
        try:
            if self.winfo_exists():
                self.grab_set()
        except tk.TclError:
            pass

    def _sync_signature_confirmation_text(self, field):
        value = self._vars.get(field)
        if value is not None and not value.get().strip():
            text = "No signature entered"
        elif self._signature_unconfirmed[field].get():
            text = "Not yet confirmed (AI/import)"
        else:
            text = "Confirmed by user"
        self._signature_confirmation_text[field].set(text)

    _VOCAL_ENSEMBLES = {"choir", "vocal jazz", "band/choir/orchestra"}

    def _sync_voicing_visibility(self, *_):
        if self._mode == "choir" or not hasattr(self, "_voicing_row"):
            return
        ens = self._vars.get("ensemble_type")
        vocal = bool(ens) and ens.get().strip().lower() in self._VOCAL_ENSEMBLES
        if vocal:
            self._voicing_row.pack(fill=X, pady=2)
        else:
            self._voicing_row.pack_forget()

    def _voicing_field(self, parent):
        """Voicings as CHECKBOXES — check every arrangement you have.

        One title often exists as SSA and SAB and SATB at once, and a choir
        teacher who owns all three files them as ONE piece.  Stored
        comma-separated ("SSA, SAB, SATB").  A voicing an import wrote that
        isn't in the list is kept, never silently dropped."""
        f = ttk.Frame(parent)
        f.pack(side=LEFT, padx=6, pady=1, fill=X)
        ttk.Label(f, text="Voicing(s) — check every arrangement of this piece "
                          "you have", font=("Segoe UI", 8)).pack(anchor=W)
        var = tk.StringVar()
        self._vars["voicing"] = var
        self._voicing_vars = {}
        self._voicing_extra = []
        self._voicing_syncing = False
        grid = ttk.Frame(f)
        grid.pack(anchor=W)
        for i, opt in enumerate(VOICING_OPTIONS):
            v = tk.BooleanVar(value=False)
            self._voicing_vars[opt] = v
            ttk.Checkbutton(grid, text=opt, variable=v,
                            command=self._voicing_to_var).grid(
                row=i // 6, column=i % 6, sticky=W, padx=(0, 12), pady=2)
        var.trace_add("write", self._voicing_from_var)

    def _voicing_to_var(self):
        picked = [o for o in VOICING_OPTIONS if self._voicing_vars[o].get()]
        self._voicing_syncing = True
        try:
            self._vars["voicing"].set(", ".join(picked + self._voicing_extra))
        finally:
            self._voicing_syncing = False

    def _voicing_from_var(self, *_):
        if getattr(self, "_voicing_syncing", False):
            return
        raw = self._vars["voicing"].get()
        parts = [p2.strip() for p2 in raw.split(",") if p2.strip()]
        lookup = {o.lower(): o for o in VOICING_OPTIONS}
        self._voicing_extra = [p2 for p2 in parts if p2.lower() not in lookup]
        picked = {lookup[p2.lower()] for p2 in parts if p2.lower() in lookup}
        for opt, v in self._voicing_vars.items():
            v.set(opt in picked)

    # ───────────────────────────────────────────────────── File Browse ─────

    def _browse_file(self):
        path = filedialog.askopenfilename(
            title="Select Source Image",
            parent=self,
            filetypes=[
                ("Images", "*.png *.jpg *.jpeg *.tiff *.tif *.bmp"),
                ("All files", "*.*"),
            ],
        )
        if not path:
            return
        self._source_file = path
        self._file_label.config(text=os.path.basename(path), foreground=file_selected_fg())

    # ───────────────────────────────────────────────────── Data Methods ────

    def _load(self, music_id: int):
        row = self.db.get_sheet_music(music_id)
        if not row:
            return
        for key, var in self._vars.items():
            val = row[key] if key in row.keys() else None
            var.set("" if val is None else str(val))
        for field, var in self._signature_unconfirmed.items():
            flag = f"{field}_unconfirmed"
            var.set(bool(row[flag]) if flag in row.keys() else False)

        notes = row["notes"] or ""
        self._notes_text.delete("1.0", "end")
        self._notes_text.insert("1.0", notes)

        source_file = row["source_file"] or ""
        if source_file:
            self._file_label.config(text=os.path.basename(source_file),
                                    foreground=file_selected_fg())

    def _prefill(self, data: dict):
        """Populate form fields from an AI-analyzed prefill dict."""
        for key, var in self._vars.items():
            val = data.get(key, "")
            if val:
                var.set(str(val).strip())
        for field, var in self._signature_unconfirmed.items():
            if data.get(field):
                var.set(bool(data.get(f"{field}_unconfirmed", True)))
        notes = data.get("notes", "")
        if notes:
            self._notes_text.delete("1.0", "end")
            self._notes_text.insert("1.0", notes)

    def _collect_data(self) -> dict:
        data = {k: v.get().strip() for k, v in self._vars.items()}
        data["notes"] = self._notes_text.get("1.0", "end").strip()
        data.update({
            f"{field}_unconfirmed": int(var.get())
            for field, var in self._signature_unconfirmed.items()
        })

        # Type coercions
        try:
            data["num_pages"] = int(data["num_pages"]) if data["num_pages"] else None
        except ValueError:
            data["num_pages"] = None

        if self.music_id:
            data["is_active"] = 1

        return data

    def _validate(self, data: dict) -> bool:
        if not data.get("title"):
            Messagebox.show_warning("Title is required.", title="Validation",
    parent=self.winfo_toplevel())
            return False
        return True

    def _save(self):
        data = self._collect_data()
        if not self._validate(data):
            return

        if self.music_id:
            # Update existing — preserve file_path (OMR PDF), update source_file if changed
            existing = self.db.get_sheet_music(self.music_id)
            if existing:
                data["file_path"] = existing["file_path"] or ""
            data["source_file"] = os.path.basename(self._source_file) if self._source_file else (
                (existing["source_file"] or "") if existing else ""
            )
            self.db.update_sheet_music(self.music_id, data)
        else:
            # Create new
            data["file_path"] = ""
            data["source_file"] = os.path.basename(self._source_file) if self._source_file else ""
            data["site_id"] = getattr(self, "site_id", None)
            self.db.add_sheet_music(data)

        self._result = "saved"
        self.destroy()

    def _enrich_with_llm(self):
        answer = Messagebox.yesno(
            "An LLM will attempt to enrich the Classification fields and add "
            "Comments. Previous data will be lost. Continue?",
            title="Enrich with LLM",
            parent=self,
        )
        if answer != "Yes":
            return

        title = self._vars["title"].get().strip()
        if not title:
            Messagebox.show_warning("Title is required to enrich.", title="Enrich with LLM", parent=self)
            return

        piece = {
            "title": title,
            "composer": self._vars["composer"].get().strip(),
            "arranger": self._vars["arranger"].get().strip(),
            "publisher": self._vars["publisher"].get().strip(),
        }
        if self._mode == "choir":
            piece["voicing"] = self._vars.get("voicing", tk.StringVar()).get().strip()
            piece["language"] = self._vars.get("language", tk.StringVar()).get().strip()
            piece["accompaniment"] = self._vars.get("accompaniment", tk.StringVar()).get().strip()

        self._enrich_btn.config(state=DISABLED, text="Enriching…")

        def _run():
            try:
                if self._mode == "choir":
                    from ui.music_importer import _enrich_piece_choir
                    enriched = _enrich_piece_choir(piece, self.base_dir)
                else:
                    from ui.music_importer import _enrich_piece
                    enriched = _enrich_piece(piece, self.base_dir)
            except Exception as e:
                self.after(0, self._on_enrich_done, None, str(e))
                return
            self.after(0, self._on_enrich_done, enriched, None)

        threading.Thread(target=_run, daemon=True).start()

    def _on_enrich_done(self, enriched, error):
        self._enrich_btn.config(state=NORMAL, text="Enrich with LLM")
        if error:
            Messagebox.show_error(f"Enrichment failed:\n{error}", title="Enrich with LLM", parent=self)
            return
        if not enriched:
            Messagebox.show_info("No enrichment data returned.", title="Enrich with LLM", parent=self)
            return

        # Apply only Classification fields — never touch Basic Information
        if self._mode == "choir":
            for form_key, enrich_key in [
                ("genre",          "genre"),
                ("voicing",        "voicing"),
                ("difficulty",     "difficulty"),
                ("key_signature",  "key_signature"),
                ("language",       "language"),
                ("accompaniment",  "accompaniment"),
            ]:
                val = str(enriched.get(enrich_key) or "").strip()
                if val and form_key in self._vars:
                    self._vars[form_key].set(val)
                    if form_key in self._signature_unconfirmed:
                        self._signature_unconfirmed[form_key].set(True)
        else:
            for form_key, enrich_key in [
                ("genre",           "genre"),
                ("ensemble_type",   "ensemble_type"),
                ("difficulty",      "difficulty"),
                ("key_signature",   "key_signature"),
                ("time_signature",  "time_signature"),
            ]:
                val = str(enriched.get(enrich_key) or "").strip()
                if val:
                    self._vars[form_key].set(val)
                    if form_key in self._signature_unconfirmed:
                        self._signature_unconfirmed[form_key].set(True)

        notes = str(enriched.get("comments") or enriched.get("notes") or "").strip()
        if notes:
            notes = notes.replace(" • ", "\n• ")
            self._notes_text.delete("1.0", "end")
            self._notes_text.insert("1.0", notes)

    def _mark_inactive(self):
        if Messagebox.yesno(
            "Mark this sheet music as inactive? It will be hidden from the "
            "main list but all data will be preserved.",
            title="Confirm"
        ,
        parent=self.winfo_toplevel()) == "Yes":
            self.db.deactivate_sheet_music(self.music_id)
            self._result = "deactivated"
            self.destroy()
