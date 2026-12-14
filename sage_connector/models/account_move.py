import logging
import re
import traceback
import uuid as uuid_module
from datetime import datetime, time
from zoneinfo import ZoneInfo

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .sage_client import (
    SAGE_ENTITY_JOURNAL_IMPORT_ENTRY,
    SAGE_ENTITY_JOURNAL_IMPORT_EXECUTE,
    SAGE_ENTITY_JOURNAL_IMPORT_SESSION,
    SDataClient,
    SageConnectorError,
)

_logger = logging.getLogger(__name__)

SAGE_JOURNAL_ENTRY_TYPE = "Brouillard"

# "VA" (customer credit note) remains an unconfirmed hypothesis (by symmetry with FC). On the
# vendor side, "FF" = vendor invoices, "AF" = vendor credit notes (Sage UI list) -- several other
# vendor types exist (FFM, FFS, FFTVA...) but their selection criterion isn't identified yet.
SAGE_DOCUMENT_TYPE_BY_MOVE_TYPE = {
    'out_invoice': 'FC',
    'out_refund': 'VA',
    'in_invoice': 'FF',
    'in_refund': 'AF',
    # Miscellaneous journal entry ("entry") -- the scope (`_sage_is_in_scope`) does cover this
    # type, but this mapping didn't have it, which sent a `typePiece: null` to Sage ("OD").
    'entry': 'OD',
}

# Intragroup pieces (the invoiced third party is itself a group company, identified by
# `res.company.partner_id`): a distinct document type. TODO: unconfirmed equivalent for an
# intragroup customer credit note, and for an intragroup vendor credit note (FFI, or AF like a
# regular vendor credit note? -- to be settled with Sage's support/integrator).
SAGE_INTRAGROUP_DOCUMENT_TYPE_BY_MOVE_TYPE = {
    'out_invoice': 'FCI',
    'in_invoice': 'FFI',
}

SAGE_PARTNER_CODE_FIELD_BY_MOVE_TYPE = {
    'out_invoice': 'sage_client_code',
    'out_refund': 'sage_client_code',
    'in_invoice': 'sage_vendor_code',
    'in_refund': 'sage_vendor_code',
}

_SAGE_SUCCESS_MESSAGE_RE = re.compile(r"Enregistrement pièce n°")

# General account prefixes (PCG class) requiring an analytic "A" line in addition to the
# general "G" line (confirmed in the sandbox) -- a technical value required by Sage, unrelated to
# Odoo's own analytic accounting. Extensible to class 2 (fixed assets) later, by simply adding
# '2' here.
SAGE_ANALYTIC_ACCOUNT_CLASS_PREFIXES = ('6', '7')

# Limit confirmed empirically in the sandbox (bisection): a `libelleEcriture` longer than 128
# characters makes the EXEC fail with a generic "(TranBatch) Erreur de transaction :1" message,
# unrelated to the actual content -- no limit documented officially.
SAGE_LIBELLE_MAX_LENGTH = 128

SAGE_TIMEZONE = ZoneInfo('Europe/Paris')


class AccountMove(models.Model):
    _inherit = 'account.move'

    sage_sync_status = fields.Selection([
        ('to_send', 'To send'),
        ('sent', 'Sent'),
        ('to_update', 'To update'),
    ], copy=False, readonly=True, tracking=True)
    sage_session_caption = fields.Char(
        string="Sage session", readonly=True, copy=False, tracking=True,
        help="Caption of the `cptimport/TSessionImport` session used for the last send attempt "
             "(cf. `_sage_send_one`) -- lets a session be found back on Sage's side, or in the "
             "server logs, without having to reconstruct it from the piece's name and timestamp.",
    )

    # ------------------------------------------------------------------
    # Scope
    # ------------------------------------------------------------------

    def _sage_is_in_scope(self):
        """Scope only depends on the journal and the date -- it covers every piece type
        (including a miscellaneous `entry`), not just invoices/credit notes. `move_type` only
        matters to know WHICH third-party code is required (cf. `_sage_ensure_partner_code`), not
        to decide whether the piece is concerned at all.
        """
        self.ensure_one()
        journal = self.journal_id
        if not journal.sage_sync_date_start:
            return False
        move_date = self.date
        if not move_date or move_date <= journal.sage_sync_date_start:
            return False
        if journal.sage_sync_date_end and move_date >= journal.sage_sync_date_end:
            return False
        return True

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def _sage_ensure_partner_code(self):
        """Blocking check: first tries the silent automatic search (exact criteria only) before
        blocking validation.
        """
        self.ensure_one()
        field_name = SAGE_PARTNER_CODE_FIELD_BY_MOVE_TYPE.get(self.move_type)
        if not field_name:
            return
        partner = self.partner_id
        if partner[field_name]:
            return
        blocked = partner._sage_search_cascade_auto()
        if partner[field_name]:
            return
        if blocked:
            # Sage did return a code, but the write to the record was refused (protected record
            # -- already invoiced -- and current user is not a sales admin, cf.
            # `project_accounting`). A "no code found" message would be misleading here.
            raise UserError(_(
                "A Sage code was found for %(partner)s but could not be saved because its record "
                "is protected (already invoiced): only an accounting user can save it. Ask them "
                "to open the record and use the \"Search / create on Sage\" button.",
                partner=partner.display_name,
            ))
        raise UserError(_(
            "No Sage code found for third party %(partner)s. Open its contact record and use the "
            "\"Search / create on Sage\" button before validating this piece.",
            partner=partner.display_name,
        ))

    def action_post(self):
        in_scope = self.filtered(lambda m: m._sage_is_in_scope())
        for move in in_scope:
            move._sage_ensure_partner_code()

        res = super().action_post()

        for move in in_scope:
            if not move.sage_sync_status:
                move.sage_sync_status = 'to_send'
            elif move.sage_sync_status == 'sent':
                move.sage_sync_status = 'to_update'
        # Real-time send, right after validation: errors are logged and swallowed here, they
        # must never block the user who just validated an invoice. Any piece that fails this way
        # stays `to_send` and will be retried by the nightly catch-up cron
        # (`_sage_process_pending_batch`), which -- unlike here -- lets the same errors raise, so
        # a persistent problem surfaces as a cron failure (and its alert email) instead of being
        # silently logged forever.
        for move in in_scope.filtered(lambda m: m.sage_sync_status == 'to_send'):
            try:
                move._sage_send_one()
            except Exception:
                _logger.warning("Sage connector: unable to send piece %s, remains to_send", move.name)
                _logger.warning(traceback.format_exc())
        return res

    # ------------------------------------------------------------------
    # Deletion / editing
    # ------------------------------------------------------------------

    def _sage_is_locked(self):
        """Piece already sent (or pending update) to Sage -- must no longer be deletable, nor
        resettable to draft (and therefore not editable either), neither directly nor through
        one of its lines (cf. `account.move.line.unlink`, which reuses this same predicate so
        the blocking rule isn't duplicated in two independent versions).
        """
        self.ensure_one()
        return self.sage_sync_status in ('sent', 'to_update')

    def unlink(self):
        blocked = self.filtered(lambda m: m._sage_is_locked())
        if blocked:
            raise UserError(_(
                "These pieces have already been sent to Sage and can no longer be deleted: "
                "%(names)s. They must be reversed instead of deleted.",
                names=", ".join(blocked.mapped('name')),
            ))
        return super().unlink()

    def button_draft(self):
        # Blocking this is what actually matters: it's the only standard path back to a state
        # where the lines become editable again, and therefore the only path that could ever
        # produce a `to_update` piece. With this blocked, `to_update` can no longer occur through
        # normal use -- it's kept only as a defensive fallback (cf. `action_post`) in case some
        # other, non-standard path ever bypasses this button.
        blocked = self.filtered(lambda m: m._sage_is_locked())
        if blocked:
            raise UserError(_(
                "These pieces have already been sent to Sage and can no longer be reset to "
                "draft: %(names)s. A posted journal entry is immutable once sent -- use the "
                "Reverse action to correct it instead.",
                names=", ".join(blocked.mapped('name')),
            ))
        return super().button_draft()

    # ------------------------------------------------------------------
    # Journal entry mapping
    # ------------------------------------------------------------------

    @api.model
    def _sage_intragroup_partner_ids(self):
        """Partners of every group company -- precomputed once for a whole batch (cf.
        `_sage_process_pending_batch`) instead of one SQL query per piece in
        `_sage_is_intragroup_partner`.
        """
        return set(self.env['res.company'].sudo().search([]).mapped('partner_id').ids)

    def _sage_is_intragroup_partner(self, intragroup_partner_ids=None):
        """Is the invoiced third party itself a group company (identified by
        `res.company.partner_id`)? Determines the FC/FCI document type.
        """
        self.ensure_one()
        if intragroup_partner_ids is None:
            intragroup_partner_ids = self._sage_intragroup_partner_ids()
        commercial_partner_id = self.partner_id.commercial_partner_id.id
        return (
            commercial_partner_id in intragroup_partner_ids
            and commercial_partner_id != self.company_id.partner_id.id
        )

    def _sage_document_type(self, intragroup_partner_ids=None):
        self.ensure_one()
        is_intragroup = (
            self.move_type in SAGE_INTRAGROUP_DOCUMENT_TYPE_BY_MOVE_TYPE
            and self._sage_is_intragroup_partner(intragroup_partner_ids)
        )
        if is_intragroup:
            return SAGE_INTRAGROUP_DOCUMENT_TYPE_BY_MOVE_TYPE[self.move_type]
        return SAGE_DOCUMENT_TYPE_BY_MOVE_TYPE.get(self.move_type)

    @staticmethod
    def _sage_datetime(value):
        """Sage expects a full ISO-8601 datetime, not a plain date -- format confirmed
        empirically on a working example. Midnight Paris time, with an explicit offset
        (`+01:00`/`+02:00` depending on the time of year) rather than a `Z` UTC suffix -- explicit
        requirement, consistent with the example the client's integrator provided.
        """
        if not value:
            return ''
        return datetime.combine(value, time.min, tzinfo=SAGE_TIMEZONE).isoformat()

    def _sage_build_journal_entry_lines(self, session_uuid, intragroup_partner_ids=None):
        """Builds the `$batch` operations (one per account.move.line with a nonzero balance) for
        this piece, ready to be inserted into its own `$batch` (one `$batch` per piece, no
        session shared across several pieces).
        """
        self.ensure_one()
        company = self.company_id
        common = {
            'codeJournal': self.journal_id.sage_journal_code,
            # The Odoo id (stable, never reused) rather than `self.name` (a sequence,
            # theoretically subject to being reset) -- explicit requirement, since `numeroPiece`
            # must be unique in the Sage database.
            'numeroPiece': str(self.id),
            'datePiece': self._sage_datetime(self.date),
            'dateEcheance': self._sage_datetime(self.invoice_date_due or self.date),
            'deviseEcriture': self.currency_id.name,
            'deviseTenueCompte': company.currency_id.name,
            'etablissement': company.sage_etablissement_code,
            'typeEcriture': SAGE_JOURNAL_ENTRY_TYPE,
            'typePiece': self._sage_document_type(intragroup_partner_ids),
            'urlScanPiece': "%s/odoo/account.move/%s" % (self.get_base_url(), self.id),
            # `LibellePiece`/`sInvoiceNumber`: the human-readable piece number (`self.name`), now
            # that `numeroPiece` carries the technical Odoo identifier instead.
            'LibellePiece': self.name,
            'sInvoiceNumber': self.name,
        }
        partner_code_field = SAGE_PARTNER_CODE_FIELD_BY_MOVE_TYPE.get(self.move_type)

        operations = []
        index = 0
        for line in self.line_ids.filtered('balance'):
            entry = dict(common)
            entry.update({
                'compteGeneral': line.account_id.code,
                'sens': 'D' if line.balance > 0 else 'C',
                'montant': abs(line.balance),
                'montantEnDevise': abs(line.balance),
                'libelleEcriture': (line.name or self.ref or self.name or '')[:SAGE_LIBELLE_MAX_LENGTH],
                # Odoo id of the line.
                'referenceExterne': str(line.id),
            })
            is_collectif_line = line.account_id.account_type in ('asset_receivable', 'liability_payable')
            entry['typeCompte'] = 'X' if is_collectif_line else 'G'
            if is_collectif_line:
                code = line.partner_id[partner_code_field] if line.partner_id and partner_code_field else False
                if code:
                    entry['compteAuxiliaire'] = code
                # `preferred_payment_method_line_id` already reads the right direction (inbound
                # for a customer invoice, outbound for a vendor invoice, cf. standard
                # `account.move`). Optional: omitted if the payment method has no Sage mapping
                # configured (`sage_mode_paiement`).
                mode_paiement = self.preferred_payment_method_line_id.sage_mode_paiement
                if mode_paiement:
                    entry['modePaiement'] = mode_paiement

            # `profilTVA`: this is how Sage derives the VAT account (class 4) associated with
            # this entry. Optional, omitted if nothing is configured or if the line is ambiguous.
            if line.tax_repartition_line_id:
                # VAT line generated by the tax engine -- the profile depends on the specific
                # distribution (deductible/collected can differ for the same tax, e.g.
                # self-assessed intra-community VAT).
                profil_tva = line.tax_repartition_line_id.sage_profil_tva
                if profil_tva:
                    entry['profilTVA'] = profil_tva
            elif len(line.tax_ids) == 1:
                # Net-amount line carrying a single tax -- unambiguous case.
                profil_tva = line.tax_ids.sage_profil_tva_ht
                if profil_tva:
                    entry['profilTVA'] = profil_tva
            elif len(line.tax_ids) > 1:
                # Several taxes on the same line: impossible to pick an unambiguous profile --
                # omitted, but logged explicitly rather than silently.
                _logger.warning(
                    "Sage connector: piece %s, line %s has %d taxes, profilTVA omitted "
                    "(ambiguous)", self.name, line.id, len(line.tax_ids),
                )
            entry.update({
                '$httpMethod': 'POST',
                '$url': SAGE_ENTITY_JOURNAL_IMPORT_ENTRY,
                '$uuid': 'line-%s' % index,
                'SessionImport': {'$uuid': session_uuid},
            })
            operations.append(entry)
            index += 1

            account_class = (line.account_id.code or '')[:1]
            if account_class in SAGE_ANALYTIC_ACCOUNT_CLASS_PREFIXES:
                axe = self.journal_id.sage_axe_analytique
                section = self.journal_id.sage_section_analytique
                if not axe or not section:
                    raise UserError(_(
                        "Journal %(journal)s has no default Sage analytic axis/section configured "
                        "(required for lines on a class %(classes)s account).",
                        journal=self.journal_id.display_name,
                        classes="/".join(SAGE_ANALYTIC_ACCOUNT_CLASS_PREFIXES),
                    ))
                # Never a collective account (class 6/7 != receivable/payable): `entry` therefore
                # never carries a `compteAuxiliaire` at this point, no need to exclude it here.
                analytic_entry = dict(entry)
                analytic_entry.update({
                    'typeCompte': 'A',
                    'axeAnalytique': axe,
                    'sectionAnalytique': section,
                    '$uuid': 'line-%s' % index,
                })
                operations.append(analytic_entry)
                index += 1
        return operations

    # ------------------------------------------------------------------
    # Sending
    # ------------------------------------------------------------------

    @api.model
    def _sage_process_pending_batch(self):
        """Nightly catch-up cron: picks up every piece still `to_send` (not just the ones
        validated today -- covers any piece whose real-time send, in `action_post`, previously
        failed), for **every** company that has its own Sage credentials configured
        (`res.company.sage_api_endpoint`) -- not just the cron's own default company. The Sage
        settings are per-company by design (`res.company.sage_api_endpoint`/`sage_api_token`/
        `sage_etablissement_code`), so a catch-up that only ever looked at `self.env.company`
        would silently leave every other configured company's backlog unprocessed forever, with
        nothing to signal it.

        Every pending piece is attempted even if an earlier one in this run failed: a single
        broken or rejected piece must not starve every sibling of its own attempt (cf.
        `_sage_apply_batch_result`, which now raises `SageConnectorError` -- not just logs a
        warning -- for a rejected piece too, not only for a technical/network error). But if
        anything failed, the accumulated errors are raised together once every company has been
        processed: that failure (unlike in `action_post`) is deliberately left to propagate,
        which fails this cron job and triggers the generic cron-failure alert email already in
        place, instead of a problem staying silently logged forever.

        `to_update` is deliberately excluded: no API method exists to update a journal entry
        already imported, and the very structure of the Sage database (TPIECE/TECRITURE only
        reference the import batch/session, never the originating staging line) rules out a
        `PUT` on that staging line having any effect after the fact. Correcting an already-sent
        piece goes through a reversing entry (a new piece), not through this mechanism -- stays
        visible as `to_update` to flag that a human must do that reversal.
        """
        companies = self.env['res.company'].search([('sage_api_endpoint', '!=', False)])
        errors = []
        for company in companies:
            moves = self.with_company(company).search([
                ('sage_sync_status', '=', 'to_send'), ('company_id', '=', company.id),
            ])
            for move in moves:
                try:
                    move._sage_send_one()
                except Exception as exc:
                    _logger.warning(
                        "Sage connector: piece %s (company %s) failed in the nightly catch-up "
                        "send: %s", move.name, company.display_name, exc,
                    )
                    errors.append("%s/%s: %s" % (company.display_name, move.name, exc))
        if errors:
            raise SageConnectorError(
                "%d piece(s) failed during the nightly Sage catch-up send: %s" % (
                    len(errors), "; ".join(errors),
                )
            )

    def _sage_send_one(self):
        """Sends a single piece in its own `$batch` -- no more session shared across several
        pieces: a malformed or rejected piece no longer affects the others, and a `$batch`
        response never concerns more than one piece (no need to correlate several pieces within
        the same `$messages` anymore).

        Raises on any failure (misconfigured company, malformed lines, unreachable API...) --
        callers decide what to do with that: `action_post` catches and logs it so a real-time
        validation is never blocked, `_sage_process_pending_batch` lets it propagate so the
        nightly cron run fails loudly instead of silently.
        """
        self.ensure_one()
        client = SDataClient(self.env)
        intragroup_partner_ids = self._sage_intragroup_partner_ids()
        session_uuid = 'session'
        now = datetime.now()
        # Prefixed by the piece number: makes it easy to match a Sage session back to its Odoo
        # piece without having to reopen the journal entry's detail.
        session_caption = "%s-%s%03d-%s" % (
            self.name, now.strftime('%Y%m%d%H%M%S'), now.microsecond // 1000, uuid_module.uuid4().hex,
        )
        # `CompteEquilibre` is never set (confirmed not required by a live test): the lines sent
        # are always balanced by construction, a balancing account would mask a mapping bug
        # instead of making it fail.
        session_operation = {
            '$httpMethod': 'POST',
            '$url': SAGE_ENTITY_JOURNAL_IMPORT_SESSION,
            '$uuid': session_uuid,
            'Caption': session_caption,
        }

        line_operations = self._sage_build_journal_entry_lines(session_uuid, intragroup_partner_ids)
        if not line_operations:
            return

        # Recorded (and committed) before the actual `$batch` call: so the attempted session can
        # still be found back (on Sage's side, or in the server logs) even if the send itself
        # fails or is rejected right after -- a later rollback (e.g. the nightly cron's
        # aggregated failure, cf. `_sage_process_pending_batch`) must not erase which session was
        # attempted.
        self.sage_session_caption = session_caption
        if self._can_commit():
            self.env.cr.commit()

        operations = [session_operation] + line_operations
        operations.append({
            '$': {'$transaction': ['commit']},
            '$httpMethod': 'EXEC',
            '$url': SAGE_ENTITY_JOURNAL_IMPORT_EXECUTE,
            '$uuid': 'processus',
            '$resource': {
                'codeSessionInf': session_caption,
                'codeSessionSup': session_caption,
                'importerExterne': True,
            },
        })

        result = client.batch(operations)

        # The EXEC operation above carries its own `$transaction: ['commit']` -- Sage has
        # therefore already applied it definitively at this point, regardless of the current
        # Odoo transaction. Commit the following `sage_sync_status` write (in
        # `_sage_apply_batch_result`) right away so that a later Odoo rollback (higher up in the
        # caller, e.g. `action_post`) can never "forget" an already irreversible send on Sage's
        # side and resend it on the next pass.
        self._sage_apply_batch_result(result)
        if self._can_commit():
            self.env.cr.commit()

    def _sage_apply_batch_result(self, result):
        """Reads the result: an `$httpStatus` 200 on the execution doesn't guarantee the piece
        was accepted -- an explicit signal is needed before marking it `sent`. The only reliable
        signal is the free-text message "Enregistrement pièce n° X" in `$messages` -- NOT the
        EXEC resource's numeric `result` field: the official wiki1000 example itself (cf.
        SPEC.md §6.3.4) shows `"result": 0` on a batch where one piece out of four was actually
        rejected ("Le solde de la pièce ... doit être nul"), so `result` reflects whether the
        EXEC call ran to completion, not whether any given piece was accepted -- it was tried as
        a primary signal and reverted once this counter-example was found.

        A single `$batch` per piece now: the response never concerns more than one piece, so
        there's no need to correlate several pieces within the same `$messages` anymore.

        Anything other than the confirmed success message -- a rejection, or a response that
        doesn't match the expected shape at all -- used to only log a warning here and leave the
        piece `to_send`, indistinguishable from a piece that simply hasn't been attempted yet,
        retried forever with nobody ever told (cf. SPEC.md §0.2 point 5). It now **raises**
        instead: the caller decides what to do with that, same as any other failure from
        `_sage_send_one` -- `action_post` still swallows it (a real-time validation must never
        block on this), but `_sage_process_pending_batch` lets it surface as a cron failure (and
        its alert email), which is the only thing that actually gets a human to look.

        Exception (cf. `_sage_partner_code_unconfirmed`, Q1 2027 transition, SPEC.md §0.2 point
        13): a rejection is expected and left silent (no raise) while this piece's partner code
        hasn't been confirmed by Sage yet -- Sage necessarily rejects a piece referencing a third
        party it doesn't have, and that's foreseeable here, not an incident to alert on.
        """
        self.ensure_one()
        resources = result.get('$resources', []) if isinstance(result, dict) else []
        exec_resource = next((r for r in resources if r.get('$httpMethod') == 'EXEC'), None)
        messages = (exec_resource or {}).get('$messages') or []

        if any(_SAGE_SUCCESS_MESSAGE_RE.search(message) for message in messages):
            self.sage_sync_status = 'sent'
            return

        if self._sage_partner_code_unconfirmed():
            _logger.info(
                "Sage connector: piece %s rejected while its partner's Sage code is not yet "
                "confirmed (expected during the Q1 2027 transition, cf. SPEC.md §0.2 point 13): "
                "%s", self.name, "; ".join(messages),
            )
            return

        diagnoses = SDataClient._sage_collect_diagnoses(result)
        detail = "; ".join(messages) or (str(diagnoses) if diagnoses else "empty/unexpected response")
        raise SageConnectorError(
            "Sage rejected piece %s, or its acceptance could not be confirmed: %s" % (self.name, detail)
        )

    def _sage_partner_code_unconfirmed(self):
        """True when this piece's partner code (cf. `SAGE_PARTNER_CODE_FIELD_BY_MOVE_TYPE`) is
        set but not yet confirmed by Sage (`res.partner.sage_*_code_validated_date` empty) --
        the Q1 2027 transition guard used by `_sage_apply_batch_result` (cf. SPEC.md §0.2 point
        13). `False` for a miscellaneous `entry` (no partner code field at all) or a piece
        without a partner.
        """
        self.ensure_one()
        field_name = SAGE_PARTNER_CODE_FIELD_BY_MOVE_TYPE.get(self.move_type)
        if not field_name or not self.partner_id:
            return False
        code = self.partner_id[field_name]
        if not code:
            return False
        date_field = self.partner_id._SAGE_CODE_VALIDATED_DATE_FIELD[field_name]
        return not self.partner_id[date_field]
