"""แบบตรวจประเมิน 5ส ของโรงงาน (คะแนน 1-4 ต่อข้อ, 5 หมวด หมวดละ 3 ข้อ, เต็ม 60)

- ชุดตั้งต้น 7 แบบอยู่ใน forms_data.py (สร้างจากไฟล์ Word ของโรงงาน)
- ผู้ดูแลนำเข้าไฟล์ Word แบบเดียวกันเพิ่มได้ที่หน้า แบบประเมิน (parse_docx)
- แต่ละแบบผูกกับประเภทพื้นที่ 1 ประเภท จุดตรวจที่เลือกประเภทนั้นจะใช้ข้อของแบบนี้
- ข้อที่ source = photo ให้ AI ให้คะแนนจากภาพ, source = audit ให้กรรมการให้คะแนนในแบบตรวจในพื้นที่
"""
import re

from . import settings_store
from .db import Checkpoint, Criterion, log
from .forms_data import FORMS

THAI = re.compile(r"[฀-๿]")
ITEM_RE = re.compile(r"^([1-5])\.([1-9])$")
LEVEL_NAMES = {1: "ไม่ดี (Poor)", 2: "พอใช้ (Fair)", 3: "ดี (Good)", 4: "ดีมาก (Excellent)"}
CATEGORIES = [("S1", "ส1 สะสาง (Sort)"), ("S2", "ส2 สะดวก (Set in Order)"), ("S3", "ส3 สะอาด (Shine)"),
              ("S4", "ส4 สร้างมาตรฐาน (Standardize)"), ("S5", "ส5 สร้างวินัย (Sustain)")]
CAT_FOCUS = {"S1": "คัดแยกของจำเป็นและไม่จำเป็น สถานะของสิ่งของ และพื้นที่ที่โล่ง",
             "S2": "ตำแหน่ง ป้ายชี้บ่ง เส้นแบ่งพื้นที่ ทางเดิน และการหยิบใช้-เก็บคืน",
             "S3": "ความสะอาดของสิ่งของ อุปกรณ์ พื้น และการแก้ที่แหล่งกำเนิดความสกปรก",
             "S4": "มาตรฐานภาพ Checklist ผู้รับผิดชอบ และการควบคุมความผิดปกติ",
             "S5": "การปฏิบัติตามมาตรฐานเป็นนิสัย การตรวจติดตามของหัวหน้า การอบรมและการปรับปรุง"}
AUDIT_ITEMS = {"4.2", "4.3", "5.1", "5.2", "5.3"}      # ข้อที่ภาพเดียวพิสูจน์ไม่ได้ ตั้งต้นให้กรรมการประเมิน
MAX_ITEM = 4
STATUS_BANDS = [(90, "ผ่านและรักษาสภาพ"), (80, "ต้องมีแผนยกระดับ"), (0, "แก้ไขเร่งด่วน")]

GUIDE = """แบบประเมินของโรงงาน: แต่ละข้อมีคำอธิบายระดับ 1 (ไม่ดี) ถึง 4 (ดีมาก)
- ระดับ 4 = ครบ 100% ตามคำอธิบาย ไม่พบข้อบกพร่องในภาพ
- ระดับ 3 = ส่วนใหญ่เป็นไปตามมาตรฐาน เหลือข้อบกพร่องเล็กน้อย 1-2 จุด
- ระดับ 2 = ทำได้บางส่วน แต่ยังพบข้อบกพร่องหลายจุด
- ระดับ 1 = ไม่มีการจัดการ หรือพบข้อบกพร่องจำนวนมาก
ถ้าภาพไม่ครอบคลุมสิ่งที่ข้อนั้นพูดถึงเลย ให้ตอบ na อย่าเดาว่าดีหรือไม่ดี
ไม่ตัดสินคน การแต่งกาย หรือพฤติกรรมของคนในภาพ"""


def status_label(pct) -> str:
    """ผลตามเกณฑ์ของแบบประเมิน: ≥90 ผ่านและรักษาสภาพ, 80-89.99 ต้องมีแผนยกระดับ, <80 แก้ไขเร่งด่วน"""
    if pct is None:
        return ""
    s = settings_store.load()
    good, mid = float(s.get("band_good", 90) or 90), float(s.get("band_mid", 80) or 80)
    return STATUS_BANDS[0][1] if pct >= good else STATUS_BANDS[1][1] if pct >= mid else STATUS_BANDS[2][1]


def code_of(key: str, no: str) -> str:
    return f"{key}{no}"


def crit_of(no: str) -> str:
    return f"S{no.split('.')[0]}"


def by_area_type() -> dict:
    return {f["area_type"]: f for f in FORMS}


# --------------------------------------------------------------------------- อ่านไฟล์ Word
def _split(text: str) -> tuple:
    """แยกข้อความสองภาษาที่ขึ้นบรรทัดใหม่หรือคั่นด้วย / คืน (ไทย, อังกฤษ)"""
    lines = [x.strip() for x in re.split(r"\n| / (?=[A-Za-z])", text or "") if x.strip()]
    th = [x for x in lines if THAI.search(x)]
    en = [x for x in lines if not THAI.search(x)]
    return (" ".join(th) or " ".join(en)), " ".join(en)


def _cells(row) -> list:
    out, prev = [], None
    for c in row.cells:
        if c._tc is prev:            # เซลล์ที่ผสานกันซ้ำในแถวเดียว
            continue
        prev = c._tc
        out.append(c.text.strip())
    return out


def parse_docx(fileobj) -> dict:
    """อ่านแบบตรวจ 5ส จากไฟล์ Word: หาแถวที่ขึ้นต้นด้วยเลขข้อ 1.1-5.9 แล้วอ่านหัวข้อและคำอธิบายระดับ 1-4 ที่ตามมา

    คืน dict(title, items=[dict(no, text, text_en, levels[4], source)]) และ ValueError ถ้าไฟล์ไม่ใช่แบบตรวจที่อ่านได้
    """
    try:
        import docx
        d = docx.Document(fileobj)
    except Exception as e:                                         # ไฟล์เสีย หรือไม่ใช่ .docx
        raise ValueError(f"เปิดไฟล์นี้ไม่ได้ ต้องเป็นไฟล์ Word (.docx): {e}") from None
    paras = [p.text.strip() for p in d.paragraphs if p.text.strip()]
    title = paras[0].split("   ")[0].strip() if paras else ""
    items, seen = [], set()
    for t in d.tables:
        for r in t.rows:
            cs = _cells(r)
            idx = next((i for i, x in enumerate(cs[:3]) if ITEM_RE.match(x)), None)
            if idx is None or len(cs) < idx + 6 or cs[idx] in seen:
                continue
            no = cs[idx]
            th, en = _split(cs[idx + 1])
            levels = [_split(x)[0] for x in cs[idx + 2:idx + 6]]
            if not th or not all(levels):
                raise ValueError(f"ข้อ {no} มีคำอธิบายระดับ 1-4 ไม่ครบ")
            seen.add(no)
            items.append(dict(no=no, text=th[:500], text_en=(en if en != th else "")[:500],
                              levels=[x[:600] for x in levels], source="audit" if no in AUDIT_ITEMS else "photo"))
    if not items:
        raise ValueError("ไม่พบหัวข้อตรวจในไฟล์นี้ (ต้องมีตารางที่แต่ละแถวขึ้นต้นด้วยเลขข้อ เช่น 1.1 ตามด้วยหัวข้อ และคำอธิบายระดับ 1 ถึง 4)")
    cats = {crit_of(x["no"]) for x in items}
    if len(cats) < 5:
        raise ValueError("แบบตรวจต้องมีข้อครบทั้ง 5 หมวด (ข้อ 1.x ถึง 5.x)")
    items.sort(key=lambda x: tuple(int(n) for n in x["no"].split(".")))
    return dict(title=title[:200], items=items)


# --------------------------------------------------------------------------- ติดตั้งลงฐานข้อมูล
def ensure_categories(db):
    """หมวด ส1-ส5 สำหรับแบบประเมิน: ประเมินจากข้อทั้งหมด (ไม่ใช่หมวดที่ระบบคำนวณเอง)"""
    for i, (code, name) in enumerate(CATEGORIES):
        crit = db.query(Criterion).filter(Criterion.code == code).first()
        if crit is None:
            crit = Criterion(code=code, name=name, levels=[""] * 5, allow_na=True)
            db.add(crit)
        crit.name, crit.kind, crit.active, crit.sort_order = name, "ai", True, (i + 1) * 10
        crit.max_score, crit.allow_na = 3 * MAX_ITEM, True
        crit.focus = crit.focus or CAT_FOCUS[code]
    standard = {c for c, _ in CATEGORIES}
    for crit in db.query(Criterion).filter(Criterion.code.notin_(standard)).all():
        crit.active = False


def install(db, key: str, area_type: str, items: list, sort_base: int = 0) -> int:
    """ใส่ข้อของแบบประเมินหนึ่งแบบลงในรายการตรวจ แทนข้อเดิมของแบบเดียวกัน (ข้อของจุดตรวจและโซนไม่ถูกแตะ)"""
    key = re.sub(r"[^A-Z0-9]", "", key.upper())[:4] or "F"
    db.query(Checkpoint).filter(Checkpoint.form == key, Checkpoint.area_id.is_(None)).delete(synchronize_session=False)
    codes = [code_of(key, x["no"]) for x in items]
    db.query(Checkpoint).filter(Checkpoint.code.in_(codes)).delete(synchronize_session=False)
    db.flush()
    for i, x in enumerate(items):
        db.add(Checkpoint(code=code_of(key, x["no"]), crit_code=crit_of(x["no"]), text=x["text"], text_en=x.get("text_en", ""),
                          minor_hint="", major_hint="", points=MAX_ITEM, minor_points=2, area_types=[area_type],
                          allow_na=True, sort_order=sort_base + (i + 1) * 10, scale=4, levels=list(x["levels"])[:4],
                          source=x.get("source") or "photo", form=key))
    return len(items)


def install_all(db) -> int:
    """ติดตั้งแบบประเมินทั้ง 7 แบบ (ใช้กับชุดตั้งค่า แบบประเมินของโรงงาน)"""
    ensure_categories(db)
    db.query(Checkpoint).filter(Checkpoint.area_id.is_(None)).delete(synchronize_session=False)
    db.flush()
    n = 0
    for i, f in enumerate(FORMS):
        n += install(db, f["key"], f["area_type"], f["items"], sort_base=(i + 1) * 1000)
    return n


def summary(db) -> list:
    """แบบประเมินที่อยู่ในระบบตอนนี้ (จากรายการตรวจ) ใช้แสดงที่หน้า แบบประเมิน"""
    rows = (db.query(Checkpoint).filter(Checkpoint.scale == 4, Checkpoint.area_id.is_(None))
            .order_by(Checkpoint.sort_order, Checkpoint.id).all())
    out = {}
    for k in rows:
        key = k.form or "-"
        e = out.setdefault(key, dict(key=key, area_type=(k.area_types or [""])[0], items=[], photo=0, audit=0, active=0))
        e["items"].append(k)
        e["photo" if (k.source or "photo") == "photo" else "audit"] += 1
        e["active"] += 1 if k.active else 0
    return list(out.values())


def apply_preset(db, user) -> dict:
    """ชุดตั้งค่า แบบประเมินของโรงงาน 7 ประเภทพื้นที่"""
    n = install_all(db)
    types = [f["area_type"] for f in FORMS]
    current = [str(t) for t in (settings_store.load().get("area_types") or [])]
    log(db, user, "install_forms", f"ติดตั้งแบบประเมิน {len(FORMS)} แบบ {n} ข้อ")
    return dict(checks=n, area_types=types + [t for t in current if t not in types])


# --------------------------------------------------------------------------- ย้ายจุดตรวจเดิมมาใช้แบบประเมิน
_GUESS = [  # (คำในชื่อหรือประเภทเดิม, รหัสแบบประเมิน) เรียงจากเฉพาะไปกว้าง ใช้เป็นค่าเริ่มต้นให้ผู้ดูแลตรวจก่อนบันทึก
    (r"canteen|โรงอาหาร|ห้องอาหาร", "CT"),
    (r"surround|รอบโรงงาน|ถนน|สีเขียว|ขยะ|ของเสีย|waste|green|road", "SR"),
    (r"office|สำนักงาน|ห้องประชุม|โต๊ะ|meeting|\\blg room", "OF"),
    (r"maint|ซ่อมบำรุง|tooling|tool room", "MT"),
    (r"press|stamp|die|ปั๊ม|แม่พิมพ์", "ST"),
    (r"weld|เชื่อม|spot|jig", "WD"),
    (r"warehouse|storage|stock|rack|packing|scanning|receiv|ship|คลัง|สโตร์|store|pc&l|ckd|supply", "WH"),
]


def guess_type(name: str, old_type: str, forms: list) -> str:
    """เดาประเภทพื้นที่ใหม่จากชื่อจุดตรวจและประเภทเดิม คืน "" ถ้าไม่แน่ใจ (เช่น ห้องน้ำ สายการผลิตที่ไม่บอกงาน)"""
    by_key = {f["key"]: f["area_type"] for f in forms}
    text = f"{name} {old_type}".lower()
    if re.search(r"toilet|ห้องน้ำ|\bline\b|สายการผลิต", text):   # ห้องน้ำ และสายการผลิตที่ชื่อไม่บอกลักษณะงาน ให้ผู้ดูแลเลือกเอง
        return ""
    for pat, key in _GUESS:
        if key in by_key and re.search(pat, text):
            return by_key[key]
    return ""
