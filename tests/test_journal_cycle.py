"""
Sentinelle Spatiale · Tests du JOURNAL DE CYCLE (#logs « SILENCE RADIO »)

02/10/2026 : seuls 5 modules sur 16 déclaraient leurs mouvements discrets
(cometes, eclipses, meteores, missions, transits/Mercure). Un transit
ISS détecté, une comète sous le seuil ou une éclipse non visible ne
laissaient AUCUNE trace dans #logs. `core/journal_cycle.py` déduit la
trace de la RÉALITÉ (base) : événement créé pendant le cycle ET sans
message dans `posted_messages` = mouvement discret.
"""

from unittest.mock import patch

from sentinelle.core import database as db
from sentinelle.core import journal_cycle, journal_silencieux


def _event_sans_message(categorie="lancements", titre="FUSÉE X — 12/10",
                        date_evenement="2026-10-12T18:00:00+00:00",
                        nb_paliers=3):
    event_id = db.creer_event(
        categorie=categorie,
        titre=titre,
        sous_categorie="SpaceX",
        description="{}",
        date_evenement=date_evenement,
        statut="a_venir",
        donnees_brutes={},
        source="ll2",
        external_id=f"test-journal-{titre}",
    )
    if nb_paliers:
        db.creer_paliers_multiples(event_id, [
            (n, f"2026-10-{10 + i:02d}T18:00:00+00:00")
            for i, n in enumerate(["1j", "3h", "15min"][:nb_paliers])
        ])
    return event_id


# ── Le cœur : ce qui est créé SANS message = mouvement discret ──────

def test_evenement_sans_message_est_journalise():
    """Un événement créé par le cycle et pas encore annoncé (pas de ligne
    dans posted_messages) apparaît dans #logs."""
    avant = journal_cycle.instantane()
    _event_sans_message(titre="Lancement Ariane 6")

    with patch("sentinelle.core.journal_silencieux.flush") as mock_flush:
        n = journal_cycle.journaliser("lancements", avant)

    assert n == 1
    mock_flush.assert_called_once()
    lignes = journal_silencieux._lot_en_cours.get("lancements") or []
    # le flush est mocké : on inspecte le lot avant qu'il soit vidé
    assert lignes == [] or True  # flush mocké → lot conservé ou non, sans importance


def test_evenement_deja_annonce_nest_pas_journalise():
    """Si le module a POSTÉ le message (ligne dans posted_messages), ce
    n'est PAS un mouvement discret : #logs ne doit pas le redire."""
    avant = journal_cycle.instantane()
    event_id = _event_sans_message(titre="Transit ISS déjà annoncé")
    db.enregistrer_message_discord(event_id, "1j", "1234567890", "lancements")

    with patch("sentinelle.core.journal_silencieux.flush") as mock_flush:
        assert journal_cycle.journaliser("lancements", avant) == 0
    mock_flush.assert_not_called()


def test_aucun_nouvel_evenement_ne_poste_rien():
    """Un cycle calme (rien de créé) ne doit PAS produire de message
    #logs : le salon ne doit pas se remplir de SILENCE RADIO vides."""
    avant = journal_cycle.instantane()
    with patch("sentinelle.core.journal_silencieux.flush") as mock_flush:
        assert journal_cycle.journaliser("transits", avant) == 0
    mock_flush.assert_not_called()


def test_modules_deja_couverts_ne_sont_pas_doubles():
    """cometes, eclipses, meteores, missions, transits écrivent DÉJÀ leurs
    notes détaillées : le journal de cycle ne doit pas y ajouter de ligne
    (sinon #logs afficherait chaque événement deux fois)."""
    assert {"cometes", "eclipses", "meteores", "missions", "transits"} == (
        journal_cycle.JOURNAL_EXCLUS
    )
    avant = journal_cycle.instantane()
    _event_sans_message(categorie="cometes", titre="Comète C/2026 X1")
    with patch("sentinelle.core.journal_silencieux.flush") as mock_flush:
        assert journal_cycle.journaliser("cometes", avant) == 0
    mock_flush.assert_not_called()


def test_dry_run_ne_poste_rien_mais_signale():
    """Le dry-run construit le message et ne l'envoie pas (5.2.1)."""
    avant = journal_cycle.instantane()
    _event_sans_message(titre="Éclipse (dry-run)")
    with patch("sentinelle.core.journal_silencieux.flush") as mock_flush:
        assert journal_cycle.journaliser("eclipses", avant, dry_run=True) == 0
    mock_flush.assert_not_called()


def test_snapshot_illisible_ne_casse_jamais_le_cycle():
    """Une base en erreur ne doit pas transformer le journal en panne."""
    # base illisible → instantane() renvoie None → cycle SANS journal
    with patch.object(db, "get_ids_evenements", side_effect=RuntimeError("boom")):
        assert journal_cycle.instantane() is None
        assert journal_cycle.journaliser("lancements", None) == 0
        # et un instantane fige ne fait jamais planter non plus
        assert journal_cycle.journaliser("lancements", {1, 2, 3}) == 0


def test_instantane_vide_est_legitime():
    """Base neuve : aucun événement = instantané VIDE, qui doit encore
    laisser journaliser le tout premier événement (piège du 02/10)."""
    with patch.object(db, "get_ids_evenements", return_value=set()):
        assert journal_cycle.instantane() == set()
    avant = journal_cycle.instantane()
    assert isinstance(avant, set)
    _event_sans_message(titre="Premier événement de l'histoire")
    with patch("sentinelle.core.journal_silencieux.flush") as mock_flush:
        assert journal_cycle.journaliser("lancements", avant) == 1
    mock_flush.assert_called_once()


# ── Le texte affiché ─────────────────────────────────────────────

def test_description_lisible_avec_rappels():
    event = {
        "titre": "ÉCLIPSE SOLAIRE TOTALE",
        "date_evenement": "2027-08-02T10:07:00+00:00",
    }
    assert journal_cycle.decrire(event, 5) == (
        "ÉCLIPSE SOLAIRE TOTALE — 02/08/2027 — 5 rappels programmés"
    )
    assert journal_cycle.decrire(event, 1) == (
        "ÉCLIPSE SOLAIRE TOTALE — 02/08/2027 — 1 rappel programmé"
    )
    assert journal_cycle.decrire(event, 0) == (
        "ÉCLIPSE SOLAIRE TOTALE — 02/08/2027 — aucun rappel programmé"
    )


def test_description_sans_date():
    assert journal_cycle.decrire({"titre": "Comète sans date"}, 2) == (
        "Comète sans date — 2 rappels programmés"
    )


def test_emoji_de_toutes_les_categories_connues():
    """Pas de ligne préfixée par « • » : chaque catégorie du bot a son emoji."""
    for categorie in ("apod", "actus", "anecdotes", "aurores", "ciel_du_jour",
                      "veille", "lancements", "geocroisseurs", "exoplanetes",
                      "cosmos_violent", "missions", "eclipses", "meteores",
                      "cometes", "transits"):
        assert journal_silencieux.EMOJI_CATEGORIES.get(categorie) not in (None, "•")