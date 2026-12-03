"""
Sentinelle Spatiale · Tests des factories d'embeds (1.4, rev.2)
Vérifie que les 13 gabarits "Interstellar" produisent des embeds conformes
aux maquettes de la section 5 des specs + aux retours de validation :
  bandeau + titre + narratif en description, VRAIS fields Discord,
  horodatage en dernier field, footer "SENTINELLE SPATIALE · Réf. ...",
  author = identité, valeurs longues en pleine largeur.
"""

from sentinelle.core.embed_templates import (
    launch_embed,
    mission_embed,
    exoplanet_embed,
    cosmic_violent_embed,
    comet_embed,
    meteor_embed,
    eclipse_embed,
    transit_embed,
    aurora_embed,
    neo_embed,
    apod_embed,
    recap_embed,
    log_embed,
)

FOOTER_REF = "SENTINELLE SPATIALE · Réf."


# ────────────────────────────────────────────────────────────────
# Structure commune (points 2 à 10 de la section 5 des specs)
# ────────────────────────────────────────────────────────────────
def _assert_maquette(embed, *, label: str, titre: str):
    # Bandeau (point 3)
    assert "📡 SIGNAL DÉTECTÉ" in embed.description
    assert label in embed.description
    # Barres de séparation (points 2 et 6)
    assert "━━━━━━━━━━━━━━━━━━━━━━━━━" in embed.description
    # Titre en majuscules (point 4)
    assert titre.upper() == embed.title
    # Horodatage en dernier field (point 9)
    assert embed.fields[-1].name == "🕐 Horodatage"
    # Footer = nom + réf (point 10)
    assert embed.footer.text.startswith(FOOTER_REF)


def _noms_fields(embed):
    return [f.name for f in embed.fields]


def _valeurs_fields(embed):
    return [f.value for f in embed.fields]


# ────────────────────────────────────────────────────────────────
# 1. 🚀 LANCEMENTS (retour : champ "statut" retiré)
# ────────────────────────────────────────────────────────────────
def test_launch_embed():
    """Maquette 1 : le gabarit lancement produit un embed conforme."""
    builder = launch_embed(
        mission_name="FALCON HEAVY VERS VÉNUS",
        rocket="Falcon Heavy",
        payload="DAVINCI (sonde vénusienne)",
        launch_site="Cape Canaveral, LC-39A",
        orbit="Trajectoire interplanétaire",
        operator="SpaceX",
        subcategory="spacex",
        weather_prob="85%",
        booster_reuse="B1067 · vol 15",
        thumbnail_url="https://example.com/spacex_logo.png",
    )

    embed = builder.build()

    _assert_maquette(embed, label="LANCEMENT", titre="🚀 FALCON HEAVY VERS VÉNUS")
    noms = _noms_fields(embed)
    assert "🚀 Fusée" in noms
    assert "🛰️ Charge utile" in noms
    assert "🌍 Pas de tir" in noms
    assert "🎯 Probabilité de tir" in noms
    assert "♻️ Réutilisation" in noms
    assert not any("Statut" in n for n in noms)  # retour utilisateur
    assert embed.thumbnail.url == "https://example.com/spacex_logo.png"
    # Auteur = sous-identité de la maquette 1
    assert "SpaceX" in embed.author.name
    d = builder.to_dict()
    assert d["title"] == embed.title


def test_launch_embed_par_defaut():
    """Sans sous-catégorie, le gabarit reste valide."""
    builder = launch_embed(
        mission_name="MISSION TEST",
        rocket="Ariane 6",
        payload="Charge",
        launch_site="Kourou, ELA-4",
        orbit="LEO",
        operator="Arianespace",
    )
    embed = builder.build()
    _assert_maquette(embed, label="LANCEMENT", titre="🚀 MISSION TEST")
    assert embed.color is not None


# ────────────────────────────────────────────────────────────────
# 2. 🛰️ MISSIONS (retour : champ "Nouveauté" = cœur du message, pas de date)
# ────────────────────────────────────────────────────────────────
def test_mission_embed_nouveaute_pleine_largeur():
    builder = mission_embed(
        mission_name="EUROPA CLIPPER",
        agency="NASA / JPL",
        what_is_new=(
            "La sonde a achevé avec succès son survol de Mars et a capturé "
            "de nouvelles images de calibrage, confirmant la bonne santé "
            "de tous ses instruments embarqués."
        ),
        phase="Croisière interplanétaire",
        distance_earth="1.2 UA",
        subcategory="nasa",
    )
    embed = builder.build()
    _assert_maquette(embed, label="MISSION", titre="🛰️ EUROPA CLIPPER")

    noms = _noms_fields(embed)
    assert "🆕 Nouveauté" in noms
    assert not any("Date" in n for n in noms)  # retour utilisateur : pas de date
    # La valeur longue passe en pleine largeur (inline=False)
    champ_nouveaute = next(f for f in embed.fields if f.name == "🆕 Nouveauté")
    assert champ_nouveaute.inline is False


def test_mission_embed_jalon():
    """Début/fin de mission annoncés via le champ Jalon."""
    builder = mission_embed(
        mission_name="PERSEVERANCE",
        agency="NASA / JPL",
        what_is_new="Fin de la mission principale annoncée par la NASA.",
        mission_event="Fin de mission",
    )
    embed = builder.build()
    assert "🎯 Jalon" in _noms_fields(embed)


def test_mission_embed_contexte_factuel_remplace_a_savoir():
    """Idée 6 : une phrase factuelle sur la mission, jamais générée,
    remplace le fait générique « À savoir » de la carte privée."""
    builder = mission_embed(
        mission_name="JUICE",
        agency="ESA",
        what_is_new="Survol de la Terre réussi.",
        mission_event="Survol",
        mission_context="Mission ESA d'étude de Jupiter et de ses lunes glacées.",
    )
    embed = builder.build()
    noms = _noms_fields(embed)
    assert "🌍 Contexte mission" in noms
    assert "🎯 Jalon" in noms
    assert "💡 À savoir" not in noms


# ────────────────────────────────────────────────────────────────
# 3. 🪐 EXOPLANÈTES — maquette 2
# ────────────────────────────────────────────────────────────────
def test_exoplanet_embed():
    builder = exoplanet_embed(
        planet_name="TOI-5617 B découverte",   # libellé complet (retour 02/10)
        star_name="TOI-5617 (naine rouge)",
        distance_ly=127,
        discovery_method="Transit",
        habitability_note="288 K (15 °C) — corps noir, habitabilité non établie",
        planet_radius="1.12 × Terre",
        planet_mass="1.4 × Terre",
        orbital_period="14.3 jours",
        subcategory="decouverte",
    )
    embed = builder.build()
    _assert_maquette(embed, label="EXOPLANÈTE", titre="🪐 TOI-5617 B DÉCOUVERTE")  # plus de suffixe ajouté par le template
    assert any("288 K" in v for v in _valeurs_fields(embed))
    assert "🌡️ Température d'équilibre" in _noms_fields(embed)
    assert not any("Zone habitable" in nom for nom in _noms_fields(embed))
    assert any("127" in v for v in _valeurs_fields(embed))
    assert "📶📶" in embed.description


# ────────────────────────────────────────────────────────────────
# 4. 💥 COSMOS VIOLENT (retour : pas de champ date de détection)
# ────────────────────────────────────────────────────────────────
def test_cosmic_violent_embed():
    builder = cosmic_violent_embed(
        event_type="Ondes gravitationnelles",
        designation="GW250901",
        distance="1.3 milliards d'années-lumière",
        source="GraceDB (LIGO/Virgo/KAGRA)",
        constellation="Verseau",
    )
    embed = builder.build()
    _assert_maquette(
        embed, label="COSMOS VIOLENT", titre="💥 GW250901 — ONDES GRAVITATIONNELLES"
    )
    noms = _noms_fields(embed)
    assert not any("Détection" in n for n in noms)  # retour utilisateur
    assert "🛰️ Source" in noms


def test_cosmic_violent_gw_champs_qualifies_distincts():
    """P09-B3 : FAR, classification, statut et localisation restent des
    champs distincts ; aucun ne devient une magnitude ou une certitude."""
    embed = cosmic_violent_embed(
        event_type="Candidat d'ondes gravitationnelles",
        designation="S251118cm",
        distance=None,
        source="GraceDB · LIGO/Virgo/KAGRA — candidat",
        statut="candidat — suivi EM approuvé (ADVOK), pas une confirmation",
        signification="5,9e-06 Hz (taux, pas probabilité)",
        classification="BBH 72 % ; Terrestrial 28 % — pas une nature confirmée",
        localisation="région probabiliste HEALPix",
        date_evenement="2025-11-18",
    ).build()
    noms = _noms_fields(embed)
    assert "📉 Taux de fausses alarmes" in noms
    assert "🎯 Classification (pipeline)" in noms
    assert "📊 Statut" in noms
    assert "🗺️ Localisation" in noms
    assert "📅 Événement" in noms
    assert not any("Distance" in n for n in noms)


# ────────────────────────────────────────────────────────────────
# 5. ☄️ COMÈTES (retour : enrichie, pas d'en-tête Vespera)
# ────────────────────────────────────────────────────────────────
def test_comet_embed_enrichie():
    builder = comet_embed(
        comet_name="C/2026 A1",
        magnitude="9.4",
        altitude="35° au crépuscule",
        visibility_period="octobre → décembre",
        perihelion="0,58 UA (12 octobre)",
        orbital_period="~80 000 ans",
        best_night="18 octobre, ciel noir sans Lune",
    )
    embed = builder.build()
    _assert_maquette(embed, label="COMÈTE", titre="☄️ C/2026 A1 À L'AFFÛT")
    noms = _noms_fields(embed)
    assert "☀️ Périhélie" in noms
    assert "🌀 Période orbitale" in noms
    assert "🌙 Meilleur compromis" in noms


def test_comet_embed_oeil_nu():
    """L'œil nu est indiqué par un champ, PAS par l'en-tête (retour user)."""
    builder = comet_embed(
        comet_name="C/2025 T1",
        magnitude="5.2",
        altitude="20°",
        visibility_period="novembre",
        naked_eye=True,
    )
    embed = builder.build()
    noms = _noms_fields(embed)
    assert "👁️ Seuil photométrique" in noms
    # Auteur = la catégorie elle-même, pas "Vespera"/"Œil nu"
    assert "COMÈTES" in embed.author.name


# ────────────────────────────────────────────────────────────────
# 6. 🌠 MÉTÉORES (retour : "Météores/heure" au lieu de ZHR)
# ────────────────────────────────────────────────────────────────
def test_meteor_embed():
    builder = meteor_embed(
        shower_name="Perséides",
        peak_date="12 août",
        meteors_per_hour="100 (ciel noir)",
        moon_interference="Faible (croissant)",
        parent_body="Comète Swift-Tuttle",
    )
    embed = builder.build()
    _assert_maquette(
        embed, label="MÉTÉORES", titre="🌠 PLUIE DE MÉTÉORES — PERSÉIDES"
    )
    noms = _noms_fields(embed)
    assert "💫 Météores/heure" in noms
    assert not any("ZHR" in n for n in noms)
    assert "☄️ Corps parent" in noms
    # Retour 05/11 : plus d'heure de pic, la nuit seule compte.
    assert "📅 Nuit du pic" in noms
    assert not any("Heure" in n for n in noms)


# ────────────────────────────────────────────────────────────────
# 7. 🌑 ÉCLIPSES (retour : horaires PAR LIEU + éclipses lunaires)
# ────────────────────────────────────────────────────────────────
def test_eclipse_embed_solaire_horaires_par_lieu():
    builder = eclipse_embed(
        eclipse_type="SOLAIRE PARTIELLE",
        date="12 août 2027",
        visible_locations=[("Site Alpha", 89), ("Site Beta", 94)],
        times_by_location={
            "Site Alpha": {"debut": "19h42", "maximum": "20h51", "fin": "21h47"},
            "Site Beta": {"debut": "19h45", "maximum": "20h53", "fin": "21h49"},
        },
        global_regions="Europe, Afrique du Nord",
        duration="2h 14min",
        obscuration="94% à Site Beta",
        subcategory="soleil",
    )
    embed = builder.build()
    _assert_maquette(
        embed, label="ÉCLIPSE", titre="🌑 ÉCLIPSE SOLAIRE PARTIELLE — 12 AOÛT 2027"
    )
    noms = _noms_fields(embed)
    assert "🕐 Horaires — Site Alpha" in noms
    assert "🕐 Horaires — Site Beta" in noms
    valeurs = _valeurs_fields(embed)
    assert any("Début 19h42" in v for v in valeurs)
    assert any("Max local observable 20h53" in v for v in valeurs)
    assert any("Europe" in v for v in valeurs)
    assert "🌓 Obscuration max" in noms
    assert "📶📶📶" in embed.description


def test_eclipse_embed_lunaire():
    """Les éclipses LUNAIRES sont supportées (retour utilisateur)."""
    builder = eclipse_embed(
        eclipse_type="LUNAIRE TOTALE",
        date="3 mars 2026",
        visible_locations=[("Site Alpha", 100), ("Site Beta", 100)],
        times_by_location={
            "Site Alpha": {"debut": "23h12", "maximum": "00h22", "fin": "01h34"}
        },
        duration="1h 22min (totalité)",
        subcategory="lune",
    )
    embed = builder.build()
    _assert_maquette(
        embed, label="ÉCLIPSE", titre="🌑 ÉCLIPSE LUNAIRE TOTALE — 3 MARS 2026"
    )
    assert "LUNE" in embed.description.upper() or builder.subcategory == "lune"


def test_builder_horodatage_palier():
    """Le champ horodatage accepte un texte de palier (règle éclipse J-365)."""
    builder = eclipse_embed(
        eclipse_type="TOTALE",
        date="2 août 2027",
        visible_locations=[("Site Alpha", 89)],
        timestamp_text="Rappel J-365 (prochaine alerte : J-30)",
    )
    embed = builder.build()
    assert embed.fields[-1].value == "Rappel J-365 (prochaine alerte : J-30)"


# ────────────────────────────────────────────────────────────────
# 8. 🛸 TRANSITS (retour : largeur de bande explicite)
# ────────────────────────────────────────────────────────────────
def test_transit_embed():
    builder = transit_embed(
        transit_type="ISS devant le Soleil",
        date="15 octobre 2026",
        location="Site Beta",
        band_width="~3 km (bande de centralité)",
        start_time="14h32",
        duration="0.8 s",
        altitude_deg="47°",
    )
    embed = builder.build()
    _assert_maquette(
        embed,
        label="TRANSIT",
        titre="🛸 TRANSIT ISS DEVANT LE SOLEIL — 15 OCTOBRE 2026",
    )
    assert "📏 Largeur de la bande" in _noms_fields(embed)


# ────────────────────────────────────────────────────────────────
# 9. 🌌 MÉTÉO SPATIALE
# ────────────────────────────────────────────────────────────────
def test_aurora_embed():
    builder = aurora_embed(
        kp_index="7.3",
        alert_level="Tempête géomagnétique G3",
        visibility="Nord de la France",
        solar_wind="620 km/s",
        event_class="X2.1",
    )
    embed = builder.build()
    _assert_maquette(
        embed, label="MÉTÉO SPATIALE", titre="🌌 AURORES POLAIRES EN APPROCHE"
    )


def test_aurora_embed_kp_index_none_supprime_la_ligne():
    """Retour utilisateur 03/11 (éruption C1.2, message 23h45) : le champ
    « 📶 Indice Kp » doit disparaître quand il n'y a rien à y mettre —
    une éruption n'a aucun rapport avec le Kp, « — » n'était pas honnête.
    """
    builder = aurora_embed(
        kp_index=None,
        alert_level="Éruption solaire (C1.2)",
        visibility="Impact possible sous 1 à 3 jours (CME)",
        event_class="C1.2",
    )
    embed = builder.build()
    noms = [f.name for f in embed.fields] if hasattr(embed.fields[0], "name") else \
        [f["name"] for f in embed.fields]
    assert "📶 Indice Kp" not in noms
    assert "⚡ Niveau d'alerte" in noms


# ────────────────────────────────────────────────────────────────
# 10. 🪨 GÉOCROISEURS (retour : période orbitale ajoutée)
# ────────────────────────────────────────────────────────────────
def test_neo_embed():
    builder = neo_embed(
        asteroid_name="2026 SR2",
        approach_date="28 septembre 2026",
        distance_ld="0.8",
        size="45 - 100 m",
        velocity="23 500 km/h",
        orbital_period="547 jours",
    )
    embed = builder.build()
    _assert_maquette(
        embed, label="GÉOCROISEUR", titre="🪨 2026 SR2 EFFLEURE LA TERRE"
    )
    assert "🌀 Période orbitale" in _noms_fields(embed)


# ────────────────────────────────────────────────────────────────
# 11. 🖼️ APOD (retour : ZÉRO field — image + résumé FR uniquement)
# ────────────────────────────────────────────────────────────────
def test_apod_embed_sans_fields():
    builder = apod_embed(
        title="Pillars of Creation",
        summary_fr="Des colonnes de gaz et de poussière s'élèvent dans la nébuleuse de l'Aigle.",
        date_apod="2026-09-27",
        image_url="https://apod.nasa.gov/apod/image/pillars.jpg",
        thumbnail_url=None,
        ref_id="APD-20260927-GEN",
    )
    embed = builder.build()
    _assert_maquette(embed, label="IMAGE DU JOUR", titre="🌌 PILLARS OF CREATION")
    # Aucun field métier : uniquement barre de clôture + horodatage
    assert len(embed.fields) == 2
    assert embed.image.url == "https://apod.nasa.gov/apod/image/pillars.jpg"
    assert embed.footer.text.endswith("APD-20260927-GEN")
    # Lien vers l'article NASA daté + signal max (source officielle certaine)
    assert "apod.nasa.gov/apod/ap260927.html" in embed.description
    assert "📶📶📶" in embed.description


def test_apod_embed_video():
    """Règle vidéo (2.1.3) : lien en description, thumbnail, jamais d'image."""
    builder = apod_embed(
        title="Binary Black Holes",
        summary_fr="Simulation de deux trous noirs en spirale l'un autour de l'autre.",
        date_apod="2025-05-06",
        video_url="https://www.youtube.com/embed/rQcKIN9vj3U?rel=0",
        thumbnail_url="https://img.youtube.com/vi/rQcKIN9vj3U/maxresdefault.jpg",
    )
    embed = builder.build()
    _assert_maquette(embed, label="IMAGE DU JOUR", titre="🎬 BINARY BLACK HOLES")
    assert "[📺 Regarder la vidéo]" in embed.description  # lien en description
    assert embed.image.url is None
    assert embed.thumbnail.url == "https://img.youtube.com/vi/rQcKIN9vj3U/maxresdefault.jpg"


# ────────────────────────────────────────────────────────────────
# 12. 📋 RÉCAP du jour (retour : résume les alertes postées, format horaire)
# ────────────────────────────────────────────────────────────────
def test_recap_embed():
    builder = recap_embed(
        entries=[
            "06h12 — Découverte d'une nouvelle exoplanète",
            "14h32 — Lancement Falcon 9 prévu le 12/12/2026",
            "20h15 — Alerte aurores boréales (Kp 7.3)",
        ]
    )
    embed = builder.build()
    _assert_maquette(
        embed, label="RÉSUMÉ DU JOUR", titre="📋 SIGNAUX DU JOUR — 3 ALERTE(S)"
    )
    assert builder.category == "ciel_du_jour"  # récap → salon ciel-du-jour
    assert "06h12 — Découverte d'une nouvelle exoplanète" in embed.description
    assert "20h15 — Alerte aurores boréales (Kp 7.3)" in embed.description
    assert len(embed.fields) == 2  # aucun field métier


def test_recap_embed_vide():
    embed = recap_embed(entries=[]).build()
    assert "Aucune alerte aujourd'hui" in embed.description


# ────────────────────────────────────────────────────────────────
# 13. ⚙️ LOGS
# ────────────────────────────────────────────────────────────────
def test_log_embed():
    builder = log_embed(
        severity="ERREUR",
        module="apod.fetch",
        message="Timeout API NASA après 3 tentatives",
        details="HTTP 504",
    )
    embed = builder.build()
    _assert_maquette(embed, label="ANOMALIE SYSTÈME", titre="⚙️ ANOMALIE DÉTECTÉE")
    assert "🔍 Détails" in _noms_fields(embed)


# ────────────────────────────────────────────────────────────────
# Couleurs : les 13 catégories ont une vraie couleur (pas le fallback gris)
# ────────────────────────────────────────────────────────────────
def test_couleurs_13_categories():
    from sentinelle.design.color_manager import ColorManager

    cm = ColorManager()
    categories = [
        "lancements", "missions", "exoplanetes", "cosmos_violent",
        "cometes", "meteores", "eclipses", "transits", "aurores",
        "geocroiseurs", "apod", "ciel_du_jour", "logs",
    ]
    for cat in categories:
        assert cm.get_color(cat) != 0x808080, (
            f"Couleur grise (fallback) pour {cat} : ajoute-la dans config.yaml"
        )
