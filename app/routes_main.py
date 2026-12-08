"""หน้าสำหรับผู้ใช้ทุกคน: เข้าสู่ระบบ ถ่ายและส่งภาพ ดูผล อันดับ รายงาน ส่งออก และจุดรับภาพจากกล้อง"""
import io
import time

from sqlalchemy import and_, case, or_
from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from . import (actions as act_mod, ai, backup, cameras, config, notify, photos as intake, rounds_auto, rules, schedule,
               scheduler, scoring, security,
               settings_store, storage, worker)
from .db import (Action, AreaAudit, AuditArea, Camera, Department, DeptSummary, Photo, PhotoImage, PhotoThumb, Round, User,
                 get_db, log, now)
from .security import can, current_user, dept_ids, need
from .web import flash, render

router = APIRouter()
PAGE = 24


# --------------------------------------------------------------------------- ตัวช่วย
def active_round(db):
    rounds_auto.ensure(db)          # เปิดหรือปิดรอบตามวันที่ก่อนตอบ (ทำงานจริงเฉพาะเมื่อขึ้นวันใหม่หรือข้อมูลเปลี่ยน)
    return (db.query(Round).filter(Round.status == "open").order_by(Round.id.desc()).first()
            or db.query(Round).filter(Round.status != "planned").order_by(Round.id.desc()).first())


def open_round(db):
    rounds_auto.ensure(db)
    return db.query(Round).filter(Round.status == "open").order_by(Round.id.desc()).first()


def can_rank(user: User, rnd: Round, s: dict) -> bool:
    return can(user, "rank_live") or s["ranking_visibility"] == "always" or rnd.status == "closed"


def can_view_dept(user: User, dept_id: int, s: dict) -> bool:
    return can(user, "view_all") or dept_id in dept_ids(user) or bool(s["member_see_all"])


def upload_depts(user: User, db) -> list:
    q = db.query(Department).filter(Department.active.is_(True)).order_by(Department.name)
    if not can(user, "upload_all"):
        q = q.filter(Department.id.in_(dept_ids(user) or {-1}))
    return q.all()


def get_photo(db, pid: int, user: User) -> Photo:
    p = db.get(Photo, pid)
    if p is None:
        raise HTTPException(404, "ไม่พบภาพนี้")
    if not can_view_dept(user, p.department_id, settings_store.load()):
        raise HTTPException(403, "ภาพนี้เป็นของแผนกอื่น")
    return p


def can_delete(user: User, p: Photo, rnd: Round) -> bool:
    return can(user, "delete_any") or (p.uploader_id == user.id and rnd.status == "open")


async def form_data(request: Request):
    return await request.form()


def download(name: str, fallback: str) -> dict:
    from urllib.parse import quote
    return {"Content-Disposition": f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(name)}"}


# --------------------------------------------------------------------------- บัญชี
@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/"):
    if request.session.get("uid"):
        return RedirectResponse("/", 303)
    return render(request, "login.html", next=next)


@router.post("/login")
def login(request: Request, username: str = Form(""), password: str = Form(""), next: str = Form("/"),
          db=Depends(get_db)):
    username = username.strip().lower()
    key = f"{request.client.host if request.client else '-'}:{username}"
    if security.login_locked(key):
        flash(request, "ใส่รหัสผ่านผิดหลายครั้ง รอ 10 นาทีแล้วลองใหม่", "err")
        return RedirectResponse("/login", 303)
    user = db.query(User).filter(User.username == username).first()
    if not user or not user.active or not security.verify_password(password, user.password_hash):
        security.login_failed(key)
        flash(request, "ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง", "err")
        return RedirectResponse("/login", 303)
    security.login_ok(key)
    user.last_login = now()
    db.commit()
    # จำที่อยู่เว็บครั้งแรกที่ผู้ดูแลเข้าใช้ เพื่อใช้ทำลิงก์ในข้อความแจ้งเตือน (แก้ได้ในหน้าตั้งค่า)
    if user.role == "admin" and not settings_store.load().get("public_url"):
        host = request.headers.get("x-forwarded-host") or request.headers.get("host")
        proto = request.headers.get("x-forwarded-proto") or request.url.scheme
        if host and not host.startswith(("testserver", "127.0.0.1", "localhost")):
            settings_store.save(db, {"public_url": f"{proto.split(',')[0]}://{host.split(',')[0]}"})
    request.session.clear()
    request.session.update(uid=user.id, stamp=security.session_stamp(user))
    if not next.startswith("/") or next.startswith("//"):
        next = "/"
    return RedirectResponse(next, 303)


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", 303)


@router.get("/account/password", response_class=HTMLResponse)
def password_page(request: Request, user=Depends(current_user), db=Depends(get_db)):
    return render(request, "password.html", user, db)


@router.post("/account/password")
def password_save(request: Request, current: str = Form(""), new: str = Form(""), confirm: str = Form(""),
                  user=Depends(current_user), db=Depends(get_db)):
    if not security.verify_password(current, user.password_hash):
        problem = "รหัสผ่านปัจจุบันไม่ถูกต้อง"
    elif new != confirm:
        problem = "รหัสผ่านใหม่สองช่องไม่ตรงกัน"
    elif new == current:
        problem = "รหัสผ่านใหม่ต้องไม่ซ้ำกับรหัสเดิม"
    else:
        problem = security.password_problem(new)
    if problem:
        flash(request, problem, "err")
        return RedirectResponse("/account/password", 303)
    user.password_hash = security.hash_password(new)
    user.must_change = False
    log(db, user, "change_password")
    db.commit()
    request.session.update(uid=user.id, stamp=security.session_stamp(user))
    flash(request, "เปลี่ยนรหัสผ่านแล้ว")
    return RedirectResponse("/", 303)


# --------------------------------------------------------------------------- หน้าแรก
@router.get("/", response_class=HTMLResponse)
def home(request: Request, user=Depends(current_user), db=Depends(get_db)):
    s = settings_store.load()
    rnd = active_round(db)
    ranking = mine = None
    recent = []
    if rnd:
        ranking = scoring.round_ranking(db, rnd)
        if user.department_id:
            mine = scoring.find_row(ranking, user.department_id)
        q = db.query(Photo).filter(Photo.round_id == rnd.id)
        if not can_view_dept(user, -1, s):
            q = q.filter(Photo.department_id.in_(dept_ids(user) or {-1}))
        recent = q.order_by(Photo.id.desc()).limit(6).all()
    return render(request, "home.html", user, db, rnd=rnd, ranking=ranking, mine=mine, recent=recent,
                  show_rank=bool(rnd and can_rank(user, rnd, s)), ai_ready=ai.is_configured(s),
                  can_upload=bool(rnd and rnd.status == "open" and upload_depts(user, db)))


# --------------------------------------------------------------------------- ถ่ายและส่งภาพ
@router.get("/capture", response_class=HTMLResponse)
def capture(request: Request, after: int = 0, area: int = 0, user=Depends(current_user), db=Depends(get_db)):
    s = settings_store.load()
    rounds = db.query(Round).filter(Round.status == "open").order_by(Round.id.desc()).all()
    depts = upload_depts(user, db)
    q = db.query(Photo.area_name).filter(Photo.area_name != "")
    if depts:      # แนะนำเฉพาะชื่อจุดตรวจของแผนกที่ผู้ใช้ส่งภาพได้
        q = q.filter(Photo.department_id.in_([d.id for d in depts]))
    areas = [r[0] for r in q.distinct().limit(150)]
    before = None
    if after:
        before = db.get(Photo, after)
        if before is None or before.department_id not in [d.id for d in depts]:
            before = None
    cams = []
    if can(user, "cameras_use") and depts:
        cams = (db.query(Camera).filter(Camera.active.is_(True), Camera.department_id.in_([d.id for d in depts]))
                .order_by(Camera.name).all())
    defined = {}
    if depts:
        for a in (db.query(AuditArea).filter(AuditArea.active.is_(True), AuditArea.department_id.in_([d.id for d in depts]))
                  .order_by(AuditArea.sort_order, AuditArea.id).all()):
            defined.setdefault(str(a.department_id), []).append(dict(id=a.id, name=a.name, type=a.area_type, required=a.required))
    scanned = None
    if area:                                   # เปิดจากป้าย QR ของจุดตรวจ: เลือกแผนกและจุดตรวจให้เอง
        target = db.get(AuditArea, area)
        if target is not None and target.active and target.department_id in [d.id for d in depts]:
            scanned = dict(id=target.id, name=target.name, dept=target.department_id)
        else:
            flash(request, "ป้าย QR นี้เป็นของจุดตรวจที่บัญชีของคุณส่งภาพให้ไม่ได้ หรือจุดตรวจถูกปิดใช้แล้ว", "err")
    return render(request, "capture.html", user, db, rounds=rounds, depts=depts, areas=sorted(areas), before=before,
                  defined=defined, scanned=scanned,
                  usage=storage.usage(db, s), ai_ready=ai.is_configured(s), cams=cams,
                  agent_online=cameras.agent_online())


@router.post("/api/photos")
def upload_photo(file: UploadFile = File(...), round_id: int = Form(...), department_id: int = Form(...),
                 area_name: str = Form(""), area_type: str = Form(""), note: str = Form(""),
                 source: str = Form("mobile"), after_of: int = Form(0), area_id: int = Form(0), shot_at: str = Form(""),
                 user=Depends(current_user), db=Depends(get_db)):
    s = settings_store.load()
    if department_id not in [d.id for d in upload_depts(user, db)]:
        raise HTTPException(403, "คุณไม่มีสิทธิ์ส่งภาพให้แผนกนี้")
    raw = file.file.read(config.MAX_UPLOAD_BYTES + 1)
    p = intake.create_photo(db, s, rnd=db.get(Round, round_id), department_id=department_id, raw=raw,
                            area_name=area_name, area_type=area_type, note=note, uploader_id=user.id,
                            uploader_name=user.full_name or user.username,
                            source=source if source in ("mobile", "gallery", "webcam") else "mobile",
                            after_of=after_of or None, area_id=area_id or None, enforce_area=True, shot_at=shot_at)
    return {"id": p.id, "status": p.status, "ai_ready": ai.is_configured(s), "stale": bool(p.stale)}


@router.get("/api/photos/status")
def photo_status(ids: str = "", user=Depends(current_user), db=Depends(get_db)):
    s = settings_store.load()
    want = [int(x) for x in ids.split(",") if x.strip().isdigit()][:60]
    out = []
    if want:
        rows = [p for p in db.query(Photo).filter(Photo.id.in_(want)).all() if can_view_dept(user, p.department_id, s)]
        open_ids = [p.id for p in rows if p.status in ("pending", "processing")]
        wait = worker.waits(db, open_ids) if open_ids else {}
        for p in rows:
            w = worker.wait_parts(wait.get(p.id))
            out.append(dict(id=p.id, status=p.status, percent=p.percent, score=p.score, max=p.max_score,
                            error=p.error, issue=(p.analysis or {}).get("image_issue", ""),
                            wait=w.get("text", ""), wait_head=w.get("head", ""), wait_lead=w.get("lead", ""),
                            wait_secs=w.get("secs"), wait_tail=w.get("tail", "")))
    return {"photos": out, "paused": worker.state["paused_reason"]}


# --------------------------------------------------------------------------- กล้อง IP
def _camera_for(db, cid: int, user: User) -> Camera:
    cam = db.get(Camera, cid)
    if cam is None or not cam.active:
        raise HTTPException(404, "ไม่พบกล้องนี้ หรือกล้องถูกปิดใช้งาน")
    if cam.department_id not in [d.id for d in upload_depts(user, db)]:
        raise HTTPException(403, "กล้องนี้เป็นของแผนกที่คุณไม่มีสิทธิ์ส่งภาพ")
    return cam


@router.post("/api/cameras/{cid}/capture")
def camera_capture(cid: int, round_id: int = Form(...), user=Depends(need("cameras_use")), db=Depends(get_db)):
    cam = _camera_for(db, cid, user)
    rnd = db.get(Round, round_id)
    if rnd is None or rnd.status != "open":
        raise HTTPException(400, "รอบการตรวจนี้ปิดรับภาพแล้ว")
    if cam.mode == "agent":
        if not cameras.agent_online():
            raise HTTPException(503, "โปรแกรมกล้องบนเครื่องในโรงงานยังไม่ได้เชื่อมต่อ เปิด camera_agent ในโหมดรับคำสั่งก่อน")
        cameras.agent["requests"][cam.id] = dict(by=user.full_name or user.username, at=time.time())
        return {"queued": True, "message": "ส่งคำสั่งถ่ายไปยังเครื่องในโรงงานแล้ว ภาพจะเข้าระบบภายในไม่กี่วินาที"}
    try:
        p = scheduler.capture_direct(db, cam, rnd, f"กล้อง {cam.name}", user.id, user.full_name or user.username)
    except cameras.CameraError as e:
        raise HTTPException(502, str(e))
    return {"id": p.id, "status": p.status, "area": p.area_name}


def _agent_cache(db) -> dict:
    """รายการกล้องสำหรับ agent เก็บในหน่วยความจำ: agent ถามบ่อย จึงไม่ให้ทุกครั้งไปปลุกฐานข้อมูล"""
    if cameras.agent["cache"] is None:
        if not settings_store.load().get("_sched_secret"):
            import secrets as _secrets
            settings_store.save(db, {"_sched_secret": _secrets.token_hex(16)})
        eff = scheduler.effective_map(db)
        cams = [c for c, _, _ in eff.values() if c.mode == "agent"]
        cameras.agent["cache"] = dict(
            cameras=[dict(id=c.id, name=c.name, source=c.source, url=c.url, username=c.username,
                          password=c.password, auth=c.auth, department=c.department.name, area=c.area_name or c.name)
                     for c in cams],
            schedules={c.id: eff[c.id][1] for c in cams},
            open_round=open_round(db) is not None)
    return cameras.agent["cache"]


def _agent_plan(data: dict) -> dict:
    """เวลาถ่ายของวันนี้ของแต่ละกล้อง คำนวณจากตารางที่เก็บในหน่วยความจำ ไม่แตะฐานข้อมูล"""
    when = schedule.thai_now()
    return dict(date=when.date().isoformat(), now=when.strftime("%H:%M"),
                grace=int(settings_store.load().get("cam_grace_min", 20) or 20),
                plan={str(cid): schedule.times_for(cid, sched, when.date()) for cid, sched in data["schedules"].items()})


def _agent_auth(token: str):
    if not cameras.token_ok(token or "", settings_store.load().get("agent_token", "")):
        raise HTTPException(401, "รหัสของโปรแกรมกล้องไม่ถูกต้อง")
    cameras.agent["seen"] = time.time()


@router.get("/api/agent/poll")
def agent_poll(x_agent_token: str = Header(""), db=Depends(get_db)):
    _agent_auth(x_agent_token)
    data = _agent_cache(db)
    requests = list(cameras.agent["requests"].keys())
    return dict(cameras=data["cameras"], open_round=data["open_round"], requests=requests, **_agent_plan(data))


@router.post("/api/agent/upload")
def agent_upload(file: UploadFile = File(None), camera_id: int = Form(...), error: str = Form(""),
                 scheduled: str = Form(""), x_agent_token: str = Header(""), db=Depends(get_db)):
    _agent_auth(x_agent_token)
    cam = db.get(Camera, camera_id)
    if cam is None or not cam.active or cam.mode != "agent":
        raise HTTPException(404, "ไม่พบกล้องนี้")
    req = cameras.agent["requests"].pop(cam.id, None)
    if error or file is None:
        cam.last_error = (error or "agent ไม่ได้ส่งภาพ")[:500]
        db.commit()
        if not req:
            scheduler.camera_failed(db, cam, cam.last_error)
        return {"ok": False}
    rnd = open_round(db)
    if rnd is None:
        raise HTTPException(409, "ไม่มีรอบการตรวจที่เปิดรับภาพ")
    raw = file.file.read(config.MAX_UPLOAD_BYTES + 1)
    p = intake.create_photo(db, settings_store.load(), rnd=rnd, department_id=cam.department_id, raw=raw,
                            area_name=cam.area_name or cam.name, area_type=cam.area_type,
                            note=f"กล้อง {cam.name}" + (f" สั่งถ่ายโดย {req['by']}" if req else f" ถ่ายตามตาราง {scheduled[:5]}" if scheduled else " ถ่ายตามเวลาที่ตั้งไว้"),
                            uploader_name=f"กล้อง {cam.name}", source="agent", camera_id=cam.id)
    cam.last_capture_at, cam.last_error = now(), ""
    db.commit()
    return {"ok": True, "id": p.id}


# --------------------------------------------------------------------------- ภาพ
@router.get("/photos", response_class=HTMLResponse)
def photos(request: Request, round: int = 0, dept: int = 0, status: str = "", page: int = 1,
           user=Depends(current_user), db=Depends(get_db)):
    s = settings_store.load()
    rounds = db.query(Round).filter(Round.status != "planned").order_by(Round.id.desc()).all()
    rnd = db.get(Round, round) if round else active_round(db)
    depts = db.query(Department).order_by(Department.name).all()
    mine = dept_ids(user)
    limited = not can_view_dept(user, -1, s)
    if limited:
        depts = [d for d in depts if d.id in mine]
        if dept not in mine:
            dept = 0
    items, total = [], 0
    if rnd:
        q = db.query(Photo).filter(Photo.round_id == rnd.id)
        if limited:
            q = q.filter(Photo.department_id.in_(mine or {-1}))
        if dept:
            q = q.filter(Photo.department_id == dept)
        if status == "waiting":
            q = q.filter(Photo.status.in_(["pending", "processing"]))
        elif status in ("done", "rejected", "error"):
            q = q.filter(Photo.status == status)
        elif status == "review":
            q = q.filter(Photo.review_flag.is_(True))
        elif status == "backup":
            q = q.filter(Photo.status == "done", Photo.ai_slot.in_(worker.BACKUP_SLOTS))
        elif status == "override":
            q = q.filter(Photo.overridden.is_(True))
        elif status == "unverified":
            q = q.filter(Photo.status == "done", Photo.verified_at.is_(None))
        elif status == "appeal":
            q = q.filter(Photo.appeal_status == "open")
        elif status == "stale":
            q = q.filter(Photo.stale.is_(True))
        total = q.count()
        page = max(1, page)
        items = q.order_by(Photo.id.desc()).offset((page - 1) * PAGE).limit(PAGE).all()
    open_ids = [p.id for p in items if p.status in ("pending", "processing")]
    wait = worker.waits(db, open_ids) if open_ids else {}
    last = max(wait.values(), key=lambda w: w["position"]) if wait else None
    queue_note, queue_secs, queue_tail = "", None, ""
    if last:
        queue_note = f"มี {len(open_ids)} ภาพในหน้านี้ที่ยังรอ AI วิเคราะห์"
        if not ai.is_configured(s):
            queue_tail = "ยังไม่ได้ตั้งค่า AI ภาพจะได้คะแนนเมื่อผู้ดูแลตั้งค่า"
        elif last["eta_s"] is not None:
            queue_note += " คาดว่าได้ผลครบในอีกประมาณ"
            queue_secs = last["eta_s"]
            queue_tail = "หน้านี้จะแสดงผลเองเมื่อเสร็จ"
        elif last["retry_s"] is not None:
            queue_note += " คิวหยุดรอ ระบบจะลองเรียก AI อีกครั้งในอีก"
            queue_secs = last["retry_s"]
            queue_tail = worker.state["paused_reason"]
        else:
            queue_tail = "คิวหยุดรอ: " + (worker.state["paused_reason"] or "รอผู้ให้บริการ AI")
    return render(request, "photos.html", user, db, rounds=rounds, rnd=rnd, depts=depts, dept=dept,
                  status=status, items=items, total=total, page=page, pages=max(1, -(-total // PAGE)),
                  queue_note=queue_note, queue_secs=queue_secs, queue_tail=queue_tail, open_ids=open_ids,
                  dur=worker.duration_text)


@router.get("/photos/{pid}", response_class=HTMLResponse)
def photo_detail(pid: int, request: Request, user=Depends(current_user), db=Depends(get_db)):
    p = get_photo(db, pid, user)
    rnd = db.get(Round, p.round_id)
    before = db.get(Photo, p.after_of) if p.after_of else None
    after = db.query(Photo).filter(Photo.after_of == p.id).order_by(Photo.id.desc()).first()
    can_fix = rnd.status == "open" and p.department_id in [d.id for d in upload_depts(user, db)]      # ส่งภาพหลังแก้ไขและขอทบทวนได้
    checklist = rules.applicable(rnd.checklist or [], rnd.rubric or [], p) if (rnd.mode or "level") == "checklist" else []
    wait = worker.wait_parts(worker.waits(db, [p.id]).get(p.id)) if p.status in ("pending", "processing") else {}
    return render(request, "photo.html", user, db, p=p, rnd=rnd, deletable=can_delete(user, p, rnd), wait=wait,
                  before=before, after=after, can_fix=can_fix, can_verify=may_verify(user, p),
                  checklist=checklist, zones=rules.zones_of(checklist),
                  actions=db.query(Action).filter(Action.photo_id == p.id).order_by(Action.id).all(),
                  can_act=can_manage_actions(user, p.department_id), today=act_mod.today())


def can_manage_actions(user: User, dept_id: int) -> bool:
    """งานแก้ไขจัดการได้โดยคนของแผนกนั้น และโดยผู้ที่มีสิทธิ์ยืนยันผล"""
    return can(user, "score") or dept_id in dept_ids(user)


# --------------------------------------------------------------------------- งานแก้ไข
@router.get("/actions", response_class=HTMLResponse)
def actions_page(request: Request, dept: int = 0, status: str = "open", user=Depends(current_user), db=Depends(get_db)):
    s = settings_store.load()
    depts = db.query(Department).order_by(Department.name).all()
    limited = not can_view_dept(user, -1, s)
    if limited:
        depts = [d for d in depts if d.id in dept_ids(user)]
        if dept not in dept_ids(user):
            dept = 0
    q = db.query(Action)
    if limited:
        q = q.filter(Action.department_id.in_(dept_ids(user) or {-1}))
    if dept:
        q = q.filter(Action.department_id == dept)
    day = act_mod.today()
    counts = dict(open=q.filter(Action.status == "open").count(),
                  overdue=q.filter(Action.status == "open", Action.due_date.isnot(None), Action.due_date < day).count(),
                  done=q.filter(Action.status == "done").count())
    if status == "overdue":
        q = q.filter(Action.status == "open", Action.due_date.isnot(None), Action.due_date < day)
    elif status in ("open", "done"):
        q = q.filter(Action.status == status)
    items = q.order_by(Action.status.desc(), Action.due_date.asc().nulls_last(), Action.id.desc()).limit(200).all()
    return render(request, "actions.html", user, db, items=items, depts=depts, dept=dept, status=status, counts=counts,
                  today=day, mine=dept_ids(user), can_score=can(user, "score"))


def _apply_rca(act: Action, form) -> None:
    """5 Why / สาเหตุที่แท้จริง / การแก้ไขถาวร / หลักฐาน จากแบบฟอร์มงานแก้ไข (ช่องที่ไม่ได้ส่งมาไม่ถูกแตะ)"""
    if any(f"why_{i}" in form for i in range(1, 6)):
        whys = [(form.get(f"why_{i}") or "").strip()[:300] for i in range(1, 6)]
        while whys and not whys[-1]:
            whys.pop()
        act.whys = whys or None
    if "root_cause" in form:
        act.root_cause = (form.get("root_cause") or "").strip()[:1000]
    if not (act.root_cause or "").strip() and act.whys:
        act.root_cause = next((w for w in reversed(act.whys) if w), "")[:1000]
    if "fix_plan" in form:
        act.fix_plan = (form.get("fix_plan") or "").strip()[:1000]
    if "evidence" in form:
        act.evidence = (form.get("evidence") or "").strip()[:1000]


@router.post("/actions/save")
def action_save(request: Request, form=Depends(form_data), user=Depends(current_user), db=Depends(get_db)):
    from datetime import date as _date
    aid = int(form.get("id") or 0)
    act = db.get(Action, aid) if aid else None
    if act is None:
        p = db.get(Photo, int(form.get("photo_id") or 0))
        if p is None:
            raise HTTPException(400, "งานแก้ไขต้องอ้างถึงภาพที่พบข้อบกพร่อง")
        act = Action(round_id=p.round_id, department_id=p.department_id, area_name=p.area_name, photo_id=p.id,
                     created_by=user.full_name or user.username, severity="minor", title="")
        db.add(act)
    if not can_manage_actions(user, act.department_id):
        raise HTTPException(403, "งานแก้ไขนี้เป็นของแผนกอื่น")
    title = (form.get("title") or act.title or "").strip()[:400]
    if not title:
        flash(request, "ใส่รายละเอียดของงานแก้ไข", "err")
        return RedirectResponse(request.headers.get("referer") or "/actions", 303)
    act.title = title
    act.pic = (form.get("pic") or "").strip()[:120]
    _apply_rca(act, form)
    try:
        act.due_date = _date.fromisoformat(form.get("due_date")) if form.get("due_date") else act.due_date
    except ValueError:
        pass
    if form.get("severity") in ("minor", "major"):
        act.severity = form.get("severity")
    log(db, user, "save_action", f"{act.area_name}: {title[:120]} ผู้รับผิดชอบ {act.pic or '-'} กำหนด {act.due_date or '-'}")
    db.commit()
    flash(request, "บันทึกงานแก้ไขแล้ว")
    return RedirectResponse(request.headers.get("referer") or "/actions", 303)


@router.post("/actions/{aid}/{what}")
def action_change(aid: int, what: str, request: Request, form=Depends(form_data), user=Depends(current_user),
                  db=Depends(get_db)):
    act = db.get(Action, aid)
    if act is None:
        raise HTTPException(404, "ไม่พบงานแก้ไขนี้")
    if not can_manage_actions(user, act.department_id):
        raise HTTPException(403, "งานแก้ไขนี้เป็นของแผนกอื่น")
    if what == "close":
        note = (form.get("note") or "").strip()[:1000]
        _apply_rca(act, form)
        from . import fieldwork
        up = fieldwork.upload_of(form, "after_photo")
        if up is not None:
            ip = fieldwork.save_item_photo(db, fieldwork.read_upload(up), settings_store.load(), user, act.round_id,
                                           act.department_id, act.area_name, act.check_code, "after")
            act.after_item_photo_id = ip.id
        strict = act_mod.needs_evidence(db, act)
        has_after = bool(act.after_photo_id) or (act.photo_id and db.query(Photo).filter(
            Photo.after_of == act.photo_id, Photo.status == "done").count() > 0)
        if len(note) < 3:
            flash(request, "ใส่สิ่งที่ได้ทำเพื่อปิดงาน", "err")
        elif strict and (len((act.root_cause or "").strip()) < 3 or len((act.fix_plan or "").strip()) < 3):
            flash(request, "แบบประเมินกำหนดให้ระบุสาเหตุที่แท้จริงและการแก้ไขถาวรก่อนปิดงาน", "err")
        elif strict and act.photo_id and not has_after:
            flash(request, "ส่งภาพหลังแก้ไขในมุมเดิมก่อนปิดงาน (กด ส่งภาพหลังแก้ไข) เพื่อให้มีหลักฐานก่อน-หลังตามแบบประเมิน", "err")
        elif strict and act.item_photo_id and not act.after_item_photo_id:
            db.commit()                    # เก็บ 5 Why ที่กรอกไว้ ไม่ให้ต้องพิมพ์ใหม่
            flash(request, "แนบภาพหลังแก้ไขในมุมเดียวกับภาพหลักฐานก่อนปิดงาน (ช่อง ภาพหลังแก้ไข)", "err")
        else:
            act.status, act.closed_at, act.closed_by, act.close_note = "done", now(), user.full_name or user.username, note
            log(db, user, "close_action", f"งาน {act.id} {act.area_name}: {note[:200]}")
            flash(request, "ปิดงานแก้ไขแล้ว")
    elif what == "reopen":
        if not can(user, "score"):
            raise HTTPException(403, "การเปิดงานที่ปิดแล้วต้องมีสิทธิ์ยืนยันผล")
        act.status, act.closed_at, act.closed_by = "open", None, ""
        act.verified_by, act.verified_at, act.verify_note = "", None, ""
        log(db, user, "reopen_action", f"งาน {act.id} {act.area_name}")
        flash(request, "เปิดงานแก้ไขอีกครั้ง")
    elif what == "verify":
        if not can(user, "score"):
            raise HTTPException(403, "การตรวจยืนยันผลการแก้ไขต้องมีสิทธิ์ยืนยันผล")
        if act.status != "done":
            flash(request, "ตรวจยืนยันได้เมื่อแผนกปิดงานแล้ว", "err")
        else:
            act.verified_by, act.verified_at = user.full_name or user.username, now()
            act.verify_note = (form.get("verify_note") or "").strip()[:1000]
            log(db, user, "verify_action", f"งาน {act.id} {act.area_name}: {act.verify_note[:200]}")
            flash(request, "ตรวจยืนยันผลการแก้ไขแล้ว")
    else:
        raise HTTPException(404, "ไม่รู้จักคำสั่งนี้")
    db.commit()
    return RedirectResponse(request.headers.get("referer") or "/actions", 303)


@router.get("/actions/plan", response_class=HTMLResponse)
def action_plan(request: Request, round: int = 0, dept: int = 0, user=Depends(current_user), db=Depends(get_db)):
    """5S Finding / Corrective Action Plan ของแผนกในรอบหนึ่ง ในรูปแบบตารางเดียวกับแผ่น Action Plan ของไฟล์ Excel"""
    s = settings_store.load()
    rounds = db.query(Round).filter(Round.status != "planned").order_by(Round.id.desc()).all()
    rnd = db.get(Round, round) if round else (rounds[0] if rounds else None)
    depts = db.query(Department).filter(Department.active.is_(True)).order_by(Department.name).all()
    if not can_view_dept(user, -1, s):
        depts = [d for d in depts if d.id in dept_ids(user)]
        if dept not in dept_ids(user):
            dept = depts[0].id if len(depts) == 1 else 0
    d = next((x for x in depts if x.id == dept), None)
    groups = []
    if rnd and d:
        acts = (db.query(Action).filter(Action.round_id == rnd.id, Action.department_id == d.id)
                .order_by(Action.id).all())
        by = {}
        for a in acts:
            p = db.get(Photo, a.photo_id) if a.photo_id else None
            key = (p.area_type if p else a.area_name) or "-"
            by.setdefault(key, []).append(dict(a=a, photo=p))
        groups = sorted(by.items())
    return render(request, "action_plan.html", user, db, rounds=rounds, rnd=rnd, depts=depts, dept=d, groups=groups,
                  today=act_mod.today(), can_score=can(user, "score"),
                  editable=bool(d and (can(user, "score") or d.id in dept_ids(user))))


@router.get("/actions.csv")
def actions_export(dept: int = 0, user=Depends(need("export")), db=Depends(get_db)):
    return Response(backup.actions_csv(db, dept), media_type="text/csv; charset=utf-8",
                    headers=download("5S_งานแก้ไข.csv", "5S_actions.csv"))


@router.get("/dashboard", response_class=HTMLResponse)
def dashboard_page(request: Request, round: int = 0, user=Depends(current_user), db=Depends(get_db)):
    s = settings_store.load()
    rounds = db.query(Round).filter(Round.status != "planned").order_by(Round.id.desc()).all()
    rnd = db.get(Round, round) if round else active_round(db)
    data, allowed = None, False
    if rnd:
        allowed = can_rank(user, rnd, s) and can_view_dept(user, -1, s)
        if allowed:
            data = scoring.dashboard(db, rnd)
    return render(request, "dashboard.html", user, db, rounds=rounds, rnd=rnd, d=data, allowed=allowed)


def may_verify(user: User, p: Photo) -> bool:
    """ผู้ยืนยันต้องไม่ใช่คนที่ส่งภาพนั้นเอง (ยกเว้นผู้ดูแลระบบ) เพื่อให้มีคนที่สองดูหลักฐานเสมอ"""
    return can(user, "score") and (user.role == "admin" or p.uploader_id != user.id)


@router.get("/verify", response_class=HTMLResponse)
def verify_queue(request: Request, round: int = 0, dept: int = 0, user=Depends(need("score")), db=Depends(get_db)):
    """คิวยืนยันผล: ภาพที่ AI ให้คะแนนแล้วแต่ยังไม่มีคนดู เรียงภาพที่ AI ไม่นิ่งและคะแนนต่ำขึ้นก่อน"""
    s = settings_store.load()
    rounds = db.query(Round).filter(Round.status != "planned").order_by(Round.id.desc()).all()
    rnd = db.get(Round, round) if round else active_round(db)
    depts = db.query(Department).order_by(Department.name).all()
    if not can_view_dept(user, -1, s):
        depts = [d for d in depts if d.id in dept_ids(user)]
    items, total = [], 0
    if rnd:
        q = db.query(Photo).filter(Photo.round_id == rnd.id, Photo.status.in_(["done", "rejected"]),
                                   or_(and_(Photo.status == "done", Photo.verified_at.is_(None)), Photo.appeal_status == "open"))
        if not can_view_dept(user, -1, s):
            q = q.filter(Photo.department_id.in_(dept_ids(user) or {-1}))
        if dept:
            q = q.filter(Photo.department_id == dept)
        total = q.count()
        items = q.order_by(case((Photo.appeal_status == "open", 0), else_=1), Photo.review_flag.desc().nulls_last(),
                           Photo.percent.asc(), Photo.id).limit(12).all()
    return render(request, "verify.html", user, db, rounds=rounds, rnd=rnd, depts=depts, dept=dept, items=items,
                  total=total, mine=[p.id for p in items if not may_verify(user, p)])


# --------------------------------------------------------------------------- แบบตรวจในพื้นที่ (แบบประเมิน 4 ระดับ)
def _sheet_context(db, rnd: Round, dept: Department, extra_type: str, s: dict) -> dict:
    """ข้อมูลของแบบตรวจในพื้นที่ทุกประเภทพื้นที่ของแผนกในรอบนั้น: ข้อจากภาพ (ค่าเฉลี่ย) + ข้อของกรรมการ"""
    photos_ = db.query(Photo).filter(Photo.round_id == rnd.id, Photo.department_id == dept.id).all()
    st = scoring.dept_stats(photos_, rnd.rubric or [], bool(s.get("after_replaces", True)), bool(s.get("verify_required")))
    types = scoring.dept_form_types(db, rnd, dept.id, photos_)
    if extra_type and extra_type not in types and rules.form_items(rnd.checklist or [], rnd.rubric or [], extra_type):
        types.append(extra_type)
    sheets = {x.area_type: x for x in db.query(AreaAudit).filter(AreaAudit.round_id == rnd.id,
                                                                AreaAudit.department_id == dept.id).all()}
    from . import forms as forms_mod
    fs = scoring.form_stats(st["_scored"], sheets, rnd.checklist or [], rnd.rubric or [], types, forms_mod.round_meta(rnd))
    all_types = []
    for k in rnd.checklist or []:
        for t in (k.get("types") or []) if rules.is_scale4(k) else []:
            if t not in all_types:
                all_types.append(t)
    return dict(fs=fs, types=types, all_types=all_types, n_photos=st["scored"],
                unverified=st["unverified"] if s.get("verify_required") else 0)


@router.get("/sheet", response_class=HTMLResponse)
def sheet_page(request: Request, round: int = 0, dept: int = 0, type: str = "", user=Depends(current_user),
               db=Depends(get_db)):
    """แบบตรวจในพื้นที่: กรรมการให้คะแนน 1-4 ในข้อที่ภาพบอกไม่ได้ และเห็นคะแนนรวมตามสูตรของแบบประเมิน"""
    s = settings_store.load()
    rounds = [r for r in db.query(Round).filter(Round.status != "planned").order_by(Round.id.desc()).all()
              if rules.is_form(r.checklist)]
    rnd = db.get(Round, round) if round else (rounds[0] if rounds else None)
    if rnd is not None and not rules.is_form(rnd.checklist):
        rnd = None
    depts = db.query(Department).filter(Department.active.is_(True)).order_by(Department.name).all()
    if not can_view_dept(user, -1, s):
        depts = [d for d in depts if d.id in dept_ids(user)]
    if not dept and len(dept_ids(user)) == 1 and not can(user, "score"):
        dept = next(iter(dept_ids(user)))
    d = next((x for x in depts if x.id == dept), None)
    ctx = _sheet_context(db, rnd, d, type, s) if rnd and d else {}
    editable = bool(rnd and d and can(user, "score") and (rnd.status == "open" or user.role == "admin"))
    extra = {}
    if rnd and d:
        from . import fieldwork
        from .db import RedTag, SelfAudit
        if editable:
            try:
                fieldwork.check_auditor(db, user, rnd, d.id)
            except HTTPException as e:
                editable, extra["not_assigned"] = False, e.detail
        extra["item_photos"] = fieldwork.item_photos(db, rnd.id, d.id)
        extra["self_scores"] = {x.area_type: (x.scores or {}) for x in db.query(SelfAudit).filter(
            SelfAudit.round_id == rnd.id, SelfAudit.department_id == d.id, SelfAudit.submitted_at.isnot(None)).all()}
        tags = db.query(RedTag).filter(RedTag.department_id == d.id).all()
        extra["redtag"] = dict(open=sum(1 for t in tags if t.status == "open"), decided=sum(1 for t in tags if t.status == "decided"),
                               closed=sum(1 for t in tags if t.status == "closed"),
                               round=sum(1 for t in tags if t.round_id == rnd.id))
        extra["auditors"] = [a for a in fieldwork.assignments(db, rnd.id) if a.department_id == d.id]
        extra["users"] = {u.id: u for u in db.query(User).filter(User.id.in_([a.user_id for a in extra["auditors"]] or [-1])).all()}
    return render(request, "sheet.html", user, db, rounds=rounds, rnd=rnd, depts=depts, dept=d, editable=editable,
                  levels=rules.SCORE_WORDS, sheet_photo_required=bool(s.get("sheet_photo_required", True)), **ctx, **extra)


def _sheet_target(rnd, dept, area_type="") -> str:
    from urllib.parse import quote
    return f"/sheet?round={rnd.id}&dept={dept.id}" + (f"&type={quote(area_type)}" if area_type else "")


def _sheet_row(db, rnd, dept, area_type):
    sheet = (db.query(AreaAudit).filter(AreaAudit.round_id == rnd.id, AreaAudit.department_id == dept.id,
                                        AreaAudit.area_type == area_type).first())
    if sheet is None:
        sheet = AreaAudit(round_id=rnd.id, department_id=dept.id, area_type=area_type, scores={}, notes={}, header={})
        db.add(sheet)
    return sheet


@router.post("/sheet/save")
def sheet_save(request: Request, form=Depends(form_data), user=Depends(need("score")), db=Depends(get_db)):
    """บันทึกแบบตรวจในพื้นที่ของหนึ่งแบบ: ข้อของกรรมการ (บังคับให้ครบ) และข้อจากภาพที่กรรมการให้คะแนนเองแทนค่าของ AI"""
    rnd = db.get(Round, int(form.get("round_id") or 0))
    dept = db.get(Department, int(form.get("dept_id") or 0))
    area_type = (form.get("area_type") or "").strip()[:60]
    if rnd is None or dept is None or not rules.is_form(rnd.checklist):
        raise HTTPException(404, "ไม่พบรอบการตรวจหรือแผนกนี้")
    target = _sheet_target(rnd, dept, area_type)
    if rnd.status != "open" and user.role != "admin":
        flash(request, "รอบนี้ปิดแล้ว แก้แบบตรวจในพื้นที่ได้เฉพาะผู้ดูแลระบบ", "err")
        return RedirectResponse(target, 303)
    items = rules.form_items(rnd.checklist or [], rnd.rubric or [], area_type)
    if not items:
        flash(request, "ประเภทพื้นที่นี้ไม่มีแบบประเมินในรอบนี้", "err")
        return RedirectResponse(target, 303)
    from . import fieldwork, learn
    fieldwork.check_auditor(db, user, rnd, dept.id)
    s = settings_store.load()
    sheet = _sheet_row(db, rnd, dept, area_type)
    scores, notes = dict(sheet.scores or {}), dict(sheet.notes or {})
    have_photo = fieldwork.item_photos(db, rnd.id, dept.id)
    new_photos = {}
    changed = []
    for k in items:
        if f"score_{k['code']}" not in form and (k.get("source") or "photo") != "audit":
            continue                                   # ข้อจากภาพที่หน้าไม่ได้ส่งมา: ไม่แตะคะแนนเดิม
        v = (form.get(f"score_{k['code']}") or "").strip()
        note = (form.get(f"note_{k['code']}") or "").strip()[:600]
        new = int(v) if v in ("1", "2", "3", "4") else None
        if new is not None and new <= 2 and len(note) < 3:
            db.rollback()
            flash(request, f"ข้อ {k['code']} ได้ {new}: เขียนสิ่งที่พบเป็นหลักฐาน แบบประเมินกำหนดให้ข้อที่ได้ 1 หรือ 2 ต้องมีงานแก้ไข", "err")
            return RedirectResponse(target, 303)
        up = fieldwork.upload_of(form, f"photo_{k['code']}")
        if up is not None:
            new_photos[k["code"]] = fieldwork.read_upload(up)
        if (new is not None and new <= 2 and s.get("sheet_photo_required", True) and k["code"] not in new_photos
                and not have_photo.get(k["code"])):
            db.rollback()
            flash(request, f"ข้อ {k['code']} ได้ {new}: ถ่ายภาพหลักฐานของข้อนี้ (ปุ่ม ถ่ายภาพหลักฐาน ใต้ข้อ) "
                           "ภาพนี้จะเป็นภาพก่อนแก้ของงานแก้ไข", "err")
            return RedirectResponse(target, 303)
        if scores.get(k["code"]) != new:
            changed.append(f"{k['code']}={new or '-'}")
        if new is None:
            scores.pop(k["code"], None)
        else:
            scores[k["code"]] = new
        if note:
            notes[k["code"]] = note
        else:
            notes.pop(k["code"], None)
    header = dict(sheet.header or {})
    for key in ("evaluator", "area", "date"):
        if f"h_{key}" in form:
            header[key] = (form.get(f"h_{key}") or "").strip()[:120]
    sheet.scores, sheet.notes, sheet.header = scores, notes, header
    sheet.updated_by, sheet.updated_at = user.full_name or user.username, now()
    for code, raw in new_photos.items():
        fieldwork.save_item_photo(db, raw, s, user, rnd.id, dept.id, area_type, code, "before")
    db.flush()
    made = act_mod.create_for_sheet(db, sheet, items, user, s) if s.get("auto_actions", True) else 0
    db.flush()
    fieldwork.link_item_photos(db, rnd.id, dept.id, fieldwork.item_photos(db, rnd.id, dept.id))
    photos_ = db.query(Photo).filter(Photo.round_id == rnd.id, Photo.department_id == dept.id).all()
    learn.record_sheet(db, rnd, dept.id, area_type, items, scores, notes, photos_, user)
    log(db, user, "save_sheet", f"{rnd.name} / {dept.name} / {area_type}: {', '.join(changed) or 'ไม่มีข้อที่เปลี่ยน'}"
        + (f" ภาพหลักฐาน {len(new_photos)} ภาพ" if new_photos else ""))
    db.commit()
    left = sum(1 for k in items if (k.get("source") or "photo") == "audit" and k["code"] not in scores)
    flash(request, "บันทึกแบบตรวจในพื้นที่แล้ว" + (f" สร้างงานแก้ไข {made} งาน" if made else "")
          + (f" ยังเหลือ {left} ข้อที่ยังไม่ให้คะแนน" if left else ""))
    return RedirectResponse(target, 303)


def _round_forms(rnd) -> dict:
    """{ประเภทพื้นที่: dict(key, items, meta)} ของแบบประเมินในรอบนี้"""
    from . import forms as forms_mod
    snap = forms_mod.round_meta(rnd)
    cur = forms_mod.meta_all()
    out = {}
    for k in rnd.checklist or []:
        if not (rules.is_scale4(k) and k.get("form")):
            continue
        t = (k.get("types") or [""])[0]
        e = out.setdefault(t, dict(key=k["form"], items=[], meta=snap.get(t) or None,
                                   title=(snap.get(t) or cur.get(k["form"]) or {}).get("title", ""),
                                   prefix=(snap.get(t) or cur.get(k["form"]) or {}).get("prefix", "")))
        e["items"].append(k)
    return out


def _norm(t) -> str:
    return " ".join(str(t or "").lower().split())


def _match_form(parsed: dict, rforms: dict, prefer: list) -> str:
    """หาประเภทพื้นที่ในรอบที่ตรงกับแบบในไฟล์: ชื่อแบบตรงกัน หรือหัวข้อตรวจตรงกันอย่างน้อย 10 จาก 15 ข้อ"""
    title = _norm(parsed["title"])
    for t, f in rforms.items():
        if title and _norm(f["title"]) == title:
            return t
    best, score = "", 0
    texts = {x["no"]: _norm(x["text"]) for x in parsed["items"]}
    for t, f in rforms.items():
        hit = sum(1 for k in f["items"] if texts.get(k["code"][len(k["form"]):]) == _norm(k["text"]))
        hit += 0.5 if t in prefer else 0
        if hit > score:
            best, score = t, hit
    return best if score >= 10 else ""


@router.post("/sheet/import")
def sheet_import(request: Request, form=Depends(form_data), user=Depends(need("score")), db=Depends(get_db)):
    """อัปโหลดแบบตรวจที่กรอกแล้ว (ไฟล์ Excel ของโรงงานหรือไฟล์ที่ดาวน์โหลดจากหน้านี้) เข้าเป็นคะแนนของแผนก"""
    from . import forms as forms_mod
    rnd = db.get(Round, int(form.get("round_id") or 0))
    dept = db.get(Department, int(form.get("dept_id") or 0))
    if rnd is None or dept is None or not rules.is_form(rnd.checklist):
        raise HTTPException(404, "ไม่พบรอบการตรวจหรือแผนกนี้")
    target = _sheet_target(rnd, dept)
    if rnd.status != "open" and user.role != "admin":
        flash(request, "รอบนี้ปิดแล้ว นำเข้าแบบตรวจได้เฉพาะผู้ดูแลระบบ", "err")
        return RedirectResponse(target, 303)
    from . import fieldwork
    fieldwork.check_auditor(db, user, rnd, dept.id)
    file = form.get("file")
    if file is None or not hasattr(file, "file"):
        flash(request, "เลือกไฟล์ Excel ของแบบตรวจที่กรอกคะแนนแล้ว", "err")
        return RedirectResponse(target, 303)
    data = file.file.read(15 * 1024 * 1024 + 1)
    if len(data) > 15 * 1024 * 1024:
        flash(request, "ไฟล์ใหญ่เกิน 15 MB", "err")
        return RedirectResponse(target, 303)
    try:
        parsed = forms_mod.parse_xlsx(io.BytesIO(data))
    except ValueError as e:
        flash(request, str(e), "err")
        return RedirectResponse(target, 303)
    use_photo = form.get("use_photo") == "1"
    rforms = _round_forms(rnd)
    photos_ = db.query(Photo).filter(Photo.round_id == rnd.id, Photo.department_id == dept.id).all()
    prefer = scoring.dept_form_types(db, rnd, dept.id, photos_)
    s = settings_store.load()
    done, skipped, acts = [], [], 0
    for x in parsed:
        t = _match_form(x, rforms, prefer)
        if not t:
            skipped.append(x["title"])
            continue
        f = rforms[t]
        sheet = _sheet_row(db, rnd, dept, t)
        scores, notes = dict(sheet.scores or {}), dict(sheet.notes or {})
        n = 0
        for k in f["items"]:
            no = k["code"][len(k["form"]):]
            v = x["scores"].get(no)
            if v is None or ((k.get("source") or "photo") != "audit" and not use_photo):
                continue
            scores[k["code"]], n = v, n + 1
            note = x["comments"].get(no, "")
            if note:
                notes[k["code"]] = note
            elif v <= 2 and not notes.get(k["code"]):
                notes[k["code"]] = f"จากไฟล์แบบตรวจ {file.filename or ''} ได้ระดับ {v}".strip()
        sheet.scores, sheet.notes = scores, notes
        sheet.header = {**(sheet.header or {}), **{kk: vv for kk, vv in x["header"].items() if kk in ("evaluator", "area", "date")}}
        sheet.updated_by, sheet.updated_at = user.full_name or user.username, now()
        db.flush()
        if s.get("auto_actions", True):
            act_mod.create_for_sheet(db, sheet, f["items"], user, s)
        acts += act_mod.create_from_plan(db, rnd, dept, t, x["actions"], user, s)
        done.append(f"{t} {n} ข้อ")
    if not done:
        db.rollback()
        flash(request, "ไม่พบแบบในไฟล์ที่ตรงกับแบบประเมินของรอบนี้: " + ", ".join(skipped), "err")
        return RedirectResponse(target, 303)
    log(db, user, "import_sheet", f"{rnd.name} / {dept.name} จากไฟล์ {file.filename}: {', '.join(done)}"
        + (f" งานแก้ไขจาก Action Plan {acts} งาน" if acts else ""))
    db.commit()
    flash(request, "นำเข้าคะแนนจากไฟล์แล้ว: " + ", ".join(done) + (f", เพิ่มงานแก้ไขจาก Action Plan {acts} งาน" if acts else "")
          + (f" (ข้ามแบบที่ไม่อยู่ในรอบนี้: {', '.join(skipped)})" if skipped else "")
          + ("" if use_photo else " คะแนนของข้อที่ AI ประเมินจากภาพไม่ถูกแทน"))
    return RedirectResponse(target, 303)


def _plan_rows(db, rnd, dept_id, area_type) -> list:
    rows = []
    for a in (db.query(Action).filter(Action.round_id == rnd.id, Action.department_id == dept_id)
              .order_by(Action.id).all()):
        if a.photo_id:
            p = db.get(Photo, a.photo_id)
            if p is None or p.area_type != area_type:
                continue
        elif (a.area_name or "") != area_type:
            continue
        why = " > ".join(w for w in (a.whys or []) if w)
        ev = [a.evidence or "", a.close_note or ""]
        if a.after_photo_id:
            ev.append(f"ภาพหลังแก้ไขเลขที่ {a.after_photo_id}")
        if a.verified_by:
            ev.append(f"ตรวจยืนยันโดย {a.verified_by} {a.verified_at.strftime('%d/%m/%Y') if a.verified_at else ''}".strip())
        rows.append(dict(finding=(a.title + (f" ({a.check_code})" if a.check_code else "")),
                         root_cause=" / ".join(x for x in (why, a.root_cause or "") if x),
                         action=a.fix_plan or "", pic=a.pic or "",
                         due=a.due_date.strftime("%Y-%m-%d") if a.due_date else "",
                         evidence="; ".join(x for x in ev if x) or ("เสร็จแล้ว" if a.status == "done" else "")))
    return rows


@router.get("/sheet/export.xlsx")
def sheet_export(round: int = 0, dept: int = 0, user=Depends(current_user), db=Depends(get_db)):
    """แบบตรวจของแผนกในรอบนี้เป็นไฟล์ Excel รูปแบบเดียวกับของโรงงาน (Audit Form / Summary / Action Plan)"""
    from . import xlsx_forms
    s = settings_store.load()
    rnd, d = db.get(Round, round), db.get(Department, dept)
    if rnd is None or d is None or not rules.is_form(rnd.checklist):
        raise HTTPException(404, "ไม่พบรอบการตรวจหรือแผนกนี้")
    if not can_view_dept(user, d.id, s):
        raise HTTPException(403, "ดูได้เฉพาะแผนกของตัวเอง")
    ctx = _sheet_context(db, rnd, d, "", s)
    rforms = _round_forms(rnd)
    sections = []
    for sh in ctx["fs"]["sheets"]:
        f = rforms.get(sh["area_type"])
        if not f:
            continue
        form = xlsx_forms.form_from_checklist(f["items"], f["meta"], sh["area_type"])
        values = {it["no"]: (int(r["value"] + 0.5) if r["value"] is not None else None)
                  for it, r in zip(form["items"], sh["items"])}
        notes = {}
        for it, r in zip(form["items"], sh["items"]):
            extra = "" if r["by"] != "ai" else f"AI จากภาพ {r['n']} ภาพ เฉลี่ย {r['value']:g}"
            notes[it["no"]] = " / ".join(x for x in (r["note"], extra) if x)
        hdr = dict((sh["sheet"].header or {}) if sh["sheet"] else {})
        hdr.setdefault("dept", d.name)
        hdr.setdefault("area", sh["area_type"])
        sections.append(dict(form=form, meta=f["meta"], header=hdr, values=values, notes=notes, prefix=f["prefix"] or None,
                             actions=_plan_rows(db, rnd, d.id, sh["area_type"])))
    if not sections:
        raise HTTPException(404, "แผนกนี้ยังไม่มีแบบประเมินในรอบนี้")
    data = xlsx_forms.build_workbook(sections)
    from urllib.parse import quote
    name = f"5S_{d.code}_{rnd.id}.xlsx"
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename={name}; filename*=UTF-8''{quote(name)}"})


@router.get("/sheet/template.xlsx")
def sheet_template(key: str = "", user=Depends(current_user), db=Depends(get_db)):
    """แบบฟอร์มเปล่าของแบบประเมินทุกแบบ (หรือแบบเดียว) สำหรับพิมพ์ไปตรวจหน้างาน"""
    from . import forms as forms_mod, xlsx_forms
    metas = forms_mod.meta_all()
    sections = []
    for f in forms_mod.summary(db):
        if key and f["key"] != key.upper():
            continue
        items = [dict(code=k.code, form=k.form, text=k.text, text_en=k.text_en or "", levels=list(k.levels or []))
                 for k in f["items"] if k.active]
        m = metas.get(f["key"]) or {}
        sections.append(dict(form=xlsx_forms.form_from_checklist(items, m, f["area_type"]), meta=m or None,
                             header=dict(area=f["area_type"]), prefix=m.get("prefix") or f["key"]))
    if not sections:
        raise HTTPException(404, "ยังไม่ได้ติดตั้งแบบประเมิน")
    data = xlsx_forms.build_workbook(sections)
    name = f"5S_audit_forms{'_' + key.upper() if key else ''}.xlsx"
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename={name}"})


def _image_response(data: bytes) -> Response:
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@router.post("/photos/{pid}/appeal")
def photo_appeal(pid: int, request: Request, note: str = Form(""), user=Depends(current_user), db=Depends(get_db)):
    """แผนกเจ้าของภาพขอให้กรรมการทบทวนผลของภาพ พร้อมเหตุผล (หนึ่งคำขอต่อผลหนึ่งครั้ง)"""
    p = get_photo(db, pid, user)
    rnd = db.get(Round, p.round_id)
    if p.department_id not in [d.id for d in upload_depts(user, db)]:
        raise HTTPException(403, "ขอทบทวนได้เฉพาะภาพของแผนกตัวเอง")
    note = (note or "").strip()[:1000]
    if p.status not in ("done", "rejected"):
        flash(request, "ขอทบทวนได้เมื่อภาพมีผลแล้ว", "err")
    elif rnd.status != "open":
        flash(request, "รอบนี้ปิดแล้ว จึงขอทบทวนผ่านระบบไม่ได้ ติดต่อกรรมการโดยตรง", "err")
    elif p.appeal_status == "open":
        flash(request, "ภาพนี้มีคำขอทบทวนที่รอกรรมการอยู่แล้ว", "err")
    elif len(note) < 10:
        flash(request, "อธิบายว่าผลข้อใดไม่ตรงกับสภาพจริง และเพราะอะไร (อย่างน้อย 10 ตัวอักษร)", "err")
    else:
        p.appeal_status, p.appeal_note, p.appeal_by, p.appeal_at = "open", note, user.full_name or user.username, now()
        p.appeal_reply, p.appeal_closed_by, p.appeal_closed_at = "", "", None
        log(db, user, "appeal_photo", f"ภาพ {p.id} {p.department.name} / {p.area_name}: {note[:300]}")
        db.commit()
        link = (settings_store.load().get("public_url") or "").rstrip("/")
        notify.alert_admin(db, f"appeal_{p.id}", f"แผนก {p.department.name} ขอทบทวนผลของภาพ {p.area_name}: {note[:300]}"
                           + (f"\n{link}/photos/{p.id}" if link else ""), 1)
        flash(request, "ส่งคำขอทบทวนแล้ว กรรมการจะดูภาพและตอบกลับในหน้านี้")
    return RedirectResponse(f"/photos/{pid}", 303)


@router.get("/photos/{pid}/image")
def photo_image(pid: int, user=Depends(current_user), db=Depends(get_db)):
    from . import blobstore
    p = get_photo(db, pid, user)
    data = blobstore.photo_image(db, p)
    if data is None:
        thumb = db.get(PhotoThumb, p.id)
        data = thumb.data if thumb is not None else None
    if data is None:
        raise HTTPException(404, "ไม่พบไฟล์ภาพ")
    return _image_response(data)


@router.get("/photos/{pid}/thumb")
def photo_thumb(pid: int, user=Depends(current_user), db=Depends(get_db)):
    p = get_photo(db, pid, user)
    blob = db.get(PhotoThumb, p.id)
    if blob is None:
        raise HTTPException(404, "ไม่พบไฟล์ภาพ")
    return _image_response(blob.data)


@router.post("/photos/{pid}/delete")
def photo_delete(pid: int, request: Request, user=Depends(current_user), db=Depends(get_db)):
    p = get_photo(db, pid, user)
    rnd = db.get(Round, p.round_id)
    if not can_delete(user, p, rnd):
        raise HTTPException(403, "ลบได้เฉพาะภาพที่คุณส่งเอง และรอบการตรวจยังเปิดอยู่")
    from . import blobstore
    blobstore.drop_photo_images(db, [p])
    db.query(PhotoThumb).filter(PhotoThumb.photo_id == p.id).delete()
    db.query(Photo).filter(Photo.after_of == p.id).update({"after_of": None})
    db.query(Action).filter(Action.photo_id == p.id).update({"photo_id": None})
    log(db, user, "delete_photo", f"ภาพ {p.id} {p.department.name} / {p.area_name}")
    db.delete(p)
    db.commit()
    flash(request, "ลบภาพแล้ว")
    return RedirectResponse(f"/photos?round={rnd.id}", 303)


# --------------------------------------------------------------------------- อันดับ รายงาน ส่งออก
@router.get("/ranking", response_class=HTMLResponse)
def ranking_page(request: Request, round: int = 0, group: str = "", user=Depends(current_user), db=Depends(get_db)):
    s = settings_store.load()
    rounds = db.query(Round).filter(Round.status != "planned").order_by(Round.id.desc()).all()
    rnd = db.get(Round, round) if round else active_round(db)
    ranking, allowed = None, False
    if rnd:
        allowed = can_rank(user, rnd, s)
        if allowed:
            ranking = scoring.round_ranking(db, rnd)
    if ranking and group and group in ranking["groups"]:           # แสดงเฉพาะกลุ่มที่เลือก โดยใช้อันดับภายในกลุ่ม
        ranking = dict(ranking, ranked=[r for r in ranking["ranked"] if r["group"] == group],
                       unranked=[r for r in ranking["unranked"] if r["group"] == group],
                       idle=[r for r in ranking["idle"] if r["group"] == group])
    else:
        group = ""
    return render(request, "ranking.html", user, db, rounds=rounds, rnd=rnd, ranking=ranking, allowed=allowed, group=group)


@router.get("/rounds/{rid}/dept/{did}", response_class=HTMLResponse)
def dept_report(rid: int, did: int, request: Request, user=Depends(current_user), db=Depends(get_db)):
    s = settings_store.load()
    rnd, dept = db.get(Round, rid), db.get(Department, did)
    if rnd is None or dept is None:
        raise HTTPException(404, "ไม่พบรอบการตรวจหรือแผนกนี้")
    own = did in dept_ids(user)
    if not own and not (can_view_dept(user, did, s) and can_rank(user, rnd, s)):
        raise HTTPException(403, "ยังดูรายงานของแผนกอื่นไม่ได้จนกว่าจะปิดรอบ")
    ranking = scoring.round_ranking(db, rnd)
    row = scoring.find_row(ranking, did)
    photos_ = (db.query(Photo).filter(Photo.round_id == rid, Photo.department_id == did)
               .order_by(Photo.percent.asc().nulls_last(), Photo.id).all())
    summary = (db.query(DeptSummary).filter(DeptSummary.round_id == rid, DeptSummary.department_id == did)
               .order_by(DeptSummary.id.desc()).first())
    old = scoring.superseded(photos_) if s.get("after_replaces", True) else set()
    actions, seen = [], set()        # คำแนะนำรวมจากภาพคะแนนต่ำก่อน ไม่ต้องเรียก AI เพิ่ม
    for p in photos_:
        if p.id in old:
            continue
        for a in (p.analysis or {}).get("top_actions", []):
            if a not in seen and len(actions) < 8:
                seen.add(a)
                actions.append(dict(text=a, photo=p))
    return render(request, "dept_report.html", user, db, rnd=rnd, dept=dept, row=row, ranking=ranking,
                  photos=photos_, summary=summary, actions=actions, old=old, show_rank=can_rank(user, rnd, s))


@router.get("/rounds/{rid}/report", response_class=HTMLResponse)
def full_report(rid: int, user=Depends(current_user), db=Depends(get_db)):
    rnd = db.get(Round, rid)
    if rnd is None:
        raise HTTPException(404, "ไม่พบรอบการตรวจนี้")
    s = settings_store.load()
    if not (can(user, "export") or (s["member_see_all"] and can_rank(user, rnd, s))):
        raise HTTPException(403, "รายงานรวมเปิดให้ดูเมื่อปิดรอบการตรวจแล้ว หรือเมื่อได้รับสิทธิ์ส่งออกข้อมูล")
    return HTMLResponse(backup.render_report(db, rnd))


EXPORTS = {
    "scores.xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "5S_{name}.xlsx"),
    "ranking.csv": ("text/csv; charset=utf-8", "5S_{name}_อันดับ.csv"),
    "photos.csv": ("text/csv; charset=utf-8", "5S_{name}_รายภาพ.csv"),
    "data.json": ("application/json", "5S_{name}.json"),
    "checks.csv": ("text/csv; charset=utf-8", "5S_{name}_รายข้อ.csv"),
}


@router.get("/rounds/{rid}/export/{kind}")
def export(rid: int, kind: str, dept: int = 0, user=Depends(need("export")), db=Depends(get_db)):
    rnd = db.get(Round, rid)
    if rnd is None or kind not in EXPORTS:
        raise HTTPException(404, "ไม่พบรอบการตรวจหรือรูปแบบไฟล์นี้")
    if kind == "scores.xlsx":
        data = backup.export_excel(db, rnd)
    elif kind == "ranking.csv":
        data = backup.ranking_csv(db, rnd)
    elif kind == "photos.csv":
        data = backup.photos_csv(db, rnd, dept)
    elif kind == "checks.csv":
        data = backup.checks_csv(db, rnd, dept)
    else:
        data = backup.round_json(db, rnd)
    log(db, user, "export", f"{rnd.name}: {kind}")
    db.commit()
    mime, pattern = EXPORTS[kind]
    return Response(data, media_type=mime, headers=download(pattern.format(name=rnd.name), f"5S_round_{rid}_{kind}"))


@router.get("/rounds/{rid}/dataset.zip")
def dataset_export(rid: int, user=Depends(need("export")), db=Depends(get_db)):
    """ภาพที่ยืนยันผลแล้วพร้อมป้ายกำกับ สำหรับฝึกโมเดลตรวจจับในภายหลัง"""
    import os
    import tempfile
    from fastapi.responses import FileResponse
    from starlette.background import BackgroundTask
    rnd = db.get(Round, rid)
    if rnd is None:
        raise HTTPException(404, "ไม่พบรอบการตรวจนี้")
    fd, path = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    try:
        n = backup.build_dataset_zip(db, rnd, path)
    except Exception:
        os.unlink(path)
        raise
    log(db, user, "export", f"{rnd.name}: dataset {n} ภาพ")
    db.commit()
    return FileResponse(path, media_type="application/zip", background=BackgroundTask(os.unlink, path),
                        headers=download(f"5S_{rnd.name}_dataset.zip", f"5S_round_{rid}_dataset.zip"))


def trend_data(db, limit: int = 8) -> dict:
    rounds = list(reversed(db.query(Round).filter(Round.status != "planned").order_by(Round.id.desc()).limit(limit).all()))
    table, depts = {}, {}
    for r in rounds:
        rk = scoring.round_ranking(db, r, with_prev=False)
        for row in rk["ranked"] + rk["unranked"]:
            depts[row["dept"].id] = row["dept"]
            table.setdefault(row["dept"].id, {})[r.id] = dict(avg=row["avg"], rank=row["rank"], scored=row["scored"])
    order = sorted(depts.values(), key=lambda d: d.name)
    return dict(rounds=rounds, depts=order, table=table)


@router.get("/trend", response_class=HTMLResponse)
def trend(request: Request, user=Depends(current_user), db=Depends(get_db)):
    s = settings_store.load()
    data = trend_data(db)
    data["rounds"] = [r for r in data["rounds"] if can_rank(user, r, s)]
    if not can_view_dept(user, -1, s):
        data["depts"] = [d for d in data["depts"] if d.id in dept_ids(user)]
    return render(request, "trend.html", user, db, **data)


@router.get("/trend.csv")
def trend_csv(user=Depends(need("export")), db=Depends(get_db)):
    data = trend_data(db, 24)
    rows = [["แผนก"] + [r.name for r in data["rounds"]]]
    for d in data["depts"]:
        rows.append([d.name] + [(data["table"].get(d.id, {}).get(r.id) or {}).get("avg", "") or "" for r in data["rounds"]])
    return Response(backup._csv(rows), media_type="text/csv; charset=utf-8",
                    headers=download("5S_แนวโน้มคะแนน.csv", "5S_trend.csv"))


@router.get("/favicon.ico", include_in_schema=False)
def favicon():
    """หน้าที่ไม่ได้ใช้แม่แบบหลัก (รายงานสำหรับพิมพ์) ไม่มีลิงก์ไอคอน เบราว์เซอร์จึงขอที่อยู่นี้เอง"""
    return RedirectResponse("/static/icon-192.png", 308)


@router.get("/healthz")
def healthz():
    return JSONResponse({"ok": True, "version": config.APP_VERSION})
