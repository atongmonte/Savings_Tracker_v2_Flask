"""Offline integration tests for linking and prefilled rebate creation."""
import unittest
import tempfile
from pathlib import Path
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError
from app import create_app, db
from app.config import TestingConfig
from app.models import User, UserRole, Initiative, Rebate, PreRebateRebateLink
from app.utils.pre_rebate_storage import add_pre_rebate_line
from app.utils.pre_rebate_links import rebate_prefill
from migration.import_pre_rebate_links import read_mappings
from app.utils.timezone import now_eastern


class LinkTests(unittest.TestCase):
    def setUp(self):
        with patch.object(TestingConfig, 'SQLALCHEMY_DATABASE_URI', 'sqlite://'):
            self.app = create_app('testing')
        self.app.config.update(DEV_BYPASS_AUTH=False, DEV_AUTO_ADMIN=False)
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        role = UserRole(name='User', can_create=True, can_edit_own=True)
        self.user = User(username='writer', full_name='Writer', email='', role=role)
        self.other = User(username='other', full_name='Other', email='', role=role)
        db.session.add_all([self.user, self.other])
        db.session.flush()
        self.line = add_pre_rebate_line({
            'id': 'TEST-1', 'vendor': 'Vendor', 'rebate_name': 'Volume rebate',
            'contract_id': 'C123', 'rebate_value_projection': Decimal('900.00'),
        }, self.user.id)
        self.initiative = Initiative(initiative_type='Rebate', owner_id=self.user.id,
                                     created_by_id=self.user.id, status='Approved')
        self.rebate = Rebate(initiative=self.initiative, vendor_name='Vendor', contract_number='C123', rebate_amount=100)
        db.session.add(self.rebate)
        db.session.commit()
        self.client = self.app.test_client()
        self.headers = {'X-Remote-User': 'writer'}
        with self.client.session_transaction() as session:
            session['pre_rebate_csrf'] = 'test-token'

    def tearDown(self):
        db.session.remove()
        db.engine.dispose()
        self.context.pop()

    def link(self, **overrides):
        return self.client.post('/pre-rebates/TEST-1/links', headers=self.headers, data={
            'initiative_id': self.initiative.id, 'csrf_token': 'test-token', **overrides,
        })

    def create(self, **overrides):
        with patch('app.api.rebate.run_distribution_procedure'), patch('app.api.rebate.send_initiative_created_notification'):
            return self.client.post('/api/rebates', headers=self.headers, json={
                'pre_rebate_line_id': self.line.id, 'pre_rebate_csrf': 'test-token',
                'rebate_type': 'Volume', 'contract_number': 'C123', 'vendor_name': 'Vendor',
                'transaction_number': 'CHECK-NEW', 'rebate_amount': 100,
                'facility_allocations': [{'facility_id': 1, 'allocation_percentage': 100}],
                **overrides,
            })

    def test_manual_link_and_duplicate_do_not_change_finances(self):
        self.assertEqual(self.link().status_code, 302)
        self.assertEqual(self.link().status_code, 302)
        link = PreRebateRebateLink.query.one()
        self.assertEqual((link.match_source, link.rebate_id), ('manual', self.rebate.id))
        self.assertEqual(self.rebate.rebate_amount, 100)
        self.assertEqual(self.initiative.status, 'Approved')
        self.assertIsNone(self.line.rebate_value_received)
        response = self.client.get('/pre-rebate-registration?id=TEST-1', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Linked manually', response.data)
        response = self.client.get(f'/rebate/form?id={self.initiative.id}', headers=self.headers)
        self.assertIn(b'Linked prerebates', response.data)
        response = self.client.get(f'/rebate/form?id={self.initiative.id}', headers={'X-Remote-User': 'other'})
        self.assertNotIn(b'Linked prerebates', response.data)

    def test_matching_choices_require_contract_and_permission(self):
        endpoint = '/pre-rebates/TEST-1/rebate-modal'
        for contract, owner, deleted, kind, expected in [
            ('C123', self.user.id, False, 'Rebate', True),
            (' c123 ', self.user.id, False, 'Rebate', True),
            ('C999', self.user.id, False, 'Rebate', False),
            ('C123', self.other.id, False, 'Rebate', False),
            ('C123', self.user.id, True, 'Rebate', False),
            ('C123', self.user.id, False, 'Cost Savings', False),
        ]:
            self.rebate.contract_number = contract
            self.initiative.owner_id = owner
            self.initiative.is_deleted = deleted
            self.initiative.initiative_type = kind
            db.session.commit()
            choices = self.client.get(endpoint, headers=self.headers).get_json()['matching_rebates']
            self.assertEqual([choice['id'] for choice in choices], [self.initiative.id] if expected else [])

    def test_no_matches_disables_link_and_rejects_wrong_contract(self):
        self.rebate.contract_number = 'C999'
        db.session.commit()
        page = self.client.get('/pre-rebate-registration?id=TEST-1', headers=self.headers)
        self.assertIn(b'Create a new rebate initiative.', page.data)
        self.assertIn(b'type="submit" disabled>Link existing rebate', page.data)
        self.assertEqual(self.link().status_code, 302)
        self.assertEqual(PreRebateRebateLink.query.count(), 0)

        self.line.header.contract_id = None
        self.rebate.contract_number = None
        db.session.commit()
        choices = self.client.get('/pre-rebates/TEST-1/rebate-modal', headers=self.headers).get_json()['matching_rebates']
        self.assertEqual(choices, [])
        self.assertEqual(self.link().status_code, 302)
        self.assertEqual(PreRebateRebateLink.query.count(), 0)

    def test_link_permissions_and_csrf(self):
        self.assertEqual(self.link(csrf_token='wrong').status_code, 400)
        self.headers = {'X-Remote-User': 'other'}
        self.assertEqual(self.link().status_code, 403)
        self.headers = {'X-Remote-User': 'writer'}
        self.initiative.owner_id = self.other.id
        db.session.commit()
        self.assertEqual(self.link().status_code, 403)
        self.assertEqual(PreRebateRebateLink.query.count(), 0)

    def test_deleted_and_non_rebate_targets_not_linked(self):
        self.initiative.is_deleted = True
        db.session.commit()
        self.assertEqual(self.link().status_code, 302)
        self.initiative.is_deleted = False
        self.initiative.initiative_type = 'Cost Savings'
        db.session.commit()
        self.assertEqual(self.link().status_code, 302)
        self.assertEqual(PreRebateRebateLink.query.count(), 0)

    def test_prefill_does_not_treat_projection_as_receipt(self):
        values = rebate_prefill(self.line)
        self.assertEqual(values['contractId'], 'C123')
        self.assertEqual(values['rebateAmount'], '')
        self.assertEqual(values['transactionDate'], '')
        self.line.rebate_value_received = Decimal('80.50')
        self.line.date_of_rebate_receipt = date(2026, 11, 9)
        self.assertEqual(rebate_prefill(self.line)['rebateAmount'], '80.50')

    def test_prefill_page_and_access(self):
        response = self.client.get('/rebate/form?pre_rebate_line_id=TEST-1', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'preRebatePrefill', response.data)
        self.assertIn(b'C123', response.data)
        self.assertEqual(PreRebateRebateLink.query.count(), 0)
        self.assertEqual(self.client.get('/rebate/form?pre_rebate_line_id=TEST-1&id=1', headers=self.headers).status_code, 400)
        self.assertEqual(self.client.get('/rebate/form?pre_rebate_line_id=TEST-1', headers={'X-Remote-User': 'other'}).status_code, 403)

    def test_create_rebate_links_in_same_transaction(self):
        response = self.create()
        self.assertEqual(response.status_code, 201, response.get_json())
        link = PreRebateRebateLink.query.one()
        self.assertEqual(link.match_source, 'app_create')
        self.assertEqual(link.rebate.initiative_id, response.get_json()['initiative']['id'])

    def test_forged_source_or_csrf_cannot_create_rebate(self):
        self.assertEqual(self.create(pre_rebate_csrf='wrong').status_code, 400)
        self.headers = {'X-Remote-User': 'other'}
        self.assertEqual(self.create().status_code, 403)
        self.assertEqual(Rebate.query.count(), 1)

    def test_link_failure_rolls_back_new_rebate(self):
        def reject(*args):
            raise IntegrityError('test link failure', {}, Exception('failure'))
        event.listen(PreRebateRebateLink, 'before_insert', reject)
        try:
            self.assertEqual(self.create().status_code, 500)
        finally:
            event.remove(PreRebateRebateLink, 'before_insert', reject)
        self.assertEqual(Rebate.query.count(), 1)
        self.assertEqual(Initiative.query.count(), 1)
        self.assertEqual(PreRebateRebateLink.query.count(), 0)

    def test_database_rejects_duplicate_pair_and_unknown_source(self):
        self.link()
        for source in ('manual', 'untrusted_client_value'):
            db.session.add(PreRebateRebateLink(
                pre_rebate_line_id=self.line.id, rebate_id=self.rebate.id,
                match_source=source, created_by_id=self.user.id,
            ))
            with self.assertRaises(IntegrityError):
                db.session.commit()
            db.session.rollback()

    def test_workbook_uses_only_explicit_numeric_mappings(self):
        from openpyxl import Workbook
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = 'Sheet2'
        sheet.append(['ID', 'Supplier', 'Rebate Name', 'Contract ID', 'Category Manager', 'Savings Tracker ID'])
        sheet.append(['TEST-1', 'Vendor', 'Volume', 'C123', '', 88002400])
        sheet.append(['TEST-2', 'Vendor', 'Volume', 'C123', '', '#N/A'])
        sheet.append(['TEST-3', 'Vendor', 'Volume', 'C123', '', 'Never received'])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'matching.xlsx'
            workbook.save(path)
            mappings, skipped = read_mappings(path)
        workbook.close()
        self.assertEqual(mappings, [('TEST-1', 88002400, 2)])
        self.assertEqual([row['value'] for row in skipped], ['#N/A', 'Never received'])

    def awaiting_receipt(self):
        self.line.tracking_period_start_date = now_eastern().date() - timedelta(days=60)
        self.line.tracking_period_end_date = now_eastern().date() - timedelta(days=30)
        db.session.commit()

    def test_dashboard_actions_follow_active_links_for_every_status(self):
        for status in ('Registered', 'Upcoming', 'Tracking', 'Awaiting Receipt', 'Overdue', 'Received'):
            with patch.object(type(self.line), 'calculated_fields', return_value={
                'rebate_status': status, 'days_to_calculation_period_end': None,
                'days_to_rebate_receipt': None,
            }):
                page = self.client.get('/pre-rebates', headers=self.headers)
                self.assertEqual(page.status_code, 200)
                self.assertIn(b'Link or create rebate', page.data)
                self.assertNotIn(b'View rebate (read-only)', page.data)
        self.link()
        page = self.client.get('/pre-rebates', headers=self.headers)
        self.assertIn(b'View rebate (read-only)', page.data)
        self.assertNotIn(b'>Link or create rebate</a>', page.data)
        self.initiative.is_deleted = True
        db.session.commit()
        page = self.client.get('/pre-rebates', headers=self.headers)
        self.assertIn(b'Link or create rebate', page.data)
        self.assertNotIn(b'View rebate (read-only)', page.data)

    def test_realized_receipt_is_atomic_and_cannot_be_recorded_twice(self):
        self.awaiting_receipt()
        receipt_date = now_eastern().date().isoformat()
        response = self.create(record_receipt=True, transaction_date=receipt_date)
        self.assertEqual(response.status_code, 201, response.get_json())
        self.assertEqual(self.line.calculated_fields()['rebate_status'], 'Received')
        self.assertEqual(self.line.rebate_value_received, Decimal('100'))
        self.assertEqual(self.line.qualification_decision, 'Received')
        self.assertEqual(PreRebateRebateLink.query.one().source_reference, 'dashboard_receipt')
        self.assertEqual(self.create(record_receipt=True, transaction_date=receipt_date, transaction_number='OTHER').status_code, 409)
        self.assertEqual(Rebate.query.count(), 2)

    def test_receipt_requires_actual_date_amount_and_eligible_status(self):
        self.assertEqual(self.create(record_receipt=True, transaction_date='2026-11-09').status_code, 409)
        self.awaiting_receipt()
        self.assertEqual(self.create(record_receipt=True).status_code, 400)
        self.assertEqual(self.create(record_receipt=True, transaction_date='2026-11-09', rebate_amount='NaN').status_code, 400)
        self.assertEqual(self.create(record_receipt=True, transaction_date='2026-11-09', rebate_amount='1.234').status_code, 400)
        self.assertIsNone(self.line.date_of_rebate_receipt)
        self.assertEqual(Rebate.query.count(), 1)

    def test_receipt_view_readonly_access_and_missing_links(self):
        self.link()
        before = (self.line.date_of_rebate_receipt, self.rebate.rebate_amount)
        page = self.client.get('/pre-rebates/TEST-1/receipt', headers=self.headers)
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'Go to rebate page for changes', page.data)
        self.assertNotIn(b'<form', page.data)
        self.assertEqual((self.line.date_of_rebate_receipt, self.rebate.rebate_amount), before)
        self.assertEqual(self.client.post('/pre-rebates/TEST-1/receipt', headers=self.headers).status_code, 405)
        self.assertEqual(self.client.get('/pre-rebates/TEST-1/receipt', headers={'X-Remote-User': 'other'}).status_code, 403)
        self.initiative.is_deleted = True
        db.session.commit()
        page = self.client.get('/pre-rebates/TEST-1/receipt', headers=self.headers)
        self.assertEqual(page.status_code, 302)
        self.assertIn('/pre-rebate-registration?id=TEST-1', page.location)

    def test_realized_receipt_failure_rolls_back_period(self):
        self.awaiting_receipt()
        def reject(*args):
            raise IntegrityError('test link failure', {}, Exception('failure'))
        event.listen(PreRebateRebateLink, 'before_insert', reject)
        try:
            self.assertEqual(self.create(record_receipt=True, transaction_date='2026-11-09').status_code, 500)
        finally:
            event.remove(PreRebateRebateLink, 'before_insert', reject)
        self.assertIsNone(self.line.date_of_rebate_receipt)
        self.assertIsNone(self.line.rebate_value_received)
        self.assertEqual(Rebate.query.count(), 1)

    def test_changes_on_rebate_page_keep_realized_receipt_current(self):
        self.awaiting_receipt()
        response = self.create(record_receipt=True, transaction_date='2026-11-09')
        identifier = response.get_json()['initiative']['id']
        with patch('app.api.rebate.run_distribution_procedure'):
            response = self.client.post(f'/api/rebates/{identifier}', headers=self.headers,
                                        json={'rebate_amount': 125, 'transaction_date': '2026-11-08'})
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(self.line.rebate_value_received, Decimal('125'))
        self.assertEqual(self.line.date_of_rebate_receipt, date(2026, 11, 8))

    def test_dashboard_uses_same_modal_component_as_main_dashboard(self):
        self.awaiting_receipt()
        prerebate = self.client.get('/pre-rebates', headers=self.headers)
        dashboard = self.client.get('/dashboard', headers=self.headers)
        for response in (prerebate, dashboard):
            self.assertEqual(response.status_code, 200)
            for field in ('actionModal', 'mf_contract_number', 'mf_section_rebate', 'mf_section_alloc', 'mf_file_input'):
                self.assertEqual(response.data.count(f'id="{field}"'.encode()), 1)
        self.assertIn(b'data-prerebate-modal="true"', prerebate.data)
        self.assertNotIn(b'data-prerebate-modal="true"', dashboard.data)
        self.assertIn(b'Link or create rebate', prerebate.data)
        self.assertIn(b'Link to existing rebate', prerebate.data)
        self.assertIn(b'Create new rebate', prerebate.data)

    def test_modal_record_data_authorization_and_status(self):
        endpoint = '/pre-rebates/TEST-1/rebate-modal?mode=record'
        self.assertEqual(self.client.get(endpoint, headers=self.headers).status_code, 409)
        self.awaiting_receipt()
        response = self.client.get(endpoint, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload['records'][0]['rebate']['contract_number'], 'C123')
        self.assertIsNone(payload['records'][0]['rebate']['rebate_amount'])
        self.assertTrue(payload['csrf_token'])
        self.assertEqual(PreRebateRebateLink.query.count(), 0)
        self.assertEqual(self.client.get(endpoint, headers={'X-Remote-User': 'other'}).status_code, 403)
        self.assertEqual(self.client.post(endpoint, headers=self.headers).status_code, 405)

    def test_modal_view_returns_all_linked_rebates_and_historical_fallback(self):
        endpoint = '/pre-rebates/TEST-1/rebate-modal'
        response = self.client.get(endpoint, headers=self.headers).get_json()
        self.assertFalse(response['linked'])
        self.assertEqual(response['mode'], 'choose')
        self.assertIn('pre_rebate_line_id=TEST-1', response['create_url'])
        self.assertEqual(response['link_url'], '/pre-rebates/TEST-1/links')
        self.assertIsNone(response['records'][0]['id'])
        self.link()
        second = Rebate(initiative=Initiative(initiative_type='Rebate', owner_id=self.user.id,
                                              created_by_id=self.user.id), rebate_amount=42)
        db.session.add(second)
        db.session.flush()
        db.session.add(PreRebateRebateLink(pre_rebate_line_id=self.line.id, rebate_id=second.id,
                                         created_by_id=self.user.id, match_source='manual'))
        db.session.commit()
        response = self.client.get(endpoint, headers=self.headers).get_json()
        self.assertTrue(response['linked'])
        self.assertEqual(len(response['records']), 2)
        self.assertEqual({row['id'] for row in response['records']}, {self.initiative.id, second.initiative_id})
        self.assertIsNone(self.line.date_of_rebate_receipt)
        second.initiative.is_deleted = True
        db.session.commit()
        self.assertEqual(len(self.client.get(endpoint, headers=self.headers).get_json()['records']), 1)


if __name__ == '__main__':
    unittest.main()

