from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    sage_api_endpoint = fields.Char(
        string="Sage - URL de base de l'API",
        help="Ex: https://mc2i-compta-prd.em.cloud-by-sage.fr",
    )
    sage_api_token = fields.Char(
        string="Sage - Token Bearer",
        help="Peut être amené à changer côté Sage (rotation du token).",
    )
    sage_etablissement_code = fields.Char(
        string="Sage - Code établissement",
        help="Valeur du champ 'etablissement', obligatoire sur chaque ligne d'écriture importée "
             "(ex. observé dans la documentation officielle : 'ETS1-S01'). Sert aussi de segment "
             "d'URL SData (ex: '.../sdata/TSMN/...') -- confirmé identique à l'établissement sur "
             "tous les établissements de ce dossier (bac à sable, 2026-12-11).",
    )
