#!/usr/bin/env python3
"""Synthetic monthly bank-statement fixtures.

Emits PDFs that mirror the Novo/pdfmake statement layout (same header block,
summary strip, transaction table and footer) using a fictional institution and
account holder, plus a ground-truth JSON sidecar per statement so an extraction
pipeline can be asserted against exact expected values.

Accounting invariants held by construction, in integer cents:
  * deposits sum exactly to stated income; withdrawals to stated expenses
  * opening + income - expenses == closing
  * each month opens on the prior month's closing balance (the series articulates)
  * the running balance never goes negative -- spend is scheduled behind cleared
    funds, exactly as an account with no overdraft line behaves
  * every line amount is plausible for its channel; the month balances through a
    reserve transfer, not through an inflated retail charge

Deterministic: same --seed produces identical content.
"""

import argparse
import calendar
import json
from datetime import date
from pathlib import Path
from random import Random

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

PAGE_W, PAGE_H = letter

# --- fictional institution / account holder -------------------------------
BANK_NAME = "Cascade Ridge Savings, F.A., Member FDIC"
BANK_ADDR1 = "410 Harbor Street"
BANK_ADDR2 = "Bellwether, OR 97045"
PROCESSOR = "Fixture Financial Inc."
PROCESSOR_PHONE = "(555) 010 - 4200"
ACCOUNT_MASK = "XXXX 4417"
CUSTOMER = ["Northgate Data Works", "Alex Moreno", "88 Vine Street", "Ashford, OR 97102"]

# --- layout ---------------------------------------------------------------
M_L, M_R = 40, 40
X_DATE = M_L
X_DESC = M_L + 70
X_TYPE = 430
X_AMT = PAGE_W - M_R
ROW_H = 30
BODY_FLOOR = 90
FONT = "Helvetica"
FONT_B = "Helvetica-Bold"

# --- transaction vocabulary ------------------------------------------------
# Per-vendor amount ranges in cents. A card-present line stays in card-present
# territory; nothing here can absorb a five-figure residual.
POS_VENDORS = {
    "CLOUDHOST.IO": (4_000, 32_000),
    "DATAPIPE SAAS": (2_400, 19_900),
    "OFFICE SUPPLY CO": (1_800, 24_000),
    "FUEL STOP 442": (3_200, 11_500),
    "PAPERTRAIL.APP": (900, 4_900),
    "MAILROOM PRO": (1_500, 8_800),
    "SEATGRID ANALYTICS": (4_900, 29_900),
    "DEVTOOLS MONTHLY": (1_900, 9_900),
    "PRINTWORKS 118": (2_200, 16_000),
    "COFFEE BAR 7TH ST": (400, 3_800),
    "PARKING GARAGE B": (1_000, 6_000),
    "TICKETLINE SUPPORT": (2_900, 12_000),
}
# Recurring subscriptions: same vendor, same amount, same day, every month.
SUBSCRIPTION_POOL = [
    "CLOUDHOST.IO", "DATAPIPE SAAS", "SEATGRID ANALYTICS",
    "DEVTOOLS MONTHLY", "PAPERTRAIL.APP",
]
CLIENT_SOURCES = [
    "NORTHWIND LOGISTICS ACH CREDIT",
    "ACME ANALYTICS INV {n}",
    "BRIGHTLEAF CONSULTING ACH",
    "Harbor Point LLC {n} Payment",
    "STELLAR SYSTEMS AP RUN {n}",
    "Cedar Grove Media INV {n}",
]
CONTRACTORS = ["J. Vance", "R. Okafor", "M. Delacroix", "P. Sandoval"]

DEPOSIT_FLOOR = 25_000        # $250 minimum client remittance
RESERVE_LINE = "Transfer to Operating Reserve"


def money(cents, signed=True):
    neg = cents < 0
    s = f"{abs(cents) / 100:,.2f}"
    return f"-{s}" if (neg and signed) else s


def summary_money(cents):
    s = f"$ {abs(cents) / 100:,.2f}"
    return f"-{s}" if cents < 0 else s


def split_exact(rng, total, n, floor):
    """Split `total` into n parts, each >= floor, summing exactly to total."""
    if n <= 0:
        return []
    if total < n * floor:
        n = max(1, total // floor)
    slack = total - n * floor
    weights = [rng.random() + 0.05 for _ in range(n)]
    tot = sum(weights)
    parts = [floor + int(slack * w / tot) for w in weights]
    parts[-1] += total - sum(parts)
    return parts


def make_profile(rng):
    """Facts that stay stable month over month, so recurring items recur."""
    subs = rng.sample(SUBSCRIPTION_POOL, 4)
    return {
        "payroll_days": sorted(rng.sample(range(3, 9), 1) + rng.sample(range(17, 23), 1)),
        "rent_amount": rng.randrange(280_000, 420_000, 500),
        "rent_day": rng.randint(1, 3),
        "insurance_amount": rng.randrange(18_000, 42_000, 100),
        "insurance_day": rng.randint(6, 11),
        "subscriptions": [
            {"vendor": v, "amount": rng.randint(*POS_VENDORS[v]), "day": rng.randint(1, 28)}
            for v in subs
        ],
        "contractors": rng.sample(CONTRACTORS, 2),
    }


def build_month(rng, year, month, opening, income_min, income_max, profile):
    """Compose one month. All arithmetic in integer cents."""
    ndays = calendar.monthrange(year, month)[1]
    income = rng.randint(income_min * 100, income_max * 100)

    # ---- deposits: two equal payroll runs on the profile cadence, then
    # ---- client remittances scattered across the month.
    deposits = []
    pay = int(income * rng.uniform(0.16, 0.22))
    for d in profile["payroll_days"]:
        deposits.append((min(d, ndays), "MERIDIAN HEALTH PAYROLL", "External", "Deposit", pay))
    remainder = income - 2 * pay
    n_client = rng.randint(3, 6)
    for amt in split_exact(rng, remainder, n_client, DEPOSIT_FLOOR):
        desc = rng.choice(CLIENT_SOURCES).format(n=rng.randint(10000, 99999))
        deposits.append((rng.randint(1, ndays), desc, "External", "Deposit", amt))
    assert sum(d[4] for d in deposits) == income

    # ---- withdrawal candidates, each sized plausibly for its own channel.
    cands = []
    cands.append((profile["rent_day"], "Office Lease - Suite 210", "", "Withdrawal",
                  profile["rent_amount"]))
    cands.append((profile["insurance_day"], "Insurance Premium - Commercial", "", "Withdrawal",
                  profile["insurance_amount"]))
    for s in profile["subscriptions"]:
        cands.append((min(s["day"], ndays), s["vendor"], "POS", "Withdrawal", s["amount"]))
    for name in profile["contractors"]:
        cands.append((rng.randint(8, min(26, ndays)), f"Contractor Payout {name}", "",
                      "Withdrawal", rng.randrange(120_000, 380_000, 500)))
    if month in (3, 6, 9, 12):
        cands.append((rng.randint(12, min(18, ndays)), "Quarterly Tax Remittance", "",
                      "Withdrawal", rng.randrange(180_000, 520_000, 1000)))
    for _ in range(rng.randint(8, 16)):
        v = rng.choice(list(POS_VENDORS))
        cands.append((rng.randint(1, ndays), v, "POS", "Withdrawal", rng.randint(*POS_VENDORS[v])))

    # ---- schedule against cleared funds: a withdrawal that would overdraw is
    # ---- deferred to the first later day the balance covers it, and dropped if
    # ---- the month ends first. This is what makes the running balance coherent.
    dep_by_day = {}
    for d, desc, ch, dirn, amt in deposits:
        dep_by_day.setdefault(d, []).append((desc, ch, dirn, amt))

    pending = sorted(cands, key=lambda c: (c[0], -c[4]))
    scheduled, bal = [], opening
    for day in range(1, ndays + 1):
        for desc, ch, dirn, amt in dep_by_day.get(day, []):
            bal += amt
            scheduled.append((day, desc, ch, dirn, amt))
        still = []
        for c in pending:
            if c[0] > day:
                still.append(c)
                continue
            if bal - c[4] >= 0:
                bal -= c[4]
                scheduled.append((day, c[1], c[2], c[3], -c[4]))
            else:
                still.append(c)          # retry tomorrow, funds may clear
        pending = still

    # ---- sweep the surplus to reserve, so the closing balance is a decision
    # ---- rather than an accident. Legitimately large, unlike a retail line.
    target_close = rng.randint(150_000, 900_000)
    if bal - target_close >= 50_000:
        sweep = bal - target_close
        # `bal` is the end-of-month figure, so the sweep must post after every
        # other line -- dated earlier it would overdraw the days that follow.
        last_day = max((t[0] for t in scheduled), default=ndays)
        sweep_day = max(last_day, ndays - rng.randint(0, 3))
        scheduled.append((sweep_day, RESERVE_LINE, "", "Withdrawal", -sweep))
        bal -= sweep

    txns = sorted(scheduled, key=lambda t: t[0])
    expenses = sum(t[4] for t in txns if t[4] < 0)
    closing = opening + income + expenses
    assert sum(t[4] for t in txns if t[4] > 0) == income
    assert closing == bal >= 0

    return {
        "period": f"{year}-{month:02d}",
        "year": year,
        "month": month,
        "period_start": date(year, month, 1).isoformat(),
        "period_end": date(year, month, ndays).isoformat(),
        "starting_balance_cents": opening,
        "income_cents": income,
        "expenses_cents": expenses,
        "ending_balance_cents": closing,
        "transactions": [
            {
                "date": date(year, month, d).isoformat(),
                "description": desc,
                "channel": ch,
                "direction": dirn,
                "amount_cents": amt,
            }
            for d, desc, ch, dirn, amt in txns
        ],
    }


def draw_page_header(c, stmt, mark):
    y = PAGE_H - 40
    c.setFont(FONT, 13)
    c.drawCentredString(PAGE_W / 2 + 60, y, "Monthly Account Statement")

    y = PAGE_H - 92
    c.setFont(FONT, 8.5)
    c.drawString(M_L, y, "Deposit account services provided by:")
    c.setFont(FONT_B, 8.5)
    c.drawString(380, y, "Account Number")
    c.setFont(FONT, 8.5)
    c.drawString(M_L, y - 12, BANK_NAME)
    c.drawString(380, y - 12, ACCOUNT_MASK)
    c.setFont(FONT_B, 8.5)
    c.drawString(380, y - 26, "Statement Date")
    c.setFont(FONT, 8.5)
    c.drawString(M_L, y - 26, BANK_ADDR1)
    ps = date.fromisoformat(stmt["period_start"])
    pe = date.fromisoformat(stmt["period_end"])
    c.drawString(380, y - 38, f"{ps:%b %d, %Y} thru {pe:%b %d, %Y}")
    c.drawString(M_L, y - 38, BANK_ADDR2)

    c.setFont(FONT_B, 8.5)
    c.drawString(M_L, y - 56, "Customer Info")
    c.setFont(FONT, 8.5)
    for i, line in enumerate(CUSTOMER):
        c.drawString(M_L, y - 70 - i * 12, line)

    y = PAGE_H - 265
    cols = [
        ("Starting Balance", summary_money(stmt["starting_balance_cents"])),
        ("Income", summary_money(stmt["income_cents"])),
        ("Expenses", summary_money(stmt["expenses_cents"])),
        ("Ending Balance", summary_money(stmt["ending_balance_cents"])),
    ]
    xs = [M_L + 5, 185, 330, 455]
    c.setFont(FONT_B, 8.5)
    for x, (label, _) in zip(xs, cols):
        c.drawString(x, y, label)
    c.setFont(FONT, 9.5)
    for x, (_, val) in zip(xs, cols):
        c.drawString(x, y - 24, val)

    if mark:
        c.setFont(FONT, 7)
        c.setFillGray(0.55)
        c.drawString(M_L, y - 42, "SYNTHETIC TEST FIXTURE - NOT A FINANCIAL RECORD")
        c.setFillGray(0)

    return PAGE_H - 332


def draw_col_header(c, y):
    c.setFont(FONT_B, 8.5)
    c.drawString(X_DATE, y, "Date")
    c.drawString(X_DESC, y, "Description")
    c.drawString(X_TYPE, y, "Type")
    c.drawRightString(X_AMT, y, "Amount")
    return y - 22


def draw_footer(c, page_no, total_pages):
    c.setFont(FONT, 8)
    c.drawString(M_L, 50, f"Page {page_no} of {total_pages}")
    c.drawCentredString(PAGE_W / 2, 50, PROCESSOR)
    c.drawRightString(PAGE_W - M_R, 50, PROCESSOR_PHONE)


def paginate(stmt):
    first_cap = int((PAGE_H - 332 - 22 - BODY_FLOOR) / ROW_H)
    cont_cap = int((PAGE_H - 62 - 22 - BODY_FLOOR) / ROW_H)
    txns = stmt["transactions"]
    pages, rest = [txns[:first_cap]], txns[first_cap:]
    while rest:
        pages.append(rest[:cont_cap])
        rest = rest[cont_cap:]
    return pages


def render(stmt, path, mark):
    c = canvas.Canvas(str(path), pagesize=letter)
    pages = paginate(stmt)
    total = len(pages)

    for pno, rows in enumerate(pages, start=1):
        y = draw_page_header(c, stmt, mark) if pno == 1 else PAGE_H - 62
        y = draw_col_header(c, y)
        for t in rows:
            d = date.fromisoformat(t["date"])
            c.setFont(FONT, 8.5)
            c.drawString(X_DATE, y, f"{d:%b %d}")
            c.drawString(X_DESC, y, t["description"][:60])
            if t["channel"]:
                c.drawString(X_TYPE, y, t["channel"])
                c.drawString(X_TYPE, y - 11, t["direction"])
            else:
                c.drawString(X_TYPE, y, t["direction"])
            c.drawRightString(X_AMT, y, money(t["amount_cents"]))
            y -= ROW_H
        draw_footer(c, pno, total)
        c.showPage()

    c.save()
    return total


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--start", default="2025-01", help="first month, YYYY-MM")
    ap.add_argument("--months", type=int, default=12)
    ap.add_argument("--income-min", type=int, default=30_000)
    ap.add_argument("--income-max", type=int, default=50_000)
    ap.add_argument("--opening", type=float, default=4_820.15,
                    help="opening balance of the first month, dollars")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default="out")
    ap.add_argument("--no-mark", action="store_true", help="omit the fixture footnote")
    args = ap.parse_args()

    if args.income_min >= args.income_max:
        ap.error("--income-min must be below --income-max")

    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    rng = Random(args.seed)
    profile = make_profile(rng)

    y0, m0 = (int(x) for x in args.start.split("-"))
    manifest = []
    opening = round(args.opening * 100)

    for i in range(args.months):
        month = (m0 - 1 + i) % 12 + 1
        year = y0 + (m0 - 1 + i) // 12
        stmt = build_month(rng, year, month, opening, args.income_min, args.income_max, profile)
        opening = stmt["ending_balance_cents"]          # carry forward

        stem = f"{year}-{month:02d}"
        pdf_path = outdir / f"{stem}.pdf"
        pages = render(stmt, pdf_path, not args.no_mark)
        stmt["pages"] = pages
        stmt["pdf"] = pdf_path.name
        (outdir / f"{stem}.truth.json").write_text(json.dumps(stmt, indent=2))

        manifest.append({
            "period": stem,
            "pdf": pdf_path.name,
            "truth": f"{stem}.truth.json",
            "pages": pages,
            "starting_balance": stmt["starting_balance_cents"] / 100,
            "income": stmt["income_cents"] / 100,
            "expenses": -stmt["expenses_cents"] / 100,
            "ending_balance": stmt["ending_balance_cents"] / 100,
            "transactions": len(stmt["transactions"]),
        })
        print(f"{stem}  open ${stmt['starting_balance_cents']/100:>9,.2f}  "
              f"income ${stmt['income_cents']/100:>10,.2f}  "
              f"exp ${-stmt['expenses_cents']/100:>10,.2f}  "
              f"close ${stmt['ending_balance_cents']/100:>9,.2f}  "
              f"{len(stmt['transactions']):>3} txns  {pages}p")

    (outdir / "manifest.json").write_text(
        json.dumps({"seed": args.seed, "statements": manifest}, indent=2))
    print(f"\n{len(manifest)} statements -> {outdir.resolve()}")


if __name__ == "__main__":
    main()
