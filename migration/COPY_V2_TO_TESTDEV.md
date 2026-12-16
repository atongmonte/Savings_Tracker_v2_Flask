# Copy v2 data into testdev

`copy_v2_to_testdev.py` copies `savingstracker_v2` into
`savingstracker_v2_testdev` on the same SQL Server. Database names are fixed
to prevent accidentally reversing the copy. The source is never modified.

From the project root:

```powershell
python migration/copy_v2_to_testdev.py --dry-run
python migration/copy_v2_to_testdev.py --apply
```

Without arguments, the script also runs a read-only preview. `--apply` replaces
all destination rows in every source table, including users, audit records,
and attachment metadata. Tables that exist only in testdev are preserved.
The script does not create databases or change column schemas.

Uses the existing `.env` settings `DB_SERVER`, `DB_DRIVER`,
`DB_TRUSTED_CONNECTION`, `DB_USER`, and `DB_PASSWORD`, plus the existing
`pyodbc` and `python-dotenv` dependencies. `DB_NAME`, `DB_NAME_TESTDEV`, and
`SRC_DB_NAME` do not override the fixed database names.

Both databases must already exist. The account needs source SELECT and
VIEW DEFINITION on both databases, plus destination SELECT, DELETE, INSERT,
ALTER and permission to run DBCC CHECKIDENT. Matching tables must have
identical column metadata. Missing tables or differences cause an error before
deleting rows. Enabled destination triggers, disabled/untrusted constraints on
copied tables, and special tables such as temporal tables are rejected.

Run the live copy in a maintenance window with application writes paused.
Source table locks keep the copied rows consistent and can block production
writes until completion. Lock waits time out after 30 seconds.
The destination refresh uses one transaction. Any failure rolls back the data
and constraint changes. Original IDs and identity progression are preserved;
computed and rowversion columns are regenerated. Row counts are verified and
constraints are checked before commit. Destination-only tables referencing
copied tables can prevent replacement; that produces a rollback rather than
deleting those development records. Preview checks schemas and counts, but
cannot guarantee a live copy will succeed.

Physical attachment files are **not copied**. Stored attachment paths are
copied unchanged and may still point at production storage. Configure isolated
testdev file storage before using attachment write/delete features.

The script copies table data only: it does not deploy indexes, views, stored
procedures, permissions, sequences, or other database objects. Deploy matching
application schema separately before running it.
