"""Arabic message in the desk house style («القراءة على طول»):
verdict first, next step last, figures on short labeled lines, English digits,
Cairo 12-hour times, no code blocks, no tables, bold only for short anchors.
Alerts describe levels and math only — never "buy" or "sell".
"""
from __future__ import annotations

import datetime as dt

from .timeutil import ET, bob_time, et_dt, hm, parse_ts

DIR_WORD = {1: "فوق", -1: "تحت"}
VERIFY = {
    "agree": "متفق",
    "disagree": "مش متفق، «الكسر غير مؤكد عبر المصدرين»",
    "missing": "الشمعة مش موجودة في المصدر التاني",
    "na": "مش متاح",
}
DIGEST = [
    ("touch", "لمسة"), ("weak_close", "إغلاق بفوليوم ضعيف"), ("swing_candidate", "مرشح سوينج"),
    ("retest_after_fail", "إعادة اختبار بعد فشل"), ("prelim", "كسر مبدئي أول 30 دقيقة"),
    ("prelim_fail", "مبدئي ما اتأكدش"), ("swing_weak", "4س من غير فوليوم"),
]


def _p(x) -> str:
    return "—" if x is None else f"{x:.2f}"


def _pct(x) -> str:
    return "—" if x is None else f"{x:+.2f}%"


def _wrap(label: str, parts: list[str], width: int = 70) -> list[str]:
    lines, cur = [], f"{label}: "
    for i, p in enumerate(parts):
        piece = p + ("، " if i < len(parts) - 1 else "")
        if len(cur) + len(piece) > width and cur.strip() != f"{label}:":
            lines.append(cur.rstrip("، ").rstrip())
            cur = "  "
        cur += piece
    lines.append(cur.rstrip())
    return lines


def _lvl(t) -> str:
    if not t:
        return "مفيش مستوى معروف"
    p, name, src = t
    return f"{_p(p)} ({name})" if src != "chart" else f"{_p(p)} ({name}، مرجع شارت)"


def _item(it: dict) -> list[str]:
    e = it["event"]
    end = parse_ts(e["t_end"])
    out = []
    head = f"**{e['sym']} {DIR_WORD[e['dir']]} {_p(e['level'])} ({e['lname']})"
    if e["book"] == "swing":
        head += f" — swing {'CALL' if e['dir'] > 0 else 'PUT'}"
    out.append(head + "**")
    if e["book"] == "scalp":
        out.append(f"الشمعة: 15د، قفلت {bob_time(end)}")
        if e.get("extra", {}).get("promoted_from"):
            out.append("أول 30 دقيقة: الشمعة التانية أكدت الكسر")
    elif e["kind"] == "swing_prebell":
        out.append(f"شمعة 4س التانية: مبدئية لحد {bob_time(end)}")
        out.append("بتتأكد بالقفل الرسمي")
    else:
        out.append(f"شمعة 4س: قفلت {bob_time(end)}")
        out.append("اليومي: مبدئي لحد القفل الرسمي" if e.get("prov") else "اليومي: اتأكد بالقفل")
    out.append(f"الإغلاق: {_p(e['price'])}")
    if e.get("vr") is not None:
        line = f"الفوليوم: {e['vr']:.1f}x المتوسط"
        if e.get("vr_slot"):
            tag = "نفس الفترة" if e["book"] == "swing" else "نفس التوقيت"
            line += f" ({tag} {e['vr_slot']:.1f}x)"
        out.append(line)
    if e.get("grade"):
        out.append(f"القوة: {e['grade']} — {e['reason']}")
    if e.get("rs") is not None and e.get("rs_vs"):
        out.append(f"مقارنة بـ {e['rs_vs']}: {_pct(e['rs'])}")
    out.append(f"المقاومة الجاية: {_lvl(it.get('next_res'))}")
    out.append(f"الدعم الجاي: {_lvl(it.get('next_sup'))}")
    if it.get("also"):
        out += _wrap("كسر كمان", it["also"])
    if "verify" in it:
        out.append(f"المصدر التاني: {VERIFY.get(it['verify'].get('status'), 'مش متاح')}")
    if it.get("contract"):
        c = it["contract"]
        out.append(f"عقد تقديري: {c['type']} {c['strike']:g}، {c['expiry']} ({c['dte']} يوم)")
        out.append("تقدير، يتأكد من سلسلة Webull قبل الدخول")
    if it.get("plan_note"):
        out.append(f"الخطة: {it['plan_note']}")
    return out


def _next_slot(cfg: dict, now: dt.datetime) -> str:
    day = now.astimezone(ET).date()
    slots = sorted(et_dt(day, hm(t)) for t in list(cfg["schedule_et"]) + [cfg["prebell_et"], cfg["eod_et"]])
    nxt = [s for s in slots if s > now]
    return bob_time(nxt[0]) if nxt else "خطة الصباح بكرة"


def _regime_lines(reg: dict) -> list[str]:
    out = []
    w = reg.get("wti")
    alerts = {g["gauge"] for g in reg.get("gauges", []) if g.get("trig")}
    if w:
        src = f"Webull {w['symbol']}" + (f"، متأخر {w['delay']} د" if w.get("delay") else "")
        out.append(f"{'⚠ ' if 'WTI' in alerts else ''}WTI: {w['price']:.2f}، {_pct(w['chg'])} ({src})")
    else:
        out.append("WTI: مش متاح في التشغيلة دي")
    v = reg.get("vix")
    if v:
        out.append(f"{'⚠ ' if 'VIX' in alerts else ''}VIX: {v['price']:.2f}، {_pct(v['chg'])}")
    return out


def compose(res: dict, cfg: dict) -> str:
    now = parse_ts(res["now"])
    mode = res.get("mode")
    if mode == "closed":
        return ""
    title = {"hourly": "ملخص", "prebell": "قبل الجرس", "eod": "قفل اليوم"}.get(mode, "ملخص")
    L = [f"**{title} {bob_time(now)}**"]
    items = res.get("items", [])
    n_sc = sum(1 for it in items if it["event"]["book"] == "scalp")
    n_sw = sum(1 for it in items if it["event"]["book"] == "swing")
    if res.get("blind"):
        L.append("الحكم: البيانات مش واصلة، المحرك مش شايف السوق")
    elif mode == "eod":
        L.append(_eod_verdict(res))
    elif items:
        parts = []
        if n_sc:
            parts.append(f"{n_sc} كسر سكالب مؤكد")
        if n_sw:
            parts.append(f"{n_sw} سوينج")
        more = len(res.get("more", []))
        L.append("الحكم: " + " و".join(parts) + (f"، وكمان {more} اسم" if more else ""))
    else:
        L.append("الحكم: مفيش كسر جديد يستاهل")
    for w in res.get("warnings", []):
        L.append(f"⚠ {w}")
    cl = res.get("cluster")
    if cl:
        L.append(f"السوق: {cl['n']} اسم كسروا {DIR_WORD[cl['dir']]} مع بعض، ده حدث واحد مش {cl['n']} إشارة")

    for it in items:
        L.append("")
        L += _item(it)
    if res.get("more"):
        L.append("")
        L += _wrap("وكمان كسروا", res["more"])

    fails = res.get("failed_notices", [])
    if fails:
        L.append("")
        L.append("**كسر اتبعت وفشل**")
        for f in fails:
            L.append(f"- {f['sym']} {DIR_WORD[f['dir']]} {_p(f['level'])}: رجع قفل جوه {bob_time(parse_ts(f['t_end']))}")

    for key, title_b in (("movers_morning", "لوحة المحركين، الصبح"), ("movers_midday", "لوحة المحركين، الضهر")):
        rows = res.get(key)
        if rows:
            L.append("")
            L.append(f"**{title_b}**")
            up = [f"{s} {_pct(p)}" for s, p in rows if p > 0]
            dn = [f"{s} {_pct(p)}" for s, p in reversed(rows) if p < 0]
            if up:
                L += _wrap("طالع", up)
            if dn:
                L += _wrap("نازل", dn)

    w1 = res.get("w1") or {}
    show_w1 = mode in ("prebell", "eod") or res.get("movers_midday") is not None
    if show_w1:
        for sym, st in w1.items():
            if st.get("signal"):
                tag = "رسمي" if st.get("official") else "مبدئي"
                L.append(f"W1 {sym}: إشارة {tag}، RSI2 {st['rsi2']:.1f}، فوق SMA200 {st['sma200']:.2f}")

    if mode == "eod":
        L += _eod_block(res)

    if res.get("prelim_pending"):
        L.append("")
        L += _wrap("مبدئي مستني الشمعة الجاية", res["prelim_pending"])

    dg = res.get("digest", {})
    parts = [f"{dg[k]} {w}" for k, w in DIGEST if dg.get(k)]
    if parts:
        L.append("")
        L += _wrap("اتسجل للملخص", parts)
    L.append("")
    L += _regime_lines(res.get("regime", {}))
    L.append(f"الجاي: {_next_slot(cfg, now)}")
    L.append("تحليل على الورق، القرار لبوب")
    return "\n".join(L)


def _eod_verdict(res: dict) -> str:
    e = res.get("eod", {})
    a, b = e.get("alerts", {}), e.get("baseline", {})
    if not e.get("breaks"):
        return "الحكم: مفيش كسرات سكالب النهارده"
    fa, fb = a.get("first_fav_pct"), b.get("first_fav_pct")
    if fa is None or fb is None:
        return "الحكم: العينة صغيرة للمقارنة"
    if fa >= fb + 5:
        return "الحكم: التنبيهات كانت أحسن من الشمعة العادية النهارده"
    if fa <= fb - 5:
        return "الحكم: التنبيهات كانت أضعف من الشمعة العادية النهارده"
    return "الحكم: التنبيهات زي الشمعة العادية النهارده"


def _eod_block(res: dict) -> list[str]:
    e = res.get("eod", {})
    out = ["", "**كسرات السكالب**"]
    out.append(f"العدد: {e.get('breaks', 0)}")
    if e.get("breaks"):
        out.append(f"لسه في نفس الناحية عند القفل: {e['held']} من {e['breaks']}")
        out.append(f"رجعوا قفلوا جوه خلال اليوم: {e.get('failed_intraday', 0)}")
    a, b = e.get("alerts", {}), e.get("baseline", {})
    if a.get("n60"):
        out += ["", "**بعد ساعة من التنبيه، المتوسط**"]
        out.append(f"أحسن حركة مع الكسر: +{a['mfe60']:.2f} ATR")
        out.append(f"أسوأ حركة ضده: -{a['mae60']:.2f} ATR")
        if a.get("first_fav_pct") is not None:
            out.append(f"+0.5 ATR قبل -0.5: {a['first_fav_pct']:.0f}% من {a['n_first']}")
        if b.get("first_fav_pct") is not None:
            out.append(f"نفس الحساب على أي شمعة: {b['first_fav_pct']:.0f}% من {b['n_first']}")
        out.append("يوم واحد مش حكم، الحكم على 4 أسابيع")
    out += ["", "**السوينج**"]
    out.append(f"اتأكد مبدئي النهارده: {e.get('swing_prov', 0)}")
    if e.get("swing_prov"):
        out.append(f"القفل الرسمي أكد: {e.get('swing_ok', 0)}، فشل: {e.get('swing_fail', 0)}")
    if e.get("swing_close"):
        out.append(f"اتكسر على القفل، للبكرة: {len(e['swing_close'])}، تفاصيلهم فوق")
    h = res.get("health", {})
    ok = not (h.get("missing") or h.get("lagging") or h.get("stale_level_dates"))
    out.append(f"البيانات: {'سليمة' if ok else 'فيها نقص، شوف التحذيرات فوق'}")
    return out
