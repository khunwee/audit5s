"""ให้ AI เรียนจากกรรมการ (รุ่น 1.11)

ทุกครั้งที่กรรมการให้คะแนนข้อหนึ่งต่างจาก AI (ปรับผลรายภาพ หรือให้คะแนนทับในแบบตรวจ) ระบบเก็บเป็นตัวอย่าง
- ภาพของตัวอย่างถูกเก็บไว้ไม่ลบตามนโยบาย (Photo.keep) ใช้เป็นภาพอ้างอิงของคนและส่งออกเป็นชุดข้อมูลฝึกได้
- ก่อนวิเคราะห์ภาพใหม่ ระบบสรุปตัวอย่างของข้อที่เกี่ยวข้องเป็นข้อสังเกต (เช่น กรรมการมักให้ต่ำกว่า AI 1 ระดับ
  พร้อมเหตุผลล่าสุดของกรรมการ) แล้วส่งไปพร้อมคำสั่งของ AI เพื่อให้ผลเข้าใกล้มาตรฐานของกรรมการ

การเรียนนี้ไม่ได้ฝึกโมเดลใหม่ แต่ปรับคำสั่งที่ส่งให้ AI ทุกครั้ง จึงใช้ได้กับผู้ให้บริการ AI ฟรีทุกเจ้า
ผู้ดูแลปิดตัวอย่างที่ไม่ควรใช้ได้ที่หน้า จัดการ > AI เรียนจากกรรมการ
"""
from collections import defaultdict

from . import rules, settings_store
from .db import AiExample, Photo, now


def _who(user) -> str:
    return user if isinstance(user, str) else (user.full_name or user.username) if user else "system"


def record_photo(db, photo: Photo, checks: list, user, note: str) -> int:
    """กรรมการปรับผลรายข้อของภาพ: เก็บข้อ 4 ระดับที่ระดับของกรรมการต่างจากที่ AI ให้"""
    made = 0
    for c in checks:
        if int(c.get("scale") or 3) != 4:
            continue
        ai_v, hv = c.get("ai_score"), c.get("score")
        if not isinstance(ai_v, (int, float)) or not isinstance(hv, (int, float)):
            continue
        ex = db.query(AiExample).filter(AiExample.photo_id == photo.id, AiExample.code == c["code"],
                                        AiExample.source == "photo").first()
        if ai_v == hv:
            if ex is not None:
                ex.active = False
            continue
        if ex is None:
            ex = AiExample(photo_id=photo.id, code=c["code"], source="photo")
            db.add(ex)
        ex.area_type, ex.round_id, ex.department_id = photo.area_type, photo.round_id, photo.department_id
        ex.ai_value, ex.human_value, ex.note, ex.active = float(ai_v), float(hv), (note or "")[:600], True
        ex.created_by, ex.created_at = _who(user), now()
        made += 1
    if made:
        photo.keep = True
    return made


def record_sheet(db, rnd, dept_id: int, area_type: str, items: list, scores: dict, notes: dict, photos: list, user) -> int:
    """กรรมการให้คะแนนข้อจากภาพเองในแบบตรวจ: เทียบกับค่าเฉลี่ยของ AI จากภาพของประเภทพื้นที่นั้น

    ภาพตัวแทนของตัวอย่าง = ภาพที่ AI ให้ระดับข้อนั้นห่างจากกรรมการมากที่สุด
    """
    made = 0
    for k in items:
        if (k.get("source") or "photo") == "audit":
            continue
        code = k["code"]
        ex = (db.query(AiExample).filter(AiExample.round_id == rnd.id, AiExample.department_id == dept_id,
                                         AiExample.code == code, AiExample.source == "sheet").first())
        hv = scores.get(code)
        pts = []
        for p in photos:
            if p.area_type != area_type or p.status != "done":
                continue
            for x in (p.analysis or {}).get("checks", []):
                if x.get("code") == code and x.get("status") != "na" and isinstance(x.get("points"), (int, float)):
                    pts.append((p, float(x["points"])))
        if hv not in (1, 2, 3, 4) or not pts:
            if ex is not None:
                ex.active = False
            continue
        ai_v = sum(v for _, v in pts) / len(pts)
        if abs(ai_v - hv) < 1:
            if ex is not None:
                ex.active = False
            continue
        rep = max(pts, key=lambda t: abs(t[1] - hv))[0]
        if ex is None:
            ex = AiExample(round_id=rnd.id, department_id=dept_id, code=code, source="sheet")
            db.add(ex)
        ex.area_type, ex.photo_id = area_type, rep.id
        ex.ai_value, ex.human_value, ex.active = round(ai_v, 2), float(hv), True
        ex.note = (notes.get(code) or "")[:600]
        ex.created_by, ex.created_at = _who(user), now()
        rep.keep = True
        made += 1
    return made


def _bias_text(b: float) -> str:
    if b <= -0.5:
        return f"กรรมการให้ต่ำกว่า AI โดยเฉลี่ย {abs(b):.1f} ระดับ ระวังการให้ระดับสูงเกินจริง"
    if b >= 0.5:
        return f"กรรมการให้สูงกว่า AI โดยเฉลี่ย {b:.1f} ระดับ ระวังการหักคะแนนเกินจริง"
    return "ผลของกรรมการและ AI ต่างกันไปทั้งสองทาง ให้ดูเหตุผลของกรรมการประกอบ"


def calibration(db, checklist: list, area_type: str, s: dict = None) -> str:
    """ข้อสังเกตที่ส่งให้ AI ก่อนวิเคราะห์ภาพของประเภทพื้นที่นี้ (ว่าง = ยังไม่มีตัวอย่างพอ หรือปิดการใช้)"""
    s = s or settings_store.load()
    if not s.get("ai_learn", True):
        return ""
    codes = [k["code"] for k in checklist or [] if rules.is_scale4(k) and (k.get("source") or "photo") != "audit"
             and (not k.get("types") or area_type in k["types"])]
    if not codes:
        return ""
    need = max(1, int(s.get("ai_learn_min", 2) or 2))
    rows = (db.query(AiExample).filter(AiExample.active.is_(True), AiExample.code.in_(codes))
            .order_by(AiExample.created_at.desc()).limit(400).all())
    by = defaultdict(list)
    for e in rows:
        if e.ai_value is not None and e.human_value is not None:
            by[e.code].append(e)
    lines = []
    for code in codes:
        ex = by.get(code) or []
        if len(ex) < need:
            continue
        bias = sum(e.human_value - e.ai_value for e in ex) / len(ex)
        reasons = [e.note.strip() for e in ex if (e.note or "").strip()][:3]
        line = f"- [{code}] จาก {len(ex)} ครั้ง: {_bias_text(bias)}"
        if reasons:
            line += " เหตุผลล่าสุดของกรรมการ: " + "; ".join(f"\"{r[:160]}\"" for r in reasons)
        lines.append(line)
    if not lines:
        return ""
    text = "\n".join(lines)
    return text[:2500]


def stats(db) -> dict:
    """ข้อมูลของหน้า AI เรียนจากกรรมการ: สรุปรายข้อ และอัตราที่กรรมการต้องแก้ผลของ AI รายรอบ"""
    from .db import Round
    rows = db.query(AiExample).order_by(AiExample.created_at.desc()).limit(2000).all()
    per = {}
    for e in rows:
        x = per.setdefault(e.code, dict(code=e.code, area_type=e.area_type, n=0, active=0, bias=0.0, abs=0.0, items=[]))
        x["n"] += 1
        if e.active and e.ai_value is not None and e.human_value is not None:
            x["active"] += 1
            x["bias"] += e.human_value - e.ai_value
            x["abs"] += abs(e.human_value - e.ai_value)
        if len(x["items"]) < 12:
            x["items"].append(e)
    for x in per.values():
        x["bias"] = round(x["bias"] / x["active"], 2) if x["active"] else None
        x["abs"] = round(x["abs"] / x["active"], 2) if x["active"] else None
    # อัตราที่กรรมการแก้ผลของ AI ในภาพที่ยืนยันแล้ว (ต่ำลง = AI เข้าใกล้กรรมการมากขึ้น)
    trend = []
    for rnd in db.query(Round).filter(Round.status != "planned").order_by(Round.id.desc()).limit(8).all():
        n = changed = 0
        for p in db.query(Photo).filter(Photo.round_id == rnd.id, Photo.status == "done", Photo.verified_at.isnot(None)).all():
            for c in (p.analysis or {}).get("checks", []):
                if int(c.get("scale") or 3) != 4 or c.get("score") is None:
                    continue
                n += 1
                if c.get("ai_score") is not None and c.get("ai_score") != c.get("score"):
                    changed += 1
        trend.append(dict(round=rnd, n=n, changed=changed, pct=round(changed / n * 100, 1) if n else None))
    trend.reverse()
    return dict(items=sorted(per.values(), key=lambda x: (-(x["active"]), x["code"])), trend=trend,
                total=len(rows), active=sum(1 for e in rows if e.active))
