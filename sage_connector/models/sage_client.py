import json
import logging
import shlex
import time
from urllib.parse import quote, urlencode

import requests

from odoo import _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

# SData entities used by this connector. Each entity's path carries its own "dataset" (e.g.
# "gentiers/...", "cptimport/...") -- never prefix it with a dataset fixed elsewhere, the
# establishment code (SDataClient.etablissement_code) is the only segment common to every URL
# (confirmed identical to `etablissement` on every establishment).
SAGE_ENTITY_PARTNER = "gentiers/TTiers"
SAGE_ENTITY_PARTNER_CLIENT = "gentiers/TClient"
SAGE_ENTITY_PARTNER_VENDOR = "gentiers/TFournisseur"

SAGE_ENTITY_JOURNAL_IMPORT_SESSION = "cptimport/tsessionimport"
SAGE_ENTITY_JOURNAL_IMPORT_ENTRY = "cptimport/timportecritures"
SAGE_ENTITY_JOURNAL_IMPORT_EXECUTE = "cptimportmouvement/TProcessusPlanifImport/Executer"

DEFAULT_TIMEOUT = 30
MAX_RETRIES = 2
RETRY_BACKOFF_SECONDS = 5


class SageConnectorError(Exception):
    """Raised when a call to the Sage SData API fails (network, HTTP status, bad payload)."""


class SDataClient:
    """Minimal SData HTTP client for Sage FRP 1000.

    Authentication: static Bearer token, read fresh from the company record on every
    instantiation (it may be rotated on Sage's side at any time).
    """

    def __init__(self, env, company=None):
        self.env = env
        company = company or env.company
        # `sudo()`: `sage_api_token` is restricted to `base.group_system` (cf. `res_company.py`)
        # so it's never exposed through a regular read -- but this client is instantiated while
        # acting as whichever user is validating an invoice or searching for a partner, who is
        # legitimately allowed to trigger the connector without being a system administrator
        # themselves. Reading the three fields via `sudo()` here is the intended bypass for that
        # internal, legitimate use.
        company = company.sudo()
        self.base_url = company.sage_api_endpoint
        self.token = company.sage_api_token
        self.etablissement_code = company.sage_etablissement_code
        if not self.base_url or not self.token or not self.etablissement_code:
            raise UserError(_(
                "Sage connector inactive for company %(company)s: the API URL, the token or the "
                "establishment code are not all set (Accounting > Configuration > Sage FRP 1000).",
                company=company.display_name,
            ))
        self.session = requests.Session()
        self.session.headers.update({
            'Authorization': 'Bearer %s' % self.token,
            'Accept': 'application/json',
            'Content-Type': 'application/json',
        })

    def _url(self, entity):
        return "%s/compta/server/sdata/%s/%s" % (
            self.base_url.rstrip('/'), self.etablissement_code.strip('/'), entity,
        )

    def _as_curl_command(self, method, url, body):
        """Logs the call as a copy-pasteable `curl` command, ready to replay in a standalone
        script to reproduce/understand an error. The Bearer token is deliberately masked (never
        in clear text in a log file that could be copied elsewhere) -- replace it with the value
        of `res.company.sage_api_token` (Accounting > Configuration > Sage FRP 1000).
        """
        parts = ["curl -X %s %s" % (method, shlex.quote(url))]
        for key, value in self.session.headers.items():
            if key == 'Authorization':
                value = 'Bearer ***SAGE_API_TOKEN***'
            parts.append("  -H %s" % shlex.quote("%s: %s" % (key, value)))
        if body is not None:
            parts.append("  -d %s" % shlex.quote(json.dumps(body, ensure_ascii=False)))
        return " \\\n".join(parts)

    @staticmethod
    def _sage_collect_diagnoses(node):
        """Generic recursive walk of the JSON object looking for any `$diagnoses` key, at any
        depth. Replaces a hardcoded list of locations (root `$`, `$batch/$`, `$resources[]/$`)
        that twice turned out incomplete (undetected diagnosis, raw-text fallback used by luck)
        -- a generic walk also covers any future, unforeseen location.
        """
        found = []
        if isinstance(node, dict):
            diagnoses = node.get('$diagnoses')
            if diagnoses:
                found.extend(diagnoses)
            for value in node.values():
                found.extend(SDataClient._sage_collect_diagnoses(value))
        elif isinstance(node, list):
            for item in node:
                found.extend(SDataClient._sage_collect_diagnoses(item))
        return found

    @classmethod
    def _describe_error_body(cls, response):
        """Actionable summary of a Sage error: a plain `response.text[:500]` often gets cut before
        the `$diagnoses`/`$messages` that actually explains the rejection (observed in production
        on a `$batch` whose session and several lines had succeeded (`$httpStatus` 201) before the
        text got truncated right before the failed operation). We specifically look for
        diagnostics instead of blindly truncating.
        """
        try:
            data = json.loads(response.text)
        except ValueError:
            return response.text[:2000]

        diagnoses = cls._sage_collect_diagnoses(data)
        # A failed resource in a `$batch` can have no `$diagnoses` at all, just an `$httpStatus`
        # >= 400 -- in that case, include the resource itself (otherwise already covered by the
        # nested diagnosis) rather than blindly falling back to the truncated raw text.
        if isinstance(data, dict):
            for resource in data.get('$resources') or []:
                if not isinstance(resource, dict) or (resource.get('$httpStatus') or 0) < 400:
                    continue
                nested = resource.get('$') if isinstance(resource.get('$'), dict) else {}
                if not nested.get('$diagnoses'):
                    diagnoses.append(resource)

        if not diagnoses:
            return response.text[:2000]
        return json.dumps(diagnoses, ensure_ascii=False)[:2000]

    def _send(self, method, url, json=None):
        """Send loop shared by `_request` (first page / any simple call) and by `get_all_pages`'s
        pagination (subsequent pages) -- so both get the exact same error/retry handling instead
        of pagination reimplementing its own diverging version (observed: it silently masked a
        real HTTP error under a misleading "page limit reached" warning).

        Retry only on `GET` (idempotent): `POST`/`EXEC`/`PUT` (creating a third party, importing
        journal entries) are not -- a response lost after Sage already processed it must not be
        retried automatically, at the risk of creating a duplicate.
        """
        attempt = 0
        while True:
            attempt += 1
            _logger.info(self._as_curl_command(method, url, json))
            try:
                response = self.session.request(method, url, json=json, timeout=DEFAULT_TIMEOUT)
            except requests.RequestException as exc:
                raise SageConnectorError(
                    "Sage API unreachable (%s %s): %s" % (method, url, exc)
                ) from exc

            _logger.info(
                "Sage API response: %s %s -> %s\n%s",
                method, url, response.status_code, response.text[:2000],
            )

            retryable = method == 'GET' and response.status_code in (429, 500, 502, 503, 504)
            if retryable and attempt <= MAX_RETRIES:
                _logger.info(
                    "Sage API %s on %s %s, retry %s/%s in %ss",
                    response.status_code, method, url, attempt, MAX_RETRIES, RETRY_BACKOFF_SECONDS,
                )
                time.sleep(RETRY_BACKOFF_SECONDS)
                continue

            if not response.ok:
                raise SageConnectorError(
                    "Sage API error %s on %s %s: %s" % (
                        response.status_code, method, url, self._describe_error_body(response),
                    )
                )
            return response

    def _request(self, method, entity, resource_id=None, params=None, json=None):
        _logger.info(
            "Sage API request: method=%s entity=%s resource_id=%s params=%s json=%s",
            method, entity, resource_id, params, json,
        )
        url = self._url(entity)
        if resource_id is not None:
            url = "%s('%s')" % (url, resource_id)
        if params:
            # requests/urlencode encode spaces as "+" by default -- Sage doesn't decode that (its
            # `where=` filter parser takes it literally, causing a 400 error observed in the
            # sandbox), it needs "%20" (quote_via=quote).
            url = "%s?%s" % (url, urlencode(params, quote_via=quote))
        return self._send(method, url, json=json)

    def get(self, entity, params=None):
        response = self._request('GET', entity, params=params)
        return response.json() if response.content else {}

    def get_all_pages(self, entity, params=None, max_pages=20):
        """Follow `$nextUrl` until exhausted (or `max_pages` reached), returning the concatenated
        `$resources` across all pages. A capped loop: an abnormally high result count for a
        targeted search (SIRET, VAT, code) signals a search criterion that is too broad, or a
        server-side issue -- not something to page through silently forever.
        """
        resources = []
        data = self.get(entity, params=params)
        resources.extend(data.get('$resources', []) if isinstance(data, dict) else [])
        next_url = data.get('$nextUrl') if isinstance(data, dict) else None
        pages = 1
        while next_url and pages < max_pages:
            # Goes through `_send` (same retry/error handling as the first page) instead of a
            # direct call to `self.session.request` -- an HTTP error on a later page now raises
            # `SageConnectorError` just like the first page, instead of being masked under a
            # generic "page limit reached" warning.
            response = self._send('GET', next_url)
            data = response.json() if response.content else {}
            resources.extend(data.get('$resources', []))
            next_url = data.get('$nextUrl')
            pages += 1
        if next_url:
            _logger.warning(
                "Sage API: result pagination capped at %s pages for %s (params=%s), "
                "some results may be missing", max_pages, entity, params,
            )
        return resources

    def batch(self, operations, atomic=True):
        """Send a `$batch` request: multiple SData operations in one call.

        Envelope: {"$": {"$transaction": ["atomic"]}, "$resources": [operation, ...]}. Each
        operation carries its own SData control keys ($httpMethod, $url, $uuid, $shareLevel...)
        alongside its business fields. A `$uuid` on one operation can be referenced from a later
        operation in the same batch (e.g. "gentiers/TTiers(newTiers)/creerClient", or
        "SessionImport": {"$uuid": "..."}).

        Note: `atomic` only guarantees that the creation of the objects in this batch succeeds or
        fails as a whole -- it does NOT make the business processing of an EXEC operation atomic
        across the pieces it processes (each piece is accepted/rejected independently there).
        """
        payload = {'$': {'$transaction': ['atomic'] if atomic else []}, '$resources': operations}
        response = self._request('POST', '$batch', json=payload)
        return response.json() if response.content else {}
