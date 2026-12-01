# Erreurs des services IA, disjoncteur et alertes de dépense (2026-11-30)

## Solde épuisé ou limite de débit

Vérifié le 2026-11-30 sur les pages des fournisseurs (aucun appel à leurs API).

| Réponse | Classement |
|---|---|
| Gemini 402, « Your prepayment credits are depleted » (429 avant septembre 2026) | disjoncteur |
| Gemini 403 citant « outstanding balance » | disjoncteur |
| OpenAI 429 `credit_balance_exhausted`, `organization_spend_limit_exceeded`, `project_spend_limit_exceeded`, `organization_usage_limit_exceeded`, ou `error.type` `insufficient_quota` | disjoncteur |
| Gemini 429 `RESOURCE_EXHAUSTED` ordinaire, OpenAI 429 de débit (`slow_down`, « Rate limit reached ») | surchargé, nouvel essai possible |

- `RESOURCE_EXHAUSTED` est commun au 402 et au 429 de Gemini : il ne distingue rien. « quota » et
  « billing » non plus.
- Le statut HTTP n'est lu qu'au début du message : « retry in 41.402s » n'est pas un 402.
- « insufficient » seul ne suffit plus (« insufficient permissions » est une erreur de droits).
- **Limite connue** : la documentation de Gemini ne dit pas ce que renvoie le plafond de dépense
  mensuel du compte de facturation. S'il répond par un 429 sans les textes ci-dessus, il reste classé
  « surchargé ». Le texte exact du 403 « payment needed » n'est pas cité non plus.

Sources : https://ai.google.dev/gemini-api/docs/billing,
https://ai.google.dev/gemini-api/docs/troubleshooting, https://ai.google.dev/gemini-api/docs/rate-limits,
https://discuss.ai.google.dev/t/api-update-depleted-prepay-credits-now-return-http-402-instead-of-429/183654,
https://developers.openai.com/api/docs/guides/error-codes

## Mails aux admins

- **Disjoncteur** : un mail quand il s'ouvre, qui nomme le fournisseur et l'usage (détection,
  vérification, traduction, Whisper). Pas d'autre mail tant qu'il reste ouvert ; après réarmement, une
  nouvelle ouverture est signalée. La vérification des moments reste facultative, mais ouvre aussi le
  disjoncteur.
- **80 % d'un plafond** (`BUDGET_WARNING_RATIO`) : une fois par jour, une fois par mois.
- **Plafond atteint** : une fois par jour, une fois par mois. Ce mail ne partait jamais auparavant.
- Les seuils sont contrôlés à chaque dépense enregistrée. Une dépense qui dépasse d'un coup le plafond
  n'envoie que le mail du plafond. Périodes comptées en UTC.
- Si le plafond est relevé en cours de période, les mails déjà partis ne repartent pas avant la
  période suivante.
- Un mail qui échoue ne fait pas échouer l'analyse et sera retenté à la prochaine occasion (sauf
  l'alerte du disjoncteur, envoyée à l'ouverture seulement).
- Pas de migration : la mémoire « déjà envoyé » est une ligne de `orphee_circuit_breaker_state`.
- `BUDGET_CAP_ALERT_DEDUP_SECONDS` n'existe plus.

## GET /admin/clipper/billing-status

`daily_cap_usd` et `monthly_cap_usd` donnent les plafonds appliqués (réglage admin, sinon
environnement), `null` s'il n'y en a pas.
