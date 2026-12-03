"""
Sentinelle Spatiale · Tests module EXOPLANÈTES (4.1)
Scoring de priorité (tempéré > terrestre > proche), message groupé,
mémoire anti-doublon. TAP mocké (déjà exploré en réel).
"""

import json
from unittest.mock import MagicMock, patch

import pytest

from sentinelle.modules.exoplanetes import exoplanetes_service as xs


def _p(**kw) -> dict:
    base = {
        "pl_name": "Test-1 b", "hostname": "Test-1", "disc_year": 2026,
        "discoverymethod": "Transit", "pl_rade": 1.2, "pl_bmasse": 1.5,
        "pl_bmassprov": "Mass",
        "pl_orbper": 12.5, "pl_eqt": 288.0, "sy_dist": 40.0,
        "releasedate": "2026-09-28", "rowupdate": "2026-09-28",
    }
    base.update(kw)
    return base


# ── Scoring specs 4.1.3 ──────────────────────────────────────────

def test_score_terrestre_tempere_proche_domine():
    candidate = _p()
    jovienne = _p(pl_name="X", pl_rade=12.0, pl_bmasse=300.0, pl_eqt=1200.0, sy_dist=2000.0)
    assert xs.score_exoplanete(candidate) > xs.score_exoplanete(jovienne)
    # Tempéré ~terrestre proche : score élevé (30+30+15+15+5)
    assert xs.score_exoplanete(candidate) >= 90


def test_score_temperature_equilibre_temperee_prime():
    temperee = _p(pl_eqt=288.0)
    brulante = _p(pl_name="Y", pl_eqt=900.0)
    assert xs.score_exoplanete(temperee) > xs.score_exoplanete(brulante)


def test_note_temperature_equilibre_ne_conclut_pas_a_l_habitabilite():
    note = xs.note_temperature_equilibre(_p(pl_eqt=288.0))
    assert "Température d'équilibre estimée" in note
    assert "288 K" in note
    assert "15 °C" in note
    assert "ne permet pas" in note
    assert "OUI" not in note
    assert "zone habitable" not in note.lower()
    assert "modèle simplifié de corps noir" in note
    assert "ne décrit pas nécessairement" in note
    assert "température réelle de surface" in note.lower()


def test_temperature_absente_ou_invalide_reste_non_determinee():
    assert "non déterminée" in xs.note_temperature_equilibre(_p(pl_eqt=None)).lower()
    assert "non déterminée" in xs.note_temperature_equilibre(_p(pl_eqt="n/a")).lower()


def test_conversions_kelvin_celsius():
    zero = xs.note_temperature_equilibre(_p(pl_eqt=273.15))
    froid = xs.note_temperature_equilibre(_p(pl_eqt=0.0))
    assert "0 °C" in zero
    assert "-273 °C" in froid


def test_incertitudes_asymetriques_sans_invention():
    complet = xs._format_incertitude(
        _p(pl_rade=1.2, pl_radeerr1=0.05, pl_radeerr2=0.03),
        "pl_rade", "pl_radeerr1", "pl_radeerr2", "R⊕", 2,
    )
    partiel = xs._format_incertitude(
        _p(pl_rade=1.2, pl_radeerr1=0.05),
        "pl_rade", "pl_radeerr1", "pl_radeerr2", "R⊕", 2,
    )
    absent = xs._format_incertitude(
        _p(pl_rade=1.2), "pl_rade", "pl_radeerr1", "pl_radeerr2", "R⊕", 2,
    )
    assert "1,20 R⊕ (+0,05/−0,03)" in complet
    assert "−?" in partiel
    assert "±" not in partiel  # pas d'incertitude symétrique inventée
    assert absent == "1,20 R⊕"


def test_provenance_de_masse_distingue_masse_et_m_sin_i():
    """`pl_bmasse` n'est pas toujours une masse vraie : la provenance
    officielle de l'Archive doit accompagner la valeur."""
    masse = _p(pl_bmasse=1.5, pl_bmassprov="Mass")
    minimale = _p(pl_bmasse=1.5, pl_bmassprov="M*sin(i)", pl_msinie=1.2)
    corrigee = _p(pl_bmasse=1.5, pl_bmassprov="M*sin(i)/sin(i)")

    assert "Masse 1,50 M⊕" in xs._bloc_vedette(masse)[2]
    bloc_min = xs._bloc_vedette(minimale)[2]
    assert "Masse minimale M sin i 1,50 M⊕" in bloc_min
    assert "M sin i 1,20 M⊕" in bloc_min
    assert "Masse M sin i / sin i 1,50 M⊕" in xs._bloc_vedette(corrigee)[2]
    assert "provenance non renseignée" in xs._libelle_masse(
        _p(pl_bmassprov=None)
    )


def test_rayon_seul_masse_seule_et_composition_inconnue():
    rayon = xs._bloc_vedette(_p(pl_rade=1.2, pl_bmasse=None))[2]
    masse = xs._bloc_vedette(_p(pl_rade=None, pl_bmasse=1.5))[2]
    inconnue = xs._bloc_vedette(_p(pl_rade=None, pl_bmasse=None))[2]
    assert "R⊕" in rayon and "M⊕" not in rayon
    assert "M⊕" in masse and "R⊕" not in masse
    assert "rocheuse" not in inconnue.lower()
    assert "zone habitable" not in inconnue.lower()
    assert "OUI" not in inconnue


# ── Échec d'archive = echec noté au superviseur (fix 01/10) ─────

def test_archive_injoignable_note_echec_au_superviseur():
    """L'ancien code retournait 0 SANS se noter : une archive tombée
    passait pour un ciel calme — silence total indéfini."""
    import requests

    from sentinelle.core import superviseur as sup

    with (
        patch.object(xs, "fetch_nouvelles",
                     side_effect=requests.ConnectionError("archive down")),
        patch.object(sup, "noter_execution") as mock_note,
    ):
        assert xs.run_exoplanetes() == 0
    mock_note.assert_called_once_with("exoplanetes", "echec")


def test_archive_ok_ne_note_pas_echec():
    """Ciel calme (0 ligne) : le cycle reste un succès normal — l'échec
    ne doit être noté QUE si la source est injoignable."""
    from sentinelle.core import superviseur as sup

    with (
        patch.object(xs, "fetch_nouvelles", return_value=[]),
        patch.object(sup, "noter_execution") as mock_note,
    ):
        assert xs.run_exoplanetes() == 0
    mock_note.assert_not_called()


# ── Lignes + embed groupé ────────────────────────────────────────

def test_ligne_simple():
    ligne = xs._ligne(_p())
    assert "Test-1 b" in ligne and "R⊕" in ligne and "al" in ligne


def test_libelle_paquet_pluriel():
    """Une ligne actualisée n'est pas une nouvelle découverte."""
    assert xs._libelle_paquet(1) == "1 fiche planétaire ajoutée ou actualisée"
    assert xs._libelle_paquet(4) == "4 fiches planétaires ajoutées ou actualisées"


def test_embed_groupe_paque():
    """09/10 : format COMPACT — 4 fiches max, pas de liste détaillée
    d'« Aussi confirmées ». Les vedettes apparaissent en 1-ligne + fiche
    ⭐ ; les autres ne sont qu'un compteur."""
    planets = [_p(pl_name=f"Test-{i} b", hostname=f"Star-{i}") for i in range(8)]
    d = xs.construire_embed(planets)
    assert "8 fiches planétaires ajoutées ou actualisées" in d["title"].lower()
    assert "découverte" not in d["title"].lower()
    # Les 4 vedettes sont bien là (1 ligne narratif chacune)
    for i in range(4):
        assert f"Test-{i} b" in d["description"]
    # … mais pas la liste des 4 suivantes (compteur seul)
    assert "Test-5 b" not in d["description"]
    assert "autres fiches ajoutées ou actualisées" in d["description"]
    assert "confirmée" not in d["description"].lower()
    # Compactage : la description reste sous la moitié de la limite 4096
    assert len(d["description"]) < 1200
    assert "Réf. " in d["footer"]["text"]


def test_embed_groupe_paque_pas_de_doublon_details():
    """Retour 02/10 : le narratif ne répète plus les DÉTAILS des vedettes
    (étoile/méthode/période/habitabilité) — les blocs ⭐ sont la seule
    source des fiches détaillées, sinon tout est en double."""
    planets = [_p(pl_name=f"Test-{i} b", hostname=f"Star-{i}") for i in range(4)]
    d = xs.construire_embed(planets)
    # Les lignes « étoile Star-i · Transit · période … » ne sont plus dans
    # le narratif : chaque hostname n'apparaît QUE dans les blocs ⭐
    assert d["description"].count("étoile ") == 0
    labels = [f["name"] for f in d["fields"]]
    nb_blocs = sum(1 for l in labels if l.startswith("⭐"))
    assert nb_blocs == 4  # ≤ 5 planètes : toutes en vedette, une fiche chacune


def test_embed_groupe_grand_paque_compteur_seul():
    """Retour 09/10 (paquet de 70 planètes interminable) : un GRAND
    paquet ne liste PAS les autres en lignes — juste un compteur, et
    le top reste à 4 fiches ⭐."""
    planets = [_p(pl_name=f"Far-{i} b", sy_dist=20.0 + i) for i in range(70)]
    d = xs.construire_embed(planets)
    assert "autres fiches ajoutées ou actualisées" in d["description"]
    assert d["description"].count("Far-") <= 4  # jamais plus que le top
    labels = [f["name"] for f in d["fields"]]
    nb_blocs = sum(1 for l in labels if l.startswith("⭐"))
    assert nb_blocs == 4
    # Le message tient sur UNE page Discord
    assert len(d["description"]) < 1200


# ── Cycle (TAP + BDD + Discord mockés) ───────────────────────────

def test_run_cycle_normal_envoi():
    """Cycle normal (bot DÉJÀ amorcé) → envoi du paquet."""
    planets = [_p(pl_name=f"New-{i} b") for i in range(5)]
    etat = {"dernier_id_traite": "2026-10-01", "donnees_etat": {"planetes": []}}
    with (
        patch.object(xs, "fetch_nouvelles", return_value=planets),
        patch.object(xs.db, "charger_state", return_value=etat),
        patch.object(xs.db, "creer_event", return_value=1) as mock_creer,
        patch.object(xs.db, "enregistrer_message_discord"),
        patch.object(xs.db, "sauvegarder_state") as mock_save,
        patch.object(xs.discord_sender, "send_embed", return_value="777") as mock_send,
    ):
        result = xs.run_exoplanetes(dry_run=False)
    assert result == 1
    mock_send.assert_called_once()
    mock_save.assert_called_once()
    # Mémoire remplie avec les noms
    memoire = mock_save.call_args.kwargs["donnees_etat"]["planetes"]
    assert len(memoire) == 5


def test_cycle_ne_presente_pas_une_actualisation_comme_une_decouverte():
    """Une nouvelle ligne `ps` n'est pas nécessairement une découverte.

    `rowupdate` sert de curseur et de date de fiche ; il ne doit pas
    produire un titre « découverte » ou « confirmation » automatique.
    """
    planets = [_p(pl_name="Nouvelle-Fiche b")]
    etat = {"dernier_id_traite": "2026-10-01", "donnees_etat": {"planetes": []}}
    with (
        patch.object(xs, "fetch_nouvelles", return_value=planets),
        patch.object(xs.db, "charger_state", return_value=etat),
        patch.object(xs.db, "creer_event", return_value=1) as mock_creer,
        patch.object(xs.db, "enregistrer_message_discord"),
        patch.object(xs.db, "sauvegarder_state"),
        patch.object(xs.discord_sender, "send_embed", return_value="777"),
    ):
        assert xs.run_exoplanetes(dry_run=False) == 1
    titre = mock_creer.call_args.kwargs["titre"]
    assert "fiches ajoutées ou actualisées" in titre.lower()
    assert "découverte" not in titre.lower()
    assert "confirmation" not in titre.lower()


def test_run_doublon_pas_denvoi():
    planets = [_p(pl_name="Deja-Vue b")]
    etat = {"donnees_etat": {"planetes": ["Deja-Vue b"]}}
    with (
        patch.object(xs, "fetch_nouvelles", return_value=planets),
        patch.object(xs.db, "charger_state", return_value=etat),
        patch.object(xs.db, "creer_event") as mock_creer,
        patch.object(xs.discord_sender, "send_embed") as mock_send,
    ):
        result = xs.run_exoplanetes(dry_run=False)
    assert result == 0
    mock_creer.assert_not_called()
    mock_send.assert_not_called()


def test_run_dry_run_ne_marque_pas():
    planets = [_p(pl_name="Dry b")]
    etat = {"dernier_id_traite": "2026-10-01", "donnees_etat": {"planetes": []}}
    with (
        patch.object(xs, "fetch_nouvelles", return_value=planets),
        patch.object(xs.db, "charger_state", return_value=etat),
        patch.object(xs.db, "creer_event") as mock_creer,
        patch.object(xs.db, "sauvegarder_state") as mock_save,
        patch.object(xs.discord_sender, "send_embed") as mock_send,
    ):
        result = xs.run_exoplanetes(dry_run=True)
    assert result == 1
    mock_creer.assert_not_called()
    mock_save.assert_not_called()
    mock_send.assert_not_called()


def test_run_echec_envoi_pas_marque():
    etat = {"dernier_id_traite": "2026-10-01", "donnees_etat": {"planetes": []}}
    with (
        patch.object(xs, "fetch_nouvelles", return_value=[_p()]),
        patch.object(xs.db, "charger_state", return_value=etat),
        patch.object(xs.db, "creer_event", return_value=1),
        patch.object(xs.db, "sauvegarder_state") as mock_save,
        patch.object(xs.discord_sender, "send_embed", return_value=None),
    ):
        result = xs.run_exoplanetes(dry_run=False)
    assert result == 0
    mock_save.assert_not_called()


def test_memoire_plafonnee():
    assert xs.MEMOIRE_MAX == 3000  # garde-fou documenté


# ── Requête rowupdate + amorçage (05/10) ─────────────────────

def test_fetch_interroge_rowupdate_et_pas_releasedate():
    """`releasedate` est GELÉE au 21/05/2026 côté archive (vérifié en
    réel) : la requête doit interroger `rowupdate` (dernière modification
    réelle de la ligne), sinon le module est muet depuis mai."""
    reponse = MagicMock(status_code=200, json=lambda: [])
    with patch.object(xs.requests, "get", return_value=reponse) as mock_get:
        xs.fetch_nouvelles()
    requete = mock_get.call_args.kwargs["params"]["query"]
    assert "rowupdate >= " in requete
    assert "releasedate >= " not in requete
    assert "order by rowupdate desc" in requete


def test_run_premier_cycle_rowupdate_amorce_sans_rafale():
    """Premier cycle SANS état : les lignes déjà dans l'archive vont en
    mémoire SANS être postées — interroger rowupdate ramène des mois
    d'historique (~170 lignes) et une rafale serait pire que le silence."""
    planets = [_p(pl_name=f"Old-{i} b") for i in range(3)]
    with (
        patch.object(xs, "fetch_nouvelles", return_value=planets),
        patch.object(xs.db, "charger_state", return_value=None),
        patch.object(xs.db, "creer_event") as mock_creer,
        patch.object(xs.db, "sauvegarder_state") as mock_save,
        patch.object(xs.discord_sender, "send_embed") as mock_send,
    ):
        assert xs.run_exoplanetes(dry_run=False) == 0
    mock_creer.assert_not_called()
    mock_send.assert_not_called()
    assert mock_save.call_args.kwargs["donnees_etat"]["planetes"] == [
        "Old-0 b", "Old-1 b", "Old-2 b",
    ]
    # le curseur passe à la date rowupdate la plus récente du lot
    assert mock_save.call_args.kwargs["dernier_id_traite"] == "2026-09-28"


def test_curseur_passe_sur_rowupdate_et_pas_releasedate_gelee():
    """Le curseur d'envoi suit rowupdate — releasedate est gelée au
    21/05/2026 côté archive : l'utiliser ferait RECULER le curseur
    après chaque envoi (redites possibles au cycle suivant)."""
    lot = [_p(pl_name="Curseur b", releasedate="2026-05-21", rowupdate="2026-10-05")]
    etat = {"dernier_id_traite": "2026-10-01", "donnees_etat": {"planetes": []}}
    with (
        patch.object(xs, "fetch_nouvelles", return_value=lot),
        patch.object(xs.db, "charger_state", return_value=etat),
        patch.object(xs.db, "creer_event", return_value=1),
        patch.object(xs.db, "enregistrer_message_discord"),
        patch.object(xs.db, "sauvegarder_state") as mock_save,
        patch.object(xs.discord_sender, "send_embed", return_value="888"),
    ):
        assert xs.run_exoplanetes(dry_run=False) == 1
    assert mock_save.call_args.kwargs["dernier_id_traite"] == "2026-10-05"
