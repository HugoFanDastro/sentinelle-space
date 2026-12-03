"""
Sentinelle Spatiale · Tests module MISSIONS (4.3)
Extraction RSS, rattachement (titres réels), jalons, anti-doublon
guid, throttle, résumé Gemini optionnel.
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from sentinelle.core import database as db
from sentinelle.core.config import config
from sentinelle.core import rss_extract
from sentinelle.modules import diffusion_temps_reel as dtr

from sentinelle.modules.missions import missions_service as ms
from sentinelle.modules.missions import missions_catalogue


# ── Extraction RSS ───────────────────────────────────────────────

def test_extraire_titres_rss2():
    rss = """<rss><channel>
    <item><title>NASA's Europa Clipper Returns First Images</title>
    <guid>https://x/1</guid><pubDate>Mon, 28 Sep 2026 10:00:00 +0000</pubDate></item>
    <item><title><![CDATA[JUICE: Jupiter awaits]]></title>
    <guid>tag:esa,2026:2</guid><pubDate>Tue, 29 Sep 2026 08:00:00 +0000</pubDate></item>
    </channel></rss>"""
    items = ms._extraire_titres(rss)
    assert len(items) == 2
    assert items[0]["titre"] == "NASA's Europa Clipper Returns First Images"
    assert items[1]["titre"] == "JUICE: Jupiter awaits"  # CDATA géré
    assert items[0]["guid"] == "https://x/1"


def test_extraire_titres_atom():
    rss = """<feed>
    <entry><title>Successful Earth flyby improves Juice's course to Jupiter</title>
    <id>https://esa.int/1</id><updated>2026-09-28T10:00:00Z</updated></entry>
    </feed>"""
    items = ms._extraire_titres(rss)
    assert len(items) == 1
    assert "Juice" in items[0]["titre"]
    assert items[0]["guid"] == "https://esa.int/1"


def test_guid_vide_flux_nasa_ne_plante_pas():
    """26-28/10 : le flux NASA a publié « Perseverance Views Dust at
    Neretva Vallis » avec un <guid></guid> VIDE. group(1)="" est falsy,
    l'ancien `or` basculait sur group(2)=None et .strip() plantait :
    11 cycles missions plantés d'affilée (26/10 soir → 28/10 08h,
    journal #logs « missions ×11 ») + un plantage actus au 27/10 19h00.
    L'item doit rester extractible, le guid vide retombant sur le titre
    (comportement existant d'un item sans guid)."""
    rss = """<rss><channel>
    <item><title>NASA's Perseverance Views Dust at Neretva Vallis</title>
    <guid isPermaLink="false"></guid>
    <pubDate>Mon, 26 Oct 2026 12:00:00 +0000</pubDate></item>
    <item><title>Another NASA News Item</title>
    <guid>https://x/2</guid>
    <pubDate></pubDate><updated></updated></item>
    </channel></rss>"""
    items = ms._extraire_titres(rss)
    assert len(items) == 2
    assert items[0]["titre"] == "NASA's Perseverance Views Dust at Neretva Vallis"
    assert items[0]["guid"] == "NASA's Perseverance Views Dust at Neretva Vallis"
    assert items[1]["guid"] == "https://x/2"      # guid normal intact
    assert items[1]["date"] == ""                 # date vide gérée sans crash


# ── Rattachement (titres RÉELS des flux observés aujourd'hui) ────

def test_rattacher_titres_reels():
    # 09/10 : noms issus des PAGES OFFICIELLES (NASA A-Z, ESA navigator) —
    # « Juice »/« Webb » plutôt que les majuscules de l'ancienne liste.
    cas = [
        ("Successful Earth flyby improves Juice's course to Jupiter", "Juice"),
        ("Juice to fly past Earth for third gravity assist", "Juice"),
        ("NASA's Psyche mission scores photon seed", "Psyche"),
        ("Roman Space Telescope solar panel test", "Nancy Grace Roman Space Telescope"),
        ("Nancy Grace Roman team celebrates", "Nancy Grace Roman Space Telescope"),
        ("Hera asteroid mission update", "Hera"),
    ]
    for titre, attendu in cas:
        mission = ms.rattacher_mission(titre)
        assert mission is not None, f"raté : {titre}"
        assert mission["nom"] == attendu, f"{titre} → {mission['nom']} != {attendu}"


def test_rattacher_ignore_hors_missions():
    for titre in (
        "NASA, Boeing Share Update on Commercial Starliner Development Plans",
        "NASA Armstrong Celebrates 80 Years of Flight Innovation",
        "Artemis Accords Surpasses 75 Signatories",
        # faux positifs apparu AVEC le catalogue élargi (09/10) : mots
        # anglais courants qui contenaient des alias trop courts
        "Ice shelves shrink more rapidly than previously thought",
        "Next generation of telescopes takes shape",
        "Fast radio bursts detected in a new survey",
        "Core collapse in a nearby star puzzle",
        "Astronauts go through rigorous training on Earth",
        "Dawn of a new era in rocket reuse",
        "Polar vortex strengthens over Antarctica",
        "Solar wind gusts measured",
    ):
        assert ms.rattacher_mission(titre) is None, f"faux positif : {titre}"


def test_rattacher_frontieres_de_mot():
    """09/10 : le matching passe aux frontières de mot — alias très court
    (iss, ice, atom…) ne doit PAS coller à l'intérieur d'un mot."""
    assert ms.rattacher_mission("The satellite scores another first") is None
    assert ms.rattacher_mission("Iceberg tracked from Swiss glacier") is None
    assert ms.rattacher_mission("ISS crew completes spacewalk") is not None


def test_catalogue_couvretoutes_les_pages_officielles():
    """Demande 09/10 « littéralement toutes » : le catalogue embarque
    l'ordre de grandeur des pages NASA A-Z + ESA navigator (les entrées
    uniques, dédupliquées par nom) — pas juste la vieille sélection."""
    noms = missions_catalogue.missions_noms()
    assert len(noms) >= 350, f"catalogue trop court : {len(noms)}"
    # Chaque entrée est bien formée (consomme par rattacher_mission)
    for m in ms.MISSIONS:
        assert m["alias"] and m["nom"] and m["agence"]


# ── Jalons ───────────────────────────────────────────────────────

def test_detecter_jalons():
    assert ms.detecter_jalon("Europa Clipper lands on Europa") == "Atterrissage"
    assert ms.detecter_jalon("JUICE gravity assist flyby") == "Survol"
    assert ms.detecter_jalon("Hera arrives at Didymos") == "Arrivée / insertion orbitale"
    assert ms.detecter_jalon("End of mission for Juno") == "Fin de mission"
    assert ms.detecter_jalon("Routine science operations continue") is None


# ── Embed ────────────────────────────────────────────────────────

def test_embed_mission():
    news = {"titre": "JUICE Earth flyby success", "agence": "ESA", "guid": "g1", "date": ""}
    mission = {"nom": "JUICE", "agence": "ESA", "alias": []}
    d = ms.construire_embed(news, mission, "Survol", "Résumé FR stylé par l'IA.")
    assert "JUICE" in d["title"]
    valeurs = " ".join(f["value"] for f in d["fields"])
    assert "Résumé FR stylé" in valeurs  # le résumé est la "Nouveauté"
    assert "Réf. " in d["footer"]["text"]


# ── Cycle (RSS + BDD + Discord mockés) ───────────────────────────

def _rss_items(n=2) -> list[dict]:
    return [
        {"titre": f"JUICE update number {i}", "guid": f"guid-{i}",
         "date": "", "agence": "ESA"}
        for i in range(n)
    ]


def test_cycle_news_rattachees():
    with (
        patch.object(ms, "fetch_news", return_value=_rss_items(2)),
        patch.object(ms, "_etat_vus", return_value=set()),
        patch.object(ms, "resumer_fr", return_value="Résumé IA."),
        patch.object(ms, "resumer_blocs_fr", return_value=["Résumé IA.", "Résumé IA."]),
        patch.object(ms.db, "creer_event", return_value=1) as mock_creer,
        patch.object(ms.db, "enregistrer_message_discord"),
        patch.object(ms, "_sauver_vus") as mock_save,
        patch.object(ms.discord_sender, "send_embed", return_value="555") as mock_send,
    ):
        actions = ms.run_missions(dry_run=False)
    assert actions == 2
    # Regroupement 30/09 : 2 news de la MÊME mission = UN message
    assert mock_send.call_count == 1
    kwargs = mock_creer.call_args.kwargs
    assert kwargs["source"] == "rss"
    donnees = mock_save.call_args.args[0]
    assert "guid-0" in donnees and "guid-1" in donnees


def test_cycle_groupe_deux_news_mission_un_seul_message():
    """Retour 30/09 (flood) : 3 news BepiColombo = 3 messages d'affilée.
    Contrat nouveau : 1 seul embed groupé pour la mission."""
    news = [
        {"titre": f"BepiColombo bulletin {i}", "guid": f"bc-{i}", "date": "", "agence": "ESA"}
        for i in range(3)
    ]
    with (
        patch.object(ms, "fetch_news", return_value=news),
        patch.object(ms, "_etat_vus", return_value=set()),
        patch.object(ms, "resumer_fr", return_value="Résumé IA."),
        patch.object(ms, "resumer_blocs_fr", return_value=["Résumé IA."] * 3),
        patch.object(ms.db, "creer_event", return_value=1),
        patch.object(ms.db, "enregistrer_message_discord"),
        patch.object(ms, "_sauver_vus"),
        patch.object(ms.discord_sender, "send_embed", return_value="556") as mock_send,
    ):
        actions = ms.run_missions(dry_run=False)
    assert actions == 3          # 3 news traitées...
    assert mock_send.call_count == 1  # ...mais UN SEUL message
    payload = mock_send.call_args.args[1]
    assert "BEPICOLOMBO" in payload["title"]
    nouveaute = next(f["value"] for f in payload["fields"] if "Nouveauté" in f["name"])
    assert "1." in nouveaute and "3." in nouveaute
    assert "regroupées" in nouveaute


def test_cycle_doublon_inter_sources_une_seule_fois():
    """Retour récap 00h00 du 30/09 : la même news JUICE/BepiColombo est
    arrivée par DEUX flux (NASA + ESA) avec des guid ≠ → 2 events, 2
    messages, 2 lignes au récap. Contrat : titre identique (hors casse/
    espaces) = une seule publication, le premier guid gagne."""
    news = [
        {"titre": "JUICE: Jupiter awaits", "guid": "nasa/juice-1", "date": "", "agence": "NASA"},
        {"titre": "JUICE:   jupiter AWAITS ", "guid": "esa/juice-1", "date": "", "agence": "ESA"},
        {"titre": "BepiColombo arrive at Mercury", "guid": "nasa/bc-1", "date": "", "agence": "NASA"},
        {"titre": "BepiColombo arrive at Mercury", "guid": "esa/bc-1", "date": "", "agence": "ESA"},
        {"titre": "Psyche team celebrates milestone", "guid": "nasa/psy-1", "date": "", "agence": "NASA"},
    ]
    with (
        patch.object(ms, "fetch_news", return_value=news),
        patch.object(ms, "_etat_vus", return_value=set()),
        patch.object(ms, "resumer_fr", return_value="Résumé IA."),
        patch.object(ms.db, "creer_event", return_value=1),
        patch.object(ms.db, "enregistrer_message_discord"),
        patch.object(ms, "_sauver_vus") as mock_save,
        patch.object(ms.discord_sender, "send_embed", return_value="557") as mock_send,
    ):
        actions = ms.run_missions(dry_run=False)
    # 3 news uniques (les 2 doublons ESA écartés) — un message par mission
    assert actions == 3
    assert mock_send.call_count == 3
    guids = mock_save.call_args.args[0]
    assert "nasa/juice-1" in guids
    assert "esa/juice-1" in guids  # doublon écarté, marqué vu avec l'original
    assert "esa/bc-1" in guids


def test_cycle_doublons_pas_marques_si_envoi_echoue():
    """Échec Discord → RIEN marqué vu (original ET doublons) : le retry
    du prochain cycle doit retrouver tout le monde."""
    news = [
        {"titre": "JUICE: Jupiter awaits", "guid": "nasa/juice-1", "date": "", "agence": "NASA"},
        {"titre": "JUICE: Jupiter awaits", "guid": "esa/juice-1", "date": "", "agence": "ESA"},
    ]
    with (
        patch.object(ms, "fetch_news", return_value=news),
        patch.object(ms, "_etat_vus", return_value=set()),
        patch.object(ms, "resumer_fr", return_value="Résumé IA."),
        patch.object(ms.db, "creer_event", return_value=1),
        patch.object(ms.db, "enregistrer_message_discord"),
        patch.object(ms, "_sauver_vus") as mock_save,
        patch.object(ms.discord_sender, "send_embed", return_value=None),
    ):
        actions = ms.run_missions(dry_run=False)
    assert actions == 0
    mock_save.assert_not_called()  # rien marqué (pas même les originaux)


def test_empreinte_titre_normalise():
    assert ms._empreinte_titre("  JUICE:   Jupiter  AWAITS ") == "juice: jupiter awaits"
    assert ms._empreinte_titre("") == ""


def test_cycle_refs_uniques_entre_missions():
    """Retour 30/09 : toutes les news du jour partageaient MIS-…-ESA.
    Chaque message doit avoir sa propre référence (suffixe aléatoire)."""
    news = [
        {"titre": "JUICE status report", "guid": "j1", "date": "", "agence": "ESA"},
        {"titre": "Hera asteroid check", "guid": "h1", "date": "", "agence": "ESA"},
    ]
    with (
        patch.object(ms, "fetch_news", return_value=news),
        patch.object(ms, "_etat_vus", return_value=set()),
        patch.object(ms, "resumer_fr", return_value="Résumé IA."),
        patch.object(ms.db, "creer_event", return_value=1),
        patch.object(ms.db, "enregistrer_message_discord"),
        patch.object(ms, "_sauver_vus"),
        patch.object(ms.discord_sender, "send_embed", return_value="557") as mock_send,
    ):
        ms.run_missions(dry_run=False)
    refs = [
        c.args[1]["footer"]["text"] for c in mock_send.call_args_list
    ]
    assert len(refs) == 2
    assert refs[0] != refs[1]


def test_cycle_doublon_guid():
    with (
        patch.object(ms, "fetch_news", return_value=_rss_items(2)),
        patch.object(ms, "_etat_vus", return_value={"guid-0", "guid-1"}),
        patch.object(ms.db, "creer_event") as mock_creer,
        patch.object(ms.discord_sender, "send_embed") as mock_send,
    ):
        actions = ms.run_missions(dry_run=False)
    assert actions == 0
    mock_creer.assert_not_called()


def test_cycle_ne_republie_pas_le_meme_contenu_sous_un_autre_guid():
    """20/11 : NASA a republié le même collage des 49 forages de Curiosity
    sous deux URL et deux titres différents — event 860 le 17/11
    (« A Collage Showing 49 Drill Holes… ») puis event 916 le 20/11
    (« NASA's Curiosity Mars Rover Collects Samples »). Les GUID étant
    différents, le doublon est arrivé dans #missions. Une empreinte de
    contenu persistante doit reconnaître la seconde publication."""
    collage = {
        "titre": "A Collage Showing 49 Drill Holes Made by NASA’s Curiosity Mars Rover",
        "guid": "nasa/collage-49-forages",
        "date": "",
        "agence": "NASA",
        "description": (
            "This collage shows 49 drill holes captured by NASA’s Curiosity "
            "Mars rover as of November 2026. Each hole represents a sample "
            "collected from rocks on the Martian surface; Curiosity’s drill "
            "drops pulverized rock samples into instruments that analyze "
            "their composition."
        ),
    }
    samples = {
        "titre": "NASA's Curiosity Mars Rover Collects Samples",
        "guid": "nasa/curiosity-samples",
        "date": "",
        "agence": "NASA",
        "description": (
            "This Nov. 16 collage shows 49 drill holes captured by NASA’s "
            "Curiosity Mars rover as of November 2026. Each hole represents "
            "a sample collected from rocks on the Martian surface; "
            "Curiosity’s drill drops pulverized rock samples into instruments "
            "that analyze their composition."
        ),
    }
    with (
        patch.object(ms, "fetch_news", return_value=[collage]),
        patch.object(ms, "_etat_vus", return_value=set()),
        patch.object(ms, "_etat_annonces", return_value=[]),
        patch.object(ms, "resumer_fr", return_value="Résumé IA."),
        patch.object(ms.db, "creer_event", return_value=1),
        patch.object(ms.db, "enregistrer_message_discord"),
        patch.object(ms, "_sauver_vus") as mock_save,
        patch.object(ms.discord_sender, "send_embed", return_value="860") as mock_send,
    ):
        assert ms.run_missions(dry_run=False) == 1
    mock_send.assert_called_once()
    annonces = mock_save.call_args.args[1]
    assert len(annonces) == 1

    with (
        patch.object(ms, "fetch_news", return_value=[samples]),
        patch.object(ms, "_etat_vus", return_value={collage["guid"]}),
        patch.object(ms, "_etat_annonces", return_value=annonces),
        patch.object(ms, "resumer_fr", return_value="Résumé IA."),
        patch.object(ms.db, "creer_event") as mock_creer,
        patch.object(ms.discord_sender, "send_embed") as mock_send_2,
        patch.object(ms, "_sauver_vus") as mock_save_2,
    ):
        assert ms.run_missions(dry_run=False) == 0
    mock_creer.assert_not_called()
    mock_send_2.assert_not_called()
    assert samples["guid"] in mock_save_2.call_args.args[0]


def test_cycle_ne_republie_pas_un_titre_identique_sous_un_autre_guid():
    """29/10 → 18/11 : la même news « Ghostly Cat’s Head Nebula… » est
    revenue avec un GUID ESA différent. L'anti-doublon par titre ne vivait
    que dans le cycle courant ; il doit aussi couvrir les cycles suivants."""
    titre = "Ghostly Cat’s Head Nebula lurks within sight of Hubble and Webb"
    premiere = {
        "titre": titre,
        "guid": "nasa/cats-head",
        "date": "",
        "agence": "NASA",
        "description": "",
    }
    seconde = {
        "titre": titre,
        "guid": "esa/cats-head",
        "date": "",
        "agence": "ESA",
        "description": "",
    }
    with (
        patch.object(ms, "fetch_news", return_value=[premiere]),
        patch.object(ms, "_etat_vus", return_value=set()),
        patch.object(ms, "_etat_annonces", return_value=[]),
        patch.object(ms, "resumer_fr", return_value="Résumé IA."),
        patch.object(ms.db, "creer_event", return_value=1),
        patch.object(ms.db, "enregistrer_message_discord"),
        patch.object(ms, "_sauver_vus") as mock_save,
        patch.object(ms.discord_sender, "send_embed", return_value="1"),
    ):
        assert ms.run_missions(dry_run=False) == 1
    annonces = mock_save.call_args.args[1]

    with (
        patch.object(ms, "fetch_news", return_value=[seconde]),
        patch.object(ms, "_etat_vus", return_value={premiere["guid"]}),
        patch.object(ms, "_etat_annonces", return_value=annonces),
        patch.object(ms.db, "creer_event") as mock_creer,
        patch.object(ms.discord_sender, "send_embed") as mock_send,
        patch.object(ms, "_sauver_vus"),
    ):
        assert ms.run_missions(dry_run=False) == 0
    mock_creer.assert_not_called()
    mock_send.assert_not_called()


def test_etat_annonces_amorce_depuis_les_cartes_existantes(monkeypatch):
    """Après le déploiement du correctif, source_state ne contient encore
    que les GUIDs : sans amorçage depuis les cartes déjà en BDD, la première
    republication NASA passerait avant qu'une signature ne soit enregistrée.
    Le collage des 49 forages (event 860) doit être retrouvé."""
    event = {
        "date_creation": datetime.now(timezone.utc).isoformat(),
        "donnees_brutes": {
            "mission": "Curiosity",
            "blocs": [{
                "titre": "A Collage Showing 49 Drill Holes Made by NASA’s Curiosity Mars Rover",
                "guid": "nasa/collage-49-forages",
                "description": (
                    "This collage shows 49 drill holes captured by NASA’s "
                    "Curiosity Mars rover as of November 2026. Each hole "
                    "represents a sample collected from rocks on the Martian "
                    "surface; Curiosity’s drill drops pulverized rock samples "
                    "into instruments that analyze their composition."
                ),
            }],
        },
    }
    monkeypatch.setattr(
        ms.db, "charger_state",
        lambda module: {"donnees_etat": {"guids": ["nasa/collage-49-forages"]}},
    )
    monkeypatch.setattr(ms.db, "get_events_recents", lambda *a, **k: [event])
    annonces = ms._etat_annonces()
    assert len(annonces) == 1

    samples = {
        "titre": "NASA's Curiosity Mars Rover Collects Samples",
        "guid": "nasa/curiosity-samples",
        "description": (
            "This Nov. 16 collage shows 49 drill holes captured by NASA’s "
            "Curiosity Mars rover as of November 2026. Each hole represents "
            "a sample collected from rocks on the Martian surface; "
            "Curiosity’s drill drops pulverized rock samples into instruments "
            "that analyze their composition."
        ),
    }
    assert ms._deja_annonce(samples, {"nom": "Curiosity"}, annonces) == "contenu très proche"


def test_deux_apod_ne_sont_pas_des_doublons_malgre_le_gabarit_commun():
    """Les titres APOD partagent le même gabarit quotidien ; seuls la date
    et l'objet changent. L'anti-doublon de contenu ne doit pas les confondre."""
    mission = {"nom": "Webb"}
    annonces = [ms._signature_annonce({
        "titre": "APOD: 2026 November 16 – NGC 7129: Star Formation with Jets from Webb",
        "description": "",
    }, mission)]
    item = {
        "titre": "APOD: 2026 November 18 – An M-class Solar Flare",
        "description": "",
    }
    assert ms._deja_annonce(item, mission, annonces) is None


def test_deux_blogs_curiosity_distincts_ne_sont_pas_des_doublons():
    """20/11 : Curiosity publie un blog par semaine — « Sols 5056-5062:
    Charging Back Up! » (09/11) puis « Sols 5072-5076: The Return of the
    Polygons » (17/11). Même mission, même gabarit de titre, même
    vocabulaire martien (drilling, samples, Nazca, Mount Sharp) : le seuil
    de 55 % ne doit PAS les prendre pour un doublon, sinon le second blog
    serait avalé silencieusement. Les DEUX cartes doivent partir."""
    blog_5056 = {
        "titre": "Curiosity Blog, Sols 5056-5062: Charging Back Up!",
        "guid": (
            "https://science.nasa.gov/blog/"
            "curiosity-blog-sols-5056-5062-charging-back-up/"
        ),
        "date": "",
        "agence": "NASA",
        "description": (
            "Today’s plan covered 3 sols, 5060, 5061, and 5062, as we take "
            "a few recharging sols before getting back to our normal "
            "drilling activities. We are in the middle of a drilling "
            "campaign on our target called “Nazca.” We’ve already drilled "
            "the hole, characterized the tailings from the drill hole with "
            "ChemCam, and have now done several sample dropoffs, both to our "
            "SAM and CheMin instruments within the belly of the rover."
        ),
    }
    blog_5072 = {
        "titre": "Curiosity Blog, Sols 5072-5076: The Return of the Polygons",
        "guid": (
            "https://science.nasa.gov/blog/"
            "curiosity-blog-sols-5072-5076-the-return-of-the-polygons/"
        ),
        "date": "",
        "agence": "NASA",
        "description": (
            "Curiosity’s past several weeks have been very focused on "
            "drilling and analysis of the “Basque Lakes” and “Nazca” "
            "samples. We learned a lot from those drilled samples, but it’s "
            "time to hit the Martian road again and resume our climb up "
            "Mount Sharp. As we climb higher on Mount Sharp, we’ll continue "
            "to use many of our less resource intensive science instruments "
            "like APXS, ChemCam, MAHLI, and Mastcam to document the "
            "chemistry and textures of the rocks."
        ),
    }
    mission = {"nom": "Curiosity"}

    # Verrou du seuil : sur ces deux vrais blogs, la similarité mesurée
    # doit rester sous 55 % et _deja_annonce ne rien renvoyer.
    similarite = ms._similarite_mots(
        ms._mots_empreinte(f"{blog_5056['titre']} {blog_5056['description']}"),
        ms._mots_empreinte(f"{blog_5072['titre']} {blog_5072['description']}"),
    )
    assert similarite < ms.MISSIONS_ANTI_DOUBLON_JACCARD
    assert ms._deja_annonce(
        blog_5072, mission, [ms._signature_annonce(blog_5056, mission)]
    ) is None

    with (
        patch.object(ms, "fetch_news", return_value=[blog_5056]),
        patch.object(ms, "_etat_vus", return_value=set()),
        patch.object(ms, "_etat_annonces", return_value=[]),
        patch.object(ms, "retenter_resumes_manquants", return_value=0),
        patch.object(ms, "resumer_fr", return_value="Résumé du blog 5056."),
        patch.object(ms.db, "creer_event", return_value=1) as mock_creer,
        patch.object(ms.db, "enregistrer_message_discord"),
        patch.object(ms, "_sauver_vus") as mock_save,
        patch.object(ms.discord_sender, "send_embed", return_value="6056") as mock_send,
    ):
        assert ms.run_missions(dry_run=False) == 1
    mock_send.assert_called_once()
    annonces = mock_save.call_args.args[1]
    assert len(annonces) == 1
    assert mock_creer.call_args.kwargs["external_id"].endswith("charging-back-up/")

    with (
        patch.object(ms, "fetch_news", return_value=[blog_5072]),
        patch.object(ms, "_etat_vus", return_value={blog_5056["guid"]}),
        patch.object(ms, "_etat_annonces", return_value=annonces),
        patch.object(ms, "retenter_resumes_manquants", return_value=0),
        patch.object(ms, "resumer_fr", return_value="Résumé du blog 5072."),
        patch.object(ms.db, "creer_event", return_value=2) as mock_creer_2,
        patch.object(ms.db, "enregistrer_message_discord"),
        patch.object(ms, "_sauver_vus") as mock_save_2,
        patch.object(ms.discord_sender, "send_embed", return_value="6072") as mock_send_2,
    ):
        assert ms.run_missions(dry_run=False) == 1
    mock_send_2.assert_called_once()
    # C'est bien le SECOND blog qui part, pas une republication du premier.
    assert mock_creer_2.call_args.kwargs["external_id"].endswith(
        "the-return-of-the-polygons/"
    )
    valeurs = " ".join(f["value"] for f in mock_send_2.call_args.args[1]["fields"])
    assert "Résumé du blog 5072." in valeurs
    assert blog_5072["guid"] in mock_save_2.call_args.args[0]
    assert len(mock_save_2.call_args.args[1]) == 2  # les deux blogs signés


def test_cycle_hors_missions_ignore():
    news = [{"titre": "Boeing Starliner update", "guid": "g9", "date": "", "agence": "NASA"}]
    with (
        patch.object(ms, "fetch_news", return_value=news),
        patch.object(ms, "_etat_vus", return_value=set()),
        patch.object(ms.db, "creer_event") as mock_creer,
        patch.object(ms.discord_sender, "send_embed") as mock_send,
    ):
        actions = ms.run_missions(dry_run=False)
    assert actions == 0
    mock_creer.assert_not_called()


def test_cycle_throttle_5():
    """Anti-flood : max 5 MESSAGES (1 par mission) par cycle même si
    10 missions ont des news."""
    # 10 news de missions DIFFÉRENTES → 10 messages potentiels → throttle 5
    news = [
        {"titre": f"{m} status update today", "guid": f"gg-{m}", "date": "", "agence": "ESA"}
        for m in ("JUICE", "Hera", "ExoMars", "Solar Orbiter", "Psyche",
                  "Perseverance", "Curiosity", "Juno", "Lucy", "DART")
    ]
    with (
        patch.object(ms, "fetch_news", return_value=news),
        patch.object(ms, "_etat_vus", return_value=set()),
        patch.object(ms, "resumer_fr", return_value="Résumé IA."),
        patch.object(ms.db, "creer_event", return_value=1),
        patch.object(ms.db, "enregistrer_message_discord"),
        patch.object(ms, "_sauver_vus"),
        patch.object(ms.discord_sender, "send_embed", return_value="556") as mock_send,
    ):
        actions = ms.run_missions(dry_run=False)
    assert mock_send.call_count == ms.MAX_PAR_CYCLE == 5
    assert actions == 5  # 5 news envoyées, les 5 autres reportées au prochain cycle


def test_gemini_sature_titre_brut_affiche():
    """Le résumé optionnel : sans Gemini, le message part avec le titre RSS."""
    news = {"titre": "Psyche update", "agence": "NASA", "guid": "g2", "date": ""}
    mission = {"nom": "Psyche", "agence": "NASA", "alias": []}
    d = ms.construire_embed(news, mission, None, None)  # resume=None
    valeurs = " ".join(f["value"] for f in d["fields"])
    assert "Psyche update" in valeurs  # le titre original fait office de nouveauté


def test_gemini_sature_publie_extrait_rss_et_lien_source():
    """Retour 17/11 : Gemini 503/429 → la carte privée partait avec le
    titre anglais seul et un fait générique. Elle doit désormais porter
    l'extrait du communiqué et le lien de l'article source."""
    news = {
        "titre": "NASA's Perseverance Views Dust at Neretva Vallis",
        "agence": "NASA",
        "guid": "https://science.nasa.gov/blogs/neretva?a=1&#038;b=2",
        "date": "",
        "description": (
            "<p>Perseverance studied a patch of dust at Neretva Vallis.</p>"
            "<p>The rover used its Mastcam-Z instrument.</p>"
        ),
    }
    mission = {"nom": "Perseverance", "agence": "NASA", "alias": []}
    d = ms.construire_embed(news, mission, None, None)

    valeurs = " ".join(f["value"] for f in d["fields"])
    assert "**Extrait de la source (anglais) :**" in valeurs
    assert "Perseverance studied a patch of dust" in valeurs
    assert "<p>" not in valeurs
    assert "https://science.nasa.gov/blogs/neretva?a=1&b=2" in valeurs
    assert "Une sonde s'éloigne" not in d["description"]


def test_groupe_sans_gemini_utilise_les_extraits_et_liens():
    """Deux news de la même mission sans résumé Gemini : les deux extraits
    et les deux URL doivent remplacer les titres anglais dans l'embed groupé."""
    mission = {"nom": "JUICE", "agence": "ESA", "alias": []}
    blocs = [
        {
            "titre": "JUICE first bulletin",
            "agence": "ESA",
            "jalon": None,
            "resume": None,
            "description": "<p>First ESA communiqué about JUICE.</p>",
            "guid": "https://esa.int/one?a=1&#038;b=2",
        },
        {
            "titre": "JUICE second bulletin",
            "agence": "ESA",
            "jalon": None,
            "resume": None,
            "description": "Second ESA communiqué about JUICE.",
            "guid": "https://esa.int/two",
        },
    ]
    d = ms.construire_embed_groupe(mission, blocs)

    valeurs = " ".join(f["value"] for f in d["fields"])
    assert "First ESA communiqué" in valeurs
    assert "Second ESA communiqué" in valeurs
    assert "https://esa.int/one?a=1&b=2" in valeurs
    assert "https://esa.int/two" in valeurs
    assert "None" not in valeurs


def test_cycle_sans_traduction_reportee_puis_envoyee_au_cycle_suivant():
    """Retour 18/11 (carte Chandra de 00h12) : « pas de résumé anglais, tu
    renvoies plus tard, lorsque la trad est dispo ». Sans traduction FR,
    rien ne part et la news reste non marquée ; le cycle suivant, une fois
    Gemini revenu, publie la carte française."""
    news = [{
        "titre": "JUICE update with dust",
        "guid": "https://esa.int/juice-update",
        "date": "",
        "agence": "ESA",
        "description": "JUICE studied a patch of dust at Neretva Vallis.",
    }]
    with (
        patch.object(ms, "fetch_news", return_value=news),
        patch.object(ms, "_etat_vus", return_value=set()),
        patch.object(ms, "resumer_fr", side_effect=[None, "Résumé FR."]),
        patch.object(ms.db, "creer_event", return_value=1) as mock_creer,
        patch.object(ms.db, "enregistrer_message_discord"),
        patch.object(ms, "_sauver_vus") as mock_save,
        patch.object(ms.discord_sender, "send_embed", return_value="555") as mock_send,
    ):
        premier = ms.run_missions(dry_run=False)
        mock_send.assert_not_called()
        mock_creer.assert_not_called()
        mock_save.assert_not_called()
        assert premier == 0

        second = ms.run_missions(dry_run=False)

    assert second == 1
    payload = mock_send.call_args.args[1]
    valeurs = " ".join(f["value"] for f in payload["fields"])
    assert "Résumé FR." in valeurs
    assert "Extrait de la source" not in valeurs


def test_cycle_groupe_reportee_si_une_seule_traduction_manque():
    """Une carte groupée ne doit jamais mélanger français et anglais :
    si un bloc reste sans résumé, tout le groupe attend le cycle suivant."""
    news = [
        {"titre": "JUICE premier bulletin", "guid": "j-1", "date": "", "agence": "ESA"},
        {"titre": "JUICE second bulletin", "guid": "j-2", "date": "", "agence": "ESA"},
    ]
    with (
        patch.object(ms, "fetch_news", return_value=news),
        patch.object(ms, "_etat_vus", return_value=set()),
        patch.object(
            ms, "resumer_blocs_fr",
            side_effect=[["Résumé un.", None], ["Résumé un.", "Résumé deux."]],
        ),
        patch.object(ms.db, "creer_event", return_value=1),
        patch.object(ms.db, "enregistrer_message_discord"),
        patch.object(ms, "_sauver_vus"),
        patch.object(ms.discord_sender, "send_embed", return_value="555") as mock_send,
    ):
        ms.run_missions(dry_run=False)
        mock_send.assert_not_called()

        actions = ms.run_missions(dry_run=False)

    assert actions == 2
    assert mock_send.call_count == 1
    nouveaute = next(
        f["value"] for f in mock_send.call_args.args[1]["fields"]
        if "Nouveauté" in f["name"]
    )
    assert "Résumé un." in nouveaute and "Résumé deux." in nouveaute
    assert "Extrait de la source" not in nouveaute


def test_dry_run_rien_envoye():
    with (
        patch.object(ms, "fetch_news", return_value=_rss_items(3)),
        patch.object(ms, "_etat_vus", return_value=set()),
        patch.object(ms, "resumer_fr") as mock_res,
        patch.object(ms.db, "creer_event") as mock_creer,
        patch.object(ms, "_sauver_vus") as mock_save,
        patch.object(ms.discord_sender, "send_embed") as mock_send,
    ):
        actions = ms.run_missions(dry_run=True)
    assert actions == 3
    mock_creer.assert_not_called()
    mock_save.assert_not_called()
    mock_send.assert_not_called()
    mock_res.assert_not_called()  # pas d'appel Gemini en dry-run


# ── Grande image (retour 08/10 : « photos comme #lancements ») ───

def test_extraire_titres_avec_images_reelles_des_flux():
    """Constat réel 08/10 : PAS d'enclosure/media:* — NASA inline ses URLs
    d'images, ESA les met en src= du HTML des descriptions."""
    rss = """<rss><channel>
    <item><title>Curiosity looks back</title><guid>g1</guid>
      <description><![CDATA[<p><img src="https://assets.science.nasa.gov/jpg/photo.jpg"/></p>]]></description></item>
    <item><title>Hera final approach</title><guid>g2</guid>
      <description>Texte https://www.esa.int/var/esa/storage/images/hero.png suite</description></item>
    </channel></rss>"""
    items = ms._extraire_titres(rss)
    assert items[0]["image"].endswith("photo.jpg")
    assert items[1]["image"].endswith("hero.png")


def test_extraire_titres_sans_image():
    rss = "<rss><channel><item><title>X</title><guid>g</guid></item></channel></rss>"
    assert ms._extraire_titres(rss)[0]["image"] == ""


def test_recherche_image_news_de_la_mission_et_passe_au_builder():
    """Deux news JUICE dont une avec image → l'embed groupé porte l'URL;
    la news d'une AUTRE mission n'est pas mélangée."""
    news = [
        {"titre": "JUICE update A", "guid": "a", "date": "", "agence": "ESA",
         "image": "https://cdn/petite.jpg"},
        {"titre": "JUICE update B", "guid": "b", "date": "", "agence": "ESA",
         "image": "https://cdn/grande.jpg"},
        {"titre": "Psyche news", "guid": "c", "date": "", "agence": "NASA",
         "image": "https://cdn/psyche.jpg"},
    ]
    with (
        patch.object(ms, "fetch_news", return_value=news),
        patch.object(ms, "_etat_vus", return_value=set()),
        patch.object(ms, "resumer_fr", return_value="Résumé."),
        patch.object(ms, "resumer_blocs_fr", return_value=["Résumé.", "Résumé."]),
        patch.object(ms, "_meilleure_image_missions", return_value="https://cdn/grande.jpg") as mock_best,
        patch.object(ms.db, "creer_event", return_value=1),
        patch.object(ms.db, "enregistrer_message_discord"),
        patch.object(ms, "_sauver_vus"),
        patch.object(ms.discord_sender, "send_embed", return_value="555") as mock_send,
    ):
        ms.run_missions(dry_run=False)
    urls_recues = {call.args[1].get("image", {}).get("url") for call in mock_send.call_args_list}
    assert "https://cdn/grande.jpg" in urls_recues
    # Les 2 news JUICE regroupées → UN message portant l'image ;
    # Psyche fait son propre message (sans image de JUICE).
    assert mock_send.call_count == 2


def test_meilleure_image_missions_budget_et_repli():
    with patch.object(ms, "_dimensions_image", return_value=(2000, 1500)) as mock_dims:
        # 5 candidats → le sondage s'arrête dès la grande (> 700 px)
        res = ms._meilleure_image_missions([f"u{i}" for i in range(5)])
        assert res == "u0"
        assert mock_dims.call_count == 1
    with patch.object(ms, "_dimensions_image", return_value=None):
        # Toutes les sondages échouent → repli 1ʳᵉ URL
        assert ms._meilleure_image_missions(["a", "b"]) == "a"
    assert ms._meilleure_image_missions([]) == ""


# ── Description RSS et date future (retour 12/11, Voyager 1) ──────

def test_extraire_description_rss_et_date_future():
    """La carte du 10/11 disait « Voyager 1 franchit une journée-lumière »
    au présent, alors que le communiqué NASA annonce le 18 novembre. La
    description RSS porte la date : elle doit être extraite, pas perdue."""
    rss = """<rss><channel><item>
    <title>NASA Invites Media, Public to Join Voyager 1 One-Light Day Activities</title>
    <guid>https://x/voyager-1</guid>
    <pubDate>Tue, 10 Nov 2026 19:22:45 +0000</pubDate>
    <description><![CDATA[Launched nearly 50 years ago in 1977, NASA's Voyager 1
    on Wednesday, Nov. 18 will have traveled one light-day from Earth.]]></description>
    </item></channel></rss>"""
    item = ms._extraire_titres(rss)[0]
    assert "Nov. 18" in item["description"]
    assert "will have traveled" in item["description"]
    assert "<" not in item["description"]


def test_resume_mission_transmet_la_description_et_la_date():
    """Le résumeur doit recevoir l'extrait réel et la consigne futur/date ;
    sans ça il ne voit que le titre et invente le présent."""
    with patch(
        "sentinelle.modules.apod.translation_service.APODTranslationService"
    ) as mock_cls:
        mock_cls.return_value.translate_and_summarize.return_value = {
            "summary_fr": "Le 18 novembre, Voyager 1 franchira une journée-lumière."
        }
        resume = ms.resumer_fr(
            "NASA Invites Media, Public to Join Voyager 1 One-Light Day Activities",
            "Voyager 1 on Wednesday, Nov. 18 will have traveled one light-day from Earth.",
        )

    assert "18 novembre" in resume
    kwargs = mock_cls.return_value.translate_and_summarize.call_args.kwargs
    assert "Nov. 18" in kwargs["description"]
    assert "FUTUR" in kwargs["description"]
    assert kwargs["max_summary_words"] == 25


def test_cycle_transmet_la_description_au_resume():
    news = [{
        "titre": "NASA Invites Media, Public to Join Voyager 1 One-Light Day Activities",
        "guid": "voyager-1", "date": "", "agence": "NASA",
        "description": "Voyager 1 on Wednesday, Nov. 18 will have traveled one light-day from Earth.",
    }]
    with (
        patch.object(ms, "fetch_news", return_value=news),
        patch.object(ms, "_etat_vus", return_value=set()),
        patch.object(ms, "resumer_fr", return_value="Résumé.") as mock_resume,
        patch.object(ms.db, "creer_event", return_value=1),
        patch.object(ms.db, "enregistrer_message_discord"),
        patch.object(ms, "_sauver_vus"),
        patch.object(ms.discord_sender, "send_embed", return_value="555"),
    ):
        ms.run_missions(dry_run=False)

    assert "Nov. 18" in mock_resume.call_args.args[1]


def test_cycle_stocke_l_image_reelle_pour_le_public():
    """Retour 12/11 (Endeavour) : la carte publique affichait un rover
    martien pour une navette. L'image réelle du communiqué existait sur la
    carte privée mais n'était pas stockée dans donnees_brutes ; elle doit
    y survivre pour que le public la réutilise."""
    image = (
        "https://www.nasa.gov/wp-content/uploads/2023/03/"
        "690852main_ED12-0317-012_full.jpg"
    )
    news = [{
        "titre": "Space Shuttle — Actualité",
        "guid": "endeavour-1",
        "date": "",
        "agence": "NASA",
        "image": image,
        "description": "",
    }]
    with (
        patch.object(ms, "fetch_news", return_value=news),
        patch.object(ms, "_etat_vus", return_value=set()),
        patch.object(ms, "resumer_fr", return_value="Résumé."),
        patch.object(ms, "_meilleure_image_missions", return_value=image),
        patch.object(ms.db, "creer_event", return_value=1) as mock_creer,
        patch.object(ms.db, "enregistrer_message_discord"),
        patch.object(ms, "_sauver_vus"),
        patch.object(ms.discord_sender, "send_embed", return_value="555"),
    ):
        ms.run_missions(dry_run=False)

    donnees = mock_creer.call_args.kwargs["donnees_brutes"]
    assert donnees["image"] == image

# ── Nettoyage/canonicalisation partagés (idées 2 et 9 du 17/11) ──

def test_extrait_et_lien_partages_nettoient_le_rss():
    """Le privé et le public importent le MÊME helper : bruit de navigation,
    HTML, entités et paramètres de tracking ne doivent plus diverger."""
    description = (
        "<p>APOD Science APOD: NASA's Perseverance Views Dust</p>"
        "<p>Le rover a étudié la poussière à Neretva Vallis.</p>"
    )
    titre = "NASA's Perseverance Views Dust"
    extrait = rss_extract.extraire_extrait(description, titre)

    assert extrait.startswith("Le rover a étudié")
    assert "<p>" not in extrait
    assert "APOD Science" not in extrait

    lien = rss_extract.lien_source(
        "https://science.nasa.gov/blogs/neretva?a=1&amp;b=2&utm_source=rss#top"
    )
    assert lien == "https://science.nasa.gov/blogs/neretva?a=1&b=2"
    assert rss_extract.lien_source("NASA's Perseverance Views Dust") is None


def test_batch_resume_une_seule_requete_pour_plusieurs_blocs():
    blocs = [
        {"titre": "JUICE un", "description": "Premier communiqué."},
        {"titre": "JUICE deux", "description": "Deuxième communiqué."},
    ]
    with patch(
        "sentinelle.modules.apod.translation_service.APODTranslationService"
    ) as mock_cls:
        mock_cls.return_value.translate_and_summarize_batch.return_value = [
            "Résumé un.",
            "Résumé deux.",
        ]
        resultat = ms.resumer_blocs_fr(blocs, {"nom": "Juice"})

    assert resultat == ["Résumé un.", "Résumé deux."]
    assert mock_cls.return_value.translate_and_summarize_batch.call_count == 1
    transmis = mock_cls.return_value.translate_and_summarize_batch.call_args.args[0]
    assert [bloc["titre"] for bloc in transmis] == ["JUICE un", "JUICE deux"]


def test_parite_prive_public_extrait_et_lien(monkeypatch):
    """Idée 8 : les deux cartes doivent montrer le même extrait et la même
    URL canonique pour la même news, sans « À savoir » générique côté public."""
    news = {
        "titre": "JUICE: Jupiter awaits",
        "agence": "ESA",
        "guid": "https://esa.int/juice?a=1&amp;utm_campaign=x",
        "date": "",
        "description": "<p>JUICE a effectué un survol de la Terre.</p>",
    }
    mission = {"nom": "Juice", "agence": "ESA", "alias": []}
    prive = ms.construire_embed(news, mission, "Survol", None)
    public = dtr._embed_public(
        {
            "categorie": "missions",
            "titre": "Juice — Actualité",
            "donnees_brutes": {
                "mission": "Juice",
                "blocs": [{
                    "titre": news["titre"],
                    "agence": "ESA",
                    "description": news["description"],
                    "guid": news["guid"],
                    "jalon": "Survol",
                    "resume": None,
                }],
            },
        }
    )

    textes_prives = " ".join(f["value"] for f in prive["fields"])
    assert "JUICE a effectué un survol" in textes_prives
    assert "https://esa.int/juice?a=1" in textes_prives
    assert "utm_campaign" not in textes_prives
    assert "🌍 Contexte mission" in [f["name"] for f in prive["fields"]]

    textes_publics = public["description"] + " " + " ".join(
        f["value"] for f in public["fields"]
    )
    assert "JUICE a effectué un survol" in textes_publics
    assert "https://esa.int/juice?a=1" in textes_publics
    assert "utm_campaign" not in textes_publics
    noms = [f["name"] for f in public["fields"]]
    assert "🌍 Mission" in noms
    assert "🎯 Jalon" in noms
    assert "💡 À savoir" not in noms


def _event_mission_anglaise(external_id: str, **donnees_sup) -> int:
    """Event mission dont l'unique bloc n'a pas de résumé FR."""
    return db.creer_event(
        categorie="missions",
        titre="Juice — Actualité",
        description="desc",
        date_evenement="2026-12-01T12:00:00+00:00",
        statut="prevu",
        source="test",
        external_id=external_id,
        donnees_brutes={
            "mission": "Juice",
            "jalon": "Survol",
            "blocs": [{
                "titre": "JUICE update",
                "agence": "ESA",
                "resume": None,
                "description": "JUICE a effectué un survol.",
                "guid": "https://esa.int/juice",
                "jalon": "Survol",
            }],
            **donnees_sup,
        },
    )


def test_rattrapage_retire_la_carte_anglaise_privee_et_publique(monkeypatch):
    """Retour 18/11 (carte Chandra de 00h12) : une carte anglaise déjà
    publiée doit DISPARAÎTRE (privé + miroir public), pas être éditée en
    place ; la news reste marquée à republier tant que Gemini manque."""
    monkeypatch.setattr(
        config, "get_webhook_public", lambda salon: "https://discord.com/api/webhooks/2/pub"
    )
    event_id = _event_mission_anglaise("test-retrait-anglais")
    db.enregistrer_message_discord(event_id, "news", "priv-874", "missions")
    db.enregistrer_message_discord(event_id, "news", "pub-874", "public:missions")
    delete = AsyncMock(return_value=True)

    with (
        patch.object(ms, "resumer_fr", return_value=None),
        patch.object(ms.discord_sender, "delete_embed", new=delete),
        patch.object(ms.discord_sender, "send_embed") as send,
    ):
        republiees = ms.retenter_resumes_manquants()

    assert republiees == 0
    send.assert_not_called()
    assert delete.await_count == 2
    assert delete.call_args_list[0].args[1] == "priv-874"
    assert delete.call_args_list[0].kwargs["webhook_url_override"] is None
    assert delete.call_args_list[1].args[1] == "pub-874"
    assert delete.call_args_list[1].kwargs["webhook_url_override"].endswith("/2/pub")
    assert db.get_messages_par_event(event_id) == []

    donnees = db.get_event(event_id)["donnees_brutes"]
    assert donnees["a_republier"] is True
    assert donnees["resume_retry"]["tentatives"] == 1


def test_rattrapage_republie_en_francais_quand_la_traduction_revient(monkeypatch):
    """La news retirée doit être renvoyée EN FRANÇAIS par un cycle
    ultérieur, sans repasser par une édition de la carte anglaise."""
    event_id = _event_mission_anglaise("test-republication", a_republier=True)
    send = AsyncMock(return_value="new-874")

    with (
        patch.object(ms, "resumer_fr", return_value="Résumé français revenu."),
        patch.object(ms.discord_sender, "send_embed", new=send),
        patch.object(ms.discord_sender, "edit_embed") as edit,
    ):
        republiees = ms.retenter_resumes_manquants()

    assert republiees == 1
    edit.assert_not_awaited()
    assert send.await_count == 1
    payload = send.call_args.args[1]
    valeurs = " ".join(f["value"] for f in payload["fields"])
    assert "Résumé français revenu." in valeurs
    assert "Extrait de la source" not in valeurs

    traces = db.get_messages_par_event(event_id)
    assert [t["message_id_discord"] for t in traces] == ["new-874"]
    assert traces[0]["webhook_utilise"] == "missions"
    donnees = db.get_event(event_id)["donnees_brutes"]
    assert "a_republier" not in donnees
    assert donnees["blocs"][0]["resume"] == "Résumé français revenu."


def test_rattrapage_reessaie_le_retrait_echoue_sans_doublon(monkeypatch):
    """Un retrait public en échec est rejoué au cycle suivant, sans
    retenter les messages déjà supprimés ni republier par-dessus."""
    monkeypatch.setattr(
        config, "get_webhook_public", lambda salon: "https://discord.com/api/webhooks/2/pub"
    )
    event_id = _event_mission_anglaise("test-retrait-partiel")
    db.enregistrer_message_discord(event_id, "news", "priv-partiel", "missions")
    db.enregistrer_message_discord(event_id, "news", "pub-partiel", "public:missions")
    delete = AsyncMock(side_effect=[True, False, True])

    with (
        patch.object(ms, "resumer_fr", return_value=None),
        patch.object(ms.discord_sender, "delete_embed", new=delete),
        patch.object(ms.discord_sender, "send_embed") as send,
    ):
        assert ms.retenter_resumes_manquants() == 0
        send.assert_not_called()
        restants = db.get_messages_par_event(event_id)
        assert [t["message_id_discord"] for t in restants] == ["pub-partiel"]
        assert db.get_event(event_id)["donnees_brutes"]["a_republier"] is True

        # Cycle suivant : seul le miroir public restant est retiré.
        assert ms.retenter_resumes_manquants() == 0

    assert delete.await_count == 3
    assert delete.call_args_list[2].args[1] == "pub-partiel"
    send.assert_not_called()
    assert db.get_messages_par_event(event_id) == []
    donnees = db.get_event(event_id)["donnees_brutes"]
    assert donnees["a_republier"] is True
    assert donnees["resume_retry"]["tentatives"] == 1


def test_cycle_logue_les_compteurs_de_repli(caplog):
    """Idée 7 : un cycle doit laisser une trace chiffrée du repli et des
    liens manquants, pour diagnostiquer une panne Gemini sans relire le code."""
    news = [{
        "titre": "JUICE update sans lien",
        "guid": "titre-sans-url",
        "date": "",
        "agence": "ESA",
        "description": "JUICE a effectué un survol.",
    }]
    caplog.set_level("INFO", logger=ms.logger.name)
    with (
        patch.object(ms, "fetch_news", return_value=news),
        patch.object(ms, "_etat_vus", return_value=set()),
        patch.object(ms, "resumer_fr", return_value=None),
        patch.object(ms.db, "creer_event", return_value=1),
        patch.object(ms.db, "enregistrer_message_discord"),
        patch.object(ms, "_sauver_vus"),
        patch.object(ms.discord_sender, "send_embed", return_value="555"),
    ):
        ms.run_missions(dry_run=False)

    assert "bilan cycle" in caplog.text
    assert "1 repli(s) RSS" in caplog.text
    assert "1 lien(s) manquant(s)" in caplog.text
    assert "1 carte(s) reportée(s) faute de traduction FR" in caplog.text
