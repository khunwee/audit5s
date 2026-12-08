"""การรวมคะแนนและจัดอันดับ

หลักที่ใช้ (ตั้งใจให้แผนกที่ส่งภาพมากไม่ได้เปรียบ และเลือกถ่ายเฉพาะมุมสวยได้ยากขึ้น)
- คะแนนของภาพ = คะแนนรวม / คะแนนเต็มของเกณฑ์ที่ประเมินได้ x 100
- คะแนนของแผนก = ค่าเฉลี่ยคะแนนของทุกภาพที่ให้คะแนนแล้วในรอบนั้น
- แผนกที่ภาพยังไม่ถึงจำนวนขั้นต่ำของรอบ จะยังไม่ถูกจัดอันดับ
- คะแนนเท่ากัน: แผนกที่ภาพคะแนนต่ำสุดสูงกว่า (สม่ำเสมอกว่า) อยู่ก่อน

รอบที่ใช้แบบประเมิน 4 ระดับของโรงงาน (form_stats) คิดคะแนนของแผนกตามสูตรในแบบประเมิน:
- ข้อที่ AI ประเมินจากภาพ: ใช้ค่าเฉลี่ยระดับของข้อนั้นจากทุกภาพที่นับคะแนนของประเภทพื้นที่นั้น
- ข้อที่กรรมการประเมินในพื้นที่: ใช้ระดับในแบบตรวจในพื้นที่ของแผนกในรอบนั้น
- คะแนน = ผลรวมระดับของทุกข้อ / (4 x จำนวนข้อที่มีผล) x 100 (ครบ 15 ข้อ = คะแนนที่ได้ / 60 x 100)
"""
from collections import defaultdict

from . import rules
from .db import AreaAudit, Department, Photo, Round


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 2) if xs else None


def superseded(photos: list) -> set:
    """เลขที่ภาพที่มีภาพหลังแก้ไขซึ่งให้คะแนนแล้ว (ภาพเก่าของจุดเดียวกันไม่นำมาเฉลี่ย)"""
    return {p.after_of for p in photos if p.after_of and p.status == "done" and p.percent is not None}


def dept_stats(photos: list, rubric: list, replace: bool = True, verified_only: bool = False,
               required: dict = None) -> dict:
    """สถิติของแผนกในหนึ่งรอบ

    verified_only  นับคะแนนเฉพาะภาพที่หัวหน้าหรือกรรมการยืนยันแล้ว
    required       {เลขที่จุดตรวจ: ชื่อ} ของจุดตรวจบังคับของแผนก ใช้บอกว่ายังขาดจุดใด
    """
    old = superseded(photos) if replace else set()
    done = [p for p in photos if p.status == "done" and p.percent is not None and p.id not in old]
    scored = [p for p in done if p.verified_at is not None] if verified_only else done
    crit = {}
    for c in rubric:
        vals = []
        for p in scored:
            for item in (p.analysis or {}).get("criteria", []):
                if item.get("code") == c["code"] and not item.get("na") and item.get("max"):
                    vals.append(item["score"] / item["max"] * 100)
        crit[c["code"]] = _mean(vals)
    pcts = [p.percent for p in scored]
    required = required or {}
    covered = {p.area_id for p in scored if p.area_id}
    missing = [name for aid, name in required.items() if aid not in covered]
    unverified = sum(1 for p in done if p.verified_at is None)
    return dict(total=len(photos), scored=len(scored),
                waiting=sum(1 for p in photos if p.status in ("pending", "processing")),
                rejected=sum(1 for p in photos if p.status == "rejected"),
                errors=sum(1 for p in photos if p.status == "error"),
                overridden=sum(1 for p in scored if p.overridden), replaced=len(old),
                review=sum(1 for p in scored if p.review_flag),
                unverified=unverified, verified=len(done) - unverified,
                areas_required=len(required), areas_covered=len(required) - len(missing), missing=missing,
                avg=_mean(pcts), low=min(pcts) if pcts else None, high=max(pcts) if pcts else None,
                crit=crit, _scored=scored)


def form_stats(scored: list, sheets: dict, checklist: list, rubric: list, types: list, meta: dict = None) -> dict:
    """คะแนนของแผนกตามแบบประเมิน 4 ระดับ

    scored  ภาพที่นับคะแนนของแผนก, sheets {ประเภทพื้นที่: AreaAudit}, types ประเภทพื้นที่ที่แผนกต้องถูกประเมิน
    meta    {ประเภทพื้นที่: เกณฑ์สถานะของแบบนั้น} จาก forms.round_meta (ว่าง = เกณฑ์กลาง)
    ข้อจากภาพใช้ค่าเฉลี่ยของ AI ถ้ากรรมการไม่ได้ให้คะแนนข้อนั้นเอง (คะแนนของกรรมการแทนค่าของ AI)
    คืน avg (คะแนนตามสูตร), crit {หมวด: %}, sheets [รายละเอียดต่อประเภทพื้นที่ พร้อมตารางสรุปรายหมวด], sheet_missing
    """
    from . import forms as forms_mod
    meta = meta or {}
    names = {c["code"]: c.get("name", c["code"]) for c in rubric}
    got_all = max_all = 0.0
    cat_got, cat_max = defaultdict(float), defaultdict(float)
    out, missing = [], 0
    for t in types:
        items = rules.form_items(checklist, rubric, t)
        if not items:
            continue
        sheet = sheets.get(t)
        marks = (sheet.scores or {}) if sheet else {}
        m = meta.get(t)
        rows, got, full = [], 0.0, 0.0
        for k in items:
            src = k.get("source") or "photo"
            v = marks.get(k["code"])
            ai_value, n = None, 0
            if src != "audit":
                pts = [x["points"] for p in scored if p.area_type == t
                       for x in (p.analysis or {}).get("checks", []) if x.get("code") == k["code"] and x.get("status") != "na"]
                ai_value, n = (round(sum(pts) / len(pts), 2), len(pts)) if pts else (None, 0)
            if v in (1, 2, 3, 4):
                value, by = float(v), "committee"
            elif src == "audit":
                value, by = None, ""
                missing += 1
            else:
                value, by = ai_value, ("ai" if ai_value is not None else "")
            rows.append(dict(code=k["code"], text=k["text"], crit=k["crit"], source=src, value=value, n=n,
                             ai_value=ai_value, by=by, levels=k.get("levels") or [],
                             note=((sheet.notes or {}).get(k["code"], "") if sheet else "")))
            if value is not None:
                got, full = got + value, full + rules_max(k)
                cat_got[k["crit"]] += value
                cat_max[k["crit"]] += rules_max(k)
        cats = []
        for code in dict.fromkeys(r["crit"] for r in rows):
            rs = [r for r in rows if r["crit"] == code]
            g = sum(r["value"] for r in rs if r["value"] is not None)
            mx = sum(4.0 for r in rs if r["value"] is not None)
            done = all(r["value"] is not None for r in rs)
            pct = round(g / mx * 100, 2) if mx else None
            cats.append(dict(code=code, name=names.get(code, code), n=len(rs), full=4.0 * len(rs), got=round(g, 2), pct=pct,
                             done=done, level=forms_mod.status_level(pct, m) if done else "",
                             status=forms_mod.status_label(pct, m) if done and pct is not None
                             else (m or {}).get("pending_label", "รอประเมิน")))
        pct = round(got / full * 100, 2) if full else None
        done = all(r["value"] is not None for r in rows)
        got_all, max_all = got_all + got, max_all + full
        out.append(dict(area_type=t, items=rows, got=round(got, 2), max=round(full, 2), sheet=sheet, meta=m, cats=cats,
                        full=round(sum(rules_max(k) for k in items), 2), pct=pct, done=done,
                        status=forms_mod.status_label(pct, m), level=forms_mod.status_level(pct, m),
                        bands=forms_mod.bands_text(m),
                        audit_missing=sum(1 for r in rows if r["source"] == "audit" and r["value"] is None)))
    crit = {c["code"]: (round(cat_got[c["code"]] / cat_max[c["code"]] * 100, 2) if cat_max.get(c["code"]) else None)
            for c in rubric}
    n_items = sum(len(x["items"]) for x in out)
    n_scored = sum(1 for x in out for r in x["items"] if r["value"] is not None)
    avg = round(got_all / max_all * 100, 2) if max_all else None
    cm = forms_mod.combined_meta([x["meta"] for x in out]) if out and all(x["meta"] for x in out) else None
    return dict(avg=avg, got=round(got_all, 2), max=round(max_all, 2),
                crit=crit, sheets=out, sheet_missing=missing, n_items=n_items, n_scored=n_scored,
                full=round(sum(x["full"] for x in out), 2), status=forms_mod.status_label(avg, cm),
                level=forms_mod.status_level(avg, cm), bands=forms_mod.bands_text(cm))


def rules_max(k: dict) -> float:
    return 4.0 if rules.is_scale4(k) else float(k.get("points") or 0)


def dept_form_types(db, rnd: Round, dept_id: int, photos: list) -> list:
    """ประเภทพื้นที่ที่แผนกนี้ต้องถูกประเมินในรอบนี้: จากจุดตรวจของแผนก ภาพที่ส่ง และแบบตรวจในพื้นที่ที่กรรมการเปิดไว้"""
    from .db import AuditArea, Department
    types = []
    d = db.get(Department, dept_id)
    by_key = {}
    for k in rnd.checklist or []:
        if k.get("form") and rules.is_scale4(k):
            by_key.setdefault(k["form"], (k.get("types") or [""])[0])
    # แบบประเมินที่ผูกกับแผนก ใช้กับรอบที่สร้างตั้งแต่รุ่น 1.10 (มีสำเนาเกณฑ์) รอบเดิมไม่ถูกเพิ่มแบบย้อนหลัง
    for key in (d.form_keys if d is not None and d.form_keys and getattr(rnd, "form_meta", None) else []):
        if key in by_key:
            types.append(by_key[key])
    for a in (db.query(AuditArea).filter(AuditArea.department_id == dept_id, AuditArea.active.is_(True))
              .order_by(AuditArea.sort_order, AuditArea.id).all()):
        types.append(a.area_type or "")
    types += [p.area_type for p in photos if p.status != "rejected"]
    types += [s.area_type for s in db.query(AreaAudit).filter(AreaAudit.round_id == rnd.id, AreaAudit.department_id == dept_id).all()]
    seen, out = set(), []
    for t in types:
        if t and t not in seen and rules.form_items(rnd.checklist or [], rnd.rubric or [], t):
            seen.add(t)
            out.append(t)
    return out


def round_ranking(db, rnd: Round, with_prev: bool = True) -> dict:
    from . import settings_store
    from .db import AuditArea
    cfg = settings_store.load()
    replace = bool(cfg.get("after_replaces", True))
    verified_only, need_cover = bool(cfg.get("verify_required")), bool(cfg.get("require_coverage"))
    required = defaultdict(dict)
    for a in (db.query(AuditArea).filter(AuditArea.active.is_(True), AuditArea.required.is_(True))
              .order_by(AuditArea.sort_order, AuditArea.id).all()):
        required[a.department_id][a.id] = a.name
    rubric = list(rnd.rubric or [])
    photos = db.query(Photo).filter(Photo.round_id == rnd.id).all()
    by = defaultdict(list)
    for p in photos:
        by[p.department_id].append(p)
    depts = {d.id: d for d in db.query(Department).all()}
    form = rules.is_form(rnd.checklist)
    from . import forms as forms_mod
    meta = forms_mod.round_meta(rnd) if form else {}
    need_sheet = form and bool(cfg.get("require_sheet"))
    sheets = defaultdict(dict)
    if form:
        for s in db.query(AreaAudit).filter(AreaAudit.round_id == rnd.id).all():
            sheets[s.department_id][s.area_type] = s
    rows = []
    for did, d in depts.items():
        if not d.active and did not in by and did not in sheets:
            continue
        st = dept_stats(by.get(did, []), rubric, replace, verified_only, required.get(did))
        if form:
            # แบบประเมิน: คะแนนของแผนกตามสูตรของแบบประเมิน (รวมข้อที่กรรมการประเมินในพื้นที่)
            mine = by.get(did, [])
            fs = form_stats(st.pop("_scored"), sheets.get(did, {}), rnd.checklist or [], rubric,
                            dept_form_types(db, rnd, did, mine), meta)
            st.update(avg=fs["avg"], crit=fs["crit"], form=fs, sheet_missing=fs["sheet_missing"])
        else:
            st.pop("_scored", None)
            st["sheet_missing"] = 0
        st.update(dept=d, rank=None, delta=None,
                  qualified=(st["scored"] >= max(1, rnd.min_photos) and st["avg"] is not None
                             and not (need_cover and st["missing"]) and not (need_sheet and st["sheet_missing"])))
        rows.append(st)
    ranked = sorted([r for r in rows if r["qualified"]],
                    key=lambda r: (-r["avg"], -(r["low"] or 0), r["dept"].name))
    for i, r in enumerate(ranked):
        same = i > 0 and ranked[i - 1]["avg"] == r["avg"] and ranked[i - 1]["low"] == r["low"]
        r["rank"] = ranked[i - 1]["rank"] if same else i + 1
    # อันดับภายในกลุ่มของแผนก (เช่น ผลิต สนับสนุน สำนักงาน) ใช้กติกาเดียวกับอันดับรวม
    last = {}
    for r in ranked:
        g = (r["dept"].group_name or "").strip()
        n, prev_row = last.get(g, (0, None))
        same = prev_row is not None and prev_row["avg"] == r["avg"] and prev_row["low"] == r["low"]
        r["group"], r["group_rank"] = g, (prev_row["group_rank"] if same else n + 1)
        last[g] = (n + 1, r)
    for r in rows:
        r.setdefault("group", (r["dept"].group_name or "").strip())
        r.setdefault("group_rank", None)
    prev = None
    if with_prev:
        prev = db.query(Round).filter(Round.id < rnd.id, Round.status != "planned").order_by(Round.id.desc()).first()
        if prev:
            old = {r["dept"].id: r["avg"] for r in round_ranking(db, prev, with_prev=False)["ranked"]}
            for r in ranked:
                if old.get(r["dept"].id) is not None:
                    r["delta"] = round(r["avg"] - old[r["dept"].id], 2)
    unranked = sorted([r for r in rows if not r["qualified"] and (r["total"] > 0 or r.get("form", {}).get("got"))],
                      key=lambda r: r["dept"].name)
    idle = sorted([r for r in rows if r["total"] == 0 and r not in unranked], key=lambda r: r["dept"].name)
    groups = sorted({r["group"] for r in rows if r["group"]})
    full = round(sum(c["max"] for c in rubric), 2)
    return dict(ranked=ranked, unranked=unranked, idle=idle, rubric=rubric, prev=prev, groups=groups,
                verify_required=verified_only, require_coverage=need_cover, form=form, require_sheet=need_sheet,
                has_areas=any(required.values()),
                photo_count=len(photos),
                full_score=full)


def find_row(ranking: dict, dept_id: int):
    for group in ("ranked", "unranked", "idle"):
        for r in ranking[group]:
            if r["dept"].id == dept_id:
                return r
    return None


def dashboard(db, rnd: Round) -> dict:
    """ภาพรวมของรอบ: สถานะสี คะแนนรายหมวดทั้งโรงงาน ข้อที่ไม่ผ่านบ่อย (Pareto) ข้อที่พบซ้ำจากรอบก่อน และงานแก้ไขค้าง"""
    from . import actions as act_mod, settings_store
    from .db import Action
    from .web import band
    rk = round_ranking(db, rnd)
    rows = rk["ranked"] + rk["unranked"]
    bands = {"good": 0, "mid": 0, "low": 0}
    for r in rk["ranked"]:
        bands[band(r["avg"])] += 1
    photos = db.query(Photo).filter(Photo.round_id == rnd.id, Photo.status == "done").all()
    old = superseded(photos) if settings_store.load().get("after_replaces", True) else set()
    photos = [p for p in photos if p.id not in old and p.percent is not None]
    cats = {}
    for c in rk["rubric"]:
        vals = [i["score"] / i["max"] * 100 for p in photos for i in (p.analysis or {}).get("criteria", [])
                if i.get("code") == c["code"] and not i.get("na") and i.get("max")]
        cats[c["code"]] = _mean(vals)
    pareto, repeats = {}, []
    for p in photos:
        for x in (p.analysis or {}).get("checks", []):
            if x.get("status") in ("minor", "major"):
                e = pareto.setdefault(x["code"], dict(code=x["code"], text=x["text"], minor=0, major=0, areas=set()))
                e[x["status"]] += 1
                e["areas"].add(p.area_name)
                if x.get("repeat"):
                    repeats.append(dict(dept=p.department.name, area=p.area_name, text=x["text"], photo=p))
    top = sorted(pareto.values(), key=lambda e: (-(e["minor"] + e["major"]), -e["major"], e["code"]))[:10]
    for e in top:
        e["count"], e["areas"] = e["minor"] + e["major"], len(e["areas"])
    open_acts = db.query(Action).filter(Action.status == "open").all()
    by_dept = defaultdict(lambda: dict(open=0, overdue=0))
    for a in open_acts:
        by_dept[a.department_id]["open"] += 1
        if act_mod.is_overdue(a):
            by_dept[a.department_id]["overdue"] += 1
    return dict(ranking=rk, rows=rows, bands=bands, cats=cats, pareto=top, repeats=repeats[:20],
                n_photos=len(photos), checklist=(rnd.mode or "level") == "checklist",
                actions=dict(open=len(open_acts), overdue=sum(1 for a in open_acts if act_mod.is_overdue(a))),
                act_by_dept=dict(by_dept), max_count=max([e["count"] for e in top] or [1]))


def ai_quality(db, round_id: int = 0) -> dict:
    """เทียบสิ่งที่ AI เสนอกับสิ่งที่คนยืนยัน ในภาพที่ยืนยันแล้วของโหมดรายการตรวจ

    false_alarm = AI ว่าไม่ผ่าน คนว่าผ่าน / miss = AI ว่าผ่าน คนว่าไม่ผ่าน / severity = ไม่ผ่านทั้งคู่แต่ระดับต่างกัน
    """
    q = db.query(Photo).filter(Photo.status == "done", Photo.verified_at.isnot(None))
    if round_id:
        q = q.filter(Photo.round_id == round_id)
    per, total = {}, dict(n=0, agree=0, false_alarm=0, miss=0, severity=0, visibility=0)
    n_photos = 0
    for p in q.all():
        a = p.analysis or {}
        if a.get("mode") != "checklist":
            continue
        n_photos += 1
        for x in a.get("checks", []):
            ai_status, final = x.get("ai_status", x.get("status")), x.get("status")
            if ai_status is None:
                continue
            e = per.setdefault(x["code"], dict(code=x["code"], text=x["text"], n=0, agree=0, false_alarm=0, miss=0,
                                               severity=0, visibility=0))
            ng_ai, ng_h = ai_status in ("minor", "major"), final in ("minor", "major")
            kind = ("agree" if ai_status == final else "visibility" if "na" in (ai_status, final)
                    else "false_alarm" if ng_ai and not ng_h else "miss" if ng_h and not ng_ai else "severity")
            for target in (e, total):
                target["n"] += 1
                target[kind] += 1
    rows = sorted(per.values(), key=lambda e: (e["agree"] / e["n"] if e["n"] else 1, e["code"]))
    for e in rows + [total]:
        e["pct"] = round(e["agree"] / e["n"] * 100, 1) if e["n"] else None
    return dict(rows=rows, total=total, photos=n_photos)
