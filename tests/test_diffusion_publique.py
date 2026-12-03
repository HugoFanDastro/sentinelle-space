"""
Tests du digest hebdomadaire du serveur communautaire (05/11/2026).

Aucun appel réseau : `send_embed` est mocké, la BDD est la base jetable de
`conftest.py`. On verrouille les règles qui font qu'un digest reste lisible :
déduplication par événement, seuils PUBLICS, et idempotence hebdomadaire.
"""

import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from sentinelle.core import database as db
from sentinelle.core.config import config
from sentinelle.core.discord_sender import discord_sender
from sentinelle.modules import diffusion_publique as dp

URL = "https://discord.com/api/webhooks/1/faux"


@pytest.fixture
def webhook_actif(monkeypatch):
    monkeypatch.setattr(config, "get_webhook_public", lambda nom: URL)
    envoi = AsyncMock(return_value="424242")
    monkeypatch.setattr(discord_sender, "send_embed", envoi)
    return envoi


def _event(
    categorie: str,
    titre: str,
    donnees: dict | None = None,
    sous_categorie: str | None = None,
) -> int:
    return db.creer_event(
        categorie=categorie,
        titre=titre,
        sous_categorie=sous_categorie,
        description="desc",
        date_evenement=(datetime.now(timezone.utc) + timedelta(days=2)).isoformat(),
        statut="prevu",
        source="test",
        donnees_brutes=donnees or {},
        external_id=f"test-{categorie}-{titre}-{datetime.now().timestamp()}",
    )


def _message(
    event_id: int,
    palier: str = "1j",
    webhook: str = "lancements",
    public: bool = True,
) -> None:
    if public and not webhook.startswith("public:"):
        webhook = f"public:{webhook}"
    db.enregistrer_message_discord(event_id, palier, f"msg-{event_id}-{palier}", webhook)


def _messages_semaine():
    return db.get_messages_par_periode(
        (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(),
        datetime.now(timezone.utc).isoformat(),
    )


# ── Désactivation ─────────────────────────────────────────────────

def test_sans_webhook_public_le_module_ne_fait_rien(monkeypatch):
    """Absence de serveur public = état NORMAL, pas un échec : le module
    rend True pour que le superviseur ne déclenche aucune alerte."""
    monkeypatch.setattr(config, "get_webhook_public", lambda nom: None)
    envoi = AsyncMock()
    monkeypatch.setattr(discord_sender, "send_embed", envoi)

    assert dp.run_diffusion_publique() is True
    envoi.assert_not_awaited()


# ── Déduplication et exclusions ───────────────────────────────────

def test_un_evenement_ne_produit_qu_une_ligne():
    event_id = _event("lancements", "Falcon 9")
    _message(event_id, "resultat")
    _message(event_id, "report")

    lignes = dp.lignes_essentielles(_messages_semaine())

    assert len(lignes) == 1
    assert "Falcon 9" in lignes[0]


def test_la_ligne_du_digest_precise_la_duree_du_report():
    """Demande 23/11 : la ligne de digest d'un report dit le décalage."""
    ligne = dp._ligne_essentielle({
        "date_envoi": datetime.now(timezone.utc).isoformat(),
        "titre": "Starship Flight 15",
        "palier": "public:report",
        "donnees_brutes": {
            "report_de": "2026-11-13T22:45:00Z",
            "net_utc": "2026-11-14T02:30:00Z",
        },
    })

    assert ligne.endswith("Starship Flight 15 (reporté de +3h45min)")


def test_les_logs_et_l_apod_sont_exclus():
    for categorie in ("logs", "apod", "anecdotes", "ciel_du_jour"):
        event_id = _event(categorie, f"Event {categorie}")
        _message(event_id, "1j", webhook=categorie)

    assert dp.lignes_essentielles(_messages_semaine()) == []


def test_les_rappels_de_lancement_sont_exclus():
    """Une semaine après, un T-7j n'a plus aucun sens : seul le résultat
    (ou un report) mérite une ligne."""
    event_id = _event("lancements", "Tir passé")
    _message(event_id, "7j")
    _message(event_id, "1j")

    assert dp.lignes_essentielles(_messages_semaine()) == []


def test_les_rentrees_atmospheriques_sont_exclues_du_digest():
    """Demande 22/11 : une trace publique antérieure au filtre ne doit pas
    être reprise par le digest hebdomadaire."""
    event_id = _event(
        "geocroiseurs",
        "Rentrée atmosphérique — STARLINK-2160",
        {"lat": 12.3, "lon": 45.6},
        "rentree_atmospherique",
    )
    _message(event_id, "T-1h", webhook="geocroiseurs")

    assert dp.lignes_essentielles(_messages_semaine()) == []


def test_les_approches_geocroiseurs_restent_dans_le_digest():
    """Le filtre des rentrées ne doit pas masquer les vraies approches."""
    event_id = _event(
        "geocroiseurs",
        "2025 UK9 — approche rapprochée",
        {"distance_ld": 0.2},
        "approche_proche",
    )
    _message(event_id, "detection", webhook="geocroiseurs")

    lignes = dp.lignes_essentielles(_messages_semaine())
    assert len(lignes) == 1
    assert "2025 UK9" in lignes[0]


def test_plafond_de_lignes_respecte():
    for categorie, titre, donnees in (
        ("eclipses", "Éclipse", None),
        ("cometes", "Comète", {"magnitude": 5.0}),
        ("missions", "Mission", {"blocs": [{"agence": "NASA"}]}),
    ):
        event_id = _event(categorie, titre, donnees)
        _message(event_id, "1j", webhook=categorie)

    messages = _messages_semaine()

    assert len(dp.lignes_essentielles(messages, limite=3)) == 3


def test_les_evenements_sans_trace_publique_sont_exclus():
    event_id = _event("eclipses", "Éclipse privée")
    _message(event_id, "1j", webhook="eclipses", public=False)

    assert dp.lignes_essentielles(_messages_semaine()) == []


def test_la_trace_publique_est_privilegiee_sur_la_privee():
    messages = [
        {
            "event_id": 1,
            "categorie": "lancements",
            "titre": "Falcon 9",
            "palier": "public:resultat",
            "webhook_utilise": "public:lancements",
            "date_envoi": "2026-11-10T10:00:00+00:00",
            "donnees_brutes": {"operator": "SpaceX"},
        },
        {
            "event_id": 1,
            "categorie": "lancements",
            "titre": "Falcon 9",
            "palier": "resultat",
            "webhook_utilise": "lancements",
            "date_envoi": "2026-11-10T12:00:00+00:00",
            "donnees_brutes": {"operator": "SpaceX"},
        },
    ]

    retenus = dp._messages_essentiels(messages)

    assert len(retenus) == 1
    assert retenus[0]["webhook_utilise"] == "public:lancements"


def test_selection_limitee_a_dix_et_deux_par_categorie():
    categories = (
        "lancements", "eclipses", "cosmos_violent", "missions",
        "meteores", "exoplanetes",
    )
    messages = []
    for index, categorie in enumerate(categories):
        for numero in range(3):
            messages.append({
                "event_id": index * 10 + numero,
                "categorie": categorie,
                "titre": f"{categorie} {numero}",
                "palier": (
                    "public:resultat" if categorie == "lancements"
                    else "public:1j"
                ),
                "webhook_utilise": (
                    "public:lancements" if categorie == "lancements"
                    else f"public:{categorie}"
                ),
                "date_envoi": f"2026-11-{10 + index:02d}T{numero:02d}:00:00+00:00",
                "donnees_brutes": (
                    {"operator": "SpaceX"} if categorie == "lancements"
                    else {"blocs": [{"agence": "NASA"}]} if categorie == "missions"
                    else {}
                ),
            })

    retenus = dp._messages_essentiels(messages)
    par_categorie = Counter(m["categorie"] for m in retenus)

    assert len(retenus) == 10
    assert max(par_categorie.values()) <= 2


# ── Seuils PUBLICS ────────────────────────────────────────────────

def test_aurore_sous_kp_7_exclue_et_kp_7_gardee():
    faible = _event("aurores", "Kp 6", {"pic_kp": 6.9})
    _message(faible, "1j", webhook="aurores")
    forte = _event("aurores", "Kp 7", {"pic_kp": 7.0})
    _message(forte, "1j", webhook="aurores")

    lignes = dp.lignes_essentielles(_messages_semaine())

    assert len(lignes) == 1
    assert "Kp 7" in lignes[0]


def test_eruption_classe_c_exclue_et_m_gardee():
    """Demande 05/11 : le public ne garde que les éruptions M et +. Le
    payload réel n'a pas de `classe` : elle est dans le TITRE."""
    c = _event("aurores", "Éruption solaire terminée — classe C7.7",
               {"type": "flare"})
    _message(c, "alerte", webhook="aurores")
    m = _event("aurores", "Éruption solaire terminée — classe M2.4",
               {"type": "flare"})
    _message(m, "alerte", webhook="aurores")

    lignes = dp.lignes_essentielles(_messages_semaine())

    assert len(lignes) == 1
    assert "M2.4" in lignes[0]


def test_eruption_debut_exclue_et_fin_gardee():
    """Retour 07/11 : deux messages pour une seule éruption. Le privé
    envoie le début puis édite ce message à la fin ; le public n'a pas
    de PATCH, il ignore donc `flare_debut` et ne reçoit que `flare`."""
    debut = _event("aurores", "Éruption solaire en cours — classe M2.0",
                   {"type": "flare_debut"})
    _message(debut, "alerte", webhook="aurores")
    fin = _event("aurores", "Éruption solaire terminée — classe M2.4",
                 {"type": "flare"})
    _message(fin, "alerte", webhook="aurores")

    lignes = dp.lignes_essentielles(_messages_semaine())

    assert len(lignes) == 1
    assert "M2.4" in lignes[0]


def test_geocroiseur_au_dela_de_03_ld_exclu():
    loin = _event("geocroiseurs", "Loin", {"distance_ld": "0.8 LD"})
    _message(loin, "1j", webhook="geocroiseurs")
    proche = _event("geocroiseurs", "Proche", {"distance_ld": "0.2 LD"})
    _message(proche, "1j", webhook="geocroiseurs")

    lignes = dp.lignes_essentielles(_messages_semaine())

    assert len(lignes) == 1
    assert "Proche" in lignes[0]


def test_geocroiseur_sans_distance_brute_arrondi_030_exclu():
    """Sans distance_au, « 0,30 LD » est indécidable (0,295–0,305 LD) :
    on exclut plutôt que de publier sur l'arrondi. 0,29 passe, 0,31 non."""
    assert dp._passe_le_seuil({
        "categorie": "geocroiseurs",
        "donnees_brutes": {"distance_ld": "0,30 LD"},
    }) is False
    assert dp._passe_le_seuil({
        "categorie": "geocroiseurs",
        "donnees_brutes": {"distance_ld": "0,29 LD"},
    }) is True
    assert dp._passe_le_seuil({
        "categorie": "geocroiseurs",
        "donnees_brutes": {"distance_ld": "0,31 LD"},
    }) is False


def test_geocroiseur_seuil_03_ld_sur_la_distance_brute():
    """0,304 LD s'affiche « 0,30 LD » mais ne doit plus passer le seuil
    public : le filtre utilise la distance brute en UA, pas l'arrondi."""
    limite = dp.SEUIL_DISTANCE_LD * dp.LD_AU
    juste = _event(
        "geocroiseurs", "Juste",
        {"distance_au": limite - 1e-9, "distance_ld": "0,30 LD"},
    )
    _message(juste, "1j", webhook="geocroiseurs")
    trop = _event(
        "geocroiseurs", "Trop",
        {"distance_au": limite + 1e-9, "distance_ld": "0,30 LD"},
    )
    _message(trop, "1j", webhook="geocroiseurs")

    lignes = dp.lignes_essentielles(_messages_semaine())

    assert len(lignes) == 1
    assert "Juste" in lignes[0]


def test_comete_au_dela_de_magnitude_65_exclue():
    faible = _event("cometes", "Mag 8", {"magnitude": 8.0})
    _message(faible, "1j", webhook="cometes")
    brillante = _event("cometes", "Mag 5", {"magnitude": 5.2})
    _message(brillante, "1j", webhook="cometes")

    lignes = dp.lignes_essentielles(_messages_semaine())

    assert len(lignes) == 1
    assert "Mag 5" in lignes[0]


def test_comete_prioritaire_passe_meme_au_dela_de_65():
    """Une comète marquée `priorite_publique` par le module comètes
    (belle aux jumelles, mag ≤ 9) doit être diffusée malgré le seuil
    public général de 6,5."""
    prioritaire = _event(
        "cometes",
        "Comète aux jumelles",
        {"magnitude": 8.0, "priorite_publique": True},
    )
    _message(prioritaire, "1j", webhook="cometes")

    lignes = dp.lignes_essentielles(_messages_semaine())

    assert len(lignes) == 1
    assert "jumelles" in lignes[0]


def test_seuil_illisible_ne_supprime_pas_l_evenement():
    """Si le payload change de forme, on garde l'événement : un trou
    silencieux serait pire qu'une ligne de trop."""
    event_id = _event("aurores", "Kp inconnu", {"autre_champ": "x"})
    _message(event_id, "1j", webhook="aurores")

    assert len(dp.lignes_essentielles(_messages_semaine())) == 1


# ── Envoi, idempotence, dry-run ───────────────────────────────────

def test_envoie_le_digest_et_marque_la_semaine(webhook_actif):
    event_id = _event("eclipses", "Éclipse")
    _message(event_id, "1j", webhook="eclipses")

    assert dp.run_diffusion_publique() is True

    webhook_actif.assert_awaited_once()
    kwargs = webhook_actif.await_args.kwargs
    assert kwargs["webhook_url_override"] == URL
    etat = db.charger_state(dp.ETAT_MODULE)
    assert etat["donnees_etat"]["semaine"] == dp.semaine_cle()


def test_ne_renvoie_pas_deux_fois_la_meme_semaine(webhook_actif):
    event_id = _event("cometes", "Comète", {"magnitude": 5.0})
    _message(event_id, "1j", webhook="cometes")

    dp.run_diffusion_publique()
    dp.run_diffusion_publique()

    assert webhook_actif.await_count == 1


def test_echec_envoi_est_signale_au_superviseur(webhook_actif, monkeypatch):
    """Retour 15/11 : un échec d'envoi ne doit pas être classé « ok »
    silencieusement ; le superviseur doit pouvoir alerter #logs."""
    event_id = _event("eclipses", "Éclipse")
    _message(event_id, "1j", webhook="eclipses")
    webhook_actif.return_value = None
    notes = []
    monkeypatch.setattr(
        dp.superviseur,
        "noter_execution",
        lambda module, issue: notes.append((module, issue)),
    )

    assert dp.run_diffusion_publique() is False
    assert notes == [(dp.ETAT_MODULE, "echec")]


def test_dry_run_ne_marque_rien(webhook_actif):
    event_id = _event("meteores", "Pluie")
    _message(event_id, "1j", webhook="meteores")

    assert dp.run_diffusion_publique(dry_run=True) is True

    webhook_actif.assert_not_awaited()
    assert db.charger_state(dp.ETAT_MODULE) is None


def test_semaine_calme_ne_poste_rien_mais_marque(webhook_actif):
    """Pas d'embed vide dans un salon public (règle du récap du 30/09),
    mais on marque pour ne pas re-tenter toute la semaine."""
    assert dp.run_diffusion_publique() is True

    webhook_actif.assert_not_awaited()
    assert db.charger_state(dp.ETAT_MODULE)["donnees_etat"]["semaine"] == dp.semaine_cle()


def test_transit_de_station_exclu_du_digest():
    """Demande 05/11 : les passages ISS/Tiangong ne sont pas diffusés sur
    le public, donc pas non plus dans le digest hebdomadaire."""
    messages = [{
        "event_id": 1,
        "categorie": "transits",
        "titre": "Transit ISS — 12/11/2026 18h00",
        "webhook_utilise": "public:transits",
        "date_envoi": "2026-11-05T20:00:00+00:00",
        "donnees_brutes": {"cible": "soleil"},
    }]
    assert dp.lignes_essentielles(messages) == []


def test_transit_de_mercure_garde_dans_le_digest():
    """Mercure/Vénus restent essentiels : le digest doit les garder."""
    messages = [{
        "event_id": 2,
        "categorie": "transits",
        "titre": "Transit de Mercure — 13/11/2032",
        "webhook_utilise": "public:transits",
        "date_envoi": "2026-11-05T20:00:00+00:00",
        "donnees_brutes": {"planete": "Mercure"},
    }]
    assert len(dp.lignes_essentielles(messages)) == 1


# ── Filtres par opérateur / agence (07/11) ────────────────────────


def _message_lancement(event_id: int, operateur, palier: str = "resultat") -> dict:
    return {
        "event_id": event_id,
        "categorie": "lancements",
        "titre": f"Tir {operateur}",
        "webhook_utilise": "public:lancements",
        "palier": f"public:{palier}",
        "date_envoi": "2026-11-05T20:00:00+00:00",
        "donnees_brutes": {"operator": operateur} if operateur else {},
    }


def _message_mission(event_id: int, agences: list[str]) -> dict:
    return {
        "event_id": event_id,
        "categorie": "missions",
        "titre": "Actualité mission",
        "webhook_utilise": "public:missions",
        "date_envoi": "2026-11-05T20:00:00+00:00",
        "donnees_brutes": {
            "mission": "X",
            "blocs": [{"titre": "t", "agence": a} for a in agences],
        },
    }


def test_lancement_spacex_reste_public_starlink_compris():
    """Arbitrage du 07/11 : « on garde les starlink ». Le filtre opérateur
    ne doit donc pas écarter SpaceX, même pour une constellation."""
    messages = [_message_lancement(1, "SpaceX")]
    assert len(dp.lignes_essentielles(messages)) == 1
    assert dp._operateur_public({"operator": "SpaceX"}) is True


def test_lancement_hors_liste_ecarte_du_public():
    """ULA et les agences non retenues restent dans le privé (07/11)."""
    messages = [_message_lancement(2, "United Launch Alliance")]
    assert dp.lignes_essentielles(messages) == []
    assert dp._operateur_public({"operator": "China Aerospace"}) is False


def test_operateur_illisible_ne_supprime_pas_le_lancement():
    """Même règle que les seuils : un payload sans `operator` ne doit pas
    faire disparaître un événement en silence."""
    messages = [_message_lancement(3, None)]
    assert len(dp.lignes_essentielles(messages)) == 1


def test_mission_nasa_et_esa_restent_publiques():
    """Agences retenues le 07/11 : NASA et ESA."""
    assert dp._agence_publique({"blocs": [{"agence": "NASA"}]}) is True
    assert dp._agence_publique({"blocs": [{"agence": "ESA général"}]}) is True
    assert len(dp.lignes_essentielles([_message_mission(4, ["NASA"])])) == 1


def test_mission_d_une_autre_agence_ecartee_du_public():
    """Une source hors NASA/ESA n'ouvre pas le public : le garde-fou existe
    pour qu'un flux ajouté demain ne parte pas tout seul."""
    assert dp._agence_publique({"blocs": [{"agence": "JAXA"}]}) is False
    assert dp.lignes_essentielles([_message_mission(5, ["JAXA"])]) == []


def test_mission_mixte_nasa_jaxa_reste_publiee():
    """Un message qui contient au moins une source NASA/ESA reste publié :
    on ne supprime que ce qui n'a AUCUNE source retenue."""
    assert dp._agence_publique(
        {"blocs": [{"agence": "NASA"}, {"agence": "JAXA"}]}
    ) is True


def test_soyouz_et_ravitaillements_iss_ne_sont_jamais_filtres():
    """Demande 23/11 : les missions Soyouz et les ravitaillements de l'ISS
    partent en public même si leur opérateur/agence n'est pas retenu
    (Roscosmos, Northrop Grumman…)."""
    lancements = [
        _message_lancement(10, "Roscosmos"),
        _message_lancement(11, "Northrop Grumman"),
        _message_lancement(12, "Roscosmos"),
    ]
    lancements[0]["titre"] = "Soyuz 2.1a | Soyuz MS-29"
    lancements[0]["donnees_brutes"]["mission_name"] = "Soyuz MS-29"
    lancements[1]["titre"] = "Antares 330 | Cygnus CRS-11"
    lancements[1]["donnees_brutes"]["mission_name"] = "Cygnus CRS-11"
    lancements[2]["titre"] = "Soyuz 2.1a | Progress MS-32"
    lancements[2]["donnees_brutes"]["mission_name"] = "Progress MS-32"

    for message in lancements:
        assert dp._passe_le_seuil(message) is True

    mission = _message_mission(13, ["Roscosmos"])
    mission["titre"] = "Soyouz MS-29 — l'équipage rejoint l'ISS"
    assert dp._passe_le_seuil(mission) is True
    assert len(dp.lignes_essentielles([mission])) == 1


def test_lancement_roscosmos_ordinaire_reste_prive():
    """L'exception est ciblée : un tir Roscosmos qui n'est ni Soyouz ni un
    ravitaillement ISS reste dans le privé."""
    message = _message_lancement(14, "Roscosmos")
    message["titre"] = "Angara A5 | Satellite de communication"
    message["donnees_brutes"]["mission_name"] = "Satellite de communication"
    assert dp._passe_le_seuil(message) is False


# ── Direction artistique du digest (10/11/2026) ───────────────────

def test_digest_public_est_une_lettre_editoriale(webhook_actif):
    """Le digest n'est plus un compteur d'alertes : c'est une lettre
    céleste signée Radar Celeste, en sections et avec une palette propre."""
    eclipse = _event("eclipses", "Éclipse du soir")
    _message(eclipse, "1j", webhook="eclipses")
    mission = _event("missions", "Hubble — Actualité",
                     {"blocs": [{"agence": "NASA", "resume": "Résumé."}]})
    _message(mission, "1j", webhook="missions")

    assert dp.run_diffusion_publique() is True

    payload = webhook_actif.await_args.args[1]
    assert payload["author"]["name"] == "📅 LE JOURNAL DU CIEL"
    assert payload["title"].startswith("🌌 LA SEMAINE DU CIEL")
    assert payload["description"].startswith(config.EMOJIS_PUBLICS["recap"])
    assert "**LE CIEL A PARLÉ.**" in payload["description"]
    assert payload["color"] == 0x7C5CFF
    assert payload["footer"]["text"].startswith("RADAR CELESTE")
    assert "SENTINELLE" not in json.dumps(payload, ensure_ascii=False).upper()
    noms = [champ["name"] for champ in payload["fields"]]
    assert "🌑 ÉCLIPSES" in noms
    assert "🛰️ MISSIONS" in noms
    valeurs = {champ["name"]: champ["value"] for champ in payload["fields"]}
    assert valeurs["🌑 ÉCLIPSES"].startswith(config.EMOJIS_PUBLICS["eclipses"])
    assert valeurs["🛰️ MISSIONS"].startswith(config.EMOJIS_PUBLICS["missions"])
    assert webhook_actif.await_args.kwargs["username"] == "RADAR CELESTE"


def test_la_mention_est_dans_l_embed_et_pas_au_dessus(webhook_actif, monkeypatch):
    monkeypatch.setattr(dp, "mention_role", lambda salon: "<@&4242>")
    event_id = _event("eclipses", "Éclipse")
    _message(event_id, "1j", webhook="eclipses")

    assert dp.run_diffusion_publique() is True

    kwargs = webhook_actif.await_args.kwargs
    payload = webhook_actif.await_args.args[1]
    assert kwargs.get("content") is None
    assert kwargs["allowed_mentions"] == {"parse": ["roles"]}
    assert payload["description"].startswith("<@&4242>")
    assert "**LE CIEL A PARLÉ.**" in payload["description"]


# ── Politique publique GraceDB (P09) ─────────────────────────────

def _message_gw(donnees: dict, event_id=None) -> dict:
    return {
        "categorie": "cosmos_violent",
        "titre": "Candidat d'ondes gravitationnelles S260928a",
        "sous_categorie": "gw",
        "event_id": event_id,
        "donnees_brutes": json.dumps(donnees),
    }


def test_gw_preliminaire_non_significatif_reste_prive():
    message = _message_gw({
        "source": "gracedb", "far": 1e-9, "gw_confirme": False,
        "gw_id": None, "significant": None, "advok": True,
    })
    assert dp._passe_le_seuil(message) is False


def test_gw_reconnu_par_gracedb_ou_significatif_explicite_est_public():
    assert dp._passe_le_seuil(_message_gw({"gw_id": "GW260928"})) is True
    assert dp._passe_le_seuil(_message_gw({
        "gw_confirme": True, "significant": None,
    })) is True
    assert dp._passe_le_seuil(_message_gw({"significant": True})) is True
    assert dp._passe_le_seuil(_message_gw({"significant": "true"})) is False


def test_retractation_gw_d_un_candidat_prive_reste_privee():
    """Une rétractation ne doit jamais introduire publiquement un candidat
    qui n'avait aucune trace publique (politique éditoriale P09)."""
    event_id = _event("cosmos_violent", "Candidat GW privé", sous_categorie="gw")
    assert dp._passe_le_seuil(_message_gw({"retracte": True}, event_id)) is False


def test_retractation_gw_d_un_candidat_public_reste_publique():
    """La rectification d'un candidat déjà annoncé publiquement reste
    publiable, sans rediffuser le candidat comme actif."""
    event_id = _event("cosmos_violent", "Candidat GW public", sous_categorie="gw")
    _message(event_id, "detection", webhook="cosmos_violent")
    assert dp._passe_le_seuil(_message_gw({"retracte": True}, event_id)) is True


def test_actualisation_d_un_evenement_deja_public_reste_publique():
    event_id = _event("cosmos_violent", "Candidat GW", sous_categorie="gw")
    _message(event_id, "detection", webhook="cosmos_violent")
    message = _message_gw({"gw_confirme": False, "significant": None}, event_id)
    assert dp._passe_le_seuil(message) is True


def test_actualisation_d_un_evenement_jamais_public_reste_privee():
    event_id = _event("cosmos_violent", "Candidat GW", sous_categorie="gw")
    message = _message_gw({"gw_confirme": False, "significant": None}, event_id)
    assert dp._passe_le_seuil(message) is False


def test_atel_du_module_cosmos_violent_n_est_pas_soumis_au_filtre_gw():
    message = {
        "categorie": "cosmos_violent",
        "titre": "Supernova dans NGC 1433",
        "sous_categorie": "supernova",
        "donnees_brutes": json.dumps({"tel": 18151}),
    }
    assert dp._passe_le_seuil(message) is True
