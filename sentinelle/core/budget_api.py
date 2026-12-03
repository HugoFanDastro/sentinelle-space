"""
Sentinelle Spatiale — BUDGET DE REQUÊTES API (demande 03/10)

Pourquoi ce fichier existe
─────────────────────────
Chaque module tape une API externe qui a ses propres limites. Ces limites
n'étaient écrites NULLE PART ailleurs que dans des commentaires de
`config.yaml` — impossible à vérifier, donc impossible à tenir.

Ici, la limite vit dans le CODE : une table déclarative (`BUDGETS`), un
calcul qui lit les crons RÉELS de `config.yaml`, et un calcul de PIRE CAS
(charge normale + rafale de retries). Le test `tests/test_budget_api.py`
échoue si un module dépasse sa marge — donc la marge ne peut pas mentir.

Trois notions distinctes, à ne PAS confondre
────────────────────────────────────────────
1. **CRON** = les polls de routine. Volontairement TRÈS BASSE : le
   budget quotidien doit rester minoritaire dans la limite de l'API, pour
   qu'une rafale de retries puisse encore passer dessous.
2. **RETRY** = la reprise après échec. Volontairement RÉCURRENT (défaut
   5 min, 4 tentatives) — mais JAMAIS illimité, et JAMAIS au point de
   manger le budget du cron. D'où le calcul de pire cas ci-dessous.
3. **CACHE** = ce qui évite de re-télécharger la MÊME chose au cycle
   suivant. C'est le troisième levier, et le seul qui attackait LL2 sans
   que personne ne le voie : une constante de cache déclarée mais jamais
   lue (INVENTAIRE_TTL_S, 03/10), puis un cache plus court que l'intervalle
   du cron (TLE 2 h pour un cron horaire). D'où `CACHE_PAR_MODULE` plus
   bas : chaque API y déclare CE QUI TIENT LE CACHE, pour que le test
   puisse vérifier qu'un cache inter-cycle couvre vraiment le cron.

`lancements` fait exception côté retry : le cron reste à `*/10` (demande
expresse 03/10) et son retry reste lent — la règle LL2 (`LL2_INTERVAL_MIN`,
jauge officielle à 15 req/h) est le vrai limiteur, un retry rapide ne
ferait que taper dans le vide.

Comment ajouter une API : une ligne dans `BUDGETS` + une ligne dans
`CACHE_PAR_MODULE`. Les tests vérifient aussi qu'aucune hôte d'API utilisée
dans le code n'est absente de la table, et qu'aucun module à API n'échappe
à la déclaration de cache.
"""

from __future__ import annotations

from dataclasses import dataclass

# ── Garde-fous globaux ───────────────────────────────────────────

#: On ne vise jamais plus de ce pourcentage de la limite d'une API.
#: Le reste (≥ 20 %) est la réserve qui absorbe les rafales de retry.
MARGE_SECU = 0.80

#: Délai (min) et nombre de tentatives du retry AUTO du superviseur.
#: Volontairement RÉCURRENT : une API qui revient 3 min après une panne
#: doit être retentée presque immédiatement, pas 15 min plus tard.
RETRY_AUTO_DELAI_MIN_DEFAUT = 5
RETRY_AUTO_MAX_DEFAUT = 4

#: Retries par module : (délai_min, max_tentatives).
#: `lancements` reste sur ses valeurs historiques (lent) — LL2.
RETRY_PAR_MODULE: dict[str, tuple[int, int]] = {
    "lancements": (15, 2),
}
RETRY_AUTO_DELAI_MIN = RETRY_AUTO_DELAI_MIN_DEFAUT
RETRY_AUTO_MAX = RETRY_AUTO_MAX_DEFAUT


def retry_du_module(module: str) -> tuple[int, int]:
    """(délai_min, max_tentatives) du retry auto pour `module`."""
    return RETRY_PAR_MODULE.get(module, (RETRY_AUTO_DELAI_MIN_DEFAUT, RETRY_AUTO_MAX_DEFAUT))


@dataclass(frozen=True)
class BudgetAPI:
    """Une API externe et le budget que la Sentinelle s'accorde.

    limite_req_jour : plafond RÉEL quand il est documenté (LL2 : jauge
                      officielle 15 req/h × 24). Sinon plafond
                      OPÉRATIONNEL choisi très largement au-dessus de
                      l'usage normal — l'objectif est de garder de la
                      marge, pas de deviner la limite d'un service gratuit.
    req_par_cycle     : requêtes d'un cycle NORMAL.
    req_par_cycle_max : requêtes du PIRE cycle plausible (pagination
                        complète, cache non respecté). Défaut = req_par_cycle.
    sur_retry         : True si un retry rejoue CES appels (par défaut).
                        False pour les appels « à la découverte » —
                        un retry les rejoue bien, mais l'approche
                        déjà connue est filtrée en BDD : le retry n'en
                        fait donc aucun.
    garde_cycle_min   : intervalle minimal RÉEL entre deux requêtes
                        imposé par le code (ex. LL2_INTERVAL_MIN = 30).
                        Le cron `*/10` ne peut pas faire plus de 48
                        requêtes/jour si le garde-fou dit 30 min.
    """

    module: str
    api: str
    hote: str
    limite_req_jour: int
    req_par_cycle: int
    req_par_cycle_max: int | None = None
    sur_retry: bool = True
    garde_cycle_min: int | None = None
    source: str = ""


# ── La table ─────────────────────────────────────────────────────

BUDGETS: tuple[BudgetAPI, ...] = (
    BudgetAPI(
        "lancements", "Launch Library 2", "ll.thespacedevs.com",
        limite_req_jour=360, req_par_cycle=1, req_par_cycle_max=2,
        sur_retry=False,
        garde_cycle_min=10,
        source="Jauge officielle GET /2.2.0/api-throttle/ : "
               "your_request_limit=15 sur limit_frequency_secs=3600, "
               "soit 360/j. La SONDE est gratuite (current_use inchangé "
               "après une vraie requête, mesuré 03/10) mais elle est "
               "comptée dans le pire cas. "
               "`sur_retry=False` : les retries passent par le MÊME "
               "garde-fou `_ll2_autorise()` que le cron, donc ils ne "
               "peuvent pas dépasser 1 appel par `LL2_INTERVAL_MIN` — "
               "ils ne consomment jamais de budget en plus. "
               "`req_par_cycle_max=2` = horizon détaillé + 1 page "
               "d'inventaire (le rafale est plafonné à 1 page/passage "
               "depuis le 03/10).",
    ),
    BudgetAPI(
        "lancements", "X API v2 (recherche récente, OPTIONNELLE)", "api.x.com",
        limite_req_jour=100, req_par_cycle=1, sur_retry=False,
        garde_cycle_min=30,
        source="Source OPTIONNELLE : X_BEARER_TOKEN absent = 0 requête. "
               "Quand le jeton est fourni, 1 recherche récente maximum par "
               "échec toutes les 30 min (X_INTERVAL_MIN), sans retry "
               "superviseur : plafond opérationnel 100/j, sous la marge de "
               "80 % (pire cas 48/j pour un échec). Une raison officielle "
               "ne change pas toutes les 10 min.",
    ),
    BudgetAPI(
        "geocroiseurs", "CNEOS Close Approach (cad.api)", "ssd-api.jpl.nasa.gov",
        limite_req_jour=400, req_par_cycle=1,
        source="JPL SSD/CNEOS : « limit requests to those reasonably "
               "necessary », « one API request at a time ». Pas de "
               "plafond chiffré → plafond opérationnel 400/j.",
    ),
    BudgetAPI(
        "geocroiseurs", "JPL SBDB (sbdb.api)", "ssd-api.jpl.nasa.gov",
        limite_req_jour=100, req_par_cycle=0, req_par_cycle_max=1,
        sur_retry=False,
        source="1 appel par NOUVELLE approche (external_id inconnu en "
               "BDD) : quasi nul en régime normal, et un retry ne le "
               "refait pas (l'approche est désormais connue).",
    ),
    BudgetAPI(
        "aurores", "NOAA SWPC (Kp + GOES + alertes + OVATION + prévision 3 j)",
        "services.swpc.noaa.gov",
        limite_req_jour=8000, req_par_cycle=9, req_par_cycle_max=9,
        sur_retry=False,
        source="Aucun plafond public (« generous amount for typical "
               "use »). Retour 10/10 : cron */5 pour le SUIVI de tempête "
               "(9 sources/cycle : Kp forecast + Kp 1-min + GOES "
               "X-rays + protons GOES ≥10 MeV + ACE SWEPAM + ACE MAG + "
               "alerts.json SWPC + prévision 3 jours pour les trous "
               "coronaux + prévision géographique OVATION) → 288 cycles/j "
               "= 2 592 req normales/j. "
               "`sur_retry=False` : les flux "
               "sont des photographies TEMPS RÉEL (le Kp 1-min se "
               "recalcule chaque minute) — rejouer un cycle échoué "
               "d'heure(s) après ne capturerait une donnée périmée, "
               "le cron suivant EST le retry naturel. Plafond "
               "opérationnel 8 000/j = pire cas 2 304 retenu sous 29 %.",
    ),
    BudgetAPI(
        "transits", "CelesTrak GP (gp.php)", "celestrak.org",
        limite_req_jour=100, req_par_cycle=1,
        source="CelesTrak impose « one-download-per-update » et met en "
               "garde contre les appels rapprochés. Plafond "
               "opérationnel 100/j (usage réel grâce au cache TLE : "
               "~16/j pour les 2 stations).",
    ),
    BudgetAPI(
        "cometes", "JPL SBDB Query (sbdb_query.api)", "ssd-api.jpl.nasa.gov",
        limite_req_jour=80, req_par_cycle=1,
        source="Catalogue complet (sb-kind=c, limit 5000) : 1 requête "
               "par cycle, volumineuse. Plafond opérationnel 80/j.",
    ),
    BudgetAPI(
        "missions", "Flux RSS NASA + ESA Top News", "nasa.gov / esa.int",
        limite_req_jour=200, req_par_cycle=3,
        source="Pas de plafond documenté. Plafond opérationnel 200/j "
               "pour les 3 flux du module (09/10 : catalogue élargi à "
               "TOUTES les missions NASA+ESA — ajout du ESA Top News "
               "pour couvrir les directions hors Space_Science ; pire "
               "cas 8 cycles × 3 req × (1+4 retries) = 120 sur 200).",
    ),
    BudgetAPI(
        "exoplanetes", "NASA Exoplanet Archive (TAP)", "exoplanetarchive.ipac.caltech.edu",
        limite_req_jour=40, req_par_cycle=1,
        source="TAP sync : pas de plafond chiffré. Plafond "
               "opérationnel 40/j (usage réel : 2/j).",
    ),
    BudgetAPI(
        "cosmos_violent", "GraceDB (liste + VOEvents)", "gracedb.ligo.org",
        limite_req_jour=120, req_par_cycle=9, req_par_cycle_max=9,
        source="API publique sans plafond chiffré. 1 requête de liste + "
               "au plus GW_VOEVENTS_MAX_PAR_CYCLE = 8 requêtes VOEvents, "
               "soit 9/cycle. Deux cycles/jour = 18 ; le pire cas compte "
               "4 retries de 9 requêtes (5 tentatives), soit 90/j. Les "
               "120/j sont un plafond OPÉRATIONNEL interne, pas une "
               "limite officielle GraceDB ; le budget est un audit, pas "
               "un compteur réseau bloquant.",
    ),
    BudgetAPI(
        "cosmos_violent", "ATel (liste + corps)", "astronomerstelegram.org",
        limite_req_jour=120, req_par_cycle=6,
        source="1 requête de liste + au plus ATEL_CORPS_MAX_PAR_CYCLE = "
               "5 corps de télégramme par cycle, soit 6/cycle. Deux "
               "cycles/jour = 12 ; avec 4 retries de 6 requêtes, 60/j. "
               "Les 120/j sont un plafond OPÉRATIONNEL interne, pas une "
               "limite officielle ATel ; le budget est un audit, pas un "
               "compteur réseau bloquant.",
    ),
    BudgetAPI(
        "cosmos_violent", "TNS (recherche + fiches objets)", "wis-tns.org",
        limite_req_jour=300, req_par_cycle=13, req_par_cycle_max=13,
        source="TNS impose un quota sur FENETRE GLISSANTE DE 60 s, dont "
               "le sous-quota « search » est le plus étroit — d'où "
               "TNS_FICHES_MAX_PAR_CYCLE = 12 (plafond du code, plus un "
               "espace de 0,5 s entre deux fiches) et non le [:40] "
               "magique d'avant l'audit 03/10, qui faisait 41 requêtes "
               "d'un cycle en rafale. Plafond opérationnel 300/j. "
               "req_par_cycle = 1 search + 12 fiches.",
    ),
    BudgetAPI(
        "apod", "NASA WordPress (apod-basic)", "science.nasa.gov",
        limite_req_jour=30, req_par_cycle=1,
        source="Source primaire (le CDN WordPress n'a pas de quota "
               "documenté) ; repli api.nasa.gov sous clé. Plafond "
               "opérationnel 30/j — le cache 600 s fait que les 3 dates "
               "de rattrapage d'un cycle = 1 requête.",
    ),
    BudgetAPI(
        "surveillance_flux", "Flux RSS officiels (santé)",
        "esa.int / nasa.gov / phys.org",
        limite_req_jour=60, req_par_cycle=4, sur_retry=False,
        source="4 flux uniques (NASA news-release, NASA breaking, ESA "
               "TopNews, Phys.org), 4 contrôles/j (cron 0 */6) = 16 "
               "requêtes normales/j. Plafond opérationnel 60/j : large "
               "marge pour les redémarrages et les audits manuels. "
               "sur_retry=False : un contrôle réseau est déjà rejoué au "
               "créneau suivant, un retry immédiat ne servirait à rien.",
    ),
    BudgetAPI(
        "actus", "Flux RSS ESA + NASA", "esa.int / nasa.gov",
        limite_req_jour=60, req_par_cycle=3,
        source="Pas de plafond documenté. Plafond opérationnel 60/j.",
    ),
    BudgetAPI(
        "anecdotes", "Gemini (génération)", "generativelanguage.googleapis.com",
        limite_req_jour=60, req_par_cycle=1,
        source="Quota Gemini gratuit large. Plafond opérationnel "
               "volontairement bas : 60/j (usage réel 1/j, seulement "
               "quand le lot d'anecdotes doit être réapprovisionné).",
    ),
    BudgetAPI(
        "quiz", "Gemini (banque de questions)",
        "generativelanguage.googleapis.com",
        limite_req_jour=60, req_par_cycle=1, sur_retry=False,
        source="Même quota Gemini que les anecdotes. Le job quiz ne fait "
               "qu'un appel par jour, et seulement si la banque tombe sous "
               "SEUIL_REAPPRO : 1 requête/j en régime normal, plafond "
               "opérationnel 60/j. La commande /quiz ne fait aucun appel.",
    ),
    BudgetAPI(
        "atmosphere", "JPL Scout (scout.api)", "ssd-api.jpl.nasa.gov",
        limite_req_jour=1500, req_par_cycle=1, req_par_cycle_max=4,
        sur_retry=False,
        garde_cycle_min=5,
        source="La même politique « reasonably necessary » que cad.api "
               "(même hôte). Cron */5 = 288 cycles ; req normale = 1 "
               "liste/cycle (288/j). Pire cas 4 req/cycle = 3 détail-orbites "
               "(MAX_SCOUT_PAR_CYCLE) + 1 liste : ne tombe QUE si un caDist "
               "passe sous le seuil — régime de crise, par définition rare. "
               "sur_retry=False : le cron à */5 EST le retry (urgence de "
               "5 min), un rattrapage en plus ne ferait que taper du vide. "
               "garde_cycle_min=5 : le détail-orbites est espacé d'un cycle.",
    ),
    BudgetAPI(
        "atmosphere", "JPL Fireball (fireball.api)", "ssd-api.jpl.nasa.gov",
        limite_req_jour=400, req_par_cycle=1, sur_retry=False,
        source="Même hôte. 1 requête/cycle (288/j au cron */5). "
               "sur_retry=False : le cron EST le retry (données capteurs, "
               "rafraîchies à l'heure — 5 min de décalage supplémentaire "
               "ne perd aucun événement, fenêtre de 48 h de toute façon).",
    ),
    BudgetAPI(
        "rentrees", "Space-Track TIP + SATCAT + GP", "space-track.org",
        limite_req_jour=1000, req_par_cycle=3, req_par_cycle_max=5,
        sur_retry=False,
        source="Space-Track documente 30 requêtes/min et 300/h, TIP 1/h, "
               "GP 1/h et SATCAT 1/j. Un cycle compte TROIS requêtes "
               "d'authentification/lecture : POST /ajaxauth/login, GET TIP, "
               "GET /ajaxauth/logout — le logout était omis du calcul "
               "antérieur de 216. Le GP groupé est limité à 1/h (cache 1 h) "
               "et le SATCAT à 1 requête par cycle au plus (cache 24 h) : "
               "req_par_cycle_max=5. Cron horaire = 24 cycles × 3 = 72/j. "
               "Sous 12 h, le one-shot 10 min ajoute 72 cycles × 3 = 216 "
               "requêtes ; avec le GP (24 + jusqu'à 12 en one-shot) et le "
               "SATCAT (≤24), le pire jour réaliste reste ~336–348, sous "
               "1000/j. Pic horaire : 6 one-shots + 1 cron = 7×3 + GP + "
               "SATCAT ≈ 23, sous 300/h. sur_retry=False : le cron et le "
               "one-shot SONT le retry.",
    ),
)


# ── Le cache : ce qui évite de re-télécharger ────────────────────

#: Trois NATURES de cache — les confondre est l'erreur classique :
#:
#:   inter_cycle  = la donnée est réutilisée d'un cron au suivant.
#:                  INVARIANT : durée ≥ intervalle du cron. Sinon le
#:                  cache ne sert à rien (le cas TLE 2 h / cron horaire).
#:   intra_cycle  = le cache ne sert qu'à l'INTÉRIEUR d'un même cycle
#:                  (les 3 dates de rattrapage APOD partagent 1 requête).
#:                  Durée courte = correct, et même souhaitable.
#:   aucun        = AUCUNE mémorisation, et c'est VOLONTAIRE : la donnée
#:                  est si volatile qu'un cache masquerait un événement
#:                  (Kp NOAA rafraîchi toutes les 3 h, flux RSS). Dans
#:                  ce cas la justification doit être écrite — c'est
#:                  elle que le test relit.
@dataclass(frozen=True)
class CacheAPI:
    """Ce qui tient le cache d'un module à API."""

    module: str
    nature: str                     # inter_cycle | intra_cycle | aucun
    constante: str = ""             # nom de la constante de durée
    fichier: str = ""               # module qui la déclare
    unite: str = "s"                # "s" (timedelta, ou valeur nue) | "min"
    justification: str = ""         # pourquoi « aucun » est assumé


#: Un module = une entrée. La couverture est VÉRIFIÉE par
#: `tests/test_budget_api.py` : une API ajoutée dans `BUDGETS` sans entrée
#: ici fait échouer ce test.
CACHE_PAR_MODULE: dict[str, CacheAPI] = {
    "lancements": CacheAPI(
        "lancements", "inter_cycle", "INVENTAIRE_TTL_S",
        "sentinelle/modules/lancements/launch_service.py", "s",
        "L'inventaire LL2 fait 5 pages de 100 : le re-paginer en entier "
        "chaque 10 min serait absurde. TTL 6 h ≥ cron 10 min.",
    ),
    "transits": CacheAPI(
        "transits", "inter_cycle", "TLE_CACHE_DUREE",
        "sentinelle/modules/transits/transits_service.py", "s",
        "CelesTrak n'autorise qu'un téléchargement par mise à jour. "
        "TLE 3 h ≥ cron 2 h — le cron horaire d'avant l'audit ne "
        "re-contrôlait que des TLE déjà en cache.",
    ),
    "apod": CacheAPI(
        "apod", "intra_cycle", "WP_CACHE_TTL_S",
        "sentinelle/modules/apod/apod_service.py", "s",
        "Volontairement COURT (600 s) : il déduplique les 3 dates de "
        "rattrapage d'un même cycle, pas les cycles. Un cron à 24 h ne "
        "peut pas exiger 24 h de cache.",
    ),
    "atmosphere": CacheAPI(
        "atmosphere", "aucun", justification=(
            "Scout et Fireball sont des flux de VEILLE : Scout recalcule "
            "les orbites toutes les ~5 min (une confirmation d'impact "
            "peut montrer entre deux polls) et Fireball est alimenté par "
            "capteurs à tout moment. Un cache masquerait le signal. La "
            "répétition est neutralisée par anti-doublon BDD "
            "(scout_vus par objet à fraction ×2 ; fireball_vus à la "
            "seconde), pas par cache."),
    ),
    "geocroiseurs": CacheAPI(
        "geocroiseurs", "aucun", justification=(
            "cad.api renvoie les approches < 1 LD des N prochains jours : "
            "la réponse change à chaque tick et la re-télécharger est le "
            "comportement correct. Le coût n'est pas là : l'appel cher "
            "est le get_sbdb, et il est déjà filtré : 1 fois par NOUVELLE "
            "approche (anti-doublon BDD AVANT l'appel)."),
    ),
    "aurores": CacheAPI(
        "aurores", "aucun", justification=(
            "Un cache ici serait un BUG : le Kp NOAA se rafraîchit toutes "
            "les 3 h, les X-rays GOES toutes les minutes et OVATION "
            "toutes les ~5 min. Retenir une tempête ou une prévision "
            "géographique déjà en cours masquerait la montée. La "
            "répétition est neutralisée ailleurs : anti-spam par CLÉ "
            "D'ÉPISODE (specs 4.9), pas par cache."),
    ),
    "cometes": CacheAPI(
        "cometes", "aucun", justification=(
            "sbdb_query renvoie `last_obs`, qui change à chaque observation : "
            "cacher figerait le suivi des magnitudes. 1 requête de 5000 "
            "lignes par cycle, 8 cycles/j, pire cas 50 % du plafond."),
    ),
    "missions": CacheAPI(
        "missions", "aucun", justification=(
            "Flux RSS : 3 requêtes par cycle (09/10 : + ESA Top News, "
            "catalogue missions élargi à TOUTES les missions NASA+ESA), "
            "8 cycles/j. Un cache ferait perdre des news publiées entre "
            "deux cycles — l'inverse de l'objectif."),
    ),
    "exoplanetes": CacheAPI(
        "exoplanetes", "aucun", justification=(
            "TAP exoplanetarchive : 1 requête par cycle, 2 cycles/j "
            "(usage réel 2/j, pire cas 10 sur 40)."),
    ),
    "cosmos_violent": CacheAPI(
        "cosmos_violent", "aucun", justification=(
            "GraceDB trie par `created` et ATel par date : les deux "
            "flux sont des FILS d'événements, un cache les perdrait. "
            "Le coût est maîtrisé par le plafond de fiches TNS et par "
            "l'anti-doublon BDD."),
    ),
    "surveillance_flux": CacheAPI(
        "surveillance_flux", "aucun", justification=(
            "Un cache masquerait exactement ce que la surveillance doit "
            "voir : un flux qui tombe en 404 ou se vide. 4 GET par "
            "contrôle, 4 contrôles/j, pire cas 16/j sur un plafond de 60."),
    ),
    "actus": CacheAPI(
        "actus", "aucun", justification=(
            "3 flux RSS, 1 cycle/j : le cache ne servirait qu'en cas de "
            "double tick le même jour."),
    ),
    "anecdotes": CacheAPI(
        "anecdotes", "aucun", justification=(
            "Génération Gemini : 1 appel par cycle, et seulement quand le "
            "lot doit être réapprovisionné (l'accumulation est en base, "
            "c'est le « cache » réel)."),
    ),
    "quiz": CacheAPI(
        "quiz", "aucun", justification=(
            "Banque persistante en base : aucun cache mémoire n'est "
            "nécessaire. Le job quotidien ne demande un lot Gemini que si "
            "le stock total descend sous SEUIL_REAPPRO, et /quiz ne fait "
            "aucun appel réseau."),
    ),
    "rentrees": CacheAPI(
        "rentrees", "inter_cycle", "GP_CACHE_TTL_S",
        "sentinelle/modules/rentrees/rentrees_service.py", "s",
        "Le TIP n'est JAMAIS caché (prévision révisable) ; seul le GP est "
        "groupé et mémorisé 1 h dans source_state, ce qui couvre le cron "
        "horaire et empêche le one-shot de 10 min de consommer un second "
        "slot GP. Le SATCAT reste mémorisé 24 h séparément."),
}


def lignes_cache() -> list[dict]:
    """Une ligne par module : cache réel comparé à son cron réel."""
    crons = crons_du_config()
    out = []
    for module, c in CACHE_PAR_MODULE.items():
        cron = crons.get(module, "")
        n = creneaux_par_jour(cron)
        intervalle = (1440 / n) if n else None
        out.append({
            "module": module,
            "nature": c.nature,
            "constante": c.constante or "—",
            "cron": cron or "(absent)",
            "intervalle_min": intervalle,
            "duree_min": duree_cache_min(c),
            "couvre_le_cron": (
                None if (intervalle is None or c.nature != "inter_cycle")
                else duree_cache_min(c) >= intervalle
            ),
            "justification": c.justification,
        })
    return out


def duree_cache_min(c: CacheAPI) -> float | None:
    """Durée réelle du cache en MINUTES, lue dans le code du module.

    Lis la VRAIE constante (et pas une recopie dans cette table) : c'est
    le seul moyen de détecter le vice d'origine — une constante écrite
    côté code mais jamais câblée, donc un cache annoncé et inexistant.

    `unite` est DÉCLARÉE par entrée, jamais devinée : INVENTAIRE_TTL_S
    vaut 6 × 3600 (secondes) et non 6 h… en minutes. Deviner l'unité
    depuis le nom du suffixe est exactement le genre de raccourci qui
    produit un audit faux dans les deux sens.
    """
    if not c.constante or not c.fichier:
        return None
    import importlib

    module_py = importlib.import_module(c.fichier.replace("/", ".").removesuffix(".py"))
    brut = getattr(module_py, c.constante)
    if hasattr(brut, "total_seconds"):          # timedelta → toujours en s
        return brut.total_seconds() / 60
    if c.unite not in ("s", "min"):
        raise ValueError(f"unité de cache inconnue : {c.unite!r}")
    return float(brut) / 60 if c.unite == "s" else float(brut)


def caches_sans_justification() -> list[str]:
    """Modules « aucun » dont la raison n'est pas écrite (= cache subi)."""
    return sorted(
        m for m, c in CACHE_PAR_MODULE.items()
        if c.nature == "aucun" and len(c.justification) < 30
    )


# ── Lecture des crons réels ──────────────────────────────────────

def modules_desactives() -> set[str]:
    """Modules déclarés dans le scheduler config mais `enabled: false`.

    Un module présent dans le scheduler mais `enabled: false` possède
    déjà sa ligne budgétaire, mais son cron n'est pas une réalité :
    il sort de l'audit jusqu'à son activation."""
    from sentinelle.core.config import config

    return {
        module
        for module, cfg in config.SCHEDULER_CONFIG.items()
        if isinstance(cfg, dict) and not cfg.get("enabled", False)
    }


def creneaux_par_jour(cron: str) -> int:
    """Nombre de déclenchements PAR JOUR d'un cron APScheduler (5 champs).

    Formes couvertes — les seules utilisées dans `config.yaml` :
      "*/10 * * * *"  → 144        "0 */2 * * *"   → 12
      "0 * * * *"     → 24         "0 3,15 * * *"  → 2
      "30 7 * * *"    → 1          "45 6 * * *"    → 1
    Renvoie 0 si la forme n'est pas reconnue : l'audit le signale alors
    au lieu de sous-estimer silencieusement la charge.
    """
    try:
        minute, heure, jour, mois, dow = cron.split()
    except ValueError:
        return 0
    if (jour, mois) != ("*", "*"):
        return 0  # calendrier annuel/mensuel : pas de projection fiable

    # Champ jour-de-semaine (Position 5) : une liste/nombre refuse le
    # déclenchement certains jours — le module tourne MOINS que le même
    # cron en `*` (ex. "0 19 * * 5,6" = 2 nuits/semaine sur 7).
    # Projection : n_dow/7 du déclenchement hebdo.
    if dow != "*":
        try:
            n_dow = len([x for x in dow.split(",") if x.strip()])
        except ValueError:
            return 0
        if n_dow == 0:
            return 0
        facteur = n_dow / 7.0
    else:
        facteur = 1.0

    if minute == "*":
        # `* * * * *` = toutes les minutes. Sans cette branche, le calcul
        # retombait sur `len(["*"]) * 24` = 24 passages/jour (constaté
        # le 10/11 en passant diffusion_temps_reel à chaque minute).
        if heure == "*":
            return max(1, round(1440 * facteur))
        return 0

    if minute.startswith("*/"):
        pas = float(minute[2:])
        if heure == "*":
            return max(1, round(1440 / pas * facteur))
        if heure.startswith("*/"):
            return max(1, round(1440 / (pas * float(heure[2:])) * facteur))
        return 0

    minutes = [x for x in minute.split(",") if x.strip()]
    if not minutes:
        return 0
    if heure == "*":
        return max(1, round(len(minutes) * 24 * facteur))
    if heure.startswith("*/"):
        # "0 */2 * * *" → 12 (le bug d'origine : "*/2".split(",") donnait
        # une "heure" et donc 1 seul créneau/jour au lieu de 12)
        return max(1, round(len(minutes) * (24 // float(heure[2:])) * facteur))
    heures = [x for x in heure.split(",") if x.strip()]
    return max(1, round(len(minutes) * len(heures) * facteur))


def crons_du_config() -> dict[str, str]:
    """Cron RÉEL de chaque module activé, lu depuis `config.yaml`."""
    from sentinelle.core.config import config

    return {
        module: cfg.get("frequency", "")
        for module, cfg in config.SCHEDULER_CONFIG.items()
        if isinstance(cfg, dict) and cfg.get("enabled")
    }


# ── Les calculs ──────────────────────────────────────────────────

def lignes_audit() -> list[dict]:
    """Une ligne d'audit par API : cron réel, charge normale, pire cas.

    Les modules désactivés (`enabled: false`) sortent de l'audit :
    leur cron n'est pas encore une réalité mesurée.
    """
    crons = crons_du_config()
    inactifs = modules_desactives()
    out = []
    for b in BUDGETS:
        if b.module in inactifs:
            continue
        cron = crons.get(b.module, "")
        brut = creneaux_par_jour(cron)
        # Un garde-fou dans le code peut réduire la cadence réelle.
        eff = brut
        if b.garde_cycle_min and brut:
            eff = min(brut, int(1440 / b.garde_cycle_min))
        maxi = b.req_par_cycle_max if b.req_par_cycle_max is not None else b.req_par_cycle
        retries_max = retry_du_module(b.module)[1]

        normale = eff * b.req_par_cycle
        # PIRE CAS : le cycle le plus gourmand + tous ses retries.
        pire = eff * (maxi + (retries_max * maxi if b.sur_retry else 0))
        out.append({
            "module": b.module,
            "api": b.api,
            "hote": b.hote,
            "cron": cron or "(absent de scheduler:)",
            "creneaux_jour": eff,
            "req_par_cycle": b.req_par_cycle,
            "req_par_cycle_max": maxi,
            "sur_retry": b.sur_retry,
            "garde_cycle_min": b.garde_cycle_min,
            "normal_jour": normale,
            "pire_jour": pire,
            "limite_jour": b.limite_req_jour,
            "taux_normal": (normale / b.limite_req_jour) if b.limite_req_jour else 1.0,
            "taux_pire": (pire / b.limite_req_jour) if b.limite_req_jour else 1.0,
            "retries": retries_max,
            "source": b.source,
        })
    return out


def depassements() -> list[dict]:
    """Lignes dont le PIRE CAS dépasse `MARGE_SECU` de la limite."""
    return [l for l in lignes_audit() if l["taux_pire"] > MARGE_SECU]


def creneaux_max_autorises(b: BudgetAPI) -> int:
    """Nombre de crons/jour tenant dans la marge, pire cas inclus."""
    maxi = b.req_par_cycle_max if b.req_par_cycle_max is not None else b.req_par_cycle
    retries_max = retry_du_module(b.module)[1]
    par_tick = maxi * (1 + retries_max)
    if par_tick <= 0:
        return 0
    return int((b.limite_req_jour * MARGE_SECU) // par_tick)


DASH = "—"


def markdown() -> str:
    """Le contenu de BUDGET_API.md, genere depuis la table.

    Pourquoi une fonction et pas un .md ecrit a la main : ce document
    n'aurait AUCUNE valeur s'il pouvait diverger du code. Ici les deux
    sortent de la meme source, et `tests/test_budget_api.py` echoue si
    le fichier n'est plus a jour — donc « la limite reelle » et « la
    limite ecrite » ne peuvent pas se separer.
    """
    lignes = lignes_audit()
    marge = depassements()
    md = [
        "# Limites autorisees par API",
        "",
        "> **Fichier genere depuis le code** — source : "
        "`sentinelle/core/budget_api.py`.",
        "> Ne pas editer a la main : un test echoue si ce fichier diverge",
        "> de la table. Pour changer une limite, editer la table puis",
        "> regenerer (commande dans AGENTS.md, section 11 quater).",
        "",
        "## La regle",
        "",
        "On ne vise jamais plus de **%d%%** d'une limite d'API (constante"
        % (MARGE_SECU * 100),
        "`MARGE_SECU`). Le reste est la reserve qui absorbe une rafale de",
        "retries : la marge se juge donc sur le **PIRE CAS**, jamais sur la",
        "seule charge normale.",
        "",
        "- **normal/jour** = declenchements/jour x requetes par cycle ;",
        "- **pire/jour** = declenchements/jour x (requetes du pire cycle",
        "  + tous ses retries) ;",
        "- un **garde-fou** dans le code (ex. `LL2_INTERVAL_MIN = 10`) peut",
        "  reduire la cadence reelle sous celle du cron ; le tableau en tient",
        "  compte ;",
        "- `retry = 0` : le retry rejoue l'appel, mais celui-ci est filtre",
        "  par l'anti-doublon en base et ne reclame donc aucun budget.",
        "",
        "## Les limites",
        "",
        "| module | API | hote | limite/j | creneaux/j | req/cycle | retry"
        " | normal/j | pire/j | pire / limite |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for x in lignes:
        retry = "%dx" % x["retries"] if x["sur_retry"] else "0"
        if x["garde_cycle_min"]:
            retry += " (garde %d min)" % x["garde_cycle_min"]
        md.append(
            "| `%s` | %s | `%s` | **%d** | %d | %d (max %d) | %s | %d | %d | %.0f%% |"
            % (x["module"], x["api"], x["hote"], x["limite_jour"],
               x["creneaux_jour"], x["req_par_cycle"], x["req_par_cycle_max"],
               retry, x["normal_jour"], x["pire_jour"], x["taux_pire"] * 100)
        )
    md += [
        "",
        ("**Marge respectee sur les %d API listees.**" % len(lignes)
         if not marge else
         "**MARGE FRANCHEE** : " + ", ".join(
             "`%s` / %s" % (d["module"], d["api"]) for d in marge)),
        "",
        "## Crons reels",
        "",
        "Le cron est relu dans `config.yaml` au moment de l'audit, donc ces",
        "valeurs sont celles que la Sentinelle applique reellement.",
        "",
        "| module | cron | declenchements/jour | toutes les |",
        "|---|---|---:|---:|",
    ]
    crons = crons_du_config()
    for module in sorted(crons):
        n = creneaux_par_jour(crons[module])
        toutes = "%g min" % (1440 / n) if n else "ponctuel"
        md.append("| `%s` | `%s` | %d | %s |" % (module, crons[module], n, toutes))
    md += [
        "",
        "## Cache par API",
        "",
        "Ce qui evite de re-telercharger. Un cache `inter_cycle` doit",
        "couvrir l'intervalle du cron, sinon il ne sert a rien.",
        "",
        "| module | nature | constante | duree | intervalle cron | couvre ? |",
        "|---|---|---|---:|---:|---|",
    ]
    for c in lignes_cache():
        duree = "%g min" % c["duree_min"] if c["duree_min"] else DASH
        intervalle = "%g min" % c["intervalle_min"] if c["intervalle_min"] else DASH
        if c["intervalle_min"] is None:
            couvre = DASH
        elif c["couvre_le_cron"] is None:
            couvre = "n/a"
        else:
            couvre = "**OUI**" if c["couvre_le_cron"] else "**NON**"
        md.append("| `%s` | %s | `%s` | %s | %s | %s |" % (
            c["module"], c["nature"], c["constante"], duree, intervalle, couvre))
    md += [
        "",
        "Natures :",
        "",
        "- `inter_cycle` — la donnee est reutilisee d'un cron au suivant, la",
        "  duree doit donc couvrir l'intervalle du cron ;",
        "- `intra_cycle` — la duree courte est assumee : elle deduplique les",
        "  appels d'un MEME cycle (APOD : 3 dates de rattrapage = 1 requete) ;",
        "- `aucun` — la donnee est si volatile qu'un cache masquerait un",
        "  evenement (Kp NOAA, flux RSS) ; la raison est ecrite dans le code.",
        "",
    ]
    return chr(10).join(md) + chr(10)


def resume() -> str:
    """Tableau lisible (diagnostic / revue manuelle).

    Deux blocs : la CHARGE (cron x requetes x retries) puis le CACHE
    (ce qui evite de re-telecharger). Le second bloc est celui qui a
    trouve le vice des transits et celui du TNS : sans lui, la charge
    annoncait des chiffres exacts pendant qu'un plafond invisible
    faisait 41 requetes par cycle.
    """
    l1 = [
        "",
        "Budget API — charge quotidienne par module",
        f"{'module':<15}{'api':<26}{'cron':<15}{'n/j':>5}"
        f"{'normal':>8}{'pire':>7}{'limite':>8}{'taux':>7}",
    ]
    for l in lignes_audit():
        l1.append(
            f"{l['module']:<15}{l['api'][:25]:<26}{l['cron'][:14]:<15}"
            f"{l['creneaux_jour']:>5}{l['normal_jour']:>8}{l['pire_jour']:>7}"
            f"{l['limite_jour']:>8}{l['taux_pire'] * 100:>6.0f}%"
        )
    dep = depassements()
    l1.append(
        "Marge respectée sur toute la table."
        if not dep
        else "⚠️ MARGE FRANCHÉE : "
        + ", ".join(f"{d['module']}/{d['api']}" for d in dep)
    )

    l1 += [
        "",
        "Cache par module — un cache inter_cycle doit COUVRIR le cron",
        f"{'module':<15}{'nature':<13}{'constante':<20}{'cron':<14}"
        f"{'toutes les':>12}{'cache':>10}  couvre ?",
    ]
    for l in lignes_cache():
        if l["intervalle_min"] is None:
            intervalle, duree, couvre = "—", "—", "—"
        else:
            intervalle = f"{l['intervalle_min']:g} min"
            duree = f"{l['duree_min']:g} min" if l["duree_min"] else "—"
            if l["couvre_le_cron"] is None:
                couvre = "n/a"
            else:
                couvre = "OUI" if l["couvre_le_cron"] else "NON ⚠️"
        l1.append(
            f"{l['module']:<15}{l['nature']:<13}{l['constante']:<20}"
            f"{l['cron'][:13]:<14}{intervalle:>12}{duree:>10}  {couvre}"
        )
    l1.append("")
    return chr(10).join(l1)
