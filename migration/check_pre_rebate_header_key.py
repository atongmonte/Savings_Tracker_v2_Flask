"""Read-only assessment of Vendor + Rebate Name + optional Contract ID."""
import json
from collections import defaultdict, Counter
from pathlib import Path
from sqlalchemy import select, func
from app import create_app, db
from app.models import PreRebate


def main():
    app = create_app('testing')
    with app.app_context():
        if db.session.scalar(select(func.db_name())) != 'savingstracker_v2_testdev':
            raise RuntimeError('Expected testdev database.')
        rows = list(db.session.scalars(select(PreRebate)))
        groups = defaultdict(list)
        for row in rows:
            key = tuple((value or '').strip().casefold() for value in (row.vendor, row.rebate_name, row.contract_id))
            groups[key].append(row)
        fields = ('contract_start_date', 'contract_end_date', 'category_manager', 'category',
                  'schedule', 'lead_time', 'notes_about_the_contract', 'created_by_id')
        details = []
        for key, members in groups.items():
            variations = {}
            for field in fields:
                values = defaultdict(list)
                for row in members:
                    value = getattr(row, field)
                    values[str(value) if value is not None else '(blank)'].append(row.id)
                if len(values) > 1:
                    variations[field] = dict(values)
            details.append({'vendor': members[0].vendor, 'rebate_name': members[0].rebate_name,
                            'contract_id': members[0].contract_id, 'count': len(members),
                            'ids': [row.id for row in members], 'variations': variations})
        ambiguous = []
        for key, members in groups.items():
            if not key[2]:
                matches = [other[2] for other in groups if other[:2] == key[:2] and other[2]]
                if matches:
                    ambiguous.append({'vendor': members[0].vendor, 'rebate_name': members[0].rebate_name,
                                      'missing_contract_ids': [row.id for row in members], 'known_contracts': matches})
        report = {'line_count': len(rows), 'header_count': len(groups),
                  'groups_without_contract_id': sum(not key[2] for key in groups),
                  'unique_line_ids': len({row.id.casefold() for row in rows}),
                  'groups_with_variations': sum(bool(group['variations']) for group in details),
                  'variation_counts': dict(Counter(field for group in details for field in group['variations'])),
                  'ambiguous_missing_contracts': ambiguous, 'groups': details}
        Path('logs/pre_rebate_proposed_key_review.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
        print(json.dumps({key: value for key, value in report.items() if key != 'groups'}, indent=2))
        print('Date differences:', json.dumps([group for group in details if any(
            field in group['variations'] for field in ('contract_start_date', 'contract_end_date'))], indent=2))


if __name__ == '__main__':
    main()
