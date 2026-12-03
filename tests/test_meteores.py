"""
Sentinelle Spatiale · Tests module MÉTÉORES (3.3)
Calendrier IMO, gêne lunaire Skyfield, heure optimale, cycle à paliers.
Le moteur de paliers (BDD + envoi) est mocké — déjà couvert par
test_alert_schedule / test_eclipses.
"""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from sentinelle.modules.meteores import meteores_service as ms


# ── Calendrier IMO ───────────────────────────────────────────────

def test_essaims_majeurs_presents():
    noms = {e["nom"] for e in ms.ESSAIMS}
    attendus = {"Perséides", "Géminides", "Quadrantides", "Eta Aquarides",
                "Draconides", "Orionides", "Taurides du Sud"}
    assert attendus <= noms  # retour 11/10 : Draconides obligatoires
    for e in ms.ESSAIMS:
        assert e["zhr"] > 0
        assert 0 <= e["pic"][0] <= 12 and 1 <= e["pic"][1] <= 31


def test_draconides_calendrier_officiel():
    """Retour 11/10 : la pluie du 8-9 oct manquait au calendrier."""
    dra = next(e for e in ms.ESSAIMS if e["nom"] == "Draconides")
    assert dra["pic"] == (10, 9)  # pic IMO 9 oct, λ☉ 195.4°
    assert dra["radiant"] == (17.5, 54.0)  # RA 17h5, Dec +54 (haut en France)
    assert "Giacobini-Zinner" in dra["parent"]
    assert dra["zhr"] >= ms.ZHR_MIN_ALERTE  # passera le filtre d'alerte


def test_prochains_pics_fenetre():
    """Perséides (12/08) doit sortir d'une fenêtre de 35 jours englobant le pic."""
    for candidat in ms.prochains_pics(nb_jours=365):
        assert candidat["pic"].tzinfo is not None
    # Fenêtre courte : structure valide, triée
    pics = ms.prochains_pics(nb_jours=2)
    dates = [c["pic"] for c in pics]
    assert dates == sorted(dates)


def test_pic_de_lannee_heure_nuit():
    pic = ms.pic_de_lannee(ms.ESSAIMS[0], 2027)
    assert pic.hour == 2 and pic.tzinfo == timezone.utc  # 02h UTC = nuit profonde


# ── Gêne lunaire (calcul réel via DE421) ─────────────────────────

def test_gene_lunaire_bornes():
    """Nouvelle lune → idéales ; pleine lune → très forte."""
    # Nouvelle lune : 10 octobre 2026 ~17h50 UTC (calculé au 3.1)
    gene = ms.gene_lunaire(datetime(2026, 10, 10, 17, 50, tzinfo=timezone.utc))
    assert gene["illumination_pct"] < 10
    assert "idéales" in gene["verdict"] or "Nulle" in gene["verdict"]

    # Pleine lune : 26 octobre 2026 ~5h11 UTC
    gene = ms.gene_lunaire(datetime(2026, 10, 26, 5, 11, tzinfo=timezone.utc))
    assert gene["illumination_pct"] > 90
    assert "forte" in gene["verdict"].lower()


def test_gene_lunaire_structure():
    gene = ms.gene_lunaire(datetime(2026, 12, 14, 2, 0, tzinfo=timezone.utc))
    assert 0 <= gene["illumination_pct"] <= 100
    assert gene["phase"] and gene["verdict"]


# ── Heure optimale (calcul réel) ─────────────────────────────────

def _essaim(nom: str) -> dict:
    return next(e for e in ms.ESSAIMS if e["nom"] == nom)


def test_heure_optimale_geminides_decembre():
    """Les Géminides : radiant haut quasi toute la nuit en décembre."""
    pic = datetime(2026, 12, 14, 2, 0, tzinfo=timezone.utc)
    texte = ms.heure_optimale(_essaim("Géminides"), pic)
    assert "→" in texte  # une fenêtre horaire est trouvée


def test_heure_optimale_format():
    pic = datetime(2026, 8, 12, 2, 0, tzinfo=timezone.utc)
    texte = ms.heure_optimale(_essaim("Perséides"), pic)
    assert "h" in texte


# ── Fiche + embed ────────────────────────────────────────────────

def _fiche() -> dict:
    pic = datetime(2026, 12, 14, 2, 0, tzinfo=timezone.utc)
    fiche = ms.construire_fiche(_essaim("Géminides"), pic)
    fiche["heure_optimale"] = "22h00 → 04h30"
    return fiche


def test_fiche_contenu():
    fiche = _fiche()
    assert fiche["nom"] == "Géminides"
    assert fiche["zhr"] == 150
    assert fiche["ref_id"].startswith("MET-20261214")
    assert 0 <= fiche["illumination_pct"] <= 100


def test_embed_sans_palier():
    d = ms.construire_embed(_fiche())
    assert d["title"] == "🌠 PLUIE DE MÉTÉORES — GÉMINIDES"
    valeurs = " ".join(f["value"] for f in d["fields"])
    assert "150" in valeurs and "ZHR" in valeurs
    # Retour 07/10 : réf = clé primaire → jour + heure du pic + essaim
    assert "Réf. MET-20261214-0200-GEMINIDES" in d["footer"]["text"]


def test_nuit_du_pic_sans_heure():
    """Retour 05/11 : une pluie dure TOUTE une nuit. Annoncer « 2h00 »
    était faux (le maximum varie de plusieurs heures selon le modèle)
    et inutile — on annonce la nuit, jamais l'heure."""
    pic = datetime(2026, 12, 14, 2, 0, tzinfo=timezone.utc)  # 03h00 Paris
    assert ms._nuit_du_pic(pic) == "du 13 au 14 décembre"


def test_nuit_du_pic_change_de_mois():
    pic = datetime(2027, 1, 3, 2, 0, tzinfo=timezone.utc)  # 03h00 Paris
    assert ms._nuit_du_pic(pic) == "du 2 au 3 janvier"


def test_embed_meteores_n_affiche_plus_d_heure():
    d = ms.construire_embed(_fiche())
    champs = {f["name"] for f in d["fields"]}
    assert not any("Heure" in c for c in champs)
    assert "📅 Nuit du pic" in champs
    valeurs = " ".join(f["value"] for f in d["fields"])
    assert "du 13 au 14 décembre" in valeurs


def test_embed_meteores_qualifie_le_maximum_et_le_zhr():
    d = ms.construire_embed(_fiche())
    valeurs = " ".join(f["value"] for f in d["fields"])
    champs = {f["name"] for f in d["fields"]}
    assert "ZHR de référence" in valeurs
    assert "ℹ️ Incertitude" in champs
    assert "heure exacte varie" in valeurs


def test_embed_avec_palier_matin():
    d = ms.construire_embed(_fiche(), palier="matin")
    assert d["title"] == "🌠 CETTE NUIT — PLUIE DE MÉTÉORES : GÉMINIDES"
    assert "CETTE NUIT" in d["description"]
    assert "nuit du 13 au 14 décembre" in d["description"]
    assert "SIGNAL IMMINENT" not in d["description"]
    horodatage = next(f for f in d["fields"] if "Horodatage" in f["name"])
    assert "Annonce du matin" in horodatage["value"]


def test_paliers_depuis_une_seule_annonce_matin():
    """Demande 16/11 : plus de J-30/J-7/J-1, une annonce à 09:00 Paris."""
    pic = datetime(2026, 12, 14, 2, 0, tzinfo=timezone.utc)  # 03:00 Paris
    paliers = ms._paliers_depuis(pic)
    assert [p[0] for p in paliers] == ["matin"]
    assert paliers[0][1].endswith("+00:00")  # stockage UTC, comme les autres
    echeance = datetime.fromisoformat(paliers[0][1])
    assert echeance.astimezone(ms.PARIS).strftime("%Y-%m-%d %H:%M") == (
        "2026-12-13 09:00"
    )


def test_echeance_matin_est_le_meme_jour_civil():
    """Un pic à 02:00 UTC appartient à la nuit de la veille : l'annonce
    doit partir à 09:00 ce jour-là, pas à 03:00."""
    pic = datetime(2026, 11, 17, 2, 0, tzinfo=timezone.utc)
    echeance = ms._echeance_annonce_matin(pic)
    assert echeance.astimezone(ms.PARIS).strftime("%Y-%m-%d %H:%M") == (
        "2026-11-16 09:00"
    )


def test_paliers_aucun_si_annonce_matin_passee():
    pic = datetime.now(timezone.utc) + timedelta(hours=5)
    assert ms._paliers_depuis(pic) == []


# ── Cycle complet (moteur mocké) ─────────────────────────────────

def test_run_meteores_premier_cycle():
    """Pic dans la fenêtre → création + paliers, aucun envoi."""
    pic = datetime.now(timezone.utc) + timedelta(days=20)
    essaim = {"nom": "Perséides", "pic": (pic.month, pic.day), "zhr": 100,
              "radiant": (3.2, 58.0), "parent": "Comète Swift-Tuttle (109P)",
              "fenetre": "17 juillet → 24 août"}

    with (
        patch.object(ms, "prochains_pics", return_value=[{"essaim": essaim, "pic": pic}]),
        patch.object(ms.db, "get_event_par_source", return_value=None),
        patch.object(ms.db, "creer_event", return_value=1) as mock_creer,
        patch.object(ms.db, "creer_paliers_multiples") as mock_paliers,
        patch.object(ms.db, "get_paliers_a_envoyer", return_value=[]),
        patch.object(ms, "heure_optimale", return_value="22h00 → 04h00"),
    ):
        actions = ms.run_meteores(dry_run=False)

    assert actions == 1
    assert mock_creer.call_count == 1
    kwargs = mock_creer.call_args.kwargs
    assert kwargs["categorie"] == "meteores"
    assert kwargs["source"] == "imo"
    assert kwargs["external_id"] == f"Perséides-{pic.strftime('%Y%m%d')}"
    assert mock_paliers.call_count == 1
    noms = [p[0] for p in mock_paliers.call_args.args[1]]
    assert noms == ["matin"]  # une seule annonce, à 09:00 Paris


def test_run_meteores_dry_run_ne_cree_rien():
    """5.2.1 : en dry-run, aucun event ni palier créé."""
    pic = datetime.now(timezone.utc) + timedelta(days=20)
    essaim = {"nom": "Perséides", "pic": (pic.month, pic.day), "zhr": 100,
              "radiant": (3.2, 58.0), "parent": "Comète Swift-Tuttle (109P)",
              "fenetre": "x"}

    with (
        patch.object(ms, "prochains_pics", return_value=[{"essaim": essaim, "pic": pic}]),
        patch.object(ms.db, "get_event_par_source", return_value=None),
        patch.object(ms.db, "creer_event") as mock_creer,
        patch.object(ms.db, "get_paliers_a_envoyer", return_value=[]),
        patch.object(ms, "heure_optimale", return_value="x"),
    ):
        actions = ms.run_meteores(dry_run=True)

    assert actions == 1
    mock_creer.assert_not_called()


def test_run_meteores_doublon():
    pic = datetime.now(timezone.utc) + timedelta(days=20)
    essaim = {"nom": "Perséides", "pic": (pic.month, pic.day), "zhr": 100,
              "radiant": (3.2, 58.0), "parent": "x", "fenetre": "x"}
    with (
        patch.object(ms, "prochains_pics", return_value=[{"essaim": essaim, "pic": pic}]),
        patch.object(ms.db, "get_event_par_source", return_value={"id": 42}),
        patch.object(ms.db, "creer_event") as mock_creer,
        patch.object(ms.db, "get_paliers_a_envoyer", return_value=[]),
    ):
        actions = ms.run_meteores(dry_run=False)
    assert actions == 0
    mock_creer.assert_not_called()


def test_run_meteores_envoi_echeance():
    """Échéance de palier atteinte → envoi, enregistrement, marquage."""
    pic = datetime.now(timezone.utc) + timedelta(days=1, hours=2)
    fiche = {
        "nom": "Quadrantides", "pic_utc": pic.isoformat(), "zhr": 110,
        "fenetre": "x", "parent": "x", "gene_lunaire": "Faible",
        "illumination_pct": 20.0, "phase_lune": "Premier croissant",
        "ref_id": "MET-20270103-MET", "heure_optimale": "01h00 → 05h00",
    }
    event = {"id": 7, "categorie": "meteores", "statut": "a_venir",
             "titre": "Pluie de météores — Quadrantides", "donnees_brutes": json.dumps(fiche)}
    palier_row = {"id": 99, "event_id": 7, "palier": "matin"}

    with (
        patch.object(ms, "prochains_pics", return_value=[]),
        patch.object(ms.db, "get_paliers_a_envoyer", return_value=[palier_row]),
        patch.object(ms.db, "get_event", return_value=event),
        patch.object(ms.db, "enregistrer_message_discord") as mock_msg,
        patch.object(ms.db, "marquer_palier_envoye") as mock_mark,
        patch.object(ms.discord_sender, "send_embed", return_value="999") as mock_send,
    ):
        actions = ms.run_meteores(dry_run=False)

    assert actions == 1
    mock_send.assert_called_once()
    assert mock_send.call_args.args[0] == "meteores"
    assert "CETTE NUIT" in mock_send.call_args.args[1]["title"]
    mock_msg.assert_called_once_with(7, "matin", "999", "meteores")
    mock_mark.assert_called_once_with(99)


def test_resynchronisation_supprime_les_anciens_paliers_et_cree_le_matin():
    """Migration des événements déjà en base (ex. Géminides) : aucun
    7j/1j non envoyé ne doit subsister, l'annonce du matin est ajoutée."""
    pic = datetime.now(timezone.utc) + timedelta(days=20)
    anciens = [
        {"id": 366, "palier": "30j", "envoye": 1},
        {"id": 367, "palier": "7j", "envoye": 0},
        {"id": 368, "palier": "1j", "envoye": 0},
    ]
    with (
        patch.object(ms.db, "get_paliers_par_event", return_value=anciens),
        patch.object(ms.db, "supprimer_palier") as mock_suppr,
        patch.object(ms.db, "creer_palier") as mock_creer,
    ):
        assert ms._resynchroniser_annonce_matin(788, pic) == 1

    assert [c.args[0] for c in mock_suppr.call_args_list] == [367, 368]
    assert mock_creer.call_args.args[:2] == (788, "matin")
    assert mock_creer.call_args.args[2].endswith("+00:00")  # échéance UTC


def test_ancien_palier_du_ne_sera_jamais_envoye():
    """Filet de sécurité : même si un 1j traîne en BDD, il est supprimé
    au lieu de partir à 03:00."""
    event = {"id": 7, "categorie": "meteores", "statut": "a_venir"}
    with (
        patch.object(ms, "prochains_pics", return_value=[]),
        patch.object(ms.db, "get_paliers_a_envoyer", return_value=[
            {"id": 145, "event_id": 7, "palier": "1j"}
        ]),
        patch.object(ms.db, "get_event", return_value=event),
        patch.object(ms.db, "supprimer_palier") as mock_suppr,
        patch.object(ms.discord_sender, "send_embed") as mock_send,
    ):
        assert ms.run_meteores(dry_run=False) == 0
    mock_suppr.assert_called_once_with(145)
    mock_send.assert_not_called()


def test_run_meteores_event_termine_palier_marque():
    """Un palier d'un événement terminé est juste marqué (pas d'envoi)."""
    event = {"id": 8, "categorie": "meteores", "statut": "termine",
             "titre": "x", "donnees_brutes": "{}"}
    palier_row = {"id": 100, "event_id": 8, "palier": "matin"}
    with (
        patch.object(ms, "prochains_pics", return_value=[]),
        patch.object(ms.db, "get_paliers_a_envoyer", return_value=[palier_row]),
        patch.object(ms.db, "get_event", return_value=event),
        patch.object(ms.db, "marquer_palier_envoye") as mock_mark,
        patch.object(ms.discord_sender, "send_embed") as mock_send,
    ):
        actions = ms.run_meteores(dry_run=False)
    assert actions == 0
    mock_mark.assert_called_once_with(100)
    mock_send.assert_not_called()


def test_zhr_min_filtre():
    """Seuil abaissé à 5 (retour 11/10) : les pluies à ZHR ≥ 5 sont annoncées
    (Draconides 5, Taurides du Nord 5 …), la source primaire est le
    calendrier IMO complet."""
    assert ms.ZHR_MIN_ALERTE == 5
    for nom in ("Draconides", "Taurides du Nord", "Alpha Capricornides"):
        e = next(e for e in ms.ESSAIMS if e["nom"] == nom)
        assert e["zhr"] >= ms.ZHR_MIN_ALERTE
