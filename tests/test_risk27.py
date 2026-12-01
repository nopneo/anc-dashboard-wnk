import re

import risk27
from config import Config, load_config

CFG = Config()


def preg(i, age=25, **kw):
    return {"anc_id": i, "age": age, **kw}


def hits(form=None, dx=None, text=None, body=None, bp=None, lab=None, hct1=None):
    return {"form": form or {}, "dx": dx or {}, "text": text or {}, "body": body or {}, "bp": bp or {},
            "lab": lab or {}, "hct1": hct1 or {}}


def item(res, key):
    return next(x for x in res["items"] if x["key"] == key)


def test_there_are_27_items_in_four_groups_numbered_like_the_2570_sheet():
    assert len(risk27.ITEMS) == 28                                   # 27 ข้อ โดยข้อ 13 แตกเป็น 13.1 / 13.2
    assert len({i["num"] for i in risk27.ITEMS}) == 27
    assert [i["no"] for i in risk27.ITEMS if i["num"] in (12, 13, 14)] == ["12", "13.1", "13.2", "14"]
    assert [g for g, _ in risk27.GROUPS] == ["past", "obstetric", "current", "medical"]
    assert {i["group"] for i in risk27.ITEMS} == {g for g, _ in risk27.GROUPS}
    sizes = [sum(1 for i in risk27.ITEMS if i["group"] == g) for g, _ in risk27.GROUPS]
    assert sizes == [4, 6, 9, 9]                                    # ข้อ 1–4 · 5–10 · 11–18 · 19–27
    assert [i["num"] for i in risk27.ITEMS if i["key"] in ("gravida5", "age_lt17", "anemia", "other")] == [5, 11, 19, 27]
    assert risk27.EXTRAS == ()                                       # ไม่มีข้อนอกเหนือจาก 27 ข้อของเอกสาร


def test_age_is_taken_at_the_due_date_not_from_the_form():
    young, old, mid = preg(1, 16), preg(2, 36), preg(3, 25)
    res = risk27.summarize([young, old, mid], hits(form={3: {"8", "9"}}), CFG)
    # ฟอร์มติ๊ก "อายุ<17" และ ">35" ให้รายอายุ 25 แต่ไม่นับ — ใช้อายุจริงเท่านั้น
    assert item(res, "age_lt17")["n"] == 1
    assert item(res, "age_ge35")["n"] == 1
    # อายุ ณ วันกำหนดคลอด (age_edd) มาก่อนอายุ ณ วันฝากครรภ์: 16 → ครบ 17 ก่อน EDC ไม่นับ · 34 → ครบ 35 ก่อน EDC นับ
    res = risk27.summarize([preg(1, 16, age_edd=17), preg(2, 34, age_edd=35)], hits(), CFG)
    assert (item(res, "age_lt17")["n"], item(res, "age_ge35")["n"]) == (0, 1)


def test_gravida_five_or_more_needs_a_recorded_pregnancy_number():
    res = risk27.summarize([preg(1, gravida=5), preg(2, gravida=4), preg(3, gravida=None), preg(4, gravida=0)], hits(), CFG)
    g = item(res, "gravida5")
    assert g["n"] == 1 and g["known"] == 2                          # 0 / ว่าง = ไม่ได้บันทึก ไม่นับในฐาน


def test_bmi_bands_follow_the_2570_sheet():
    # BMI = kg / (cm/100)^2 ด้วย ส่วนสูง 160: 40→15.6 · 55→21.5 · 60→23.4 · 76→29.7 · 77→30.1 · 102→39.8 · 104→40.6
    body = {i: (160, w) for i, w in enumerate((40, 55, 60, 76, 77, 102, 104), 1)}
    res = risk27.summarize([preg(i) for i in body], hits(body=body), CFG)

    def got(key):
        return {i for i in body if risk27.item_sources(next(it for it in risk27.ITEMS if it["key"] == key),
                                                       preg(i), hits(body=body), CFG)[0]}
    assert got("bmi_low") == {1}                                     # 13.1: < 18.5
    assert got("bmi_over") == {3, 4}                                 # 13.2: 23–29.9
    assert got("bmi_obese") == {5, 6}                                # 30–40
    assert got("bmi_morbid") == {7}                                  # > 40
    assert item(res, "bmi_low")["n"] == 1 and item(res, "bmi_over")["n"] == 2 and item(res, "bmi_morbid")["n"] == 1


def test_bmi_needs_height_and_weight_and_ignores_implausible_values():
    body = {1: (None, None), 2: (16, 900), 3: (160, 60)}
    res = risk27.summarize([preg(i) for i in body], hits(body=body), CFG)
    assert item(res, "bmi_low")["known"] == 1 and item(res, "bmi_over")["known"] == 1


def test_blood_pressure_must_exceed_both_140_and_90():
    # ต้องเกินทั้งตัวบน (> 140) และตัวล่าง (> 90) · ค่าพอดี หรือเกินแค่ตัวเดียว ไม่นับ
    bp = {1: (141, 91), 2: (150, 90), 3: (140, 95), 4: (120, 91), 5: (139, 89), 6: (None, None), 7: (400, 20), 8: (160, None)}
    res = risk27.summarize([preg(i) for i in range(1, 9)], hits(bp=bp), CFG)
    b = item(res, "bp_high")
    assert b["n"] == 1 and b["known"] == 5                           # มีครบสองค่าที่เป็นไปได้ 1–5 · 400/20 และตัวเดียวถือว่าไม่ทราบ
    assert risk27.item_sources(next(it for it in risk27.ITEMS if it["key"] == "bp_high"), preg(1), hits(bp=bp), CFG)[0] == {"C"}


def test_anemia_from_first_hct_or_low_hb_lab():
    h = hits(hct1={1: 32.9, 2: 33.0, 3: 40.0}, lab={"hb_low": {4}})
    res = risk27.summarize([preg(i) for i in (1, 2, 3, 4)], h, CFG)
    a = item(res, "anemia")
    assert a["n"] == 2 and a["by_source"] == {"C": 1, "L": 1}
    assert a["known"] == 3


def test_rh_negative_from_form_or_lab_or_text():
    h = hits(form={1: {"10"}}, lab={"rh_neg": {2}}, text={3: {"rh_neg"}})
    res = risk27.summarize([preg(1), preg(2), preg(3), preg(4)], h, CFG)
    rh = item(res, "rh_neg")
    assert rh["n"] == 3 and rh["by_source"] == {"F": 1, "L": 1, "T": 1}
    assert rh["sources"] == ["F", "L", "D", "T"]


def test_form_items_map_into_the_new_27_items():
    form = {1: {"1"}, 2: {"3"}, 3: {"4"}, 4: {"5"}, 5: {"2"}, 6: {"12"}, 7: {"6"}, 8: {"14"}, 9: {"17"},
            10: {"15"}, 11: {"16"}, 12: {"18"}}
    res = risk27.summarize([preg(i) for i in form], hits(form=form), CFG)
    expected = {"fetal_death": 1, "prev_bw": 2, "pih_family": 1, "abortion": 1, "uterus_cervix": 1, "prev_cs": 1,
                "dm_ht": 1, "substance": 1, "kidney": 1, "heart": 1, "other": 1}
    assert {k: item(res, k)["n"] for k in expected} == expected      # prev_bw นับครรภ์ละครั้ง แม้ติ๊ก 3 หรือ 4 ต่างราย = 2 ราย
    assert res["any"]["num"] == 12


def test_sources_are_combined_without_double_counting():
    h = hits(form={1: {"7"}, 2: {"7"}}, dx={1: {"O30", "O301"}, 3: {"O30"}}, text={1: {"twin"}})
    res = risk27.summarize([preg(1), preg(2), preg(3)], h, CFG)
    twin = item(res, "twin")
    assert twin["n"] == 3
    assert twin["by_source"] == {"F": 2, "D": 2, "T": 1}


def test_dx_matches_three_or_four_character_codes():
    res = risk27.summarize([preg(1), preg(2)], hits(dx={1: {"O342"}, 2: {"O34"}}), CFG)
    assert item(res, "prev_cs")["n"] == 1    # O34 เฉยๆ ไม่ใช่ O34.2 (แผลเป็นที่มดลูก)


def test_groups_and_any_count_each_pregnancy_once():
    h = hits(form={1: {"7", "1"}}, text={1: {"prev_preterm"}, 2: {"prev_preterm"}})
    res = risk27.summarize([preg(1), preg(2), preg(3)], h, CFG)
    assert res["any"]["num"] == 2 and res["any"]["den"] == 3
    cur = next(g for g in res["groups"] if g["key"] == "current")
    assert cur["num"] == 1                                            # แฝด (ข้อ 18)
    assert next(g for g in res["groups"] if g["key"] == "obstetric")["num"] == 2
    assert next(g for g in res["groups"] if g["key"] == "past")["num"] == 1


def test_vaginal_bleeding_form_item_is_no_longer_counted():
    res = risk27.summarize([preg(1)], hits(form={1: {"11"}}), CFG)
    assert res["any"]["num"] == 0 and res["extras"] == []


def test_top_lists_only_items_found_most_first():
    h = hits(text={1: {"prev_preterm"}, 2: {"prev_preterm"}, 3: {"twin"}})
    res = risk27.summarize([preg(1), preg(2), preg(3)], h, CFG)
    assert [t["key"] for t in res["top"]] == ["prev_preterm", "twin"]


def test_empty_input():
    res = risk27.summarize([], hits(), CFG)
    assert res["any"]["num"] == 0 and res["any"]["pct"] is None


def test_every_text_pattern_compiles_and_has_defaults():
    keys = {it["key"] for it in risk27.ITEMS}
    assert set(risk27.DEFAULT_TEXT) <= keys and set(risk27.DEFAULT_DX) <= keys
    for pat in risk27.DEFAULT_TEXT.values():
        re.compile(pat, re.I)
    assert load_config({}).risk_text == risk27.DEFAULT_TEXT
    assert {risk27.text_field(k) for k in keys} <= set(risk27.TEXT_FIELDS)


def test_text_field_per_item():
    assert risk27.text_field("dm_ht") == "pmh"                       # โรคประจำตัว: PMH เท่านั้น
    assert risk27.text_field("prev_preterm") == "all"                # ประวัติอดีต: HPI + PMH + FH
    assert risk27.text_field("gdm_family") == "pf"                   # ไม่เอา HPI ("ตรวจเบาหวาน")
    assert risk27.text_field("substance") == "all"


def test_family_diabetes_text_and_negation_wording():
    rx = re.compile(risk27.DEFAULT_TEXT["gdm_family"], re.I)
    assert rx.search("มารดาเป็นเบาหวาน") and rx.search("เคยเป็น GDM ท้องแรก")
    rx = re.compile(risk27.DEFAULT_TEXT["substance"], re.I)
    assert rx.search("สามีสูบบุหรี่") and rx.search("ดื่มสุราเป็นครั้งคราว") and not rx.search("แพ้ยา")


def test_lab_names_picked_from_lab_items():
    labs = [("2", "Rh-Typing"), ("346", "Rh-Typing (Anti-D)"), ("383", "Rheumatoid factor (RF)"), ("37", "Hemoglobin (HGB)"),
            ("124", "Hb A0"), ("123", "Hb E"), ("271", "HbA1C"), ("355", "HBs Ag")]
    assert risk27.pick_labs(labs) == {"rh": ("2", "346"), "hb": ("37",)}


def test_rh_negative_wording():
    for yes in ("Negative", "NEG", "Rh-", "RH -", "-", "ลบ"):
        assert risk27.is_rh_neg(yes), yes
    for no in ("Positive", "+VE", "RH +", "RH+", "", None, "Rh+ve"):
        assert not risk27.is_rh_neg(no), no


def test_env_overrides_for_dx_and_text_and_thresholds():
    cfg = load_config({"ANC_RISK_DX_TWIN": "O30,O31", "ANC_RISK_TEXT_TWIN": "twin|แฝด3", "ANC_RISK_AGE_LOW": "18",
                       "ANC_RISK_BMI_OBESE": "32", "ANC_RISK_SBP": "150", "ANC_RISK_GRAVIDA": "4",
                       "ANC_RISK_HCT": "30", "ANC_RISK_HB": "10", "ANC_RISK_RH_LABS": "2,346"})
    assert cfg.risk_dx["twin"] == ("O30", "O31")
    assert cfg.risk_text["twin"] == "twin|แฝด3"
    assert (cfg.risk_age_low, cfg.risk_bmi_obese, cfg.risk_sbp, cfg.risk_gravida) == (18, 32, 150, 4)
    assert (cfg.risk_hct, cfg.risk_hb, cfg.risk_labs["rh"], cfg.risk_labs["hb"]) == (30, 10, ("2", "346"), ())
    assert cfg.risk_dx["dm_ht"] == risk27.DEFAULT_DX["dm_ht"]
    d = Config()
    assert (d.risk_bmi_low, d.risk_bmi_over, d.risk_bmi_obese, d.risk_bmi_morbid) == (18.5, 23, 30, 40)
    assert (d.risk_sbp, d.risk_dbp, d.risk_gravida, d.risk_hct, d.risk_hb) == (140, 90, 5, 33, 11)


def test_split_thai_and_foreign():
    pregs = [dict(preg(1, 16), thai=True), dict(preg(2, 16), thai=False), dict(preg(3, 25), thai=True),
             dict(preg(4, 36), thai=False)]
    res = risk27.summarize(pregs, hits(form={4: {"7"}}), CFG)
    assert (res["den"], res["den_th"], res["den_fr"]) == (4, 2, 2)
    young = item(res, "age_lt17")
    assert (young["n"], young["n_th"], young["n_fr"]) == (2, 1, 1) and young["pct_th"] == 50.0
    twin = item(res, "twin")
    assert (twin["n_th"], twin["n_fr"]) == (0, 1)
    assert (res["any"]["num"], res["any"]["num_th"], res["any"]["num_fr"]) == (3, 1, 2)
    g = next(x for x in res["groups"] if x["key"] == "current")
    assert g["num"] == g["num_th"] + g["num_fr"]
