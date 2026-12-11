========================
Sage FRP 1000 Connector
========================

.. contents::
   :local:

This module exports accounting entries from Odoo to Sage FRP 1000 (via the
SData/``$batch`` API) and resolves or creates the matching third parties
(customers/vendors) on Sage.

**What it does**

- When a customer or vendor invoice/credit note (or a miscellaneous journal
  entry) on an activated journal is validated, its journal items are sent to
  Sage as a new accounting piece, in a dedicated ``$batch`` call per piece.
- Before sending, the connector makes sure the partner already has a Sage
  code for the relevant role (client/vendor): it first tries an automatic
  cascade (SIRET, VAT number, company/person name), and only opens a manual
  resolution wizard (pick an existing Sage third party, or create a new one)
  when the automatic search can't decide on its own.
- A daily cron retries any piece that is still pending (``to_send``), to
  cover a case where a previous attempt failed (Sage unreachable, a
  malformed piece, etc.) without blocking the validation of other invoices.
- Once a piece has been sent, it can no longer be deleted from Odoo, nor can
  the connector try to update it on Sage: French accounting rules treat a
  posted entry as immutable, so correcting a mistake means reversing it
  (*contre-passation*) and posting a new, correct entry — which flows
  through the same export mechanism as any other entry.

**What it deliberately does not do**

- It never sends an entry update or deletion to Sage (see above).
- It never guesses a VAT regime or an account mapping on your behalf: the
  Odoo chart of accounts is expected to already use the same account codes
  Sage expects (``compteGeneral``).

See ``SPEC.md`` at the root of this module for the full functional
specification, the reasoning behind every design decision, and the open
questions still being tracked.

Configuration
=============

Four things need to be set up before the connector becomes active.

1. Company settings
--------------------

Go to **Accounting → Configuration → Settings**, section "Sage FRP 1000"
(or directly on the company record):

Sage API base URL
    Base URL of the Sage API, e.g.
    ``https://mc2i-compta-prd.em.cloud-by-sage.fr``.
Sage API token
    The Bearer token used to authenticate.
Sage establishment code
    Sage's accounting establishment code (e.g. ``"ETS1-S01"``). Also used
    as the URL segment for every Sage API call.

2. Journals
-----------

For every journal you want to export (one journal at a time), open it and
fill in the "Sage FRP 1000" tab:

Sage - Synchroniser à partir du
    **This is what actually activates the export** for this journal —
    leave it empty and the journal is simply ignored. Only entries dated
    strictly after this date are sent. Pick a cut-over date (e.g. the day
    before you want exports to start).
Sage - Code journal
    The journal code expected by Sage (``codeJournal``) — don't assume it
    matches the Odoo journal code.
Sage - Synchroniser jusqu'au
    Optional: only set it if you need to close the export window later.
Sage - Axe/Section analytique
    **Required as soon as this journal can post a line on a class 6 or 7
    account** (otherwise building the piece fails loudly rather than
    sending an incomplete line) — this is a fixed technical value Sage
    requires, unrelated to Odoo's own analytic accounting.

Start with your **sales** journals only; purchase journals are fully
supported by the code, but the initial business need is customer invoices.

3. Payment methods and taxes (optional)
----------------------------------------

Two extra, optional mappings can be filled in if you need them:

- On a payment method line (journal's "Incoming/Outgoing Payments" tab):
  **Sage - Mode de règlement**, Sage's settlement mode code (e.g.
  ``"VIR"``, ``"LCR"``, ``"CHQ"``, ``"PREL"``).
- On a tax (**Advanced Options** tab) and/or on one of its distribution
  lines: **Sage - Profil de TVA**, the Sage VAT profile code that
  determines which VAT account Sage will post to.

Both are omitted from the piece if left blank — they are never required to
send a piece.

4. Historical invoices
-----------------------

Nothing to do in bulk: third-party resolution (SIRET/VAT search, then the
manual wizard if needed) happens on the fly, the first time each partner is
involved in a piece that falls in scope.

Usage
=====

Once configured, the connector works without any manual action: validating
an in-scope invoice queues it and triggers an export attempt right away. If
a partner is missing its Sage code, validation is blocked with a clear
message pointing to the contact's form, where an accounting user can use
the **Search/create on Sage** button.

A piece that could not be confirmed as accepted by Sage (rejected, or an
ambiguous response) stays visible as "to send" ("À envoyer") and is
retried by the daily cron — every status change is tracked on the piece's
chatter.

Known limitations
=================

- No update or deletion of an already-sent piece (see above) — use a
  reversal entry instead.
- No automatic reconciliation between Odoo's own analytic accounting and
  Sage's analytic axis/section.
- See ``SPEC.md`` §0 ("Suivi") for the complete, up-to-date list of open
  questions and technical TODOs.

Credits
=======

Author
------

* Aurélien Dumaine
