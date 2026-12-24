"""ANC Dashboard — แดชบอร์ดงานฝากครรภ์ (HOSxP · นิยามตาม 43 แฟ้ม)

รันเอง:      python app.py            → http://127.0.0.1:6300/
production:  gunicorn -b 127.0.0.1:<PORT> app:app หลัง Apache (sub-path เช่น /anc/) — ห้ามเปิด 0.0.0.0
"""

import csv
import io
import ipaddress
import json
import os
import re
import secrets
import tempfile
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from functools import wraps
from io import BytesIO
from urllib.parse import urlsplit

try:
    import fcntl                      # Linux/macOS — ล็อกไฟล์ข้ามโปรเซสของ gunicorn
except ImportError:                   # Windows
    fcntl = None

from flask import (Flask, Response, abort, flash, g, redirect, render_template, request, send_file, session,
                   url_for)

import check
import db
import hosxp_auth
import login_notify
import drill
import due
import listing
import privacy
import render
import metrics
import risk27
import queries
import ogtt
import sti
import anemia
import store
from cache import TTLCache
from config import PcuMapError, load_config, load_village_pcu

_PREFIX_RE = re.compile(r"(/[A-Za-z0-9._~-]+)+/?")


class PrefixMiddleware:
    """อ่าน X-Forwarded-Prefix → SCRIPT_NAME และ X-Forwarded-Proto → url_scheme (sub-path หลัง proxy)"""

    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app

    def __call__(self, environ, start_response):
        # เชื่อ header เฉพาะจาก reverse proxy บนเครื่องเดียวกัน (TRUSTED_PROXIES) — เครื่องที่ต่อพอร์ตแอปตรงแก้ลิงก์ไม่ได้
        trusted = environ.get("REMOTE_ADDR", "") in TRUSTED_PROXIES
        prefix = environ.get("HTTP_X_FORWARDED_PREFIX", "") if trusted else ""
        # รับเฉพาะ path ภายใน เช่น /anc — กันคนส่ง header ปลอม (//evil.example) ให้ลิงก์ชี้ออกนอกเว็บ
        if prefix and _PREFIX_RE.fullmatch(prefix):
            environ["SCRIPT_NAME"] = prefix.rstrip("/")
            path = environ.get("PATH_INFO", "")
            if path.startswith(prefix):
                environ["PATH_INFO"] = path[len(prefix):] or "/"
        proto = environ.get("HTTP_X_FORWARDED_PROTO") if trusted else None
        if proto in ("http", "https"):
            environ["wsgi.url_scheme"] = proto
        return self.wsgi_app(environ, start_response)


app = Flask(__name__)
app.wsgi_app = PrefixMiddleware(app.wsgi_app)
#: กุญแจ session ของหน้ารายชื่อ — ไม่ตั้ง = ปิดหน้ารายชื่อ/login ทั้งหมด (แดชบอร์ดตัวเลขยังใช้ได้)
#: สุ่มเองไม่ได้: gunicorn หลาย worker จะได้กุญแจคนละตัว และ login หลุดทุกครั้งที่ restart
app.secret_key = os.getenv("ANC_SECRET_KEY") or None
#: ชื่อ cookie ของตัวเอง — แอปอื่นบนโดเมนเดียวกันใช้ "session" (Path=/) ถ้าซ้ำ login ที่หนึ่งจะหลุดอีกที่
app.config.update(SESSION_COOKIE_NAME="anc_session", SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=os.getenv("ANC_COOKIE_SECURE", "0") == "1",
                  PERMANENT_SESSION_LIFETIME=8 * 3600)

VERSION = "0.2.0"
DEV_CONTACT = "นายเผด็จชัย สิงหล โรงพยาบาลวังน้ำเขียว"

_HERE = os.path.dirname(os.path.abspath(__file__))
_hosp_cache = TTLCache(maxsize=1)
_cache = TTLCache(maxsize=32)
#: ข้อมูลดิบจาก HOSxP ต่อช่วงวันที่ — ใช้ร่วมกันระหว่างแดชบอร์ดกับหน้ารายชื่อ (ไม่ต้องดึงซ้ำ ~30 วินาที)
_raw = TTLCache(maxsize=24)

#: ช่วงวันที่ยาวสุดต่อครั้ง — กันการดึงหลายปีจนฐานข้อมูล HOSxP ช้าทั้งโรงพยาบาล
MAX_DAYS = int(os.getenv("ANC_MAX_DAYS", "731"))

TH_MONTHS = metrics.TH_MONTHS


def thai_date(d):
    return f"{d.day} {TH_MONTHS[d.month - 1]} {d.year + 543}" if d else "—"


TH_MONTHS_FULL = ("มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน", "กรกฎาคม", "สิงหาคม",
                  "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม")
TH_WEEKDAYS = ("จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์", "อาทิตย์")


def thai_full_date(d):
    """date(2026, 10, 31) → 'วันเสาร์ที่ 31 ตุลาคม 2569'"""
    return f"วัน{TH_WEEKDAYS[d.weekday()]}ที่ {d.day} {TH_MONTHS_FULL[d.month - 1]} {d.year + 543}"


def range_presets(today=None):
    """ปุ่มช่วงเวลาบนหัวหน้า: เดือนนี้ · เดือนที่แล้ว · ปีงบนี้ · ปีงบที่แล้ว"""
    today = today or date.today()
    m1 = today.replace(day=1)
    pm_end = m1 - timedelta(days=1)
    fy = _fy_start(today)
    out = [("เดือนนี้", m1, today), ("เดือนที่แล้ว", pm_end.replace(day=1), pm_end),
           ("ปีงบนี้", fy, today), ("ปีงบที่แล้ว", fy.replace(year=fy.year - 1), fy - timedelta(days=1))]
    return [{"label": l, "d1": a.isoformat(), "d2": b.isoformat()} for l, a, b in out]


def fy_options(today=None, n=6):
    """ตัวเลือกปีงบประมาณย้อนหลัง n ปี (ปีงบนี้สิ้นสุดที่วันนี้) สำหรับ dropdown บนหัวหน้า"""
    today = today or date.today()
    fy = _fy_start(today)
    out = []
    for i in range(n):
        a = fy.replace(year=fy.year - i)
        b = today if i == 0 else a.replace(year=a.year + 1) - timedelta(days=1)
        out.append({"label": f"ปีงบ {a.year + 544}", "d1": a.isoformat(), "d2": b.isoformat()})
    return out


@app.template_filter("th_month")
def th_month(ym):
    """'2026-03' → 'มี.ค. 69'"""
    try:
        y, m = int(ym[:4]), int(ym[5:7])
    except (TypeError, ValueError):
        return ym
    return f"{TH_MONTHS[m - 1]} {str(y + 543)[-2:]}"


def hospital_name():
    """ชื่อโรงพยาบาล: env ANC_HOSPITAL_NAME > opdconfig.hospitalname ของ HOSxP > "โรงพยาบาล" """
    env = os.getenv("ANC_HOSPITAL_NAME")
    if env:
        return env
    hit = _hosp_cache.get("n", 3600)
    if hit:
        return hit
    try:
        name = (db.fetch_one("select hospitalname from opdconfig limit 1").get("hospitalname") or "").strip()
    except Exception:
        name = ""
    name = name or "โรงพยาบาล"
    _hosp_cache.set("n", name)
    return name


@app.context_processor
def _branding():
    img = lambda n: os.path.exists(os.path.join(_HERE, "static", "img", n))
    return {
        "hospital": hospital_name(),
        "hospital_en": os.getenv("ANC_HOSPITAL_NAME_EN", ""),
        "logo_url": url_for("static", filename="img/hospital_logo.png" if img("hospital_logo.png") else "img/logo.png"),
        "hero_url": url_for("static", filename="img/hero.jpg") if img("hero.jpg") else None,
        "version": VERSION,
        "contact": os.getenv("ANC_CONTACT", "ผู้ดูแลระบบสารสนเทศของโรงพยาบาล"),
        "dev_contact": os.getenv("ANC_DEV_CONTACT", DEV_CONTACT),
        "css_v": VERSION,
    }


#: ทุกอย่างโหลดจากเว็บตัวเองเท่านั้น (ไม่มี CDN)
CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
       "script-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'self'; "
       "form-action 'self'; frame-ancestors 'self'")


@app.after_request
def _security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Content-Security-Policy", CSP)
    return resp


def _parse_date(v):
    try:
        return date.fromisoformat(v)
    except (TypeError, ValueError):
        return None


def _fy_start(today=None):
    today = today or date.today()
    return date(today.year if today.month >= 10 else today.year - 1, 10, 1)


def _range_from(d1s, d2s, default_d1=None, max_days=None):
    """(d1, d2) ที่ผ่านการตรวจแล้ว · ค่าเริ่มต้น = ต้นปีงบประมาณถึงวันนี้"""
    max_days = max_days or MAX_DAYS
    today = date.today()
    d2 = min(_parse_date(d2s) or today, today)
    d1 = min(_parse_date(d1s) or default_d1 or _fy_start(today), d2)
    if (d2 - d1).days >= max_days:
        d1 = d2 - timedelta(days=max_days - 1)
    return d1, d2


def _safe(errors, name, fn, default):
    """รันส่วนหนึ่งของหน้า ล้มแล้วส่วนอื่นยังแสดงได้ · ข้อความ error ไม่แสดงรายละเอียดจากฐานข้อมูล"""
    try:
        return fn()
    except PcuMapError as e:
        errors[name] = f"ไฟล์ village_pcu.csv ไม่ถูกต้อง: {e}"
    except Exception:
        app.logger.exception("section %s failed", name)
        errors[name] = "ดึงข้อมูลไม่ได้"
    return default


SCOPES = {"area": "ในเขต (ตาม KPI)", "all": "ทั้งหมด"}


def _memo(name, d1, d2, cfg, fn):
    key = repr((name, d1, d2, cfg))
    hit = _raw.get(key, cfg.cache_seconds)
    if hit is None:
        hit = fn()
        _raw.set(key, hit)
    return hit


def _main_data(d1, d2, cfg):
    def fetch():
        pregs = queries.pregnancies(d1, d2, cfg)
        visits = queries.visits([p["anc_id"] for p in pregs])
        infants = queries.infants(d1, d2, cfg.dead_dchstts)
        pnc = queries.postnatal([p["anc_id"] for p in pregs if p.get("labor_date")])
        return pregs, visits, infants, pnc
    return _memo("main", d1, d2, cfg, fetch)


def _risk_hits(d1, d2, cfg):
    return _memo("risk", d1, d2, cfg, lambda: queries.risk_hits(d1, d2, cfg))


def _hct(d1, d2, cfg):
    return _memo("hct", d1, d2, cfg, lambda: queries.hct_series(d1, d2, cfg))


def _sti(d1, d2, cfg):
    return _memo("sti", d1, d2, cfg, lambda: queries.sti_results(d1, d2, cfg))


def _ogtt(d1, d2, cfg):
    return _memo("ogtt", d1, d2, cfg, lambda: queries.ogtt_results(d1, d2, cfg))


def _refers(d1, d2, cfg):
    return _memo("refers", d1, d2, cfg, lambda: queries.refers(d1, d2))


def load_data(d1, d2, cfg):
    """ข้อมูลดิบทั้งหมดของช่วง (สำหรับหน้ารายชื่อ) — ส่วนไหนดึงไม่ได้ให้ล้มทั้งหน้า ไม่แสดงรายชื่อที่ขาดไป"""
    pregs, visits, infants, pnc = _main_data(d1, d2, cfg)
    return {"pregs": pregs, "visits": visits, "infants": infants, "pnc": pnc,
            "refers": metrics.select_refers(_refers(d1, d2, cfg), pregs, cfg), "risk_hits": _risk_hits(d1, d2, cfg),
            "sti": _sti(d1, d2, cfg), "hct": _hct(d1, d2, cfg), "ogtt": _ogtt(d1, d2, cfg)}


def nat_filter(nat, pregs, visits, infants, pnc):
    """nat = th (หญิงไทย) / fr (ต่างชาติ) → กรองครรภ์ และ visit / PNC ของครรภ์นั้น · ทารกตาม HN มารดา · None = ทั้งหมด"""
    if nat not in NATS:
        return pregs, visits, infants, pnc
    pregs = [p for p in pregs if bool(p.get("thai")) is (nat == "th")]
    ids, hns = {p["anc_id"] for p in pregs}, {p.get("hn") for p in pregs if p.get("hn")}
    return (pregs, [v for v in visits if v["anc_id"] in ids], [i for i in infants if i.get("hn") in hns],
            [x for x in pnc if x["anc_id"] in ids])


def nat_refers(nat, refers, pregs):
    """ส่งต่อที่เลือกจากรหัส Dx อย่างเดียวไม่มีครรภ์ให้ดูสัญชาติ → เมื่อกรองสัญชาติ เหลือเฉพาะรายที่ HN ตรงกับครรภ์ที่กรองแล้ว"""
    if nat not in NATS:
        return refers
    hns = {p.get("hn") for p in pregs}
    return [r for r in refers if r.get("hn") in hns]


FY_TREND_KEYS = ("new", "early12", "visit5", "visit8", "postnatal", "quality", "dt", "dental", "anemia", "lbw", "teen_repeat")


def fy_trend(d2, cfg, area=None, nat=None, n=3):
    """ตัวชี้วัดหลักของ n ปีงบล่าสุด (นับจากปีงบที่มี d2) เรียงเก่า→ใหม่ · ปีงบปัจจุบันนับถึง d2 (partial) · ใช้ตัวหาร/สัญชาติเดียวกับหน้า"""
    anchor = _fy_start(d2)
    out = []
    for i in range(n - 1, -1, -1):
        a = anchor.replace(year=anchor.year - i)
        full_end = a.replace(year=a.year + 1) - timedelta(days=1)
        end = min(full_end, d2)
        pregs, visits, infants, pnc = nat_filter(nat, *_main_data(a, end, cfg))
        out.append({"label": f"ปีงบ {a.year + 544}", "d1": a.isoformat(), "d2": end.isoformat(), "partial": end < full_end,
                    "ind": metrics.indicators(pregs, visits, infants, a, end, cfg, pnc=pnc, area=area)})
    return out


def build_context(d1, d2, scope="area", nat=None):
    """scope = area: ตัวหาร KPI นับหญิงไทยที่อาศัยในอำเภอหรือมาคลอดที่ รพ. (นิยามเอกสาร KPI) · all: ทุกครรภ์ในทะเบียน
    nat = th / fr: ดูเฉพาะหญิงไทย / ต่างชาติ (ไม่ระบุ = ภาพรวมทั้งหมด)"""
    cfg = load_config()
    scope = scope if scope in SCOPES else "area"
    nat = nat if nat in NATS else None
    area = (lambda p: metrics.in_area(p, cfg)) if scope == "area" else None
    key = (d1, d2, scope, nat, cfg)
    hit = _cache.get(repr(key), cfg.cache_seconds)
    if hit:
        return hit
    errors = {}

    # ดึงข้อมูลดิบทุกชุดพร้อมกัน (เดิมรอต่อกันทีละชุด) — ผลเก็บใน _memo ให้บรรทัดด้านล่างหยิบใช้ทันที
    # ชุดไหนผิดพลาดในเธรดไม่ต้องสนใจ: _safe ด้านล่างเรียกซ้ำแล้วบันทึก error ตามเดิม
    with ThreadPoolExecutor(max_workers=6) as ex:
        for f in (_main_data, _risk_hits, _sti, _hct, _ogtt, _refers):
            ex.submit(f, d1, d2, cfg)

    pregs, visits, infants, pnc = _safe(errors, "main", lambda: _main_data(d1, d2, cfg), ([], [], [], []))
    pregs, visits, infants, pnc = nat_filter(nat, pregs, visits, infants, pnc)
    ind = metrics.indicators(pregs, visits, infants, d1, d2, cfg, pnc=pnc, area=area)
    age = metrics.by_age(pregs, visits, d1, d2, cfg, area=area)

    outcome = metrics.outcomes(pregs, infants, [], d1, d2, cfg, area=area)
    new = [p for p in pregs if p.get("register_date") and d1 <= p["register_date"] <= d2]
    risk27_res = _safe(errors, "risk27", lambda: risk27.summarize(new, _risk_hits(d1, d2, cfg), cfg), None)
    sti_res = _safe(errors, "sti", lambda: sti.summarize(new, _sti(d1, d2, cfg), cfg), None)
    hct_res = _safe(errors, "hct", lambda: anemia.summarize(metrics._delivered(pregs, d1, d2, area),
                                                             _hct(d1, d2, cfg), cfg), None)
    ogtt_res = _safe(errors, "ogtt", lambda: ogtt.summarize(pregs, _ogtt(d1, d2, cfg), cfg), None)
    refer_rows = _safe(errors, "refer", lambda: nat_refers(nat, metrics.select_refers(_refers(d1, d2, cfg), pregs, cfg), pregs), [])
    refer = metrics.refer_summary(refer_rows, d1, d2, cfg.refer_dx_exclude)

    pcu_map = _safe(errors, "pcu", lambda: load_village_pcu(cfg.village_csv, cfg.chwpart, cfg.amppart), None)
    pcu = metrics.by_pcu(pregs, visits, infants, refer_rows, d1, d2, cfg, pcu_map, area=area) if pcu_map is not None else []
    unmapped = metrics.unmapped_villages(pregs, pcu_map, cfg) if pcu_map is not None else []

    ctx = {
        "d1": d1.isoformat(), "d2": d2.isoformat(), "period_label": f"{thai_date(d1)} – {thai_date(d2)}",
        "fetched_at": datetime.now().strftime("%d/%m/") + str(datetime.now().year + 543) + datetime.now().strftime(" %H:%M น."),
        "scope": scope, "scope_label": SCOPES[scope], "nat": nat, "nat_label": NATS.get(nat),
        "labor": dict(metrics.labor_completeness(pregs, d1, d2), warn_pct=cfg.labor_warn_pct),
        "ind": ind, "age": age, "tracking": metrics.tracking(pregs, visits, d2),
        "trend": metrics.monthly_trend(pregs, visits, d1, d2),
        "pcu": pcu, "pcu_missing": pcu_map is None and "pcu" not in errors,
        "unmapped": unmapped, "refer": refer,
        "outcome": outcome, "risk27": risk27_res, "risk_groups": risk27.GROUPS, "sti": sti_res, "hct": hct_res, "ogtt": ogtt_res,
        "hct_cutoff_t2": cfg.hct_cutoff_t2, "hct_improve": cfg.hct_improve,
        "alerts": metrics.alerts(ind, pcu, age, unmapped, outcome) if "main" not in errors else [],
        "errors": errors, "audited": cfg.data_audited, "cfg_targets": cfg.targets,
        "hct_cutoff": cfg.hct_cutoff, "hct_late_ga": cfg.hct_late_ga, "lbw_grams": cfg.lbw_grams,
        "postpartum_days": cfg.postpartum_days,
    }
    if not errors:
        _cache.set(repr(key), ctx)
    return ctx


# ---------------------------------------------------------------- LAN / proxy

TRUSTED_PROXIES = {x.strip() for x in os.getenv("ANC_TRUSTED_PROXIES", "127.0.0.1,::1").split(",") if x.strip()}
_CF_DEFAULT = ("173.245.48.0/20,103.21.244.0/22,103.22.200.0/22,103.31.4.0/22,141.101.64.0/18,108.162.192.0/18,"
               "190.93.240.0/20,188.114.96.0/20,197.234.240.0/22,198.41.128.0/17,162.158.0.0/15,104.16.0.0/13,"
               "104.24.0.0/14,172.64.0.0/13,131.0.72.0/22,2400:cb00::/32,2606:4700::/32,2803:f800::/32,"
               "2405:b500::/32,2405:8100::/32,2a06:98c0::/29,2c0f:f248::/32")


def _nets(spec):
    out = []
    for x in spec.split(","):
        try:
            out.append(ipaddress.ip_network(x.strip(), strict=False))
        except ValueError:
            pass
    return out


CF_NETS = _nets(os.getenv("ANC_CF_RANGES", _CF_DEFAULT))
#: เครือข่ายเพิ่มเติมที่นับเป็น "ใน รพ." (เช่น IP สาธารณะของ รพ. เมื่อเข้าผ่าน Cloudflare)
LAN_NETS = _nets(os.getenv("ANC_LAN_NETS", ""))
#: IP ภายในมาตรฐาน — ระบุเอง ไม่ใช้ ip.is_private ที่นับช่วงสาธารณะบางช่วงเป็น private ด้วย
#: (เช่น 198.18.0.0/15, 203.0.113.0/24)
PRIVATE_NETS = _nets("10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,127.0.0.0/8,::1/128,fc00::/7")


def _is_cf(ip):
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(a in n for n in CF_NETS)


def _client_ip():
    """IP ผู้ใช้: ค่าท้ายสุดของ X-Forwarded-For (Apache ต่อท้ายเอง ปลอมไม่ได้) · ผ่าน Cloudflare จริงจึงเชื่อ CF-Connecting-IP"""
    peer = request.remote_addr
    if peer not in TRUSTED_PROXIES:
        return peer
    xff = [x.strip() for x in request.headers.get("X-Forwarded-For", "").split(",") if x.strip()]
    hop = xff[-1] if xff else peer
    cf = request.headers.get("CF-Connecting-IP", "").strip()
    return cf if cf and _is_cf(hop) else hop


def _from_lan():
    """คำขอมาจากเครื่องใน รพ. หรือไม่ (แบบเดียวกับ er_dashboard) — ผ่าน Cloudflare นับเฉพาะ IP ใน ANC_LAN_NETS"""
    try:
        ip = ipaddress.ip_address((_client_ip() or "").strip())
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    if any(ip in n for n in LAN_NETS):
        return True
    if request.headers.get("CF-Connecting-IP", "").strip():
        return False
    return any(ip in n for n in PRIVATE_NETS)


def _check_allowed():
    """หน้าตรวจข้อมูลบอกโครงสร้างรหัสของ HOSxP — เปิดเฉพาะ LAN · ANC_CHECK_OPEN=1 = เปิดทุกที่"""
    return os.getenv("ANC_CHECK_OPEN", "0") == "1" or _from_lan()


@app.context_processor
def _audit_flags():
    return {"check_allowed": _check_allowed(), "hosxp_on": HOSXP_LOGIN}


# ---------------------------------------------------------------- login (หน้ารายชื่อ — แบบ mental_health_dashboard)

#: login ผิดเกินจำนวนนี้ใน LOGIN_WINDOW นาที → ปฏิเสธชั่วคราว (ตามชื่อผู้ใช้ / ตาม IP)
LOGIN_MAX_USER, LOGIN_MAX_IP, LOGIN_WINDOW = 10, 30, 15
#: ใน รพ. ใช้รหัส HOSxP เข้าได้ (ผู้ใช้ HOSxP ที่ยังไม่มีบัญชี → สร้างบัญชีทั่วไปให้ · ใช้คู่กับโหมด passkey ได้) · ANC_HOSXP_LOGIN=0 เพื่อปิด
HOSXP_LOGIN = os.getenv("ANC_HOSXP_LOGIN", "1") == "1"


PASSKEY_USER = store.PASSKEY_USER


def passkey_mode():
    """ANC_LIST_PASSKEY=1 = ใส่รหัสกลางตัวเดียว (ไม่มีชื่อผู้ใช้) · ตั้งรหัสด้วย python manage.py passkey"""
    return os.getenv("ANC_LIST_PASSKEY", "0") == "1"


def list_enabled():
    return bool(app.secret_key)


def _list_gate():
    """หน้ารายชื่อ/login: ปิดเมื่อไม่ตั้ง ANC_SECRET_KEY · เข้าได้เฉพาะเครื่องใน รพ. เป็นค่าเริ่มต้น
    (ชื่อผู้ป่วยฝากครรภ์ต้องไม่ออกอินเทอร์เน็ต) — ANC_LIST_LAN_ONLY=0 เพื่อปิดข้อจำกัดนี้เอง (ไม่แนะนำ)"""
    if not list_enabled():
        abort(404)
    if os.getenv("ANC_LIST_LAN_ONLY", "1") != "0" and not _from_lan():
        abort(403)


def _load_user():
    uid = session.get("uid") if list_enabled() else None
    g.user = store.get_user(uid) if uid else None
    return g.user


#: แจ้งเตือนการเข้าระบบเข้ากลุ่ม LINE (MOPH Notify) — ตั้งค่าที่ /notify (ปิดไว้เป็นค่าเริ่มต้น)
#: เปิดหน้าตั้งค่าได้: ผู้ดูแลของแอป (is_admin) หรือชื่อใน ANC_NOTIFY_ADMINS · เฉพาะเครื่องใน รพ.
login_notify.init(app, data_dir=store.DATA_DIR, title="ANC Dashboard",
                  current_user=lambda: (_load_user() or {}).get("username"), from_lan=lambda: _from_lan(),
                  is_admin=lambda: bool((_load_user() or {}).get("is_admin")), admins=lambda: os.getenv("ANC_NOTIFY_ADMINS", ""),
                  known_user=lambda n: n == PASSKEY_USER or store.find_user(n) is not None)


def _public_view():
    """หน้าตัวเลขรวมที่คนนอก รพ. ดู (ไม่ได้อยู่ใน LAN และไม่ได้ login) → ปัดช่วงเป็นเดือนเต็มและซ่อนช่องอ่อนไหวที่น้อยกว่า 5
    public=1 = บังคับโหมดสาธารณะ (ใช้ตอนส่งออกไฟล์ให้คนนอก เพราะ chromium เรียกหน้าเว็บจาก 127.0.0.1 ซึ่งนับเป็น LAN)"""
    if not privacy.enabled():
        return False
    if request.args.get("public") == "1":
        return True
    if _from_lan():
        return False
    return not (list_enabled() and _load_user())


def _public_range():
    """(d1, d2, public) ของหน้าตัวเลขรวม"""
    d1, d2 = _range_from(request.args.get("d1"), request.args.get("d2"))
    public = _public_view()
    if public:
        d1, d2 = privacy.month_window(d1, d2)
    return d1, d2, public


def _public_ctx(ctx):
    return privacy.public_ctx(ctx, lambda c: metrics.alerts(c["ind"], c["pcu"], c["age"], c["unmapped"], c["outcome"]))


def audit(action, detail=None):
    store.log(g.user["username"] if g.get("user") else None, action, detail, _client_ip())


def login_required(f):
    @wraps(f)
    def wrap(*a, **kw):
        _list_gate()
        if not _load_user():
            # script_root = sub-path หลัง proxy (เช่น /anc) — ไม่ใส่จะเด้งไปเว็บหลักของ รพ.
            return redirect(url_for("login", next=request.script_root + request.full_path))
        return f(*a, **kw)
    return wrap


def _csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


def _check_csrf():
    # session ใหม่ไม่มี csrf → "" == "" ผ่านได้ จึงต้องมีค่าจริงด้วย
    sent, want = request.form.get("csrf", ""), session.get("csrf", "")
    if not want or not secrets.compare_digest(sent, want):
        abort(400)


@app.context_processor
def _list_ctx():
    return {"list_on": list_enabled(), "csrf_token": _csrf_token if list_enabled() else (lambda: ""),
            "user": g.get("user"), "passkey_mode": passkey_mode()}


def _safe_next(nxt):
    """next= หลัง login: รับเฉพาะ path ในแอป · ปฏิเสธอักขระควบคุมและ \\ (เบราว์เซอร์อ่าน "/\\evil" เป็น "//evil")"""
    if "\\" in nxt or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in nxt):
        return None
    parts = urlsplit(nxt)
    if parts.scheme or parts.netloc or nxt.startswith("//"):
        return None
    return nxt if nxt.startswith(request.script_root + "/") else None


@app.route("/login", methods=["GET", "POST"])
def login():
    _list_gate()
    if request.method == "POST":
        _check_csrf()
        typed = request.form.get("username", "").strip()[:64]
        username = PASSKEY_USER if passkey_mode() and not typed else typed   # โหมด passkey ยังใช้ชื่อ/รหัส HOSxP ได้
        by_user, by_ip = store.recent_failures(username, _client_ip(), LOGIN_WINDOW)
        if by_user >= LOGIN_MAX_USER or by_ip >= LOGIN_MAX_IP:
            flash(f"ใส่รหัสผิดหลายครั้งเกินไป ลองใหม่อีก {LOGIN_WINDOW} นาที")
            return render_template("login.html"), 429
        pw = request.form.get("password", "")
        # โหมด passkey: บัญชีรายคนของแอปไม่ใช้ (ตามเดิม) — ชื่อที่พิมพ์มาใช้ได้เฉพาะรหัส HOSxP
        u, via = (None if passkey_mode() and username != PASSKEY_USER else store.check_login(username, pw)), None
        if u is None and HOSXP_LOGIN and _from_lan() and username and username != PASSKEY_USER:
            # รหัส HOSxP (ตรวจสดทุกครั้ง) · มีบัญชีแล้ว = สิทธิ์ตามบัญชี · ยังไม่มี = สร้างบัญชีทั่วไปให้ · ปิดไว้ = ไม่ให้เข้า
            row = store.find_user(username)
            name = hosxp_auth.check(username, pw, db.fetch_one) if row is None or row["active"] else None
            if name and name != PASSKEY_USER:
                u, via = store.hosxp_account(username, name)
        if u:
            session.clear()
            session.permanent = True
            session["uid"] = u["id"]
            g.user = u
            audit("login", via)
            login_notify.record("new" if via == "hosxp_new" else "ok", u["username"], _client_ip(),
                                via="passkey" if username == PASSKEY_USER else via, admin=bool(u.get("is_admin")))
            return redirect(_safe_next(request.args.get("next") or "") or url_for("dashboard"))
        store.log(username, "login_fail", ip=_client_ip())
        login_notify.record("fail", username, _client_ip())
        flash("รหัสไม่ถูกต้อง" if username == PASSKEY_USER else "ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง")
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    _list_gate()
    _check_csrf()
    if _load_user():
        audit("logout")
    session.clear()
    return redirect(url_for("dashboard"))


@app.route("/")
def dashboard():
    d1, d2, public = _public_range()
    ctx = build_context(d1, d2, request.args.get("scope", "area"), request.args.get("nat"))
    return render_template("dashboard.html", d=_public_ctx(ctx) if public else ctx, public_view=public,
                           labels=metrics.IND_LABELS, scopes=SCOPES, nats=NATS,
                           print_mode=request.args.get("print") == "1", presets=range_presets(), fy_opts=fy_options(),
                           today_label=thai_full_date(date.today()))


_fy3_pool = ThreadPoolExecutor(max_workers=1)
_fy3_jobs, _fy3_done, _fy3_lock = {}, {}, threading.Lock()


@app.route("/fy3")
def fy3_fragment():
    """ตารางแนวโน้ม 3 ปีงบ — ดึงแยกหลังหน้าหลักโหลดเสร็จ (ดึงข้อมูล 3 ปีใช้เวลานานกว่าเวลารอของ proxy)"""
    d1, d2, _ = _public_range()                                     # สาธารณะ: ปีงบปัจจุบันนับถึงสิ้นเดือน ไม่ใช่รายวัน
    cfg = load_config()
    scope = request.args.get("scope", "area")
    scope = scope if scope in SCOPES else "area"
    nat = request.args.get("nat")
    nat = nat if nat in NATS else None
    area = (lambda p: metrics.in_area(p, cfg)) if scope == "area" else None
    key = repr((d2, scope, nat, cfg))
    with _fy3_lock:
        job = _fy3_jobs.get(key)
        if job is None or (job.done() and job.exception() is not None):
            job = _fy3_jobs[key] = _fy3_pool.submit(fy_trend, d2, cfg, area, nat)
    if not job.done():
        return app.response_class("", status=202)                  # ยังคำนวณอยู่ — หน้าเว็บถามซ้ำ
    try:
        years = job.result()
    except Exception:
        app.logger.exception("section fy3 failed")
        years = None
    if years is not None and time.time() - _fy3_done.setdefault(key, time.time()) > cfg.cache_seconds:
        _fy3_jobs.pop(key, None)                                    # เกินอายุ cache — รอบหน้าคำนวณใหม่
        _fy3_done.pop(key, None)
    return render_template("fy3.html", years=years, keys=FY_TREND_KEYS, lower_better=metrics.LOWER_BETTER,
                           labels={"new": "ฝากครรภ์รายใหม่ (ราย)", **metrics.IND_LABELS})


@app.route("/api/data.json")
def api_data():
    d1, d2, public = _public_range()
    ctx = build_context(d1, d2, request.args.get("scope", "area"), request.args.get("nat"))
    if public:
        ctx = _public_ctx(ctx)
    return app.response_class(json.dumps(ctx, ensure_ascii=False, default=str),
                              mimetype="application/json")


@app.route("/check")
def check_page():
    """Data Audit — รหัสที่แอปใช้เทียบกับข้อมูลของ รพ. นี้ (ค่าเริ่มต้น 90 วันล่าสุด) · เฉพาะจำนวนนับ"""
    if not _check_allowed():
        return render_template("check.html", lan_only=True), 403
    d1, d2 = _range_from(request.args.get("d1"), request.args.get("d2"),
                         default_d1=date.today() - timedelta(days=89), max_days=366)
    cfg = load_config()
    pcu_err = None
    try:
        pcu_map = load_village_pcu(cfg.village_csv, cfg.chwpart, cfg.amppart)
    except PcuMapError as e:
        pcu_map, pcu_err = None, str(e)
    return render_template("check.html", lan_only=False, c=check.audit(d1, d2, cfg, pcu_map), cfg=cfg,
                           d1=d1.isoformat(), d2=d2.isoformat(), period=f"{thai_date(d1)} – {thai_date(d2)}",
                           pcu_err=pcu_err)


@app.route("/check/village_pcu_template.csv")
def village_pcu_template():
    """แม่แบบ village_pcu.csv (รูปแบบเดียวกับ mental_health_dashboard) จากหมู่ในอำเภอที่พบในทะเบียนฝากครรภ์ 1 ปีล่าสุด
    รวมหมู่ที่จับคู่ไว้แล้ว · คอลัมน์ pregnancies เป็นจำนวนนับ (แอปไม่อ่าน) — ไม่มีข้อมูลรายคน"""
    if not _check_allowed():
        return {"error": "เปิดได้เฉพาะในเครือข่ายโรงพยาบาล"}, 403
    cfg = load_config()
    d2 = date.today()
    try:
        pcu_map = load_village_pcu(cfg.village_csv, cfg.chwpart, cfg.amppart)
    except PcuMapError:
        pcu_map = None
    try:
        pregs = queries.pregnancies(d2 - timedelta(days=364), d2, cfg)
    except Exception:
        app.logger.exception("village template failed")
        return {"error": "ดึงข้อมูลไม่ได้ — รัน setup_check.py"}, 503
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["tmbpart", "tambon", "moo", "village", "hospcode", "pcu", "pregnancies"])
    w.writerows(check.village_template(pregs, pcu_map, cfg))
    # BOM ให้ Excel เปิดภาษาไทยได้ · load_village_pcu อ่านไฟล์ที่มี BOM ได้
    return Response("\ufeff" + buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=village_pcu_template.csv"})


# ---------------------------------------------------------------- ส่งออกไฟล์

class _RenderLock:
    """เรนเดอร์ทีละงานทั้งเครื่อง — chromium กินแรมสูง (ล็อกไฟล์ข้าม worker ของ gunicorn)"""

    def __init__(self, path):
        self._path = path
        self._thread = threading.Lock()
        self._fd = None

    def acquire(self, timeout):
        deadline = time.monotonic() + timeout
        got = self._thread.acquire(timeout=timeout) if timeout > 0 else self._thread.acquire(blocking=False)
        if not got:
            return False
        if fcntl is None:
            return True
        fd = os.open(self._path, os.O_CREAT | os.O_RDWR, 0o600)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._fd = fd
                return True
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    self._thread.release()
                    return False
                time.sleep(0.5)

    def release(self):
        if self._fd is not None:
            fd, self._fd = self._fd, None
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        self._thread.release()


_render_lock = _RenderLock(os.path.join(tempfile.gettempdir(), "anc_dashboard_render.lock"))
EXPORT_WAIT = int(os.getenv("ANC_EXPORT_WAIT", "0"))
EXPORT_CACHE_TTL = int(os.getenv("ANC_EXPORT_CACHE_TTL", "300"))
_export_cache = TTLCache(maxsize=8)
EXPORT_ENABLED = os.getenv("ANC_EXPORT", "1") != "0"
MIME = {"png": "image/png", "jpg": "image/jpeg", "pdf": "application/pdf"}


@app.context_processor
def _export_flag():
    return {"export_enabled": EXPORT_ENABLED}


@app.route("/export.<fmt>")
def export(fmt):
    """ส่งออกหน้าแดชบอร์ดเป็น PNG / JPG / PDF ด้วย chromium headless (เรียกหน้าเดิมด้วย ?print=1 — ไม่มีแถบเตือน)"""
    if fmt not in MIME or not EXPORT_ENABLED:
        return {"error": "รองรับเฉพาะ png, jpg, pdf" if EXPORT_ENABLED else "ปิดการส่งออกไฟล์"}, 404
    d1, d2, public = _public_range()
    scope = request.args.get("scope") if request.args.get("scope") in SCOPES else "area"
    nat = request.args.get("nat") if request.args.get("nat") in NATS else None
    qs = urllib.parse.urlencode({"d1": d1.isoformat(), "d2": d2.isoformat(), "scope": scope, "print": "1",
                                 **({"nat": nat} if nat else {}), **({"public": "1"} if public else {})})
    url = f"http://127.0.0.1:{os.getenv('PORT', '6300')}/?{qs}"
    name = f"anc_{d1}_{d2}{'' if scope == 'area' else '_all'}{'_' + nat if nat else ''}.{fmt}"
    cache_key = name + ("|public" if public else "")                # ไฟล์ของคนนอกต้องไม่ได้ฉบับเต็มจาก cache
    blob = _export_cache.get(cache_key, EXPORT_CACHE_TTL)
    if blob is not None:
        return send_file(BytesIO(blob), mimetype=MIME[fmt], as_attachment=True, download_name=name)
    if not _render_lock.acquire(timeout=EXPORT_WAIT):
        return ({"error": "กำลังส่งออกไฟล์ของผู้ใช้อื่นอยู่ ลองใหม่ในอีกครู่"}, 503, {"Retry-After": "30"})
    try:
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, name)
            render.render_to(fmt, url, out)
            blob = open(out, "rb").read()
        _export_cache.set(cache_key, blob)
        return send_file(BytesIO(blob), mimetype=MIME[fmt], as_attachment=True, download_name=name)
    except Exception as e:
        app.logger.exception("export failed")
        return {"error": f"ส่งออกไม่สำเร็จ: {type(e).__name__}"}, 500
    finally:
        _render_lock.release()


LIST_AGES = metrics.AGE_GROUPS + ("lt15", "15_19")
NATS = {"th": "ไทย", "fr": "ต่างชาติ"}


def _list_result():
    """อ่านตัวกรองจาก query string ตามสิทธิ์ผู้ใช้ → (ตัวกรอง, ผลของ drill, หัวตาราง, แถว) ใช้ทั้งหน้ารายชื่อและ Excel"""
    a = request.args
    d1, d2 = _range_from(a.get("d1"), a.get("d2"))
    scope = a.get("scope") if a.get("scope") in SCOPES else "area"
    pcu = a.get("pcu") if re.fullmatch(r"[0-9A-Za-z]{1,10}", a.get("pcu") or "") else None
    if g.user["hospcode"] not in ("all", ""):
        pcu = g.user["hospcode"]                       # ผู้ใช้ รพ.สต. เห็นเฉพาะเขตตัวเอง
    f = {"k": a.get("k") or "", "d1": d1, "d2": d2, "scope": scope, "pcu": pcu,
         "age": a.get("age") if a.get("age") in LIST_AGES else None,
         "nat": a.get("nat") if a.get("nat") in ("th", "fr") else None,
         "only": a.get("only") if a.get("only") in ("in", "out") else None,
         "q": (a.get("q") or "").strip()[:40] or None}
    cfg = load_config()
    try:
        pcu_map = load_village_pcu(cfg.village_csv, cfg.chwpart, cfg.amppart)
    except PcuMapError:
        pcu_map = None
    data = load_data(d1, d2, cfg)
    area = (lambda p: metrics.in_area(p, cfg)) if scope == "area" else None
    m = drill.members(f["k"], data, d1, d2, cfg, area, pcu_map, pcu=pcu, age=f["age"], nat=f["nat"])
    if m is None:
        abort(404)
    if f["k"] == "labor_due":                          # ครรภ์ที่ยังไม่ลงวันคลอด: ดึงวันที่มาตรวจหลังคลอด (Z39) ที่ รพ.นี้มาแสดงด้วย
        data = dict(data, pp=queries.postpartum_visits([x.get("hn") for x, ok in m["rows"] if not ok]))
    hns = [x.get("hn") for x, _ in m["rows"]]
    head, rows = listing.table(m, data, cfg, pcu_map, queries.names(hns))
    if f["only"]:
        rows = [r for r in rows if r["ok"] is (f["only"] == "in")]
    if f["q"]:
        rows = [r for r in rows if f["q"].lower() in r["search"].lower()]
    pcu_names = dict(metrics._pcu_order(pcu_map, cfg)) if pcu_map is not None else {}
    f["pcu_label"] = pcu_names.get(pcu, pcu) if pcu else None
    return f, m, head, rows, pcu_names


def _due_data(cfg, today):
    """ครรภ์ที่ยังไม่คลอด ณ วันนี้ + การฝากครรภ์ + นัด ANC ที่ยังไม่ถึง (แคชตาม ANC_CACHE_SECONDS เหมือนส่วนอื่น)"""
    def fetch():
        pregs = [p for p in queries.pregnancies(today, today, cfg) if p.get("lmp") and metrics.pregnant_on(p, today)]
        visits = queries.visits([p["anc_id"] for p in pregs])
        appts = queries.appointments([p.get("hn") for p in pregs], today, today + timedelta(days=metrics.MAX_PREG_DAYS),
                                     cfg.appt_depcodes)
        return pregs, visits, appts
    return _memo("due", today, today, cfg, fetch)


def _due_result():
    """ตัวกรองของหน้า /due (ตามสิทธิ์ผู้ใช้) → (ตัวกรอง, สรุป, หัวตาราง, แถว, ชื่อ รพ.สต.) ใช้ทั้งหน้าและ Excel"""
    a = request.args
    today = date.today()
    cfg = load_config()
    key = a.get("f") if a.get("f") in due.FILTERS else "soon"
    pcu = a.get("pcu") if re.fullmatch(r"[0-9A-Za-z]{1,10}", a.get("pcu") or "") else None
    if g.user["hospcode"] not in ("all", ""):
        pcu = g.user["hospcode"]                       # ผู้ใช้ รพ.สต. เห็นเฉพาะเขตตัวเอง
    f = {"f": key, "pcu": pcu, "q": (a.get("q") or "").strip()[:40] or None, "today": today}
    try:
        pcu_map = load_village_pcu(cfg.village_csv, cfg.chwpart, cfg.amppart)
    except PcuMapError:
        pcu_map = None
    pregs, visits, appts = _due_data(cfg, today)
    rows = due.analyze(pregs, visits, appts, today, cfg.due_days)
    if pcu:
        rows = [r for r in rows if drill._pcu_ok(r["p"].get("village"), pcu, pcu_map, cfg)]
    summary = due.summary(rows)                        # นับก่อนกรองด้วยตัวกรองรายการ แต่หลังกรองเขต
    rows = [r for r in rows if due.FILTERS[key][1](r)]
    head, table = listing.due_table(rows, cfg, pcu_map, queries.names([r["p"].get("hn") for r in rows]), today)
    if f["q"]:
        table = [r for r in table if f["q"].lower() in r["search"].lower()]
    pcu_names = dict(metrics._pcu_order(pcu_map, cfg)) if pcu_map is not None else {}
    f["pcu_label"] = pcu_names.get(pcu, pcu) if pcu else None
    return f, summary, head, table, pcu_names, cfg


def _audit_detail(f, n):
    return " ".join(f"{k}={v}" for k, v in (("k", f["k"]), ("d", f"{f['d1']}..{f['d2']}"), ("scope", f["scope"]),
                                            ("pcu", f["pcu"]), ("age", f["age"]), ("nat", f["nat"]), ("only", f["only"]),
                                            ("q", f["q"]), ("n", n)) if v is not None)


def _no_store(resp):
    resp.headers["Cache-Control"] = "no-store"     # มีชื่อผู้ป่วย — ห้ามแคชที่ proxy/เบราว์เซอร์
    return resp


@app.route("/list")
@login_required
def list_page():
    f, m, head, rows, pcu_names = _list_result()
    audit("view_list", _audit_detail(f, len(rows)))
    period = f"{thai_date(f['d1'])} – {thai_date(f['d2'])}"
    return _no_store(app.make_response(render_template(
        "list.html", f=f, m=m, head=head, rows=rows, period=period, scopes=SCOPES, pcu_names=pcu_names, nats=NATS,
        ages={"teen": "< 20 ปี", "repro": "20–34 ปี", "elder": "≥ 35 ปี", "lt15": "< 15 ปี", "15_19": "15–19 ปี"})))


@app.route("/list/export.xlsx")
@login_required
def list_export():
    f, m, head, rows, _ = _list_result()
    by_pcu = request.args.get("by_pcu") == "1"
    audit("export_list", _audit_detail(f, len(rows)) + (" by_pcu" if by_pcu else ""))
    meta = [("รายชื่อ", m["label"]), ("ช่วงข้อมูล", f"{thai_date(f['d1'])} – {thai_date(f['d2'])}"),
            ("ตัวหาร", SCOPES[f["scope"]]), ("รพ.สต.", f["pcu_label"] or "ทั้งหมด"),
            ("กลุ่มอายุ", f["age"] or "ทั้งหมด"), ("สัญชาติ", NATS.get(f["nat"], "ทั้งหมด")),
            ("เงื่อนไข", {"in": "เฉพาะเข้าเกณฑ์", "out": "เฉพาะไม่เข้าเกณฑ์"}.get(f["only"], "ทั้งหมด")),
            ("จำนวน", len(rows)), ("ส่งออกโดย", g.user["display"]), ("เวลา", datetime.now().strftime("%Y-%m-%d %H:%M")),
            ("หมายเหตุ", "มีข้อมูลส่วนบุคคลของผู้ป่วย — ใช้เพื่อการดูแล/ติดตามเท่านั้น ห้ามเผยแพร่")]
    buf = listing.workbook(head, rows, meta, by_pcu=by_pcu)
    name = f"anc_{f['k']}_{f['d1']}_{f['d2']}{'_' + f['pcu'] if f['pcu'] else ''}.xlsx"
    return _no_store(send_file(buf, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                               as_attachment=True, download_name=name))


@app.route("/due")
@login_required
def due_page():
    f, summary, head, rows, pcu_names, cfg = _due_result()
    audit("view_due", f"f={f['f']} pcu={f['pcu']} q={f['q']} n={len(rows)}")
    return _no_store(app.make_response(render_template(
        "due.html", f=f, summary=summary, head=head, rows=rows, pcu_names=pcu_names, filters=due.FILTERS,
        due_days=cfg.due_days, appt_on=bool(cfg.appt_depcodes), today_label=thai_full_date(f["today"]))))


@app.route("/due/export.xlsx")
@login_required
def due_export():
    f, summary, head, rows, _, cfg = _due_result()
    by_pcu = request.args.get("by_pcu") == "1"
    audit("export_due", f"f={f['f']} pcu={f['pcu']} q={f['q']} n={len(rows)}" + (" by_pcu" if by_pcu else ""))
    meta = [("รายชื่อ", f"ใกล้หมดช่วงนัดฝากครรภ์: {due.FILTERS[f['f']][0]}"), ("ณ วันที่", thai_full_date(f["today"])),
            ("เงื่อนไขใกล้หมดช่วง", f"เหลือ ≤ {cfg.due_days} วัน"), ("รพ.สต.", f["pcu_label"] or "ทั้งหมด"),
            ("จำนวน", len(rows)), ("ส่งออกโดย", g.user["display"]), ("เวลา", datetime.now().strftime("%Y-%m-%d %H:%M")),
            ("หมายเหตุ", "มีข้อมูลส่วนบุคคลของผู้ป่วย — ใช้เพื่อการดูแล/ติดตามเท่านั้น ห้ามเผยแพร่")]
    buf = listing.workbook(head, rows, meta, by_pcu=by_pcu)
    name = f"anc_due_{f['f']}_{f['today']}{'_' + f['pcu'] if f['pcu'] else ''}.xlsx"
    return _no_store(send_file(buf, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                               as_attachment=True, download_name=name))


@app.route("/healthz")
def healthz():
    try:
        db.fetch("select 1")
    except Exception:
        return {"status": "db-down"}, 503
    return {"status": "ok"}


if __name__ == "__main__":
    debug = os.getenv("FLASK_DEBUG", "0") == "1"
    app.run(host="127.0.0.1" if debug else os.getenv("ANC_HOST", "0.0.0.0"),
            port=int(os.getenv("PORT", "6300")), debug=debug)
