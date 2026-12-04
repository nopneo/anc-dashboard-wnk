"""ติดตามช่วงนัดฝากครรภ์ (due.py + หน้า /due) — ช่วง GA ต้องเป็นชุดเดียวกับตัวชี้วัด"""

from datetime import date, timedelta
from io import BytesIO

import pytest
from openpyxl import load_workbook

import app as appmod
import due
import metrics
import queries
import store
from test_list_auth import login

LMP = date(2026, 6, 1)
TODAY = LMP + timedelta(days=7 * 25 + 2)       # GA 25+2: ช่วง 20–25 (เกณฑ์ 5) เหลือ 4 วัน · ช่วง 21–26 (เกณฑ์ 8) เหลือ 11 วัน


def preg(i=1, lmp=LMP, **kw):
    return {"anc_id": i, "hn": f"H{i}", "age": 25, "village": "30250101",
            "register_date": (lmp or LMP) + timedelta(days=30), "lmp": lmp, "labor_date": None, "thai": True, **kw}


def visit(i, week, lmp=LMP, **kw):
    """visit วันที่อยู่ในสัปดาห์ week ของ GA · kw ใส่ ga=<pa_week ที่ HOSxP บันทึก> ได้"""
    return {"anc_id": i, "date": lmp + timedelta(days=7 * week + 1), "ga": None, "precare": False, **kw}


def one(pregs, visits=(), appts=None, today=TODAY, soon=14):
    return due.analyze(pregs, list(visits), appts or {}, today, soon)


def test_scheme_uses_the_same_ga_windows_as_the_kpi():
    assert [b for _, _, b in due.SCHEMES] == [metrics.GA_BUCKETS, metrics.GA_BUCKETS_8]


def test_window_dates_cover_whole_ga_weeks():
    assert due.window_dates(LMP, 20, 25) == (LMP + timedelta(days=140), LMP + timedelta(days=181))
    # วันสุดท้ายของช่วง = GA สัปดาห์ 25 วัน 6 ยังอยู่ในช่วง วันถัดไปเป็นสัปดาห์ 26
    assert metrics.ga_bucket((LMP + timedelta(days=181) - LMP).days // 7) == metrics.ga_bucket(25)
    assert (LMP + timedelta(days=182) - LMP).days // 7 == 26


def test_ga_text():
    assert due.ga_text(LMP, TODAY) == "25+2" and due.ga_text(None, TODAY) is None


def test_soon_when_current_window_missing_and_days_left_small():
    [r] = one([preg()], [visit(1, 10), visit(1, 15)])
    assert r["ga"] == "25+2" and r["soon"] and r["days_left"] == 4
    assert r["s5"]["cur"]["label"] == "20–25" and r["s5"]["cur"]["days_left"] == 4
    assert r["s8"]["cur"]["label"] == "21–26" and r["s8"]["cur"]["days_left"] == 11
    assert r["s5"]["achievable"] and r["s8"]["achievable"] and not r["just_missed"]


def test_not_soon_when_current_window_already_has_a_visit():
    [r] = one([preg()], [visit(1, 10), visit(1, 15), visit(1, 24)])
    # GA 24 อยู่ทั้งช่วง 20–25 (เกณฑ์ 5) และ 21–26 (เกณฑ์ 8) → ไม่ต้องตามทั้งสองเกณฑ์
    assert not r["soon"] and r["days_left"] is None and r["s5"]["cur"] is None and r["s8"]["cur"] is None
    assert r["s5"]["next_open"]["label"] == "26–31" and r["s8"]["next_open"]["label"] == "27–30"


def test_far_from_deadline_is_not_soon_but_threshold_is_configurable():
    today = LMP + timedelta(days=7 * 21)          # GA 21+0: ช่วง 20–25 เหลือ 33 วัน
    early = [visit(1, 10), visit(1, 15)]
    assert not one([preg()], early, today=today)[0]["soon"]
    assert one([preg()], early, today=today, soon=40)[0]["soon"]


def test_scheme_already_lost_is_not_soon():
    # ไม่เคยฝากครรภ์ช่วงต้นเลย → ทั้งสองเกณฑ์ครบไม่ได้แล้ว การมาครั้งนี้ไม่ช่วยตัวชี้วัด → ไม่นับ "ใกล้หมด" (แต่ยังอยู่ในรายชื่อทั้งหมด)
    [r] = one([preg()], [])
    assert not r["soon"] and not r["s5"]["achievable"] and not r["s8"]["achievable"] and r["s5"]["cur"] is not None
    # เกณฑ์ 5 พลาดช่วง 13–19 แต่เกณฑ์ 8 ยังครบได้ (ช่วง 13–20 มี visit ที่ GA 20)
    [r] = one([preg()], [visit(1, 10), visit(1, 20)])
    assert not r["s5"]["achievable"] and r["s8"]["achievable"] and r["soon"] and r["days_left"] == 11


def test_missed_window_means_criterion_unreachable_and_just_missed_is_recent():
    today = LMP + timedelta(days=7 * 26 + 3)      # GA 26+3: ช่วง 20–25 ของเกณฑ์ 5 สิ้นสุดเมื่อ 4 วันก่อน
    [r] = one([preg()], [visit(1, 10), visit(1, 15)], today=today)
    assert [w["label"] for w in r["s5"]["missed"]] == ["20–25"] and not r["s5"]["achievable"]
    assert r["s5"]["missed"][0]["days_ago"] == 4 and r["just_missed"]
    # เกณฑ์ 8: ช่วง 21–26 ยังเปิดอยู่ ยังครบได้
    assert r["s8"]["achievable"] and r["s8"]["cur"]["label"] == "21–26"
    [old] = one([preg()], [visit(1, 10), visit(1, 15)], today=today + timedelta(days=30))
    assert not old["just_missed"] and old["s5"]["missed"]      # พลาดนานแล้ว → ไม่ใช่ "เพิ่งพลาด" แต่ยังนับว่าพลาด


def test_visit_ga_prefers_pa_week_like_the_kpi():
    # วันที่ของ visit อยู่ในช่วง 20–25 แต่ HOSxP บันทึก pa_week = 18 → นับตาม pa_week (เหมือนตัวชี้วัด)
    v = visit(1, 22, ga=18)
    [r] = one([preg()], [visit(1, 10), visit(1, 15), v])
    assert r["s5"]["cur"] is not None


def test_precare_visits_count_and_future_visits_do_not():
    [r] = one([preg()], [visit(1, 10), visit(1, 15), visit(1, 23, precare=True)])
    assert r["s5"]["cur"] is None
    future = {"anc_id": 1, "date": TODAY + timedelta(days=2), "ga": None, "precare": False}
    [r] = one([preg()], [visit(1, 10), visit(1, 15), future])
    assert r["s5"]["cur"] is not None and r["n_visits"] == 2


def test_appointment_inside_window_marks_booked():
    appts = {"H1": [TODAY + timedelta(days=3)]}
    [r] = one([preg()], [visit(1, 10), visit(1, 15)], appts)
    assert r["soon"] and r["appts"] == [TODAY + timedelta(days=3)]
    # เกณฑ์ 5 ปิดในอีก 4 วัน (นัดอีก 3 วัน ทัน) · เกณฑ์ 8 เปิดถึง 11 วัน (ทัน) → นัดแล้วทุกช่วงที่ใกล้หมด
    assert r["soon_booked"]
    [late] = one([preg()], [visit(1, 10), visit(1, 15)], {"H1": [TODAY + timedelta(days=9)]})
    assert not late["soon_booked"]                  # นัดอีก 9 วัน เลยช่วง 20–25 ของเกณฑ์ 5 (4 วัน) → ยังไม่ทัน
    [past] = one([preg()], [visit(1, 10), visit(1, 15)], {"H1": [TODAY - timedelta(days=1)]})
    assert past["appts"] == [] and not past["soon_booked"]


def test_excluded_pregnancies():
    rows = one([preg(1), preg(2, labor_date=TODAY - timedelta(days=1)), preg(3, lmp=None), preg(4, discharged=True),
                preg(5, death_date=TODAY - timedelta(days=5)), preg(6, lmp=LMP - timedelta(days=400))])
    assert [r["p"]["anc_id"] for r in rows] == [1]


def test_rows_sorted_by_days_left_then_not_soon_last():
    a = preg(1)                                    # เหลือ 4 วัน
    b = preg(2, lmp=LMP - timedelta(days=5))       # ช่วงเปิดอยู่นานกว่า → เหลือมากกว่า (6 วัน)
    c = preg(3, lmp=LMP + timedelta(days=60))      # GA 16 → ไม่ใกล้หมด
    lmp_b = LMP - timedelta(days=5)
    visits = [visit(1, 10), visit(1, 15), visit(2, 10, lmp=lmp_b), visit(2, 15, lmp=lmp_b), visit(3, 5, lmp=c["lmp"])]
    rows = one([c, b, a], visits)
    assert [r["days_left"] for r in rows] == [4, 6, None]
    assert [r["p"]["anc_id"] for r in rows][-1] == 3 and rows[0]["p"]["anc_id"] == 1


def test_summary_counts_match_filters():
    rows = one([preg(1), preg(2, lmp=LMP + timedelta(days=60))], [visit(1, 10), visit(1, 15)], {"H1": [TODAY + timedelta(days=1)]})
    s = due.summary(rows)
    assert s["open"] == 2 and s["soon"] == 1 and s["soon_noappt"] == 0 and s["all"] == 2
    assert all(s[k] == sum(1 for r in rows if t(r)) for k, (_, t) in due.FILTERS.items())


# ------------------------------------------------------------------ หน้า /due

@pytest.fixture
def client(monkeypatch, tmp_path):
    m = tmp_path / "village_pcu.csv"
    m.write_text("tmbpart,tambon,moo,village,hospcode,pcu\n01,วังน้ำเขียว,1,ศาลเจ้าพ่อ,03929,รพ.สต.ทดสอบ\n",
                 encoding="utf-8")
    monkeypatch.setenv("ANC_VILLAGE_CSV", str(m))
    monkeypatch.setattr(store, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "anc.sqlite"))
    monkeypatch.setattr(store, "_ready", False)
    monkeypatch.setattr(appmod.app, "secret_key", "test-secret")
    monkeypatch.delenv("ANC_LIST_LAN_ONLY", raising=False)
    appmod._cache._data.clear()
    appmod._raw._data.clear()
    appmod.app.config["TESTING"] = True
    store.add_user("nurse1", "secret-pass", "พยาบาล 1")
    store.add_user("pcu1", "secret-pass", "รพ.สต. 1", "03929")
    today = date.today()
    lmp = today - timedelta(days=7 * 25 + 2)
    pregs = [dict(preg(1, lmp), age=19), dict(preg(2, lmp), village="99999999"),
             dict(preg(3, today - timedelta(days=70)), village="30250101")]       # GA 10 → ไม่ใกล้หมด
    visits = [{"anc_id": i, "date": lmp + timedelta(days=7 * g + 1), "ga": None, "precare": False}
              for i in (1, 2) for g in (10, 15)]
    monkeypatch.setattr(queries, "pregnancies", lambda d1, d2, cfg: list(pregs))
    monkeypatch.setattr(queries, "visits", lambda ids: list(visits))
    monkeypatch.setattr(queries, "appointments",
                        lambda hns, d1, d2, deps: {"H1": [today + timedelta(days=2)]} if deps else {})
    monkeypatch.setattr(queries, "names", lambda hns: {h: {"name": f"นางทดสอบ {h}", "addr": "1 ม.1"} for h in hns})
    return appmod.app.test_client()


def page(client, url):
    r = client.get(url)
    assert r.status_code == 200, r.status_code
    return r.get_data(as_text=True)


def test_due_requires_login(client):
    r = client.get("/due")
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    assert client.get("/due/export.xlsx").status_code == 302


def test_due_closed_when_list_disabled(client, monkeypatch):
    monkeypatch.setattr(appmod.app, "secret_key", None)
    assert client.get("/due").status_code == 404


def test_due_lists_soon_with_names_and_audits(client):
    login(client)
    r = client.get("/due")
    html = r.get_data(as_text=True)
    assert r.headers["Cache-Control"] == "no-store"
    assert html.count('class="row"') == 2 and "นางทดสอบ H1" in html and "นางทดสอบ H2" in html and "H3" not in html
    assert html.count("data-miss") == 1                       # H2 ไม่มีนัด → ไฮไลต์ · H1 มีนัดแล้ว
    assert "GA 20–25" in html and "เหลือ 4 วัน" in html and "25+2" in html
    a = store.audit()[0]
    assert a["action"] == "view_due" and "n=2" in a["detail"]


def test_due_filters(client):
    login(client)
    assert page(client, "/due?f=soon_noappt").count('class="row"') == 1
    assert page(client, "/due?f=all").count('class="row"') == 3
    assert page(client, "/due?f=missed").count('class="row"') == 0
    assert page(client, "/due?f=bogus").count('class="row"') == 2            # ค่าไม่รู้จัก → ค่าเริ่มต้น
    assert page(client, "/due?f=all&q=H3").count('class="row"') == 1


def test_pcu_user_sees_only_own_area(client):
    login(client, "pcu1")
    html = page(client, "/due?f=all&pcu=99999999")
    assert "H2" not in html and html.count('class="row"') == 2 and "H1" in html


def test_export_xlsx(client):
    login(client)
    r = client.get("/due/export.xlsx?f=soon")
    assert r.status_code == 200 and r.mimetype.endswith("spreadsheetml.sheet") and r.headers["Cache-Control"] == "no-store"
    rows = list(load_workbook(BytesIO(r.data)).worksheets[0].values)
    assert rows[0][0] == "ชื่อ-สกุล" and len(rows) == 1 + 2
    assert store.audit()[0]["action"] == "export_due"


def test_tabs_on_dashboard_only_when_list_enabled(client, monkeypatch):
    html = page(client, "/?d1=2026-01-01&d2=2026-06-30&scope=all")
    assert 'href="/due"' in html and "ใกล้หมดช่วงนัด" in html
    assert "ใกล้หมดช่วงนัด" not in page(client, "/?d1=2026-01-01&d2=2026-06-30&scope=all&print=1")
    monkeypatch.setattr(appmod.app, "secret_key", None)
    assert "ใกล้หมดช่วงนัด" not in page(client, "/?d1=2026-01-01&d2=2026-06-30&scope=all")


def test_appointment_query_skips_cancelled_and_needs_depcodes(monkeypatch):
    seen = {}

    def fake(sql, args=None):
        seen["sql"], seen["args"] = sql, args
        return [{"hn": "H1", "nextdate": date(2026, 12, 20)}]
    monkeypatch.setattr(queries, "fetch", fake)
    assert queries.appointments(["H1", None], date(2026, 12, 4), date(2027, 10, 1), ("036",)) == {"H1": [date(2026, 12, 20)]}
    assert "oapp_status_id" in seen["sql"] and "<> 4" in seen["sql"] and seen["args"]["deps"] == ("036",)
    seen.clear()
    assert queries.appointments(["H1"], date(2026, 12, 4), date(2027, 10, 1), ()) == {} and not seen
