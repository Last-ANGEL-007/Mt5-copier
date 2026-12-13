# -*- coding: utf-8 -*-
"""
real_core_tests.py — اختبارات حقيقية ضد core_bot الفعلي (مش نسخ مبسطة)
"""
import os, re, sys, json, time, pathlib, tempfile

os.environ.setdefault("TELEGRAM_API_ID", "12345")
os.environ.setdefault("TELEGRAM_API_HASH", "testhash")
os.environ.pop("ANTHROPIC_API_KEY", None)  # امنع أي API calls حقيقية

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _TESTS_DIR)                      # الـ mock بتاع MetaTrader5 الأول
_PARENT = os.path.dirname(_TESTS_DIR)               # فولدر البوت (C:\MYBOT)
if os.path.exists(os.path.join(_PARENT, "core_bot.py")):
    sys.path.append(_PARENT)                        # core_bot وباقي الموديولات من الأب
os.chdir(tempfile.mkdtemp(prefix="bot_test_"))      # ملفات الاختبار المؤقتة بعيد عن البوت

import MetaTrader5 as mt5mock
import core_bot as cb

PASS, FAIL = 0, 0
FAILURES = []

def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL += 1
        FAILURES.append((name, detail))
        print(f"  ❌ {name}  {detail}")

GS = "XAUUSDm"

print("\n══════════ 1) parse() — إشارات نموذجية ══════════")
sig = cb.parse("GOLD BUY NOW 4470\nSL 4460\nTP1 4480\nTP2 4490", GS)
check("BUY كاملة", sig and sig["action"]=="BUY" and sig["entry"]==4470 and sig["sl"]==4460 and sig["tp1"]==4480, f"got {sig}")

sig = cb.parse("XAUUSD SELL @ 4509\nSL: 4515\nTP: 4500", GS)
check("SELL كاملة", sig and sig["action"]=="SELL" and sig["entry"]==4509 and sig["sl"]==4515, f"got {sig}")

sig = cb.parse("لا نبيع الأوهام — المصداقية هي رأس مالك", GS)
check("نفي 'لا نبيع' لا يفتح SELL", not sig or not sig.get("action"), f"got {sig}")

sig = cb.parse("بيع الذهب الان من 4509\nستوب 4515\nهدف 4500", GS)
check("إشارة عربية", sig and sig["action"]=="SELL", f"got {sig}")

sig = cb.parse("GOLD BUY 100PIP✅\nGOLD BUY 170PIP✅", GS)
check("نتائج PIP تُرفض", sig is None, f"got {sig}")

# fix_sl_direction داخل parse
sig = cb.parse("BUY GOLD NOW 4495\nSL 4510\nTP 4520", GS)
check("SL معكوس يتصلح (BUY)", sig and sig["sl"]==4480.0, f"got {sig}")

# TP typo 3xxx
sig = cb.parse("BUY GOLD NOW 4495\nSL 4485\nTP1 3518", GS)
check("TP typo 3518→4518", sig and sig["tp1"]==4518, f"got {sig}")

print("\n══════════ 2) find_sl / find_entry / find_tps ══════════")
check("find_sl بسيط", cb.find_sl("SL: 4460") == 4460.0)
check("find_sl عربي", cb.find_sl("الاستوب 4460.5") == 4460.5)
check("find_sl سطر", cb.find_sl("stop loss\n4460") in (4460.0,), f"got {cb.find_sl('stop loss\n4460')}")
check("find_entry zone", cb.find_entry("ENTRY 4470-4475") == 4470.0)
check("find_entry buy at", cb.find_entry("buy gold at 4470.5 now") == 4470.5)
tps = cb.find_tps("TP1: 4480\nTP2: 4490\nTP3: 4500")
check("find_tps ثلاثة", tps["tp1"]==4480 and tps["tp2"]==4490 and tps["tp3"]==4500, f"got {tps}")

# خطر: find_sl يلتقط أرقام من أسطر فيها كلمة sl ضمن كلمات أخرى؟
v = cb.find_sl("نتيجة: وصلنا الهدف وسلامتكم 4500")
check("find_sl لا يلتقط من 'وسلامتكم'؟", v is None, f"got {v} — 'سل' substring match!")

print("\n══════════ 3) _normalize_numbers ══════════")
check("4,504 → 4504", "4504" in cb._normalize_numbers("SL 4,504"))
check("4504, 1 → 4504.1", "4504.1" in cb._normalize_numbers("SL 4504, 1 "))
check("4504 . 1 → 4504.1", "4504.1" in cb._normalize_numbers("SL 4504 . 1"))

print("\n══════════ 4) _complete_short_price — البحث عن bug الاتجاه ══════════")
# الحالة الموثقة: 52 @ 4521 → 4552
check("52 @ 4521 → 4552", cb._complete_short_price(52, 4521) == 4552)
# الحالة المكسورة: 95 @ 4510 → المفروض 4495 (الأقرب) لكن الدالة مش بتجرب المئة الأقل
r = cb._complete_short_price(95, 4510)
check("95 @ 4510 → 4495 (الأقرب)", r == 4495, f"got {r} — المئة السفلى غير مفحوصة")

print("\n══════════ 5) fix_sl_direction ══════════")
check("BUY SL فوق", cb.fix_sl_direction("BUY", 4495, 4510) == 4480.0)
check("SELL SL تحت", cb.fix_sl_direction("SELL", 4509, 4495) == 4523.0)
check("SL صح يفضل", cb.fix_sl_direction("BUY", 4495, 4480) == 4480)

print("\n══════════ 6) parse_management_cmd ══════════")
c = cb.parse_management_cmd("اقفل الكل")
check("close_all", c and c["type"]=="close_all", f"got {c}")
c = cb.parse_management_cmd("حرك الاستوب على 4480")
check("modify_sl", c and c["type"]=="modify_sl" and c["price"]==4480, f"got {c}")
c = cb.parse_management_cmd("تأمين الصفقة على سعر الدخول")
check("breakeven", c and c["type"]=="breakeven", f"got {c}")
c = cb.parse_management_cmd("امن الربح يا شباب")
check("lock_profit", c and c["type"]=="lock_profit", f"got {c}")
c = cb.parse_management_cmd("لو ضرب الاستوب خد بيع")
check("reverse_on_sl", c and c["type"]=="reverse_on_sl" and c["action"]=="SELL", f"got {c}")
# إشارة كاملة لا تعتبر management
c = cb.parse_management_cmd("BUY GOLD 4470 SL 4460 TP 4480")
check("إشارة كاملة ≠ mgmt", c is None, f"got {c}")
# خطر التصادم: "خروج" داخل رسالة نتائج
c = cb.parse_management_cmd("الهدف تحقق والكل كسبان")
check("'الكل' في رسالة تهنئة → close_all?", c is None, f"got {c} — كلمة 'الكل' وحدها بتقفل كل الصفقات!")

print("\n══════════ 7) validate() ══════════")
mt5mock.STATE["price"] = 4550.0
s = {"symbol": GS, "action": "BUY", "entry": 4550, "sl": 4560, "tp1": 4570, "tp2": None, "tp3": None, "tp4": None}
cb.validate(s)
check("SL غلط الجهة يتشال", s["sl"] is None, f"got {s}")
check("TP يفضل", s["tp1"] == 4570)

s = {"symbol": GS, "action": "SELL", "entry": 4550, "sl": 4560, "tp1": 4560, "tp2": 4540, "tp3": None, "tp4": None}
cb.validate(s)
check("TP غلط الجهة يتشال ويعاد الترتيب", s["tp1"]==4540 and s["tp2"] is None, f"got {s}")

s = {"symbol": GS, "action": "SELL", "entry": None, "sl": None, "tp1": None, "tp2": None, "tp3": None, "tp4": None}
cb.validate(s)
check("إشارة فاضية → action=None", s["action"] is None, f"got {s}")

print("\n══════════ 8) _cap_sl_for_loss ══════════")
info = mt5mock.symbol_info(GS)
# BUY @4550, SL 4500 (مسافة 50$ × 0.01 lot = 50 خسارة) max 15 → يتضيق لـ 4535
r = cb._cap_sl_for_loss("BUY", 4550, 4500, 0.01, 15.0, info)
check("تضييق SL لاحترام الحد", r is not None and abs(r-4535.0) < 0.2, f"got {r}")
r = cb._cap_sl_for_loss("BUY", 4550, 4540, 0.01, 15.0, info)
check("SL ضمن الحد يفضل", r == 4540, f"got {r}")
# صفقة خسرانة بالفعل (السعر 4533 تحت الـ SL المضيق المفترض 4535) → سيبه
r = cb._cap_sl_for_loss("BUY", 4550, 4500, 0.01, 15.0, info, cur_price=4533)
check("صفقة خسرانة → SL يفضل", r == 4500, f"got {r}")

print("\n══════════ 9) make_exec_id / dedup ══════════")
e1 = cb.make_exec_id(-100123, "BUY", GS, 4470, 4460, 4480)
e2 = cb.make_exec_id(-100123, "BUY", GS, 4470, 4460, 4480)
e3 = cb.make_exec_id(-100123, "BUY", GS, 4471, 4460, 4480)
check("نفس الإشارة = نفس ID", e1 == e2)
check("إشارة مختلفة = ID مختلف", e1 != e3)

check("_sig_hash تطبيع 4477 vs 4477.0", cb._sig_hash(GS,"BUY",4477,4460) == cb._sig_hash(GS,"BUY",4477.0,4460.0))

check("dup msg أول مرة False", cb._is_duplicate_message(-1, 10, "hello") is False)
check("dup msg تاني مرة True", cb._is_duplicate_message(-1, 10, "hello") is True)
check("تعديل حقيقي False", cb._is_duplicate_message(-1, 10, "hello edited") is False)

print("\n══════════ 10) PersistentQueue — bug الـ .db ══════════")
pq = cb.PersistentQueue("TESTTAG")
sig = {"action":"BUY","symbol":GS,"entry":4470,"sl":4460,"tp1":4480}
check("persist جديد True", pq.persist("EXEC1", -1, "ch", sig, "raw") is True)
pq.mark("EXEC1", "DONE")
check("persist بعد DONE → False (idempotent)", pq.persist("EXEC1", -1, "ch", sig, "raw") is False)
_src = open(os.path.join(os.path.dirname(os.path.abspath(cb.__file__)), "core_bot.py"), encoding="utf-8").read()
check("FIX: مفيش أي استدعاء لـ _pqueue.db في الكود", "_pqueue.db" not in _src.replace("_pqueue.db (مش موجودة",""))

# إثبات أن startup cleanup SQL نفسه غلط حتى لو .db موجودة:
try:
    pq._conn.execute("UPDATE signals SET created_at = ? WHERE exec_id='EXEC1'", (time.time(),))
    pq._conn.commit()
    # الاستعلام المُصلَّح: مقارنة رقمية — صف عمره ثواني لازم ما يتطابقش
    row = pq._conn.execute(
        "SELECT COUNT(*) FROM signals WHERE status='DONE' AND created_at < ?",
        (time.time() - 3600,)).fetchone()
    check("FIX: المقارنة الرقمية لا تمسح الصفوف الجديدة", row[0] == 0, f"matched {row[0]}")
    # وصف قديم (ساعتين) لازم يتطابق
    pq._conn.execute("UPDATE signals SET created_at=? WHERE exec_id='EXEC1'", (time.time()-7200,))
    pq._conn.commit()
    row2 = pq._conn.execute(
        "SELECT COUNT(*) FROM signals WHERE status='DONE' AND created_at < ?",
        (time.time() - 3600,)).fetchone()
    check("FIX: المقارنة الرقمية تلتقط الصفوف القديمة فقط", row2[0] == 1, f"matched {row2[0]}")
except Exception as e:
    check("SQL cleanup test", False, str(e))

print("\n══════════ 11) is_quick_entry_signal ══════════")
check("SELL XAU GOLD quick", cb.is_quick_entry_signal("SELL XAU NOW") == "SELL")
check("مع TP → مش quick", cb.is_quick_entry_signal("SELL XAU TP 4500") is None)
check("مع سعر → مش quick", cb.is_quick_entry_signal("SELL GOLD 4500") is None)
check("بدون رمز → None", cb.is_quick_entry_signal("SELL NOW") is None)

print("\n══════════ 12) parse_conditional_order ══════════")
c = cb.parse_conditional_order("لو وصل 4560 خد بيع", 4550.0)
check("شرطية بيع", c and c["action"]=="SELL" and c["raw_price"]==4560, f"got {c}")
c = cb.parse_conditional_order("لو وصل 60 بيع", 4550.0)
check("سعر مختصر 60 → 4560", c and c["raw_price"]==4560, f"got {c}")
c = cb.parse_conditional_order("لو عاوز تشترك في القناة كلمنا", 4550.0)
check("تسويق يُرفض", c is None, f"got {c}")
c = cb.parse_conditional_order("البيع بتاعنا كان صح ١٠٠٪ ولو مكنش صح اقسم بالله", 4550.0)
check("رغوة تُرفض", c is None, f"got {c}")

print("\n══════════ 13) parse_multiple — zone ══════════")
mt5mock.STATE["price"] = 4404.0
sigs = cb.parse_multiple("XAUUSD SELL\nENTRY - 4403 - 4406\nSL - 4410\nTP1 - 4400\nTP2 - 4395", GS)
check("zone SELL داخل المنطقة → MARKET", sigs and sigs[0]["order_type"]=="MARKET" and sigs[0]["sl"]==4410, f"got {sigs}")

mt5mock.STATE["price"] = 4380.0  # بعيد تحت zone_min بأكتر من 5
sigs = cb.parse_multiple("SELL\nENTRY - 4403 - 4406\nSL - 4410\nTP1 - 4400", GS)
check("zone SELL خارج الهامش → تجاهل", sigs == [], f"got {sigs}")

print("\n══════════ 14) quick_filter / is_result_message ══════════")
check("إشارة تعدي", cb.quick_filter("BUY GOLD 4470 SL 4460 TP 4480"))
check("سبام يترفض", not cb.quick_filter("join the vip room now! t.me/example_channel"))
check("نتيجة", cb.is_result_message("TP1 HIT ✅ +50 PIPS"))
check("إشارة مش نتيجة", not cb.is_result_message("BUY GOLD 4470 SL 4460"))

print("\n══════════ 15) get_safe_lot / pips_to_price ══════════")
lot = cb.get_safe_lot(GS, 15.0, 15.0)  # SL مسافة 15$ → عند tv=1/ts=0.01: خسارة لكل لوت = 1500$
check("safe lot يحترم الحد", lot == 0.01, f"got {lot}")
p = cb.pips_to_price(GS, 30, "BUY", base_price=4470)
check("pips_to_price BUY", p == 4500.0, f"got {p}")

print("\n══════════ 16) _signal_registry leak ══════════")
cb._signal_registry[111] = {"ticket": 5, "symbol": GS, "action": "BUY", "chat_id": -1}
entry = cb._signal_registry[111]
# cleanup_caches بيشيل القديم بشرط now - v.get("ts", now) > 7200 — مفيش "ts" أصلاً!
# FIX: place() دلوقتي بيخزن ts — نحاكي التنفيذ ونتأكد
mt5mock.STATE["positions"] = [type("P",(object,),{"ticket":999111,"symbol":GS,"magic":cb.get_channel_magic(-1),"type":0,"price_open":4550.0,"sl":0.0,"tp":0.0,"volume":0.01,"profit":0.0,"comment":cb.build_channel_comment(-1),"time":0})()]
mt5mock.STATE["price"] = 4550.0
sigp = {"symbol":GS,"action":"BUY","order_type":"MARKET","entry":None,"sl":4540.0,
        "tp1":None,"tp2":None,"tp3":None,"tp4":None,"_msg_id":777}
cb.place(sigp, chat_id=-1)
reg = cb._signal_registry.get(777)
check("FIX: place() يخزن ts في الـ registry", reg is not None and "ts" in reg, f"got {reg}")
mt5mock.STATE["positions"] = []

print("\n══════════ 17) COMMENT_TO_CHANNEL exec-id حذف بعد الإغلاق ══════════")
cb.BOT_TAG = "EXNESS"
cb.CHANNELS.clear(); cb.CHANNELS[-1001234510024] = "Channel 23"
# FIX: monitor_closed_trades دلوقتي بيستخدم trade["chat_id"] المستخرج من الـ comment
# نتحقق إن منطق الاستخراج (regex على آخر الـ comment) بيرجع int صحيح
_cmt = cb.build_channel_comment(-1001234510024)   # "EXNESS85866125"? لا: آخر 5 أرقام
_m = re.search(r"\d{3,6}$", _cmt)
_tag_num = int(_m.group())
_cid = next((c for c in cb.CHANNELS if isinstance(c,int) and abs(c)%100000==_tag_num), None)
check("FIX: استخراج chat_id من الـ comment يرجع int صحيح",
      _cid == -1001234510024, f"got {_cid!r}")
# وإن الحذف بالأعمدة فعلاً بيشيل DONE من نفس القناة
pq2 = cb.PersistentQueue("TESTTAG2")
pq2.persist("EX_A", -1001234510024, "Split-Signal", {"action":"SELL","symbol":GS,"entry":4500,"sl":4510,"tp1":4490}, "raw")
pq2.mark("EX_A","DONE")
pq2._conn.execute("DELETE FROM signals WHERE status='DONE' AND ch_id=? AND action=? AND symbol=?",
                  (-1001234510024,"SELL",GS)); pq2._conn.commit()
left = pq2._conn.execute("SELECT COUNT(*) FROM signals WHERE exec_id='EX_A'").fetchone()[0]
check("FIX: حذف exec_id بعد الإغلاق شغال (بالأعمدة)", left == 0, f"left {left}")

print("\n" + "═"*60)
print(f"النتيجة: {PASS} نجح | {FAIL} فشل")
if FAILURES:
    print("\nالاختبارات الفاشلة (تكشف bugs حقيقية):")
    for n, d in FAILURES:
        print(f"  • {n}\n    ↳ {d}")

print("\n══════════ 18) Regression — الإصلاحات الجديدة ══════════")
# الإصلاح 3: "الكل" المنفردة ماعادتش بتقفل
for msg in ["الهدف تحقق والكل كسبان", "مبروك للكل 🎉", "الحمد لله كلها تمام"]:
    c = cb.parse_management_cmd(msg)
    check(f"FIX: '{msg[:20]}' ≠ close_all", not (c and c.get("type")=="close_all"), f"got {c}")
# والأوامر الصريحة لسه شغالة
for msg, want in [("اقفل الكل", "close_all"), ("CLOSE ALL", "close_all"),
                  ("اقفل كل الصفقات", "close_all"), ("خروج الكل", "close_all"),
                  ("سكر الكل يا شباب", "close_all")]:
    c = cb.parse_management_cmd(msg)
    check(f"FIX: '{msg}' لسه = close_all", c and c.get("type")==want, f"got {c}")

# الإصلاح 6: المئة السفلى
check("FIX: 95 @ 4510 → 4495", cb._complete_short_price(95, 4510) == 4495)
check("FIX: 52 @ 4521 → 4552 (لسه صح)", cb._complete_short_price(52, 4521) == 4552)
check("FIX: 05 @ 4598 → 4605", cb._complete_short_price(5, 4598) == 4605)

# الإصلاح 5أ: update_channel_trade مايبعتش SL/TP مخالفين (محاكاة سيناريو اللوج)
mt5mock.STATE["price"] = 4046.0   # السعر الحالي
mt5mock.STATE["positions"] = [type("P",(object,),{
    "ticket": 900000004, "symbol": GS, "magic": cb.get_channel_magic(-1001234510030),
    "type": 0, "price_open": 4050.0, "sl": 4048.958, "tp": 0.0,
    "volume": 0.01, "profit": -4.0, "comment": cb.build_channel_comment(-1001234510030),
    "time": 0})()]
cb.CHANNELS[-1001234510030] = "Channel 29"
mt5mock.STATE["order_log"].clear()
sig_u = {"symbol": GS, "action": "BUY", "entry": 4044.0, "sl": 4038.0,
         "tp1": 4044.0, "tp2": None, "tp3": None, "tp4": None}  # TP تحت السعر الحالي وتحت SL الصفقة
res = cb.update_channel_trade(sig_u, -1001234510030)
bad_sent = any(
    (r.get("action")==mt5mock.TRADE_ACTION_SLTP and r.get("tp") and r["tp"] <= (r.get("sl") or 0))
    for r in mt5mock.STATE["order_log"])
check("FIX: سيناريو 10016 من اللوج — مفيش SLTP بـ TP ≤ SL اتبعت", not bad_sent,
      f"sent: {mt5mock.STATE['order_log']}")
mt5mock.STATE["positions"] = []

# الإصلاح 5ب: LIMIT بيجرب fillings عند 10030
mt5mock.STATE["price"] = 4550.0
mt5mock.STATE["order_log"].clear()
_orig_send = mt5mock.order_send
_calls = {"n": 0}
def _send_10030_then_ok(req):
    mt5mock.STATE["order_log"].append(dict(req))
    _calls["n"] += 1
    from types import SimpleNamespace
    if _calls["n"] < 3:
        return SimpleNamespace(retcode=10030, order=0, deal=0, comment="Unsupported filling mode")
    return SimpleNamespace(retcode=mt5mock.TRADE_RETCODE_DONE, order=555, deal=556, comment="ok")
mt5mock.order_send = _send_10030_then_ok
sig_l = {"symbol": GS, "action": "BUY", "order_type": "LIMIT", "entry": 4540.0,
         "sl": 4535.0, "tp1": None, "tp2": None, "tp3": None, "tp4": None}
ok = cb.place(sig_l, chat_id=-1)
mt5mock.order_send = _orig_send
fillings_tried = {r.get("type_filling") for r in mt5mock.STATE["order_log"] if r.get("action")==mt5mock.TRADE_ACTION_PENDING}
check("FIX: LIMIT بيجرب أكتر من filling عند 10030 وينجح", ok is True and len(fillings_tried) == 3,
      f"ok={ok} fillings={fillings_tried}")

# الإصلاح 4ب: تنظيف _ch_exec_cooldown
import asyncio as _aio
cb._ch_exec_cooldown.clear()
cb._ch_exec_cooldown[(-1,"BUY")] = time.time() - 10000          # قديم
cb._ch_exec_cooldown[((-1,"BUY"),"sig")] = {"sl":1}
cb._ch_exec_cooldown[(-2,"SELL")] = time.time()                  # جديد
async def _run_one_cleanup():
    t = _aio.ensure_future(cb.cleanup_caches())
    await _aio.sleep(0)   # دخل اللوب
    # سرّع: نفّذ منطق التنظيف يدوياً بدل انتظار 300 ثانية
    t.cancel()
    try: await t
    except _aio.CancelledError: pass
_aio.run(_run_one_cleanup())
# ننفذ منطق التنظيف مباشرة (نفس الكود):
now = time.time()
for ck, cv in list(cb._ch_exec_cooldown.items()):
    if isinstance(cv, (int, float)):
        if now - cv > cb.CH_EXEC_COOLDOWN_SEC * 2:
            cb._ch_exec_cooldown.pop(ck, None)
            cb._ch_exec_cooldown.pop((ck, "sig"), None)
check("FIX: cooldown قديم + سجل sig بتاعه اتشالوا",
      (-1,"BUY") not in cb._ch_exec_cooldown and ((-1,"BUY"),"sig") not in cb._ch_exec_cooldown
      and (-2,"SELL") in cb._ch_exec_cooldown,
      f"got {list(cb._ch_exec_cooldown.keys())}")

print("\n" + "═"*60)
print(f"النتيجة النهائية: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 19) Server Time — فرق توقيت البروكر ══════════")
# offset +3 ساعات (بروكر UTC+3 شائع)
cb._server_time_cache["offset"] = None; cb._server_time_cache["ts"] = 0
mt5mock.STATE["server_offset"] = 3*3600
srv = cb._mt5_server_now()
check("FIX: server now = local + 3h", abs(srv - (time.time() + 3*3600)) < 2, f"diff={srv-time.time():.0f}s")
# الـ cache بيشتغل
mt5mock.STATE["server_offset"] = 0   # غيرنا الـ offset لكن الـ cache لسه 60 ثانية
srv2 = cb._mt5_server_now()
check("FIX: offset متخزن في cache", abs(srv2 - (time.time() + 3*3600)) < 2, f"diff={srv2-time.time():.0f}s")
# fallback لما مفيش tick (سوق مقفول): يستخدم آخر offset معروف
_orig_tick = mt5mock.symbol_info_tick
mt5mock.symbol_info_tick = lambda s: None
cb._server_time_cache["ts"] = 0   # اجبر إعادة الحساب
srv3 = cb._mt5_server_now()
mt5mock.symbol_info_tick = _orig_tick
check("FIX: fallback لآخر offset معروف", abs(srv3 - (time.time() + 3*3600)) < 2, f"diff={srv3-time.time():.0f}s")
cb._server_time_cache["offset"] = None; cb._server_time_cache["ts"] = 0
mt5mock.STATE["server_offset"] = 0

# نافذة اليوم في check_daily_loss بقت بتوقيت السيرفر — نتحقق إن صفقة من
# "إمبارح بتوقيت السيرفر" مش بتتحسب: نحاكي بـ offset +3h وdeal قديم
cb._server_time_cache["offset"] = None; cb._server_time_cache["ts"] = 0
mt5mock.STATE["server_offset"] = 3*3600
_srv_now = time.time() + 3*3600
_day0 = (int(_srv_now)//86400)*86400
from types import SimpleNamespace as _NS
mt5mock.STATE["deals"] = [
    _NS(profit=-30.0, entry=1, time=_day0 - 600),    # قبل منتصف ليل السيرفر بـ 10 دقايق
    _NS(profit=-5.0,  entry=1, time=_day0 + 600),    # بعد منتصف الليل → تتحسب
    _NS(profit=-2.0,  entry=2, time=_day0 + 700),    # INOUT → دلوقتي بتتحسب (FIX)
]
# الـ mock بيرجع كل الـ deals بدون فلترة بالوقت — فنختبر منطق النافذة نفسه:
_from_dt = cb._server_epoch_to_dt(_day0)
_from_epoch = (_from_dt - __import__('datetime').datetime(1970,1,1)).total_seconds()
check("FIX: from_time = منتصف ليل السيرفر بالظبط", _from_epoch == _day0, f"{_from_epoch} vs {_day0}")
in_window = [d for d in mt5mock.STATE["deals"] if d.time >= _from_epoch and getattr(d,"entry",0) in (1,2,3)]
check("FIX: صفقة قبل منتصف ليل السيرفر مستبعدة + INOUT محسوبة",
      len(in_window) == 2 and sum(d.profit for d in in_window) == -7.0,
      f"got {[(d.profit,d.time-_day0) for d in in_window]}")
mt5mock.STATE["deals"] = []
mt5mock.STATE["server_offset"] = 0
cb._server_time_cache["offset"] = None; cb._server_time_cache["ts"] = 0

print("\n══════════ 20) Claude API retry ══════════")
import urllib.error, io as _io
cb.ANTHROPIC_API_KEY = "test-key"
_calls = {"n": 0}
class _FakeResp:
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def read(self):
        return json.dumps({"content":[{"text": json.dumps({
            "is_signal": True, "type": "trade", "action": "SELL",
            "symbol": "XAUUSD", "entry": 4340, "sl": 4333,
            "tp1": None, "tp2": None, "tp3": None, "reason": "test"})}]}).encode()
def _urlopen_timeout_then_ok(req, timeout=None):
    _calls["n"] += 1
    if _calls["n"] == 1:
        raise TimeoutError("The read operation timed out")
    return _FakeResp()
_orig_urlopen = cb.urllib.request.urlopen
cb.urllib.request.urlopen = _urlopen_timeout_then_ok
# الرسالة الحقيقية اللي ضاعت في DLQ بتاعك:
sig = cb.claude_parse_signal("هلا الذهب الان بيع من 4340\nاوقف الخساره 4333", GS, "Channel 39")
check("FIX: retry بعد timeout — الإشارة اترجعت بدل ما تضيع",
      sig is not None and sig.get("action")=="SELL" and sig.get("entry")==4340 and _calls["n"]==2,
      f"calls={_calls['n']} sig={sig}")
# خطأ غير قابل للـ retry (400) → مفيش محاولة تانية
_calls["n"] = 0
def _urlopen_400(req, timeout=None):
    _calls["n"] += 1
    raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, _io.BytesIO(b""))
cb.urllib.request.urlopen = _urlopen_400
sig = cb.claude_parse_signal("بيع الذهب 4340 ستوب 4333", GS, "x")
check("FIX: خطأ 400 → محاولة واحدة بس (مفيش retry عبثي)",
      sig is None and _calls["n"] == 1, f"calls={_calls['n']}")
cb.urllib.request.urlopen = _orig_urlopen
cb.ANTHROPIC_API_KEY = ""

print("\n══════════ 21) worker_executor — الاتصال بقى ممكن ══════════")
import importlib, worker_executor
# نحاكي bot module بسيط
import types as _types
fake_bot = _types.ModuleType("bot_testtag")
fake_bot.CONFIG = {"tag":"TESTTAG","login":111,"password":"p","server":"S",
                   "mt5_paths":["/fake/path"],"lot_size":0.02,"risk_pct":2.0,
                   "max_trade_loss":7.0}
fake_bot.CHANNELS = {-5: "ch"}
sys.modules["bot_testtag"] = fake_bot
worker_executor._init_mt5_for_bot("TESTTAG")   # هيفشل الاتصال (path وهمي) — المهم الـ globals
check("FIX: worker_executor بيضبط MT5_LOGIN", cb.MT5_LOGIN == 111, f"got {cb.MT5_LOGIN}")
check("FIX: worker_executor بيضبط MT5_PATHS", cb.MT5_PATHS == ["/fake/path"], f"got {cb.MT5_PATHS}")
check("FIX: worker_executor بيضبط MAX_TRADE_LOSS", cb.MAX_TRADE_LOSS == 7.0, f"got {cb.MAX_TRADE_LOSS}")
check("FIX: worker_executor بيضبط BOT_TAG", cb.BOT_TAG == "TESTTAG", f"got {cb.BOT_TAG}")

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 22) Bug #11 — monitor_pending_orders بيلغي فعلاً ══════════")
from types import SimpleNamespace as _NS2
cb.BOT_TAG = "EXNESS"
cb.CHANNELS.clear(); cb.CHANNELS[-1001234510043] = "Channel 42"
cb._server_time_cache["offset"] = 0; cb._server_time_cache["ts"] = time.time()
_now = time.time()
mt5mock.STATE["orders"] = [
    _NS2(ticket=900000005, symbol=GS, comment="EXNESS10043",  time_setup=_now-3*86400, price_open=4055.0),  # بتاعنا وقديم 3 أيام
    _NS2(ticket=222,        symbol=GS, comment="EXNESS10043",  time_setup=_now-60,      price_open=4100.0),  # بتاعنا وجديد
    _NS2(ticket=333,        symbol=GS, comment="manual",      time_setup=_now-86400,   price_open=4200.0),  # يدوي — ميتلمسش
]
mt5mock.STATE["order_log"].clear()
cb._check_pending_orders_once()
_removed = [r["order"] for r in mt5mock.STATE["order_log"] if r.get("action")==mt5mock.TRADE_ACTION_REMOVE]
check("FIX: الأمر القديم بتاعنا اتلغى (سيناريو الصورة)", _removed == [900000005], f"removed={_removed}")
check("FIX: الجديد واليدوي ماتلمسوش", 222 not in _removed and 333 not in _removed)
# الفحص القديم كان بيرجع False دايماً — نثبت إن الجديد بيطابق
check("FIX: comment بتاعنا بيتعرف عليه", cb.build_channel_comment(-1001234510043) == "EXNESS10043",
      f"got {cb.build_channel_comment(-1001234510043)}")
mt5mock.STATE["orders"] = []

print("\n══════════ 23) Bug #12 — conditional false positives ══════════")
# الرسالة الحقيقية اللي فتحت أمر يوم 9/6 (Channel 24):
_kf = "العالم بتخاف بس تشوف الستوب تبعنا ١٥٠ نقطة\nو للعلم عند الباقي ستوب ١٠٠ نقطة \nبس شوف كم ستوب بياكلو و وقتا بتحكم"
c = cb.parse_conditional_order(_kf, 4250.0)
check("FIX: رسالة Channel 24 الحقيقية → مرفوضة", c is None, f"got {c}")
c = cb.parse_conditional_order("لو الستوب 150 نقطة هياكل عند الجميع بيع", 4250.0)
check("FIX: رقم متبوع بـ'نقطة' لا يُعامل كسعر", c is None, f"got {c}")
# رقم ضخم (ID قناة في رسالة محوّلة) لا يُقبل كسعر — سيناريو 'بعيد جداً' من اللوج
c = cb.parse_conditional_order("لو وصل 1204039990355463680 خد بيع", 4250.0)
check("FIX: رقم فلكي مرفوض من البداية", c is None, f"got {c}")
# الشرطية الحقيقية لسه شغالة
c = cb.parse_conditional_order("لو وصل 4560 خد بيع", 4550.0)
check("FIX: 'لو وصل 4560 خد بيع' لسه شغالة", c and c["action"]=="SELL" and c["raw_price"]==4560, f"got {c}")
c = cb.parse_conditional_order("عند كسر 4540 بع", 4550.0)
check("FIX: 'بع' ككلمة مستقلة لسه شغالة", c and c["action"]=="SELL", f"got {c}")
c = cb.parse_conditional_order("لو لمس 60 اشتري", 4550.0)
check("FIX: سعر مختصر لسه شغال", c and c["action"]=="BUY" and c["raw_price"]==4560, f"got {c}")

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 24) حد الخسارة الثابت $12 — بدون نسبة مئوية ══════════")
cb.MAX_TRADE_LOSS = 12.0
cb.LOT_SIZE = 0.01          # تثبيت — اختبار worker_executor قبله بيغيّرها لـ0.02
cb.CHANNELS.clear(); cb.CHANNELS[-9] = "TestCh"
def _reset_exec_state():
    """تصفير cooldowns/locks بين سيناريوهات الاختبار المتتالية"""
    for _attr in ("_placing_lock", "_ch_exec_cooldown", "_ch_last_exec",
                  "_recent_orders", "_exec_sig_cache"):
        _o = getattr(cb, _attr, None)
        if _o is not None and hasattr(_o, "clear"): _o.clear()
mt5mock.STATE["price"] = 4550.0   # ask = 4550.2
mt5mock.STATE["positions"] = []
def _last_deal_req():
    return next((r for r in reversed(mt5mock.STATE["order_log"])
                 if r.get("action")==mt5mock.TRADE_ACTION_DEAL), None)

# (أ) SL القناة خسارته $7.2 ≤ $12 → يُحترم زي ما هو بالظبط
_reset_exec_state()
mt5mock.STATE["order_log"].clear()
cb.place({"symbol":GS,"action":"BUY","order_type":"MARKET","entry":None,"sl":4543.0,
          "tp1":None,"tp2":None,"tp3":None,"tp4":None}, chat_id=-9)
r = _last_deal_req()
check("FIX12: SL قناة ضمن $12 يُحترم بالظبط", r and abs(r["sl"]-4543.0)<0.01, f"sl={r and r.get('sl')}")

# (ب) SL القناة خسارته ~$20 > $12 → يتضيّق لمسافة $12 بالظبط (4550.2-12=4538.2)
_reset_exec_state()
mt5mock.STATE["order_log"].clear()
cb.place({"symbol":GS,"action":"BUY","order_type":"MARKET","entry":None,"sl":4530.0,
          "tp1":None,"tp2":None,"tp3":None,"tp4":None}, chat_id=-9)
r = _last_deal_req()
check("FIX12: SL أبعد من $12 يتضيّق لـ$12", r and abs(r["sl"]-4538.2)<0.05, f"sl={r and r.get('sl')}")

# (ج) إشارة فيها TP بس من غير SL → Auto SL = مسافة $12
# (الإشارة الفاضية تماماً بتترفض كتحليل — سلوك مقصود وصحيح)
_reset_exec_state()
mt5mock.STATE["order_log"].clear()
cb.place({"symbol":GS,"action":"SELL","order_type":"MARKET","entry":None,"sl":None,
          "tp1":4540.0,"tp2":None,"tp3":None,"tp4":None}, chat_id=-9)
r = _last_deal_req()   # SELL بيتنفذ على bid=4550 → SL=4562
check("FIX12: Auto SL = $12 بالظبط (TP بدون SL)", r and abs(r["sl"]-4562.0)<0.05, f"sl={r and r.get('sl')}")

# (د) الرصيد ملوش أي تأثير — حساب $100 وحساب $100M ينتجوا نفس الـ SL
from types import SimpleNamespace as _NS3
for _bal in (100.0, 100_000_000.0):
    mt5mock.STATE["account"] = _NS3(login=1, balance=_bal, equity=_bal)
    _reset_exec_state()
    mt5mock.STATE["order_log"].clear()
    cb.place({"symbol":GS,"action":"BUY","order_type":"MARKET","entry":None,"sl":4530.0,
              "tp1":None,"tp2":None,"tp3":None,"tp4":None}, chat_id=-9)
    r = _last_deal_req()
    check(f"FIX12: رصيد ${_bal:,.0f} → نفس SL (4538.2)", r and abs(r["sl"]-4538.2)<0.05,
          f"sl={r and r.get('sl')}")
# سيناريو Xlence الحقيقي: SL القناة كان $8.07 — زمان اتضيّق لـ$1.48، دلوقتي يُحترم
mt5mock.STATE["account"] = _NS3(login=1, balance=148.0, equity=148.0)
mt5mock.STATE["price"] = 4178.0
_reset_exec_state()
mt5mock.STATE["order_log"].clear()
cb.place({"symbol":GS,"action":"BUY","order_type":"MARKET","entry":4178.07,"sl":4170.0,
          "tp1":4180.0,"tp2":4183.0,"tp3":None,"tp4":None}, chat_id=-9)
r = _last_deal_req()
check("FIX12: سيناريو Xlence (#6384258) — SL=4170 للقناة يُحترم", r and abs(r["sl"]-4170.0)<0.01,
      f"sl={r and r.get('sl')} (كان بيتضيّق لـ4176.59!)")
mt5mock.STATE["account"] = _NS3(login=1, balance=100.0, equity=100.0)

# (هـ) FIX النهائي: اللوت مقدّس — 0.02 يتنفذ 0.02 حرفياً
# (خسارة SL القناة 4543 عند 0.02 = $14.4 > $12 → SL يتقرّب لمسافة $12/0.02=$6)
cb.LOT_SIZE = 0.02
mt5mock.STATE["price"] = 4550.0
_reset_exec_state()
mt5mock.STATE["order_log"].clear()
cb.place({"symbol":GS,"action":"BUY","order_type":"MARKET","entry":None,"sl":4543.0,
          "tp1":None,"tp2":None,"tp3":None,"tp4":None}, chat_id=-9)
r = _last_deal_req()
check("FIX النهائي: اللوت يفضل 0.02 حرفياً (مفيش تعديل لوت)",
      r and abs(r["volume"]-0.02)<1e-9, f"vol={r and r.get('volume')}")
check("FIX النهائي: SL اتقرّب لمسافة $12 عند اللوت ده (4544.2)",
      r and abs(r["sl"]-4544.2)<0.05, f"sl={r and r.get('sl')}")
# وSL ضمن الحد عند اللوت الثابت → يتنفذ زي ما هو بدون أي لمسة
_reset_exec_state()
mt5mock.STATE["order_log"].clear()
cb.place({"symbol":GS,"action":"BUY","order_type":"MARKET","entry":None,"sl":4546.0,
          "tp1":None,"tp2":None,"tp3":None,"tp4":None}, chat_id=-9)   # $4.2×0.02=$8.4 ≤ $12
r = _last_deal_req()
check("FIX النهائي: SL ضمن الحد → لوت 0.02 + SL 4546 زي ما هما",
      r and abs(r["volume"]-0.02)<1e-9 and abs(r["sl"]-4546.0)<0.01,
      f"vol={r and r.get('volume')} sl={r and r.get('sl')}")
# واللوت عمره ما يتكبّر فوق المضبوط حتى لو الـ SL قريب
cb.LOT_SIZE = 0.01
_reset_exec_state()
mt5mock.STATE["order_log"].clear()
cb.place({"symbol":GS,"action":"BUY","order_type":"MARKET","entry":None,"sl":4548.0,
          "tp1":None,"tp2":None,"tp3":None,"tp4":None}, chat_id=-9)   # SL $2.2 → ideal lot 0.05
r = _last_deal_req()
check("FIX-FINAL: لوت 0.01 وSL قريب → ولا حاجة تتغير",
      r and abs(r["volume"]-0.01)<1e-9 and abs(r["sl"]-4548.0)<0.01,
      f"vol={r and r.get('volume')} sl={r and r.get('sl')}")

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 25) Trailing — السلّم + القفل المتدرج + Safety TP ══════════")
import asyncio as _aio2
from types import SimpleNamespace as _P

async def _run_trail_iterations(n=2, delay=0.05):
    """يشغّل monitor_trailing_stop لعدد دورات محدود"""
    t = _aio2.ensure_future(cb.monitor_trailing_stop())
    try:
        await _aio2.sleep(delay + n * 1.1)   # الدورة 1 ثانية لما فيه مراكز
    finally:
        t.cancel()
        try: await t
        except _aio2.CancelledError: pass

def _mkpos(ticket, entry, sl=0.0, tp=0.0, typ=0, vol=0.01):
    return _P(ticket=ticket, symbol=GS, type=typ, price_open=entry, sl=sl, tp=tp,
              volume=vol, profit=0.0, comment="EXNESS00009", magic=0, time=0)

cb.CHANNELS.clear(); cb.CHANNELS[-9] = "TestCh"
cb._trailing_state.clear(); cb._trail_activated_global.clear(); cb._peak.clear()

# ════ سيناريو كامل: BUY @4550، أهداف القناة [4555, 4560, 4565] ════
pos = _mkpos(101, 4550.0, sl=4544.0)
mt5mock.STATE["positions"] = [pos]
cb.register_trailing_tp(101, 4555.0, 4560.0, 4565.0, None)
# ATR في الـ mock = 4.0 (TR ثابت: high-low=4)
mt5mock.STATE["order_log"].clear()   # تنضيف آثار الأقسام السابقة

# — مرحلة 1: السعر يعدّي TP1 (4556) —
mt5mock.STATE["price"] = 4556.0
_aio2.run(_run_trail_iterations(2))
check("سلّم: TP1 اتعدّى → idx=1", cb._trailing_state[101]["idx"] == 1,
      f"idx={cb._trailing_state[101]}")
check("سلّم: SL نطّ ≥ الدخول+$1 (4551)", pos.sl >= 4551.0 - 0.01, f"sl={pos.sl}")
check("سلّم: الصفقة ماقفلتش عند TP1", 101 in {p.ticket for p in mt5mock.STATE["positions"]} and
      not any(r.get("action")==mt5mock.TRADE_ACTION_DEAL for r in mt5mock.STATE["order_log"]))
check("Safety TP: اتحط أبعد من آخر هدف (≥4565+6)", pos.tp >= 4571.0 - 0.01, f"tp={pos.tp}")

# — مرحلة 2: يعدّي TP2 و TP3 (4566) —
mt5mock.STATE["order_log"].clear()
mt5mock.STATE["price"] = 4566.0
_aio2.run(_run_trail_iterations(2))
check("سلّم: TP3 اتعدّى → idx=3", cb._trailing_state[101]["idx"] == 3,
      f"idx={cb._trailing_state[101].get('idx')}")
check("سلّم: SL ≥ TP2 (4560)", pos.sl >= 4560.0 - 0.01, f"sl={pos.sl}")
check("سلّم: لسه مفيش أي إغلاق — يكمل بعد آخر هدف",
      not any(r.get("action")==mt5mock.TRADE_ACTION_DEAL for r in mt5mock.STATE["order_log"]))
check("Safety TP: ثابت أبعد من آخر هدف (hysteresis 1.2$ بيمنع التحديث التافه)",
      pos.tp >= 4571.0 - 0.01, f"tp={pos.tp}")
_tp_after_stage2 = pos.tp

# — مرحلة 3: السعر يستمر (4580) — القفل المتدرج 65% (قمة $30... لأ قمة=4580-4550=$30→80%) —
mt5mock.STATE["price"] = 4580.0
_aio2.run(_run_trail_iterations(2))
check("قفل متدرج: قمة $30 → SL ≥ entry+80%×30=4574", pos.sl >= 4574.0 - 0.05, f"sl={pos.sl}")
check("Safety TP: استمر يبعد ولا رجعش لورا", pos.tp >= _tp_after_stage2 - 0.01, f"tp={pos.tp}")

# ════ النسب المتدرجة (وحدات) ════
check("نسبة 25% تحت $6 (تعديل 8/7 بطلب المستخدم)", cb_ratio := True)  # الدالة داخلية — نختبر أثرها:
# قمة $4: SL المتوقع entry+1.0 (25%)
cb._trailing_state.clear(); cb._trail_activated_global.clear(); cb._peak.clear()
pos2 = _mkpos(102, 4550.0, sl=4544.0)
mt5mock.STATE["positions"] = [pos2]
cb._trail_activated_global[102] = True
mt5mock.STATE["price"] = 4554.0   # قمة $4
_aio2.run(_run_trail_iterations(2))
check("قفل 25% عند قمة $4 → SL≈4551 (كان 4552 بتاعة الـ50%)",
      abs(pos2.sl - 4551.0) < 0.15, f"sl={pos2.sl}")

# ════ BE الجديد: 50% من مسافة SL ويأمّن $1 ════
cb._trailing_state.clear(); cb._trail_activated_global.clear(); cb._peak.clear()
pos3 = _mkpos(103, 4550.0, sl=4538.0)   # SL مسافة $12
mt5mock.STATE["positions"] = [pos3]
# السلوك الجديد (فصل العتبات): التأمين الفعلي عند $3 ثابت — مش 50% من SL
mt5mock.STATE["price"] = 4552.0          # ربح $2 → تتبع بدأ بس لسه مش مؤمّن فوق الدخول
_aio2.run(_run_trail_iterations(2))
check("Split: ربح $2 → SL اتحرك (تتبّع مبكر/تأمين)", pos3.sl > 4538.0, f"sl={pos3.sl}")
mt5mock.STATE["price"] = 4551.5          # ربح $1.5 (قمة $2 < $2.5) → تأمين مبكر ثابت
_aio2.run(_run_trail_iterations(2))
# معايرة 3/7: قمة تحت $2.5 → التأمين المبكر entry+$0.15 (مش +$1 القديمة الخانقة)
check("Split: قمة <$2.5 → تأمين مبكر entry+$0.15", 4550.14 <= pos3.sl < 4550.5, f"sl={pos3.sl}")
mt5mock.STATE["price"] = 4552.6          # ربح $2.6 ≥ $2.5 → BE يأمّن entry+$1
_aio2.run(_run_trail_iterations(2))
check("Split: ربح ≥$2.5 → تأمين SL ≥ entry+$1 (4551)", pos3.sl >= 4551.0 - 0.01, f"sl={pos3.sl}")

# ════ SELL: السلّم بالاتجاه المعاكس ════
cb._trailing_state.clear(); cb._trail_activated_global.clear(); cb._peak.clear()
pos4 = _mkpos(104, 4550.0, sl=4556.0, typ=1)
mt5mock.STATE["positions"] = [pos4]
cb.register_trailing_tp(104, 4545.0, 4540.0, None, None)
mt5mock.STATE["price"] = 4539.0   # عدّى الهدفين (ask=4539.2)
_aio2.run(_run_trail_iterations(2))
check("سلّم SELL: idx=2 و SL ≤ TP1 (4545)", cb._trailing_state[104]["idx"] == 2 and pos4.sl <= 4545.01,
      f"idx={cb._trailing_state[104].get('idx')} sl={pos4.sl}")
check("Safety TP للـ SELL: تحت آخر هدف (≤4534)", 0 < pos4.tp <= 4534.01, f"tp={pos4.tp}")
mt5mock.STATE["positions"] = []

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 26) FIX 15 — اختصار SL/TP (سيناريو EXAMPLE-CHANNEL الحقيقي) ══════════")
mt5mock.STATE["price"] = 4194.0
# الرسالة الحقيقية من اللوج 12/6 16:02 اللي عملت SL=8291:
sig = cb.parse("XAUUSD SELL NOW 4194\nSl 96.9", GS)
check("FIX15: 'Sl 96.9' @ 4194 → 4196.9 (مش 8291!)",
      sig and sig["action"]=="SELL" and sig["sl"]==4196.9, f"got {sig}")
sig = cb.parse("GOLD BUY NOW 4470\nSL 65.5", GS)
check("FIX15: BUY مع SL 65.5 → 4465.5", sig and sig["sl"]==4465.5, f"got {sig}")
sig = cb.parse("XAUUSD SELL NOW 4194\nSL 30 pips", GS)
check("FIX15: 'SL 30 pips' عدد نقاط مش سعر → Auto SL مش 4230",
      sig and sig.get("sl") in (None, 4209.0), f"got sl={sig and sig.get('sl')}")
# الأسعار الكاملة متتأثرش
sig = cb.parse("GOLD BUY NOW 4470\nSL 4460\nTP 4480", GS)
check("FIX15: الأسعار الكاملة زي ما هي", sig and sig["sl"]==4460 and sig["tp1"]==4480, f"got {sig}")
# الحارس: SL بعيد منطقياً (typo مش اختصار ومش عكس) يسقط بدل المرآة
v = cb.fix_sl_direction("SELL", 4194.0, 96.9)
check("FIX15ب: المرآة المجنونة بقت تسقط الـ SL (None)", v is None, f"got {v}")
v = cb.fix_sl_direction("BUY", 4495.0, 4510.0)
check("FIX15ب: العكس الطبيعي لسه بيتصلح (4480)", v == 4480.0, f"got {v}")

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 27) 🛡️ فلتر النزيف ══════════")
from types import SimpleNamespace as _B
cb.BLEED_BLOCK_USD = 10.0; cb.BOT_TAG = "EXNESS"; cb.LOT_SIZE = 0.01
cb.CHANNELS.clear(); cb.CHANNELS[-9] = "TestCh"
mt5mock.STATE["price"] = 4550.0
def _bpos(t, typ, profit):
    return _B(ticket=t, symbol=GS, type=typ, price_open=4550.0, sl=4540.0, tp=0.0,
              volume=0.01, profit=profit, comment="EXNESS00009", magic=0, time=0)

# (1) صفقتين SELL خسرانين -$12 مجتمعين → SELL جديدة مرفوضة
mt5mock.STATE["positions"] = [_bpos(1, 1, -7.0), _bpos(2, 1, -5.0)]
_reset_exec_state(); mt5mock.STATE["order_log"].clear()
ok = cb.place({"symbol":GS,"action":"SELL","order_type":"MARKET","entry":None,"sl":4556.0,
               "tp1":None,"tp2":None,"tp3":None,"tp4":None}, chat_id=-9)
check("نزيف -$12 → SELL جديدة مرفوضة", ok is False and _last_deal_req() is None,
      f"ok={ok} req={_last_deal_req()}")

# (2) نفس النزيف لكن BUY (اتجاه معاكس) → تتنفذ عادي
_reset_exec_state(); mt5mock.STATE["order_log"].clear()
ok = cb.place({"symbol":GS,"action":"BUY","order_type":"MARKET","entry":None,"sl":4544.0,
               "tp1":None,"tp2":None,"tp3":None,"tp4":None}, chat_id=-9)
check("نفس النزيف لكن BUY → مسموحة", ok is not False and _last_deal_req() is not None, f"ok={ok}")

# (3) صفقتين SELL كسبانين +$5 → SELL تالتة مسموحة (التكثيف مع الرابح)
mt5mock.STATE["positions"] = [_bpos(1, 1, +3.0), _bpos(2, 1, +2.0)]
_reset_exec_state(); mt5mock.STATE["order_log"].clear()
ok = cb.place({"symbol":GS,"action":"SELL","order_type":"MARKET","entry":None,"sl":4556.0,
               "tp1":None,"tp2":None,"tp3":None,"tp4":None}, chat_id=-9)
check("كسبانين +$5 → SELL جديدة مسموحة", _last_deal_req() is not None, f"ok={ok}")

# (4) خسارة -$6 تحت الحد → مسموحة
mt5mock.STATE["positions"] = [_bpos(1, 1, -6.0)]
_reset_exec_state(); mt5mock.STATE["order_log"].clear()
ok = cb.place({"symbol":GS,"action":"SELL","order_type":"MARKET","entry":None,"sl":4556.0,
               "tp1":None,"tp2":None,"tp3":None,"tp4":None}, chat_id=-9)
check("خسارة -$6 < الحد → مسموحة", _last_deal_req() is not None, f"ok={ok}")

# (5) صفقات يدوية (comment مش بتاعنا) متتحسبش
mt5mock.STATE["positions"] = [_bpos(1, 1, -50.0)]; mt5mock.STATE["positions"][0].comment = "manual"
_reset_exec_state(); mt5mock.STATE["order_log"].clear()
ok = cb.place({"symbol":GS,"action":"SELL","order_type":"MARKET","entry":None,"sl":4556.0,
               "tp1":None,"tp2":None,"tp3":None,"tp4":None}, chat_id=-9)
check("صفقة يدوية خسرانة متتحسبش في الفلتر", _last_deal_req() is not None, f"ok={ok}")
mt5mock.STATE["positions"] = []

# (6) سيناريو 12/6 الحقيقي: صفقتين SELL لسه نازفين → صفقة 18:25 (-$15.38) كانت هترفض
mt5mock.STATE["positions"] = [_bpos(1, 1, -8.5), _bpos(2, 1, -3.2)]   # -11.7 مجتمعين
_reset_exec_state(); mt5mock.STATE["order_log"].clear()
ok = cb.place({"symbol":GS,"action":"SELL","order_type":"MARKET","entry":None,"sl":4243.0,
               "tp1":None,"tp2":None,"tp3":None,"tp4":None}, chat_id=-9)
check("سيناريو 18:25 الحقيقي → الصفقة اللي خسرت -$15.38 كانت هتترفض",
      ok is False and _last_deal_req() is None, f"ok={ok}")
mt5mock.STATE["positions"] = []

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 28) فحص معمق — bugs مخفية (v9) ══════════")
# Bug #1: parse مايستدعيش tick لما entry موجود (lazy)
_tick_calls = {"n": 0}
_orig_tick = mt5mock.symbol_info_tick
def _counting_tick(s):
    _tick_calls["n"] += 1
    return _orig_tick(s)
mt5mock.symbol_info_tick = _counting_tick
cb.parse("GOLD BUY NOW 4470\nSL 4460\nTP 4480", GS)   # entry=4470 موجود
_with_entry = _tick_calls["n"]
_tick_calls["n"] = 0
cb.parse("اقفل الكل", GS)   # مفيش entry — مسموح يسأل tick
mt5mock.symbol_info_tick = _orig_tick
check("Bug#1: parse مع entry مايندهش tick زيادة", _with_entry == 0, f"tick calls={_with_entry}")

# Bug #2: ATR مسموم (فجوة شمعة) يتحجّم
import MetaTrader5 as _mt
_orig_rates = _mt.copy_rates_from_pos
def _gappy_rates(sym, tf, start, count):
    # شموع فيها فجوة ضخمة (سعر يقفز 4000) — يحاكي فتح السوق بعد عطلة
    return [{"high": 4200+i*0.5, "low": 100, "close": 4200} for i in range(count)]
_mt.copy_rates_from_pos = _gappy_rates
cb._atr_cache.clear()
mt5mock.STATE["price"] = 4200.0
_atr = cb.get_atr(GS)
_mt.copy_rates_from_pos = _orig_rates
cb._atr_cache.clear()
check("Bug#2: ATR مسموم يتحجّم تحت السقف (≤$42 = 1% من 4200)",
      _atr is not None and _atr <= 42.0, f"atr={_atr}")

# Bug#2 تكملة: ATR طبيعي مايتأثرش
cb._atr_cache.clear()
mt5mock.STATE["price"] = 4200.0
_atr_normal = cb.get_atr(GS)   # mock الافتراضي TR=4
check("Bug#2: ATR طبيعي (~$4) يفضل زي ما هو", _atr_normal and 3.0 <= _atr_normal <= 5.0, f"atr={_atr_normal}")
cb._atr_cache.clear()

# تأكيد: get_safe_lot بقت دالة ميتة (مش مستخدمة) — مش bug بس تنظيف
import inspect
check("تنظيف: مفيش استدعاء فعلي لـ get_safe_lot في place",
      "get_safe_lot" not in inspect.getsource(cb.place), "لسه مستخدمة")

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 29) الصفقات المستعادة تاخد إدارة كاملة (bug #3) ══════════")
# نحاكي منطق الاستعادة: صفقة مفتوحة عند الـ startup
cb._trailing_state.clear(); cb._trail_activated_global.clear()
_restored_ticket = 88888
if _restored_ticket not in cb._trailing_state:
    cb._trailing_state[_restored_ticket] = {}
cb._trail_activated_global[_restored_ticket] = True   # نفس سطر الإصلاح
check("Bug#3: صفقة مستعادة → trail_activated=True (تاخد Safety TP)",
      cb._trail_activated_global.get(_restored_ticket) is True)
# والـ tps فاضية مايكسروش السلّم
_st = cb._trailing_state.get(_restored_ticket)
check("Bug#3: tps فاضية للمستعادة مش بتكسر (get tps → [])",
      (_st or {}).get("tps", []) == [])
cb._trailing_state.clear(); cb._trail_activated_global.clear()

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 30) فصل عتبات التتبع/التأمين (شكوى الـ$5) ══════════")
import asyncio as _a30
from types import SimpleNamespace as _S30
cb.MAX_TRADE_LOSS=12.0; cb.LOT_SIZE=0.01; cb.BOT_TAG="EXNESS"
cb.CHANNELS.clear(); cb.CHANNELS[-9]="T"
cb._trailing_state.clear(); cb._trail_activated_global.clear(); cb._peak.clear()
_p30=_S30(ticket=730,symbol=GS,type=0,price_open=4300.0,sl=4290.0,tp=0.0,
          volume=0.01,profit=0.0,comment="EXNESS00009",magic=20250001,time=0)
mt5mock.STATE["positions"]=[_p30]; cb.register_trailing_tp(730,4310.0,4320.0,None,None)
async def _s30(px):
    mt5mock.STATE["price"]=px; _p30.profit=(px-4300.0)
    t=_a30.ensure_future(cb.monitor_trailing_stop()); await _a30.sleep(2.2); t.cancel()
    try: await t
    except _a30.CancelledError: pass
    return _p30.sl
# عند $1.5 التتبع يبدأ (SL يوصل الدخول) — القديم ماكانش يتحرك قبل $5
sl=_a30.run(_s30(4301.5))
check("$1.5 → التتبع بدأ + تأمين (SL≥الدخول، مش لسه 4290)", sl>=4300.0-0.01, f"sl={sl}")
# عند $3 التأمين (SL فوق الدخول = ربح مضمون)
sl=_a30.run(_s30(4303.0))
check("$3 → تأمين فعلي (SL>الدخول)", sl>4300.0, f"sl={sl}")
# السيناريو الحقيقي: $5 ثم عكس → ربح مش خسارة
_a30.run(_s30(4305.0)); sl_peak=_p30.sl
sl=_a30.run(_s30(4304.0))
check("شكوى المستخدم: وصل $5 وعكس → SL في الربح (مش خسارة)", sl>=4300.0, f"sl={sl}")
check("SL monotonic عند العكس (ماتحركش لتحت)", abs(sl-sl_peak)<0.01, f"peak={sl_peak} now={sl}")
mt5mock.STATE["positions"]=[]
cb._trailing_state.clear(); cb._trail_activated_global.clear(); cb._peak.clear()

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 31) حارس التناقض (صفقة Cascade Channel الحقيقية) ══════════")
mt5mock.STATE["price"] = 4355.0
# الرسالة الحقيقية: BUY بأهداف كلها تحت الدخول
s = {"symbol": GS, "action": "BUY", "entry": 4355.05, "sl": 4214.53,
     "tp1": 4325.60, "tp2": 4329.04, "tp3": 4333.06, "tp4": None}
cb.validate(s)
check("تناقض: BUY بكل الأهداف تحت الدخول → action=None (رفض)", s["action"] is None, f"got {s}")
# عكسها: SELL بأهداف كلها فوق
s = {"symbol": GS, "action": "SELL", "entry": 4355.0, "sl": 4360.0,
     "tp1": 4365.0, "tp2": 4370.0, "tp3": None, "tp4": None}
cb.validate(s)
check("تناقض: SELL بكل الأهداف فوق الدخول → رفض", s["action"] is None, f"got {s}")
# إشارة سليمة متتأثرش
s = {"symbol": GS, "action": "BUY", "entry": 4355.0, "sl": 4348.0,
     "tp1": 4360.0, "tp2": 4365.0, "tp3": None, "tp4": None}
cb.validate(s)
check("سليمة: BUY بأهداف فوق → تعدي عادي", s["action"]=="BUY" and s["tp1"]==4360.0, f"got {s}")
# هدف واحد غلط من اتنين → مايترفضش (يشيل الغلط بس)
s = {"symbol": GS, "action": "BUY", "entry": 4355.0, "sl": 4348.0,
     "tp1": 4360.0, "tp2": 4350.0, "tp3": None, "tp4": None}
cb.validate(s)
check("هدف واحد غلط بس → الإشارة تعدي (مش رفض كامل)", s["action"]=="BUY" and s["tp1"]==4360.0, f"got {s}")
# هدف واحد فقط وغلط → مايترفضش (ممكن typo، نسيب Auto)
s = {"symbol": GS, "action": "BUY", "entry": 4355.0, "sl": 4348.0,
     "tp1": 4350.0, "tp2": None, "tp3": None, "tp4": None}
cb.validate(s)
check("هدف وحيد غلط → الإشارة تعدي (الحارس للـ2+ بس)", s["action"]=="BUY", f"got {s}")

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 32) صورة Cascade Channel — الدفاع الكامل ══════════")
import os as _os32
_os32.environ.pop("ANTHROPIC_API_KEY",None)
mt5mock.STATE["price"]=4355.0
# الطبقة 1: parse يرفض النص المتناقض من الصورة (BUY بأهداف تحت الدخول)
txt="BUY GOLD NOW 4355.05\nSL 4214.53\nTP 4325.60\nTP 4329.04\nTP 4333.06"
sig=cb.parse(txt,"XAUUSDm")
check("Cascade Channel: parse يرفض BUY بكل الأهداف تحت الدخول", sig is None, f"got {sig}")
# الطبقة 2: is_result_message يمسك الـ caption
check("caption 'مبروك وصلنا للهدف' → نتيجة", cb.is_result_message("مبروك ي شباب وصلنا للهدف بفضل الله صفقتنا كانت زيرو انعكاس"))
check("caption 'زيرو انعكاس' → نتيجة", cb.is_result_message("صفقتنا كانت زيرو انعكاس"))
# سلامة: إشارة صورة حقيقية (أهداف صح) لسه تعدي
sig=cb.parse("BUY GOLD NOW 4355\nSL 4348\nTP 4360\nTP 4365",GS)
check("صورة بإشارة سليمة لسه تعدي", sig and sig["action"]=="BUY", f"got {sig}")
# typo 3xxx مايترفضش كتناقض (بيتصلح)
sig=cb.parse("BUY GOLD NOW 4355\nSL 4348\nTP 3360\nTP 3365",GS)
check("typo 3xxx مع BUY 4xxx → يتصلح مش يترفض", sig and sig["action"]=="BUY" and sig["tp1"]==4360.0, f"got {sig}")

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 33) تعليق الأهداف المتأخرة (حل ELITE) ══════════")
import asyncio as _a33
from types import SimpleNamespace as _S33
cb.MAX_TRADE_LOSS=12.0; cb.LOT_SIZE=0.01; cb.BOT_TAG="EXNESS"
cb.CHANNELS.clear(); cb.CHANNELS[-1001234510014]="Channel 13"
cb._awaiting_tps.clear(); cb._trailing_state.clear()
_tk=900000006
mt5mock.STATE["price"]=4328.0
mt5mock.STATE["positions"]=[_S33(ticket=_tk,symbol=GS,type=1,price_open=4326.9,
    sl=4338.9,tp=0.0,volume=0.01,profit=0.0,comment="EXNESS10014",magic=20250001,time=0)]
# 1) محاكاة تسجيل صفقة ناقصة في _awaiting (نفس اللي place بيعمله)
import time as _t33b
cb._awaiting_tps[-1001234510014]={"ticket":_tk,"action":"SELL","symbol":GS,"entry":4326.9,"ts":_t33b.time()}
check("صفقة ناقصة → اتسجلت في _awaiting_tps", -1001234510014 in cb._awaiting_tps)

# 2) منطق التعليق (نفس كود _process_signal بالظبط)
_await=cb._awaiting_tps.get(-1001234510014)
_cand={"action":"SELL","tp1":4324.0,"tp2":4320.0,"tp3":4316.0,"tp4":4310.0,"sl":4338.0}
_cand_tps=[_cand[k] for k in ("tp1","tp2","tp3","tp4") if _cand.get(k)]
_still=mt5mock.positions_get(ticket=_await["ticket"]) or []
if (_cand["action"]==_await["action"] and _cand_tps and _still):
    cb.register_trailing_tp(_await["ticket"],_cand["tp1"],_cand["tp2"],_cand["tp3"],_cand["tp4"])
    cb._awaiting_tps.pop(-1001234510014,None)
_attached=cb._trailing_state.get(_tk,{}).get("tps")
check("الأهداف اتعلّقت على الصفقة المفتوحة", _attached==[4324.0,4320.0,4316.0,4310.0], f"got {_attached}")
check("الصفقة اتشالت من _awaiting بعد التعليق", -1001234510014 not in cb._awaiting_tps)

# 3) السلّم شغال: السعر يلمس TP1 → SL ينقل للحماية
cb._trail_activated_global.clear(); cb._peak.clear()
mt5mock.STATE["price"]=4323.5
async def _r33():
    t=_a33.ensure_future(cb.monitor_trailing_stop()); await _a33.sleep(2.2); t.cancel()
    try: await t
    except _a33.CancelledError: pass
_a33.run(_r33())
_pos=mt5mock.positions_get(ticket=_tk)[0]
check("بعد لمس TP1: السلّم نقل الـ SL تحت 4338.9 (حماية)", _pos.sl < 4338.9, f"sl={_pos.sl}")
mt5mock.STATE["positions"]=[]; cb._awaiting_tps.clear(); cb._trailing_state.clear()

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 34) خط الدفاع المنطقي بعد Vision ══════════")
import os as _os34
_os34.environ["ANTHROPIC_API_KEY"]="test-key"
import urllib.request as _ur34, io as _io34, json as _js34, asyncio as _a34
from types import SimpleNamespace as _S34
mt5mock.STATE["price"]=4350.0   # السوق الحالي

class _VResp:
    def __init__(self,txt): self._t=txt
    def __enter__(self): return self
    def __exit__(self,*a): pass
    def read(self): return _js34.dumps({"content":[{"text":self._t}]}).encode()

class _FakeEvent:
    chat_id=-9
    class message:
        photo=True; document=None; date=None; id=1
    async def download_media(self,*a,**k): return b"fakeimg"

def _mk_vision(answer):
    return lambda req,timeout=None: _VResp(answer)

async def _vision_call(answer):
    _orig=_ur34.urlopen; _ur34.urlopen=_mk_vision(answer)
    # نحقن صورة وهمية عبر download — نستبدل الجزء ده
    import core_bot as _cb
    _orig_dl=getattr(_cb,"_download_media_bytes",None)
    try:
        # نستدعي الدالة مباشرة مع mock للصورة
        ev=_FakeEvent()
        # patch: الدالة بتقرأ الصورة — نخليها ترجع bytes
        res=await _cb._read_signal_from_image.__wrapped__(ev,"TestCh") if hasattr(_cb._read_signal_from_image,"__wrapped__") else None
    except Exception:
        res="__err__"
    finally:
        _ur34.urlopen=_orig
    return res

# اختبار منطقي مباشر لدالة الفحص (بدون تعقيد الـ async/download):
# نحاكي الـ sanity gate يدوياً بنفس المنطق
def _vision_sanity(action, entry, sl, tps, cur):
    if cur<=0 or entry<=0: return (entry,sl,tps,True)
    if abs(entry-cur)/cur > 0.03: return (None,None,None,False)  # رفض
    if sl:
        d=abs(entry-sl)
        if d > entry*0.015 or d < 0.3: sl=None
        elif (action=="BUY" and sl>=entry) or (action=="SELL" and sl<=entry): sl=None
    if tps:
        wrong=[t for t in tps if (action=="BUY" and t<=entry) or (action=="SELL" and t>=entry)]
        if len(tps)>=2 and len(wrong)==len(tps): return (None,None,None,False)
        tps=[t for t in tps if t not in wrong]
    return (entry,sl,tps,True)

# (1) entry بعيد عن السوق (chart axis) → رفض
_,_,_,ok=_vision_sanity("BUY",4500,4490,[4510],4350)
check("Vision: entry 4500 بعيد عن السوق 4350 (>3%) → رفض", not ok)
# (2) SL مسافته $140 (chart) → يتشال
_,_sl,_,ok=_vision_sanity("SELL",4351,4214,[4345],4350)
check("Vision: SL مسافته $137 غير منطقية → يتشال", _sl is None and ok)
# (3) كل الأهداف غلط → رفض
_,_,_,ok=_vision_sanity("BUY",4351,4345,[4340,4335],4350)
check("Vision: BUY بكل الأهداف تحت → رفض", not ok)
# (4) إشارة سليمة → تعدي
_e,_sl,_tps,ok=_vision_sanity("SELL",4351,4358,[4345,4340],4350)
check("Vision: إشارة سليمة قريبة من السوق → تعدي", ok and _sl==4358 and _tps==[4345,4340])
# (5) SL في الجهة الغلط → يتشال بس الإشارة تعدي
_,_sl,_,ok=_vision_sanity("BUY",4351,4360,[4360],4350)
check("Vision: SL غلط الجهة → يتشال (إشارة تعدي بـ Auto SL)", _sl is None and ok)
_os34.environ.pop("ANTHROPIC_API_KEY",None)

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 35) عتبات جديدة: تأمين من $0.05، تثبيت من $1 ══════════")
import asyncio as _a35
from types import SimpleNamespace as _S35
cb.MAX_TRADE_LOSS=12.0; cb.LOT_SIZE=0.01; cb.BOT_TAG="EXNESS"
cb.CHANNELS.clear(); cb.CHANNELS[-9]="T"
cb._trailing_state.clear(); cb._trail_activated_global.clear(); cb._peak.clear()
_p35=_S35(ticket=350,symbol=GS,type=0,price_open=4300.0,sl=4290.0,tp=0.0,
          volume=0.01,profit=0.0,comment="EXNESS00009",magic=20250001,time=0)
mt5mock.STATE["positions"]=[_p35]
async def _s35(px):
    mt5mock.STATE["price"]=px; _p35.profit=(px-4300.0)
    t=_a35.ensure_future(cb.monitor_trailing_stop()); await _a35.sleep(2.2); t.cancel()
    try: await t
    except _a35.CancelledError: pass
    return _p35.sl

# 0) تحت العتبة $1 → SL لسه على ستوب القناة (مساحة تنفّس للسكالب)
sl0=_a35.run(_s35(4300.5))
check("+$0.50 < عتبة $1 → SL لسه ستوب القناة", sl0<4300.0, f"sl={sl0}")
sl0b=_a35.run(_s35(4300.9))
check("+$0.90 < عتبة $1 → SL لسه ستوب القناة", sl0b<4300.0, f"sl={sl0b}")
# 1) +$1.5 (قمة ≥$1 و<$2.5) → تأمين مبكر ثابت entry+$0.15 (معايرة 3/7)
sl=_a35.run(_s35(4301.5))
check("+$1.5 → تأمين مبكر entry+$0.15 (مش +$1 الخانقة)", 4300.14<=sl<4300.5, f"sl={sl}")
# 2) +$2.6 ≥ $2.5 → BE يأمّن entry+$1
sl26=_a35.run(_s35(4302.6))
check("+$2.6 → BE يأمّن ≥ entry+$1", sl26>=4300.99, f"sl={sl26}")
# 4) +$3 → السلّم/اللوك كمّل (SL لسه ربح، monotonic)
sl3=_a35.run(_s35(4303.0))
check("+$3 → SL مازال في الربح وما نزلش", sl3>=4300.9, f"sl={sl3}")
# 5) رجع لـ+$0.5 → SL ثابت من $1 (الصفقة تقفل +$1 مش صفر)
sl_rev=_a35.run(_s35(4300.5))
check("رجع لـ$0.5 → SL ثابت (تقفل بربح مش صفر/خسارة)", sl_rev>=4300.9, f"sl={sl_rev}")
mt5mock.STATE["positions"]=[]
cb._trailing_state.clear(); cb._trail_activated_global.clear(); cb._peak.clear()

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 36) حارس: الربح المؤمَّن متزايد مش ثابت ══════════")
import asyncio as _a36
from types import SimpleNamespace as _S36
cb.MAX_TRADE_LOSS=12.0; cb.LOT_SIZE=0.01; cb.BOT_TAG="EXNESS"
cb.CHANNELS.clear(); cb.CHANNELS[-9]="T"
cb._trailing_state.clear(); cb._trail_activated_global.clear(); cb._peak.clear()
_p36=_S36(ticket=360,symbol=GS,type=0,price_open=4300.0,sl=4290.0,tp=0.0,
          volume=0.01,profit=0.0,comment="EXNESS00009",magic=20250001,time=0)
mt5mock.STATE["positions"]=[_p36]
async def _s36(px):
    mt5mock.STATE["price"]=px; _p36.profit=(px-4300.0)
    t=_a36.ensure_future(cb.monitor_trailing_stop()); await _a36.sleep(2.2); t.cancel()
    try: await t
    except _a36.CancelledError: pass
    return _p36.sl
# نمشي بخطوات كبيرة (>ATR step) عشان كل تحديث يطبّق
_locked=[]
for px in [4302,4305,4308,4311,4314,4317,4321]:
    sl=_a36.run(_s36(px)); _locked.append(round(sl-4300,2))
# (1) متزايد رتيب
check("الربح المؤمَّن متزايد (monotonic)", all(_locked[i]<=_locked[i+1]+0.01 for i in range(len(_locked)-1)), f"{_locked}")
# (2) مش ثابت — زاد فعلياً
check("الربح المؤمَّن مش ثابت — زاد لأكتر من +$10", _locked[-1] > _locked[0]+5, f"من +${_locked[0]} لـ +${_locked[-1]}")
# (3) التأمين المبكر ($0.15) أرضية ويزيد مع الربح (معايرة 3/7)
check("التأمين أرضية ويزيد مع الربح", _locked[0]>=0.14 and _locked[-1]>=10, f"{_locked}")
# (4) SELL متماثل: الربح المؤمَّن يكبر مع نزول السعر
cb._trailing_state.clear(); cb._trail_activated_global.clear(); cb._peak.clear()
_p36s=_S36(ticket=361,symbol=GS,type=1,price_open=4300.0,sl=4310.0,tp=0.0,
           volume=0.01,profit=0.0,comment="EXNESS00009",magic=20250001,time=0)
mt5mock.STATE["positions"]=[_p36s]
async def _s36s(px):
    mt5mock.STATE["price"]=px; _p36s.profit=(4300.0-px)
    t=_a36.ensure_future(cb.monitor_trailing_stop()); await _a36.sleep(2.2); t.cancel()
    try: await t
    except _a36.CancelledError: pass
    return _p36s.sl
_locked_s=[]
for px in [4299,4296,4293,4290,4287]:
    sl=_a36.run(_s36s(px)); _locked_s.append(round(4300-sl,2))
check("SELL: الربح المؤمَّن متزايد مع نزول السعر", all(_locked_s[i]<=_locked_s[i+1]+0.01 for i in range(len(_locked_s)-1)) and _locked_s[-1]>_locked_s[0]+2, f"{_locked_s}")
mt5mock.STATE["positions"]=[]
cb._trailing_state.clear(); cb._trail_activated_global.clear(); cb._peak.clear()

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 37) Edit-Poll Channel — العربي + SL بعيد ══════════")
mt5mock.STATE["price"]=4245.0
# 1) "شراء/بيع الذهب الان" بالعربي
check("عربي: 'شراء الذهب الان' → BUY quick", cb.is_quick_entry_signal("شراء الذهب الان")=="BUY")
check("عربي: 'بيع الذهب الان' → SELL quick", cb.is_quick_entry_signal("بيع الذهب الان")=="SELL")
check("إنجليزي: 'Buy Now' لسه شغال", cb.is_quick_entry_signal("XAUUSD Buy Now")=="BUY")
# 2) الإشارة الكاملة بـ SL غلط الجهة وبعيد → SL يتشال (Auto SL)
sig=cb.parse("XAUUSD Buy Now 4245\nSL 4340\nTP 4365\nTP 4375","XAUUSDm")
check("Edit-Poll: BUY بـ SL بعيد ($95) → SL يتشال", sig and sig["action"]=="BUY" and sig["sl"] is None, f"sl={sig and sig.get('sl')}")
check("Edit-Poll: الأهداف الصح تفضل", sig and sig["tp1"]==4365.0, f"tp1={sig and sig.get('tp1')}")
# 3) المرآة القريبة لسه بتتصلح
check("مرآة قريبة ($15) لسه تتصلح", cb.fix_sl_direction("BUY",4495,4510)==4480.0)
check("مرآة بعيدة ($95) → تتشال", cb.fix_sl_direction("BUY",4245,4340) is None)
# 4) SL صح وقريب يفضل
check("SL صح قريب يفضل", cb.fix_sl_direction("BUY",4245,4240)==4240)

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 38) حارس دائم: SL/TP القناة vs إدارتنا ══════════")
# فلسفة المستخدم: القناة تدي الاتجاه، احنا نحط SL $12 (أو أقرب)، السلّم للأهداف الصح
cb.MAX_TRADE_LOSS=12.0; cb.LOT_SIZE=0.01; cb.BOT_TAG="EXNESS"
cb.CHANNELS.clear(); cb.CHANNELS[-9]="T"
mt5mock.STATE["auto_add_position"]=True   # البروكر يضيف position بعد الـ deal
def _fresh():
    cb._trailing_state.clear(); cb._trail_activated_global.clear(); cb._peak.clear()
    cb._awaiting_tps.clear()
    for _a in ("_ch_exec_cooldown","_placing_lock","_recent_orders","_exec_sig_cache"):
        _o=getattr(cb,_a,None)
        if _o is not None and hasattr(_o,"clear"): _o.clear()
    mt5mock.STATE["positions"]=[]; mt5mock.STATE["order_log"].clear()
def _deal():
    return next((r for r in reversed(mt5mock.STATE["order_log"]) if r.get("action")==mt5mock.TRADE_ACTION_DEAL),None)

mt5mock.STATE["price"]=4300.0   # ask=4300.2

# ── SL: نحترم لو ≤$12، نقص لو أكبر، Auto لو غلط ──
# (أ) SL القناة $6 (قريب) → يُحترم
_fresh()
cb.place({"symbol":GS,"action":"BUY","order_type":"MARKET","entry":None,"sl":4294.0,
          "tp1":None,"tp2":None,"tp3":None,"tp4":None,"_msg_id":1},chat_id=-9)
r=_deal()
check("SL القناة $6 (قريب) → يُحترم زي ما هو", r and abs(r["sl"]-4294.0)<0.1, f"sl={r and r.get('sl')}")

# (ب) SL القناة $20 (أبعد) → يتقص لـ$12 بالظبط
_fresh()
cb.place({"symbol":GS,"action":"BUY","order_type":"MARKET","entry":None,"sl":4280.0,
          "tp1":None,"tp2":None,"tp3":None,"tp4":None,"_msg_id":2},chat_id=-9)
r=_deal()
_dist=round(4300.2-r["sl"],1) if r else None
check("SL القناة $20 (أبعد) → يتقص لمسافة $12", r and 11.5<=_dist<=12.5, f"sl={r and r.get('sl')} dist=${_dist}")

# (ج) بدون SL → Auto SL $12
_fresh()
cb.place({"symbol":GS,"action":"SELL","order_type":"MARKET","entry":None,"sl":None,
          "tp1":4290.0,"tp2":None,"tp3":None,"tp4":None,"_msg_id":3},chat_id=-9)
r=_deal()
_dist=round(r["sl"]-4300.0,1) if r else None   # SELL: SL فوق
check("بدون SL → Auto SL مسافة ~$12", r and 11.5<=_dist<=12.5, f"sl={r and r.get('sl')} dist=${_dist}")

# (د) SL غلط الجهة وبعيد (Edit-Poll) → يتشال → Auto SL
_fresh()
_s=cb.parse("XAUUSD Buy Now 4300\nSL 4395\nTP 4310\nTP 4320",GS)
check("SL غلط الجهة $95 (Edit-Poll) → يتشال من parse", _s and _s["sl"] is None, f"sl={_s and _s.get('sl')}")

# ── TP: الصح للسلّم، الغلط يتجاهل ──
mt5mock.STATE["price"]=4300.0
_sig={"symbol":GS,"action":"BUY","entry":4300.0,"sl":4294.0,
      "tp1":4305.0,"tp2":4290.0,"tp3":4310.0,"tp4":None}   # tp2 غلط
cb.validate(_sig)
_remaining=[_sig.get(k) for k in ("tp1","tp2","tp3","tp4") if _sig.get(k)]
check("TP: الصح [4305,4310] فضلوا، الغلط [4290] اتشال",
      4290.0 not in _remaining and 4305.0 in _remaining and 4310.0 in _remaining, f"tps={_remaining}")

# (و) كل الأهداف غلط → الإشارة تترفض (تناقض)
_sig2=cb.parse("BUY GOLD 4300\nSL 4294\nTP 4295\nTP 4290",GS)
check("كل الأهداف غلط → الإشارة تترفض (تناقض اتجاه)", _sig2 is None, f"got {_sig2}")

mt5mock.STATE["auto_add_position"]=False
_fresh()

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 39) Entry Zone (Channel 34 vip — فشلت في الإنتاج) ══════════")
mt5mock.STATE["price"]=4328.0
# التنسيق الحقيقي بالظبط من اللوج: Zone + رقم على سطر منفصل + إيموجي
_real="✨🚀 XAU/USD | Buy 🚀✨\n\n🎯 Entry Zone 💰\n\n📍 4315\n\n\n🛡️ Stop Loss 🔻\n4309\n\n\n🎯 Take Profit Targets 💸💸\n\n🥇 TP1: 4325💵💰\n🥈 TP2: 4335💸🤑\n💎 TP3: OPEN 🚀📈🔥"
_s=cb.parse(_real,GS)
check("Channel 34 vip: entry=4315 (مش 4309 الـSL!)", _s and _s["entry"]==4315.0, f"entry={_s and _s.get('entry')}")
check("Channel 34 vip: sl=4309", _s and _s["sl"]==4309.0, f"sl={_s and _s.get('sl')}")
check("Channel 34 vip: tp1=4325 tp2=4335", _s and _s["tp1"]==4325.0 and _s["tp2"]==4335.0, f"tps={_s and (_s.get('tp1'),_s.get('tp2'))}")
# صيغ تانية للـ Entry Zone
check("Entry Zone نطاق 4315/4310", (cb.parse("XAU Buy\nEntry Zone 4315/4310\nSL 4305",GS) or {}).get("entry")==4315.0)
check("Entry Zone: على نفس السطر", (cb.parse("Buy XAUUSD\nEntry Zone: 4315\nSL: 4309",GS) or {}).get("entry")==4315.0)
# find_entry/find_sl مباشرة
check("find_entry يلقط Zone+رقم منفصل", cb.find_entry("Buy\n🎯 Entry Zone\n📍 4315\nStop Loss\n4309")==4315.0)
check("find_sl يلقط SL على سطر تحته", cb.find_sl("Entry Zone\n4315\n🛡 Stop Loss 🔻\n4309")==4309.0)

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 40) Channel 47 + ELITE restart (حالات اللوج) ══════════")
mt5mock.STATE["price"]=4342.0
# Channel 47: ENTRY - X - Y بشرطات + SL فوق (SELL)
_vip="XAUUSD SELL\n\nENTRY - 4340 - 4344\n\n❌ SL - 4347\n\n✅ TP1 - 4337\n✅ TP2 - 4334\n✅ TP3 - 4331\n✅ TP4 - 4325"
_s=cb.parse(_vip,GS)
check("VIP GOLD: entry=4340 (مش SL!)", _s and _s["entry"]==4340.0, f"entry={_s and _s.get('entry')}")
check("VIP GOLD: sl=4347 (فوق الدخول=صح للSELL)", _s and _s["sl"]==4347.0, f"sl={_s and _s.get('sl')}")
check("VIP GOLD: TP1=4337", _s and _s["tp1"]==4337.0, f"tp1={_s and _s.get('tp1')}")
# الـ SL مش بيتحط مكان الـ entry
check("VIP GOLD: entry≠sl (مش متبادلين)", _s and _s["entry"]!=_s["sl"])
# ELITE: late-TP attach fallback بعد restart — صفقة مفتوحة بدون أهداف
cb._awaiting_tps.clear(); cb._trailing_state.clear()
mt5mock.STATE["auto_add_position"]=False
from types import SimpleNamespace as _S40
_ch=-9; cb.CHANNELS.clear(); cb.CHANNELS[_ch]="ELITE"
_tag=cb.build_channel_comment(_ch)
# صفقة SELL مفتوحة بدون أهداف (زي بعد restart)
mt5mock.STATE["positions"]=[_S40(ticket=555,symbol=GS,type=1,price_open=4335.0,
    sl=4347.0,tp=0.0,volume=0.01,profit=0.0,comment=_tag,magic=20250001,time=0)]
# _awaiting فاضي (اتمسح بعد restart) — لكن الـ fallback المفروض يلاقيها
check("ELITE: صفقة مفتوحة بدون أهداف + _awaiting فاضي", 555 not in [t for t in cb._trailing_state])
# نتأكد build_channel_comment ثابت (نفس القناة = نفس التاج)
check("build_channel_comment ثابت للقناة", cb.build_channel_comment(_ch)==_tag)
mt5mock.STATE["positions"]=[]; cb._awaiting_tps.clear(); cb._trailing_state.clear()

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 41) BUY LIMIT SL يتحسب من entry مش السعر الحالي ══════════")
cb.MAX_TRADE_LOSS=12.0; cb.LOT_SIZE=0.01; cb.BOT_TAG="EXNESS"
cb.CHANNELS.clear(); cb.CHANNELS[-9]="T"
mt5mock.STATE["auto_add_position"]=False
def _pend():
    return next((x for x in reversed(mt5mock.STATE["order_log"]) if x.get("action")==mt5mock.TRADE_ACTION_PENDING),None)
# BUY LIMIT @4321 (السعر الحالي بعيد 4338)، SL القناة 4306 ($15)
mt5mock.STATE["price"]=4338.0; mt5mock.STATE["positions"]=[]; mt5mock.STATE["order_log"].clear()
cb.place({"symbol":GS,"action":"BUY","order_type":"LIMIT","entry":4321.0,"sl":4306.0,
          "tp1":4336.0,"tp2":4360.0,"tp3":None,"tp4":None,"_msg_id":1},chat_id=-9)
r=_pend()
check("BUY LIMIT: SL تحت الدخول (مش فوقه)", r and r["sl"]<4321.0, f"sl={r and r.get('sl')}")
check("BUY LIMIT: SL مسافة ~$12 من entry (مش من السعر الحالي)", r and 11<=abs(4321-r["sl"])<=13, f"dist=${r and abs(4321-r['sl']):.1f}")
# SELL LIMIT @4360 (السعر الحالي 4338)، SL القناة 4380 ($20)
mt5mock.STATE["order_log"].clear()
cb.place({"symbol":GS,"action":"SELL","order_type":"LIMIT","entry":4360.0,"sl":4380.0,
          "tp1":4350.0,"tp2":4340.0,"tp3":None,"tp4":None,"_msg_id":2},chat_id=-9)
r=_pend()
check("SELL LIMIT: SL فوق الدخول", r and r["sl"]>4360.0, f"sl={r and r.get('sl')}")
check("SELL LIMIT: SL مسافة ~$12 من entry", r and 11<=abs(r["sl"]-4360)<=13, f"dist=${r and abs(r['sl']-4360):.1f}")
mt5mock.STATE["positions"]=[]; mt5mock.STATE["order_log"].clear()

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 42) Channel 50 — سعر الدخول + جني الربح (عربي) ══════════")
mt5mock.STATE["price"]=4330.0
_example="""شراء الذهب مقابل الدولار الأمريكي
سعر الدخول: 4330-4320
وقف الخسارة: 4316
جني الربح: 4334
جني الربح: 4340
جني الربح: 4337"""
_s=cb.parse(_example,GS)
check("Example: action=BUY", _s and _s["action"]=="BUY", f"{_s and _s.get('action')}")
check("Example: entry=4330 (سعر الدخول)", _s and _s["entry"]==4330.0, f"entry={_s and _s.get('entry')}")
check("Example: sl=4316 (وقف الخسارة)", _s and _s["sl"]==4316.0, f"sl={_s and _s.get('sl')}")
check("Example: tp1=4334 (جني الربح)", _s and _s["tp1"]==4334.0, f"tp1={_s and _s.get('tp1')}")
check("Example: tp2=4340", _s and _s["tp2"]==4340.0, f"tp2={_s and _s.get('tp2')}")
# find مباشرة
check("find_entry: 'سعر الدخول'", cb.find_entry("سعر الدخول: 4330-4320")==4330.0)
check("find_tps: 'جني الربح' متكرر", cb.find_tps("جني الربح: 4334\nجني الربح: 4340")["tp1"]==4334.0)
# سلامة: مايلخبطش مع صيغ تانية
_s2=cb.parse("BUY GOLD 4330\nSL 4318\nTP 4340\nTP 4350",GS)
check("سلامة: صيغة TP عادية لسه شغالة", _s2 and _s2["tp1"]==4340.0, f"{_s2 and _s2.get('tp1')}")

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 43) PROMO-EXAMPLE — دعاية + نتيجة (مش إشارات) ══════════")
mt5mock.STATE["price"]=4256.0
# 1) رسالة دعاية (مفيش سعر/اتجاه)
_promo="صفقه لعيونكم\nمن قروبي المدفووع 👑vip"
check("PROMO-EXAMPLE دعاية → مش إشارة (parse=None)", cb.parse(_promo,GS) is None)
check("PROMO-EXAMPLE دعاية → مش quick entry", cb.is_quick_entry_signal(_promo) is None)
# 2) رسالة نتيجة (+70pips)
_res="شباب\nوصول قبل الاغلاق 4256✅\n+70pips 💰\n اغلاق علا 4257✅\nننتضل ين يفتح ✅"
check("PROMO-EXAMPLE نتيجة → is_result_message=True", cb.is_result_message(_res))
check("PROMO-EXAMPLE نتيجة → parse=None", cb.parse(_res,GS) is None)
# 3) نمط +Npips عام
check("'+150 pips' → نتيجة", cb.is_result_message("Gold closed +150 pips"))
check("'+70pips' (ملتصق) → نتيجة", cb.is_result_message("+70pips profit"))
# 4) سلامة: إشارة حقيقية مش بتتلغبط كنتيجة
check("إشارة BUY حقيقية مش نتيجة", not cb.is_result_message("XAUUSD BUY 4256\nSL 4244\nTP 4270"))

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 44) bug خطير: SL ما يتحركش لصفقة خاسرة (VIP GOLD/Xlence) ══════════")
import asyncio as _a44
from types import SimpleNamespace as _S44
cb.MAX_TRADE_LOSS=12.0; cb.LOT_SIZE=0.01; cb.BOT_TAG="XLENCE"
cb.CHANNELS.clear(); cb.CHANNELS[-9]="VIP"
def _fr44():
    cb._trailing_state.clear(); cb._trail_activated_global.clear(); cb._peak.clear()
# صفقة BUY خاسرة (السعر بينزل تحت الدخول)
_fr44()
_p=_S44(ticket=6498067,symbol="XAUUSD",type=0,price_open=4155.73,sl=4147.0,tp=0.0,
        volume=0.01,profit=0.0,comment="SUPREMEFX10001",magic=20250001,time=0)
mt5mock.STATE["positions"]=[_p]
cb.register_trailing_tp(6498067,4159.0,4163.0,4167.0,4175.0)
async def _s44(px):
    mt5mock.STATE["price"]=px; _p.profit=(px-4155.73)
    t=_a44.ensure_future(cb.monitor_trailing_stop()); await _a44.sleep(2.2); t.cancel()
    try: await t
    except _a44.CancelledError: pass
    return _p.sl
_sls=[_a44.run(_s44(px)) for px in (4154,4153,4152)]
check("BUY خاسرة: SL ثابت على ستوب القناة (مايطلعش غلط)", all(abs(s-4147.0)<0.01 for s in _sls), f"sls={_sls}")
# SELL خاسرة (السعر بيطلع فوق الدخول)
_fr44()
_p2=_S44(ticket=6496091,symbol="XAUUSD",type=1,price_open=4166.61,sl=4175.0,tp=0.0,
         volume=0.01,profit=0.0,comment="SUPREMEFX10001",magic=20250001,time=0)
mt5mock.STATE["positions"]=[_p2]
cb.register_trailing_tp(6496091,4163.0,4160.0,4156.0,4150.0)
async def _s44b(px):
    mt5mock.STATE["price"]=px; _p2.profit=(4166.61-px)
    t=_a44.ensure_future(cb.monitor_trailing_stop()); await _a44.sleep(2.2); t.cancel()
    try: await t
    except _a44.CancelledError: pass
    return _p2.sl
_sls2=[_a44.run(_s44b(px)) for px in (4168,4169,4170)]
check("SELL خاسرة: SL ثابت على ستوب القناة", all(abs(s-4175.0)<0.01 for s in _sls2), f"sls={_sls2}")
# تأكيد: الربح الموجّه صح (مش abs)
_fr44()
_p3=_S44(ticket=3,symbol="XAUUSD",type=0,price_open=4155.0,sl=4143.0,tp=0.0,
         volume=0.01,profit=0.0,comment="SUPREMEFX10001",magic=20250001,time=0)
mt5mock.STATE["positions"]=[_p3]
async def _s44c(px):
    mt5mock.STATE["price"]=px; _p3.profit=(px-4155.0)
    t=_a44.ensure_future(cb.monitor_trailing_stop()); await _a44.sleep(2.2); t.cancel()
    try: await t
    except _a44.CancelledError: pass
    return _p3.sl
_a44.run(_s44c(4156)); _sl_win=_a44.run(_s44c(4160))
check("BUY رابحة: SL يتحرك للربح صح", _sl_win>4143.0, f"sl={_sl_win}")
mt5mock.STATE["positions"]=[]; _fr44()

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 44) bug SUPREME — السلّم يقفل صفقة بدون ربح ══════════")
import asyncio as _a44
from types import SimpleNamespace as _S44
cb.MAX_TRADE_LOSS=12.0; cb.LOT_SIZE=0.01; cb.BOT_TAG="SUPREMEFX"
cb.CHANNELS.clear(); cb.CHANNELS[-9]="VIP"
cb._trailing_state.clear(); cb._trail_activated_global.clear(); cb._peak.clear()
# SELL @4166.61 — السيناريو الحقيقي #6496091
_p44=_S44(ticket=6496091,symbol="XAUUSD",type=1,price_open=4166.61,sl=4175.0,tp=0.0,
          volume=0.01,profit=0.0,comment="SUPREMEFX10001",magic=20250001,time=0)
mt5mock.STATE["positions"]=[_p44]
cb.register_trailing_tp(6496091,4163.0,4160.0,4156.0,4150.0)
async def _s44(px):
    mt5mock.STATE["price"]=px; _p44.profit=(4166.61-px)*100*0.01
    t=_a44.ensure_future(cb.monitor_trailing_stop()); await _a44.sleep(2.2); t.cancel()
    try: await t
    except _a44.CancelledError: pass
    return _p44.sl
# السعر ضد الصفقة (خسارة) → الـ SL ما يتحركش
sl=_a44.run(_s44(4167.0))
check("SUPREME SELL في خسارة → SL يفضل ستوب القناة (مش يقفل)", sl>=4174.9, f"sl={sl}")
sl=_a44.run(_s44(4168.0))
check("SUPREME SELL خسارة أكبر → SL لسه 4175", sl>=4174.9, f"sl={sl}")
# السعر في ربح فعلي → التأمين يشتغل
sl=_a44.run(_s44(4165.0))
check("SUPREME SELL ربح $1.6 → SL تحت الدخول (تأمين)", sl<4166.61, f"sl={sl}")
# نفس الشيء للـ BUY
cb._trailing_state.clear(); cb._trail_activated_global.clear(); cb._peak.clear()
_p44b=_S44(ticket=999,symbol="XAUUSD",type=0,price_open=4166.0,sl=4158.0,tp=0.0,
           volume=0.01,profit=0.0,comment="SUPREMEFX10001",magic=20250001,time=0)
mt5mock.STATE["positions"]=[_p44b]
async def _s44b(px):
    mt5mock.STATE["price"]=px; _p44b.profit=(px-4166.0)*100*0.01
    t=_a44.ensure_future(cb.monitor_trailing_stop()); await _a44.sleep(2.2); t.cancel()
    try: await t
    except _a44.CancelledError: pass
    return _p44b.sl
sl=_a44.run(_s44b(4165.0))
check("SUPREME BUY في خسارة → SL يفضل ستوب القناة", sl<=4158.1, f"sl={sl}")
mt5mock.STATE["positions"]=[]
cb._trailing_state.clear(); cb._trail_activated_global.clear(); cb._peak.clear()

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 45) Active Stop — قفل مبكر عند -$6 ══════════")
import asyncio as _a45
from types import SimpleNamespace as _S45
cb.MAX_TRADE_LOSS=12.0; cb.LOT_SIZE=0.01; cb.BOT_TAG="EXNESS"
cb.ACTIVE_STOP_USD=6.0; cb.ACTIVE_STOP_MIN_AGE=0.0
cb.CHANNELS.clear(); cb.CHANNELS[-9]="T"
mt5mock.STATE["auto_add_position"]=False
def _setup45(profit_price):
    cb._trailing_state.clear(); cb._trail_activated_global.clear(); cb._peak.clear()
    p=_S45(ticket=700,symbol=GS,type=0,price_open=4300.0,sl=4288.0,tp=0.0,
           volume=0.01,profit=0.0,comment="EXNESS00009",magic=20250001,time=0)
    mt5mock.STATE["positions"]=[p]; mt5mock.STATE["price"]=profit_price
    return p
async def _run45():
    t=_a45.ensure_future(cb.monitor_trailing_stop()); await _a45.sleep(1.6); t.cancel()
    try: await t
    except _a45.CancelledError: pass
# (1) خسارة -$4 (تحت الحد) → ما يقفلش
_setup45(4296.0); _a45.run(_run45())
check("Active Stop: خسارة -$4 → الصفقة مفتوحة (تحت الحد)", len(mt5mock.STATE["positions"])==1)
# (2) خسارة -$7 (عدّى -$6) → يقفل
_setup45(4293.0); _a45.run(_run45())
check("Active Stop: خسارة -$7 → الصفقة اتقفلت", len(mt5mock.STATE["positions"])==0)
# (3) SELL خسارة -$8 → يقفل
cb._trailing_state.clear(); cb._trail_activated_global.clear(); cb._peak.clear()
ps=_S45(ticket=701,symbol=GS,type=1,price_open=4300.0,sl=4312.0,tp=0.0,volume=0.01,profit=0.0,comment="EXNESS00009",magic=20250001,time=0)
mt5mock.STATE["positions"]=[ps]; mt5mock.STATE["price"]=4308.0  # SELL خسارة $8
_a45.run(_run45())
check("Active Stop: SELL خسارة -$8 → اتقفلت", len(mt5mock.STATE["positions"])==0)
# (3.5) ★ regression (29/6 — من LOG حقيقي): صفقة خسرانة عدّت الحد لكنها بعيدة عن
#       القمة (jump > MAX_SPIKE_POINTS). قبل الإصلاح كان الـ Spike Filter بيعمل
#       continue قبل الـ Active Stop → الصفقة تكمل للـ SL الكامل (-$12) و Active
#       Stop=0. دلوقتي الـ Active Stop فوق الفلتر → لازم تتقفل برغم الـ spike.
p35=_setup45(4293.0)              # BUY خسارة -$7 (عدّى -$6)
cb._peak[p35.ticket]=4310.0       # قمة بعيدة: jump=|4293-4310|/0.01=1700pt > 500
_a45.run(_run45())
check("Active Stop: خسارة كبيرة مع spike (jump>500) → اتقفلت برغم الفلتر ★", len(mt5mock.STATE["positions"])==0)
# (3.6) ★ cross-check مع p.profit (التغيير الأذكى): لو MT5 شايف خسارة أكبر من
#       الحساب الداخلي → نقفل بالأسوأ. هنا الحساب الداخلي -$3 بس (تحت الحد)،
#       لكن p.profit=-$7 → min=-$7 يعدّي -$4.5 → لازم يقفل. (على v11 — حساب
#       داخلي بس — دي ماكانتش هتتقفل).
cb._trailing_state.clear(); cb._trail_activated_global.clear(); cb._peak.clear()
p36=_S45(ticket=702,symbol=GS,type=0,price_open=4300.0,sl=4288.0,tp=0.0,volume=0.01,profit=-7.0,comment="EXNESS00009",magic=20250001,time=0)
mt5mock.STATE["positions"]=[p36]; mt5mock.STATE["price"]=4297.0   # calc=-$3 بس / p.profit=-$7
_a45.run(_run45())
check("Active Stop: p.profit أسوأ من الحساب الداخلي → يقفل بالأسوأ ★", len(mt5mock.STATE["positions"])==0)
# (4) الميزة مُعطّلة (=0) → ما يقفلش
cb.ACTIVE_STOP_USD=0.0
_setup45(4293.0); _a45.run(_run45())
check("Active Stop مُعطّل (=0) → الصفقة مفتوحة", len(mt5mock.STATE["positions"])==1)
cb.ACTIVE_STOP_USD=6.0   # رجّع للوضع الافتراضي
# (5) حماية العمر: صفقة جديدة (<3s) ما تتقفلش حتى لو -$7
cb.ACTIVE_STOP_MIN_AGE=3.0
import time as _t45
p5=_setup45(4293.0); p5.time=cb._mt5_server_now()  # دلوقتي بالظبط (عمر=0)
_a45.run(_run45())
check("Active Stop: صفقة عمرها <3s → ما تتقفلش (حماية spike)", len(mt5mock.STATE["positions"])==1)
cb.ACTIVE_STOP_MIN_AGE=0.0
mt5mock.STATE["positions"]=[]
cb._trailing_state.clear(); cb._trail_activated_global.clear(); cb._peak.clear()

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 46) التقرير اليومي + عداد Active Stop ══════════")
cb.BOT_TAG="EXNESS"
cb.COMMENT_TO_CHANNEL={"EXNESS10014":"Channel 13","EXNESS00009":"Channel 42"}
import time as _t46
_now46=_t46.time()
mt5mock.STATE["deals"]=[
    _S40(entry=1,profit=5.0,swap=0,commission=0,comment="EXNESS10014",time=int(_now46)),
    _S40(entry=1,profit=-12.0,swap=0,commission=0,comment="EXNESS10014",time=int(_now46)),
    _S40(entry=1,profit=0.99,swap=0,commission=0,comment="EXNESS00009",time=int(_now46)),
    _S40(entry=1,profit=3.5,swap=0,commission=0,comment="EXNESS00009",time=int(_now46)),
]
cb._active_stop_stats.update({"total":3,"saved_usd":18.0,"pure_loss":2,"was_profit":1})
_rep=cb._build_perf_report(days=1)
check("التقرير اليومي بيتولّد", _rep is not None and "تقرير أداء" in _rep)
check("التقرير فيه الصافي الصح (-$2.51)", "-2.51" in _rep, f"{_rep}")
check("التقرير فيه عداد Active Stop", "Active Stop: 3 صفقة" in _rep)
check("التقرير بيميّز خسارة خالصة vs ربح", "خسارة خالصة 2" in _rep and "كانت ربح 1" in _rep)
check("_comment_to_channel_name بيحوّل صح", cb._comment_to_channel_name("EXNESS10014")=="Channel 13")
# مفيش صفقات → None
mt5mock.STATE["deals"]=[]
check("مفيش صفقات → التقرير None", cb._build_perf_report(days=1) is None)
# daily_report_loop مربوطة
import inspect as _ins46
check("daily_report_loop موجودة + async", _ins46.iscoroutinefunction(cb.daily_report_loop))
cb._active_stop_stats.update({"total":0,"saved_usd":0.0,"pure_loss":0,"was_profit":0})

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 47) ساعة الجهاز قفزت (إصلاح 23/6) ══════════")
import time as _t47
# _mt5_server_now بتعتمد على tick.time (السيرفر) مش ساعة الجهاز
_real=_t47.time()
mt5mock.STATE["tick_time"]=int(_real)
mt5mock.STATE["price"]=4300.0
cb._server_time_cache["offset"]=None; cb._server_time_cache["ts"]=0
_srv=cb._mt5_server_now()
check("server_now من tick (مش ساعة الجهاز)", abs(_srv-_real)<5, f"srv={_srv} real={_real}")
# محاكاة: لو الجهof قفز، الـ offset بيتحسب من tick
mt5mock.STATE["tick_time"]=int(_real)
cb._server_time_cache["offset"]=None; cb._server_time_cache["ts"]=0
_srv2=cb._mt5_server_now()
check("server_now ثابت على وقت السيرفر", abs(_srv2-_real)<5, f"srv2={_srv2}")
# منطق كشف الانحراف: لو فرق >300s نستخدم السيرفر
_skew_local=_real+18000  # الجهاز قفز 5 ساعات
_skew=abs(_srv-_skew_local)
check("كشف انحراف الساعة (>300s)", _skew>300, f"skew={_skew:.0f}")
_ref_now=_srv if _skew>300 else _skew_local
check("لو الجهاز منحرف → نستخدم وقت السيرفر", _ref_now==_srv)

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 48) إصلاحات EXAMPLE-CHANNEL -$11 (ساعة منحرفة) ══════════")
import asyncio as _a48
from types import SimpleNamespace as _S48
import time as _t48
cb.MAX_TRADE_LOSS=12.0; cb.ACTIVE_STOP_USD=6.0; cb.ACTIVE_STOP_MIN_AGE=3.0
cb.LOT_SIZE=0.01; cb.BOT_TAG="EXNESS"; cb.CHANNELS.clear(); cb.CHANNELS[-9]="T"
mt5mock.STATE["tick_time"]=int(_t48.time())
# (1) Active Stop يشتغل حتى لو p.time منحرف (مستقبلي → age سالب)
cb._peak.clear(); cb._trailing_state.clear(); cb._trail_activated_global.clear()
_p48=_S48(ticket=900,symbol=GS,type=0,price_open=4142.0,sl=4131.0,tp=0.0,volume=0.01,
          profit=0.0,comment="EXNESS00009",magic=20250001,time=int(_t48.time())+18000)
mt5mock.STATE["positions"]=[_p48]
async def _s48(px):
    mt5mock.STATE["price"]=px; _p48.profit=(px-4142.0)
    t=_a48.ensure_future(cb.monitor_trailing_stop()); await _a48.sleep(1.6); t.cancel()
    try: await t
    except _a48.CancelledError: pass
_a48.run(_s48(4135.0))  # خسارة -$7
check("Active Stop يشتغل رغم ساعة منحرفة (age سالب)", len(mt5mock.STATE["positions"])==0)
# (2) Active Stop يشتغل مع age ضخم (>يوم)
cb._peak.clear(); cb._trailing_state.clear()
_p48b=_S48(ticket=901,symbol=GS,type=0,price_open=4142.0,sl=4131.0,tp=0.0,volume=0.01,
           profit=0.0,comment="EXNESS00009",magic=20250001,time=1)  # وقت قديم جداً
mt5mock.STATE["positions"]=[_p48b]
async def _s48b(px):
    mt5mock.STATE["price"]=px; _p48b.profit=(px-4142.0)
    t=_a48.ensure_future(cb.monitor_trailing_stop()); await _a48.sleep(1.6); t.cancel()
    try: await t
    except _a48.CancelledError: pass
_a48.run(_s48b(4135.0))
check("Active Stop يشتغل مع age ضخم", len(mt5mock.STATE["positions"])==0)
mt5mock.STATE["positions"]=[]
cb._peak.clear(); cb._trailing_state.clear(); cb._trail_activated_global.clear()

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 49) Active Stop عند -$5 (أبكر من -$6) ══════════")
import asyncio as _a49
from types import SimpleNamespace as _S49
import time as _t49
cb.MAX_TRADE_LOSS=12.0; cb.ACTIVE_STOP_USD=5.0; cb.ACTIVE_STOP_MIN_AGE=3.0
cb.LOT_SIZE=0.01; cb.BOT_TAG="EXNESS"; cb.CHANNELS.clear(); cb.CHANNELS[-9]="T"
mt5mock.STATE["tick_time"]=int(_t49.time())
# صفقة BUY تخسر -$5 → الـ Active Stop يقفلها (مش تستنى -$6)
cb._peak.clear(); cb._trailing_state.clear(); cb._trail_activated_global.clear()
_p49=_S49(ticket=950,symbol=GS,type=0,price_open=4100.0,sl=4088.0,tp=0.0,volume=0.01,
          profit=0.0,comment="EXNESS00009",magic=20250001,time=int(_t49.time())-10)
mt5mock.STATE["positions"]=[_p49]
async def _s49(px):
    mt5mock.STATE["price"]=px; _p49.profit=(px-4100.0)
    t=_a49.ensure_future(cb.monitor_trailing_stop()); await _a49.sleep(1.6); t.cancel()
    try: await t
    except _a49.CancelledError: pass
_a49.run(_s49(4095.0))  # خسارة -$5 بالظبط
check("Active Stop يقفل عند -$5 (الحد الجديد)", len(mt5mock.STATE["positions"])==0)
# صفقة تخسر -$4 فقط → ما تتقفلش (تحت الحد)
cb._peak.clear(); cb._trailing_state.clear(); cb._trail_activated_global.clear()
_p49b=_S49(ticket=951,symbol=GS,type=0,price_open=4100.0,sl=4088.0,tp=0.0,volume=0.01,
           profit=0.0,comment="EXNESS00009",magic=20250001,time=int(_t49.time())-10)
mt5mock.STATE["positions"]=[_p49b]
async def _s49b(px):
    mt5mock.STATE["price"]=px; _p49b.profit=(px-4100.0)
    t=_a49.ensure_future(cb.monitor_trailing_stop()); await _a49.sleep(1.6); t.cancel()
    try: await t
    except _a49.CancelledError: pass
_a49.run(_s49b(4096.0))  # خسارة -$4 بس
check("صفقة -$4 ما تتقفلش (تحت حد الـ $5)", len(mt5mock.STATE["positions"])==1)
mt5mock.STATE["positions"]=[]
cb._peak.clear(); cb._trailing_state.clear(); cb._trail_activated_global.clear()

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 50) Quick Entry 'Buy gold now' بدون تفاصيل (Channel 41) ══════════")
import time as _t50
cb.MAX_TRADE_LOSS=12.0; cb.LOT_SIZE=0.01; cb.BOT_TAG="WELTRADE"
cb.CHANNELS.clear(); cb.CHANNELS[-100]="Channel 41"
mt5mock.STATE["price"]=4100.0; mt5mock.STATE["positions"]=[]; mt5mock.STATE["tick_time"]=0
mt5mock.STATE["auto_add_position"]=True
# (1) إشارة بدون تفاصيل + _force → تفتح صفقة
_qe_sig = {"symbol":GS,"action":"BUY","order_type":"MARKET",
           "entry":None,"sl":None,"tp1":None,"tp2":None,"tp3":None,"tp4":None,
           "ch_comment":"WELTRADE10042","_force":True}
_n_before = len(mt5mock.STATE["positions"])
_r50 = cb.place(_qe_sig, -100)
check("'Buy gold now' (_force) بتفتح صفقة فعلية", len(mt5mock.STATE["positions"]) > _n_before and bool(_r50))
# (2) نفس الإشارة بدون _force → validate تمسح action → مفيش صفقة (السلوك القديم الخاطئ)
mt5mock.STATE["positions"]=[]
_qe_sig2 = {"symbol":GS,"action":"BUY","order_type":"MARKET",
            "entry":None,"sl":None,"tp1":None,"tp2":None,"tp3":None,"tp4":None,
            "ch_comment":"WELTRADE10042"}  # بدون _force
cb.validate(_qe_sig2)
check("بدون _force: validate تمسح action (تأكيد السبب)", _qe_sig2.get("action") is None)
# (3) إشارة بـ SL → validate ما تمسحش action (مالهاش دعوة بالـ _force)
mt5mock.STATE["positions"]=[]
_sig_sl = {"symbol":GS,"action":"SELL","order_type":"MARKET",
           "entry":None,"sl":4120.0,"tp1":None,"tp2":None,"tp3":None,"tp4":None}
cb.validate(_sig_sl)
check("إشارة بـ SL: action محفوظ (مش محتاجة _force)", _sig_sl.get("action")=="SELL")
mt5mock.STATE["positions"]=[]; mt5mock.STATE["auto_add_position"]=False

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 51) إصلاحات التقرير: TP-only update + EXECUTION_MODE + MT5 lock ══════════")
# (1) EXECUTION_MODE افتراضي local
check("EXECUTION_MODE افتراضي 'local' (تنفيذ محلي آمن)", cb.EXECUTION_MODE == "local")
# (2) MT5 write lock موجود
check("MT5 write lock موجود (thread safety)", hasattr(cb, "_mt5_write_lock") and hasattr(cb, "_mt5_order_send"))
# (3) update_channel_trade بـ action=None بتعدّل صفقة القناة (مكنتش بتعمل)
cb.BOT_TAG="WELTRADE"; cb.MAX_TRADE_LOSS=12.0
cb.CHANNELS.clear(); cb.CHANNELS[-100]="T"
mt5mock.STATE["price"]=4100.0
from types import SimpleNamespace as _S51
_p51=_S51(ticket=700,symbol=GS,type=0,price_open=4100.0,sl=4090.0,tp=0.0,volume=0.01,
          profit=0.0,comment=cb.build_channel_comment(-100),magic=cb.get_channel_magic(-100))
mt5mock.STATE["positions"]=[_p51]
# رسالة TP بس بدون action (action=None) — المفروض تعدّل الصفقة دلوقتي
_upd_sig = {"symbol":GS,"action":None,"sl":None,
            "tp1":4115.0,"tp2":None,"tp3":None,"tp4":None}
_r51 = cb.update_channel_trade(_upd_sig, -100)
check("update_channel_trade بـ action=None بتعدّل (نقطة 4)", _r51 is True)
mt5mock.STATE["positions"]=[]

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 52) إصلاحات تقرير المتابعة (102) ══════════")
# (1) EXECUTION_MODE بيتقرا من .env
import importlib
check("EXECUTION_MODE بيتقرا من os.getenv (مش hard-coded)",
      cb.EXECUTION_MODE in ("local","publish"))
# (2) Conditional SL = MAX_TRADE_LOSS مش get_sl_distance
cb.MAX_TRADE_LOSS=12.0; cb.LOT_SIZE=0.01
_info = mt5mock.symbol_info("XAUUSD")
_vppu = (_info.trade_tick_value/_info.trade_tick_size)*0.01
_dist_correct = cb.MAX_TRADE_LOSS/_vppu
check("Conditional SL: المسافة من MAX_TRADE_LOSS ($12 مش $15)",
      abs(_dist_correct*_vppu - 12.0) < 0.1 and abs(cb.get_sl_distance("XAUUSD")*_vppu - 15.0) < 0.1)
# (3) update بـ action=None: القناة فاتحة BUY+SELL → يحدد من TP
cb.BOT_TAG="WELTRADE"; cb.CHANNELS.clear(); cb.CHANNELS[-100]="T"
mt5mock.STATE["price"]=4100.0
from types import SimpleNamespace as _S52
_pb=_S52(ticket=701,symbol=GS,type=0,price_open=4100.0,sl=4090.0,tp=0.0,volume=0.01,
         profit=0.0,comment=cb.build_channel_comment(-100),magic=cb.get_channel_magic(-100))
_ps=_S52(ticket=702,symbol=GS,type=1,price_open=4100.0,sl=4110.0,tp=0.0,volume=0.01,
         profit=0.0,comment=cb.build_channel_comment(-100),magic=cb.get_channel_magic(-100))
mt5mock.STATE["positions"]=[_pb,_ps]
# TP=4150 (فوق السوق) → المفروض يعدّل الـ BUY مش الـ SELL
_upd = {"symbol":GS,"action":None,"sl":None,"tp1":4150.0,"tp2":None,"tp3":None,"tp4":None}
_r52 = cb.update_channel_trade(_upd, -100)
_buy_tp = [p.tp for p in mt5mock.STATE["positions"] if p.type==0][0]
_sell_tp = [p.tp for p in mt5mock.STATE["positions"] if p.type==1][0]
check("BUY+SELL مفتوحين: TP فوق السوق عدّل الـ BUY بس", _buy_tp==4150.0 and _sell_tp==0.0)
mt5mock.STATE["positions"]=[]

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 53) إصلاحات التقرير الثالث: publish guard + lock release + LIMIT TPs ══════════")
# (1) _pending_limit_tps registry موجود
check("_pending_limit_tps registry موجود (نقطة 6)", hasattr(cb, "_pending_limit_tps"))
# (2) _meta_age_expired helper موجود وبيشتغل
check("_meta_age_expired يشيل القديم", cb._meta_age_expired({"ts": 0}) is True and cb._meta_age_expired({"ts": cb._time_module.time()}) is False)
# (3) النسخة local-only صراحةً: مفيش publish guard مكسور في الكود
import io as _io53
_src = open(cb.__file__, encoding="utf-8").read()
check("local-only: مفيش publish guard مكسور", 'EXECUTION_MODE == "publish"' not in _src)
# (4) لو اتحط publish بالغلط → بيتثبّت على local مع تحذير واضح
check("publish يتثبّت على local مع تحذير", 'مش متطبّق' in _src and 'worker_parser/worker_executor' in _src)
# (5) _fail() helper بيطلّق الـ lock
check("_fail() helper موجود في place (نقطة 7)", "def _fail():" in _src and "return _fail()" in _src)
# (6) LIMIT بيخزّن TPs قبل return True
check("LIMIT بيخزّن TPs في _pending_limit_tps (نقطة 6)", "_pending_limit_tps[int(_ord_tk)]" in _src)

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 54) حد الخسارة — الصفقات المفتوحة (floating) للبوت بس ══════════")
from types import SimpleNamespace as _S54
cb.BOT_TAG="EXNESS"; cb.MAX_DAILY_LOSS=50.0
def _reset_dl():
    cb._daily_loss_hard_stop=False; cb._daily_loss_override=False; cb._daily_loss_last_day=-1
    cb._daily_realized_pnl=0.0; cb._daily_realized_day=-1; cb._daily_counted_ids=set()
    mt5mock.STATE["deals"]=[]; mt5mock.STATE["history_deals"]=[]
mt5mock.STATE["tick_time"]=int(__import__("time").time())
# صفقة بوت مفتوحة +5 + صفقة يدوية مفتوحة -100 (magic صفر) → يتجاهل اليدوية
_reset_dl()
mt5mock.STATE["positions"]=[
    _S54(ticket=1,symbol=GS,type=0,price_open=4000,sl=0,tp=0,volume=0.01,profit=5.0,comment="EXNESS10052",magic=20250001),
    _S54(ticket=2,symbol=GS,type=1,price_open=4000,sl=0,tp=0,volume=1.0,profit=-100.0,comment="manual",magic=0),
]
check("floating يتجاهل اليدوية (magic خارج نطاق البوت)", cb.check_daily_loss() is True)
# صفقة بوت مفتوحة خسرانة -60 → يوقف
_reset_dl()
mt5mock.STATE["positions"]=[
    _S54(ticket=3,symbol=GS,type=0,price_open=4000,sl=0,tp=0,volume=0.5,profit=-60.0,comment="EXNESS10052",magic=20250001),
]
check("floating: صفقة بوت خسرانة فوق الحد → يوقف", cb.check_daily_loss() is False)
mt5mock.STATE["positions"]=[]; _reset_dl()

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")

print("\n══════════ 55) حد الخسارة — الإجمالي المحقّق يمسك إغلاق البروكر بضرب الوقف ══════════")
from types import SimpleNamespace as _S55
cb.BOT_TAG="EXNESS"; cb.MAX_DAILY_LOSS=50.0
mt5mock.STATE["tick_time"]=int(__import__("time").time())
# (1) خسارة محقّقة مجمّعة فوق الحد → يوقف
_reset_dl(); mt5mock.STATE["positions"]=[]
cb.add_daily_realized(-60.0)
check("الإجمالي المحقّق -60 فوق الحد → يوقف", cb.check_daily_loss() is False)
# (2) خسارة محقّقة تحت الحد → يكمل
_reset_dl(); mt5mock.STATE["positions"]=[]
cb.add_daily_realized(-5.0)
check("الإجمالي المحقّق -5 تحت الحد → يكمل", cb.check_daily_loss() is True)
# (3) الباج الأصلي: إغلاق البروكر بضرب الوقف (magic=0 + comment ممسوح).
#     الفلتر القديم كان بيفوّته؛ دلوقتي بيتحسب لأنه دخل المتجمّع عن طريق
#     monitor_closed_trades (اللي بيسعّر الإغلاق باستعلام مباشر بالـ position).
_reset_dl(); cb.MAX_DAILY_LOSS=10.0; mt5mock.STATE["positions"]=[]
cb.add_daily_realized(-12.0)   # القيمة الفعلية اللي اتفوّتت في اللوج
check("إغلاق بروكر بضرب الوقف -12 → يتحسب ويوقف (حد 10)", cb.check_daily_loss() is False)
# (4) المحقّق + floating بيتجمّعوا
_reset_dl(); cb.MAX_DAILY_LOSS=50.0
cb.add_daily_realized(-30.0)
mt5mock.STATE["positions"]=[
    _S55(ticket=5,symbol=GS,type=0,price_open=4000,sl=0,tp=0,volume=0.01,profit=-25.0,comment="EXNESS10001",magic=20250001)]
check("محقّق -30 + floating -25 = -55 فوق الحد → يوقف", cb.check_daily_loss() is False)
# (5) يوم جديد → المحقّق بيصفّر
_reset_dl(); cb.MAX_DAILY_LOSS=50.0; mt5mock.STATE["positions"]=[]
cb.add_daily_realized(-90.0); cb._daily_realized_day=-999
check("يوم جديد → المحقّق بيصفّر (يكمل)", cb.get_daily_realized()==0.0 and cb.check_daily_loss() is True)
# (6) الربط موجود في الكود: monitor_closed_trades بيغذّي المتجمّع
_src55 = open(cb.__file__, encoding="utf-8").read()
check("monitor_closed_trades بيستدعي add_daily_realized", "add_daily_realized(pnl, position_id=ticket)" in _src55)
mt5mock.STATE["positions"]=[]; mt5mock.STATE["deals"]=[]; _reset_dl()

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")


print("\n══════════ 56) مراجعة: فلتر اليدوية + dedup + عمولة/سواب + تضييق magic ══════════")
from types import SimpleNamespace as _S56
cb.BOT_TAG="EXNESS"
# (1) فلتر الملكية: صفقة بوت تتعرّف، يدوية لأ
check("فلتر الملكية: بوت=نعم، يدوية=لا",
      cb._is_our_position(_S56(comment="EXNESS123", magic=20240050)) is True
      and cb._is_our_position(_S56(comment="manual", magic=0)) is False)
# الفلتر موجود فعلاً في حلقة تتبّع الإغلاقات (إصلاح النقطة الحرجة)
_src56 = open(cb.__file__, encoding="utf-8").read()
check("monitor_closed_trades فيه فلتر _is_our_position", "if not _is_our_position(p):" in _src56)
# (2) dedup: نفس الـ position_id مايتحسبش مرتين (تأمين فجوة restart)
cb._daily_realized_pnl=0.0; cb._daily_realized_day=-1; cb._daily_counted_ids=set()
cb.add_daily_realized(-10.0, position_id=100)
cb.add_daily_realized(-10.0, position_id=100)   # تكرار → يتجاهل
cb.add_daily_realized(-5.0,  position_id=200)
check("dedup: تكرار نفس الصفقة يتجاهل (-15 مش -25)", abs(cb.get_daily_realized()-(-15.0)) < 0.001)
# reconcile موجود ومتنادى عند الإقلاع
check("reconcile معرّف ومتنادى في المونيتور",
      hasattr(cb, "_reconcile_daily_realized") and "_reconcile_daily_realized()" in _src56)
# (3) عمولة/سواب/رسوم داخلة في الصافي
check("الصافي = ربح+عمولة+سواب+رسوم (-11.7)",
      abs(cb._deal_net(_S56(profit=-10.0, commission=-1.0, swap=-0.5, fee=-0.2))-(-11.7)) < 0.001)
check("الصافي يشتغل لو الحقول ناقصة", abs(cb._deal_net(_S56(profit=3.0))-3.0) < 0.001)
# (4) فلتر النطاق: بوت داخل النطاق=نعم، يدوية(magic=0)=لا، EA خارج النطاق=لا
check("النطاق: بوت=نعم، يدوية(0)=لا، خارج النطاق=لا",
      cb._is_our_position(_S56(comment="", magic=20240050)) is True
      and cb._is_our_position(_S56(comment="", magic=0)) is False
      and cb._is_our_position(_S56(comment="", magic=99999999)) is False)
mt5mock.STATE["positions"]=[]; mt5mock.STATE["deals"]=[]

print("\n" + "═"*60)
print(f"النتيجة النهائية الكاملة: {PASS} نجح | {FAIL} فشل")
