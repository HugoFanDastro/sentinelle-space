"""
Sentinelle Spatiale · Rattrapage des crons ratés pendant un arrêt (01/10)

Le journal spatial de 20h du jour J n'est jamais parti (mission lancée
à 21h42, créneau déjà passé) : un créneau quotidien raté pendant un
arrêt était perdu pour toujours. Désormais chaque tir des modules
éditoriaux est gravé en BDD (cron_lance:<module>) et au démarrage tout
créneau dû et non gravé est rejoué une fois.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from sentinelle.core import rattrapage_crons as rc

TZ = ZoneInfo("Europe/Paris")

CRON_20H = "0 20 * * *"
HIER_20H = datetime(2026, 10, 1, 20, 0, tzinfo=TZ)
AUJOURDHUI_20H = datetime(2026, 10, 2, 20, 0, tzinfo=TZ)
APRES_CRENEAU = datetime(2026, 10, 2, 21, 42, tzinfo=TZ)


def _purger_marqueurs():
    from sentinelle.core import database as db

    conn = db.get_connection()
    conn.execute("DELETE FROM source_state WHERE module LIKE 'cron_lance:%'")
    conn.commit()
    conn.close()


def _marqueur(module):
    from sentinelle.core import database as db

    state = db.charger_state(f"cron_lance:{module}")
    donnees = (state or {}).get("donnees_etat") or {}
    brut = donnees.get("dernier_tir")
    return datetime.fromisoformat(brut) if brut else None


def test_premier_boot_graine_sans_rattraper():
    """1ᵉʳ lancement du mécanisme : les créneaux passés AVANT le déploiement
    sont considérés livrés (graine) — jamais de rafale de rejeux."""
    _purger_marqueurs()
    appels = []
    nb = rc.rattraper_crons_manques(
        {"actus": CRON_20H},
        {"actus": lambda **kw: appels.append(kw) or True},
        maintenant=APRES_CRENEAU,
    )
    assert nb == 0
    assert appels == []                       # rien ne part
    assert _marqueur("actus") == AUJOURDHUI_20H   # la graine est posée


def test_creneau_rate_est_rejoue():
    """Bot arrêté pendant le créneau 20h : au boot, le journal part."""
    _purger_marqueurs()
    rc.marquer_tir("actus", HIER_20H)         # dernier tir = hier 20h
    appels = []
    nb = rc.rattraper_crons_manques(
        {"actus": CRON_20H},
        {"actus": lambda **kw: appels.append(kw) or True},
        maintenant=APRES_CRENEAU,
    )
    assert nb == 1
    assert appels == [{"dry_run": False}]
    assert _marqueur("actus") == AUJOURDHUI_20H   # gravé au créneau rattrapé


def test_missions_est_candidat_au_rattrapage():
    """Retour 19/11 : le tick de 18h de missions a été avalé par les
    redémarrages. Il doit être rejoué au boot comme les autres créneaux."""
    assert "missions" in rc.CANDIDATS


def test_creneau_missions_rate_est_rejoue_au_boot():
    """Le dernier passage de missions date de 15h ; le bot redémarre à
    18h35 après avoir manqué le tick de 18h."""
    _purger_marqueurs()
    rc.marquer_tir("missions", datetime(2026, 11, 19, 15, 0, tzinfo=TZ))
    appels = []
    nb = rc.rattraper_crons_manques(
        {"missions": "0 */3 * * *"},
        {"missions": lambda **kw: appels.append(kw) or True},
        maintenant=datetime(2026, 11, 19, 18, 35, tzinfo=TZ),
    )
    assert nb == 1
    assert appels == [{"dry_run": False}]
    assert _marqueur("missions") == datetime(2026, 11, 19, 18, 0, tzinfo=TZ)


def test_missions_deja_tourne_ne_rejoue_pas():
    """Un passage à 18h02 (juste après le créneau) suffit : pas de doublon."""
    _purger_marqueurs()
    rc.marquer_tir("missions", datetime(2026, 11, 19, 18, 2, tzinfo=TZ))
    appels = []
    nb = rc.rattraper_crons_manques(
        {"missions": "0 */3 * * *"},
        {"missions": lambda **kw: appels.append(kw) or True},
        maintenant=datetime(2026, 11, 19, 18, 35, tzinfo=TZ),
    )
    assert nb == 0
    assert appels == []


def test_marqueur_frais_ne_rejoue_pas():
    """Le créneau a bien tiré avant l'arrêt : rien à rattraper."""
    _purger_marqueurs()
    rc.marquer_tir("veille", AUJOURDHUI_20H)
    appels = []
    nb = rc.rattraper_crons_manques(
        {"veille": CRON_20H},
        {"veille": lambda **kw: appels.append(kw) or True},
        maintenant=APRES_CRENEAU,
    )
    assert nb == 0
    assert appels == []


def test_digest_hebdo_public_n_est_pas_un_candidat_au_rattrapage():
    """Retour 15/11 : le digest public est hebdomadaire. Le rattraper le
    lundi marquerait la semaine courante et ferait sauter le vrai dimanche."""
    assert "diffusion_publique" not in rc.CANDIDATS


def test_digest_dominical_n_est_pas_rejoue_le_lundi():
    """Retour 09/11 : le digest public `0 20 * * 0` (dimanche) est arrivé
    le lundi 20h15. `CronTrigger.from_crontab` lit 0 comme lundi ; le
    rattrapage doit convertir le jour standard comme le scheduler."""
    lundi_20h15 = datetime(2026, 11, 9, 20, 15, tzinfo=TZ)
    dimanche_8_20h = datetime(2026, 11, 8, 20, 0, tzinfo=TZ)

    # Le créneau de dimanche a déjà été tiré : lundi n'est PAS un créneau.
    assert rc._creneau_manque(
        "0 20 * * 0", dimanche_8_20h, lundi_20h15
    ) is None
    # Un vrai dimanche raté reste rattrapable.
    assert rc._creneau_manque(
        "0 20 * * 0", datetime(2026, 11, 1, 20, 0, tzinfo=TZ), lundi_20h15
    ) == dimanche_8_20h


def test_echec_module_marqueur_non_grave():
    """Rattrapage sans envoi (API en panne) : créneau NON gravé — le
    prochain démarrage retentera."""
    _purger_marqueurs()
    rc.marquer_tir("actus", HIER_20H)

    def _ko(**kw):
        return False

    nb = rc.rattraper_crons_manques(
        {"actus": CRON_20H}, {"actus": _ko}, maintenant=APRES_CRENEAU
    )
    assert nb == 0
    assert _marqueur("actus") == HIER_20H     # toujours hier : à retenter


def test_apod_recupere_la_date_du_creneau_rate():
    """Rattrapage APOD : la date du créneau raté est ÉPINGLÉE — après
    minuit, un fetch sans `date` renverrait le jour suivant."""
    _purger_marqueurs()
    # Dernier tir réussi : 30/09 21h — le bot était arrêté pendant le
    # créneau du 01/10 21h, redémarre le 02/10 à 9h.
    rc.marquer_tir("apod", datetime(2026, 9, 30, 21, 0, tzinfo=TZ))
    appels = []

    def _apod(date=None, dry_run=False):
        appels.append((date, dry_run))
        return True

    rc.rattraper_crons_manques(
        {"apod": "0 21 * * *"},
        {"apod": _apod},
        maintenant=datetime(2026, 10, 2, 9, 0, tzinfo=TZ),
    )
    assert appels == [("2026-10-01", False)]


def test_plusieurs_creneaux_rates_ne_rejoue_que_le_dernier():
    """Bot arrêté 48 h : seul le créneau le plus récent est rejoué (pas de
    rafale de vieux contenus)."""
    _purger_marqueurs()
    rc.marquer_tir("actus", datetime(2026, 9, 30, 20, 0, tzinfo=TZ))
    appels = []
    rc.rattraper_crons_manques(
        {"actus": CRON_20H},
        {"actus": lambda **kw: appels.append(kw) or True},
        maintenant=APRES_CRENEAU,
    )
    assert len(appels) == 1
    assert _marqueur("actus") == AUJOURDHUI_20H


def test_tache_marquee_grave_selon_le_retour():
    """Le wrapper schedulé grave le tir quand la tâche aboutit, pas quand
    elle retourne falsy."""
    _purger_marqueurs()
    rc.tache_marquee("ciel_du_jour", lambda **kw: True)()
    assert _marqueur("ciel_du_jour") is not None

    _purger_marqueurs()
    rc.tache_marquee("ciel_du_jour", lambda **kw: False)()
    assert _marqueur("ciel_du_jour") is None
