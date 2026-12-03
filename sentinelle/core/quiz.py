"""Quiz quotidien : trois questions par membre, avec mémoire des réponses.

Chaque membre a sa propre sélection quotidienne, figée dans
`quiz_sessions` : répondre à la première question ne change pas les deux
autres en cours de journée.

Mémoire (`quiz_etats`) :
  - une question réussie une fois n'est plus jamais reposée au membre ;
  - une question ratée est reprogrammée `DELAI_REVISION_JOURS` jours plus
    tard (3 jours), puis prioritaire face aux questions neuves ;
  - une question posée sans réponse peut revenir un autre jour, sans
    bloquer la découverte des questions neuves.

Les 42 questions statiques vivent ici, sans appel réseau. Le job `quiz`
peut en plus demander un lot à Gemini lorsque la banque est basse ; les
questions générées sont validées puis stockées dans `quiz_questions`, et
partagées entre tous les membres. `/quiz` reste une commande de lecture
BDD seule : elle n'appelle jamais Gemini.

Récompenses : 5 XP par bonne réponse, +5 XP si les trois sont bonnes.
Aucune mauvaise réponse ne retire d'XP.
"""

import asyncio
from datetime import date, datetime, timedelta
import json
import logging
import random
import uuid

import discord

from sentinelle.core import database as db
from sentinelle.core import evenements
from sentinelle.core import niveaux
from sentinelle.core import niveaux_activite
from sentinelle.core import niveaux_public
from sentinelle.core import quetes
from sentinelle.core import scientific_content as sc
from sentinelle.core import scientific_sources as ss
from sentinelle.core import salons_staff

logger = logging.getLogger(__name__)

NB_QUESTIONS = 3
XP_BONNE = 5
XP_SANS_FAUTE = 5
LETTRES = ("A", "B", "C", "D")

#: Délai avant de reposer une question ratée.
DELAI_REVISION_JOURS = 3

#: En dessous de ce stock total, le job quotidien demande un lot à Gemini.
#: 96 laisse plusieurs jours de réserves : un seul lot initial ne suffit
#: pas, sinon la banque reste à 50 et un membre qui maîtrise tout n'aurait
#: plus jamais de nouvelle question.
SEUIL_REAPPRO = 96
LOT_REAPPRO = 12

#: Sources et difficultés des 42 questions historiques. Elles restent
#: inchangées dans la banque ; les métadonnées sont ajoutées à la lecture
#: pour ne pas modifier les identifiants ni les réponses déjà mémorisées.
SOURCES_QUESTIONS = {
    "q01": ("nasa_planets", "decouverte"),
    "q02": ("nasa_sun", "decouverte"),
    "q03": ("nasa_webb", "decouverte"),
    "q04": ("nasa_universe", "decouverte"),
    "q05": ("nasa_universe", "intermediaire"),
    "q06": ("nasa_planets", "decouverte"),
    "q07": ("nasa_mars2020", "decouverte"),
    "q08": ("nasa_solar_system", "decouverte"),
    "q09": ("nasa_planets", "decouverte"),
    "q10": ("nist_speed", "decouverte"),
    "q11": ("nasa_universe", "intermediaire"),
    "q12": ("nasa_planets", "decouverte"),
    "q13": ("nasa_planets", "intermediaire"),
    "q14": ("nasa_planets", "decouverte"),
    "q15": ("nasa_planets", "decouverte"),
    "q16": ("ligo", "intermediaire"),
    "q17": ("nasa_aurora", "intermediaire"),
    "q18": ("nasa_osiris", "decouverte"),
    "q19": ("nasa_planets", "intermediaire"),
    "q20": ("nasa_solar_system", "decouverte"),
    "q21": ("nasa_sun", "decouverte"),
    "q22": ("nasa_sun", "decouverte"),
    "q23": ("nasa_universe", "intermediaire"),
    "q24": ("nasa_planets", "intermediaire"),
    "q25": ("nasa_solar_system", "decouverte"),
    "q26": ("nasa_universe", "decouverte"),
    "q27": ("nasa_apollo11", "decouverte"),
    "q28": ("nasa_universe", "decouverte"),
    "q29": ("nasa_universe", "decouverte"),
    "q30": ("nasa_solar_system", "decouverte"),
    "q31": ("nasa_universe", "intermediaire"),
    "q32": ("nasa_planets", "decouverte"),
    "q33": ("nasa_voyager", "intermediaire"),
    "q34": ("nasa_sun", "intermediaire"),
    "q35": ("nasa_planets", "intermediaire"),
    "q36": ("nasa_universe", "avance"),
    "q37": ("nasa_planets", "decouverte"),
    "q38": ("nasa_universe", "intermediaire"),
    "q39": ("nasa_webb", "decouverte"),
    "q40": ("nasa_enceladus", "intermediaire"),
    "q41": ("esa_euclid", "avance"),
    "q42": ("cnsa_change4", "intermediaire"),
}


def _meta_question(question: dict) -> dict:
    """Ajoute source et difficulté sans modifier les dicts statiques."""
    if not question.get("id", "").startswith("q"):
        return dict(question)
    meta = SOURCES_QUESTIONS.get(question["id"])
    if not meta:
        return dict(question)
    source_id, difficulte = meta
    source = ss.SOURCES.get(source_id)
    if not source:
        return dict(question)
    try:
        source = sc.valider_source(source, aujourdhui=ss.date_consultation())
    except sc.ContenuScientifiqueInvalide:
        # Une source devenue invalide ne doit pas être présentée comme
        # vérifiée ; la question reste jouable en mode legacy explicite.
        return {**question, "legacy": True}
    return {**question, "source": source, "difficulte": difficulte}

# 42 questions vérifiables, sans dépendance réseau. Les identifiants sont
# stables : ils servent de clé d'idempotence dans le journal.
QUESTIONS = (
    {
        "id": "q01",
        "question": "Quelle planète est la plus proche du Soleil ?",
        "choix": ("Mercure", "Vénus", "La Terre", "Mars"),
        "bonne": 0,
        "explication": "Mercure orbite à environ 58 millions de km du Soleil.",
    },
    {
        "id": "q02",
        "question": "Combien de temps la lumière du Soleil met-elle pour atteindre la Terre ?",
        "choix": ("Environ 8 minutes", "Environ 1 seconde", "Environ 1 heure", "Environ 1 jour"),
        "bonne": 0,
        "explication": "La lumière parcourt 150 millions de km en un peu plus de 8 minutes.",
    },
    {
        "id": "q03",
        "question": "Quel télescope spatial a été lancé fin 2021 ?",
        "choix": ("James Webb", "Hubble", "Chandra", "Spitzer"),
        "bonne": 0,
        "explication": "James Webb a été lancé le 25 décembre 2021.",
    },
    {
        "id": "q04",
        "question": "Quelle est la forme de la Voie lactée ?",
        "choix": ("Une spirale barrée", "Une ellipse régulière", "Une irrégulière", "Une naine compacte"),
        "bonne": 0,
        "explication": "La Voie lactée est une galaxie spirale barrée.",
    },
    {
        "id": "q05",
        "question": "Que produit l'effondrement d'une étoile très massive ?",
        "choix": ("Une supernova", "Une pluie de météores", "Une éclipse", "Un arc-en-ciel"),
        "bonne": 0,
        "explication": "L'effondrement du cœur peut produire une supernova.",
    },
    {
        "id": "q06",
        "question": "Quelle planète a les anneaux les plus visibles ?",
        "choix": ("Saturne", "Jupiter", "Uranus", "Neptune"),
        "bonne": 0,
        "explication": "Saturne est célèbre pour son système d'anneaux.",
    },
    {
        "id": "q07",
        "question": "Quel rover de la NASA s'est posé sur Mars en 2021 ?",
        "choix": ("Perseverance", "Curiosity", "Spirit", "Opportunity"),
        "bonne": 0,
        "explication": "Perseverance s'est posé dans le cratère Jezero en février 2021.",
    },
    {
        "id": "q08",
        "question": "Que mesure une unité astronomique (UA) ?",
        "choix": ("La distance Terre-Soleil", "La masse d'une étoile", "La durée d'une année", "La luminosité d'une galaxie"),
        "bonne": 0,
        "explication": "1 UA vaut environ 150 millions de kilomètres.",
    },
    {
        "id": "q09",
        "question": "Quel gaz domine l'atmosphère de Mars ?",
        "choix": ("Le dioxyde de carbone", "Le dioxygène", "Le diazote", "Le dihydrogène"),
        "bonne": 0,
        "explication": "L'atmosphère martienne est majoritairement du CO₂.",
    },
    {
        "id": "q10",
        "question": "Quelle est la vitesse de la lumière dans le vide ?",
        "choix": ("Environ 300 000 km/s", "Environ 300 km/s", "Environ 30 000 km/s", "Environ 3 000 km/s"),
        "bonne": 0,
        "explication": "La vitesse exacte est 299 792 458 m/s.",
    },
    {
        "id": "q11",
        "question": "Quel objet se trouve au centre de la Voie lactée ?",
        "choix": ("Un trou noir supermassif", "Une étoile géante", "Une planète", "Un amas ouvert"),
        "bonne": 0,
        "explication": "Sagittarius A* est un trou noir supermassif.",
    },
    {
        "id": "q12",
        "question": "Combien de planètes compte le Système solaire ?",
        "choix": ("8", "9", "7", "10"),
        "bonne": 0,
        "explication": "Depuis 2006, le Système solaire compte huit planètes.",
    },
    {
        "id": "q13",
        "question": "Quel est le plus grand volcan connu du Système solaire ?",
        "choix": ("Olympus Mons", "L'Etna", "Le Mauna Kea", "Le Tharsis Tholus"),
        "bonne": 0,
        "explication": "Olympus Mons, sur Mars, culmine à environ 22 km.",
    },
    {
        "id": "q14",
        "question": "Quelle planète est la plus chaude en surface ?",
        "choix": ("Vénus", "Mercure", "Mars", "Jupiter"),
        "bonne": 0,
        "explication": "L'effet de serre de Vénus porte sa surface à environ 460 °C.",
    },
    {
        "id": "q15",
        "question": "Combien de lunes naturelles Mars possède-t-elle ?",
        "choix": ("2", "1", "4", "0"),
        "bonne": 0,
        "explication": "Phobos et Déimos sont les deux lunes de Mars.",
    },
    {
        "id": "q16",
        "question": "Quel instrument détecte les ondes gravitationnelles ?",
        "choix": ("LIGO", "Hubble", "James Webb", "Voyager 1"),
        "bonne": 0,
        "explication": "LIGO est un observatoire d'ondes gravitationnelles.",
    },
    {
        "id": "q17",
        "question": "Quel phénomène crée les aurores polaires ?",
        "choix": ("Le vent solaire et le champ magnétique", "La lumière de la Lune", "Une éruption volcanique", "Une pluie de météores"),
        "bonne": 0,
        "explication": "Les particules du vent solaire excitent l'atmosphère près des pôles.",
    },
    {
        "id": "q18",
        "question": "Quel est le nom du programme qui a ramené des échantillons de l'astéroïde Bennu ?",
        "choix": ("OSIRIS-REx", "Rosetta", "Hayabusa 1", "Dawn"),
        "bonne": 0,
        "explication": "OSIRIS-REx a rapporté les échantillons de Bennu en 2023.",
    },
    {
        "id": "q19",
        "question": "Quel est le plus grand satellite naturel de Jupiter ?",
        "choix": ("Ganymède", "Europe", "Io", "Callisto"),
        "bonne": 0,
        "explication": "Ganymède est plus grand que la planète Mercure.",
    },
    {
        "id": "q20",
        "question": "Que mesure une année-lumière ?",
        "choix": ("Une distance", "Une durée", "Une luminosité", "Une masse"),
        "bonne": 0,
        "explication": "Une année-lumière vaut environ 9 460 milliards de kilomètres.",
    },
    {
        "id": "q21",
        "question": "Quelle étoile est la plus proche du Soleil ?",
        "choix": ("Proxima du Centaure", "Sirius", "Bételgeuse", "Véga"),
        "bonne": 0,
        "explication": "Proxima du Centaure se trouve à environ 4,2 années-lumière.",
    },
    {
        "id": "q22",
        "question": "Quel gaz est le principal constituant du Soleil ?",
        "choix": ("L'hydrogène", "L'hélium", "L'oxygène", "L'azote"),
        "bonne": 0,
        "explication": "Le Soleil est composé d'environ 73 % d'hydrogène.",
    },
    {
        "id": "q23",
        "question": "Qu'est-ce qu'un pulsar ?",
        "choix": ("Une étoile à neutrons en rotation", "Un trou noir", "Une comète", "Une galaxie"),
        "bonne": 0,
        "explication": "Un pulsar émet des impulsions périodiques détectées en radio.",
    },
    {
        "id": "q24",
        "question": "Quelle planète tourne presque couchée sur son axe ?",
        "choix": ("Uranus", "Neptune", "Jupiter", "Mars"),
        "bonne": 0,
        "explication": "L'axe d'Uranus est incliné d'environ 98 degrés.",
    },
    {
        "id": "q25",
        "question": "Que trouve-t-on principalement dans la ceinture de Kuiper ?",
        "choix": ("Des objets glacés", "Des astéroïdes métalliques", "Des trous noirs", "Des nuages de gaz"),
        "bonne": 0,
        "explication": "La ceinture de Kuiper abrite Pluton et de nombreux corps glacés.",
    },
    {
        "id": "q26",
        "question": "Qu'appelle-t-on une exoplanète ?",
        "choix": ("Une planète hors du Système solaire", "Une lune de Jupiter", "Une planète naine", "Une étoile double"),
        "bonne": 0,
        "explication": "Les exoplanètes orbitent autour d'étoiles autres que le Soleil.",
    },
    {
        "id": "q27",
        "question": "Quelle mission a posé les premiers humains sur la Lune ?",
        "choix": ("Apollo 11", "Apollo 13", "Artemis I", "Voyager 1"),
        "bonne": 0,
        "explication": "Apollo 11 s'est posé sur la Lune le 20 juillet 1969.",
    },
    {
        "id": "q28",
        "question": "Quel est le nom de notre galaxie ?",
        "choix": ("La Voie lactée", "Andromède", "Le Sombrero", "Le Triangle"),
        "bonne": 0,
        "explication": "Le Système solaire se situe dans la Voie lactée.",
    },
    {
        "id": "q29",
        "question": "Qu'est-ce qu'une nébuleuse ?",
        "choix": ("Un nuage de gaz et de poussière", "Un amas de planètes", "Une étoile morte", "Une ceinture d'astéroïdes"),
        "bonne": 0,
        "explication": "Les nébuleuses sont des régions de formation ou de fin d'étoiles.",
    },
    {
        "id": "q30",
        "question": "Combien de temps la lumière de la Lune met-elle pour nous parvenir ?",
        "choix": ("Environ 1,3 seconde", "Environ 8 minutes", "Environ 1 heure", "Environ 1 jour"),
        "bonne": 0,
        "explication": "La Lune est à environ 384 400 km de la Terre.",
    },
    {
        "id": "q31",
        "question": "Qu'est-ce qu'un trou noir ?",
        "choix": ("Une région d'où la lumière ne peut s'échapper", "Une étoile très froide", "Une planète invisible", "Un nuage sombre"),
        "bonne": 0,
        "explication": "Son champ gravitationnel est si intense qu'il retient même la lumière.",
    },
    {
        "id": "q32",
        "question": "Quelle planète est surnommée la planète rouge ?",
        "choix": ("Mars", "Vénus", "Jupiter", "Mercure"),
        "bonne": 0,
        "explication": "L'oxyde de fer donne à Mars sa couleur rouge.",
    },
    {
        "id": "q33",
        "question": "Quel objet spatial a quitté l'héliosphère en 2012 ?",
        "choix": ("Voyager 1", "Hubble", "Perseverance", "L'ISS"),
        "bonne": 0,
        "explication": "Voyager 1 est la première sonde à avoir atteint le milieu interstellaire.",
    },
    {
        "id": "q34",
        "question": "Qu'est-ce que le vent solaire ?",
        "choix": ("Un flux de particules émis par le Soleil", "L'air des planètes", "Le rayonnement des étoiles", "La poussière interstellaire"),
        "bonne": 0,
        "explication": "Ce plasma s'échappe en permanence de la couronne solaire.",
    },
    {
        "id": "q35",
        "question": "Quelle planète possède les vents les plus rapides du Système solaire ?",
        "choix": ("Neptune", "Jupiter", "Saturne", "Vénus"),
        "bonne": 0,
        "explication": "Les vents de Neptune peuvent dépasser 2 000 km/h.",
    },
    {
        "id": "q36",
        "question": "Quelle constante décrit l'expansion de l'Univers ?",
        "choix": ("La constante de Hubble", "La constante de Planck", "La constante de gravitation", "La constante solaire"),
        "bonne": 0,
        "explication": "La constante de Hubble relie distance et vitesse de récession.",
    },
    {
        "id": "q37",
        "question": "Quelle est la plus grande planète du Système solaire ?",
        "choix": ("Jupiter", "Saturne", "Neptune", "Uranus"),
        "bonne": 0,
        "explication": "Jupiter contient plus de deux fois la masse de toutes les autres planètes.",
    },
    {
        "id": "q38",
        "question": "Que devient une étoile très massive en fin de vie ?",
        "choix": ("Une supernova puis une étoile à neutrons ou un trou noir", "Une naine blanche", "Une comète", "Une planète"),
        "bonne": 0,
        "explication": "Les étoiles les plus massives explosent en supernova.",
    },
    {
        "id": "q39",
        "question": "Quel télescope spatial a succédé à Hubble pour observer l'Univers en infrarouge ?",
        "choix": ("James Webb", "Kepler", "TESS", "Gaia"),
        "bonne": 0,
        "explication": "James Webb observe principalement dans l'infrarouge depuis 2022.",
    },
    {
        "id": "q40",
        "question": "Quelle lune de Saturne possède des geysers et un océan sous sa glace ?",
        "choix": ("Encelade", "Titan", "Mimas", "Rhéa"),
        "bonne": 0,
        "explication": "Les geysers d'Encelade ont été observés par Cassini.",
    },
    {
        "id": "q41",
        "question": "Quelle mission européenne étudie les trous noirs et l'Univers sombre ?",
        "choix": ("Euclid", "Rosetta", "Juice", "BepiColombo"),
        "bonne": 0,
        "explication": "Euclid cartographie la matière noire et l'énergie noire.",
    },
    {
        "id": "q42",
        "question": "Quel rover chinois s'est posé sur la face cachée de la Lune en 2019 ?",
        "choix": ("Chang'e 4", "Yutu 1", "Tianwen 1", "Zhurong"),
        "bonne": 0,
        "explication": "Chang'e 4 a aluni dans le cratère Von Kármán en janvier 2019.",
    },
)


def _env(environnement: str | None) -> str:
    return "test" if environnement == "test" else "prod"


def _moment(jour: str) -> datetime:
    return datetime.fromisoformat(f"{jour}T12:00:00")


def _melanger(question: dict, jour: str) -> dict:
    """Mélange déterministe des choix : la bonne réponse n'est pas toujours A."""
    ordre = list(range(len(question["choix"])))
    random.Random(f"{jour}:{question['id']}").shuffle(ordre)
    return {
        **question,
        "choix": tuple(question["choix"][index] for index in ordre),
        "bonne": ordre.index(question["bonne"]),
    }


def _normaliser_texte(valeur) -> str:
    return " ".join(str(valeur or "").lower().split())


def _question_generee_depuis_ligne(ligne) -> dict | None:
    try:
        identifiant, question, choix_json, bonne, explication, source_brute = ligne
        choix = json.loads(choix_json)
        choix = tuple(str(c).strip() for c in choix)
        bonne = int(bonne)
        if not identifiant or not question or len(choix) != 4:
            return None
        if not 0 <= bonne < len(choix):
            return None
        resultat = {
            "id": str(identifiant),
            "question": str(question),
            "choix": choix,
            "bonne": bonne,
            "explication": str(explication or ""),
        }
        # Depuis P09-D, `source` contient un JSON de provenance pour les
        # nouvelles questions. Les anciennes lignes 'ia' restent lisibles
        # mais sont marquées comme non vérifiées (legacy=True).
        try:
            meta = json.loads(source_brute) if source_brute else None
        except (TypeError, json.JSONDecodeError):
            meta = None
        if isinstance(meta, dict) and meta.get("source"):
            try:
                resultat["source"] = sc.valider_source(meta["source"])
                resultat["difficulte"] = meta.get("difficulte")
                resultat["fait_id"] = meta.get("fait_id")
            except sc.ContenuScientifiqueInvalide:
                resultat["legacy"] = True
        else:
            resultat["legacy"] = True
        return resultat
    except (TypeError, ValueError, json.JSONDecodeError):
        return None


def questions_generees() -> list[dict]:
    """Questions IA validées, stockées en base (jamais dans `/quiz`)."""
    conn = db.get_connection()
    try:
        lignes = conn.execute(
            """
            SELECT id, question, choix, bonne, explication, source
            FROM quiz_questions
            WHERE active = 1
            ORDER BY date_creation, id
            """
        ).fetchall()
    finally:
        conn.close()
    questions = []
    for ligne in lignes:
        question = _question_generee_depuis_ligne(ligne)
        if question is not None:
            questions.append(question)
    return questions


def questions_toutes() -> list[dict]:
    """Banque complète : questions statiques puis questions générées."""
    return [_meta_question(q) for q in QUESTIONS] + questions_generees()


def _questions_globales(jour: str) -> list[dict]:
    pool = questions_toutes()
    if not pool:
        return []
    depart = date.fromisoformat(jour).toordinal() % len(pool)
    return [
        _melanger(pool[(depart + index) % len(pool)], jour)
        for index in range(min(NB_QUESTIONS, len(pool)))
    ]


def _etats_membre(conn, user_id: str, env: str) -> dict[str, dict]:
    lignes = conn.execute(
        """
        SELECT question_id, correct, tentatives, derniere_pose,
               derniere_reponse, prochaine_pose
        FROM quiz_etats
        WHERE user_id = ? AND environnement = ?
        """,
        (user_id, env),
    ).fetchall()
    return {
        str(ligne[0]): {
            "correct": bool(ligne[1]),
            "tentatives": int(ligne[2] or 0),
            "derniere_pose": ligne[3],
            "derniere_reponse": ligne[4],
            "prochaine_pose": ligne[5],
        }
        for ligne in lignes
    }


def _marquer_pose(conn, user_id: str, env: str, question_id: str, jour: str) -> None:
    """Note qu'une question a été servie, sans la marquer comme ratée."""
    conn.execute(
        """
        INSERT INTO quiz_etats
            (user_id, question_id, environnement, correct, tentatives,
             derniere_pose, date_maj)
        VALUES (?, ?, ?, 0, 0, ?, datetime('now'))
        ON CONFLICT(user_id, question_id, environnement) DO UPDATE SET
            derniere_pose = excluded.derniere_pose,
            date_maj = datetime('now')
        """,
        (user_id, question_id, env, jour),
    )


def _assurer_session(
    conn, user_id: str, env: str, jour: str, questions: list[dict]
) -> None:
    """Fige la sélection au moment de la première réponse.

    `/quiz` reste en LECTURE BDD : il ne crée ni session ni état. La
    session est écrite ici, dans la transaction de la première réponse,
    pour que Q2/Q3 ne changent pas après le clic sur Q1.
    """
    ids = [q["id"] for q in questions]
    if not ids:
        return
    conn.execute(
        """
        INSERT OR IGNORE INTO quiz_sessions
            (user_id, jour, environnement, question_ids)
        VALUES (?, ?, ?, ?)
        """,
        (user_id, jour, env, json.dumps(ids, ensure_ascii=False)),
    )
    for question in questions:
        _marquer_pose(conn, user_id, env, question["id"], jour)


def _questions_personnalisees(
    user_id: str, env: str, jour: str
) -> list[dict]:
    """Sélectionne les questions du membre pour cette journée (lecture seule)."""
    conn = db.get_connection()
    try:
        session = conn.execute(
            """
            SELECT question_ids FROM quiz_sessions
            WHERE user_id = ? AND jour = ? AND environnement = ?
            """,
            (user_id, jour, env),
        ).fetchone()
        pool_par_id = {q["id"]: q for q in questions_toutes()}
        if session is not None:
            try:
                ids = json.loads(session[0])
            except (TypeError, ValueError, json.JSONDecodeError):
                ids = []
            questions = [
                pool_par_id[question_id]
                for question_id in ids
                if question_id in pool_par_id
            ]
            return [_melanger(q, jour) for q in questions]

        etats = _etats_membre(conn, user_id, env)
        if not etats:
            # Premier passage : on reprend la sélection commune historique,
            # ce qui rend l'arrivée dans le quiz identique pour tout le monde.
            # `_questions_globales` mélange déjà les choix pour l'affichage :
            # on repart des questions de base pour ne pas mélanger deux fois.
            selection = [
                pool_par_id[q["id"]]
                for q in _questions_globales(jour)
                if q["id"] in pool_par_id
            ]
        else:
            disponibles = [
                q for q in pool_par_id.values()
                if not etats.get(q["id"], {}).get("correct")
            ]
            dues = [
                q for q in disponibles
                if etats.get(q["id"], {}).get("correct") is False
                and etats[q["id"]].get("prochaine_pose")
                and etats[q["id"]]["prochaine_pose"] <= jour
            ]
            dues.sort(key=lambda q: (etats[q["id"]]["prochaine_pose"], q["id"]))
            neuves = [q for q in disponibles if q["id"] not in etats]
            ignorees = [
                q for q in disponibles
                if q["id"] in etats
                and not etats[q["id"]].get("correct")
                and not etats[q["id"]].get("derniere_reponse")
            ]
            selection = []
            for groupe in (dues, neuves, ignorees):
                for question in groupe:
                    if len(selection) >= NB_QUESTIONS:
                        break
                    if question["id"] not in {q["id"] for q in selection}:
                        selection.append(question)
                if len(selection) >= NB_QUESTIONS:
                    break

        if not selection:
            return []

        # Aucune écriture ici : `/quiz` doit rester une commande de
        # lecture. La session et les états sont créés dans `repondre`.
        return [_melanger(q, jour) for q in selection]
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def questions_du_jour(
    jour: str | None = None,
    user_id: str | int | None = None,
    environnement: str = "prod",
) -> list[dict]:
    """Questions du jour : globales par défaut, personnelles avec `user_id`.

    La forme globale reste utilisée par les outils/anciens tests et par un
    membre qui n'a encore aucun état : elle est déterministe et identique
    pour tous.
    """
    jour = jour or niveaux.jour_paris()
    if user_id is None:
        return _questions_globales(jour)
    return _questions_personnalisees(str(user_id), _env(environnement), jour)


def etat_quiz(
    user_id: str | int,
    *,
    environnement: str = "prod",
    jour: str | None = None,
) -> dict:
    """Questions du jour + réponses déjà données par ce membre."""
    env = _env(environnement)
    identifiant = str(user_id)
    jour = jour or niveaux.jour_paris()
    questions = questions_du_jour(jour, identifiant, env)
    conn = db.get_connection()
    try:
        lignes = conn.execute(
            """
            SELECT question_id, choix, correct
            FROM quiz_reponses
            WHERE user_id = ? AND jour = ? AND environnement = ?
            """,
            (identifiant, jour, env),
        ).fetchall()
        maitrisees = conn.execute(
            """
            SELECT COUNT(*) FROM quiz_etats
            WHERE user_id = ? AND environnement = ? AND correct = 1
            """,
            (identifiant, env),
        ).fetchone()
    finally:
        conn.close()
    reponses = {
        str(ligne[0]): {"choix": int(ligne[1]), "correct": bool(ligne[2])}
        for ligne in lignes
    }
    questions_avec_reponses = []
    for question in questions:
        reponse = reponses.get(question["id"])
        questions_avec_reponses.append({
            **question,
            "choix_donne": reponse["choix"] if reponse else None,
            "correct": reponse["correct"] if reponse else None,
            "bonne": question["bonne"] if reponse else None,
            "explication": question["explication"] if reponse else None,
        })
    score = sum(1 for question in questions_avec_reponses if question["correct"])
    pool_total = len(questions_toutes())
    return {
        "jour": jour,
        "questions": questions_avec_reponses,
        "score": score,
        "total": len(questions_avec_reponses),
        "restant": sum(
            1 for question in questions_avec_reponses
            if question["correct"] is None
        ),
        "maitrisees": int(maitrisees[0] or 0) if maitrisees else 0,
        "pool_total": pool_total,
    }


def _maj_etat_reponse(
    conn,
    user_id: str,
    env: str,
    question_id: str,
    question: dict,
    choix: int,
    correct: bool,
    jour: str,
) -> None:
    """Met à jour la mémoire après une réponse (réussie ou ratée)."""
    prochaine = None
    if not correct:
        prochaine = (
            date.fromisoformat(jour) + timedelta(days=DELAI_REVISION_JOURS)
        ).isoformat()
    conn.execute(
        """
        INSERT INTO quiz_etats
            (user_id, question_id, environnement, correct, tentatives,
             derniere_pose, derniere_reponse, prochaine_pose, date_maj)
        VALUES (?, ?, ?, ?, 1, ?, ?, ?, datetime('now'))
        ON CONFLICT(user_id, question_id, environnement) DO UPDATE SET
            -- Une réussite est définitive : une réponse tardive ne peut
            -- jamais transformer une question maîtrisée en question à revoir.
            correct = MAX(quiz_etats.correct, excluded.correct),
            tentatives = quiz_etats.tentatives + 1,
            derniere_pose = COALESCE(quiz_etats.derniere_pose, excluded.derniere_pose),
            derniere_reponse = excluded.derniere_reponse,
            prochaine_pose = CASE
                WHEN quiz_etats.correct = 1 THEN NULL
                ELSE excluded.prochaine_pose
            END,
            date_maj = datetime('now')
        """,
        (
            user_id, question_id, env, 1 if correct else 0,
            jour, jour, prochaine,
        ),
    )


def repondre(
    user_id: str | int,
    nom: str | None,
    question_id: str,
    choix: int,
    *,
    environnement: str = "prod",
    jour: str | None = None,
) -> dict:
    """Enregistre une réponse. Retourne `ok=False` si elle est invalide."""
    env = _env(environnement)
    identifiant = str(user_id)
    jour = jour or niveaux.jour_paris()
    questions = questions_du_jour(jour, identifiant, env)
    question = next(
        (q for q in questions if q["id"] == question_id),
        None,
    )
    if question is None:
        return {"ok": False, "erreur": "Cette question n'est plus au programme."}
    try:
        choix = int(choix)
    except (TypeError, ValueError):
        choix = -1
    if choix < 0 or choix >= len(question["choix"]):
        return {"ok": False, "erreur": "Choix invalide."}

    conn = db.get_connection()
    try:
        deja = conn.execute(
            """
            SELECT choix, correct FROM quiz_reponses
            WHERE user_id = ? AND jour = ? AND question_id = ?
              AND environnement = ?
            """,
            (identifiant, jour, question_id, env),
        ).fetchone()
    finally:
        conn.close()
    if deja is not None:
        return {
            "ok": True,
            "deja": True,
            "correct": bool(deja[1]),
            "choix": int(deja[0]),
            "bonne_reponse": question["bonne"],
            "explication": question["explication"],
            "source": question.get("source"),
            "difficulte": question.get("difficulte"),
            "xp_gagne": 0,
            "bonus": 0,
            "etat": etat_quiz(identifiant, environnement=env, jour=jour),
        }

    correct = choix == int(question["bonne"])
    gain = 0
    plafonne = False
    etat_palier = None
    if correct:
        etat_xp = niveaux.ajouter_xp(
            identifiant,
            nom,
            XP_BONNE,
            source="quiz" if env == "prod" else "test_quiz",
            reference=f"quiz:{env}:{identifiant}:{jour}:{question_id}",
            appliquer_plafond=True,
            environnement=env,
        )
        gain = int(etat_xp.get("gagne") or 0)
        plafonne = bool(etat_xp.get("plafonne"))
        etat_palier = etat_xp
        if etat_xp.get("doublon"):
            gain = 0

    conn = db.get_connection()
    try:
        # Première réponse de la journée : fige les trois questions AVANT
        # l'insertion de la réponse (même transaction). `/quiz` peut donc
        # rester strictement en lecture.
        _assurer_session(conn, identifiant, env, jour, questions)
        curseur = conn.execute(
            """
            INSERT OR IGNORE INTO quiz_reponses
                (user_id, jour, semaine, mois, question_id, choix, correct,
                 xp_gagne, environnement)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                identifiant, jour, niveaux.semaine_iso(_moment(jour)),
                niveaux.mois_iso(_moment(jour)), question_id, choix,
                1 if correct else 0, gain, env,
            ),
        )
        if not curseur.rowcount:
            conn.rollback()
            return {
                "ok": True,
                "deja": True,
                "correct": correct,
                "choix": choix,
                "bonne_reponse": question["bonne"],
                "explication": question["explication"],
                "source": question.get("source"),
                "difficulte": question.get("difficulte"),
                "xp_gagne": 0,
                "bonus": 0,
                "etat": etat_quiz(identifiant, environnement=env, jour=jour),
            }
        _maj_etat_reponse(
            conn, identifiant, env, question_id, question, choix, correct, jour
        )
        conn.commit()
        score = conn.execute(
            """
            SELECT COUNT(*) FROM quiz_reponses
            WHERE user_id = ? AND jour = ? AND environnement = ? AND correct = 1
            """,
            (identifiant, jour, env),
        ).fetchone()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    score = int(score[0] or 0) if score else 0
    bonus = 0
    bonus_declenche = False
    if score >= NB_QUESTIONS:
        bonus_declenche = True
        etat_bonus = niveaux.ajouter_xp(
            identifiant,
            nom,
            XP_SANS_FAUTE,
            source="quiz_bonus" if env == "prod" else "test_quiz_bonus",
            reference=f"quiz_bonus:{env}:{identifiant}:{jour}",
            appliquer_plafond=True,
            environnement=env,
        )
        bonus = int(etat_bonus.get("gagne") or 0)
        etat_palier = etat_bonus

    return {
        "ok": True,
        "deja": False,
        "correct": correct,
        "choix": choix,
        "bonne_reponse": question["bonne"],
        "explication": question["explication"],
        "source": question.get("source"),
        "difficulte": question.get("difficulte"),
        "xp_gagne": gain,
        "bonus": bonus,
        "bonus_declenche": bonus_declenche,
        "plafonne": plafonne,
        # État du dernier crédit XP : permet au bouton d'annoncer une
        # montée de niveau, même si elle vient d'un quiz (retour 15/11).
        "etat_xp": etat_palier,
        "etat": etat_quiz(identifiant, environnement=env, jour=jour),
    }


# ════════════════════════════════════════════════════════════════
# Réapprovisionnement Gemini (hors commande /quiz)
# ════════════════════════════════════════════════════════════════

def valider_question_generee(
    question: dict,
    questions_existantes: set[str],
    *,
    source: dict | None = None,
    difficulte: str | None = None,
) -> bool:
    """Une question IA n'entre dans la banque que si elle est sourcée.

    Les contrôles de structure historiques sont conservés, puis renforcés
    par la validation déterministe de `scientific_content`. Sans source
    institutionnelle, la question est refusée : un modèle ne peut pas
    inventer sa propre référence.
    """
    if source is None or difficulte is None:
        return False
    try:
        sc.valider_question_scientifique(
            question,
            source,
            difficulte=difficulte,
            faits_existants=tuple(questions_existantes),
        )
    except sc.ContenuScientifiqueInvalide:
        return False
    return True


def generer_lot_gemini(nb: int = LOT_REAPPRO) -> list[dict]:
    """Demande un lot de questions à Gemini, sans jamais bloquer le bot."""
    from sentinelle.core import gemini_utils

    service = gemini_utils._gemini_service()
    if not service:
        logger.info("Gemini indisponible — réapprovisionnement quiz reporté")
        return []

    pool = questions_toutes()
    faits_utilises = {q.get("fait_id") for q in pool if q.get("fait_id")}
    faits = ss.faits_source(faits_utilises)[:max(1, min(int(nb), len(ss.FAITS)))]
    if not faits:
        logger.info("Catalogue de faits épuisé — réapprovisionnement quiz reporté")
        return []
    existantes = [_normaliser_texte(q["question"]) for q in pool]
    # Toutes les questions, avec leur bonne réponse : donner seulement les
    # 12 premières laissait Gemini reformuler les faits des questions 13–42
    # (volcan Olympus, axe d'Uranus, Vénus chaude, Apollo 11 observés le
    # 17/11). Le prompt suivant interdit explicitement ces reformulations.
    exemples = "\n".join(
        f"- {q['question']} → {q['choix'][q['bonne']]}" for q in pool
    )
    documents = "\n\n".join(
        sc.prompt_source(ss.source_pour_fait(fait), fait) for fait in faits
    )
    fait_ids = ", ".join(fait["fait_id"] for fait in faits)
    prompt = f"""Tu prépares un quiz d'astronomie en français pour un serveur Discord.
Les questions doivent être des FAITS VÉRIFIABLES, sans ambiguïté, avec
exactement quatre choix distincts et une seule bonne réponse.

Voici TOUTES les questions déjà présentes, avec leur bonne réponse.
Ne repose pas le même fait, même avec d'autres mots ou une autre
formulation (par exemple « plus grand volcan » et « plus haut volcan »
sont le même fait) :
{exemples}

{documents}

Écris au plus {len(faits)} NOUVELLES questions, une par fait autorisé, en
utilisant UNIQUEMENT les faits et valeurs des documents ci-dessus. Chaque
objet doit porter le champ `fait_id` correspondant, exactement parmi :
{fait_ids}. N'ajoute aucune autre source, aucune autre valeur numérique et
aucune affirmation absente du document. Une seule bonne réponse par
question, désignée par son INDEX de 0 à 3. Énoncé : 15 à 300 caractères ;
choix : moins de 100 caractères ; explication : 30 à 500 caractères.

Réponds UNIQUEMENT en JSON valide :
[{{"fait_id": "...", "question": "...", "choix": ["...", "...", "...", "..."],
   "bonne": 0, "explication": "..."}}, ...]"""
    reponse = gemini_utils.demander_json(service, prompt, type_attendu=list)
    if not isinstance(reponse, list):
        logger.warning("Réponse Gemini illisible — lot de quiz refusé")
        return []

    titres = set(existantes)
    par_fait = {fait["fait_id"]: fait for fait in faits}
    acceptees = []
    for candidate in reponse:
        if not isinstance(candidate, dict):
            continue
        fait = par_fait.get(str(candidate.get("fait_id") or ""))
        if fait is None:
            continue
        source = ss.source_pour_fait(fait)
        candidate = {
            **candidate,
            "source_id": source["source_id"],
            "indice_source": fait["indice_source"],
        }
        if not valider_question_generee(
            candidate, titres, source=source, difficulte=fait["difficulte"]
        ):
            continue
        texte = str(candidate["question"]).strip()
        acceptees.append({
            "id": f"ia_{uuid.uuid4().hex[:12]}",
            "question": texte,
            "choix": tuple(str(c).strip() for c in candidate["choix"]),
            "bonne": int(candidate["bonne"]),
            "explication": str(candidate["explication"]).strip(),
            "fait_id": fait["fait_id"],
            "difficulte": fait["difficulte"],
            "source_id": source["source_id"],
            "source": source,
        })
        titres.add(_normaliser_texte(texte))
    logger.info(
        "🧠 Gemini a écrit %d question(s) de quiz valide(s) (%d refusée(s))",
        len(acceptees), len(reponse) - len(acceptees),
    )
    return acceptees


def reapprovisionner_si_besoin(*, dry_run: bool = False) -> list[dict]:
    """Génère un lot si la banque est basse. Appelé par le job quotidien."""
    stock = len(questions_toutes())
    if stock >= SEUIL_REAPPRO:
        return []
    if dry_run:
        logger.info(
            "Dry-run quiz : stock %d < seuil %d, génération non exécutée",
            stock, SEUIL_REAPPRO,
        )
        return []

    nouvelles = generer_lot_gemini()
    if not nouvelles:
        return []
    conn = db.get_connection()
    try:
        conn.executemany(
            """
            INSERT OR IGNORE INTO quiz_questions
                (id, question, choix, bonne, explication, source)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    q["id"], q["question"],
                    json.dumps(list(q["choix"]), ensure_ascii=False),
                    q["bonne"], q["explication"],
                    json.dumps({
                        "source": q["source"],
                        "fait_id": q["fait_id"],
                        "difficulte": q["difficulte"],
                    }, ensure_ascii=False),
                )
                for q in nouvelles
            ],
        )
        conn.commit()
    except Exception:
        conn.rollback()
        logger.exception("Enregistrement des questions quiz impossible")
        return []
    finally:
        conn.close()
    logger.info(
        "📚 Banque quiz : %d → %d questions", stock, stock + len(nouvelles)
    )
    return nouvelles


async def _repondre_quiz(interaction, contenu: str) -> None:
    """Répond une seule fois à une interaction de quiz.

    Le quiz est routé exclusivement par `on_interaction`. Ce garde-fou
    couvre seulement le cas où une interaction aurait déjà été acquittée
    par un ancien chemin : on ne renvoie jamais un second ACK (40060).
    L'annonce de palier, elle, est faite AVANT cet envoi et n'est jamais
    conditionnée par `is_done()`.
    """
    try:
        deja_acquittee = interaction.response.is_done()
    except Exception:
        deja_acquittee = False
    if deja_acquittee:
        logger.info(
            "Quiz : interaction déjà acquittée — réponse éphémère ignorée"
        )
        return
    await interaction.response.send_message(contenu, ephemeral=True)


class BoutonQuiz(discord.ui.Button):
    """Bouton réponse ; `custom_id` fixe pour survivre aux redémarrages."""

    def __init__(self, index: int, choix: int):
        super().__init__(
            label=f"{index} · {LETTRES[choix]}",
            style=discord.ButtonStyle.secondary,
            custom_id=f"quiz:{index}:{choix}",
            row=index - 1,
        )
        self.index = index
        self.choix = choix

    def is_dispatchable(self) -> bool:
        """Empêche Discord.py de créer un second routage pour ce bouton.

        `InteractionResponse.send_message(view=VueQuiz())` enregistre
        automatiquement la vue dans le `ViewStore`. Sans cette surcharge,
        le clic était traité par la vue ET par `on_interaction` : deux
        callbacks concurrents, donc deux ACK et le 40060 observé le 15/11.
        Le registre `composants_persistants()` continue à exposer les
        `custom_id` pour l'unique route de `on_interaction`.
        """
        return False

    async def callback(self, interaction: discord.Interaction) -> None:
        salon_id = int(
            getattr(interaction, "channel_id", None)
            or getattr(getattr(interaction, "channel", None), "id", 0)
            or 0
        )
        env = salons_staff.environnement_pour_salon(salon_id)
        questions = questions_du_jour(None, interaction.user.id, env)
        if self.index < 1 or self.index > len(questions):
            await _repondre_quiz(
                interaction, "❓ Cette question n'est plus disponible."
            )
            return
        nom = (
            getattr(interaction.user, "display_name", None)
            or getattr(interaction.user, "name", None)
            or "Membre"
        )
        resultat = repondre(
            interaction.user.id,
            nom,
            questions[self.index - 1]["id"],
            self.choix,
            environnement=env,
        )
        if not resultat.get("ok"):
            await _repondre_quiz(
                interaction,
                f"❌ {resultat.get('erreur', 'Réponse impossible.')}",
            )
            return
        if resultat.get("deja"):
            await _repondre_quiz(
                interaction,
                "ℹ️ Tu as déjà répondu à cette question aujourd'hui.",
            )
            return
        # Le quiz crédite l'XP directement (hors `recompenser_message`), donc
        # il doit annoncer lui-même le palier. Cet appel est volontairement
        # AVANT la réponse éphémère et n'est pas conditionné par `is_done()` :
        # une interaction déjà acquittée ne doit pas faire taire le palier.
        if env == "prod" and resultat.get("etat_xp"):
            try:
                await niveaux_activite._annoncer_palier(
                    interaction.user, interaction.guild, resultat["etat_xp"]
                )
            except Exception:
                logger.exception("Annonce de niveau quiz impossible (non bloquant)")
        if resultat["correct"]:
            texte = f"✅ Bonne réponse ! **+{resultat['xp_gagne']} XP**"
            if resultat.get("plafonne"):
                texte += "\n-# Plafond quotidien atteint : le gain est réduit."
        else:
            texte = (
                f"❌ Mauvaise réponse. La bonne réponse était "
                f"**{LETTRES[resultat['bonne_reponse']]} — "
                f"{questions[self.index - 1]['choix'][resultat['bonne_reponse']]}**."
            )
        texte += f"\n-# {resultat['explication']}"
        if resultat.get("source"):
            try:
                texte += f"\n-# Source : {sc.source_en_texte(resultat['source'])}"
            except sc.ContenuScientifiqueInvalide:
                logger.warning("Source de quiz non affichable (métadonnées invalides)")
        if resultat.get("bonus"):
            texte += f"\n🎁 Sans-faute : **+{resultat['bonus']} XP** bonus !"
        try:
            recompenses = quetes.verifier_et_recompenser(
                interaction.user.id, nom, environnement=env
            )
        except Exception:
            recompenses = []
        if recompenses:
            texte += "\n🎁 " + " · ".join(
                f"**{r['quete']['titre']}** (+{r['gagne']} XP, +{r['eclats']} ✨)"
                for r in recompenses
            )
        try:
            recompenses_event = evenements.verifier_et_recompenser(
                interaction.user.id, nom, environnement=env
            )
            for recompense in recompenses_event:
                await evenements.attribuer_role(
                    interaction.user, interaction.guild, recompense
                )
        except Exception:
            recompenses_event = []
        recompenses_event = [
            r for r in recompenses_event if not r.get("reparation")
        ]
        if recompenses_event:
            texte += "\n🎪 " + " · ".join(
                f"**{r['evenement']['nom']}** (+{r['gagne']} XP, +{r['eclats']} ✨)"
                for r in recompenses_event
            )
        texte += (
            f"\n**Score du jour : {resultat['etat']['score']}/"
            f"{resultat['etat']['total']}**"
        )
        await _repondre_quiz(interaction, texte)
        if recompenses and env == "prod":
            try:
                await asyncio.to_thread(
                    niveaux_public.annoncer_quete,
                    interaction.user.id,
                    nom,
                    recompenses,
                )
            except Exception:
                logger.exception("Quiz : annonce publique de quête non délivrée")


class VueQuiz(discord.ui.View):
    """Vue d'affichage ; le routage des clics reste dans `on_interaction`."""

    def __init__(self, nb_questions: int = NB_QUESTIONS):
        super().__init__(timeout=None)
        nb = max(0, min(int(nb_questions), NB_QUESTIONS))
        for index in range(1, nb + 1):
            for choix in range(4):
                self.add_item(BoutonQuiz(index, choix))
