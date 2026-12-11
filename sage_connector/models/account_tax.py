from odoo import fields, models


class AccountTax(models.Model):
    _inherit = 'account.tax'

    sage_profil_tva_ht = fields.Char(
        string="Sage - Profil de TVA (HT)",
        help="Valeur du champ Sage 'profilTVA' envoyée sur la ligne HT (classe 6/7) portant cette "
             "taxe -- sans rapport avec l'analytique, c'est Sage qui en déduit le compte de TVA "
             "(classe 4) associé. Optionnel, omis si vide ou si plusieurs taxes s'appliquent à la "
             "même ligne (cf. SPEC.md §6.3.2).",
    )


class AccountTaxRepartitionLine(models.Model):
    _inherit = 'account.tax.repartition.line'

    sage_profil_tva = fields.Char(
        string="Sage - Profil de TVA",
        help="Valeur du champ Sage 'profilTVA' envoyée sur la ligne de TVA générée par cette "
             "répartition précise -- permet de distinguer déductible/collecté pour une même taxe "
             "(ex. TVA intracommunautaire autoliquidée). Optionnel (cf. SPEC.md §6.3.2).",
    )
