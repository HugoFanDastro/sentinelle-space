"""Catalogue court de sources institutionnelles et de faits prévalidés.

Chaque entrée est volontairement compacte : URL, titre, organisme, date de
consultation, extrait et localisateur. Les extraits sont des citations
courtes des pages publiques, conservées pour rendre la vérification
reproductible sans stocker le document complet.

Les faits ci-dessous ne sont pas des vérités générées : ils sont rédigés et
relus localement. Gemini ne reçoit qu'un fait à la fois et ne peut pas
ajouter de valeur numérique absente de `valeurs`.
"""

from __future__ import annotations

from datetime import date

CONSULTE_LE = "2026-11-30"

SOURCES = {
    "nasa_parker": {
        "source_id": "nasa_parker",
        "titre": "Parker Solar Probe Primed for Next Close Solar Approach",
        "organisme": "NASA",
        "url": "https://science.nasa.gov/blogs/parker-solar-probe/2025/03/21/parker-solar-probe-primed-for-next-close-solar-approach",
        "consulte_le": CONSULTE_LE,
        "extrait": (
            "Parker Solar Probe is zooming through its 23rd science-gathering "
            "solar encounter. The spacecraft will also equal its record-setting "
            "flyby speed of 430,000 miles per hour (692,000 kilometers per "
            "hour) — a mark set during its latest close approach on Dec. 24."
        ),
        "localisateur": "blog Parker Solar Probe du 21 mars 2025, paragraphe sur la vitesse record",
        "qualification": "record instrumental",
    },
    "nasa_webb": {
        "source_id": "nasa_webb",
        "titre": "James Webb Space Telescope — Fact Sheet",
        "organisme": "NASA",
        "url": "https://science.nasa.gov/mission/webb/fact-sheet",
        "consulte_le": CONSULTE_LE,
        "extrait": (
            "Launch Date: December 25, 2021. Diameter of Primary Mirror: "
            "6.5 m (21.3 ft) approximately. Number of Primary Mirror "
            "Segments: 18. The cold side is approximately -388F (-233C)."
        ),
        "localisateur": "tableau « Key Facts », lignes lancement, miroir et température",
        "qualification": "mesure",
    },
    "nasa_sun": {
        "source_id": "nasa_sun",
        "titre": "Sun Fact Sheet",
        "organisme": "NASA",
        "url": "https://nssdc.gsfc.nasa.gov/planetary/factsheet/sunfact.html",
        "consulte_le": CONSULTE_LE,
        "extrait": (
            "Photosphere Composition: Major elements: H - 90.965%, "
            "He - 8.889%. The Sun is about 93 million miles (150 million "
            "kilometers) from Earth; light takes about 8 minutes and 20 "
            "seconds to reach us."
        ),
        "localisateur": "sections « Solar Atmosphere » et « Sun/Earth Comparison »",
        "qualification": "mesure",
    },
    "nasa_planets": {
        "source_id": "nasa_planets",
        "titre": "About the Planets",
        "organisme": "NASA",
        "url": "https://science.nasa.gov/solar-system/planets",
        "consulte_le": CONSULTE_LE,
        "extrait": (
            "Our solar system has eight planets: Mercury, Venus, Earth, "
            "Mars, Jupiter, Saturn, Uranus, and Neptune. There are five "
            "officially recognized dwarf planets in our solar system."
        ),
        "localisateur": "introduction et compteur « 8 Planets »",
        "qualification": "definition",
    },
    "nasa_hubble": {
        "source_id": "nasa_hubble",
        "titre": "Hubble Observatory",
        "organisme": "NASA",
        "url": "https://science.nasa.gov/mission/hubble/observatory",
        "consulte_le": CONSULTE_LE,
        "extrait": (
            "Launched on April 24, 1990 aboard the space shuttle Discovery, "
            "Hubble orbits roughly 300 miles (483 km) above Earth's surface. "
            "Its nearly 8 foot (2.4 meter) primary mirror is smaller than "
            "those of many professional Earth-based observatories."
        ),
        "localisateur": "section « Hubble Observatory », premier paragraphe",
        "qualification": "mesure",
    },
    "nasa_apollo11": {
        "source_id": "nasa_apollo11",
        "titre": "Apollo 11",
        "organisme": "NASA",
        "url": "https://www.nasa.gov/mission/apollo-11/",
        "consulte_le": CONSULTE_LE,
        "extrait": (
            "Apollo 11 was the first crewed Moon landing. On July 20, 1969, "
            "Neil Armstrong and Buzz Aldrin landed the Lunar Module Eagle "
            "on the Moon while Michael Collins remained in lunar orbit."
        ),
        "localisateur": "page de mission, résumé historique",
        "qualification": "observation",
    },
    "nasa_osiris": {
        "source_id": "nasa_osiris",
        "titre": "OSIRIS-REx",
        "organisme": "NASA",
        "url": "https://science.nasa.gov/mission/osiris-rex/",
        "consulte_le": CONSULTE_LE,
        "extrait": (
            "OSIRIS-REx traveled to near-Earth asteroid Bennu and returned a "
            "sample to Earth on Sept. 24, 2023. The sample is being studied "
            "to learn about the early solar system and the ingredients for life."
        ),
        "localisateur": "page de mission, résumé de la mission",
        "qualification": "observation",
    },
    "esa_euclid": {
        "source_id": "esa_euclid",
        "titre": "Euclid",
        "organisme": "ESA",
        "url": "https://www.esa.int/Science_Exploration/Space_Science/Euclid",
        "consulte_le": CONSULTE_LE,
        "extrait": (
            "Euclid is a European Space Agency mission designed to map the "
            "geometry of the dark Universe. It was launched on 1 July 2023 "
            "and observes billions of galaxies to study dark matter and "
            "dark energy."
        ),
        "localisateur": "page mission Euclid, résumé",
        "qualification": "prevision",
    },
    "nasa_enceladus": {
        "source_id": "nasa_enceladus",
        "titre": "Enceladus",
        "organisme": "NASA",
        "url": "https://science.nasa.gov/saturn/moons/enceladus/",
        "consulte_le": CONSULTE_LE,
        "extrait": (
            "Enceladus is an ocean world. Plumes of water vapor and ice "
            "erupt from its south polar region; Cassini flew through them "
            "and detected salts and organic molecules."
        ),
        "localisateur": "page lune de Saturne, sections océan et panaches",
        "qualification": "observation",
    },
    "nasa_universe": {
        "source_id": "nasa_universe",
        "titre": "Universe — NASA Science",
        "organisme": "NASA",
        "url": "https://science.nasa.gov/universe/",
        "consulte_le": CONSULTE_LE,
        "extrait": (
            "The universe is everything. It includes all of space, and all "
            "the matter and energy that space contains. Galaxies, stars, "
            "nebulae and black holes are among the objects studied by "
            "astronomers."
        ),
        "localisateur": "page d'introduction « Universe », premier paragraphe",
        "qualification": "definition",
    },
    "nasa_solar_system": {
        "source_id": "nasa_solar_system",
        "titre": "Solar System — NASA Science",
        "organisme": "NASA",
        "url": "https://science.nasa.gov/solar-system/",
        "consulte_le": CONSULTE_LE,
        "extrait": (
            "The solar system has one star, eight planets, five officially "
            "recognized dwarf planets, hundreds of moons, and millions of "
            "asteroids and comets. It is located in the Milky Way galaxy."
        ),
        "localisateur": "page d'introduction « Solar System »",
        "qualification": "definition",
    },
    "nasa_mars2020": {
        "source_id": "nasa_mars2020",
        "titre": "Mars 2020: Perseverance Rover",
        "organisme": "NASA",
        "url": "https://science.nasa.gov/mission/mars-2020-perseverance/",
        "consulte_le": CONSULTE_LE,
        "extrait": (
            "NASA's Perseverance rover landed in Jezero Crater on Feb. 18, "
            "2021. The rover is searching for signs of ancient microbial "
            "life and collecting samples for possible return to Earth."
        ),
        "localisateur": "page de mission, résumé et date d'atterrissage",
        "qualification": "observation",
    },
    "nasa_voyager": {
        "source_id": "nasa_voyager",
        "titre": "Voyager 1 and 2",
        "organisme": "NASA",
        "url": "https://science.nasa.gov/mission/voyager/",
        "consulte_le": CONSULTE_LE,
        "extrait": (
            "The Voyager spacecraft launched in 1977. Voyager 1 crossed the "
            "heliopause in 2012 and is now in interstellar space, carrying "
            "the Golden Record."
        ),
        "localisateur": "page de mission, résumé historique",
        "qualification": "observation",
    },
    "nasa_aurora": {
        "source_id": "nasa_aurora",
        "titre": "Auroras — NASA Science",
        "organisme": "NASA",
        "url": "https://science.nasa.gov/sun/auroras/",
        "consulte_le": CONSULTE_LE,
        "extrait": (
            "Auroras are the result of interactions between the Sun's solar "
            "wind and Earth's magnetic field. Charged particles collide with "
            "gases in Earth's atmosphere and produce light near the poles."
        ),
        "localisateur": "page « Auroras », introduction",
        "qualification": "observation",
    },
    "nist_speed": {
        "source_id": "nist_speed",
        "titre": "The Speed of Light",
        "organisme": "NIST",
        "url": "https://www.nist.gov/si-redefinition/speed-light",
        "consulte_le": CONSULTE_LE,
        "extrait": (
            "The speed of light in vacuum, commonly denoted c, is a "
            "universal physical constant important in many areas of physics. "
            "Its exact value is defined as 299,792,458 metres per second."
        ),
        "localisateur": "page « The Speed of Light », définition",
        "qualification": "definition",
    },
    "ligo": {
        "source_id": "ligo",
        "titre": "LIGO — Gravitational Waves",
        "organisme": "LIGO",
        "url": "https://www.ligo.org/science/Publication-GW150914/index.php",
        "consulte_le": CONSULTE_LE,
        "extrait": (
            "LIGO is a laser interferometer designed to detect gravitational "
            "waves. The first direct detection, GW150914, came from the "
            "merger of two black holes."
        ),
        "localisateur": "page de la publication GW150914, résumé",
        "qualification": "observation",
    },
    "cnsa_change4": {
        "source_id": "cnsa_change4",
        "titre": "China declares Chang'e-4 mission complete success",
        "organisme": "CNSA",
        "url": "https://www.cnsa.gov.cn/english/n6465652/n6465653/c6805233/content.html",
        "consulte_le": CONSULTE_LE,
        "extrait": (
            "China announced Friday that the Chang'e-4 mission, which realized "
            "the first-ever soft-landing on the far side of the moon, was a "
            "complete success. The Chang'e-4 probe touched down on the Von "
            "Karman Crater in the South Pole-Aitken Basin on Jan. 3, with the "
            "rover driving onto the lunar surface late that night."
        ),
        "localisateur": "article CNSA du 15 janvier 2019, premier paragraphe",
        "qualification": "observation",
    },
}

#: Faits utilisables par la génération. `valeurs` est la seule liste de
#: nombres autorisés dans le texte reformulé. `annees` n'est pas vérifiée
#: automatiquement : les dates sont fournies dans le prompt et contrôlées
#: par la revue du catalogue.
FAITS = (
    {
        "fait_id": "parker_record_2024",
        "source_id": "nasa_parker",
        "domaine": "exploration spatiale",
        "difficulte": "intermediaire",
        "indice_source": "Parker Solar Probe",
        "enonce": (
            "Parker Solar Probe est l'objet construit par l'humanité le plus "
            "rapide. Lors de son approche rapprochée du 24 décembre 2024, "
            "elle a atteint environ 692 000 km/h (430 000 mph) par rapport "
            "au Soleil. Ce record instrumental a été égalé lors de passages "
            "ultérieurs, sans être dépassé à ce jour."
        ),
        "valeurs": [
            {"valeur": 692000, "unite": "km/h", "alias": [{"valeur": 430000, "unite": "mph"}]},
        ],
        "annees": [2023, 2024],
    },
    {
        "fait_id": "webb_miroir_2021",
        "source_id": "nasa_webb",
        "domaine": "instrumentation",
        "difficulte": "decouverte",
        "indice_source": "James Webb Space Telescope",
        "enonce": (
            "Le miroir primaire du James Webb Space Telescope mesure environ "
            "6,5 mètres et comporte 18 segments. Le télescope a été lancé le "
            "25 décembre 2021 ; son côté froid atteint environ -233 °C."
        ),
        "valeurs": [
            {"valeur": 6.5, "unite": "m", "tolerance": 0.02},
            {"valeur": -233, "unite": "°C", "tolerance": 0.02},
        ],
        "annees": [2021],
    },
    {
        "fait_id": "soleil_lumiere_8min",
        "source_id": "nasa_sun",
        "domaine": "astrophysique",
        "difficulte": "decouverte",
        "indice_source": "Sun",
        "enonce": (
            "La lumière du Soleil met environ 8 minutes et 20 secondes pour "
            "atteindre la Terre, soit un peu plus de 8 minutes pour parcourir "
            "environ 150 millions de kilomètres. Le Soleil est surtout composé "
            "d'hydrogène et d'hélium."
        ),
        "valeurs": [
            {"valeur": 150_000_000, "unite": "km", "tolerance": 0.02},
            {"valeur": 8.3, "unite": "min", "alias": [{"valeur": 20, "unite": "s"}], "tolerance": 0.05},
        ],
        "annees": [],
    },
    {
        "fait_id": "systeme_solaire_huit_planetes",
        "source_id": "nasa_planets",
        "domaine": "planetologie",
        "difficulte": "decouverte",
        "indice_source": "eight planets",
        "enonce": (
            "Le Système solaire compte huit planètes depuis la définition de "
            "l'Union astronomique internationale en 2006 : Mercure, Vénus, "
            "la Terre, Mars, Jupiter, Saturne, Uranus et Neptune. Pluton est "
            "classée parmi les planètes naines."
        ),
        "valeurs": [],
        "annees": [2006],
    },
    {
        "fait_id": "hubble_miroir_1990",
        "source_id": "nasa_hubble",
        "domaine": "histoire des missions",
        "difficulte": "decouverte",
        "indice_source": "Hubble",
        "enonce": (
            "Hubble a été lancé le 24 avril 1990 par la navette Discovery. "
            "Son miroir primaire mesure environ 2,4 mètres et il orbite à "
            "environ 483 kilomètres au-dessus de la Terre."
        ),
        "valeurs": [
            {"valeur": 2.4, "unite": "m", "tolerance": 0.02},
            {"valeur": 483, "unite": "km", "tolerance": 0.02},
        ],
        "annees": [1990],
    },
    {
        "fait_id": "apollo11_1969",
        "source_id": "nasa_apollo11",
        "domaine": "histoire des missions",
        "difficulte": "decouverte",
        "indice_source": "Apollo 11",
        "enonce": (
            "Apollo 11 est la première mission habitée à s'être posée sur la "
            "Lune. Le 20 juillet 1969, Neil Armstrong et Buzz Aldrin ont "
            "aluni dans le module Eagle pendant que Michael Collins restait "
            "en orbite lunaire."
        ),
        "valeurs": [],
        "annees": [1969],
    },
    {
        "fait_id": "osiris_rex_bennu",
        "source_id": "nasa_osiris",
        "domaine": "exploration spatiale",
        "difficulte": "intermediaire",
        "indice_source": "OSIRIS-REx",
        "enonce": (
            "OSIRIS-REx a rapporté sur Terre, le 24 septembre 2023, un "
            "échantillon de l'astéroïde Bennu. La mission visait à étudier "
            "les origines du Système solaire et les ingrédients de la vie."
        ),
        "valeurs": [],
        "annees": [2023],
    },
    {
        "fait_id": "euclid_2023",
        "source_id": "esa_euclid",
        "domaine": "cosmologie",
        "difficulte": "avance",
        "indice_source": "Euclid",
        "enonce": (
            "Euclid est une mission de l'Agence spatiale européenne lancée "
            "le 1er juillet 2023. Elle cartographie des milliards de galaxies "
            "pour étudier la matière noire et l'énergie noire."
        ),
        "valeurs": [],
        "annees": [2023],
    },
    {
        "fait_id": "encelade_ocean",
        "source_id": "nasa_enceladus",
        "domaine": "planetologie",
        "difficulte": "intermediaire",
        "indice_source": "Enceladus",
        "enonce": (
            "Encelade, lune de Saturne, possède un océan sous sa glace. Des "
            "panaches de vapeur d'eau et de glace s'échappent de sa région "
            "polaire sud ; la sonde Cassini les a traversés et y a détecté "
            "des sels et des molécules organiques."
        ),
        "valeurs": [],
        "annees": [],
    },
)


def source_pour_fait(fait: dict) -> dict:
    return SOURCES[fait["source_id"]]


def faits_source(fait_ids: set[str] | None = None) -> list[dict]:
    """Faits du catalogue, éventuellement filtrés par identifiants déjà vus."""
    exclus = fait_ids or set()
    return [fait for fait in FAITS if fait["fait_id"] not in exclus]


def date_consultation() -> date:
    return date.fromisoformat(CONSULTE_LE)
