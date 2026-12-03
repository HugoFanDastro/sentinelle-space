"""
Sentinelle Spatiale · La nuit SDA du 04 au 05/10 (retours utilisateur)

SDA Tranche 1 Transport Layer A a déclenché 4 messages dans #lancements
(01h30, 08h50, 10h03, 10h30) pour un tir qui n'a PAS eu lieu :

  1. 23h30 (04/10) puis 06h50 : LL2 a GLISSÉ `net` de quelques dizaines
     de secondes (08:17:00 → 08:17:21 → 08:18:17). Chaque report
     reconstruisait les paliers et abandonnait le T-15min à moitié
     passé → au 4ᵉ report (08:17 → 06/10 08:17), le réveil T-15min
     armé la veille tirait sur un palier déjà recréé : un rappel
     « imminent » est parti 24 h avant le tir.
  2. 10h03 : un T-15min rouge « SIGNAL IMMINENT » posté alors que le
     statut LL2 était « TBC » (date à confirmer) — le tir n'était pas
     confirmé.
  3. 10h30 : le report a ré-ÉDITÉ tous les anciens messages : Discord
     remonte leur horodatage à « maintenant » et ajoute « (modifié) » —
     le salon montrait 4 fiches horodatées 10h30, comme postées ce jour.

Ces tests rejouent chaque mécanisme.
"""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from sentinelle.core import database as db
from sentinelle.modules.lancements import launch_service as ls
from sentinelle.modules.lancements.launch_service import (
    _paliers_depuis,
    construire_embed,
    normaliser,
)

NOW = datetime.now(timezone.utc)


def _ll2_sda(**overrides):
    """Tir SDA tel que LL2 l'a servi pendant la nuit du 04 au 05/10."""
    base = {
        "id": "ll2-sda-t1a",
        "name": "Falcon 9 | SDA Tranche 1 Transport Layer A",
        "net": "2026-10-05T08:17:00Z",
        "net_precision": {"abbrev": "SEC", "name": "Second"},
        "window_start": "2026-10-05T08:17:00Z",
        "window_end": "2026-10-05T08:17:00Z",
        "probability": None,
        "status": {"abbrev": "TBC", "name": "To Be Confirmed"},
        "launch_service_provider": {"name": "SpaceX"},
        "rocket": {"configuration": {"full_name": "Falcon 9 Block 5"}},
        "mission": {
            "name": "SDA Tranche 1 Transport Layer A",
            "description": "Satellites militaires SDA.",
            "type": "Government/Top Secret",
            "orbit": {"name": "Polar Orbit"},
        },
        "pad": {"name": "SLC-4E", "location": {"name": "Vandenberg SFB, CA, USA"}},
        "image": "https://thespacedevs-prod.nyc3.digitaloceanspaces.com/media/images/falcon.jpg",
    }
    base.update(overrides)
    return base


# ── 1. Le glissement de la date ne doit pas perdre le T-15min ────

def test_paliers_glissement_21_secondes_conserve():
    """Le glissement exact de 23h30 : échéance T-15min passée de 21 s.

    LL2 glisse `net` de -21 s alors que le rappel T-15min vient de
    passer : sans tolérance, le report jetait le rappel à moitié passé.
    """
    horaire = datetime.now(timezone.utc).replace(microsecond=0)
    net = (horaire + timedelta(minutes=15) - timedelta(seconds=21)).isoformat()
    paliers = dict(_paliers_depuis(net))
    assert "T-15min" in paliers, (
        "un glissement LL2 de 21 s ne doit pas tuer le T-15min déjà dû"
    )


def test_paliers_echeance_depassee_de_peu_conservee():
    """Un net DANS LE FUTUR dont l'échéance T-15min est à peine passée.

    C'est le cas exact du 06h50 : LL2 a glissé 08:17:21 → 08:18:17 ;
    l'échéance du T-15min (08:03:17) venait de passer de peu.
    """
    # net à 60 s dans le futur → échéance T-15min = net-15min, passée
    # depuis 14 min ? Non : l'échéance est dans le futur de (net-15min).
    # Si net est à 60 s, l'échéance T-15min est passée depuis 14 min 00 s.
    # Pour tester la tolérance il faut une échéance à peine passée :
    # net à 14 min 40 s dans le futur → échéance T-15min passée depuis 20 s.
    horaire = datetime.now(timezone.utc).replace(microsecond=0)
    net = (horaire + timedelta(minutes=14, seconds=40)).isoformat()
    paliers = dict(_paliers_depuis(net))
    assert "T-15min" in paliers, (
        "le glissement LL2 (échéance passée de 20 s) ne doit pas tuer le T-15min"
    )


def test_paliers_echeance_trop_vieille_toujours_ecartee():
    """Au-delà de la tolérance, une échéance passée reste écartée (1.5.3)."""
    horaire = datetime.now(timezone.utc).replace(microsecond=0)
    # échéance T-15min passée depuis 91 s > tolérance 90 s
    net = (horaire + timedelta(minutes=15) - timedelta(seconds=91)).isoformat()
    paliers = dict(_paliers_depuis(net))
    assert "T-15min" not in paliers


# ── 2. Statut non confirmé : aucun rappel ne part ────────────────

def test_t15min_reteint_si_statut_tbc():
    """Le T-15min ne doit PAS partir tant que LL2 affiche « TBC ».

    C'est le faux « SIGNAL IMMINENT » de 10h03 : l'échéance était
    atteinte, le statut disait « date à confirmer ».
    """
    event_id = db.creer_event(
        categorie="lancements",
        titre="Falcon 9 Block 5 | SDA Tranche 1 Transport Layer A — test",
        sous_categorie="spacex",
        description=None,
        date_evenement="2026-10-05T08:17:00Z",
        statut="a_venir",
        donnees_brutes={
            "net_utc": "2026-10-05T08:17:00Z",
            "date_precise": True,
            "status": "TBC",
            "ref_id": "LNC-20261005-SPX",
            "mission_name": "SDA Tranche 1 Transport Layer A",
            "rocket": "Falcon 9 Block 5",
            "payload": "SDA Tranche 1 Transport Layer A",
            "launch_site": "SLC-4E",
            "orbit": "Polar",
            "operator": "SpaceX",
            "sous_categorie": "spacex",
        },
        source="ll2",
        external_id="test-tbc-0509",
    )
    db.creer_paliers_multiples(event_id, [("T-15min", "2020-01-01T00:00:00+00:00")])

    with patch.object(ls, "_envoyer_embed") as mock_envoi:
        actions = ls._envoyer_paliers_dus(dry_run=False)

    assert actions == 0
    mock_envoi.assert_not_called()
    # le palier n'est PAS supprimé ni marqué : si LL2 confirme sans
    # changer la date, il partira au tick suivant
    paliers = db.get_paliers_par_event(event_id)
    assert len(paliers) == 1 and paliers[0]["envoye"] == 0


def test_1j_part_si_statut_tbc_avec_mention():
    """Retour 13/11 : le J-1 du Starship Flight 15 (TBC) doit partir.

    Le tir était annoncé au 13/11 22:45Z mais LL2 affichait « Date à
    confirmer » : l'ancien garde-fou bloquait AUSSI le J-1, qui n'est
    jamais parti. Un J-1 annonce une date — il part, avec le statut
    « Date à confirmer » visible dans la fiche. Le T-15, lui, reste
    retenu (test ci-dessus).
    """
    event_id = db.creer_event(
        categorie="lancements",
        titre="Starship | Starlink Group 31-2 (Starship Flight 15) — TBC",
        sous_categorie="spacex",
        description=None,
        date_evenement="2026-11-13T22:45:00Z",
        statut="a_venir",
        donnees_brutes={
            "net_utc": "2026-11-13T22:45:00Z",
            "net_precision": "MIN",
            "window_start": "2026-11-13T22:45:00Z",
            "window_end": "2026-11-14T00:00:00Z",
            "date_precise": True,
            "status": "TBC",
            "ref_id": "LNC-20261231-0000-SPX",
            "mission_name": "Starship | Starlink Group 31-2 (Starship Flight 15)",
            "rocket": "Starship V3",
            "payload": "Starlink Group 31-2 (Starship Flight 15)",
            "launch_site": "Orbital Launch Pad 2 — Starbase, TX, USA",
            "orbit": "Orbite terrestre basse (LEO)",
            "operator": "SpaceX",
            "sous_categorie": "spacex",
        },
        source="ll2",
        external_id="test-starship-tbc-1311",
    )
    db.creer_paliers_multiples(event_id, [("1j", "2020-01-01T00:00:00+00:00")])

    with patch.object(ls, "_envoyer_embed", return_value=True) as mock_envoi:
        actions = ls._envoyer_paliers_dus(dry_run=False)

    assert actions == 1
    mock_envoi.assert_called_once()
    payload = mock_envoi.call_args.args[1]
    statut = next(
        f for f in payload["fields"] if f["name"] == "🔖 Statut du tir"
    )
    assert "Date à confirmer" in statut["value"]
    assert db.get_paliers_par_event(event_id)[0]["envoye"] == 1


def test_t15min_part_si_statut_go():
    """Le même tir confirmé « Go » déclenche bien son T-15min."""
    event_id = db.creer_event(
        categorie="lancements",
        titre="Falcon 9 Block 5 | SDA Tranche 1 Transport Layer A — Go",
        sous_categorie="spacex",
        description=None,
        date_evenement="2026-10-05T08:17:00Z",
        statut="a_venir",
        donnees_brutes={
            "net_utc": "2026-10-05T08:17:00Z",
            "net_precision": "SEC",
            "window_start": "2026-10-05T08:17:00Z",
            "window_end": "2026-10-05T08:17:00Z",
            "date_precise": True,
            "status": "Go",
            "ref_id": "LNC-20261005-SPX",
            "mission_name": "SDA Tranche 1 Transport Layer A",
            "rocket": "Falcon 9 Block 5",
            "payload": "SDA Tranche 1 Transport Layer A",
            "launch_site": "SLC-4E",
            "orbit": "Polar",
            "operator": "SpaceX",
            "sous_categorie": "spacex",
        },
        source="ll2",
        external_id="test-go-0509",
    )
    db.creer_paliers_multiples(event_id, [("T-15min", "2020-01-01T00:00:00+00:00")])

    with patch.object(ls, "_envoyer_embed", return_value=True) as mock_envoi:
        actions = ls._envoyer_paliers_dus(dry_run=False)

    assert actions == 1
    mock_envoi.assert_called_once()


# ── 3. Un report n'édite plus les anciens messages ───────────────

def test_report_nedite_plus_les_anciens_messages():
    """Le 4ᵉ report ne doit plus ré-écrire les fiches déjà postées.

    Le 10h30, l'édition Discord avait remonté l'horodatage des 3 fiches
    à « maintenant » avec la mention « (modifié) » — le salon semblait
    re-posté en bloc. Désormais : UN message de report, l'historique
    reste intact.
    """
    event_id = db.creer_event(
        categorie="lancements",
        titre="Falcon 9 Block 5 | SDA Tranche 1 Transport Layer A — report",
        sous_categorie="spacex",
        description=None,
        date_evenement="2026-10-05T08:17:00Z",
        statut="a_venir",
        donnees_brutes={
            "net_utc": "2026-10-05T08:17:00Z",
            "date_precise": True,
            "status": "TBC",
            "ref_id": "LNC-20261005-SPX",
            "mission_name": "SDA Tranche 1 Transport Layer A",
            "rocket": "Falcon 9 Block 5",
            "payload": "SDA Tranche 1 Transport Layer A",
            "launch_site": "SLC-4E",
            "orbit": "Polar",
            "operator": "SpaceX",
            "sous_categorie": "spacex",
            "external_id": "ll2-sda-t1a",
        },
        source="ll2",
        external_id="ll2-sda-t1a",
    )
    # trois messages déjà postés (7j, 1j, T-15min du matin)
    db.enregistrer_message_discord(event_id, "7j", "111", "lancements")
    db.enregistrer_message_discord(event_id, "1j", "222", "lancements")
    db.enregistrer_message_discord(event_id, "T-15min", "333", "lancements")

    # le tir a glissé à 21 s près → REPORT détecté
    glisse = _ll2_sda(net="2026-10-05T08:17:21Z")

    with (
        patch.object(ls, "fetch_lancements", return_value=[glisse]),
        patch.object(ls.discord_sender, "edit_embed") as mock_edit,
        patch.object(ls.discord_sender, "send_embed", return_value="999") as mock_send,
        patch.object(ls, "_ll2_autorise", return_value=True),
        patch.object(ls, "filtrer_lancements", side_effect=lambda x: x),
        patch.object(ls, "fetch_inventaire", return_value=[]),
    ):
        ls.run_lancements(dry_run=False)

    mock_edit.assert_not_called(), (
        "les anciens messages ne doivent plus être édités (retour 05/10)"
    )
    # retour utilisateur 05/10 SOIR : un glissement ≤ 90 s (ici 21 s —
    # LL2 a servi 08:17:00 → 08:17:44 à 23h00) ne produit AUCUNE fiche de
    # report : à l'affichage minute, ancien et nouveau créneau y sont
    # identiques (« 10h17 → 10h17 », absurde). Mise à jour silencieuse.
    mock_send.assert_not_called()
    messages = db.get_messages_par_event(event_id)
    paliers_postes = [m["palier"] for m in messages]
    assert "report" not in paliers_postes
    # silencieux ≠ ignoré : la date de l'événement est bien mise à jour
    events = {e["id"]: e for e in db.get_events_par_categorie("lancements")}
    assert "08:17:21" in str(events[event_id]["date_evenement"])


def test_report_reel_superieur_tolerance_envoie_la_fiche():
    """Un VRAI report (> 90 s) part avec la fiche ⏩ REPORT et un
    ancien ≠ nouveau à l'affichage minute (retour utilisateur 05/10
    soir : « pas normal que l'ancien horaire soit le même ? »)."""
    event_id = db.creer_event(
        categorie="lancements",
        titre="Falcon 9 Block 5 | SDA Tranche 1 Transport Layer A — report",
        sous_categorie="spacex",
        description=None,
        date_evenement="2026-10-06T08:17:00Z",
        statut="a_venir",
        donnees_brutes={
            "net_utc": "2026-10-06T08:17:00Z",
            "date_precise": True,
            "status": "TBC",
            "ref_id": "LNC-20261005-SPX",
            "mission_name": "SDA Tranche 1 Transport Layer A",
            "rocket": "Falcon 9 Block 5",
            "payload": "SDA Tranche 1 Transport Layer A",
            "launch_site": "SLC-4E",
            "orbit": "Polar",
            "operator": "SpaceX",
            "sous_categorie": "spacex",
            "external_id": "ll2-sda-t1a",
        },
        source="ll2",
        external_id="ll2-sda-t1a",
    )
    db.enregistrer_message_discord(event_id, "7j", "111", "lancements")
    db.enregistrer_message_discord(event_id, "1j", "222", "lancements")
    db.enregistrer_message_discord(event_id, "T-15min", "333", "lancements")

    # le tir glisse de 24 h (06/10 → 07/10) : VRAI report
    glisse = _ll2_sda(
        net="2026-10-07T08:17:44Z",
        updates=[{
            "comment": "Scrubbed due to weather at the pad.",
            "created_on": "2026-10-06T06:00:00Z",
        }],
    )

    with (
        patch.object(ls, "fetch_lancements", return_value=[glisse]),
        patch.object(ls.discord_sender, "edit_embed") as mock_edit,
        patch.object(ls.discord_sender, "send_embed", return_value="999") as mock_send,
        patch.object(ls, "_ll2_autorise", return_value=True),
        patch.object(ls, "filtrer_lancements", side_effect=lambda x: x),
        patch.object(ls, "fetch_inventaire", return_value=[]),
        patch.object(ls, "translate_to_french", return_value="Météo défavorable au pas de tir."),
    ):
        ls.run_lancements(dry_run=False)

    mock_edit.assert_not_called()
    payload_report = mock_send.call_args.args[1]
    assert "REPORT" in payload_report["title"]
    champ = next(
        f for f in payload_report["fields"] if "ancien créneau" in f["name"]
    )
    assert "6 octobre" in champ["value"]
    assert "7 octobre" not in champ["value"], (
        "le nouveau créneau est déjà dans la Date de tir : pas de doublon"
    )
    champ_date = next(
        f for f in payload_report["fields"] if f["name"] == "🕐 Date de tir"
    )
    assert "7 octobre" in champ_date["value"]

    # L'ancien créneau est aussi stocké : la copie publique, reconstruite
    # depuis `donnees_brutes`, doit pouvoir l'afficher.
    stocke = db.get_event(event_id)["donnees_brutes"]
    if isinstance(stocke, str):
        stocke = json.loads(stocke)
    assert stocke["report_de"] == "2026-10-06T08:17:00Z"
    assert stocke["report_raison"] == "Météo défavorable au pas de tir."
    raisons = [
        f["value"] for f in payload_report["fields"]
        if f["name"].endswith("Raison du report")
    ]
    assert raisons == ["Météo défavorable au pas de tir."]


def test_message_report_explicite():
    """Le message de report annonce le changement d'horaire en clair.

    Retour utilisateur 05/10 : « il nous alerte mais avec un message
    clair, [disant] explicitement que l'heure du lancement a changé ».
    Trois exigences : titre « ⏩ REPORT », champ « ancien créneau »
    seul (le nouveau est dans la Date de tir) et horodatage
    « HORAIRE MODIFIÉ ».
    """
    l = {
        "mission_name": "SDA Tranche 1 Transport Layer A",
        "rocket": "Falcon 9 Block 5",
        "payload": "SDA Tranche 1",
        "launch_site": "SLC-4E, Vandenberg",
        "orbit": "Polar Orbit",
        "operator": "SpaceX",
        "net_utc": "2026-10-06T08:17:00Z",
        "window_start": "2026-10-06T08:17:00Z",
        "window_end": "2026-10-06T08:17:00Z",
        "net_precision": "SEC",
        "sous_categorie": "spacex",
        "ref_id": "LNC-20261005-SPX",
        "date_precise": True,
        "status": "Go",
    }
    payload = construire_embed(l, palier=None, report_de="2026-10-05T08:17:00Z")

    assert "REPORT" in payload["title"]

    champ_report = next(
        f for f in payload["fields"] if "ancien créneau" in f["name"]
    )
    assert "5 octobre" in champ_report["value"]
    assert "→" not in champ_report["value"], (
        "le nouveau créneau est déjà dans la Date de tir : le champ ne "
        "doit afficher que l'ancien"
    )
    champ_date = next(
        f for f in payload["fields"] if f["name"] == "🕐 Date de tir"
    )
    assert "6 octobre" in champ_date["value"]

    horodatage = next(
        f for f in payload["fields"] if f["name"] == "🕐 Horodatage"
    )
    assert "HORAIRE MODIFIÉ" in horodatage["value"]


def test_raison_du_report_disparait_des_fiches_standard():
    """Retour 14/11 : une fiche J-1 « Go » affichait « Raison du report ».

    La raison d'un report passé reste stockée dans `donnees_brutes` pour
    permettre de reconstruire la carte de report. Les paliers suivants
    réutilisent cette même fiche : sans garde, ils racontent un report
    qui n'est plus d'actualité. Le champ doit être réservé à `report_de`.
    """
    l = {
        "mission_name": "Vulcan VC6L | Amazon Leo (LV-01)",
        "rocket": "Vulcan VC6L",
        "payload": "Amazon Leo (LV-01)",
        "launch_site": "Space Launch Complex 41 — Cape Canaveral",
        "orbit": "Orbite terrestre basse (LEO)",
        "operator": "United Launch Alliance",
        "net_utc": "2026-11-15T17:11:30Z",
        "window_start": "2026-11-15T17:11:30Z",
        "window_end": "2026-11-15T17:30:30Z",
        "net_precision": "SEC",
        "date_precise": True,
        "status": "Go",
        "sous_categorie": "ula",
        "report_raison": "Problème de communication entre le lanceur et les installations au sol.",
        "report_de": "2026-11-14T17:32:30Z",
    }

    standard = construire_embed(l, palier="1j")
    noms = [f["name"] for f in standard["fields"]]
    assert "📌 Raison du report" not in noms

    report = construire_embed(
        l, palier=None, report_de="2026-11-14T17:32:30Z"
    )
    champs = {f["name"]: f["value"] for f in report["fields"]}
    assert "📌 Raison du report" in champs
    assert "communication" in champs["📌 Raison du report"]


def test_fiche_standard_sans_report_inchangee():
    """Sans report_de, la fiche garde son titre standard « 🚀 mission ».

    Les annonces initiales et les rappels de palier ne doivent PAS
    hériter de l'estampille « REPORT ».
    """
    l = {
        "mission_name": "SDA Tranche 1 Transport Layer A",
        "rocket": "Falcon 9 Block 5",
        "payload": "SDA Tranche 1",
        "launch_site": "SLC-4E, Vandenberg",
        "orbit": "Polar Orbit",
        "operator": "SpaceX",
        "net_utc": "2026-10-06T08:17:00Z",
        "window_start": "2026-10-06T08:17:00Z",
        "window_end": "2026-10-06T08:17:00Z",
        "net_precision": "SEC",
        "sous_categorie": "spacex",
        "ref_id": "LNC-20261005-SPX",
    }
    payload = construire_embed(l, palier=None)
    assert "REPORT" not in payload["title"]
