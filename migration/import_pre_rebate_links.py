"""Preview/apply explicit Sheet2 mappings from the approved matching workbook."""
import argparse
import json
import os
from pathlib import Path
from openpyxl import load_workbook
from sqlalchemy import text
from app import create_app, db
from app.models import Initiative, PreRebate, Rebate, PreRebateRebateLink, User


def read_mappings(path):
    mappings, skipped = [], []
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = workbook['Sheet2']
        rows = sheet.iter_rows(values_only=True)
        header = next(rows)
        if header[0] != 'ID' or header[5] != 'Savings Tracker ID':
            raise ValueError('Unexpected Sheet2 column headings.')
        for number, row in enumerate(rows, 2):
            if not row[0]:
                continue
            value = row[5]
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 and int(value) == value:
                mappings.append((str(row[0]).strip(), int(value), number))
            else:
                skipped.append({'row': number, 'line_id': str(row[0]), 'value': value})
    finally:
        workbook.close()
    return mappings, skipped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workbook', type=Path)
    parser.add_argument('--username', default=os.getenv('USERNAME'), help='Active app administrator performing this import')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--skip-unresolved', action='store_true', help='Import valid mappings while leaving unresolved mappings in the report')
    args = parser.parse_args()
    mappings, skipped = read_mappings(args.workbook)
    app = create_app('testing')
    with app.app_context():
        if db.session.scalar(text('SELECT DB_NAME()')) != 'savingstracker_v2_testdev':
            raise RuntimeError('Import is restricted to savingstracker_v2_testdev.')
        actor = User.query.filter_by(username=args.username, is_active=True).first()
        if args.apply and (not actor or not actor.has_permission('edit_all')):
            raise RuntimeError('Specify an active app user with edit_all permission using --username.')
        report = {'mode': 'apply' if args.apply else 'preview', 'ready': [], 'existing': [], 'skipped': skipped, 'errors': []}
        pending = set()
        for line_id, initiative_id, row in mappings:
            line = db.session.get(PreRebate, line_id)
            rebate = Rebate.query.join(Initiative).filter(
                Rebate.initiative_id == initiative_id, Initiative.initiative_type == 'Rebate',
                Initiative.is_deleted == False,
            ).first()
            entry = {'line_id': line_id, 'initiative_id': initiative_id, 'row': row}
            if line is None or rebate is None:
                report['errors'].append({**entry, 'reason': ', '.join(
                    reason for missing, reason in ((line is None, 'Prerebate line not found'), (rebate is None, 'Active rebate not found')) if missing
                )})
                continue
            pair = (line_id, rebate.id)
            if pair in pending or PreRebateRebateLink.query.filter_by(pre_rebate_line_id=line_id, rebate_id=rebate.id).first():
                report['existing'].append(entry)
                continue
            pending.add(pair)
            report['ready'].append(entry)
            if args.apply:
                db.session.add(PreRebateRebateLink(
                    pre_rebate_line_id=line_id, rebate_id=rebate.id, match_source='workbook',
                    source_reference=f'{args.workbook.name}:Sheet2!{row}', created_by_id=actor.id,
                ))
        can_commit = not report['errors'] or args.skip_unresolved
        if args.apply and can_commit:
            db.session.commit()
        else:
            db.session.rollback()
        report['committed'] = args.apply and can_commit
        output = Path('logs/pre_rebate_link_import.json')
        output.parent.mkdir(exist_ok=True)
        output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
        print(json.dumps({key: len(report[key]) for key in ('ready', 'existing', 'skipped', 'errors')}))
        print(f'Committed: {report["committed"]}. Report: {output}')
        if report['errors'] and not report['committed']:
            raise SystemExit('Unresolved mappings; no links committed.')


if __name__ == '__main__':
    main()
