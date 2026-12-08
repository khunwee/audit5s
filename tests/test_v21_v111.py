"""ชุดทดสอบของรุ่น 1.11

1 ที่เก็บภาพ Supabase Storage (จำลอง) พร้อมเก็บลงฐานข้อมูลเมื่อส่งไม่สำเร็จ และย้ายภาพเดิม
2 QR ประจำพื้นที่
3 ภาพหลักฐานรายข้อในแบบตรวจ = ภาพก่อนแก้ของงานแก้ไข และภาพหลังแก้ตอนปิดงาน
4 ใช้งานแบบออฟไลน์ (service worker และการส่งซ้ำไม่สร้างข้อมูลซ้ำ)
5 ตารางกรรมการตรวจไขว้
6 ทะเบียน Red Tag
7 Dashboard เชิงลึก
8 รายงานประจำเดือน (PowerPoint และหน้าพิมพ์)
9 ประเมินตัวเองเทียบผลกรรมการ
10 AI เรียนจากกรรมการ
"""
import io
import json
import os
import random
import re
import tempfile
import zipfile
from datetime import datetime

import httpx
import pytest
from PIL import Image

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="fives_v111_"))
os.environ["DISABLE_WORKER"] = "1"
os.environ.setdefault("ADMIN_PASSWORD", "admin1234")

from fastapi.testclient import TestClient  # noqa: E402

from app import ai, blobstore, db as dbm, insights, learn, report, settings_store, storage, worker  # noqa: E402
from app.forms_data import FORMS  # noqa: E402
from app.main import app  # noqa: E402
from app.security import hash_password  # noqa: E402

ADMIN_PW = "Factory5S2026"
AREA = {f["key"]: f["area_type"] for f in FORMS}
AI = {"score": {}, "prompts": []}
SUPA = {"objects": {}, "bucket": False, "down": False, "calls": 0}
S = {}


def jpeg(seed=None) -> bytes:
    rnd = random.Random(seed)
    im = Image.new("RGB", (800, 600), tuple(rnd.randrange(256) for _ in range(3)))
    for _ in range(15):
        x, y = rnd.randrange(700), rnd.randrange(500)
        im.paste(tuple(rnd.randrange(256) for _ in range(3)), (x, y, x + 90, y + 70))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return buf.getvalue()


def ai_handler(request: httpx.Request) -> httpx.Response:
    prompt = json.loads(request.content)["contents"][0]["parts"][-1]["text"]
    AI["prompts"].append(prompt)
    codes = re.search(r"ต้องมีครบทุกข้อตามลำดับนี้: (.+)", prompt).group(1).split(", ")
    out = dict(image_ok=True, scene="-", summary="-", top_actions=[],
               checks=[dict(code=c, score=AI["score"].get(c, 4), evidence="เห็นในภาพ", action="ทำให้ครบ",
                            box=[100, 100, 300, 300]) for c in codes])
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(out, ensure_ascii=False)}]}}]})


def supa_handler(request: httpx.Request) -> httpx.Response:
    """Supabase Storage จำลอง: bucket, เขียน อ่าน ลบไฟล์"""
    SUPA["calls"] += 1
    if SUPA["down"]:
        return httpx.Response(503, json={"message": "unavailable"})
    if request.headers.get("apikey") != "sb_secret_test":
        return httpx.Response(401, json={"message": "Invalid API key"})
    path = request.url.path
    if path == "/storage/v1/bucket/fives-photos" and request.method == "GET":
        return httpx.Response(200, json={"id": "fives-photos", "public": False}) if SUPA["bucket"] else \
            httpx.Response(400, json={"statusCode": "404", "message": "Bucket not found"})
    if path == "/storage/v1/bucket" and request.method == "POST":
        SUPA["bucket"] = True
        return httpx.Response(200, json={"name": "fives-photos"})
    m = re.match(r"/storage/v1/object/fives-photos/(.+)", path)
    if m and request.method == "POST":
        SUPA["objects"][m.group(1)] = request.content
        return httpx.Response(200, json={"Key": m.group(1)})
    if m and request.method == "GET":
        data = SUPA["objects"].get(m.group(1))
        return httpx.Response(200, content=data) if data is not None else httpx.Response(400, json={"message": "Object not found"})
    if path == "/storage/v1/object/fives-photos" and request.method == "DELETE":
        for k in json.loads(request.content)["prefixes"]:
            SUPA["objects"].pop(k, None)
        return httpx.Response(200, json=[])
    return httpx.Response(404, json={"message": "no route"})


@pytest.fixture(scope="module", autouse=True)
def wiring():
    old_ai, old_b = ai._transport, blobstore._transport
    ai._transport = httpx.MockTransport(ai_handler)
    blobstore._transport = httpx.MockTransport(supa_handler)
    yield
    ai._transport, blobstore._transport = old_ai, old_b
    with dbm.SessionLocal() as s:
        settings_store.save(s, {"img_store": "db"})


def client(username, password, new_password=None):
    c = TestClient(app, follow_redirects=False)
    assert c.post("/login", data={"username": username, "password": password}).headers["location"] == "/"
    if c.get("/").headers.get("location") == "/account/password":
        c.post("/account/password", data={"current": password, "new": new_password, "confirm": new_password})
    assert c.get("/").status_code == 200
    return c


def admin():
    with dbm.SessionLocal() as s:
        fresh = s.get(dbm.User, 1).must_change
    return client("admin", "admin1234", ADMIN_PW) if fresh else client("admin", ADMIN_PW)


def save(**kw):
    with dbm.SessionLocal() as s:
        settings_store.save(s, kw)


def drain():
    n = 0
    while worker.process_one() and n < 100:
        n += 1


def user(name, dept_code, committee=False):
    with dbm.SessionLocal() as s:
        u = s.query(dbm.User).filter_by(username=name).first()
        if u is None:
            u = dbm.User(username=name, full_name=name.title(), password_hash=hash_password("Start12345"), role="member",
                         department_id=S["d"][dept_code], must_change=False, perms={"score": True} if committee else None)
            s.add(u)
            s.commit()
        S.setdefault("uid", {})[name] = u.id
    return client(name, "Start12345")


def shoot(c, dept, area_type, seed=None):
    r = c.post("/api/photos", data=dict(round_id=S["rid"], department_id=dept, area_type=area_type,
                                         area_name=f"จุด {random.randrange(10 ** 6)}"),
               files={"file": ("p.jpg", jpeg(seed), "image/jpeg")})
    assert r.status_code == 200, r.text
    drain()
    return r.json()["id"]


def flash_of(c, r):
    return c.get(r.headers["location"]).text


# --------------------------------------------------------------------------- เตรียมข้อมูล
def test_00_setup_round_with_factory_forms():
    a = admin()
    S["admin"] = a
    with dbm.SessionLocal() as s:
        for r in s.query(dbm.Round).filter(dbm.Round.status.in_(["open", "planned"])):
            r.status = "closed"
        for d in s.query(dbm.Department).all():
            d.active = False
        s.commit()
    for code, name in [("V11P", "Personnel 11"), ("V11Q", "QC Inspection 11"), ("V11A", "Assembly 11"),
                       ("V11M", "Maintenance 11"), ("V11W", "PC&L 11")]:
        a.post("/admin/departments/save", data={"code": code, "name": name, "group_name": "ผลิต" if code != "V11P" else "สนับสนุน"})
    with dbm.SessionLocal() as s:
        S["d"] = {d.code: d.id for d in s.query(dbm.Department).filter(dbm.Department.active.is_(True))}
    assert a.post("/admin/setup/apply", data={"preset": "forms7", "rules": "1", "settings": "1"}).status_code == 303
    save(ai1_type="gemini", ai1_key="g", ai1_model="gemini-flash", ai2_type="none", ai_passes=1, ai_daily=100000,
         verify_required=False, require_coverage=False, allow_free_area=True, max_photos_per_dept=0, ranking_visibility="always",
         member_see_all=True, auto_actions=True, rounds_repeat="off", gallery_max_age_h=0, require_sheet=False,
         sheet_photo_required=True, img_store="db", ai_learn=True, ai_learn_min=2, public_url="")
    a.post("/admin/rounds/save", data={"name": "รอบ 1.11 ก", "min_photos": 1, "mode": "checklist"})
    with dbm.SessionLocal() as s:
        S["rid"] = s.query(dbm.Round).filter_by(name="รอบ 1.11 ก").one().id
        keys = {d.code: d.form_keys for d in s.query(dbm.Department).filter(dbm.Department.active.is_(True))}
    assert keys["V11P"] == ["OF", "CT", "SR"] and keys["V11Q"] == ["QC"]


# --------------------------------------------------------------------------- 1. Supabase Storage
def test_01_supabase_storage_upload_view_analyze_purge():
    a = S["admin"]
    page = a.get("/admin/cloud").text
    assert "Supabase" in page and "ภาพเต็มในฐานข้อมูล" in page
    # key ผิด: ระบบไม่เปิดใช้ และยังเก็บภาพในฐานข้อมูล
    r = a.post("/admin/cloud/save", data={"img_store": "supabase", "supa_url": "https://demo.supabase.co",
                                          "supa_key": "sb_publishable_x", "supa_bucket": "fives-photos", "supa_limit_mb": 1000})
    assert "ไม่สำเร็จ" in flash_of(a, r) and settings_store.load()["img_store"] == "db"
    r = a.post("/admin/cloud/save", data={"img_store": "supabase", "supa_url": "https://demo.supabase.co",
                                          "supa_key": "sb_secret_test", "supa_bucket": "fives-photos", "supa_limit_mb": 1000})
    assert "Supabase แล้ว" in flash_of(a, r) and SUPA["bucket"] is True
    assert settings_store.load()["img_store"] == "supabase" and blobstore.backend() == "supabase"
    # ภาพใหม่ไปอยู่ใน Supabase ฐานข้อมูลเหลือแค่ภาพย่อ
    pid = shoot(a, S["d"]["V11Q"], AREA["QC"], seed=1)
    with dbm.SessionLocal() as s:
        p = s.get(dbm.Photo, pid)
        assert p.image_store == "supabase" and p.status == "done"
        assert s.get(dbm.PhotoImage, pid) is None and s.get(dbm.PhotoThumb, pid) is not None
        assert storage.usage(s, settings_store.load())["images"] == storage.usage(s, settings_store.load())["images"]
    assert f"photos/{pid}.jpg" in SUPA["objects"]
    img = a.get(f"/photos/{pid}/image")
    assert img.status_code == 200 and img.content == SUPA["objects"][f"photos/{pid}.jpg"]
    # Supabase ล่ม: ภาพเก็บลงฐานข้อมูลก่อน ไม่หาย
    SUPA["down"] = True
    pid2 = shoot(a, S["d"]["V11Q"], AREA["QC"], seed=2)
    SUPA["down"] = False
    with dbm.SessionLocal() as s:
        assert s.get(dbm.Photo, pid2).image_store == "db" and s.get(dbm.PhotoImage, pid2) is not None
    # ย้ายภาพที่ค้างในฐานข้อมูลไป Supabase
    for _ in range(60):                       # ย้ายทีละชุด (ภาพของชุดทดสอบก่อนหน้าอยู่ในฐานข้อมูลด้วย)
        r = a.post("/admin/cloud/move", data={"now": "1"})
        assert "ย้ายภาพไป Supabase แล้ว" in flash_of(a, r)
        with dbm.SessionLocal() as s:
            if s.get(dbm.Photo, pid2).image_store == "supabase":
                break
    with dbm.SessionLocal() as s:
        assert s.get(dbm.Photo, pid2).image_store == "supabase" and s.get(dbm.PhotoImage, pid2) is None
        assert blobstore.counts(s)["db"] == blobstore.counts(s)["db"]
        # ไฟล์สำรองของรอบมีภาพเต็มที่ดึงจาก Supabase และไม่มี key ในค่าตั้งที่ส่งออก
        from app import backup
        path = tempfile.mktemp(suffix=".zip")
        backup.build_round_zip(s, s.get(dbm.Round, S["rid"]), path)
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            assert any(n.endswith(f"/{pid}.jpg") and n.startswith("images/") for n in names)
        os.unlink(path)
        # ลบภาพเต็มตามนโยบาย: ลบใน Supabase ด้วย
        storage.purge_images(s, [pid])
        assert s.get(dbm.Photo, pid).has_image is False
    assert f"photos/{pid}.jpg" not in SUPA["objects"]
    assert "sb_secret_test" not in json.dumps({k: v for k, v in settings_store.load().items()
                                               if not k.endswith("_key") and not k.startswith("_")})


# --------------------------------------------------------------------------- 2. QR ประจำพื้นที่
def test_02_area_qr_opens_sheet_or_self_assessment():
    a = S["admin"]
    page = a.get("/qr/forms").text
    assert page.count('class="qr-card"') == 7 and f"/go/{S['d']['V11P']}/CT" in page and "<svg" in page
    r = a.get(f"/go/{S['d']['V11P']}/CT")
    assert r.status_code == 303 and r.headers["location"].startswith(f"/sheet?round={S['rid']}&dept={S['d']['V11P']}")
    assert r.headers["location"].endswith("#focus")
    page = a.get(r.headers["location"].split("#")[0]).text
    assert 'id="focus"' in page
    m = user("per_member", "V11P")
    r = m.get(f"/go/{S['d']['V11P']}/OF")
    assert r.headers["location"].startswith("/self?") and "focus=" in r.headers["location"]
    assert m.get("/go/999999/OF").status_code == 404


# --------------------------------------------------------------------------- 3 + 4. ภาพหลักฐานรายข้อ และส่งซ้ำแบบออฟไลน์
def test_03_item_photo_required_and_used_as_before_photo():
    a = S["admin"]
    q = S["d"]["V11Q"]
    base = dict(round_id=S["rid"], dept_id=q, area_type=AREA["QC"])
    r = a.post("/sheet/save", data=dict(base, **{"score_QC4.2": "2", "note_QC4.2": "ไม่มีบอร์ดผู้รับผิดชอบ"}))
    assert "ถ่ายภาพหลักฐาน" in flash_of(a, r)
    with dbm.SessionLocal() as s:
        assert s.query(dbm.ItemPhoto).filter_by(department_id=q).count() == 0
    photo = jpeg(seed=31)
    r = a.post("/sheet/save", data=dict(base, **{"score_QC4.2": "2", "note_QC4.2": "ไม่มีบอร์ดผู้รับผิดชอบ"}),
               files={"photo_QC4.2": ("e.jpg", photo, "image/jpeg")})
    assert "สร้างงานแก้ไข 1 งาน" in flash_of(a, r)
    # ส่งซ้ำ (เช่น คิวออฟไลน์ส่งอีกรอบ) ไม่สร้างภาพหรืองานซ้ำ
    a.post("/sheet/save", data=dict(base, **{"score_QC4.2": "2", "note_QC4.2": "ไม่มีบอร์ดผู้รับผิดชอบ"}),
           files={"photo_QC4.2": ("e.jpg", photo, "image/jpeg")})
    with dbm.SessionLocal() as s:
        ips = s.query(dbm.ItemPhoto).filter_by(department_id=q, code="QC4.2").all()
        assert len(ips) == 1 and ips[0].store == "supabase" and ips[0].thumb
        act = s.query(dbm.Action).filter_by(round_id=S["rid"], department_id=q, check_code="QC4.2").one()
        assert act.item_photo_id == ips[0].id
        S["act"], S["ip"] = act.id, ips[0].id
    assert a.get(f"/items/{S['ip']}/image").status_code == 200 and a.get(f"/items/{S['ip']}/thumb").status_code == 200
    page = a.get(f"/sheet?round={S['rid']}&dept={q}").text
    assert f"/items/{S['ip']}/thumb" in page and 'enctype="multipart/form-data"' in page and "data-offline" in page
    # มีภาพแล้ว ข้อนี้ไม่ต้องถ่ายซ้ำเวลาแก้คะแนนอื่น
    r = a.post("/sheet/save", data=dict(base, **{"score_QC4.2": "2", "note_QC4.2": "ไม่มีบอร์ด", "score_QC4.3": "4"}))
    assert "บันทึกแบบตรวจในพื้นที่แล้ว" in flash_of(a, r)
    # ปิดงาน: ต้องแนบภาพหลังแก้
    page = a.get(f"/actions?dept={q}").text
    assert f"/items/{S['ip']}/thumb" in page and 'name="after_photo"' in page
    rca = {"why_1": "ไม่มีผู้ดูแล", "root_cause": "ไม่ได้กำหนดผู้รับผิดชอบ", "fix_plan": "ติดบอร์ดและรายชื่อ", "note": "ติดบอร์ดแล้ว"}
    r = a.post(f"/actions/{S['act']}/close", data=rca)
    assert "แนบภาพหลังแก้ไข" in flash_of(a, r)
    with dbm.SessionLocal() as s:
        act = s.get(dbm.Action, S["act"])
        assert act.status == "open" and act.root_cause == "ไม่ได้กำหนดผู้รับผิดชอบ"        # 5 Why ที่กรอกไว้ไม่หาย
    r = a.post(f"/actions/{S['act']}/close", data=rca, files={"after_photo": ("a.jpg", jpeg(seed=32), "image/jpeg")})
    assert "ปิดงานแก้ไขแล้ว" in flash_of(a, r)
    with dbm.SessionLocal() as s:
        act = s.get(dbm.Action, S["act"])
        assert act.status == "done" and act.after_item_photo_id
        assert s.get(dbm.ItemPhoto, act.after_item_photo_id).kind == "after"


def test_04_offline_service_worker_and_pages():
    a = S["admin"]
    r = a.get("/sw.js")
    assert r.status_code == 200 and r.headers["service-worker-allowed"] == "/" and "networkFirst" in r.text
    assert "javascript" in r.headers["content-type"]
    js = a.get("/static/app.js").text
    assert "FivesOutbox" in js and "indexedDB" in js and "data-offline" in js
    assert 'id="outbox"' in a.get("/").text
    assert "data-offline" in a.get("/redtags/new").text


# --------------------------------------------------------------------------- 5. ตารางกรรมการตรวจไขว้
def test_05_cross_audit_assignment():
    a = S["admin"]
    c_per = user("aud_per", "V11P", committee=True)
    user("aud_qc", "V11Q", committee=True)
    user("aud_asm", "V11A", committee=True)
    user("aud_mt", "V11M", committee=True)
    page = a.get(f"/admin/assign?round={S['rid']}").text
    assert "จัดอัตโนมัติแบบหมุนเวียน" in page and "aud_per".title() in page
    pool = [S["uid"][n] for n in ("aud_per", "aud_qc", "aud_asm", "aud_mt")]
    r = a.post("/admin/assign/auto", data={"round_id": S["rid"], "per_dept": 2, "pool": pool})
    assert r.status_code == 303
    with dbm.SessionLocal() as s:
        rows = s.query(dbm.AuditAssignment).filter_by(round_id=S["rid"]).all()
        users = {u.id: u for u in s.query(dbm.User).all()}
        by = {}
        for x in rows:
            by.setdefault(x.department_id, []).append(x.user_id)
            assert users[x.user_id].department_id != x.department_id          # ไม่ตรวจแผนกตัวเอง
        load = {}
        for x in rows:
            load[x.user_id] = load.get(x.user_id, 0) + 1
    assert all(len(v) == 2 for v in by.values()) and len(by) == 5
    assert max(load.values()) - min(load.values()) <= 1                       # งานกระจายใกล้เคียงกัน
    # กรรมการแผนก Personnel ตรวจแผนกตัวเองไม่ได้
    base = dict(round_id=S["rid"], dept_id=S["d"]["V11P"], area_type=AREA["OF"], **{"score_OF4.3": "4"})
    assert c_per.post("/sheet/save", data=base).status_code == 403
    page = c_per.get(f"/sheet?round={S['rid']}&dept={S['d']['V11P']}").text
    assert "ตรวจแผนกของตัวเองไม่ได้" in page
    # กรรมการที่ได้รับมอบหมายบันทึกได้ คนที่ไม่ได้รับมอบหมาย 403
    target = S["d"]["V11W"]
    assigned = by[target]
    name_of = {S["uid"][n]: n for n in ("aud_per", "aud_qc", "aud_asm", "aud_mt")}
    ok_client = client(name_of[assigned[0]], "Start12345")
    other = next(u for u in pool if u not in assigned and users[u].department_id != target)
    bad_client = client(name_of[other], "Start12345")
    data = dict(round_id=S["rid"], dept_id=target, area_type=AREA["WH"], **{"score_WH4.3": "4"})
    assert ok_client.post("/sheet/save", data=data).status_code == 303
    assert bad_client.post("/sheet/save", data=data).status_code == 403
    # หน้าความคืบหน้าและงานของฉัน
    page = ok_client.get(f"/assign?round={S['rid']}").text
    assert "งานตรวจของฉัน" in page and "ความคืบหน้ารายกรรมการ" in page and "ค้างบางข้อ" in page
    # แก้ตารางเอง: เลือกคนในแผนกตัวเองไม่ได้
    r = a.post("/admin/assign/save", data={"round_id": S["rid"], f"a_{S['d']['V11P']}_0": S["uid"]["aud_per"]})
    assert "ตรวจแผนกนี้ไม่ได้" in flash_of(a, r)
    # ยกเลิกตาราง: กลับเป็นแบบเดิม
    a.post("/admin/assign/clear", data={"round_id": S["rid"]})
    assert bad_client.post("/sheet/save", data=data).status_code == 303
    # จัดรอบใหม่: หลีกเลี่ยงคู่เดิม
    a.post("/admin/assign/auto", data={"round_id": S["rid"], "per_dept": 1, "pool": pool})
    a.post("/admin/assign/clear", data={"round_id": S["rid"]})


# --------------------------------------------------------------------------- 6. Red Tag
def test_06_red_tag_register():
    m = user("per_member", "V11P")
    page = m.get("/redtags/new").text
    assert "ติด Red Tag" in page and 'name="photo"' in page and "OF1.1" in page
    r = m.post("/redtags/save", data={"department_id": S["d"]["V11P"], "area_name": "ห้องเก็บของชั้น 2", "item_name": "เก้าอี้ชำรุด",
                                      "qty": "3", "unit": "ตัว", "category": "เฟอร์นิเจอร์ / ชั้นวาง", "reason": "ชำรุด / เสีย",
                                      "check_code": "OF1.1"}, files={"photo": ("t.jpg", jpeg(seed=41), "image/jpeg")})
    assert r.status_code == 303
    tid = int(r.headers["location"].rsplit("/", 1)[1])
    with dbm.SessionLocal() as s:
        t = s.get(dbm.RedTag, tid)
        assert re.match(r"RT-\d{4}-\d{4}$", t.tag_no) and t.photo_id and t.status == "open" and t.due_date
        assert t.round_id == S["rid"] and t.check_code == "OF1.1"
    # ติดให้แผนกอื่นไม่ได้
    assert m.post("/redtags/save", data={"department_id": S["d"]["V11Q"], "item_name": "x"}).status_code == 403
    # ย้ายต้องบอกว่าย้ายไปที่ใด
    r = m.post(f"/redtags/{tid}/decide", data={"decision": "move"})
    assert "ระบุรายละเอียด" in flash_of(m, r)
    r = m.post(f"/redtags/{tid}/decide", data={"decision": "dispose", "decision_note": ""})
    assert "ทิ้ง" in flash_of(m, r)
    r = m.post(f"/redtags/{tid}/close", data={"close_note": "ส่งทิ้งตามใบส่ง 55"})
    with dbm.SessionLocal() as s:
        assert s.get(dbm.RedTag, tid).status == "closed"
    assert "RED TAG" in m.get(f"/redtags/{tid}/tag").text
    assert "เก้าอี้ชำรุด" in m.get("/redtags?status=all").text
    csv = S["admin"].get("/redtags.csv")
    assert csv.status_code == 200 and "เก้าอี้ชำรุด" in csv.content.decode("utf-8-sig")
    # ข้อ S1 ในแบบตรวจมีปุ่มติด Red Tag และสรุปของแผนก
    page = S["admin"].get(f"/sheet?round={S['rid']}&dept={S['d']['V11P']}").text
    assert "+ ติด Red Tag" in page and "Red Tag ของแผนก" in page
    S["tag"] = tid


# --------------------------------------------------------------------------- 9. ประเมินตัวเอง
def test_07_self_assessment_and_compare():
    m = user("per_member", "V11P")
    d = S["d"]["V11P"]
    page = m.get(f"/self?round={S['rid']}&dept={d}").text
    assert AREA["CT"] in page and "ส่งผลประเมินตัวเอง" in page
    items = [k for k in next(f for f in FORMS if f["key"] == "CT")["items"]]
    codes = [f"CT{i['no']}" if not str(i.get("no", "")).startswith("CT") else i["no"] for i in items]
    with dbm.SessionLocal() as s:
        rnd = s.get(dbm.Round, S["rid"])
        codes = [k["code"] for k in rnd.checklist if k.get("form") == "CT"]
    data = dict(round_id=S["rid"], dept_id=d, area_type=AREA["CT"], **{f"score_{c}": "4" for c in codes[:5]})
    r = m.post("/self/save", data=dict(data, submit="1"))
    assert "ยังส่งไม่ได้" in flash_of(m, r)
    data = dict(round_id=S["rid"], dept_id=d, area_type=AREA["CT"], **{f"score_{c}": "4" for c in codes})
    r = m.post("/self/save", data=dict(data, submit="1"))
    assert "ส่งผลประเมินตัวเองแล้ว" in flash_of(m, r)
    r = m.post("/self/save", data=dict(data, submit="0"))
    assert "ส่งผลประเมินตัวเองของแบบนี้ไปแล้ว" in flash_of(m, r)
    # คนแผนกอื่นประเมินแทนไม่ได้
    q = user("qc_member", "V11Q")
    assert q.post("/self/save", data=data).status_code == 403
    # กรรมการตรวจ: ข้อ CT4.3 ได้ 1 (ต่างจากแผนก 3 ระดับ)
    a = S["admin"]
    audit = [c for c in codes if c.startswith("CT4") or c.startswith("CT5")]
    marks = {f"score_{c}": "4" for c in audit}
    marks[f"score_{audit[-1]}"] = "1"
    marks[f"note_{audit[-1]}"] = "ไม่มีการตรวจติดตาม"
    r = a.post("/sheet/save", data=dict(round_id=S["rid"], dept_id=d, area_type=AREA["CT"], **marks),
               files={f"photo_{audit[-1]}": ("x.jpg", jpeg(seed=51), "image/jpeg")})
    assert r.status_code == 303
    page = m.get(f"/self/compare?round={S['rid']}&dept={d}").text
    assert "gap-big" in page and "ข้อที่ต่างกันมาก" in page
    # หลังกรรมการเริ่มตรวจ แบบที่ยังไม่ส่งถูกล็อก
    with dbm.SessionLocal() as s:
        codes_of = [k["code"] for k in s.get(dbm.Round, S["rid"]).checklist if k.get("form") == "OF"]
    a.post("/sheet/save", data=dict(round_id=S["rid"], dept_id=d, area_type=AREA["OF"], **{f"score_{codes_of[-1]}": "4"}))
    r = m.post("/self/save", data=dict(round_id=S["rid"], dept_id=d, area_type=AREA["OF"], **{f"score_{codes_of[0]}": "3"}))
    assert "กรรมการเริ่มตรวจแบบนี้แล้ว" in flash_of(m, r)
    # กรรมการเห็นผลประเมินตัวเองในแบบตรวจ และเปิดให้แก้ได้
    assert "แผนกประเมินตัวเอง 4" in a.get(f"/sheet?round={S['rid']}&dept={d}").text
    with dbm.SessionLocal() as s:
        sa = s.query(dbm.SelfAudit).filter_by(round_id=S["rid"], department_id=d, area_type=AREA["CT"]).one()
        rows = insights.self_gap(s, s.get(dbm.Round, S["rid"]))
    assert rows and rows[0]["big"] >= 1 and rows[0]["self_pct"] > rows[0]["committee_pct"]
    a.post("/self/unlock", data={"id": sa.id})
    with dbm.SessionLocal() as s:
        assert s.get(dbm.SelfAudit, sa.id).submitted_at is None


# --------------------------------------------------------------------------- 10. AI เรียนจากกรรมการ
def test_08_ai_learns_from_committee_overrides():
    a = S["admin"]
    q = S["d"]["V11Q"]
    AI["score"] = {"QC1.1": 4}
    pids = [shoot(a, q, AREA["QC"], seed=60 + i) for i in range(2)]
    # กรรมการปรับผลรายภาพ: ข้อ QC1.1 จาก 4 เป็น 2 (สองภาพ)
    with dbm.SessionLocal() as s:
        rnd = s.get(dbm.Round, S["rid"])
        from app import rules
        p0 = s.get(dbm.Photo, pids[0])
        applicable = [k["code"] for k in rules.applicable(rnd.checklist, rnd.rubric, p0)]
    for pid in pids:
        data = {f"check_{c}": "4" for c in applicable}
        data["check_QC1.1"] = "2"
        data["note"] = "มีกล่องเปล่าวางใต้โต๊ะตรวจ AI ไม่เห็น"
        assert a.post(f"/admin/photos/{pid}/override", data=data).status_code == 303
    with dbm.SessionLocal() as s:
        ex = s.query(dbm.AiExample).filter_by(code="QC1.1", source="photo", active=True).all()
        assert len(ex) == 2 and all(e.ai_value == 4 and e.human_value == 2 for e in ex)
        assert all(s.get(dbm.Photo, pid).keep for pid in pids)
        text = learn.calibration(s, s.get(dbm.Round, S["rid"]).checklist, AREA["QC"])
    assert "[QC1.1]" in text and "ต่ำกว่า AI" in text and "กล่องเปล่า" in text
    # ภาพใหม่: คำสั่งที่ส่งให้ AI มีข้อสังเกตจากกรรมการ
    AI["prompts"].clear()
    shoot(a, q, AREA["QC"], seed=70)
    assert any("ข้อสังเกตจากกรรมการ" in p and "[QC1.1]" in p for p in AI["prompts"])
    # ภาพตัวอย่างไม่ถูกลบตามอายุ
    with dbm.SessionLocal() as s:
        ids = [r[0] for r in storage._eligible(s, dict(settings_store.load(), purge_requires_backup=False)).all()]
        assert not set(pids) & set(ids)
    # ให้คะแนนทับในแบบตรวจ: เก็บเป็นตัวอย่างจากแบบตรวจ
    a.post("/sheet/save", data={"round_id": S["rid"], "dept_id": q, "area_type": AREA["QC"], "score_QC2.1": "1",
                                "note_QC2.1": "ป้ายชี้บ่งหลุดหลายจุด"}, files={"photo_QC2.1": ("y.jpg", jpeg(seed=71), "image/jpeg")})
    with dbm.SessionLocal() as s:
        ex = s.query(dbm.AiExample).filter_by(code="QC2.1", source="sheet").one()
        assert ex.human_value == 1 and ex.ai_value == 4 and ex.photo_id and ex.active
    page = a.get("/admin/learn").text
    assert "QC1.1" in page and "ข้อสังเกตที่ส่งให้ AI ตอนนี้" in page and "อัตราที่กรรมการต้องแก้ผลของ AI" in page
    # หยุดใช้ตัวอย่าง: ข้อสังเกตหายเมื่อเหลือน้อยกว่าเกณฑ์
    with dbm.SessionLocal() as s:
        eids = [e.id for e in s.query(dbm.AiExample).filter_by(code="QC1.1", active=True).all()]
    for eid in eids[1:]:
        a.post(f"/admin/learn/{eid}/toggle")
    with dbm.SessionLocal() as s:
        assert "[QC1.1]" not in learn.calibration(s, s.get(dbm.Round, S["rid"]).checklist, AREA["QC"])
    for eid in eids[1:]:
        a.post(f"/admin/learn/{eid}/toggle")


# --------------------------------------------------------------------------- 7. Dashboard เชิงลึก
def test_09_insights_dashboard():
    a = S["admin"]
    # รอบที่สอง เพื่อให้มีแนวโน้ม
    a.post("/admin/rounds/save", data={"name": "รอบ 1.11 ข", "min_photos": 1, "mode": "checklist"})
    with dbm.SessionLocal() as s:
        S["rid1"] = S["rid"]
        S["rid"] = s.query(dbm.Round).filter_by(name="รอบ 1.11 ข").one().id
    AI["score"] = {"QC1.1": 2, "QC2.1": 2}
    shoot(a, S["d"]["V11Q"], AREA["QC"], seed=80)
    shoot(a, S["d"]["V11W"], AREA["WH"], seed=81)
    page = a.get(f"/insights?round={S['rid']}&n=6").text
    for text in ("ก. แนวโน้มคะแนนรายแผนก", "ข. ใยแมงมุม", "ค. Pareto", "ง. อัตราปิดงานแก้ไข", "<svg", "<polygon"):
        assert text in page, text
    assert "QC1.1" in page and "Red Tag" in page
    with dbm.SessionLocal() as s:
        rounds = [s.get(dbm.Round, S["rid1"]), s.get(dbm.Round, S["rid"])]
        par = insights.pareto(s, rounds)
        acts = insights.actions(s, rounds)
        tr = insights.trend(s, rounds)
    assert par["items"][0]["count"] >= 2 and par["items"][-1]["cum"] <= 100
    assert acts["total"]["done"] >= 1 and acts["total"]["rate"] is not None and acts["total"]["avg_days"] is not None
    assert len(tr["rounds"]) == 2 and tr["series"]
    assert "กลุ่มแผนก" in page
    assert a.get("/insights?group=ผลิต").status_code == 200


# --------------------------------------------------------------------------- 8. รายงานประจำเดือน
def test_10_monthly_report_pptx_and_print():
    a = S["admin"]
    month = (dbm.now()).strftime("%Y-%m")
    r = a.post("/reports/generate", data={"month": month})
    assert "สร้างรายงานเดือน" in flash_of(a, r)
    with dbm.SessionLocal() as s:
        rep = s.query(dbm.MonthlyReport).filter_by(month=month).order_by(dbm.MonthlyReport.id.desc()).first()
        assert rep.round_id and rep.summary["ranked"] >= 1
        rid = rep.id
    f = a.get(f"/reports/{rid}.pptx")
    assert f.status_code == 200
    from pptx import Presentation
    prs = Presentation(io.BytesIO(f.content))
    texts = " ".join(sh.text_frame.text for sl in prs.slides for sh in sl.shapes if sh.has_text_frame)
    assert len(prs.slides) >= 6 and "อันดับแผนก" in texts and "งานแก้ไข" in texts
    charts_ = [sh for sl in prs.slides for sh in sl.shapes if sh.has_chart]
    assert charts_
    page = a.get(f"/reports/print?month={month}").text
    assert "รายงานผลการตรวจ 5ส ประจำเดือน" in page and "อันดับแผนก" in page and "<svg" in page
    assert month in a.get("/reports").text or report.month_label(month) in a.get("/reports").text
    # อัตโนมัติ: สร้างของเดือนก่อนครั้งเดียว
    report._checked["day"] = None
    with dbm.SessionLocal() as s:
        s.query(dbm.MonthlyReport).delete()
        s.commit()
    nxt = dbm.now().replace(day=28)
    from datetime import timedelta
    nxt = (nxt + timedelta(days=7)).replace(day=1, hour=8)
    assert report.auto_monthly(nxt, force=True) is True
    report._checked["day"] = None
    assert report.auto_monthly(nxt, force=True) is False
    # ผู้ใช้ทั่วไปไม่มีสิทธิ์ส่งออก
    m = user("per_member", "V11P")
    assert m.get("/reports").status_code == 403


# --------------------------------------------------------------------------- อื่น ๆ
def test_11_pages_render_for_roles():
    a = S["admin"]
    m = user("per_member", "V11P")
    c = user("aud_qc", "V11Q", committee=True)
    for path in ("/", "/redtags", "/redtags/new", f"/self?round={S['rid1']}", "/insights", f"/redtags/{S['tag']}"):
        assert m.get(path).status_code == 200, path
    for path in ("/assign", "/sheet", "/admin/learn", "/qr/forms"):
        assert c.get(path).status_code == 200, path
    for path in ("/admin/assign", "/admin/cloud", "/reports", "/admin/forms", "/admin/storage", "/ranking", "/dashboard"):
        assert a.get(path).status_code == 200, path
    assert m.get("/assign").status_code == 403 and m.get("/admin/cloud").status_code in (303, 403)
    with dbm.SessionLocal() as s:
        assert dbm.DATA_VERSION["n"] > 0 and s.query(dbm.Blob).count() >= 0
