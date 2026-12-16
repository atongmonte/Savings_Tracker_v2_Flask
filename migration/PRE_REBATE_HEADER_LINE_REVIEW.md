# Pre-rebate header/line review

Read-only assessment of `savingstracker_v2_testdev` on November 4, 2026.
No database schema or application behavior was changed by this review.

## Findings

- 401 existing rows represent tracking-period lines.
- Grouping by Contract ID, Vendor, Rebate Name, and contract start/end dates
  produces 91 candidate rebate headers (59 contain multiple lines).
- 29 candidate groups differ in other potential header fields: contract notes
  in 18 groups, category manager in 12, lead time in 5, and schedule in 1.
  These counts overlap.
- Keeping distinct combinations of all shared fields, including ownership,
  produces 126 headers and preserves the original values for all 401 lines.
- 27 lines have no Contract ID; 58 have no contract start date and 53 have no
  contract end date. Candidate groups with incomplete identity need review;
  matching blank values alone is not sufficient evidence of a common rebate.
- ABBOTT-VASCULAR-4 has a stored projected date that differs from tracking end
  plus lead time. Preserve its imported value until that difference is resolved.

## Recommended relationship

One header represents one rebate program under a vendor contract, with a specific
set of terms. A contract can have multiple rebate programs and revisions. Each
header owns multiple tracking-period lines.

`pre_rebate_headers.header_id` -> `pre_rebate_lines.header_id` (one to many).

### Header fields

| Field | Purpose |
| --- | --- |
| header_id | Internal integer primary key |
| contract_id | External contract reference; not the primary key |
| vendor | Full vendor name from contract lookup |
| vendor_short_name | Stable short name for generating line display IDs |
| rebate_name | Rebate program name |
| category_manager | Manager for this set of terms |
| category | Med-Surg / PPI, Non-Clinical, or Pharmacy |
| schedule | Default schedule used to generate periods |
| contract_start_date, contract_end_date | Contract term |
| lead_time | Default calendar-day lead time for these terms |
| notes_about_the_contract | Shared contract notes |
| created_by_id, created_at, updated_at | Ownership and audit metadata |

### Line fields

| Field | Purpose |
| --- | --- |
| line_id | Internal integer primary key |
| header_id | Required foreign key to the header |
| rebate_id | Unique displayed ID; preserve all existing IDs verbatim |
| line_number | Stable sequence within a header, unique with header_id |
| tracking_period_start_date, tracking_period_end_date | Period covered |
| qualification_decision | Qualified, Did Not Qualify, Received, or pending |
| projected_date_of_rebate_receipt | Calculated for new lines; preserve historical stored values |
| rebate_value_projection | Projected amount for this period |
| date_of_rebate_receipt, rebate_value_received | Actual receipt |
| notes_about_the_rebate | Period-specific notes |
| created_by_id, created_at, updated_at | Preserve existing line audit metadata |

Status and countdowns remain calculated from line dates. Header totals are sums
of line amounts, not additional stored financial values. The displayed ID suffix
continues across the same external contract as currently requested; it is not the
same thing as line_number. Never regenerate an existing display ID when a header
name or vendor changes.

## Migration approach

1. Create the two new tables alongside the existing flat table.
2. Group only records with exactly matching shared values and ownership for the
   first migration. The current data yields 126 exact groups, before review of
   incomplete identities. Preserve conflicting groups separately; do not pick
   the newest manager, longest lead time, or nonblank note automatically.
3. Review incomplete contract identities and shared-field differences. Groups
   may later be merged after resolving their terms or introducing explicit
   period-level overrides. Do not force 91 headers merely to match the candidate
   count.
4. Copy every line while retaining its displayed ID, dates, money, notes, and
   original creation metadata. Store an explicit old-ID-to-header mapping.
5. Verify all 401 lines field by field, financial totals, ownership, foreign keys,
   unique display IDs, and header/line counts before switching application reads.
6. Update registration to create a header and all lines in one transaction;
   update detail pages to load a header and its full set of periods. Update the
   dashboard, numbering, permissions, and workbook import together.
7. Retain the flat table as a migration backup until validation is complete.
   Do not truncate it as part of this structural migration.

The current UI already has shared fields above a repeating period grid, so this
split closely matches its input structure. The dashboard can offer one row per
header with projected/received totals and drill down to period lines.

Re-run the read-only assessment with:
`python -m migration.profile_pre_rebate_structure`.
Detailed group differences are recorded in `logs/pre_rebate_structure_review.json`.
