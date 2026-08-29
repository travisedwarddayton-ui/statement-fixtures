# statement-fixtures

Synthetic monthly bank-statement PDFs for accounting-app test workloads, with a
ground-truth JSON sidecar per statement.

The PDFs mirror the layout of the real Novo/pdfmake statements (header block,
summary strip, `Date / Description / Type / Amount` table, per-page footer) but
carry a fictional institution, account holder and account number. Nothing here
is derived from, or a modification of, a real statement.

## Usage

```bash
python3 gen_statements.py --start 2025-01 --months 12 --seed 7 --out out
```

| flag | default | meaning |
|---|---|---|
| `--start` | `2025-01` | first month, `YYYY-MM` |
| `--months` | `12` | how many consecutive months |
| `--income-min` | `30000` | lower bound on monthly income, dollars |
| `--income-max` | `50000` | upper bound on monthly income, dollars |
| `--seed` | `7` | same seed produces identical output |
| `--out` | `out` | output directory |
| `--no-mark` | off | drop the `SYNTHETIC TEST FIXTURE` footnote |

## Output

Per month: `YYYY-MM.pdf` and `YYYY-MM.truth.json`, plus a top-level
`manifest.json`.

The truth file carries every value the PDF states, in integer cents:

```json
{
  "period_start": "2025-11-01",
  "period_end": "2025-11-30",
  "starting_balance_cents": 236148,
  "income_cents": 3522871,
  "expenses_cents": -3501366,
  "ending_balance_cents": 257653,
  "transactions": [
    {"date": "2025-11-04", "description": "MERIDIAN HEALTH PAYROLL",
     "channel": "External", "direction": "Deposit", "amount_cents": 837326}
  ]
}
```

## Coherence guarantees

All arithmetic is integer cents; nothing is derived from a float sum.

Per statement:

- deposits sum exactly to stated income; withdrawals to stated expenses
- `starting_balance + income + expenses == ending_balance`
- replaying the ledger chronologically lands exactly on the stated closing figure
- the running balance never goes negative on any day - spend is scheduled behind
  cleared funds, as an account with no overdraft line behaves
- sign agrees with direction on every line; no zero-amount lines
- every date falls inside the stated period
- no identical `(date, description, amount)` posted twice
- amounts are plausible per channel: POS lines stay in card-present territory
  (observed $8.83 to $291.73 across the default set). The month balances through
  a month-end `Transfer to Operating Reserve`, which is legitimately large,
  rather than through an inflated retail charge
- the rendered PDF states what the truth file claims: summary strip, line count,
  net of all lines, and `Page N of M` against pages actually rendered

Across the series:

- each month opens on the prior month's closing balance - the statements
  articulate, so multi-month reconciliation has something true to find
- periods are contiguous, no gaps or overlaps
- recurring items recur: rent and insurance at a fixed amount and day every
  month, payroll twice a month on a stable cadence, subscriptions at stable
  amounts

## Auditing

```bash
python3 audit_statements.py --dir out --income-min 30000 --income-max 50000
```

Exits non-zero on any failure, so it drops straight into CI. The default
12-month set runs 1,426 checks.

Verified beyond the default seed: 15 seeds x 24 months all pass, as do a
near-zero opening balance, a $500-wide income band, a top-of-band range, a high
opening balance, a single-month run, and leap-year February. A given seed
reproduces byte-identical content.

## Relationship to the real statements

The real statements in `~/Downloads` (`2024-12`, `2025-5`, `2025-12`,
`2026-6-1`) remain the coherence keys for the accounting app: they are the
reference for true layout, real vendor-descriptor noise, and the genuine
pagination behaviour. These fixtures supplement them with volume and a
controlled income range; they do not replace them and were not produced by
editing them.
