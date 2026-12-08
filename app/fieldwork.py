"""งานหน้างาน (รุ่น 1.11): ภาพหลักฐานรายข้อ ตารางกรรมการตรวจไขว้ และสิทธิ์ที่เกี่ยวข้อง"""
from collections import defaultdict

from fastapi import HTTPException

from . import blobstore, imaging, security
from .db import Action, AuditAssignment, Department, ItemPhoto, Round, User, now

MAX_UPLOAD = 25 * 1024 * 1024


def upload_of(form, name: str):
    """ไฟล์ที่แนบมาในช่อง name (ว่าง = ไม่ได้แนบ)"""
    f = form.get(name)
    if f is None or isinstance(f, str) or not getattr(f, "filename", ""):
        return None
    return f


def read_upload(f) -> bytes:
    data = f.file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(400, "ไฟล์ภาพใหญ่เกิน 25 MB")
    return data


def save_item_photo(db, raw: bytes, s: dict, user, round_id=None, dept_id=None, area_type="", code="", kind="before") -> ItemPhoto:
    """บีบอัดและเก็บภาพหลักฐาน (ภาพเดิมที่ส่งซ้ำ เช่น ส่งซ้ำตอนสัญญาณกลับมา ไม่ถูกเก็บเพิ่ม)"""
    try:
        img = imaging.process(raw, int(s.get("img_max_side", 1280)), int(s.get("img_quality", 78)))
    except imaging.ImageError as e:
        raise HTTPException(400, f"ภาพของข้อ {code or ''}: {e}".strip())
    same = (db.query(ItemPhoto).filter(ItemPhoto.sha256 == img["sha256"], ItemPhoto.kind == kind,
                                       ItemPhoto.round_id == round_id, ItemPhoto.department_id == dept_id,
                                       ItemPhoto.code == code).first())
    if same is not None:
        return same
    who = user if isinstance(user, str) else (user.full_name or user.username)
    ip = ItemPhoto(round_id=round_id, department_id=dept_id, area_type=area_type or "", code=code or "", kind=kind,
                   sha256=img["sha256"], image_bytes=len(img["image"]), thumb=img["thumb"], created_by=who, created_at=now())
    db.add(ip)
    db.flush()
    blobstore.put_item(db, ip, img["image"], s)
    return ip


def item_photos(db, round_id: int, dept_id: int, kind: str = "before") -> dict:
    """{รหัสข้อ: [ItemPhoto ใหม่สุดก่อน]} ของแผนกในรอบ"""
    out = defaultdict(list)
    for ip in (db.query(ItemPhoto).filter(ItemPhoto.round_id == round_id, ItemPhoto.department_id == dept_id,
                                          ItemPhoto.kind == kind).order_by(ItemPhoto.id.desc()).all()):
        out[ip.code].append(ip)
    return out


def link_item_photos(db, round_id: int, dept_id: int, photos: dict):
    """ผูกภาพหลักฐานรายข้อเป็นภาพก่อนแก้ของงานแก้ไขของข้อนั้น (งานที่มาจากแบบตรวจ ยังไม่มีภาพ)"""
    for a in db.query(Action).filter(Action.round_id == round_id, Action.department_id == dept_id,
                                     Action.photo_id.is_(None), Action.item_photo_id.is_(None)).all():
        lst = photos.get(a.check_code)
        if lst:
            a.item_photo_id = lst[0].id


# --------------------------------------------------------------------------- ตารางกรรมการตรวจไขว้
def assignments(db, round_id: int) -> list:
    return db.query(AuditAssignment).filter(AuditAssignment.round_id == round_id).order_by(AuditAssignment.id).all()


def own_depts(u: User) -> set:
    return security.dept_ids(u)


def check_auditor(db, user: User, rnd: Round, dept_id: int):
    """รอบที่มีตารางตรวจไขว้: ให้คะแนนแผนกได้เฉพาะกรรมการที่ได้รับมอบหมาย และไม่ใช่แผนกของตัวเอง (ผู้ดูแลระบบได้ทุกแผนก)"""
    if user.role == "admin":
        return
    rows = assignments(db, rnd.id)
    if not rows:
        return
    if dept_id in own_depts(user):
        raise HTTPException(403, "รอบนี้ใช้ตารางกรรมการตรวจไขว้ กรรมการตรวจแผนกของตัวเองไม่ได้")
    if not any(a.user_id == user.id and a.department_id == dept_id for a in rows):
        raise HTTPException(403, "รอบนี้ใช้ตารางกรรมการตรวจไขว้ และคุณไม่ได้รับมอบหมายให้ตรวจแผนกนี้ ดูงานของคุณที่เมนู ตารางตรวจ")


def auditor_pool(db) -> list:
    return [u for u in db.query(User).filter(User.active.is_(True)).order_by(User.full_name, User.username).all()
            if security.can(u, "score")]


def plan(db, rnd: Round, depts: list, pool: list, per_dept: int) -> dict:
    """จัดกรรมการให้แต่ละแผนกแบบหมุนเวียน

    - ไม่ให้กรรมการตรวจแผนกของตัวเอง (แผนกหลักและแผนกเพิ่มเติม)
    - กระจายงานให้ทุกคนใกล้เคียงกัน (เลือกคนที่งานน้อยที่สุดก่อน)
    - หลีกเลี่ยงคู่เดิมของรอบก่อน และเลื่อนลำดับเริ่มตามจำนวนรอบที่เคยจัด จึงหมุนเวียนทุกรอบ
    คืน {dept_id: [user_id]} และรายการแผนกที่หากรรมการได้ไม่ครบ
    """
    prev = (db.query(AuditAssignment.round_id).filter(AuditAssignment.round_id < rnd.id)
            .order_by(AuditAssignment.round_id.desc()).first())
    last = defaultdict(set)
    if prev:
        for a in assignments(db, prev[0]):
            last[a.department_id].add(a.user_id)
    n_rounds = db.query(AuditAssignment.round_id).filter(AuditAssignment.round_id < rnd.id).distinct().count()
    order = sorted(pool, key=lambda u: u.id)
    if order:
        k = n_rounds % len(order)
        order = order[k:] + order[:k]
    rank = {u.id: i for i, u in enumerate(order)}
    load = defaultdict(int)
    out, short = {}, []
    for di, d in enumerate(depts):
        chosen = []
        for _ in range(per_dept):
            cand = [u for u in order if u.id not in chosen and d.id not in own_depts(u)]
            if not cand:
                break
            n = len(order)
            u = min(cand, key=lambda u: (load[u.id], u.id in last[d.id], (rank[u.id] - di) % n))
            chosen.append(u.id)
            load[u.id] += 1
        out[d.id] = chosen
        if len(chosen) < per_dept:
            short.append(d)
    return dict(plan=out, short=short, load=dict(load))


def depts_to_audit(db, rnd: Round) -> list:
    """แผนกที่ต้องถูกตรวจในรอบ: แผนกที่ใช้งานอยู่และมีแบบประเมินในรอบนี้ (รอบแบบเดิม = ทุกแผนกที่ใช้งาน)"""
    from . import rules, scoring
    from .db import Photo
    depts = db.query(Department).filter(Department.active.is_(True)).order_by(Department.name).all()
    if not rules.is_form(rnd.checklist):
        return depts
    out = []
    for d in depts:
        photos = db.query(Photo).filter(Photo.round_id == rnd.id, Photo.department_id == d.id).all()
        if scoring.dept_form_types(db, rnd, d.id, photos):
            out.append(d)
    return out
