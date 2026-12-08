"""Dashboard เชิงลึก (รุ่น 1.11): แนวโน้ม, ใยแมงมุม S1-S5, Pareto ข้อที่ได้คะแนนต่ำ, การปิดงานแก้ไข,
ผลประเมินตัวเองเทียบกรรมการ และ Red Tag"""
from collections import defaultdict
from datetime import timedelta

from . import rules, scoring
from .db import DATA_VERSION, Action, AreaAudit, Department, Photo, RedTag, Round, SelfAudit

_cache = {}


def ranking(db, rnd: Round) -> dict:
    """อันดับของรอบ (เก็บผลไว้จนกว่าข้อมูลจะเปลี่ยน หน้า Dashboard จึงเปิดเร็วแม้มีหลายรอบ)"""
    key = (rnd.id, DATA_VERSION["n"])
    if key not in _cache:
        if len(_cache) > 64:
            _cache.clear()
        _cache[key] = scoring.round_ranking(db, rnd, with_prev=False)
    return _cache[key]


def rows_of(rk: dict) -> list:
    return rk["ranked"] + rk["unranked"]


def recent_rounds(db, n: int = 6) -> list:
    return list(reversed(db.query(Round).filter(Round.status != "planned").order_by(Round.id.desc()).limit(n).all()))


# --------------------------------------------------------------------------- a. แนวโน้มรายแผนก
def trend(db, rounds: list, dept_ids: set = None) -> dict:
    depts, table = {}, defaultdict(dict)
    for r in rounds:
        for row in rows_of(ranking(db, r)):
            d = row["dept"]
            if dept_ids is not None and d.id not in dept_ids:
                continue
            if row["avg"] is None:
                continue
            depts[d.id] = d
            table[d.id][r.id] = row["avg"]
    order = sorted(depts.values(), key=lambda d: d.name)
    series = [(d.name, [table[d.id].get(r.id) for r in rounds]) for d in order]
    factory = []
    for r in rounds:
        vals = [table[d.id][r.id] for d in order if r.id in table[d.id]]
        factory.append(round(sum(vals) / len(vals), 1) if vals else None)
    change = []
    for d in order:
        vals = [table[d.id].get(r.id) for r in rounds]
        known = [v for v in vals if v is not None]
        change.append(dict(dept=d, values=vals, first=known[0] if known else None, last=known[-1] if known else None,
                           delta=round(known[-1] - known[0], 1) if len(known) > 1 else None))
    return dict(rounds=rounds, series=series, factory=factory, rows=change)


# --------------------------------------------------------------------------- b. ใยแมงมุม S1-S5
def radar(db, rnd: Round, dept_ids: set = None) -> dict:
    rk = ranking(db, rnd)
    rubric = [c for c in rk["rubric"] if (c.get("kind") or "ai") != "sustain" or True]
    axes = [c["code"] for c in rubric]
    names = {c["code"]: c["name"] for c in rubric}
    out, sums = [], defaultdict(list)
    for row in rows_of(rk):
        if dept_ids is not None and row["dept"].id not in dept_ids:
            continue
        vals = [row["crit"].get(a) for a in axes]
        if all(v is None for v in vals):
            continue
        out.append(dict(dept=row["dept"], values=vals, avg=row["avg"],
                        weakest=min(((v, a) for v, a in zip(vals, axes) if v is not None), default=(None, None))[1]))
        for a, v in zip(axes, vals):
            if v is not None:
                sums[a].append(v)
    factory = [round(sum(sums[a]) / len(sums[a]), 1) if sums[a] else None for a in axes]
    return dict(axes=axes, names=names, depts=sorted(out, key=lambda x: x["dept"].name), factory=factory)


# --------------------------------------------------------------------------- c. Pareto ข้อที่ได้คะแนนต่ำ
def pareto(db, rounds: list, limit: int = 15) -> dict:
    """นับข้อที่ได้ 1 หรือ 2 (แบบประเมิน 4 ระดับ) หรือไม่ผ่าน (รายการตรวจแบบเดิม) ทั้งโรงงานในรอบที่เลือก"""
    hits = {}

    def add(code, text, area, dept, rid):
        e = hits.setdefault(code, dict(code=code, text=text, area=area, count=0, depts=set(), rounds=set()))
        e["count"] += 1
        e["depts"].add(dept)
        e["rounds"].add(rid)
    for r in rounds:
        rk = ranking(db, r)
        if rk["form"]:
            for row in rows_of(rk):
                for sh in (row.get("form") or {}).get("sheets", []):
                    for it in sh["items"]:
                        if it["value"] is not None and it["value"] < 2.5:
                            add(it["code"], it["text"], sh["area_type"], row["dept"].name, r.id)
        else:
            for p in db.query(Photo).filter(Photo.round_id == r.id, Photo.status == "done").all():
                for x in (p.analysis or {}).get("checks", []):
                    if x.get("status") in ("minor", "major"):
                        add(x["code"], x["text"], p.area_type, p.department.name, r.id)
    items = sorted(hits.values(), key=lambda e: (-e["count"], e["code"]))
    total = sum(e["count"] for e in items) or 1
    cum = 0
    for e in items:
        cum += e["count"]
        e["cum"] = round(cum / total * 100, 1)
        e["n_depts"] = len(e["depts"])
        e["depts"] = sorted(e["depts"])
    vital = [e for e in items if e["cum"] <= 80] or items[:1]
    return dict(items=items[:limit], total=sum(e["count"] for e in items), n_items=len(items), vital=len(vital))


# --------------------------------------------------------------------------- d. การปิดงานแก้ไข
def actions(db, rounds: list = None, today=None) -> dict:
    from . import actions as act_mod
    today = today or act_mod.today()
    q = db.query(Action)
    if rounds:
        q = q.filter(Action.round_id.in_([r.id for r in rounds]))
    rows = q.all()
    per = {}
    for a in rows:
        e = per.setdefault(a.department_id, dict(dept=a.department, total=0, done=0, open=0, overdue=0, days=[], ontime=0, due_n=0,
                                                 verified=0))
        e["total"] += 1
        if a.status == "done":
            e["done"] += 1
            if a.closed_at and a.created_at:
                e["days"].append(max(0.0, (a.closed_at - a.created_at).total_seconds() / 86400))
            if a.due_date:
                e["due_n"] += 1
                if a.closed_at and (a.closed_at + timedelta(hours=7)).date() <= a.due_date:
                    e["ontime"] += 1
            if a.verified_at:
                e["verified"] += 1
        else:
            e["open"] += 1
            if a.due_date and a.due_date < today:
                e["overdue"] += 1

    def finish(e):
        e["rate"] = round(e["done"] / e["total"] * 100, 1) if e["total"] else None
        e["avg_days"] = round(sum(e["days"]) / len(e["days"]), 1) if e["days"] else None
        e["ontime_rate"] = round(e["ontime"] / e["due_n"] * 100, 1) if e["due_n"] else None
        return e
    depts = sorted((finish(e) for e in per.values()), key=lambda e: (e["rate"] if e["rate"] is not None else -1, -e["overdue"]))
    tot = dict(total=0, done=0, open=0, overdue=0, days=[], ontime=0, due_n=0, verified=0)
    for e in per.values():
        for k in ("total", "done", "open", "overdue", "ontime", "due_n", "verified"):
            tot[k] += e[k]
        tot["days"] += e["days"]
    return dict(depts=depts, total=finish(tot))


def overdue_list(db, limit: int = 30, today=None) -> list:
    from . import actions as act_mod
    today = today or act_mod.today()
    return (db.query(Action).filter(Action.status == "open", Action.due_date.isnot(None), Action.due_date < today)
            .order_by(Action.due_date, Action.id).limit(limit).all())


# --------------------------------------------------------------------------- ประเมินตัวเองเทียบกรรมการ
def self_gap(db, rnd: Round) -> list:
    """ร้อยละของผลประเมินตัวเองเทียบกับร้อยละของผลกรรมการ (เฉพาะข้อที่มีทั้งสองฝั่ง) รายแผนก"""
    rk = ranking(db, rnd)
    selfs = defaultdict(dict)
    for x in db.query(SelfAudit).filter(SelfAudit.round_id == rnd.id, SelfAudit.submitted_at.isnot(None)).all():
        selfs[x.department_id][x.area_type] = x.scores or {}
    out = []
    for row in rows_of(rk):
        mine = selfs.get(row["dept"].id)
        if not mine:
            continue
        s_sum = c_sum = 0.0
        n = big = 0
        for sh in (row.get("form") or {}).get("sheets", []):
            sc = mine.get(sh["area_type"]) or {}
            for it in sh["items"]:
                v = sc.get(it["code"])
                if v in (1, 2, 3, 4) and it["value"] is not None:
                    s_sum, c_sum, n = s_sum + v, c_sum + it["value"], n + 1
                    big += 1 if abs(v - it["value"]) >= 2 else 0
        if n:
            out.append(dict(dept=row["dept"], self_pct=round(s_sum / (4 * n) * 100, 1), committee_pct=round(c_sum / (4 * n) * 100, 1),
                            gap=round((s_sum - c_sum) / (4 * n) * 100, 1), n=n, big=big))
    return sorted(out, key=lambda x: -abs(x["gap"]))


# --------------------------------------------------------------------------- Red Tag
def redtags(db, dept_ids: set = None, since=None) -> dict:
    from . import actions as act_mod
    q = db.query(RedTag)
    if dept_ids is not None:
        q = q.filter(RedTag.department_id.in_(dept_ids or {-1}))
    if since is not None:
        q = q.filter(RedTag.created_at >= since)
    rows = q.all()
    today = act_mod.today()
    by_dec = defaultdict(int)
    for t in rows:
        if t.decision:
            by_dec[t.decision] += 1
    return dict(total=len(rows), open=sum(1 for t in rows if t.status == "open"),
                decided=sum(1 for t in rows if t.status == "decided"), closed=sum(1 for t in rows if t.status == "closed"),
                overdue=sum(1 for t in rows if t.status == "open" and t.due_date and t.due_date < today),
                value=round(sum(t.value or 0 for t in rows if t.decision == "sell"), 2), by_decision=dict(by_dec))


def sheet_completion(db, rnd: Round, dept_id: int) -> dict:
    """ความครบของแบบตรวจในพื้นที่ของแผนก (ข้อที่กรรมการต้องให้คะแนนเอง) ใช้ในตารางตรวจไขว้"""
    photos = db.query(Photo).filter(Photo.round_id == rnd.id, Photo.department_id == dept_id).all()
    types = scoring.dept_form_types(db, rnd, dept_id, photos)
    sheets = {s.area_type: s for s in db.query(AreaAudit).filter(AreaAudit.round_id == rnd.id, AreaAudit.department_id == dept_id)}
    need = done = 0
    last = None
    for t in types:
        items = rules.form_items(rnd.checklist or [], rnd.rubric or [], t, "audit")
        sc = (sheets[t].scores or {}) if t in sheets else {}
        need += len(items)
        done += sum(1 for k in items if k["code"] in sc)
        if t in sheets and (last is None or (sheets[t].updated_at and sheets[t].updated_at > last.updated_at)):
            last = sheets[t]
    return dict(types=types, need=need, done=done, last=last,
                state="none" if not types else "done" if need and done >= need else "started" if done else "todo")


def dept_name_map(db) -> dict:
    return {d.id: d for d in db.query(Department).all()}
