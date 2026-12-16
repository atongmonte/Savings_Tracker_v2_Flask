# Active header/line storage

The application uses `dbo.pre_rebate_headers` and `dbo.pre_rebate_lines`.
The original `dbo.pre_rebates` is retained as a point-in-time backup and is not
mapped by the application ORM. New registrations and workbook imports do not
write to it.

## Existing-record grouping by ID prefix

Existing imported lines are grouped by the prefix before their final numeric ID
suffix, e.g. `ABBOTT-CRM-1` and `ABBOTT-CRM-2` belong to `ABBOTT-CRM`.
`python -m migration.group_pre_rebates_by_id --apply` performs this follow-up
regrouping in testdev. The original 401 IDs yield 72 prefix groups.
The approved Terumo exception combines `TERUMO-EMBOL` and `TERUMO-GROWTH` into
one group, giving **71 active headers**. All four original line IDs and their
different contract dates remain intact. `prefix_key()` retains this exception
so rerunning the grouping migration does not split Terumo again.

Headers identify these groups with `legacy_id_prefix` and a namespaced hash in
`business_key`. Some prefixes span multiple vendors, rebate names, or contracts;
the line's nullable `source_identity` JSON snapshot preserves the original three
identity fields, including explicit nulls. The dashboard displays varying values
as `Varies` and exposes their full values on hover. It does not repeat header
information in expanded lines; individual registration details retain the source
identity for each line.

New registrations first match the normal business key, then reuse an existing
prefix group only if exactly one group has the matching original identity. If
multiple prefix groups share that identity, a new business-key header is created
instead of choosing one arbitrarily. ID numbering uses each line's effective
Contract ID, including its historical snapshot. Existing display IDs never change.

Only IDs present in the backup are regrouped. Later-created lines and their
headers are preserved. Empty former headers are removed after their lines move;
the backup is not modified. The regrouping compares all line values before and
after and reports results in `logs/pre_rebate_prefix_applied.json`.

## Keys

- Headers: integer `header_id` primary key.
- Business identity: trimmed, case-insensitive Vendor + Rebate Name + optional
  Contract ID. Empty Contract IDs are normalized to NULL for new headers.
- `business_key` stores a SHA-256 digest of the normalized three-value tuple and
  has a unique database constraint. This avoids SQL Server's index key-width
  limit for a composite index over the full Unicode names. All writers must use
  `header_business_key()`; application writes verify identity when reusing a key.
- Lines: existing string `id` remains the primary key and displayed rebate ID.
- Lines reference `header_id` with a required foreign key. The combination of
  `header_id` and `line_number` is unique. Line numbers are local to a header;
  displayed ID suffixes continue across the external contract as before.

## Historical values and ownership

Vendor, Rebate Name, and Contract ID are stored on the header and read through
the header relationship. The header also has default manager, category,
schedule, contract dates, lead time, and contract notes. A migrated default is
populated only when every source line in the group agrees; otherwise it is NULL.

Each line stores its own historical snapshot of these defaultable fields,
including original NULLs. The line's snapshot always takes precedence for
display, filtering, and calculations. Updating a header default cannot alter
historical periods. New form submissions capture their shared input as the
new lines' snapshots; reusing a header does not silently rewrite its defaults.

All line IDs, projected/received amounts, receipt dates, tracking dates,
qualification decisions, notes, creator IDs, and creation timestamps are retained.
Line ownership continues to control access; sharing a header does not expose
another user's lines. Header ownership metadata does not override line access.

## Migration

Run from the repository root:

```powershell
.venv/Scripts/python.exe -m migration.split_pre_rebates
.venv/Scripts/python.exe -m migration.split_pre_rebates --apply
```

The command is restricted to `savingstracker_v2_testdev`. It creates the new
tables and copies all rows in a transaction, compares every source field with
the joined destination, and verifies the legacy table is unchanged. It rechecks
the destination after commit. A rerun verifies rather than replaces nonempty
destination tables; conflicting later edits cause an error instead of an overwrite.

The November 4, 2026 migration copied **401 lines into 83 headers**. Verified
projected total: **97,985,502.00**; received total: **26,424,360.73**.
The report is `logs/pre_rebate_split_applied.json`.

Fresh databases include both new models in `init_db.py` / `db.create_all()`.
`create_pre_rebates.sql` and `rename_pre_rebate_vendor.sql` are legacy schema
scripts, not setup scripts for the new storage.

The workbook importer targets the new tables. Its explicit `--truncate-reload`
option transactionally deletes lines then headers (foreign keys prevent a header
TRUNCATE) and reloads them; it never clears the legacy backup. That option remains
destructive to active data and should be used only for an intended full reload.

Restart any already-running Flask/IIS worker to load the new models and routes.
