# Sécurité : liens, commandes, SQL

## Protections sur les liens

1. **Un seul contrôle** (`services/safe_links.check_link`) avant toute lecture : `http(s)`, site pris en charge
   (YouTube, Twitch, TikTok, Instagram ; seuls les deux premiers sont annoncés), sans identifiant, port inhabituel, espace ni `\`.
2. **Un seul constructeur** des commandes `yt-dlp` (`yt_dlp.command`) : `--` juste avant la cible, `--ignore-config`,
   et seuls les lecteurs de ces sites (le lecteur « generic » est désactivé).
3. `curl` (mesure du débit) : `http(s)` seulement, après `--`.
4. **Limites :** lecture d'un lien arrêtée après 45 s (sous-processus compris), 4 à la fois par processus ; aperçu
   public : 20 par minute et par adresse, 2 à la fois.
5. Port 8001 publié sur `127.0.0.1` seulement.

Les liens d'autres sites sont refusés.

## Règles tenues dans le code (relecture du 30 novembre 2026)

| Risque | Règle |
|---|---|
| SQL | les morceaux assemblés sont des constantes ou des choix dans une liste fermée ; les valeurs passent en paramètres ; colonnes variables : liste autorisée et `sql.Identifier` |
| Commandes | aucun shell, `eval`, `exec`, `pickle` ni `yaml.load` ; `ffmpeg` et `ffprobe` lisent des fichiers du serveur |
| Adresses choisies par un tiers | seuls `yt-dlp` et `curl` (adresse venue de `yt-dlp`) en appellent |
| E-mails, CSV | valeurs échappées en HTML ; formules de tableur neutralisées |
| Fichiers | chemins construits à partir d'identifiants contrôlés (`storage/paths`) |
| Jetons | `HS256` imposé à la lecture |
| Accès entre comptes | `tests/test_access_isolation.py` |

**Garde-fous** (`tests/test_security_guards.py`) : ils échouent si le code gagne un shell, `eval` ou un chargement
dangereux, un nouveau programme lancé, un nouveau SQL assemblé, une commande `yt-dlp` construite ailleurs ou une lecture
de lien sans contrôle. La liste relue est `tests/security_reviewed.py` : n'y ajouter une ligne qu'après avoir vérifié
d'où vient la valeur. Ils reconnaissent des **formes** de code et ne prouvent pas l'absence de toute faille.

## Non couvert

- Dépendances non auditées ; aucun test d'intrusion ; production non examinée.
- Redirection HTTP d'un site autorisé vers une adresse privée : non reproduite.
- Le conteneur tourne en `root`.
- La connexion se bloque par compte et adresse, sans limite par adresse **tous comptes confondus**.
