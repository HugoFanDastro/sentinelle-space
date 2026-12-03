"""
Sentinelle Spatiale — Factories d'embeds par catégorie (1.4, rev.2)
Une factory par catégorie/salon (13 au total), chacune produisant un
EmbedBuilder pré-rempli conforme aux maquettes de la section 5 des specs,
ajustée aux retours de validation de l'utilisateur.

Le narratif de ces gabarits est un texte par défaut "maquette" : chaque
module métier peut le remplacer par un texte généré par IA (ton
Interstellar) via le paramètre narrative.
"""

from typing import Optional

from sentinelle.core.embed_builder import EmbedBuilder


# ══════════════════════════════════════════════════════════════════
# 1. 🚀 LANCEMENTS — maquette 1 (section 5)
#    Retour utilisateur : champ "statut" retiré.
# ══════════════════════════════════════════════════════════════════
def launch_embed(
    mission_name: str,
    rocket: str,
    payload: str,
    launch_site: str,
    orbit: str,
    operator: str,
    launch_time: Optional[str] = None,
    weather_prob: Optional[str] = None,  # libéllé prêt à afficher (ex « 99 % ») ; None = « Pas encore communiquée »
    booster_reuse: Optional[str] = None,
    narrative: Optional[str] = None,
    timestamp_text: Optional[str] = None,
    subcategory: str = "autre",
    signal_level: str = "📶📶📶",
    thumbnail_url: Optional[str] = None,
    image_url: Optional[str] = None,
    titre: Optional[str] = None,
    ref_id: Optional[str] = None,
    imminent: bool = False,
    attention: int = 0,
    couleur: Optional[int] = None,
    # Retour 16/10 : True sur les messages de RÉSULTAT (succès/échec) —
    # la probabilité de tir Y est INUTILE (le tir est déjà fait) et
    # LL2 ne l'a parfois jamais communiquée → champ supprimé.
    result: bool = False,
) -> EmbedBuilder:
    """Construit l'embed pour un lancement.

    titre : texte d'en-tête personnalisé (ex : message de RÉSULTAT
    "✅ LANCEMENT RÉUSSI — …", 2.2.5) ; défaut = "🚀 {mission_name}".
    ref_id : référence datée de l'ÉVÉNEMENT (specs 5 : "LNC-2026-1015-SPX").
    image_url (phase 7.2) : GRANDE image sous l'embed — la photo LL2 de la
    mission (l'écusson `patch`, s'il existe, prend la vignette).
    couleur (retour 08/10) : override ponctuel du liserai — JAUNE pour un
    report, VERT/ROUGE pour un résultat. Le liserai « opérateur » (noir
    SpaceX, bleu ESA…) vit dans config.yaml (sub_categories de lancements)
    et s'applique via `subcategory`. Priorité EmbedBuilder : imminent rouge
    > couleur > attention orange > subcategory opérateur.
    """
    fields = [
        ("🚀", "Fusée", rocket),
        ("🛰️", "Charge utile", payload),
        ("🌍", "Pas de tir", launch_site),
        ("🎯", "Orbite visée", orbit),
        ("📦", "Opérateur", operator),
        ("🕐", "Date de tir", launch_time or "N/A"),
    ]
    # Retour 13/10 : le champ est AFFICHÉ SUR TOUS les lancements —
    # « cette proba était sur SpX-35 mais pas sur Starlink 15-25 ».
    # `probability` LL2 vaut souvent null tant que le tir est éloigné :
    # on l'affiche alors « Pas encore communiquée » (elle apparaît
    # d'elle-même à mesure que LL2 la calcule — dynamique : chaque
    # palier J-7/J-1/T-15 relit la valeur de son instant).
    # Retour 16/10 (screenshot USSF-481 : « inutile la proba de tir pour
    # les succès ! ») : les messages de RÉSULTAT (succès/échec, tir déjà
    # fait) passent result=True → le champ est SUPPRIMÉ ; sentinel
    # _SANS_PROBA pour distinguer « ne pas afficher » de None (fallback).
    _SANS_PROBA = object()
    if result:
        weather_prob = _SANS_PROBA
    if weather_prob is _SANS_PROBA:
        pass
    else:
        fields.append(
            ("🎯", "Probabilité de tir", weather_prob or "Pas encore communiquée")
        )
    if booster_reuse:
        fields.append(("♻️", "Réutilisation", booster_reuse))

    return EmbedBuilder(
        category="lancements",
        subcategory=subcategory,
        signal_label="LANCEMENT",
        event_title=titre or f"🚀 {mission_name}",
        narrative=narrative or (
            "Dans un déchirement d'acier et de flammes, les moteurs brisent "
            "l'étreinte terrestre pour s'enfoncer dans le silence glacé du cosmos."
        ),
        fields=fields,
        signal_level=signal_level,
        timestamp_text=timestamp_text,
        thumbnail_url=thumbnail_url,
        image_url=image_url,
        ref_id=ref_id,
        imminent=imminent,
        attention=attention,
        couleur=couleur,
    )


# ══════════════════════════════════════════════════════════════════
# 2. 🛰️ MISSIONS — une NOUVELLE au sujet d'une mission
#    Retour utilisateur : pas de champ date (l'info est du jour) ;
#    le champ "Nouveauté" est l'objet même du message.
# ══════════════════════════════════════════════════════════════════
def mission_embed(
    mission_name: str,
    agency: str,
    what_is_new: str,
    phase: Optional[str] = None,
    distance_earth: Optional[str] = None,
    context: Optional[str] = None,
    mission_context: Optional[str] = None,
    mission_event: Optional[str] = None,
    narrative: Optional[str] = None,
    timestamp_text: Optional[str] = None,
    subcategory: str = "autre",
    signal_level: str = "📶📶",
    thumbnail_url: Optional[str] = None,
    ref_id: Optional[str] = None,
    imminent: bool = False,
    attention: int = 0,
    image_url: Optional[str] = None,
) -> EmbedBuilder:
    """Construit l'embed pour une actualité de mission spatiale.

    what_is_new (obligatoire) : ce qui vient de paraître — c'est le cœur
    du message. mission_event distingue un jalon spécial : "Début de
    mission", "Fin de mission" (avec bilan), "Survol", "Atterrissage"…
    image_url (retour 08/10) : la photo de la mission en GRANDE image
    (même format que #lancements — « tu assures les photos ! »).
    """
    fields = [
        ("🛰️", "Mission", mission_name),
        ("🏛️", "Agence", agency),
        ("🆕", "Nouveauté", what_is_new),
    ]
    if mission_event:
        fields.append(("🎯", "Jalon", mission_event))
    if mission_context:
        fields.append(("🌍", "Contexte mission", mission_context))
    if phase:
        fields.append(("📍", "Phase", phase))
    if distance_earth:
        fields.append(("📏", "Distance Terre", distance_earth))
    if context:
        fields.append(("🧭", "Contexte", context))

    return EmbedBuilder(
        category="missions",
        subcategory=subcategory,
        signal_label="MISSION",
        event_title=f"🛰️ {mission_name}",
        narrative=narrative or (
            "Une sonde s'éloigne encore un peu de la Terre, portant nos "
            "instruments au cœur du vide. Chaque signal capté est une page "
            "de plus dans le grand récit de l'exploration."
        ),
        fields=fields,
        signal_level=signal_level,
        timestamp_text=timestamp_text,
        thumbnail_url=thumbnail_url,
        ref_id=ref_id,
        imminent=imminent,
        attention=attention,
        image_url=image_url,
    )


# ══════════════════════════════════════════════════════════════════
# 3. 🪐 EXOPLANÈTES — maquette 2 (section 5)
# ══════════════════════════════════════════════════════════════════
def exoplanet_embed(
    planet_name: str,
    star_name: Optional[str] = None,
    distance_ly: Optional[float] = None,
    discovery_method: Optional[str] = None,
    habitability_note: str = "Température d'équilibre non déterminée",
    planet_radius: Optional[str] = None,
    planet_mass: Optional[str] = None,
    orbital_period: Optional[str] = None,
    narrative: Optional[str] = None,
    timestamp_text: Optional[str] = None,
    subcategory: str = "autre",
    signal_level: str = "📶📶",
    thumbnail_url: Optional[str] = None,
    imminent: bool = False,
    attention: int = 0,
    ref_id: Optional[str] = None,
) -> EmbedBuilder:
    """Construit l'embed pour une découverte d'exoplanète (ou un PAQUET).

    Dans un message groupé, les infos "de la première planète" ont été
    retirées (retour utilisateur 29/09) : les champs star_name/
    distance_ly/discovery_method y sont passés en None ou en résumé de
    paquet, et chaque planète vedette a son propre bloc détaillé.
    """
    # `pl_eqt` est une température d'équilibre de corps noir, pas une
    # température de surface : l'ancien libellé « Zone habitable » ne doit
    # plus être réinjecté par un appelant historique.
    fields = [("🌡️", "Température d'équilibre", habitability_note)]
    if star_name:
        fields.append(("☀️", "Étoile hôte", star_name))
    if distance_ly:
        fields.append(("📡", "Distance", f"{distance_ly:,.0f} années-lumière".replace(",", " ")))
    if discovery_method:
        fields.append(("🔬", "Méthode", discovery_method))
    if planet_radius:
        fields.append(("📏", "Rayon", planet_radius))
    if planet_mass:
        fields.append(("⚖️", "Masse", planet_mass))
    if orbital_period:
        fields.append(("📅", "Période orbitale", orbital_period))

    return EmbedBuilder(
        category="exoplanetes",
        subcategory=subcategory,
        signal_label="EXOPLANÈTE",
        # Retour 02/10 : planet_name est le libellé COMPLET du titre (le
        # service passe « 4 nouvelles planètes découvertes » avec le bon
        # pluriel — l'ancien suffixe figé « DÉCOUVERTE » donnait
        # « 4 NOUVELLE(S) PLANÈTE(S) DÉCOUVERTE »).
        event_title=f"🪐 {planet_name}",
        narrative=narrative or (
            f"À {distance_ly:,.0f} années-lumière, un monde nouveau vient d'être "
            "arraché à l'obscurité. Un candidat de plus dans notre quête d'un "
            "jumeau terrestre.".replace(",", " ")
        ),
        fields=fields,
        signal_level=signal_level,
        timestamp_text=timestamp_text,
        thumbnail_url=thumbnail_url,
        attention=attention,
        ref_id=ref_id,
    )


# ══════════════════════════════════════════════════════════════════
# 4. 💥 COSMOS VIOLENT
#    Retour utilisateur : champ "détection" (date) retiré — l'alerte
#    arrive le jour de la détection.
# ══════════════════════════════════════════════════════════════════
def cosmic_violent_embed(
    event_type: str,
    designation: str,
    distance: Optional[str],
    source: str,
    magnitude: Optional[str] = None,
    galaxie_hote: Optional[str] = None,
    constellation: Optional[str] = None,
    date_decouverte: Optional[str] = None,
    # Champs GraceDB qualifiés (P09-B3) : statut, FAR, classification
    # probabiliste et localisation restent distincts de la magnitude.
    statut: Optional[str] = None,
    signification: Optional[str] = None,
    classification: Optional[str] = None,
    localisation: Optional[str] = None,
    date_evenement: Optional[str] = None,
    narrative: Optional[str] = None,
    timestamp_text: Optional[str] = None,
    subcategory: Optional[str] = None,
    signal_level: str = "📶📶",
    thumbnail_url: Optional[str] = None,
    ref_id: Optional[str] = None,
    imminent: bool = False,
    attention: int = 0,
) -> EmbedBuilder:
    """Construit l'embed pour un événement violent de l'univers.

    Retour 15/10 (screenshot ATel #18103, « Modifications à faire ») :
    distance OPTIONNELLE (le field « Voir le télégramme (distance en
    cours d'estimation) » est un mensonge déguisé — l'ATel ne la
    donne que rarement ; la vraie info utile est la MAGNITUDE et la
    DATE DE DÉCOUVERTE, désormais extraites du corps du télégramme).
    distance=None → le field n'est PAS ajouté.

    Retour 12/11 (ATel #18151) : la galaxie hôte (« ... in NGC 1433 »)
    est un champ DÉDIÉ, extrait du corps ATel — elle ne doit être ni
    noyée dans « Distance » ni absente de la fiche.
    """
    fields = [
        ("💥", "Type d'événement", event_type),
        ("🏷️", "Désignation", designation),
    ]
    if galaxie_hote:
        fields.append(("🌌", "Galaxie hôte", galaxie_hote))
    if distance:
        fields.append(("📡", "Distance", distance))
    fields.append(("🛰️", "Source", source))
    if statut:
        fields.append(("📊", "Statut", statut))
    if signification:
        fields.append(("📉", "Taux de fausses alarmes", signification))
    if classification:
        fields.append(("🎯", "Classification (pipeline)", classification))
    if localisation:
        fields.append(("🗺️", "Localisation", localisation))
    if magnitude:
        fields.append(("✨", "Magnitude", magnitude))
    if date_decouverte:
        fields.append(("📅", "Découverte", date_decouverte))
    if date_evenement:
        fields.append(("📅", "Événement", date_evenement))
    if constellation:
        fields.append(("🧭", "Constellation", constellation))

    return EmbedBuilder(
        category="cosmos_violent",
        subcategory=subcategory,
        signal_label="COSMOS VIOLENT",
        event_title=f"💥 {designation} — {event_type.upper()}",
        narrative=narrative or (
            "Quelque part dans l'obscurité, deux mondes morts se sont "
            "entrechoqués — et l'espace-temps lui-même en a tremblé. "
            "Les ondulations de ce cataclysme viennent de balayer la Terre."
        ),
        fields=fields,
        signal_level=signal_level,
        timestamp_text=timestamp_text,
        thumbnail_url=thumbnail_url,
        ref_id=ref_id,
        imminent=imminent,
        attention=attention,
    )


# ══════════════════════════════════════════════════════════════════
# 5. ☄️ COMÈTES
#    Retour utilisateur : l'en-tête Vespera/Œil nu est retiré (la
    # magnitude suffit) ; champs enrichis (périhélie, meilleur jour…).
# ══════════════════════════════════════════════════════════════════
def comet_embed(
    comet_name: str,
    magnitude: str,
    altitude: str,
    visibility_period: str,
    perihelion: Optional[str] = None,
    orbital_period: Optional[str] = None,
    best_night: Optional[str] = None,
    naked_eye: bool = False,
    nuclear_magnitude: Optional[str] = None,
    narrative: Optional[str] = None,
    timestamp_text: Optional[str] = None,
    subcategory: Optional[str] = None,
    signal_level: str = "📶",
    thumbnail_url: Optional[str] = None,
    ref_id: Optional[str] = None,
    imminent: bool = False,
    attention: int = 0,
) -> EmbedBuilder:
    """Construit l'embed pour une comète observable (mag < 15)."""
    fields = [
        ("✨", "Magnitude estimée", magnitude),
        ("📐", "Géométrie locale (France)", altitude),
        ("📆", "Fenêtres locales", visibility_period),
    ]
    if nuclear_magnitude:
        fields.append(("🔬", "Paramètres nucléaires", nuclear_magnitude))
    if perihelion:
        fields.append(("☀️", "Périhélie", perihelion))
    if orbital_period:
        fields.append(("🌀", "Période orbitale", orbital_period))
    if best_night:
        fields.append(("🌙", "Meilleur compromis", best_night))
    if naked_eye:
        fields.append((
            "👁️", "Seuil photométrique",
            "Estimation sous 6 mag : prédiction, pas une garantie "
            "d'observabilité (météo, Lune, pollution lumineuse et "
            "instrument non pris en compte).",
        ))

    # Pas de sous-identité imposée (retour utilisateur : pas d'en-tête
    # "Vespera"/"Œil nu" — la magnitude parle d'elle-même) → auteur = catégorie.

    return EmbedBuilder(
        category="cometes",
        subcategory=subcategory,
        signal_label="COMÈTE",
        event_title=f"☄️ {comet_name} À L'AFFÛT",
        narrative=narrative or (
            "Une voyageuse de glace et de poussière glisse dans notre voisinage, "
            "traînant derrière elle une chevelure lumineuse. Il faut la surprendre "
            "vite : ces émissaires ne reviennent qu'une fois par siècle."
        ),
        fields=fields,
        signal_level=signal_level,
        timestamp_text=timestamp_text,
        thumbnail_url=thumbnail_url,
        ref_id=ref_id,
        imminent=imminent,
        attention=attention,
    )


# ══════════════════════════════════════════════════════════════════
# 6. 🌠 MÉTÉORES
#    Retour utilisateur : "ZHR" renommé en nombre de météores/heure.
# ══════════════════════════════════════════════════════════════════
def meteor_embed(
    shower_name: str,
    peak_date: str,
    meteors_per_hour: str,
    moon_interference: str,
    best_time: Optional[str] = None,
    parent_body: Optional[str] = None,
    narrative: Optional[str] = None,
    timestamp_text: Optional[str] = None,
    titre: Optional[str] = None,
    subcategory: str = "pluie_principale",
    signal_level: str = "📶📶📶",
    thumbnail_url: Optional[str] = None,
    ref_id: Optional[str] = None,
    imminent: bool = False,
    attention: int = 0,
    peak_uncertainty: Optional[str] = None,
) -> EmbedBuilder:
    """Construit l'embed pour une pluie de météores (calendrier IMO)."""
    fields = [
        ("🌠", "Essaim", shower_name),
        ("📅", "Nuit du pic", peak_date),
        ("💫", "Météores/heure", meteors_per_hour),
        ("🌙", "Gêne lunaire", moon_interference),
    ]
    # Retour 05/11 : une pluie se regarde TOUTE la nuit, et le maximum réel
    # varie de plusieurs heures selon le modèle — annoncer « 2h00 » était
    # faux. La prod ne passe plus `best_time` ; le champ ne survit que pour
    # les maquettes qui l'affichent encore explicitement.
    if best_time:
        fields.append(("⏰", "Heure optimale", best_time))
    if parent_body:
        fields.append(("☄️", "Corps parent", parent_body))
    if peak_uncertainty:
        fields.append(("ℹ️", "Incertitude", peak_uncertainty))

    return EmbedBuilder(
        category="meteores",
        subcategory=subcategory,
        signal_label="MÉTÉORES",
        event_title=titre or f"🌠 PLUIE DE MÉTÉORES — {shower_name.upper()}",
        narrative=narrative or (
            "La Terre traverse le sillage poussiéreux d'une comète ancienne : "
            "des fragments s'embrasent dans la haute atmosphère. Levez les yeux, "
            "le ciel va scintiller toute la nuit."
        ),
        fields=fields,
        signal_level=signal_level,
        timestamp_text=timestamp_text,
        thumbnail_url=thumbnail_url,
        ref_id=ref_id,
        imminent=imminent,
        attention=attention,
    )


# ══════════════════════════════════════════════════════════════════
# 7. 🌑 ÉCLIPSES — maquette 3 (section 5)
#    Retour utilisateur : horaires début/maximum/fin PAR LIEU ;
#    enrichissement (type, ombre, magnitude d'obscurcation…) ;
#    éclipses LUNAIRES supportées.
# ══════════════════════════════════════════════════════════════════
def eclipse_embed(
    eclipse_type: str,
    date: str,
    visible_locations,
    times_by_location: Optional[dict] = None,
    global_regions: Optional[str] = None,
    duration: Optional[str] = None,
    obscuration: Optional[str] = None,
    securite: Optional[str] = None,
    narrative: Optional[str] = None,
    timestamp_text: Optional[str] = None,
    subcategory: str = "soleil",
    signal_level: str = "📶📶📶",
    thumbnail_url: Optional[str] = None,
    ref_id: Optional[str] = None,
    imminent: bool = False,
    attention: int = 0,
) -> EmbedBuilder:
    """Construit l'embed pour une éclipse (solaire OU lunaire).

    times_by_location : {"Site Alpha": {"debut": "19h42", "maximum":
    "20h51", "fin": "21h47"}, "Site Beta": {...}} → un bloc d'horaires
    complet par lieu. `eclipse_type` précise SOLAIRE ou LUNAIRE.
    """
    # Fix 01/10 : une couverture de 0 % (aucune de nos positions, ou
    # éclipse non visible ici) ne s'affiche plus « France (0%) » — le
    # libellé seul suffit.
    def _pct(valeur) -> str:
        return f"{float(valeur):.1f}".rstrip("0").rstrip(".").replace(".", ",")

    est_lunaire = "LUNAIRE" in str(eclipse_type).upper()
    locations_str = " / ".join(
        f"{lieu} ({_pct(couv)} %)" if (couv is not None and not est_lunaire) else lieu
        for lieu, couv in visible_locations
    )

    fields = [
        ("🌍", "Visible à", locations_str),
        ("🗺️", "Vu depuis", global_regions or "À préciser par le module"),
    ]
    for lieu, times in (times_by_location or {}).items():
        debut = times.get("debut", "N/A")
        maxi = times.get("maximum", "N/A")
        fin = times.get("fin", "N/A")
        details = []
        if times.get("debut_avant_lever"):
            details.append("début avant le lever du Soleil")
        if times.get("fin_apres_coucher"):
            details.append("fin après le coucher du Soleil")
        if times.get("hauteur_soleil") is not None:
            details.append(f"Soleil à {times['hauteur_soleil']:g}° au maximum local")
        max_geo = times.get("maximum_geometrique")
        if max_geo and max_geo != maxi:
            hauteur_geo = times.get("hauteur_soleil_maximum_geometrique")
            complement = (
                f", Soleil à {hauteur_geo:g}°" if hauteur_geo is not None else ""
            )
            details.append(
                f"maximum géométrique à {max_geo}{complement} ; "
                f"maximum local observable à {maxi}"
            )
        if times.get("statut") == "visible_sous_seuil":
            details.append("obscuration sous le seuil éditorial de 0,5 %")
        if times.get("resolution_min"):
            details.append(
                f"échantillonnage {times['resolution_min']:g} min"
            )
        suffixe = f" ({' ; '.join(details)})" if details else ""
        fields.append((
            "🕐",
            f"Horaires — {lieu}",
            f"Début {debut} · Max local observable {maxi} · Fin {fin}{suffixe}",
        ))
    if duration:
        fields.append(("⏱️", "Durée", duration))
    if obscuration:
        fields.append(("🌓", "Obscuration max", obscuration))
    if securite:
        fields.append(("🛡️", "Sécurité", securite))

    return EmbedBuilder(
        category="eclipses",
        subcategory=subcategory,
        signal_label="ÉCLIPSE",
        event_title=f"🌑 ÉCLIPSE {eclipse_type} — {date}",
        narrative=narrative or (
            "Pendant quelques instants, le ballet Terre-Lune-Soleil s'aligne "
            "à la perfection et plonge une bande du globe dans une nuit "
            "improvisée. Un rendez-vous céleste millénaire, visible depuis chez toi."
        ),
        fields=fields,
        signal_level=signal_level,
        timestamp_text=timestamp_text,
        thumbnail_url=thumbnail_url,
        ref_id=ref_id,
        imminent=imminent,
        attention=attention,
    )


# ══════════════════════════════════════════════════════════════════
# 8. 🛸 TRANSITS (ISS / Tiangong devant Soleil-Lune ; Mercure/Vénus)
#    Retour utilisateur : préciser que la distance = largeur de la bande.
# ══════════════════════════════════════════════════════════════════
def transit_embed(
    transit_type: str,
    date: str,
    location: str = "",
    band_width: str = "—",
    start_time: str = "—",
    duration: str = "—",
    altitude_deg: Optional[str] = None,
    narrative: Optional[str] = None,
    timestamp_text: Optional[str] = None,
    subcategory: str = "iss",
    signal_level: str = "📶📶📶",
    thumbnail_url: Optional[str] = None,
    ref_id: Optional[str] = None,
    # Nouveau format 30/09 : la Date porte l'heure AVEC les secondes
    # (transit = 0,5 à 3 s, chaque seconde compte), le champ « Heure »
    # séparé disparaît, la « Zone de visibilité » devient la « Meilleure
    # zone de visibilité » (distance RÉELLE à la bande, pas un vague
    # ± 50 km) et le % de Lune au pic s'affiche pour les transits lunaires.
    date_courte: Optional[str] = None,
    best_zone: Optional[str] = None,
    moon_pct: Optional[str] = None,
    imminent: bool = False,
    attention: int = 0,
    # Retour 16/10 : incertitude TLE affichée honnêtement (±s / ±km) —
    # ce n'est PAS une erreur de calcul mais l'âge de l'époque du TLE ;
    # Accepted None = pas de ligne (annulations, fiches héritées).
    fidelite: Optional[str] = None,
) -> EmbedBuilder:
    """Construit l'embed pour un transit (bande de visibilité étroite)."""
    date_lisible = date_courte or date  # titre sans les secondes si fourni
    fields = [
        ("🔭", "Type de transit", transit_type),
        ("📅", "Date", date),
        ("📍", "Meilleure zone de visibilité", best_zone or location),
        ("📏", "Largeur de la bande", band_width),
        ("⏱️", "Durée", duration),
    ]
    if fidelite:
        fields.append(("🎯", "Fidélité TLE", fidelite))
    if altitude_deg:
        fields.append(("📐", "Hauteur max", altitude_deg))
    if moon_pct:
        fields.append(("🌙", "Lune au pic", moon_pct))

    return EmbedBuilder(
        category="transits",
        subcategory=subcategory,
        signal_label="TRANSIT",
        event_title=f"🛸 TRANSIT {transit_type.upper()} — {date_lisible}",
        narrative=narrative or (
            "Une silhouette minuscule va glisser devant notre étoile : "
            "un alignement parfait entre la Terre et l'orbite d'un vaisseau "
            "habité à 400 km d'altitude. La bande de visibilité ne fait que "
            "quelques kilomètres — il faut être exactement au bon endroit."
        ),
        fields=fields,
        signal_level=signal_level,
        timestamp_text=timestamp_text,
        thumbnail_url=thumbnail_url,
        ref_id=ref_id,
        imminent=imminent,
        attention=attention,
    )


# ══════════════════════════════════════════════════════════════════
# 9. 🌌 MÉTÉO SPATIALE (aurores, éruptions solaires classe X)
# ══════════════════════════════════════════════════════════════════
def aurora_embed(
    kp_index: Optional[str],
    alert_level: str,
    visibility: str,
    solar_wind: Optional[str] = None,
    event_class: Optional[str] = None,
    narrative: Optional[str] = None,
    timestamp_text: Optional[str] = None,
    subcategory: str = "aurore_boreale",
    signal_level: str = "📶📶",
    thumbnail_url: Optional[str] = None,
    image_url: Optional[str] = None,
    explication: Optional[str] = None,
    suite: Optional[str] = None,
    imminent: bool = False,
    attention: int = 0,
    ref_id: Optional[str] = None,
    event_title: Optional[str] = None,
) -> EmbedBuilder:
    """Construit l'embed pour une alerte aurore / tempête géomagnétique.

    `event_title` (retour 10/10) : surcharge du titre par défaut —
    « 🚨 ALERTE MAXIMALE » pour la coïncidence totale Kp+Bz+vent.
    Retour 03/11 : `kp_index=None` SUPPRIME la ligne « 📶 Indice Kp » —
    avec une éruption solaire (C1.2 observé le 03/11 23h45), l'indice
    Kp n'a aucun rapport : son seul état honnête est de ne pas être
    affiché, pas d'afficher « — ».
    """
    fields = []
    if kp_index:
        fields.append(("📶", "Indice Kp", kp_index))
    fields.append(("⚡", "Niveau d'alerte", alert_level))
    fields.append(("🗺️", "Visibilité", visibility))
    if explication:
        fields.append(("🧠", "En clair", explication))
    if suite:
        fields.append(("⏱️", "Et ensuite", suite))
    if solar_wind:
        fields.append(("🌬️", "Vent solaire", solar_wind))
    if event_class:
        fields.append(("☀️", "Éruption", event_class))

    return EmbedBuilder(
        category="aurores",
        subcategory=subcategory,
        signal_label="MÉTÉO SPATIALE",
        event_title=event_title or "🌌 AURORES POLAIRES EN APPROCHE",
        narrative=narrative or (
            "Le Soleil a craché vers nous un torrent de plasma : le bouclier "
            "magnétique terrestre vacille et s'embrase. Les voiles vertes des "
            "aurores pourraient descendre bien plus bas que d'habitude."
        ),
        fields=fields,
        signal_level=signal_level,
        timestamp_text=timestamp_text,
        thumbnail_url=thumbnail_url,
        image_url=image_url,
        attention=attention,
        ref_id=ref_id,
    )


# ══════════════════════════════════════════════════════════════════
# 10. 🪨 GÉOCROISEURS
#     Retour utilisateur : période orbitale ajoutée.
# ══════════════════════════════════════════════════════════════════
def neo_embed(
    asteroid_name: str,
    approach_date: str,
    distance_ld: str,
    size: str,
    velocity: str,
    orbital_period: Optional[str] = None,
    narrative: Optional[str] = None,
    timestamp_text: Optional[str] = None,
    subcategory: str = "approche_proche",
    signal_level: str = "📶📶",
    thumbnail_url: Optional[str] = None,
    ref_id: Optional[str] = None,
    imminent: bool = False,
    attention: int = 0,
    impact_field: Optional[str] = None,
    pha: Optional[bool] = None,
    moid_au: Optional[float] = None,
    moid_ld: Optional[float] = None,
) -> EmbedBuilder:
    """Construit l'embed pour un passage rapproché d'astéroïde.

    `impact_field` (retour utilisateur 07/10) : encadré pédagogique
    décrivant ce que ferait un impact de CET objet, d'après sa taille.
    Ajouté en DERNIER field avant la barre de clôture, pleine largeur
    (valeur > 60 caractères → inline False automatique).
    """
    fields = [
        ("🪨", "Astéroïde", asteroid_name),
        ("📅", "Date du passage", approach_date),
        ("📏", "Distance", f"{distance_ld} (dist. lunaires)"),
        ("📐", "Taille estimée", size),
        ("⚡", "Vitesse", velocity),
    ]
    if orbital_period:
        fields.append(("🌀", "Période orbitale", orbital_period))
    if pha is not None:
        fields.append((
            "⚠️",
            "PHA",
            (
                "Oui — objet potentiellement dangereux selon les critères "
                "orbitaux et de taille (H, MOID), pas une menace actuelle."
                if pha else
                "Non — aucun critère PHA retenu par JPL."
            ),
        ))
    if moid_ld is not None:
        detail = f"{moid_ld:.2f} LD".replace(".", ",")
        if moid_au is not None:
            detail += f" ({moid_au:.4f} UA)".replace(".", ",")
        fields.append((
            "🛰️",
            "MOID Terre",
            f"{detail} — distance minimale des orbites, pas la distance de ce passage.",
        ))
    if impact_field:
        fields.append(("💥", "Si impact avec la Terre", impact_field))

    return EmbedBuilder(
        category="geocroiseurs",
        subcategory=subcategory,
        signal_label="GÉOCROISEUR",
        event_title=f"🪨 {asteroid_name} EFFLEURE LA TERRE",
        narrative=narrative or (
            "Un astéroïde passe à moins d'une distance lunaire. Distance et "
            "taille sont des estimations ; proximité ne signifie pas risque "
            "d'impact."
        ),
        fields=fields,
        signal_level=signal_level,
        timestamp_text=timestamp_text,
        thumbnail_url=thumbnail_url,
        ref_id=ref_id,
        imminent=imminent,
        attention=attention,
    )


# ══════════════════════════════════════════════════════════════════
# 11. 🖼️ APOD
#     Retour utilisateur : ZÉRO field. La grande image (ou la thumbnail
#     pour une vidéo) + le résumé traduit (via Gemini) font tout le job.
# ══════════════════════════════════════════════════════════════════
def apod_embed(
    title: str,
    summary_fr: str,
    date_apod: str,
    video_url: Optional[str] = None,
    image_url: Optional[str] = None,
    narrative: Optional[str] = None,
    timestamp_text: Optional[str] = None,
    subcategory: Optional[str] = None,
    signal_level: str = "📶📶📶",
    thumbnail_url: Optional[str] = None,
    ref_id: Optional[str] = None,
    imminent: bool = False,
    attention: int = 0,
    url_article: Optional[str] = None,
) -> EmbedBuilder:
    """Construit l'embed pour l'image (ou vidéo) astronomique du jour.

    Pas de fields : le résumé FR (traduit via Gemini) vit dans la
    description sous le bandeau, et la place photo est réservée par
    image_url (cas image) ou thumbnail_url (cas vidéo, miniature YouTube).
    Lien de la vidéo (si vidéo) + lien vers l'article NASA (daté) en
    description. Signal 📶📶📶 : source officielle NASA (certain).

    `url_article` : depuis la migration APOD du 02/10/2026, l'article
    canonique `apod.nasa.gov/apod/apYYMMDD.html` est mort (le domaine
    renvoie la page WordPress pour toute URL) — la source officielle
    fournit son propre `permalink`, qu'on préfère quand il existe.
    """
    description = (
        f"[📺 Regarder la vidéo]({video_url})\n\n{summary_fr}"
        if video_url else summary_fr
    )
    if summary_fr:
        # F-14 : une traduction automatique n'est pas une citation de la
        # source ; le lien NASA reste affiché juste en dessous.
        description += "\n\n*Traduction automatique — source NASA/APOD.*"

    # Lien vers l'article NASA du jour (URL canonique apYYMMDD.html, ou
    # le permalink fourni par la source WordPress si elle est utilisée)
    if url_article:
        description += f"\n\n🔗 [Article NASA APOD]({url_article})"
    else:
        try:
            annee, mois, jour = date_apod.split("-")
            url_article = (
                f"https://apod.nasa.gov/apod/ap{annee[2:]}{mois}{jour}.html"
            )
            description += f"\n\n🔗 [Article NASA APOD]({url_article})"
        except (ValueError, AttributeError):
            description += "\n\n🔗 https://apod.nasa.gov/apod/"

    prefixe = "🎬" if video_url else "🌌"

    return EmbedBuilder(
        category="apod",
        subcategory=subcategory or ("video" if video_url else "image"),
        signal_label="IMAGE DU JOUR",
        event_title=f"{prefixe} {title}",
        narrative=narrative or description,
        fields=[],
        signal_level=signal_level,
        timestamp_text=timestamp_text,
        thumbnail_url=thumbnail_url,
        image_url=image_url,
        ref_id=ref_id,
        attention=attention,
    )


# ══════════════════════════════════════════════════════════════════
# 12. 📋 RÉCAP — résumé du jour (les alertes déjà postées, sans détails)
#     Retour utilisateur : ceci est bien le "ciel du jour" du config ;
#     le point 5.1 (récap 00h00) est fusionné ici.
#     Format : "20h15 : Découverte d'une nouvelle exoplanète"…
# ══════════════════════════════════════════════════════════════════
def recap_embed(
    entries: list,
    narrative: Optional[str] = None,
    timestamp_text: Optional[str] = None,
    signal_level: str = "📶",
) -> EmbedBuilder:
    """Construit l'embed récapitulatif quotidien.

    entries : liste de chaînes "HHhMM — une ligne par alerte du jour",
    sans description, dans l'ordre chronologique.
    """
    lignes = "\n".join(entries) if entries else "Aucune alerte aujourd'hui."
    total = len(entries)

    return EmbedBuilder(
        category="ciel_du_jour",  # le récap vit dans le salon ciel-du-jour
        signal_label="RÉSUMÉ DU JOUR",
        event_title=f"📋 SIGNAUX DU JOUR — {total} alerte(s)",
        narrative=narrative or lignes,
        fields=[],
        signal_level=signal_level,
        timestamp_text=timestamp_text,
    )


# ══════════════════════════════════════════════════════════════════
# 12bis. 📰 JOURNAL SPATIAL (4.4 Actus) — les 3-5 meilleures news
#        NASA/ESA du jour, scorées par Gemini. Salon #ciel-du-jour
#        (choix utilisateur 29/09) — MAIS avec son PROPRE gabarit :
#        ce n'est PAS le récap "Signals du jour" (3.6), c'est du
#        contenu de veille.
# ══════════════════════════════════════════════════════════════════
def journal_embed(
    titres_resume: list[str],
    date_text: str,
    narrative: Optional[str] = None,
    timestamp_text: Optional[str] = None,
    signal_level: str = "📶📶",
    image_url: Optional[str] = None,
) -> EmbedBuilder:
    """Construit l'embed du journal spatial quotidien.

    titres_resume : blocs prêts "• **Titre** → lien\n  ↳ résumé FR".
    image_url (phase 7.2) : image du 1ᵉʳ article (enclosure NASA) —
    « rendre les messages moins tristes ».
    """
    total = len(titres_resume)
    return EmbedBuilder(
        category="ciel_du_jour",
        subcategory="resume",
        signal_label="JOURNAL SPATIAL",
        event_title=f"📰 JOURNAL SPATIAL — {total} actualité(s)",
        narrative=narrative or "\n\n".join(titres_resume),
        fields=[],
        signal_level=signal_level,
        timestamp_text=timestamp_text,
        image_url=image_url,
    )


# ══════════════════════════════════════════════════════════════════
# 14. 🌌 TRANSMISSION COSMIQUE — module anecdotes (#anecdotes salon dédié)
#     Style d'origine du Bot Anecdotes conservé (demande utilisateur) :
#     entête aléatoire, texte en bloc code, barre de progression ▰▱.
#     09/10 : catégorie de première classe "anecdotes" (identité,
#     couleur violette, réf ANE-…) — au lieu d'emprunter ciel_du_jour.
# ══════════════════════════════════════════════════════════════════
def anecdote_embed(
    titre: str,
    texte: str,
    entete: str,
    explores: int,
    total: int,
    barre: str,
    timestamp_text: Optional[str] = None,
    signal_level: str = "📶",
    ref_id: Optional[str] = None,
    source: Optional[dict] = None,
) -> EmbedBuilder:
    """Construit l'embed d'une anecdote spatiale quotidienne.

    ref_id : réf d'événement STABLE (ANE-AAAAMMJJ-HHMM-DISC) passée par
    le service — la réf doit identifier la transmission, pas le message
    (règle réfs = clés primaires, 07/10). Défaut : suffixe aléatoire.
    """
    fields = [
        ("🌠", f"{titre}", f"```{texte}```"),
        (
            "📊",
            "Archives explorées",
            f"{barre}\n`{explores}/{total} anecdotes découvertes`",
        ),
    ]
    if source:
        try:
            from sentinelle.core.scientific_content import source_en_texte

            fields.append(("🔗", "Source", source_en_texte(source)))
        except Exception:
            pass
    return EmbedBuilder(
        category="anecdotes",
        signal_label="TRANSMISSION COSMIQUE",
        event_title="✦ ⋆ TRANSMISSION COSMIQUE ⋆ ✦",
        narrative=entete,
        fields=fields,
        signal_level=signal_level,
        timestamp_text=timestamp_text,
        ref_id=ref_id,
    )


# ══════════════════════════════════════════════════════════════════
# 13. ⚙️ LOGS (erreurs graves → salon privé)
# ══════════════════════════════════════════════════════════════════
def log_embed(
    severity: str,
    module: str,
    message: str,
    details: Optional[str] = None,
    narrative: Optional[str] = None,
    timestamp_text: Optional[str] = None,
    subcategory: Optional[str] = None,
    signal_level: str = "📶",
    thumbnail_url: Optional[str] = None,
) -> EmbedBuilder:
    """Construit l'embed pour une erreur grave (ton Interstellar quand même)."""
    fields = [
        ("⚠️", "Gravité", severity),
        ("🧩", "Module", module),
        ("💬", "Message", message),
    ]
    if details:
        fields.append(("🔍", "Détails", details))

    return EmbedBuilder(
        category="logs",
        subcategory=subcategory,
        signal_label="ANOMALIE SYSTÈME",
        event_title="⚙️ ANOMALIE DÉTECTÉE",
        narrative=narrative or (
            "Un capteur vient de signaler une irrégularité dans les entrailles "
            "de la Sentinelle. L'équipage est notifié : la surveillance "
            "continue malgré tout, en mode dégradé."
        ),
        fields=fields,
        signal_level=signal_level,
        timestamp_text=timestamp_text,
        thumbnail_url=thumbnail_url,
    )


# ══════════════════════════════════════════════════════════════════
# 8bis. ☄️ TRANSIT PLANÉTAIRE RARISSIME — Mercure devant le Soleil
#       (~14 par siècle ; le prochain : 13 novembre 2032). Retour
#       07/10 : « la notif soit spectaculaire — je veux être
#       impressionné » → gabarit DÉDIÉ : couleur or, rareté affichée,
#       compte à rebours, contexte historique, sécurité filtre ND5,
#       et la carte du disque solaire en grande image (carte_mercure).
# ══════════════════════════════════════════════════════════════════
OR_MERCURE = 0xD4A017   # doré « point noir sur l'étoile »


def mercure_embed(
    date: str,
    duree: str,
    visibilite: str,
    compte_a_rebours: str,
    contexte_historique: str,
    narrative: Optional[str] = None,
    timestamp_text: Optional[str] = None,
    ref_id: Optional[str] = None,
    palier: Optional[str] = None,
) -> EmbedBuilder:
    """Construit l'embed SPECTACULAIRE d'un transit de Mercure.

    palier : « 1an »/« 30j »/« 10j »/« 7j »/« 1j » → couleur or ; le
    T-15min bascule en 🚨 ROUGE imminent (comme tous les derniers
    paliers de la Sentinelle).
    """
    fields = [
        ("🪐", "Rareté", "≈ 14 par siècle — le plus rare des événements "
                          "planétaires visibles depuis chez nous"),
        ("⏳", "Compte à rebours", compte_a_rebours),
        ("📜", "Contexte", contexte_historique),
        ("⏱️", "Durée", duree),
        ("🌞", "Visibilité chez nous", visibilite),
        ("⚠️", "Sécurité", (
            "JAMAIS d'œil nu ni d'instrument sans filtre solaire CERTIFIÉ "
            "ND5 — projection solaire ou filtre homologué pendant les "
            "heures de l'événement"
        )),
    ]
    return EmbedBuilder(
        category="transits",
        subcategory="mercure",
        signal_label="ÉVÉNEMENT DU SIÈCLE",
        event_title=f"☄️ TRANSIT DE MERCURE — {date}",
        narrative=narrative or (
            "Cette fois, ce n'est pas une station de 110 mètres qui croise "
            "notre étoile : c'est une PLANÈTE entière. Mercure, 4 880 km de "
            "diamètre, glissera pendant des heures comme un point noir sur "
            "le disque solaire. Une poignée d'humains par siècle assiste à "
            "ça depuis leurs jardins — cette fois, c'est chez nous."
        ),
        fields=fields,
        signal_level="📶📶📶",
        timestamp_text=timestamp_text,
        ref_id=ref_id,
        couleur=OR_MERCURE,
        imminent=(palier == "T-15min"),
    )


# ════════════════════════════════════════════════════════════════
# 15. ☄️ ATMOSPHÈRE (module de 08/10)
#     Deux gabarits distincts : candidat Scout sous surveillance
#     (préliminaire, aucune confirmation) et bolide DÉTECTÉ dans
#     l'atmosphère (Fireball, énergie mesurée après coup, aucun impact
#     au sol déduit de ces seules données).
# ════════════════════════════════════════════════════════════════

def candidat_scout_embed(
    tdes: str,
    fraction_pct: str,
    nb_impacteurs: int,
    total_orbites: int,
    fenetre: str | None,
    taille: str,
    v_inf: str | None,
    rating: str | None,
    derniere_actualisation: str | None,
    observations: str | None,
    lien: str,
    narrative: Optional[str] = None,
    timestamp_text: Optional[str] = None,
    ref_id: Optional[str] = None,
) -> EmbedBuilder:
    """🛰️ CANDIDAT SOUS SURVEILLANCE — données orbitales préliminaires.

    Émis par Scout (CNEOS) pour un objet NEOCP non confirmé dont une
    partie des orbites échantillonnées passe sous le rayon terrestre.

    Une fraction de solutions impactrices n'est PAS une probabilité
    calibrée, et Scout ne fournit pas de probabilité officielle dans son
    résumé. Même 100 % des solutions échantillonnées ne permettent pas
    d'affirmer qu'un impact au sol aura lieu : le message reste donc un
    candidat, jamais une alerte d'impact certain.
    """
    toutes = nb_impacteurs == total_orbites and total_orbites > 0
    if narrative is None:
        if toutes:
            narrative = (
                "Toutes les solutions orbitales échantillonnées par Scout "
                "passent sous le rayon terrestre. Cela ne confirme pas un "
                "impact réel : l'échantillon reste préliminaire, l'incertitude "
                "orbitale peut être grande et aucune confirmation n'a été reçue."
            )
        else:
            narrative = (
                "Une partie des trajectoires simulées à partir d'observations "
                "préliminaires passe sous le rayon terrestre. La fraction "
                "affichée décrit un échantillon de solutions orbitales : ce "
                "n'est pas une probabilité calibrée et aucun impact n'est "
                "confirmé."
            )
    fields = [
        ("🪨", "Candidat (désignation)", tdes),
        ("📊", "Fraction de solutions impactrices", (
            f"{fraction_pct} ({nb_impacteurs}/{total_orbites})"
        )),
        ("🕒", "Dernière actualisation (UTC)", (
            derniere_actualisation or "Non déterminée"
        )),
        ("🗓️", "Fenêtre simulée", fenetre or "Non déterminée"),
        ("📐", "Taille estimée", taille or "Inconnue"),
        ("⚡", "Vitesse à l'infini", v_inf or "Non déterminée"),
        ("🧭", "Évaluation qualitative Scout", rating or "Non déterminée"),
        ("🔭", "Observations", observations or "Non déterminées"),
        ("⚠️", "Statut", "Candidat non confirmé — données orbitales préliminaires"),
        ("🔗", "Source officielle", f"[Page Scout CNEOS]({lien})"),
    ]
    return EmbedBuilder(
        category="geocroiseurs",
        # Clé technique historique conservée pour ne pas casser les traces,
        # les filtres et la déduplication. Le libellé visible, lui, est sûr.
        subcategory="impact_imminent",
        signal_label="CANDIDAT SOUS SURVEILLANCE",
        event_title=f"🛰️ {tdes} — CANDIDAT SOUS SURVEILLANCE",
        narrative=narrative,
        fields=fields,
        signal_level="📶",
        timestamp_text=timestamp_text or (
            "Données orbitales préliminaires — aucune confirmation"
        ),
        ref_id=ref_id,
        imminent=False,
        couleur=0xF39C12,
    )


# Nom historique conservé pour les imports existants. Le comportement a
# changé : ce gabarit ne présente plus jamais un impact comme certain.
impact_imminent_embed = candidat_scout_embed


def bolide_detecte_embed(
    date_fr: str,
    energie: str,
    hiroshimas: str,
    lieu: str,
    altitude: str,
    vitesse: str,
    comparaison: str,
    narrative: Optional[str] = None,
    timestamp_text: Optional[str] = None,
    ref_id: Optional[str] = None,
) -> EmbedBuilder:
    """💥 BOLIDE DÉTECTÉ — post-événement, énergie mesurée par capteurs.

    Source : fireball.api (rapports US Government sensors via CNEOS).
    Il s'agit d'une entrée atmosphérique observée (bolide), pas d'une
    prévision d'impact ni d'une confirmation d'impact au sol : le gabarit
    ne doit donc pas dire que la Terre a été « frappée ».
    """
    fields = [
        ("🕒", "Instant de l'entrée", date_fr),
        ("💥", "Énergie libérée", energie),
        ("💣", "Équivalent", hiroshimas),
        ("🌍", "Lieu", lieu),
        ("📏", "Altitude du maximum", altitude),
        ("⚡", "Vitesse d'entrée", vitesse),
        ("📜", "Échelle", comparaison),
    ]
    return EmbedBuilder(
        category="geocroiseurs",
        subcategory="bolide",
        signal_label="BOLIDE DANS L'ATMOSPHÈRE",
        event_title="💥 BOLIDE DÉTECTÉ — ENTRÉE ATMOSPHÉRIQUE",
        narrative=narrative or (
            "Un rocher interstellaire vient de se désintégrer dans notre "
            "atmosphère, et les capteurs du gouvernement américain "
            "l'ont mesuré : ce n'était PAS une illusion, l'énergie "
            "libérée est chiffrée ci-dessous. Ces données décrivent une "
            "entrée atmosphérique observée ; elles ne confirment pas un "
            "impact au sol. Le ciel a la mémoire courte — mais les "
            "instruments en gardent la trace : voilà pourquoi la "
            "Sentinelle écoute."
        ),
        fields=fields,
        signal_level="📶📶📶",
        timestamp_text=timestamp_text,
        ref_id=ref_id,
        imminent=False,
    )
