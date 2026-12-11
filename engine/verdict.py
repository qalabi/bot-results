#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""الحكم على القياس الأمامي مقابل الشريط اللي اتفقنا عليه.

الشريط (اتحدد قبل بدء القياس، ومش بيتغير بعده):
  1) 300 صفقة مقفولة على الأقل.
  2) متوسط R للصفقة ≥ +0.02
  3) t ≥ 2
  4) أقصى هبوط ≤ 15R

أي تغيير في القاعدة أو الأزواج أو الوقف بعد 2026-12-10 17:19 القاهرة
بيلغي القياس ويبدأ العد من صفر.

الاستخدام: python3 verdict.py
"""
import json
import math
import statistics
from pathlib import Path

TRADES = Path(__file__).resolve().parent / "trades.jsonl"
BAR_N = 300
BAR_MEAN = 0.02
BAR_T = 2.0
BAR_DD = 15.0


def main():
    rows = []
    if TRADES.exists():
        for line in TRADES.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            if row.get("test"):
                continue
            if row.get("r") is None:
                continue
            rows.append(row)
    n = len(rows)
    if n == 0:
        print("مفيش صفقات مقفولة لسه. القياس بدأ 2026-12-10 17:19 القاهرة.")
        print("الشريط: %d صفقة · متوسط ≥ %+.2fR · t ≥ %.1f · هبوط ≤ %.0fR" % (BAR_N, BAR_MEAN, BAR_T, BAR_DD))
        return
    rs = [float(r["r"]) for r in rows]
    mean = statistics.mean(rs)
    sd = statistics.pstdev(rs) or 1e-9
    t = mean / (sd / math.sqrt(n))
    cum = peak = dd = 0.0
    for r in rs:
        cum += r
        peak = max(peak, cum)
        dd = min(dd, cum - peak)
    wr = 100.0 * sum(1 for r in rs if r > 0) / n
    checks = [
        ("عدد الصفقات ≥ %d" % BAR_N, n >= BAR_N, "%d" % n),
        ("متوسط R ≥ %+.2f" % BAR_MEAN, mean >= BAR_MEAN, "%+.3f" % mean),
        ("t ≥ %.1f" % BAR_T, t >= BAR_T, "%+.2f" % t),
        ("أقصى هبوط ≤ %.0fR" % BAR_DD, abs(dd) <= BAR_DD, "%.1fR" % dd),
    ]
    print("القياس الأمامي: %d صفقة مقفولة · نسبة الصواب %.1f%% · مجموع %.1fR" % (n, wr, sum(rs)))
    for label, ok, value in checks:
        print("  [%s] %-22s الحالي: %s" % ("✔" if ok else "✘", label, value))
    passed = all(ok for _, ok, _ in checks)
    print("\nالحكم: %s" % ("نجح — يستحق فلوس حقيقية بحد 1% للصفقة" if passed else "لسه مش ناجح — مفيش فلوس حقيقية"))
    if not passed:
        missing = [label for label, ok, _ in checks if not ok]
        print("الناقص: " + " · ".join(missing))


if __name__ == "__main__":
    main()
