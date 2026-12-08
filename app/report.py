"""รายงานประจำเดือน (รุ่น 1.11): อันดับ แผนกที่ดีขึ้นที่สุด งานแก้ไขที่เลยกำหนด Pareto และ Red Tag

- ไฟล์ PowerPoint (.pptx) สร้างด้วยกราฟของ PowerPoint เอง แก้ข้อความและกราฟต่อในที่ประชุมได้
- หน้ารายงานสำหรับพิมพ์ (บันทึกเป็น PDF จากเบราว์เซอร์) ใช้ข้อมูลชุดเดียวกัน
- สร้างอัตโนมัติวันที่ 1 ของเดือน (รายงานของเดือนก่อน) แล้วแจ้งผู้ดูแลพร้อมลิงก์ดาวน์โหลด
"""
import io
import logging
from datetime import date, datetime, timedelta

from . import insights, settings_store
from .db import MonthlyReport, Round, SessionLocal, now

logger = logging.getLogger("fives.report")
TH_MONTHS = ["", "มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน", "กรกฎาคม", "สิงหาคม",
             "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม"]
FONT = "Tahoma"          # มีในทุกเครื่อง Windows และแสดงภาษาไทยได้


def month_label(month: str) -> str:
    y, m = (int(x) for x in month.split("-"))
    return f"{TH_MONTHS[m]} {y + 543}"


def month_range(month: str) -> tuple:
    y, m = (int(x) for x in month.split("-"))
    start = date(y, m, 1)
    end = date(y + (m == 12), m % 12 + 1, 1)
    return start, end


def previous_month(today: date) -> str:
    first = today.replace(day=1) - timedelta(days=1)
    return first.strftime("%Y-%m")


def pick_round(db, month: str):
    """รอบของเดือน: รอบที่สิ้นสุดในเดือนนั้น ถ้าไม่มีใช้รอบที่สร้างในเดือนนั้น ถ้าไม่มีอีกใช้รอบล่าสุดก่อนสิ้นเดือน"""
    start, end = month_range(month)
    rounds = db.query(Round).filter(Round.status != "planned").order_by(Round.id.desc()).all()
    for r in rounds:
        if r.end_date and start <= r.end_date < end:
            return r
    for r in rounds:
        c = (r.created_at + timedelta(hours=7)).date() if r.created_at else None
        if c and start <= c < end:
            return r
    for r in rounds:
        c = (r.created_at + timedelta(hours=7)).date() if r.created_at else None
        if c and c < end:
            return r
    return None


def month_data(db, month: str) -> dict:
    rnd = pick_round(db, month)
    start, end = month_range(month)
    data = dict(month=month, label=month_label(month), round=rnd, org=settings_store.load().get("org_name", ""),
                made_at=now())
    if rnd is None:
        return data
    rk = insights.ranking(db, rnd)
    prev = db.query(Round).filter(Round.id < rnd.id, Round.status != "planned").order_by(Round.id.desc()).first()
    old = {}
    if prev is not None:
        old = {r["dept"].id: r["avg"] for r in insights.rows_of(insights.ranking(db, prev)) if r["avg"] is not None}
    ranked = []
    for r in rk["ranked"]:
        status = (r.get("form") or {}).get("status") or ""
        ranked.append(dict(rank=r["rank"], dept=r["dept"].name, avg=r["avg"], status=status,
                           delta=round(r["avg"] - old[r["dept"].id], 1) if r["dept"].id in old else None))
    unranked = [dict(dept=r["dept"].name, avg=r["avg"]) for r in rk["unranked"]]
    movers = sorted([x for x in ranked if x["delta"] is not None], key=lambda x: -x["delta"])
    rounds = insights.recent_rounds(db, 6)
    rounds = [r for r in rounds if r.id <= rnd.id]
    tr = insights.trend(db, rounds)
    acts = insights.actions(db, [rnd])
    overdue = insights.overdue_list(db, 25)
    par = insights.pareto(db, [rnd], 10)
    since = datetime(start.year, start.month, 1) - timedelta(hours=7)
    tags = insights.redtags(db, since=since)
    gaps = insights.self_gap(db, rnd)
    data.update(prev=prev, ranked=ranked, unranked=unranked, improved=[m for m in movers if m["delta"] > 0][:3],
                declined=[m for m in reversed(movers) if m["delta"] < 0][:3], trend=tr, actions=acts,
                overdue=[dict(id=a.id, dept=a.department.name, title=a.title, pic=a.pic or "-",
                              due=a.due_date.strftime("%d/%m/%Y"), days=(date.today() - a.due_date).days) for a in overdue],
                pareto=par, redtags=tags, gaps=gaps,
                factory_avg=round(sum(x["avg"] for x in ranked) / len(ranked), 1) if ranked else None)
    return data


# --------------------------------------------------------------------------- PowerPoint
def build_pptx(d: dict) -> bytes:
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
    from pptx.util import Emu, Inches, Pt

    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    blank = prs.slide_layouts[6]
    dark, accent, muted = RGBColor(0x1D, 0x2A, 0x2F), RGBColor(0x25, 0x63, 0xEB), RGBColor(0x6B, 0x72, 0x80)

    def text(slide, x, y, w, h, s, size=18, bold=False, color=dark):
        tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
        tf = tb.text_frame
        tf.word_wrap = True
        lines = s if isinstance(s, list) else [s]
        for i, line in enumerate(lines):
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            r = p.add_run()
            r.text = str(line)
            r.font.size, r.font.bold, r.font.name = Pt(size), bold, FONT
            r.font.color.rgb = color
        return tb

    def title(slide, s, sub=""):
        text(slide, 0.5, 0.3, 12.3, 0.8, s, 30, True)
        if sub:
            text(slide, 0.5, 1.0, 12.3, 0.5, sub, 14, False, muted)

    def table(slide, x, y, w, rows, widths=None, size=12):
        nr, nc = len(rows), len(rows[0])
        shape = slide.shapes.add_table(nr, nc, Inches(x), Inches(y), Inches(w), Inches(0.36 * nr))
        t = shape.table
        for ci in range(nc):
            if widths:
                t.columns[ci].width = Emu(int(Inches(w) * widths[ci] / sum(widths)))
        for ri, row in enumerate(rows):
            for ci, v in enumerate(row):
                cell = t.cell(ri, ci)
                cell.text = "" if v is None else str(v)
                for p in cell.text_frame.paragraphs:
                    for r in p.runs:
                        r.font.size, r.font.name, r.font.bold = Pt(size), FONT, ri == 0
        return t

    def style_chart(chart, legend=True):
        chart.font.name, chart.font.size = FONT, Pt(11)
        chart.has_legend = legend
        if legend:
            chart.legend.position = XL_LEGEND_POSITION.BOTTOM
            chart.legend.include_in_layout = False

    rnd = d.get("round")
    # 1. หน้าปก
    s = prs.slides.add_slide(blank)
    text(s, 0.8, 2.3, 11.5, 1.2, "รายงานผลการตรวจ 5ส ประจำเดือน", 40, True)
    text(s, 0.8, 3.4, 11.5, 0.8, d["label"], 30, False, accent)
    text(s, 0.8, 4.4, 11.5, 1.2, [d.get("org") or "", f"รอบที่ใช้: {rnd.name}" if rnd else "ยังไม่มีรอบการตรวจในเดือนนี้",
                                  f"สร้างเมื่อ {(d['made_at'] + timedelta(hours=7)).strftime('%d/%m/%Y %H:%M')} โดย 5S Vision"], 16, False, muted)
    if rnd is None:
        buf = io.BytesIO()
        prs.save(buf)
        return buf.getvalue()

    a = d["actions"]["total"]
    # 2. สรุป
    s = prs.slides.add_slide(blank)
    title(s, "สรุปภาพรวม", rnd.name)
    kpis = [("คะแนนเฉลี่ยทั้งโรงงาน", f"{d['factory_avg']:g}%" if d["factory_avg"] is not None else "-"),
            ("แผนกที่จัดอันดับ", str(len(d["ranked"]))),
            ("อัตราปิดงานแก้ไข", f"{a['rate']:g}%" if a["rate"] is not None else "-"),
            ("งานเลยกำหนด", str(len(d["overdue"]))),
            ("Red Tag ใหม่ในเดือน", str(d["redtags"]["total"])),
            ("เวลาเฉลี่ยในการปิดงาน", f"{a['avg_days']:g} วัน" if a["avg_days"] is not None else "-")]
    for i, (k, v) in enumerate(kpis):
        x, y = 0.6 + (i % 3) * 4.1, 1.8 + (i // 3) * 2.3
        box = s.shapes.add_shape(1, Inches(x), Inches(y), Inches(3.8), Inches(2.0))
        box.fill.solid()
        box.fill.fore_color.rgb = RGBColor(0xF3, 0xF4, 0xF6)
        box.line.color.rgb = RGBColor(0xE5, 0xE7, 0xEB)
        text(s, x + 0.2, y + 0.2, 3.4, 0.5, k, 14, False, muted)
        text(s, x + 0.2, y + 0.75, 3.4, 1.0, v, 34, True, accent)
    if d["improved"]:
        best = d["improved"][0]
        text(s, 0.6, 6.5, 12, 0.6, f"แผนกที่ดีขึ้นที่สุด: {best['dept']} (+{best['delta']:g} คะแนน)", 18, True)

    # 3. อันดับ
    s = prs.slides.add_slide(blank)
    title(s, "อันดับแผนก", f"เทียบกับรอบก่อน: {d['prev'].name}" if d["prev"] else "")
    rows = [["อันดับ", "แผนก", "คะแนน (%)", "ผล", "เทียบรอบก่อน"]]
    for x in d["ranked"][:14]:
        rows.append([x["rank"], x["dept"], f"{x['avg']:g}", x["status"] or "-",
                     "-" if x["delta"] is None else f"{x['delta']:+g}"])
    table(s, 0.5, 1.6, 6.6, rows, [1, 4, 2, 3, 2], 12)
    if d["ranked"]:
        cd = CategoryChartData()
        top = d["ranked"][:12]
        cd.categories = [x["dept"] for x in reversed(top)]
        cd.add_series("คะแนน (%)", [x["avg"] for x in reversed(top)])
        ch = s.shapes.add_chart(XL_CHART_TYPE.BAR_CLUSTERED, Inches(7.4), Inches(1.6), Inches(5.5), Inches(5.5), cd).chart
        style_chart(ch, False)
        ch.value_axis.maximum_scale, ch.value_axis.minimum_scale = 100, 0
        ch.plots[0].has_data_labels = True
        ch.plots[0].data_labels.number_format = '0.0'
        ch.plots[0].data_labels.number_format_is_linked = False

    # 4. ดีขึ้น / ลดลง
    s = prs.slides.add_slide(blank)
    title(s, "แผนกที่ดีขึ้นที่สุด และที่ต้องติดตาม")
    imp = [f"{i + 1}. {x['dept']}  +{x['delta']:g} คะแนน (ตอนนี้ {x['avg']:g}%)" for i, x in enumerate(d["improved"])] or ["ยังไม่มีข้อมูลรอบก่อนให้เทียบ"]
    dec = [f"{i + 1}. {x['dept']}  {x['delta']:g} คะแนน (ตอนนี้ {x['avg']:g}%)" for i, x in enumerate(d["declined"])] or ["ไม่มีแผนกที่คะแนนลดลง"]
    text(s, 0.6, 1.6, 6, 0.5, "ดีขึ้นที่สุด", 22, True, RGBColor(0x05, 0x96, 0x69))
    text(s, 0.6, 2.2, 6, 3, imp, 18)
    text(s, 6.9, 1.6, 6, 0.5, "คะแนนลดลง", 22, True, RGBColor(0xDC, 0x26, 0x26))
    text(s, 6.9, 2.2, 6, 3, dec, 18)

    # 5. แนวโน้ม
    tr = d["trend"]
    if len(tr["rounds"]) > 1 and tr["series"]:
        s = prs.slides.add_slide(blank)
        title(s, "แนวโน้มคะแนนรายแผนก", f"{len(tr['rounds'])} รอบล่าสุด")
        cd = CategoryChartData()
        cd.categories = [r.name for r in tr["rounds"]]
        for name, vals in tr["series"][:10]:
            cd.add_series(name, [v for v in vals])
        cd.add_series("เฉลี่ยทั้งโรงงาน", tr["factory"])
        ch = s.shapes.add_chart(XL_CHART_TYPE.LINE_MARKERS, Inches(0.5), Inches(1.5), Inches(12.3), Inches(5.7), cd).chart
        style_chart(ch)
        ch.value_axis.maximum_scale, ch.value_axis.minimum_scale = 100, 0

    # 6. Pareto
    par = d["pareto"]
    if par["items"]:
        s = prs.slides.add_slide(blank)
        title(s, "ข้อที่ได้คะแนนต่ำบ่อยที่สุด (Pareto)",
              f"{par['vital']} ข้อแรกคิดเป็นราว 80% ของข้อที่ได้ 1-2 ทั้งหมด {par['total']} ครั้ง")
        cd = CategoryChartData()
        cd.categories = [x["code"] for x in par["items"]]
        cd.add_series("จำนวนครั้ง", [x["count"] for x in par["items"]])
        ch = s.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(0.5), Inches(1.6), Inches(6.2), Inches(5.4), cd).chart
        style_chart(ch, False)
        ch.plots[0].has_data_labels = True
        rows = [["ข้อ", "หัวข้อ", "ครั้ง", "สะสม"]] + [[x["code"], x["text"][:60], x["count"], f"{x['cum']:g}%"] for x in par["items"][:10]]
        table(s, 6.9, 1.6, 6.0, rows, [1.2, 6, 1, 1.3], 10)

    # 7. งานแก้ไข
    s = prs.slides.add_slide(blank)
    title(s, "งานแก้ไข", f"ทั้งหมด {a['total']} งาน ปิดแล้ว {a['done']} งาน ({a['rate'] if a['rate'] is not None else '-'}%) "
                         f"เวลาเฉลี่ย {a['avg_days'] if a['avg_days'] is not None else '-'} วัน")
    deps = [e for e in d["actions"]["depts"] if e["total"]][:12]
    if deps:
        cd = CategoryChartData()
        cd.categories = [e["dept"].name for e in deps]
        cd.add_series("อัตราปิดงาน (%)", [e["rate"] or 0 for e in deps])
        ch = s.shapes.add_chart(XL_CHART_TYPE.BAR_CLUSTERED, Inches(0.5), Inches(1.6), Inches(5.8), Inches(5.5), cd).chart
        style_chart(ch, False)
        ch.value_axis.maximum_scale, ch.value_axis.minimum_scale = 100, 0
        ch.plots[0].has_data_labels = True
    rows = [["แผนก", "งาน", "เลยกำหนด", "ผู้รับผิดชอบ", "กำหนด"]]
    for x in d["overdue"][:12]:
        rows.append([x["dept"], x["title"][:50], f"{x['days']} วัน", x["pic"], x["due"]])
    if len(rows) == 1:
        rows.append(["-", "ไม่มีงานที่เลยกำหนด", "", "", ""])
    text(s, 6.6, 1.5, 6.2, 0.4, "งานที่เลยกำหนด", 16, True)
    table(s, 6.6, 1.95, 6.3, rows, [2, 5, 1.5, 2, 1.6], 10)

    # 8. Red Tag และประเมินตัวเอง
    t = d["redtags"]
    s = prs.slides.add_slide(blank)
    title(s, "Red Tag (สะสาง) และการประเมินตัวเอง")
    text(s, 0.6, 1.6, 6, 3, [f"Red Tag ที่ติดในเดือนนี้: {t['total']} รายการ",
                             f"รอตัดสิน {t['open']} (เลยกำหนด {t['overdue']}), ตัดสินแล้วรอดำเนินการ {t['decided']}, เสร็จ {t['closed']}",
                             "ผลการตัดสิน: " + (", ".join(f"{DECISIONS.get(k, k)} {v}" for k, v in t["by_decision"].items()) or "-")], 16)
    if d["gaps"]:
        rows = [["แผนก", "ประเมินตัวเอง", "กรรมการ", "ต่าง", "ข้อที่ต่างมาก"]]
        for g in d["gaps"][:10]:
            rows.append([g["dept"].name, f"{g['self_pct']:g}%", f"{g['committee_pct']:g}%", f"{g['gap']:+g}", g["big"]])
        table(s, 6.6, 1.6, 6.3, rows, [3, 2, 2, 1.4, 2], 11)
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


DECISIONS = {"dispose": "ทิ้ง/ทำลาย", "move": "ย้ายไปใช้ที่อื่น", "sell": "ขาย", "keep": "เก็บไว้ใช้ต่อ", "return": "คืนเจ้าของ/ผู้ขาย"}


def generate(db, month: str, user="system") -> MonthlyReport:
    d = month_data(db, month)
    data = build_pptx(d)
    who = user if isinstance(user, str) else (user.full_name or user.username)
    rep = MonthlyReport(month=month, round_id=d["round"].id if d.get("round") else None, data=data, created_by=who,
                        summary=dict(round=d["round"].name if d.get("round") else "", factory_avg=d.get("factory_avg"),
                                     ranked=len(d.get("ranked", [])), overdue=len(d.get("overdue", [])),
                                     best=(d.get("improved") or [{}])[0].get("dept", "")))
    db.add(rep)
    db.commit()
    return rep


_checked = {"day": None}


def auto_monthly(when: datetime, db_factory=SessionLocal, force: bool = False) -> bool:
    """เรียกจากตัวตั้งเวลาวันละครั้ง: ถ้ายังไม่มีรายงานของเดือนก่อน สร้างให้และแจ้งผู้ดูแล"""
    from . import config
    if config.DISABLE_WORKER and not force:      # ชุดทดสอบเรียกตัวตั้งเวลาเอง: สร้างรายงานเมื่อสั่งตรงเท่านั้น
        return False
    day = when.date()
    if _checked["day"] == day:
        return False
    _checked["day"] = day
    if not settings_store.load().get("report_auto", True):
        return False
    month = previous_month(day)
    with db_factory() as db:
        if db.query(MonthlyReport.id).filter(MonthlyReport.month == month).first():
            return False
        if pick_round(db, month) is None:
            return False
        try:
            rep = generate(db, month)
        except Exception:                            # noqa: BLE001 - ไม่ให้รายงานทำให้ตัวตั้งเวลาหยุด
            logger.exception("monthly report failed")
            db.rollback()
            return False
        from . import notify
        link = (settings_store.load().get("public_url") or "").rstrip("/")
        notify.alert_admin(db, f"report_{month}", f"รายงาน 5ส ประจำเดือน {month_label(month)} พร้อมแล้ว"
                           + (f"\n{link}/reports" if link else " ดาวน์โหลดที่เมนู อันดับ > รายงานประจำเดือน"), 0)
        db.commit()
        logger.info("monthly report %s created (id %s)", month, rep.id)
        return True
