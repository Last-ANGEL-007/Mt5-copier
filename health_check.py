#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MYBOT — فحص صحة اللوج + تقرير أداء القنوات
الاستخدام:
    python health_check.py LOG.txt
    python health_check.py LOG.txt --max-loss 15

بيطلّع تقريرين:
  1) فحص صحة: 🔴 حرج / 🟡 تشغيلي / 🟢 تعامل سليم
  2) أداء كل قناة: عدد الصفقات، ربح/خسارة، صافي، نسبة الفوز
"""
import re
import sys
import argparse
from collections import defaultdict

# ── أنماط اللوج ──────────────────────────────────────────────────────────────
RE_CLOSED = re.compile(
    r'(✅|❌)\s*CLOSED\s+#(\d+)\s*\|\s*(BUY|SELL)\s+(\S+)\s*\|\s*'
    r'Entry:([\d.]+)\s*\|\s*PnL:\s*([^|]+?)\s*\|\s*(WIN|LOSS|BE)?\s*\|\s*'
    r'CH:([^|]+?)\s*(?:\||$)')
RE_DATE = re.compile(r'(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})')


def _parse_pnl(tok):
    """يحوّل '$-14.84' أو '+$3.56' أو '-$0.75' لـ float"""
    t = tok.replace('$', '').replace(' ', '').strip()
    try:
        return float(t)
    except ValueError:
        return 0.0


def analyze(path, max_loss):
    lines = open(path, encoding='utf-8', errors='ignore').read().split('\n')

    closed = []            # (status, ticket, side, sym, entry, pnl, result, channel)
    seen_tickets = set()
    critical, operational, healthy = [], [], []

    # عدّادات
    cnt = defaultdict(int)

    for ln in lines:
        # ── الصفقات المقفولة ──
        m = RE_CLOSED.search(ln)
        if m:
            status, tk, side, sym, entry, pnl_tok, result, ch = m.groups()
            tk = tk.strip()
            if tk in seen_tickets:      # نفس الصفقة اتسجّلت مرتين
                continue
            seen_tickets.add(tk)
            pnl = _parse_pnl(pnl_tok)
            ch = ch.strip()
            result = result or ('WIN' if pnl > 0 else 'LOSS' if pnl < 0 else 'BE')
            closed.append((status, tk, side, sym, entry, pnl, result, ch))
            # 🔴 خسارة فوق الحد
            if pnl < -abs(max_loss) * 1.10:   # تجاوز 10% فوق الحد
                d = RE_DATE.search(ln)
                critical.append(
                    f"خسارة فوق الحد: #{tk} {side} {ch} = ${pnl:.2f} "
                    f"(الحد ${max_loss}) {('@'+d.group(1)) if d else ''}")
            continue

        # ── 🔴 مؤشرات حرجة (crash/restart حقيقي من watchdog فقط) ──
        if re.search(r'(bot|worker|process).{0,20}(crashed|exited|died)', ln, re.I) \
           or 'Restarting bot' in ln or '💀 BOT' in ln:
            critical.append("crash/restart: " + ln.strip()[:120])
        # tracebacks: نفصل ضوضاء الـ dashboard (اتصالات خارجية بتتقطع) عن الحقيقي
        if 'Traceback' in ln:
            cnt['traceback_raw'] += 1
        if 'duplicate execution blocked' not in ln and re.search(r'تنفيذ مزدوج|double exec', ln):
            critical.append("تنفيذ مزدوج محتمل: " + ln.strip()[:120])

        # ── 🟡 تشغيلي ──
        if 'No money' in ln or '10019' in ln:
            cnt['no_money'] += 1
        if 'AutoTrading disabled' in ln or '10027' in ln:
            cnt['autotrading_off'] += 1
        if 'Invalid stops' in ln or '10016' in ln:
            cnt['invalid_stops'] += 1
        if 'Breakeven failed' in ln:
            cnt['breakeven_failed'] += 1
        if "Invalid \"sl\"" in ln or 'Invalid sl' in ln:
            cnt['invalid_sl'] += 1
        if 'socketserver' in ln or 'process_request_thread' in ln or 'wsgiref' in ln:
            cnt['dash_noise'] += 1

        # ── 🟢 تعامل سليم (نجاحات) ──
        if 'رفضه Claude' in ln:
            cnt['claude_rejected'] += 1
        if 'أكّده Claude' in ln:
            cnt['claude_confirmed'] += 1
        if 'SL مضيّق' in ln or 'اتضيّق' in ln:
            cnt['sl_capped'] += 1
        if 'غلط الجهة' in ln:
            cnt['sl_side_fixed'] += 1
        if 'Duplicate skip' in ln or 'Duplicate signal' in ln or 'duplicate execution blocked' in ln:
            cnt['dup_blocked'] += 1
        if 'venting' in ln.lower() or ('تجاهل' in ln and 'Conditional' in ln):
            cnt['rant_rejected'] += 1

    if cnt['traceback_raw']:
        _real_tb = cnt['traceback_raw'] - cnt['dash_noise']
        if _real_tb > 0:
            critical.append(f"عدد الـ tracebacks الحقيقية: {_real_tb}")
        if cnt['dash_noise']:
            operational.append(
                f"اتصالات dashboard اتقطعت: {cnt['dash_noise']} (غير مؤثّر — الـ dashboard بيكمّل)")

    # 🟡 تجميع التشغيلي
    if cnt['no_money']:
        operational.append(f"No money (رصيد ناقص): {cnt['no_money']} مرة → محتاج إيداع")
    if cnt['autotrading_off']:
        operational.append(f"AutoTrading معطّل: {cnt['autotrading_off']} مرة → Ctrl+E في MT5")
    if cnt['invalid_stops']:
        operational.append(f"Invalid stops: {cnt['invalid_stops']} مرة")
    if cnt['breakeven_failed']:
        operational.append(f"Breakeven failed: {cnt['breakeven_failed']} مرة")
    if cnt['invalid_sl']:
        operational.append(f"Invalid sl argument: {cnt['invalid_sl']} مرة")

    # 🟢 تجميع النجاحات
    for key, label in [
        ('claude_rejected', 'إشارات رفضها Claude (وهمية)'),
        ('claude_confirmed', 'أوامر شرطية أكّدها Claude'),
        ('sl_capped', 'SL اتضيّق لاحترام الحد'),
        ('sl_side_fixed', 'SL غلط الجهة اتصلّح'),
        ('dup_blocked', 'تكرار اتمنع'),
        ('rant_rejected', 'رغوة/تكرار اترفض'),
    ]:
        if cnt[key]:
            healthy.append(f"{label}: {cnt[key]}")

    return closed, critical, operational, healthy


def per_channel(closed):
    ch = defaultdict(lambda: {'w': 0, 'l': 0, 'be': 0, 'pnl': 0.0, 'n': 0})
    for _s, _tk, _side, _sym, _e, pnl, result, channel in closed:
        c = ch[channel]
        c['n'] += 1
        c['pnl'] += pnl
        if result == 'WIN':
            c['w'] += 1
        elif result == 'LOSS':
            c['l'] += 1
        else:
            c['be'] += 1
    return ch


def fmt_report(path, closed, critical, operational, healthy, ch):
    out = []
    out.append("=" * 64)
    out.append(f"  تقرير MYBOT — {path}")
    out.append("=" * 64)

    # ── فحص الصحة ──
    out.append("\n■ فحص الصحة")
    out.append("-" * 40)
    if critical:
        out.append("🔴 حرج (محتاج تدخّل كود/فوري):")
        for c in critical:
            out.append(f"    • {c}")
    else:
        out.append("🔴 حرج: لا شيء ✅ (مفيش crash/خسارة فوق الحد/تنفيذ مزدوج)")
    if operational:
        out.append("🟡 تشغيلي (مش كود — إيداع/إعدادات):")
        for o in operational:
            out.append(f"    • {o}")
    else:
        out.append("🟡 تشغيلي: لا شيء")
    if healthy:
        out.append("🟢 تعامل سليم (البوت رفض/صلّح صح):")
        for h in healthy:
            out.append(f"    • {h}")

    # ── أداء القنوات ──
    out.append("\n■ أداء القنوات (الصفقات المقفولة)")
    out.append("-" * 40)
    tot_pnl = sum(v['pnl'] for v in ch.values())
    tot_w = sum(v['w'] for v in ch.values())
    tot_l = sum(v['l'] for v in ch.values())
    tot_n = sum(v['n'] for v in ch.values())
    rows = sorted(ch.items(), key=lambda kv: kv[1]['pnl'], reverse=True)
    out.append(f"{'القناة':<22}{'صفقات':>7}{'فوز':>5}{'خسارة':>7}{'صافي $':>10}{'فوز%':>7}")
    for name, v in rows:
        wr = (v['w'] / v['n'] * 100) if v['n'] else 0
        sign = '+' if v['pnl'] >= 0 else ''
        out.append(f"{name[:21]:<22}{v['n']:>7}{v['w']:>5}{v['l']:>7}"
                   f"{sign+format(v['pnl'],'.2f'):>10}{wr:>6.0f}%")
    out.append("-" * 58)
    wr_t = (tot_w / tot_n * 100) if tot_n else 0
    sign = '+' if tot_pnl >= 0 else ''
    out.append(f"{'الإجمالي':<22}{tot_n:>7}{tot_w:>5}{tot_l:>7}"
               f"{sign+format(tot_pnl,'.2f'):>10}{wr_t:>6.0f}%")

    # ── أفضل/أسوأ قناة ──
    if rows:
        best = rows[0]
        worst = rows[-1]
        out.append(f"\n  🏆 أفضل قناة:  {best[0]}  ({'+' if best[1]['pnl']>=0 else ''}{best[1]['pnl']:.2f}$)")
        out.append(f"  📉 أسوأ قناة:  {worst[0]}  ({'+' if worst[1]['pnl']>=0 else ''}{worst[1]['pnl']:.2f}$)")
    out.append("")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("logfile")
    ap.add_argument("--max-loss", type=float, default=15.0,
                    help="الحد الأقصى للخسارة (افتراضي 15)")
    args = ap.parse_args()
    closed, critical, operational, healthy = analyze(args.logfile, args.max_loss)
    ch = per_channel(closed)
    print(fmt_report(args.logfile, closed, critical, operational, healthy, ch))


if __name__ == "__main__":
    main()
