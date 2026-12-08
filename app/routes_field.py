"""หน้าใหม่ของรุ่น 1.11 สำหรับงานหน้างาน

- /go/...        QR ประจำพื้นที่: สแกนแล้วเปิดแบบตรวจของแผนกและแบบประเมินนั้นในรอบที่เปิดอยู่
- /items/...     ภาพหลักฐานรายข้อ (ภาพก่อนแก้ / หลังแก้ / Red Tag)
- /sw.js         ตัวช่วยใช้งานแบบออฟไลน์ (เก็บหน้าที่เคยเปิด และคิวส่งข้อมูลเมื่อสัญญาณกลับมา)
- /assign        ตารางกรรมการตรวจไขว้และความคืบหน้า
- /redtags       ทะเบียน Red Tag (สะสาง)
- /self          ประเมินตัวเองของแผนก และหน้าเทียบกับผลกรรมการ
"""
import io
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from . import actions as act_mod, backup, blobstore, fieldwork, insights, rules, scoring, settings_store
from .db import (AreaAudit, AuditAssignment, Department, ItemPhoto, Photo, RedTag, Round, SelfAudit, User, get_db,
                 log, now)
from .security import can, current_user, dept_ids, need
from .web import flash, render

router = APIRouter()
REASONS = ["ไม่จำเป็นต่อการทำงาน", "ชำรุด / เสีย", "เกินความต้องการ", "ไม่ทราบเจ้าของ", "หมดอายุ / ล้าสมัย", "อื่น ๆ"]
CATEGORIES = ["วัตถุดิบ / ชิ้นส่วน", "งานระหว่างผลิต / สินค้า", "เครื่องมือ / อุปกรณ์", "แม่พิมพ์ / จิ๊ก", "เอกสาร",
              "เฟอร์นิเจอร์ / ชั้นวาง", "สารเคมี / วัสดุสิ้นเปลือง", "อื่น ๆ"]
DECISIONS = {"dispose": "ทิ้ง / ทำลาย", "move": "ย้ายไปใช้ที่อื่น", "sell": "ขาย", "keep": "เก็บไว้ใช้ต่อ (ระบุที่วาง)",
             "return": "คืนเจ้าของ / ผู้ขาย"}
TAG_STATUS = {"open": "รอตัดสิน", "decided": "ตัดสินแล้ว รอดำเนินการ", "closed": "ดำเนินการเสร็จ"}


async def form_data(request: Request):
    return await request.form()


def back(request, fallback: str):
    return RedirectResponse(request.headers.get("referer") or fallback, 303)


def _int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _who(user) -> str:
    return user.full_name or user.username


def see_all(user, s=None) -> bool:
    s = s or settings_store.load()
    return can(user, "view_all") or bool(s.get("member_see_all"))


def can_view(user, dept_id: int) -> bool:
    return see_all(user) or dept_id in dept_ids(user)


def form_rounds(db) -> list:
    return [r for r in db.query(Round).filter(Round.status != "planned").order_by(Round.id.desc()).all()
            if rules.is_form(r.checklist)]


def form_type_of(rnd: Round, key: str) -> str:
    for k in rnd.checklist or []:
        if k.get("form") == key and rules.is_scale4(k):
            return (k.get("types") or [""])[0]
    return ""


# --------------------------------------------------------------------------- ตัวช่วยออฟไลน์
@router.get("/sw.js", include_in_schema=False)
def service_worker():
    js = (Path(__file__).parent / "static" / "sw.js").read_text(encoding="utf-8")
    return Response(js, media_type="application/javascript",
                    headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})


# --------------------------------------------------------------------------- ภาพหลักฐานรายข้อ
def _item(db, iid: int, user) -> ItemPhoto:
    ip = db.get(ItemPhoto, iid)
    if ip is None:
        raise HTTPException(404, "ไม่พบภาพนี้")
    if ip.department_id and not can_view(user, ip.department_id) and not can(user, "score"):
        raise HTTPException(403, "ภาพนี้เป็นของแผนกอื่น")
    return ip


@router.get("/items/{iid}/image")
def item_image(iid: int, user=Depends(current_user), db=Depends(get_db)):
    data = blobstore.item_image(db, _item(db, iid, user))
    if not data:
        raise HTTPException(404, "ไม่พบไฟล์ภาพ")
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@router.get("/items/{iid}/thumb")
def item_thumb(iid: int, user=Depends(current_user), db=Depends(get_db)):
    ip = _item(db, iid, user)
    if not ip.thumb:
        raise HTTPException(404, "ไม่พบไฟล์ภาพ")
    return Response(ip.thumb, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


# --------------------------------------------------------------------------- QR ประจำพื้นที่
@router.get("/go/{dept_id}/{key}")
def qr_go(dept_id: int, key: str, request: Request, user=Depends(current_user), db=Depends(get_db)):
    """ปลายทางของป้าย QR: กรรมการไปที่แบบตรวจ คนของแผนกไปที่หน้าประเมินตัวเอง (ถ้ายังประเมินได้)"""
    d = db.get(Department, dept_id)
    if d is None:
        raise HTTPException(404, "ไม่พบแผนกของป้ายนี้")
    key = key.upper()
    rnd = next((r for r in form_rounds(db) if r.status == "open" and form_type_of(r, key)), None)
    if rnd is None:
        flash(request, "ยังไม่มีรอบการตรวจที่เปิดอยู่ซึ่งใช้แบบประเมินนี้", "err")
        return RedirectResponse(f"/sheet?dept={d.id}", 303)
    t = form_type_of(rnd, key)
    q = f"round={rnd.id}&dept={d.id}&type={quote(t)}&focus={quote(t)}"
    if not can(user, "score") and d.id in dept_ids(user):
        return RedirectResponse(f"/self?{q}#focus", 303)
    return RedirectResponse(f"/sheet?{q}#focus", 303)


@router.get("/qr/forms", response_class=HTMLResponse)
def qr_forms(request: Request, dept: int = 0, user=Depends(current_user), db=Depends(get_db)):
    """ป้าย QR ของแบบประเมินแต่ละพื้นที่ (แผนก x แบบประเมิน) สำหรับพิมพ์ติดหน้างาน"""
    if not (can(user, "departments") or can(user, "score") or can(user, "rounds")):
        raise HTTPException(403, "หน้านี้สำหรับผู้ดูแลแผนกและกรรมการ")
    import segno
    from . import forms as forms_mod
    base = (settings_store.load().get("public_url") or str(request.base_url)).rstrip("/")
    metas = forms_mod.meta_all()
    depts = db.query(Department).filter(Department.active.is_(True)).order_by(Department.name).all()
    cards = []
    for d in depts:
        if dept and d.id != dept:
            continue
        for key in d.form_keys or []:
            m = metas.get(key) or {}
            link = f"{base}/go/{d.id}/{key}"
            cards.append(dict(dept=d, key=key, area=m.get("area_type") or key, title=m.get("title") or "", link=link,
                              svg=segno.make(link, error="m").svg_inline(scale=5, border=2, dark="#1D2A2F", omitsize=True)))
    return render(request, "qr_forms.html", user, db, cards=cards, depts=depts, dept=dept, base=base)


# --------------------------------------------------------------------------- ตารางกรรมการตรวจไขว้
def _round_or_latest(db, rid: int):
    rnd = db.get(Round, rid) if rid else None
    if rnd is None:
        rnd = (db.query(Round).filter(Round.status == "open").order_by(Round.id.desc()).first()
               or db.query(Round).filter(Round.status != "planned").order_by(Round.id.desc()).first())
    return rnd


@router.get("/assign", response_class=HTMLResponse)
def assign_progress(request: Request, round: int = 0, user=Depends(current_user), db=Depends(get_db)):
    """ความคืบหน้าของการตรวจไขว้: ใครตรวจแผนกไหน ครบหรือยังค้าง และงานของฉัน"""
    if not (can(user, "score") or can(user, "rounds")):
        raise HTTPException(403, "หน้านี้สำหรับกรรมการและผู้จัดการรอบ")
    rounds = db.query(Round).filter(Round.status != "planned").order_by(Round.id.desc()).all()
    rnd = _round_or_latest(db, round)
    rows, people, mine = [], {}, []
    if rnd:
        users = {u.id: u for u in db.query(User).all()}
        depts = insights.dept_name_map(db)
        comp = {}
        for a in fieldwork.assignments(db, rnd.id):
            if a.department_id not in comp:
                comp[a.department_id] = insights.sheet_completion(db, rnd, a.department_id)
            c = comp[a.department_id]
            u = users.get(a.user_id)
            row = dict(a=a, user=u, dept=depts.get(a.department_id), c=c)
            rows.append(row)
            p = people.setdefault(a.user_id, dict(user=u, total=0, done=0, n_items=0, n_done=0))
            p["total"] += 1
            p["done"] += 1 if c["state"] == "done" else 0
            p["n_items"] += c["need"]
            p["n_done"] += c["done"]
            if a.user_id == user.id:
                mine.append(row)
    rows.sort(key=lambda r: ({"todo": 0, "started": 1, "done": 2, "none": 3}[r["c"]["state"]], r["dept"].name if r["dept"] else ""))
    return render(request, "assign.html", user, db, rounds=rounds, rnd=rnd, rows=rows, mine=mine,
                  people=sorted(people.values(), key=lambda p: (p["done"] - p["total"], (p["user"].full_name or p["user"].username) if p["user"] else "")))


@router.get("/admin/assign", response_class=HTMLResponse)
def assign_admin(request: Request, round: int = 0, user=Depends(need("rounds")), db=Depends(get_db)):
    rounds = db.query(Round).filter(Round.status != "planned").order_by(Round.id.desc()).all()
    rnd = _round_or_latest(db, round)
    pool = fieldwork.auditor_pool(db)
    depts = fieldwork.depts_to_audit(db, rnd) if rnd else []
    current = defaultdict(list)
    for a in fieldwork.assignments(db, rnd.id) if rnd else []:
        current[a.department_id].append(a.user_id)
    per = max(1, int(settings_store.load().get("assign_per_dept", 2) or 2))
    slots = max([per] + [len(v) for v in current.values()])
    return render(request, "admin/assign.html", user, db, rounds=rounds, rnd=rnd, pool=pool, depts=depts, current=current,
                  slots=slots, per=per, own={u.id: fieldwork.own_depts(u) for u in pool})


@router.post("/admin/assign/auto")
def assign_auto(request: Request, form=Depends(form_data), user=Depends(need("rounds")), db=Depends(get_db)):
    rnd = db.get(Round, _int(form.get("round_id")))
    if rnd is None:
        raise HTTPException(404, "ไม่พบรอบการตรวจ")
    per = max(1, min(_int(form.get("per_dept"), 2), 6))
    chosen = {_int(x) for x in form.getlist("pool")}
    pool = [u for u in fieldwork.auditor_pool(db) if not chosen or u.id in chosen]
    if not pool:
        flash(request, "ยังไม่มีกรรมการ (บัญชีที่มีสิทธิ์ยืนยันผล) ให้จัดตาราง", "err")
        return RedirectResponse(f"/admin/assign?round={rnd.id}", 303)
    depts = fieldwork.depts_to_audit(db, rnd)
    res = fieldwork.plan(db, rnd, depts, pool, per)
    db.query(AuditAssignment).filter(AuditAssignment.round_id == rnd.id).delete(synchronize_session=False)
    for did, uids in res["plan"].items():
        for uid in uids:
            db.add(AuditAssignment(round_id=rnd.id, department_id=did, user_id=uid, created_by=_who(user)))
    settings_store.save(db, {"assign_per_dept": per})
    log(db, user, "assign_auto", f"{rnd.name}: {len(depts)} แผนก กรรมการ {len(pool)} คน คนละ {per} คนต่อแผนก")
    db.commit()
    msg = f"จัดกรรมการ {len(pool)} คนให้ {len(depts)} แผนกแล้ว แผนกละ {per} คน"
    if res["short"]:
        msg += " (กรรมการไม่พอสำหรับ " + ", ".join(d.name for d in res["short"]) + " เพิ่มเองในตาราง)"
    flash(request, msg, "err" if res["short"] else "ok")
    return RedirectResponse(f"/admin/assign?round={rnd.id}", 303)


@router.post("/admin/assign/save")
def assign_save(request: Request, form=Depends(form_data), user=Depends(need("rounds")), db=Depends(get_db)):
    rnd = db.get(Round, _int(form.get("round_id")))
    if rnd is None:
        raise HTTPException(404, "ไม่พบรอบการตรวจ")
    users = {u.id: u for u in fieldwork.auditor_pool(db)}
    depts = {d.id: d for d in db.query(Department).all()}
    rows, errors = [], []
    for key in form.keys():
        if not key.startswith("a_"):
            continue
        parts = key.split("_")
        did, uid = _int(parts[1]), _int(form.get(key))
        if not uid or did not in depts:
            continue
        u = users.get(uid)
        if u is None:
            continue
        if did in fieldwork.own_depts(u):
            errors.append(f"{u.full_name or u.username} อยู่แผนก {depts[did].name} จึงตรวจแผนกนี้ไม่ได้")
            continue
        if (did, uid) not in rows:
            rows.append((did, uid))
    if errors:
        flash(request, "ยังไม่ได้บันทึก: " + "; ".join(errors[:5]), "err")
        return RedirectResponse(f"/admin/assign?round={rnd.id}", 303)
    db.query(AuditAssignment).filter(AuditAssignment.round_id == rnd.id).delete(synchronize_session=False)
    for did, uid in rows:
        db.add(AuditAssignment(round_id=rnd.id, department_id=did, user_id=uid, created_by=_who(user)))
    log(db, user, "assign_save", f"{rnd.name}: {len(rows)} รายการ")
    db.commit()
    flash(request, f"บันทึกตารางตรวจไขว้แล้ว {len(rows)} รายการ")
    return RedirectResponse(f"/admin/assign?round={rnd.id}", 303)


@router.post("/admin/assign/clear")
def assign_clear(request: Request, form=Depends(form_data), user=Depends(need("rounds")), db=Depends(get_db)):
    rnd = db.get(Round, _int(form.get("round_id")))
    if rnd is None:
        raise HTTPException(404, "ไม่พบรอบการตรวจ")
    n = db.query(AuditAssignment).filter(AuditAssignment.round_id == rnd.id).delete(synchronize_session=False)
    log(db, user, "assign_clear", f"{rnd.name}: ลบ {n} รายการ")
    db.commit()
    flash(request, "ยกเลิกตารางตรวจไขว้ของรอบนี้แล้ว กรรมการทุกคนให้คะแนนได้ทุกแผนกเหมือนเดิม")
    return RedirectResponse(f"/admin/assign?round={rnd.id}", 303)


# --------------------------------------------------------------------------- Red Tag
def tag_depts(user, db) -> list:
    q = db.query(Department).filter(Department.active.is_(True)).order_by(Department.name)
    if not (can(user, "upload_all") or can(user, "score")):
        q = q.filter(Department.id.in_(dept_ids(user) or {-1}))
    return q.all()


def can_manage_tag(user, t: RedTag) -> bool:
    return can(user, "score") or t.department_id in dept_ids(user)


def _tag(db, tid: int, user) -> RedTag:
    t = db.get(RedTag, tid)
    if t is None:
        raise HTTPException(404, "ไม่พบ Red Tag นี้")
    if not can_view(user, t.department_id) and not can(user, "score"):
        raise HTTPException(403, "Red Tag นี้เป็นของแผนกอื่น")
    return t


def s1_items(db) -> list:
    """ข้อหมวด S1 (สะสาง) ของแบบประเมินที่ติดตั้งไว้ ใช้ผูก Red Tag กับข้อของแบบประเมิน"""
    from .db import Checkpoint
    return (db.query(Checkpoint).filter(Checkpoint.crit_code == "S1", Checkpoint.scale == 4, Checkpoint.active.is_(True))
            .order_by(Checkpoint.form, Checkpoint.sort_order, Checkpoint.id).all())


@router.get("/redtags", response_class=HTMLResponse)
def redtags_page(request: Request, dept: int = 0, status: str = "open", user=Depends(current_user), db=Depends(get_db)):
    q = db.query(RedTag)
    if not (see_all(user) or can(user, "score")):
        q = q.filter(RedTag.department_id.in_(dept_ids(user) or {-1}))
    if dept:
        q = q.filter(RedTag.department_id == dept)
    today = act_mod.today()
    counts = dict(open=q.filter(RedTag.status == "open").count(), decided=q.filter(RedTag.status == "decided").count(),
                  closed=q.filter(RedTag.status == "closed").count(),
                  overdue=q.filter(RedTag.status == "open", RedTag.due_date.isnot(None), RedTag.due_date < today).count())
    if status == "overdue":
        q = q.filter(RedTag.status == "open", RedTag.due_date.isnot(None), RedTag.due_date < today)
    elif status in TAG_STATUS:
        q = q.filter(RedTag.status == status)
    items = q.order_by(RedTag.due_date.asc().nulls_last(), RedTag.id.desc()).limit(300).all()
    depts = db.query(Department).order_by(Department.name).all()
    if not (see_all(user) or can(user, "score")):
        depts = [d for d in depts if d.id in dept_ids(user)]
    return render(request, "redtags.html", user, db, items=items, depts=depts, dept=dept, status=status, counts=counts,
                  today=today, TAG_STATUS=TAG_STATUS, DECISIONS=DECISIONS)


@router.get("/redtags/new", response_class=HTMLResponse)
def redtag_new(request: Request, dept: int = 0, area: str = "", code: str = "", user=Depends(current_user), db=Depends(get_db)):
    depts = tag_depts(user, db)
    if not depts:
        raise HTTPException(403, "บัญชีนี้ยังไม่ได้ผูกกับแผนก ติดต่อผู้ดูแลระบบ")
    s = settings_store.load()
    return render(request, "redtag_form.html", user, db, t=None, depts=depts, dept=dept or (depts[0].id if len(depts) == 1 else 0),
                  area=area, code=code, reasons=REASONS, categories=CATEGORIES, s1=s1_items(db),
                  due=(act_mod.today() + timedelta(days=int(s.get("redtag_days", 14) or 14))).isoformat())


@router.post("/redtags/save")
def redtag_save(request: Request, form=Depends(form_data), user=Depends(current_user), db=Depends(get_db)):
    tid = _int(form.get("id"))
    t = db.get(RedTag, tid) if tid else None
    s = settings_store.load()
    if t is None:
        did = _int(form.get("department_id"))
        if did not in {d.id for d in tag_depts(user, db)}:
            raise HTTPException(403, "ติด Red Tag ได้เฉพาะแผนกของตัวเอง")
        t = RedTag(department_id=did, created_by=_who(user), status="open")
        rnd = db.query(Round).filter(Round.status == "open").order_by(Round.id.desc()).first()
        t.round_id = rnd.id if rnd else None
        db.add(t)
    elif not can_manage_tag(user, t):
        raise HTTPException(403, "Red Tag นี้เป็นของแผนกอื่น")
    name = (form.get("item_name") or "").strip()[:200]
    if not name:
        flash(request, "ใส่ชื่อของที่ติด Red Tag", "err")
        return back(request, "/redtags/new")
    t.item_name = name
    t.area_name = (form.get("area_name") or "").strip()[:160]
    try:
        t.qty = max(0.0, float(form.get("qty") or 1))
    except ValueError:
        t.qty = 1
    t.unit = (form.get("unit") or "ชิ้น").strip()[:30]
    t.category = (form.get("category") or "").strip()[:40]
    t.reason = (form.get("reason") or "").strip()[:40]
    try:
        t.value = float(form.get("value")) if (form.get("value") or "").strip() else None
    except ValueError:
        t.value = None
    t.note = (form.get("note") or "").strip()[:1000]
    t.check_code = (form.get("check_code") or "").strip()[:20]
    try:
        t.due_date = date.fromisoformat(form.get("due_date")) if form.get("due_date") else \
            act_mod.today() + timedelta(days=int(s.get("redtag_days", 14) or 14))
    except ValueError:
        t.due_date = act_mod.today() + timedelta(days=int(s.get("redtag_days", 14) or 14))
    db.flush()
    if not t.tag_no:
        year = (now() + timedelta(hours=7)).year
        n = db.query(RedTag).filter(RedTag.tag_no.like(f"RT-{year}-%")).count() + 1
        while db.query(RedTag.id).filter(RedTag.tag_no == f"RT-{year}-{n:04d}").first():
            n += 1
        t.tag_no = f"RT-{year}-{n:04d}"
    up = fieldwork.upload_of(form, "photo")
    if up is not None:
        ip = fieldwork.save_item_photo(db, fieldwork.read_upload(up), s, user, t.round_id, t.department_id, t.area_name,
                                       t.tag_no, "redtag")
        t.photo_id = ip.id
    log(db, user, "save_redtag", f"{t.tag_no} {t.item_name} ({t.qty:g} {t.unit})")
    db.commit()
    flash(request, f"บันทึก Red Tag {t.tag_no} แล้ว" + ("" if t.photo_id else " (ยังไม่มีภาพ)"))
    return RedirectResponse(f"/redtags/{t.id}", 303)


@router.get("/redtags/{tid}", response_class=HTMLResponse)
def redtag_detail(tid: int, request: Request, edit: int = 0, user=Depends(current_user), db=Depends(get_db)):
    t = _tag(db, tid, user)
    ip = db.get(ItemPhoto, t.photo_id) if t.photo_id else None
    if edit and can_manage_tag(user, t):
        return render(request, "redtag_form.html", user, db, t=t, depts=tag_depts(user, db) or [t.department], dept=t.department_id,
                      area=t.area_name, code=t.check_code, reasons=REASONS, categories=CATEGORIES, s1=s1_items(db),
                      due=t.due_date.isoformat() if t.due_date else "")
    return render(request, "redtag.html", user, db, t=t, ip=ip, manage=can_manage_tag(user, t), today=act_mod.today(),
                  TAG_STATUS=TAG_STATUS, DECISIONS=DECISIONS)


@router.post("/redtags/{tid}/decide")
def redtag_decide(tid: int, request: Request, form=Depends(form_data), user=Depends(current_user), db=Depends(get_db)):
    t = _tag(db, tid, user)
    if not can_manage_tag(user, t):
        raise HTTPException(403, "Red Tag นี้เป็นของแผนกอื่น")
    d = form.get("decision") or ""
    note = (form.get("decision_note") or "").strip()[:1000]
    if d not in DECISIONS:
        flash(request, "เลือกผลการตัดสิน", "err")
    elif d in ("move", "keep", "sell") and len(note) < 3:
        flash(request, "ระบุรายละเอียด เช่น ย้ายไปที่ใด เก็บไว้ที่ใด หรือขายให้ใคร", "err")
    else:
        t.decision, t.decision_note, t.decided_by, t.decided_at, t.status = d, note, _who(user), now(), "decided"
        log(db, user, "decide_redtag", f"{t.tag_no}: {DECISIONS[d]} {note[:200]}")
        db.commit()
        flash(request, f"บันทึกผลการตัดสินของ {t.tag_no} แล้ว: {DECISIONS[d]}")
    return RedirectResponse(f"/redtags/{tid}", 303)


@router.post("/redtags/{tid}/close")
def redtag_close(tid: int, request: Request, form=Depends(form_data), user=Depends(current_user), db=Depends(get_db)):
    t = _tag(db, tid, user)
    if not can_manage_tag(user, t):
        raise HTTPException(403, "Red Tag นี้เป็นของแผนกอื่น")
    note = (form.get("close_note") or "").strip()[:1000]
    if t.status != "decided":
        flash(request, "ปิดได้เมื่อตัดสินแล้ว", "err")
    elif len(note) < 3:
        flash(request, "บอกสิ่งที่ทำไปแล้ว เช่น ส่งทิ้งตามใบส่งเลขที่ ... หรือย้ายไปไว้ที่ ...", "err")
    else:
        t.status, t.closed_by, t.closed_at, t.close_note = "closed", _who(user), now(), note
        log(db, user, "close_redtag", f"{t.tag_no}: {note[:200]}")
        db.commit()
        flash(request, f"ปิด Red Tag {t.tag_no} แล้ว")
    return RedirectResponse(f"/redtags/{tid}", 303)


@router.post("/redtags/{tid}/reopen")
def redtag_reopen(tid: int, request: Request, user=Depends(need("score")), db=Depends(get_db)):
    t = _tag(db, tid, user)
    t.status, t.decision, t.decided_at, t.closed_at = "open", "", None, None
    log(db, user, "reopen_redtag", t.tag_no)
    db.commit()
    flash(request, f"เปิด {t.tag_no} ให้ตัดสินใหม่แล้ว")
    return RedirectResponse(f"/redtags/{tid}", 303)


@router.get("/redtags/{tid}/tag", response_class=HTMLResponse)
def redtag_print(tid: int, request: Request, user=Depends(current_user), db=Depends(get_db)):
    import segno
    t = _tag(db, tid, user)
    base = (settings_store.load().get("public_url") or str(request.base_url)).rstrip("/")
    svg = segno.make(f"{base}/redtags/{t.id}", error="m").svg_inline(scale=4, border=1, dark="#111", omitsize=True)
    return render(request, "redtag_print.html", user, db, t=t, svg=svg, DECISIONS=DECISIONS)


@router.get("/redtags.csv")
def redtags_csv(user=Depends(need("export")), db=Depends(get_db)):
    rows = [["เลขที่", "แผนก", "พื้นที่", "ของ", "จำนวน", "หน่วย", "ประเภท", "เหตุผล", "มูลค่า (บาท)", "ข้อ S1", "ติดเมื่อ",
             "ผู้ติด", "กำหนดตัดสิน", "สถานะ", "ผลการตัดสิน", "รายละเอียด", "ผู้ตัดสิน", "ปิดเมื่อ", "สิ่งที่ทำ"]]
    for t in db.query(RedTag).order_by(RedTag.id).all():
        rows.append([t.tag_no, t.department.name, t.area_name, t.item_name, t.qty, t.unit, t.category, t.reason,
                     t.value if t.value is not None else "", t.check_code,
                     (t.created_at + timedelta(hours=7)).strftime("%Y-%m-%d") if t.created_at else "", t.created_by,
                     t.due_date.isoformat() if t.due_date else "", TAG_STATUS.get(t.status, t.status),
                     DECISIONS.get(t.decision, ""), t.decision_note, t.decided_by,
                     (t.closed_at + timedelta(hours=7)).strftime("%Y-%m-%d") if t.closed_at else "", t.close_note])
    return Response(backup._csv(rows), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=5S_redtags.csv"})


# --------------------------------------------------------------------------- ประเมินตัวเอง
def _self_ctx(db, rnd: Round, d: Department, s: dict) -> list:
    """แบบประเมินของแผนกในรอบ พร้อมผลประเมินตัวเองและผลของกรรมการรายข้อ"""
    from .routes_main import _sheet_context
    ctx = _sheet_context(db, rnd, d, "", s)
    mine = {x.area_type: x for x in db.query(SelfAudit).filter(SelfAudit.round_id == rnd.id, SelfAudit.department_id == d.id)}
    sheets = {x.area_type: x for x in db.query(AreaAudit).filter(AreaAudit.round_id == rnd.id, AreaAudit.department_id == d.id)}
    gap = max(1, int(s.get("self_gap", 2) or 2))
    out = []
    for sh in ctx["fs"]["sheets"]:
        sa = mine.get(sh["area_type"])
        sc, nt = (sa.scores or {}) if sa else {}, (sa.notes or {}) if sa else {}
        committee = sheets.get(sh["area_type"])
        started = bool(committee and any((committee.scores or {}).values()))
        rows = []
        s_sum = c_sum = 0.0
        n = big = 0
        for it in sh["items"]:
            v = sc.get(it["code"])
            diff = (v - it["value"]) if v in (1, 2, 3, 4) and it["value"] is not None else None
            if diff is not None:
                s_sum, c_sum, n = s_sum + v, c_sum + it["value"], n + 1
                big += 1 if abs(diff) >= gap else 0
            flag = "big" if diff is not None and abs(diff) >= gap else "small" if diff is not None and abs(diff) >= 1 else ""
            rows.append(dict(it=it, self=v, note=nt.get(it["code"], ""), diff=diff, flag=flag,
                             rank={"big": 0, "small": 1}.get(flag, 2)))
        out.append(dict(area_type=sh["area_type"], sh=sh, sa=sa, rows=rows, started=started,
                        locked=bool(sa and sa.submitted_at), n=n, big=big,
                        self_pct=round(s_sum / (4 * n) * 100, 1) if n else None,
                        committee_pct=round(c_sum / (4 * n) * 100, 1) if n else None,
                        filled=sum(1 for r in rows if r["self"] in (1, 2, 3, 4))))
    return out


def can_self(user, dept_id: int) -> bool:
    return user.role == "admin" or dept_id in dept_ids(user)


@router.get("/self", response_class=HTMLResponse)
def self_page(request: Request, round: int = 0, dept: int = 0, focus: str = "", user=Depends(current_user), db=Depends(get_db)):
    s = settings_store.load()
    rounds = form_rounds(db)
    rnd = db.get(Round, round) if round else (next((r for r in rounds if r.status == "open"), None) or (rounds[0] if rounds else None))
    depts = db.query(Department).filter(Department.active.is_(True)).order_by(Department.name).all()
    if not (can(user, "score") or see_all(user, s)):
        depts = [d for d in depts if d.id in dept_ids(user)]
    if not dept and dept_ids(user):
        dept = next(iter(sorted(dept_ids(user))))
    d = next((x for x in depts if x.id == dept), None)
    forms_ = _self_ctx(db, rnd, d, s) if rnd and d and rules.is_form(rnd.checklist) else []
    editable = bool(rnd and d and rnd.status == "open" and can_self(user, d.id))
    return render(request, "self.html", user, db, rounds=rounds, rnd=rnd, depts=depts, dept=d, forms=forms_, editable=editable,
                  focus=focus, levels=rules.SCORE_WORDS, gap=max(1, int(s.get("self_gap", 2) or 2)),
                  can_compare=bool(d and (can(user, "score") or d.id in dept_ids(user) or user.role == "admin")))


@router.post("/self/save")
def self_save(request: Request, form=Depends(form_data), user=Depends(current_user), db=Depends(get_db)):
    rnd = db.get(Round, _int(form.get("round_id")))
    d = db.get(Department, _int(form.get("dept_id")))
    t = (form.get("area_type") or "").strip()[:60]
    if rnd is None or d is None or not rules.is_form(rnd.checklist):
        raise HTTPException(404, "ไม่พบรอบการตรวจหรือแผนกนี้")
    target = f"/self?round={rnd.id}&dept={d.id}&focus={quote(t)}#focus"
    if not can_self(user, d.id):
        raise HTTPException(403, "ประเมินตัวเองได้เฉพาะคนของแผนกนั้น")
    if rnd.status != "open":
        flash(request, "รอบนี้ปิดแล้ว", "err")
        return RedirectResponse(target, 303)
    items = rules.form_items(rnd.checklist or [], rnd.rubric or [], t)
    if not items:
        raise HTTPException(404, "แบบประเมินนี้ไม่อยู่ในรอบนี้")
    sa = db.query(SelfAudit).filter(SelfAudit.round_id == rnd.id, SelfAudit.department_id == d.id, SelfAudit.area_type == t).first()
    if sa is not None and sa.submitted_at:
        flash(request, "ส่งผลประเมินตัวเองของแบบนี้ไปแล้ว ถ้าต้องแก้ ขอให้กรรมการเปิดให้แก้", "err")
        return RedirectResponse(target, 303)
    committee = db.query(AreaAudit).filter(AreaAudit.round_id == rnd.id, AreaAudit.department_id == d.id,
                                           AreaAudit.area_type == t).first()
    if committee is not None and any((committee.scores or {}).values()) and user.role != "admin":
        flash(request, "กรรมการเริ่มตรวจแบบนี้แล้ว จึงประเมินตัวเองต่อไม่ได้ (ต้องประเมินก่อนกรรมการเข้าตรวจ)", "err")
        return RedirectResponse(target, 303)
    if sa is None:
        sa = SelfAudit(round_id=rnd.id, department_id=d.id, area_type=t, scores={}, notes={})
        db.add(sa)
    scores, notes = {}, {}
    for k in items:
        v = (form.get(f"score_{k['code']}") or "").strip()
        if v in ("1", "2", "3", "4"):
            scores[k["code"]] = int(v)
        note = (form.get(f"note_{k['code']}") or "").strip()[:600]
        if note:
            notes[k["code"]] = note
    sa.scores, sa.notes, sa.updated_by, sa.updated_at = scores, notes, _who(user), now()
    if form.get("submit") == "1":
        missing = [k["code"] for k in items if k["code"] not in scores]
        if missing:
            db.commit()
            flash(request, f"บันทึกร่างแล้ว แต่ยังส่งไม่ได้ ยังไม่ได้ให้คะแนน {len(missing)} ข้อ: {', '.join(missing[:6])}", "err")
            return RedirectResponse(target, 303)
        sa.submitted_by, sa.submitted_at = _who(user), now()
        log(db, user, "submit_self", f"{rnd.name} / {d.name} / {t}")
        db.commit()
        flash(request, "ส่งผลประเมินตัวเองแล้ว เมื่อกรรมการตรวจเสร็จ ดูข้อที่เห็นต่างกันได้ที่ปุ่ม เทียบกับผลกรรมการ")
    else:
        db.commit()
        flash(request, f"บันทึกร่างแล้ว ({len(scores)} จาก {len(items)} ข้อ)")
    return RedirectResponse(target, 303)


@router.post("/self/unlock")
def self_unlock(request: Request, form=Depends(form_data), user=Depends(need("score")), db=Depends(get_db)):
    sa = db.get(SelfAudit, _int(form.get("id")))
    if sa is None:
        raise HTTPException(404, "ไม่พบผลประเมินตัวเองนี้")
    sa.submitted_at, sa.submitted_by = None, ""
    log(db, user, "unlock_self", f"รอบ {sa.round_id} แผนก {sa.department_id} {sa.area_type}")
    db.commit()
    flash(request, "เปิดให้แผนกแก้ผลประเมินตัวเองแล้ว")
    return back(request, "/self")


@router.get("/self/compare", response_class=HTMLResponse)
def self_compare(request: Request, round: int = 0, dept: int = 0, user=Depends(current_user), db=Depends(get_db)):
    s = settings_store.load()
    rnd, d = db.get(Round, round), db.get(Department, dept)
    if rnd is None or d is None or not rules.is_form(rnd.checklist):
        raise HTTPException(404, "ไม่พบรอบการตรวจหรือแผนกนี้")
    if not (can(user, "score") or d.id in dept_ids(user) or see_all(user, s)):
        raise HTTPException(403, "ดูได้เฉพาะแผนกของตัวเอง")
    forms_ = _self_ctx(db, rnd, d, s)
    return render(request, "self_compare.html", user, db, rnd=rnd, dept=d, forms=forms_, gap=max(1, int(s.get("self_gap", 2) or 2)))
