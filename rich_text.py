"""
rich_text.py - Bold, italic, underline, color and highlight on an email
template, kept with the template's words.

A template is stored as one string in the column it always lived in.  When it
carries formatting, the words come first, exactly as before, followed by one
marker line and a compact list of runs:

    Dear families, ...
    <marker>[["b", 0, 13], ["fg:#c00000", 40, 52]]

Keeping it in the same string means the formatting goes wherever the wording
goes -- into next year's copy of the trip, into the next concert's first
draft -- without a second column to remember at every one of those places.
Anything that wants only the words calls ``split`` and ignores the runs.

Runs are ``[tag, start, end]`` in characters from the start of the text.  Tags:
"b", "i", "u", "hl" (yellow highlight) and "fg:#rrggbb".
"""

import html as _html
import json

# An invisible separator character leads the marker, so the line could never
# be something a teacher typed.
MARK = "\n⁣RokaFormat:"

SIMPLE_TAGS = ("b", "i", "u", "hl")
HIGHLIGHT = "#fff2a8"


def _valid(tag):
    if tag in SIMPLE_TAGS:
        return True
    if isinstance(tag, str) and tag.startswith("fg:#") and len(tag) == 10:
        try:
            int(tag[4:], 16)
            return True
        except ValueError:
            return False
    return False


def split(stored):
    """``(text, runs)`` from a stored template.  Plain text has no runs."""
    stored = stored or ""
    at = stored.find(MARK)
    if at < 0:
        return stored, []
    text, raw = stored[:at], stored[at + len(MARK):]
    runs = []
    try:
        for item in json.loads(raw):
            tag, start, end = item[0], int(item[1]), int(item[2])
            start, end = max(0, start), min(len(text), end)
            if _valid(tag) and end > start:
                runs.append([tag, start, end])
    except (ValueError, TypeError, IndexError):
        runs = []
    return text, runs


def plain(stored):
    """Just the words."""
    return split(stored)[0]


def join(text, runs):
    """The string to store.  With no runs it is the plain text, unchanged."""
    text = text or ""
    keep = [[t, int(a), min(int(b), len(text))] for t, a, b in (runs or [])
            if _valid(t) and min(int(b), len(text)) > int(a) >= 0]
    if not keep:
        return text
    return text + MARK + json.dumps(sorted(keep, key=lambda r: (r[1], r[2], r[0])),
                                    separators=(",", ":"))


def to_html(text, runs, font="Calibri", size_pt=11):
    """The message as HTML for Outlook: same words, same line breaks, with
    the formatting applied."""
    text = text or ""
    n = len(text)
    marks = [set() for _ in range(n)]
    for tag, start, end in runs or []:
        for i in range(max(0, start), min(n, end)):
            if tag.startswith("fg:"):
                # One color per character: the later run wins.
                marks[i] = {t for t in marks[i] if not t.startswith("fg:")}
            marks[i].add(tag)

    def open_tags(tags):
        out, close = "", ""
        style = []
        for t in sorted(tags):
            if t.startswith("fg:"):
                style.append("color:%s" % t[3:])
            elif t == "hl":
                style.append("background-color:%s" % HIGHLIGHT)
        if style:
            out += '<span style="%s">' % ";".join(style)
            close = "</span>" + close
        for t, el in (("b", "b"), ("i", "i"), ("u", "u")):
            if t in tags:
                out += "<%s>" % el
                close = "</%s>" % el + close
        return out, close

    parts, i = [], 0
    while i < n:
        j = i
        while j < n and marks[j] == marks[i]:
            j += 1
        chunk = _html.escape(text[i:j]).replace("\n", "<br>\n")
        # Runs of spaces survive as typed (an indented line stays indented).
        chunk = chunk.replace("  ", " &nbsp;")
        opener, closer = open_tags(marks[i])
        parts.append(opener + chunk + closer)
        i = j
    return ('<div style="font-family:%s,Arial,sans-serif;font-size:%gpt">%s</div>'
            % (font, size_pt, "".join(parts)))
