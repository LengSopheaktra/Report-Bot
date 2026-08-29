"""
Generates the monthly Excel report from the SQLite database.
Layout: one block per Team, listing Week / Name / Recorded / Edited,
with a subtotal row per team and a grand total at the bottom.
"""

import sqlite3
from datetime import datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

HEADER_FILL = PatternFill(start_color="1F2937", end_color="1F2937", fill_type="solid")
TEAM_FILL = PatternFill(start_color="E5E7EB", end_color="E5E7EB", fill_type="solid")
BOLD = Font(bold=True)
HEADER_FONT = Font(bold=True, color="FFFFFF")


def export_month(db_path: str, month: str, chat_id: int):
    """month format: 'YYYY-MM'. Returns output file path, or None if no data."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    rows = conn.execute(
        """
        SELECT r.team, r.week, r.name, r.role,
               SUM(CASE WHEN s.kind='recorded' THEN 1 ELSE 0 END) AS recorded,
               SUM(CASE WHEN s.kind='edited'   THEN 1 ELSE 0 END) AS edited
        FROM roster r
        LEFT JOIN submissions s
            ON s.telegram_id = r.telegram_id AND s.chat_id = r.chat_id AND s.month = ?
        WHERE r.active = 1 AND r.chat_id = ? AND r.role != 'editor'
        GROUP BY r.telegram_id
        ORDER BY r.team, r.week, r.name
        """,
        (month, chat_id),
    ).fetchall()
    conn.close()

    if not rows:
        return None

    wb = Workbook()
    ws = wb.active
    month_label = datetime.strptime(month, "%Y-%m").strftime("%B %Y")
    ws.title = f"Report {month_label}"[:31]

    ws["A1"] = f"Video Report - {month_label}"
    ws["A1"].font = Font(bold=True, size=14)
    ws.merge_cells("A1:E1")

    headers = ["Team", "Week", "Name", "Recorded", "Edited"]
    row_idx = 3
    for col, h in enumerate(headers, start=1):
        c = ws.cell(row=row_idx, column=col, value=h)
        c.font = HEADER_FONT
        c.fill = HEADER_FILL
        c.alignment = Alignment(horizontal="center")
    row_idx += 1

    teams = {}
    for r in rows:
        teams.setdefault(r["team"], []).append(r)

    grand_total_recorded = 0
    grand_total_edited = 0

    for team in sorted(teams.keys()):
        team_start_row = row_idx
        for r in teams[team]:
            ws.cell(row=row_idx, column=1, value=r["team"])
            ws.cell(row=row_idx, column=2, value=r["week"])
            ws.cell(row=row_idx, column=3, value=r["name"])
            ws.cell(row=row_idx, column=4, value=r["recorded"] or 0)
            ws.cell(row=row_idx, column=5, value=r["edited"] or 0)
            row_idx += 1
        team_end_row = row_idx - 1

        # Subtotal row (plain computed value, not a formula, so it shows
        # correctly even in quick previews that don't recalculate formulas)
        team_recorded = sum((r["recorded"] or 0) for r in teams[team])
        team_edited = sum((r["edited"] or 0) for r in teams[team])
        ws.cell(row=row_idx, column=3, value=f"Team {team} Total").font = BOLD
        rec_cell = ws.cell(row=row_idx, column=4, value=team_recorded)
        edit_cell = ws.cell(row=row_idx, column=5, value=team_edited)
        for c in (rec_cell, edit_cell):
            c.font = BOLD
        for col in range(1, 6):
            ws.cell(row=row_idx, column=col).fill = TEAM_FILL
        grand_total_recorded += team_recorded
        grand_total_edited += team_edited
        row_idx += 2  # blank row between teams

    # Grand total
    ws.cell(row=row_idx, column=3, value="GRAND TOTAL").font = Font(bold=True, size=12)
    ws.cell(row=row_idx, column=4, value=grand_total_recorded).font = Font(bold=True, size=12)
    ws.cell(row=row_idx, column=5, value=grand_total_edited).font = Font(bold=True, size=12)

    for col, width in zip(range(1, 6), [8, 8, 24, 12, 12]):
        ws.column_dimensions[get_column_letter(col)].width = width

    out_path = f"report_{chat_id}_{month}.xlsx"
    wb.save(out_path)
    return out_path
