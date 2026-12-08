"""แบบตรวจ 5ส ในรูปแบบไฟล์ Excel ของโรงงาน (แผ่น Audit Form / Summary / Action Plan ต่อแบบ)

- build_workbook: สร้างไฟล์ของแผนกในรอบหนึ่ง (กรอกคะแนน ผู้ตรวจ และงานแก้ไขให้) หรือแบบฟอร์มเปล่าสำหรับพิมพ์ไปตรวจ
- แผ่น Summary ใช้สูตรเดียวกับไฟล์ของโรงงาน: คะแนนเต็ม = จำนวนข้อ x 4, ร้อยละ = คะแนนได้ ÷ คะแนนเต็ม, สถานะตามเกณฑ์ของแบบ
- ไฟล์ที่สร้างอัปโหลดกลับที่หน้า แบบตรวจในพื้นที่ ได้ (forms.parse_xlsx อ่านได้)
"""
import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from . import forms as forms_mod

THIN = Side(style="thin", color="999999")
BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
HEAD = PatternFill("solid", fgColor="1F3864")
CAT = PatternFill("solid", fgColor="FFE699")
SOFT = PatternFill("solid", fgColor="F2F2F2")
WRAP = Alignment(wrap_text=True, vertical="top")
CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
CAT_NAMES = {"S1": "ส1 สะสาง / Seiri = Sort", "S2": "ส2 สะดวก / Seiton = Set in Order", "S3": "ส3 สะอาด / Seiso = Shine",
             "S4": "ส4 สร้างมาตรฐาน / Seiketsu = Standardize", "S5": "ส5 สร้างวินัย / Shitsuke = Sustain"}


def _sheet_name(prefix: str, suffix: str, used: set) -> str:
    base = f"{prefix} - {suffix}"
    for ch in '[]:*?/\\':
        base = base.replace(ch, " ")
    name = base[:31]
    i = 2
    while name in used:
        name = f"{base[:28]} {i}"
        i += 1
    used.add(name)
    return name


def _status_formula(pct_cell: str, count_expr: str, items_cell: str, meta: dict) -> str:
    bands, other = forms_mod._bands_of(meta)
    expr = f'"{other}"'
    for v, t in reversed(bands):
        expr = f'IF({pct_cell}>={v:g}%,"{t}",{expr})'
    pending = (meta or {}).get("pending_label") or "รอประเมิน"
    return f'=IF(COUNT({count_expr})<{items_cell},"{pending}",{expr})'


def _audit_sheet(ws, form: dict, header: dict, values: dict, notes: dict):
    ws.sheet_view.showGridLines = False
    widths = [7, 38, 26, 26, 26, 26, 10, 26]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.merge_cells("A1:H1")
    ws["A1"] = form["title"]
    ws["A1"].font = Font(bold=True, size=14, color="1F3864")
    ws["A1"].alignment = CENTER
    labels = [("A3", "A3:B3", "ผู้ตรวจ / Evaluator", "A4", "A4:B4", header.get("evaluator", "")),
              ("C3", "C3:D3", "พื้นที่ / Area", "C4", "C4:D4", header.get("area", "")),
              ("E3", "E3:F3", "แผนก / Department", "E4", "E4:F4", header.get("dept", "")),
              ("G3", "G3:H3", "วันที่ / Date", "G4", "G4:H4", header.get("date", ""))]
    for lc, lr, lt, vc, vr, vt in labels:
        ws.merge_cells(lr)
        ws.merge_cells(vr)
        ws[lc] = lt
        ws[lc].font = Font(bold=True, color="FFFFFF")
        ws[lc].fill = HEAD
        ws[lc].alignment = CENTER
        ws[vc] = vt
        ws[vc].alignment = CENTER
        for row in ws[lr] + ws[vr]:
            for c in row:
                c.border = BOX
    heads = ["ข้อ / Item", "หัวข้อตรวจ / Audit Item", "1 Poor / ไม่ดี", "2 Fair / พอใช้", "3 Good / ดี",
             "4 Excellent / ดีมาก", "คะแนน / Score", "หมายเหตุ / Comment"]
    for i, h in enumerate(heads, 1):
        c = ws.cell(row=6, column=i, value=h)
        c.font, c.fill, c.alignment, c.border = Font(bold=True, color="FFFFFF"), HEAD, CENTER, BOX
    dv = DataValidation(type="whole", operator="between", formula1="1", formula2="4", allow_blank=True,
                        error="คะแนน 1 ถึง 4 เท่านั้น", errorTitle="คะแนนไม่ถูกต้อง")
    ws.add_data_validation(dv)
    row, ranges, cat = 7, {}, None
    for it in form["items"]:
        c = forms_mod.crit_of(it["no"])
        if c != cat:
            cat = c
            ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=8)
            cell = ws.cell(row=row, column=1, value=CAT_NAMES.get(c, c))
            cell.font, cell.fill = Font(bold=True), CAT
            for col in range(1, 9):
                ws.cell(row=row, column=col).border = BOX
            row += 1
        text = it["text"] + (f" / {it['text_en']}" if it.get("text_en") else "")
        vals = [it["no"], text] + list(it["levels"])[:4] + [values.get(it["no"]), notes.get(it["no"], "")]
        for col, v in enumerate(vals, 1):
            cell = ws.cell(row=row, column=col, value=v)
            cell.border, cell.alignment = BOX, (CENTER if col in (1, 7) else WRAP)
        ws.cell(row=row, column=7).fill = SOFT
        dv.add(ws.cell(row=row, column=7))
        ranges.setdefault(c, []).append(row)
        row += 1
    ws.freeze_panes = "C7"
    ws.print_options.horizontalCentered = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    return ranges


def _summary_sheet(ws, form: dict, audit_name: str, ranges: dict, meta: dict):
    ws.sheet_view.showGridLines = False
    for i, w in enumerate([34, 14, 16, 16, 12, 30], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.merge_cells("A1:F1")
    ws["A1"] = f"{form['title']} SUMMARY"
    ws["A1"].font = Font(bold=True, size=14, color="1F3864")
    ws["A1"].alignment = CENTER
    heads = ["หมวด / Category", "จำนวนข้อ / Items", "คะแนนเต็ม / Max", "คะแนนได้ / Actual", "ร้อยละ / %", "สถานะ / Status"]
    for i, h in enumerate(heads, 1):
        c = ws.cell(row=3, column=i, value=h)
        c.font, c.fill, c.alignment, c.border = Font(bold=True, color="FFFFFF"), HEAD, CENTER, BOX
    q = f"'{audit_name}'"
    row, all_ranges = 4, []
    for code in ("S1", "S2", "S3", "S4", "S5"):
        rows = ranges.get(code)
        if not rows:
            continue
        rng = f"{q}!G{rows[0]}:G{rows[-1]}"
        all_ranges.append(rng)
        vals = [CAT_NAMES.get(code, code).split(" / ")[0] + " " + CAT_NAMES.get(code, "").split("= ")[-1], len(rows),
                f"=B{row}*4", f"=SUM({rng})", f"=IFERROR(D{row}/C{row},0)", _status_formula(f"E{row}", rng, f"B{row}", meta)]
        for col, v in enumerate(vals, 1):
            cell = ws.cell(row=row, column=col, value=v)
            cell.border, cell.alignment = BOX, (WRAP if col == 1 else CENTER)
        ws.cell(row=row, column=5).number_format = "0.0%"
        row += 1
    first, last = 4, row - 1
    total = ["รวม / Total", f"=SUM(B{first}:B{last})", f"=SUM(C{first}:C{last})", f"=SUM(D{first}:D{last})",
             f"=IFERROR(D{row}/C{row},0)", _status_formula(f"E{row}", ",".join(all_ranges), f"B{row}", meta)]
    for col, v in enumerate(total, 1):
        cell = ws.cell(row=row, column=col, value=v)
        cell.border, cell.font, cell.fill = BOX, Font(bold=True), CAT
        cell.alignment = WRAP if col == 1 else CENTER
    ws.cell(row=row, column=5).number_format = "0.0%"
    ws.merge_cells(start_row=row + 2, start_column=1, end_row=row + 2, end_column=6)
    ws.cell(row=row + 2, column=1, value="เกณฑ์สถานะ: " + forms_mod.bands_text(meta)).alignment = WRAP


def _plan_sheet(ws, form: dict, actions: list):
    ws.sheet_view.showGridLines = False
    for i, w in enumerate([6, 40, 40, 40, 18, 14, 40], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.merge_cells("A1:G1")
    ws["A1"] = f"{form['title'].replace(' AUDIT', '')} FINDING / CORRECTIVE ACTION PLAN"
    ws["A1"].font = Font(bold=True, size=14, color="1F3864")
    ws["A1"].alignment = CENTER
    heads = ["No.", "Finding / Gap", "5 Why Analysis / Root Cause", "Permanent Action", "PIC", "Due Date", "Evidence / Verify"]
    for i, h in enumerate(heads, 1):
        c = ws.cell(row=3, column=i, value=h)
        c.font, c.fill, c.alignment, c.border = Font(bold=True, color="FFFFFF"), HEAD, CENTER, BOX
    rows = actions or [{}] * 5
    for n, a in enumerate(rows, 1):
        vals = [n, a.get("finding", ""), a.get("root_cause", ""), a.get("action", ""), a.get("pic", ""),
                a.get("due", ""), a.get("evidence", "")]
        for col, v in enumerate(vals, 1):
            cell = ws.cell(row=3 + n, column=col, value=v)
            cell.border, cell.alignment = BOX, (CENTER if col in (1, 6) else WRAP)


def build_workbook(sections: list) -> bytes:
    """sections = [dict(form=dict(title, items), meta, header, values {ข้อ: คะแนน}, notes, actions [...])] ต่อแบบ"""
    wb = Workbook()
    wb.remove(wb.active)
    used = set()
    for sec in sections:
        form = sec["form"]
        prefix = sec.get("prefix") or form["title"].replace(" 5S AUDIT", "").title()
        audit = wb.create_sheet(_sheet_name(prefix, "Audit Form", used))
        ranges = _audit_sheet(audit, form, sec.get("header") or {}, sec.get("values") or {}, sec.get("notes") or {})
        _summary_sheet(wb.create_sheet(_sheet_name(prefix, "Summary", used)), form, audit.title, ranges, sec.get("meta"))
        _plan_sheet(wb.create_sheet(_sheet_name(prefix, "Action Plan", used)), form, sec.get("actions") or [])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def form_from_checklist(items: list, meta: dict, area_type: str) -> dict:
    """ข้อของแบบจากรายการตรวจของรอบ ให้อยู่ในรูปเดียวกับ forms_data (no, text, levels)"""
    out = []
    for k in items:
        no = k["code"][len(k.get("form") or ""):] if k.get("form") else k["code"][-3:]
        out.append(dict(no=no, text=k["text"], text_en=k.get("text_en", ""), levels=list(k.get("levels") or [""] * 4),
                        code=k["code"]))
    return dict(title=(meta or {}).get("title") or f"{area_type} 5S AUDIT", items=out)
