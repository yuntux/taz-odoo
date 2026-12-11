from odoo import fields, models


class AccountPaymentMethodLine(models.Model):
    _inherit = 'account.payment.method.line'

    sage_mode_paiement = fields.Char(
        string="Sage - Mode de règlement",
        help="Valeur du champ Sage 'modePaiement' (ex: 'VIR', 'LCR', 'CHQ', 'PREL') à envoyer sur "
             "la ligne collectif d'une pièce utilisant cette méthode de paiement. Optionnel -- "
             "si vide, 'modePaiement' n'est simplement pas envoyé (cf. SPEC.md §6.3.2).",
    )
