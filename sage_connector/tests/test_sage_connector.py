import json
from datetime import date
from unittest.mock import patch

from odoo import fields
from odoo.addons.project_accounting.models.res_partner import PROTECTED_FIELD_LIST
from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged

from ..models import account_move as account_move_module
from ..models import res_partner as res_partner_module
from ..models.sage_client import SageConnectorError, SDataClient


@tagged('post_install', '-at_install')
class TestSageConnector(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        # Manually resolving a Sage code (buttons/wizard) is reserved to accounting users -- the
        # default test user must belong to that group for tests that aren't specifically about
        # this restriction (cf. `non_adv_user` below, created separately by the tests that
        # precisely test the absence of this group).
        cls.env.user.groups_id |= cls.env.ref('account.group_account_user')
        # The company's API settings are deliberately left empty: no test should trigger a real
        # network call (SDataClient() then immediately raises UserError, swallowed by the
        # connector -- fast and deterministic). Each test that needs a working client patches
        # SDataClient directly.
        cls.journal = cls.env['account.journal'].search([
            ('type', '=', 'general'), ('company_id', '=', cls.company.id),
        ], limit=1)
        cls.journal.write({
            'sage_sync_date_start': date(2026, 12, 31),
            'sage_journal_code': 'VTE',
        })
        cls.partner = cls.env['res.partner'].create({'name': 'Client Sage Test'})
        cls.receivable_account = cls.env['account.account'].create({
            'code': 'SAGE41100', 'name': 'Clients (test)', 'account_type': 'asset_receivable',
        })
        cls.income_account = cls.env['account.account'].create({
            'code': 'SAGE70600', 'name': 'Prestations (test)', 'account_type': 'income',
        })
        cls.payable_account = cls.env['account.account'].create({
            'code': 'SAGE40100', 'name': 'Fournisseurs (test)', 'account_type': 'liability_payable',
        })

    def _create_move(self, move_date, with_lines=False, post=False):
        vals = {
            'move_type': 'entry',
            'journal_id': self.journal.id,
            'partner_id': self.partner.id,
            'date': move_date,
        }
        if with_lines:
            vals['line_ids'] = [
                (0, 0, {
                    'account_id': self.receivable_account.id, 'name': 'Ligne tiers',
                    'partner_id': self.partner.id, 'debit': 120.0, 'credit': 0.0,
                }),
                (0, 0, {
                    'account_id': self.income_account.id, 'name': 'Ligne produit',
                    'partner_id': False, 'debit': 0.0, 'credit': 120.0,
                }),
            ]
        move = self.env['account.move'].create(vals)
        if post:
            # A real send is attempted here (SDataClient not mocked): it fails silently (no real
            # server on this fake endpoint), the piece stays 'to_send' -- exactly what we want so
            # the test can then control the send through a mocked client.
            move.action_post()
        return move

    # ------------------------------------------------------------------
    # Scope
    # ------------------------------------------------------------------

    def test_move_in_scope_after_journal_start_date(self):
        move = self._create_move(date(2027, 1, 15))
        self.assertTrue(move._sage_is_in_scope())

    def test_move_out_of_scope_before_journal_start_date(self):
        move = self._create_move(date(2020, 1, 15))
        self.assertFalse(move._sage_is_in_scope())

    def test_move_out_of_scope_without_journal_start_date(self):
        journal = self.env['account.journal'].search([
            ('type', '=', 'purchase'), ('company_id', '=', self.company.id),
        ], limit=1)
        move = self.env['account.move'].create({
            'move_type': 'entry', 'journal_id': journal.id, 'date': date(2027, 1, 15),
        })
        self.assertFalse(move._sage_is_in_scope())

    def test_move_out_of_scope_after_journal_end_date(self):
        self.journal.sage_sync_date_end = date(2027, 6, 1)
        move = self._create_move(date(2027, 7, 1))
        self.assertFalse(move._sage_is_in_scope())
        self.journal.sage_sync_date_end = False

    def test_journal_rejects_end_date_before_or_equal_start_date(self):
        with self.assertRaises(ValidationError):
            self.journal.write({
                'sage_sync_date_start': date(2027, 1, 15), 'sage_sync_date_end': date(2027, 1, 15),
            })
        with self.assertRaises(ValidationError):
            self.journal.write({
                'sage_sync_date_start': date(2027, 1, 15), 'sage_sync_date_end': date(2027, 1, 1),
            })

    def test_journal_rejects_end_date_without_start_date(self):
        journal = self.env['account.journal'].search([
            ('type', '=', 'purchase'), ('company_id', '=', self.company.id),
        ], limit=1)
        self.assertFalse(journal.sage_sync_date_start)
        with self.assertRaises(ValidationError):
            journal.sage_sync_date_end = date(2027, 1, 15)

    def test_journal_accepts_end_date_strictly_after_start_date(self):
        self.journal.write({
            'sage_sync_date_start': date(2027, 1, 1), 'sage_sync_date_end': date(2027, 1, 15),
        })
        self.assertEqual(self.journal.sage_sync_date_end, date(2027, 1, 15))
        self.journal.sage_sync_date_end = False

    # ------------------------------------------------------------------
    # Journal entry mapping
    # ------------------------------------------------------------------

    def test_journal_entry_lines_are_balanced_debit_credit(self):
        move = self._create_move(date(2027, 1, 15), with_lines=True)
        operations = move._sage_build_journal_entry_lines('session')
        self.assertEqual(len(operations), 2)

        by_account = {op['compteGeneral']: op for op in operations}
        receivable = by_account[self.receivable_account.code]
        income = by_account[self.income_account.code]

        self.assertEqual(receivable['sens'], 'D')
        self.assertEqual(receivable['montant'], 120.0)
        self.assertEqual(income['sens'], 'C')
        self.assertEqual(income['montant'], 120.0)
        self.assertNotIn('compteAuxiliaire', income)
        self.assertEqual(income['typeCompte'], 'G')
        self.assertEqual(receivable['typeCompte'], 'X')
        for op in operations:
            # Stable Odoo id, not the human-readable sequence -- `self.name` is still carried
            # by `LibellePiece`/`sInvoiceNumber`.
            self.assertEqual(op['numeroPiece'], str(move.id))
            self.assertEqual(op['LibellePiece'], move.name)
            self.assertEqual(op['sInvoiceNumber'], move.name)
            self.assertEqual(op['SessionImport'], {'$uuid': 'session'})

    def test_analytic_line_added_after_class_6_or_7_account(self):
        # Technical value required by Sage on class 6/7 accounts (axeAnalytique/
        # sectionAnalytique), unrelated to Odoo's own analytic accounting -- an "A" line must
        # follow the matching "G" line.
        self.journal.write({'sage_axe_analytique': 'AXE', 'sage_section_analytique': 'REP-AREPR-ANAR-N'})
        class7_account = self.env['account.account'].create({
            'code': '799911', 'name': 'Prestations classe 7 (test)', 'account_type': 'income',
        })
        move = self._create_move(date(2027, 1, 15))
        move.line_ids = [
            (0, 0, {
                'account_id': self.receivable_account.id, 'name': 'Ligne tiers',
                'partner_id': self.partner.id, 'debit': 120.0, 'credit': 0.0,
            }),
            (0, 0, {
                'account_id': class7_account.id, 'name': 'Ligne produit',
                'partner_id': False, 'debit': 0.0, 'credit': 120.0,
            }),
        ]
        operations = move._sage_build_journal_entry_lines('session')
        self.assertEqual(len(operations), 3, "ligne tiers + ligne G classe 7 + ligne A classe 7")

        g_line = next(op for op in operations if op['compteGeneral'] == '799911' and op['typeCompte'] == 'G')
        a_line = next(op for op in operations if op['compteGeneral'] == '799911' and op['typeCompte'] == 'A')
        self.assertEqual(a_line['sens'], g_line['sens'])
        self.assertEqual(a_line['montant'], g_line['montant'])
        self.assertEqual(a_line['axeAnalytique'], 'AXE')
        self.assertEqual(a_line['sectionAnalytique'], 'REP-AREPR-ANAR-N')
        self.assertNotIn('compteAuxiliaire', a_line)
        self.journal.write({'sage_axe_analytique': False, 'sage_section_analytique': False})

    def test_analytic_line_requires_journal_defaults(self):
        class7_account = self.env['account.account'].create({
            'code': '799912', 'name': 'Prestations classe 7 sans défaut (test)', 'account_type': 'income',
        })
        move = self._create_move(date(2027, 1, 15))
        move.line_ids = [
            (0, 0, {
                'account_id': self.receivable_account.id, 'name': 'Ligne tiers',
                'partner_id': self.partner.id, 'debit': 120.0, 'credit': 0.0,
            }),
            (0, 0, {
                'account_id': class7_account.id, 'name': 'Ligne produit',
                'partner_id': False, 'debit': 0.0, 'credit': 120.0,
            }),
        ]
        with self.assertRaises(UserError):
            move._sage_build_journal_entry_lines('session')

    def test_compte_auxiliaire_only_on_collectif_line(self):
        """Odoo propage `partner_id` sur toutes les lignes d'une facture (pas seulement la ligne
        client/fournisseur) -- `compteAuxiliaire` ne doit pourtant être envoyé que sur la ligne dont
        le compte est réellement "collectif" (recevable/payable), sinon Sage rejette l'import
        ("Le type de collectif Non du compte ... ne permet pas d'identifier le type du tiers").
        """
        self.partner.sage_client_code = '411TEST'
        sale_journal = self.env['account.journal'].search([
            ('type', '=', 'sale'), ('company_id', '=', self.company.id),
        ], limit=1)
        move = self.env['account.move'].create({
            'move_type': 'out_invoice', 'journal_id': sale_journal.id,
            'partner_id': self.partner.id, 'date': date(2027, 1, 15),
        })
        move.line_ids = [
            (0, 0, {
                'account_id': self.receivable_account.id, 'name': 'Ligne tiers',
                'partner_id': self.partner.id, 'debit': 120.0, 'credit': 0.0,
            }),
            (0, 0, {
                'account_id': self.income_account.id, 'name': 'Ligne produit',
                'partner_id': self.partner.id, 'debit': 0.0, 'credit': 120.0,
            }),
        ]
        operations = move._sage_build_journal_entry_lines('session')
        by_account = {op['compteGeneral']: op for op in operations}
        self.assertIn('compteAuxiliaire', by_account[self.receivable_account.code])
        self.assertEqual(by_account[self.receivable_account.code]['typeCompte'], 'X')
        self.assertNotIn('compteAuxiliaire', by_account[self.income_account.code])
        self.assertEqual(by_account[self.income_account.code]['typeCompte'], 'G')

    def test_mode_paiement_from_partner_preferred_payment_method(self):
        # `account.move.preferred_payment_method_line_id` already reads the right direction
        # (inbound for a customer invoice, outbound for a vendor invoice).
        inbound_method_line = self.env['account.payment.method.line'].create({
            'payment_method_id': self.env.ref('account.account_payment_method_manual_in').id,
            'journal_id': self.journal.id,
            'sage_mode_paiement': 'VIR',
        })
        self.partner.with_company(self.company).property_inbound_payment_method_line_id = inbound_method_line
        sale_journal = self.env['account.journal'].search([
            ('type', '=', 'sale'), ('company_id', '=', self.company.id),
        ], limit=1)
        move = self.env['account.move'].create({
            'move_type': 'out_invoice', 'journal_id': sale_journal.id,
            'partner_id': self.partner.id, 'date': date(2027, 1, 15),
        })
        move.line_ids = [
            (0, 0, {
                'account_id': self.receivable_account.id, 'name': 'Ligne tiers',
                'partner_id': self.partner.id, 'debit': 120.0, 'credit': 0.0,
            }),
            (0, 0, {
                'account_id': self.income_account.id, 'name': 'Ligne produit',
                'partner_id': False, 'debit': 0.0, 'credit': 120.0,
            }),
        ]
        operations = move._sage_build_journal_entry_lines('session')
        by_account = {op['compteGeneral']: op for op in operations}
        self.assertEqual(by_account[self.receivable_account.code]['modePaiement'], 'VIR')
        self.assertNotIn('modePaiement', by_account[self.income_account.code])

    def test_mode_paiement_omitted_without_sage_mapping(self):
        move = self._create_move(date(2027, 1, 15), with_lines=True)
        operations = move._sage_build_journal_entry_lines('session')
        for op in operations:
            self.assertNotIn('modePaiement', op)

    def test_profil_tva_on_ht_line_with_single_tax(self):
        # The net-amount profile (`sage_profil_tva_ht`, on `account.tax`).
        # `move_type: 'entry'` (like `_create_move`): an invoice (`in_invoice`) automatically
        # recomputes its tax lines when `tax_ids` is written, which conflicts with hand-built
        # lines -- a miscellaneous journal entry doesn't have that recompute.
        tax = self.env['account.tax'].create({
            'name': 'TVA test déductible', 'amount_type': 'percent', 'amount': 0.0,
            'type_tax_use': 'purchase', 'sage_profil_tva_ht': 'TDITN',
        })
        move = self.env['account.move'].create({
            'move_type': 'entry', 'journal_id': self.journal.id,
            'partner_id': self.partner.id, 'date': date(2027, 1, 15),
        })
        move.line_ids = [
            (0, 0, {
                'account_id': self.income_account.id, 'name': 'Ligne HT',
                'tax_ids': [(6, 0, [tax.id])], 'debit': 0.0, 'credit': 100.0,
            }),
            (0, 0, {
                'account_id': self.payable_account.id, 'name': 'Ligne tiers',
                'partner_id': self.partner.id, 'debit': 100.0, 'credit': 0.0,
            }),
        ]
        operations = move._sage_build_journal_entry_lines('session')
        ht_op = next(op for op in operations if op['compteGeneral'] == self.income_account.code)
        self.assertEqual(ht_op['profilTVA'], 'TDITN')

    def test_profil_tva_on_tax_line_via_repartition_line(self):
        # The profile of the VAT line itself (`sage_profil_tva`, on
        # `account.tax.repartition.line`) -- can differ from the net-amount profile (e.g.
        # self-assessed intra-community VAT, deductible != collected for the same tax).
        tax = self.env['account.tax'].create({
            'name': 'TVA test autoliquidée', 'amount_type': 'percent', 'amount': 20.0,
            'type_tax_use': 'purchase',
        })
        tax_repartition_line = tax.invoice_repartition_line_ids.filtered(
            lambda l: l.repartition_type == 'tax',
        )
        tax_repartition_line.sage_profil_tva = 'TCITN2'
        tva_account = self.env['account.account'].create({
            'code': 'SAGE445714', 'name': 'TVA collectée intracom (test)', 'account_type': 'liability_current',
        })
        move = self.env['account.move'].create({
            'move_type': 'entry', 'journal_id': self.journal.id,
            'partner_id': self.partner.id, 'date': date(2027, 1, 15),
        })
        move.line_ids = [
            (0, 0, {
                'account_id': tva_account.id, 'name': 'Ligne TVA collectée',
                'tax_repartition_line_id': tax_repartition_line.id, 'debit': 0.0, 'credit': 20.0,
            }),
            (0, 0, {
                'account_id': self.payable_account.id, 'name': 'Ligne tiers',
                'partner_id': self.partner.id, 'debit': 20.0, 'credit': 0.0,
            }),
        ]
        operations = move._sage_build_journal_entry_lines('session')
        tva_op = next(op for op in operations if op['compteGeneral'] == 'SAGE445714')
        self.assertEqual(tva_op['profilTVA'], 'TCITN2')

    def test_profil_tva_omitted_and_logged_when_multiple_taxes(self):
        tax1 = self.env['account.tax'].create({
            'name': 'TVA test 1', 'amount_type': 'percent', 'amount': 0.0,
            'type_tax_use': 'purchase', 'sage_profil_tva_ht': 'TDITN',
        })
        tax2 = self.env['account.tax'].create({
            'name': 'TVA test 2', 'amount_type': 'percent', 'amount': 0.0,
            'type_tax_use': 'purchase', 'sage_profil_tva_ht': 'AUTRE',
        })
        move = self.env['account.move'].create({
            'move_type': 'entry', 'journal_id': self.journal.id,
            'partner_id': self.partner.id, 'date': date(2027, 1, 15),
        })
        move.line_ids = [
            (0, 0, {
                'account_id': self.income_account.id, 'name': 'Ligne HT',
                'tax_ids': [(6, 0, [tax1.id, tax2.id])], 'debit': 0.0, 'credit': 100.0,
            }),
            (0, 0, {
                'account_id': self.payable_account.id, 'name': 'Ligne tiers',
                'partner_id': self.partner.id, 'debit': 100.0, 'credit': 0.0,
            }),
        ]
        with self.assertLogs('odoo.addons.sage_connector.models.account_move', level='WARNING') as log_ctx:
            operations = move._sage_build_journal_entry_lines('session')
        ht_op = next(op for op in operations if op['compteGeneral'] == self.income_account.code)
        self.assertNotIn('profilTVA', ht_op)
        self.assertTrue(any('profilTVA omitted' in m for m in log_ctx.output))

    def test_journal_entry_lines_empty_without_lines(self):
        move = self._create_move(date(2027, 1, 15), with_lines=False)
        self.assertEqual(move._sage_build_journal_entry_lines('session'), [])

    def test_libelle_ecriture_truncated_to_sage_limit(self):
        long_name = 'X' * 200
        move = self._create_move(date(2027, 1, 15))
        move.line_ids = [
            (0, 0, {
                'account_id': self.receivable_account.id, 'name': long_name,
                'partner_id': self.partner.id, 'debit': 120.0, 'credit': 0.0,
            }),
            (0, 0, {
                'account_id': self.income_account.id, 'name': 'Ligne produit',
                'partner_id': False, 'debit': 0.0, 'credit': 120.0,
            }),
        ]
        operations = move._sage_build_journal_entry_lines('session')
        receivable_op = next(op for op in operations if op['compteGeneral'] == self.receivable_account.code)
        self.assertEqual(len(receivable_op['libelleEcriture']), account_move_module.SAGE_LIBELLE_MAX_LENGTH)

    def test_document_type_fc_for_regular_client(self):
        sale_journal = self.env['account.journal'].search([
            ('type', '=', 'sale'), ('company_id', '=', self.company.id),
        ], limit=1)
        move = self.env['account.move'].create({
            'move_type': 'out_invoice', 'journal_id': sale_journal.id,
            'partner_id': self.partner.id, 'date': date(2027, 1, 15),
        })
        self.assertEqual(move._sage_document_type(), 'FC')

    def test_document_type_fci_for_intragroup_client(self):
        # Deliberately no real res.company created here: it triggers an unrelated cascade of
        # recomputes (customer_book_goal/project_accounting), fragile in this test environment --
        # the predicate under test is mocked directly instead (simple search, low risk) to
        # isolate `_sage_document_type()`.
        sale_journal = self.env['account.journal'].search([
            ('type', '=', 'sale'), ('company_id', '=', self.company.id),
        ], limit=1)
        move = self.env['account.move'].create({
            'move_type': 'out_invoice', 'journal_id': sale_journal.id,
            'partner_id': self.partner.id, 'date': date(2027, 1, 15),
        })
        with patch.object(account_move_module.AccountMove, '_sage_is_intragroup_partner', return_value=True):
            self.assertEqual(move._sage_document_type(), 'FCI')

    def test_document_type_ff_for_regular_vendor(self):
        purchase_journal = self.env['account.journal'].search([
            ('type', '=', 'purchase'), ('company_id', '=', self.company.id),
        ], limit=1)
        move = self.env['account.move'].create({
            'move_type': 'in_invoice', 'journal_id': purchase_journal.id,
            'partner_id': self.partner.id, 'date': date(2027, 1, 15),
        })
        self.assertEqual(move._sage_document_type(), 'FF')

    def test_document_type_ffi_for_intragroup_vendor(self):
        purchase_journal = self.env['account.journal'].search([
            ('type', '=', 'purchase'), ('company_id', '=', self.company.id),
        ], limit=1)
        move = self.env['account.move'].create({
            'move_type': 'in_invoice', 'journal_id': purchase_journal.id,
            'partner_id': self.partner.id, 'date': date(2027, 1, 15),
        })
        with patch.object(account_move_module.AccountMove, '_sage_is_intragroup_partner', return_value=True):
            self.assertEqual(move._sage_document_type(), 'FFI')

    def test_document_type_af_for_vendor_refund_even_if_intragroup(self):
        purchase_journal = self.env['account.journal'].search([
            ('type', '=', 'purchase'), ('company_id', '=', self.company.id),
        ], limit=1)
        move = self.env['account.move'].create({
            'move_type': 'in_refund', 'journal_id': purchase_journal.id,
            'partner_id': self.partner.id, 'date': date(2027, 1, 15),
        })
        with patch.object(account_move_module.AccountMove, '_sage_is_intragroup_partner', return_value=True):
            self.assertEqual(move._sage_document_type(), 'AF')

    # ------------------------------------------------------------------
    # Sending
    # ------------------------------------------------------------------

    def test_process_pending_batch_marks_matched_piece_as_sent(self):
        move = self._create_move(date(2027, 1, 15), with_lines=True, post=True)
        self.assertEqual(move.sage_sync_status, 'to_send')
        fake_result = {
            '$resources': [
                {'$httpMethod': 'EXEC', '$messages': ["Enregistrement pièce n° %s" % move.name]},
            ],
        }
        with patch.object(account_move_module, 'SDataClient') as mocked_client_cls:
            mocked_client_cls.return_value.batch.return_value = fake_result
            self.env['account.move']._sage_process_pending_batch()
        move.invalidate_recordset()
        self.assertEqual(move.sage_sync_status, 'sent')

    def test_process_pending_batch_marks_sent_despite_sage_own_piece_number(self):
        # On this Sage dossier, the success message cites a number generated by Sage, not the
        # `numeroPiece` sent (confirmed in the sandbox) -- the piece must still be marked `sent`:
        # one `$batch` per piece now, the mere presence of a success message is enough, no need
        # to correlate by name.
        move = self._create_move(date(2027, 1, 15), with_lines=True, post=True)
        fake_result = {
            '$resources': [
                {'$httpMethod': 'EXEC', '$messages': ["Enregistrement pièce n° TSM-2026-11-VT-00005"]},
            ],
        }
        with patch.object(account_move_module, 'SDataClient') as mocked_client_cls:
            mocked_client_cls.return_value.batch.return_value = fake_result
            self.env['account.move']._sage_process_pending_batch()
        move.invalidate_recordset()
        self.assertEqual(move.sage_sync_status, 'sent')

    def test_process_pending_batch_one_rejected_piece_does_not_block_the_other(self):
        # One distinct `$batch` per piece: rejecting one no longer has any effect on the other,
        # each has its own call. The processing order of `_sage_process_pending_batch` isn't
        # guaranteed (default `search()` order, not necessarily the creation order) -- each call
        # is therefore identified by the `numeroPiece` it carries rather than assuming an order.
        move1 = self._create_move(date(2027, 1, 15), with_lines=True, post=True)
        move2 = self._create_move(date(2027, 1, 16), with_lines=True, post=True)
        rejected_result = {
            '$resources': [
                {'$httpMethod': 'EXEC', '$messages': [
                    "Erreur d'importation : lignes 1-:1",
                    "Le solde de la pièce %s doit être nul." % move1.name,
                ]},
            ],
        }
        sent_result = {
            '$resources': [
                {'$httpMethod': 'EXEC', '$messages': ["Enregistrement pièce n° TSM-2026-11-VT-00005"]},
            ],
        }

        def fake_batch(operations):
            numeros_piece = {op['numeroPiece'] for op in operations if 'numeroPiece' in op}
            return rejected_result if str(move1.id) in numeros_piece else sent_result

        # Deliberately not `self.assertRaises(...)`: Odoo's `TransactionCase` overrides it to
        # wrap the block in a savepoint that gets rolled back once the expected exception is
        # caught (so a test asserting "this raises" doesn't leave stray side effects) -- but that
        # would also roll back move2's legitimate, already-accepted send, which a real run
        # survives precisely because `_sage_send_one` commits it right away (a plain `except`
        # below has no such savepoint, matching how the exception actually reaches a real
        # caller).
        with patch.object(account_move_module, 'SDataClient') as mocked_client_cls:
            mocked_client_cls.return_value.batch.side_effect = fake_batch
            try:
                self.env['account.move']._sage_process_pending_batch()
                self.fail("expected a SageConnectorError")
            except SageConnectorError:
                pass
        move1.invalidate_recordset()
        move2.invalidate_recordset()
        self.assertEqual(move1.sage_sync_status, 'to_send')
        self.assertEqual(move2.sage_sync_status, 'sent')

    def test_process_pending_batch_raises_on_rejected_piece(self):
        # A rejection (duplicate numeroPiece, unbalanced piece...) used to only log a warning
        # and leave the piece `to_send` forever, indistinguishable from one simply not attempted
        # yet, with nobody ever alerted (cf. SPEC.md §0.2 point 5). It must now raise, so the
        # nightly cron fails and triggers the alert email -- same as a technical/network error.
        move = self._create_move(date(2027, 1, 15), with_lines=True, post=True)
        fake_result = {
            '$resources': [
                {'$httpMethod': 'EXEC', '$messages': [
                    "Erreur d'importation : lignes 1-:1",
                    "Le solde de la pièce %s doit être nul." % move.name,
                ]},
            ],
        }
        with patch.object(account_move_module, 'SDataClient') as mocked_client_cls:
            mocked_client_cls.return_value.batch.return_value = fake_result
            with self.assertRaises(SageConnectorError):
                self.env['account.move']._sage_process_pending_batch()
        move.invalidate_recordset()
        self.assertEqual(move.sage_sync_status, 'to_send')

    def test_apply_batch_result_replays_real_sandbox_responses(self):
        # Exact payloads captured from a live `test6.py` session against the real Sage sandbox
        # (2026-12-10/11) -- locks in that every one of these concrete cases is correctly
        # classified by `$messages` alone. The `result` field is included as captured (and
        # deliberately ignored by the implementation): SPEC.md §6.3.4's own official example
        # shows `result: 0` on a batch where one piece out of four is actually rejected, so it
        # cannot be used as a per-piece success signal (cf. SPEC.md §9.1).
        rejected_non_ventilable = {'$resources': [{
            '$httpStatus': 200, '$httpMethod': 'EXEC', 'result': 1, '$messages': [
                'Importation de la session "20261210164034"',
                "Erreur d'importation : lignes 1-:4",
                'Le compte "445713" n\'est pas ventilable.',
                'Traitement terminé.',
            ],
        }]}
        rejected_missing_vat_line = {'$resources': [{
            '$httpStatus': 200, '$httpMethod': 'EXEC', 'result': 1, '$messages': [
                'Importation de la session "20261210192108"',
                "Erreur d'importation : lignes 1-:4",
                "Il n'existe aucune écriture sur le compte de TVA 445412 dans la pièce "
                "TSM-2026-11-VT-00003 correspondante au profil CETN affecté à l'écriture 1070336 "
                "sur le compte 706000 (Référence : 26/11/FAC0001, Montant : 10 000,00 EUR EUR, "
                "Date : 08/11/2026).",
                'Traitement terminé.',
            ],
        }]}
        rejected_duplicate_reference = {'$resources': [{
            '$httpStatus': 200, '$httpMethod': 'EXEC', 'result': 1, '$messages': [
                'Importation de la session "20261211201024"',
                "Erreur d'importation : lignes 1-:4",
                'La référence pièce de la pièce TSM-2026-11-VT-00006 Prestation de conseil\n'
                'N° de fournisseur: ZFR1-0000108498\n(FI-AG-002) Architectur existe déjà.',
                'Traitement terminé.',
            ],
        }]}
        accepted = {'$resources': [{
            '$httpStatus': 200, '$httpMethod': 'EXEC', 'result': 0, '$messages': [
                'Importation de la session "20261210194518"',
                'Enregistrement pièce n° TSM-2026-11-VT-00005',
                'Traitement terminé.',
            ],
        }]}

        move = self._create_move(date(2027, 1, 15), with_lines=True, post=True)
        for fake_result in (rejected_non_ventilable, rejected_missing_vat_line, rejected_duplicate_reference):
            with self.assertRaises(SageConnectorError):
                move._sage_apply_batch_result(fake_result)
            self.assertEqual(move.sage_sync_status, 'to_send')

        move._sage_apply_batch_result(accepted)
        self.assertEqual(move.sage_sync_status, 'sent')

    def _create_invoice_move(self, move_type, partner):
        journal_type = 'sale' if move_type.startswith('out_') else 'purchase'
        journal = self.env['account.journal'].search([
            ('type', '=', journal_type), ('company_id', '=', self.company.id),
        ], limit=1)
        return self.env['account.move'].create({
            'move_type': move_type, 'journal_id': journal.id,
            'partner_id': partner.id, 'date': date(2027, 1, 15),
        })

    def test_apply_batch_result_silent_when_partner_code_unconfirmed(self):
        # Q1 2027 transition (cf. SPEC.md §0.2 point 13): a rejection is expected and left
        # silent (no exception at all, not even caught-and-logged) while the invoiced partner's
        # Sage code was only recorded locally, not yet confirmed by Sage.
        self.partner.write({'sage_client_code': '411TEST'})  # no validated date set
        move = self._create_invoice_move('out_invoice', self.partner)
        move.sage_sync_status = 'to_send'
        rejected_result = {
            '$resources': [{'$httpMethod': 'EXEC', '$messages': [
                "Erreur d'importation : lignes 1-:1",
                "Le tiers 411TEST n'existe pas.",
            ]}],
        }
        move._sage_apply_batch_result(rejected_result)  # must not raise
        self.assertEqual(move.sage_sync_status, 'to_send')

    def test_apply_batch_result_raises_when_partner_code_confirmed(self):
        # Same rejection, but the partner's code has actually been confirmed by Sage: this is a
        # genuine, unexpected rejection and must raise as usual.
        self.partner.write({
            'sage_client_code': '411TEST', 'sage_client_code_validated_date': date(2027, 1, 1),
        })
        move = self._create_invoice_move('out_invoice', self.partner)
        move.sage_sync_status = 'to_send'
        rejected_result = {
            '$resources': [{'$httpMethod': 'EXEC', '$messages': [
                "Erreur d'importation : lignes 1-:1",
                "Le solde de la pièce doit être nul.",
            ]}],
        }
        with self.assertRaises(SageConnectorError):
            move._sage_apply_batch_result(rejected_result)
        self.assertEqual(move.sage_sync_status, 'to_send')

    def test_apply_batch_result_raises_for_misc_entry_regardless_of_partner_code(self):
        # The guard only applies to pieces that actually carry a required partner code
        # (out/in invoice-like move types) -- a miscellaneous entry has none, so a rejection
        # must still raise normally.
        self.partner.write({'sage_client_code': '411TEST'})  # unconfirmed, but irrelevant here
        move = self._create_move(date(2027, 1, 15), with_lines=True, post=True)
        rejected_result = {
            '$resources': [{'$httpMethod': 'EXEC', '$messages': [
                "Erreur d'importation : lignes 1-:1",
                "Le solde de la pièce doit être nul.",
            ]}],
        }
        with self.assertRaises(SageConnectorError):
            move._sage_apply_batch_result(rejected_result)

    def test_process_pending_batch_does_not_raise_for_unconfirmed_partner_code(self):
        # End-to-end through the nightly cron: this specific, foreseeable rejection must not
        # make the cron job fail (no alert email for a known, transitional cause).
        self.partner.write({
            'sage_client_code': '411TEST',  # no validated date set
            'external_auxiliary_code': 'EXT-TEST',  # required by project_accounting to post
        })
        move = self._create_invoice_move('out_invoice', self.partner)
        move.line_ids = [
            (0, 0, {
                'account_id': self.receivable_account.id, 'name': 'Ligne tiers',
                'partner_id': self.partner.id, 'debit': 120.0, 'credit': 0.0,
            }),
            (0, 0, {
                'account_id': self.income_account.id, 'name': 'Ligne produit',
                'partner_id': self.partner.id, 'debit': 0.0, 'credit': 120.0,
            }),
        ]
        move.action_post()
        self.assertEqual(move.sage_sync_status, 'to_send')
        rejected_result = {
            '$resources': [{'$httpMethod': 'EXEC', '$messages': [
                "Erreur d'importation : lignes 1-:1", "Le tiers 411TEST n'existe pas.",
            ]}],
        }
        with patch.object(account_move_module, 'SDataClient') as mocked_client_cls:
            mocked_client_cls.return_value.batch.return_value = rejected_result
            self.env['account.move']._sage_process_pending_batch()  # must not raise
        move.invalidate_recordset()
        self.assertEqual(move.sage_sync_status, 'to_send')

    def test_action_post_swallows_rejected_piece_and_leaves_to_send(self):
        # Same rejection as above, but through action_post: a real-time validation must never
        # be blocked by it, unlike the nightly cron.
        move = self._create_move(date(2027, 1, 15), with_lines=True)
        fake_result = {
            '$resources': [
                {'$httpMethod': 'EXEC', '$messages': [
                    "Erreur d'importation : lignes 1-:1",
                    "Le solde de la pièce %s doit être nul." % move.name,
                ]},
            ],
        }
        with patch.object(account_move_module, 'SDataClient') as mocked_client_cls:
            mocked_client_cls.return_value.batch.return_value = fake_result
            move.action_post()  # must not raise
        self.assertEqual(move.sage_sync_status, 'to_send')

    def test_process_pending_batch_covers_every_configured_company(self):
        # The nightly cron used to only ever look at `self.env.company` (the cron user's own
        # default company) -- silently skipping every other company that has its own Sage
        # credentials configured, with nothing to signal it. It must now loop over every company
        # that has `sage_api_endpoint` set, not just one.
        company2 = self.env['res.company'].create({'name': 'Deuxième Société Sage Test'})
        self.env.user.write({'company_ids': [(4, company2.id)]})
        company2.write({
            'sage_api_endpoint': 'https://sage2.example.com',
            'sage_api_token': 'fake-token-2',
            'sage_etablissement_code': 'ETS2',
        })
        journal2 = self.env['account.journal'].create({
            'name': 'Journal Société 2', 'code': 'GEN2', 'type': 'general', 'company_id': company2.id,
            'sage_sync_date_start': date(2026, 12, 31), 'sage_journal_code': 'VTE',
        })
        receivable2 = self.env['account.account'].create({
            'code': 'SAGE41102', 'name': 'Clients (test société 2)',
            'account_type': 'asset_receivable', 'company_ids': [(6, 0, [company2.id])],
        })
        income2 = self.env['account.account'].create({
            'code': 'SAGE70602', 'name': 'Prestations (test société 2)',
            'account_type': 'income', 'company_ids': [(6, 0, [company2.id])],
        })
        move2 = self.env['account.move'].with_company(company2).create({
            'move_type': 'entry', 'journal_id': journal2.id, 'partner_id': self.partner.id,
            'date': date(2027, 1, 15),
            'line_ids': [
                (0, 0, {'account_id': receivable2.id, 'name': 'Ligne tiers', 'debit': 50.0, 'credit': 0.0}),
                (0, 0, {'account_id': income2.id, 'name': 'Ligne produit', 'debit': 0.0, 'credit': 50.0}),
            ],
        })
        move2.action_post()  # real send attempted against a fake endpoint, stays to_send
        self.assertEqual(move2.sage_sync_status, 'to_send')

        move1 = self._create_move(date(2027, 1, 15), with_lines=True, post=True)

        accepted_result = {
            '$resources': [{'$httpMethod': 'EXEC', '$messages': ["Enregistrement pièce n° TSM-2026-11-VT-00005"]}],
        }
        with patch.object(account_move_module, 'SDataClient') as mocked_client_cls:
            mocked_client_cls.return_value.batch.return_value = accepted_result
            self.env['account.move']._sage_process_pending_batch()
        move1.invalidate_recordset()
        move2.invalidate_recordset()
        self.assertEqual(move1.sage_sync_status, 'sent', "La société par défaut doit être traitée")
        self.assertEqual(move2.sage_sync_status, 'sent', "La deuxième société configurée doit aussi être traitée")

    def test_process_pending_batch_raises_on_api_errors(self):
        # Unlike `action_post`, the nightly catch-up cron must let errors raise: that's what
        # makes the cron job fail and triggers the generic cron-failure alert email, instead of
        # a persistent problem staying silently logged forever.
        move = self._create_move(date(2027, 1, 15), with_lines=True, post=True)
        with patch.object(account_move_module, 'SDataClient') as mocked_client_cls:
            mocked_client_cls.return_value.batch.side_effect = SageConnectorError("API unavailable")
            with self.assertRaises(SageConnectorError):
                self.env['account.move']._sage_process_pending_batch()
        move.invalidate_recordset()
        self.assertEqual(move.sage_sync_status, 'to_send')

    def test_action_post_swallows_send_errors_and_leaves_to_send(self):
        # Real-time send, right after validation: errors must never block the user who just
        # validated an invoice.
        move = self._create_move(date(2027, 1, 15), with_lines=True)
        with patch.object(account_move_module, 'SDataClient') as mocked_client_cls:
            mocked_client_cls.return_value.batch.side_effect = SageConnectorError("API unavailable")
            move.action_post()  # must not raise even though the send fails
        self.assertEqual(move.sage_sync_status, 'to_send')

    def test_process_pending_batch_sends_one_batch_per_piece(self):
        # Processing order isn't guaranteed (cf. test above) -- each call is matched back by the
        # `numeroPiece` it carries rather than assuming the order of calls.
        move1 = self._create_move(date(2027, 1, 15), with_lines=True, post=True)
        move2 = self._create_move(date(2027, 1, 16), with_lines=True, post=True)
        accepted_result = {
            '$resources': [{'$httpMethod': 'EXEC', '$messages': ["Enregistrement pièce n° TSM-2026-11-VT-00005"]}],
        }
        with patch.object(account_move_module, 'SDataClient') as mocked_client_cls:
            mocked_client_cls.return_value.batch.return_value = accepted_result
            self.env['account.move']._sage_process_pending_batch()
        self.assertEqual(
            mocked_client_cls.return_value.batch.call_count, 2,
            "One distinct `$batch` per piece, no more shared batch",
        )
        calls_by_piece = {}
        for call in mocked_client_cls.return_value.batch.call_args_list:
            operations = call.args[0]
            numeros_piece = {op['numeroPiece'] for op in operations if 'numeroPiece' in op}
            self.assertEqual(len(numeros_piece), 1, "Un seul numeroPiece par appel, jamais mélangé")
            calls_by_piece[numeros_piece.pop()] = operations

        for move in (move1, move2):
            operations = calls_by_piece[str(move.id)]
            session_ops = [op for op in operations if op.get('$url') == 'cptimport/tsessionimport']
            exec_ops = [op for op in operations if op.get('$httpMethod') == 'EXEC']
            line_ops = [op for op in operations if op.get('$url') == 'cptimport/timportecritures']
            self.assertEqual(len(session_ops), 1)
            self.assertEqual(len(exec_ops), 1)
            self.assertEqual(len(line_ops), 2, "2 lignes pour ce move, aucune d'un autre move")
            self.assertTrue(
                session_ops[0]['Caption'].startswith(move.name),
                "Caption de session préfixée par le numéro de pièce (demandé explicitement)",
            )
            move.invalidate_recordset()
            self.assertEqual(move.sage_session_caption, session_ops[0]['Caption'])

    def test_sage_session_caption_recorded_even_when_rejected(self):
        # The session caption must still be findable after the fact even when the send itself
        # fails or is rejected -- that's the whole point of recording it (cf. SPEC.md §0.2 point
        # 13), not just for a successful send.
        move = self._create_move(date(2027, 1, 15), with_lines=True, post=True)
        rejected_result = {
            '$resources': [{'$httpMethod': 'EXEC', '$messages': [
                "Erreur d'importation : lignes 1-:1", "Le solde de la pièce doit être nul.",
            ]}],
        }
        captured = {}

        def fake_batch(operations):
            captured['caption'] = operations[0]['Caption']
            return rejected_result
        # Deliberately not `self.assertRaises(...)`: Odoo's `TransactionCase` override wraps it
        # in a savepoint rolled back on the expected exception, which would also undo the
        # caption write -- `_can_commit()` returns False in tests, so nothing really commits it
        # first (cf. the equivalent note on `test_process_pending_batch_one_rejected_piece_does_not_block_the_other`).
        with patch.object(account_move_module, 'SDataClient') as mocked_client_cls:
            mocked_client_cls.return_value.batch.side_effect = fake_batch
            try:
                self.env['account.move']._sage_process_pending_batch()
                self.fail("expected a SageConnectorError")
            except SageConnectorError:
                pass
        move.invalidate_recordset()
        self.assertEqual(move.sage_session_caption, captured['caption'])
        self.assertEqual(move.sage_sync_status, 'to_send')

    # ------------------------------------------------------------------
    # Deletion
    # ------------------------------------------------------------------

    def test_unlink_blocked_once_sent(self):
        move = self._create_move(date(2027, 1, 15))
        move.sage_sync_status = 'sent'
        with self.assertRaises(Exception):
            move.unlink()

    def test_unlink_allowed_before_send(self):
        move = self._create_move(date(2027, 1, 15))
        move_id = move.id
        move.unlink()
        self.assertFalse(self.env['account.move'].browse(move_id).exists())

    def test_move_line_unlink_blocked_once_sent(self):
        move = self._create_move(date(2027, 1, 15), with_lines=True)
        move.sage_sync_status = 'sent'
        with self.assertRaises(Exception):
            move.line_ids[0].unlink()

    def test_button_draft_blocked_once_sent(self):
        move = self._create_move(date(2027, 1, 15), with_lines=True, post=True)
        move.sage_sync_status = 'sent'
        with self.assertRaises(UserError):
            move.button_draft()

    def test_button_draft_allowed_while_to_send(self):
        move = self._create_move(date(2027, 1, 15), with_lines=True, post=True)
        self.assertEqual(move.sage_sync_status, 'to_send')
        move.button_draft()
        self.assertEqual(move.state, 'draft')

    def test_button_cancel_blocked_once_sent(self):
        # button_cancel() resets a posted move to draft first (core account_move.py), so it
        # goes through our button_draft() override and is blocked the same way.
        move = self._create_move(date(2027, 1, 15), with_lines=True, post=True)
        move.sage_sync_status = 'sent'
        with self.assertRaises(UserError):
            move.button_cancel()

    # ------------------------------------------------------------------
    # Protecting Sage codes on an already-invoiced third party
    # ------------------------------------------------------------------

    def test_sage_codes_are_in_protected_field_list(self):
        self.assertIn('sage_client_code', PROTECTED_FIELD_LIST)
        self.assertIn('sage_vendor_code', PROTECTED_FIELD_LIST)

    def test_sage_code_write_blocked_for_non_adv_on_protected_partner(self):
        company_partner = self.env['res.partner'].create({'name': 'Société Protégée', 'is_company': True})
        self._create_move(date(2027, 1, 1))  # un move référençant self.partner, pas celui-ci
        self.env['account.move'].create({
            'move_type': 'entry', 'journal_id': self.journal.id,
            'partner_id': company_partner.id, 'date': date(2027, 1, 1),
        })
        self.assertTrue(company_partner._precompute_protected())

        non_adv_user = self.env['res.users'].create({
            'name': 'Non ADV', 'login': 'non_adv_sage_test',
            'groups_id': [(6, 0, [self.env.ref('base.group_user').id])],
        })
        with self.assertRaises(Exception):
            company_partner.with_user(non_adv_user).write({'sage_client_code': '411PROTEGE'})

    def test_search_cascade_auto_fills_code_from_siret_match(self):
        partner = self.env['res.partner'].create({'name': 'Tiers Sage Test', 'siret': '51327262500049'})
        fake_client = type('FakeClient', (), {
            'get_all_pages': lambda self, entity, params=None: (
                [{'Caption': '411TOTAL'}] if 'TClient' in entity else []
            ),
        })()
        with patch.object(res_partner_module, 'SDataClient', return_value=fake_client):
            partner._sage_search_cascade_auto()
        self.assertEqual(partner.sage_client_code, '411TOTAL')
        self.assertFalse(partner.sage_vendor_code)
        self.assertEqual(partner.sage_client_code_validated_date, fields.Date.today())

    def test_search_cascade_auto_falls_back_to_siren_when_siret_finds_nothing(self):
        partner = self.env['res.partner'].create({
            'name': 'Tiers Sage Test', 'siret': '51327262500049', 'siren': '513272625',
        })
        captured_wheres = []

        def fake_get_all_pages(self, entity, params=None):
            captured_wheres.append(params['where'])
            if 'noSiren' in params['where'] and 'TClient' in entity:
                return [{'Caption': '411SIREN'}]
            return []
        fake_client = type('FakeClient', (), {'get_all_pages': fake_get_all_pages})()
        with patch.object(res_partner_module, 'SDataClient', return_value=fake_client):
            partner._sage_search_cascade_auto()
        self.assertEqual(partner.sage_client_code, '411SIREN')
        self.assertTrue(any('codeSIRET' in w for w in captured_wheres))
        self.assertTrue(any('noSiren' in w for w in captured_wheres))

    def test_search_by_name_uses_raison_sociale_for_company(self):
        partner = self.env['res.partner'].create({'name': 'Tiers Sage Test Raison Sociale', 'is_company': True})
        captured = {}

        def fake_get_all_pages(self, entity, params=None):
            captured['where'] = params['where']
            return []
        fake_client = type('FakeClient', (), {'get_all_pages': fake_get_all_pages})()
        partner._sage_search_by_name(fake_client, res_partner_module.SAGE_ENTITY_PARTNER_CLIENT)
        self.assertEqual(captured['where'], "tiers.raisonSociale eq 'Tiers Sage Test Raison Sociale'")

    def test_write_never_pushes_to_sage(self):
        partner = self.env['res.partner'].create({'name': 'Tiers Sage Test'})
        partner.write({'sage_client_code': '411TOTAL'})
        with patch.object(res_partner_module, 'SDataClient') as mocked_client_cls:
            partner.write({'city': 'Lyon', 'name': 'Tiers Sage Test Renommé'})
        mocked_client_cls.assert_not_called()

    def test_write_clears_validated_date_when_code_written_without_it(self):
        # A code written outside the official confirmation paths (a manual edit, or any future
        # path) is -- by construction -- not confirmed by Sage: the validated date must be
        # cleared, never describing a different code than the one actually on the record.
        partner = self.env['res.partner'].create({
            'name': 'Tiers Sage Test', 'sage_client_code': '411ANCIEN',
            'sage_client_code_validated_date': date(2027, 1, 10),
        })
        self.assertEqual(partner.sage_client_code_validated_date, date(2027, 1, 10))
        partner.write({'sage_client_code': '411NOUVEAU'})
        self.assertEqual(partner.sage_client_code, '411NOUVEAU')
        self.assertFalse(partner.sage_client_code_validated_date)

    def test_write_keeps_validated_date_when_set_in_the_same_call(self):
        partner = self.env['res.partner'].create({'name': 'Tiers Sage Test'})
        partner.write({'sage_client_code': '411TOTAL', 'sage_client_code_validated_date': date(2027, 1, 10)})
        self.assertEqual(partner.sage_client_code_validated_date, date(2027, 1, 10))

    def test_build_payload_includes_siret_siren_vat_when_filled(self):
        partner = self.env['res.partner'].create({
            'name': 'Tiers Sage Test', 'siret': '51327262500049', 'siren': '513272625',
            'vat': 'FR20513272625',
        })
        payload = partner._sage_build_payload()
        self.assertEqual(payload['codeSIRET'], '51327262500049')
        self.assertEqual(payload['noSiren'], '513272625')
        self.assertEqual(payload['numeroTVACEE'], 'FR20513272625')

    def test_build_payload_maps_street2_and_street3(self):
        partner = self.env['res.partner'].create({
            'name': 'Tiers Sage Test', 'street': '12 rue du Test', 'street2': 'Bâtiment B',
            'street3': 'Cedex 3',
        })
        payload = partner._sage_build_payload()
        adresse = payload['sitesList'][0]['adresse']
        self.assertEqual(adresse['nomRueVoie'], '12 rue du Test')
        self.assertEqual(adresse['complementAdresse'], 'Bâtiment B')
        self.assertEqual(adresse['indicationDistribution'], 'Cedex 3')

    def test_build_payload_omits_siret_siren_vat_when_empty(self):
        partner = self.env['res.partner'].create({'name': 'Tiers Sage Test'})
        payload = partner._sage_build_payload()
        self.assertNotIn('codeSIRET', payload)
        self.assertNotIn('noSiren', payload)
        self.assertNotIn('numeroTVACEE', payload)

    def test_create_role_sends_siret_siren_vat_in_batch_operation(self):
        partner = self.env['res.partner'].create({
            'name': 'Tiers Sage Test', 'siret': '51327262500049', 'siren': '513272625',
            'vat': 'FR20513272625',
        })
        captured = {}

        def fake_batch(self, operations):
            captured['operations'] = operations
            return {}
        fake_client = type('FakeClient', (), {
            'batch': fake_batch,
            'get_all_pages': lambda self, entity, params=None: [{'Caption': '411TOTAL'}],
        })()
        with patch.object(res_partner_module, 'SDataClient', return_value=fake_client):
            partner._sage_create_role('client', code='411TOTAL')
        create_op = captured['operations'][0]
        self.assertEqual(create_op['codeSIRET'], '51327262500049')
        self.assertEqual(create_op['noSiren'], '513272625')
        self.assertEqual(create_op['numeroTVACEE'], 'FR20513272625')

    def test_create_role_rereads_actual_caption(self):
        partner = self.env['res.partner'].create({'name': 'Tiers Sage Test'})
        fake_client = type('FakeClient', (), {
            'batch': lambda self, operations: {},
            'get_all_pages': lambda self, entity, params=None: [{'Caption': '411TOTAL-REPREFIXE'}],
        })()
        with patch.object(res_partner_module, 'SDataClient', return_value=fake_client):
            code = partner._sage_create_role('client', code='411TOTAL')
        self.assertEqual(code, '411TOTAL-REPREFIXE')
        self.assertEqual(partner.sage_client_code, '411TOTAL-REPREFIXE')
        # Not currently called by the wizard (cf. SPEC.md §0.2 point 13), but kept ready for
        # when it's reactivated: a real Sage-confirmed creation must set the validated date too.
        self.assertEqual(partner.sage_client_code_validated_date, fields.Date.today())

    def test_create_role_explains_unshared_tiers_on_duplicate_code(self):
        partner = self.env['res.partner'].create({'name': 'Tiers Sage Test'})

        def raise_duplicate(self, operations):
            raise SageConnectorError(
                'Sage API error 400 on POST .../$batch: [{"message": '
                '"Impossible de créer le tiers \\"401TOTAL\\". Un tiers possédant le même code '
                'existe déjà."}]'
            )
        fake_client = type('FakeClient', (), {'batch': raise_duplicate})()
        with patch.object(res_partner_module, 'SDataClient', return_value=fake_client):
            with self.assertRaises(UserError) as ctx:
                partner._sage_create_role('vendor', code='401TOTAL')
        # Real users of this dossier have `lang = fr_FR` (cf. i18n/fr.po) -- the message a user of
        # this instance actually sees is therefore in French, despite the English source text of
        # the raw message.
        self.assertIn('partagé', str(ctx.exception))
        self.assertFalse(partner.sage_vendor_code)

    def test_create_role_shows_generic_message_for_unrecognized_sage_errors(self):
        # Even a Sage diagnosis we don't recognize (or if the text changes one day) must surface
        # as a clean message for the user -- never the raw technical trace.
        partner = self.env['res.partner'].create({'name': 'Tiers Sage Test'})

        def raise_other(self, operations):
            raise SageConnectorError('Sage API error 400 on POST .../$batch: autre diagnostic')
        fake_client = type('FakeClient', (), {'batch': raise_other})()
        with patch.object(res_partner_module, 'SDataClient', return_value=fake_client):
            with self.assertRaises(UserError) as ctx:
                partner._sage_create_role('vendor', code='401TOTAL')
        self.assertNotIsInstance(ctx.exception, SageConnectorError)
        self.assertIn('401TOTAL', str(ctx.exception))

    def test_resolve_client_notifies_when_already_resolved_and_confirmed(self):
        partner = self.env['res.partner'].create({
            'name': 'Tiers Sage Test', 'siret': '51327262500049', 'sage_client_code': '411TOTAL',
        })
        fake_client = type('FakeClient', (), {
            'get_all_pages': lambda self, entity, params=None: [{'Caption': '411TOTAL'}],
        })()
        with patch.object(res_partner_module, 'SDataClient', return_value=fake_client):
            result = partner.action_sage_resolve_client()
        self.assertEqual(result['params']['type'], 'success')
        self.assertEqual(partner.sage_client_code, '411TOTAL')

    def test_resolve_vendor_fills_silently_on_single_exact_match(self):
        partner = self.env['res.partner'].create({'name': 'Tiers Sage Test', 'siret': '51327262500049'})
        fake_client = type('FakeClient', (), {
            'get_all_pages': lambda self, entity, params=None: [{'Caption': '401TOTAL'}],
        })()
        with patch.object(res_partner_module, 'SDataClient', return_value=fake_client):
            result = partner.action_sage_resolve_vendor()
        self.assertEqual(result['params']['type'], 'success')
        self.assertEqual(partner.sage_vendor_code, '401TOTAL')
        self.assertEqual(partner.sage_vendor_code_validated_date, fields.Date.today())

    def test_resolve_client_warns_without_overwriting_on_mismatch(self):
        partner = self.env['res.partner'].create({
            'name': 'Tiers Sage Test', 'siret': '51327262500049', 'sage_client_code': '411DEJA',
        })
        fake_client = type('FakeClient', (), {
            'get_all_pages': lambda self, entity, params=None: [{'Caption': '411AUTRECODE'}],
        })()
        with patch.object(res_partner_module, 'SDataClient', return_value=fake_client):
            result = partner.action_sage_resolve_client()
        self.assertEqual(result['params']['type'], 'warning')
        self.assertEqual(partner.sage_client_code, '411DEJA')

    def test_resolve_client_opens_choose_wizard_on_ambiguous_match(self):
        partner = self.env['res.partner'].create({'name': 'Tiers Sage Test', 'is_company': True})
        fake_client = type('FakeClient', (), {
            'get_all_pages': lambda self, entity, params=None: (
                [{'Caption': '411A', 'raisonSociale': 'A'}, {'Caption': '411B', 'raisonSociale': 'B'}]
                if 'TClient' in entity else []
            ),
        })()
        with patch.object(res_partner_module, 'SDataClient', return_value=fake_client):
            action = partner.action_sage_resolve_client()
        self.assertEqual(action.get('res_model'), 'sage.partner.resolve.wizard')
        wizard = self.env['sage.partner.resolve.wizard'].browse(action['res_id'])
        self.assertEqual(wizard.mode, 'choose')
        self.assertEqual(len(wizard.candidate_ids), 2)
        self.assertFalse(partner.sage_client_code)

    def test_resolve_vendor_opens_create_wizard_when_nothing_found(self):
        partner = self.env['res.partner'].create({'name': 'Tiers Sage Test', 'is_company': True})
        fake_client = type('FakeClient', (), {
            'get_all_pages': lambda self, entity, params=None: [],
        })()
        with patch.object(res_partner_module, 'SDataClient', return_value=fake_client):
            action = partner.action_sage_resolve_vendor()
        wizard = self.env['sage.partner.resolve.wizard'].browse(action['res_id'])
        self.assertEqual(wizard.mode, 'create')
        self.assertFalse(wizard.candidate_ids)
        self.assertTrue(wizard.new_code)

    def test_wizard_validate_choose_writes_selected_code(self):
        partner = self.env['res.partner'].create({'name': 'Tiers Sage Test'})
        wizard = self.env['sage.partner.resolve.wizard'].create({
            'partner_id': partner.id, 'role': 'client', 'mode': 'choose',
            'candidate_ids': [(0, 0, {'code': '411EXISTANT', 'name': 'Tiers Sage Test'})],
        })
        wizard.selected_candidate_id = wizard.candidate_ids
        result = wizard.action_validate()
        self.assertEqual(partner.sage_client_code, '411EXISTANT')
        self.assertEqual(partner.sage_client_code_validated_date, fields.Date.today())
        self.assertEqual(result.get('type'), 'ir.actions.act_window_close')

    def test_wizard_validate_choose_requires_a_selection(self):
        partner = self.env['res.partner'].create({'name': 'Tiers Sage Test'})
        wizard = self.env['sage.partner.resolve.wizard'].create({
            'partner_id': partner.id, 'role': 'client', 'mode': 'choose',
            'candidate_ids': [(0, 0, {'code': '411EXISTANT', 'name': 'Tiers Sage Test'})],
        })
        with self.assertRaises(UserError):
            wizard.action_validate()

    def test_wizard_validate_create_records_code_locally_without_calling_sage(self):
        # Sage-side creation is temporarily disabled (Q1 2027 transition, cf. SPEC.md §0.2 point
        # 13): the wizard must only record the code locally, never call the Sage API, and must
        # NOT set the validated date (nothing was confirmed by Sage).
        partner = self.env['res.partner'].create({
            'name': 'Tiers Sage Test', 'siret': '51327262500049', 'siren': '513272625',
            'vat': 'FR20513272625',
        })
        wizard = self.env['sage.partner.resolve.wizard'].create({
            'partner_id': partner.id, 'role': 'vendor', 'mode': 'create', 'new_code': '401NOUVEAU',
        })
        with patch.object(res_partner_module, 'SDataClient') as mocked_client_cls:
            result = wizard.action_validate()
        mocked_client_cls.assert_not_called()
        self.assertEqual(partner.sage_vendor_code, '401NOUVEAU')
        self.assertFalse(partner.sage_vendor_code_validated_date)
        self.assertEqual(result.get('type'), 'ir.actions.act_window_close')

    def test_wizard_validate_create_requires_a_new_code(self):
        partner = self.env['res.partner'].create({
            'name': 'Tiers Sage Test', 'siret': '51327262500049', 'siren': '513272625',
            'vat': 'FR20513272625',
        })
        wizard = self.env['sage.partner.resolve.wizard'].create({
            'partner_id': partner.id, 'role': 'vendor', 'mode': 'create',
        })
        with patch.object(res_partner_module, 'SDataClient') as mocked_client_cls:
            with self.assertRaises(UserError):
                wizard.action_validate()
        mocked_client_cls.assert_not_called()

    def test_wizard_create_blocked_when_siret_siren_missing(self):
        partner = self.env['res.partner'].create({'name': 'Tiers Sage Test'})
        wizard = self.env['sage.partner.resolve.wizard'].create({
            'partner_id': partner.id, 'role': 'vendor', 'mode': 'create', 'new_code': '401NOUVEAU',
        })
        self.assertTrue(wizard.missing_required_label)
        self.assertIn('SIRET', wizard.missing_required_label)
        self.assertIn('SIREN', wizard.missing_required_label)
        with patch.object(res_partner_module, 'SDataClient') as mocked_client_cls:
            with self.assertRaises(UserError):
                wizard.action_validate()
        mocked_client_cls.assert_not_called()
        self.assertFalse(partner.sage_vendor_code)

    def test_wizard_create_allowed_without_vat_once_siret_siren_filled(self):
        partner = self.env['res.partner'].create({
            'name': 'Tiers Sage Test', 'siret': '51327262500049', 'siren': '513272625',
        })
        wizard = self.env['sage.partner.resolve.wizard'].create({
            'partner_id': partner.id, 'role': 'vendor', 'mode': 'create', 'new_code': '401NOUVEAU',
        })
        self.assertFalse(wizard.missing_required_label)

    def test_wizard_choose_mode_ignores_missing_siret_siren(self):
        partner = self.env['res.partner'].create({'name': 'Tiers Sage Test'})
        wizard = self.env['sage.partner.resolve.wizard'].create({
            'partner_id': partner.id, 'role': 'client', 'mode': 'choose',
            'candidate_ids': [(0, 0, {'code': '411EXISTANT', 'name': 'Tiers Sage Test'})],
        })
        self.assertFalse(wizard.missing_required_label)

    def test_wizard_validate_blocked_if_role_already_resolved(self):
        partner = self.env['res.partner'].create({'name': 'Tiers Sage Test', 'sage_client_code': '411DEJA'})
        wizard = self.env['sage.partner.resolve.wizard'].create({
            'partner_id': partner.id, 'role': 'client', 'mode': 'choose',
            'candidate_ids': [(0, 0, {'code': '411AUTRE', 'name': 'Tiers Sage Test'})],
        })
        wizard.selected_candidate_id = wizard.candidate_ids
        with self.assertRaises(UserError):
            wizard.action_validate()
        self.assertEqual(partner.sage_client_code, '411DEJA')

    def test_request_encodes_spaces_as_percent20_not_plus(self):
        self.company.write({
            'sage_api_endpoint': 'https://sage.example.com',
            'sage_api_token': 'fake-token',
            'sage_etablissement_code': 'ETS1',
        })
        client = SDataClient(self.env)
        fake_response = type('FakeResponse', (), {
            'ok': True, 'status_code': 200, 'content': b'{}', 'text': '{}', 'json': lambda self: {},
        })()
        with patch.object(type(client.session), 'request', return_value=fake_response) as mocked_request:
            client.get('gentiers/TClient', params={'where': "tiers.codeSIRET eq '123'"})
        called_url = mocked_request.call_args.args[1]
        self.assertIn('%20', called_url)
        self.assertNotIn('+', called_url)

    def test_batch_error_message_surfaces_diagnosis_not_truncated_text(self):
        self.company.write({
            'sage_api_endpoint': 'https://sage.example.com',
            'sage_api_token': 'fake-token',
            'sage_etablissement_code': 'ETS1',
        })
        client = SDataClient(self.env)
        # Reproduces the case observed in production: session + several successful lines (201),
        # followed by one failed line whose diagnosis is nested under its own "$" key (not
        # directly under "$diagnoses", nor any "$httpStatus" at all on this resource) -- all of it
        # well past 500 characters before reaching this failed line.
        padding = [{'$httpStatus': 201, '$httpMethod': 'POST', '$etag': 'X' * 60}] * 10
        failing_resource = {
            '$milliseconds': '6.6990',
            '$': {'$diagnoses': [{'severity': 'error', 'message': 'Le solde de la pièce doit être nul.'}]},
        }
        body = {'$resources': padding + [failing_resource]}
        fake_response = type('FakeResponse', (), {
            'ok': False, 'status_code': 400,
            'text': json.dumps(body),
        })()
        with patch.object(type(client.session), 'request', return_value=fake_response):
            with self.assertRaises(SageConnectorError) as ctx:
                client.batch([{'$httpMethod': 'POST'}])
        self.assertIn('Le solde de la pièce doit être nul.', str(ctx.exception))

    def test_batch_error_surfaces_diagnosis_nested_under_batch_key(self):
        self.company.write({
            'sage_api_endpoint': 'https://sage.example.com',
            'sage_api_token': 'fake-token',
            'sage_etablissement_code': 'ETS1',
        })
        client = SDataClient(self.env)
        # Reproduces a $batch rollback (every operation individually succeeded, but globally
        # cancelled): the diagnosis is nested under a dedicated "$batch" key, not under "$" nor
        # in a failed resource (all show 201/200).
        body = {
            '$resources': [
                {'$httpStatus': 201, '$httpMethod': 'POST'},
                {'$httpStatus': 200, '$httpMethod': 'EXEC'},
            ],
            '$batch': {
                '$httpStatus': 400, '$httpMessage': 'ROLLBACK',
                '$': {'$diagnoses': [{
                    'severity': 'error',
                    'message': 'Un tiers possédant le même code existe déjà.',
                }]},
            },
        }
        fake_response = type('FakeResponse', (), {
            'ok': False, 'status_code': 400,
            'text': json.dumps(body),
        })()
        with patch.object(type(client.session), 'request', return_value=fake_response):
            with self.assertRaises(SageConnectorError) as ctx:
                client.batch([{'$httpMethod': 'POST'}])
        self.assertIn('existe déjà', str(ctx.exception))

    def test_request_logs_a_copy_pasteable_curl_command_with_token_masked(self):
        self.company.write({
            'sage_api_endpoint': 'https://sage.example.com',
            'sage_api_token': 'SUPER-SECRET-TOKEN',
            'sage_etablissement_code': 'ETS1',
        })
        client = SDataClient(self.env)
        command = client._as_curl_command(
            'POST', 'https://sage.example.com/compta/server/sdata/ETS1/$batch', {'a': 1},
        )
        self.assertTrue(command.startswith("curl -X POST"))
        self.assertIn("-d '{\"a\": 1}'", command)
        self.assertNotIn('SUPER-SECRET-TOKEN', command)
        self.assertIn('SAGE_API_TOKEN', command)

    def test_sage_api_token_not_readable_by_non_system_user(self):
        # The token has no business being exposed to a regular accounting user -- only an
        # Administrator (base.group_system) can read or write it (cf. res_company.py).
        self.company.write({
            'sage_api_endpoint': 'https://sage.example.com',
            'sage_api_token': 'SUPER-SECRET-TOKEN',
            'sage_etablissement_code': 'ETS1',
        })
        accountant = self.env['res.users'].create({
            'name': 'Comptable Non Admin', 'login': 'accountant_sage_test',
            'groups_id': [(6, 0, [self.env.ref('account.group_account_user').id])],
        })
        with self.assertRaises(Exception):
            self.company.with_user(accountant).read(['sage_api_token'])

    def test_sage_client_still_works_for_non_system_user_via_sudo(self):
        # The field-level restriction above must not break the connector's own, legitimate
        # internal use: an ordinary accounting user (not a system Administrator) still needs to
        # be able to trigger a real-time send or a partner search, which both go through
        # `SDataClient(self.env)` under that user's own (restricted) environment.
        self.company.write({
            'sage_api_endpoint': 'https://sage.example.com',
            'sage_api_token': 'SUPER-SECRET-TOKEN',
            'sage_etablissement_code': 'ETS1',
        })
        accountant = self.env['res.users'].create({
            'name': 'Comptable Non Admin', 'login': 'accountant_sage_test_2',
            'groups_id': [(6, 0, [self.env.ref('account.group_account_user').id])],
        })
        client = SDataClient(self.env(user=accountant))
        self.assertEqual(client.token, 'SUPER-SECRET-TOKEN')
