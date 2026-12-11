from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class AccountJournal(models.Model):
    _inherit = 'account.journal'

    sage_sync_date_start = fields.Date(
        string="Sage - Sync from",
        help="Activates the export to Sage for this journal. Only pieces whose posting date is "
             "strictly later than this date are concerned. Empty = this journal is not synced "
             "with Sage.",
    )
    sage_sync_date_end = fields.Date(
        string="Sage - Sync until",
        help="Optional. If set, only pieces whose posting date is strictly earlier than this "
             "date remain concerned (used to close an export window, e.g. switching to another "
             "system). Empty = no upper bound.",
    )
    sage_journal_code = fields.Char(
        string="Sage - Journal code",
        help="Journal code expected by Sage (field 'codeJournal') -- do not assume it matches "
             "the Odoo journal code.",
    )
    sage_axe_analytique = fields.Char(
        string="Sage - Default analytic axis",
        help="Technical value required by Sage on every line on a class 6/7 account "
             "(axeAnalytique) -- unrelated to Odoo's own analytic accounting.",
    )
    sage_section_analytique = fields.Char(
        string="Sage - Default analytic section",
        help="Technical value required by Sage on every line on a class 6/7 account "
             "(sectionAnalytique) -- unrelated to Odoo's own analytic accounting.",
    )

    @api.constrains('sage_sync_date_start', 'sage_sync_date_end')
    def _check_sage_sync_dates(self):
        for journal in self:
            if not journal.sage_sync_date_end:
                continue
            if not journal.sage_sync_date_start:
                raise ValidationError(_(
                    "%(journal)s: a Sage sync end date cannot be set without a start date.",
                    journal=journal.display_name,
                ))
            if journal.sage_sync_date_end <= journal.sage_sync_date_start:
                raise ValidationError(_(
                    "%(journal)s: the Sage sync end date must be later than the start date.",
                    journal=journal.display_name,
                ))
