import io
import unicodedata
import logging
import json
import re
from datetime import datetime, timezone
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm

from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
    LongTable,
    TableStyle
)

NAVY = colors.HexColor("#10213D")
BLUE = colors.HexColor("#2563EB")
TEXT = colors.HexColor("#243247")
MUTED = colors.HexColor("#64748B")
BORDER = colors.HexColor("#DCE4EF")
LIGHT = colors.HexColor("#F1F5F9")

_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_INLINE_MD_RE = re.compile(r"(`[^`\n]+`|\*\*[^*\n]+\*\*|\*[^*\n]+\*)")
_SEP_RE = re.compile(r":?-{2,}:?")
_HEADING_RE = re.compile(r"^#{1,6}\s+")
_HR_RE = re.compile(r"[-*_]{3,}")
_BULLET_RE = re.compile(r"^[-*+]\s+")
_ERROR_RE = re.compile(r"\b(ERROR|FATAL|CRITICAL)\b", re.IGNORECASE)
_WARN_RE = re.compile(r"\b(WARN|WARNING)\b", re.IGNORECASE)

STYLES = {
    "title": ParagraphStyle(
        "ReportTitle",
        fontName="Helvetica-Bold",
        fontSize=27,
        leading=33,
        textColor=NAVY,
        spaceAfter=12
    ),
    "subtitle": ParagraphStyle(
        "ReportSubtitle",
        fontName="Helvetica",
        fontSize=10,
        leading=15,
        textColor=MUTED,
        spaceAfter=12
    ),
    "section": ParagraphStyle(
        "ReportSection",
        fontName="Helvetica-Bold",
        fontSize=16,
        leading=21,
        textColor=NAVY,
        spaceBefore=19,
        spaceAfter=10,
        keepWithNext=True
    ),
    "heading": ParagraphStyle(
        "ReportHeading",
        fontName="Helvetica-Bold",
        fontSize=11,
        leading=16,
        textColor=BLUE,
        spaceBefore=10,
        spaceAfter=6,
        keepWithNext=True
    ),
    "body": ParagraphStyle(
        "ReportBody",
        fontName="Helvetica",
        fontSize=9.5,
        leading=15,
        textColor=TEXT,
        spaceAfter=6,
        splitLongWords=True
    ),
    "bullet": ParagraphStyle(
        "ReportBullet",
        fontName="Helvetica",
        fontSize=9.5,
        leading=15,
        leftIndent=13,
        firstLineIndent=-8,
        textColor=TEXT,
        spaceAfter=5
    ),
    "table": ParagraphStyle(
        "ReportTable",
        fontName="Helvetica",
        fontSize=8,
        leading=12,
        textColor=TEXT,
        splitLongWords=True
    ),
    "table_header": ParagraphStyle(
        "ReportTableHeader",
        fontName="Helvetica-Bold",
        fontSize=8,
        leading=12,
        textColor=colors.white,
        splitLongWords=True
    ),
    "log": ParagraphStyle(
        "ReportLog",
        fontName="Courier",
        fontSize=8,
        leading=12,
        textColor=TEXT,
        backColor=LIGHT,
        borderPadding=5,
        spaceAfter=4,
        splitLongWords=True
    )
}



def normalize(value):
    text = str(value if value is not None else "Not available")

    text = unicodedata.normalize("NFKC", text)

    replacements = {
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u2212": "-",
        "\u2192": "->",
        "\u2190": "<-",
        "\u2265": ">=",
        "\u2264": "<=",
        "\u2713": "[OK]",
        "\u2717": "[X]",
        "\u26a0": "Warning",
        "\u2022": "-",
        "\u200b": "",
        "\ufeff": ""
    }

    for old, replacement in replacements.items():
        text = text.replace(old, replacement)

    text = _BR_RE.sub("\n", text)

    text = "".join(
        char for char in text
        if char in "\n\t" or ord(char) >= 32
    )

    return text.encode(
        "cp1252", errors="backslashreplace"
    ).decode("cp1252")


def inline_markup(value):
    text = normalize(value)

    parts = _INLINE_MD_RE.split(text)
    result = []

    for part in parts:
        if part.startswith("**") and part.endswith("**"):
            result.append(
                "<b>" + escape(part[2:-2]) + "</b>"
            )

        elif part.startswith("`") and part.endswith("`"):
            result.append(
                '<font name="Courier">'
                + escape(part[1:-1])
                + "</font>"
            )

        elif part.startswith("*") and part.endswith("*"):
            result.append(
                "<i>" + escape(part[1:-1]) + "</i>"
            )

        else:
            result.append(escape(part))

    return "".join(result).replace("\n", "<br/>")


def paragraph(value, style="body"):
    try:
        content = (
            escape(normalize(value))
            if style == "log"
            else inline_markup(value)
        )

        return Paragraph(
            content or "&#160;",
            STYLES[style]
        )

    except Exception:
        return Paragraph(
            escape(normalize(value)) or "&#160;",
            STYLES[style]
        )


def make_table(rows, width):
    columns = len(rows[0])

    if not 2 <= columns <= 6:
        raise ValueError("Unsupported table column count")

    if any(len(row) != columns for row in rows):
        raise ValueError("Inconsistent table columns")

    weights = []

    for column in range(columns):
        lengths = [
            len(str(row[column]))
            for row in rows
        ]

        average = sum(lengths) / len(lengths)

        weights.append(
            max(12, min(average, 100)) ** 0.5
        )

    total = sum(weights)

    widths = [
        width * weight / total
        for weight in weights
    ]

    data = [
        [
            paragraph(
                cell,
                "table_header" if i == 0 else "table"
            )
            for cell in row
        ]
        for i, row in enumerate(rows)
    ]

    table = LongTable(
        data,
        colWidths=widths,
        repeatRows=1,
        splitByRow=1,
        splitInRow=1,
        hAlign="LEFT"
    )

    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1),
         [colors.white, LIGHT]),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.35, BORDER),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6)
    ]))

    return table


def table_cells(line):
    return [
        cell.strip()
        for cell in line.strip()[1:-1].split("|")
    ]


def is_separator(cells):
    return bool(cells) and all(
        _SEP_RE.fullmatch(cell)
        for cell in cells
    )


def render_markdown(story, value, width):
    lines = normalize(value).splitlines()

    index = 0
    in_code = False

    while index < len(lines):
        line = lines[index].strip()

        if line.startswith("```"):
            in_code = not in_code
            index += 1
            continue

        if in_code:
            story.append(paragraph(line, "log"))
            index += 1
            continue

        if not line:
            index += 1
            continue

        if line.startswith("|") and line.endswith("|"):
            raw = []

            while index < len(lines):
                current = lines[index].strip()

                if not (
                    current.startswith("|")
                    and current.endswith("|")
                ):
                    break

                raw.append(current)
                index += 1

            parsed = [table_cells(row) for row in raw]

            valid = (
                len(parsed) >= 3
                and is_separator(parsed[1])
                and 2 <= len(parsed[0]) <= 6
                and all(
                    len(row) == len(parsed[0])
                    for row in parsed
                )
            )

            if valid:
                rows = [
                    row for row in parsed
                    if not is_separator(row)
                ]

                try:
                    story.append(make_table(rows, width))

                except Exception:
                    valid = False

            if not valid:
                for row in parsed:
                    if not is_separator(row):
                        story.append(
                            paragraph(
                                " | ".join(row),
                                "body"
                            )
                        )

            story.append(Spacer(1, 5))
            continue

        if _HEADING_RE.match(line):
            heading = _HEADING_RE.sub("", line)
            story.append(paragraph(heading, "heading"))

        elif _HR_RE.fullmatch(line):
            story.append(Spacer(1, 4))

        elif _BULLET_RE.match(line):
            content = _BULLET_RE.sub("", line)
            story.append(paragraph("- " + content, "bullet"))

        elif line.startswith(">"):
            story.append(paragraph(line.lstrip("> ").strip()))

        else:
            story.append(paragraph(line))

        index += 1


def page_design(canvas, doc):
    width, height = A4

    canvas.saveState()

    canvas.setFillColor(NAVY)
    canvas.rect(
        0, height - 23 * mm,
        width, 23 * mm,
        fill=1, stroke=0
    )

    canvas.setFillColor(BLUE)
    canvas.roundRect(
        18 * mm,
        height - 17 * mm,
        11 * mm,
        11 * mm,
        3 * mm,
        fill=1,
        stroke=0
    )

    canvas.setFillColor(colors.white)
    canvas.setFont("Helvetica-Bold", 19)
    canvas.drawCentredString(
        23.5 * mm,
        height - 14 * mm,
        "S"
    )

    canvas.setFont("Helvetica-Bold", 15)
    canvas.drawString(
        33 * mm,
        height - 10 * mm,
        "SentinelAI"
    )

    canvas.setFont("Helvetica", 8)
    canvas.drawString(
        33 * mm,
        height - 15 * mm,
        "INCIDENT INTELLIGENCE PLATFORM"
    )

    canvas.setStrokeColor(BORDER)
    canvas.line(
        18 * mm, 17 * mm,
        width - 18 * mm, 17 * mm
    )

    canvas.setFillColor(MUTED)
    canvas.setFont("Helvetica", 8)

    canvas.drawString(
        18 * mm,
        11 * mm,
        "SentinelAI | AI-assisted investigation report"
    )

    canvas.drawRightString(
        width - 18 * mm,
        11 * mm,
        f"Page {doc.page}"
    )

    canvas.restoreState()


def generate_formatted_pdf(report):
    buffer = io.BytesIO()

    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=18 * mm,
        leftMargin=18 * mm,
        topMargin=32 * mm,
        bottomMargin=24 * mm,
        title="SentinelAI Incident Investigation Report",
        author="SentinelAI"
    )

    incident_id = report.get(
        "incident_id",
        report.get("id", "N/A")
    )

    generated = datetime.now(
        timezone.utc
    ).strftime("%d %B %Y, %H:%M UTC")

    story = [
        paragraph("Incident Investigation Report", "title"),
        paragraph(
            f"Incident reference: INC-{incident_id}",
            "subtitle"
        ),
        paragraph(
            f"Report generated: {generated}",
            "subtitle"
        ),
        paragraph(
            "This report contains AI-assisted findings and "
            "recommended actions. Validate the findings before "
            "making production changes."
        )
    ]


    logs = str(report.get("logs") or "")
    log_lines = [
        line for line in logs.splitlines()
        if line.strip()
    ]

    errors = sum(
        bool(_ERROR_RE.search(line))
        for line in log_lines
    )

    warnings = sum(
        bool(_WARN_RE.search(line))
        for line in log_lines
    )

    story.append(paragraph("Executive Overview", "section"))

    story.append(make_table([
        ["Investigation metric", "Value"],
        ["Incident reference", f"INC-{incident_id}"],
        ["Production log entries", str(len(log_lines))],
        ["Error / critical entries", str(errors)],
        ["Warning entries", str(warnings)],
        ["Analysis status", "AI investigation generated"],
        ["Root cause status", "Requires human verification"]
    ], doc.width))

    sections = [
        ("01 / Log Analysis", "log_analysis"),
        ("02 / Root Cause Investigation", "root_cause"),
        ("03 / Recommended Actions", "solution")
    ]

    for title, key in sections:
        story.append(paragraph(title, "section"))

        render_markdown(
            story,
            report.get(key),
            doc.width
        )

    story.append(
        paragraph("04 / Supporting References", "section")
    )

    sources = report.get("rag_sources") or []

    if isinstance(sources, str):
        try:
            sources = json.loads(sources)
        except ValueError:
            sources = [sources]

    if not isinstance(sources, list):
        sources = [sources]

    if sources:
        for source in sources:
            story.append(
                paragraph("- " + str(source), "bullet")
            )
    else:
        story.append(
            paragraph("No supporting references returned.")
        )

    story.append(
        paragraph("05 / Original Production Logs", "section")
    )

    for line in normalize(
        report.get("logs")
    ).splitlines():
        story.append(
            paragraph(line or " ", "log")
        )

    doc.build(
        story,
        onFirstPage=page_design,
        onLaterPages=page_design
    )

    return buffer.getvalue()


def generate_plain_pdf(report):
    buffer = io.BytesIO()

    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=18 * mm,
        leftMargin=18 * mm,
        topMargin=32 * mm,
        bottomMargin=24 * mm,
        title="SentinelAI Incident Investigation Report",
        author="SentinelAI"
    )

    incident_id = report.get(
        "incident_id",
        report.get("id", "N/A")
    )

    story = [
        paragraph("Incident Investigation Report", "title"),
        paragraph(f"Incident reference: INC-{incident_id}", "subtitle"),
        paragraph(
            "AI-assisted findings. Validate recommendations "
            "before making production changes."
        )
    ]

    fields = [
        ("01 / Log Analysis", "log_analysis"),
        ("02 / Root Cause Investigation", "root_cause"),
        ("03 / Recommended Actions", "solution"),
        ("04 / Supporting References", "rag_sources"),
        ("05 / Original Production Logs", "logs")
    ]

    for title, key in fields:
        story.append(paragraph(title, "section"))

        value = normalize(report.get(key))

        for line in value.splitlines():
            if not line.strip():
                continue

            # Small escaped paragraphs avoid complex layout failures.
            for offset in range(0, len(line), 500):
                story.append(
                    Paragraph(
                        escape(line[offset:offset + 500]),
                        STYLES["body"]
                    )
                )

    doc.build(
        story,
        onFirstPage=page_design,
        onLaterPages=page_design
    )

    return buffer.getvalue()


def generate_pdf(report):
    try:
        return generate_formatted_pdf(report)

    except Exception as exc:
        logging.warning(
            "Formatted PDF failed (%s); using plain PDF fallback.",
            type(exc).__name__
        )

        return generate_plain_pdf(report)
