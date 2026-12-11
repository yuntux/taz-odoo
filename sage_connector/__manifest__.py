{
    'name': "sage_connector",

    'summary': """Export journal entries and sync third parties to Sage FRP 1000""",

    'description': """
Exports journal entries from activated journals to Sage FRP 1000 (SData API) when invoices/
credit notes are validated. Searches for and creates the matching third parties (SIRET, EU VAT
number, company/person name).
    """,

    'author': "Aurélien Dumaine",
    'website': "https://www.dumaine.me",
    'license': 'LGPL-3',

    'category': 'Accounting',
    'version': "18.0.1.0.0",

    'depends': ['account', 'l10n_fr_siret', 'taz-common', 'project_accounting'],

    'data': [
        'security/ir.model.access.csv',
        'data/ir_cron_data.xml',
        'views/res_config_settings_views.xml',
        'views/account_journal_views.xml',
        'views/account_move_views.xml',
        'views/account_tax_views.xml',
        'views/res_partner_views.xml',
        'wizards/sage_partner_resolve_wizard_views.xml',
    ],
}
