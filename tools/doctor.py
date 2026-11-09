"""ตรวจหาสาเหตุเมื่อ run.bat เปิดระบบไม่ขึ้น: พิมพ์ทีละขั้นพร้อมเวลาที่ใช้ ขั้นที่ค้างหรือ FAIL คือสาเหตุ

ใช้: doctor.bat (หรือ .venv\\Scripts\\python tools\\doctor.py)
"""
import os
import socket
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["DISABLE_WORKER"] = "1"
ok_all = True


def step(name, fn):
    global ok_all
    print(f"[....] {name}", flush=True)
    t = time.time()
    try:
        info = fn()
        print(f"[ OK ] {name} ({time.time() - t:.1f} s){': ' + str(info) if info else ''}", flush=True)
        return True
    except Exception as e:
        ok_all = False
        print(f"[FAIL] {name} ({time.time() - t:.1f} s): {type(e).__name__}: {e}", flush=True)
        traceback.print_exc(limit=3)
        return False


print(f"5S Vision doctor  |  Python {sys.version.split()[0]}  |  {sys.executable}")
print(f"Folder: {ROOT}")
url = os.getenv("DATABASE_URL", "").strip()
print("DATABASE_URL: " + ("SET -> " + url.split("@")[-1].split("?")[0] if url else "not set (uses SQLite in data folder)"))
print(f"Port 8780: {'IN USE by another program' if socket.socket().connect_ex(('127.0.0.1', 8780)) == 0 else 'free'}")
print()

step("write test in data folder", lambda: (ROOT / "data").mkdir(exist_ok=True) or (ROOT / "data" / ".doctor").write_text("ok") or "writable")
for mod in ["fastapi", "uvicorn", "sqlalchemy", "jinja2", "PIL", "httpx", "itsdangerous", "docx", "multipart"]:
    step(f"import {mod}", lambda m=mod: __import__(m) and None)
if url:
    host = url.split("@")[-1].split("/")[0].split(":")[0]
    step(f"network to {host}:5432", lambda: socket.create_connection((host, 5432), timeout=10).close())
    if not (ROOT / "use-env-db.txt").exists():           # เหมือน run.bat: ทดสอบกับฐานข้อมูลในเครื่อง ไม่แตะฐานข้อมูลจริง
        os.environ.pop("DATABASE_URL")
        print("       run.bat ignores DATABASE_URL (no use-env-db.txt), so the next steps use the local SQLite database")
step("import app (database setup runs here)", lambda: __import__("app.main") and None)
step("open /healthz", lambda: __import__("fastapi.testclient", fromlist=["TestClient"]).TestClient(
    sys.modules["app.main"].app).get("/healthz").text)
print()
print("ALL OK: the program itself works. Run run.bat again and wait for 'Application startup complete'." if ok_all
      else "Some steps FAILED. Send a screenshot of this window.")
