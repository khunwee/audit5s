"""ตัวเริ่มระบบบนเครื่อง Windows ที่ run.bat เรียก

- พิมพ์ [5S Vision] READY เมื่อระบบรับคำขอได้จริง (ไม่พึ่งข้อความของ uvicorn)
- ระหว่างรอ บอกเป็นระยะว่ายังโหลดอยู่ (การเปิดครั้งแรกหลังติดตั้ง Windows สแกนไฟล์ใหม่ทั้งหมด อาจใช้หลายนาที)
- ถ้าเกิน 10 นาที พิมพ์ตำแหน่งที่โปรแกรมค้างของทุกเธรด เพื่อส่งให้ผู้พัฒนาดู
"""
import faulthandler
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
_ready = threading.Event()
_t0 = time.time()


def _progress():
    for wait in (20, 40, 60, 90, 120, 180, 240, 300, 420, 600):
        if _ready.wait(max(0.0, wait - (time.time() - _t0))):
            return
        if wait < 600:
            print(f"[5S Vision] Still loading ({wait} s). The first start after installing can take a few minutes "
                  "while Windows checks the new files. Later starts take a few seconds.", flush=True)
    print("[5S Vision] Not ready after 10 minutes. Send a photo of the text below to the developer.", flush=True)
    faulthandler.dump_traceback(all_threads=True)


ON_READY = [_ready.set]          # app.main เรียกเมื่อระบบพร้อม

if __name__ == "__main__":
    threading.Thread(target=_progress, daemon=True).start()
    import uvicorn
    port = int(os.getenv("PORT", "8780"))
    print(f"[5S Vision] Python {sys.version.split()[0]}, starting web server on port {port}...", flush=True)
    uvicorn.run("app.main:app", host=os.getenv("HOST", "0.0.0.0"), port=port, use_colors=False)
