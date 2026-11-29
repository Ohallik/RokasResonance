"""
concert_program_docx.py - Concert programs and family details pages as Word
documents (.docx).

Microsoft is retiring Publisher, and Publisher itself now says so across the
top of its window, so Word is where programs are made from here on.  The
Publisher builder (concert_program_pub) is still there for anyone who would
rather keep using it while it lasts.

Same content and the same two shapes as the Publisher version:

  * full page - 8.5 x 11: a boxed masthead, Tonight's Program down the left,
    Acknowledgements and Upcoming Performances boxed on the right, then the
    personnel in four columns.
  * folded booklet - Word's own "Book fold": half-letter pages that print two
    to a sheet in the right order to fold.  Cover, program, acknowledgements,
    personnel in two columns.

Written with python-docx, so Word does not have to be open (or even
installed) to make the file, and nothing here waits on Word starting up.
Everything lands as ordinary paragraphs and tables the teacher can restyle.
"""

import os

from concert_tools import (fmt_date, _lines, _time_range, marks_legend,
                           mark_name)

FONT = "Calibri"
SYMBOL_FONT = "Segoe UI Symbol"      # the personnel marks need real glyphs

_PROGRAM_FILL = "FCFAE8"
_ACK_FILL = "EBF3FC"
_UPCOMING_FILL = "F6EBFA"


def open_docx(path):
    os.startfile(os.path.abspath(path))


# ── small python-docx helpers ────────────────────────────────────────────────

def _para(container, text="", *, size=11, bold=False, align=None, font=None,
          space_after=0, italic=False, keep_next=False):
    from docx.shared import Pt
    p = container.add_paragraph()
    fmt = p.paragraph_format
    fmt.space_before = Pt(0)
    fmt.space_after = Pt(space_after)
    fmt.keep_with_next = keep_next
    if align is not None:
        p.alignment = align
    if text:
        _run(p, text, size=size, bold=bold, font=font, italic=italic)
    return p


def _run(p, text, *, size=11, bold=False, font=None, italic=False):
    from docx.shared import Pt
    from docx.oxml.ns import qn
    r = p.add_run(text)
    r.bold = bold
    r.italic = italic
    r.font.size = Pt(size)
    name = font or FONT
    r.font.name = name
    # East-Asian and symbol fallbacks, or Word swaps the font on some names.
    rpr = r._element.get_or_add_rPr()
    fonts = rpr.find(qn("w:rFonts"))
    if fonts is None:
        from docx.oxml import OxmlElement
        fonts = OxmlElement("w:rFonts")
        rpr.append(fonts)
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        fonts.set(qn(attr), name)
    return r


def _first_para(cell):
    """A table cell arrives with one empty paragraph; use it rather than
    leaving a blank line at the top of every box."""
    p = cell.paragraphs[0]
    from docx.shared import Pt
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    return p


def _shade(cell, fill):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    tcpr = cell._element.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    tcpr.append(shd)


def _cell_margins(cell, pts=6):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    tcpr = cell._element.get_or_add_tcPr()
    mar = OxmlElement("w:tcMar")
    for side in ("top", "left", "bottom", "right"):
        el = OxmlElement("w:%s" % side)
        el.set(qn("w:w"), str(int(pts * 20)))
        el.set(qn("w:type"), "dxa")
        mar.append(el)
    tcpr.append(mar)


def _columns(section, count, gap_in=0.25):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    sect = section._sectPr
    for old in sect.findall(qn("w:cols")):
        sect.remove(old)
    cols = OxmlElement("w:cols")
    cols.set(qn("w:num"), str(count))
    cols.set(qn("w:space"), str(int(gap_in * 1440)))
    sect.append(cols)


def _book_fold(doc):
    """Word's "Book fold": each side of a landscape sheet holds two pages, in
    the order that reads correctly once the stack is folded."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    settings = doc.settings.element
    el = OxmlElement("w:bookFoldPrinting")
    # The schema fixes the order of settings; these are the ones a new
    # document has that must come AFTER book fold.
    later = {qn("w:%s" % n) for n in (
        "bookFoldPrintingSheets", "drawingGridHorizontalSpacing",
        "drawingGridVerticalSpacing", "displayHorizontalDrawingGridEvery",
        "displayVerticalDrawingGridEvery", "characterSpacingControl",
        "hdrShapeDefaults", "footnotePr", "endnotePr", "compat", "docVars",
        "rsids", "mathPr", "themeFontLang", "clrSchemeMapping",
        "shapeDefaults", "decimalSymbol", "listSeparator")}
    for child in list(settings):
        if child.tag in later:
            child.addprevious(el)
            return
    settings.append(el)


def _page(section, width_in, height_in, margin_in, landscape=False):
    from docx.shared import Inches
    from docx.enum.section import WD_ORIENT
    section.orientation = WD_ORIENT.LANDSCAPE if landscape else WD_ORIENT.PORTRAIT
    section.page_width = Inches(width_in)
    section.page_height = Inches(height_in)
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(section, side, Inches(margin_in))
    section.header_distance = Inches(0.25)
    section.footer_distance = Inches(0.25)


def _new_doc():
    from docx import Document
    from docx.shared import Pt
    doc = Document()
    normal = doc.styles["Normal"]
    normal.font.name = FONT
    normal.font.size = Pt(11)
    normal.paragraph_format.space_after = Pt(0)
    return doc


def _page_break(doc):
    from docx.enum.text import WD_BREAK
    p = doc.add_paragraph()
    p.add_run().add_break(WD_BREAK.PAGE)
    return p


# ── content ──────────────────────────────────────────────────────────────────

def _masthead(concert, school_name, director):
    """[(text, size, bold)] for the title block."""
    title = (concert.get("title") or "Concert").strip()
    when = fmt_date(concert.get("concert_date"))
    span = _time_range(concert)
    out = []
    if school_name:
        out.append((school_name.upper(), 20, True))
    out.append((title, 34, True))
    out.append((when + (f", {span}" if span else ""), 13, False))
    if concert.get("location"):
        out.append((concert["location"], 13, False))
    directors = (concert.get("directors") or "").strip() or director
    if directors:
        out.append((f"Directed by {directors}", 12, False))
    guests = (concert.get("special_guests") or "").strip()
    if guests:
        out.append((f"Special Guests: {guests}", 12, False))
    return out


def _credit(piece):
    credit = (piece.get("composer") or "").strip()
    arr = (piece.get("arranger") or "").strip()
    if arr:
        credit = (credit + ", " if credit else "") + f"arr. {arr}"
    return credit


def _program_block(container, pieces_by_ensemble, width_in, *, size, head_size,
                   first=None):
    """Tonight's Program: ensemble headings, then Title ....... Composer with
    a real dot-leader tab, so the dots stay lined up however it is edited."""
    from docx.shared import Inches
    from docx.enum.text import (WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT,
                                WD_TAB_LEADER)
    p = first if first is not None else container.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _run(p, "Tonight's Program", size=head_size, bold=True)
    for ens, pieces in pieces_by_ensemble.items():
        _para(container, "", size=size)
        _para(container, ens, size=size + 1, bold=True,
              align=WD_ALIGN_PARAGRAPH.CENTER, keep_next=True)
        if not pieces:
            _para(container, "Selections to be announced", size=size,
                  italic=True, align=WD_ALIGN_PARAGRAPH.CENTER)
        for piece in pieces:
            title = (piece.get("title") or "").strip()
            credit = _credit(piece)
            line = _para(container, "", size=size)
            line.paragraph_format.tab_stops.add_tab_stop(
                Inches(width_in), WD_TAB_ALIGNMENT.RIGHT, WD_TAB_LEADER.DOTS)
            _run(line, title + ("\t" + credit if credit else ""), size=size)


def _list_block(container, heading, lines, *, size, head_size, first=None):
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    p = first if first is not None else container.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _run(p, heading, size=head_size, bold=True)
    _para(container, "", size=size)
    for ln in lines:
        _para(container, ln, size=size, align=WD_ALIGN_PARAGRAPH.CENTER)


def _personnel(doc, personnel, *, columns, name_size, sec_size, ens_size):
    """The rosters, flowing through newspaper columns.  Each ensemble starts
    a fresh column, and a section heading never sits alone at the bottom of
    one."""
    from docx.enum.section import WD_SECTION
    from docx.enum.text import WD_BREAK
    section = doc.add_section(WD_SECTION.NEW_PAGE)
    _columns(section, columns)
    first = True
    for ens, sections in personnel.items():
        head = _para(doc, "", size=ens_size, keep_next=True)
        if not first:
            head.add_run().add_break(WD_BREAK.COLUMN)
        first = False
        _run(head, ens, size=ens_size, bold=True, font=SYMBOL_FONT)
        for sec_name, members in sections:
            _para(doc, "", size=name_size, keep_next=True)
            _para(doc, sec_name, size=sec_size, bold=True, font=SYMBOL_FONT,
                  keep_next=True)
            for i, m in enumerate(members):
                _para(doc, mark_name(m), size=name_size, font=SYMBOL_FONT,
                      keep_next=(i == 0 and len(members) > 1))
    legend = marks_legend(personnel)
    if legend:
        _para(doc, "", size=name_size)
        _para(doc, legend, size=name_size - 1, font=SYMBOL_FONT, italic=True)
    return section


def _extra_page(doc, concert, *, size, head_size, columns_were=1):
    extra = [ln.strip() for ln in (concert.get("extra_info") or "").splitlines()]
    while extra and not extra[0]:
        extra.pop(0)
    while extra and not extra[-1]:
        extra.pop()
    if not extra:
        return
    from docx.enum.section import WD_SECTION
    section = doc.add_section(WD_SECTION.NEW_PAGE)
    _columns(section, 1)
    _para(doc, extra[0], size=head_size, bold=True, space_after=6)
    for ln in extra[1:]:
        _para(doc, ln, size=size, space_after=4 if ln else 0)


# ── Program ──────────────────────────────────────────────────────────────────

def build_program_docx(path, concert, pieces_by_ensemble, personnel,
                       school_name="", director="", layout="full"):
    """Create the .docx program.  Same arguments as build_program_pub."""
    from docx.shared import Inches, Pt
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.enum.table import WD_TABLE_ALIGNMENT

    doc = _new_doc()
    head = _masthead(concert, school_name, director)
    ack = _lines(concert.get("acknowledgements"))
    upc = _lines(concert.get("upcoming"))
    center = WD_ALIGN_PARAGRAPH.CENTER

    if layout == "folded":
        # The page is the HALF sheet.  With Book fold switched on, Word
        # prints two of them side by side on a landscape letter sheet.
        # (Stored as a half-letter page marked landscape: that is what Word
        # itself reads as "two of these on a landscape letter sheet".  A
        # full sheet here makes Word look for 22-inch paper.)
        margin = 0.4
        _page(doc.sections[0], 5.5, 8.5, margin, landscape=True)
        _book_fold(doc)
        width = 5.5 - 2 * margin
        # p1: front cover, with room under the title block for artwork
        spacer = _para(doc, "", size=11)
        spacer.paragraph_format.space_before = Pt(60)
        for text, size, bold in head:
            _para(doc, text, size=(26 if size == 34 else size - 1 if size > 12
                                   else size),
                  bold=bold, align=center, space_after=3)
        # p2: Tonight's Program
        _page_break(doc)
        _program_block(doc, pieces_by_ensemble, width, size=10.5, head_size=15)
        # p3: Acknowledgements + Upcoming
        _page_break(doc)
        if ack:
            _list_block(doc, "Acknowledgements", ack, size=10, head_size=14)
        if upc:
            if ack:
                _para(doc, "", size=10)
                _para(doc, "", size=10)
            _list_block(doc, "Upcoming Performances", upc, size=10,
                        head_size=14)
        if personnel:
            _personnel(doc, personnel, columns=2, name_size=10, sec_size=11,
                       ens_size=14)
        _extra_page(doc, concert, size=10.5, head_size=16)
    else:
        margin = 0.5
        _page(doc.sections[0], 8.5, 11, margin)
        full = 8.5 - 2 * margin
        # Boxed masthead across the top
        box = doc.add_table(rows=1, cols=1)
        box.style = "Table Grid"
        box.alignment = WD_TABLE_ALIGNMENT.CENTER
        cell = box.cell(0, 0)
        cell.width = Inches(full)
        _cell_margins(cell, 6)
        first = True
        for text, size, bold in head:
            p = _first_para(cell) if first else cell.add_paragraph()
            first = False
            p.alignment = center
            p.paragraph_format.space_after = Pt(2)
            _run(p, text, size=size, bold=bold)
        _para(doc, "", size=6)

        # Program down the left; acknowledgements and upcoming on the right
        left_w, right_w = 4.6, full - 4.6
        rows = 2 if (ack and upc) else 1
        grid = doc.add_table(rows=rows, cols=2)
        grid.style = "Table Grid"
        grid.alignment = WD_TABLE_ALIGNMENT.CENTER
        grid.autofit = False
        left = grid.cell(0, 0)
        if rows == 2:
            left = left.merge(grid.cell(1, 0))
        for r in range(rows):
            grid.cell(r, 0).width = Inches(left_w)
            grid.cell(r, 1).width = Inches(right_w)
        # Fill the page, the way the boxes on the Publisher cover did.
        from docx.enum.table import WD_ROW_HEIGHT_RULE
        tall = 8.9 - 0.33 * len(head)
        for r in range(rows):
            grid.rows[r].height = Inches(tall / rows)
            grid.rows[r].height_rule = WD_ROW_HEIGHT_RULE.AT_LEAST
        _shade(left, _PROGRAM_FILL)
        _cell_margins(left, 8)
        _program_block(left, pieces_by_ensemble, left_w - 0.25, size=11,
                       head_size=16, first=_first_para(left))
        right_cells = [grid.cell(r, 1) for r in range(rows)]
        blocks = [b for b in (("Acknowledgements", ack, _ACK_FILL),
                              ("Upcoming Performances", upc, _UPCOMING_FILL))
                  if b[1]]
        for cell, (heading, lines, fill) in zip(right_cells, blocks):
            _shade(cell, fill)
            _cell_margins(cell, 8)
            _list_block(cell, heading, lines, size=10, head_size=15,
                        first=_first_para(cell))
        if personnel:
            _personnel(doc, personnel, columns=4, name_size=10.5,
                       sec_size=11.5, ens_size=15)
        _extra_page(doc, concert, size=11.5, head_size=18)

    doc.save(os.path.abspath(path))
    return path


# ── Details page ─────────────────────────────────────────────────────────────

def build_details_docx(path, concert, school_name=""):
    """One-page family details sheet: masthead, What to Wear / Required
    Tutorials beside a box to draw the set-up in, then The Plan."""
    from docx.shared import Inches, Pt
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.enum.table import WD_TABLE_ALIGNMENT, WD_ROW_HEIGHT_RULE
    from concert_tools import TUTORIAL_BLURB

    doc = _new_doc()
    margin = 0.5
    _page(doc.sections[0], 8.5, 11, margin)
    full = 8.5 - 2 * margin
    center = WD_ALIGN_PARAGRAPH.CENTER

    title = (concert.get("title") or "Concert").strip()
    when = fmt_date(concert.get("concert_date"))
    span = _time_range(concert)
    _para(doc, title, size=26, bold=True, align=center, space_after=2)
    _para(doc, when + (f", {span}" if span else ""), size=13, bold=True,
          align=center, space_after=2)
    for text in (concert.get("location") or "",
                 f"Set-up: {concert['setup'].strip()}"
                 if (concert.get("setup") or "").strip() else "",
                 f"Student arrival: {concert['arrival'].strip()}"
                 if (concert.get("arrival") or "").strip() else "",
                 f"Everyone seated in the venue by: {concert['seated_by'].strip()}"
                 if (concert.get("seated_by") or "").strip() else ""):
        if text:
            _para(doc, text, size=13, align=center, space_after=2)
    _para(doc, "", size=6)

    left_w = 3.5
    grid = doc.add_table(rows=1, cols=2)
    grid.style = "Table Grid"
    grid.alignment = WD_TABLE_ALIGNMENT.CENTER
    grid.autofit = False
    grid.rows[0].height = Inches(3.3)
    grid.rows[0].height_rule = WD_ROW_HEIGHT_RULE.AT_LEAST
    left, right = grid.cell(0, 0), grid.cell(0, 1)
    left.width, right.width = Inches(left_w), Inches(full - left_w)
    _cell_margins(left, 8)
    _cell_margins(right, 8)

    first = _first_para(left)
    used_first = False

    def block(heading, lines, size=11):
        nonlocal used_first
        if used_first:
            _para(left, "", size=size)
            p = left.add_paragraph()
        else:
            p = first
            used_first = True
        p.paragraph_format.space_after = Pt(0)
        _run(p, heading, size=size, bold=True)
        for ln in lines:
            _para(left, ln, size=size)

    wear = _lines(concert.get("attire"))
    if wear:
        block("What to wear:", wear)
    reh = _lines(concert.get("rehearsals"))
    if reh:
        block("REQUIRED TUTORIALS:", reh + ["", TUTORIAL_BLURB], size=10)
    bring = _lines(concert.get("bring"))
    if bring:
        block("What to bring:", bring, size=10)
    _run(_first_para(right), "Performance set-up:", size=11, bold=True)

    _para(doc, "", size=8)
    _para(doc, "The Plan:", size=18, bold=True, space_after=4)
    for ln in _lines(concert.get("itinerary")):
        if "|" in ln:
            when_bit, what = ln.split("|", 1)
            p = _para(doc, "", size=11.5, space_after=2)
            p.paragraph_format.tab_stops.add_tab_stop(Inches(1.7))
            p.paragraph_format.left_indent = Inches(1.7)
            p.paragraph_format.first_line_indent = Inches(-1.7)
            _run(p, when_bit.strip() + "\t" + what.strip(), size=11.5)
        else:
            _para(doc, ln, size=11.5, space_after=2)
    if concert.get("perf_order"):
        _para(doc, "", size=11.5)
        _para(doc, f"Performance order: {concert['perf_order'].strip()}",
              size=11.5, bold=True)

    doc.save(os.path.abspath(path))
    return path
