"""แบบตรวจประเมิน 5ส ของโรงงาน (คะแนน 1-4 ต่อข้อ, 5 หมวด หมวดละ 3 ข้อ, เต็ม 60)

- ชุดตั้งต้น 9 แบบอยู่ใน forms_data.py (สร้างจากไฟล์ Excel ของแต่ละแผนก ในโฟลเดอร์ forms/excel)
- ผู้ดูแลนำเข้าไฟล์ Excel (parse_xlsx) หรือ Word (parse_docx) รูปแบบเดียวกันเพิ่มได้ที่หน้า แบบประเมิน
- แต่ละแบบมีเกณฑ์สถานะของตัวเอง (bands) ตามแผ่น Summary ของไฟล์ และผูกกับแผนกได้หลายแบบต่อแผนก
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


def _bands_of(meta) -> tuple:
    if meta and meta.get("bands"):
        return sorted(([float(v), str(t)] for v, t in meta["bands"]), key=lambda x: -x[0]), meta.get("else_label") or DEFAULT_ELSE
    s = settings_store.load()
    good, mid = float(s.get("band_good", 90) or 90), float(s.get("band_mid", 80) or 80)
    return [[good, STATUS_BANDS[0][1]], [mid, STATUS_BANDS[1][1]]], STATUS_BANDS[2][1]


def status_label(pct, meta: dict = None) -> str:
    """ผลตามเกณฑ์ของแบบประเมิน meta (bands ของแต่ละแบบตามแผ่น Summary) ถ้าไม่มีใช้เกณฑ์กลาง ≥90 / ≥80 / ต่ำกว่า"""
    if pct is None:
        return ""
    bands, other = _bands_of(meta)
    return next((t for v, t in bands if pct >= v), other)


def status_level(pct, meta: dict = None) -> str:
    """good | mid | low สำหรับสีของสถานะ"""
    if pct is None:
        return ""
    bands, _ = _bands_of(meta)
    if pct >= bands[0][0]:
        return "good"
    return "mid" if len(bands) > 1 and pct >= bands[-1][0] else "low"


def bands_text(meta: dict = None) -> str:
    bands, other = _bands_of(meta)
    parts = [f"≥{v:g}% {t}" for v, t in bands]
    return ", ".join(parts) + f", ต่ำกว่า {bands[-1][0]:g}% {other}"


def builtin_meta() -> dict:
    return {f["key"]: dict(area_type=f["area_type"], title=f.get("title", ""), bands=f.get("bands") or DEFAULT_BANDS,
                           else_label=f.get("else_label") or DEFAULT_ELSE, pending_label=f.get("pending_label") or "รอประเมิน",
                           dept_hint=list(f.get("dept_hint") or []), file=f.get("file", ""),
                           prefix=(f.get("sheet") or "").rsplit(" - ", 1)[0])
            for f in FORMS}


def meta_all() -> dict:
    """เกณฑ์และข้อมูลของแบบประเมินทุกแบบ (ที่ผู้ดูแลแก้หรือนำเข้า ทับค่าตั้งต้นจากไฟล์ของโรงงาน)"""
    out = builtin_meta()
    for k, v in (settings_store.load().get("form_meta") or {}).items():
        if isinstance(v, dict):
            out[k] = {**out.get(k, {}), **v}
    return out


def round_meta(rnd) -> dict:
    """{ประเภทพื้นที่: meta} ของรอบนี้ รอบที่สร้างก่อนรุ่น 1.10 ไม่มีสำเนา จึงใช้เกณฑ์กลางเหมือนเดิม"""
    snap = getattr(rnd, "form_meta", None) or {}
    out = {}
    for k in (getattr(rnd, "checklist", None) or []):
        key = k.get("form")
        if key and key in snap:
            for t in k.get("types") or []:
                out.setdefault(t, snap[key])
    return out


def combined_meta(metas: list):
    """เกณฑ์ของแผนกที่ถูกตรวจหลายแบบ: ใช้เกณฑ์ของแบบนั้นถ้าทุกแบบเหมือนกัน ไม่เช่นนั้นใช้เกณฑ์กลาง"""
    metas = [m for m in metas if m]
    if not metas:
        return None
    first = (metas[0].get("bands"), metas[0].get("else_label"))
    return metas[0] if all((m.get("bands"), m.get("else_label")) == first for m in metas) else None


def save_meta(db, key: str, meta: dict):
    cur = dict(settings_store.load().get("form_meta") or {})
    cur[key] = {**cur.get(key, {}), **meta}
    settings_store.save(db, {"form_meta": cur})


def drop_meta(db, key: str):
    cur = dict(settings_store.load().get("form_meta") or {})
    if key in cur:
        cur.pop(key)
        settings_store.save(db, {"form_meta": cur})


def keyword_hit(text: str, words: list) -> bool:
    t = (text or "").lower()
    for w in words or []:
        w = str(w).lower().strip()
        if not w:
            continue
        if len(w) <= 3 and w.isascii():
            if re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", t):
                return True
        elif w in t:
            return True
    return False


def guess_dept_forms(dept, metas: dict) -> list:
    """เดาแบบประเมินของแผนกจากชื่อและรหัสแผนก ตาม dept_hint ของแต่ละแบบ (เช่น Personnel ได้ สำนักงาน โรงอาหาร รอบโรงงาน)"""
    text = f"{dept.code} {dept.name} {getattr(dept, 'name_en', '') or ''}"
    return [k for k, m in metas.items() if keyword_hit(text, m.get("dept_hint"))]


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


# --------------------------------------------------------------------------- อ่านไฟล์ Excel
EN_LABELS = {"maintain": "ผ่านและรักษาสภาพ (Maintain)", "improvement plan": "ต้องมีแผนยกระดับ (Improvement plan)",
             "urgent corrective action": "แก้ไขเร่งด่วน (Urgent corrective action)", "pending": "รอประเมิน"}
DEFAULT_BANDS = [[90.0, "ผ่าน"]]
DEFAULT_ELSE = "ปรับปรุง"


def _label(x: str) -> str:
    x = " ".join(str(x or "").split())
    return EN_LABELS.get(x.lower(), x)


def _xl_text(value) -> tuple:
    """ข้อความในเซลล์ Excel: แบบ "EN / ไทย" หรือ "ไทย / EN" แยกเป็น (ไทย, อังกฤษ) ที่เหลือใช้ทั้งข้อความ"""
    text = " ".join(str(value or "").split())
    parts = [x.strip() for x in text.split(" / ")]
    if len(parts) == 2 and sum(1 for x in parts if THAI.search(x)) == 1:
        th = next(x for x in parts if THAI.search(x))
        en = next(x for x in parts if not THAI.search(x))
        return th, en
    return text, ""


def _bands_from_formula(formula: str) -> tuple:
    """เกณฑ์สถานะจากสูตรในแผ่นสรุปผล เช่น IF(E4>=90%,"ผ่าน",IF(E4>=80%,"ต้องมีแผนยกระดับ","แก้ไขเร่งด่วน"))"""
    f = str(formula or "")
    bands = [[float(v), _label(t)] for v, t in re.findall(r'>=\s*(\d+(?:\.\d+)?)%\s*,\s*"([^"]+)"', f)]
    tail = re.findall(r'"([^"]+)"\)+\s*$', f)
    pending = re.findall(r'<\s*B\d+\s*,\s*"([^"]+)"', f)
    if not bands:
        return None
    return bands, (_label(tail[0]) if tail else DEFAULT_ELSE), (_label(pending[0]) if pending else "รอประเมิน")


def _date(v) -> str:
    if hasattr(v, "strftime"):
        return v.strftime("%Y-%m-%d")
    return str(v or "").strip()[:40]


def parse_xlsx(fileobj) -> list:
    """อ่านแบบตรวจ 5ส จากไฟล์ Excel ของโรงงาน (แผ่น Audit Form / Summary / Action Plan) หนึ่งไฟล์มีได้หลายแบบ

    คืน [dict(title, sheet, items, bands, else_label, pending_label, header, scores, comments, actions)]
    items = [dict(no, text, text_en, levels[4], source)], scores = {ข้อ: 1-4} จากคอลัมน์คะแนน (ถ้ากรอกไว้)
    """
    try:
        import openpyxl
        wb = openpyxl.load_workbook(fileobj, data_only=False)
    except Exception as e:
        raise ValueError(f"เปิดไฟล์นี้ไม่ได้ ต้องเป็นไฟล์ Excel (.xlsx): {e}") from None
    forms, summaries, plans = [], {}, {}
    for ws in wb.worksheets:
        rows = [[c.value for c in r] for r in ws.iter_rows(max_col=12)]
        head = next((i for i, r in enumerate(rows) if r and str(r[0] or "").strip().startswith("ข้อ")
                     and any("1" in str(x or "") and ("Poor" in str(x or "") or "ไม่ดี" in str(x or "")) for x in r)), None)
        if head is None:
            prefix = ws.title.rsplit(" - ", 1)[0].strip()
            if any(str(r[0] or "").startswith(("หมวด", "Category")) for r in rows if r):
                f4 = next((str(c) for r in rows for c in r if isinstance(c, str) and "IF(" in c and ">=" in c), "")
                summaries[prefix] = _bands_from_formula(f4)
            elif any(str(x or "").strip().lower().startswith("finding") for r in rows for x in (r or [])):
                hdr = next(i for i, r in enumerate(rows) if any(str(x or "").strip().lower().startswith("finding") for x in r))
                acts = []
                for r in rows[hdr + 1:]:
                    r = list(r) + [None] * 8
                    finding, cause = str(r[1] or "").strip(), str(r[2] or "").strip()
                    if not (finding or cause):
                        continue
                    acts.append(dict(finding=finding or cause, root_cause=cause if finding else "",
                                     action=str(r[3] or "").strip(), pic=str(r[4] or "").strip(),
                                     due=_date(r[5]), evidence=str(r[6] or "").strip()))
                plans[prefix] = acts
            continue
        items, scores, comments = [], {}, {}
        for r in rows[head + 1:]:
            r = list(r) + [None] * 8
            no = str(r[0] or "").strip()
            if not ITEM_RE.match(no):
                continue
            th, en = _xl_text(r[1])
            levels = [_xl_text(x)[0] for x in r[2:6]]
            if not th or not all(levels):
                raise ValueError(f"แผ่น {ws.title} ข้อ {no} มีคำอธิบายระดับ 1-4 ไม่ครบ")
            items.append(dict(no=no, text=th[:500], text_en=en[:500], levels=[x[:600] for x in levels],
                              source="audit" if no in AUDIT_ITEMS else "photo"))
            try:
                v = int(float(r[6])) if r[6] not in (None, "") else None
            except (TypeError, ValueError):
                v = None
            if v in (1, 2, 3, 4):
                scores[no] = v
            if str(r[7] or "").strip():
                comments[no] = str(r[7]).strip()[:600]
        if not items:
            continue
        if len({crit_of(x["no"]) for x in items}) < 5:
            raise ValueError(f"แผ่น {ws.title}: แบบตรวจต้องมีข้อครบทั้ง 5 หมวด (ข้อ 1.x ถึง 5.x)")
        lab = rows[head - 3] if head >= 3 else []
        val = rows[head - 2] if head >= 2 else []
        header = {}
        for i, name in enumerate(lab or []):
            key = next((k for k, w in (("evaluator", "Evaluator"), ("area", "Area"), ("dept", "Department"), ("date", "Date"))
                        if w in str(name or "")), None)
            if key and i < len(val or []) and val[i] not in (None, ""):
                header[key] = _date(val[i]) if key == "date" else str(val[i]).strip()[:120]
        forms.append(dict(title=" ".join(str(rows[0][0] or ws.title).split())[:200], sheet=ws.title,
                          prefix=ws.title.rsplit(" - ", 1)[0].strip(), items=items, header=header,
                          scores=scores, comments=comments))
    if not forms:
        raise ValueError("ไม่พบแผ่นแบบตรวจในไฟล์นี้ (ต้องมีแผ่นที่มีหัวตาราง ข้อ / Item และคำอธิบายระดับ 1 Poor ถึง 4 Excellent)")
    for f in forms:
        b = summaries.get(f["prefix"]) or None
        f["bands"], f["else_label"], f["pending_label"] = b if b else (DEFAULT_BANDS, DEFAULT_ELSE, "รอประเมิน")
        f["actions"] = plans.get(f["prefix"], [])
    return forms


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


def install_builtin(db, keys=None) -> int:
    """ติดตั้งหรือคืนค่าแบบประเมินจากไฟล์ของโรงงาน (ทุกแบบ หรือเฉพาะรหัสที่ให้มา) พร้อมเกณฑ์สถานะของแต่ละแบบ"""
    ensure_categories(db)
    n = 0
    base = builtin_meta()
    for i, f in enumerate(FORMS):
        if keys and f["key"] not in keys:
            continue
        n += install(db, f["key"], f["area_type"], f["items"], sort_base=(i + 1) * 1000)
        save_meta(db, f["key"], base[f["key"]])
    return n


def install_all(db) -> int:
    """ติดตั้งแบบประเมินทั้ง 9 แบบ แทนรายการตรวจกลางเดิมทั้งหมด (ใช้กับชุดตั้งค่า แบบประเมินของโรงงาน)"""
    db.query(Checkpoint).filter(Checkpoint.area_id.is_(None)).delete(synchronize_session=False)
    db.flush()
    return install_builtin(db)


def assign_departments(db, only_empty: bool = True) -> int:
    """ผูกแผนกกับแบบประเมินตามชื่อแผนก (แผนกที่ผู้ดูแลกำหนดไว้แล้วไม่ถูกแตะ ถ้า only_empty)"""
    from .db import Department
    metas = {k: m for k, m in meta_all().items() if k in {f["key"] for f in summary(db)}}
    n = 0
    for d in db.query(Department).filter(Department.active.is_(True)).all():
        if only_empty and d.form_keys:
            continue
        keys = guess_dept_forms(d, metas)
        if keys:
            d.form_keys, n = keys, n + 1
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
    """ชุดตั้งค่า แบบประเมินของโรงงาน 9 แบบ"""
    n = install_all(db)
    db.flush()
    assign_departments(db)
    types = [f["area_type"] for f in FORMS]
    current = [str(t) for t in (settings_store.load().get("area_types") or [])]
    log(db, user, "install_forms", f"ติดตั้งแบบประเมิน {len(FORMS)} แบบ {n} ข้อ")
    return dict(checks=n, area_types=types + [t for t in current if t not in types])


# --------------------------------------------------------------------------- ย้ายจุดตรวจเดิมมาใช้แบบประเมิน
_GUESS = [  # (คำในชื่อหรือประเภทเดิม, รหัสแบบประเมิน) เรียงจากเฉพาะไปกว้าง ใช้เป็นค่าเริ่มต้นให้ผู้ดูแลตรวจก่อนบันทึก
    (r"canteen|โรงอาหาร|ห้องอาหาร", "CT"),
    (r"\bqa\b|lab\b|ห้องแล็บ|ห้องปฏิบัติการ", "QL"),
    (r"\bqc\b|inspection|ตรวจสอบคุณภาพ", "QC"),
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
