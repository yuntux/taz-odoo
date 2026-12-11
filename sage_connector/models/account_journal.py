from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class AccountJournal(models.Model):
    _inherit = 'account.journal'

    sage_sync_date_start = fields.Date(
        string="Sage - Synchroniser à partir du",
        help="Active l'export vers Sage pour ce journal. Seules les pièces dont la date de "
             "comptabilisation est strictement postérieure à cette date sont concernées. Vide = "
             "ce journal n'est pas synchronisé avec Sage.",
    )
    sage_sync_date_end = fields.Date(
        string="Sage - Synchroniser jusqu'au",
        help="Optionnel. Si renseignée, seules les pièces dont la date de comptabilisation est "
             "strictement antérieure à cette date restent concernées (pour clore une fenêtre de "
             "synchronisation, ex. bascule vers un autre système). Vide = pas de borne haute.",
    )
    sage_journal_code = fields.Char(
        string="Sage - Code journal",
        help="Code journal attendu par Sage (champ 'codeJournal') -- ne pas supposer qu'il "
             "correspond au code journal Odoo.",
    )
    sage_axe_analytique = fields.Char(
        string="Sage - Axe analytique par défaut",
        help="Valeur technique exigée par Sage sur toute ligne de classe 6/7 (axeAnalytique) -- "
             "sans rapport avec l'analytique Odoo, cf. SPEC.md §6.3.2.",
    )
    sage_section_analytique = fields.Char(
        string="Sage - Section analytique par défaut",
        help="Valeur technique exigée par Sage sur toute ligne de classe 6/7 (sectionAnalytique) "
             "-- sans rapport avec l'analytique Odoo, cf. SPEC.md §6.3.2.",
    )

    @api.constrains('sage_sync_date_start', 'sage_sync_date_end')
    def _check_sage_sync_dates(self):
        for journal in self:
            if not journal.sage_sync_date_end:
                continue
            if not journal.sage_sync_date_start:
                raise ValidationError(_(
                    "%(journal)s : impossible de renseigner une date de fin de synchronisation "
                    "Sage sans date de début.",
                    journal=journal.display_name,
                ))
            if journal.sage_sync_date_end <= journal.sage_sync_date_start:
                raise ValidationError(_(
                    "%(journal)s : la date de fin de synchronisation Sage doit être postérieure "
                    "à la date de début.",
                    journal=journal.display_name,
                ))
