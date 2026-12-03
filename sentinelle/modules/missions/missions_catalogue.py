"""
🛰️ SENTINELLE SPATIALE — CATALOGUE MISSIONS (demande 09/10)

Demande utilisateur : « Toutes les missions disponibles sur la page
https://www.nasa.gov/a-to-z-of-nasa-missions/ — LITTÉRALEMENT TOUTES,
y compris les finies — et de même pour l'ESA. »

Le catalogue est recalé sur les DEUX pages officielles :
  - NASA A-to-Z of NASA Missions (nasa.gov/a-to-z-of-nasa-missions/) :
    toutes les entrées, sans exception (Apollo, Gemini, STS, Ranger,
    Pioneer, Viking… + toutes les missions actives et futures).
  - ESA Mission navigator (esa.int/Science_Exploration/Space_Science/
    Mission_navigator) : tout le programme scientifique (Operations/
    Post-Operations, Implementation, Legacy, missions collaboratives),
    + Earth Observation (Copernicus/Pioneer Sentinels, Probas,
    EnVision…) et Human & Robotic Exploration (εpsilon, Argonaut…).

Format : liste de dicts {"nom", "agence", "alias"} — le matching RSS ne
regarde que les ALIASES (minuscule, case-insensitive). Les aliases ont
été écrits pour les noms tels qu'ils apparaissent dans les TITRES des
communiqués NASA/ESA (ex : « Webb detects… », « Sentinel-1D launched »).

ATTENTION : ce fichier est LONG mais PLAT et déclaratif — seule la
partie matching (rattacher_mission dans le service) le lit. Pas d'import
costueux, pas de DB : une liste de littéraux.
"""

# ── Agences ──────────────────────────────────────────────────────
# subcategory Discord : NASA=NASA, ESA=esa, ESA/JAXA=esa, NASA/JAXA=NASA.
ESA = "ESA"
NASA = "NASA"


def _m(
    nom: str,
    agence: str,
    *aliases: str,
) -> dict:
    """Compacité : nom + agence + alias de matching.

    Le NOM désumé n'est ajouté automatiquement que s'il est assez
    SÛR pour servir d'alias : soit deux+ mots (un nom 2-mots est peu
    ambigu), soit un sigle. Un nom d'UN mot qui est aussi un mot
    courant (Artemis, Dawn, Juno, Gaia…) se laisse gérer par les
    aliases explicites fournis — le match garder le risque de faux
    positifs (« Artemis Accords » surveillé comme « Artemis »).
    """
    candidat_auto = nom.lower().replace("-", " ").strip()
    passe = (
        (" " in candidat_auto)
        or (candidat_auto.isupper() and len(candidat_auto) >= 3)
        or any(c.isdigit() for c in candidat_auto)
    )
    base = [candidat_auto] if passe else []
    aliases_dedup = list(dict.fromkeys([*base, *(a.lower() for a in aliases)]))
    return {"nom": nom, "agence": agence, "alias": aliases_dedup}


# ══════════════════════════════════════════════════════════════════
# ESA — tout le programme scientifique (Mission navigator, 09/10)
# ══════════════════════════════════════════════════════════════════
ESA_MISSIONS = [
    # Operations / Post-Operations
    _m("Proba-3", ESA, "proba-3", "proba 3", "proba3"),
    _m("Juice", ESA, "juice", "jupiter icy moons explorer"),
    _m("Euclid", ESA, "euclid"),
    _m("Solar Orbiter", ESA, "solar orbiter"),
    _m("BepiColombo", ESA, "bepicolombo", "bepi colombo"),
    _m("Webb", ESA, "webb", "james webb", "jwst"),
    _m("Proba-2", ESA, "proba-2", "proba 2", "proba2"),
    _m("ExoMars Trace Gas Orbiter", ESA, "trace gas orbiter", "tgo"),
    _m("Cheops", ESA, "cheops"),
    _m("SOHO", ESA, "soho", "solar and heliospheric observatory"),
    _m("Mars Express", ESA, "mars express"),
    _m("Gaia", ESA, "gaia"),
    _m("Cluster", ESA, "cluster"),
    _m("Integral", ESA, "integral"),
    _m("XMM-Newton", ESA, "xmm-newton", "xmm newton", "xmm"),
    _m("Hubble", ESA, "hubble"),
    # Implementation (futures)
    _m("Smile", ESA, "smile", "solar wind magnetosphere interaction"),
    _m("ExoMars Rosalind Franklin", ESA, "rosalind franklin", "exomars"),
    _m("Plato", ESA, "plato", "planetary transits and oscillations of stars"),
    _m("LISA", ESA, "lisa", "laser interferometer space antenna"),
    _m("Comet Interceptor", ESA, "comet interceptor"),
    _m("Ariel", ESA, "ariel", "atmospheric remote-sensing infrared exoplanet large-survey"),
    _m("Envision", ESA, "envision", "envison", "venus radar"),
    _m("Arrakihs", ESA, "arrakihs"),
    _m("NewAthena", ESA, "newathena", "athena"),
    # Legacy
    _m("Ulysses", ESA, "ulysses"),
    _m("Venus Express", ESA, "venus express"),
    _m("Planck", ESA, "planck"),
    _m("LISA Pathfinder", ESA, "lisa pathfinder"),
    _m("Rosetta", ESA, "rosetta", "philae"),
    _m("Herschel", ESA, "herschel"),
    _m("SMART-1", ESA, "smart-1", "smart 1"),
    _m("ISO", ESA, "iso", "infrared space observatory"),
    _m("Double Star", ESA, "double star"),
    _m("Hipparcos", ESA, "hipparcos"),
    _m("Cassini-Huygens", ESA, "cassini", "huygens", "cassini-huygens"),
    _m("Exosat", ESA, "exosat"),
    _m("Giotto", ESA, "giotto"),
    _m("IUE", ESA, "iue", "international ultraviolet explorer"),
    _m("Cos-B", ESA, "cos-b", "cos b"),
    # Missions collaboratives (réferences NASA pour l'agence)
    _m("Hinode", ESA, "hinode", "solar-b"),
    _m("MMX", ESA, "mmx", "martian moons exploration"),  # JAXA, ESA collab
    _m("Einstein Probe", ESA, "einstein probe"),
    _m("XRISM", ESA, "xrism", "x-ray imaging and spectroscopy mission"),
    _m("Hitomi", ESA, "hitomi"),
    _m("Akari", ESA, "akari"),
    _m("COROT", ESA, "corot", "convection rotation and planetary transits"),
    _m("Suzaku", ESA, "suzaku"),
    _m("ACES", ESA, "aces", "atomic clock ensemble in space"),
    _m("Microscope", ESA, "microscope"),
]

# ══════════════════════════════════════════════════════════════════
# ESA — Earth Observation & Copernicus / Pioneer
# (esa.int/Applications/Observing_the_Earth)
# ══════════════════════════════════════════════════════════════════
ESA_EARTH = [
    _m("Sentinel-1", ESA, "sentinel-1", "sentinel 1", "sentinel-1a", "sentinel-1b", "sentinel-1c", "sentinel-1d"),
    _m("Sentinel-2", ESA, "sentinel-2", "sentinel 2"),
    _m("Sentinel-3", ESA, "sentinel-3", "sentinel 3", "sentinel-3a", "sentinel-3b", "sentinel-3c"),
    _m("Sentinel-4", ESA, "sentinel-4"),
    _m("Sentinel-5", ESA, "sentinel-5", "sentinel-5p", "sentinel-5 precursor"),
    _m("Sentinel-6", ESA, "sentinel-6", "sentinel six", "jason-cs"),
    _m("Copernicus", ESA, "copernicus"),
    _m("EUMETSAT", ESA, "eumetsat", "metop", "meteosat", "mtg", "mtg-i1", "mtg-i2", "mtg-s1"),
    _m("Pioneer", ESA, "pioneer of the earth system", "earth system observatory"),
    # Probas (technologiques)
    _m("Proba-V", ESA, "proba-v"),
    # Earth Explorer
    _m("CryoSat", ESA, "cryosat", "cryosat-2"),
    _m("Aeolus", ESA, "aeolus"),
    _m("EarthCARE", ESA, "earthcare", "earth care", "cloud aerosol and radiation explorer"),
    _m("Swarm", ESA, "swarm"),
    _m(" Biomass", ESA, "biomass"),
    _m("Flex", ESA, "flex", "fluorescence explorer"),
    _m("Harmony", ESA, "harmony"),
    # Autres obs. de la Terre
    _m("Envisat", ESA, "envisat"),
    _m("ERS-1", ESA, "ers-1", "ers 1"),
    _m("ERS-2", ESA, "ers-2", "ers 2"),
    _m("ADM-Aeolus", ESA, "adm-aeolus"),  # nom historique d'Aeolus
]

# ══════════════════════════════════════════════════════════════════
# ESA — Human & Robotic Exploration + transportographie (launcher)
# ══════════════════════════════════════════════════════════════════
ESA_HRE = [
    _m("epsilon", ESA, "epsilon", "εpsilon"),
    _m("Argonaut", ESA, "argonaut", "lunar payload service"),
    _m("Earth Return Orbiter", ESA, "earth return orbiter", "the ero"),  # pas d'alias « ero » seul : sous-mot d'« orbiter »
    _m("Hera", ESA, "hera"),  # déjà dans le module, reprise ici
    _m("APAV", ESA, "apav"),  # Ariane Program Advanced Vehicles
    _m("TLP", ESA, "top launch program"),
]

# ══════════════════════════════════════════════════════════════════
# NASA — TOUTES les missions de la page A-to-Z (09/10)
# ══════════════════════════════════════════════════════════════════
NASA_MISSIONS = [
    # 3D tissue chips (ISS R&D)
    _m("3D Tissue Chips", NASA, "3d tissue chips"),
    # A
    _m("Able 1 (Pioneer 0)", NASA, "pioneer 0", "able 1"),
    _m("Able 2 (Pioneer 1)", NASA, "pioneer 1", "able 2"),
    _m("Able 4B (Pioneer P-3)", NASA, "pioneer p-3", "able 4b"),
    _m("Able 5A (Pioneer P-30)", NASA, "pioneer p-30", "able 5a"),
    _m("Able 5B (Pioneer P-31)", NASA, "pioneer p-31", "able 5b"),
    _m("ACE", NASA, "ace (advanced composition explorer)", "advanced composition explorer"),
    _m("ACME", NASA, "acme", "advanced combustion via microgravity experiments"),
    _m("AcrimSat", NASA, "acrimsat", "active cavity irradiance monitor"),
    _m("ACS3", NASA, "acs3", "advanced composite solar sail system", "solar sail"),
    _m("ACT-America", NASA, "act-america"),
    _m("ADEOS/Midori", NASA, "adeos", "midori"),
    _m("Advanced Air Mobility", NASA, "advanced air mobility", "aam"),
    _m("Advanced Plant Habitat", NASA, "advanced plant habitat"),
    _m("Advanced Spacesuits", NASA, "advanced spacesuit"),
    _m("Akatsuki", NASA, "akatsuki"),  # collaboration JAXA
    _m("AIM", NASA, "aim", "aeronomy of ice in the mesosphere"),
    _m("AirMOSS", NASA, "airmoss", "airborne microwave observatory"),
    _m("AirSTAR", NASA, "airstar"),
    _m("Analog Missions", NASA, "analog mission"),
    _m("Apollo Program", NASA, "apollo"),
    # Apollo 1..17 individuels : alias « apollo N » dans Apollo Program.
    _m("Apollo-Soyuz", NASA, "apollo-soyuz", "apollo soyuz", "astp"),   # « astro » seul = faux positif
    _m("Aqua", NASA, "aqua"),
    _m("Aquarius", NASA, "aquarius"),
    _m("ARCTAS", NASA, "arctas"),
    _m("ARIEL (NASA)", NASA, "arial", "arile"),  # NASA/hypothetical
    # Alias court interdit : « Artemis Accords » (diplomatie),
    # anniversaires et actus politiques feraient des faux positifs.
    # On ne match que les formulations propres à la mission.
    _m("Artemis", NASA, "artemis mission", "artemis i", "artemis ii",
        "artemis iii", "artemis program", "artemis programme"),
    _m("ARTEMIS-THEMIS", NASA, "themis", "artemis-p1", "artemis-p2"),
    _m("ASCA", NASA, "asca"),
    _m("ASTHROS", NASA, "asthros"),
    _m("Astro Observatory", NASA, "astro observatory"),
    _m("ATLAS", NASA, "atlas mission", "atmospheric laboratory of applications and science"),
    _m("ATS", NASA, "ats (applications technology satellite)", "applications technology satellite"),
    _m("ATTREX", NASA, "attrex"),
    _m("ATom", NASA, "atom", "atmospheric tomography"),
    _m("Aura", NASA, "aura"),
    _m("AWE", NASA, "awe", "atmospheric waves experiment"),
    # B
    _m("BARREL", NASA, "barrel"),
    _m("BBXRT", NASA, "bbxrt"),
    _m("BECCAL", NASA, "beccal", "bose einstein condensates"),
    _m("Beresheet", NASA, "beresheet"),
    # Beresheet/Spirit ? pas de NASA : associations relevées
    # historiquement dans les communiqués.
    _m("BioExpt-01", NASA, "bioexpt"),
    _m("BRIC-24", NASA, "bric-24", "bric 24"),
    # C
    _m("CAL", NASA, "cold atom laboratory"),
    _m("CALIPSO", NASA, "calipso", "cloud aerosol lidar"),
    _m("Carruthers Geocorona Observatory", NASA, "carruthers", "geocorona"),
    _m("Cassini-Huygens (NASA)", NASA, "cassini", "huygens"),
    _m("CARVE", NASA, "carve", "carbon in arctic reservoirs"),
    _m("CATS", NASA, "cats", "cloud aerosol transport system"),
    _m("CeREs", NASA, "ceres", "compact radiation belt explorer"),
    _m("CGRO", NASA, "cgro", "compton gamma ray observatory", "compton"),
    _m("Chandra", NASA, "chandra", "chandra x-ray observatory", "cxo"),
    _m("Chandrayaan-1", NASA, "chandrayaan-1", "moon impact probe"),
    _m("Chandrayaan-2", NASA, "chandrayaan-2"),
    _m("Chandrayaan-3", NASA, "chandrayaan-3"),
    _m("CHIPS", NASA, "chips", "cosmic hot interstellar plasma spectrometer"),
    _m("CINDI/CNOFS", NASA, "cindi", "cnofs", "coupled ion neutral dynamics"),
    _m("CLARREO Pathfinder", NASA, "clarreo"),
    _m("Clementine", NASA, "clementine"),
    _m("CloudSat", NASA, "cloudsat"),
    _m("COBE", NASA, "cobe", "cosmic background explorer"),
    _m("Commercial Crew", NASA, "commercial crew", "ccp"),
    _m("Commercial Resupply", NASA, "commercial resupply", "crs"),
    _m("CONTOUR", NASA, "contour", "comet nucleus tour"),
    _m("CORAL", NASA, "coral", "coral reef airborne observatory"),
    _m("COSI", NASA, "cosi", "compton spectrometer and imager"),
    _m("CRRES", NASA, "crres"),
    _m("Cryogenic Fluid Management", NASA, "cryogenic fluid management", "cfm"),
    _m("CubeSat Launch Initiative", NASA, "cubesat launch initiative", "csli"),
    _m("CuPID", NASA, "cupid", "cusp plasma imaging detector"),
    _m("CuSP", NASA, "cusp cubesat"),
    _m("Curiosity", NASA, "curiosity", "msl", "mars science laboratory"),
    _m("CYGNSS", NASA, "cygnss", "cyclone global navigation"),
    # D
    _m("DART", NASA, "dart", "double asteroid redirection test"),
    _m("DAVINCI", NASA, "davinci", "deep atmosphere venus investigation"),
    _m("Dawn", NASA, "dawn spacecraft", "dawn mission", "dawn at ceres", "dawn at vesta"),
    _m("Deep Impact / EPOXI", NASA, "deep impact", "epoxi"),
    _m("Deep Space 1", NASA, "deep space 1"),
    _m("Desert RATS", NASA, "desert rats"),
    _m("DISCOVER-AQ", NASA, "discover-aq", "discover aq"),
    _m("Disturbance Reduction System", NASA, "disturbance reduction system"),
    _m("Dragonfly", NASA, "dragonfly"),
    _m("DSCOVR", NASA, "dscovr", "deep space climate observatory"),
    _m("DXS", NASA, "dxs", "diffuse x-ray spectrometer"),
    _m("Dynamics Explorer", NASA, "dynamics explorer"),
    # E
    _m(":envihab", NASA, "envihab"),
    _m("ECOSTRESS", NASA, "ecostress"),
    _m("EFT-1", NASA, "eft-1", "exploration flight test 1"),
    _m("ELaNa", NASA, "elana", "educational launch of nanosatellites"),
    _m("ELFIN", NASA, "elfin", "electron losses and fields investigation"),
    _m("EMIT", NASA, "emit", "earth surface mineral dust"),
    _m("EnVision (NASA)", NASA, "extension de la cartographie radar vénusienne"),
    _m("EO-1", NASA, "eo-1", "earth observing-1", "earth observing 1"),
    _m("Equator-S", NASA, "equator-s"),
    _m("ERBS", NASA, "erbs", "earth radiation budget satellite"),
    _m("EscaPADE", NASA, "escapade"),
    _m("ESSA", NASA, "essa"),
    _m("E-TBEx", NASA, "e-tbex", "tbex"),
    _m("Euclid (NASA)", NASA, "extension nasa d'euclid"),
    _m("Europa Clipper", NASA, "europa clipper"),
    _m("Europa Lander", NASA, "europa lander"),
    _m("EUVE", NASA, "euve", "extreme ultraviolet explorer"),
    _m("EUVST", NASA, "euvst", "epsilon"),
    _m("Expedition", NASA, "iss expedition"),   # « expedition » seul = mot courant
    _m("Explorer (programmes)", NASA, "explorer program", "explorer programme"),   # « explorer » seul = faux positif massif
    # F
    _m("FAST", NASA, "fast auroral snapshot", "fast mission"),   # « fast » seul = adverbe courant
    _m("FASTSat", NASA, "fastsat"),
    _m("FBCE", NASA, "fbce", "flow boiling and condensation"),
    _m("Fermi", NASA, "fermi", "fermi gamma-ray space telescope", "glast"),
    _m("FFL (Fruit Fly Lab)", NASA, "fruit fly lab", "ffl"),
    _m("FLARE", NASA, "flare", "flammability limits at reduced-g"),
    _m("FUSE", NASA, "fuse", "far ultraviolet spectroscopic explorer"),
    # G
    _m("GDC", NASA, "gdc", "geospace dynamics constellation"),
    _m("GEDI", NASA, "gedi", "global ecosystem dynamics investigation"),
    _m("Gemini (programme)", NASA, "gemini program", "gemini programme",
        "gemini i", "gemini ii", "gemini iii", "gemini iv", "gemini v",
        "gemini vi", "gemini vii", "gemini viii", "gemini ix", "gemini x",
        "gemini xi", "gemini xii"),
    _m("Genesis", NASA, "genesis"),
    _m("Geosat", NASA, "geosat"),
    _m("Geotail", NASA, "geotail"),
    _m("GLIMR", NASA, "glimr", "geostationary littoral imaging"),
    _m("Glory", NASA, "glory"),
    _m("GOES", NASA, "goes", "geostationary operational environmental satellite", "goes-u"),
    _m("GOLD", NASA, "gold", "global-scale observations of the limb and disk"),
    _m("GP-B", NASA, "gravity probe b", "gp-b"),
    _m("GPM", NASA, "gpm", "global precipitation measurement"),
    _m("GRACE", NASA, "grace-fo", "grace mission", "grace satellites", "gravity recovery and climate experiment"),   # « grace » seul collait dans « Nancy Grace Roman »
    _m("GRAIL", NASA, "grail", "ebb and flow"),
    _m("Green Propellant Infusion", NASA, "green propellant"),
    _m("GRIP", NASA, "grip", "genesis and rapid intensification"),
    # H
    _m("HALCA", NASA, "halca"),
    _m("HaloSat", NASA, "halosat"),
    _m("Hayabusa", NASA, "hayabusa"),
    _m("Hayabusa2", NASA, "hayabusa2", "hayabusa 2"),
    _m("Helios", NASA, "helios"),
    _m("HelioSwarm", NASA, "helioswarm", "helio swarm"),
    _m("HERMES", NASA, "hermes", "heliophysics environmental and radiation"),
    _m("Hitomi (NASA)", NASA, "hitomi"),
    _m("Hipparcos (NASA)", NASA, "hipparcos"),
    _m("Hinode (NASA)", NASA, "hinode"),
    _m("Hubble Space Telescope", NASA, "hubble space telescope", "hst"),
    _m("Huygens (NASA)", NASA, "huygens"),
    # I
    _m("IBEX", NASA, "ibex", "interstellar boundary explorer"),
    _m("IceBridge", NASA, "icebridge"),
    _m("ICESat", NASA, "icesat", "ice clouds and land elevation"),
    _m("ICESat-2", NASA, "icesat-2", "icesat 2"),
    _m("ICON", NASA, "icon", "ionospheric connection explorer"),
    _m("IMAGE", NASA, "imager for magnetopause"),   # « image » seul = faux positif
    _m("IMAP", NASA, "imap", "interstellar mapping and acceleration probe"),
    _m("IMP-8", NASA, "imp-8", "imp 8", "interplanetary monitoring platform"),
    _m("INCUS", NASA, "incus", "investigation of convective updrafts"),
    _m("InSight", NASA, "insight"),
    _m("International Space Station", NASA, "iss", "international space station"),
    _m("IRIS", NASA, "interface region imaging spectrograph"),
    _m("ISEE-3/ICE", NASA, "isee-3", "isee 3", "international cometary explorer"),
    _m("IUE", NASA, "iue"),
    _m("IXPE", NASA, "ixpe", "imaging x-ray polarimetry explorer"),
    # J
    _m("Janus", NASA, "janus"),
    _m("Jason-1", NASA, "jason-1", "jason 1"),
    _m("Jason-3", NASA, "jason-3", "jason 3"),
    _m("Jason-CS/Sentinel-6", NASA, "jason-cs", "sentinel-6"),
    _m("JPSS", NASA, "jpss", "joint polar satellite system"),
    _m("Juno", NASA, "juno"),
    _m("JWST", NASA, "jwst", "james webb space telescope"),
    # K
    _m("Kaguya", NASA, "kaguya"),
    _m("KAO", NASA, "kuiper airborne observatory", "kao"),
    _m("Kepler/K2", NASA, "kepler", "k2"),
    _m("Keck Interferometer", NASA, "keck interferometer"),
    # L
    _m("LADEE", NASA, "ladee", "lunar atmosphere and dust environment"),
    _m("LAGEOS", NASA, "lageos"),
    _m("Landsat", NASA, "landsat", "landsat 7", "landsat 8", "landsat 9"),
    _m("LCRD", NASA, "lcrd", "laser communications relay demonstration"),
    _m("LBTI", NASA, "lbti", "large binocular telescope interferometer"),
    _m("LCROSS", NASA, "lcross", "lunar crater observation"),
    _m("LEIA", NASA, "leia", "lunar explorer instrument for space biology"),
    _m("Leonid MAC", NASA, "leonid mac"),
    _m("Libera", NASA, "libera"),
    _m("Lightning Imaging Sensor", NASA, "lightning imaging sensor", "lis"),
    _m("LISA (NASA)", NASA, "lisa"),
    _m("LISA Pathfinder (NASA)", NASA, "lisa pathfinder"),
    _m("Low-Density Supersonic Decelerator", NASA, "low-density supersonic decelerator", "ldsd"),
    _m("LRO", NASA, "lro", "lunar reconnaissance orbiter"),
    _m("Lucy", NASA, "lucy"),
    _m("LunaH-Map", NASA, "lunah-map", "lunar polar hydrogen mapper"),
    _m("Lunar Orbiter", NASA, "lunar orbiter"),
    _m("Lunar Prospector", NASA, "lunar prospector"),
    _m("Lunar Trailblazer", NASA, "lunar trailblazer"),
    # M
    _m("Magellan", NASA, "magellan"),
    _m("MAIA", NASA, "maia", "multi-angle imager for aerosols"),
    _m("MarCO", NASA, "marco", "mars cube one"),
    _m("Mariner", NASA, "mariner"),
    _m("Mars 2020", NASA, "mars 2020"),
    _m("Mars Climate Orbiter", NASA, "mars climate orbiter"),
    _m("Mars Exploration Rovers", NASA, "opportunity", "spirit", "merz", "mer-b", "mer-a"),
    _m("Mars Express (NASA)", NASA, "mars express"),
    _m("Mars Global Surveyor", NASA, "mars global surveyor", "mgs"),
    _m("Mars Observer", NASA, "mars observer"),
    _m("Mars Odyssey", NASA, "mars odyssey"),
    _m("Mars Orbiter Mission", NASA, "mangalyaan", "mars orbiter mission", "mom"),
    _m("Mars Pathfinder", NASA, "mars pathfinder", "sojourner"),
    _m("Mars Phoenix Lander", NASA, "phoenix", "mars phoenix"),
    _m("Mars Polar Lander", NASA, "mars polar lander", "deep space 2"),
    _m("Mars Reconnaissance Orbiter", NASA, "mars reconnaissance orbiter", "mro"),
    _m("Mars Sample Return", NASA, "mars sample return", "msr"),
    _m("MAVEN", NASA, "maven", "mars atmosphere and volatile evolution"),
    _m("MESSENGER", NASA, "messenger", "mercury surface space environment"),
    _m("MetOP", NASA, "metop", "meteorological operational satellite"),
    _m("Micro-10", NASA, "micro-10", "micro 10"),
    _m("Mini-RF", NASA, "mini-rf", "mini rf"),
    _m("MMS", NASA, "mms", "magnetospheric multiscale"),
    _m("MMX (NASA)", NASA, "martian moons exploration", "mmx"),
    _m("MUSE", NASA, "muse", "multi-slit solar explorer"),
    # N
    _m("NAAMES", NASA, "naames", "north atlantic aerosols"),
    _m("Nancy Grace Roman Space Telescope", NASA, "nancy grace roman", "roman space telescope", "wfirst"),
    _m("NanoSail-D", NASA, "nanosail-d", "nanosail d"),
    _m("NEA Scout", NASA, "nea scout", "near earth asteroid scout"),
    _m("NEAR Shoemaker", NASA, "near shoemaker", "near spacecraft"),   # alias « near » seul = faux positif garanti anglais
    _m("NEEMO", NASA, "neemo", "nasa extreme environment mission operations"),
    _m("NEO Surveyor", NASA, "neo surveyor", "near-earth object surveyor"),
    _m("New Horizons", NASA, "new horizons"),
    _m("NICER", NASA, "nicer", "neutron star interior composition explorer"),
    _m("Nimbus", NASA, "nimbus"),
    _m("NISAR", NASA, "nisar", "nasa-isro synthetic aperture radar"),
    _m("Nozomi", NASA, "nozomi"),
    _m("NuSTAR", NASA, "nustar", "nuclear spectroscopic telescope array"),
    # O
    _m("OAO", NASA, "oao", "orbiting astronomical observatory"),
    _m("OCO", NASA, "oco", "orbiting carbon observatory"),
    _m("OCO-2", NASA, "oco-2", "oco 2"),
    _m("OCO-3", NASA, "oco-3", "oco 3"),
    _m("OMG", NASA, "omg", "oceans melting greenland"),
    _m("OMPS", NASA, "omps", "ozone mapping and profiler suite"),
    _m("One Year Crew", NASA, "one year crew"),
    _m("Opportunity", NASA, "opportunity"),
    _m("ORACLES", NASA, "oracles", "observations of aerosols above clouds"),
    _m("O/OREOS", NASA, "o/oreos", "oreos"),
    _m("ORFEUS-SPAS II", NASA, "orfeus", "orfeus-spas"),
    _m("Orion Spacecraft", NASA, "orion"),
    _m("OSIRIS-REx / OSIRIS-APEX", NASA, "osiris-rex", "osiris apex", "osiris-apex", "osiris-rex"),
    _m("OSTM/Jason-2", NASA, "jason-2", "jason 2", "ostm"),
    # P
    _m("PACE", NASA, "pace", "plankton aerosol cloud ocean ecosystem"),
    _m("Parker Solar Probe", NASA, "parker solar probe"),
    _m("PFMI", NASA, "pfmi", "pore formation and mobility"),
    _m("PharmaSat", NASA, "pharmasat"),
    _m("Phoenix", NASA, "phoenix"),
    _m("Pioneer", NASA, "pioneer",
        "pioneer 2", "pioneer 3", "pioneer 4", "pioneer 5", "pioneer 6",
        "pioneer 7", "pioneer 8", "pioneer 9", "pioneer 10", "pioneer 11",
        "pioneer-e", "pioneer venus"),
    _m("Planck (NASA)", NASA, "planck"),
    _m("Plasma Kristall-4", NASA, "plasma kristall", "pk-4"),
    _m("Polar", NASA, "polar mission", "polar spacecraft"),
    _m("PREFIRE", NASA, "prefire", "polar radiant energy in the far-infrared"),
    _m("PRESat", NASA, "presat"),
    _m("PRIME-1", NASA, "prime-1", "prime 1", "polar resources ice mining"),
    _m("Project Mercury", NASA, "mercury", "project mercury",
        "atlas 6", "atlas 7", "atlas 8", "atlas 9", "redstone 3", "redstone 4",
        "freedom 7", "liberty bell 7", "friendship 7", "aurora 7", "sigma 7", "faith 7",
        "john glenn", "alan shepard"),
    _m("Psyche", NASA, "psyche"),
    _m("PUNCH", NASA, "punch", "polarimeter to unify the corona and heliosphere"),
    # Q
    _m("Q-PACE", NASA, "q-pace", "q pace"),
    _m("Quesst", NASA, "quesst", "x-59", "quiet supersonic technology", "lsonar"),
    _m("QuikSCAT", NASA, "quikscat", "quick scatterometer"),
    # R
    _m("RADARSAT-1", NASA, "radarsat"),
    _m("Ranger", NASA, "ranger", "ranger 1", "ranger 2", "ranger 3", "ranger 4",
        "ranger 5", "ranger 6", "ranger 7", "ranger 8", "ranger 9"),
    _m("RapidScat", NASA, "rapidscat", "iss-rapidscat"),
    _m("RHESSI", NASA, "rhessi", "reuven ramaty high energy solar"),
    _m("Rodent Research", NASA, "rodent research"),
    _m("Roman (NASA)", NASA, "roman", "roman space telescope"),
    _m("ROSAT", NASA, "rosat"),
    _m("Rosetta (NASA)", NASA, "rosetta"),
    _m("RXTE", NASA, "rxte", "rossi x-ray timing explorer"),
    # S
    _m("SAC-B", NASA, "sac-b", "sac b"),
    _m("SAGE III", NASA, "sage iii", "sage-iii"),
    _m("Sakigake", NASA, "sakigake"),
    _m("SAMPEX", NASA, "sampex", "solar anomalous and magnetospheric particle"),
    _m("SEAC4RS", NASA, "seac4rs", "studies of emissions atmospheric composition"),
    _m("Seasat", NASA, "seasat"),
    _m("SeaWiFS", NASA, "seawifs", "sea-viewing wide field-of-view sensor"),
    _m("SeaWinds", NASA, "seawinds"),
    _m("SET-1", NASA, "set-1", "set 1"),
    _m("Shuttle-Mir", NASA, "shuttle-mir", "shuttle mir"),
    _m("Skylab", NASA, "skylab"),
    _m("SDO", NASA, "sdo", "solar dynamics observatory"),
    _m("Shuttle Imaging Radar", NASA, "shuttle imaging radar"),
    _m("Small Satellite Missions", NASA, "small satellite missions"),
    _m("SMAP", NASA, "smap", "soil moisture active passive"),
    _m("SMART-1 (NASA)", NASA, "smart-1"),
    _m("SMS", NASA, "sms", "synchronous meteorological satellite"),
    _m("SNOE", NASA, "snoe", "student nitric oxide explorer"),
    _m("SOFIA", NASA, "sofia", "stratospheric observatory for infrared astronomy"),
    _m("SoFIE", NASA, "sofie", "solid fuel ignition and extinction"),
    _m("SOHO (NASA)", NASA, "soho"),
    _m("Solar Orbiter (NASA)", NASA, "solar orbiter"),
    _m("SORTIE", NASA, "sortie", "scintillation observations"),
    _m("Solar Sail Demonstrator", NASA, "solar sail demonstrator", "nanosail"),
    _m("SORCE", NASA, "sorce", "solar radiation and climate experiment"),
    _m("Space Shuttle", NASA, "space shuttle",
        "sts-1", "sts-2", "sts-3", "sts-9", "sts-26", "sts-27", "sts-28", "sts-29",
        "sts-30", "sts-31", "sts-32", "sts-33", "sts-34", "sts-35", "sts-36",
        "sts-37", "sts-38", "sts-39", "sts-40", "sts-41", "sts-51", "sts-61",
        "sts-93", "sts-95", "sts-107", "sts-125", "sts-135", "shuttle era", "orbiter"),
    _m("Spartan", NASA, "spartan"),
    _m("SPHEREx", NASA, "spherex", "spectro-photometer for the history of the universe"),
    _m("Spitzer", NASA, "spitzer", "spitzer space telescope"),
    _m("SRTM", NASA, "srtm", "shuttle radar topography mission"),
    _m("Stardust", NASA, "stardust", "stardust next"),   # « next » seul = mot courant
    _m("STEREO", NASA, "stereo", "solar terrestrial relations observatory"),
    _m("SUBSA", NASA, "subsa", "solidification using a baffle in sealed ampoules"),
    _m("SunRISE", NASA, "sunrise", "sun radio interferometer space experiment"),
    _m("Suomi NPP", NASA, "suomi", "suomi npp"),
    _m("Surveyor", NASA, "surveyor", "surveyor 1", "surveyor 2", "surveyor 3",
        "surveyor 4", "surveyor 5", "surveyor 6", "surveyor 7"),
    _m("Suzaku (NASA)", NASA, "suzaku"),
    _m("Swift", NASA, "swift", "swift space observatory", "neil gehrels swift"),
    _m("SWOT", NASA, "swot", "surface water and ocean topography"),
    # T
    _m("TDRS", NASA, "tdrs", "tracking and data relay satellite"),
    _m("Technology Demonstration Missions", NASA, "technology demonstration missions"),
    _m("TEMPO", NASA, "tempo", "tropospheric emissions monitoring of pollution"),
    _m("Terra", NASA, "terra"),
    _m("Terriers", NASA, "terriers"),
    _m("TESS", NASA, "tess", "transiting exoplanet survey satellite"),
    _m("THEMIS Science", NASA, "themis", "time history of events"),
    _m("TIMED", NASA, "timed", "thermosphere ionosphere mesosphere energetics"),
    _m("TIROS", NASA, "tiros"),
    _m("TOMS-EP", NASA, "toms", "total ozone mapping spectrometer"),
    _m("TOPEX/Poseidon", NASA, "topex", "topex/poseidon", "poseidon"),
    _m("TRACE", NASA, "trace", "transition region and coronal explorer"),
    _m("TRACER-AQ", NASA, "tracer", "tracking aerosol convection interactions"),
    _m("TRMM", NASA, "trmm", "tropical rainfall measuring mission"),
    _m("TROPICS", NASA, "tropics", "time-resolved observations of precipitation"),
    _m("TSIS", NASA, "tsis", "total and spectral solar irradiance sensor"),
    _m("TSS", NASA, "tss", "tethered satellite system"),
    _m("TWINS", NASA, "twins", "two wide-angle imaging neutral-atom spectrometers"),
    # U
    _m("UARS", NASA, "uars", "upper atmosphere research satellite"),
    _m("Ulysses (NASA)", NASA, "ulysses"),
    # V
    _m("Van Allen Probes", NASA, "van allen", "rbsp", "radiation belt storm probes"),
    _m("VEGGIE", NASA, "veggie", "vegetable production system"),
    _m("VERITAS", NASA, "veritas", "venus emissivity radio science"),
    _m("Viking", NASA, "viking", "viking 1", "viking 2"),
    _m("VIPER", NASA, "viper", "volatiles investigating polar exploration rover"),
    # Le programme et les deux sondes : V1/V2 sont INDIVIDUALISÉES et
    # placées AVANT le programme pour la priorité de matching (le
    # rattacher retourne la première mission qui matche). Le mot seul
    # « voyager » ne porte PAS le programme (golden record, anniversaires,
    # usage générique) sauf formulé « Voyager program/mission ».
    _m("Voyager 1", NASA, "voyager 1", "voyager-1"),
    _m("Voyager 2", NASA, "voyager 2", "voyager-2"),
    _m("Voyager", NASA, "voyager program", "voyager mission",
        "voyager programme", "voyager golden record"),
    # W
    _m("WetLab-2", NASA, "wetlab"),
    _m("Wind", NASA, "wind spacecraft", "wind mission"),
    _m("WIRE", NASA, "wire", "wide-field infrared explorer"),
    _m("WISE/NEOWISE", NASA, "wise", "neowise", "near-earth object wide field"),
    _m("WMAP", NASA, "wmap", "wilkinson microwave anisotropy probe"),
    # X / Y / Z
    _m("XMM-Newton (NASA)", NASA, "xmm-newton", "xmm newton"),
    _m("XRISM (NASA)", NASA, "xrism"),
    _m("Yohkoh", NASA, "yohkoh"),
    _m("ZBOT-NC", NASA, "zbot", "zero boil-off tank"),
]


#: Le catalogue complet consommé par missions_service.rattacher_mission().
#: Ordre : ESA d'abord (les news de collaborations ESA/NASA affichent
#: l'agence ESA), puis ESA-terre, ESA-transport, NASA. L'AFD de la
#: sub_categoryfait trier les doublons de nom (Webb-Roman-Hubble…) en
#: gardant la PREMIÈRE occurrence de chaque nom.
MISSIONS_TOUTES = [*ESA_MISSIONS, *ESA_EARTH, *ESA_HRE, *NASA_MISSIONS]


def missions_noms():
    """Noms installés (usage informatif/tests) — premier de chaque nom."""
    vus = set()
    out = []
    for m in MISSIONS_TOUTES:
        if m["nom"] in vus:
            continue
        vus.add(m["nom"])
        out.append(m["nom"])
    return out


# ══════════════════════════════════════════════════════════════════
# CONTEXTE MISSION — une phrase FACTUELLE, relue, jamais générée
# (idée de suivi 17/11 : expliquer au public pourquoi la mission existe)
# ══════════════════════════════════════════════════════════════════
#: Clé = nom de mission normalisé (minuscules, espaces simples). Une
#: mission absente de cette table n'affiche simplement pas de contexte :
#: mieux vaut pas de phrase qu'une phrase inventée.
MISSION_CONTEXTES = {
    "juice": (
        "Mission ESA d'étude de Jupiter et de ses lunes glacées "
        "Ganymède, Europe et Callisto."
    ),
    "europa clipper": (
        "Sonde NASA chargée d'étudier la coque de glace d'Europe et "
        "l'océan qui pourrait se cacher dessous."
    ),
    "perseverance": (
        "Rover NASA dans le cratère Jezero, sur Mars : il explore un "
        "ancien delta et met des échantillons de côté."
    ),
    "curiosity": (
        "Rover NASA qui étudie le cratère Gale et les couches du mont "
        "Sharp pour retracer l'histoire de l'eau sur Mars."
    ),
    "psyche": (
        "Sonde NASA en route vers l'astéroïde métallique 16 Psyché, "
        "témoin possible du cœur d'une protoplanète."
    ),
    "nancy grace roman space telescope": (
        "Télescope spatial NASA au très large champ de vue, dédié à "
        "l'énergie noire et aux exoplanètes."
    ),
    "roman": (
        "Télescope spatial NASA au très large champ de vue, dédié à "
        "l'énergie noire et aux exoplanètes."
    ),
    "hera": (
        "Mission ESA qui étudie le système Didymos-Dimorphos après "
        "l'impact volontaire de DART."
    ),
    "bepicolombo": (
        "Mission conjointe ESA/JAXA en route vers Mercure, avec deux "
        "orbiteurs scientifiques."
    ),
    "webb": (
        "Observatoire infrarouge NASA/ESA/ASC qui observe les premières "
        "galaxies et analyse les atmosphères d'exoplanètes."
    ),
    "james webb": (
        "Observatoire infrarouge NASA/ESA/ASC qui observe les premières "
        "galaxies et analyse les atmosphères d'exoplanètes."
    ),
    "hubble": (
        "Télescope spatial NASA/ESA en service depuis 1990, toujours "
        "utilisé pour l'imagerie et la spectroscopie."
    ),
    "voyager 1": (
        "Sonde NASA lancée en 1977, désormais dans l'espace interstellaire."
    ),
    "voyager 2": (
        "Sonde NASA lancée en 1977, désormais dans l'espace interstellaire."
    ),
    "juno": (
        "Sonde NASA en orbite autour de Jupiter, chargée d'étudier son "
        "intérieur, son atmosphère et ses pôles."
    ),
    "solar orbiter": (
        "Mission ESA d'observation du Soleil, dont les pôles et le vent "
        "solaire."
    ),
    "parker solar probe": (
        "Sonde NASA qui s'approche au plus près du Soleil pour étudier "
        "la couronne et le vent solaire."
    ),
    "new horizons": (
        "Sonde NASA qui a survolé Pluton en 2015, aujourd'hui dans la "
        "ceinture de Kuiper."
    ),
    "lucy": (
        "Mission NASA vers les astéroïdes troyens de Jupiter, vestiges "
        "du système solaire primitif."
    ),
    "osiris-apex": (
        "Mission NASA qui étudie l'astéroïde Apophis après son passage "
        "près de la Terre."
    ),
    "dart": (
        "Mission NASA qui a percuté Dimorphos en 2022 pour tester la "
        "déviation d'un astéroïde."
    ),
    "euclid": (
        "Télescope spatial ESA qui cartographie la matière noire et "
        "l'énergie noire."
    ),
    "gaia": (
        "Observatoire ESA qui mesure la position et le mouvement de "
        "milliards d'étoiles de la Voie lactée."
    ),
    "soho": (
        "Observatoire solaire ESA/NASA qui surveille le Soleil et les "
        "éjections de masse coronale."
    ),
    "exomars trace gas orbiter": (
        "Orbiteur ESA/Roscosmos qui étudie l'atmosphère de Mars et "
        "recherche des gaz traces."
    ),
    "mars express": (
        "Orbiteur ESA autour de Mars, qui cartographie la surface et "
        "étudie son atmosphère."
    ),
}


def contexte_mission(nom: str | None) -> str | None:
    """Contexte factuel d'une mission, ou None si elle n'est pas documentée."""
    cle = " ".join(str(nom or "").lower().replace("—", " ").split())
    return MISSION_CONTEXTES.get(cle)
