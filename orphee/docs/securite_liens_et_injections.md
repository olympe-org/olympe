# Sécurité : liens, commandes, SQL (30 novembre 2026)

Ni commité, ni poussé, ni déployé. Aucune migration.

## La faille corrigée (présente dans le dernier commit)

Le texte envoyé comme « lien » était donné tel quel à `yt-dlp`, y compris sur `GET /jobs/preview`,
public. Un texte commençant par `--` devenait une **option** de la commande (confirmé avec
`--version`), et le serveur appelait toute adresse, les siennes comprises (confirmé). Le conteneur
tourne en `root`. L'exécution de commandes n'a pas été essayée.

## Protections

1. **Un seul contrôle** (`services/safe_links.check_link`) avant toute lecture : `http(s)`, site pris
   en charge (YouTube, Twitch, TikTok, Instagram), sans identifiant, port inhabituel, espace ni `\`.
2. **Un seul constructeur** des commandes `yt-dlp` (`yt_dlp.command`) : `--` juste avant la cible,
   `--ignore-config`, et seuls les lecteurs de ces sites (le lecteur « generic » est désactivé).
3. `curl` (mesure du débit) : `http(s)` seulement, après `--`.
4. **Limites :** lecture d'un lien arrêtée après 45 s (sous-processus compris), 4 à la fois par
   processus ; aperçu public : 20 par minute et par adresse, 2 à la fois.
5. Port 8001 publié sur `127.0.0.1` seulement.
6. Petits durcissements : titre sans effet sur l'en-tête de téléchargement ; lien d'une demande
   d'accès jamais exécutable au clic.

Les liens d'autres sites (Vimeo…) sont désormais refusés.

## Ce qui a été relu

| Risque | Résultat |
|---|---|
| SQL | 58 textes assemblés relus (puis ceux passés en variable) : les morceaux insérés sont des constantes ou des choix dans une liste fermée ; les valeurs passent en paramètres. Colonnes variables : liste autorisée et `sql.Identifier` |
| Commandes | aucun shell, `eval`, `exec`, `pickle`, `yaml.load` ; `ffmpeg` / `ffprobe` lisent des fichiers du serveur |
| Appels vers une adresse choisie | seuls `yt-dlp` et `curl` (adresse venue de `yt-dlp`) trouvés |
| E-mails, CSV | valeurs échappées en HTML ; formules de tableur neutralisées |
| Fichiers | chemins construits à partir d'identifiants contrôlés (`storage/paths`) |
| Jetons | `HS256` imposé à la lecture ; aucun `.env`, clé ou cookie suivi par Git |
| Accès entre comptes | couvert par `tests/test_access_isolation.py` et les essais du front |

## Garde-fous (`tests/test_security_guards.py`)

Échouent si le code gagne : un shell, `eval` ou un chargement dangereux ; un nouveau programme
lancé ; un nouveau SQL assemblé ; une commande `yt-dlp` construite ailleurs ; une lecture de lien
sans contrôle. La liste relue est `tests/security_reviewed.py`. Ils reconnaissent des **formes** de
code : ils ne prouvent pas l'absence de toute faille.

## Non couvert

Dépendances (versions vulnérables) non auditées ; pas de test d'intrusion ; production non
examinée ; redirection HTTP d'un site autorisé vers une adresse privée non reproductible ici ;
conteneur toujours en `root` ; pas de limite de connexion par adresse tous comptes confondus.
