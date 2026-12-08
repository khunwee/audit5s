"""ชุดทดสอบของรุ่น 1.10: แบบประเมิน 9 แบบจากไฟล์ Excel ของแต่ละแผนก

- อ่านไฟล์ Excel ทั้ง 7 ไฟล์ (9 แบบ) ได้ตรงกับข้อมูลตั้งต้น พร้อมเกณฑ์สถานะของแต่ละแบบจากแผ่น Summary
- ผูกแผนกกับแบบประเมินอัตโนมัติจากชื่อแผนก (Personnel = สำนักงาน โรงอาหาร รอบโรงงาน) และแก้ในตารางได้
- สถานะของแบบตามเกณฑ์ของไฟล์ (2 ขั้น ผ่าน/ปรับปรุง หรือ 3 ขั้น 90/80) และรอบเดิมไม่เปลี่ยน
- กรรมการให้คะแนนข้อจากภาพเองได้ ตารางสรุปรายหมวดเหมือนแผ่น Summary
- ดาวน์โหลดแบบตรวจเป็น Excel แล้วอ่านกลับได้, นำเข้าไฟล์ของโรงงานที่กรอกแล้วพร้อม Action Plan
- งานแก้ไข: 5 Why, หลักฐาน, ตรวจยืนยันผล และตาราง Action Plan
"""
import glob
import io
import json
import os
import random
import re
import tempfile

import httpx
import openpyxl
import pytest
from PIL import Image

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="fives_v20_"))
os.environ["DISABLE_WORKER"] = "1"
os.environ.setdefault("ADMIN_PASSWORD", "admin1234")

from fastapi.testclient import TestClient  # noqa: E402

from app import ai, db as dbm, forms, scoring, settings_store, worker  # noqa: E402
from app.forms_data import FORMS  # noqa: E402
from app.main import app  # noqa: E402

ADMIN_PW = "Factory5S2026"
HERE = os.path.dirname(os.path.abspath(__file__))
XLSX = sorted(glob.glob(os.path.join(HERE, "..", "forms", "excel", "*.xlsx")))
AREA = {f["key"]: f["area_type"] for f in FORMS}
AI = {"score": {}}
S = {}


def jpeg() -> bytes:
    im = Image.new("RGB", (900, 700), tuple(random.randrange(256) for _ in range(3)))
    for _ in range(20):
        x, y = random.randrange(800), random.randrange(600)
        im.paste(tuple(random.randrange(256) for _ in range(3)), (x, y, x + 80, y + 60))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return buf.getvalue()


def ai_handler(request: httpx.Request) -> httpx.Response:
    prompt = json.loads(request.content)["contents"][0]["parts"][-1]["text"]
    codes = re.search(r"ต้องมีครบทุกข้อตามลำดับนี้: (.+)", prompt).group(1).split(", ")
    out = dict(image_ok=True, scene="-", summary="-", top_actions=[],
               checks=[dict(code=c, score=AI["score"].get(c, 4), evidence="เห็นในภาพ", action="ทำให้ครบตามระดับ 4",
                            box=[100, 100, 300, 300]) for c in codes])
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(out, ensure_ascii=False)}]}}]})


@pytest.fixture(scope="module", autouse=True)
def wiring():
    old = ai._transport
    ai._transport = httpx.MockTransport(ai_handler)
    yield
    ai._transport = old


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


def shoot(c, dept, area_type, **kw):
    r = c.post("/api/photos", data=dict(round_id=S["rid"], department_id=dept, area_type=area_type,
                                         area_name=kw.pop("area_name", f"จุด {random.randrange(10 ** 6)}"), **kw),
               files={"file": ("p.jpg", jpeg(), "image/jpeg")})
    assert r.status_code == 200, r.text
    drain()
    return r.json()["id"]


def flash_of(c, r):
    return c.get(r.headers["location"]).text


# --------------------------------------------------------------------------- อ่านไฟล์ Excel
def test_01_parse_factory_excel_files():
    assert len(XLSX) == 7
    got = {}
    for path in XLSX:
        with open(path, "rb") as fh:
            for f in forms.parse_xlsx(fh):
                got[f["title"]] = f
    assert len(got) == 9
    for f in FORMS:
        x = got[f["title"]]
        assert len(x["items"]) == 15 and [i["no"] for i in x["items"]] == [f"{a}.{b}" for a in range(1, 6) for b in range(1, 4)]
        assert [i["text"] for i in x["items"]] == [i["text"] for i in f["items"]], f["key"]
        assert [i["levels"] for i in x["items"]] == [i["levels"] for i in f["items"]], f["key"]
        assert x["bands"] == f["bands"] and x["else_label"] == f["else_label"]
    # เกณฑ์สถานะต่างกันตามแผ่น Summary ของแต่ละไฟล์
    assert got["QC INSPECTION 5S AUDIT"]["bands"] == [[90.0, "ผ่าน"]] and got["QC INSPECTION 5S AUDIT"]["else_label"] == "ปรับปรุง"
    assert [b[0] for b in got["PC&L / WAREHOUSE 5S AUDIT"]["bands"]] == [90.0, 80.0]
    assert got["MAINTENANCE 5S AUDIT"]["else_label"].startswith("แก้ไขเร่งด่วน")
    # แผ่น Action Plan ของโรงอาหารมีข้อค้นพบ 1 รายการ
    assert got["CANTEEN TYPE 5S AUDIT"]["actions"][0]["finding"].startswith("มีเศษอาหารตกค้าง")


def test_02_status_labels_follow_each_form():
    m = forms.builtin_meta()
    assert forms.status_label(89.9, m["QC"]) == "ปรับปรุง" and forms.status_label(90, m["QC"]) == "ผ่าน"
    assert forms.status_label(85, m["WH"]) == "ต้องมีแผนยกระดับ" and forms.status_label(79, m["WH"]) == "แก้ไขเร่งด่วน"
    assert forms.status_label(85, m["ST"]).startswith("ต้องมีแผนยกระดับ")
    assert forms.combined_meta([m["OF"], m["CT"], m["SR"]]) is m["OF"]
    assert forms.combined_meta([m["OF"], m["WH"]]) is None


# --------------------------------------------------------------------------- ติดตั้งและผูกแผนก
def test_03_preset_installs_nine_forms_and_maps_departments():
    a = admin()
    S["admin"] = a
    with dbm.SessionLocal() as s:
        for r in s.query(dbm.Round).filter(dbm.Round.status.in_(["open", "planned"])):
            r.status = "closed"
        for d in s.query(dbm.Department).all():
            d.active = False
        s.commit()
    for code, name in [("ASM", "Assembly"), ("PCL", "PC&L"), ("PER", "Personnel"), ("PRT", "Press & Tooling"),
                       ("QAL", "QA Lab Room"), ("QCI", "QC Inspection"), ("MTN", "Maintenance"), ("XYZ", "ฝ่ายขาย")]:
        a.post("/admin/departments/save", data={"code": code, "name": name, "group_name": ""})
    with dbm.SessionLocal() as s:
        S["d"] = {d.code: d.id for d in s.query(dbm.Department).filter(dbm.Department.active.is_(True))}
    assert a.post("/admin/setup/apply", data={"preset": "forms7", "rules": "1", "settings": "1"}).status_code == 303
    with dbm.SessionLocal() as s:
        assert s.query(dbm.Checkpoint).filter(dbm.Checkpoint.scale == 4, dbm.Checkpoint.active.is_(True)).count() == 135
        keys = {d.code: d.form_keys for d in s.query(dbm.Department).filter(dbm.Department.active.is_(True))}
    assert keys["PER"] == ["OF", "CT", "SR"] and keys["ASM"] == ["WD"] and keys["QAL"] == ["QL"] and keys["QCI"] == ["QC"]
    assert keys["PRT"] == ["ST"] and keys["MTN"] == ["MT"] and keys["PCL"] == ["WH"] and not keys["XYZ"]
    page = a.get("/admin/forms").text
    assert 'id="depts"' in page and f'name="f_{S["d"]["XYZ"]}_OF"' in page and "เกณฑ์สถานะ:" in page
    assert AREA["QL"] in settings_store.load()["area_types"]
    # ตารางแผนก: ให้ฝ่ายขายใช้แบบสำนักงาน
    a.post("/admin/forms/depts", data={f"seen_{S['d']['XYZ']}": "1", f"f_{S['d']['XYZ']}_OF": "1"})
    with dbm.SessionLocal() as s:
        assert s.get(dbm.Department, S["d"]["XYZ"]).form_keys == ["OF"]


def test_04_round_snapshot_and_sheet_lists_department_forms():
    a = S["admin"]
    save(ai1_type="gemini", ai1_key="g", ai1_model="gemini-flash", ai2_type="none", ai_passes=1, ai_daily=100000,
         verify_required=False, require_coverage=False, allow_free_area=True, max_photos_per_dept=0, ranking_visibility="always",
         member_see_all=True, auto_actions=True, rounds_repeat="off", gallery_max_age_h=0, require_sheet=True)
    a.post("/admin/rounds/save", data={"name": "รอบแบบ Excel", "min_photos": 1, "mode": "checklist"})
    with dbm.SessionLocal() as s:
        rnd = s.query(dbm.Round).filter_by(name="รอบแบบ Excel").one()
        S["rid"] = rnd.id
        assert set(rnd.form_meta) == {f["key"] for f in FORMS} and rnd.form_meta["QC"]["bands"] == [[90.0, "ผ่าน"]]
    page = a.get(f"/sheet?round={S['rid']}&dept={S['d']['PER']}").text
    for t in (AREA["OF"], AREA["CT"], AREA["SR"]):
        assert t in page
    assert page.count('class="sheet-sum"') == 3 and "รอประเมิน" in page and 'name="h_evaluator"' in page


def test_05_committee_scores_and_two_band_status():
    a = S["admin"]
    qc = S["d"]["QCI"]
    AI["score"] = {"QC1.1": 2}
    pid = shoot(a, qc, AREA["QC"])
    a.post(f"/admin/photos/{pid}/verify")
    base = dict(round_id=S["rid"], dept_id=qc, area_type=AREA["QC"], h_evaluator="สมชาย", h_area="ห้อง QC", h_date="2026-12-08")
    marks = {f"score_QC{n}": "4" for n in ("4.2", "4.3", "5.1", "5.2", "5.3")}
    # กรรมการให้ข้อ QC1.1 เองเป็น 3 แทนค่า AI (2)
    r = a.post("/sheet/save", data=dict(base, **marks, **{"score_QC1.1": "3"}))
    assert r.status_code == 303
    with dbm.SessionLocal() as s:
        sh = s.query(dbm.AreaAudit).filter_by(round_id=S["rid"], department_id=qc).one()
        assert sh.scores["QC1.1"] == 3 and sh.header["evaluator"] == "สมชาย"
        rk = scoring.round_ranking(s, s.get(dbm.Round, S["rid"]))
    row = scoring.find_row(rk, qc)
    # 3 + 4 x 14 = 59 จาก 60 = 98.33% สถานะ ผ่าน (แบบ QC มี 2 ขั้น)
    assert row["avg"] == pytest.approx(59 / 60 * 100, abs=0.01) and row["form"]["status"] == "ผ่าน"
    sh = row["form"]["sheets"][0]
    assert sh["cats"][0]["got"] == 11 and sh["cats"][0]["status"] == "ผ่าน" and sh["items"][0]["by"] == "committee"
    assert sh["items"][0]["ai_value"] == 2
    # กลับไปใช้ค่า AI: ส1 = 2+4+4 = 10/12 = 83.3% ปรับปรุง
    a.post("/sheet/save", data=dict(base, **marks, **{"score_QC1.1": ""}))
    with dbm.SessionLocal() as s:
        row = scoring.find_row(scoring.round_ranking(s, s.get(dbm.Round, S["rid"])), qc)
    assert row["form"]["sheets"][0]["cats"][0]["status"] == "ปรับปรุง" and row["avg"] == pytest.approx(58 / 60 * 100, abs=0.01)
    page = a.get(f"/sheet?round={S['rid']}&dept={qc}").text
    assert "ปรับปรุง" in page and "AI จากภาพ 1 ภาพ" in page


def test_06_export_excel_reads_back():
    a = S["admin"]
    r = a.get(f"/sheet/export.xlsx?round={S['rid']}&dept={S['d']['QCI']}")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/vnd.openxmlformats")
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    assert [ws.title for ws in wb.worksheets] == ["QC Inspection - Audit Form", "QC Inspection - Summary", "QC Inspection - Action Plan"]
    f9 = wb["QC Inspection - Summary"]["F9"].value
    assert f9.startswith("=IF(COUNT(") and '"ผ่าน"' in f9 and '"ปรับปรุง"' in f9
    back = forms.parse_xlsx(io.BytesIO(r.content))
    assert len(back) == 1 and back[0]["scores"]["1.1"] == 2 and back[0]["scores"]["5.3"] == 4
    assert back[0]["header"]["evaluator"] == "สมชาย" and back[0]["bands"] == [[90.0, "ผ่าน"]]
    t = a.get("/sheet/template.xlsx")
    assert t.status_code == 200 and len(openpyxl.load_workbook(io.BytesIO(t.content)).worksheets) == 27


def test_07_import_filled_factory_workbook():
    a = S["admin"]
    path = next(p for p in XLSX if p.endswith("Personnel_5S.xlsx"))
    wb = openpyxl.load_workbook(path)
    ws = wb["Office - Audit Form"]
    ws["A4"], ws["G4"] = "คุณสมหญิง", "2026-12-08"
    for row in range(8, 27):
        if re.match(r"^[1-5]\.\d$", str(ws.cell(row=row, column=1).value or "")):
            ws.cell(row=row, column=7, value=3)
    ws["G8"], ws["H8"] = 2, "เอกสารเก่าวางบนโต๊ะ 3 ตั้ง"
    plan = wb["Office - Action Plan"]
    plan["B4"], plan["C4"], plan["D4"], plan["E4"], plan["F4"] = "ตู้เอกสารไม่มีป้าย", "ไม่มีมาตรฐานป้าย", "ทำป้ายทุกตู้", "คุณเอ", "2026-12-31"
    buf = io.BytesIO()
    wb.save(buf)
    per = S["d"]["PER"]
    r = a.post("/sheet/import", data={"round_id": S["rid"], "dept_id": per, "use_photo": "1"},
               files={"file": ("Personnel_5S.xlsx", buf.getvalue(), "application/octet-stream")})
    msg = flash_of(a, r)
    assert "นำเข้าคะแนนจากไฟล์แล้ว" in msg and f"{AREA['OF']} 15 ข้อ" in msg
    with dbm.SessionLocal() as s:
        sh = s.query(dbm.AreaAudit).filter_by(round_id=S["rid"], department_id=per, area_type=AREA["OF"]).one()
        assert sh.scores["OF1.1"] == 2 and sh.scores["OF5.3"] == 3 and sh.notes["OF1.1"].startswith("เอกสารเก่า")
        assert sh.header["evaluator"] == "คุณสมหญิง"
        acts = s.query(dbm.Action).filter_by(round_id=S["rid"], department_id=per).all()
        plan_act = next(x for x in acts if x.title == "ตู้เอกสารไม่มีป้าย")
        assert plan_act.pic == "คุณเอ" and str(plan_act.due_date) == "2026-12-31" and plan_act.fix_plan == "ทำป้ายทุกตู้"
        assert any(x.check_code == "OF1.1" for x in acts)          # ข้อที่ได้ 2 สร้างงานแก้ไข
        food = next(x for x in acts if x.title.startswith("มีเศษอาหารตกค้าง"))
        assert food.area_name == AREA["CT"]
        rk = scoring.round_ranking(s, s.get(dbm.Round, S["rid"]))
    row = scoring.find_row(rk, per)
    office = next(x for x in row["form"]["sheets"] if x["area_type"] == AREA["OF"])
    assert office["got"] == 2 + 3 * 14 and office["status"] == "ปรับปรุง"
    # นำเข้าซ้ำไม่สร้างงานแก้ไขซ้ำ
    a.post("/sheet/import", data={"round_id": S["rid"], "dept_id": per, "use_photo": "1"},
           files={"file": ("Personnel_5S.xlsx", buf.getvalue(), "application/octet-stream")})
    with dbm.SessionLocal() as s:
        assert s.query(dbm.Action).filter_by(round_id=S["rid"], department_id=per, title="ตู้เอกสารไม่มีป้าย").count() == 1
    bad = a.post("/sheet/import", data={"round_id": S["rid"], "dept_id": per}, files={"file": ("x.xlsx", b"nope")})
    assert "เปิดไฟล์นี้ไม่ได้" in flash_of(a, bad)


def test_08_action_plan_five_why_and_verify():
    a = S["admin"]
    per = S["d"]["PER"]
    with dbm.SessionLocal() as s:
        aid = s.query(dbm.Action).filter_by(round_id=S["rid"], department_id=per, title="ตู้เอกสารไม่มีป้าย").one().id
    a.post(f"/actions/{aid}/close", data={"note": "ทำป้ายครบ", "root_cause": "", "fix_plan": "ทำป้ายทุกตู้และเพิ่มในมาตรฐาน",
                                          "why_1": "หาเอกสารไม่เจอ", "why_2": "ตู้ไม่มีป้าย", "why_3": "ไม่มีมาตรฐานการติดป้าย",
                                          "evidence": "มาตรฐาน STD-5S-01"})
    with dbm.SessionLocal() as s:
        x = s.get(dbm.Action, aid)
        assert x.status == "done" and x.whys == ["หาเอกสารไม่เจอ", "ตู้ไม่มีป้าย", "ไม่มีมาตรฐานการติดป้าย"]
        assert x.root_cause == "ไม่มีมาตรฐานการติดป้าย" and x.evidence == "มาตรฐาน STD-5S-01"
    a.post(f"/actions/{aid}/verify", data={"verify_note": "ตรวจหน้างานแล้ว"})
    with dbm.SessionLocal() as s:
        assert s.get(dbm.Action, aid).verified_by and s.get(dbm.Action, aid).verify_note == "ตรวจหน้างานแล้ว"
    page = a.get(f"/actions/plan?round={S['rid']}&dept={per}").text
    assert "5 Why Analysis / Root Cause" in page and "ไม่มีมาตรฐานการติดป้าย" in page and "ตรวจยืนยันโดย" in page
    assert AREA["CT"] in page and AREA["OF"] in page
    xl = a.get(f"/sheet/export.xlsx?round={S['rid']}&dept={per}")
    wb = openpyxl.load_workbook(io.BytesIO(xl.content))
    plan = wb["Office - Action Plan"]
    rows = [[c.value for c in r] for r in plan.iter_rows(min_row=4)]
    row = next(r for r in rows if r[1] and "ตู้เอกสารไม่มีป้าย" in r[1])
    assert "หาเอกสารไม่เจอ" in row[2] and row[4] == "คุณเอ" and "ตรวจยืนยันโดย" in row[6]
    assert "5 Why" in a.get("/actions.csv").content.decode("utf-8-sig")
    # เปิดงานอีกครั้ง ล้างการตรวจยืนยัน
    a.post(f"/actions/{aid}/reopen")
    with dbm.SessionLocal() as s:
        assert s.get(dbm.Action, aid).verified_by == ""


def test_09_admin_criteria_and_excel_import():
    a = S["admin"]
    a.post("/admin/forms/QC/meta", data={"band1": "85", "label1": "ผ่าน", "band2": "", "label2": "", "band3": "", "label3": "",
                                         "else_label": "ต้องปรับปรุง", "pending_label": "รอประเมิน", "dept_hint": "qc, inspection"})
    meta = forms.meta_all()["QC"]
    assert meta["bands"] == [[85.0, "ผ่าน"]] and meta["else_label"] == "ต้องปรับปรุง"
    with dbm.SessionLocal() as s:                                   # รอบที่สร้างแล้วยังใช้เกณฑ์เดิม
        assert s.get(dbm.Round, S["rid"]).form_meta["QC"]["bands"] == [[90.0, "ผ่าน"]]
    # นำเข้าไฟล์ Excel ของโรงงานที่มีหลายแบบ: แทนที่แบบเดิมตามชื่อ คืนเกณฑ์ตามไฟล์
    path = next(p for p in XLSX if p.endswith("QC_5S.xlsx"))
    with open(path, "rb") as fh:
        r = a.post("/admin/forms/import", data={"key": "", "area_type": ""}, files={"file": ("QC_5S.xlsx", fh.read())})
    assert "QC (" in flash_of(a, r)
    assert forms.meta_all()["QC"]["bands"] == [[90.0, "ผ่าน"]]
    # แบบใหม่ต้องใส่รหัส
    wb = openpyxl.load_workbook(path)
    wb["QC Inspection - Audit Form"]["A1"] = "PAINT SHOP 5S AUDIT"
    buf = io.BytesIO()
    wb.save(buf)
    r = a.post("/admin/forms/import", data={"key": "", "area_type": ""}, files={"file": ("paint.xlsx", buf.getvalue())})
    assert "ไม่ตรงกับแบบประเมินที่มีอยู่" in flash_of(a, r)
    r = a.post("/admin/forms/import", data={"key": "PT", "area_type": "งานพ่นสี"}, files={"file": ("paint.xlsx", buf.getvalue())})
    assert "PT (งานพ่นสี) 15 ข้อ" in flash_of(a, r)
    with dbm.SessionLocal() as s:
        assert s.query(dbm.Checkpoint).filter_by(form="PT").count() == 15
    a.post("/admin/forms/PT/delete")
    assert "PT" not in forms.meta_all()


def test_10_old_round_keeps_global_bands():
    with dbm.SessionLocal() as s:
        rnd = s.get(dbm.Round, S["rid"])
        assert forms.round_meta(rnd)[AREA["WH"]]["bands"][1][0] == 80.0
        rnd.form_meta = None                                        # รอบที่สร้างก่อนรุ่น 1.10
        assert forms.round_meta(rnd) == {}
        s.rollback()
    assert forms.status_label(85) == "ต้องมีแผนยกระดับ"
