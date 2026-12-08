"""ที่เก็บไฟล์ภาพ (รุ่น 1.11)

ภาพเต็มเก็บได้ 2 ที่
- db        ตารางในฐานข้อมูล (แบบเดิม) เหมาะกับเครื่องในโรงงานหรือข้อมูลน้อย
- supabase  Supabase Storage (ฟรี 1 GB ไม่ต้องผูกบัตร) ฐานข้อมูลบน Neon จึงเหลือแค่คะแนน ข้อความ และภาพย่อ

ภาพย่อเก็บในฐานข้อมูลเสมอ เพราะเล็กและหน้ารายการต้องโหลดทีละหลายภาพ
ถ้าส่งภาพไป Supabase ไม่สำเร็จ ระบบเก็บลงฐานข้อมูลไว้ก่อน (ไม่ทำให้ภาพหาย) แล้วย้ายภายหลังที่หน้าพื้นที่จัดเก็บ
"""
import logging
import os
import threading
import time
from collections import OrderedDict

import httpx

from . import settings_store
from .db import Blob, ItemPhoto, Photo, PhotoImage, SessionLocal, now

logger = logging.getLogger("fives.blob")
_transport = None            # ชุดทดสอบแทนที่ด้วย httpx.MockTransport
_cache = OrderedDict()       # ภาพที่ดึงจาก Supabase ล่าสุด (ลดการดึงซ้ำตอน AI วิเคราะห์และตอนเปิดดู)
_CACHE_MAX = 24
_lock = threading.Lock()


class StoreError(Exception):
    pass


# --------------------------------------------------------------------------- ค่าตั้ง
def cfg(s: dict = None) -> dict:
    s = s or settings_store.load()
    url = (os.getenv("SUPABASE_URL") or s.get("supa_url") or "").strip().rstrip("/")
    key = (os.getenv("SUPABASE_KEY") or s.get("supa_key") or "").strip()
    bucket = (os.getenv("SUPABASE_BUCKET") or s.get("supa_bucket") or "fives-photos").strip()
    return dict(url=url, key=key, bucket=bucket, ready=bool(url and key and bucket),
                from_env=bool(os.getenv("SUPABASE_URL") and os.getenv("SUPABASE_KEY")))


def backend(s: dict = None) -> str:
    s = s or settings_store.load()
    return "supabase" if s.get("img_store") == "supabase" and cfg(s)["ready"] else "db"


def _headers(c: dict, extra: dict = None) -> dict:
    h = {"apikey": c["key"]}
    if c["key"].startswith("eyJ"):            # service_role key แบบเดิมเป็น JWT ต้องส่งใน Authorization ด้วย
        h["Authorization"] = "Bearer " + c["key"]
    h.update(extra or {})
    return h


def _client(timeout: float = 30) -> httpx.Client:
    return httpx.Client(timeout=timeout, transport=_transport) if _transport else httpx.Client(timeout=timeout)


def _obj_url(c: dict, key: str) -> str:
    return f"{c['url']}/storage/v1/object/{c['bucket']}/{key}"


def _explain(r: httpx.Response) -> str:
    try:
        body = r.json()
        msg = body.get("message") or body.get("error") or str(body)
    except Exception:
        msg = r.text[:200]
    if r.status_code in (401, 403):
        return f"Supabase ไม่ยอมรับ key ({r.status_code}): ใช้ secret key (sb_secret_...) หรือ service_role key ไม่ใช่ publishable/anon key"
    if r.status_code == 404 or "not found" in str(msg).lower():
        return f"ไม่พบ bucket หรือไฟล์ ({r.status_code}): {msg}"
    return f"Supabase ตอบ {r.status_code}: {msg}"


# --------------------------------------------------------------------------- คำสั่งของ Supabase
def supa_put(key: str, data: bytes, c: dict = None, content_type: str = "image/jpeg"):
    c = c or cfg()
    with _client() as cl:
        r = cl.post(_obj_url(c, key), content=data,
                    headers=_headers(c, {"Content-Type": content_type, "x-upsert": "true", "cache-control": "31536000"}))
    if r.status_code >= 300:
        raise StoreError(_explain(r))


def supa_get(key: str, c: dict = None) -> bytes:
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    c = c or cfg()
    with _client() as cl:
        r = cl.get(_obj_url(c, key), headers=_headers(c))
    if r.status_code == 404 or (r.status_code == 400 and "not found" in r.text.lower()):
        return None
    if r.status_code >= 300:
        raise StoreError(_explain(r))
    data = r.content
    with _lock:
        _cache[key] = data
        while len(_cache) > _CACHE_MAX:
            _cache.popitem(last=False)
    return data


def supa_delete(keys: list, c: dict = None):
    if not keys:
        return
    c = c or cfg()
    with _lock:
        for k in keys:
            _cache.pop(k, None)
    for i in range(0, len(keys), 500):
        with _client() as cl:
            r = cl.request("DELETE", f"{c['url']}/storage/v1/object/{c['bucket']}",
                           json={"prefixes": keys[i:i + 500]}, headers=_headers(c))
        if r.status_code >= 300:
            raise StoreError(_explain(r))


def test(s: dict = None) -> str:
    """ทดสอบการเชื่อมต่อ: สร้าง bucket แบบส่วนตัวถ้ายังไม่มี แล้วลองเขียน อ่าน และลบไฟล์ทดสอบ คืนข้อความผล"""
    c = cfg(s)
    if not c["ready"]:
        raise StoreError("ใส่ Project URL และ secret key ของ Supabase ก่อน")
    with _client(20) as cl:
        r = cl.get(f"{c['url']}/storage/v1/bucket/{c['bucket']}", headers=_headers(c))
        made = False
        if r.status_code >= 300:
            r2 = cl.post(f"{c['url']}/storage/v1/bucket", headers=_headers(c),
                         json={"id": c["bucket"], "name": c["bucket"], "public": False})
            if r2.status_code >= 300 and "already exists" not in r2.text.lower():
                raise StoreError(_explain(r2 if r.status_code in (400, 404) else r))
            made = True
        elif r.json().get("public"):
            raise StoreError(f"bucket {c['bucket']} เป็นแบบสาธารณะ (public) ภาพของโรงงานจะเปิดได้จากภายนอก "
                             "ปิด Public bucket ในหน้า Storage ของ Supabase ก่อน")
    probe = f"_probe/{int(time.time())}.txt"
    supa_put(probe, b"5S Vision", c, "text/plain")
    got = supa_get(probe, c)
    supa_delete([probe], c)
    if got != b"5S Vision":
        raise StoreError("เขียนไฟล์ได้แต่อ่านกลับไม่ตรง ตรวจสิทธิ์ของ key")
    return ("สร้าง bucket แบบส่วนตัวแล้ว และ" if made else "") + f"เขียน อ่าน และลบไฟล์ทดสอบใน bucket {c['bucket']} ได้"


# --------------------------------------------------------------------------- ภาพของระบบ
def photo_key(pid: int) -> str:
    return f"photos/{pid}.jpg"


def item_key(iid: int) -> str:
    return f"items/{iid}.jpg"


def put_photo(db, p: Photo, image: bytes, s: dict = None) -> str:
    """เก็บภาพเต็มของภาพที่ส่งเข้ามา คืนที่เก็บที่ใช้จริง (ส่งไม่สำเร็จ = เก็บในฐานข้อมูลไว้ก่อน)"""
    if backend(s) == "supabase":
        try:
            supa_put(photo_key(p.id), image)
            p.image_store = "supabase"
            return "supabase"
        except (StoreError, httpx.HTTPError) as e:
            logger.warning("supabase put failed, keep in db: %s", e)
    db.add(PhotoImage(photo_id=p.id, data=image))
    p.image_store = "db"
    return "db"


def photo_image(db, p: Photo) -> bytes:
    if not p.has_image:
        return None
    if (p.image_store or "db") == "supabase":
        try:
            return supa_get(photo_key(p.id))
        except (StoreError, httpx.HTTPError) as e:
            logger.warning("supabase get failed: %s", e)
            return None
    blob = db.get(PhotoImage, p.id)
    return bytes(blob.data) if blob is not None else None


def drop_photo_images(db, photos: list):
    """ลบภาพเต็มของรายการภาพ (ทั้งในฐานข้อมูลและใน Supabase) ไม่แตะภาพย่อและคะแนน"""
    ids = [p.id for p in photos]
    for i in range(0, len(ids), 200):
        db.query(PhotoImage).filter(PhotoImage.photo_id.in_(ids[i:i + 200])).delete(synchronize_session=False)
    keys = [photo_key(p.id) for p in photos if (p.image_store or "db") == "supabase"]
    if keys:
        try:
            supa_delete(keys)
        except (StoreError, httpx.HTTPError) as e:     # ไฟล์ค้างใน Supabase ไม่ทำให้ข้อมูลผิด ลบซ้ำภายหลังได้
            logger.warning("supabase delete failed: %s", e)


def put_item(db, ip: ItemPhoto, image: bytes, s: dict = None):
    if backend(s) == "supabase":
        try:
            supa_put(item_key(ip.id), image)
            ip.store = "supabase"
            return
        except (StoreError, httpx.HTTPError) as e:
            logger.warning("supabase put failed, keep in db: %s", e)
    db.merge(Blob(key=item_key(ip.id), data=image))
    ip.store = "db"


def item_image(db, ip: ItemPhoto) -> bytes:
    if ip.store == "supabase":
        try:
            data = supa_get(item_key(ip.id))
            if data is not None:
                return data
        except (StoreError, httpx.HTTPError) as e:
            logger.warning("supabase get failed: %s", e)
        return ip.thumb
    blob = db.get(Blob, item_key(ip.id))
    return bytes(blob.data) if blob is not None else ip.thumb


def drop_item(db, ip: ItemPhoto):
    db.query(Blob).filter(Blob.key == item_key(ip.id)).delete(synchronize_session=False)
    if ip.store == "supabase":
        try:
            supa_delete([item_key(ip.id)])
        except (StoreError, httpx.HTTPError):
            pass


# --------------------------------------------------------------------------- ย้ายภาพเดิมไป Supabase
MOVE = {"running": False, "moved": 0, "failed": 0, "error": "", "started": None, "finished": None}


def counts(db) -> dict:
    from sqlalchemy import func
    q = db.query(Photo).filter(Photo.has_image.is_(True))
    in_db = q.filter((Photo.image_store == "db") | Photo.image_store.is_(None))
    db_bytes = in_db.with_entities(func.coalesce(func.sum(Photo.image_bytes), 0)).scalar() or 0
    supa = q.filter(Photo.image_store == "supabase")
    supa_bytes = supa.with_entities(func.coalesce(func.sum(Photo.image_bytes), 0)).scalar() or 0
    items_db = db.query(ItemPhoto).filter(ItemPhoto.store == "db").count()
    items_supa = db.query(ItemPhoto).filter(ItemPhoto.store == "supabase").count()
    items_bytes = db.query(func.coalesce(func.sum(ItemPhoto.image_bytes), 0)).filter(ItemPhoto.store == "supabase").scalar() or 0
    return dict(db=in_db.count(), db_bytes=int(db_bytes), supabase=supa.count(), supabase_bytes=int(supa_bytes) + int(items_bytes),
                items_db=items_db, items_supabase=items_supa)


def move_batch(db, limit: int = 40) -> tuple:
    """ย้ายภาพเต็มที่ยังอยู่ในฐานข้อมูลไป Supabase ทีละชุด คืน (ย้ายได้, ไม่สำเร็จ)"""
    c = cfg()
    if not c["ready"]:
        raise StoreError("ยังไม่ได้ตั้งค่า Supabase")
    moved = failed = 0
    rows = (db.query(Photo).filter(Photo.has_image.is_(True), (Photo.image_store == "db") | Photo.image_store.is_(None),
                                   Photo.status.notin_(["processing"]))
            .order_by(Photo.id).limit(limit).all())
    for p in rows:
        blob = db.get(PhotoImage, p.id)
        if blob is None:
            continue
        try:
            supa_put(photo_key(p.id), bytes(blob.data), c)
        except (StoreError, httpx.HTTPError) as e:
            failed += 1
            MOVE["error"] = str(e)[:300]
            continue
        p.image_store = "supabase"
        db.delete(blob)
        moved += 1
    items = db.query(ItemPhoto).filter(ItemPhoto.store == "db").order_by(ItemPhoto.id).limit(limit).all()
    for ip in items:
        blob = db.get(Blob, item_key(ip.id))
        if blob is None:
            continue
        try:
            supa_put(item_key(ip.id), bytes(blob.data), c)
        except (StoreError, httpx.HTTPError) as e:
            failed += 1
            MOVE["error"] = str(e)[:300]
            continue
        ip.store = "supabase"
        db.delete(blob)
        moved += 1
    db.commit()
    return moved, failed


def move_all_background():
    """ย้ายภาพเดิมทั้งหมดในเธรดแยก (หน้าเว็บไม่ต้องรอ) หยุดเองเมื่อหมดหรือเมื่อผิดพลาดติดกัน"""
    if MOVE["running"]:
        return False
    MOVE.update(running=True, moved=0, failed=0, error="", started=now(), finished=None)

    def run():
        try:
            fails = 0
            while True:
                with SessionLocal() as db:
                    m, f = move_batch(db, 40)
                MOVE["moved"] += m
                MOVE["failed"] += f
                if m == 0:
                    break
                fails = fails + 1 if f else 0
                if fails >= 3:
                    break
        except Exception as e:                       # noqa: BLE001 - รายงานบนหน้าเว็บ
            MOVE["error"] = str(e)[:300]
            logger.exception("move to supabase failed")
        finally:
            MOVE.update(running=False, finished=now())

    threading.Thread(target=run, name="blob-move", daemon=True).start()
    return True
