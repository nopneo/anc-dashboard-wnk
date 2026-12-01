import time
from datetime import date

import pytest

import app as appmod
import queries

LMP = date(2025, 9, 1)


def _preg(i, age, village, labor=date(2026, 5, 1)):
    return {"anc_id": i, "hn": "HN-SECRET", "age": age, "village": village, "register_date": date(2026, 1, 10),
            "lmp": LMP, "labor_date": labor, "hct_late": 31.0 if i % 2 else 36.0, "has_dt": i % 2 == 0,
            "has_dental": True, "thai": i != 4, "labour_hospcode": "24060"}


@pytest.fixture
def client(monkeypatch, tmp_path):
    m = tmp_path / "village_pcu.csv"
    m.write_text("tmbpart,tambon,moo,village,hospcode,pcu\n01,วังน้ำเขียว,1,ศาลเจ้าพ่อ,03929,รพ.สต.ทดสอบ\n",
                 encoding="utf-8")
    monkeypatch.setenv("ANC_VILLAGE_CSV", str(m))
    monkeypatch.delenv("ANC_DATA_AUDITED", raising=False)
    appmod._cache._data.clear()
    appmod._raw._data.clear()
    appmod.app.config["TESTING"] = True
    return appmod.app.test_client()


def _patch(monkeypatch, pregs=(), visits=(), infants=(), refers=(), sti=None, hct=None, ogtt=None):
    monkeypatch.setattr(queries, "pregnancies", lambda d1, d2, cfg: list(pregs))
    monkeypatch.setattr(queries, "visits", lambda ids: list(visits))
    monkeypatch.setattr(queries, "infants", lambda d1, d2, *a: list(infants))
    monkeypatch.setattr(queries, "sti_results", lambda d1, d2, cfg: dict(sti or {}))
    monkeypatch.setattr(queries, "hct_series", lambda d1, d2, cfg: dict(hct or {}))
    monkeypatch.setattr(queries, "ogtt_results", lambda d1, d2, cfg: dict(ogtt or {}))
    monkeypatch.setattr(queries, "refers", lambda d1, d2: list(refers))
    monkeypatch.setattr(queries, "postnatal", lambda ids: [])
    monkeypatch.setattr(queries, "risk_hits", lambda d1, d2, cfg: {
        "form": {2: {"7"}}, "dx": {3: {"O30"}}, "text": {4: {"prev_preterm"}}, "body": {1: (150.0, 80.0)}})


@pytest.fixture
def fake_data(monkeypatch):
    pregs = [_preg(i, a, v) for i, (a, v) in enumerate([(14, "30250101"), (25, "30250101"), (37, "99999999"),
                                                        (18, "30250101"), (30, None), (22, "30250101")], 1)]
    visits = [{"anc_id": 1, "date": date(2026, 1, 10), "ga": 10, "precare": False}]
    infants = [{"birth_date": date(2026, 5, 1), "weight": 2300, "alive": True, "village": "30250101"}]
    refers = [{"refer_id": 1, "date": date(2026, 3, 2), "hn": "HN-SECRET", "pdx": "O149", "dx_name": "Pre-eclampsia",
               "dest": "10666", "dest_name": "รพ.มหาราชนครราชสีมา", "age": 25, "village": "30250101",
               "minutes": 70}]
    _patch(monkeypatch, pregs, visits, infants, refers,
           sti={1: {"syphilis": ("pos", "Reactive 1:8"), "hiv": ("neg", "Negative")},
                2: {"syphilis": ("neg", "Non Reactive"), "hbv": ("unclear", "-"), "amph": ("pos", "Positive")},
                3: {"amph": ("neg", "Negative"), "nipt": ("unclear", "-")}},
           hct={1: [{"date": date(2025, 11, 1), "ga": 9, "hct": 29.0}, {"date": date(2026, 3, 1), "ga": 26, "hct": 34.0}],
                2: [{"date": date(2025, 11, 1), "ga": 9, "hct": 30.0}, {"date": date(2026, 3, 1), "ga": 26, "hct": 30.5}],
                3: [{"date": date(2025, 11, 1), "ga": 9, "hct": 36.0}]})


@pytest.fixture
def empty_data(monkeypatch):
    _patch(monkeypatch)


def _html(client, url="/?d1=2026-01-01&d2=2026-06-30", **kw):
    r = client.get(url, **kw)
    assert r.status_code == 200
    return r.get_data(as_text=True)


def test_dashboard_renders_sections(client, fake_data):
    html = _html(client)
    for title in ("ANC KPI Summary", "ตัวชี้วัดคุณภาพ", "กลุ่มอายุ", "แยกตาม รพ.สต.", "Refer รายเดือน",
                  "Top 10 Refer Diagnoses", "Refer Destinations", "สรุป Refer รายเดือน", "Alert &amp; Action"):
        assert title in html, title
    assert "รพ.สต.ทดสอบ" in html and "นอกเขตอำเภอ" in html and "รพ.มหาราชนครราชสีมา" in html and "O14" in html
    assert "43 แฟ้ม" not in html                     # แหล่งข้อมูลคือ HOSxP — แสดงชื่อตาราง HOSxP
    assert "HOSxP: person_anc_service.pa_week" in html and "HOSxP: ipt_labour_infant" in html
    assert ">มี.ค. 69</td>" in html             # เดือนในตาราง refer เป็นภาษาไทย


def test_dashboard_empty_range(client, empty_data):
    html = _html(client)
    assert "—" in html and "ANC KPI Summary" in html


def test_section_failure_isolated(client, fake_data, monkeypatch):
    def boom(d1, d2):
        raise TimeoutError("db slow")
    monkeypatch.setattr(queries, "refers", boom)
    html = _html(client)
    assert "ดึงข้อมูลไม่ได้" in html and "ANC KPI Summary" in html and "db slow" not in html


def test_no_patient_identifiers(client, fake_data):
    assert "HN-SECRET" not in _html(client)
    assert "HN-SECRET" not in client.get("/api/data.json?d1=2026-01-01&d2=2026-06-30").get_data(as_text=True)


def test_banner_shown_then_hidden_in_print_and_audited(client, fake_data, monkeypatch):
    assert "audit-bar" in _html(client)
    assert "audit-bar" not in _html(client, "/?d1=2026-01-01&d2=2026-06-30&print=1")
    monkeypatch.setenv("ANC_DATA_AUDITED", "1")
    appmod._cache._data.clear()
    appmod._raw._data.clear()
    assert "audit-bar" not in _html(client)


def test_prefix_middleware(client, fake_data):
    html = _html(client, headers={"X-Forwarded-Prefix": "/anc"})
    assert 'href="/anc/static/style.css' in html


def test_bad_date_falls_back(client, fake_data):
    html = _html(client, "/?d1=2026-13-40&d2=garbage")
    assert "ANC KPI Summary" in html


def test_range_capped(client, fake_data):
    d1, d2 = appmod._range_from("2020-01-01", "2026-06-30")
    assert (d2 - d1).days == appmod.MAX_DAYS - 1


def test_healthz_503_when_db_down(client, monkeypatch):
    def down(sql, args=None):
        raise ConnectionError("x")
    monkeypatch.setattr(appmod.db, "fetch", down)
    assert client.get("/healthz").status_code == 503
    monkeypatch.setattr(appmod.db, "fetch", lambda sql, args=None: [{"1": 1}])
    assert client.get("/healthz").status_code == 200


def test_pcu_section_shows_setup_hint_without_map(client, fake_data, monkeypatch, tmp_path):
    monkeypatch.setenv("ANC_VILLAGE_CSV", str(tmp_path / "missing.csv"))
    html = _html(client)
    assert "ยังไม่ได้ตั้งค่าการจับคู่หมู่บ้าน" in html


def test_bad_pcu_map_is_section_error(client, fake_data, monkeypatch, tmp_path):
    bad = tmp_path / "bad.csv"
    bad.write_text("x,y\n", encoding="utf-8")
    monkeypatch.setenv("ANC_VILLAGE_CSV", str(bad))
    html = _html(client)
    assert "village_pcu.csv" in html and "ANC KPI Summary" in html


def test_export_disabled_returns_404(client, monkeypatch):
    monkeypatch.setattr(appmod, "EXPORT_ENABLED", False)
    assert client.get("/export.jpg").status_code == 404
    assert client.get("/export.exe").status_code == 404


def test_export_renders_print_url(client, monkeypatch):
    seen = {}

    def fake_render(fmt, url, out):
        seen["url"] = url
        open(out, "wb").write(b"JPEGDATA")
    monkeypatch.setattr(appmod.render, "render_to", fake_render)
    appmod._export_cache._data.clear()
    r = client.get("/export.jpg?d1=2026-01-01&d2=2026-01-31")
    assert r.status_code == 200 and r.data == b"JPEGDATA" and "print=1" in seen["url"]
    assert "anc_2026-01-01_2026-01-31.jpg" in r.headers["Content-Disposition"]


def test_refer_table_not_clipped_in_print(client, fake_data):
    """ไฟล์ส่งออก (?print=1) ต้องเห็นตาราง refer ครบ ไม่ใช่กรอบเลื่อน"""
    assert "scroll-y" in _html(client)
    assert "scroll-y" not in _html(client, "/?d1=2026-01-01&d2=2026-06-30&print=1")


# ---------- final review fixes ----------

def test_main_failure_shows_error_not_zeros(client, fake_data, monkeypatch):
    def boom(d1, d2, cfg):
        raise RuntimeError("Unknown column")
    monkeypatch.setattr(queries, "pregnancies", boom)
    html = _html(client)
    assert "setup_check.py" in html and "ANC KPI Summary" not in html and "Unknown column" not in html


def test_refer_failure_shows_dash_not_zero(client, fake_data, monkeypatch):
    def boom(d1, d2):
        raise TimeoutError()
    monkeypatch.setattr(queries, "refers", boom)
    html = _html(client)
    assert "ไม่มี refer ในช่วงนี้" not in html
    assert html.count("ดึงข้อมูลไม่ได้") >= 4          # ส่วน 6, 7, 8, 9
    assert '<div class="v">—</div><div class="u">ครั้ง</div>' in html


# ---------- DB_color redesign ----------

def test_thai_full_date():
    assert appmod.thai_full_date(date(2026, 10, 31)) == "วันเสาร์ที่ 31 ตุลาคม 2569"


def test_range_presets():
    p = appmod.range_presets(date(2026, 11, 15))
    assert [x["label"] for x in p] == ["เดือนนี้", "เดือนที่แล้ว", "ปีงบนี้", "ปีงบที่แล้ว"]
    assert (p[0]["d1"], p[0]["d2"]) == ("2026-11-01", "2026-11-15")
    assert (p[1]["d1"], p[1]["d2"]) == ("2026-10-01", "2026-10-31")
    assert (p[2]["d1"], p[3]["d1"], p[3]["d2"]) == ("2026-10-01", "2025-10-01", "2026-09-30")


def test_fy_options():
    o = appmod.fy_options(date(2026, 11, 15), n=3)
    assert [x["label"] for x in o] == ["ปีงบ 2570", "ปีงบ 2569", "ปีงบ 2568"]
    assert (o[0]["d1"], o[0]["d2"]) == ("2026-10-01", "2026-11-15")
    assert (o[1]["d1"], o[1]["d2"]) == ("2025-10-01", "2026-09-30")
    assert (o[2]["d1"], o[2]["d2"]) == ("2024-10-01", "2025-09-30")


def test_fy_select_on_dashboard(client, fake_data):
    html = _html(client)
    assert 'aria-label="เลือกปีงบประมาณ"' in html
    assert "ปีงบ 2569" in html


def test_active_preset_pill(client, fake_data):
    html = _html(client)                                   # 2026-01-01..2026-06-30 ไม่ตรง preset ใด
    assert html.count('class="pill on"') == 2             # ปุ่มตัวหาร + สัญชาติ "ทั้งหมด"
    p = appmod.range_presets(date.today())[2]
    html = _html(client, f"/?d1={p['d1']}&d2={p['d2']}")
    assert html.count('class="pill on"') == 3
    assert f'class="pill on" href="?d1={p["d1"]}&amp;d2={p["d2"]}&amp;scope=area">ปีงบนี้</a>' in html


def test_quick_menu_hidden_in_print(client, fake_data):
    assert "เมนูด่วน" in _html(client)
    assert "เมนูด่วน" not in _html(client, "/?d1=2026-01-01&d2=2026-06-30&print=1")


# ---------- KPI จากโฟลเดอร์ kpi ----------

def test_indicator_table_has_kpis_not_service_counts(client, fake_data):
    html = _html(client)
    table = html[html.index("ตัวชี้วัดคุณภาพ"):html.index("Refer Destinations")]
    for label in ("ดูแลหลังคลอดครบ 3 ครั้ง", "ฝากครรภ์คุณภาพ", "ยาเม็ดไอโอดีน", "คัดกรองดาวน์", "อัลตราซาวด์"):
        assert label in table, label
    for label in ("ฝากครรภ์รายใหม่รวม", "ครั้งบริการ ANC รวม", "เฉลี่ยครั้ง/เดือน"):
        assert label not in table, label            # ย้ายไปเป็นข้อมูลบริการ (การ์ดด้านบน)
    assert "ครั้งบริการ ANC" in html               # ยังอยู่บนการ์ด


def test_postnatal_rows_reach_metrics(client, fake_data, monkeypatch):
    seen = {}

    def pnc(ids):
        seen["ids"] = sorted(ids)
        return []
    monkeypatch.setattr(queries, "postnatal", pnc)
    _html(client)
    assert seen["ids"] == [1, 2, 3, 4, 5, 6]


def test_section_order(client, fake_data):
    """Top 10 Dx ต่อใต้ Refer Destinations (คอลัมน์ขวาของตัวชี้วัด) · Refer รายเดือนก่อนแยกตาม รพ.สต.
    · Alert & Action อยู่ท้ายสุด (ก่อนเมนูด่วน)"""
    html = _html(client)
    pos = lambda t: html.index(t)
    assert pos("<h3>ตัวชี้วัดคุณภาพ") < pos("<h3>Refer Destinations") < pos("<h3>Top 10 Refer Diagnoses")         < pos("<h3>Refer รายเดือน") < pos("<h3>แยกตาม รพ.สต.")
    assert pos("<h3>สรุป Refer รายเดือน") < pos("<h3>Alert &amp; Action") < pos("เมนูด่วน")


# ---------- ตัวหารในเขต ----------

def test_scope_default_is_area_with_toggle(client, fake_data):
    html = _html(client)
    assert "ตัวหาร:" in html and 'class="pill on" href="?d1=2026-01-01&amp;d2=2026-06-30&amp;scope=area"' in html
    assert 'href="?d1=2026-01-01&amp;d2=2026-06-30&amp;scope=all"' in html
    assert "ตัวหารในเขต" in html


def test_scope_all_changes_denominator(client, fake_data, monkeypatch):
    import json
    get = lambda q: json.loads(client.get("/api/data.json?d1=2026-01-01&d2=2026-06-30" + q).get_data(as_text=True))
    area, all_ = get(""), get("&scope=all")
    assert area["scope"] == "area" and all_["scope"] == "all"
    # fake_data: 6 ครรภ์คลอด · ไม่ใช่ไทย/นอกอำเภอบางราย → ตัวหารในเขตน้อยกว่า
    assert area["ind"]["dt"]["den"] < all_["ind"]["dt"]["den"] == 6
    assert area["ind"]["new"]["value"] == all_["ind"]["new"]["value"]


def test_labor_warning_on_dashboard(client, fake_data):
    html = _html(client)
    assert "บันทึกวันคลอด" in html


# ---------- ผลลัพธ์แม่และทารก ----------

def test_outcomes_panel(client, fake_data):
    html = _html(client)
    for label in ("ผลลัพธ์แม่และทารก", "ครรภ์เสี่ยง (≥ 1 จาก 27 ข้อ)", "คลอดก่อนกำหนด", "ทารกแรกเกิดขาดออกซิเจน",
                  "คลอดที่ รพ.", "มารดาเสียชีวิต", "ทารกตายคลอด", "ภาวะแทรกซ้อน"):
        assert label in html, label
    pos = lambda t: html.index(t)
    assert pos("<h3>ตัวชี้วัดคุณภาพ") < pos("<h3>ผลลัพธ์แม่และทารก") < pos("<h3>Refer รายเดือน")
    assert "ต่อ 1,000" in html


# ---------- คัดกรองครรภ์เสี่ยง 27 ข้อ ----------

def test_risk27_panel(client, fake_data):
    html = _html(client)
    for label in ("คัดกรองครรภ์เสี่ยง 27 ข้อ", "ประวัติในอดีต", "ประวัติทางสูติกรรม", "ประวัติปัจจุบัน",
                  "ประวัติโรคทางอายุรกรรมและปัจจัยเสี่ยง", "ตั้งครรภ์แฝด", "อายุ &lt; 17 ปี ณ วันกำหนดคลอด",
                  "หมู่เลือด Rh ลบ", "ผล lab", "ข้อความ HPI/PMH/FH"):
        assert label in html, label
    assert "เพิ่มเติมจากฟอร์ม HOSxP" not in html            # เอกสาร 2570 ไม่มีข้อนอก 27 ข้อ
    pos = lambda t: html.index(t)
    assert pos("<h3>ผลลัพธ์แม่และทารก") < pos("<h3>คัดกรองครรภ์เสี่ยง 27 ข้อ") < pos("<h3>Refer รายเดือน")
    # 6 รายใหม่: อายุ 14 / 37 + ติ๊กแฝด + Dx O30 (รายที่ 3 อายุ 37 ซ้ำกับอายุ) + ข้อความคลอดก่อนกำหนด → 4 ราย ไม่นับซ้ำ
    assert "4/6 รายใหม่" in html
    assert "HN-SECRET" not in html


def test_risk27_failure_shows_error_not_zeros(client, fake_data, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("down")

    monkeypatch.setattr(queries, "risk_hits", boom)
    html = _html(client)
    assert "คัดกรองครรภ์เสี่ยง 27 ข้อ" in html and "⚠" in html
    assert "4/6 รายใหม่" not in html


# ---------- ตั้งครรภ์ซ้ำในวัยรุ่น · เวลารอคอย · โรคติดเชื้อทางเพศสัมพันธ์ ----------

def test_wait_time_removed(client, fake_data):
    html = _html(client)
    assert "เวลารอคอย" not in html and "service_time" not in html


def test_teen_repeat_row_in_indicator_table(client, fake_data):
    html = _html(client)
    table = html[html.index("ตัวชี้วัดคุณภาพ"):html.index("Refer Destinations")]
    assert "ตั้งครรภ์ซ้ำในหญิงอายุ &lt; 20 ปี" in table and "≤ 12" in table


def test_sti_panel(client, fake_data):
    html = _html(client)
    sec = html[html.index("<h3>โรคติดเชื้อทางเพศสัมพันธ์"):]
    for label in ("ซิฟิลิส", "ไวรัสตับอักเสบบี", "HIV", "Amphetamine"):
        assert label in sec, label
    assert "2/6" in sec and "1/2" in sec            # ซิฟิลิส: ตรวจ 2 จาก 6 รายใหม่ · บวก 1 จาก 2 ที่ตรวจ
    assert "Reactive 1:8" not in html and "HN-SECRET" not in html    # หน้าแดชบอร์ดไม่มีผลรายคน


def test_sti_failure_isolated(client, fake_data, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("down")

    monkeypatch.setattr(queries, "sti_results", boom)
    html = _html(client)
    assert "ดึงข้อมูลไม่ได้" in html and "ตัวชี้วัดคุณภาพ" in html


def test_ogtt_panel_counts_people_without_names(client, fake_data, monkeypatch):
    monkeypatch.setattr(queries, "ogtt_results", lambda d1, d2, cfg: {
        1: {"g100": {"date": date(2026, 3, 1), "vals": [98, 190, 140, 120]}},
        2: {"g100": {"date": date(2026, 3, 1), "vals": [80, 150, 140, 120]}},
        3: {"g75": {"date": date(2026, 3, 1), "vals": [93, 185, 150]}}})
    html = _html(client)
    sec = html[html.index("<h3>ตรวจน้ำตาล OGTT"):]
    sec = sec[:sec.index("</section>")]
    assert "OGTT 100 g" in sec and "OGTT 75 g" in sec and "ผิดปกติ ≥ 2 ค่า" in sec
    assert "98" not in sec and "HN-SECRET" not in html                      # หน้าแดชบอร์ดไม่มีผลรายคน


def test_ogtt_failure_isolated(client, fake_data, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("down")

    monkeypatch.setattr(queries, "ogtt_results", boom)
    html = _html(client)
    assert "ดึงข้อมูลไม่ได้" in html and "ตัวชี้วัดคุณภาพ" in html


# ---------- ติดตามภาวะซีด ----------

def test_anemia_trend_panel(client, fake_data):
    html = _html(client)
    sec = html[html.index("<h3>ติดตามภาวะซีด"):]
    sec = sec[:sec.index("</section>")]
    for label in ("หายซีด", "ซีดไม่ดีขึ้น", "ดีขึ้นแต่ยังซีด", "ซีดใหม่", "เจาะครั้งเดียว", "ยังไม่ได้เจาะ"):
        assert label in sec, label
    assert "2/3" in sec                # ในเขต: ครรภ์ที่คลอด 3 ราย (1, 2, 6) เจาะ Hct 2 ราย · รายที่ 3 อยู่นอกเขต
    assert "29.0" not in html and "HN-SECRET" not in html


def test_anemia_trend_failure_isolated(client, fake_data, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("down")

    monkeypatch.setattr(queries, "hct_series", boom)
    html = _html(client)
    sec = html[html.index("<h3>ติดตามภาวะซีด"):]
    assert "ดึงข้อมูลไม่ได้" in sec[:sec.index("</section>")] and "ตัวชี้วัดคุณภาพ" in html


def test_amph_row_counts(client, fake_data):
    html = _html(client)
    sec = html[html.index("Amphetamine"):]
    sec = sec[:sec.index("</tr>")]
    assert "2/6" in sec and "1/2" in sec           # ตรวจ 2 จาก 6 รายใหม่ · ผลบวก 1 จาก 2 ที่ตรวจ


def test_nipt_row_counts_tested_only(client, fake_data):
    html = _html(client)
    sec = html[html.index("NIPT (คัดกรองดาวน์"):]
    sec = sec[:sec.index("</tr>")]
    assert "1/6" in sec and "–" in sec             # ได้ตรวจ 1 จาก 6 รายใหม่ · ไม่มีคอลัมน์ผลบวก


def test_fy_trend_three_fiscal_years(client, fake_data):
    y = appmod.fy_trend(date(2026, 6, 30), appmod.load_config())
    assert [x["label"] for x in y] == ["ปีงบ 2567", "ปีงบ 2568", "ปีงบ 2569"]
    assert (y[0]["d1"], y[0]["d2"], y[0]["partial"]) == ("2023-10-01", "2024-09-30", False)
    assert (y[2]["d1"], y[2]["d2"], y[2]["partial"]) == ("2025-10-01", "2026-06-30", True)
    assert set(appmod.FY_TREND_KEYS) <= set(y[0]["ind"])


def test_fy_trend_loaded_separately(client, fake_data):
    html = _html(client, "/?d1=2025-10-01&d2=2026-06-30")
    assert "แนวโน้มตัวชี้วัด 3 ปีงบประมาณ" in html and "/fy3?" in html       # หน้าหลักไม่รอข้อมูล 3 ปี
    assert "แนวโน้มตัวชี้วัด 3 ปีงบประมาณ" not in _html(client, "/?d1=2025-10-01&d2=2026-06-30&print=1")
    for _ in range(100):                                            # คำนวณเบื้องหลัง: 202 จนเสร็จ
        r = client.get("/fy3?d1=2025-10-01&d2=2026-06-30")
        if r.status_code == 200:
            break
        assert r.status_code == 202
        time.sleep(0.1)
    frag = r.get_data(as_text=True)
    assert "ปีงบ 2567" in frag and "เทียบปีก่อน" in frag and "<html" not in frag


def test_nationality_filter_on_dashboard(client, fake_data):
    rng = "?d1=2026-01-01&d2=2026-06-30"
    d = lambda q="": client.get("/api/data.json" + rng + q).get_json()
    r = d()["risk27"]
    assert (r["den"], r["den_th"], r["den_fr"]) == (6, 5, 1)
    assert d("&nat=th")["risk27"]["den"] == 5 and d("&nat=fr")["risk27"]["den"] == 1
    assert d("&nat=xx")["nat"] is None                                  # ค่าแปลก = ภาพรวม
    html = _html(client, "/" + rng + "&nat=fr")
    assert "เฉพาะต่างชาติ" in html and "nat=fr" in html
    assert "nat=" not in _html(client).split("สัญชาติ:")[0]            # ไม่เลือก = ลิงก์อื่นไม่พก nat
