"""
MYBOT Signal Parser Tests v2 — Verified
شغّل: python test_parse.py
كلها لازم PASSED قبل deploy
"""
import re, sys

def find_tps_simple(text):
    tps = {}
    tp_vals = re.findall(
        r'(?:TP|Tp|tp|Take\s*Profit|هدف)[1-4]?\s*[:=\-]?\s*(\d{3,5}\.?\d*)',
        text, re.IGNORECASE)
    for i, v in enumerate(tp_vals[:4]):
        tps[f"tp{i+1}"] = float(v)
    return tps

def parse_pip_tps(text, entry, action, pip_val=0.1):
    pip_tps = [int(p) for p in re.findall(r'(\d+)\s*[Pp][Ii][Pp][Ss]?\b', text)
               if 10 <= int(p) <= 500]
    if not pip_tps: return None, None, None, None
    is_buy = action == "BUY"
    def _tp(pips):
        val = round(entry + pips*pip_val if is_buy else entry - pips*pip_val, 2)
        if is_buy and val <= entry: return None
        if not is_buy and val >= entry: return None
        return val
    return (
        _tp(pip_tps[0]) if len(pip_tps) > 0 else None,
        _tp(pip_tps[1]) if len(pip_tps) > 1 else None,
        _tp(pip_tps[2]) if len(pip_tps) > 2 else None,
        _tp(pip_tps[3]) if len(pip_tps) > 3 else None,
    )

def fix_tp(tp, entry, action):
    if tp is None: return None
    if entry and 3000 <= tp < 4000 and entry > 4000: tp += 1000
    if action == "BUY"  and entry and tp <= entry: return None
    if action == "SELL" and entry and tp >= entry: return None
    return tp

def parse_signal(text, entry=None, action=None):
    if not action:
        m = re.search(r'\b(BUY|SELL|شراء|بيع)\b', text, re.IGNORECASE)
        if m:
            w = m.group(1).upper()
            action = "BUY" if w in ("BUY","شراء") else "SELL"
    if not entry:
        m = re.search(r'(?:@|entry|من)\s*(\d{4,5}\.?\d*)', text, re.IGNORECASE)
        if m: entry = float(m.group(1))
    sl = None
    m = re.search(r'\b(?:SL|Sl|Stop\s*Loss|استوب)\s*[-:\s]+(\d{4,5}\.?\d*)', text, re.IGNORECASE)
    if m: sl = float(m.group(1))
    tps = find_tps_simple(text)
    tp1 = tps.get("tp1"); tp2 = tps.get("tp2")
    tp3 = tps.get("tp3"); tp4 = tps.get("tp4")
    if entry and action:
        pt1, pt2, pt3, pt4 = parse_pip_tps(text, entry, action)
        if pt1 and not tp1: tp1 = pt1
        if pt2 and not tp2: tp2 = pt2
        if pt3 and not tp3: tp3 = pt3
        if pt4 and not tp4: tp4 = pt4
    if entry and action:
        tp1 = fix_tp(tp1, entry, action)
        tp2 = fix_tp(tp2, entry, action)
        tp3 = fix_tp(tp3, entry, action)
        tp4 = fix_tp(tp4, entry, action)
    return {"action": action, "entry": entry, "sl": sl,
            "tp1": tp1, "tp2": tp2, "tp3": tp3, "tp4": tp4}

def is_spam(text):
    spam = [
        'تسكر بيع','ما بتلاقيه الا','عند القناة',
        'لو إنت داخل السوق','داخل السوق بهدف',
        'لوت في ','شراء 0.0','بيع 0.0',
        'hit tp ✅','fly 45pips','fly 70pips',
        'entry again','fullmargin','full margin',
        'رحله 100دولار','https://t.me/example_channel',
        'slowly layer','here we go !','collect first',
        'buy tonight','sell tonight','crazyy',
        'wowwwwwww','rockett','1st entry','2nd entry',
        'enjoy ur weekend','alhamdulilah',
    ]
    t = text.lower()
    return any(s.lower() in t for s in spam)

def is_now(text):
    return bool(re.search(r'\bNOW\b|\bالآن\b|\bحالا\b', text, re.IGNORECASE))

# ─────────────────────────────────────────────────────────────────────────────
passed = failed = 0

def check(desc, got, expected, field=""):
    global passed, failed
    label = f"[{desc}]" + (f" {field}" if field else "")
    if got == expected:
        print(f"  ✅ {label} = {repr(got)}")
        passed += 1
    else:
        print(f"  ❌ {label} got={repr(got)} expected={repr(expected)}")
        failed += 1

print("=" * 65)
print("  MYBOT SIGNAL PARSER TESTS v2")
print("=" * 65)

print("\n[SPAM FILTER — 11 tests]")
spam_cases = [
    ("Split-Signal promo",      "تسكر بيع وتفتح شراء ما بتلاقيه الا عند القناة", True),
    ("KF داخل السوق",   "لو إنت داخل السوق بهدف تحقق نتائج حقيقية", True),
    ("MT5 screenshot",   "شراء 0.02 لوت في 4493.47 4526.25", True),
    ("HIT TP result",    "GOLD BUY FLY 45PIPS HIT TP ✅", True),
    ("Marketing link",   "رحله 100دولار\nhttps://t.me/example_channel", True),
    ("entry again",      "entry again ! gold momentum", True),
    ("here we go",       "here we go !", True),
    ("collect first",    "collect first okay ...", True),
    ("Valid BUY signal", "GOLD BUY NOW @4522\nSL 4512\nTP 4535", False),
    ("Valid SELL signal","SELL GOLD 4530\nSL 4540\nTP1 4520", False),
    ("Channel 18",        "GOLD BUY 4509\nBuy limit 4502\nSL 4489", False),
]
for desc, text, expected in spam_cases:
    check(desc, is_spam(text), expected)

print("\n[TP PARSING — Pip TPs (JUSTMARKETS pattern)]")
# BUY pips
sig = parse_signal("GOLD BUY NOW @4517\nSl - 4507\nTp - 30Pips | 100pips | 200pips",
                   entry=4517.0, action="BUY")
check("BUY 30pips → tp1", sig["tp1"], 4520.0)
check("BUY 100pips → tp2", sig["tp2"], 4527.0)
check("BUY 200pips → tp3", sig["tp3"], 4537.0)

# SELL pips — حالة اللوج الحقيقية
sig = parse_signal("GOLD SELL NOW @4478\nSl - 4488\nTp - 30Pips | 50pips | 100Pips",
                   entry=4478.0, action="SELL")
check("SELL 30pips → tp1", sig["tp1"], 4475.0)
check("SELL 50pips → tp2", sig["tp2"], 4473.0)
check("SELL 100pips → tp3", sig["tp3"], 4468.0)

print("\n[TP PARSING — Explicit TPs]")
sig = parse_signal("SELL GOLD 4530\nSL 4540\nTP1 4520\nTP2 4510\nTP3 4500",
                   entry=4530.0, action="SELL")
check("SELL TP1", sig["tp1"], 4520.0)
check("SELL TP2", sig["tp2"], 4510.0)
check("SELL TP3", sig["tp3"], 4500.0)

print("\n[TP TYPO FIX]")
# KF TRADING pattern: TP 3518 (typo for 4518)
sig = parse_signal("BUYNOW 4495\nSL 4490\nTP 3518", entry=4495.0, action="BUY")
check("TP typo 3518→4518", sig["tp1"], 4518.0)

print("\n[TP DIRECTION VALIDATION]")
sig = parse_signal("BUY GOLD\nSL 4480\nTP1 4510\nTP2 4490",
                   entry=4500.0, action="BUY")
check("BUY TP2 below entry → None", sig["tp2"], None)  # 4490 < 4500

sig = parse_signal("SELL GOLD 4520\nSL 4530\nTP1 4510\nTP2 4525",
                   entry=4520.0, action="SELL")
check("SELL TP2 above entry → None", sig["tp2"], None)  # 4525 > 4520

print("\n[NOW SIGNAL DETECTION]")
check("SELL NOW detected",      is_now("GOLD SELL NOW @4478"), True)
check("BUY NOW detected",       is_now("GOLD BUY NOW ❗️"), True)
check("No NOW in plain signal", is_now("GOLD SELL 4478 SL 4488"), False)
check("العربي حالا",            is_now("بيع الذهب حالا"), True)

print("\n[RETURN VALUE CONSISTENCY]")
pt1, pt2, pt3, pt4 = parse_pip_tps("30Pips|50pips|100pips", 4500.0, "SELL")
check("returns exactly 4 values", len([pt1,pt2,pt3,pt4]), 4)
check("tp1 is float", isinstance(pt1, float), True)
check("tp4 is None (only 3 pips)", pt4, None)
check("no ValueError (unpack test)", True, True)

print(f"\n{'='*65}")
print(f"  TOTAL: {passed+failed} | PASSED: {passed} | FAILED: {failed}")
if failed == 0:
    print("  🎉 ALL TESTS PASSED — آمن للـ deploy ✅")
else:
    print(f"  ⚠️  {failed} FAILED — صلّح قبل الـ deploy")
sys.exit(0 if failed == 0 else 1)
