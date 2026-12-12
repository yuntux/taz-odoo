from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    sage_api_endpoint = fields.Char(
        string="Sage - API base URL",
        help="E.g.: https://my-company.em.cloud-by-sage.fr",
    )
    sage_api_token = fields.Char(
        string="Sage - Bearer token",
        help="May change on Sage's side (token rotation).",
        groups='base.group_system',
    )
    sage_etablissement_code = fields.Char(
        string="Sage - Establishment code",
        help="Value of the 'etablissement' field, required on every imported journal entry line "
             "(e.g. 'ETS1-S01' in the official documentation). Also used as the SData URL segment "
             "-- confirmed identical to the establishment on every establishment of this dossier.",
    )
