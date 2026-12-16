# Prerebate links to actual rebates

`pre_rebate_rebate_links` connects a specific `pre_rebate_lines.id` to
`rebates.id`. Each pair is unique. The Savings Tracker ID shown to users is
`rebates.initiative_id`; it is resolved to the internal rebate ID before insertion.
Foreign keys prevent orphan links. Parent deletion does not cascade through links.

Sources are enforced by a database check constraint:

- `manual`: linked within the application using a Savings Tracker ID.
- `app_create`: saved through the rebate form opened from a prerebate.
- `workbook`: imported from an explicit workbook mapping.

Links record creator/time, optional notes, and optional source reference. They
do not copy financial amounts, update receipt status, or alter approval status.
Shared rebates must not be summed once for every link in reporting.

Create the table in testdev (idempotent, other databases rejected):

```powershell
.\.venv\Scripts\python.exe -m migration.create_pre_rebate_links
```

On a saved prerebate registration, use **Link existing rebate** or **Create rebate
from this prerebate**. Creation opens a reviewable form; no database records are
created until submission. Vendor, contract, rebate name/description, and recorded
receipt amount/date are filled. Projected amounts/dates, payment method, transaction
number, rebate type, allocations, and attachments require user input. The rebate
and automatic link are saved in the same transaction. Ordinary rebate creation
without a source prerebate continues to work as before.

Users need create permission and ownership of the prerebate (or edit_all).
Manual linking also requires ownership of the target initiative (or edit_all).
Linking approved rebates is allowed because no approved values change. Missing,
deleted, and non-rebate initiatives cannot be linked. Link writes require a
session CSRF token; source IDs are reauthorized on submission.

Workbook import uses explicit numeric IDs from Sheet2 only. `#N/A`, “Never
received,” and blanks are reported as skipped. No vendor/contract guessing or
header-wide propagation occurs. Missing targets block the entire import;
existing pairs are skipped on repeat runs. Pass `--skip-unresolved` with `--apply`
to import only validated pairs and retain unresolved mappings in the report.
A report is written to
`logs/pre_rebate_link_import.json`.

```powershell
.\.venv\Scripts\python.exe -m migration.import_pre_rebate_links "C:\Users\atong\Downloads\Rebate matching.xlsx"
# Apply with an active app account with edit_all permission:
.\.venv\Scripts\python.exe -m migration.import_pre_rebate_links "C:\Users\atong\Downloads\Rebate matching.xlsx" --username atong --apply
```

Deploy the table before serving the updated prerebate pages. The migrations in
this change deliberately target testdev; production rollout is separate.

## Dashboard receipt workflow

Expanded tracking periods show **Record realized rebate** only when their status
is Awaiting Receipt or Overdue. This opens the same shared detail modal used by
the initiative dashboard, prefilled for the selected period. Its contract,
rebate, allocation, and attachment layout is shared through
`components/initiative_modal.html`; calculations and validation reuse dashboard
functions. The original form remains a fallback when JavaScript is unavailable.
Submitting an actual date and amount creates the rebate and link and updates
the period's receipt date, received amount, and qualification to Received in one
transaction. SQL Server update/hold locks serialize submissions for a period;
the status is checked again on submission. Failed saves leave the period unchanged.
After saving, the user returns to the prerebate dashboard.

Received periods show **View rebate (read-only)**. The shared modal disables its
fields and hides all edit and approval actions. A selector switches between
multiple linked rebates. The GET-only data endpoint enforces prerebate visibility
and never reconciles files or changes records. The original read-only receipt
page remains the fallback when JavaScript is unavailable.
Changes must be made on the rebate page under its existing approval/ownership
rules. A historical receipt with no active link is shown with an explicit message
and an option to link an existing rebate.

Dashboard-created receipt links carry `source_reference='dashboard_receipt'`.
Later amount/date edits on that actual rebate synchronize only those specific
periods. Workbook and manual links are not synchronized because a shared payment
may cover multiple periods. Their amounts are never automatically allocated or
added together. Ordinary creation from a registration without the dashboard
receipt action retains its previous link-only behavior.
