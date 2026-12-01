"""คัดกรองภาวะครรภ์เสี่ยง 27 ข้อ ตามสมุดบันทึกสุขภาพแม่และเด็ก (สมุดสีชมพู) ฉบับปรับปรุง 2570 — โค้ดล้วน ไม่แตะฐานข้อมูล

ฟอร์มคัดกรองใน HOSxP (person_anc_classifying_item) มีแค่ 18 ข้อ จึงรวมหลายแหล่งต่อข้อ:
  F = ฟอร์มคัดกรอง HOSxP (ติ๊ก 'Y')           C = คำนวณ (อายุ ณ วันกำหนดคลอด · ครรภ์ที่ · BMI · ความดัน · Hct แรก)
  L = ผล lab (Rh-Typing · Hb) / ช่อง Rh ใน patient   D = Dx ICD-10 (OPD/IPD)
  T = ข้อความ HPI/PMH/FH ใน opdscreen (ประมาณการ ตัดประโยคปฏิเสธออกก่อน)
ข้อที่ไม่มีแหล่งข้อมูลเลยจะไม่ถูกนับ (ไม่ใช่ 0 โดยปริยาย — ดูช่อง known / sources)
ผลเป็นจำนวนนับเท่านั้น ไม่มีข้อมูลรายคน
"""

import re
from collections import Counter

GROUPS = (("past", "ประวัติในอดีต"), ("obstetric", "ประวัติทางสูติกรรม"), ("current", "ประวัติปัจจุบัน"),
          ("medical", "ประวัติโรคทางอายุรกรรมและปัจจัยเสี่ยง"))

#: (key, กลุ่ม, ชื่อ, ข้อของฟอร์ม HOSxP, คำนวณ?) — เรียงตามข้อ 1–27 ของเอกสาร High-risk Pregnancy 2570
_DEF = (
    ("fetal_death", "past", "เคยมีทารกเสียชีวิตในครรภ์หรือภายในเดือนแรกหลังคลอด", ("1",), False),
    ("prev_bw", "past", "เคยคลอดทารกน้ำหนัก < 2,500 กรัม หรือ > 4,000 กรัม", ("3", "4"), False),
    ("gdm_family", "past", "เคยเป็นเบาหวานขณะตั้งครรภ์ หรือมีญาติสายตรงเป็นเบาหวาน", (), False),
    ("pih_family", "past", "เคยมีครรภ์เป็นพิษ หรือมีประวัติครรภ์เป็นพิษในครอบครัว", ("5",), False),
    ("gravida5", "obstetric", "ตั้งครรภ์ครั้งที่ 5 ขึ้นไป", (), True),
    ("abortion", "obstetric", "เคยแท้งในไตรมาสแรกติดต่อกันตั้งแต่ 3 ครั้งขึ้นไป หรือเคยแท้งในไตรมาสที่ 2", ("2",), False),
    ("prev_preterm", "obstetric", "เคยคลอดก่อนอายุครรภ์ 37 สัปดาห์", (), False),
    ("uterus_cervix", "obstetric", "มีประวัติความผิดปกติของมดลูกหรือปากมดลูก เช่น เนื้องอกมดลูก หรือเคยผ่าตัดปากมดลูก", ("12",), False),
    ("prev_cs", "obstetric", "เคยผ่าคลอดหรือเคยผ่าตัดมดลูก", ("6",), False),
    ("prev_anomaly", "obstetric", "เคยคลอดทารกที่มีโครโมโซมผิดปกติหรือพิการแต่กำเนิด หรือมีโรคทางพันธุกรรมในครอบครัว", (), False),
    ("age_lt17", "current", "อายุ < 17 ปี ณ วันกำหนดคลอด", (), True),
    ("age_ge35", "current", "อายุ ≥ 35 ปี ณ วันกำหนดคลอด", (), True),
    ("bmi_low", "current", "BMI ก่อนตั้งครรภ์ < 18.5 กก./ม²", (), True),
    ("bmi_over", "current", "BMI ก่อนตั้งครรภ์ 23–29.9 กก./ม²", (), True),
    ("bmi_obese", "current", "BMI ก่อนตั้งครรภ์ 30–40 กก./ม²", (), True),
    ("bmi_morbid", "current", "BMI ก่อนตั้งครรภ์ > 40 กก./ม²", (), True),
    ("rh_neg", "current", "หมู่เลือด Rh ลบ", ("10",), False),
    ("bp_high", "current", "ความดันตัวบน > 140 และความดันตัวล่าง > 90 มม.ปรอท", (), True),
    ("twin", "current", "ตั้งครรภ์แฝด", ("7",), False),
    ("anemia", "medical", "โลหิตจาง โดย Hb < 11 g/dL หรือ Hct < 33%", (), True),
    ("dm_ht", "medical", "เป็นโรคเบาหวานหรือโรคความดันโลหิตสูง", ("14",), False),
    ("thyroid", "medical", "มีภาวะไทรอยด์ทำงานเกินหรือต่ำ", (), False),
    ("psych", "medical", "มีโรคทางจิตเวช", (), False),
    ("substance", "medical", "ดื่มสุรา ใช้สารเสพติด สูบบุหรี่ หรือมีคนใกล้ชิดสูบบุหรี่", ("17",), False),
    ("kidney", "medical", "เป็นโรคไต", ("15",), False),
    ("heart", "medical", "เป็นโรคหัวใจ", ("16",), False),
    ("sle_aps", "medical", "เป็นโรค SLE หรือกลุ่มอาการแอนติฟอสโฟลิพิด (APS)", (), False),
    ("other", "medical", "มีโรคอื่น ๆ", ("18",), False),
)
#: ข้อที่แตกเป็นข้อย่อยของเลขข้อเดียวกันในเอกสาร (13 → 13.1 BMI < 18.5 · 13.2 BMI 23–29.9)
_SUB = {"bmi_low": 1, "bmi_over": 2}


def _build_items():
    out, n = [], 0
    for k, g, lab, f, c in _DEF:
        sub = _SUB.get(k)
        if sub != 2:
            n += 1                                     # ข้อย่อยที่ 2 ใช้เลขเดียวกับข้อย่อยที่ 1
        out.append({"num": n, "no": f"{n}.{sub}" if sub else str(n), "key": k, "group": g, "label": lab,
                    "form": f, "calc": c})
    return tuple(out)


ITEMS = _build_items()

#: ข้อของฟอร์ม HOSxP ที่ไม่ตรงกับ 27 ข้อ — นับเข้า "มีความเสี่ยงอย่างน้อย 1 ข้อ" เท่านั้น
#: เอกสาร 2570 จับคู่ฟอร์มเดิม 18 ข้อเข้า 27 ข้อครบแล้ว (ยกเว้น "เลือดออกทางช่องคลอด" ที่เอกสารใหม่ไม่มี จึงไม่นับ)
EXTRAS = ()

#: Dx ICD-10 รหัส 3 หรือ 4 หลักไม่มีจุด (ตั้งได้ด้วย ANC_RISK_DX_<KEY>)
DEFAULT_DX = {
    "abortion": ("O262",),
    "uterus_cervix": ("D25", "N88", "Q51", "O340", "O341", "O343", "O344"),
    "prev_cs": ("O342",),
    "rh_neg": ("O360",),
    "bp_high": ("O13", "O14", "O15", "O16"),
    "twin": ("O30",),
    "anemia": ("D50", "D51", "D52", "D53", "D62", "D63", "D64", "O990"),
    "dm_ht": ("I10", "I11", "I12", "I13", "I15", "O10", "E10", "E11", "E12", "E13", "E14",
              "O240", "O241", "O242", "O243"),
    "thyroid": ("E00", "E01", "E02", "E03", "E04", "E05", "E06", "E07"),
    "psych": ("F20", "F21", "F22", "F23", "F25", "F28", "F29", "F30", "F31", "F32", "F33", "F34", "F38", "F39"),
    "substance": ("F10", "F11", "F12", "F13", "F14", "F15", "F16", "F17", "F18", "F19", "Z720", "Z721", "Z722",
                  "O354", "O355"),
    "kidney": ("N00", "N01", "N02", "N03", "N04", "N05", "N07", "N08", "N17", "N18", "N19", "O102"),
    "heart": ("I05", "I06", "I07", "I08", "I09", "I20", "I21", "I25", "I42", "I48", "I50", "O994"),
    "sle_aps": ("M30", "M31", "M32", "M33", "M34", "M35", "D686"),
    "other": ("G40", "G41", "J45", "J46", "A15", "A16", "A17", "A18", "A19", "B20", "B21", "B22", "B23", "B24",
              "Z21", "B16", "B17", "B18", "B19", "A50", "A51", "A52", "A53", "O986", "D56", "D57", "D58", "D61", "D69"),
}

#: คำค้นใน HPI/PMH/FH — regex ไม่สนตัวพิมพ์ ผ่าน REGEXP ของ MariaDB (ตั้งได้ด้วย ANC_RISK_TEXT_<KEY>)
DEFAULT_TEXT = {
    "fetal_death": r"ตายในครรภ์|ตายคลอด|IUFD|stillbirth|เสียชีวิตแรกเกิด|neonatal death",
    "gdm_family": r"GDM|เบาหวานขณะตั้งครรภ์|\bDM\b|เบาหวาน|diabetes|T2DM|T1DM",
    "pih_family": r"ครรภ์เป็นพิษ|\bPIH\b|pre-?eclampsia|eclampsia",
    "abortion": r"แท้งซ้ำ|แท้ง.{0,6}(ติดต่อ|[3-9] ?ครั้ง)|recurrent|habitual|แท้ง.{0,12}(ไตรมาส|ไตรมาสที่) ?(2|สอง)",
    "prev_preterm": r"ก่อนกำหนด|preterm|\bPTL\b|premature",
    "uterus_cervix": r"เนื้องอกมดลูก|myoma|fibroid|leiomyoma|ปากมดลูก.{0,12}(ผ่าตัด|หลวม|เย็บ)|cerclage|incompetent|"
                     r"cervical (insufficiency|incompetence)|มดลูก.{0,10}(ผิดปกติ|สองซีก)|bicornuate|septate|uterine anomal",
    "prev_cs": r"\bC/S\b|\bLSCS\b|ผ่าตัดคลอด|ผ่าท้องคลอด|myomectomy|เนื้องอกมดลูก",
    "prev_anomaly": r"พิการแต่กำเนิด|congenital|ดาวน์|down syndrome|ปากแหว่ง|เพดานโหว่|โครโมโซม|chromosom|พันธุกรรม|genetic|hereditary",
    "rh_neg": r"rh ?(neg|-|ลบ)|rh-?negative|rhd ?neg|หมู่เลือด.{0,10}(ลบ|neg)",
    "twin": r"ครรภ์แฝด|twin|แฝด",
    "anemia": r"โลหิตจาง|ซีด|anemi|anaemi|\bIDA\b",
    "dm_ht": r"\bCHT\b|ความดันโลหิตสูง|ความดันสูง|\bHT\b|hypertension|\bDM\b|เบาหวาน|T2DM|T1DM",
    "thyroid": r"ไทรอยด์|thyroid|graves|hyperT|hypoT",
    "psych": r"ซึมเศร้า|depress|จิตเวช|psych|schizo|ไบโพลาร์|bipolar|จิตเภท",
    "substance": r"สุรา|เหล้า|แอลกอฮอล์|alcohol|ติดยา|ยาเสพติด|ยาบ้า|methamphet|amphet|กัญชา|marijuana|heroin|เฮโรอีน|"
                 r"บุหรี่|สูบ|smok|cigarette",
    "kidney": r"\bCKD\b|โรคไต|ไตวาย|\bCRF\b",
    "heart": r"โรคหัวใจ|หัวใจ|\bCHF\b|valv|rheumatic|heart disease",
    "sle_aps": r"\bSLE\b|lupus|ภูมิแพ้ตนเอง|autoimmune|\bAPS\b|antiphospholipid|แอนติฟอสโฟลิพิด",
    "other": r"\bHIV ?(positive|\+)|HIV\+|ซิฟิลิส|syphilis|ไวรัสตับอักเสบ|hepatitis|\bHBV\b|\bHCV\b|ตับอักเสบ|"
             r"HBsAg ?(positive|pos|\+)|ธาลัสซีเมีย|thalass|ลมชัก|epilep|หอบหืด|asthma|วัณโรค|\bTB\b|มะเร็ง|cancer|\bITP\b",
}

#: ตัดประโยคที่ถูกปฏิเสธออกก่อนค้นคำ ("ปฏิเสธโรคประจำตัว DM HT" ไม่นับว่าเป็น DM)
NEGATION = (r"(ปฏิเสธ|ไม่เคย|ไม่มี|ไม่พบ|ไม่ได้|ไม่|denied|denies|deny|\bno\b|\bnil\b|negative)[^\n;.]*")

#: ช่องข้อความที่ค้นของแต่ละหมวด: all = HPI + PMH + FH (ประวัติครอบครัว) · pmh = PMH เท่านั้น · pf = PMH + FH
#: โรคประจำตัว = PMH เท่านั้น (HPI มักเป็นเรื่องตรวจคัดกรองครั้งนี้ เช่น "ตรวจเบาหวาน") · ประวัติอดีต/ปัจจุบัน = ทุกช่อง
TEXT_FIELD = {"past": "all", "obstetric": "all", "current": "all", "medical": "pmh"}
#: ข้อที่ใช้ช่องต่างจากกลุ่ม: เบาหวานในครอบครัวอยู่ใน FH/PMH (ไม่เอา HPI ที่มีคำ "ตรวจเบาหวาน") · สุรา/บุหรี่อยู่ใน HPI/FH ด้วย
TEXT_FIELD_KEY = {"gdm_family": "pf", "substance": "all"}
TEXT_FIELDS = ("all", "pmh", "pf")


def text_field(key):
    """ช่องข้อความ (all / pmh / pf) ที่ใช้ค้นข้อ key"""
    group = next(it["group"] for it in ITEMS if it["key"] == key)
    return TEXT_FIELD_KEY.get(key) or TEXT_FIELD[group]


#: ข้อที่มีหลักฐานจากผล lab (hits["lab"][ชื่อ] = {anc_id}) · แหล่ง L
LAB_HIT = {"rh_neg": "rh_neg", "anemia": "hb_low"}

#: รายการ lab ที่เลือกจากชื่อใน lab_items เมื่อไม่ตั้ง ANC_RISK_RH_LABS / ANC_RISK_HB_LABS
LAB_NAME = {"rh": r"^rh-?\s*typing", "hb": r"^(hemoglobin|hgb|hb)\s*(\(hgb\))?\s*$"}

HEIGHT_OK = (100, 210)
WEIGHT_OK = (25, 200)
BP_OK = ((60, 260), (30, 160))                 # (ตัวบน, ตัวล่าง) mmHg ที่เป็นไปได้
SOURCE_ORDER = ("F", "C", "L", "D", "T")


def pick_labs(labs):
    """[(lab_items_code, lab_items_name)] → {"rh": (รหัส...), "hb": (รหัส...)} เลือกจากชื่อรายการ"""
    return {k: tuple(str(c) for c, n in labs if re.search(rx, str(n or "").strip(), re.I)) for k, rx in LAB_NAME.items()}


def is_rh_neg(text):
    """ผล Rh-Typing / ช่อง Rh: Negative / Rh- / ลบ = ลบ · บวกหรือไม่ชัด = ไม่ใช่"""
    s = str(text or "").strip().lower()
    return bool(s) and not re.search(r"pos|\+", s) and bool(re.search(r"neg|^rh ?-|^-|ลบ", s))


def _pct(n, den):
    return round(100 * n / den, 1) if den else None


def _body(hits, anc_id):
    h, w = hits.get("body", {}).get(anc_id, (None, None))
    h = h if h is not None and HEIGHT_OK[0] <= h <= HEIGHT_OK[1] else None
    w = w if w is not None and WEIGHT_OK[0] <= w <= WEIGHT_OK[1] else None
    return h, w


def _bp(hits, anc_id):
    sbp, dbp = hits.get("bp", {}).get(anc_id, (None, None))
    sbp = sbp if sbp is not None and BP_OK[0][0] <= sbp <= BP_OK[0][1] else None
    dbp = dbp if dbp is not None and BP_OK[1][0] <= dbp <= BP_OK[1][1] else None
    return sbp, dbp


def _calc(key, p, hits, cfg):
    """(พบ?, มีข้อมูลพอตัดสิน?) ของข้อที่คำนวณ"""
    if key in ("age_lt17", "age_ge35"):
        age = p.get("age_edd") if p.get("age_edd") is not None else p.get("age")     # อายุ ณ วันกำหนดคลอด (EDC)
        if age is None:
            return False, False
        return (age < cfg.risk_age_low if key == "age_lt17" else age >= cfg.risk_age_high), True
    if key == "gravida5":
        g = p.get("gravida")
        return (g >= cfg.risk_gravida, True) if g else (False, False)                # 0 / ว่าง = ไม่ได้บันทึก
    if key == "bp_high":
        sbp, dbp = _bp(hits, p["anc_id"])
        if sbp is None or dbp is None:                 # ต้องมีทั้งสองค่าถึงตัดสินได้
            return False, False
        return sbp > cfg.risk_sbp and dbp > cfg.risk_dbp, True     # เกินทั้งตัวบนและตัวล่าง (ไม่รวม 140/90 พอดี)
    if key == "anemia":
        hct = hits.get("hct1", {}).get(p["anc_id"])
        return (hct < cfg.risk_hct if hct is not None else False), hct is not None
    h, w = _body(hits, p["anc_id"])
    if h is None or w is None:
        return False, False
    bmi = w / (h / 100) ** 2
    if key == "bmi_low":
        return bmi < cfg.risk_bmi_low, True
    if key == "bmi_over":
        return cfg.risk_bmi_over <= bmi < cfg.risk_bmi_obese, True
    if key == "bmi_obese":
        return cfg.risk_bmi_obese <= bmi <= cfg.risk_bmi_morbid, True
    return bmi > cfg.risk_bmi_morbid, True                                            # bmi_morbid


def item_sources(it, p, hits, cfg):
    """(แหล่งที่พบข้อนี้ในครรภ์ p เช่น {"F", "D"}, มีข้อมูลพอตัดสิน?)"""
    i, key, src, known = p["anc_id"], it["key"], set(), True
    if it["calc"]:
        hit, known = _calc(key, p, hits, cfg)
        if hit:
            src.add("C")
    if it["form"] and hits["form"].get(i, set()) & set(it["form"]):
        src.add("F")
    if key in LAB_HIT and i in hits.get("lab", {}).get(LAB_HIT[key], ()):
        src.add("L")
    dx_codes = set(cfg.risk_dx.get(key, ()))
    if dx_codes and hits["dx"].get(i, set()) & dx_codes:
        src.add("D")
    if key in hits["text"].get(i, set()) and cfg.risk_text.get(key):
        src.add("T")
    return src, known


def flags(pregs, hits, cfg):
    """{anc_id: {key: แหล่ง}} ข้อเสี่ยงที่พบรายครรภ์ (รวมข้อเสริมจากฟอร์ม · แหล่ง = "F") — ใช้ในหน้ารายชื่อ"""
    out = {}
    for p in pregs:
        found = {}
        for it in ITEMS:
            src, _ = item_sources(it, p, hits, cfg)
            if src:
                found[it["key"]] = src
        for key, fid, _ in EXTRAS:
            if fid in hits["form"].get(p["anc_id"], set()):
                found[key] = {"F"}
        out[p["anc_id"]] = found
    return out


LABELS = {**{it["key"]: it["label"] for it in ITEMS}, **{k: lab for k, _, lab in EXTRAS}}


def summarize(pregs, hits, cfg):
    """pregs = ครรภ์รายใหม่ในช่วง · hits = {"form","dx","text","body","bp","lab","hct1"} จาก queries.risk_hits"""
    den = len(pregs)
    thai = {p["anc_id"] for p in pregs if p.get("thai")}                # ที่เหลือ = ต่างชาติ (สัญชาติไม่ใช่ ANC_THAI_NATIONALITY)
    den_th = len(thai)
    split = lambda ids: (len(ids & thai), len(ids - thai))              # (ไทย, ต่างชาติ)
    flagged = {}                       # anc_id -> ชุด key ที่พบ
    items = []
    for it in ITEMS:
        key = it["key"]
        by = Counter()
        found, known = set(), 0
        for p in pregs:
            src, ok = item_sources(it, p, hits, cfg)
            known += ok
            if src:
                found.add(p["anc_id"])
                by.update(src)
                flagged.setdefault(p["anc_id"], set()).add(key)
        dx_codes = set(cfg.risk_dx.get(key, ()))
        avail = [s for s, on in (("F", it["form"]), ("C", it["calc"]), ("L", key in LAB_HIT), ("D", dx_codes),
                                 ("T", cfg.risk_text.get(key))) if on]
        n_th, n_fr = split(found)
        items.append({**it, "sources": avail, "n": len(found), "pct": _pct(len(found), den), "known": known,
                      "n_th": n_th, "n_fr": n_fr, "pct_th": _pct(n_th, den_th), "pct_fr": _pct(n_fr, den - den_th),
                      "by_source": {s: by[s] for s in SOURCE_ORDER if by[s]}})

    extras = []
    for key, fid, label in EXTRAS:
        ids = {p["anc_id"] for p in pregs if fid in hits["form"].get(p["anc_id"], set())}
        n_th, n_fr = split(ids)
        extras.append({"key": key, "label": label, "n": len(ids), "pct": _pct(len(ids), den),
                       "n_th": n_th, "n_fr": n_fr, "pct_th": _pct(n_th, den_th), "pct_fr": _pct(n_fr, den - den_th)})
        for i in ids:
            flagged.setdefault(i, set()).add(key)

    def tally(ids):
        n_th, n_fr = split(ids)
        return {"num": len(ids), "den": den, "pct": _pct(len(ids), den), "num_th": n_th, "num_fr": n_fr,
                "pct_th": _pct(n_th, den_th), "pct_fr": _pct(n_fr, den - den_th)}

    groups = []
    for gkey, glabel in GROUPS:
        keys = {it["key"] for it in ITEMS if it["group"] == gkey}
        groups.append({"key": gkey, "label": glabel, **tally({i for i, ks in flagged.items() if ks & keys})})
    top = sorted((x for x in items if x["n"]), key=lambda x: (-x["n"], x["no"].count("."), x["num"], x["no"]))[:10]
    return {"den": den, "den_th": den_th, "den_fr": den - den_th, "items": items, "extras": extras,
            "groups": groups, "top": top, "any": tally(set(flagged))}
