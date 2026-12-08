"""กราฟแบบ SVG ที่สร้างฝั่งเซิร์ฟเวอร์ (ไม่ต้องโหลดไลบรารีจากอินเทอร์เน็ต ใช้ได้ทั้งหน้าเว็บ หน้าพิมพ์ และ PDF)"""
import math
from html import escape

PALETTE = ["#2563EB", "#DC2626", "#059669", "#D97706", "#7C3AED", "#0891B2", "#DB2777", "#65A30D",
           "#9333EA", "#EA580C", "#0F766E", "#4B5563"]
INK, MUTED, GRID = "#1D2A2F", "#6B7280", "#E5E7EB"


def color(i: int) -> str:
    return PALETTE[i % len(PALETTE)]


def _t(x, y, text, size=11, anchor="middle", fill=MUTED, weight=400, extra=""):
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" text-anchor="{anchor}" fill="{fill}" '
            f'font-weight="{weight}" {extra}>{escape(str(text))}</text>')


def _short(s, n=14):
    s = str(s)
    return s if len(s) <= n else s[:n - 1] + "…"


def line_chart(labels: list, series: list, width=760, height=300, ymin=0, ymax=100, unit="%") -> str:
    """series = [(ชื่อ, [ค่าหรือ None ต่อ label], สี)] ค่า None = ไม่มีข้อมูลในรอบนั้น (เส้นขาด)"""
    if not labels or not series:
        return ""
    left, right, top, bottom = 44, 150, 16, 46
    w, h = width - left - right, height - top - bottom
    out = [f'<svg viewBox="0 0 {width} {height}" class="chart" role="img" xmlns="http://www.w3.org/2000/svg">']
    for k in range(0, 6):
        v = ymin + (ymax - ymin) * k / 5
        y = top + h - h * k / 5
        out.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left + w}" y2="{y:.1f}" stroke="{GRID}"/>')
        out.append(_t(left - 6, y + 4, f"{v:g}", 10, "end"))
    n = len(labels)
    xs = [left + (w * i / (n - 1) if n > 1 else w / 2) for i in range(n)]
    for i, lab in enumerate(labels):
        out.append(_t(xs[i], top + h + 16, _short(lab, 12), 10))
    for si, (name, vals, col) in enumerate(series):
        col = col or color(si)
        seg = []
        for i, v in enumerate(vals):
            if v is None:
                if len(seg) > 1:
                    out.append(f'<polyline fill="none" stroke="{col}" stroke-width="2.2" points="{" ".join(seg)}"/>')
                seg = []
                continue
            y = top + h - h * (max(ymin, min(ymax, v)) - ymin) / ((ymax - ymin) or 1)
            seg.append(f"{xs[i]:.1f},{y:.1f}")
            out.append(f'<circle cx="{xs[i]:.1f}" cy="{y:.1f}" r="3.2" fill="{col}"><title>{escape(name)} {escape(str(labels[i]))}: {v:g}{unit}</title></circle>')
        if len(seg) > 1:
            out.append(f'<polyline fill="none" stroke="{col}" stroke-width="2.2" points="{" ".join(seg)}"/>')
        ly = top + 6 + si * 17
        if ly < height - 10:
            out.append(f'<rect x="{left + w + 14}" y="{ly - 8}" width="10" height="10" rx="2" fill="{col}"/>')
            out.append(_t(left + w + 30, ly + 1, _short(name, 16), 11, "start", INK))
    out.append("</svg>")
    return "".join(out)


def radar_chart(axes: list, series: list, size=260, vmax=100) -> str:
    """axes = ชื่อแกน (เช่น S1-S5), series = [(ชื่อ, [ค่า 0-100 หรือ None], สี)]"""
    if not axes:
        return ""
    cx = cy = size / 2
    r = size / 2 - 34
    n = len(axes)
    out = [f'<svg viewBox="0 0 {size} {size}" class="chart radar" role="img" xmlns="http://www.w3.org/2000/svg">']

    def pt(i, v):
        a = -math.pi / 2 + 2 * math.pi * i / n
        return cx + r * v / vmax * math.cos(a), cy + r * v / vmax * math.sin(a)
    for ring in (25, 50, 75, 100):
        pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in (pt(i, ring) for i in range(n)))
        out.append(f'<polygon points="{pts}" fill="none" stroke="{GRID}"/>')
    for i, name in enumerate(axes):
        x, y = pt(i, 100)
        out.append(f'<line x1="{cx}" y1="{cy}" x2="{x:.1f}" y2="{y:.1f}" stroke="{GRID}"/>')
        lx, ly = pt(i, 118)
        out.append(_t(lx, ly + 4, name, 11, "middle", INK, 600))
    for si, (name, vals, col) in enumerate(series):
        col = col or color(si)
        pts = [pt(i, v or 0) for i, v in enumerate(vals)]
        dash = ' stroke-dasharray="4 3"' if si > 0 else ""
        fill = col if si == 0 else "none"
        out.append(f'<polygon points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in pts)}" fill="{fill}" fill-opacity="0.18" '
                   f'stroke="{col}" stroke-width="2"{dash}><title>{escape(name)}</title></polygon>')
        if si == 0:
            for (x, y), v, ax in zip(pts, vals, axes):
                if v is not None:
                    out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2.8" fill="{col}"><title>{escape(ax)}: {v:g}%</title></circle>')
    out.append("</svg>")
    return "".join(out)


def pareto_chart(labels: list, counts: list, width=760, height=320) -> str:
    """แท่ง = จำนวนครั้ง เรียงมากไปน้อย, เส้น = ร้อยละสะสม (หลัก 80/20)"""
    if not counts:
        return ""
    left, right, top, bottom = 40, 44, 16, 64
    w, h = width - left - right, height - top - bottom
    total = sum(counts) or 1
    top_v = max(counts) or 1
    n = len(counts)
    bw = min(w / n, 90)
    out = [f'<svg viewBox="0 0 {width} {height}" class="chart" role="img" xmlns="http://www.w3.org/2000/svg">']
    step = max(1, math.ceil(top_v / 5))            # เส้นกริดเป็นจำนวนเต็มเสมอ
    top_v = step * math.ceil(top_v / step)
    for v in range(0, top_v + 1, step):
        y = top + h - h * v / top_v
        out.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left + w}" y2="{y:.1f}" stroke="{GRID}"/>')
        out.append(_t(left - 6, y + 4, v, 10, "end"))
    for k in range(0, 5):
        out.append(_t(left + w + 6, top + h - h * k / 4 + 4, f"{25 * k}%", 10, "start"))
    y80 = top + h - h * 0.8
    out.append(f'<line x1="{left}" y1="{y80:.1f}" x2="{left + w}" y2="{y80:.1f}" stroke="#F59E0B" stroke-dasharray="5 4"/>')
    cum, pts = 0, []
    for i, (lab, c) in enumerate(zip(labels, counts)):
        x = left + i * bw
        bh = h * c / top_v
        out.append(f'<rect x="{x + bw * 0.15:.1f}" y="{top + h - bh:.1f}" width="{bw * 0.7:.1f}" height="{bh:.1f}" rx="2" '
                   f'fill="{PALETTE[0]}"><title>{escape(str(lab))}: {c} ครั้ง</title></rect>')
        out.append(_t(x + bw / 2, top + h - bh - 4, c, 10, "middle", INK))
        out.append(f'<text x="{x + bw / 2:.1f}" y="{top + h + 12:.1f}" font-size="10" fill="{MUTED}" text-anchor="end" '
                   f'transform="rotate(-35 {x + bw / 2:.1f} {top + h + 12:.1f})">{escape(_short(lab, 12))}</text>')
        cum += c
        pts.append((x + bw / 2, top + h - h * cum / total))
    out.append(f'<polyline fill="none" stroke="{PALETTE[1]}" stroke-width="2" points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in pts)}"/>')
    for x, y in pts:
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2.6" fill="{PALETTE[1]}"/>')
    out.append("</svg>")
    return "".join(out)


def hbar_chart(labels: list, values: list, width=760, vmax=100, unit="%", colors: list = None, row=26) -> str:
    """แท่งแนวนอน เช่น อัตราปิดงานรายแผนก"""
    if not labels:
        return ""
    left, right = 170, 60
    height = row * len(labels) + 12
    w = width - left - right
    out = [f'<svg viewBox="0 0 {width} {height}" class="chart" role="img" xmlns="http://www.w3.org/2000/svg">']
    for i, (lab, v) in enumerate(zip(labels, values)):
        y = 6 + i * row
        out.append(_t(left - 8, y + row / 2 + 2, _short(lab, 24), 11, "end", INK))
        out.append(f'<rect x="{left}" y="{y + 4}" width="{w}" height="{row - 10}" rx="3" fill="#F3F4F6"/>')
        if v is not None:
            bw = w * max(0, min(vmax, v)) / (vmax or 1)
            col = (colors[i] if colors else None) or PALETTE[0]
            out.append(f'<rect x="{left}" y="{y + 4}" width="{bw:.1f}" height="{row - 10}" rx="3" fill="{col}"/>')
            out.append(_t(left + w + 6, y + row / 2 + 2, f"{v:g}{unit}", 11, "start", INK, 600))
        else:
            out.append(_t(left + w + 6, y + row / 2 + 2, "-", 11, "start"))
    out.append("</svg>")
    return "".join(out)
