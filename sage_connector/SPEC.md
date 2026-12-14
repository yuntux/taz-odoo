# Spec — Export des écritures comptables vers Sage FRP 1000

## 0. Suivi (questions, TODO, vérifications)

Index de navigation uniquement — chaque ligne pointe vers la section qui porte le détail complet
(raisonnement, exemples, contexte). Rien n'est dupliqué ici, le détail reste à sa place dans le
corps du document (repéré par un renvoi `(§0.x)` à côté du marqueur d'origine).

### 0.1 Questions pour MC2I / Mercuria

Tout ce qui attend une réponse externe avant de pouvoir trancher ou implémenter.

1. Logique de partage des tiers entre sociétés du dossier (`411DIOR` partagé vs
   `411CHRISTIANDIORCOUTURE` non partagé) ; modalité `$shareLevel` à la création résolue (`1` =
   partagé, corrigé dans le code) → §3
2. Pourquoi `411DIOR` porte le SIREN mais pas le SIRET → §3
3. Existe-t-il un champ/mécanisme pour enregistrer le SIRET complet (14 chiffres), vu la
   troncature à 9 chiffres constatée à la création → §7.3.1
4. Token API scopé société `TSMN` vs `MC2I` — **résolu par test en direct le 2026-12-10/11** : un
   `$batch` complet vers `.../sdata/TSMN/$batch` avec `etablissement: "TSMN"` a créé la pièce avec
   succès (HTTP 201 + `$messages`), avec le même token qu'auparavant → §4 ; reste à vérifier avec
   Mercuria/le support Sage si l'"Interlocuteur user-api TSMN" créé en effet de bord doit être nettoyé
5. Type de pièce pour un avoir fournisseur intragroupe (`FFI` ou `AF`), critère de choix entre
   `FFM`/`FFS`/`FFTVA` → §6.3.2
6. Un même tiers doit-il avoir deux `TTiers` séparés par rôle (`411`/`401`), ou un seul `TTiers`
   portant les deux rôles ? → §7.4.4
7. Longueur maximale du champ `code` côté Sage → §7.4.4
8. "Matricule" pour les personnes physiques (champ Odoo et champ Sage non identifiés), noms
   exacts des champs `nom`/`prenom` → §4 / §7.4.2
9. ~~Existe-t-il un champ TVA à envoyer sur une ligne d'écriture ?~~ **Implémenté le 2026-12-11** :
   `profilTVA`, via deux nouveaux champs (`account.tax.sage_profil_tva_ht`,
   `account.tax.repartition.line.sage_profil_tva`) → §6.3.2 / §5.3
10. ~~`CompteEquilibre` est-il structurellement obligatoire à l'appel ?~~ **Résolu par test en
    direct le 2026-12-10/11** : un `$batch` complet sans `CompteEquilibre`, avec des lignes
    équilibrées, a été accepté (HTTP 201 + pièce enregistrée) → §9.2 — le champ (et
    `sage_compte_equilibre`) a été **supprimé entièrement le 2026-12-11** (demande explicite, pas
    seulement laissé vide) → §6.3.1.
11. `external_auxiliary_code` : à confirmer avec Groupe AF qu'il n'est plus utilisé par un
    processus externe, avant de le supprimer → §4
12. ~~🔴 Bug confirmé, bloquant avant mise en prod~~ **Corrigé le 2026-12-11** : le message de
    succès Sage ne cite pas le `numeroPiece` envoyé mais un numéro généré par Sage → résolu en
    passant à un `$batch` distinct par pièce (plus besoin de corréler) → §6.2.1 point 3/§6.3.4

### 0.2 TODO technique (pas de réponse externe nécessaire)

1. Réaligner le plan comptable Odoo ↔ Sage (`compteGeneral`) → §4 / §6.3.2
2. `montantEnDevise` multi-devise (distinct de `montant` si devise pièce ≠ devise société) → §6.3.2
3. Table de correspondance pays ISO → Sage au-delà de la France → §7.3.1
4. Un `PUT` partiel sans `code` est-il accepté par Sage (mise à jour tiers) ? → §7.3.1
5. Ajouter un état `error` visible dans `sage_sync_status` ? → §6.1 — renforcé par le test §9.1 du
   2026-12-11 : une pièce rejetée en doublon par Sage n'est aujourd'hui pas détectable nommément
   (le message cite le numéro Sage, pas le `numeroPiece` envoyé) et reste `to_send`, retentée à
   l'infini sans jamais alerter personne. **Corrigé le 2026-12-12** (le mitigation du 2026-12-11
   décrite ci-dessous ne couvrait en réalité que les erreurs techniques/réseau -- un rejet métier
   accepté par `$batch` mais refusé par l'EXEC, ex. doublon/déséquilibre, ne levait toujours
   aucune exception, seulement un `_logger.warning`, et ne déclenchait donc jamais l'alerte) :
   `_sage_apply_batch_result` (`account_move.py`) lève désormais une `SageConnectorError` pour
   **tout** résultat autre que le message de succès confirmé ("Enregistrement pièce n°..."),
   toujours le seul signal fiable (cf. §9.1 -- le champ numérique `result` de la ressource EXEC a
   été envisagé puis écarté comme signal, l'exemple officiel du §6.3.4 le montrant à `0` alors
   qu'une pièce du lot est pourtant rejetée) -- pas seulement pour un échec de transport.
   `_sage_process_pending_batch` encaisse chaque pièce
   individuellement (une pièce en échec ne bloque plus les suivantes, cf. test dédié) puis relève
   une exception agrégée une fois le lot terminé si au moins une a échoué -- ce qui fait échouer
   le cron et déclenche l'alerte mail. `action_post` continue d'avaler la même exception (réel
   temps, ne doit jamais bloquer la validation). Une pièce qui échoue systématiquement (ex.
   doublon non détectable nommément) génère donc désormais une vraie alerte active chaque nuit
   tant qu'elle reste `to_send` — pas encore un état `error` dédié, mais un signal qui remonte
   réellement.
6. ~~**Ligne(s) d'analytique**~~ **Implémenté le 2026-12-11** : une ligne d'écriture sur un compte
   de classe 6/7 (clarifié par l'utilisateur : **aucun rapport avec l'analytique Odoo**, c'est une
   valeur technique par défaut exigée par Sage, cf. §6.3.2) est désormais suivie d'une seconde
   ligne portant `typeCompte: "A"`, avec `axeAnalytique`/`sectionAnalytique` repris de deux
   nouveaux champs sur le journal (`sage_axe_analytique`, `sage_section_analytique`, §5.1).
   Extensible à la classe 2 (immobilisations) en ajoutant `'2'` à
   `SAGE_ANALYTIC_ACCOUNT_CLASS_PREFIXES`. Si le journal n'a pas ces deux champs renseignés alors
   qu'une ligne classe 6/7 se présente : construction de la pièce en échec (`UserError`), cohérent
   avec le choix fait sur `CompteEquilibre` (préférer l'échec visible à l'envoi d'une donnée
   incomplète).
7. ~~`sage_contract_code` potentiellement redondant avec `sage_etablissement_code`~~ **Confirmé et
   supprimé le 2026-12-11** : vérifié par l'utilisateur pour tous les établissements du dossier.
   Le segment d'URL SData est désormais dérivé de `sage_etablissement_code`, `sage_contract_code`
   n'existe plus → §5.2.
8. ~~`modePaiement` implémenté le 2026-12-11 mais sans vue dédiée~~ **Vue ajoutée le 2026-12-11** :
   `account.payment.method.line` n'ayant pas de formulaire standard, `sage_mode_paiement` est
   exposé comme colonne supplémentaire dans les deux listes éditables inline déjà présentes sur la
   fiche journal (onglets "Paiements entrants"/"Paiements sortants"), via deux `xpath` dans
   `views/account_journal_views.xml` ciblant `payment_account_id` par page (`inbound_payment_settings`
   / `outbound_payment_settings`).
9. **Internationalisation (2026-12-11, demande explicite)** : tous les libellés de champs, `help`,
   messages `_()` et textes de vue du module ont été réécrits en anglais (source), et le français
   d'origine préservé dans `i18n/fr.po` (généré via `--i18n-export`, complété manuellement) — aucun
   changement de comportement pour un utilisateur `lang=fr_FR` (vérifié en relisant les traductions
   en base après installation). Exclus volontairement de la traduction : les motifs de
   correspondance contre les réponses de l'API Sage elle-même (`"existe déjà"` dans
   `res_partner.py`, `_SAGE_SUCCESS_MESSAGE_RE` dans `account_move.py`) — Sage répond toujours en
   français, quelle que soit la langue Odoo, les traduire casserait la détection. Les commentaires
   de code et `SPEC.md`/`README.rst` restent en l'état (hors périmètre de l'i18n Odoo). **Piège
   découvert en le faisant** : les utilisateurs réels de ce dossier ont `lang=fr_FR` — un test qui
   vérifie le contenu littéral d'un message `_()` doit donc attendre le texte **français** (celui
   que verra un vrai utilisateur), pas le texte source anglais brut.

10. **Amélioration mineure non faite (2026-12-12)** : la détection de "tiers existe déjà" dans
    `_sage_create_role` (`res_partner.py:254`) repose sur le texte libre `"existe déjà"` — même
    famille de fragilité que le point 5 ci-dessus, mais sans risque d'échec silencieux : les deux
    branches du `except` lèvent de toute façon une `UserError` propre, donc un changement de
    formulation côté Sage ne ferait que faire perdre le message spécifique ("tiers non partagé,
    contactez la compta") au profit du message générique ("échec, voir les logs"), jamais un
    plantage invisible. Pas de `sdataCode` structurel confirmé pour ce diagnostic précis (les
    seuls observés en direct, `ApplicationDiagnosis`/`TransactionDiagnosis`, sont génériques et
    partagés par plusieurs types d'erreurs différentes) -- il faudrait un nouveau test en direct
    contre le bac à sable pour vérifier si un code spécifique existe avant de pouvoir remplacer le
    texte par un signal structurel. Laissé tel quel pour l'instant, faute d'enjeu suffisant.

11. **Corrigé le 2026-12-12 : le cron de rattrapage ne couvrait qu'une seule société.**
    `_sage_process_pending_batch` filtrait sur `self.env.company.id` (la société par défaut de
    l'utilisateur root du cron) alors que les identifiants Sage (`sage_api_endpoint`/
    `sage_api_token`/`sage_etablissement_code`) sont par société (`res.company`) — en multi-
    société, toute société autre que celle de l'utilisateur root aurait vu son rattrapage
    silencieusement jamais exécuté. Corrigé en bouclant sur
    `self.env['res.company'].search([('sage_api_endpoint', '!=', False)])` et en faisant la
    recherche des pièces en attente via `self.with_company(company)` → §6.2.1.

12. **Corrigé le 2026-12-12 : le token Sage (`sage_api_token`) n'avait aucune restriction
    d'accès au niveau champ.** Protégé uniquement par le widget `password="True"` dans la vue
    (`res_config_settings_views.xml`), donc lisible en clair par n'importe quel utilisateur
    interne ayant un accès en lecture sur `res.company` (large par défaut dans Odoo), via un
    appel ORM/XML-RPC direct par exemple. Corrigé en ajoutant `groups='base.group_system'` sur
    le champ (`res_company.py` et son pendant `related` dans `res_config_settings.py`) : seul un
    administrateur système peut désormais le lire/écrire. **Effet de bord évité** : sans
    précaution, ça aurait aussi cassé l'usage légitime du connecteur pour tout comptable qui
    n'est pas administrateur système (`SDataClient.__init__` lisait le champ avec les droits de
    l'utilisateur courant) — corrigé en lisant les trois champs de configuration via
    `company.sudo()` dans `sage_client.py`, le connecteur devant fonctionner pour l'utilisateur
    qui valide une facture quel que soit son niveau d'accès, indépendamment de qui peut
    consulter la configuration.

13. **Transition T1 2027 : codes tiers envoyés avant leur création effective sur Sage.**
    Problème posé par l'utilisateur le 2026-12-14 : sur cette période, on va enregistrer côté
    Odoo des codes tiers (`sage_client_code`/`sage_vendor_code`) qui n'existent pas encore dans
    Sage, le temps que Sage soit prêt à les recevoir. Trois conséquences :

    - **✅ Fait le 2026-12-14** : ajout de `sage_client_code_validated_date`/
      `sage_vendor_code_validated_date` (`res.partner`) — valorisé uniquement quand Sage a
      réellement confirmé le code (`_sage_try_exact_criterion`, `_sage_resolve_role`, le mode
      `choose` du wizard, et `_sage_create_role` si un jour réactivé), jamais quand le code n'est
      qu'enregistré localement. `write()` sur `res.partner` vide automatiquement la date si le
      champ code est réécrit sans elle dans le même appel, pour qu'elle ne puisse jamais décrire
      un autre code que celui réellement présent sur la fiche. Les deux champs sont exposés en
      lecture seule dans les trois vues tiers (à côté de chaque code), pour que l'utilisateur
      voie si un code est confirmé ou seulement enregistré en attente. Le bouton "Search/create"
      reste volontairement cliquable dans tous les cas (déjà le cas avant ce correctif, aucune
      condition `invisible` ne le masquait) : rien n'empêche de relancer la résolution plus tard
      pour confirmer un code enregistré localement.
    - **✅ Fait le 2026-12-14** : désactivation temporaire de la création réelle côté Sage dans
      le wizard (`sage_partner_resolve_wizard.py::action_validate`, mode `create`) : l'appel
      `partner_id._sage_create_role(...)` est commenté (gardé intact, prêt pour la réactivation)
      et remplacé par un simple `partner_id.write({field_name: self.new_code})` -- pas d'appel
      API, pas de date de validation posée (cohérent avec le point précédent). Le texte de la vue
      a été rendu générique ("register a code" au lieu de "create a new third party ... on
      Sage") pour ne pas avoir à le changer à la réactivation. Point laissé en l'état, non
      demandé explicitement : la contrainte SIRET/SIREN obligatoire avant validation
      (`_sage_missing_required_fields`) reste active même en phase locale -- discutable puisque
      aucun appel API n'a lieu dans l'immédiat, mais utile pour que la fiche soit déjà complète
      le jour où la création réelle reprendra.
    - **✅ Fait le 2026-12-14** : éviter de faire échouer le cron pour un rejet prévisible
      pendant cette période (code tiers enregistré localement, pas encore créé côté Sage -- le
      `$batch` est alors rejeté à coup sûr). `_sage_apply_batch_result` (`account_move.py`)
      utilise directement la date de validation du point précédent comme garde-fou plutôt que
      d'ajouter un nouvel état : via la nouvelle méthode `_sage_partner_code_unconfirmed`, si le
      code tiers requis par la pièce (`SAGE_PARTNER_CODE_FIELD_BY_MOVE_TYPE`) est renseigné mais
      que sa date de validation (`sage_client_code_validated_date`/
      `sage_vendor_code_validated_date`) est vide, un rejet reste `to_send` **sans lever
      d'exception** (simple `_logger.info`, pas même un warning) -- silencieux et attendu, pas
      une alerte. Un rejet pour toute autre raison (code confirmé mais rejeté quand même, ou
      pièce sans code requis -- écriture diverse) continue de lever `SageConnectorError` comme
      avant et déclenche l'alerte normalement. Piste non retenue : distinguer plus finement
      "statut d'envoi" et "résultat d'envoi" (jugé redondant avec le garde-fou ci-dessus, qui
      couvre déjà le cas réel visé).

    - **✅ Fait le 2026-12-14** : numéro de session Sage persisté. Nouveau champ
      `sage_session_caption` (`account.move`) recevant le `Caption` de la session
      `cptimport/TSessionImport` utilisée à la dernière tentative d'envoi (`_sage_send_one`) --
      écrit et committé **avant** l'appel `$batch` lui-même (pas seulement en cas de succès), pour
      que la session tentée reste retrouvable même si l'envoi échoue ou est rejeté ensuite (sinon
      un rollback plus haut, ex. l'exception agrégée du cron nocturne, l'effacerait). Exposé en
      lecture seule sur la fiche écriture, à côté de `sage_sync_status`.

    - **✅ Fait le 2026-12-14 (demande explicite)** : `tracking=True` ajouté sur
      `sage_client_code`/`sage_vendor_code`/`sage_client_code_validated_date`/
      `sage_vendor_code_validated_date` (`res.partner`) et `sage_session_caption`
      (`account.move`) -- chaque changement de valeur est désormais tracé dans le chatter de la
      fiche tiers/écriture, comme c'était déjà le cas pour `sage_sync_status` depuis le
      2026-12-11.

### 0.3 Vérifications bac à sable avant mise en prod

→ voir directement §9, qui est déjà une checklist dédiée (doublon de `numeroPiece`, rejet d'une
écriture déséquilibrée, `PUT`/`DELETE` sur une écriture déjà postée, `PUT` de mise à jour d'un
tiers) — pas dupliquée ici.

---

## 1. Besoin

Exporter vers Sage FRP 1000, pour chaque **journal coché comme concerné**, les écritures comptables
des `account.move` validés — sous forme d'écritures (lignes débit/crédit par compte général), pas
sous forme de "facture" au sens Sage. Le déclenchement est synchrone à la validation (comme la
plupart des connecteurs d'export comptable de ce type côté OCA : un flag d'activation par journal,
un statut de synchronisation sur la pièce, un envoi groupé des pièces en attente).

Complément tiers : pouvoir retrouver/créer automatiquement le tiers côté Sage à partir des
informations déjà connues côté Odoo (SIRET, TVA intracom, nom), pour renseigner les codes tiers
Sage utilisés comme compte auxiliaire dans les écritures.

## 2. Engagement réciproque

**Précondition organisationnelle à toute cette spec, pas juste une règle technique** : une écriture
importée dans Sage via ce connecteur **ne doit jamais être modifiée ni supprimée directement dans
Sage, par personne** — ni Denis, ni le Groupe AF, ni MC2I, ni quiconque ayant un accès direct à
Sage (interface utilisateur ou autre outil). Odoo est la source de vérité pour ces écritures ; toute
correction nécessaire doit repasser par Odoo (facture d'avoir, contre-passation, etc.), jamais par
une modification manuelle côté Sage.

**Pourquoi c'est indispensable, pas juste une bonne pratique** : le connecteur ne fait **aucune
vérification de réconciliation** après l'envoi — une fois `sage_sync_status = sent` (§6.1), Odoo ne
relit jamais l'écriture côté Sage pour vérifier qu'elle y est toujours identique. Si quelqu'un
modifie ou supprime manuellement une écriture envoyée :
- Odoo continuera d'afficher `sent` sans jamais détecter la divergence (pas de mécanisme pour s'en
  apercevoir, ni dans cette spec ni prévu ailleurs) ;
- une correction faite uniquement côté Sage ne sera **jamais répercutée dans Odoo**, qui restera la
  source de vérité officielle mais incohérente avec la réalité comptable chez Sage ;
- ça invaliderait aussi la logique de blocage de suppression (§6.2.2) et le constat du §4 (aucune
  modification/suppression possible via l'API) : ces règles supposent que la seule porte d'entrée
  vers ces écritures est le connecteur, pas une main humaine côté Sage.

**Ce que ça implique concrètement** :
- ce point doit être communiqué explicitement aux personnes ayant un accès direct à Sage (Denis,
  Groupe AF, MC2I) avant la mise en prod — ce n'est pas quelque chose que le code peut imposer tout
  seul, c'est un engagement entre équipes ;
- toute anomalie détectée côté Sage (solde qui ne correspond plus à Odoo, écriture introuvable) doit
  être traitée comme un incident à remonter, pas corrigée localement dans Sage ;
- si un jour une détection automatique de divergence s'avère nécessaire (comparer périodiquement les
  écritures envoyées avec leur état réel côté Sage), ce serait une évolution à ajouter — **hors
  périmètre de cette spec** (cf. §8), qui part du principe que l'engagement ci-dessus est respecté.

## 3. Ce qui est déjà confirmé (acquis, ne pas re-découvrir)

- Authentification : token Bearer statique, dans le header `Authorization`.
- URL : `{base_url}/compta/server/sdata/{contrat}/{entité}` où `{contrat}` = `MC2I` **seul** (pas
  `MC2I/GenEnvironnement` — erreur initiale corrigée). Chaque entité porte son propre "dataset"
  dans son chemin (`gentiers/TTiers`, `cptimport/tsessionimport`, etc.).
- Entité tiers : `gentiers/TTiers` (maître), `gentiers/TClient` et `gentiers/TFournisseur` (rôles).
- **Recherche directement sur un rôle par jointure vers `TTiers`, confirmée fonctionnelle** (correction
  d'une conclusion erronée précédente qui pensait la jointure limitée à `tiers.code`) :
  `TClient(tiers.codeSIRET eq '...')` et `TFournisseur(tiers.codeSIRET eq '...')` renvoient 200 avec le
  tiers complet, `Caption` portant directement le code du rôle (ex: `"411TASMANE"`). Idem avec
  `tiers.numeroTVACEE eq '...'` (TVA intracom, cf. ci-dessous) et `tiers.code eq '...'`. **Pas besoin
  de chercher `TTiers` séparément puis de résoudre le rôle** : interroger directement `TClient` et
  `TFournisseur` avec le critère disponible (SIRET, TVA, etc.) suffit à obtenir le code du rôle.
- Champ TVA intracommunautaire sur `TTiers` : **`numeroTVACEE`** (confirmé).
- **Autre bizarrerie de données observée sur ce dossier MC2I** : sur un même tiers "métier" ayant
  ses deux `TTiers` (client + fournisseur, cf. remarque en tête de §7.4), le **SIRET n'est renseigné
  que sur l'un des deux** — plutôt le `TTiers` côté fournisseur dans les cas observés. Donc une
  recherche par SIRET sur le rôle qui n'a pas le SIRET renseigné renvoie 0 résultat, **pas parce que
  ce rôle n'existe pas**, mais parce que la donnée est absente sur cet enregistrement précis. Même
  type de risque de données incomplètes à garder en tête pour la TVA intracom et les autres critères
  de la cascade (§7.4.2) — rien ne garantit qu'un critère soit renseigné de façon homogène sur les deux
  `TTiers` d'un même tiers.
- **TODO (§0.1) — question à poser à MC2I : logique de partage des tiers.** Constaté en bac à sable
  (2026-11-08) : pour Dior, il existe **un tiers client `411DIOR`**, partagé "pour les sociétés de
  l'activité MC2I_TIERS" (`$shareInfo: "MC2I_TIERS"`), **ET séparément un tiers client
  `411CHRISTIANDIORCOUTURE`** (non partagé) **avec son pendant fournisseur
  `401CHRISTIANDIORCOUTURE`** (lui aussi non partagé, utilisé jusqu'ici comme code de test dans ce
  connecteur). Quelle est la logique de partage des tiers entre sociétés du dossier MC2I (qu'est-ce
  qui est partagé, par qui, pourquoi), et lequel de ces tiers doit être utilisé/créé par le
  connecteur pour Tasmane — le tiers partagé existant, ou un tiers propre à Tasmane ?
  **Question corollaire résolue (2026-11-08)** : `$shareLevel: 1` = partagé (et non `2`, repris à
  tort de l'exemple officiel sans l'avoir questionné) ; corrigé dans `res_partner.py::_sage_create_role`.
  Reste ouvert : faut-il préciser une modalité de partage particulière (activité `MC2I_TIERS` ou
  autre) pour que les tiers créés par le connecteur suivent la même logique que `411DIOR`, ou le
  partage simple (`$shareLevel: 1`) suffit-il ?
  **Autre question corollaire** : pourquoi le tiers partagé `411DIOR` porte le **SIREN** mais pas le
  **SIRET** ? (le SIRET est le critère utilisé par la cascade §7.4.2, donc cette absence empêche de
  retrouver ce tiers par ce critère).
- **Troncature du SIRET à la création** (§0.1 ; constaté le 2026-11-08, cf. §7.3.1) : Sage tronque
  systématiquement le `codeSIRET` envoyé à ses 9 premiers chiffres (= le SIREN) lors de la création
  d'un tiers par API, quel que soit l'emplacement du champ dans le payload (racine ou
  `sitesList[0].adresse`, testés tous les deux). Existe-t-il un autre champ, ou une autre modalité
  d'appel, permettant d'enregistrer le SIRET complet (14 chiffres) sur un tiers créé par API ?
- Import d'écritures : 3 étapes dans un seul `$batch` —
  1. `POST cptimport/tsessionimport` (session, avec `Caption` et éventuellement `CompteEquilibre`)
  2. `POST cptimport/timportecritures` × N (une par ligne), chacune liée à la session via
     `"SessionImport": {"$uuid": "<uuid session>"}`
  3. `EXEC cptimportmouvement/TProcessusPlanifImport/Executer`, avec `$resource.codeSessionInf` et
     `$resource.codeSessionSup` = **le `Caption` de la session, en toutes lettres, pas une référence
     `$uuid`** — et sa propre directive `"$": {"$transaction": ["commit"]}`.
  4. Enveloppe racine du `$batch` : `{"$": {"$transaction": ["atomic"]}, "$resources": [...]}`.
- Un `$httpStatus` 200 sur l'exécution **ne garantit pas** que l'écriture a été acceptée : les
  erreurs métier (ex: pièce déséquilibrée) apparaissent comme texte dans `$messages`, au milieu de
  messages de succès pour d'autres pièces du même lot.
- Création d'un tiers : `$batch` à 2 opérations — `POST gentiers/TTiers` (avec `$uuid`) puis
  `EXEC gentiers/TTiers(<$uuid>)/creerFournisseur` (ou vraisemblablement `creerClient`, symétrique,
  non testé). La réponse à un `POST` en `$batch` ne contient **pas** de `$key` — seulement un
  `$location` du type `.../TTiers('OID')` dont il faut extraire l'OID.
- Sources : PDF officiels wiki1000 *"Import d'écritures (API)"* et *"Creation d'un fournisseur (API)"*
  (exemples complets requête+réponse), + notes manuscrites de Valérie Caron (Mercuria, 2026-11-05).

## 4. Ce qui N'EST PAS confirmé (points ouverts à garder visibles)

- **Suppression/mise à jour d'une écriture déjà importée** : recherche faite sur le wiki1000 et
  autour (pages *"Ressource (sdata)"*, *"Interrogation des écritures (API)"*, forums Sage X3/50) —
  **aucune méthode API de suppression, modification ou contre-passation d'une écriture comptable
  posted n'existe nulle part dans la documentation**. Ce n'est probablement pas un trou de
  documentation mais une **limite structurelle** : une écriture comptable validée est en principe
  immuable en comptabilité française (un forum Sage X3 mentionne même un paramètre `FRADGI` qui
  interdit purement et simplement la suppression d'écritures pour une société française), la seule
  voie normale étant la contre-passation — qui existe côté Sage uniquement comme fonction UI
  ("Extournes automatiques", menu Traitements), pas comme endpoint API documenté. L'entité de
  lecture des écritures déjà posted (`gentiers/TEcriture` / `gentiers/TVueEcriture`, trouvée via
  *"Interrogation des écritures (API)"*) ne documente que des opérations de lecture (`GET`), aucun
  `PUT`/`DELETE`.
  **Conséquence pour §6.2.1/§6.2.2** : traiter ceci comme un blocage définitif, pas temporaire — pas la
  peine de prévoir une tentative d'appel API de suppression/mise à jour qui n'a selon toute
  vraisemblance aucune chance d'exister ; bloquer directement, sans appel, est le comportement
  correct (reste à confirmer avec Mercuria s'il existe malgré tout un mécanisme caché, mais rien
  dans la doc publique ne le suggère).
  **Nuance importante** : la page générale *"SData"* (https://frp.sage.fr/index.php/SData) décrit
  bien une syntaxe `PUT`/`DELETE` générique (`https://host/sdata/mypackage/myclass('mykey')`), mais
  c'est une description du **protocole** avec des placeholders (`mypackage`, `myclass`, `'mykey'`),
  pas une confirmation que Sage l'autorise concrètement sur les entités écriture. La syntaxe
  générique existant dans le protocole ne veut pas dire qu'une ressource précise l'accepte côté
  serveur — beaucoup de ressources SData sont des vues en lecture seule malgré la disponibilité
  syntaxique du `PUT`/`DELETE` (`TVueEcriture` est explicitement nommée comme une "vue"). Donc ni
  confirmation ni infirmation supplémentaire : à tester empiriquement (cf. §9.3).
- Code journal Sage, code compte d'équilibre, code établissement/dossier : propres à ce dossier
  MC2I, aucune valeur connue — à saisir en configuration une fois obtenues.
- **TODO (§0.2)** : réaligner les plans comptables Odoo et Sage (`compteGeneral` suppose aujourd'hui que
  `line.account_id.code` correspond tel quel à un compte général Sage existant, cf. §6.3.2) — et côté
  Sage, paramétrer quels comptes généraux sont "auxiliarisables" (acceptent un `compteAuxiliaire`,
  cf. `typeCompte: "X"` en §6.3.2), faute de quoi l'envoi échouera sur les comptes concernés.
- **Point bloquant découvert en bac à sable (§0.1 ; 2026-11-08) : notion de "société" manquante.** Le
  dossier Sage `MC2I` contient en réalité **plusieurs sociétés**
  (IHM Sage : Paramètres > Fichiers de base > Sociétés — `IDTO`, `MC2I`, `MC2IBELGIUM`, `MDEV`,
  `MGDE`, `MGIN`, `MINV`, `OGUR`, **`TSMN` = Tasmane**), chacune avec ses propres établissements et
  codes `typePiece`. Le token API actuel est rattaché par défaut à la société `MC2I` (homonyme du
  dossier, mais une société différente de `TSMN`) : c'est pour ça qu'une pièce avec
  `etablissement: "TSMN"` échoue ("l'établissement TSMN n'existe pas dans la société MC2I") alors
  que cet établissement existe bel et bien, rattaché à la société TSMN.
  Aucun champ "société"/`codeSociete` documenté dans les PDF officiels wiki1000 (écritures, tiers)
  — le ciblage de société semble être une propriété de l'interlocuteur/token API utilisé, pas un
  champ du payload : changer le `contrat` dans l'URL vers `TSMN` a d'ailleurs **créé automatiquement
  un nouvel "Interlocuteur user-api TSMN" pour la société TSMN** (effet de bord constaté, à
  vérifier avec Mercuria/le support Sage s'il faut le nettoyer).
  **Résolu par test en direct le 2026-12-10/11 (§0.1 point 4)** : un `$batch` complet vers
  `.../sdata/TSMN/$batch` avec `etablissement: "TSMN"`, **avec le même token qu'auparavant**, a été
  accepté (HTTP 201, pièce `TSM-2026-11-VT-00005` enregistrée) — le blocage initialement observé le
  2026-11-08 ne se reproduit plus, pas besoin d'un token dédié à TSMN. Reste seulement à confirmer
  avec Mercuria/le support Sage si l'"Interlocuteur user-api TSMN" créé en effet de bord doit être
  nettoyé.
- "Matricule" pour les particuliers : ni le champ Odoo, ni le champ Sage ne sont identifiés.
- Stratégie d'attribution d'un code à la création d'un nouveau tiers côté Sage : à définir (cf. §7.4).
- **`res.partner.external_auxiliary_code`** (`taz-common/models/res_partner.py`) : champ hérité de
  l'ancien processus — servait à identifier le tiers pour l'export mensuel manuel des factures
  clients vers le cabinet d'expertise comptable (Groupe AF), avant ce connecteur. Il fait
  manifestement doublon avec `sage_client_code` une fois ce connecteur en production. **TODO (§0.1) : une
  fois le fonctionnement du connecteur vérifié avec Groupe AF, confirmer que ce champ n'est plus
  utilisé par aucun processus externe, puis le supprimer** (avec la contrainte
  `check_external_auxiliary_code_consistency` et son entrée dans `PROTECTED_FIELD_LIST`, toutes deux
  dans `project_accounting`). Ne pas le supprimer avant cette confirmation : il peut encore être
  consommé par un export ou un processus externe à Odoo qu'on ne maîtrise pas depuis ce module.

---

## 5. Configuration

### 5.1 `account.journal` (surcharge)

| Champ | Type | Rôle |
|---|---|---|
| `sage_sync_date_start` | Date | Active l'export vers Sage pour ce journal **et** sert de seuil : seules les pièces dont la date de comptabilisation (`move.date`) est strictement postérieure à cette date sont concernées. Vide = journal non concerné par le connecteur. **Remplace le booléen d'activation initialement prévu** — la présence de la date est elle-même l'activation, pas de risque d'incohérence coche/date (cf. décision du 2026-11-xx). |
| `sage_sync_date_end` | Date | Optionnelle. Si renseignée, seules les pièces dont la date de comptabilisation est strictement antérieure à cette date restent concernées (permet de clore une fenêtre de synchro, ex. bascule vers un autre système). Vide = pas de borne haute. Contrainte (`_check_sage_sync_dates`, ajoutée le 2026-12-11) : si renseignée, `sage_sync_date_start` doit l'être aussi, et `sage_sync_date_end` doit être strictement postérieure à `sage_sync_date_start`. |
| `sage_journal_code` | Char | Code journal Sage (`codeJournal`). **Remplace** l'usage de `journal_id.code` tel quel — on ne suppose plus que le code journal Odoo correspond au code Sage. |
| `sage_axe_analytique` | Char | **Ajouté le 2026-12-11.** Valeur par défaut du champ Sage `axeAnalytique`, envoyée sur toute ligne d'écriture de ce journal portant un compte de classe 6/7 (cf. §6.3.2) — **sans aucun rapport avec l'analytique Odoo** (clarifié explicitement par l'utilisateur : c'est une contrainte technique Sage, pas une ventilation comptable). |
| `sage_section_analytique` | Char | **Ajouté le 2026-12-11.** Idem pour le champ Sage `sectionAnalytique`. |

### 5.1 bis `account.payment.method.line` (surcharge)

| Champ | Type | Rôle |
|---|---|---|
| `sage_mode_paiement` | Char | **Ajouté le 2026-12-11.** Valeur Sage du champ `modePaiement` pour les pièces utilisant cette méthode de paiement (une ligne par méthode : virement, prélèvement, LCR...) — lu via `move.preferred_payment_method_line_id` (champ standard Odoo, cf. §6.3.2). Éditable depuis la fiche journal, onglets "Paiements entrants"/"Paiements sortants" (`account.payment.method.line` n'ayant pas de formulaire standard, cf. `views/account_journal_views.xml`). |

### 5.2 `res.company` (surcharge)

| Champ | Type | Rôle |
|---|---|---|
| `sage_api_endpoint` | Char | URL de base de l'API Sage (ex: `https://mc2i-compta-prd.em.cloud-by-sage.fr`). |
| `sage_api_token` | Char | Token Bearer. Vidé par `data/neutralize.sql` (convention Odoo standard, détecté automatiquement par chemin, pas de déclaration manifest nécessaire) — une copie de base neutralisée ne doit jamais pouvoir appeler l'API réelle. |
| `sage_etablissement_code` | Char | Valeur du champ `etablissement`, requis dans chaque ligne d'écriture (ex. officiel : `"ETS1-S01"`). **Sert aussi de segment d'URL SData** depuis le 2026-12-11 (`.../sdata/<sage_etablissement_code>/...`) — `sage_contract_code` (champ séparé jusque-là) a été **supprimé** : test en direct confirmé par l'utilisateur sur tous les établissements du dossier, l'URL utilise toujours la même valeur que `etablissement`, les deux champs étaient redondants. |

~~`sage_compte_equilibre`~~ **Supprimé le 2026-12-11** (demande explicite) avec le champ
`CompteEquilibre` qu'il alimentait côté Sage (§6.3.1) : les lignes envoyées proviennent directement
du solde réel des `account.move.line` d'une facture *posted* — par construction Odoo, elles sont
déjà et toujours strictement équilibrées (débit = crédit), et un compte d'équilibre actif
absorberait silencieusement un écart en cas de bug de mapping (ex. une ligne oubliée, un problème
d'arrondi multi-devise) au lieu de le faire échouer bruyamment. **Confirmé non structurellement
obligatoire par test en direct le 2026-12-10/11** (cf. §9.2) : un `$batch` complet sans ce champ,
avec des lignes équilibrées, a été accepté (HTTP 201, pièce enregistrée).

### 5.3 `account.tax` / `account.tax.repartition.line` (surcharges)

| Champ | Modèle | Type | Rôle |
|---|---|---|---|
| `sage_profil_tva_ht` | `account.tax` | Char | **Ajouté le 2026-12-11.** Profil Sage (`profilTVA`) pour la ligne HT (classe 6/7) portant cette taxe. Éditable dans le formulaire de la taxe, onglet "Advanced Options" (`views/account_tax_views.xml`). |
| `sage_profil_tva` | `account.tax.repartition.line` | Char | **Ajouté le 2026-12-11.** Profil Sage pour la ligne de TVA générée par cette répartition précise (déductible/collecté peuvent différer pour une même taxe). Éditable dans la liste des répartitions, à l'intérieur du formulaire de la taxe. |

Les deux sont optionnels (cf. §6.3.2) — aucune construction en échec si absents, contrairement à
l'axe/section analytique du journal.

---

## 6. Objet : écriture comptable (`account.move`)

Regroupe tout ce qui concerne cet objet — modèle, faits générateurs, mapping vers le `$batch` —
plutôt que de l'éparpiller sur plusieurs chapitres (réorganisation du 2026-11-08, aucun contenu
perdu : anciennement éclaté entre "Modèle" 5.1, "Faits générateurs" 6, "Mapping écriture" 7).

### 6.1 `account.move` (surcharge)

| Champ | Type | Valeurs |
|---|---|---|
| `sage_sync_status` | Selection | `to_send` (À envoyer), `sent` (Envoyé), `to_update` (À mettre à jour). Vide/`False` = jamais concerné (journal non coché, ou pas encore validé). **`tracking=True` ajouté le 2026-12-11** (demandé explicitement) : chaque changement de valeur est tracé dans le chatter de la pièce (`account.move` hérite déjà de `mail.thread` côté cœur Odoo, aucun ajout d'héritage nécessaire) — qui/quand/ancienne→nouvelle valeur, visible sans avoir à consulter les logs serveur. |
| `sage_session_caption` | Char | **Ajouté le 2026-12-14.** `Caption` de la session `cptimport/TSessionImport` de la dernière tentative d'envoi (`_sage_send_one`) — écrit et committé avant l'appel `$batch` lui-même, pour rester retrouvable même si l'envoi échoue ou est rejeté ensuite. `tracking=True` (demandé explicitement), même logique que `sage_sync_status`. |

Pas de valeur `error` dans la sélection : un envoi en échec **ne change pas** le statut (la pièce
reste `to_send` et sera retentée au prochain déclencheur — prochaine validation d'une autre pièce
sur un journal activé, ou cron de rattrapage, cf. §6.2.1). C'est un choix délibéré pour rester fidèle
à la demande ("on log l'erreur et c'est tout"), mais il mérite d'être confirmé (§0.2) : sans état d'erreur
visible, un échec persistant est invisible dans l'UI tant que personne ne regarde les logs.

### 6.2 Faits générateurs

### 6.2.1 Validation d'un `account.move`

Déclenché sur l'action de validation (passage en `posted`).

0. **Portée** : le move n'est concerné que si **toutes** ces conditions sont vraies — sinon on ne
   fait rien du tout (pas de contrôle tiers, pas de changement de statut, comme si le connecteur
   n'existait pas pour cette pièce) :
   - `journal_id.sage_sync_date_start` est renseignée (journal actif, cf. §5.1) ;
   - `move.date` (date de comptabilisation, aussi utilisée pour `datePiece` en §6.3.2) est
     strictement postérieure à `sage_sync_date_start` ;
   - si `journal_id.sage_sync_date_end` est renseignée, `move.date` lui est strictement antérieure.
1. **Contrôle bloquant** : selon `move_type`,
   - facture/avoir **client** (`out_invoice`, `out_refund`) → `partner_id.sage_client_code` doit
     être renseigné ;
   - facture/avoir **fournisseur** (`in_invoice`, `in_refund`) → `partner_id.sage_vendor_code`
     doit être renseigné.
   Si le code manque, tenter d'abord la cascade de recherche automatique (§7.4.2, §7.4.1 point 1) pour
   le trouver silencieusement. Si elle ne trouve rien : lever une erreur bloquante (`UserError`) qui
   renvoie vers la fiche tiers (bouton manuel, §7.4.1 point 2) — la validation échoue, rien n'est
   envoyé. **Jamais** de wizard de création à ce stade (cf. §7.4.1).
   **Cas particulier (corrigé le 2026-11-08, audit)** : si la cascade automatique *a bien trouvé* un
   code sur Sage mais n'a pas pu l'enregistrer (fiche "protégée" — déjà facturée — et utilisateur
   validant la pièce non-ADV, cf. §7.1), le message d'erreur le précise explicitement ("code trouvé
   mais non enregistré, fiche protégée") au lieu du message générique "aucun code trouvé", qui
   aurait été trompeur dans ce cas.
2. **Statut** :
   - si `sage_sync_status` est vide → passer à `to_send` ;
   - si `sage_sync_status == 'sent'` → passer à `to_update`.
3. **Envoi** — **deux chemins distincts depuis le 2026-12-11 (demande explicite), avec une
   gestion d'erreur différente selon le chemin** :
   - **`action_post` (temps réel, à la validation)** : envoie uniquement les pièces qu'on vient
     de valider (celles passées à `to_send` au point 2 ci-dessus — pas `to_update`, jamais
     renvoyées), chacune via `move._sage_send_one()`. **Erreur attrapée et loguée par pièce** (pas
     de `raise`) : une pièce qui échoue (API indisponible, anomalie technique...) reste `to_send`
     et ne bloque ni l'utilisateur qui valide, ni l'envoi des autres pièces du même appel.
   - **`_sage_process_pending_batch` (rattrapage nocturne, cron)** : recherche toutes les pièces
     encore `to_send` de la société courante (pas seulement celles validées aujourd'hui — couvre
     toute pièce dont l'envoi temps réel a échoué un jour donné), et appelle
     `move._sage_send_one()` pour chacune **sans rattraper les erreurs** : une exception fait
     échouer le job cron, ce qui déclenche l'alerte mail déjà en place sur l'échec d'un cron
     (plutôt que de rester logué silencieusement indéfiniment en cas de problème persistant).
     **Contrepartie acceptée** : une pièce en échec dans ce passage interrompt le traitement des
     pièces suivantes de la *même* exécution (elles seront retentées au prochain passage).
   - **`_sage_send_one`** (commun aux deux chemins) construit son propre `SDataClient` et calcule
     `intragroup_partner_ids` lui-même (plus de paramètres `client`/`intragroup_partner_ids` : ces
     valeurs n'ont de sens que pour une seule pièce à la fois, pas de raison de les faire porter
     par l'appelant) — **un `$batch` complet (session + lignes + exécution) par pièce** (pas de
     session partagée entre plusieurs pièces). Conséquences voulues de ce choix :
     - **une pièce malformée ou rejetée par Sage n'affecte plus aucune autre pièce** (déjà vrai
       pour la construction des lignes depuis le 2026-11-08, désormais vrai aussi pour l'appel API
       lui-même — avant, un rejet pouvait rester ambigu à attribuer dans un lot de plusieurs
       pièces, cf. §6.3.4) ;
     - **la lecture de la réponse est triviale** : comme un `$batch` ne concerne jamais qu'une
       seule pièce, il n'y a plus besoin de corréler plusieurs pièces dans les mêmes `$messages`
       (l'ancien design devait le faire, cf. l'historique en §6.3.4) — la seule présence d'un
       message "Enregistrement pièce n° ..." dans la réponse de *cette* pièce suffit à la
       marquer `sent` ; absence de ce message (rejet ou autre raison) → reste `to_send` ;
     - **coût accepté** : N appels HTTP au lieu d'un seul pour N pièces en attente, au lieu d'une
       seule session groupée.
   - nommer chaque session `<numeroPiece>-AAAAMMJJHHMMSSmmm-UUID` — **préfixée par le numéro de
     pièce** (demandé explicitement : facilite le rapprochement d'une session Sage avec sa pièce
     Odoo sans ouvrir le détail de l'écriture), suivi de date+heure+milliseconde et d'un UUID pour
     une unicité garantie. **Cet identifiant doit être strictement identique aux 3 endroits de la
     trame** : `Caption` de la session, `codeSessionInf` et `codeSessionSup` de l'exécution.
   - **`cr.commit()` immédiat après écriture du statut, pièce par pièce** : l'opération EXEC porte
     son propre `$transaction: ["commit"]` (§6.3.4) — Sage l'applique donc de façon définitive et
     immédiate, indépendamment de la transaction Odoo en cours. Sans commit explicite côté Odoo
     juste après avoir écrit `sent`/`to_send` sur **cette** pièce, un rollback Odoo ultérieur (ex.
     plus haut dans l'appelant, ou lors du traitement d'une pièce suivante du même passage) referait
     disparaître la trace de l'envoi alors qu'il est déjà irréversible sur Sage, et la pièce serait
     renvoyée en double au prochain passage. Le commit est inhibé en mode test (`_can_commit()`,
     même garde que le cœur Odoo utilise pour ce genre d'appel externe irréversible).
4. **Pièces en `to_update`** : rechercher les `account.move` avec `sage_sync_status == 'to_update'`.
   **Non implémenté, par choix définitif** (piste `PUT` explorée et écartée le 2026-11-08, détails
   ci-dessous) : ne rien tenter automatiquement pour ces pièces, les laisser visibles en `to_update`
   pour **traitement manuel par contre-passation** (annuler l'écriture fausse avec une pièce
   inverse, puis repasser la bonne — deux *nouvelles* pièces, qui repartent normalement dans le
   circuit `to_send` → `sent` ci-dessus, sans rien de spécifique à développer pour ça). Ce n'est pas
   une limite gênante en pratique : en comptabilité française, une écriture validée n'est de toute
   façon pas censée être modifiée en place une fois postée (immuabilité légale, cf. §4) — la
   contre-passation est la façon normale de corriger une erreur, pas une solution de contournement.
   **Piste explorée puis écartée (2026-11-08)** : un `PUT` ciblé sur l'écriture déjà envoyée, pour
   éviter à l'utilisateur de passer par une contre-passation manuelle. Deux obstacles rencontrés,
   l'un technique, l'autre structurel — **le second rend la piste non viable, indépendamment du
   premier** :
   - *Obstacle technique (adressage)* : à l'intérieur d'un `$batch`, seule une **clé OID littérale**
     (`entity('OID')`) est acceptée pour adresser une ressource — confirmé en direct le 2026-11-08,
     trois tentatives différentes avec un prédicat/clause (`entity(champ eq 'valeur')`, y compris
     sur `numeroPiece`) ou une collection sans clé, toutes rejetées avec `400 "Invalid entity
     selector (NULL)"` ou `"Get entity property require a single resource context"`. Seul le wiki
     officiel [Ressource (sdata)](https://frp.sage.fr/index.php/Ressource_(sdata)) montre un `PUT`
     par clé OID fonctionnant dans un `$batch` ; le `PUT` par prédicat n'y est montré que **hors**
     `$batch`. Ce point seul aurait pu être contourné en mémorisant l'OID `TImportEcritures` renvoyé
     à la création (`$location` de chaque ligne) pour le réutiliser au renvoi.
   - *Obstacle structurel (le bloquant réel)* : le classeur *"Structure Base de données Sage
     1000.xlsx"* (schéma des tables réellement persistées) ne liste **ni `TImportEcritures` ni
     `TSessionImport`** parmi ses ~28 tables — ce sont des objets de **staging transitoires**, pas
     des lignes durables en base (cohérent avec §6.3.4 : l'EXEC "relit" ces brouillons pour les
     transformer en véritables `TPIECE`/`TECRITURE`). Et la vraie écriture persistée ne référence
     que la **session** d'import pour sa traçabilité (`TPIECE.oidLot` → `TLOT.oidSessionImport`),
     **jamais la ligne `TImportEcritures` d'origine individuellement**. Donc même si un `PUT` sur
     l'OID `TImportEcritures` mémorisé était accepté par Sage après l'EXEC, rien dans la structure
     de données ne permettrait qu'il modifie l'écriture déjà comptabilisée — cet OID a
     vraisemblablement cessé d'exister en tant qu'objet interrogeable une fois le brouillon
     "consommé" par l'EXEC qui a suivi son premier envoi.
   **Conclusion** : abandon de la piste `PUT`, retour au comportement d'origine (`to_update` non
   traité automatiquement). Le code de mémorisation d'OID introduit puis retiré le même jour.

**Cron de rattrapage** (reprise de la demande initiale du besoin, toujours valable) : un job
quotidien qui relance le même traitement du point 3 pour couvrir le cas où le dernier envoi en
échec n'aurait pas été retenté faute de nouvelle validation.

### 6.2.2 Suppression ou remise en brouillon d'un `account.move` (ou `account.move.line`)

Sur `unlink()`, **avant** d'appeler `super().unlink()` :
- si `sage_sync_status in ('sent', 'to_update')` : **bloquer directement** (`UserError` explicite,
  ex. *"Cette écriture a déjà été envoyée à Sage et ne peut plus être supprimée ; il faut la
  contre-passer."*) — **sans tenter d'appel API** : cf. §4, aucune méthode de suppression n'existe
  vraisemblablement, un appel ne ferait qu'ajouter un aller-retour réseau pour un échec garanti.
- si la pièce n'a jamais été envoyée (`sage_sync_status` vide ou `to_send`) : suppression normale,
  rien à faire côté Sage.

**Même blocage sur `button_draft()` (ajouté le 2026-12-11, demande explicite)** : remettre en
brouillon une pièce `sent`/`to_update` est bloqué (`UserError`, même message que pour `unlink`,
pointant vers l'action "Extourner"/Reverse d'Odoo) **avant même** que l'utilisateur ait pu éditer
quoi que ce soit — plutôt que de laisser faire puis de marquer silencieusement la pièce
`to_update` après une nouvelle validation (ancien comportement). `button_draft` est le seul chemin
standard pour rendre les lignes d'une pièce postée à nouveau éditables : le bloquer ferme donc *a
priori* la seule porte d'entrée normale vers `to_update` — ce statut ne devrait plus apparaître en
usage normal, il reste comme filet de sécurité (`action_post`, point 2 ci-dessus) au cas où un
chemin non standard (écriture directe en base, script) contournerait ce bouton.

### 6.3 Mapping vers le `$batch`

### 6.3.1 En-tête de session (`cptimport/tsessionimport`)

| Champ Sage | Source Odoo / valeur |
|---|---|
| `Caption` | `<numeroPiece>-AAAAMMJJHHMMSSmmm-UUID` — préfixé par le numéro de pièce (demandé explicitement le 2026-12-11) ; un `$batch` complet, donc une session, par pièce (plus un seul lot partagé, §6.2.1 point 3). |
| `CompteEquilibre` | ~~Omis par défaut~~ **Champ supprimé entièrement le 2026-12-11** (demande explicite), avec `sage_compte_equilibre` : confirmé non structurellement obligatoire par test en direct (§9.2), jamais envoyé désormais. |

### 6.3.2 Ligne d'écriture (`cptimport/timportecritures`), une par `account.move.line` au solde non nul

| Champ Sage | Source Odoo |
|---|---|
| `SessionImport` | `{"$uuid": "<uuid de la session dans ce $batch>"}` |
| `codeJournal` | `move.journal_id.sage_journal_code` |
| `numeroPiece` | **Changé le 2026-12-11** : `str(move.id)` (identifiant technique Odoo, stable et jamais réutilisé) — plutôt que `move.name` (une séquence, susceptible en théorie d'être réinitialisée), vu l'exigence d'unicité dans la base Sage (§9.1). `move.name` reste porté par `LibellePiece`/`sInvoiceNumber` (ci-dessous). |
| `datePiece` | `move.date`, converti en datetime ISO-8601 complet. **Format changé le 2026-12-11** : minuit heure de Paris avec décalage explicite (`"<date>T00:00:00+01:00"` ou `+02:00` l'été, `zoneinfo.ZoneInfo('Europe/Paris')`) — plutôt que le suffixe `Z` UTC utilisé jusque-là, demandé explicitement et cohérent avec l'exemple fourni par l'utilisateur (`MC2I_INVOIC_...json`). Un format datetime complet reste nécessaire (confirmé empiriquement le 2026-11-08, une simple date `"AAAA-MM-JJ"` n'étant pas acceptée). |
| `dateEcheance` | `move.invoice_date_due` (ou `datePiece` si absent), même conversion. |
| `LibellePiece` | **Ajouté le 2026-12-11** : `move.name`, identique sur toutes les lignes de la pièce (cf. exemple `MC2I_INVOIC_...json`, où ce champ porte la même valeur que `numeroPiece`/`sInvoiceNumber` sur toutes les lignes — ici `move.name` puisque `numeroPiece` porte désormais l'identifiant technique). |
| `sInvoiceNumber` | **Ajouté le 2026-12-11** : `move.name`, identique sur toutes les lignes. |
| `referenceExterne` | **Ajouté le 2026-12-11** : `str(line.id)` (identifiant Odoo de l'`account.move.line`), propre à chaque ligne. |
| `compteGeneral` | `line.account_id.code` *(TODO (§0.2) : vérifier la correspondance avec le plan comptable Sage — réaligner les plans comptables Odoo/Sage si besoin, et paramétrer côté Sage quels comptes sont "auxiliarisables" (acceptent un `compteAuxiliaire`), cf. §4)* |
| `compteAuxiliaire` | selon `move.move_type` : `line.partner_id.sage_client_code` (client) ou `line.partner_id.sage_vendor_code` (fournisseur), **uniquement sur la ligne dont le compte est "collectif"** (`account_type` égal à `asset_receivable`/`liability_payable`) — **pas** simplement "porte un `partner_id`" : Odoo propage `partner_id` sur toutes les lignes d'une facture (y compris produit/TVA), pas seulement la ligne tiers ; envoyer `compteAuxiliaire` sur une ligne non collective fait échouer l'import côté Sage ("Le type de collectif Non du compte ... ne permet pas d'identifier le type du tiers", confirmé en bac à sable le 2026-11-08) |
| `modePaiement` | **Ajouté le 2026-12-11.** `move.preferred_payment_method_line_id.sage_mode_paiement`, **sur la ligne collectif uniquement** (même périmètre que `compteAuxiliaire`). `preferred_payment_method_line_id` (champ standard Odoo, `account_move.py`) lit déjà le bon sens : `partner.property_inbound_payment_method_line_id` pour une facture client, `property_outbound_payment_method_line_id` pour une facture fournisseur — un seul code suffit pour les deux sens. `sage_mode_paiement` est un **nouveau champ** sur `account.payment.method.line` (valeur Sage, ex. `"VIR"`, `"LCR"`, `"CHQ"`, `"PREL"` — vocabulaire différent du `code` interne Odoo type `"manual"`/`"sdd"`, pas de correspondance automatique). **Optionnel** : omis si la méthode de paiement n'a pas de correspondance configurée — pas de caractère obligatoire confirmé côté Sage (contrairement à l'axe/section analytique), donc pas bloquant si absent. Fonction exacte côté Sage (modules Banque/Paiement, Trésorerie) : catégorise l'échéance pour les bordereaux de règlement groupé et l'échéancier prévisionnel — non confirmé par une doc technique Sage FRP 1000 formelle, déduit de documentation produit et de retours terrain concordants (cf. discussion avec l'utilisateur, 2026-12-11). |
| `typeCompte` | `"X"` si la ligne est sur un compte collectif (`account_type` ∈ `asset_receivable`/`liability_payable`), `"G"` sinon — toujours renseigné, quel que soit le compte |
| `sens` | `"D"` si `line.balance > 0`, `"C"` sinon |
| `montant` | `abs(line.balance)` |
| `montantEnDevise` | *(TODO (§0.2) multi-devise : distinct de `montant` si devise pièce ≠ devise société)* |
| `deviseEcriture` | `move.currency_id.name` |
| `deviseTenueCompte` | `move.company_id.currency_id.name` |
| `etablissement` | `move.company_id.sage_etablissement_code` (cf. §5.2 — sert aussi de segment d'URL depuis le 2026-12-11, `sage_contract_code` supprimé) |
| `typeEcriture` | `"Brouillard"` (fixe, confirmé) |
| `typePiece` | **Client (`out_invoice`/`out_refund`)** : `"FC"` (facture client) — sauf si le tiers facturé est lui-même une société du groupe (`res.company.partner_id`), auquel cas `"FCI"` (facture client intragroupe) ; `"VA"` (avoir client) reste une hypothèse non confirmée, pas d'équivalent FCI confirmé pour un avoir intragroupe *(TODO)*. **Fournisseur (`in_invoice`/`in_refund`)** : voir liste complète et point ouvert ci-dessous. **Écriture diverse (`entry`)** : `"OD"` — ajouté le 2026-11-08 (audit) ; la portée (§6.2.1 point 0) couvrait déjà ce type de pièce mais ce mapping ne l'avait pas, ce qui envoyait un `typePiece: null` à Sage pour toute écriture diverse sur un journal activé. |
| `libelleEcriture` | `line.name` ou `move.ref` ou `move.name`, **tronqué à 128 caractères** (limite confirmée empiriquement sur le bac à sable par bissection le 2026-11-08 : au-delà, l'EXEC échoue avec un message générique "(TranBatch) Erreur de transaction :1" sans rapport avec le vrai contenu, aucune limite documentée officiellement — ni les retours à la ligne ni les caractères spéciaux ne sont en cause, uniquement la longueur) |
| `urlScanPiece` | URL de la fiche Odoo de la facture — cf. détail ci-dessous |

**Ligne(s) d'analytique — implémenté le 2026-12-11.** Constaté le 2026-12-10/11 sur un test en
direct réussi : pour une ligne sur un compte de classe 6/7 (`line.account_id.code[:1]` ∈
`SAGE_ANALYTIC_ACCOUNT_CLASS_PREFIXES`, extensible à `'2'` pour les immobilisations), une
**seconde** ligne `cptimport/timportecritures` est envoyée juste après, même `montant`/`sens`,
mais `typeCompte: "A"` (au lieu de `"G"`/`"X"`) et portant `axeAnalytique`/`sectionAnalytique`.
**Clarifié explicitement par l'utilisateur : aucun rapport avec l'analytique Odoo** — c'est une
valeur technique par défaut exigée par Sage, pas une ventilation comptable réelle ; la source est
donc deux nouveaux champs fixes sur le journal (`journal_id.sage_axe_analytique`/
`sage_section_analytique`, §5.1), pas `line.analytic_distribution`. Si l'un des deux champs
manque sur le journal concerné alors qu'une ligne classe 6/7 se présente : la construction de la
pièce échoue (`UserError`, cohérent avec le choix fait sur `CompteEquilibre`) plutôt que d'envoyer
une ligne analytique incomplète que Sage rejetterait.

~~**TODO (§0.1)** : vérifier s'il faut ajouter un champ sur la ligne d'écriture portant la TVA
(`line.tax_ids`) pour lui donner un code de TVA côté Sage (type `codeTVA`/`compteTVA`, non
identifié pour l'instant)~~ **Implémenté le 2026-12-11 : `profilTVA`.** Piste trouvée via un
échange officiel Sage sur le forum Community Hub FRP 1000 V9 (*"Code TVA lié à un profil TVA ?"*) :
le profil de TVA est rattaché au compte HT, et détermine le compte de TVA (classe 4) associé côté
Sage. Deux nouveaux champs :
- `account.tax.sage_profil_tva_ht` — profil envoyé sur la ligne **HT** (classe 6/7) portant cette
  taxe. N'est envoyé que si **une seule** taxe s'applique à la ligne (`len(line.tax_ids) == 1`) —
  ambigu sinon, **omis et loggué explicitement** (`_logger.warning`, demandé explicitement) plutôt
  que de deviner.
- `account.tax.repartition.line.sage_profil_tva` — profil envoyé sur la ligne de **TVA elle-même**
  (`line.tax_repartition_line_id`), au niveau de la répartition précise plutôt que de la taxe
  entière : une même taxe peut avoir besoin de deux profils différents pour sa part déductible et
  sa part collectée (cas d'une TVA intracommunautaire autoliquidée, cf. exemple
  `MC2I_INVOIC_...json` : `"TDITN"` sur la ligne HT 628108, `"TCITN2"` sur une des deux lignes de
  TVA 445613/445714).

Les deux champs sont **optionnels** : `profilTVA` n'est structurellement pas confirmé obligatoire
côté Sage (contrairement à l'axe/section analytique) — omis silencieusement (sauf cas ambigu
ci-dessus, qui lui est loggué) si rien n'est configuré, pas de construction en échec.

**Types de pièce côté fournisseur, liste complète relevée sur l'IHM Sage (2026-11-08)** :

| Code | Libellé |
|---|---|
| `AF` | Avoir fournisseurs |
| `FF` | Factures fournisseurs |
| `FFI` | Factures fournisseurs intragroupe |
| `FFM` | Facture fournisseurs sans BAP |
| `FFS` | Fact. four. SST |
| `FFTVA` | Facture Fournisseur de TVA |
| `OD` | Opérations diverses |
| `REP` | Reprise Ciel |
| `TVA` | Pièce avec TVA |

**Implémenté** : `in_invoice` → `"FF"` (facture fournisseur) sauf si le tiers est lui-même une
société du groupe, auquel cas `"FFI"` (facture fournisseur intragroupe) — même logique que FC/FCI
côté client, via `_sage_is_intragroup_partner()`. `in_refund` → `"AF"` (avoir fournisseur).

**TODO (§0.1) à trancher avec Mercuria/MC2I** : un **avoir fournisseur intragroupe** doit-il porter le type
`"FFI"` (comme son équivalent facture) ou rester `"AF"` (comme un avoir fournisseur normal) ? Pas
d'équivalent "avoir intragroupe" dans la liste IHM ci-dessus, donc pas implémenté pour l'instant —
`in_refund` reste toujours `"AF"` quel que soit le tiers en attendant cette clarification. Reste
aussi à déterminer le critère de choix pour `FFM`/`FFS`/`FFTVA`, non identifié pour l'instant.
**Code journal confirmé** : `HA` (achats), cf. §8.

**`urlScanPiece`** (champ libre côté Sage, aucun contrôle de format — confirmé par Mercuria :
*"aucun contrôle champ libre"*) : trois options envisagées, **l'option A retenue par défaut pour
l'instant** :

- **(A, retenue) URL de la page Odoo de l'écriture**, ex.
  `https://tfp.tasmane.com/odoo/account.move/25816`. Avantage : toujours disponible, ne dépend
  d'aucune pièce jointe. Inconvénient : nécessite d'être connecté à Odoo pour l'ouvrir.
  **Implémentation (changée le 2026-12-11, demande explicite)** :
  `move.get_base_url() + '/odoo/account.move/%s' % move.id` — la route générique
  `/odoo/<model>/<res_id>` (Odoo 17+, résout directement sur la fiche du modèle demandé, sans
  dépendre d'un ID d'action). Précédemment implémenté via la route `/mail/view?model=...&res_id=...`
  (choisie à l'origine car déjà utilisée par les notifications email d'Odoo pour ce même besoin,
  cf. historique git) — remplacée à la demande explicite de l'utilisateur par la route canonique
  `/odoo/<model>/<res_id>`.
- **(B, écartée) URL du PDF de la pièce** (ex.
  `https://tfp.tasmane.com/web/content/4256?filename=...&unique=...`). Inconvénients qui l'écartent
  pour l'instant : erreur affichée si la personne n'est pas déjà connectée, la pièce jointe n'est
  pas toujours persistée pour les factures clients, et certains cas ont plusieurs PDF justificatifs
  (laquelle choisir ?).
- **(C, écartée) URL de stockage externe, hors Odoo** : pérenne même en cas d'abandon d'Odoo ou de
  changement de domaine — mais aucune solution de stockage externe n'est en place aujourd'hui, pas
  de quoi l'implémenter dans l'immédiat.

**Piste écartée (2026-12-12) : envoyer le document (PDF de la facture) lui-même, pas seulement son
URL.** Recherche menée sur la doc officielle SData (spec générique
[sage.github.io/SData-2.0](https://sage.github.io/SData-2.0/), notamment §3.8 "Resource Payload"),
sur le vieux client JS officiel Sage (`SDataJavaScriptClientLib`, grep complet du dépôt : aucune
trace de `binary`/`media`/`attachment`/`multipart`/`upload`, seuls content-types gérés
`application/json` et `application/atom+xml;type=entry`) et sur le catalogue d'entités/ressources
FRP 1000 (page [`Ressource (sdata)`](https://frp.sage.fr/wiki1000/index.php/Ressource_(sdata)) :
les types de propriété qu'un `$schema` peut déclarer sont `string`/`int`/`boolean`/`double`/
référence/liste — aucun type binaire ; catalogue des 41 pages `Catégorie:SData` : aucune entrée
"document"/"pièce jointe"). Conclusion : **ni le protocole SData générique, ni l'API REST FRP 1000,
n'exposent de mécanisme de ressource binaire/média** (pas d'équivalent au "media link entry"
OData). Le seul objet qui porte réellement un contenu binaire côté Sage est
`TdbfAttachementDescriptor` (`Content.AsBase64Binary`), mais il est documenté comme **classe non
persistante**, utilisée uniquement pour joindre un fichier à un message dans les "Boîtes à messages
(DSM)" — du code serveur Delphi-like exécuté dans un script DSM, jamais une classe du modèle
requêtable en HTTP. Donc pas de voie `$batch`/SData pour stocker un PDF dans Sage ; seule l'option A
ci-dessus (URL de la fiche Odoo) reste utilisable depuis ce connecteur.

### 6.3.3 Exécution (`cptimportmouvement/TProcessusPlanifImport/Executer`)

| Champ Sage | Valeur |
|---|---|
| `$resource.codeSessionInf` | le même `Caption` que la session (§6.3.1), en toutes lettres |
| `$resource.codeSessionSup` | idem |
| `$resource.importerExterne` | `true` |
| `$` (sur cette opération) | `{"$transaction": ["commit"]}` |

### 6.3.4 Exemple complet

Facture `INV/2027/0001` (`move.id = 25816`), journal `VT` (Sage `sage_journal_code = "VTE"`),
client `TOTAL` dont `sage_client_code = "411TOTAL"`, 2 lignes : 100,00 € compte 706000 (`line.id =
83001`), 100,00 € compte 411000 (`line.id = 83002`) (TVA ignorée pour simplifier l'exemple).
Journal configuré avec `sage_axe_analytique = "AXE"` / `sage_section_analytique = "SEC-TEST"` →
le compte 706000 (classe 7) génère une ligne `A` en plus de sa ligne `G` (§6.3.2). **Mis à jour le
2026-12-11** : un `$batch` par pièce (§6.2.1 point 3), `Caption` préfixé par `move.name`,
`numeroPiece` = identifiant Odoo (pas `move.name`), `datePiece`/`dateEcheance` avec décalage
horaire Paris, `LibellePiece`/`sInvoiceNumber`/`referenceExterne` ajoutés.

```json
POST {endpoint}/compta/server/sdata/MC2I/$batch
{
  "$": {"$transaction": ["atomic"]},
  "$resources": [
    {
      "$httpMethod": "POST",
      "$url": "cptimport/tsessionimport",
      "$uuid": "session",
      "Caption": "INV/2027/0001-20270115143022017-8f3b2c1a9d4e4f6ab2c1e9d4e4f6ab2c"
    },
    {
      "$httpMethod": "POST",
      "$url": "cptimport/timportecritures",
      "SessionImport": {"$uuid": "session"},
      "codeJournal": "VTE",
      "numeroPiece": "25816",
      "LibellePiece": "INV/2027/0001",
      "sInvoiceNumber": "INV/2027/0001",
      "referenceExterne": "83002",
      "datePiece": "2027-01-15T00:00:00+01:00",
      "dateEcheance": "2027-02-14T00:00:00+01:00",
      "compteGeneral": "411000",
      "compteAuxiliaire": "411TOTAL",
      "typeCompte": "X",
      "sens": "D",
      "montant": 100.0,
      "montantEnDevise": 100.0,
      "deviseEcriture": "EUR",
      "deviseTenueCompte": "EUR",
      "etablissement": "ETS1-S01",
      "typeEcriture": "Brouillard",
      "typePiece": "FC",
      "libelleEcriture": "INV/2027/0001",
      "urlScanPiece": "https://tfp.tasmane.com/odoo/account.move/25816"
    },
    {
      "$httpMethod": "POST",
      "$url": "cptimport/timportecritures",
      "SessionImport": {"$uuid": "session"},
      "codeJournal": "VTE",
      "numeroPiece": "25816",
      "LibellePiece": "INV/2027/0001",
      "sInvoiceNumber": "INV/2027/0001",
      "referenceExterne": "83001",
      "datePiece": "2027-01-15T00:00:00+01:00",
      "dateEcheance": "2027-02-14T00:00:00+01:00",
      "compteGeneral": "706000",
      "typeCompte": "G",
      "sens": "C",
      "montant": 100.0,
      "montantEnDevise": 100.0,
      "deviseEcriture": "EUR",
      "deviseTenueCompte": "EUR",
      "etablissement": "ETS1-S01",
      "typeEcriture": "Brouillard",
      "typePiece": "FC",
      "libelleEcriture": "INV/2027/0001",
      "urlScanPiece": "https://tfp.tasmane.com/odoo/account.move/25816"
    },
    {
      "$httpMethod": "POST",
      "$url": "cptimport/timportecritures",
      "SessionImport": {"$uuid": "session"},
      "codeJournal": "VTE",
      "numeroPiece": "25816",
      "LibellePiece": "INV/2027/0001",
      "sInvoiceNumber": "INV/2027/0001",
      "referenceExterne": "83001",
      "datePiece": "2027-01-15T00:00:00+01:00",
      "dateEcheance": "2027-02-14T00:00:00+01:00",
      "compteGeneral": "706000",
      "typeCompte": "A",
      "axeAnalytique": "AXE",
      "sectionAnalytique": "SEC-TEST",
      "sens": "C",
      "montant": 100.0,
      "montantEnDevise": 100.0,
      "deviseEcriture": "EUR",
      "deviseTenueCompte": "EUR",
      "etablissement": "ETS1-S01",
      "typeEcriture": "Brouillard",
      "typePiece": "FC",
      "libelleEcriture": "INV/2027/0001",
      "urlScanPiece": "https://tfp.tasmane.com/odoo/account.move/25816"
    },
    {
      "$": {"$transaction": ["commit"]},
      "$httpMethod": "EXEC",
      "$url": "cptimportmouvement/TProcessusPlanifImport/Executer",
      "$uuid": "processus",
      "$resource": {
        "codeSessionInf": "INV/2027/0001-20270115143022017-8f3b2c1a9d4e4f6ab2c1e9d4e4f6ab2c",
        "codeSessionSup": "INV/2027/0001-20270115143022017-8f3b2c1a9d4e4f6ab2c1e9d4e4f6ab2c",
        "importerExterne": true
      }
    }
  ]
}
```

Réponse (exemple officiel du PDF wiki1000, sur un lot de plusieurs pièces — reproduit tel quel pour
montrer la forme, pas spécifique à l'exemple `TOTAL` ci-dessus) :

```json
{
  "$baseUrl": "http://localhost:8080/sdata/l1000/-/-/",
  "$title": "$batch - -",
  "$resources": [
    { "$httpStatus": 201, "$httpMethod": "POST", "$httpMessage": "Created",
      "$location": ".../cptimport/-/TSessionImport('...')" },
    { "$httpStatus": 201, "$httpMethod": "POST", "$httpMessage": "Created",
      "$location": ".../cptimport/-/TImportEcritures('...')" },
    { "...": "une entrée 201 Created par ligne d'écriture ..." },
    {
      "$httpStatus": 200,
      "$httpMethod": "EXEC",
      "$httpMessage": "Executed",
      "$url": "cptimportmouvement/TProcessusPlanifImport/Executer",
      "$uuid": "processus",
      "result": 0,
      "$messages": [
        "Importation de la session \"Session import par API - 13\"",
        "Erreur d'importation : lignes 1-:1",
        "Le solde de la pièce AC2019/01-000186 doit être nul en devise de tenue, de reporting et en devise de transaction (Lot n°251).",
        "Enregistrement pièce n° AC2019/01-000187",
        "Enregistrement pièce n° AC2019/01-000188",
        "Enregistrement pièce n° AC2019/01-000189",
        "Enregistrement pièce n° AC2019/06-000046",
        "Traitement terminé."
      ]
    }
  ],
  "$batch": { "$httpStatus": 200, "$httpMessage": "OK", "$milliseconds": "2344,0533" }
}
```

**⚠️ Point de confusion fréquent à la lecture de cette réponse** : on voit `201 Created` pour
*chaque* ligne d'écriture, y compris celles de la pièce `AC2019/01-000186` qui finit pourtant
rejetée plus bas. Ce n'est pas contradictoire — ce sont **deux étapes distinctes, sur deux objets
différents** :

1. **Les `POST` (`201 Created`)** créent des lignes de **staging/brouillon d'import**
   (`TImportEcritures`) : du simple stockage de données brutes en attente. **Aucun contrôle
   comptable n'a lieu à ce stade** (pas de vérification d'équilibre, de compte valide, etc.) —
   d'où le succès systématique, y compris pour la pièce qui sera rejetée ensuite.
2. **L'`EXEC` qui suit** (`TProcessusPlanifImport/Executer`) est l'étape qui **relit** ces lignes
   stockées, les regroupe par pièce (`numeroPiece`), et **tente de les transformer en véritables
   écritures comptables**. C'est seulement à ce moment, et uniquement à ce moment, que le contrôle
   métier (équilibre, etc.) s'applique — pièce par pièce, reporté uniquement en texte dans
   `$messages` de cette seule opération, jamais via un `$httpStatus` par ligne.

Donc : `201 Created` = "j'ai bien stocké tes données brutes en brouillon", **pas** "ton écriture
comptable est passée". Le verdict réel (acceptée/rejetée) n'existe que dans `$messages` de l'`EXEC`.

**Ce que ça change pour le plan §6.2.1** : le `"$batch": {"$httpStatus": 200}` final ne reflète que la
réussite **technique** de l'appel HTTP (tout a été reçu et traité, y compris le stockage en
brouillon) — **pas** que toutes les pièces ont été comptabilisées. Dans cet exemple, la pièce
`AC2019/01-000186` est **rejetée** (solde non nul) à l'étape `EXEC`, alors que les 4 autres pièces
du même lot (`...-000187`, `...-000188`, `...-000189`, `...-000046`) sont **acceptées et
enregistrées**, dans le *même* appel `$batch` avec `"$transaction": ["atomic"]` au niveau racine.
Autrement dit : la directive `atomic` garantit l'atomicité de l'étape 1 (création des brouillons,
tous `POST`, tous `201`), mais **pas** celle du traitement métier de l'étape 2 (`EXEC`), qui
accepte/rejette **chaque pièce indépendamment** — cohérent avec le fait que l'exécution se fait
justement après avoir *commit* la transaction (`"$": {"$transaction": ["commit"]}` sur l'opération
`EXEC`, cf. §3), précisément parce qu'elle ne peut pas tourner sous une transaction encore ouverte.

**Conséquence sur §6.2.1, point 3 — description historique, depuis supersedée le 2026-12-11 (cf.
plus bas) : raisonnement conservé car il explique toujours pourquoi `$batch.$httpStatus` seul ne
suffit pas.** Tant que plusieurs pièces partageaient une session/un `$batch` (design abandonné), il
fallait **parser `$messages`** de la ressource `EXEC` et faire correspondre chaque pièce
individuellement :
- une ligne `"Enregistrement pièce n° <numeroPiece>"` → la pièce correspondante (celle dont
  `move.name == <numeroPiece>`) passe à `sent` ;
- une pièce mentionnée dans un message d'erreur (`"Erreur d'importation : ... pièce <numeroPiece>
  ..."`) → reste `to_send`, erreur loguée pour cette pièce précisément (pas pour tout le lot) ;
- une pièce du lot qui n'apparaît dans **aucun** message (ni succès ni erreur) : cas à ne pas
  ignorer silencieusement — logguer un avertissement explicite ("pièce envoyée mais absente de la
  réponse, statut indéterminé"), la laisser `to_send` par prudence plutôt que de supposer un succès.
Depuis le passage à un `$batch` par pièce (§6.2.1 point 3), il n'y a plus qu'une seule pièce par
réponse : plus besoin de corréler nommément (cf. plus bas).

Le format exact de ces messages ("Enregistrement pièce n° X", "Erreur d'importation : ... pièce Y
...") est celui observé dans l'exemple officiel — à reconfirmer sur ce dossier MC2I avant de figer
le parsing (regex), la formulation pouvant varier selon la version/langue de l'installation.

**🟢 Divergence critique confirmée sur ce dossier (test en direct, 2026-12-10/11, cf. `test6.py`,
réponse HTTP 201) — corrigée le 2026-12-11.** `numeroPiece` envoyé : `"26/11/FAC0001"`. Message de
succès reçu : `"Enregistrement pièce n° TSM-2026-11-VT-00005"` — **pas** le `numeroPiece` envoyé,
mais un numéro **généré par Sage** (établissement + période + code journal + séquence). Dans
l'exemple officiel du PDF ci-dessus, le message de succès répète le `numeroPiece` envoyé tel quel
(`AC2019/01-000187`, cohérent avec l'erreur qui cite `AC2019/01-000186`) — mais ce n'est
manifestement **pas le comportement de ce dossier MC2I/TSMN** : on ne peut donc pas corréler un
succès nommément à une pièce sur ce dossier.

**Fix retenu, en deux temps.** Un premier correctif (même jour) avait gardé le lot partagé et
corrélé les pièces par comptage (messages d'erreur citant nommément le `numeroPiece`, messages de
succès comptés globalement) — fonctionnel mais jugé "hyper compliqué pour rien" à la relecture, et
pour cause : toute la complexité venait de devoir corréler plusieurs pièces dans une seule réponse.
**Fix final (demande explicite, 2026-12-11) : un `$batch` distinct par pièce** (`_sage_send_one`,
`account_move.py`, §6.2.1 point 3) — supprime le besoin même de corréler : une réponse ne concerne
jamais qu'une seule pièce, donc la seule présence d'un message "Enregistrement pièce n° ..."
suffit à conclure au succès de *cette* pièce, peu importe le numéro qu'il cite. Coût accepté : un
appel HTTP par pièce au lieu d'un seul pour tout le lot. Tests :
`test_process_pending_batch_marks_sent_despite_sage_own_piece_number`,
`test_process_pending_batch_one_rejected_piece_does_not_block_the_other`,
`test_process_pending_batch_sends_one_batch_per_piece`.

---

## 7. Objet : tiers (`res.partner`)

Regroupe tout ce qui concerne cet objet — modèle, faits générateurs CRUD, mapping vers
`gentiers/TTiers`, résolution et création sur Sage — plutôt que de l'éparpiller sur plusieurs
chapitres (réorganisation du 2026-11-08, aucun contenu perdu : anciennement éclaté entre "Modèle"
5.2, "Faits générateurs (res.partner)" 6bis, "Mapping tiers comptables" 7bis, "Résolution et
création des tiers" 8).

### 7.1 `res.partner` (surcharge)

| Champ | Type | Rôle |
|---|---|---|
| `sage_client_code` | `Char(readonly=True)` | "Code tiers Sage client" — code du rôle `TClient` sur Sage. |
| `sage_vendor_code` | `Char(readonly=True)` | "Code tiers Sage fournisseur" — code du rôle `TFournisseur` sur Sage. |
| `sage_client_code_validated_date` / `sage_vendor_code_validated_date` | `Date(readonly=True)` | **Ajoutés le 2026-12-14** (transition T1 2027, §0.2 point 13) — valorisés uniquement quand Sage a réellement confirmé le code correspondant ; vidés automatiquement si le champ code est réécrit sans cette date dans le même appel (`write()`). |

**`readonly=True` sur la définition du champ** (modèle), pas seulement un `readonly="1"` posé dans
telle ou telle vue — garantit qu'**aucune vue formulaire**, actuelle ou future, ne pourra jamais le
rendre éditable par erreur (vue qu'on oublierait de marquer readonly, vue tierce héritée, etc.).

**`tracking=True` ajouté le 2026-12-14** (demandé explicitement) sur les quatre champs ci-dessus :
chaque changement de valeur est tracé dans le chatter du tiers (`res.partner` hérite déjà de
`mail.thread` côté cœur Odoo), même logique que `sage_sync_status` sur `account.move`.

**Attention, ce que `readonly=True` ne garantit PAS** : c'est une consigne d'affichage pour les vues
Odoo, pas une protection ORM — un `write()` direct par code serveur, un appel RPC, ou un import de
données peut toujours modifier le champ malgré `readonly=True` sur sa définition. Le code du
connecteur (cascade §7.4.2, création §7.4.4) s'appuie donc normalement sur un simple `write()` serveur
(pas de contournement nécessaire, le `readonly` ne le bloque pas).

**Protection ORM ajoutée : `sage_client_code` et `sage_vendor_code` dans `PROTECTED_FIELD_LIST`**
(`project_accounting/models/res_partner.py`, sur le même modèle que `l10n_fr_einvoicing_extra` qui
étend déjà cette liste) — une fois le tiers "protégé" (déjà facturé, cf.
`_precompute_protected`), seul un utilisateur du groupe `account.group_account_user` (ADV) peut
modifier ces deux champs, comme le reste des données comptables du tiers. `sage_connector` dépend
donc maintenant de `project_accounting`.

**Boutons de résolution manuelle réservés à la comptabilité** (corrigé le 2026-11-08, audit) : les
boutons "Rechercher / créer le code client/fournisseur" portent désormais `groups=
"account.group_account_user"` dans les 3 vues (`views/res_partner_views.xml`), **et** la méthode
`_sage_resolve_button` revérifie elle-même `self.env.user.has_group(...)` et lève une `AccessError`
sinon — le `groups=` d'une vue ne fait que masquer le bouton côté UI, il ne bloque pas un appel
direct à l'action, donc la vraie protection est le contrôle serveur, pas la vue. Avant ce correctif,
n'importe quel utilisateur avec accès en écriture sur `res.partner` pouvait déclencher une
recherche/écriture Sage via ces boutons, hors de tout contrôle comptable.

**Pas de conflit en pratique** : la recherche automatique (§7.4.1 point 1) se déclenche à la
validation d'une pièce comptable, qu'un non-ADV ne peut de toute façon pas confirmer — la question
d'un blocage par `PROTECTED_FIELD_LIST` sur cette écriture ne se pose donc pas.

Pas de champ "code tiers maître" distinct : avec la convention retenue en §7.4.4 (`411`/`401` +
racine métier), le `TTiers.code` d'un rôle est directement `sage_client_code` ou
`sage_vendor_code` — un même tiers Odoo peut correspondre à deux `TTiers` Sage différents selon le
rôle (observé en conditions réelles : `411TASMANE` et `401TASMANE` ne sont pas le même enregistrement
`TTiers`). `sage_client_code`/`sage_vendor_code` suffisent donc, pas besoin d'un troisième champ.

### 7.2 Faits générateurs (CRUD)

Les 4 opérations CRUD, une par une.

### 7.2.1 Create

**Rien.** Aucune recherche, aucun appel API à la création d'un `res.partner`. La résolution du tiers
sur Sage (cascade §7.4.2, création §7.4.4) n'est déclenchée qu'à la validation de la **première**
écriture comptable concernant ce tiers qui doit être envoyée à Sage au regard du paramétrage du
journal (§7.4.1 point 1, §6.2.1 point 1) — jamais à la création du contact lui-même, qui peut très bien
exister dans Odoo sans jamais donner lieu à une facture sur un journal connecté à Sage.

### 7.2.2 Read

**Rien.** Mentionné pour mémoire (liste complète des 4 opérations CRUD) — aucune logique
particulière n'est nécessaire en lecture.

### 7.2.3 Write

**Rien.** `write()` ne déclenche aucun appel API, ni recherche (§7.4.2) ni mise à jour (`PUT`), même
sur un tiers déjà résolu côté Sage.

**Pourquoi pas de push automatique** : le même tiers Sage (même `TTiers`) peut être partagé entre
plusieurs entités du groupe (Groupe AF, mc2I, ...), chacune pouvant avoir sa propre vision à jour de
la fiche (adresse, raison sociale, SIREN...). Un `PUT` déclenché automatiquement depuis Odoo à
chaque modification locale écraserait silencieusement une donnée saisie entre-temps par une autre
entité, sans qu'aucun des deux systèmes ne soit réellement "propriétaire" du champ modifié — il n'y
a pas de règle fiable pour arbitrer entre les deux sources. Une fois un tiers résolu (code client et/
ou fournisseur renseigné), **Sage redevient donc la seule source de vérité pour la fiche tiers** ;
Odoo ne la met plus à jour après coup, seule la création initiale (§7.4.4) ou un rattachement manuel
(§7.4.1 point 2) écrivent sur `TTiers`.

**Conséquence : Odoo peut être désynchronisé d'une donnée changée côté Sage** (code tiers, raison
sociale, SIREN, adresse...) sans que rien ne le signale. Accepté pour l'instant, par symétrie avec
l'engagement réciproque de non-modification déjà posé pour les écritures (§2) : Odoo ne relit
jamais la fiche tiers après résolution, donc une divergence ne provoque aucun comportement incorrect
(l'écriture continue de référencer le même code tiers Sage, qui reste valide), seulement un
affichage local (nom, adresse...) potentiellement obsolète. **Point ouvert** : si cet écart doit un
jour être détecté ou corrigé, ce sera une évolution à spécifier séparément — pas traité ici. Options
envisageables, du plus léger au plus lourd :

1. **Rien (statu quo)** : on accepte la divergence silencieuse. Simple, mais aucune visibilité si un
   tiers change radicalement côté Sage (ex. renommage après fusion).
2. **Réimport périodique en lecture seule** (cron nocturne) : relire `caption`/adresse/SIRET/TVA des
   tiers déjà résolus côté Sage et les réécrire côté Odoo (sens inverse de l'ancien push). Risque
   symétrique inverse de celui qu'on vient d'éliminer : Odoo écraserait alors une modification locale
   faite entre-temps dans Odoo. À réserver aux champs considérés non modifiables dans Odoo une fois
   le tiers résolu (à imposer via `readonly` le cas échéant).
3. **Alerte de divergence sans réécriture** : cron qui compare périodiquement (nom, SIRET, TVA) et
   pose une activité/notification Odoo sur la fiche concernée en cas d'écart, sans toucher aux
   données. Pas de risque d'écrasement, mais demande un traitement manuel à chaque alerte — à
   dimensionner selon le volume de tiers partagés réellement concerné.
4. **Ne suivre qu'un sous-ensemble critique de champs** : par exemple seulement le code tiers Sage
   (`sage_client_code`/`sage_vendor_code`) et son existence (tiers supprimé/désactivé côté Sage) —
   les champs "cosmétiques" (adresse, nom) restent volontairement non surveillés, car c'est surtout
   une rupture du lien (code invalide) qui casserait réellement l'export d'écritures, pas une
   adresse obsolète. Combinable avec l'option 3 (alerte ciblée sur ces champs critiques uniquement).

Si un besoin de resynchronisation Odoo → Sage apparaît malgré tout, ce sera un bouton manuel explicite
(action volontaire de l'utilisateur), jamais un déclenchement implicite sur `write()`.

### 7.2.4 Unlink (delete)

**Ne devrait jamais arriver** : la politique est d'archiver les `res.partner`
(`active = False`), pas de les supprimer. Mais même si une suppression survenait malgré tout :
**aucun appel à l'API Sage** — ni tentative de suppression, ni blocage de la suppression Odoo. Motif
explicite : le tiers Sage (`TTiers`/`TClient`/`TFournisseur`) peut être référencé/utilisé par une
autre entité de l'alliance, pas exclusivement par ce `res.partner` Odoo précis — le supprimer côté
Sage pourrait casser autre chose en dehors du périmètre de ce connecteur. Donc : pas de surcharge
`unlink()` nécessaire côté connecteur pour `res.partner` (contrairement à `account.move`, où le
blocage est au contraire indispensable, cf. §6.2.2) — la suppression Odoo, si elle se produit, suit
son cours normal, sans aucune interaction avec Sage.

### 7.3 Mapping vers `gentiers/TTiers`

En miroir du §6.3, mais pour la création/mise à jour d'un tiers plutôt qu'une écriture. Structure
confirmée par le PDF officiel wiki1000 "Creation d'un fournisseur (API)" (cf. §3) — voir aussi
§7.4.4 pour le `$batch` complet de création (session unique POST + EXEC
`creerClient`/`creerFournisseur`).

### 7.3.1 Champs envoyés (création `POST` et mise à jour `PUT` — même payload)

| Champ Sage | Source Odoo | Remarque |
|---|---|---|
| `code` | voir §7.4.4 (convention `411`/`401` + racine métier) | Uniquement à la création — un `PUT` cible la ressource existante par son OID, pas par `code`, donc ce champ n'a plus à être renvoyé sur une mise à jour *(TODO (§0.2) : confirmer qu'un `PUT` partiel sans `code` est accepté, ou s'il faut le renvoyer identique)*. |
| `caption` | `partner.name` (personne morale) ou `("%s %s" % (partner.first_name or '', partner.name or '')).strip()` (personne physique) | Ne réutilise **pas** `partner.complete_name`/`_get_complete_name()` de `taz-common` (décision du 2026-11-08, audit) : ce champ préfixe le nom par la société mère pour un contact rattaché (`"Société, Nom"`), ce qui serait incorrect comme caption Sage — sémantique différente, pas un simple doublon de code. |
| `sitesList[0].code` | `"PRINCIPAL"` (fixe) | Un seul site géré pour l'instant — pas de notion d'adresses de livraison/facturation distinctes côté Odoo dans ce mapping. |
| `sitesList[0].caption` | `partner.name` | |
| `sitesList[0].adresse.nomRueVoie` | `partner.street` | |
| `sitesList[0].adresse.complementAdresse` | `partner.street2` | Ajouté le 2026-11-08 — **confirmé par un appel API réel** (absent de l'exemple officiel wiki1000, qui ne montre qu'une adresse sur une seule ligne, mais accepté en pratique). |
| `sitesList[0].adresse.indicationDistribution` | `partner.street3` (champ `taz-common`) | Ajouté le 2026-11-08 — **confirmé par un appel API réel**, même logique que `complementAdresse` ci-dessus. |
| `sitesList[0].adresse.ville` | `partner.city` | |
| `sitesList[0].adresse.codePostal` | `partner.zip` | |
| `sitesList[0].adresse.pays` | `{"$url": "TPays(code eq '<code pays Odoo>')"}` | Le code ISO alpha-2 Odoo brut (`partner.country_id.code`, ex. `"FR"`) est envoyé tel quel, sans table de correspondance. **Pour la France, confirmé fonctionnel en direct** (créations `CHRISTIAN DIOR COUTURE_TER`/`_QUATER`, 2026-11-08, `pays: {"$url": "TPays(code eq 'FR')"}"`, statut 201) — malgré l'exemple officiel wiki1000 qui montre `"FRF"` pour la France (§3, §7.4.4). *(TODO (§0.2) restant : seule la France a été testée — à vérifier au cas par cas pour les autres pays avant de considérer ce point définitivement clos.)* |
| `codeSIRET` | `partner.siret` | Envoyé uniquement si renseigné côté Odoo (`_sage_build_payload`, implémenté le 2026-11-08) — absent du payload sinon, pas de valeur vide envoyée. **En pratique ce champ (ainsi que `noSiren` et `numeroTVACEE` ci-dessous) est toujours renseigné lors d'une création**, puisque le wizard de création bloque la validation si l'un des trois est vide sur la fiche Odoo (bandeau d'avertissement + bouton "Valider" inactif — cf. **Pré-requis bloquant avant la création** en §7.4.4). Ce contrôle ne s'applique pas au `PUT` de mise à jour (§7.3.3), seulement à la création initiale. **Limitation Sage confirmée (2026-11-08)** : à la création, Sage **tronque systématiquement le SIRET envoyé à ses 9 premiers chiffres** (= le SIREN), quel que soit le SIRET réellement transmis, et quel que soit son emplacement dans le payload (testé à la racine du `TTiers` *et* dans `sitesList[0].adresse` — même résultat dans les deux cas). Constat fait en relisant en direct (lecture seule) le tiers créé `401CHRISTIANDIORCOUTURE_TER`/`_QUATER` : payload envoyé avec `codeSIRET = "61203583200049"`, valeur relue sur Sage = `codeSIRET = codeSIRET_Exp = "612035832"` (= `noSiren`). `noSiren` et `numeroTVACEE` envoyés dans le même `$batch`, eux, sont bien conservés tels quels. Les champs `estCodeSIRETValide`/`peutCreerEtabAPISiren` présents sur la réponse suggèrent que Sage recalcule/valide le SIRET à partir du SIREN (résolution d'établissement) au lieu de conserver la valeur transmise — comportement côté Sage, pas un défaut de notre payload. **Ajouté à la liste des questions pour MC2I (§3)** : demander si un autre champ ou mécanisme permet d'enregistrer le SIRET complet (14 chiffres) sur un tiers. |
| `noSiren` | `partner.siren` | Même champ que le critère de recherche SIREN (§7.4.2). **Envoyé uniquement si renseigné**, même logique que `codeSIRET`. |
| `numeroTVACEE` | `partner.vat` (TVA intracom) | Confirmé accepté en écriture, au même endroit qu'en lecture (sur `TTiers`). **Envoyé uniquement si renseigné**, même logique que `codeSIRET`. |

### 7.3.2 Exemple — création (`TOTAL`, rôle Client)

Déjà détaillé en §7.4.4 "Cas A" avec la trame `$batch` complète (POST `TTiers` + EXEC `creerClient`) et
sa réponse — pas dupliqué ici, voir directement §7.4.4.

### 7.3.3 Exemple — mise à jour (`PUT`, tiers déjà résolu)

**Non implémenté actuellement** (cf. §7.2.3 : `write()` ne pousse jamais vers Sage). Exemple
conservé à titre de référence pour une éventuelle évolution future (bouton manuel de
resynchronisation) : pas de `$batch` nécessaire pour une mise à jour, un simple `PUT` sur la
ressource existante suffirait :

```json
PUT {endpoint}/compta/server/sdata/MC2I/gentiers/TTiers('<OID_TTIERS_EXISTANT>')
{
  "caption": "TOTAL",
  "sitesList": [{
    "code": "PRINCIPAL",
    "caption": "TOTAL",
    "adresse": {
      "nomRueVoie": "2 Place Jean Millier",
      "ville": "Courbevoie",
      "codePostal": "92400",
      "pays": {"$url": "TPays(code eq 'FRF')"}
    }
  }]
}
```

**Non testé sur le bac à sable** (contrairement à la création, confirmée par le PDF officiel) — à
vérifier notamment : un `PUT` qui omet `code` est-il accepté tel quel, et le `sitesList` doit-il
porter le `$key` du site existant plutôt qu'être reconstruit à l'identique à chaque fois (risque de
dupliquer le site si Sage le traite comme une liste à remplacer plutôt qu'à fusionner) ?

### 7.4 Résolution et création des tiers sur Sage

### 7.4.1 Déclencheurs

Deux points d'entrée distincts, avec des pouvoirs différents — **la création (§7.4.4) n'est jamais
déclenchée automatiquement pendant la validation d'une facture** : interrompre une validation (ou
pire, une validation de masse) par un wizard de confirmation serait une mauvaise expérience, et
l'exigence "jamais de création silencieuse" (§7.4.4) implique de toute façon un humain devant un
écran, pas un process de fond.

1. **Automatique, à la validation d'un `account.move`** (dans le contrôle bloquant du §6.2.1, point
   1) : si le code pertinent (`sage_client_code` ou `sage_vendor_code` selon `move_type`) est vide,
   lancer **uniquement la cascade des critères exacts** (SIRET/SIREN/TVA — jamais la recherche par
   nom, cf. `_sage_search_cascade_auto`), silencieusement :
   - trouvé (un seul résultat) → remplir le champ, continuer la validation normalement ;
   - rien trouvé, ou ambigu (plusieurs résultats) → **ne pas** proposer la création ici ; bloquer la
     validation avec un message explicite qui renvoie vers le bouton manuel (point 2), ex. *"Aucun
     code Sage trouvé pour ce tiers. Ouvrez sa fiche et utilisez le bouton 'Rechercher / créer le
     code [client/fournisseur]' avant de valider cette facture."*
     **Bug corrigé le 2026-11-08 (audit)** : `_sage_try_exact_criterion` prenait auparavant le
     premier résultat sans vérifier qu'il était unique, contrairement à ce que cette section exige
     — un tiers ambigu sur Sage (plusieurs `TTiers` partageant le même SIRET/SIREN/TVA, cas réel
     documenté en §3) pouvait donc être rattaché automatiquement et silencieusement à une pièce,
     sans confirmation humaine. Même garde que la cascade manuelle (`len(resources) == 1`) depuis
     ce correctif.
2. **Manuel, deux boutons distincts sur la fiche `res.partner`** — un pour le rôle client, un pour
   le rôle fournisseur, strictement en miroir l'un de l'autre (§7.4.2) : chacun lance la cascade
   complète pour **son seul rôle** (y compris la recherche par nom en dernier recours) et, si rien
   n'est trouvé, propose le wizard de création (§7.4.4) avec confirmation explicite de l'utilisateur.
   C'est le **seul** chemin qui peut aboutir à une création de tiers côté Sage.

Conséquence pratique : un utilisateur qui valide une facture pour un tiers jamais vu sur Sage doit
d'abord passer par sa fiche contact pour la résoudre/créer, *avant* de pouvoir valider — pas de
raccourci "créer à la volée" pendant la validation.

**Point structurant confirmé par les données réelles** : sur ce dossier, un même tiers "métier" peut
correspondre à **deux enregistrements `TTiers` Sage distincts** (OID différents), un par rôle,
chacun avec son propre `code` préfixé (`411TASMANE` pour le rôle client, `401TASMANE` pour le rôle
fournisseur — observé, pas une simple hypothèse). La cascade ci-dessous doit donc traiter les deux
rôles indépendamment, sans supposer un seul `TTiers` par tiers Odoo.

### 7.4.2 Cascade de recherche sur Sage

**Simplifiée suite à la correction ci-dessus** : pas besoin de chercher `TTiers` puis de résoudre
le rôle en 2 temps (ancienne §7.4.4, supprimée) — interroger **directement** `TClient` et
`TFournisseur` avec le critère disponible, par jointure vers `TTiers`. Chaque requête réussie donne
directement le code du rôle dans `Caption`.

**Un rôle à la fois, deux boutons miroir (révisé 2026-11-08)** : le rôle Client et le rôle
Fournisseur sont traités par deux boutons strictement indépendants sur la fiche `res.partner`
("Rechercher / créer le code client" et "... le code fournisseur"), chacun lançant sa propre
cascade pour son seul rôle — plus de wizard combiné sur les deux rôles à la fois (cf. bizarrerie de
données en §3 : un SIRET absent sur un rôle ne veut pas dire que ce rôle n'existe pas, juste que la
donnée n'est pas renseignée dessus, d'où l'intérêt de pouvoir résoudre un rôle indépendamment de
l'autre).

Pour le rôle concerné, descendre les critères dans l'ordre et **s'arrêter au premier qui renvoie
quelque chose** (jamais ne continue au critère suivant après un résultat, même ambigu) :

- **champ déjà rempli** : ne tenter que les critères exacts (SIRET/SIREN/TVA, jamais le nom) pour
  détecter un écart — un seul résultat identique au code existant → rien à faire ("déjà résolu") ;
  un résultat différent → alerte, **jamais d'écrasement automatique** ; rien trouvé sur aucun des
  trois → "déjà résolu" également (silence, pas d'anomalie à signaler) ;
- **champ vide** : au premier critère qui renvoie un seul résultat → code écrit directement, **sans
  wizard** (toast de confirmation) ; au premier critère qui renvoie **plusieurs** résultats → wizard
  minimaliste de choix (§7.4.1 point 2) ; si aucun critère (y compris le nom, en dernier recours) ne
  renvoie rien → wizard proposant la création (§7.4.4), code par défaut pré-rempli.

Deux grilles distinctes selon `partner.is_company` — les trois premiers critères (SIRET/SIREN/TVA)
sont communs aux deux (un auto-entrepreneur, personne physique, peut tout à fait avoir un SIRET),
seul le dernier recours diffère :

**Personne morale (`is_company = True`)**

| Ordre | Critère Odoo | Recherche Sage | Remarque |
|---|---|---|---|
| 1 | `partner.siret` | `gentiers/TClient(tiers.codeSIRET eq '<siret>')` et `gentiers/TFournisseur(tiers.codeSIRET eq '<siret>')` | Confirmé fonctionnel sur les deux rôles. Interroger les deux systématiquement (le tiers peut avoir l'un, l'autre, ou les deux — cf. remarque en tête de §7.4). |
| 2 | `partner.siren` | `gentiers/TClient(tiers.noSiren eq '<siren>')` et `gentiers/TFournisseur(tiers.noSiren eq '<siren>')` | Champ Sage : `noSiren`. Ajouté suite au constat que le tiers partagé `411DIOR` porte le SIREN mais pas le SIRET (cf. §3) — sans ce critère, ce type de tiers reste introuvable par la cascade. |
| 3 | `partner.vat` (TVA intracom) | `gentiers/TClient(tiers.numeroTVACEE eq '<vat>')` et `gentiers/TFournisseur(tiers.numeroTVACEE eq '<vat>')` | Champ confirmé : `numeroTVACEE`. |
| 4 | `partner.name` (raison sociale) | `gentiers/TClient(Tiers.raisonSociale eq '<partner.name>')` et `gentiers/TFournisseur(Tiers.raisonSociale eq '<partner.name>')` | Dernier recours, nom approximatif. **Validation utilisateur requise avant de rattacher automatiquement** (cf. §7.4.4) — un match par nom peut être un faux positif (homonymes, raisons sociales proches). *(remplace la recherche sur `caption` prévue initialement — `raisonSociale` est le champ métier pertinent pour une société, `caption` n'étant qu'un libellé d'affichage.)* |

**Personne physique (`is_company = False`)**

| Ordre | Critère Odoo | Recherche Sage | Remarque |
|---|---|---|---|
| 1 | `partner.siret` | `gentiers/TClient(tiers.codeSIRET eq '<siret>')` et `gentiers/TFournisseur(tiers.codeSIRET eq '<siret>')` | Idem personne morale. |
| 2 | `partner.siren` | `gentiers/TClient(tiers.noSiren eq '<siren>')` et `gentiers/TFournisseur(tiers.noSiren eq '<siren>')` | Idem personne morale. |
| 3 | `partner.vat` (TVA intracom) | `gentiers/TClient(tiers.numeroTVACEE eq '<vat>')` et `gentiers/TFournisseur(tiers.numeroTVACEE eq '<vat>')` | Idem personne morale. |
| 4 | "matricule" | — | **TODO (§0.1)** : ni le champ Odoo ni le champ Sage ne sont identifiés. À lister comme prérequis avant implémentation (poser la question à Mercuria : existe-t-il une recherche par identité pour les personnes physiques, type INSEE/NIR, ou autre identifiant Sage ?). |
| 5 | `partner.name` (nom) **et** `partner.first_name` (prénom) | `gentiers/TClient(Tiers.nom eq '<partner.name>' and Tiers.prenom eq '<partner.first_name>')`, idem `TFournisseur` | Dernier recours, nom approximatif, même garde-fou que pour la personne morale. `first_name` déjà fourni par le module `taz-common` (cf. `taz-common/models/res_partner.py`) — pas besoin d'installer de module supplémentaire ni de scinder `name` par heuristique. `sage_connector` déclare `taz-common` en dépendance pour s'appuyer sur ce champ. **TODO restant** : noms exacts des champs Sage (`nom`/`prenom` sont une hypothèse de travail, à confirmer avec Mercuria comme le reste de la cascade §7.4.2). |

**Limite connue et acceptée sur le critère "nom" (personne morale et personne physique), sensibilité
à la casse de la valeur comparée (2026-11-08).** Odoo stocke les raisons sociales en majuscules
(ex. `"CHRISTIAN DIOR COUTURE"`), alors que Sage les enregistre en casse mixte (ex.
`"Christian Dior Couture"`). Ni `eq` ni `like` ne sont insensibles à la casse côté Sage pour ce
champ (les deux testés en bac à sable, aucun ne trouve le tiers si la casse diffère), et
`tolower()`/`toupper()` ne sont pas supportés par le parseur (`"BadQueryParameter"`). Conséquence
acceptée : ce critère de dernier recours échouera silencieusement chaque fois que la casse diffère
entre Odoo et Sage — pas de correctif fiable côté client identifié (une normalisation type
`.title()` serait trop fragile, ex. `"MC2I"` → `"Mc2I"`). Dans ce cas, l'utilisateur tombe sur
l'option "créer un nouveau tiers" du wizard et peut saisir manuellement le bon code s'il le connaît
déjà — cohérent avec le principe existant que ce critère reste de toute façon soumis à confirmation
humaine, jamais automatique. (Le préfixe de jointure `Tiers.`/`tiers.`, lui, n'a aucun impact : les
deux casses fonctionnent.)

Pour chaque rôle trouvé : `partner.sage_client_code = <Caption du TClient>` et/ou
`partner.sage_vendor_code = <Caption du TFournisseur>`, indépendamment l'un de l'autre.

**Échappement du guillemet simple dans les clauses `where=` (corrigé le 2026-11-08, audit)** : un
nom/SIRET/TVA contenant une apostrophe (fréquent en français, ex. "L'Oréal") cassait la syntaxe du
filtre envoyé à Sage sur les 6 points d'interrogation de ce fichier. Centralisé dans un helper
(`_sage_eq_filter`) qui double le guillemet simple (convention OData), appelé partout où un filtre
`eq` est construit.

**URLs d'appel** (exemple fictif, tiers `TOTAL`, SIRET et TVA inventés pour l'exemple) :

```
# Critère 1 — SIRET (commun aux deux grilles)
GET {endpoint}/compta/server/sdata/MC2I/gentiers/TClient(tiers.codeSIRET eq '11122233344455')
GET {endpoint}/compta/server/sdata/MC2I/gentiers/TFournisseur(tiers.codeSIRET eq '11122233344455')

# Critère 2 — SIREN (commun aux deux grilles)
GET {endpoint}/compta/server/sdata/MC2I/gentiers/TClient(tiers.noSiren eq '111222333')
GET {endpoint}/compta/server/sdata/MC2I/gentiers/TFournisseur(tiers.noSiren eq '111222333')

# Critère 3 — TVA intracommunautaire (commun aux deux grilles)
GET {endpoint}/compta/server/sdata/MC2I/gentiers/TClient(tiers.numeroTVACEE eq 'FR00111222333')
GET {endpoint}/compta/server/sdata/MC2I/gentiers/TFournisseur(tiers.numeroTVACEE eq 'FR00111222333')

# Critère 4 — personne morale (raison sociale)
GET {endpoint}/compta/server/sdata/MC2I/gentiers/TClient(tiers.raisonSociale eq 'TOTAL')
GET {endpoint}/compta/server/sdata/MC2I/gentiers/TFournisseur(tiers.raisonSociale eq 'TOTAL')

# Critère 5 — personne physique (nom + prénom) — syntaxe "and" non confirmée, cf. TODO ci-dessus
GET {endpoint}/compta/server/sdata/MC2I/gentiers/TClient(tiers.nom eq 'Dupont' and tiers.prenom eq 'Jean')
GET {endpoint}/compta/server/sdata/MC2I/gentiers/TFournisseur(tiers.nom eq 'Dupont' and tiers.prenom eq 'Jean')
```

Pas d'URL pour le critère "matricule" (personne physique, critère 4) : champs Odoo et Sage non
identifiés, cf. TODO dans la grille ci-dessus — rien à appeler tant que ce n'est pas levé.

### 7.4.3 Pagination des résultats de recherche

Une réponse de collection SData peut porter un `$nextUrl` quand tous les résultats ne tiennent pas
dans une seule page (confirmé présent sur d'autres vues de ce dossier, cf. réponse facture en §3).
À traiter pour **chaque appel** de la cascade §7.4.2 :

- tant que la réponse contient un `$nextUrl` non vide, rappeler cette URL (déjà complète, pas besoin
  de reconstruire les paramètres) et accumuler les `$resources` de chaque page ;
- **plafond de sécurité** : arrêter après un nombre maximal de pages (ex. 20) même si `$nextUrl` est
  encore présent, et logger un avertissement explicite plutôt que de boucler indéfiniment — une
  volumétrie anormalement élevée sur une recherche censée être ciblée (SIRET, TVA, nom) est le signe
  d'un critère de recherche trop large ou d'un problème côté Sage, pas une situation à gérer en
  silence jusqu'au bout ;
- **tous** les résultats accumulés (pas seulement ceux de la première page) comptent pour décider
  s'il y a ambiguïté (ex. critère nom : plusieurs résultats sur l'ensemble des pages → validation
  utilisateur requise, pas seulement si plusieurs résultats tiennent sur la première page) ;
- en pratique, les critères SIRET/SIREN/TVA (communs aux deux grilles) ne devraient renvoyer qu'un
  résultat au plus par rôle — la pagination y sert surtout de garde-fou si jamais des doublons
  existent côté Sage. Le critère nom (dernier recours, personne morale ou physique) est celui le
  plus susceptible de déclencher une pagination réelle.

### 7.4.4 Tiers introuvable sur Sage

- Demander confirmation à l'utilisateur (wizard) avant toute création — jamais de création
  automatique silencieuse.
- **Pré-requis bloquant avant la création** : SIRET et SIREN doivent être renseignés sur la fiche
  du tiers côté Odoo. La TVA intracommunautaire **n'est pas bloquante** (corrigé le 2026-11-08) :
  certaines entreprises n'en ont légitimement pas (micro-entreprises, entités hors UE, etc.) ; si
  elle est renseignée elle est tout de même envoyée à la création (cf. §7.3.1), mais son absence ne
  doit pas empêcher la création du tiers. Si SIRET ou SIREN manque, le wizard affiche un bandeau
  d'avertissement listant les champs manquants et masque le bouton Valider (`invisible` tant qu'il
  manque un champ — simplifié le 2026-11-08, audit : plus de bouton factice "inerte" en doublon, un
  seul bouton réel) — vérification refaite côté serveur dans `action_validate` (ne jamais se fier
  uniquement à l'état masqué côté client). Ce pré-requis ne s'applique qu'au mode "créer un nouveau
  tiers" — pas au mode "choisir un candidat existant".
- Si confirmé : attribuer un code et créer via le `$batch` POST `TTiers` + EXEC `creerClient` (ou
  `creerFournisseur` selon le rôle manquant — le rôle à créer est déterminé par le contexte qui a
  déclenché la recherche, ex. `move_type` de la facture en cours de validation : client pour
  `out_invoice`/`out_refund`, fournisseur pour `in_invoice`/`in_refund`). Un même tiers Odoo peut
  nécessiter les deux créations séparément, à des moments différents, s'il finit par être à la fois
  client et fournisseur (deux `TTiers` indépendants, cf. §7.4.2-8.2).
- **Attribution du code** : convention déjà observée et retenue sur ce dossier MC2I — le code
  `TTiers` est construit comme `<racine du compte de contrôle><racine métier>` :
  - rôle **client** → préfixe `411` ;
  - rôle **fournisseur** → préfixe `401` ;
  - `<racine métier>` = nom du tiers normalisé (majuscules, sans accents/espaces/caractères
    spéciaux), ex. `TASMANE` pour "Tasmane". **TODO (§0.1)** : longueur maximale du champ `code` côté Sage
    non confirmée (les exemples observés sont courts, ex. `411TASMANE` = 10 caractères) — tronquer
    si nécessaire, règle de troncature à définir une fois la limite réelle connue.
  - Un même tiers Odoo peut donc avoir deux codes différents selon le rôle créé (`411TASMANE` côté
    client, `401TASMANE` côté fournisseur), cohérent avec `sage_client_code`/`sage_vendor_code`
    distincts (§7.1) — pas de champ `sage_tiers_code` unique commun aux deux rôles dans ce cas.
  - **Point ouvert à poser à Mercuria avant de coder la création (§0.1)** : cette duplication (deux
    `TTiers` séparés par rôle) ressemble à une pratique historique propre à ce dossier plutôt qu'à
    une contrainte du modèle Sage, qui supporte nativement plusieurs rôles sur un seul `TTiers`
    (`RoleTiersList`, `creerClient`/`creerFournisseur` enchaînables sur le même `$uuid` dans
    l'exemple officiel §3). Faut-il reproduire cette duplication à la création d'un nouveau tiers,
    ou créer un seul `TTiers` et y ajouter les deux rôles au besoin ? Ça change le comportement de
    §7.4.2-8.2 quand un tiers déjà connu côté Sage (un seul rôle) a besoin du second rôle plus tard :
    créer un second `TTiers`, ou ajouter le rôle manquant sur le `TTiers` existant ?

**Échec de création : code déjà pris, tiers existant mais non partagé avec la société appelante
(constaté en bac à sable le 2026-11-08).** La création peut échouer alors même que la cascade §7.4.2
(SIRET/SIREN/TVA/nom) n'a rien trouvé pour ce rôle, avec un diagnostic du type *"Impossible de créer
le tiers "401CHRISTIANDIORCOUTURE". Un tiers possédant le même code existe déjà."* (niché sous la
clé `$batch` du rollback, pas sous `$`, cf. correctif dans `sage_client.py::_describe_error_body`).
**Interprétation retenue** : ce tiers existe bel et bien dans la base Sage, mais n'est pas
partagé/accessible pour la société qui appelle (ici `TSMN`) — c'est pour ça que la cascade de
recherche, limitée aux tiers visibles par cette société, ne l'avait pas trouvé. Ce n'est pas un
problème que le connecteur peut résoudre lui-même (le partage se gère côté Sage, par un humain) :
`_sage_create_role` intercepte spécifiquement ce diagnostic ("existe déjà") et affiche dans le
wizard un message explicite invitant l'utilisateur à contacter le service comptabilité pour faire
partager ce tiers avec sa société, plutôt que l'erreur technique brute de Sage.

**Filet générique pour tout autre échec de création.** Si le diagnostic Sage ne correspond à aucun
cas connu (ou si son texte exact évolue un jour, rendant la détection "existe déjà" caduque),
l'utilisateur voit quand même un message propre et générique ("la création a échoué, voir les logs
serveur ou contacter la comptabilité") — jamais la trace technique brute (`SageConnectorError`)
remontée telle quelle jusqu'à l'écran. Le détail technique reste loggé côté serveur pour le
débogage.

**Trames d'appel** (tiers `TOTAL`, adresse fictive pour l'exemple ; structure reprise à l'identique
de l'exemple officiel wiki1000 "Creation d'un fournisseur (API)", cf. §3) :

#### Cas A — nouveau tiers, création du rôle Client (`out_invoice`/`out_refund`)

Requête :
```json
POST {endpoint}/compta/server/sdata/MC2I/$batch
{
  "$": {"$transaction": ["atomic"]},
  "$resources": [
    {
      "$httpMethod": "POST",
      "$url": "gentiers/TTiers",
      "$uuid": "newTiers",
      "$shareLevel": 1,
      "code": "411TOTAL",
      "caption": "TOTAL",
      "codeSIRET": "11122233344455",
      "noSiren": "111222333",
      "numeroTVACEE": "FR00111222333",
      "sitesList": [{
        "code": "PRINCIPAL",
        "caption": "TOTAL",
        "adresse": {
          "nomRueVoie": "2 Place Jean Millier",
          "ville": "Courbevoie",
          "codePostal": "92400",
          "pays": {"$url": "TPays(code eq 'FRF')"}
        }
      }]
    },
    {
      "$httpMethod": "EXEC",
      "$url": "gentiers/TTiers(newTiers)/creerClient"
    }
  ]
}
```
*(`codeSIRET`/`noSiren`/`numeroTVACEE` omis du payload si le champ Odoo correspondant est vide —
jamais envoyés à vide, cf. §7.3.1.)*

Réponse (forme confirmée par l'exemple officiel — pas de `$key`, OID à extraire de `$location`) :
```json
{
  "$baseUrl": "{endpoint}/compta/server/sdata/MC2I/-/-/",
  "$title": "$batch - -",
  "$resources": [
    {
      "$httpStatus": 201, "$httpMethod": "POST", "$httpMessage": "Created",
      "$location": "{endpoint}/compta/server/sdata/MC2I/gentiers/-/TTiers('<OID_TTIERS>')"
    },
    {
      "$httpStatus": 200, "$httpMethod": "EXEC", "$httpMessage": "Executed",
      "$url": "gentiers/TTiers(newTiers)/creerClient", "$uuid": ""
    }
  ],
  "$batch": {"$httpStatus": 200, "$httpMessage": "OK"}
}
```

**Important** : ne pas supposer que `sage_client_code = "411TOTAL"` (le code envoyé) — l'exemple
officiel montre Sage **re-préfixant** le code à la création du rôle fournisseur (`"NV-TIERS-1"` →
`"F-NV-TIERS-1"`, cf. §3). Après ce `$batch`, **relire** le `TClient` créé (`GET
.../TClient(tiers.code eq '411TOTAL')`, cf. §7.4.2) pour récupérer son `Caption` réel et le stocker
dans `sage_client_code` — même si la convention 411/401 (ci-dessus) laisse penser qu'il n'y aura pas
de re-préfixage côté Client, ne pas le tenir pour acquis sans vérification.

#### Cas B — nouveau tiers, création du rôle Fournisseur (`in_invoice`/`in_refund`)

Identique au cas A, avec `"code": "401TOTAL"` et `"$url": "gentiers/TTiers(newTiers)/creerFournisseur"`
à la place de `creerClient`. Même remarque sur la relecture du `Caption` réel après création.

#### Cas C — tiers déjà connu côté Sage avec un seul rôle, second rôle manquant

**Hypothèse non testée**, dépend de la réponse de Mercuria au point ouvert ci-dessus. Si la réponse
est "ajouter le rôle manquant sur le `TTiers` existant" (pas de duplication) :

```json
POST {endpoint}/compta/server/sdata/MC2I/$batch
{
  "$": {"$transaction": ["atomic"]},
  "$resources": [
    {
      "$httpMethod": "EXEC",
      "$url": "gentiers/TTiers('<OID_TTIERS_EXISTANT>')/creerFournisseur"
    }
  ]
}
```
Réponse attendue par analogie avec le cas A/B : un seul élément dans `$resources`, `$httpStatus: 200`,
`$httpMethod: EXEC`. **Non vérifié sur le bac à sable** — à tester avant d'implémenter cette branche.

---

## 8. Ce que cette spec laisse volontairement de côté

- Export des factures/avoirs **fournisseurs** : le code le supporte déjà structurellement de bout
  en bout (`SAGE_DOCUMENT_TYPE_BY_MOVE_TYPE` et `SAGE_PARTNER_CODE_FIELD_BY_MOVE_TYPE` dans
  `account_move.py`, `_sage_create_role(role='vendor')` dans `res_partner.py`) — ce n'est donc pas
  une fonctionnalité manquante. Il reste simplement inactif tant qu'aucun journal d'achat n'a de
  `sage_sync_date_start` renseigné (§6.2.1 point 0) : l'activation est une question de configuration,
  à faire quand le besoin fournisseurs sera confirmé. **Code journal confirmé : `HA`** (`sage_journal_code`
  du journal d'achat Odoo). Cf. §6.3.2 pour la liste des `typePiece` fournisseur et le point ouvert sur
  lequel utiliser selon le cas.
- Interface (vues, wizard de création de tiers, menu de supervision des pièces en erreur) : pas
  détaillée dans cette spec technique — à faire une fois le mapping validé.
- Détection automatique de divergence entre l'écriture envoyée et son état réel côté Sage (cf.
  §2) : cette spec part du principe que l'engagement réciproque (aucune modification/suppression
  manuelle côté Sage) est respecté, et ne prévoit aucune vérification de réconciliation périodique.
  À ajouter en évolution si cet engagement s'avère insuffisant en pratique.

---

## 9. Vérifications à faire sur le bac à sable avant mise en prod

Des tests manuels à exécuter avant de faire confiance à la logique de retry/statut, en plus des
points déjà marqués TODO plus haut. À compléter au fil des découvertes.

### 9.1 Doublon de `numeroPiece`

**Risque identifié** : le design de retry (§6.2.1 point 3) laisse une pièce en `to_send` tant qu'elle
n'apparaît pas clairement dans un message de succès — si un envoi réussit réellement côté Sage mais
que la réponse est perdue/ambiguë côté Odoo (coupure réseau après l'appel, timeout, etc.), le
prochain cycle va **renvoyer la même pièce une seconde fois**, avec le même `numeroPiece`. D'après
Mercuria, `numeroPiece` est censé être unique dans la base Sage — mais il faut vérifier
concrètement ce qui se passe, pas le supposer :

- Envoyer un `$batch` complet (session + lignes + exécution) pour une pièce `numeroPiece` donné,
  vérifier qu'elle est acceptée (`"Enregistrement pièce n° ..."` dans `$messages`).
- Renvoyer **exactement le même batch** une seconde fois (même `numeroPiece`, nouvelle session avec
  un `Caption` différent comme il se doit) et vérifier :
  - que Sage **rejette** la seconde tentative (message d'erreur explicite, pas un doublon silencieux
    de l'écriture comptable) ;
  - que ce message de rejet est bien formulé de façon à être détecté par le parsing prévu en §6.2.1/§6.3.4
    (contient "Erreur", mentionne le `numeroPiece` concerné) — sinon notre détection pièce-par-pièce
    laisserait passer un faux succès ;
  - qu'aucune écriture en double n'apparaît côté Sage (vérifier par lecture, ex. `gentiers/tecriture`
    ou `tvueecriture`, cf. §4) après les deux tentatives.

**Si le résultat diffère de "rejet propre et détectable"** (ex: doublon silencieusement créé, ou
message de rejet qui ne contient pas "Erreur" et serait donc mal interprété comme un succès par notre
parsing) : le design du §6.2.1 doit être revu avant la mise en prod — soit en changeant la détection de
succès/échec, soit en ajoutant un garde-fou côté Odoo (ex: vérifier qu'on n'a jamais déjà envoyé ce
`numeroPiece` avant de retenter, indépendamment du statut `sage_sync_status`).

**✅ Vérifié par test en direct le 2026-12-11 (`test6.py`, même `numeroPiece` envoyé deux fois)** :
Sage **rejette proprement** le doublon — pas de doublon silencieux côté comptabilité. Réponse
(2ᵉ envoi) : `"$httpStatus": 200` au niveau `$batch`, `"result": 1` sur l'`EXEC` (contre `0` la
première fois) et `$messages` contient `"Erreur d'importation : lignes 1-:4"` puis `"La référence
pièce de la pièce TSM-2026-11-VT-00006 <libellé> existe déjà."` — le risque de doublon comptable
réel est donc écarté. **Attention** : ce `result` ne doit **pas** être utilisé comme signal de
succès/échec par pièce — l'exemple officiel du §6.3.4 montre `"result": 0` sur un lot où une
pièce sur quatre est pourtant rejetée (son solde non nul) ; `result` reflète apparemment si
l'EXEC a tourné sans erreur fatale, pas le verdict métier par pièce (essayé comme signal le
2026-12-12, abandonné dès que ce contre-exemple a été repéré dans ce même document).

**✅ Corrigé le 2026-12-12** : `_sage_apply_batch_result` lève désormais une `SageConnectorError`
dès que le message de succès confirmé ("Enregistrement pièce n°...") est absent de `$messages` --
un `numeroPiece` en doublon (ce cas précis) lève donc maintenant cette exception, qui fait
échouer le cron de rattrapage et déclenche l'alerte mail (cf. §6.2.1 point 3 / §0.2 point 5), au
lieu de rester silencieusement `to_send` et d'être retentée indéfiniment. Pas de risque comptable
dans les deux cas (Sage protège), mais la pièce bloquée est désormais signalée à un humain plutôt
que de générer du bruit invisible.

### 9.2 Rejet d'une écriture déséquilibrée sans `CompteEquilibre`

**Vérifie la décision du §5.2/§6.3.1** (ne pas renseigner `CompteEquilibre`, pour que Sage rejette
toute écriture mal équilibrée plutôt que d'absorber l'écart en silence) :

- Envoyer une session d'import **sans** `CompteEquilibre`, avec des lignes **volontairement
  déséquilibrées** (débit ≠ crédit de quelques centimes) — vérifier que l'exécution rejette
  bien la pièce (message d'erreur type "solde non nul", comme dans l'exemple officiel du §6.3.4),
  et confirmer qu'aucune écriture n'est créée côté Sage malgré l'absence de compte d'équilibre.
- ✅ **Vérifié le 2026-12-10/11** — Envoyer une session **normale, équilibrée, toujours sans
  `CompteEquilibre`** — confirmer que l'absence du champ n'empêche pas l'import d'une pièce
  correcte : accepté (HTTP 201, pièce enregistrée), le champ n'est pas structurellement
  obligatoire. Reste à faire : le cas déséquilibré ci-dessus (rejet attendu, pas encore testé).

### 9.3 PUT/DELETE sur une écriture déjà posted

**Vérifie la nuance du §4** sur la page générale *"SData"* (syntaxe `PUT`/`DELETE` générique au
protocole, pas forcément autorisée par Sage sur les entités écriture réelles) :

- Tenter un `DELETE` sur une entrée `gentiers/TEcriture('<clé>')` (ou `TVueEcriture` si c'est la
  seule accessible en lecture) pointant vers une écriture déjà posted de test — s'attendre à un
  refus (403/405, ou message métier explicite), mais le confirmer plutôt que de le supposer.
- Idem avec un `PUT` (tentative de modification d'un champ anodin, ex. `libelleEcriture`).
- **Si l'un des deux réussit contre toute attente** : réviser entièrement §6.2.1 point 4
  (`to_update`) et §6.2.2 (blocage suppression) — ça rouvrirait une voie qu'on pensait fermée. Document
  à mettre à jour en priorité si ce test donne un résultat inattendu.
- Cas limite à tester séparément si le temps le permet : `DELETE`/`PUT` sur une ligne
  `cptimport/timportecritures` **avant** l'étape `EXEC` (donc encore en brouillard, pas encore
  posted) — plausible que ce soit permis à ce stade puisque rien n'est encore comptabilisé, même si
  notre design actuel exécute toujours dans le même `$batch` et ne laisse jamais de ligne en
  brouillard non exécutée volontairement.

### 9.4 `PUT` de mise à jour d'un tiers — risque de doublon de site

**Vérifie le point ouvert du §7.3.3** : envoyer un `PUT` de mise à jour sur un `TTiers` déjà créé
(ex. le tiers `TOTAL` créé lors du test du §7.4.4), avec un `sitesList` reconstruit à l'identique
(même `code`: `"PRINCIPAL"`, adresse modifiée), puis **relire le tiers** pour vérifier :

- que `sitesList` ne contient toujours qu'**un seul** site après le `PUT` (pas de doublon créé parce
  que Sage aurait traité la liste comme un ajout plutôt qu'un remplacement/fusion par `code`) ;
- que l'adresse a bien été mise à jour (pas restée sur l'ancienne valeur, auquel cas le `PUT` aurait
  été silencieusement ignoré sur ce sous-objet).

**Si un doublon apparaît** : il faudra probablement référencer le site existant par son `$key` (OID)
plutôt que de renvoyer `sitesList` à l'identique à chaque mise à jour — à relire depuis le `TTiers`
existant avant de construire le payload du `PUT`, plutôt que de reconstruire `sitesList` depuis zéro
à partir des seules données Odoo.

---

## 10. Primo-configuration à la première installation

Quatre choses à paramétrer avant que le connecteur ne devienne actif sur une base.

### 10.1 Société (`res.company`)

Menu **Comptabilité/Facturation → Configuration → Paramètres**, onglet "Sage FRP 1000" (ou
directement sur la fiche société, cf. §5.2) :

| Champ | Valeur |
|---|---|
| `sage_api_endpoint` | URL de base de l'API Sage (ex. `https://mc2i-compta-prd.em.cloud-by-sage.fr`). |
| `sage_api_token` | Le token Bearer. |
| `sage_etablissement_code` | L'identifiant comptable Sage (ex. `"ETS1-S01"`) — sert aussi de segment d'URL SData (`sage_contract_code` a été supprimé le 2026-12-11, redondant). |

### 10.2 Journaux (`account.journal`, un par journal à activer)

| Champ | Rôle |
|---|---|
| `sage_sync_date_start` | **C'est ce champ qui active réellement l'export** pour ce journal (vide = journal ignoré) ; seules les pièces dont `move.date` est strictement postérieure à cette date seront envoyées. Choisir une date de bascule (ex. la veille du premier jour où on veut commencer à envoyer). |
| `sage_journal_code` | Le code journal côté Sage (`codeJournal`) — ne pas supposer qu'il est identique au code journal Odoo. |
| `sage_sync_date_end` | Optionnel, seulement si on veut fermer la fenêtre d'envoi plus tard. |
| `sage_axe_analytique` / `sage_section_analytique` | **Obligatoires si ce journal peut porter des lignes sur un compte de classe 6/7** (sinon la construction de la pièce échoue dès la première ligne concernée, §6.3.2) — valeur technique Sage par défaut, sans rapport avec l'analytique Odoo. |

Au départ, ne configurer que les journaux **ventes** (`out_invoice`/`out_refund`) — les journaux
achats sont structurellement supportés mais le besoin initial reste focalisé clients (cf. §8).

### 10.3 Tiers déjà facturés historiquement

Rien à faire en masse : la résolution (recherche SIRET/TVA puis bouton manuel si besoin) se
déclenche au fil de l'eau, à la validation de chaque pièce concernée (§7.4.1).

### 10.4 Vérification du cron

`ir_cron_sage_connector_process_pending` est actif par défaut (rattrapage quotidien des pièces
restées `to_send`) — rien à activer manuellement, juste à surveiller les premiers jours.

### 10.5 Avant la mise en prod

Il reste aussi les vérifications manuelles sur le bac à sable listées au §9 (doublon de pièce,
atomicité du batch, etc.) à faire une fois, indépendamment du paramétrage ci-dessus.

## 11. Pistes pour génériciser le module (2026-12-12)

Cette section liste, sans les corriger, tout ce qui rattache aujourd'hui ce module à **ce**
dossier précis (Tasmane/TSMN) plutôt qu'à Sage FRP 1000 en général — à traiter si le module doit
un jour être réutilisé sur un autre dossier Sage, packagé en OCA, ou rendu configurable depuis
l'UI plutôt que depuis le code.

### 11.1 Dépendances du manifest à examiner

- **`taz-common`** : uniquement pour pouvoir hériter les vues formulaire "maison" du tiers
  (`taz-common.company_form`, `taz-common.contact_form`, ancrage sur le champ
  `external_auxiliary_code`) et y insérer les champs/boutons Sage au bon endroit
  (`views/res_partner_views.xml`). Sur un dossier qui n'a pas `taz-common`, ces `inherit_id`
  échoueraient à l'installation. À génériciser : prévoir un ancrage alternatif sur les vues
  standard Odoo (`base.view_partner_form`) quand `taz-common` n'est pas installé, ou faire de
  cette dépendance un module de pont séparé (`sage_connector_taz_common`).
- **`project_accounting`** : uniquement pour réutiliser son mécanisme de "tiers protégé"
  (`PROTECTED_FIELD_LIST`, import Python direct dans `models/res_partner.py`) afin que
  `sage_client_code`/`sage_vendor_code` héritent de la même règle que les autres champs
  comptables du tiers. Sans ce module, cet import échoue au chargement. À génériciser : rendre
  cette intégration optionnelle (ex. `try/except ImportError`, ou un module de pont séparé), le
  blocage de protection n'étant pas un besoin intrinsèque du connecteur Sage.

### 11.2 Mappings et constantes propres à ce dossier Sage, codés en dur

- **`SAGE_DOCUMENT_TYPE_BY_MOVE_TYPE`** (`account_move.py`) : codes `typePiece` (`FC`/`VA`/`FF`/
  `AF`/`OD`) tels que configurés dans la liste déroulante de ce dossier — non garantis valables
  sur un autre dossier Sage. À génériciser : champ de configuration par type de pièce Odoo
  (ex. sur `account.journal` ou un nouveau modèle de mapping), plutôt qu'une constante Python.
- **`SAGE_INTRAGROUP_DOCUMENT_TYPE_BY_MOVE_TYPE`** (`FCI`/`FFI`) et la détection intragroupe
  elle-même (`_sage_is_intragroup_partner`, basée sur `res.company.partner_id`) : spécifiques à
  la structure multi-société de ce dossier. Un dossier sans société du groupe facturée en
  interne n'a pas besoin de cette notion du tout.
- **`SAGE_LIBELLE_MAX_LENGTH = 128`** : limite trouvée par dichotomie sur ce bac à sable,
  jamais confirmée dans une documentation Sage officielle — pourrait différer sur une autre
  version/dossier FRP 1000. À génériciser : champ de configuration sur `res.company`, avec `128`
  comme valeur par défaut.
- **`_sage_default_code`** (`res_partner.py`, préfixe `"411"`/`"401"` + nom normalisé) :
  convention de code tiers choisie pour ce dossier, pas une règle Sage. À génériciser : rendre
  les préfixes configurables, ou le format de code entièrement personnalisable (template).
- **`$shareLevel: 1`** à la création d'un tiers (`res_partner.py`) : partage au niveau "activité",
  confirmé par test en direct sur ce dossier — un autre dossier pourrait avoir besoin d'un autre
  niveau par défaut. À génériciser : champ de configuration.
- **`SAGE_ANALYTIC_ACCOUNT_CLASS_PREFIXES = ('6', '7')`** et l'obligation même d'une ligne
  analytique `"A"` sur ces classes : exigence confirmée sur ce dossier précis — un autre dossier
  Sage pourrait ne pas avoir cette contrainte du tout (axe/section analytique non utilisés), ou
  l'avoir sur d'autres classes de compte.
- **`_SAGE_SUCCESS_MESSAGE_RE`** (`"Enregistrement pièce n°"`) et **`"existe déjà"`**
  (`res_partner.py`) : textes de réponse en français de ce serveur Sage précis — resteraient
  valables sur n'importe quel dossier FRP 1000 répondant en français (c'est la langue du
  produit, pas un choix de ce dossier), mais casseraient sur une variante localisée dans une
  autre langue.
- **`_sage_normalize_root`/`_sage_build_payload`** (accents retirés via `unidecode`, formats
  d'adresse FR) : raisonnable pour un dossier français, mais pas générique à l'international.

### 11.3 Ce qui est déjà générique (pour référence, ne pas confondre)

Les entités SData (`gentiers/TTiers`, `cptimport/tsessionimport`, `cptimportmouvement/
TProcessusPlanifImport/Executer`...), le protocole `$batch`, et tout ce qui vient de
`res.company`/`account.journal`/`account.payment.method.line`/`account.tax` (déjà des champs de
configuration, pas des constantes) sont propres au produit Sage FRP 1000 en général, pas à ce
dossier — pas de travail de généricisation nécessaire sur ces points.
