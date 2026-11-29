"""
ui/email_editor.py - The box an email template is written in.

Two things a plain text box did not do, and both were asked for by name:

  * It SAVES ITSELF.  There was no Save button, and the wording was kept only
    if one of the Copy or Open in Outlook buttons happened to be pressed --
    reword a reminder, close the window, and the rewrite was gone.  Now every
    change is saved a moment after typing stops, and again as the window
    closes.  There is still no Save button, because there is nothing left for
    one to do.

  * It keeps FORMATTING.  Bold, italic, underline, a text color and a
    highlight, applied to whatever is selected.  The formatting is stored with
    the words (see rich_text), goes to Outlook as a formatted message, and is
    there again next time.
"""

import tkinter as tk
import tkinter.font as tkfont
import ttkbootstrap as ttk
from ttkbootstrap.constants import *

import rich_text as rt

# Few on purpose: the colors a teacher reaches for in a note home.
COLORS = [("Black", "#000000"), ("Red", "#c00000"), ("Blue", "#1f4e9c"),
          ("Green", "#1e7b34"), ("Purple", "#7030a0"), ("Orange", "#c55a11")]


class RichEmailBox(ttk.Frame):
    """A formatting bar over a text box, saving through ``on_save(stored)``.

    ``stored`` is a template as rich_text keeps it (plain text, or text with
    a formatting trailer).  ``on_save`` is called with the same kind of string
    whenever the teacher has changed something."""

    SAVE_AFTER_MS = 700

    def __init__(self, parent, stored="", on_save=None, width=76, height=18,
                 family="Calibri", size=11):
        super().__init__(parent)
        self._on_save = on_save
        self._pending = None
        self._loading = False
        self._dirty = False

        bar = ttk.Frame(self)
        bar.pack(fill=X, pady=(0, 3))

        def tool(text, command, font=None, width=3):
            b = tk.Button(bar, text=text, command=command, width=width,
                          relief="groove", bd=1, takefocus=0, cursor="hand2",
                          font=font or ("Segoe UI", 10), background="#ffffff",
                          activebackground="#dbe9fb")
            b.pack(side=LEFT, padx=(0, 2))
            return b

        tool("B", lambda: self._toggle("b"), ("Segoe UI", 10, "bold"))
        tool("I", lambda: self._toggle("i"), ("Segoe UI", 10, "italic"))
        tool("U", lambda: self._toggle("u"), ("Segoe UI", 10, "underline"))
        ttk.Label(bar, text="  Color:", font=("Segoe UI", 9)).pack(side=LEFT)
        for name, value in COLORS:
            sw = tk.Button(bar, width=2, relief="groove", bd=1, takefocus=0,
                           background=value, activebackground=value,
                           cursor="hand2",
                           command=lambda v=value: self._color(v))
            sw.pack(side=LEFT, padx=1)
        tool("Highlight", lambda: self._toggle("hl"), width=9).config(
            background=rt.HIGHLIGHT)
        tool("Clear formatting", self._clear, width=15)
        self._saved_lbl = ttk.Label(bar, text="", font=("Segoe UI", 8),
                                    foreground="#1a7a1a")
        self._saved_lbl.pack(side=RIGHT)
        ttk.Label(self, text="Select some text, then click a button to format "
                             "it. Everything you change here saves itself.",
                  font=("Segoe UI", 8), foreground="#666666").pack(anchor=W)

        self.text = tk.Text(self, font=(family, size), width=width,
                            height=height, relief="solid", bd=1, wrap=WORD,
                            undo=True)
        self.text.pack(fill=BOTH, expand=True, pady=(2, 0))
        base = tkfont.Font(font=self.text.cget("font"))
        bold = base.copy(); bold.configure(weight="bold")
        ital = base.copy(); ital.configure(slant="italic")
        both = base.copy(); both.configure(weight="bold", slant="italic")
        self._fonts = (base, bold, ital, both)      # keep them alive
        self.text.tag_configure("b", font=bold)
        self.text.tag_configure("i", font=ital)
        self.text.tag_configure("bi", font=both)     # shown where b and i meet
        self.text.tag_configure("u", underline=1)
        self.text.tag_configure("hl", background=rt.HIGHLIGHT)
        self.text.tag_raise("bi")
        self.text.tag_raise("sel")

        for key, tag in (("b", "b"), ("i", "i"), ("u", "u")):
            for seq in ("<Control-%s>" % key, "<Control-%s>" % key.upper()):
                self.text.bind(seq, lambda e, t=tag: (self._toggle(t), "break")[1])
        self.text.bind("<<Modified>>", self._on_modified)
        self.bind("<Destroy>", self._on_destroy)
        self.load(stored)

    # ── content ──────────────────────────────────────────────────────────────

    def load(self, stored):
        """Replace everything with a stored template, without counting it as
        an edit."""
        self._loading = True
        words, runs = rt.split(stored)
        self.text.delete("1.0", "end")
        self.text.insert("1.0", words)
        for tag, start, end in runs:
            name = self._tag_name(tag)
            self.text.tag_add(name, "1.0+%dc" % start, "1.0+%dc" % end)
        self._sync_bold_italic()
        self.text.edit_reset()
        self.text.edit_modified(False)
        self._loading = False
        self._dirty = False

    def replace(self, stored):
        """Replace everything AND save it (Reset to Auto)."""
        self.load(stored)
        self._dirty = True
        self.save_now()

    def _tag_name(self, tag):
        if tag.startswith("fg:"):
            name = "fg_" + tag[3:]
            self.text.tag_configure(name, foreground=tag[3:])
            self.text.tag_raise("sel")
            return name
        return tag

    def plain(self):
        return self.text.get("1.0", "end-1c").rstrip()

    def runs(self):
        limit = len(self.plain())
        out = []
        for name in self.text.tag_names():
            if name in ("b", "i", "u", "hl"):
                tag = name
            elif name.startswith("fg_#"):
                tag = "fg:" + name[3:]
                if tag == "fg:#000000":
                    continue                      # black is no color at all
            else:
                continue
            ranges = self.text.tag_ranges(name)
            for a, b in zip(ranges[0::2], ranges[1::2]):
                start = self.text.count("1.0", a, "chars")
                end = self.text.count("1.0", b, "chars")
                start = (start[0] if start else 0) if isinstance(start, tuple) else (start or 0)
                end = (end[0] if end else 0) if isinstance(end, tuple) else (end or 0)
                end = min(end, limit)
                if end > start:
                    out.append([tag, start, end])
        return out

    def stored(self):
        return rt.join(self.plain(), self.runs())

    def html(self):
        """The message as HTML, or "" when there is no formatting to carry."""
        runs = self.runs()
        return rt.to_html(self.plain(), runs) if runs else ""

    # ── formatting ───────────────────────────────────────────────────────────

    def _selection(self):
        try:
            return self.text.index("sel.first"), self.text.index("sel.last")
        except tk.TclError:
            self._saved_lbl.config(text="Select some text first",
                                   foreground="#b45309")
            self.after(1800, lambda: self._saved_lbl.winfo_exists()
                       and self._saved_lbl.config(text=""))
            return None

    def _covered(self, tag, a, b):
        """Is every character of the selection already tagged?"""
        i = a
        while self.text.compare(i, "<", b):
            if tag not in self.text.tag_names(i):
                return False
            i = self.text.index(i + "+1c")
        return True

    def _toggle(self, tag):
        sel = self._selection()
        if not sel:
            return
        a, b = sel
        if self._covered(tag, a, b):
            self.text.tag_remove(tag, a, b)
        else:
            self.text.tag_add(tag, a, b)
        self._sync_bold_italic()
        self._changed()

    def _color(self, value):
        sel = self._selection()
        if not sel:
            return
        a, b = sel
        for name in self.text.tag_names():
            if name.startswith("fg_#"):
                self.text.tag_remove(name, a, b)
        if value.lower() != "#000000":
            self.text.tag_add(self._tag_name("fg:" + value), a, b)
        self._changed()

    def _clear(self):
        sel = self._selection()
        if not sel:
            return
        a, b = sel
        for name in self.text.tag_names():
            if name in ("b", "i", "u", "hl") or name.startswith("fg_#"):
                self.text.tag_remove(name, a, b)
        self._sync_bold_italic()
        self._changed()

    def _sync_bold_italic(self):
        """A tag carries one font, so text that is both bold and italic gets
        a third tag drawn over the other two."""
        t = self.text
        t.tag_remove("bi", "1.0", "end")
        b = t.tag_ranges("b")
        i = t.tag_ranges("i")
        for b0, b1 in zip(b[0::2], b[1::2]):
            for i0, i1 in zip(i[0::2], i[1::2]):
                lo = i0 if t.compare(i0, ">", b0) else b0
                hi = i1 if t.compare(i1, "<", b1) else b1
                if t.compare(lo, "<", hi):
                    t.tag_add("bi", lo, hi)

    # ── saving itself ────────────────────────────────────────────────────────

    def _on_modified(self, _event=None):
        if not self.text.edit_modified():
            return
        self.text.edit_modified(False)
        if not self._loading:
            self._changed()

    def _changed(self):
        self._dirty = True
        # Kept in hand as well as on screen: by the time a closing window
        # tells this frame it is going, the text box inside it has gone.
        try:
            self._latest = self.stored()
        except tk.TclError:
            pass
        if self._pending is not None:
            try:
                self.after_cancel(self._pending)
            except tk.TclError:
                pass
        self._pending = self.after(self.SAVE_AFTER_MS, self.save_now)

    def save_now(self):
        """Write the template out if it has changed.  Safe to call any time."""
        if self._pending is not None:
            try:
                self.after_cancel(self._pending)
            except tk.TclError:
                pass
            self._pending = None
        if not self._dirty:
            return
        self._dirty = False
        if self._on_save:
            try:
                self._on_save(self.stored())
            except Exception:
                self._dirty = True
                return
        try:
            self._saved_lbl.config(text="✓ Saved", foreground="#1a7a1a")
        except tk.TclError:
            pass

    def _on_destroy(self, event):
        if event.widget is not self or not self._dirty:
            return
        try:
            if self._on_save and getattr(self, "_latest", None) is not None:
                self._on_save(self._latest)
        except Exception:
            pass
        self._dirty = False


def copy_formatted(widget, text, html=""):
    """Put a message on the clipboard as plain text and, when it has
    formatting, as HTML too -- so pasting into Outlook or Word keeps the bold
    and the colors, and pasting anywhere else still gets the words."""
    if html:
        try:
            import win32clipboard
            fragment = "<!--StartFragment-->" + html + "<!--EndFragment-->"
            doc = "<html><body>" + fragment + "</body></html>"
            head = ("Version:0.9\r\nStartHTML:%010d\r\nEndHTML:%010d\r\n"
                    "StartFragment:%010d\r\nEndFragment:%010d\r\n")
            raw = doc.encode("utf-8")
            start_html = len((head % (0, 0, 0, 0)).encode("ascii"))
            frag_at = doc.index("<!--StartFragment-->") + len("<!--StartFragment-->")
            frag_end = doc.index("<!--EndFragment-->")
            start_frag = start_html + len(doc[:frag_at].encode("utf-8"))
            end_frag = start_html + len(doc[:frag_end].encode("utf-8"))
            payload = (head % (start_html, start_html + len(raw),
                               start_frag, end_frag)).encode("ascii") + raw
            fmt = win32clipboard.RegisterClipboardFormat("HTML Format")
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32clipboard.CF_UNICODETEXT, text)
                win32clipboard.SetClipboardData(fmt, payload)
            finally:
                win32clipboard.CloseClipboard()
            return
        except Exception:
            pass
    widget.clipboard_clear()
    widget.clipboard_append(text)
