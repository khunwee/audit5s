"""ชุดทดสอบของรุ่น 1.9: แบบประเมินของโรงงาน 7 ประเภทพื้นที่ (ข้อละ 1-4 คะแนน 15 ข้อ เต็ม 60)

- อ่านไฟล์ Word ของโรงงานทั้ง 7 ไฟล์ได้ตรงกับข้อมูลตั้งต้น
- ชุดตั้งค่าติดตั้ง 105 ข้อ หมวด ส1-ส5 หมวดละ 12 คะแนน
- AI ให้ระดับ 1-4 เฉพาะข้อที่ดูจากภาพได้ ข้อของกรรมการไม่ถูกส่งให้ AI
- แบบตรวจในพื้นที่ของกรรมการ คะแนนแผนกตามสูตร คะแนนที่ได้ ÷ 60 × 100 และผลตามเกณฑ์ 90/80
- ข้อที่ได้ 1-2 สร้างงานแก้ไข และปิดงานได้เมื่อมีสาเหตุ การแก้ไขถาวร และภาพหลังแก้ไข
- กรรมการปรับระดับรายข้อ ผู้ดูแลแก้ไขข้อ นำเข้า คืนค่า และลบแบบประเมิน
- รอบเดิมยังใช้เกณฑ์ชุดเดิม
"""
import glob
import io
import json
import os
import random
import re
import tempfile

import httpx
import pytest
from PIL import Image

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="fives_v19_"))
os.environ["DISABLE_WORKER"] = "1"
os.environ.setdefault("ADMIN_PASSWORD", "admin1234")

from fastapi.testclient import TestClient  # noqa: E402

from app import ai, db as dbm, forms, rules, scoring, settings_store, worker  # noqa: E402
from app.forms_data import FORMS  # noqa: E402
from app.main import app  # noqa: E402

ADMIN_PW = "Factory5S2026"
HERE = os.path.dirname(os.path.abspath(__file__))
DOCX = sorted(glob.glob(os.path.join(HERE, "..", "forms", "word", "*.docx")))
AI = {"score": {}, "prompts": []}
S = {}
WH = FORMS[0]["area_type"]


def jpeg() -> bytes:
    im = Image.new("RGB", (900, 700), (random.randrange(256), random.randrange(256), random.randrange(256)))
    for _ in range(20):
        x, y = random.randrange(800), random.randrange(600)
        im.paste((random.randrange(256), random.randrange(256), random.randrange(256)), (x, y, x + 80, y + 60))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return buf.getvalue()


def ai_handler(request: httpx.Request) -> httpx.Response:
    prompt = json.loads(request.content)["contents"][0]["parts"][-1]["text"]
    AI["prompts"].append(prompt)
    codes = re.search(r"ต้องมีครบทุกข้อตามลำดับนี้: (.+)", prompt).group(1).split(", ")
    out = dict(image_ok=True, scene="-", summary="-", top_actions=[],
               checks=[dict(code=c, score=AI["score"].get(c, 4), evidence="เห็นสภาพของข้อนี้ในภาพ",
                            action="ทำให้ครบตามระดับ 4", box=[100, 100, 300, 300]) for c in codes])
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


def flashes(c, url):
    return c.get(url).text


def shoot(c, dept, area_type=WH, **kw):
    data = dict(round_id=S["rid"], department_id=dept, area_name=kw.pop("area_name", f"จุด {random.randrange(10 ** 6)}"),
                area_type=area_type)
    data.update(kw)
    r = c.post("/api/photos", data=data, files={"file": ("p.jpg", jpeg(), "image/jpeg")})
    assert r.status_code == 200, r.text
    drain()
    return r.json()["id"]


def photo(pid):
    with dbm.SessionLocal() as s:
        return s.get(dbm.Photo, pid)


def ranking():
    with dbm.SessionLocal() as s:
        return scoring.round_ranking(s, s.get(dbm.Round, S["rid"]))


# --------------------------------------------------------------------------- อ่านไฟล์ Word
def test_01_parse_all_factory_forms():
    assert len(DOCX) == 7
    by_title = {}
    for path in DOCX:
        with open(path, "rb") as fh:
            got = forms.parse_docx(fh)
        items = got["items"]
        assert len(items) == 15, path
        assert [x["no"] for x in items] == [f"{a}.{b}" for a in range(1, 6) for b in range(1, 4)]
        assert all(len(x["levels"]) == 4 and all(len(v) > 5 for v in x["levels"]) for x in items)
        assert {x["no"] for x in items if x["source"] == "audit"} == forms.AUDIT_ITEMS
        by_title[os.path.basename(path)[:1]] = items
    # ไฟล์ Word เป็นฉบับก่อนไฟล์ Excel: หัวข้อส่วนใหญ่ตรงกับชุดตั้งต้น (สร้างจากไฟล์ Excel) และคำอธิบายระดับตรงทุกข้อ
    for i, f in enumerate(FORMS[:7]):
        items = by_title[str(i + 1)]
        assert [x["no"] for x in items] == [x["no"] for x in f["items"]], f["key"]
        assert sum(a["levels"][0][:15] in " ".join(b["levels"][0].split()) for a, b in zip(items, f["items"])) == 15, f["key"]


def test_02_parse_rejects_bad_files():
    with pytest.raises(ValueError, match="Word"):
        forms.parse_docx(io.BytesIO(b"not a docx"))
    import docx
    d = docx.Document()
    d.add_paragraph("แบบตรวจที่ไม่มีตาราง")
    buf = io.BytesIO()
    d.save(buf)
    buf.seek(0)
    with pytest.raises(ValueError, match="ไม่พบหัวข้อตรวจ"):
        forms.parse_docx(buf)


# --------------------------------------------------------------------------- ติดตั้งและให้คะแนน
def test_03_preset_installs_105_items():
    a = admin()
    S["admin"] = a
    with dbm.SessionLocal() as s:
        for r in s.query(dbm.Round).filter(dbm.Round.status.in_(["open", "planned"])):
            r.status = "closed"
        for d in s.query(dbm.Department).all():
            d.active = False
        s.commit()
    # รอบเดิมแบบรายการตรวจ 3 สถานะ ต้องยังใช้เกณฑ์ชุดเดิมหลังติดตั้งแบบประเมิน
    a.post("/admin/rounds/save", data={"name": "รอบเดิม 1.8", "min_photos": 1, "mode": "checklist"})
    with dbm.SessionLocal() as s:
        old = s.query(dbm.Round).filter_by(name="รอบเดิม 1.8").one()
        S["old_rid"], S["old_list"] = old.id, json.dumps(old.checklist, ensure_ascii=False, sort_keys=True)
        old.status = "closed"
        s.commit()
    r = a.post("/admin/setup/apply", data={"preset": "forms7", "rules": "1", "settings": "1"})
    assert r.status_code == 303
    with dbm.SessionLocal() as s:
        ks = s.query(dbm.Checkpoint).filter(dbm.Checkpoint.area_id.is_(None), dbm.Checkpoint.active.is_(True)).all()
        assert len(ks) == 135 and all(k.scale == 4 and k.points == 4 and len(k.levels) == 4 for k in ks)
        assert sum(1 for k in ks if k.source == "audit") == 45
        crits = {c.code: c for c in s.query(dbm.Criterion).filter(dbm.Criterion.active.is_(True))}
        assert sorted(crits) == ["S1", "S2", "S3", "S4", "S5"] and all(c.max_score == 12 for c in crits.values())
        assert json.dumps(s.get(dbm.Round, S["old_rid"]).checklist, ensure_ascii=False, sort_keys=True) == S["old_list"]
    st = settings_store.load()
    assert st["band_good"] == 90 and st["band_mid"] == 80 and st["require_sheet"] is True and st["scoring_mode"] == "checklist"
    assert WH in st["area_types"] and "โรงอาหาร" in st["area_types"]
    page = a.get("/admin/forms").text
    assert "WH: " + WH.replace("&", "&amp;") in page and "กรรมการในพื้นที่" in page and "level_4" in page
    assert "แบบประเมิน 4 ระดับ" in a.get("/admin/checkpoints").text


def test_04_ai_scores_only_photo_items():
    a = S["admin"]
    save(ai1_type="gemini", ai1_key="g", ai1_model="gemini-flash", ai2_type="none", ai_passes=1, ai_daily=100000,
         verify_required=False, require_coverage=False, allow_free_area=True, max_photos_per_dept=0, ranking_visibility="always",
         member_see_all=True, auto_actions=True, rounds_repeat="off", gallery_max_age_h=0)
    a.post("/admin/departments/save", data={"code": "F1", "name": "คลังสินค้า", "group_name": ""})
    a.post("/admin/departments/save", data={"code": "F2", "name": "ธุรการ", "group_name": ""})
    with dbm.SessionLocal() as s:
        S["d"] = {d.code: d.id for d in s.query(dbm.Department).filter(dbm.Department.code.in_(["F1", "F2"]))}
    a.post("/admin/rounds/save", data={"name": "ตรวจ 5ส แบบประเมิน", "min_photos": 1, "mode": "checklist"})
    with dbm.SessionLocal() as s:
        rnd = s.query(dbm.Round).filter_by(name="ตรวจ 5ส แบบประเมิน").one()
        S["rid"] = rnd.id
        assert rules.is_form(rnd.checklist) and sum(1 for k in rnd.checklist if rules.is_scale4(k)) == 135
    AI["score"] = {"WH1.1": 2, "WH2.2": 3}
    pid = shoot(a, S["d"]["F1"])
    prompt = AI["prompts"][-1]
    sent = re.search(r"ต้องมีครบทุกข้อตามลำดับนี้: (.+)", prompt).group(1).split(", ")
    assert sent == ["WH1.1", "WH1.2", "WH1.3", "WH2.1", "WH2.2", "WH2.3", "WH3.1", "WH3.2", "WH3.3", "WH4.1"]
    assert "ระดับ 4 (ดีมาก)" in prompt and "ระดับ 1 (ไม่ดี)" in prompt
    p = photo(pid)
    assert p.status == "done"
    checks = {c["code"]: c for c in p.analysis["checks"]}
    assert checks["WH1.1"]["score"] == 2 and checks["WH1.1"]["status"] == "minor" and checks["WH1.1"]["points"] == 2
    assert checks["WH2.2"]["points"] == 3 and checks["WH4.1"]["points"] == 4
    assert p.score == pytest.approx(37) and p.max_score == pytest.approx(40) and p.percent == pytest.approx(92.5)
    # งานแก้ไขจากข้อที่ได้ 2 (ยืนยันผลไม่บังคับ จึงสร้างเมื่อยืนยัน) ตรวจภายหลังในข้อ 07
    S["pid"] = pid
    html = a.get(f"/photos/{pid}").text
    assert "ระดับ 2 พอใช้" in html and 'name="check_WH1.1"' in html


def test_05_ranking_waits_for_sheet():
    rk = ranking()
    assert not any(r["dept"].id == S["d"]["F1"] for r in rk["ranked"])
    row = next(r for r in rk["unranked"] if r["dept"].id == S["d"]["F1"])
    assert row["sheet_missing"] == 5
    assert row["avg"] == pytest.approx(92.5)        # ข้อจากภาพอย่างเดียว 37/40


def test_06_committee_sheet():
    a, f1 = S["admin"], S["d"]["F1"]
    save(sheet_photo_required=False)      # รุ่น 1.11 บังคับภาพหลักฐาน: ชุดนี้ทดสอบกติกาของรุ่น 1.9 (ทดสอบภาพที่ test_v111)
    page = a.get(f"/sheet?round={S['rid']}&dept={f1}").text
    assert "WH4.2" in page and 'name="score_WH5.1"' in page and "AI จากภาพ 1 ภาพ" in page
    base = dict(round_id=S["rid"], dept_id=f1, area_type=WH)
    # ข้อที่ได้ 1-2 ต้องมีสิ่งที่พบ
    r = a.post("/sheet/save", data=dict(base, **{"score_WH4.2": "2"}))
    assert r.status_code == 303
    assert "ต้องมีงานแก้ไข" in a.get(r.headers["location"]).text
    with dbm.SessionLocal() as s:
        assert s.query(dbm.AreaAudit).count() == 0
    r = a.post("/sheet/save", data=dict(base, **{"score_WH4.2": "2", "note_WH4.2": "ไม่มีผู้รับผิดชอบพื้นที่ชั้น B",
                                                  "score_WH4.3": "4", "score_WH5.1": "3"}))
    assert "%26L%29" in r.headers["location"]                     # ชื่อประเภทพื้นที่มี & ต้องเข้ารหัสใน URL
    assert "สร้างงานแก้ไข 1 งาน" in a.get(r.headers["location"]).text
    rk = ranking()
    row = scoring.find_row(rk, f1)
    assert row["sheet_missing"] == 2 and not any(r["dept"].id == f1 for r in rk["ranked"])
    a.post("/sheet/save", data=dict(base, **{"score_WH4.2": "2", "note_WH4.2": "ไม่มีผู้รับผิดชอบพื้นที่ชั้น B",
                                              "score_WH4.3": "4", "score_WH5.1": "3", "score_WH5.2": "4", "score_WH5.3": "3"}))
    rk = ranking()
    row = next(r for r in rk["ranked"] if r["dept"].id == f1)
    # 37 จากภาพ + 2+4+3+4+3 = 53 จาก 60
    assert row["avg"] == pytest.approx(53 / 60 * 100, abs=0.01)
    assert forms.status_label(row["avg"]) == "ต้องมีแผนยกระดับ"
    assert row["crit"]["S4"] == pytest.approx((4 + 2 + 4) / 12 * 100, abs=0.01)
    assert row["crit"]["S5"] == pytest.approx(10 / 12 * 100, abs=0.01)
    with dbm.SessionLocal() as s:
        acts = s.query(dbm.Action).filter(dbm.Action.photo_id.is_(None), dbm.Action.department_id == f1).all()
        assert len(acts) == 1 and acts[0].check_code == "WH4.2" and acts[0].severity == "minor"
        S["sheet_act"] = acts[0].id
    page = a.get(f"/sheet?round={S['rid']}&dept={f1}").text
    assert "53 / 60" in page and "ต้องมีแผนยกระดับ" in page
    csv = a.get(f"/rounds/{S['rid']}/export/checks.csv").content.decode("utf-8-sig")
    assert "แบบตรวจในพื้นที่" in csv and "WH4.2" in csv


def test_07_override_keeps_ai_score_and_actions():
    a, pid = S["admin"], S["pid"]
    p = photo(pid)
    form = {f"check_{c['code']}": str(c["score"]) for c in p.analysis["checks"]}
    form["check_WH1.1"] = "1"
    form["note"] = "ของไม่จำเป็นวางปะปนหลายจุด"
    assert a.post(f"/admin/photos/{pid}/override", data=form).status_code == 303
    p = photo(pid)
    c = {x["code"]: x for x in p.analysis["checks"]}["WH1.1"]
    assert c["score"] == 1 and c["ai_score"] == 2 and c["status"] == "major" and c["changed"]
    assert p.score == pytest.approx(36)
    assert "กรรมการแก้จากระดับ 2" in a.get(f"/photos/{pid}").text
    with dbm.SessionLocal() as s:
        acts = s.query(dbm.Action).filter(dbm.Action.photo_id == pid).all()
        assert {x.check_code for x in acts} == {"WH1.1", "WH2.2"} or {x.check_code for x in acts} == {"WH1.1"}
        S["photo_act"] = next(x.id for x in acts if x.check_code == "WH1.1")
    bad = dict(form, **{"check_WH1.1": "5"})
    a.post(f"/admin/photos/{pid}/override", data=bad)
    assert photo(pid).score == pytest.approx(36)


def test_08_close_rules_for_form_rounds():
    a = S["admin"]
    sa, pa = S["sheet_act"], S["photo_act"]
    a.post(f"/actions/{sa}/close", data={"note": "ทำแล้ว"})
    with dbm.SessionLocal() as s:
        assert s.get(dbm.Action, sa).status == "open"
    a.post(f"/actions/{sa}/close", data={"note": "แต่งตั้งผู้รับผิดชอบ", "root_cause": "ไม่เคยกำหนดเจ้าของพื้นที่",
                                         "fix_plan": "ติดป้ายผู้รับผิดชอบและเพิ่มในแผนตรวจรายสัปดาห์"})
    with dbm.SessionLocal() as s:
        x = s.get(dbm.Action, sa)
        assert x.status == "done" and x.root_cause.startswith("ไม่เคย")
    # งานจากภาพต้องมีภาพหลังแก้ไขก่อน
    a.post(f"/actions/{pa}/close", data={"note": "ย้ายของออก", "root_cause": "ไม่มีพื้นที่พักของ", "fix_plan": "ทำพื้นที่พักของรอทิ้ง"})
    with dbm.SessionLocal() as s:
        assert s.get(dbm.Action, pa).status == "open"
    AI["score"] = {}
    shoot(a, S["d"]["F1"], after_of=S["pid"], area_name=photo(S["pid"]).area_name)
    with dbm.SessionLocal() as s:
        x = s.get(dbm.Action, pa)
        if x.status == "open":                     # ยังไม่ปิดเอง ปิดด้วยมือได้แล้วเพราะมีภาพหลังแก้ไข
            a.post(f"/actions/{pa}/close", data={"note": "ย้ายของออก"})
            s.expire_all()
            x = s.get(dbm.Action, pa)
        assert x.status == "done"
    page = a.get("/actions?status=done").text
    assert "สาเหตุที่แท้จริง" in page
    assert "สาเหตุที่แท้จริง" in a.get("/actions.csv").content.decode("utf-8-sig")


def test_09_admin_edits_imports_and_restores_forms():
    a = S["admin"]
    with dbm.SessionLocal() as s:
        k = s.query(dbm.Checkpoint).filter_by(code="OF1.1").one()
        kid, before = k.id, list(k.levels)
    data = {"text": "เอกสารและแฟ้ม (แก้ไข)", "text_en": "", "source": "audit", "active": "1",
            **{f"level_{i}": f"ระดับ {i} ทดสอบ" for i in (1, 2, 3, 4)}}
    assert a.post(f"/admin/forms/item/{kid}", data=data).status_code == 303
    with dbm.SessionLocal() as s:
        k = s.get(dbm.Checkpoint, kid)
        assert k.text.endswith("(แก้ไข)") and k.source == "audit" and k.levels[3] == "ระดับ 4 ทดสอบ"
        assert sum(1 for k in s.get(dbm.Round, S["rid"]).checklist if rules.is_scale4(k)) == 135           # รอบที่เปิดอยู่ไม่ถูกแตะ
        assert next(c for c in s.get(dbm.Round, S["rid"]).checklist if c["code"] == "OF1.1")["levels"] == before
    a.post(f"/admin/forms/item/{kid}", data=dict(data, level_2=""))
    with dbm.SessionLocal() as s:
        assert s.get(dbm.Checkpoint, kid).levels[1] == "ระดับ 2 ทดสอบ"
    # นำเข้าไฟล์ Word เป็นแบบใหม่
    with open(DOCX[4], "rb") as fh:
        r = a.post("/admin/forms/import", data={"key": "of2", "area_type": "สำนักงานชั้น 2"},
                   files={"file": ("office.docx", fh.read(), "application/octet-stream")})
    assert r.status_code == 303 and "OF2 (สำนักงานชั้น 2) 15 ข้อ" in a.get("/admin/forms").text
    with dbm.SessionLocal() as s:
        ks = s.query(dbm.Checkpoint).filter_by(form="OF2").all()
        assert len(ks) == 15 and all(k.area_types == ["สำนักงานชั้น 2"] for k in ks)
    assert "สำนักงานชั้น 2" in settings_store.load()["area_types"]
    # ประเภทพื้นที่ที่ผูกกับแบบอื่นแล้ว และไฟล์ที่ไม่ใช่ Word
    with open(DOCX[0], "rb") as fh:
        a.post("/admin/forms/import", data={"key": "XX", "area_type": "สำนักงานชั้น 2"}, files={"file": ("a.docx", fh.read())})
    assert "ผูกกับแบบประเมินอื่นอยู่แล้ว" in a.get("/admin/forms").text
    a.post("/admin/forms/import", data={"key": "YY", "area_type": "ใหม่"}, files={"file": ("a.docx", b"PK broken")})
    assert "เปิดไฟล์นี้ไม่ได้" in a.get("/admin/forms").text
    with dbm.SessionLocal() as s:
        assert s.query(dbm.Checkpoint).filter(dbm.Checkpoint.form.in_(["XX", "YY"])).count() == 0
    # คืนค่าแบบเดียว และลบแบบที่นำเข้า
    a.post("/admin/forms/restore", data={"key": "OF"})
    with dbm.SessionLocal() as s:
        k = s.query(dbm.Checkpoint).filter_by(code="OF1.1").one()
        assert k.levels == before and k.source == "photo"
    a.post("/admin/forms/OF2/delete")
    with dbm.SessionLocal() as s:
        assert s.query(dbm.Checkpoint).filter_by(form="OF2").count() == 0
        assert s.query(dbm.Checkpoint).filter(dbm.Checkpoint.scale == 4).count() == 135


def test_10_normalize_scale4_answers():
    k = dict(code="WH1.1", text="t", crit="S1", scale=4, levels=["a", "b", "c", "d"], allow_na=True, points=4, minor=2)
    assert ai._scale4(k, {"score": "3"})["status"] == "ok"
    assert ai._scale4(k, {"score": 1})["status"] == "major"
    assert ai._scale4(k, {"score": "na"})["status"] == "na"
    with pytest.raises(ai.AIError):
        ai._scale4(k, {"score": 7})
    with pytest.raises(ai.AIError):
        ai._scale4(dict(k, allow_na=False), {"score": "na"})


def test_11_member_sees_own_sheet_read_only():
    a = S["admin"]
    a.post("/admin/users/save", data={"username": "f1member", "full_name": "สมาชิกคลัง", "role": "member",
                                      "department_id": S["d"]["F1"], "password": "Member5S2026"})
    m = client("f1member", "Member5S2026", "Member5S2027")
    page = m.get("/sheet").text
    assert "56 / 60 คะแนน" in page and "ผ่านและรักษาสภาพ" in page      # ภาพหลังแก้ไขได้ 4 ทุกข้อ แทนภาพเดิม
    assert 'name="score_WH4.2"' not in page
    assert m.post("/sheet/save", data={"round_id": S["rid"], "dept_id": S["d"]["F1"], "area_type": WH}).status_code == 403


def test_12_upload_rejects_type_without_form():
    a = S["admin"]
    types = [t for t in settings_store.load()["area_types"] if t not in {f["area_type"] for f in FORMS}]
    if not types:
        save(area_types=settings_store.load()["area_types"] + ["ประเภทเดิม"])
        types = ["ประเภทเดิม"]
    r = a.post("/api/photos", data=dict(round_id=S["rid"], department_id=S["d"]["F2"], area_name="โต๊ะเก่า", area_type=types[0]),
               files={"file": ("p.jpg", jpeg(), "image/jpeg")})
    assert r.status_code == 400 and "ไม่มีแบบประเมินในรอบนี้" in r.text and "สำนักงาน" in r.text
    a.post("/admin/areas/save", data={"department_id": S["d"]["F2"], "name": "โต๊ะธุรการ", "area_type": types[0], "required": "",
                                      "standard": ""})
    assert "ยังใช้ประเภทพื้นที่ที่ไม่มีแบบประเมิน" in a.get("/admin/forms").text


def test_13_bulk_retype_areas():
    a = S["admin"]
    with dbm.SessionLocal() as s:
        area = s.query(dbm.AuditArea).filter_by(name="โต๊ะธุรการ").one()
        aid = area.id
        s.add(dbm.AuditArea(department_id=S["d"]["F2"], name="Toilet#office", area_type=area.area_type, active=True))
        s.commit()
        tid = s.query(dbm.AuditArea).filter_by(name="Toilet#office").one().id
    page = a.get("/admin/forms").text
    assert 'name="area_%d"' % aid in page and "ไม่ใช่ข้อผิดพลาด" in page
    r = a.post("/admin/forms/retype", data={f"area_{aid}": "สำนักงาน", f"area_{tid}": "__off__"})
    assert r.status_code == 303
    with dbm.SessionLocal() as s:
        assert s.get(dbm.AuditArea, aid).area_type == "สำนักงาน" and s.get(dbm.AuditArea, tid).active is False
    page = a.get("/admin/forms").text
    assert 'name="area_%d"' % aid not in page and 'name="area_%d"' % tid not in page
    r = a.post("/api/photos", data=dict(round_id=S["rid"], department_id=S["d"]["F2"], area_id=aid, area_name="โต๊ะธุรการ",
                                        area_type="สำนักงาน"), files={"file": ("p.jpg", jpeg(), "image/jpeg")})
    assert r.status_code == 200, r.text
