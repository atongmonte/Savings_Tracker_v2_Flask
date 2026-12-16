"""Read-only assessment of header/line grouping in the testdev pre-rebates table."""
import json
from collections import defaultdict
from pathlib import Path
from sqlalchemy import select, func
from app import create_app, db
from app.models import PreRebate


def main():
    app = create_app('testing')
    with app.app_context():
        database = db.session.scalar(select(func.db_name()))
        if database != 'savingstracker_v2_testdev':
            raise RuntimeError('This assessment is restricted to testdev.')
        rows = list(db.session.scalars(select(PreRebate)))
        identity = ('contract_id', 'vendor', 'rebate_name', 'contract_start_date', 'contract_end_date')
        candidates = ('category_manager', 'category', 'schedule', 'lead_time', 'notes_about_the_contract', 'created_by_id')
        groups = defaultdict(list)
        for row in rows:
            groups[tuple(getattr(row, field) for field in identity)].append(row)
        conflicts = []
        for key, members in groups.items():
            variations = {field: sorted({str(getattr(row, field)) for row in members}) for field in candidates}
            variations = {field: values for field, values in variations.items() if len(values) > 1}
            if variations:
                conflicts.append({'identity': dict(zip(identity, key)), 'ids': [row.id for row in members], 'variations': variations})
        all_header = identity + candidates
        exact_headers = {tuple(getattr(row, field) for field in all_header) for row in rows}
        mismatched_projections = []
        from datetime import timedelta
        for row in rows:
            if row.tracking_period_end_date and row.lead_time is not None and row.projected_date_of_rebate_receipt:
                if row.projected_date_of_rebate_receipt != row.tracking_period_end_date + timedelta(days=row.lead_time):
                    mismatched_projections.append(row.id)
        report = {
            'database': database, 'line_count': len(rows), 'candidate_header_count': len(groups),
            'exact_header_count': len(exact_headers), 'multi_line_groups': sum(len(members) > 1 for members in groups.values()),
            'missing_contract_id': sum(not row.contract_id for row in rows),
            'missing_contract_start': sum(row.contract_start_date is None for row in rows),
            'missing_contract_end': sum(row.contract_end_date is None for row in rows),
            'conflicts': conflicts, 'projection_mismatches': mismatched_projections,
        }
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill, Alignment
        from openpyxl.worksheet.table import Table, TableStyleInfo
        from openpyxl.utils import get_column_letter
        workbook = Workbook()
        conflicts_sheet = workbook.active
        conflicts_sheet.title = 'Header differences'
        conflicts_sheet.append(['Group', 'Record ID', 'Vendor', 'Rebate Name', 'Contract ID', 'Tracking Start',
                                'Tracking End', 'Field', 'Current Value', 'Resolution / notes'])
        by_id = {row.id: row for row in rows}
        detail_summary = []
        for number, conflict in enumerate(conflicts, 1):
            for field in conflict['variations']:
                value_ids = defaultdict(list)
                for identifier in conflict['ids']:
                    row = by_id[identifier]
                    value = getattr(row, field)
                    value_ids[str(value) if value is not None else '(blank)'].append(identifier)
                    conflicts_sheet.append([number, identifier, row.vendor, row.rebate_name, row.contract_id,
                                            row.tracking_period_start_date, row.tracking_period_end_date,
                                            field, str(value) if value is not None else '(blank)', ''])
                detail_summary.append({'vendor': conflict['identity']['vendor'],
                                       'rebate': conflict['identity']['rebate_name'],
                                       'field': field, 'values_by_id': dict(value_ids)})
        missing = workbook.create_sheet('Missing contract fields')
        missing.append(['Record ID', 'Vendor', 'Rebate Name', 'Contract ID', 'Contract Start',
                        'Contract End', 'Missing Fields', 'Resolution / notes'])
        for row in rows:
            missing_fields = [field for field in ('contract_id', 'contract_start_date', 'contract_end_date') if not getattr(row, field)]
            if missing_fields:
                missing.append([row.id, row.vendor, row.rebate_name, row.contract_id, row.contract_start_date,
                                row.contract_end_date, ', '.join(missing_fields), ''])
        projection = workbook.create_sheet('Projection differences')
        projection.append(['Record ID', 'Tracking End', 'Lead Time', 'Stored Projected Receipt',
                           'Calculated Receipt', 'Difference in Days', 'Resolution / notes'])
        projection_details = []
        for identifier in mismatched_projections:
            row = by_id[identifier]
            expected = row.tracking_period_end_date + timedelta(days=row.lead_time)
            projection.append([row.id, row.tracking_period_end_date, row.lead_time,
                               row.projected_date_of_rebate_receipt, expected,
                               (row.projected_date_of_rebate_receipt - expected).days, ''])
            projection_details.append({'id': row.id, 'tracking_end': row.tracking_period_end_date,
                                       'lead_time': row.lead_time, 'stored': row.projected_date_of_rebate_receipt,
                                       'calculated': expected})
        for index, sheet in enumerate(workbook, 1):
            sheet.freeze_panes = 'B2'
            for cell in sheet[1]:
                cell.font = Font(bold=True, color='FFFFFF')
                cell.fill = PatternFill('solid', fgColor='17365D')
            for column in sheet.columns:
                letter = column[0].column_letter
                sheet.column_dimensions[letter].width = min(55, max(18, max(len(str(c.value or '')) for c in column) + 2))
                for cell in column[1:]:
                    cell.alignment = Alignment(vertical='top', wrap_text=True)
                    if isinstance(cell.value, __import__('datetime').date):
                        cell.number_format = 'yyyy-mm-dd'
                    if isinstance(cell.value, str) and cell.value.startswith('='):
                        cell.data_type = 's'
            if sheet.max_row > 1:
                table = Table(displayName=f'Review{index}', ref=f'A1:{get_column_letter(sheet.max_column)}{sheet.max_row}')
                table.tableStyleInfo = TableStyleInfo(name='TableStyleMedium2', showRowStripes=True)
                sheet.add_table(table)
        workbook.save('logs/pre_rebate_row_review.xlsx')
        report['detailed_differences'] = detail_summary
        report['projection_details'] = projection_details
        report['unique_rows_missing_contract_fields'] = missing.max_row - 1
        Path('logs/pre_rebate_structure_review.json').write_text(json.dumps(report, indent=2, default=str), encoding='utf-8')
        print(json.dumps({'line_count': len(rows), 'conflicting_groups': len(conflicts),
                          'missing_contract_rows': missing.max_row - 1, 'projection_details': projection_details,
                          'differences': [item for item in detail_summary if item['field'] != 'notes_about_the_contract']},
                         indent=2, default=str))


if __name__ == '__main__':
    main()
