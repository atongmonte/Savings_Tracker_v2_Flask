# Pre-Rebate Registration

The application uses `pre_rebate_headers` and `pre_rebate_lines`. The original
`pre_rebates` table is retained as a backup. See [PRE_REBATE_SPLIT.md](PRE_REBATE_SPLIT.md)
for migration commands, keys, historical field handling, and verification results.
New database initialization includes both active tables. Existing imported IDs
remain intact; future form submissions and imports write only to the new tables.

New registrations require Contract ID, Vendor (from the existing PRIME contract
lookup), Rebate Name, Category, Schedule, contract dates, and integer Lead Time.
Category options are Med-Surg / PPI, Non-Clinical, and Pharmacy. Schedule options
are Monthly, Quarterly, Annual, Semi Annual, and One-Time Payment.

The schedule generates editable tracking periods anchored to the contract start
date, with inclusive end dates, clipped to the contract end. One-Time Payment
creates one period for the entire contract. Every period creates a separate row;
amounts, qualification, receipt details, and rebate notes are entered per period.
Qualification Decision is optional and offers Qualified, Did Not Qualify, or Received.
Periods must be ordered, nonoverlapping, and inside the contract. The expected
number of periods is checked again on save. All rows save in one transaction.

IDs are read-only and generated on the server as VENDOR-REBATE-N. The short vendor
name is its first word (up to 24 characters); the rebate slug uses up to 50
characters. Both are uppercase with punctuation normalized to hyphens. The next
number follows the larger of the existing row count and largest numeric ID suffix
for that contract, across rebate names. Occupied IDs are skipped to avoid collisions
with another contract. SQL Server uses a transaction-owned application lock to
serialize ID allocation. Preview IDs may change if another user saves first.

Lead Time accepts nonnegative whole calendar days. Projected receipt is computed
as each tracking end plus Lead Time in both the UI and server; submitted IDs,
vendor names outside the contract, and projected-date overrides are not trusted.
Amounts accept nonnegative values with up to two decimal places.

The workbook importer still preserves historical IDs and projections and accepts
either Vendor or the legacy Supplier spreadsheet heading. It does not regenerate
historical data using the new-registration rules.

Status and the two day counts are calculated at read time rather than stored as
stale daily snapshots. They are displayed alongside the stored fields:

- Receipt date present: Received; days to receipt = 0.
- Projected receipt before today: Overdue.
- Tracking starts after today: Upcoming.
- Tracking ended before today: Awaiting Receipt.
- Tracking has started: Tracking.
- Otherwise: Registered.

Days to Calculation Period End = tracking end minus today's Eastern date.
Days to Rebate Receipt = projected receipt minus today's Eastern date, unless
received. Missing dates produce an unavailable count; negative numbers are kept.
Qualification Decision does not currently override status.

Rules live in `PreRebate.calculated_fields`; form metadata and validation live
in `app/pre_rebates.py` so later changes remain localized. The page uses existing
create permissions. Saved confirmations are available to their creator and users
with edit-all permission. This initial registration page does not edit saved rows.
