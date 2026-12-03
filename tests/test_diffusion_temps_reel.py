"""
Tests de la diffusion TEMPS RÉEL vers le serveur communautaire (05/11/2026).

Le module est un second consommateur de `posted_messages` : on vérifie le
curseur (jamais de rejeu de l'historique), les paliers de lancement retenus
et les seuils publics.
"""

import json
import re
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from sentinelle.core import database as db
from sentinelle.core.config import config
from sentinelle.core.discord_sender import discord_sender
from sentinelle.modules import diffusion_temps_reel as dtr

URL = "https://discord.com/api/webhooks/1/faux"
_MENTION_EMOJI = re.compile(r"<a?:[A-Za-z0-9_]+:\d+>")


def _visible(texte: str) -> str:
    """Texte sans les mentions d'émojis radar, pour tester le contenu lisible."""
    return _MENTION_EMOJI.sub("", str(texte or ""))


@pytest.fixture
def public_actif(monkeypatch):
    monkeypatch.setattr(
        config, "WEBHOOKS_PUBLIC",
        {"eclipses": URL, "aurores": URL, "lancements": URL},
    )
    monkeypatch.setattr(config, "get_webhook_public", lambda nom: URL)
    envoi = AsyncMock(return_value="777")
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
        external_id=f"tr-{categorie}-{titre}-{datetime.now().timestamp()}",
    )


def _message(event_id: int, palier: str = "1j", webhook: str = "eclipses") -> None:
    db.enregistrer_message_discord(event_id, palier, f"m-{event_id}-{palier}", webhook)


def test_premier_passage_n_envoie_rien_et_amorce_le_curseur(public_actif):
    """Le premier démarrage ne doit PAS rejouer tout l'historique du privé."""
    event_id = _event("eclipses", "Ancienne éclipse")
    _message(event_id)

    assert dtr.run_diffusion_temps_reel() == 0
    public_actif.assert_not_awaited()
    assert dtr.curseur() == db.dernier_message_id()


def test_diffuse_un_evenement_public(public_actif):
    dtr._marquer(0)
    event_id = _event("eclipses", "Éclipse du soir")
    _message(event_id)

    assert dtr.run_diffusion_temps_reel() == 1
    public_actif.assert_awaited_once()
    assert public_actif.await_args.kwargs["webhook_url_override"] == URL
    assert public_actif.await_args.kwargs["public"] is True


def test_rentree_atmospherique_reste_privee(public_actif):
    """Demande 22/11 : aucun TIP Space-Track ne part sur le public."""
    dtr._marquer(0)
    event_id = _event(
        "geocroiseurs",
        "Rentrée atmosphérique — STARLINK-2160",
        {"lat": 12.3, "lon": 45.6},
        sous_categorie="rentree_atmospherique",
    )
    _message(event_id, "T-1h", "geocroiseurs")

    assert dtr.run_diffusion_temps_reel() == 0
    public_actif.assert_not_awaited()


def test_approche_geocroiseur_reste_publique(public_actif):
    """Le filtre des rentrées ne doit pas éteindre les approches d'astéroïdes."""
    dtr._marquer(0)
    event_id = _event(
        "geocroiseurs",
        "2025 UK9 — approche rapprochée",
        {"distance_ld": 0.2},
        sous_categorie="approche_proche",
    )
    _message(event_id, "detection", "geocroiseurs")

    assert dtr.run_diffusion_temps_reel() == 1
    public_actif.assert_awaited_once()


def test_comete_prioritaire_mag_8_est_diffusee(public_actif):
    """Le privé a annoncé la comète, puis le miroir public la relaie :
    le drapeau de priorité doit traverser tout le circuit, pas seulement
    le filtre du digest."""
    dtr._marquer(0)
    event_id = _event(
        "cometes",
        "Comète aux jumelles",
        {"magnitude": 8.0, "priorite_publique": True},
    )
    _message(event_id, "detection", "cometes")

    assert dtr.run_diffusion_temps_reel() == 1
    public_actif.assert_awaited_once()


def test_rattrapage_des_cometes_deja_privees_sans_carte_publique(public_actif):
    """Les comètes annoncées avant l'amorçage du curseur public ne doivent
    pas rester invisibles : les trois plus brillantes sont rattrapées, une
    seule fois, et les suivantes restent privées."""
    event_ids = []
    for magnitude in (11.9, 13.7, 14.5, 14.7):
        event_id = _event(
            "cometes",
            f"Comète mag {magnitude}",
            {"magnitude": magnitude},
        )
        _message(event_id, "detection", "cometes")
        event_ids.append(event_id)
    dtr._marquer(db.dernier_message_id())

    assert dtr.run_diffusion_temps_reel() == 3
    assert public_actif.await_count == 3
    for event_id in event_ids[:3]:
        traces = db.get_messages_par_event(event_id)
        assert any(
            t["webhook_utilise"] == "public:cometes" for t in traces
        )
    assert not any(
        t["webhook_utilise"] == "public:cometes"
        for t in db.get_messages_par_event(event_ids[3])
    )

    # Trace publique = idempotence : aucun second envoi au cycle suivant.
    assert dtr.run_diffusion_temps_reel() == 0
    assert public_actif.await_count == 3


def test_premier_passage_rattrape_les_cometes_prioritaires(public_actif):
    """Même sans curseur initial, les comètes déjà privées partent en
    rattrapage ; le curseur est amorcé sans rejouer le reste de l'historique."""
    event_id = _event("cometes", "Comète oubliée", {"magnitude": 12.0})
    _message(event_id, "detection", "cometes")

    assert dtr.run_diffusion_temps_reel() == 1
    assert public_actif.await_count == 1
    # Le curseur est amorcé sur la trace PRIVÉE ; la trace publique créée
    # par le rattrapage sera absorbée au cycle suivant sans être repostée.
    privee = next(
        t for t in db.get_messages_par_event(event_id)
        if t["palier"] == "detection"
    )
    assert dtr.curseur() == privee["id"]
    assert dtr.run_diffusion_temps_reel() == 0


def test_alerte_swpc_privee_ne_part_pas_sur_le_public(public_actif):
    """Décision 13/11 : les alertes météo spatiale SWPC restent dans
    #aurores, même si leur payload n'a pas de pic Kp lisible."""
    dtr._marquer(0)
    event_id = _event(
        "aurores",
        "Tempête de radiation S1",
        {"type": "swpc_radiation", "prive_only": True, "echelle": "S1"},
    )
    _message(event_id, webhook="aurores")

    assert dtr.run_diffusion_temps_reel() == 0
    public_actif.assert_not_awaited()


def test_le_message_public_mentionne_le_role_dans_l_embed(public_actif, monkeypatch):
    """Demande 07/11 : la mention doit vivre DANS l'embed, pas dans le
    `content` au-dessus. Conséquence assumée : Discord ne notifie pas une
    mention placée dans un embed — elle reste un raccourci visuel."""
    monkeypatch.setattr(dtr, "mention_role", lambda salon: "<@&999>")
    dtr._marquer(0)
    event_id = _event("eclipses", "Éclipse")
    _message(event_id)

    assert dtr.run_diffusion_temps_reel() == 1
    assert public_actif.await_args.kwargs.get("content") is None
    assert "<@&999>" in public_actif.await_args.args[1]["description"]
    assert public_actif.await_args.kwargs["allowed_mentions"] == {
        "parse": ["roles"]
    }


def test_palier_t15_de_lancement_diffuse_avec_bandeau(public_actif):
    """Retour 09/11 : le T-15min doit sortir sur le public, avec un
    bandeau d'alerte rouge visible — plus seulement le J-1/report."""
    dtr._marquer(0)
    event_id = _event("lancements", "Falcon")
    _message(event_id, "T-15min", "lancements")

    assert dtr.run_diffusion_temps_reel() == 1
    payload = public_actif.await_args.args[1]
    assert "**🚨 ALERTE T-15 MIN**" in payload["description"]
    assert payload["color"] == 0xE74C3C


def test_public_lancement_reference_et_trace_bdd(public_actif):
    """Retour 09/11 : le public n'avait ni référence en pied ni trace BDD.
    On reprend la référence d'événement du privé et on enregistre l'ID
    Discord du message public sous un palier `public:<palier>`."""
    dtr._marquer(0)
    event_id = _event(
        "lancements",
        "Falcon 9 Block 5 | USSF-627",
        {
            "ref_id": "LNC-20261111-0310-USSF627",
            "rocket": "Falcon 9 Block 5",
            "operator": "SpaceX",
        },
    )
    _message(event_id, "1j", "lancements")

    assert dtr.run_diffusion_temps_reel() == 1
    payload = public_actif.await_args.args[1]
    assert "**⏰ ALERTE J-1**" in payload["description"]
    assert payload["footer"]["text"] == (
        "RADAR CELESTE · Réf. LNC-20261111-0310-USSF627"
    )

    traces = [
        m for m in db.get_messages_par_event(event_id)
        if m["palier"] == "public:1j"
    ]
    assert len(traces) == 1
    assert traces[0]["message_id_discord"] == "777"
    assert traces[0]["webhook_utilise"] == "public:lancements"


def test_message_public_missions_utilise_la_marque_publique():
    """Retour 09/11 : le message #missions affichait encore « Sentinelle »
    dans le pied et dans « À savoir ». Le nom public est « Radar Celeste »."""
    embed = dtr._embed_public({
        "categorie": "missions",
        "titre": "EscaPADE — Survol",
        "description": (
            "La sonde ESCAPADE de la NASA a validé ses survols terrestres "
            "et poursuit sa trajectoire vers Mars."
        ),
        "donnees_brutes": {"source": "NASA"},
    }, mention="<@&4242>")

    texte = json.dumps(embed, ensure_ascii=False)
    assert "Sentinelle" not in texte
    assert "SENTINELLE" not in texte
    assert "RADAR CELESTE" in texte
    assert embed["footer"]["text"].startswith("RADAR CELESTE")


def test_bandeau_report_est_mis_en_evidence():
    """Un report doit se voir immédiatement, comme le titre jaune du privé."""
    payload = dtr._embed_public({
        "categorie": "lancements",
        "titre": "Falcon 9 Block 5 | USSF-627",
        "palier": "report",
        "donnees_brutes": {"ref_id": "LNC-20261111-0310-USSF627"},
    })

    assert "**⏩ REPORT**" in payload["description"]
    assert payload["color"] == 0xF1C40F


def test_report_public_garde_l_ancien_creneau_et_retire_la_mission():
    """Retour 13/11 : un report n'est pas une nouvelle fiche de mission.
    Il garde les infos utiles et affiche l'ancienne heure, sans les deux
    longs champs de description ni le « À savoir » générique."""
    payload = dtr._embed_public({
        "categorie": "lancements",
        "titre": "Starship | Starlink Group 31-2 (Starship Flight 15)",
        "palier": "report",
        "donnees_brutes": {
            "ref_id": "LNC-20261113-SPX",
            "net_utc": "2026-11-13T22:47:36Z",
            "report_de": "2026-11-13T22:45:00Z",
            "rocket": "Starship V3",
            "operator": "SpaceX",
            "mission_description": "Source anglaise complète.",
        },
    })

    noms = [f["name"] for f in payload["fields"]]
    valeurs = {f["name"]: f["value"] for f in payload["fields"]}
    # Demande 23/11 : la durée du décalage est dans le libellé, arrondie
    # à la minute (22:45 → 22:47:36 = +2min36s → « +3min »).
    assert "⏩ Report — ancien créneau (+3min)" in noms
    assert valeurs["⏩ Report — ancien créneau (+3min)"] == (
        "13/11/2026 23:45 (heure de Paris)"
    )
    assert not any("La mission" in nom for nom in noms)
    assert "💡 À savoir" not in noms
    assert "**⏩ REPORT**" in payload["description"]


def test_couleurs_lancements_par_operateur_et_paliers():
    """Retour 13/11 : le public ne doit pas être un orange générique.

    Le privé distingue SpaceX/NASA/ESA/Ariane/autre par sous-catégorie ;
    le public reprend cette grammaire en éclaircissant les teintes, tout
    en gardant les overrides T-15 (rouge), report (jaune) et résultat
    (vert)."""
    def couleur(sous_categorie: str, palier: str = "1j") -> int:
        return dtr._embed_public({
            "categorie": "lancements",
            "titre": "Tir de test",
            "palier": palier,
            "sous_categorie": sous_categorie,
            "donnees_brutes": {"ref_id": "LNC-20261113-TEST"},
        })["color"]

    couleurs = {
        sous: couleur(sous)
        for sous in ("spacex", "nasa", "esa", "ariane", "autre")
    }
    assert len(set(couleurs.values())) == len(couleurs)
    assert couleurs["spacex"] == dtr.public_style.COULEURS_LANCEMENTS_PUBLIQUES["spacex"]
    assert couleur("spacex", "T-15min") == 0xE74C3C
    assert couleur("spacex", "report") == 0xF1C40F
    assert couleur("spacex", "resultat") == 0x22C55E


def test_lancement_hors_liste_non_diffuse_public(public_actif):
    """Le filtre opérateur du public fonctionne : ULA reste dans le privé."""
    dtr._marquer(0)
    event_id = _event(
        "lancements", "Vulcan | Mission",
        {"operator": "United Launch Alliance"},
    )
    _message(event_id, "1j", "lancements")

    assert dtr.run_diffusion_temps_reel() == 0
    public_actif.assert_not_awaited()


@pytest.mark.parametrize(
    "titre, donnees",
    [
        ("Soyuz 2.1a | Soyuz MS-29",
         {"operator": "Roscosmos", "mission_name": "Soyuz MS-29",
          "mission_type": "Crewed Mission"}),
        ("Soyuz 2.1a | Progress MS-32",
         {"operator": "Roscosmos", "mission_name": "Progress MS-32",
          "mission_type": "Resupply"}),
        ("Antares 330 | Cygnus CRS-11",
         {"operator": "Northrop Grumman", "mission_name": "Cygnus CRS-11",
          "mission_type": "Resupply"}),
    ],
)
def test_soyouz_et_ravitaillements_iss_diffuses_public(
    public_actif, titre, donnees
):
    """Demande 23/11 : ces vols ne doivent plus être filtrés du public,
    même avec un opérateur absent de la liste du 07/11."""
    dtr._marquer(0)
    event_id = _event("lancements", titre, donnees)
    _message(event_id, "1j", "lancements")

    assert dtr.run_diffusion_temps_reel() == 1
    public_actif.assert_awaited_once()


def test_j7_de_lancement_non_diffuse_public(public_actif):
    """Le J-7 reste privé : le public commence au J-1."""
    dtr._marquer(0)
    event_id = _event("lancements", "Falcon", {"operator": "SpaceX"})
    _message(event_id, "7j", "lancements")

    assert dtr.run_diffusion_temps_reel() == 0
    public_actif.assert_not_awaited()


def test_palier_1j_de_lancement_diffuse(public_actif):
    dtr._marquer(0)
    event_id = _event("lancements", "Falcon")
    _message(event_id, "1j", "lancements")

    assert dtr.run_diffusion_temps_reel() == 1


@pytest.mark.parametrize(
    "titre, donnees",
    [
        ("Starship | Flight 15", {"rocket": "Starship", "mission_type": "Test Flight"}),
        ("Falcon 9 | Crew-13", {"mission_type": "Crewed Mission"}),
        ("Falcon 9 | Artemis III", {"mission_name": "Artemis III"}),
        ("Falcon 9 | Mission lunaire", {"payload": "Atterrisseur lunaire"}),
        ("Ariane 6 | Télescope spatial", {"payload": "Télescope spatial"}),
        ("Falcon 9 | Roman Space Telescope",
         {"payload": "Nancy Grace Roman Space Telescope"}),
        ("Falcon Heavy | Europa Clipper", {"mission_name": "Europa Clipper"}),
    ],
)
def test_lancement_important_route_vers_alertes(titre, donnees):
    """Demande 13/11 : Starship, équipage, Lune, télescopes et grandes
    missions d'exploration vont dans #alertes, pas dans #lancements."""
    message = {
        "categorie": "lancements",
        "titre": titre,
        "donnees_brutes": donnees,
    }
    assert dtr.salon_public(message) == "alertes"


@pytest.mark.parametrize(
    "titre, donnees",
    [
        ("Falcon 9 | Starlink Group 15-25",
         {"mission_type": "Communications", "payload": "Starlink Group 15-25"}),
        ("Falcon 9 | CRS-33", {"mission_type": "Resupply"}),
        ("Electron | Kinéis", {"mission_type": "Communications"}),
    ],
)
def test_lancement_ordinaire_reste_dans_lancements(titre, donnees):
    message = {
        "categorie": "lancements",
        "titre": titre,
        "donnees_brutes": donnees,
    }
    assert dtr.salon_public(message) == "lancements"


def test_starship_est_poste_dans_alertes(monkeypatch):
    """Bout en bout : le webhook #alertes est utilisé et la trace BDD
    indique `public:alertes`, pas `public:lancements`."""
    urls = {
        "alertes": "https://discord.com/api/webhooks/3/alertes",
        "lancements": "https://discord.com/api/webhooks/1/lancements",
    }
    monkeypatch.setattr(config, "WEBHOOKS_PUBLIC", urls)
    monkeypatch.setattr(config, "get_webhook_public", lambda nom: urls.get(nom))
    envoi = AsyncMock(return_value="888")
    monkeypatch.setattr(discord_sender, "send_embed", envoi)

    dtr._marquer(0)
    event_id = _event(
        "lancements", "Starship | Flight 15",
        {"operator": "SpaceX", "rocket": "Starship"},
    )
    _message(event_id, "1j", "lancements")

    assert dtr.run_diffusion_temps_reel() == 1
    assert envoi.await_args.kwargs["webhook_url_override"] == urls["alertes"]
    traces = [
        m for m in db.get_messages_par_event(event_id)
        if m["palier"] == "public:1j"
    ]
    assert traces and traces[0]["webhook_utilise"] == "public:alertes"


def test_seuil_aurore_kp_7_inclus(public_actif):
    """Demande 07/11 : le seuil public est Kp ≥ 7 — Kp 7.0 est retenu."""
    dtr._marquer(0)
    event_id = _event("aurores", "Kp 7", {"pic_kp": 7.0})
    _message(event_id, "1j", "aurores")

    assert dtr.run_diffusion_temps_reel() == 1


def test_idempotent_deux_appels_un_seul_envoi(public_actif):
    dtr._marquer(0)
    event_id = _event("eclipses", "Éclipse")
    _message(event_id)

    dtr.run_diffusion_temps_reel()
    dtr.run_diffusion_temps_reel()

    assert public_actif.await_count == 1


def test_dry_run_n_envoie_pas_et_ne_marque_pas(public_actif):
    dtr._marquer(0)
    event_id = _event("eclipses", "Éclipse")
    _message(event_id)

    assert dtr.run_diffusion_temps_reel(dry_run=True) == 1
    public_actif.assert_not_awaited()
    assert dtr.curseur() == 0


def test_echec_d_envoi_ne_marque_pas_le_curseur(public_actif):
    """Un échec doit être retenté, pas sauté silencieusement."""
    public_actif.return_value = None
    dtr._marquer(0)
    event_id = _event("eclipses", "Éclipse")
    _message(event_id)

    assert dtr.run_diffusion_temps_reel() == 0
    assert dtr.curseur() == 0


def test_echec_de_la_copie_publique_d_une_retractation_reste_retentable(
    public_actif,
):
    """La rectification privée a réussi (`maj` en base), mais sa copie
    publique échoue : le curseur ne doit pas avancer, sinon l'échec public
    serait masqué et la rétractation ne serait jamais republiée."""
    dtr._marquer(0)
    event_id = _event(
        "cosmos_violent",
        "Candidat d'ondes gravitationnelles S260928a",
        {"source": "gracedb", "far": 1e-9, "retracte": True},
        sous_categorie="gw",
    )
    # Trace publique du candidat AVANT sa rétractation.
    db.enregistrer_message_discord(
        event_id, "public:detection", "public-original", "public:detections"
    )
    # Rectification privée déjà réussie : c'est le message que le public
    # doit recopier, sans que ce succès privé ne vaille succès public.
    _message(event_id, "maj", "cosmos_violent")
    privee = next(
        m for m in db.get_messages_par_event(event_id) if m["palier"] == "maj"
    )

    public_actif.return_value = None
    assert dtr.run_diffusion_temps_reel() == 0
    assert dtr.curseur() < privee["id"]

    public_actif.return_value = "public-retractation"
    assert dtr.run_diffusion_temps_reel() == 1
    assert dtr.curseur() >= privee["id"]


def test_eruption_regroupee_dans_detections(monkeypatch):
    """Demande 05/11 : une éruption solaire n'a plus de salon #aurores ;
    elle part dans #detections (pas de pic_kp → ce n'est pas une tempête)."""
    urls = {
        "detections": "https://discord.com/api/webhooks/2/detections",
        "alertes": "https://discord.com/api/webhooks/3/alertes",
    }
    monkeypatch.setattr(config, "WEBHOOKS_PUBLIC", urls)
    monkeypatch.setattr(config, "get_webhook_public", lambda nom: urls.get(nom))
    envoi = AsyncMock(return_value="777")
    monkeypatch.setattr(discord_sender, "send_embed", envoi)

    dtr._marquer(0)
    event_id = _event("aurores", "Éruption solaire terminée — classe M2.4",
                      {"type": "flare"})
    _message(event_id, "1j", "aurores")

    assert dtr.run_diffusion_temps_reel() == 1
    assert envoi.await_args.kwargs["webhook_url_override"] == urls["detections"]


def test_eruption_classe_c_exclue_du_public(public_actif):
    """Demande 05/11 : le public ne garde que les éruptions M et +. Une C7.7
    est réelle mais trop fréquente — elle reste dans le privé."""
    dtr._marquer(0)
    event_id = _event("aurores", "Éruption solaire terminée — classe C7.7",
                      {"type": "flare"})
    _message(event_id, "alerte", "aurores")

    assert dtr.run_diffusion_temps_reel() == 0
    public_actif.assert_not_awaited()
    assert dtr.curseur() == db.dernier_message_id()


def test_eruption_classe_m_diffusee(public_actif):
    """Le payload réel d'une éruption n'a ni `classe` ni `flux` dans
    `donnees_brutes` : la classe doit être lue dans le TITRE."""
    dtr._marquer(0)
    event_id = _event("aurores", "Éruption solaire terminée — classe M2.4",
                      {"type": "flare", "external_id": "x-test"})
    _message(event_id, "alerte", "aurores")

    assert dtr.run_diffusion_temps_reel() == 1
    public_actif.assert_awaited_once()


def test_eruption_m_rarete_annualisee():
    """Retour 09/11 : « Environ 2 000 tous les 11 ans » ne donnait pas le
    rythme annuel. Le « À savoir » doit dire ~182 par an (2 000 / 11)."""
    payload = dtr._embed_public(
        {
            "categorie": "aurores",
            "titre": "Éruption solaire terminée — classe M1.2",
            "description": None,
            "donnees_brutes": {"type": "flare"},
        },
        mention=None,
    )
    savoir = next(c for c in payload["fields"] if c["name"] == "💡 À savoir")
    assert savoir["value"] == (
        "Ce genre d'éruption n'arrive qu'environ 2 000 fois tous les 11 ans "
        "(= un cycle solaire), soit environ 182 fois par an."
    )


def test_eruption_classe_x_debut_non_diffusee(public_actif):
    """Retour 07/11 : le privé n'envoie qu'UN message par éruption (le
    début est édité à la fin). Le public ne peut pas éditer : il ignore
    le début et ne recevra que la fin."""
    dtr._marquer(0)
    event_id = _event("aurores", "Éruption solaire en cours — classe X1.2",
                      {"type": "flare_debut"})
    _message(event_id, "alerte", "aurores")

    assert dtr.run_diffusion_temps_reel() == 0
    public_actif.assert_not_awaited()


def test_eruption_classe_x_fin_diffusee(public_actif):
    dtr._marquer(0)
    event_id = _event("aurores", "Éruption solaire terminée — classe X1.2",
                      {"type": "flare"})
    _message(event_id, "alerte", "aurores")

    assert dtr.run_diffusion_temps_reel() == 1


def test_tempete_g3_va_dans_alertes(monkeypatch):
    """Demande 07/11 : le seuil public passe à Kp ≥ 7 (G3) — une G3 et
    au-delà partent dans #alertes."""
    urls = {
        "detections": "https://discord.com/api/webhooks/2/detections",
        "alertes": "https://discord.com/api/webhooks/3/alertes",
    }
    monkeypatch.setattr(config, "WEBHOOKS_PUBLIC", urls)
    monkeypatch.setattr(config, "get_webhook_public", lambda nom: urls.get(nom))
    envoi = AsyncMock(return_value="777")
    monkeypatch.setattr(discord_sender, "send_embed", envoi)

    dtr._marquer(0)
    event_id = _event("aurores", "Tempête Kp 7.0",
                      {"type": "kp", "pic_kp": 7.0})
    _message(event_id, "1j", "aurores")

    assert dtr.run_diffusion_temps_reel() == 1
    assert envoi.await_args.kwargs["webhook_url_override"] == urls["alertes"]


def test_tempete_g2_ne_part_pas(monkeypatch):
    """Le seuil public est Kp ≥ 7 : une G2 (Kp 6.9) reste dans le privé."""
    urls = {
        "detections": "https://discord.com/api/webhooks/2/detections",
        "alertes": "https://discord.com/api/webhooks/3/alertes",
    }
    monkeypatch.setattr(config, "WEBHOOKS_PUBLIC", urls)
    monkeypatch.setattr(config, "get_webhook_public", lambda nom: urls.get(nom))
    envoi = AsyncMock(return_value="777")
    monkeypatch.setattr(discord_sender, "send_embed", envoi)

    dtr._marquer(0)
    event_id = _event("aurores", "Tempête Kp 6.9",
                      {"type": "kp", "pic_kp": 6.9})
    _message(event_id, "1j", "aurores")

    assert dtr.run_diffusion_temps_reel() == 0
    envoi.assert_not_awaited()


def test_geocroiseur_va_dans_detections(monkeypatch):
    urls = {"detections": "https://discord.com/api/webhooks/2/detections"}
    monkeypatch.setattr(config, "WEBHOOKS_PUBLIC", urls)
    monkeypatch.setattr(config, "get_webhook_public", lambda nom: urls.get(nom))
    envoi = AsyncMock(return_value="777")
    monkeypatch.setattr(discord_sender, "send_embed", envoi)

    dtr._marquer(0)
    event_id = _event("geocroiseurs", "Astéroïde 0,2 LD", {"distance_ld": 0.2})
    _message(event_id, "1j", "geocroiseurs")

    assert dtr.run_diffusion_temps_reel() == 1
    assert envoi.await_args.kwargs["webhook_url_override"] == urls["detections"]


LD_AU = 384_400 / 149_597_870.7


def test_geocroiseur_arrondi_030_mais_au_dela_du_seuil_n_est_pas_diffuse(monkeypatch):
    """0,304 LD arrondi en « 0,30 LD » ne doit pas être publié : le seuil
    public s'applique à la distance brute en UA."""
    urls = {"detections": "https://discord.com/api/webhooks/2/detections"}
    monkeypatch.setattr(config, "WEBHOOKS_PUBLIC", urls)
    monkeypatch.setattr(config, "get_webhook_public", lambda nom: urls.get(nom))
    envoi = AsyncMock(return_value="777")
    monkeypatch.setattr(discord_sender, "send_embed", envoi)

    dtr._marquer(0)
    event_id = _event(
        "geocroiseurs", "Astéroïde 0,30 LD",
        {"distance_au": 0.304 * LD_AU, "distance_ld": "0,30 LD"},
    )
    _message(event_id, "1j", "geocroiseurs")

    assert dtr.run_diffusion_temps_reel() == 0
    envoi.assert_not_awaited()


def test_geocroiseur_sous_01_ld_porte_le_bandeau_exceptionnel():
    """Les passages < 0,1 LD (~10/an) sont distingués dans #detections,
    sans modifier le seuil du salon (0,3 LD)."""
    embed = dtr._embed_public({
        "categorie": "geocroiseurs",
        "titre": "2026 TP128",
        "donnees_brutes": {
            "distance_au": 0.0195 * LD_AU,
            "distance_ld": "0,02 LD",
        },
    })

    assert "PASSAGE EXCEPTIONNEL" in embed["title"]
    assert "PASSAGE EXCEPTIONNEL" in embed["description"]


def test_geocroiseur_a_02_ld_n_est_pas_exceptionnel():
    embed = dtr._embed_public({
        "categorie": "geocroiseurs",
        "titre": "Astéroïde 0,2 LD",
        "donnees_brutes": {
            "distance_au": 0.2 * LD_AU,
            "distance_ld": "0,20 LD",
        },
    })

    assert "PASSAGE EXCEPTIONNEL" not in embed["title"]
    assert "PASSAGE EXCEPTIONNEL" not in embed["description"]


def test_exoplanete_va_dans_detections(monkeypatch):
    urls = {"detections": "https://discord.com/api/webhooks/2/detections"}
    monkeypatch.setattr(config, "WEBHOOKS_PUBLIC", urls)
    monkeypatch.setattr(config, "get_webhook_public", lambda nom: urls.get(nom))
    envoi = AsyncMock(return_value="777")
    monkeypatch.setattr(discord_sender, "send_embed", envoi)

    dtr._marquer(0)
    event_id = _event("exoplanetes", "Nouvelle exoplanète")
    _message(event_id, "1j", "exoplanetes")

    assert dtr.run_diffusion_temps_reel() == 1
    assert envoi.await_args.kwargs["webhook_url_override"] == urls["detections"]


def test_transit_mercure_va_dans_alertes(monkeypatch):
    """Demande 05/11 : le salon #transits disparaît ; un transit de Mercure
    (rare) est relayé dans #alertes."""
    urls = {"alertes": "https://discord.com/api/webhooks/3/alertes"}
    monkeypatch.setattr(config, "WEBHOOKS_PUBLIC", urls)
    monkeypatch.setattr(config, "get_webhook_public", lambda nom: urls.get(nom))
    envoi = AsyncMock(return_value="777")
    monkeypatch.setattr(discord_sender, "send_embed", envoi)

    dtr._marquer(0)
    event_id = _event("transits", "Transit de Mercure — 13/11/2032",
                      {"planete": "Mercure"})
    _message(event_id, "1j", "transits")

    assert dtr.run_diffusion_temps_reel() == 1
    assert envoi.await_args.kwargs["webhook_url_override"] == urls["alertes"]


def test_transit_de_station_ignore_et_curseur_avance(monkeypatch):
    """Les passages ISS/Tiangong ne sont PAS diffusés sur le public :
    aucun envoi, et le curseur avance pour ne pas les retenter."""
    urls = {
        "alertes": "https://discord.com/api/webhooks/3/alertes",
        "detections": "https://discord.com/api/webhooks/2/detections",
    }
    monkeypatch.setattr(config, "WEBHOOKS_PUBLIC", urls)
    monkeypatch.setattr(config, "get_webhook_public", lambda nom: urls.get(nom))
    envoi = AsyncMock(return_value="777")
    monkeypatch.setattr(discord_sender, "send_embed", envoi)

    dtr._marquer(0)
    event_id = _event("transits", "Transit ISS — 12/11/2026 18h00",
                      {"cible": "soleil"})
    _message(event_id, "1j", "transits")

    assert dtr.run_diffusion_temps_reel() == 0
    envoi.assert_not_awaited()
    assert dtr.curseur() == db.dernier_message_id()


def test_webhook_absent_ne_marque_pas_le_curseur(monkeypatch):
    """Bug réel du 05/11 : le curseur public est passé de 394 à 397 sans
    aucun envoi, parce que le webhook du salon manquait. Un message non
    envoyé doit rester en attente, jamais être marqué comme traité."""
    monkeypatch.setattr(
        config, "WEBHOOKS_PUBLIC",
        {"detections": None, "eclipses": URL},
    )
    monkeypatch.setattr(
        config, "get_webhook_public",
        lambda nom: URL if nom == "eclipses" else None,
    )
    dtr._marquer(0)
    event_id = _event("aurores", "Éruption solaire terminée — classe M2.4",
                      {"type": "flare"})
    _message(event_id, "alerte", "aurores")

    assert dtr.run_diffusion_temps_reel() == 0
    assert dtr.curseur() == 0


def test_sans_webhook_public_rien_ne_part(monkeypatch):
    monkeypatch.setattr(config, "WEBHOOKS_PUBLIC", {})
    envoi = AsyncMock()
    monkeypatch.setattr(discord_sender, "send_embed", envoi)

    assert dtr.run_diffusion_temps_reel() == 0
    envoi.assert_not_awaited()


# ── Gabarits publics (07/11) ──────────────────────────────────────

def test_embed_public_lancement_est_en_francais_et_sans_cles_brutes():
    """Retour du 07/11 : « c'est MOCHE ». Les embeds publics affichaient
    `launch_site`, `Mission name` et « Unknown Payload » — les clés brutes de
    la base, en anglais. Le gabarit français doit les remplacer."""
    message = {
        "categorie": "lancements",
        "titre": "Falcon 9 Block 5 | USSF-432",
        "description": "Details TBD.",
        "donnees_brutes": {
            "rocket": "Falcon 9 Block 5",
            "operator": "SpaceX",
            "launch_site": "Space Launch Complex 4E — Vandenberg SFB, CA, USA",
            "orbit": "Orbite terrestre basse (LEO)",
            "net_utc": "2026-11-11T11:40:00Z",
            "payload": "Unknown Payload",
            "mission_name": "Falcon 9 Block 5 | USSF-432",
        },
    }

    embed = dtr._embed_public(message)

    noms = [c["name"] for c in embed["fields"]]
    assert noms[:4] == ["Opérateur", "Site", "Orbite", "Décollage"]
    assert "Lanceur" not in noms       # le titre porte déjà Falcon 9
    assert noms[-1] == "💡 À savoir"   # charte 07/11 : contexte en pied
    assert "launch_site" not in " ".join(noms)
    # 12/11 : bandeau SIGNAL du privé, mais aucune phrase qui répète
    # Lanceur / Opérateur / Site.
    assert "SIGNAL DÉTECTÉ · LANCEMENT" in embed["description"]
    assert "Falcon 9 Block 5 de SpaceX" not in embed["description"]
    assert "TBD" not in str(embed)                   # « Details TBD. » ecarte
    assert {c["name"]: c["value"] for c in embed["fields"]}["Décollage"] == (
        "11/11/2026 12:40 (heure de Paris)"
    )
    assert all("Unknown" not in c["value"] for c in embed["fields"])


def test_embed_public_lancement_sans_accroche_ni_phrase_redondante():
    """Demande 09/11 : « Le compte à rebours est lancé. » et la phrase
    « Falcon 9 Block 5 de SpaceX, depuis … » répétaient les champs
    Lanceur / Opérateur / Site. Le public ne garde que les champs."""
    embed = dtr._embed_public({
        "categorie": "lancements",
        "titre": "Falcon 9 Block 5 | USSF-xxx (\"R-5\")",
        "donnees_brutes": {
            "rocket": "Falcon 9 Block 5",
            "operator": "SpaceX",
            "launch_site": "Space Launch Complex 4E — Vandenberg SFB, CA, USA",
            "orbit": "Orbite terrestre basse (LEO)",
            "net_utc": "2026-11-10T03:07:15Z",
        },
    })

    assert "SIGNAL DÉTECTÉ · LANCEMENT" in embed["description"]
    assert "Le compte à rebours est lancé" not in str(embed)
    assert "Falcon 9 Block 5 de SpaceX" not in str(embed)
    assert [c["name"] for c in embed["fields"]][:3] == [
        "Opérateur", "Site", "Orbite"
    ]
    assert "Lanceur" not in [c["name"] for c in embed["fields"]]


def test_embed_public_lancement_garde_la_mention_seule():
    """La mention de rôle reste en tête, suivie du bandeau SIGNAL du privé."""
    embed = dtr._embed_public({
        "categorie": "lancements",
        "titre": "Falcon 9",
        "donnees_brutes": {"rocket": "Falcon 9", "operator": "SpaceX"},
    }, mention="<@&42>")

    assert embed["description"].startswith("<@&42>\n━━━")
    assert "SIGNAL DÉTECTÉ · LANCEMENT" in embed["description"]
    assert "Le compte à rebours" not in embed["description"]


def test_heure_source_avec_offset_est_convertie_en_heure_de_paris():
    """Les sources peuvent donner une heure locale : +02:00 en été,
    +01:00 en hiver. Le public doit afficher l'heure de Paris."""
    ete = dtr._champs_publics(
        "lancements", {"net_utc": "2026-07-01T12:00:00+02:00"}
    )
    hiver = dtr._champs_publics(
        "lancements", {"net_utc": "2026-01-15T12:00:00+01:00"}
    )

    assert ete[0]["value"] == "01/07/2026 12:00 (heure de Paris)"
    assert hiver[0]["value"] == "15/01/2026 12:00 (heure de Paris)"


def test_embed_public_lancement_affiche_la_photo_et_l_ecusson():
    """Demande 08/11 : le public recevait la fiche sans aucun visuel alors
    que la photo LL2 et l'écusson sont déjà en base (event 659, Falcon 9
    USSF-xxx). Le public doit voir la même photo que le privé."""
    embed = dtr._embed_public({
        "categorie": "lancements",
        "titre": "Falcon 9 Block 5 | USSF-xxx (\"R-5\")",
        "donnees_brutes": {
            "rocket": "Falcon 9 Block 5",
            "operator": "SpaceX",
            "image": "https://exemple.test/falcon9.jpg",
            "patch": "https://exemple.test/ussf.png",
        },
    })

    assert embed["image"]["url"] == "https://exemple.test/falcon9.jpg"
    assert embed["thumbnail"]["url"] == "https://exemple.test/ussf.png"


def test_embed_public_refuse_une_url_qui_n_est_pas_une_image():
    """Discord affiche un carré noir pour une URL non-image (leçon des
    actus du 02/10) : le gabarit public ne doit jamais la transmettre."""
    embed = dtr._embed_public({
        "categorie": "lancements",
        "titre": "Falcon 9",
        "donnees_brutes": {
            "image": "https://www.youtube.com/embed/abc",
            "patch": "https://exemple.test/une-page",
        },
    })

    assert embed["image"]["url"] in dtr.public_style.PHOTOS_CATEGORIES["lancements"]
    assert "youtube.com" not in embed["image"]["url"]
    assert "thumbnail" not in embed


def test_embed_public_ecarte_les_valeurs_de_remplissage():
    embed = dtr._embed_public({
        "categorie": "geocroiseurs",
        "titre": "2026 VG3",
        "description": None,
        "donnees_brutes": {
            "distance_ld": "0,64 LD",
            "taille": "Unknown",
            "classe": "Apollo",
        },
    })

    valeurs = {c["name"]: c["value"] for c in embed["fields"]}
    assert "Distance (LD)" not in valeurs
    assert valeurs["Distance (km)"] == "246 016 km"
    assert "Taille estimée" not in valeurs
    assert valeurs["Classe"] == "Apollo"


def test_embed_public_ne_recopie_jamais_une_categorie_sans_gabarit():
    """Une catégorie sans gabarit n'affiche PAS `donnees_brutes` : c'est ce
    dump qui produisait les champs anglais (retour 07/11). Seul le numéro
    d'ATel est repris, sous un libellé français."""
    champs = dtr._champs_publics("cosmos_violent", {"tel": 18138, "titre": "x"})
    assert [c["name"] for c in champs] == ["Publication"]
    assert champs[0]["value"] == "ATel n° 18138"


def test_carte_publique_supernova_simplifiee_sans_categorie_interne():
    """Retour 13/11 (SN 2016coi) : la carte publique doit dire
    « supernova », sans exposer la catégorie interne « cosmos violent »
    ni les termes réservés aux astronomes (VLA, ASKAP, ATel, galaxie hôte)."""
    embed = dtr._embed_public({
        "categorie": "cosmos_violent",
        "sous_categorie": "supernova",
        "titre": (
            "Détection radio de SN 2016coi par le VLA et ASKAP : "
            "dix ans plus tard"
        ),
        "palier": "detection",
        "donnees_brutes": {
            "tel": 18154,
            "titre": (
                "VLA and ASKAP radio detection of SN 2016coi: ten years later"
            ),
            "galaxie_hote": "UGC 11868",
        },
    })

    textes = [
        embed["author"].get("name", ""),
        embed["title"],
        embed["description"],
        " ".join(
            f"{champ['name']} {champ['value']}" for champ in embed["fields"]
        ),
        embed["footer"]["text"],
    ]
    texte = _visible(" ".join(textes)).lower()

    assert "cosmos" not in texte
    assert "violent" not in texte
    assert "vla" not in texte
    assert "askap" not in texte
    assert "atel" not in texte
    assert "ugc" not in texte
    assert "télégramme" not in texte
    assert "supernova" in texte
    assert "2016coi" in texte
    assert embed["author"]["name"] == "💥 SUPERNOVA"
    assert "SUPERNOVA" in embed["description"]
    assert config.EMOJIS_PUBLICS["cosmos_violent"] in embed["description"]
    assert [champ["name"] for champ in embed["fields"]] == [
        "📛 Nom",
        "💡 À savoir",
    ]


def test_carte_publique_supernova_tns_utilise_son_nom():
    """Les supernovae TNS (sous-catégorie « supernovae ») suivent la
    même carte simple et gardent leur nom officiel."""
    embed = dtr._embed_public({
        "categorie": "cosmos_violent",
        "sous_categorie": "supernovae",
        "titre": "Supernova 2026abc (mag 18.5)",
        "donnees_brutes": {"nom": "2026abc", "type": "SN Ia"},
    })

    assert "2026ABC" in embed["title"].upper()
    assert "cosmos" not in _visible(embed["title"]).lower()
    assert "violent" not in _visible(embed["description"]).lower()


def test_embed_public_missions_utilise_l_image_reelle_de_l_evenement():
    """Retour 12/11 (Endeavour) : l'event stocke désormais l'image réelle
    du communiqué ; le public ne doit pas retomber sur le repli missions."""
    url = (
        "https://www.nasa.gov/wp-content/uploads/2023/03/"
        "690852main_ED12-0317-012_full.jpg"
    )
    embed = dtr._embed_public({
        "categorie": "missions",
        "titre": "Space Shuttle — Actualité",
        "donnees_brutes": {
            "image": url,
            "blocs": [{"agence": "NASA", "resume": "Endeavour à Los Angeles."}],
        },
    })

    assert embed["image"]["url"] == url


def test_embed_public_cosmos_violent_montre_la_galaxie_hote():
    """Retour 12/11 (ATel #18151) : NGC 1433 vit dans le corps du
    télégramme, pas dans le titre — le public doit quand même la voir."""
    champs = dtr._champs_publics(
        "cosmos_violent", {"tel": 18151, "galaxie_hote": "NGC 1433"}
    )
    assert {"name": "🌌 Galaxie hôte", "value": "NGC 1433", "inline": True} in champs


def test_embed_public_missions_montre_la_source_et_le_regroupement():
    champs = dtr._champs_publics("missions", {
        "mission": "Hubble",
        "blocs": [{"agence": "NASA"}, {"agence": "ESA"}],
    })

    valeurs = {c["name"]: c["value"] for c in champs}
    assert valeurs["Source"] == "ESA · NASA"
    assert valeurs["Publications regroupées"] == "2"


def test_embed_public_missions_sans_gemini_publie_extrait_et_lien():
    """Retour 17/11 : sans résumé Gemini, le public recevait un titre
    anglais et un « À savoir » générique. Il doit voir l'extrait RSS et
    le lien du communiqué, sans fait de remplissage."""
    embed = dtr._embed_public({
        "categorie": "missions",
        "titre": "Perseverance — Actualité",
        "description": "NASA's Perseverance Views Dust at Neretva Vallis",
        "donnees_brutes": {
            "blocs": [{
                "agence": "NASA",
                "resume": None,
                "description": "<p>Perseverance studied a patch of dust.</p>",
                "guid": "https://science.nasa.gov/blogs/neretva?a=1&#038;b=2",
            }],
        },
    })

    assert "**Extrait de la source (anglais) :**" in embed["description"]
    assert "Perseverance studied a patch of dust" in embed["description"]
    assert "&amp;" not in embed["description"]

    champs = {c["name"]: c["value"] for c in embed["fields"]}
    assert "https://science.nasa.gov/blogs/neretva?a=1&b=2" in champs["🔗 Source"]
    assert "💡 À savoir" not in champs


def test_embed_public_missions_regroupees_melange_resume_et_extrait():
    """Retour 17/11 : dans un groupe mixte, le bloc sans résumé Gemini
    disparaissait de la description et « À savoir » revenait. Chaque bloc
    doit fournir son résumé OU son extrait RSS, et le fait générique doit
    rester absent dès qu'un bloc n'a pas de résumé."""
    embed = dtr._embed_public({
        "categorie": "missions",
        "titre": "Hubble — Actualité",
        "donnees_brutes": {
            "blocs": [
                {
                    "agence": "NASA",
                    "resume": "Résumé Gemini du premier bloc.",
                    "description": "Description du premier bloc.",
                },
                {
                    "agence": "ESA",
                    "resume": None,
                    "description": "<p>Extrait RSS du second bloc.</p>",
                    "guid": "https://esa.int/deux",
                },
            ],
        },
    })

    assert "Résumé Gemini du premier bloc." in embed["description"]
    assert "**Extrait de la source (anglais) :**" in embed["description"]
    assert "Extrait RSS du second bloc." in embed["description"]
    assert "💡 À savoir" not in [c["name"] for c in embed["fields"]]
    assert "https://esa.int/deux" in {
        c["name"]: c["value"] for c in embed["fields"]
    }["🔗 Source"]


def test_le_titre_public_ecarte_le_remplissage_ll2():
    """Retour 07/11 : le titre lui-même portait « | Unknown Payload »."""
    assert dtr._titre_public("Long March 2D | Unknown Payload") == "Long March 2D"
    assert dtr._titre_public("Falcon 9 | USSF-432") == "Falcon 9 | USSF-432"
    # Capture 20/11 : LL2 écrit « SatNet LEO Group TBD? ».
    assert dtr._titre_public("Long March 8A | SatNet LEO Group TBD?") == (
        "Long March 8A | SatNet LEO Group"
    )


def test_dates_vagues_et_decimales_sont_mises_en_forme():
    """Une date de période ne s'annonce pas comme un décollage, et les
    tailles CNEOS sont écrites à l'anglaise (« 6.2 m »)."""
    champs = dtr._champs_publics("lancements", {
        "net_utc": "2027-06-30T00:00:00Z", "net_precision": "Q4",
    })
    assert champs[0]["name"] == "Prévu (période)"
    assert champs[0]["value"] == "30/06/2027 02:00 (heure de Paris)"

    geo = dtr._champs_publics("geocroiseurs", {"taille": "6.2 m – 18 m"})
    assert geo[0]["value"] == "6,2 m – 18 m"


def test_les_decimales_sont_en_virgule_partout():
    """Magnitudes et distances venaient avec un point anglais (« 14.5 »)."""
    champs = dtr._champs_publics("cometes", {
        "magnitude": 14.5, "distance_terre_ua": 3.5,
    })
    valeurs = {c["name"]: c["value"] for c in champs}
    assert valeurs["Magnitude"] == "14,5"
    assert valeurs["Distance à la Terre"] == "3,5 UA (≈ 524 M km)"


# ── Éruptions : gabarit public (retours 07/11) ────────────────────

def test_embed_public_eruption_sans_flux_et_avec_du_contexte():
    """Retours du 07/11 : « 1.29e-05 W/m² » ne parle à personne, « terminée »
    n'attire pas, et « Phénomène : Éruption solaire » répétait le titre."""
    embed = dtr._embed_public({
        "categorie": "aurores",
        "titre": "Éruption solaire terminée — classe M1.3",
        "description": "Flux pic 1.29e-05 W/m² (canal 0.1-0.8 nm) — max sur toute la durée",
        "donnees_brutes": {"type": "flare"},
    })

    # Retour réel 07/11 19:15 : le public a reçu « EN COURS (M2.0) » pour
    # une éruption terminée depuis 19:04. « En cours » est réservé au
    # message de DÉBUT ; une clôture reste « Éruption solaire — classe X ».
    assert embed["title"].lower().endswith("éruption solaire — classe m1.3")
    assert "en cours" not in embed["title"].lower()
    assert "terminée" not in embed["title"].lower()
    assert "W/m²" not in embed["description"]
    assert "1.29e-05" not in embed["description"]
    noms = [c["name"] for c in embed["fields"]]
    assert "Phénomène" not in noms
    assert "💡 À savoir" in noms
    assert all("Éruption solaire" not in c["name"] for c in embed["fields"])


def test_embed_public_eruption_en_cours_dit_en_cours():
    """Le pendant du test précédent : un vrai message de DÉBUT garde
    « en cours » et le verbe au présent — c'est le même payload que la
    clôture (type `flare_debut`), seul le type les distingue."""
    embed = dtr._embed_public({
        "categorie": "aurores",
        "titre": "Éruption solaire en cours — classe M1.7",
        "donnees_brutes": {"type": "flare_debut"},
    })

    assert embed["title"].lower().endswith(
        "éruption solaire en cours — classe m1.7"
    )
    assert "vient de libérer" in embed["description"]


def test_la_mention_d_une_eruption_est_dans_l_embed():
    embed = dtr._embed_public({
        "categorie": "aurores",
        "titre": "Éruption solaire terminée — classe M2.4",
        "donnees_brutes": {"type": "flare"},
    }, mention="<@&4242>")

    assert embed["description"].startswith("<@&4242>")


def test_embed_public_exoplanetes_ne_degueule_pas_la_liste_brute():
    """Capture réelle du 06/11 : le relais public affichait
    `["K2-62 b", "K2-105 c", …]` en description, « 26 planète(s) » en titre
    et un dump de dicts en champ « Planetes »."""
    planetes = [{"pl_name": f"TOI-{i} b"} for i in range(26)]
    embed = dtr._embed_public({
        "categorie": "exoplanetes",
        "titre": "Paquet de confirmations — 26 planète(s)",
        "description": json.dumps([p["pl_name"] for p in planetes]),
        "donnees_brutes": {"planetes": planetes},
    })

    assert embed["title"].lower().endswith(
        "26 fiches d'exoplanètes ajoutées ou actualisées"
    )
    assert "confirmée" not in embed["title"].lower()
    assert "[" not in embed["description"] and "{" not in embed["description"]
    assert "planète(s)" not in embed["title"]
    assert "Planètes" in [c["name"] for c in embed["fields"]]
    assert "Planètes confirmées" not in [c["name"] for c in embed["fields"]]


# ── GraceDB : titres et descriptions publics prudents (P09-B3) ───

def test_ancien_titre_fusion_compacte_devient_candidat():
    titre = dtr._titre_public("Fusion compacte S250206dm")
    assert titre == "Candidat d'ondes gravitationnelles S250206dm"
    assert "Fusion" not in titre


def test_description_publique_gw_preliminaire_retracte_et_confirme():
    pre = dtr._description_cosmos_public(
        "Candidat d'ondes gravitationnelles S250206dm",
        {"sous_categorie": "gw"},
        {},
    )
    assert "préliminaire" in pre and "candidat" in pre
    retracte = dtr._description_cosmos_public(
        "Candidat d'ondes gravitationnelles S250206dm",
        {"sous_categorie": "gw"},
        {"retracte": True},
    )
    assert "rétracté" in retracte and "plus considéré" in retracte
    confirme = dtr._description_cosmos_public(
        "Candidat d'ondes gravitationnelles S250206dm",
        {"sous_categorie": "gw"},
        {"gw_confirme": True},
    )
    assert "confirmé GW par GraceDB" in confirme
    assert "publication scientifique" in confirme


def test_champs_publics_gw_qualifient_advok_et_retractation():
    advok = dtr._champs_publics(
        "cosmos_violent", {"sous_categorie": "gw", "advok": True}
    )
    valeurs = " ".join(c["value"] for c in advok)
    assert "suivi EM approuvé" in valeurs and "pas une confirmation" in valeurs
    retracte = dtr._champs_publics(
        "cosmos_violent", {"sous_categorie": "gw", "retracte": True}
    )
    assert "Rétracté" in " ".join(c["value"] for c in retracte)


def test_audit_public_cosmos_violent_n_est_plus_vide():
    """Audit 07/11 : les ATel n'ont ni description ni champs — le public
    recevait un embed NU (juste un titre anglais traduit, rien d'autre)."""
    embed = dtr._embed_public({
        "categorie": "cosmos_violent",
        "titre": "La nova V488 Sge forme de la poussière",
        "description": "",
        "donnees_brutes": {"tel": 18129, "titre": "Nova V488 Sge Is Forming Dust"},
    })

    assert embed["description"]
    valeurs = {c["name"]: c["value"] for c in embed["fields"]}
    assert valeurs["Publication"] == "ATel n° 18129"


def test_carte_publique_supernova_remplace_le_remplissage_par_du_simple():
    """Retour 13/11 (SN 2016coi) : une supernova n'affiche plus l'accroche
    technique de l'ATel ni le nom des instruments. La carte dit simplement
    qu'il s'agit d'une supernova et garde son nom officiel."""
    titre = (
        "Détection par XMM-Newton d'une émission de rayons X durs "
        "provenant de la SN 2026sqf de type Ia-CSM proche"
    )
    embed = dtr._embed_public({
        "categorie": "cosmos_violent",
        "sous_categorie": "supernova",
        "titre": titre,
        "description": None,
        "donnees_brutes": {
            "tel": 18146,
            "titre": (
                "XMM-Newton detection of hard X-ray emission from the nearby "
                "Type Ia-CSM SN 2026sqf"
            ),
        },
    })

    description = embed["description"]
    assert "dentelle" not in description
    assert "phénomènes extrêmes" not in description
    assert "XMM-Newton" not in description
    assert "supernova" in _visible(embed["title"]).lower()
    assert "SN 2026SQF" in _visible(embed["title"]).upper()
    assert "cosmos" not in _visible(embed["title"]).lower()
    assert config.EMOJIS_PUBLICS["cosmos_violent"] in embed["description"]


def test_description_cosmos_violent_non_supernova_reste_explicite():
    """Le gabarit détaillé reste utilisé pour les autres phénomènes
    (ici un sursaut gamma), pas pour les supernovae."""
    embed = dtr._embed_public({
        "categorie": "cosmos_violent",
        "titre": (
            "Détection par Fermi d'une émission gamma provenant de "
            "GRB 260101A"
        ),
        "description": None,
        "donnees_brutes": {
            "tel": 18147,
            "titre": "Fermi detection of gamma emission from a gamma-ray burst",
        },
    })

    assert "Fermi a détecté une émission gamma." in embed["description"]
    assert "La source est GRB 260101A." in embed["description"]


def test_audit_public_transit_a_des_champs_et_une_phrase():
    """Un transit de Mercure passait sans aucun champ (titre seul)."""
    embed = dtr._embed_public({
        "categorie": "transits",
        "titre": "Transit de Mercure — 13/11/2032",
        "description": "Durée 4.5 h — séparation min 0.16°",
        "donnees_brutes": {
            "planete": "Mercure",
            "pic_utc": "2032-11-13T08:54:27+00:00",
            "duree_h": 4.4508,
        },
    })

    valeurs = {c["name"]: c["value"] for c in embed["fields"]}
    assert valeurs["Planète"] == "Mercure"
    assert valeurs["Durée"] == "4,5 h"
    assert "filtre solaire" in embed["description"]


def test_audit_public_comete_parle_francais():
    embed = dtr._embed_public({
        "categorie": "cometes",
        "titre": "Comète 260P/McNaught",
        "description": "mag 14.0 — 0.57 UA",
        "donnees_brutes": {"magnitude": 14.0, "distance_terre_ua": 0.57},
    })

    # La mesure vit dans les champs, une seule fois : plus de phrase
    # « magnitude … et distance … » qui répétait les mêmes valeurs.
    assert "magnitude **14,0**" not in embed["description"]
    assert "0,57 UA" not in embed["description"]
    valeurs = {c["name"]: c["value"] for c in embed["fields"]}
    assert valeurs["Magnitude"] == "14,0"
    assert valeurs["Distance à la Terre"] == "0,57 UA (≈ 85 M km)"


def test_audit_public_lancement_sans_anglais_ni_unknown_pad():
    embed = dtr._embed_public({
        "categorie": "lancements",
        "titre": "Electron | iQPS Launch 10",
        "description": "Synthetic aperture radar Earth observation satellite.",
        "donnees_brutes": {
            "rocket": "Electron", "operator": "Rocket Lab",
            "launch_site": "Unknown Pad — Rocket Lab Launch Complex 1, Mahia",
        },
    })

    assert "SIGNAL DÉTECTÉ · LANCEMENT" in embed["description"]
    assert "Synthetic aperture" not in str(embed)
    valeurs = {c["name"]: c["value"] for c in embed["fields"]}
    assert valeurs["Opérateur"] == "Rocket Lab"
    assert "Unknown Pad" not in valeurs["Site"]


def test_public_lancement_ajoute_un_resume_de_mission(monkeypatch):
    """Retour 09/11 : le public ne montrait que Lanceur / Opérateur / Site.
    Le résumé vient du cache de traduction du privé (zéro appel Gemini)."""
    monkeypatch.setattr(
        dtr,
        "get_cached_translation",
        lambda texte: "Une mission classifiée de l'US Space Force.",
    )
    embed = dtr._embed_public({
        "categorie": "lancements",
        "titre": "Falcon 9 Block 5 | USSF-627",
        "donnees_brutes": {
            "rocket": "Falcon 9 Block 5",
            "operator": "SpaceX",
            "mission_description": (
                "A classified mission for the United States Space Force."
            ),
        },
    })

    valeurs = {c["name"]: c["value"] for c in embed["fields"]}
    assert valeurs["🎯 Mission"] == (
        "Une mission classifiée de l'US Space Force."
    )
    assert "SIGNAL DÉTECTÉ · LANCEMENT" in embed["description"]


def test_public_lancement_majeur_reprend_toute_la_description_en_deux_champs(
    monkeypatch,
):
    """Retour 13/11 (Starship Flight 15) : la copie publique d'un lancement
    majeur ne doit plus s'arrêter au résumé de 240 caractères. Elle reprend
    la description complète déjà traduite pour le privé, répartie en deux
    champs comme la fiche privée — sans nouvel appel Gemini."""
    long_texte = (
        "15e vol d'essai du lanceur à deux étages Starship et 4e vol de "
        "Starship V3. Deuxième vol de Starship à déployer des satellites "
        "(un groupe de satellites Starlink connu sous le nom de Starlink "
        "Group 31-2) en orbite terrestre basse stable et tout premier à "
        "tenter de ramener le deuxième étage de Starship sur son site de "
        "lancement. "
    ) * 4 + "FIN-DE-LA-DESCRIPTION"
    assert 1000 < len(long_texte) <= 2000
    monkeypatch.setattr(dtr, "get_cached_translation", lambda _texte: long_texte)

    embed = dtr._embed_public({
        "categorie": "lancements",
        "titre": "Starship | Starlink Group 31-2 (Starship Flight 15)",
        "donnees_brutes": {
            "rocket": "Starship",
            "operator": "SpaceX",
            "mission_description": "Source anglaise complète.",
        },
    })

    champs = [f for f in embed["fields"] if f["name"].startswith("📝")]
    assert [f["name"] for f in champs] == [
        "📝 La mission (1/2)",
        "📝 La mission (2/2)",
    ]
    assert all(len(f["value"]) <= 1024 for f in champs)
    assert "FIN-DE-LA-DESCRIPTION" in champs[-1]["value"]
    assert " ".join(f["value"] for f in champs).split() == long_texte.split()
    assert "🎯 Mission" not in [f["name"] for f in embed["fields"]]


def test_resume_mission_public_coupe_sur_une_proposition_entiere(monkeypatch):
    """Retour 09/11 : le champ 🎯 Mission finissait sur « … lancements du… ».
    À 320 caractères, la coupe tombait au milieu de la phrase. Le public doit
    s'arrêter sur une phrase/proposition complète, pas sur un mot tronqué."""
    long = (
        "Une mission classifiée pour la Force spatiale des États-Unis. "
        "Il s'agit peut-être d'un lot de satellites classifiés en orbite basse "
        "basés sur la plateforme satellitaire Starshield de SpaceX, la "
        "localisation des zones de retombée des étages de la fusée "
        "correspondant exactement à celle des précédents lancements du "
        "Groupe 15 de Starlink."
    )
    monkeypatch.setattr(dtr, "get_cached_translation", lambda texte: long)

    resume = dtr._resume_mission_public({
        "mission_description": "A classified mission for the US Space Force."
    })

    assert resume == (
        "Une mission classifiée pour la Force spatiale des États-Unis. "
        "Il s'agit peut-être d'un lot de satellites classifiés en orbite basse "
        "basés sur la plateforme satellitaire Starshield de SpaceX."
    )
    assert len(resume) <= dtr.RESUME_MISSION_MAX
    assert resume.endswith(".")


def test_public_lancement_sans_traduction_cachee_ne_montre_pas_l_anglais(monkeypatch):
    """Cache absent (Gemini KO, vieux message) → pas de champ Mission :
    le public ne doit jamais publier la description anglaise de LL2."""
    monkeypatch.setattr(dtr, "get_cached_translation", lambda texte: None)
    embed = dtr._embed_public({
        "categorie": "lancements",
        "titre": "Falcon 9 Block 5 | USSF-627",
        "donnees_brutes": {
            "rocket": "Falcon 9 Block 5",
            "operator": "SpaceX",
            "mission_description": (
                "A classified mission for the United States Space Force."
            ),
        },
    })

    assert "🎯 Mission" not in [c["name"] for c in embed["fields"]]
    assert "A classified mission" not in str(embed)


def test_audit_public_eclipse_titre_et_type_en_francais():
    embed = dtr._embed_public({
        "categorie": "eclipses",
        "titre": "SOLAIRE PARTIELLE — 11/07/2029",
        "donnees_brutes": {
            "type_eclipse": "SOLAIRE PARTIELLE",
            "pic_utc": "2029-07-11T15:36:04+00:00",
        },
    })

    assert "éclipse solaire partielle" in embed["title"].lower()
    noms = [c["name"] for c in embed["fields"]]
    assert "Type" not in noms     # le titre porte déjà le type d'éclipse


def test_embed_public_exoplanetes_met_en_avant_la_plus_interessante():
    """Le public ne reçoit plus une simple liste : la planète la plus
    intéressante (petite, tempérée, proche) est mise en vedette."""
    planetes = [
        {"pl_name": "HD 1 b", "hostname": "HD 1", "pl_rade": 12.0,
         "pl_eqt": 1200.0, "sy_dist": 10.0},
        {"pl_name": "K2-62 b", "hostname": "K2-62", "pl_rade": 1.2,
         "pl_bmasse": 3.0, "pl_eqt": 288.0, "sy_dist": 34.0},
        {"pl_name": "TOI-9 b", "hostname": "TOI-9", "pl_rade": 1.0,
         "pl_eqt": 600.0, "sy_dist": 80.0},
    ]
    embed = dtr._embed_public({
        "categorie": "exoplanetes",
        "titre": "Paquet de confirmations — 3 planète(s)",
        "description": "[]",
        "donnees_brutes": {"planetes": planetes},
    })

    assert "Coup de cœur : K2-62 b" in embed["description"]
    assert "température d'équilibre tempérée" in embed["description"]
    assert "eau peut rester liquide" not in embed["description"]
    valeurs = {c["name"]: c["value"] for c in embed["fields"]}
    assert "K2-62 b" in valeurs["⭐ Coup de cœur"]
    assert valeurs["🪐 Taille"] == "1,2 × la Terre"
    assert valeurs["🌡️ T° d'équilibre"] == "288 K (15 °C, modèle de corps noir)"
    assert valeurs["📡 Distance"] == "111 années-lumière"


def test_embed_public_exoplanetes_sans_mesures_ne_casse_pas():
    embed = dtr._embed_public({
        "categorie": "exoplanetes",
        "titre": "Paquet de confirmations — 1 planète(s)",
        "donnees_brutes": {"planetes": [{"pl_name": "TOI-1 b"}]},
    })
    assert "un monde à suivre de près" in embed["description"]


def test_audit_public_mission_utilise_le_resume_francais():
    """Audit 07/11 : le public affichait le titre anglais de la source
    (« Hubble Learns Galactic History From Stars ») alors que le bloc
    porte déjà un résumé français."""
    embed = dtr._embed_public({
        "categorie": "missions",
        "titre": "Hubble — Actualité",
        "description": "Hubble Learns Galactic History From Stars",
        "donnees_brutes": {
            "mission": "Hubble",
            "blocs": [{
                "titre": "Hubble Learns Galactic History From Stars",
                "agence": "NASA",
                "resume": "Le télescope Hubble retrace l'histoire des galaxies.",
            }],
        },
    })

    assert "Le télescope Hubble" in embed["description"]
    assert "Hubble Learns" not in embed["description"]


def test_public_geocroiseur_ne_repete_pas_l_unite_ld():
    """Le titre porte la distance en LD, le champ donne la conversion km :
    une seule mesure, deux lectures utiles, aucun doublon."""
    embed = dtr._embed_public({
        "categorie": "geocroiseurs",
        "titre": "2026 VG3",
        "donnees_brutes": {"distance_ld": "0,64 LD"},
    })

    assert "0,64" not in embed["description"]
    assert "0,64 ld de la terre" in embed["title"].lower()
    valeurs = {c["name"]: c["value"] for c in embed["fields"]}
    assert "Distance (LD)" not in valeurs
    assert valeurs["Distance (km)"] == "246 016 km"


def test_mission_voyager_one_light_day_va_dans_alertes(monkeypatch):
    """Suggestion 18/11 : une actualité de mission qui n'arrive qu'une fois
    dans une vie (Voyager 1 à une journée-lumière) doit aller dans #alertes,
    avec un bandeau explicite, et pas se perdre dans #missions."""
    urls = {
        "missions": "https://discord.com/api/webhooks/1/missions",
        "alertes": "https://discord.com/api/webhooks/1/alertes",
    }
    monkeypatch.setattr(config, "WEBHOOKS_PUBLIC", urls)
    monkeypatch.setattr(config, "get_webhook_public", lambda nom: urls.get(nom))
    envoi = AsyncMock(return_value="777")
    monkeypatch.setattr(discord_sender, "send_embed", envoi)

    dtr._marquer(0)
    event_id = _event(
        "missions",
        "NASA Invites Media, Public to Join Voyager 1 One-Light Day Activities",
        {
            "blocs": [{
                "titre": "NASA Invites Media, Public to Join Voyager 1 One-Light Day Activities",
                "agence": "NASA",
                "description": (
                    "Voyager 1 on Wednesday, Nov. 18 will have traveled "
                    "one light-day from Earth."
                ),
            }],
        },
    )
    _message(event_id, "news", "missions")

    assert dtr.run_diffusion_temps_reel() == 1
    assert envoi.await_args.kwargs["webhook_url_override"] == urls["alertes"]
    payload = envoi.await_args.args[1]
    assert "ÉVÉNEMENT EXCEPTIONNEL" in payload["description"]
    assert "ÉVÉNEMENT EXCEPTIONNEL" in payload["author"]["name"]
    traces = db.get_messages_par_event(event_id)
    assert any(
        t["palier"] == "public:news" and t["webhook_utilise"] == "public:alertes"
        for t in traces
    )


def test_mission_ordinaire_reste_dans_missions(monkeypatch):
    urls = {
        "missions": "https://discord.com/api/webhooks/1/missions",
        "alertes": "https://discord.com/api/webhooks/1/alertes",
    }
    monkeypatch.setattr(config, "WEBHOOKS_PUBLIC", urls)
    monkeypatch.setattr(config, "get_webhook_public", lambda nom: urls.get(nom))
    envoi = AsyncMock(return_value="777")
    monkeypatch.setattr(discord_sender, "send_embed", envoi)

    dtr._marquer(0)
    event_id = _event(
        "missions", "Hubble — Actualité",
        {"blocs": [{"agence": "NASA", "resume": "Le télescope Hubble observe une galaxie."}]},
    )
    _message(event_id, "news", "missions")

    assert dtr.run_diffusion_temps_reel() == 1
    assert envoi.await_args.kwargs["webhook_url_override"] == urls["missions"]
    assert "ÉVÉNEMENT EXCEPTIONNEL" not in envoi.await_args.args[1]["description"]


def test_apod_public_est_diffuse_dans_apod(monkeypatch):
    """Suggestion 18/11 : le salon #APOD reçoit l'image du jour et son
    résumé français, sans aucun appel NASA/Gemini supplémentaire."""
    urls = {"apod": "https://discord.com/api/webhooks/1/apod"}
    monkeypatch.setattr(config, "WEBHOOKS_PUBLIC", urls)
    monkeypatch.setattr(config, "get_webhook_public", lambda nom: urls.get(nom))
    envoi = AsyncMock(return_value="777")
    monkeypatch.setattr(discord_sender, "send_embed", envoi)

    dtr._marquer(0)
    event_id = _event(
        "apod", "APOD — The Sky in X-Rays",
        {
            "title": "The Sky in X-Rays",
            "summary_fr": "Une image en rayons X du ciel profond.",
            "hdurl": "https://example.test/apod.jpg",
            "permalink": "https://science.nasa.gov/apod/2026-11-18",
            "media_type": "image",
            "date": "2026-11-18",
        },
    )
    _message(event_id, "apod", "apod")

    assert dtr.run_diffusion_temps_reel() == 1
    assert envoi.await_args.kwargs["webhook_url_override"] == urls["apod"]
    payload = envoi.await_args.args[1]
    assert "Une image en rayons X du ciel profond." in payload["description"]
    assert payload["image"]["url"] == "https://example.test/apod.jpg"
    assert "IMAGE DU JOUR" in payload["description"]
    assert "SIGNAL DÉTECTÉ" not in payload["description"]
    assert payload["description"].startswith(config.EMOJIS_PUBLICS["apod"])
    assert payload["author"]["name"] == "🖼️ IMAGE DU JOUR"
    traces = db.get_messages_par_event(event_id)
    assert any(
        t["palier"] == "public:apod" and t["webhook_utilise"] == "public:apod"
        for t in traces
    )


def _apod_replay_event() -> tuple[int, int]:
    """Événement APOD du 18/11 + sa trace privée, sans summary_fr."""
    event_id = db.creer_event(
        categorie="apod",
        titre="A Medium-Sized Solar Flare",
        sous_categorie="image",
        date_evenement="2026-11-18",
        statut="termine",
        donnees_brutes={
            "title": "A Medium-Sized Solar Flare",
            "hdurl": "https://example.test/apod-1811.jpg",
            "url": "https://example.test/apod-1811.jpg",
            "permalink": "https://science.nasa.gov/apod/2026-11-18",
            "media_type": "image",
            "date": "2026-11-18",
        },
        source="nasa",
        external_id="apod-2026-11-18",
    )
    private_id = db.enregistrer_message_discord(
        event_id, "apod", "m-prive-1811", "apod"
    )
    return event_id, private_id


def test_extrait_resume_apod_prive_sans_gabarit():
    description = "\n".join([
        "━━━━━━━━━━━━━━━━━━━━━━━━━",
        "📡 SIGNAL DÉTECTÉ · IMAGE DU JOUR · 📶📶📶",
        "",
        "Premier paragraphe en français.",
        "",
        "Deuxième paragraphe.",
        "",
        "🔗 [Article NASA APOD](https://science.nasa.gov/apod/2026-11-18)",
        "━━━━━━━━━━━━━━━━━━━━━━━━━",
    ])

    assert dtr._resume_depuis_description_prive(description) == (
        "Premier paragraphe en français.\n\nDeuxième paragraphe."
    )


def test_rejeu_apod_public_reutilise_le_post_prive_et_ne_duplique_pas(
    public_actif, monkeypatch
):
    """Preuve du 18/11 : l'APOD du jour est rejoué depuis le post privé,
    sans NASA/Gemini, puis un second passage ne crée aucun doublon."""
    event_id, private_id = _apod_replay_event()
    monkeypatch.setattr(
        dtr, "_resume_depuis_post_prive",
        lambda eid: "Résumé français lu dans l'embed privé.",
    )
    monkeypatch.setattr(dtr, "mention_role", lambda salon: None)

    assert dtr.rejouer_apod_public("2026-11-18") == 1
    assert public_actif.await_args.kwargs["public"] is True
    assert public_actif.await_args.kwargs["webhook_url_override"] == URL
    payload = public_actif.await_args.args[1]
    assert "Résumé français lu dans l'embed privé." in payload["description"]
    assert payload["image"]["url"] == "https://example.test/apod-1811.jpg"
    assert "🔗 [Voir sur le site NASA]" in payload["description"]
    assert "SIGNAL DÉTECTÉ" not in payload["description"]
    assert payload["description"].startswith(config.EMOJIS_PUBLICS["apod"])
    assert payload["author"]["name"] == "🖼️ IMAGE DU JOUR"

    event = db.get_event(event_id)
    assert event["donnees_brutes"]["summary_fr"] == (
        "Résumé français lu dans l'embed privé."
    )
    traces = db.get_messages_par_event(event_id)
    assert sum(1 for t in traces if t["palier"] == "public:apod") == 1
    assert dtr._rejeux_apod()["2026-11-18"] == "777"

    # Second rejeu : aucune nouvelle requête Discord.
    assert dtr.rejouer_apod_public("2026-11-18") == 0
    assert public_actif.await_count == 1

    # Même si le curseur rescannait l'ancien message privé, le flux normal
    # doit voir la trace public:apod et ne rien renvoyer.
    dtr._marquer(private_id - 1)
    assert dtr.run_diffusion_temps_reel() == 0
    assert public_actif.await_count == 1


def test_rejeu_apod_sans_resume_ne_marque_rien(public_actif, monkeypatch):
    """Pas de résumé français = pas d'envoi approximatif ni de marqueur."""
    event_id, _ = _apod_replay_event()
    monkeypatch.setattr(dtr, "_resume_depuis_post_prive", lambda eid: None)

    assert dtr.rejouer_apod_public("2026-11-18") == 0
    public_actif.assert_not_awaited()
    traces = db.get_messages_par_event(event_id)
    assert not any(t["palier"] == "public:apod" for t in traces)
    assert "2026-11-18" not in dtr._rejeux_apod()


def test_nova_public_explique_une_nova_et_pas_un_sursaut_gamma():
    """Capture 18/11 : une nova V488 Sge recevait un « À savoir » sur les
    sursauts gamma. Le fait et l'explication doivent parler de la nova."""
    embed = dtr._embed_public({
        "categorie": "cosmos_violent",
        "titre": "CHANDRA SPECTRA OF NOVA V488 SGE",
        "donnees_brutes": {
            "tel": 18158,
            "titre": "Chandra spectra of nova V488 Sge",
        },
    })

    texte = json.dumps(embed, ensure_ascii=False).lower()
    assert "naine blanche" in texte
    assert "sursaut gamma" not in texte
    assert "nova" in embed["title"].lower()


def test_les_savoirs_publics_sont_larges_et_sans_doublon():
    """Le « À savoir » ne doit pas être une phrase unique répétée à vie :
    chaque catégorie a une réserve d'au moins dix infos distinctes."""
    attendues = {
        "lancements", "eclipses", "aurores", "meteores", "cometes",
        "geocroiseurs", "exoplanetes", "cosmos_violent", "transits",
    }
    assert attendues <= set(dtr.SAVOIRS_PUBLICS)
    for categorie, faits in dtr.SAVOIRS_PUBLICS.items():
        assert len(faits) >= 10, f"{categorie} : seulement {len(faits)} infos"
        assert len(set(faits)) == len(faits), f"{categorie} : doublon dans la liste"


def test_le_savoir_public_est_tire_au_hasard(monkeypatch):
    faits = dtr.SAVOIRS_PUBLICS["cometes"]
    monkeypatch.setattr(dtr.random, "choice", lambda valeurs: valeurs[-1])

    embed = dtr._embed_public({
        "categorie": "cometes",
        "titre": "Comète test",
        "donnees_brutes": {"magnitude": 8.0, "distance_terre_ua": 1.0},
    })

    savoir = next(c for c in embed["fields"] if c["name"] == "💡 À savoir")
    assert savoir["value"] == faits[-1]


def test_le_numero_atel_n_est_pas_repete_quand_le_titre_le_porte():
    embed = dtr._embed_public({
        "categorie": "cosmos_violent",
        "titre": "[TEST] ATel 18129 — signal transitoire",
        "donnees_brutes": {"tel": 18129},
    })

    assert "Publication" not in [c["name"] for c in embed["fields"]]
    assert "18129" in embed["title"]


def test_embed_public_ne_rajoute_pas_de_tiret_avant_a_savoir():
    """Retour 12/11 (mobile) : la description « style privé » se termine
    déjà par une BAR. Le champ BAR vide inséré avant « À savoir »
    ajoutait un tiret + une ligne blanche de trop sur téléphone (carte
    Hubble 827). Il ne doit rester qu'un séparateur, celui du texte."""
    embed = dtr._embed_public({
        "categorie": "exoplanetes",
        "titre": "Paquet — 1 planète(s)",
        "donnees_brutes": {"planetes": [{"pl_name": "TOI-1 b"}]},
    })

    noms = [champ["name"] for champ in embed["fields"]]
    assert "💡 À savoir" in noms
    assert embed["description"].count(dtr.public_style.BAR) == 2


@pytest.mark.parametrize("categorie,titre,donnees", [
    ("lancements", "Electron | Demo",
     {"rocket": "Electron", "operator": "Rocket Lab"}),
    ("eclipses", "SOLAIRE PARTIELLE — 11/07/2029",
     {"type_eclipse": "SOLAIRE PARTIELLE", "nature": "solaire"}),
    ("aurores", "Éruption solaire terminée — classe M1.3", {"type": "flare"}),
    ("aurores", "Tempête Kp 8.2", {"type": "kp", "pic_kp": 8.2}),
    ("meteores", "Pluie de météores — Léonides", {"zhr": 15}),
    ("cometes", "Comète X", {"magnitude": 6.0, "distance_terre_ua": 1.0}),
    ("geocroiseurs", "2026 VG3", {"distance_ld": 0.64}),
    ("exoplanetes", "Paquet — 1 planète(s)", {"planetes": [{"pl_name": "TOI-1 b"}]}),
    ("cosmos_violent", "Nova", {"tel": 1}),
    ("missions", "Hubble — Actualité",
     {"blocs": [{"agence": "NASA", "resume": "Résumé."}]}),
    ("transits", "Transit de Mercure — 2032", {"planete": "Mercure"}),
])
def test_tous_les_embeds_publics_partagent_la_meme_charte(categorie, titre, donnees):
    """Charte 12/11 : chaque carte temps réel reprend la grammaire du privé
    (barre + bandeau SIGNAL) et se termine par un « 💡 À savoir ». Le
    narratif/accroche du privé est volontairement absent."""
    embed = dtr._embed_public({
        "categorie": categorie, "titre": titre, "donnees_brutes": donnees,
    })

    assert embed["description"].startswith(dtr.public_style.BAR)
    assert "SIGNAL" in embed["description"]
    noms = [c["name"] for c in embed["fields"]]
    if categorie == "missions":
        # Les cartes missions remplacent le fait générique par le contexte
        # factuel de la mission (retour 17/11).
        assert "💡 À savoir" not in noms
    else:
        assert "💡 À savoir" in noms


def test_audit_public_jamais_un_embed_nu():
    embed = dtr._embed_public({
        "categorie": "cosmos_violent", "titre": "X", "donnees_brutes": {},
    })
    assert embed["description"]


def test_une_description_json_ne_part_pas_brute_au_public():
    assert dtr._propre('["K2-62 b", "K2-105 c"]') == "K2-62 b · K2-105 c"


def test_eruption_classe_c6_2_reste_privee():
    """Payload réel du 07/11 (11:57 UTC) : la C6.2 ne doit jamais franchir
    le seuil public, même quand le titre de l'embed privé ne dit pas
    « classe C6.2 »."""
    classe = dtr._classe_eruption({
        "titre": "ÉRUPTION SOLAIRE (C6.2) DÉTECTÉE",
        "donnees_brutes": {"type": "flare"},
    })
    assert classe == "C6.2"


# ── Direction artistique publique (10/11/2026) ────────────────────

def test_toutes_les_cartes_publiques_ont_la_signature_radar():
    """Grammaire privée (12/11) : auteur de sous-catégorie, palette
    publique, footer Radar Celeste et vignette de catégorie même sans photo."""
    cas = [
        ("lancements", "Falcon 9 | USSF-627",
         {"rocket": "Falcon 9", "operator": "SpaceX"}),
        ("eclipses", "SOLAIRE PARTIELLE — 11/07/2029",
         {"type_eclipse": "SOLAIRE PARTIELLE"}),
        ("aurores", "Éruption solaire — classe M1.3", {"type": "flare"}),
        ("meteores", "Pluie de météores — Léonides", {"zhr": 15}),
        ("cometes", "Comète X", {"magnitude": 6.0}),
        ("geocroiseurs", "2026 VG3", {"distance_ld": 0.64}),
        ("exoplanetes", "Paquet — 1 planète(s)",
         {"planetes": [{"pl_name": "TOI-1 b"}]}),
        ("cosmos_violent", "Nova", {"tel": 1}),
        ("missions", "Hubble — Actualité",
         {"blocs": [{"agence": "NASA", "resume": "Résumé."}]}),
        ("transits", "Transit de Mercure — 2032", {"planete": "Mercure"}),
    ]
    for categorie, titre, donnees in cas:
        embed = dtr._embed_public({
            "categorie": categorie, "titre": titre, "donnees_brutes": donnees,
        })
        assert embed["author"]["name"]
        assert "SENTINELLE" not in _visible(embed["author"]["name"]).upper()
        assert embed["footer"]["text"].startswith("RADAR CELESTE")
        assert "SENTINELLE" not in _visible(
            json.dumps(embed, ensure_ascii=False)
        ).upper()
        assert isinstance(embed["color"], int)
        if categorie != "lancements":
            assert embed["thumbnail"]["url"] == dtr.public_style.avatar_public(categorie)


def test_les_cartes_publiques_utilisent_les_emojis_radar():
    """Les cartes ne doivent plus afficher les Twemoji de catégorie :
    l'auteur et le titre portent l'émoji personnalisé du serveur public."""
    embed = dtr._embed_public({
        "categorie": "lancements",
        "titre": "Falcon 9 | Demo",
        "donnees_brutes": {"rocket": "Falcon 9", "operator": "SpaceX"},
    })
    mention = config.EMOJIS_PUBLICS["lancements"]

    assert mention in embed["description"]
    # Discord ne rend pas les custom emojis dans l'auteur ni le titre :
    # les y laisser produirait un `<:radar_…>` littéral.
    assert "<:radar_" not in embed["author"]["name"]
    assert "<:radar_" not in embed["title"]


def test_envoi_temps_reel_utilise_le_pseudo_et_l_avatar_radar(public_actif):
    dtr._marquer(0)
    event_id = _event("eclipses", "Éclipse")
    _message(event_id)

    assert dtr.run_diffusion_temps_reel() == 1
    kwargs = public_actif.await_args.kwargs
    assert kwargs["username"] == "RADAR CELESTE"
    assert kwargs["avatar_url"] == dtr.public_style.PUBLIC_AVATAR


def test_une_ancienne_marque_dans_un_texte_public_est_remplacee():
    """Un titre ou un résumé hérité de « Sentinelle Spatiale » ne doit
    jamais réapparaître sur le serveur communautaire."""
    embed = dtr.public_style.public_embed(
        "missions",
        "La Sentinelle observe Hubble",
        description="Sentinelle Spatiale suit ce dossier.",
        fields=[{"name": "La Sentinelle", "value": "Sentinelle Spatiale"}],
    )
    dump = json.dumps(embed, ensure_ascii=False).upper()
    assert "SENTINELLE" not in dump
    assert "RADAR CELESTE" in dump


def test_chaque_categorie_a_des_photos_de_repli():
    """Demande 11/11 : une photo dans TOUS les messages publics.

    Chaque catégorie de la palette doit avoir au moins une vraie image
    NASA, et aucune URL ne doit être une page web (carré noir Discord).
    """
    for categorie in dtr.public_style.PALETTE:
        photos = dtr.public_style.PHOTOS_CATEGORIES.get(categorie)
        assert photos, f"aucune photo de repli pour {categorie}"
        assert len(photos) >= 2, f"une seule photo pour {categorie}"
        for url in photos:
            assert url.startswith("https://images-assets.nasa.gov/")
            assert url.lower().endswith((".jpg", ".jpeg", ".png"))


def test_le_choix_de_la_photo_est_aleatoire_et_evite_la_repetition(monkeypatch):
    """Demande 13/11 : les photos de repli doivent varier. Le tirage est
    aléatoire (pas un hash du titre) et exclut la photo précédente de la
    même catégorie pour ne pas répéter deux cartes d'affilée."""
    photos = dtr.public_style.PHOTOS_CATEGORIES["missions"]
    dtr.public_style._DERNIERE_PHOTO.pop("missions", None)
    monkeypatch.setattr(
        dtr.public_style.random, "choice", lambda options: options[0]
    )

    a = dtr.public_style.photo_categorie("missions")
    b = dtr.public_style.photo_categorie("missions")

    assert a == photos[0]
    assert b == photos[1]
    assert a != b
    dtr.public_style._DERNIERE_PHOTO.pop("missions", None)


def test_embed_public_sans_image_source_recoit_une_photo():
    """La carte #missions de la capture (CHIPS) n'avait AUCUN visuel :
    elle doit désormais porter une grande photo de repli."""
    embed = dtr._embed_public({
        "categorie": "missions",
        "titre": "CHIPS — Actualité",
        "donnees_brutes": {"blocs": [{"agence": "NASA", "resume": "…"}]},
    })

    assert embed["image"]["url"] in dtr.public_style.PHOTOS_CATEGORIES["missions"]


def test_le_digest_a_une_photo_et_l_anecdote_sans_image_n_en_a_pas():
    """Le récap garde sa photo de repli ; l'anecdote, non : depuis le
    16/11, une anecdote sans image associée ne doit rien afficher plutôt
    que de recevoir une photo générique sans rapport avec son sujet."""
    digest = dtr.public_style.digest_embed([], "1–7 novembre", "REC-1")
    anecdote = dtr.public_style.anecdote_embed(
        "Voyager", "Un texte.", 1, 10, "ANE-1"
    )

    assert digest["image"]["url"] in dtr.public_style.PHOTOS_CATEGORIES["recap"]
    assert "image" not in anecdote
    assert "thumbnail" not in anecdote


def test_anecdote_avec_image_associee_la_conserve():
    url = "https://exemple.test/voyager.jpg"
    anecdote = dtr.public_style.anecdote_embed(
        "Voyager", "Un texte.", 1, 10, "ANE-1", image_url=url
    )

    assert anecdote["image"] == {"url": url}


def test_ancien_rappel_meteores_ne_part_pas_sur_le_public(public_actif):
    """Un 1j météores encore en attente de copie après le déploiement ne
    doit jamais sortir : le public n'a désormais que l'annonce du matin."""
    dtr._marquer(0)
    event_id = _event("meteores", "Pluie de météores — Léonides", {
        "nom": "Léonides", "pic_utc": "2026-11-17T02:00:00+00:00",
    })
    _message(event_id, "1j", "meteores")

    assert dtr.run_diffusion_temps_reel() == 0
    public_actif.assert_not_awaited()


def test_carte_publique_annonce_du_matin_explicite_la_nuit_a_venir():
    """Demande 16/11 : le public reçoit la même annonce du matin que le
    privé, avec un titre et un texte qui disent clairement « CETTE NUIT »
    — et aucun bandeau « SIGNAL IMMINENT »."""
    embed = dtr._embed_public({
        "categorie": "meteores",
        "titre": "Pluie de météores — Taurides du Nord",
        "palier": "matin",
        "sous_categorie": "pluie_principale",
        "donnees_brutes": {
            "nom": "Taurides du Nord",
            "pic_utc": "2026-11-12T02:00:00+00:00",
            "zhr": 5,
            "phase_lune": "Premier croissant",
            "heure_optimale": "nuit du 11 au 12, 21h00 → 5h30",
            "parent": "Astéroïde 2004 TG10",
        },
    })

    assert embed["author"]["name"] == "☄️ Pluie majeure"
    assert embed["title"] == (
        "☄️ CETTE NUIT — PLUIE DE MÉTÉORES : TAURIDES DU NORD"
    )
    assert config.EMOJIS_PUBLICS["meteores"] in embed["description"]
    assert "🚨 SIGNAL IMMINENT" not in embed["description"]
    assert "**CETTE NUIT" in embed["description"]
    assert "nuit à venir" in embed["description"]
    assert "du 11 au 12 novembre" in embed["description"]
    assert "SIGNAL IMMINENT" not in embed["description"]
    assert "Levez les yeux" not in embed["description"]
    assert embed["color"] == 0xA78BFA
    noms = [c["name"] for c in embed["fields"]]
    assert "📅 Nuit du pic" in noms
    assert "💫 Météores/heure" in noms
    assert "☄️ Corps parent" in noms
