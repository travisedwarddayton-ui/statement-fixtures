#!/usr/bin/env python3
"""Accountant-grade audit of generated statement fixtures.

Checks each statement in isolation, the rendered PDF against its ground truth,
and the series as a whole. Exits non-zero if any check fails.
"""

import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

# Plausibility ceilings by channel, in cents. A card-present POS line running to
# five figures is not a coherent retail charge.
POS_CEILING = 250_000
DEPOSIT_FLOOR = 100


class Audit:
    def __init__(self):
        self.failures = []
        self.checks = 0

    def check(self, cond, scope, msg):
        self.checks += 1
        if not cond:
            self.failures.append(f"{scope}: {msg}")
        return cond


def money(c):
    return f"${c/100:,.2f}"


def parse_pdf(path):
    """Pull the summary strip and transaction rows back out of the rendered PDF."""
    txt = subprocess.run(
        ["pdftotext", "-layout", str(path), "-"],
        capture_output=True, text=True, check=True,
    ).stdout

    def grab(pattern):
        m = re.search(pattern, txt)
        if not m:
            return None
        raw = m.group(1).replace(",", "").replace("$", "").replace(" ", "")
        return round(float(raw) * 100)

    summary = re.search(
        r"Starting Balance\s+Income\s+Expenses\s+Ending Balance\s*\n\s*"
        r"(-?\$ [\d,]+\.\d{2})\s+(-?\$ [\d,]+\.\d{2})\s+"
        r"(-?\$ [\d,]+\.\d{2})\s+(-?\$ [\d,]+\.\d{2})",
        txt,
    )
    vals = None
    if summary:
        vals = [
            round(float(g.replace("$", "").replace(",", "").replace(" ", "")) * 100)
            for g in summary.groups()
        ]

    rows = re.findall(
        r"^([A-Z][a-z]{2} \d{2})\s+(.+?)\s{2,}(POS|External|Withdrawal|Deposit)\s+(-?[\d,]+\.\d{2})\s*$",
        txt,
        re.M,
    )
    amounts = [round(float(r[3].replace(",", "")) * 100) for r in rows]
    pages = len(re.findall(r"Page \d+ of \d+", txt))
    page_decl = re.search(r"Page 1 of (\d+)", txt)
    return {
        "summary": vals,
        "row_amounts": amounts,
        "row_count": len(rows),
        "footer_pages": pages,
        "declared_pages": int(page_decl.group(1)) if page_decl else None,
    }


def audit_statement(a, stmt, pdf_path, lo, hi):
    scope = stmt["period"] if "period" in stmt else f"{stmt['year']}-{stmt['month']:02d}"
    txns = stmt["transactions"]
    start = stmt["starting_balance_cents"]
    inc = stmt["income_cents"]
    exp = stmt["expenses_cents"]
    end = stmt["ending_balance_cents"]

    deposits = [t for t in txns if t["amount_cents"] > 0]
    withdrawals = [t for t in txns if t["amount_cents"] < 0]

    # --- 1. the summary strip must be the sum of the ledger -----------------
    a.check(sum(t["amount_cents"] for t in deposits) == inc, scope,
            f"deposits {money(sum(t['amount_cents'] for t in deposits))} != stated income {money(inc)}")
    a.check(sum(t["amount_cents"] for t in withdrawals) == exp, scope,
            f"withdrawals {money(sum(t['amount_cents'] for t in withdrawals))} != stated expenses {money(exp)}")

    # --- 2. the balance equation -------------------------------------------
    a.check(start + inc + exp == end, scope,
            f"{money(start)} + {money(inc)} + {money(exp)} != {money(end)}")

    # --- 3. running balance must never go negative -------------------------
    bal = start
    low, low_at = bal, None
    for t in sorted(txns, key=lambda t: t["date"]):
        bal += t["amount_cents"]
        if bal < low:
            low, low_at = bal, t["date"]
    a.check(low >= 0, scope,
            f"running balance goes negative: {money(low)} on {low_at} (no overdraft line)")
    a.check(bal == end, scope, f"replayed ledger ends at {money(bal)}, statement says {money(end)}")

    # --- 4. per-line sanity -------------------------------------------------
    for t in txns:
        if t["direction"] == "Deposit":
            a.check(t["amount_cents"] > 0, scope, f"deposit with non-positive amount: {t}")
        else:
            a.check(t["amount_cents"] < 0, scope, f"withdrawal with non-negative amount: {t}")
        a.check(t["amount_cents"] != 0, scope, f"zero-amount line: {t}")
        if t["channel"] == "POS":
            a.check(abs(t["amount_cents"]) <= POS_CEILING, scope,
                    f"implausible POS charge {money(abs(t['amount_cents']))} for {t['description']!r}")
        if t["amount_cents"] > 0:
            a.check(t["amount_cents"] >= DEPOSIT_FLOOR, scope,
                    f"dust deposit {money(t['amount_cents'])} for {t['description']!r}")

    # --- 5. dates inside the stated period ---------------------------------
    ps, pe = stmt["period_start"], stmt["period_end"]
    for t in txns:
        a.check(ps <= t["date"] <= pe, scope, f"line dated {t['date']} outside {ps}..{pe}")

    # --- 6. no accidental double-posting -----------------------------------
    dupes = [k for k, n in Counter(
        (t["date"], t["description"], t["amount_cents"]) for t in txns).items() if n > 1]
    a.check(not dupes, scope, f"identical lines posted twice: {dupes[:3]}")

    # --- 7. requested income band ------------------------------------------
    a.check(lo * 100 <= inc <= hi * 100, scope,
            f"income {money(inc)} outside requested band ${lo:,}-${hi:,}")

    # --- 8. the PDF must state what the truth file claims -------------------
    if pdf_path.exists():
        p = parse_pdf(pdf_path)
        a.check(p["summary"] is not None, scope, "could not parse summary strip from PDF")
        if p["summary"]:
            a.check(p["summary"] == [start, inc, exp, end], scope,
                    f"PDF summary {[money(v) for v in p['summary']]} != truth "
                    f"{[money(v) for v in (start, inc, exp, end)]}")
        a.check(p["row_count"] == len(txns), scope,
                f"PDF renders {p['row_count']} lines, truth has {len(txns)} (rows lost in pagination)")
        if p["row_count"] == len(txns):
            a.check(sum(p["row_amounts"]) == inc + exp, scope,
                    f"PDF line amounts sum to {money(sum(p['row_amounts']))}, "
                    f"expected net {money(inc + exp)}")
        a.check(p["footer_pages"] == p["declared_pages"], scope,
                f"footer says 'of {p['declared_pages']}' but {p['footer_pages']} pages rendered")


def audit_series(a, stmts):
    """Statements must articulate: each period continues the last."""
    for prev, cur in zip(stmts, stmts[1:]):
        pscope = f"{prev['period_start'][:7]} -> {cur['period_start'][:7]}"
        a.check(prev["ending_balance_cents"] == cur["starting_balance_cents"], pscope,
                f"ending {money(prev['ending_balance_cents'])} does not carry forward to "
                f"opening {money(cur['starting_balance_cents'])}")
        expected = date.fromisoformat(prev["period_end"]) + timedelta(days=1)
        a.check(date.fromisoformat(cur["period_start"]) == expected, pscope,
                f"period gap: {prev['period_end']} then {cur['period_start']}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="out")
    ap.add_argument("--income-min", type=int, default=30_000)
    ap.add_argument("--income-max", type=int, default=50_000)
    args = ap.parse_args()

    d = Path(args.dir)
    truths = sorted(d.glob("*.truth.json"))
    if not truths:
        print(f"no fixtures in {d.resolve()}")
        return 1

    stmts = [json.loads(p.read_text()) for p in truths]
    a = Audit()
    for p, s in zip(truths, stmts):
        audit_statement(a, s, d / s.get("pdf", p.name.replace(".truth.json", ".pdf")),
                        args.income_min, args.income_max)
    audit_series(a, stmts)

    print(f"{len(stmts)} statements, {a.checks} checks")
    if a.failures:
        print(f"\n{len(a.failures)} FAILED:\n")
        for f in a.failures[:40]:
            print(f"  - {f}")
        if len(a.failures) > 40:
            print(f"  ... and {len(a.failures) - 40} more")
        return 1
    print("all checks pass")
    return 0


if __name__ == "__main__":
    sys.exit(main())
