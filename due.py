"""ติดตามช่วงนัดฝากครรภ์ — หญิงตั้งครรภ์ที่ช่วง GA ของเกณฑ์ 5 / 8 ครั้งใกล้หมด แต่ยังไม่มีการฝากครรภ์ในช่วงนั้น

ฟังก์ชันบริสุทธิ์ ไม่แตะฐานข้อมูล · ช่วง GA ใช้ชุดเดียวกับตัวชี้วัด (metrics.GA_BUCKETS / GA_BUCKETS_8) และนับ GA ด้วย
metrics.visit_ga (pa_week ถ้ามี ไม่งั้น floor(วัน/7) จาก LMP) — ป๊อปอัพ HOSxP (anc_visit_alert) ใช้นิยามเดียวกัน

ช่วงที่ GA สัปดาห์ lo..hi เริ่มวันที่ LMP + 7×lo และสิ้นสุดวันที่ LMP + 7×(hi+1) − 1
สถานะต่อช่วง: done (มีการฝากครรภ์ในช่วง) · missed (ช่วงผ่านไปแล้วไม่มี) · current (วันนี้อยู่ในช่วงและยังไม่มี) · upcoming
"""

from datetime import timedelta

import metrics

#: (รหัส, ชื่อ, ช่วง GA) — เกณฑ์ 5 ครั้ง และ 8 ครั้ง
SCHEMES = (("5", "5 ครั้ง", metrics.GA_BUCKETS), ("8", "8 ครั้ง", metrics.GA_BUCKETS_8))

#: ตัวกรองของหน้า /due → (ชื่อ, ฟังก์ชันรับแถว)
FILTERS = {
    "soon": ("ใกล้หมดช่วง", lambda r: r["soon"]),
    "soon_noappt": ("ใกล้หมดช่วง · ยังไม่มีนัด", lambda r: r["soon"] and not r["soon_booked"]),
    "missed": ("เพิ่งพลาดช่วง", lambda r: r["just_missed"]),
    "all": ("ทั้งหมดที่กำลังตั้งครรภ์", lambda r: True),
}


def label(lo, hi):
    return f"{lo}–{hi}" if lo else f"≤{hi}"


def window_dates(lmp, lo, hi):
    """(วันแรก, วันสุดท้าย) ของช่วง GA สัปดาห์ lo..hi"""
    return lmp + timedelta(days=7 * lo), lmp + timedelta(days=7 * (hi + 1) - 1)


def ga_text(lmp, day):
    """GA ณ วัน day เป็น 'สัปดาห์+วัน' · ไม่มี LMP = None"""
    if lmp is None:
        return None
    days = (day - lmp).days
    return f"{days // 7}+{days % 7}"


def scheme(p, vs, buckets, today, soon_days):
    """สถานะของครรภ์ p ในเกณฑ์หนึ่ง (buckets) ณ วัน today · vs = การฝากครรภ์ทั้งหมดของครรภ์ (รวมที่อื่น)
    คืน {"windows": [...], "cur", "missed", "just_missed", "next_open"} — ต้องมี LMP"""
    lmp = p["lmp"]
    have = {metrics.ga_bucket(metrics.visit_ga(v, lmp), buckets) for v in vs
            if v.get("date") is None or v["date"] <= today}
    wins, cur = [], None
    for i, (lo, hi) in enumerate(buckets):
        start, end = window_dates(lmp, lo, hi)
        if i in have:
            state = "done"
        elif end < today:
            state = "missed"
        elif start <= today:
            state = "current"
        else:
            state = "upcoming"
        w = {"i": i, "lo": lo, "hi": hi, "label": label(lo, hi), "start": start, "end": end, "state": state,
             "days_left": (end - today).days if state == "current" else None,
             "days_ago": (today - end).days if state == "missed" else None}
        wins.append(w)
        if state == "current":
            cur = w
    missed = [w for w in wins if w["state"] == "missed"]
    just_missed = [w for w in missed if w["days_ago"] <= soon_days]
    # ช่วงถัดไปที่ยังทำได้: ช่วงปัจจุบันที่ยังไม่มี หรือช่วงที่ยังไม่ถึงอันแรก
    next_open = cur or next((w for w in wins if w["state"] == "upcoming"), None)
    return {"windows": wins, "cur": cur, "missed": missed, "just_missed": just_missed, "next_open": next_open,
            "achievable": not missed}


def analyze(pregs, visits, appts, today, soon_days=14):
    """แถวต่อหญิงตั้งครรภ์ที่ยังไม่คลอด ณ today (และมี LMP) พร้อมสถานะทั้งสองเกณฑ์

    appts = {hn: [วันนัด ANC ที่ยังไม่ถึง]} · soon_days = ช่วงที่เหลือไม่เกินกี่วันถือว่า "ใกล้หมด" (และพลาดไม่เกินกี่วันถือว่า "เพิ่งพลาด")
    แถว: {"p", "ga", "last_visit", "n_visits", "s5", "s8", "appts", "soon", "soon_booked", "just_missed", "days_left"}
      soon = มีช่วงปัจจุบันของเกณฑ์ใดเกณฑ์หนึ่งที่ยังไม่มีการฝากครรภ์ และเหลือ ≤ soon_days วัน
             เฉพาะเกณฑ์ที่ยังครบได้ (ยังไม่พลาดช่วงใด) — เกณฑ์ที่พลาดแล้ว การมาครั้งนี้ไม่ทำให้ครบเกณฑ์นั้น จึงไม่นับเป็น "ใกล้หมด"
      soon_booked = ทุกช่วงที่ใกล้หมดมีนัด ANC ตกอยู่ในช่วงนั้นแล้ว
      just_missed = มีช่วงที่เพิ่งสิ้นสุดภายใน soon_days วันโดยไม่มีการฝากครรภ์
      days_left = จำนวนวันที่เหลือของช่วงที่ใกล้หมดที่สุด (None ถ้าไม่ใกล้หมด)
    """
    vmap = metrics._by_anc(visits)
    rows = []
    for p in pregs:
        if not p.get("lmp") or not metrics.pregnant_on(p, today) or p.get("discharged") or p.get("death_date"):
            continue
        vs = [v for v in vmap.get(p["anc_id"], []) if v.get("date") is None or v["date"] <= today]
        dated = [v["date"] for v in vs if v.get("date")]
        mine = sorted(d for d in (appts.get(p.get("hn")) or []) if d >= today)
        st = {k: scheme(p, vs, b, today, soon_days) for k, _, b in SCHEMES}
        soon_w = [(k, s["cur"]) for k, s in st.items()
                  if s["achievable"] and s["cur"] and s["cur"]["days_left"] <= soon_days]
        booked_all = bool(soon_w) and all(any(w["start"] <= d <= w["end"] for d in mine) for _, w in soon_w)
        rows.append({
            "p": p, "ga": ga_text(p["lmp"], today), "last_visit": max(dated, default=None), "n_visits": len(vs),
            "s5": st["5"], "s8": st["8"], "appts": mine, "soon": bool(soon_w), "soon_booked": booked_all,
            "just_missed": any(s["just_missed"] for s in st.values()),
            "days_left": min((w["days_left"] for _, w in soon_w), default=None)})
    rows.sort(key=lambda r: (r["days_left"] is None, r["days_left"] if r["days_left"] is not None else 0,
                             r["p"].get("hn") or ""))
    return rows


def summary(rows):
    """จำนวนนับสำหรับการ์ดหน้า /due — ไม่มีข้อมูลรายคน"""
    out = {"open": len(rows)}
    for key, (_, test) in FILTERS.items():
        out[key] = sum(1 for r in rows if test(r))
    for k in ("5", "8"):
        s = [r["s" + k] for r in rows]
        out["missed_" + k] = sum(1 for x in s if x["missed"])            # พลาดช่วงแล้ว → ครบเกณฑ์นี้ไม่ได้แล้ว
        out["achievable_" + k] = sum(1 for x in s if x["achievable"])
    return out
