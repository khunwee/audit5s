"""หน้าใหม่ของรุ่น 1.11 สำหรับผู้บริหารและผู้ดูแล

- /insights         Dashboard เชิงลึก
- /reports          รายงานประจำเดือน (PowerPoint และหน้าพิมพ์เป็น PDF)
- /admin/learn      AI เรียนจากกรรมการ
- /admin/cloud      ที่เก็บภาพ Supabase Storage
"""
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from . import blobstore, charts, insights, learn, report, settings_store
from .db import AiExample, MonthlyReport, Photo, Round, get_db, log, now
from .security import admin_user, can, current_user, dept_ids, need
from .web import flash, render

router = APIRouter()


async def form_data(request: Request):
    return await request.form()


def _int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _may_rank(user, rnd, s) -> bool:
    return can(user, "rank_live") or s["ranking_visibility"] == "always" or rnd.status == "closed"


# --------------------------------------------------------------------------- Dashboard เชิงลึก
@router.get("/insights", response_class=HTMLResponse)
def insights_page(request: Request, n: int = 6, round: int = 0, group: str = "", user=Depends(current_user), db=Depends(get_db)):
    s = settings_store.load()
    see_all = can(user, "view_all") or bool(s.get("member_see_all"))
    n = max(2, min(n, 12))
    rounds = [r for r in insights.recent_rounds(db, n) if _may_rank(user, r, s)]
    all_rounds = db.query(Round).filter(Round.status != "planned").order_by(Round.id.desc()).all()
    rnd = db.get(Round, round) if round else (rounds[-1] if rounds else None)
    if rnd is not None and not _may_rank(user, rnd, s):
        rnd = None
    from .db import Department
    allowed = None if see_all else dept_ids(user)
    if group:
        ids = {d.id for d in db.query(Department).filter(Department.group_name == group).all()}
        allowed = ids if allowed is None else allowed & ids
    groups = sorted({d.group_name for d in db.query(Department).all() if d.group_name})
    ctx = dict(rounds=rounds, all_rounds=all_rounds, rnd=rnd, n=n, group=group, groups=groups, charts=charts)
    if rnd is None:
        return render(request, "insights.html", user, db, **ctx)
    tr = insights.trend(db, rounds, allowed)
    rd = insights.radar(db, rnd, allowed)
    par = insights.pareto(db, [rnd])
    par_all = insights.pareto(db, rounds)
    acts = insights.actions(db, rounds)
    if allowed is not None:
        acts["depts"] = [e for e in acts["depts"] if e["dept"] and e["dept"].id in allowed]
    ctx.update(tr=tr, rd=rd, par=par, par_all=par_all, acts=acts, gaps=insights.self_gap(db, rnd),
               tags=insights.redtags(db, allowed),
               trend_svg=charts.line_chart([r.name for r in tr["rounds"]],
                                           [(name, vals, None) for name, vals in tr["series"][:12]]
                                           + [("เฉลี่ยโรงงาน", tr["factory"], "#111827")]),
               pareto_svg=charts.pareto_chart([e["code"] for e in par["items"]], [e["count"] for e in par["items"]]),
               pareto_all_svg=charts.pareto_chart([e["code"] for e in par_all["items"]], [e["count"] for e in par_all["items"]]),
               factory_radar=charts.radar_chart(rd["axes"], [("เฉลี่ยโรงงาน", rd["factory"], "#2563EB")], 300),
               radars=[(x, charts.radar_chart(rd["axes"], [(x["dept"].name, x["values"], charts.color(i)),
                                                           ("เฉลี่ยโรงงาน", rd["factory"], "#9CA3AF")], 230))
                       for i, x in enumerate(rd["depts"])],
               close_svg=charts.hbar_chart([e["dept"].name for e in acts["depts"] if e["dept"]],
                                           [e["rate"] for e in acts["depts"] if e["dept"]],
                                           colors=["#059669" if (e["rate"] or 0) >= 80 else "#D97706" if (e["rate"] or 0) >= 50 else "#DC2626"
                                                   for e in acts["depts"] if e["dept"]]))
    return render(request, "insights.html", user, db, **ctx)


# --------------------------------------------------------------------------- รายงานประจำเดือน
@router.get("/reports", response_class=HTMLResponse)
def reports_page(request: Request, user=Depends(need("export")), db=Depends(get_db)):
    reps = (db.query(MonthlyReport.id, MonthlyReport.month, MonthlyReport.created_at, MonthlyReport.created_by,
                     MonthlyReport.summary).order_by(MonthlyReport.month.desc(), MonthlyReport.id.desc()).limit(36).all())
    today = (now() + timedelta(hours=7)).date()
    months = []
    y, m = today.year, today.month
    for _ in range(12):
        months.append(f"{y:04d}-{m:02d}")
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return render(request, "reports.html", user, db, reps=reps, months=months, label=report.month_label,
                  prev=report.previous_month(today))


@router.post("/reports/generate")
def reports_generate(request: Request, form=Depends(form_data), user=Depends(need("export")), db=Depends(get_db)):
    month = (form.get("month") or "").strip()[:7]
    try:
        report.month_range(month)
    except (ValueError, IndexError):
        flash(request, "เลือกเดือนของรายงาน", "err")
        return RedirectResponse("/reports", 303)
    rep = report.generate(db, month, user)
    log(db, user, "monthly_report", f"{month} ({rep.summary.get('round') or 'ไม่มีรอบ'})")
    db.commit()
    flash(request, f"สร้างรายงานเดือน {report.month_label(month)} แล้ว" + ("" if rep.round_id else " (ยังไม่มีรอบการตรวจในเดือนนี้)"))
    return RedirectResponse("/reports", 303)


@router.get("/reports/{rid}.pptx")
def reports_download(rid: int, user=Depends(need("export")), db=Depends(get_db)):
    rep = db.get(MonthlyReport, rid)
    if rep is None or not rep.data:
        raise HTTPException(404, "ไม่พบรายงานนี้")
    name = f"5S_report_{rep.month}.pptx"
    return Response(rep.data, media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
                    headers={"Content-Disposition": f"attachment; filename={name}"})


@router.get("/reports/print", response_class=HTMLResponse)
def reports_print(request: Request, month: str = "", user=Depends(need("export")), db=Depends(get_db)):
    """หน้ารายงานสำหรับพิมพ์หรือบันทึกเป็น PDF (กด Ctrl+P แล้วเลือก Save as PDF)"""
    month = month or report.previous_month((now() + timedelta(hours=7)).date())
    try:
        report.month_range(month)
    except (ValueError, IndexError):
        raise HTTPException(400, "รูปแบบเดือนไม่ถูกต้อง (ปปปป-ดด)")
    d = report.month_data(db, month)
    svgs = {}
    if d.get("round"):
        tr = d["trend"]
        svgs["trend"] = charts.line_chart([r.name for r in tr["rounds"]], [(nm, v, None) for nm, v in tr["series"][:10]]
                                          + [("เฉลี่ยโรงงาน", tr["factory"], "#111827")], 760, 280)
        svgs["rank"] = charts.hbar_chart([x["dept"] for x in d["ranked"]], [x["avg"] for x in d["ranked"]])
        svgs["pareto"] = charts.pareto_chart([e["code"] for e in d["pareto"]["items"]], [e["count"] for e in d["pareto"]["items"]], 760, 280)
    return render(request, "report_print.html", user, db, d=d, svgs=svgs, DECISIONS=report.DECISIONS)


# --------------------------------------------------------------------------- AI เรียนจากกรรมการ
@router.get("/admin/learn", response_class=HTMLResponse)
def learn_page(request: Request, user=Depends(need("score")), db=Depends(get_db)):
    st = learn.stats(db)
    from .db import Round as R
    rnd = db.query(R).filter(R.status != "planned").order_by(R.id.desc()).first()
    previews = []
    if rnd is not None:
        types = []
        for k in rnd.checklist or []:
            for t in k.get("types") or []:
                if t not in types:
                    types.append(t)
        for t in types:
            txt = learn.calibration(db, rnd.checklist or [], t)
            if txt:
                previews.append((t, txt))
    photos = {p.id: p for p in db.query(Photo).filter(Photo.id.in_([e.photo_id for x in st["items"] for e in x["items"] if e.photo_id] or [-1]))}
    trend_svg = charts.line_chart([x["round"].name for x in st["trend"]],
                                  [("กรรมการต้องแก้ผล AI (%)", [x["pct"] for x in st["trend"]], "#DC2626")], 760, 240,
                                  0, max([x["pct"] or 0 for x in st["trend"]] + [20]))
    return render(request, "admin/learn.html", user, db, st=st, previews=previews, photos=photos, trend_svg=trend_svg)


@router.post("/admin/learn/{eid}/toggle")
def learn_toggle(eid: int, request: Request, user=Depends(need("score")), db=Depends(get_db)):
    e = db.get(AiExample, eid)
    if e is None:
        raise HTTPException(404, "ไม่พบตัวอย่างนี้")
    e.active = not e.active
    log(db, user, "ai_example", f"ตัวอย่าง {e.id} ข้อ {e.code}: {'ใช้' if e.active else 'ไม่ใช้'}")
    db.commit()
    flash(request, f"{'ใช้' if e.active else 'หยุดใช้'}ตัวอย่างของข้อ {e.code} แล้ว")
    return RedirectResponse("/admin/learn", 303)


@router.post("/admin/learn/settings")
def learn_settings(request: Request, form=Depends(form_data), user=Depends(admin_user), db=Depends(get_db)):
    settings_store.save(db, {"ai_learn": form.get("ai_learn") == "1",
                             "ai_learn_min": max(1, min(_int(form.get("ai_learn_min"), 2), 20))})
    flash(request, "บันทึกการตั้งค่าการเรียนรู้แล้ว")
    return RedirectResponse("/admin/learn", 303)


# --------------------------------------------------------------------------- ที่เก็บภาพ Supabase
@router.get("/admin/cloud", response_class=HTMLResponse)
def cloud_page(request: Request, user=Depends(admin_user), db=Depends(get_db)):
    s = settings_store.load()
    c = blobstore.cfg(s)
    return render(request, "admin/cloud.html", user, db, c=c, n=blobstore.counts(db), move=blobstore.MOVE,
                  backend=blobstore.backend(s), key_set=bool(c["key"]),
                  key_hint=(c["key"][:10] + "…" + c["key"][-4:]) if len(c["key"]) > 16 else "")


@router.post("/admin/cloud/save")
def cloud_save(request: Request, form=Depends(form_data), user=Depends(admin_user), db=Depends(get_db)):
    values = {"img_store": "supabase" if form.get("img_store") == "supabase" else "db",
              "supa_url": (form.get("supa_url") or "").strip().rstrip("/")[:200],
              "supa_bucket": ((form.get("supa_bucket") or "fives-photos").strip() or "fives-photos")[:60],
              "supa_limit_mb": max(100, min(_int(form.get("supa_limit_mb"), 1000), 1_000_000))}
    key = (form.get("supa_key") or "").strip()
    if key:
        values["supa_key"] = key[:400]
    if values["supa_url"] and not values["supa_url"].startswith("https://"):
        flash(request, "Project URL ต้องขึ้นต้นด้วย https:// เช่น https://abcd1234.supabase.co", "err")
        return RedirectResponse("/admin/cloud", 303)
    s = dict(settings_store.load(), **values)
    if values["img_store"] == "supabase":
        try:
            msg = blobstore.test(s)
        except (blobstore.StoreError, Exception) as e:          # noqa: BLE001 - แสดงสาเหตุให้ผู้ดูแล
            values["img_store"] = "db"
            settings_store.save(db, values)
            flash(request, f"บันทึกค่าแล้ว แต่ยังใช้ฐานข้อมูลเก็บภาพต่อ เพราะเชื่อมต่อ Supabase ไม่สำเร็จ: {e}", "err")
            return RedirectResponse("/admin/cloud", 303)
        settings_store.save(db, values)
        log(db, user, "cloud_storage", f"เก็บภาพใหม่ที่ Supabase bucket {values['supa_bucket']}")
        db.commit()
        flash(request, f"ภาพใหม่จะเก็บที่ Supabase แล้ว ({msg}) ภาพเดิมกด ย้ายภาพเดิมไป Supabase")
    else:
        settings_store.save(db, values)
        log(db, user, "cloud_storage", "เก็บภาพใหม่ในฐานข้อมูล")
        db.commit()
        flash(request, "ภาพใหม่จะเก็บในฐานข้อมูล ภาพที่อยู่ใน Supabase แล้วยังเปิดดูได้ตามปกติ")
    return RedirectResponse("/admin/cloud", 303)


@router.post("/admin/cloud/test")
def cloud_test(request: Request, user=Depends(admin_user)):
    try:
        flash(request, "เชื่อมต่อ Supabase ได้: " + blobstore.test())
    except Exception as e:                                       # noqa: BLE001
        flash(request, f"เชื่อมต่อไม่สำเร็จ: {e}", "err")
    return RedirectResponse("/admin/cloud", 303)


@router.post("/admin/cloud/move")
def cloud_move(request: Request, form=Depends(form_data), user=Depends(admin_user), db=Depends(get_db)):
    if blobstore.backend() != "supabase":
        flash(request, "เปิดใช้ Supabase ก่อน แล้วจึงย้ายภาพเดิม", "err")
        return RedirectResponse("/admin/cloud", 303)
    if form.get("now") == "1":                     # ย้ายหนึ่งชุดทันที (ใช้กับระบบเล็กหรือชุดทดสอบ)
        moved, failed = blobstore.move_batch(db, 100)
        flash(request, f"ย้ายภาพไป Supabase แล้ว {moved} ภาพ" + (f" ไม่สำเร็จ {failed} ภาพ: {blobstore.MOVE['error']}" if failed else ""),
              "err" if failed else "ok")
    elif blobstore.move_all_background():
        log(db, user, "cloud_move", "เริ่มย้ายภาพเดิมไป Supabase")
        db.commit()
        flash(request, "เริ่มย้ายภาพเดิมไป Supabase แล้ว ทำงานเบื้องหลัง รีเฟรชหน้านี้เพื่อดูความคืบหน้า")
    else:
        flash(request, "กำลังย้ายภาพอยู่แล้ว")
    return RedirectResponse("/admin/cloud", 303)
