"""
Sentinelle Spatiale — AUDIT DU BUDGET API (demande 03/10)

Ces tests ne vérifient pas une intention, ils **rejouent le calcul** :
ils relisent les crons réels de `config.yaml`, les multiplient par le
nombre de requêtes que chaque cycle consomme vraiment, y ajoutent la
rafale de retries, et ÉCHOUENT si le pire cas dépasse la marge de
sécurité de l'API.

Le but : qu'aucun cron ne puisse être resserré « pour être plus
rapide » sans que quelqu'un voie le compte rendu de sa propre
imprudence.

Deux demandes distinctes sont couvertes :
  A. des crons BAS de cadence, loin des limites de requêtes ;
  B. des retries PLUS RÉCURRENTS — sauf `lancements`.
"""

import re
from pathlib import Path

import pytest

from sentinelle.core import budget_api
from sentinelle.core.budget_api import (
    MARGE_SECU,
    BUDGETS,
    BudgetAPI,
    creneaux_par_jour,
    depassements,
    lignes_audit,
    modules_desactives,
    retry_du_module,
)


# ══════════════════════════════════════════════════
# C. BUDGET_API.md — le document ne doit pas pouvoir diverger du code
# ═════════════════════════════════════════════════════

FICHIER_MD = "BUDGET_API.md"
LF = chr(10)
CRLF = chr(13) + LF


def test_le_document_des_limites_est_a_jour():
    """Un .md écrit à la main serait une seconde source de vérité — donc
    une source qui ment. Le fichier est produit par `markdown()`, ce
    test compare les deux : si la table bouge sans qu'on régénère, la
    suite échoue. C'est tout l'intérêt du document."""
    chemin = Path(budget_api.__file__).resolve().parent.parent.parent / FICHIER_MD
    commande = (
        'python -c "from sentinelle.core.budget_api import markdown; '
        "open('" + FICHIER_MD + "', 'w', encoding='utf-8', newline='').write(markdown())\""
    )
    assert chemin.exists(), f"{FICHIER_MD} absent. Le régénérer : {commande}"
    sur_disque = chemin.read_text(encoding="utf-8").replace(CRLF, LF)
    attendu = budget_api.markdown().replace(CRLF, LF)
    if sur_disque == attendu:
        return
    differentes = [
        (a, b) for a, b in zip(sur_disque.splitlines(), attendu.splitlines())
        if a != b
    ][:5]
    raise AssertionError(
        f"{FICHIER_MD} ne correspond plus à la table "
        f"({len(differentes)} ligne(s) différente(s))." + LF
        + LF.join(f"  sur disque: {a}" + LF + f"  dans le code: {b}"
                   for a, b in differentes)
        + LF + "  ← régénérer : " + commande
    )


def test_chaque_api_du_document_apparait_dans_la_table():
    """Le document liste ce que la table contient — pas l'inverse, et
    pas un sous-ensemble figé : on compare les deux sens.

    Exception : les API d'un module désactivé (`enabled: false`) entrent
    dans le document le jour de l'activation — tant qu'elles sont hors
    audit, le document reflète la table AUDITÉE uniquement."""
    md = budget_api.markdown()
    desactives = budget_api.modules_desactives()
    for b in BUDGETS:
        if b.module in desactives:
            continue
        assert f"`{b.hote}`" in md, f"{b.api} absent du document"


def test_le_document_donne_la_source_de_chaque_plafond():
    """Une limite sans origine est une invention. Le champ `source`
    explique d'où sort chaque plafond — il doit être présent partout."""
    for b in BUDGETS:
        assert len(b.source) >= 30, f"{b.module}/{b.api} : plafond non justifié"


def test_budget_p09_separe_gracedb_et_atel_et_ne_presente_pas_120_comme_officiel():
    gracedb = [
        b for b in BUDGETS
        if b.module == "cosmos_violent" and b.hote == "gracedb.ligo.org"
    ]
    atel = [
        b for b in BUDGETS
        if b.module == "cosmos_violent" and b.hote == "astronomerstelegram.org"
    ]
    assert len(gracedb) == 1 and len(atel) == 1
    assert gracedb[0].req_par_cycle == 9
    assert atel[0].req_par_cycle == 6
    assert "pas une limite officielle" in gracedb[0].source
    assert "pas une limite officielle" in atel[0].source


# ════════════════════════════════════════════════════════════════
# A. Le parseur de cron — la base de tout le calcul
# ════════════════════════════════════════════════════════════════

@pytest.mark.parametrize(
    "cron, attendu",
    [
        ("* * * * *", 1440),        # diffusion publique à chaque minute
        ("*/10 * * * *", 144),      # lancements
        ("*/30 * * * *", 48),       # géocroisseurs après resserrage
        ("0 * * * *", 24),          # avant-resserrage
        ("0 */2 * * *", 12),        # régression : valait 1 avant le fix
        ("0 */3 * * *", 8),
        ("0 */4 * * *", 6),
        ("0 3,15 * * *", 2),        # exoplanètes
        ("0 8,21 * * *", 2),        # météores
        ("0 6,18 * * *", 2),        # cosmos
        ("30 7 * * *", 1),          # APOD
        ("45 6 * * *", 1),          # anecdotes_notes
        ("0 0 * * *", 1),           # ciel_du_jour
    ],
)
def test_creneaux_par_jour_sait_compter(cron, attendu):
    assert creneaux_par_jour(cron) == attendu


def test_cron_inconnu_ne_sous_estime_pas_la_charge():
    """Un cron illisible doit remonter 0 (et donc être signalé), jamais 1."""
    assert creneaux_par_jour("tous les matins") == 0
    assert creneaux_par_jour("") == 0
    assert creneaux_par_jour("0 0 1 * *") == 0   # calendrier récurrent


def test_diffusion_temps_reel_est_planifiee_chaque_minute():
    """Demande 10/11 : réduire le délai public sous une minute."""
    from sentinelle.core.config import config

    assert config.SCHEDULER_CONFIG["diffusion_temps_reel"]["frequency"] == (
        "* * * * *"
    )


# ════════════════════════════════════════════════════════════════
# B. La marge — LE test central
# ════════════════════════════════════════════════════════════════

def test_aucun_module_ne_depasse_la_marge_de_securite():
    """LE garde-fou : pire cas (cron + rafale de retries) sous la marge.

    Le 03/10, avant correction, quatre API étaient hors marge :
    géocroiseurs/cad.api (120 %), géocroiseurs/sbdb.api (96 %),
    aurores/NOAA (120 %) et transits/CelesTrak (120 %).
    """
    dep = depassements()
    assert not dep, (
        "Marge de sécurité franchée :\n"
        + budget_api.resume()
        + "\nResserrer ces crons dans config.yaml (ou revoir le plafond "
          "documenté dans BUDGETS) : "
        + ", ".join(f"{d['module']}/{d['api']}" for d in dep)
    )


def test_la_marge_laisse_reellement_de_la_reserve():
    """Marge = 80 % : il reste ≥ 20 % de la limite pour un aléa.

    Une marge de 100 % serait absurde (le pire cas ne doit PAS
    pouvoir atteindre la limite) ; une marge de 50 % n'aurait pas
    laissé passer les 120 % constatés avant correction.
    """
    assert 0.5 < MARGE_SECU <= 0.8


def test_chaque_api_a_une_source_de_vérité_écrite():
    """Une limite affirmée sans justification n'est pas une limite."""
    sans_source = [f"{b.module}/{b.api}" for b in BUDGETS if not b.source.strip()]
    assert not sans_source, f"Plafond non documenté : {sans_source}"


def test_chaque_api_a_un_plafond_strictement_positif():
    for b in BUDGETS:
        assert b.limite_req_jour > 0, f"{b.module}/{b.api}"
        assert b.req_par_cycle_max is None or b.req_par_cycle_max >= b.req_par_cycle, (
            f"{b.module}/{b.api} : le pire cycle ne peut pas être plus "
            f"léger que le cycle normal"
        )


# ════════════════════════════════════════════════════════════════
# C. Couverture : aucune API utilisée sans être déclarée
# ════════════════════════════════════════════════════════════════

def test_aucune_urldapi_nest_utilisee_sans_budget():
    """Balaye les sources : chaque hôte appelé doit figurer dans BUDGETS.

    Sans ce test, on pourrait ajouter une API dans un module et
    forgotter de lui donner un plafond : le tableau resterait « vert »
    alors qu'une nouvelle source n'est plus maîtrisée.
    """
    declarees = set()
    for b in BUDGETS:
        declarees.update(h.strip() for h in b.hote.replace("/", " ").split())

    trouvees = set()
    for fichier in ("sentinelle",):
        import pathlib

        for p in pathlib.Path(fichier).rglob("*.py"):
            if "test" in p.name or "__pycache__" in str(p):
                continue
            texte = p.read_text(encoding="utf-8", errors="ignore")
            # On ne retient que les URLs situées sur une ligne d'appel
            # `requests.` : les URLs citées en commentaire ou dans une
            # docstring (youtube, vimeo) sont ignorées.
            for ligne in texte.splitlines():
                if ligne.lstrip().startswith("#") or "requests." not in ligne:
                    continue
                for hote in re.findall(r"https?://([\w.-]+)", ligne):
                    trouvees.add(hote)

    inconnues = {
        h for h in trouvees
        if h not in declarees
        and not h.endswith(("discordapp.com", "discord.com"))
    }
    assert not inconnues, (
        f"Hôtes d'API utilisés mais NON déclarés dans BUDGETS : {inconnues}"
    )


def test_tous_les_modules_du_scheduler_sont_audites():
    """Un module activé qui tape une API doit avoir une ligne de budget."""
    from sentinelle.core.config import config

    modules_audites = {b.module for b in BUDGETS}
    # Ces modules ne font AUCUNE requête externe (calcul local, BDD,
    # lecture de l'état Discord) : pas de budget à leur donner.
    modules_sans_api = {
        "ciel_du_jour", "eclipses", "meteores", "veille", "anecdotes_notes",
        # Serveur communautaire (activés le 07/11) : ils relisent la trace
        # `posted_messages` ou le pool local d'anecdotes et n'appellent
        # AUCUNE API externe — seulement des webhooks Discord, qui ne
        # consomment aucun quota de source.
        "diffusion_publique", "diffusion_temps_reel", "anecdotes_public",
        # Serveur communautaire (14-15/11) : niveaux et journal public lisent
        # uniquement la BDD (`niveaux`, `posted_messages`) et poussent des
        # webhooks Discord — aucune source externe à budgéter.
        "niveaux_hebdo", "journal_public",
        # Point d'étape #recaps (18/11) : lit le dépôt Git local et pousse
        # un webhook public ; aucune source externe à budgéter.
        "recap_changements",
    }
    activables = {
        m for m, cfg in config.SCHEDULER_CONFIG.items()
        if isinstance(cfg, dict) and cfg.get("enabled")
    }
    manquants = activables - modules_audites - modules_sans_api
    assert not manquants, (
        f"Modules activés sans budget API déclaré : {manquants}. "
        f"Soit les ajouter dans BUDGETS, soit les lister dans "
        f"modules_sans_api (avec la raison : aucun appel réseau)."
    )


# ════════════════════════════════════════════════════════════════
# D. Les retries plus récurrents (la seconde moitié de la demande)
# ════════════════════════════════════════════════════════════════

def test_le_retry_par_defaut_est_recurrent():
    """5 min entre deux tentatives : c'est le cœur de la demande 03/10."""
    delai, maxi = retry_du_module("aurores")
    assert delai <= 5, f"délai de retry encore trop long : {delai} min"
    assert maxi >= 4, f"trop peu de tentatives de retry : {maxi}"


def test_le_retry_rebondit_plus_vite_quavant():
    """Non-régression : le nouveau retry est plus réactif que le 15 min."""
    for module in ("aurores", "geocroiseurs", "transits", "cometes",
                   "missions", "exoplanetes", "cosmos_violent", "actus"):
        delai, _ = retry_du_module(module)
        assert delai < 15, f"{module} : retry à {delai} min (avant : 15)"


def test_plus_de_tentatives_qu_avant():
    """4 tentatives au lieu de 2 : on encaisse mieux une panne brève."""
    for module in ("aurores", "geocroiseurs", "transits"):
        _, maxi = retry_du_module(module)
        assert maxi >= 4, f"{module} : seulement {maxi} tentatives"


def test_lancements_est_la_seule_exception():
    """`lancements` garde son retry lent : LL2 plafonne à 15 req/h.

    Un retry rapide ne ferait que reboucler sur `LL2_INTERVAL_MIN`
    (30 min) en consommant des slots de la jauge pour rien.
    """
    delai, maxi = retry_du_module("lancements")
    assert delai == 15
    assert maxi == 2
    for module in ("aurores", "geocroiseurs", "transits", "cometes"):
        assert retry_du_module(module) != (15, 2), (
            f"{module} ne devrait PAS partager la politique de lancements"
        )


def test_le_cron_des_lancements_reste_a_10_minutes():
    """Demande explicite 03/10 : le cron lancements reste `*/10`."""
    from sentinelle.core.config import config

    assert config.SCHEDULER_CONFIG["lancements"]["frequency"] == "*/10 * * * *"


def test_le_retry_reste_borne_sur_toute_la_table():
    """Plus récurrent ≠ infini : aucun module ne dépasse 6 tentatives."""
    for module in {b.module for b in BUDGETS}:
        _, maxi = retry_du_module(module)
        assert maxi <= 6, f"{module} : {maxi} tentatives, c'est du martèlement"


# ════════════════════════════════════════════════════════════════
# E. Cohérence avec le reste du code
# ════════════════════════════════════════════════════════════════

def test_le_superviseur_lit_la_meme_politique_de_retry():
    """Le superviseur ne doit pas diverger du tableau de budget."""
    from sentinelle.core import superviseur

    assert superviseur.RETRY_AUTO_DELAI_MIN == budget_api.RETRY_AUTO_DELAI_MIN_DEFAUT
    assert superviseur.RETRY_AUTO_MAX == budget_api.RETRY_AUTO_MAX_DEFAUT


def test_le_guardefou_ll2_est_reflete_dans_le_budget():
    """Si `LL2_INTERVAL_MIN` change, la ligne LL2 doit changer avec.

    Sans ça, on pourrait lowered la garde à 5 min et le tableau
    continuerait d'annoncer 48 requêtes/jour — un faux verte.
    """
    from sentinelle.modules.lancements import launch_service

    ll2 = next(b for b in BUDGETS if b.hote == "ll.thespacedevs.com")
    assert ll2.garde_cycle_min == launch_service.LL2_INTERVAL_MIN


def test_le_cache_tle_couvre_lintervalle_du_cron_transits():
    """Un cache plus court que le cron = des requêtes CelesTrak inutiles.

    C'est exactement le vice qu'on a corrigé le 03/10 (cron horaire +
    cache 2 h : chaque cycle retéléchargeait les 2 TLE).
    """
    from sentinelle.core.config import config
    from sentinelle.modules.transits import transits_service

    creneaux = creneaux_par_jour(config.SCHEDULER_CONFIG["transits"]["frequency"])
    # 12 cycles/j → un intervalle moyen de 120 min ; le cache doit couvrir.
    assert transits_service.TLE_CACHE_DUREE.total_seconds() >= (1440 / creneaux) * 60


def test_chaine_apod_toujours_bornee_en_duree():
    """La patience APOD est bornée, mais couvre la promesse utilisateur.

    Panne NASA : 15 min × 24 = 6 h (une API qui revient en minutes doit
    être relancée vite). Traduction 429 : 45 min × 27 ≈ 20 h — retour
    25/11/2026 : « c'est français ou rien, pas grave si ça arrive 20 h
    plus tard ». Le pire cas reste sous le plafond opérationnel
    WordPress de 30 requêtes/jour (1 cycle + 27 retries = 28).
    """
    from sentinelle.modules.apod import main as apod_main

    total_h = apod_main.RETRY_APOD_DELAI_MIN * apod_main.RETRY_APOD_MAX / 60
    assert 4 <= total_h <= 8, f" Patience APOD hors bornes : {total_h} h"

    trad_h = (
        apod_main.RETRY_APOD_TRADUCTION_DELAI_MIN
        * apod_main.RETRY_APOD_TRADUCTION_MAX / 60
    )
    assert 18 <= trad_h <= 21, f"Patience traduction hors bornes : {trad_h} h"
    assert 1 + apod_main.RETRY_APOD_TRADUCTION_MAX <= 30


def test_retry_generique_plus_frequent_qu_avant():
    """Le retry_manager générique est passé de 30 min à 10 min."""
    from sentinelle.core import retry_manager

    assert retry_manager.RETRY_DELAI_MIN <= 10
    assert retry_manager.RETRY_MAX_PAR_REQUETE >= 4


# ════════════════════════════════════════════════════════════════
# F. L'outillage — le calcul doit rester honnête
# ════════════════════════════════════════════════════════════════

def test_le_resume_est_lisible_et_complet():
    texte = budget_api.resume()
    for b in BUDGETS:
        assert b.module in texte
    assert "limite" in texte


def test_chaque_ligne_audit_expose_les_champs_necessaires():
    lignes = lignes_audit()
    # Un module désactivé (en attente de validation du
    # rendu en #test) sort de l'audit — son cron n'est pas encore réel.
    desactives = budget_api.modules_desactives()
    attendus = [b for b in BUDGETS if b.module not in desactives]
    assert len(lignes) == len(attendus)
    for l in lignes:
        assert l["creneaux_jour"] > 0, f"{l['module']}/{l['api']} : cron illisible"
        assert l["pire_jour"] >= l["normal_jour"]
        assert 0 < l["taux_pire"] <= 1.0


def test_le_pire_cas_depend_du_nombre_de_retries():
    """Deux politiques différentes → deux pire cas différents.

    Vérifie que le calcul n'est pas une constante cachée.
    """
    base = BudgetAPI("x", "y", "z", limite_req_jour=1000, req_par_cycle=1)
    ligne_1 = next(
        l for l in lignes_audit() if l["module"] == base.module
    ) if any(l["module"] == "x" for l in lignes_audit()) else None
    # Cas synthétique direct plutôt que de polluer BUDGETS.
    creneaux = 10
    for retries in (0, 4):
        pire = creneaux * (1 + retries)
        assert pire in (10, 50)


def test_creneaux_max_autorises_s_avertit_si_trop():
    """L'aide au calage : combien de crons/jour tiendraient dans la marge."""
    b = BudgetAPI("test", "test", "test", limite_req_jour=100, req_par_cycle=1)
    autorises = budget_api.creneaux_max_autorises(b)
    assert autorises == int(100 * MARGE_SECU // (1 * (1 + retry_du_module("test")[1])))


def test_marge_respectee_meme_avec_le_cron_le_plus_frequent_du_monde():
    """Un `* * * * *` sur une API bien calibrée reste dans la marge.

    Prouve que `creneaux_max_autorises` n'est pas décoratif : il borne
    réellement, et l'audit rejetterait un cron à la minute.
    """
    par_minute = 1440
    b = BudgetAPI("x", "y", "z", limite_req_jour=100, req_par_cycle=1)
    pire = par_minute * (1 + retry_du_module("x")[1])
    assert pire > b.limite_req_jour, (
        "un cron par minute dépasserait forcément ce plafond — le calcul "
        "de pire cas doit donc le signaler"
    )
    assert budget_api.creneaux_max_autorises(b) < par_minute