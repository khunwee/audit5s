"""ค่าตั้งของระบบที่ admin แก้ได้จากหน้าเว็บ (เก็บในตาราง settings)"""
import json
import threading

from .db import SessionLocal, Setting

DEFAULTS = {
    "org_name": "โรงงานของเรา",
    # AI หลัก / AI สำรอง : none | gemini | openai | demo
    "ai1_type": "none", "ai1_base": "", "ai1_key": "", "ai1_model": "",
    "ai2_type": "none", "ai2_base": "", "ai2_key": "", "ai2_model": "",
    "ai3_type": "none", "ai3_base": "", "ai3_key": "", "ai3_model": "",      # AI สำรองตัวที่ 2 (รุ่น 1.8)
    "ai_rpm": 6,              # เรียก AI ได้กี่ครั้งต่อนาที
    "ai_daily": 200,          # เพดานต่อวันของ AI หลัก (กันชนโควตาฟรี, 0 = ไม่จำกัด)
    "ai_max_attempts": 4,
    "img_max_side": 1280,     # ด้านยาวสุดของภาพที่เก็บ (px)
    "img_quality": 78,
    "allow_gallery": True,    # ให้เลือกรูปจากคลังภาพได้ (ปิด = ปุ่มถ่ายจากกล้องเท่านั้น)
    "storage_budget_mb": 350,
    "retention_days": 90,     # 0 = ไม่ลบตามอายุ
    "purge_requires_backup": True,
    "ranking_visibility": "always",   # always | closed
    "member_see_all": True,
    # ---- รุ่น 1.1
    "public_url": "",                 # ที่อยู่เว็บของระบบ ใช้ทำลิงก์ในข้อความแจ้งเตือน
    "area_types": ["สายการผลิต", "คลังสินค้า / สโตร์", "ซ่อมบำรุง / ห้องเครื่อง", "สำนักงาน",
                   "ห้อง QC / ห้องแล็บ", "พื้นที่ส่วนกลาง / ทางเดิน", "อื่น ๆ"],
    "band_good": 80,                  # คะแนนตั้งแต่ค่านี้ขึ้นไปแสดงสีเขียว
    "band_mid": 60,                   # ตั้งแต่ค่านี้แสดงสีเหลือง ต่ำกว่านี้สีแดง
    "ai_extra": "",                   # มาตรฐานเฉพาะของโรงงานที่ต้องการให้ AI ยึด
    "ai_passes": 1,                   # 2 = ให้ AI ประเมินสองรอบแล้วเทียบกัน (ใช้โควตาสองเท่า)
    "after_replaces": True,           # จุดที่มีภาพหลังแก้ไข นับเฉพาะภาพล่าสุด
    "agent_token": "",                # รหัสของโปรแกรมกล้องบนเครื่องในโรงงาน
    "webcam_width": 1920,
    # ---- รุ่น 1.2
    "allow_free_area": True,          # ให้พิมพ์ชื่อจุดตรวจเองได้ นอกเหนือจากจุดที่โรงงานกำหนด
    "require_coverage": False,        # จัดอันดับเฉพาะแผนกที่ส่งภาพครบทุกจุดตรวจบังคับ
    "verify_required": False,         # นับคะแนนเฉพาะภาพที่หัวหน้าหรือกรรมการยืนยันแล้ว
    "host_limit_mb": 500,             # ความจุฐานข้อมูลที่ host ให้ (Neon ฟรี = 500 MB)
    "storage_warn_pct": 80,           # เริ่มแจ้งผู้ดูแลเมื่อใช้พื้นที่ถึงกี่ %
    "max_photos_per_dept": 0,         # จำนวนภาพสูงสุดต่อแผนกต่อรอบ (0 = ไม่จำกัด)
    "backup_remind_days": 7,          # แจ้งล่วงหน้ากี่วันก่อนภาพที่ยังไม่สำรองจะครบอายุ
    # ---- รุ่น 1.3
    "scoring_mode": "level",          # วิธีให้คะแนนของรอบที่สร้างใหม่: level | checklist
    "auto_actions": True,             # ยืนยันผลแล้วสร้างงานแก้ไขจากข้อที่ไม่ผ่านให้อัตโนมัติ
    "action_due_days": 7,             # กำหนดเสร็จของข้อบกพร่องเล็กน้อย (วัน)
    "action_due_days_major": 3,       # กำหนดเสร็จของข้อบกพร่องมาก (วัน)
    # ---- รุ่น 1.4: จอแสดงผล (TV)
    "tv_title": "",                   # หัวเรื่องบนจอ ว่าง = ใช้ชื่อโรงงาน
    "tv_title_en": "",
    "tv_lang": "th",                  # ภาษาตั้งต้นของจอ: th | en
    "tv_theme": "light",              # light = พื้นสว่าง เหมาะกับโรงงานที่แสงมาก | dark = พื้นเข้ม
    "tv_slides": ["ranking", "trend", "ranks", "history", "category", "actions"],
    "tv_seconds": 15,                 # เวลาต่อหนึ่งหน้า (วินาที)
    "tv_rows": 8,                     # จำนวนแผนกต่อหน้า
    "tv_rounds": 6,                   # จำนวนรอบย้อนหลังในกราฟ
    "tv_round": "auto",               # auto = ตามการตั้งค่าการเปิดเผยอันดับ | open = รอบที่เปิดอยู่ | closed = รอบที่ปิดล่าสุด
    "tv_refresh_min": 5,              # จอถามข้อมูลใหม่ทุกกี่นาที
    "tv_hours": "",                   # ช่วงเวลาที่จออัปเดตข้อมูล เช่น 07:00-19:00 ว่าง = ทั้งวัน
    "tv_clock": True,
    "tv_unranked": True,              # แสดงแผนกที่ยังไม่ถูกจัดอันดับ
    # ---- รุ่น 1.5: ตารางเวลาของกล้อง และรอบอัตโนมัติ
    "cam_schedule": {"times": [], "random": 0, "between": "08:30-16:30", "days": [0, 1, 2, 3, 4]},   # ค่ากลางของทุกกล้อง
    "cam_holidays": [],               # วันที่ไม่ถ่ายอัตโนมัติ (ปปปป-ดด-วว)
    "cam_grace_min": 20,              # เลยเวลาถ่ายไม่เกินกี่นาทียังถ่ายชดเชย
    "rounds_repeat": "off",           # สร้างรอบถัดไปเอง: off | weekly | monthly
    "rounds_repeat_prefix": "ตรวจ 5ส",
    # ---- รุ่น 1.6
    "preset": "",                     # ชุดตั้งค่าเริ่มต้นที่เลือกใช้: factory | office | ว่าง = ยังไม่ได้เลือก
    "preset_rev": 1,                  # ฉบับของชุดตั้งค่าที่ใช้อยู่ (ต่ำกว่าฉบับล่าสุด = มีฉบับปรับปรุงให้กดใช้)
    # ---- รุ่น 1.7
    "gallery_max_age_h": 0,           # ภาพจากคลังภาพต้องถ่ายไว้ไม่เกินกี่ชั่วโมง (0 = ไม่ตรวจ)
    "gallery_stale": "flag",          # ภาพที่เก่าเกิน: flag = รับแต่ติดป้ายให้กรรมการเห็น | reject = ไม่รับ
    "dept_remind_days": 3,            # เตือนแผนกที่ยังส่งไม่ครบ ก่อนวันสิ้นสุดรอบกี่วัน (0 = ไม่เตือน)
    "tv_group": "",                   # จอแสดงผล: แสดงเฉพาะกลุ่มนี้ (ว่าง = ทุกแผนก)
    # ---- รุ่น 1.8: คิววิเคราะห์
    "require_sheet": False,           # แบบประเมิน 1-4: จัดอันดับเฉพาะแผนกที่กรรมการกรอกแบบตรวจในพื้นที่ครบทุกข้อ
    "ai_workers": 2,                  # วิเคราะห์พร้อมกันกี่ภาพ (1-4) อัตราต่อนาทีที่ตั้งไว้ยังเป็นเพดานรวม
    "ai_timeout": 90,                 # รอคำตอบจาก AI นานสุดกี่วินาทีต่อการเรียกหนึ่งครั้ง
    "ai2_rpm": 6,                     # AI สำรอง 1: เรียกได้กี่ครั้งต่อนาที
    "ai2_daily": 0,                   # AI สำรอง 1: เพดานต่อวัน (0 = ไม่จำกัด)
    "ai3_rpm": 6,                     # AI สำรอง 2
    "ai3_daily": 0,
    "keep_awake": "queue",            # กัน host ฟรีหลับ: queue = ขณะคิวยังมีภาพ | hours = เพิ่มช่วงเวลาที่ตั้ง | off
    "keep_awake_hours": "",           # ช่วงเวลา (เวลาไทย) ที่ให้ระบบตื่นตลอด เช่น 07:00-18:00
    "queue_alert_min": 30,            # แจ้งผู้ดูแลเมื่อมีภาพรอ AI นานเกินกี่นาที (0 = ไม่แจ้ง)
    # ---- รุ่น 1.11
    "img_store": "db",                # ที่เก็บภาพเต็ม: db = ฐานข้อมูล | supabase = Supabase Storage (ฟรี 1 GB)
    "supa_url": "",                   # https://xxxx.supabase.co (ตั้งผ่านตัวแปร SUPABASE_URL ได้)
    "supa_key": "",                   # secret key หรือ service_role key (ตั้งผ่าน SUPABASE_KEY ได้) ไม่ถูกส่งออกในไฟล์สำรอง
    "supa_bucket": "fives-photos",
    "supa_limit_mb": 1000,            # ความจุ Supabase Storage ที่ใช้ได้ (ฟรี = 1 GB)
    "sheet_photo_required": True,     # แบบตรวจ: ข้อที่กรรมการให้ 1 หรือ 2 ต้องมีภาพหลักฐาน
    "assign_per_dept": 2,             # จำนวนกรรมการต่อแผนกเมื่อจัดตารางตรวจไขว้อัตโนมัติ
    "redtag_days": 14,                # ระยะพักของ Red Tag ก่อนต้องตัดสินใจ (วัน)
    "self_gap": 2,                    # ผลประเมินตัวเองต่างจากกรรมการตั้งแต่กี่ระดับถือว่าต่างกันมาก
    "ai_learn": True,                 # ส่งข้อสังเกตจากตัวอย่างที่กรรมการปรับผลให้ AI ใช้ประกอบการประเมิน
    "ai_learn_min": 2,                # ข้อหนึ่งต้องมีตัวอย่างอย่างน้อยกี่ครั้งจึงเริ่มใช้
    "report_auto": True,              # สร้างรายงานประจำเดือนอัตโนมัติวันที่ 1 ของเดือน
}

_lock = threading.Lock()
_cache = None


def load(force: bool = False) -> dict:
    global _cache
    with _lock:
        if _cache is not None and not force:
            return dict(_cache)
        data = dict(DEFAULTS)
        with SessionLocal() as db:
            for row in db.query(Setting).all():
                try:
                    data[row.key] = json.loads(row.value)
                except Exception:
                    data[row.key] = row.value
        _cache = data
        return dict(data)


def _put(db, values: dict):
    """เขียนค่าตั้งด้วยคำสั่งเดียวต่อคีย์ (มีแล้วแก้ ไม่มีสร้าง) ฐานข้อมูลเป็นผู้ตัดสินเมื่อหลายเธรดเขียนคีย์เดียวกันพร้อมกัน

    แบบเดิมอ่านก่อนแล้วค่อยสร้าง สองเธรดที่สร้างคีย์ใหม่คีย์เดียวกันพร้อมกันจึงชนกันที่ primary key
    เรียงคีย์ก่อนเขียน เพื่อให้ทุกเธรดล็อกแถวตามลำดับเดียวกัน
    """
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        insert = None
    rows = [{"key": k, "value": json.dumps(values[k], ensure_ascii=False)} for k in sorted(values)]
    if not rows:
        return
    if insert is None:                          # ฐานข้อมูลชนิดอื่น: ใช้วิธีทั่วไป
        for r in rows:
            row = db.get(Setting, r["key"])
            if row is None:
                db.add(Setting(**r))
            else:
                row.value = r["value"]
        return
    stmt = insert(Setting).values(rows)
    db.execute(stmt.on_conflict_do_update(index_elements=[Setting.key], set_={"value": stmt.excluded.value}))


def save(db, values: dict):
    """บันทึกค่าตั้งและ commit ทุกอย่างที่ค้างใน session นี้ เรียกจากหลายเธรดพร้อมกันได้"""
    global _cache
    try:
        _put(db, values)
        db.commit()
    except Exception:
        db.rollback()
        raise
    with _lock:
        _cache = None


def get_or_create_secret() -> str:
    import secrets
    s = load()
    if s.get("_secret"):
        return s["_secret"]
    value = secrets.token_hex(32)
    with SessionLocal() as db:
        save(db, {"_secret": value})
    return value
