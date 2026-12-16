"""Validate and optionally import the master rebate worksheet into testdev.

Run from the repository root with: python -m migration.import_pre_rebates FILE
Add --apply to insert valid rows. Existing IDs are never overwritten by default.
Use --truncate-reload --apply to replace the NEW header/line tables atomically;
all rows must validate. The legacy pre_rebates backup is never modified.
"""
import argparse
from collections import Counter
from datetime import date, datetime
import json
import os
from pathlib import Path

from openpyxl import load_workbook
from sqlalchemy import inspect, select, func, delete

from app import create_app, db
from app.models import PreRebate, PreRebateHeader, User
from app.utils.pre_rebate_storage import add_pre_rebate_line, lock_pre_rebate_writes
from app.pre_rebates import FIELD_GROUPS, validate_registration


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--truncate-reload', action='store_true')
    args = parser.parse_args()
    workbook = load_workbook(args.file, read_only=True, data_only=True)
    sheet = workbook['Master Rebate File']
    rows = list(sheet.values)
    headers = [' '.join(str(value or '').split()) for value in rows[0]]
    fields = [(name, label, kind) for _, group in FIELD_GROUPS for name, label, kind, _ in group]
    mapping = {name: headers.index({'vendor': 'Vendor' if 'Vendor' in headers else 'Supplier', 'lead_time': 'Lead Time',
               'projected_date_of_rebate_receipt': 'Projected Date of Rebate Reciept'}.get(name, label))
               for name, label, _ in fields}
    records = [(number, row) for number, row in enumerate(rows[1:], 2) if any(v is not None for v in row[:22])]
    ids = Counter(str(row[mapping['id']]).strip().casefold() for _, row in records)
    report = {'source': str(Path(args.file).resolve()), 'sheet': sheet.title,
              'source_rows': len(records), 'inserted': [], 'skipped': [], 'warnings': []}
    ready = []
    for number, row in records:
        form, warnings = {}, []
        for name, label, kind in fields:
            value = row[mapping[name]]
            if isinstance(value, datetime):
                value = value.date().isoformat()
            elif isinstance(value, date):
                value = value.isoformat()
            elif value is None:
                value = ''
            else:
                value = str(value).strip()
            if kind == 'date' and value:
                try:
                    date.fromisoformat(value)
                except ValueError:
                    warnings.append(f'{label}: {value}')
                    value = ''
            form[name] = value
        if warnings:
            form['notes_about_the_rebate'] = '\n'.join(filter(None, [form['notes_about_the_rebate'],
                'Imported date annotations: ' + '; '.join(warnings)]))
            report['warnings'].append({'row': number, 'id': form['id'], 'date_annotations_preserved': warnings})
        values, errors = validate_registration(form)
        if ids[form['id'].casefold()] > 1:
            errors['id'] = 'Repeated ID in workbook; all rows with this ID held for review.'
        if errors:
            report['skipped'].append({'row': number, 'id': form['id'], 'errors': errors})
        else:
            ready.append((number, values))
    workbook.close()
    if args.truncate_reload and (report['skipped'] or not ready):
        print(json.dumps(report, indent=2, default=str))
        raise RuntimeError('Reload blocked: workbook has invalid rows or no valid records. Table unchanged.')
    app = create_app('testing')  # Explicit testdev target, never production.
    with app.app_context():
        report['database'] = db.session.execute(select(func.db_name())).scalar_one()
        if report['database'] != app.config['DB_NAME_TESTDEV']:
            raise RuntimeError('Database does not match configured testdev database.')
        if args.truncate_reload and report['database'] != 'savingstracker_v2_testdev':
            raise RuntimeError('Truncate reload is restricted to savingstracker_v2_testdev.')
        username = os.environ.get('USERNAME', '')
        user = db.session.execute(select(User).where(User.username == username, User.is_active == True)).scalar_one_or_none()
        if user is None:
            raise RuntimeError('No active application user matches the current Windows username.')
        report['created_by'] = user.username
        if args.apply:
            lock_pre_rebate_writes()
        exists = inspect(db.session.connection()).has_table('pre_rebate_lines')
        report['table_exists'] = exists
        report['mode'] = 'truncate_reload' if args.truncate_reload else 'insert'
        existing = set()
        if exists:
            existing = {str(value).casefold() for value in db.session.scalars(select(PreRebate.id))}
        pending = []
        for number, values in ready:
            if not args.truncate_reload and values['id'].casefold() in existing:
                report['skipped'].append({'row': number, 'id': values['id'], 'errors': {'id': 'Already exists in database; unchanged.'}})
            else:
                pending.append((number, values))
        report['ready_count'] = len(pending)
        if args.apply:
            for model in (PreRebateHeader, PreRebate):
                model.__table__.create(db.session.connection(), checkfirst=True)
            if exists and args.truncate_reload:
                report['table_count_before'] = len(existing)
                # DELETE is required because headers are referenced by a foreign key.
                db.session.execute(delete(PreRebate))
                db.session.execute(delete(PreRebateHeader))
            for number, values in pending:
                add_pre_rebate_line(values, user.id)
            db.session.flush()
            db.session.expire_all()
            for number, values in pending:
                saved = db.session.get(PreRebate, values['id'])
                if any(getattr(saved, key) != value for key, value in values.items()):
                    raise RuntimeError(f'Verification failed for row {number}; rolling back.')
            if args.truncate_reload:
                count = db.session.scalar(select(func.count()).select_from(PreRebate))
                if count != len(pending):
                    raise RuntimeError('Reload count verification failed; rolling back.')
            db.session.commit()
            report['inserted'] = [{'row': number, 'id': values['id']} for number, values in pending]
            report['table_count_after'] = db.session.scalar(select(func.count()).select_from(PreRebate))
    report_path = Path('logs/pre_rebate_' + ('reload_' if args.truncate_reload else 'import_')
                       + ('applied' if args.apply else 'preview') + '.json')
    report_path.write_text(json.dumps(report, indent=2, default=str), encoding='utf-8')
    print(json.dumps({key: report[key] for key in ('database', 'source_rows', 'ready_count', 'table_exists', 'created_by')}, indent=2))
    print(f"Inserted: {len(report['inserted'])}; skipped: {len(report['skipped'])}; annotations preserved: {len(report['warnings'])}")
    print(f'Report: {report_path}')
    for entry in report['skipped']:
        print(entry)


if __name__ == '__main__':
    main()
