"""Isolated tests: python -m unittest discover -s checks -v."""
import unittest
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch
from sqlalchemy.exc import SQLAlchemyError
from app import create_app, db
from app.config import TestingConfig
from app.models import PreRebate, PreRebateHeader, User, UserRole, Rebate, Initiative, PreRebateRebateLink
from app.utils.pre_rebate_storage import add_pre_rebate_line, header_business_key
from app.pre_rebates import validate_registration
from app.utils.pre_rebate_schedule import tracking_periods, projected_receipt, allocate_ids


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        with patch.object(TestingConfig, 'SQLALCHEMY_DATABASE_URI', 'sqlite://'):
            self.app = create_app('testing')
        self.app.config.update(DEV_BYPASS_AUTH=False, DEV_AUTO_ADMIN=False)
        self.context = self.app.app_context(); self.context.push()
        for model in (UserRole, User, PreRebateHeader, PreRebate, Initiative, Rebate, PreRebateRebateLink):
            model.__table__.create(db.engine)
        writer = UserRole(name='User', can_create=True, can_edit_all=False)
        reader = UserRole(name='ReadOnly', can_create=False)
        finance = UserRole(name='Finance', can_create=False)
        db.session.add_all([
            User(username='writer', full_name='Writer', email='', role=writer),
            User(username='other', full_name='Other', email='', role=writer),
            User(username='reader', full_name='Reader', email='', role=reader),
            User(username='finance', full_name='Finance', email='', role=finance),
        ])
        db.session.commit()
        self.client = self.app.test_client()
        self.headers = {'X-Remote-User': 'writer'}
        self.lookup = patch('app.pre_rebates.get_prime_vendors_for_contract', return_value=['Abbott Laboratories'])
        self.lookup.start(); self.addCleanup(self.lookup.stop)

    def tearDown(self):
        db.session.remove(); db.engine.dispose(); self.context.pop()

    def payload(self, **overrides):
        lead_time = overrides.pop('lead_time', '30')
        return {
            'id': 'FORGED', 'vendor': 'FORGED', 'rebate_name': 'CRM', 'contract_id': 'C123',
            'category': 'Med-Surg / PPI', 'schedule': 'Semi Annual',
            'contract_start_date': '2026-01-01', 'contract_end_date': '2026-12-31',
            'period_0_lead_time': lead_time, 'period_1_lead_time': lead_time,
            'period_count': '2',
            'period_0_tracking_period_start_date': '2026-01-01', 'period_0_tracking_period_end_date': '2026-06-30',
            'period_1_tracking_period_start_date': '2026-07-01', 'period_1_tracking_period_end_date': '2026-12-31',
            'period_0_projected_date_of_rebate_receipt': '2099-01-01',
            'period_0_rebate_value_projection': '0.00', 'period_1_rebate_value_projection': '123.45', **overrides,
        }

    def post(self, **overrides):
        self.client.get('/pre-rebate-registration', headers=self.headers)
        with self.client.session_transaction() as session:
            token = session['pre_rebate_csrf']
        return self.client.post('/pre-rebate-registration', headers=self.headers,
                                data={**self.payload(**overrides), 'csrf_token': token})

    def test_each_period_uses_its_own_lead_time(self):
        response = self.post(period_0_lead_time='45', period_1_lead_time='90')
        self.assertEqual(response.status_code, 302)
        rows = PreRebate.query.order_by(PreRebate.id).all()
        self.assertEqual([row.lead_time for row in rows], [45, 90])
        self.assertEqual([row.projected_date_of_rebate_receipt for row in rows],
                         [date(2026, 8, 14), date(2027, 3, 31)])

    def test_each_period_requires_an_allowed_lead_time(self):
        for value in ('', '0', '31', 'abc'):
            with self.subTest(value=value):
                response = self.post(period_1_lead_time=value)
                self.assertEqual(response.status_code, 400)
                self.assertIn(b'Period 2: Choose a lead time', response.data)
                self.assertEqual(PreRebate.query.count(), 0)

    def test_save_two_periods_and_ignore_forged_derived_fields(self):
        response = self.post(notes_about_the_contract='<script>alert(1)</script>')
        self.assertEqual(response.status_code, 302)
        rows = PreRebate.query.order_by(PreRebate.id).all()
        self.assertEqual([row.id for row in rows], ['ABBOTT-CRM-1', 'ABBOTT-CRM-2'])
        self.assertEqual(rows[0].vendor, 'Abbott Laboratories')
        self.assertEqual(rows[0].projected_date_of_rebate_receipt, date(2026, 7, 30))
        self.assertEqual(rows[1].projected_date_of_rebate_receipt, date(2027, 1, 30))
        self.assertEqual(rows[1].rebate_value_projection, Decimal('123.45'))
        self.assertEqual(PreRebateHeader.query.count(), 1)
        self.assertEqual(rows[0].header_id, rows[1].header_id)
        self.assertEqual([row.line_number for row in rows], [1, 2])
        page = self.client.get(response.location, headers=self.headers)
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'&lt;script&gt;', page.data)
        self.assertIn(b'2026-06-30', page.data)
        self.assertEqual(self.client.get(response.location, headers={'X-Remote-User': 'other'}).status_code, 403)

    def test_contract_sequence_continues_across_rebate_names(self):
        self.assertEqual(self.post().status_code, 302)
        self.assertEqual(self.post(rebate_name='LVAD').status_code, 302)
        self.assertIsNotNone(db.session.get(PreRebate, 'ABBOTT-LVAD-3'))
        self.assertIsNotNone(db.session.get(PreRebate, 'ABBOTT-LVAD-4'))
        self.assertEqual(allocate_ids('OTHER', 'Abbott Laboratories', 'CRM', 1), ['ABBOTT-CRM-3'])

    def test_start_dates_must_be_strictly_before_end_dates(self):
        for changes in (
            {'contract_end_date': '2026-01-01'},
            {'contract_end_date': '2025-12-31'},
            {'period_0_tracking_period_end_date': '2026-01-01'},
            {'period_1_tracking_period_end_date': '2026-06-30'},
        ):
            with self.subTest(changes=changes):
                response = self.post(**changes)
                self.assertEqual(response.status_code, 400)
                self.assertIn(b'End date must be later than the start date.', response.data)
                self.assertEqual(PreRebate.query.count(), 0)
        response = self.client.get('/pre-rebate-registration/periods',
            query_string=self.payload(contract_end_date='2026-01-01'), headers=self.headers)
        self.assertEqual(response.status_code, 400)

    def test_category_manager_suggestions_and_multiple_names(self):
        import json
        import re
        reviewer = UserRole(name='Reviewer', can_create=True)
        db.session.add(User(username='reviewer', full_name='Review Manager', email='', role=reviewer))
        db.session.add(User(username='inactive', full_name='Inactive Manager', email='',
                            role=UserRole.query.filter_by(name='User').one(), is_active=False))
        db.session.commit()
        page = self.client.get('/pre-rebate-registration', headers=self.headers)
        options = json.loads(re.search(rb'<script id="categoryManagerOptions" type="application/json">(.*?)</script>', page.data).group(1))
        self.assertEqual(options, ['Other', 'Writer'])
        self.assertEqual(self.post(category_manager='Writer; Review Manager').status_code, 302)
        self.assertEqual(PreRebateHeader.query.one().category_manager, 'Writer; Review Manager')
        self.assertTrue(all(row.category_manager == 'Writer; Review Manager' for row in PreRebate.query.all()))

    def test_invalid_period_is_atomic(self):
        response = self.post(period_1_tracking_period_start_date='2026-06-01')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(PreRebate.query.count(), 0)
        self.assertIn(b'123.45', response.data)

    def test_required_selections_integer_lead_and_count(self):
        for overrides in ({'category': 'Other'}, {'schedule': 'Weekly'}, {'lead_time': '1.5'},
                          {'lead_time': '-1'}, {'period_count': '1'}, {'lead_time': '2147483647'},
                          {'period_1_tracking_period_end_date': '2027-01-01'}):
            with self.subTest(overrides=overrides):
                self.assertEqual(self.post(**overrides).status_code, 400)
        self.assertEqual(PreRebate.query.count(), 0)

    def test_vendor_must_come_from_contract(self):
        with patch('app.pre_rebates.get_prime_vendors_for_contract', return_value=[]):
            self.assertEqual(self.post().status_code, 400)
        with patch('app.pre_rebates.get_prime_vendors_for_contract', return_value=['Vendor A', 'Vendor B']):
            self.assertEqual(self.post(vendor='Unrelated').status_code, 400)
            self.assertEqual(self.post(vendor='Vendor B').status_code, 302)

    def test_preview(self):
        response = self.client.get('/pre-rebate-registration/periods', headers=self.headers, query_string=self.payload())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json['periods']), 2)
        self.assertEqual(response.json['periods'][0]['tracking_period_end_date'], '2026-06-30')
        self.assertEqual(PreRebate.query.count(), 0)

    def test_dashboard_filters_totals_and_visibility(self):
        self.assertEqual(self.post().status_code, 302)
        response = self.client.get('/pre-rebates', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data.count(b'class="pre-rebate-header-row"'), 1)
        self.assertIn(b'$123.45', response.data)
        self.assertIn(b'ABBOTT-CRM-1', response.data)
        self.assertLess(response.data.index(b'id="navbarDropdown"'), response.data.index(b'id="preRebateDropdown"'))
        filtered = self.client.get('/pre-rebates?search=CRM-2&category=Med-Surg+%2F+PPI', headers=self.headers)
        self.assertEqual(filtered.data.count(b'class="pre-rebate-header-row"'), 1)
        self.assertIn(b'ABBOTT-CRM-2', filtered.data)
        self.assertNotIn(b'ABBOTT-CRM-1', filtered.data)
        other = self.client.get('/pre-rebates', headers={'X-Remote-User': 'other'})
        self.assertNotIn(b'ABBOTT-CRM-1', other.data)
        self.assertIn(b'No pre-rebate registrations match these filters.', other.data)
        self.assertEqual(self.client.get('/pre-rebates', headers={'X-Remote-User': 'reader'}).status_code, 403)

    def test_dashboard_only_shows_nearest_upcoming_period_by_default(self):
        import re
        user = User.query.filter_by(username='writer').one()
        for identifier, start in [('FUTURE-LATER', date(2099, 6, 1)), ('FUTURE-NEXT', date(2099, 1, 1)),
                                  ('PAST', date(2020, 1, 1))]:
            add_pre_rebate_line({'id': identifier, 'vendor': 'Vendor', 'rebate_name': 'Test',
                                 'tracking_period_start_date': start,
                                 'tracking_period_end_date': date(start.year, start.month, 28)}, user.id)
        db.session.commit()
        page = self.client.get('/pre-rebates', headers=self.headers)
        hidden_rows = re.findall(rb'<tr[^>]*data-other-upcoming hidden[^>]*>(.*?)</tr>', page.data, re.S)
        self.assertEqual(len(hidden_rows), 1)
        self.assertIn(b'FUTURE-LATER', hidden_rows[0])
        self.assertIn(b'Future Rebate', hidden_rows[0])
        self.assertNotIn(b'FUTURE-NEXT', hidden_rows[0])
        self.assertNotIn(b'PAST', hidden_rows[0])
        self.assertIn(b'Show future rebate periods (1)', page.data)
        filtered = self.client.get('/pre-rebates?search=FUTURE-LATER', headers=self.headers)
        self.assertNotIn(b'data-other-upcoming', filtered.data)
        self.assertNotIn(b'upcoming-toggle', filtered.data)
        self.assertIn(b'>Future Rebate</span>', filtered.data)
        upcoming = self.client.get('/pre-rebates?status=Upcoming', headers=self.headers)
        self.assertIn(b'FUTURE-NEXT', upcoming.data)
        self.assertNotIn(b'FUTURE-LATER', upcoming.data)
        future = self.client.get('/pre-rebates?status=Future+Rebate', headers=self.headers)
        self.assertIn(b'FUTURE-LATER', future.data)
        self.assertNotIn(b'FUTURE-NEXT', future.data)
        self.assertNotIn(b'data-other-upcoming', future.data)

    def test_dashboard_pagination_preserves_filters(self):
        user = User.query.filter_by(username='writer').one()
        for i in range(51):
            add_pre_rebate_line({'id': f'PAGE-{i:03}', 'vendor': 'Vendor', 'rebate_name': f'Paging {i:03}',
                                 'rebate_value_projection': Decimal('1')}, user.id)
        db.session.commit()
        response = self.client.get('/pre-rebates?search=Paging&page=2', headers=self.headers)
        self.assertIn(b'Page 2 of 2', response.data)
        self.assertEqual(response.data.count(b'class="pre-rebate-header-row"'), 1)
        self.assertIn(b'$51.00', response.data)
        self.assertIn(b'search=Paging', response.data)

    def test_dashboard_collapses_lines_and_sorts_dates_with_missing_last(self):
        user = User.query.filter_by(username='writer').one()
        for identifier, start in [('SORT-Z', date(2026, 1, 1)), ('SORT-A', date(2026, 7, 1)), ('SORT-M', None)]:
            add_pre_rebate_line({'id': identifier, 'vendor': 'Vendor', 'rebate_name': 'Sorting',
                                 'tracking_period_start_date': start}, user.id)
        # A line on the same header belonging to another user must stay hidden.
        other = User.query.filter_by(username='other').one()
        add_pre_rebate_line({'id': 'PRIVATE-LINE', 'vendor': 'Vendor', 'rebate_name': 'Sorting'}, other.id)
        db.session.commit()
        page = self.client.get('/pre-rebates', headers=self.headers).data
        self.assertEqual(page.count(b'class="pre-rebate-header-row"'), 1)
        self.assertIn(b'aria-expanded="false"', page)
        self.assertIn(b'class="pre-rebate-line-details" hidden', page)
        self.assertLess(page.index(b'>SORT-Z</a>'), page.index(b'>SORT-A</a>'))
        self.assertLess(page.index(b'>SORT-A</a>'), page.index(b'>SORT-M</a>'))
        self.assertNotIn(b'PRIVATE-LINE', page)
        details = page.split(b'class="pre-rebate-line-details" hidden', 1)[1].split(b'</table>', 1)[0]
        self.assertNotIn(b'>Vendor</', details)
        self.assertNotIn(b'>Rebate Name</', details)
        self.assertNotIn(b'>Contract ID</', details)

    def test_permissions_and_csrf(self):
        self.assertEqual(self.client.get('/pre-rebate-registration').status_code, 401)
        for user in ('reader', 'finance'):
            for path in ('/pre-rebate-registration', '/pre-rebate-registration/periods'):
                self.assertEqual(self.client.get(path, headers={'X-Remote-User': user}).status_code, 403)
        self.assertEqual(self.client.post('/pre-rebate-registration', headers=self.headers).status_code, 400)

    def test_failed_commit_rolls_back_all_periods(self):
        with patch.object(db.session, 'commit', side_effect=SQLAlchemyError('test failure')):
            response = self.post()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(PreRebate.query.count(), 0)
        self.assertEqual(PreRebateHeader.query.count(), 0)

    def test_existing_header_reused_without_rewriting_history(self):
        self.assertEqual(self.post().status_code, 302)
        self.assertEqual(self.post(lead_time='60').status_code, 302)
        self.assertEqual(PreRebateHeader.query.count(), 1)
        self.assertEqual(PreRebateHeader.query.one().lead_time, 30)
        rows = PreRebate.query.order_by(PreRebate.line_number).all()
        self.assertEqual([row.lead_time for row in rows], [30, 30, 60, 60])
        self.assertEqual([row.line_number for row in rows], [1, 2, 3, 4])

    def test_header_key_normalizes_case_whitespace_and_missing_contract(self):
        first = {'vendor': ' Vendor ', 'rebate_name': ' Rebate ', 'contract_id': ''}
        second = {'vendor': 'vendor', 'rebate_name': 'rebate', 'contract_id': None}
        self.assertEqual(header_business_key(first), header_business_key(second))
        self.assertNotEqual(header_business_key(first), header_business_key({**second, 'contract_id': 'C1'}))

    def test_migration_preserves_all_line_values_and_is_repeatable(self):
        from migration.split_pre_rebates import copy_source, verify_source
        user = User.query.filter_by(username='writer').one()
        legacy_fields = [column.name for column in PreRebate.__table__.columns
                         if column.name not in ('header_id', 'line_number', 'updated_at')]
        base = {field: None for field in legacy_fields}
        base.update(vendor='Vendor', rebate_name='Historical', contract_id=None,
                    created_by_id=user.id, created_at=datetime(2026, 1, 1), category='Pharmacy')
        source = [dict(base, id='OLD-1', lead_time=30, category_manager='Manager A',
                       notes_about_the_contract='Old note', rebate_value_projection=Decimal('123.45')),
                  dict(base, id='OLD-2', lead_time=90, category_manager='Manager B',
                       notes_about_the_contract=None, rebate_value_received=Decimal('50.00'))]
        self.assertTrue(copy_source(source))
        self.assertEqual(PreRebateHeader.query.count(), 1)
        header = PreRebateHeader.query.one()
        self.assertIsNone(header.lead_time)
        self.assertIsNone(header.category_manager)
        self.assertIsNone(header.notes_about_the_contract)
        self.assertEqual(header.category, 'Pharmacy')
        self.assertEqual(verify_source(source), 2)
        self.assertFalse(copy_source(source))
        self.assertEqual(PreRebate.query.count(), 2)
        db.session.get(PreRebate, 'OLD-1').lead_time = 31
        db.session.flush()
        with self.assertRaisesRegex(RuntimeError, 'Migration mismatch'):
            copy_source(source)

    def test_header_uniqueness_is_enforced(self):
        from sqlalchemy.exc import IntegrityError
        user = User.query.filter_by(username='writer').one()
        values = dict(vendor='Vendor', rebate_name='Name', contract_id=None)
        key = header_business_key(values)
        db.session.add_all([PreRebateHeader(**values, business_key=key, created_by_id=user.id),
                            PreRebateHeader(**values, business_key=key, created_by_id=user.id)])
        with self.assertRaises(IntegrityError):
            db.session.flush()
        db.session.rollback()

    def test_prefix_regroup_preserves_identity_and_backup_scope(self):
        from migration.group_pre_rebates_by_id import regroup
        user = User.query.filter_by(username='writer').one()
        for identifier, contract, name in [('OLD-1', 'C1', 'Old rebate'), ('OLD-2', 'C2', 'Renamed rebate'),
                                            ('OTHER-1', 'C1', 'Old rebate'), ('NEW-1', 'NEW', 'New rebate')]:
            add_pre_rebate_line({'id': identifier, 'vendor': 'Vendor', 'rebate_name': name,
                                 'contract_id': contract, 'lead_time': 30}, user.id)
        db.session.commit()
        new_header_id = db.session.get(PreRebate, 'NEW-1').header_id
        report = regroup({'OLD-1', 'OLD-2', 'OTHER-1'})
        db.session.flush()
        one, two = db.session.get(PreRebate, 'OLD-1'), db.session.get(PreRebate, 'OLD-2')
        self.assertEqual(report['prefix_groups'], 2)
        self.assertEqual(one.header_id, two.header_id)
        self.assertNotEqual(one.header_id, db.session.get(PreRebate, 'OTHER-1').header_id)
        self.assertEqual(two.contract_id, 'C2')
        self.assertEqual(two.rebate_name, 'Renamed rebate')
        self.assertEqual(db.session.get(PreRebate, 'NEW-1').header_id, new_header_id)
        self.assertEqual(allocate_ids('C2', 'Vendor', 'Renamed rebate', 1), ['VENDOR-RENAMED-REBATE-3'])
        self.assertTrue(regroup({'OLD-1', 'OLD-2', 'OTHER-1'})['all_line_values_preserved'])
        added = add_pre_rebate_line({'id': 'NEW-LINE-3', 'vendor': 'Vendor', 'rebate_name': 'Renamed rebate',
                                     'contract_id': 'C2'}, user.id)
        db.session.flush()
        self.assertEqual(added.header_id, two.header_id)
        self.assertEqual(added.contract_id, 'C2')


class CalculationTests(unittest.TestCase):
    def test_generated_periods_cannot_have_equal_start_and_end(self):
        for end in (date(2026, 1, 1), date(2026, 2, 1)):
            with self.assertRaises(ValueError):
                tracking_periods(date(2026, 1, 1), end, 'Monthly')

    def test_schedules(self):
        for schedule, count in [('Monthly', 12), ('Quarterly', 4), ('Annual', 1), ('Semi Annual', 2), ('One-Time Payment', 1)]:
            periods = tracking_periods(date(2026, 1, 1), date(2026, 12, 31), schedule)
            self.assertEqual(len(periods), count)
            self.assertEqual(periods[-1][1], date(2026, 12, 31))

    def test_month_end_leap_and_partial_period(self):
        periods = tracking_periods(date(2024, 1, 31), date(2024, 4, 15), 'Monthly')
        self.assertEqual(periods, [(date(2024, 1, 31), date(2024, 2, 28)),
                                  (date(2024, 2, 29), date(2024, 3, 30)),
                                  (date(2024, 3, 31), date(2024, 4, 15))])
        self.assertEqual(projected_receipt(date(2024, 2, 28), 1), date(2024, 2, 29))
        self.assertEqual(projected_receipt(date(2026, 12, 31), 0), date(2026, 12, 31))

    def test_legacy_import_validation(self):
        values, errors = validate_registration({'id': 'ABBOTT-CRM-1', 'vendor': 'Abbott', 'rebate_name': 'CRM'})
        self.assertEqual(errors, {})
        self.assertEqual(values['vendor'], 'Abbott')

    def test_status(self):
        row = PreRebate(tracking_period_start_date=date(2026, 1, 1), tracking_period_end_date=date(2026, 6, 30),
                        projected_date_of_rebate_receipt=date(2026, 7, 30))
        self.assertEqual(row.calculated_fields(date(2026, 8, 1))['rebate_status'], 'Overdue')
        row.date_of_rebate_receipt = date(2026, 8, 1)
        self.assertEqual(row.calculated_fields(date(2026, 8, 1))['days_to_rebate_receipt'], 0)

    def test_measurement_period_until_projected_receipt_date(self):
        row = PreRebate(tracking_period_start_date=date(2026, 1, 1),
                        tracking_period_end_date=date(2026, 6, 30),
                        projected_date_of_rebate_receipt=date(2026, 7, 30))
        self.assertEqual(row.calculated_fields(date(2026, 6, 30))['rebate_status'], 'Tracking')
        for decision in (None, '', ' '):
            row.qualification_decision = decision
            for today in (date(2026, 7, 1), date(2026, 7, 30)):
                self.assertEqual(row.calculated_fields(today)['rebate_status'], 'In Measurement Period')
            self.assertEqual(row.calculated_fields(date(2026, 7, 31))['rebate_status'], 'Overdue')
        row.qualification_decision = 'Qualified'
        self.assertEqual(row.calculated_fields(date(2026, 7, 1))['rebate_status'], 'Awaiting Receipt')

    def test_did_not_qualify_overrides_date_based_status(self):
        row = PreRebate(qualification_decision='Did Not Qualify',
                        tracking_period_start_date=date(2026, 1, 1),
                        tracking_period_end_date=date(2026, 6, 30),
                        projected_date_of_rebate_receipt=date(2026, 7, 30))
        for today in (date(2025, 12, 1), date(2026, 3, 1), date(2026, 7, 1), date(2026, 8, 1)):
            self.assertEqual(row.calculated_fields(today)['rebate_status'], 'Did Not Qualify')
        row.date_of_rebate_receipt = date(2026, 8, 1)
        self.assertEqual(row.calculated_fields(date(2026, 8, 1))['rebate_status'], 'Did Not Qualify')

    def test_received_is_not_a_qualification_choice(self):
        _, errors = validate_registration({'qualification_decision': 'Received'})
        self.assertIn('qualification_decision', errors)


if __name__ == '__main__':
    unittest.main()
