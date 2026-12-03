"""Choix IA de la saison suivante, avant son ouverture.

Une saison dure 42 jours. Sept jours avant sa fin, trois candidates sont
générées par Gemini (nom, thème, badge, multiplicateur) et publiées dans
`#admin`. Le staff peut choisir jusqu'au dernier jour ; au basculement,
la sélection est verrouillée et la saison retenue est ouverte
automatiquement. Sans choix, la première candidate (la plus accessible)
sert de rotation.

L'IA ne fixe que le contenu éditorial et un multiplicateur borné
(1,0 → 2,0). Les dates, les 42 jours et les paliers 100/300/600 restent
fixés par le code. Le catalogue d'une période est figé : un redémarrage
ou un second cycle ne change pas une proposition déjà choisie.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sentinelle.core import database as db
from sentinelle.core import niveaux
from sentinelle.core import saisons

logger = logging.getLogger(__name__)

TZ_PARIS = ZoneInfo("Europe/Paris")
FENETRE_SELECTION_JOURS = 7
DUREE_SAISON_JOURS = 42
NB_CANDIDATS = 3
CANDIDAT_IDS = ("candidat_1", "candidat_2", "candidat_3")
MULTIPLICATEUR_IA_MIN = 1.0
MULTIPLICATEUR_IA_MAX = 2.0

SOURCE_ADMIN = "admin"
SOURCE_ROTATION = "rotation"
SOURCE_GEMINI = "gemini"
SOURCE_FALLBACK = "fallback"

STATUT_EN_ATTENTE = "en_attente"
STATUT_VERROUILLEE = "verrouillee"
STATUT_ACTIVEE = "activee"

#: Une annonce publique n'est retentée que pendant une semaine après la fin
#: de la saison : au-delà, mieux vaut ne pas annoncer une saison terminée.
FENETRE_ANNONCE_JOURS = 7

_COLONNES = (
    "id", "periode", "environnement", "candidat_id", "source", "statut",
    "choisie_par", "date_choix", "date_verrouillage", "saison_id",
    "date_annonce", "date_creation", "date_maj",
)


def _env(environnement: str | None) -> str:
    return "test" if environnement == "test" else "prod"


def _maintenant(maintenant: datetime | None = None) -> datetime:
    now = maintenant or datetime.now(TZ_PARIS)
    if now.tzinfo is None:
        now = now.replace(tzinfo=TZ_PARIS)
    return now.astimezone(TZ_PARIS)


def _utc_iso(now: datetime) -> str:
    return now.astimezone(timezone.utc).isoformat(timespec="seconds")


def _paquet_periode(active: dict) -> dict:
    """Dates et échéances de la saison qui succédera à `active`."""
    fin_active = date.fromisoformat(str(active["date_fin"]))
    debut = fin_active + timedelta(days=1)
    fin = debut + timedelta(days=DUREE_SAISON_JOURS)
    return {
        "periode": debut.isoformat(),
        "debut": debut.isoformat(),
        "fin": fin.isoformat(),
        "ouverture": datetime.combine(
            fin_active - timedelta(days=FENETRE_SELECTION_JOURS),
            time.min,
            tzinfo=TZ_PARIS,
        ),
        "echeance": datetime.combine(debut, time.min, tzinfo=TZ_PARIS),
    }


def _ligne_selection(ligne) -> dict | None:
    if ligne is None:
        return None
    return dict(zip(_COLONNES, tuple(ligne)))


def _lire_selection(
    periode: str, environnement: str = "prod"
) -> dict | None:
    conn = db.get_connection()
    try:
        ligne = conn.execute(
            f"SELECT {', '.join(_COLONNES)} FROM saisons_selections "
            "WHERE periode = ? AND environnement = ?",
            (str(periode), _env(environnement)),
        ).fetchone()
        return _ligne_selection(ligne)
    finally:
        conn.close()


def _derniere_selection(
    environnement: str,
    *,
    periode_max: str,
    statuts: tuple[str, ...],
) -> dict | None:
    if not statuts:
        return None
    marqueurs = ", ".join("?" for _ in statuts)
    conn = db.get_connection()
    try:
        ligne = conn.execute(
            f"SELECT {', '.join(_COLONNES)} FROM saisons_selections "
            "WHERE environnement = ? AND periode <= ? "
            f"AND statut IN ({marqueurs}) "
            "ORDER BY periode DESC, id DESC LIMIT 1",
            (_env(environnement), str(periode_max), *statuts),
        ).fetchone()
        return _ligne_selection(ligne)
    finally:
        conn.close()


def _candidat(catalogue, candidat_id: str) -> dict:
    for candidat in catalogue:
        if str(candidat.get("id")) == str(candidat_id):
            return dict(candidat)
    return dict(catalogue[0])


def _detail_selection(row: dict, catalogue, source: str) -> dict:
    return {
        **row,
        "candidat": _candidat(catalogue, row["candidat_id"]),
        "catalogue": tuple(dict(c) for c in catalogue),
        "source_catalogue": str(source),
    }


def _texte_propre(valeur, minimum: int, maximum: int) -> str | None:
    """Nettoie un champ IA : pas de saut de ligne ni de markdown Discord."""
    texte = " ".join(str(valeur or "").split())
    for caractere in ("*", "_", "`", "~", "|"):
        texte = texte.replace(caractere, "")
    if len(texte) < minimum or len(texte) > maximum:
        return None
    return texte


def _emoji_propre(valeur) -> str | None:
    texte = " ".join(str(valeur or "").split())
    if not texte or len(texte) > 8:
        return None
    if any(caractere.isspace() for caractere in texte):
        return None
    return texte


def _flottant(valeur) -> float | None:
    if isinstance(valeur, bool):
        return None
    try:
        return float(valeur)
    except (TypeError, ValueError):
        return None


def _contient_interdit(texte: str) -> bool:
    bas = str(texte or "").casefold()
    return any(
        interdit in bas
        for interdit in (
            "@everyone", "@here", "<@", "<#", "http://", "https://",
            "discord.gg",
        )
    )


def _candidats_statiques() -> tuple[dict, ...]:
    """Repli local : trois ambiances distinctes, aucun appel réseau."""
    donnees = (
        {
            "nom": "Les veilleurs de l'orbite",
            "theme": (
                "Une saison de veille et de coopération : chaque message, "
                "chaque quiz et chaque veille renforce la station."
            ),
            "badge_nom": "Veilleur orbital",
            "badge_emoji": "🛰️",
            "multiplicateur": 1.0,
        },
        {
            "nom": "Poussière d'étoiles",
            "theme": (
                "Traverser un nuage de poussière cosmique en semant des "
                "étoiles : la régularité et l'entraide ouvrent la route."
            ),
            "badge_nom": "Semeur d'étoiles",
            "badge_emoji": "✨",
            "multiplicateur": 1.25,
        },
        {
            "nom": "Au-delà de la ceinture",
            "theme": (
                "Cap sur la ceinture d'astéroïdes et les confins : une "
                "saison exigeante pour les explorateurs les plus déterminés."
            ),
            "badge_nom": "Explorateur des confins",
            "badge_emoji": "🪐",
            "multiplicateur": 1.5,
        },
    )
    return tuple(
        {
            "id": CANDIDAT_IDS[index],
            "slot": index,
            **candidat,
        }
        for index, candidat in enumerate(donnees)
    )


def catalogue_statique() -> tuple[dict, ...]:
    """Catalogue de secours, utilisable même sans base ni Gemini."""
    return _candidats_statiques()


def _noms_existants(environnement: str) -> list[str]:
    env = _env(environnement)
    noms: list[str] = []
    conn = db.get_connection()
    try:
        lignes = conn.execute(
            "SELECT nom FROM saisons WHERE environnement = ? "
            "UNION SELECT nom FROM badges_catalogue "
            "WHERE environnement = ? AND source = 'saison'",
            (env, env),
        ).fetchall()
        noms = [str(ligne[0]) for ligne in lignes if ligne[0]]
    except Exception:
        logger.warning(
            "Saisons : noms existants illisibles — prompt sans anti-doublon",
            exc_info=True,
        )
    finally:
        conn.close()
    return noms


def _prompt_catalogue(
    periode: str, noms_existants: list[str]
) -> str:
    debut = date.fromisoformat(str(periode))
    fin = debut + timedelta(days=DUREE_SAISON_JOURS)
    interdits = " · ".join(noms_existants[:30]) or "aucun"
    return (
        "Tu prépares la prochaine saison de progression d'une communauté "
        "francophone d'astronomie et d'espace (Sentinelle Spatiale).\n"
        f"La saison durera {DUREE_SAISON_JOURS} jours, du {debut.isoformat()} "
        f"au {fin.isoformat()}.\n"
        "Retourne UNIQUEMENT un tableau JSON de 3 objets, sans texte avant "
        "ou après. Chaque objet contient exactement : nom, theme, "
        "badge_nom, badge_emoji, multiplicateur.\n"
        'Exemple de forme : {"nom":"Les veilleurs de l\'orbite",'
        '"theme":"Une saison de veille et de coopération...",'
        '"badge_nom":"Veilleur orbital","badge_emoji":"🛰️",'
        '"multiplicateur":1.0}\n'
        "Contraintes :\n"
        "- nom de 3 à 70 caractères, unique et évocateur ;\n"
        "- theme de 30 à 150 caractères, concret et chaleureux ;\n"
        "- badge_nom de 3 à 60 caractères, propre à la saison ;\n"
        "- badge_emoji : UN seul emoji spatial ;\n"
        "- multiplicateur entre 1.0 et 2.0, avec une décimale ;\n"
        "- les trois propositions sont classées par multiplicateur "
        "croissant : la première est la plus accessible, la troisième la "
        "plus ambitieuse ;\n"
        "- trois thèmes et trois badges distincts, sans lien, mention "
        "Discord, publicité ni markdown ;\n"
        "- ne propose NI dates NI paliers NI récompenses : le code les "
        "fixe.\n"
        f"Noms déjà utilisés (saisons et badges), à ne pas réutiliser : "
        f"{interdits}."
    )


def _valider_catalogue(
    reponse, noms_existants: list[str]
) -> tuple[tuple[dict, ...] | None, str]:
    """Valide le JSON Gemini ; toute anomalie rejette le lot entier."""
    if not isinstance(reponse, list) or len(reponse) != NB_CANDIDATS:
        return None, "trois propositions attendues"

    existants = {str(nom).casefold() for nom in noms_existants}
    noms: set[str] = set()
    badges: set[str] = set()
    resultat: list[dict] = []

    for index, item in enumerate(reponse):
        if not isinstance(item, dict):
            return None, "objet de saison attendu"

        nom = _texte_propre(item.get("nom"), 3, 70)
        theme = _texte_propre(item.get("theme"), 30, 150)
        badge_nom = _texte_propre(item.get("badge_nom"), 3, 60)
        badge_emoji = _emoji_propre(item.get("badge_emoji"))
        multiplicateur = _flottant(item.get("multiplicateur"))

        if not nom:
            return None, f"nom absent ou hors longueur (proposition {index + 1})"
        if not theme:
            return None, f"thème absent ou hors longueur (proposition {index + 1})"
        if not badge_nom:
            return None, f"badge absent ou hors longueur (proposition {index + 1})"
        if not badge_emoji:
            return None, f"emoji absent ou invalide (proposition {index + 1})"
        if multiplicateur is None:
            return None, f"multiplicateur invalide (proposition {index + 1})"
        if not MULTIPLICATEUR_IA_MIN <= multiplicateur <= MULTIPLICATEUR_IA_MAX:
            return None, (
                f"multiplicateur {multiplicateur:g} hors bornes "
                f"({MULTIPLICATEUR_IA_MIN:g}-{MULTIPLICATEUR_IA_MAX:g})"
            )
        if _contient_interdit(nom):
            return None, f"nom avec mention ou lien ({nom})"
        if _contient_interdit(theme):
            return None, f"thème avec mention ou lien ({nom})"
        if _contient_interdit(badge_nom):
            return None, f"badge avec mention ou lien ({badge_nom})"
        if nom.casefold() in existants:
            return None, f"nom déjà utilisé ({nom})"
        if badge_nom.casefold() in existants:
            return None, f"badge déjà utilisé ({badge_nom})"
        if nom.casefold() in noms:
            return None, f"nom en double ({nom})"
        if badge_nom.casefold() in badges:
            return None, f"badge en double ({badge_nom})"

        noms.add(nom.casefold())
        badges.add(badge_nom.casefold())
        resultat.append({
            "id": CANDIDAT_IDS[index],
            "slot": index,
            "nom": nom,
            "theme": theme,
            "badge_nom": badge_nom,
            "badge_emoji": badge_emoji,
            "multiplicateur": round(multiplicateur, 2),
        })

    multiplicateurs = [candidat["multiplicateur"] for candidat in resultat]
    if multiplicateurs != sorted(multiplicateurs):
        return None, "multiplicateurs non classés par ordre croissant"
    return tuple(resultat), ""


_SERVICE_GEMINI = None


def _service_gemini():
    """Client Gemini dédié : un prompt de saison peut dépasser 8 secondes."""
    global _SERVICE_GEMINI
    if _SERVICE_GEMINI is not None:
        return _SERVICE_GEMINI
    if not os.getenv("GEMINI_API_KEY"):
        return None
    try:
        from sentinelle.modules.apod.translation_service import (
            APODTranslationService,
        )

        _SERVICE_GEMINI = APODTranslationService(timeout_ms=20000)
        return _SERVICE_GEMINI
    except Exception as exc:
        logger.warning("Saisons : client Gemini indisponible (%s)", exc)
        return None


def _demander_json(prompt: str):
    service = _service_gemini()
    if service is None:
        return None
    from sentinelle.core import gemini_utils

    return gemini_utils.demander_json(service, prompt, type_attendu=list)


def generer_catalogue(
    periode: str,
    *,
    environnement: str = "prod",
    demander_json=None,
) -> tuple[tuple[dict, ...], str]:
    """Génère et valide trois candidates ; repli statique sinon."""
    demandeur = demander_json or _demander_json
    noms_existants = _noms_existants(environnement)
    prompt = _prompt_catalogue(periode, noms_existants)
    try:
        reponse = demandeur(prompt)
    except Exception:
        logger.warning(
            "Saisons : Gemini indisponible pour la saison du %s — repli statique",
            periode, exc_info=True,
        )
        return catalogue_statique(), SOURCE_FALLBACK

    if not reponse:
        logger.warning(
            "Saisons : Gemini n'a pas renvoyé de propositions pour %s — "
            "repli statique",
            periode,
        )
        return catalogue_statique(), SOURCE_FALLBACK

    candidats, motif = _valider_catalogue(reponse, noms_existants)
    if candidats is None:
        logger.warning(
            "Saisons : propositions Gemini refusées pour %s (%s) — "
            "repli statique",
            periode, motif,
        )
        return catalogue_statique(), SOURCE_FALLBACK

    logger.info(
        "🌌 Saisons : catalogue Gemini %s — %s",
        periode,
        " · ".join(
            f"{candidat['nom']} (×{candidat['multiplicateur']:g})"
            for candidat in candidats
        ),
    )
    return candidats, SOURCE_GEMINI


def _lire_catalogue(
    periode: str, environnement: str = "prod"
) -> tuple[tuple[dict, ...], str] | None:
    conn = db.get_connection()
    try:
        ligne = conn.execute(
            "SELECT candidats, source FROM saisons_catalogues "
            "WHERE periode = ? AND environnement = ?",
            (str(periode), _env(environnement)),
        ).fetchone()
    except Exception:
        logger.warning(
            "Saisons : catalogue %s illisible — repli statique",
            periode, exc_info=True,
        )
        return None
    finally:
        conn.close()

    if ligne is None:
        return None
    try:
        candidats = json.loads(ligne["candidats"])
    except (TypeError, ValueError):
        logger.warning(
            "Saisons : catalogue %s n'est pas du JSON valide — repli statique",
            periode,
        )
        return None
    if not isinstance(candidats, list) or len(candidats) != NB_CANDIDATS:
        logger.warning(
            "Saisons : catalogue %s ne contient pas trois candidates — "
            "repli statique",
            periode,
        )
        return None

    resultat = []
    for index, candidat in enumerate(candidats):
        if not isinstance(candidat, dict):
            return None
        if (
            str(candidat.get("id") or "") != CANDIDAT_IDS[index]
            or candidat.get("slot") != index
        ):
            logger.warning(
                "Saisons : catalogue %s invalide (slot %s) — repli statique",
                periode, index,
            )
            return None
        multiplicateur = _flottant(candidat.get("multiplicateur"))
        if (
            not str(candidat.get("nom") or "").strip()
            or not str(candidat.get("theme") or "").strip()
            or not str(candidat.get("badge_nom") or "").strip()
            or not _emoji_propre(candidat.get("badge_emoji"))
            or multiplicateur is None
            or not MULTIPLICATEUR_IA_MIN <= multiplicateur <= MULTIPLICATEUR_IA_MAX
        ):
            logger.warning(
                "Saisons : catalogue %s corrompu (slot %s) — repli statique",
                periode, index,
            )
            return None
        resultat.append({
            "id": CANDIDAT_IDS[index],
            "slot": index,
            "nom": str(candidat["nom"]).strip(),
            "theme": str(candidat["theme"]).strip(),
            "badge_nom": str(candidat["badge_nom"]).strip(),
            "badge_emoji": str(candidat["badge_emoji"]).strip(),
            "multiplicateur": round(multiplicateur, 2),
        })
    return tuple(resultat), str(ligne["source"] or SOURCE_FALLBACK)


def catalogue_avec_source(
    periode: str, environnement: str = "prod"
) -> tuple[tuple[dict, ...], str]:
    """Catalogue d'une période et son origine (`gemini` ou `fallback`)."""
    stocke = _lire_catalogue(periode, environnement)
    if stocke is not None:
        return stocke
    return catalogue_statique(), SOURCE_FALLBACK


def catalogue_pour(
    periode: str, environnement: str = "prod"
) -> tuple[dict, ...]:
    return catalogue_avec_source(periode, environnement)[0]


def enregistrer_catalogue(
    periode: str,
    candidats: tuple[dict, ...],
    source: str,
    *,
    environnement: str = "prod",
    maintenant: datetime | None = None,
) -> None:
    """Écrit le catalogue de la période (une seule version, immuable)."""
    env = _env(environnement)
    genere_le = _utc_iso(_maintenant(maintenant))
    conn = db.get_connection()
    try:
        conn.execute(
            """
            INSERT INTO saisons_catalogues
                (periode, environnement, candidats, source, genere_le)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(periode, environnement) DO UPDATE SET
                candidats = excluded.candidats,
                source = excluded.source,
                genere_le = excluded.genere_le
            """,
            (
                str(periode),
                env,
                json.dumps([dict(c) for c in candidats], ensure_ascii=False),
                str(source),
                genere_le,
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _peut_regenerer(row: dict | None) -> bool:
    """Seule une rotation encore en attente peut recevoir un nouveau lot."""
    return row is None or (
        row.get("source") == SOURCE_ROTATION
        and row.get("statut") == STATUT_EN_ATTENTE
    )


def garantir_catalogue(
    periode: str,
    *,
    environnement: str = "prod",
    maintenant: datetime | None = None,
    demander_json=None,
) -> dict:
    """Garantit un catalogue figé, sans jamais écraser un choix admin.

    Un repli statique est retenté aux cycles suivants tant que la sélection
    est en rotation. Dès qu'un choix admin existe, le catalogue est figé.
    """
    row = _lire_selection(periode, environnement)
    stocke = _lire_catalogue(periode, environnement)

    if stocke is not None:
        candidats, source = stocke
        if source == SOURCE_FALLBACK and _peut_regenerer(row):
            candidats, source = generer_catalogue(
                periode,
                environnement=environnement,
                demander_json=demander_json,
            )
            if source == SOURCE_GEMINI:
                try:
                    enregistrer_catalogue(
                        periode, candidats, source,
                        environnement=environnement,
                        maintenant=maintenant,
                    )
                    logger.info(
                        "Saisons : catalogue %s recalé sur Gemini", periode
                    )
                except Exception:
                    logger.exception(
                        "Saisons : catalogue Gemini %s non enregistré", periode
                    )
                stocke = (candidats, source)
        return {
            "periode": str(periode),
            "candidats": stocke[0],
            "source": stocke[1],
            "stocke": True,
        }

    candidats, source = generer_catalogue(
        periode,
        environnement=environnement,
        demander_json=demander_json,
    )
    try:
        enregistrer_catalogue(
            periode, candidats, source,
            environnement=environnement,
            maintenant=maintenant,
        )
        logger.info(
            "Saisons : catalogue %s enregistré (%s)", periode, source
        )
    except Exception:
        logger.exception(
            "Saisons : catalogue %s non enregistré", periode
        )
    return {
        "periode": str(periode),
        "candidats": candidats,
        "source": source,
        "stocke": False,
    }


def _assurer_selection(
    periode: str, environnement: str = "prod"
) -> dict:
    """Crée la ligne de rotation si elle manque, sans écraser un choix."""
    env = _env(environnement)
    conn = db.get_connection()
    try:
        conn.execute(
            """
            INSERT INTO saisons_selections
                (periode, environnement, candidat_id, source, statut)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(periode, environnement) DO NOTHING
            """,
            (
                str(periode), env, CANDIDAT_IDS[0], SOURCE_ROTATION,
                STATUT_EN_ATTENTE,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    row = _lire_selection(periode, environnement)
    if row is None:
        raise RuntimeError("sélection de saison introuvable après création")
    return row


def etat_selection(
    *,
    environnement: str = "prod",
    maintenant: datetime | None = None,
) -> dict:
    """Fenêtre de choix courante, ou état de la prochaine saison à ouvrir."""
    now = _maintenant(maintenant)
    active = saisons.saison_active(environnement)
    if active is not None:
        paquet = _paquet_periode(active)
        if now >= paquet["echeance"]:
            statut = "echeance"
        elif now >= paquet["ouverture"]:
            statut = "ouverte"
        else:
            statut = "hors_fenetre"
        return {**paquet, "statut": statut, "active": active}

    row = _derniere_selection(
        environnement,
        periode_max=now.date().isoformat(),
        statuts=(STATUT_EN_ATTENTE, STATUT_VERROUILLEE),
    )
    if row is not None:
        debut = date.fromisoformat(str(row["periode"]))
        return {
            "periode": str(row["periode"]),
            "debut": str(row["periode"]),
            "fin": (debut + timedelta(days=DUREE_SAISON_JOURS)).isoformat(),
            "echeance": datetime.combine(debut, time.min, tzinfo=TZ_PARIS),
            "ouverture": datetime.combine(debut, time.min, tzinfo=TZ_PARIS),
            "statut": "a_activer",
            "active": None,
            "selection": row,
        }
    return {
        "statut": "sans_saison",
        "active": None,
        "periode": None,
        "debut": None,
        "fin": None,
        "echeance": None,
        "ouverture": None,
    }


def selection_pour(
    periode: str, environnement: str = "prod"
) -> dict | None:
    row = _lire_selection(periode, environnement)
    if row is None:
        return None
    catalogue, source = catalogue_avec_source(periode, environnement)
    return _detail_selection(row, catalogue, source)


def preparer_selection(
    *,
    environnement: str = "prod",
    maintenant: datetime | None = None,
    demander_json=None,
) -> dict:
    """Prépare la fenêtre ouverte : catalogue, ligne de rotation, détail.

    Retourne l'état complet ; `statut == "ouverte"` signifie qu'un message
    interactif doit être publié ou rafraîchi dans #admin.
    """
    etat = etat_selection(
        environnement=environnement, maintenant=maintenant
    )
    if etat.get("statut") != "ouverte":
        return etat

    catalogue = garantir_catalogue(
        etat["periode"],
        environnement=environnement,
        maintenant=maintenant,
        demander_json=demander_json,
    )
    row = _assurer_selection(etat["periode"], environnement)
    return {
        **etat,
        "catalogue": catalogue["candidats"],
        "source_catalogue": catalogue["source"],
        "selection": _detail_selection(
            row, catalogue["candidats"], catalogue["source"]
        ),
    }


def choisir(
    periode: str,
    candidat_id: str,
    choisie_par: str | None,
    *,
    environnement: str = "prod",
    maintenant: datetime | None = None,
) -> dict:
    """Enregistre le choix admin, encore modifiable jusqu'à l'échéance."""
    now = _maintenant(maintenant)
    etat = etat_selection(
        environnement=environnement, maintenant=now
    )
    if etat.get("statut") != "ouverte":
        return {"ok": False, "erreur": "La sélection n'est pas ouverte."}
    if str(etat.get("periode")) != str(periode):
        return {
            "ok": False,
            "erreur": "Cette sélection concerne une autre période.",
        }
    if str(candidat_id) not in CANDIDAT_IDS:
        return {"ok": False, "erreur": "Candidat inconnu."}

    row = _lire_selection(periode, environnement)
    if row is None:
        return {"ok": False, "erreur": "Sélection introuvable."}
    if row.get("statut") != STATUT_EN_ATTENTE:
        return {"ok": False, "erreur": "La sélection est déjà verrouillée."}

    conn = db.get_connection()
    try:
        curseur = conn.execute(
            """
            UPDATE saisons_selections
            SET candidat_id = ?, source = ?, choisie_par = ?, date_choix = ?,
                date_maj = datetime('now')
            WHERE id = ? AND environnement = ? AND statut = ?
            """,
            (
                str(candidat_id),
                SOURCE_ADMIN,
                str(choisie_par or "l'équipe")[:80],
                _utc_iso(now),
                int(row["id"]),
                _env(environnement),
                STATUT_EN_ATTENTE,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    if not curseur.rowcount:
        return {
            "ok": False,
            "erreur": "La sélection a changé entre-temps ; réessaie.",
        }
    return {"ok": True, "selection": selection_pour(periode, environnement)}


def verrouiller_echeances(
    *,
    environnement: str = "prod",
    maintenant: datetime | None = None,
) -> list[dict]:
    """Verrouille les sélections dont la saison aurait dû commencer."""
    now = _maintenant(maintenant)
    today = now.date().isoformat()
    env = _env(environnement)
    conn = db.get_connection()
    try:
        lignes = conn.execute(
            f"SELECT {', '.join(_COLONNES)} FROM saisons_selections "
            "WHERE environnement = ? AND periode <= ? AND statut = ? "
            "ORDER BY periode",
            (env, today, STATUT_EN_ATTENTE),
        ).fetchall()
    finally:
        conn.close()

    resultats = []
    for ligne in lignes:
        row = _ligne_selection(ligne)
        if row is None:
            continue
        conn = db.get_connection()
        try:
            curseur = conn.execute(
                """
                UPDATE saisons_selections
                SET statut = ?, date_verrouillage = ?, date_maj = datetime('now')
                WHERE id = ? AND environnement = ? AND statut = ?
                """,
                (
                    STATUT_VERROUILLEE,
                    _utc_iso(now),
                    int(row["id"]),
                    env,
                    STATUT_EN_ATTENTE,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        if curseur.rowcount:
            detail = selection_pour(row["periode"], environnement)
            if detail is not None:
                resultats.append(detail)
    return resultats


def _selection_a_activer(
    environnement: str, today: str
) -> dict | None:
    return _derniere_selection(
        environnement,
        periode_max=today,
        statuts=(STATUT_EN_ATTENTE, STATUT_VERROUILLEE),
    )


def _creer_depuis_candidat(
    candidat: dict,
    debut: str,
    fin: str,
    row: dict,
    environnement: str,
) -> dict:
    if row.get("source") == SOURCE_ADMIN:
        cree_par = f"choix admin ({row.get('choisie_par') or 'équipe'})"
    elif row.get("source") == SOURCE_ROTATION:
        cree_par = "rotation automatique"
    else:
        cree_par = "sélection automatique"

    arguments = {
        "theme": str(candidat.get("theme") or "")[:saisons.MAX_THEME],
        "multiplicateur": candidat.get("multiplicateur", 1.0),
        "badge_nom": str(candidat.get("badge_nom") or "")[:saisons.MAX_NOM],
        "badge_emoji": str(candidat.get("badge_emoji") or "🌌")[:8],
        "cree_par": cree_par[:80],
        "environnement": environnement,
    }
    resultat = saisons.creer(
        str(candidat.get("nom") or "")[:saisons.MAX_NOM],
        debut,
        fin,
        **arguments,
    )
    if resultat.get("ok"):
        return resultat

    # Une saison close peut déjà porter ce nom (ou ce badge) : on date la
    # nouvelle plutôt que de rester sans saison active.
    logger.warning(
        "Saisons : création de « %s » refusée (%s) — nouvelle tentative datée",
        candidat.get("nom"), resultat.get("erreur"),
    )
    nom = f"{candidat.get('nom')} ({debut})"[:saisons.MAX_NOM]
    arguments["badge_nom"] = (
        f"{candidat.get('badge_nom')} ({debut})"[:saisons.MAX_NOM]
    )
    return saisons.creer(nom, debut, fin, **arguments)


def _marquer_activee(
    selection_id: int, saison_id: int, environnement: str
) -> None:
    conn = db.get_connection()
    try:
        conn.execute(
            """
            UPDATE saisons_selections
            SET statut = ?, saison_id = ?, date_maj = datetime('now')
            WHERE id = ? AND environnement = ?
            """,
            (
                STATUT_ACTIVEE,
                int(saison_id),
                int(selection_id),
                _env(environnement),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _lier_selection_active(
    active: dict, environnement: str
) -> bool:
    """Rattache une saison ouverte à sa sélection après un incident."""
    env = _env(environnement)
    conn = db.get_connection()
    try:
        lignes = conn.execute(
            f"SELECT {', '.join(_COLONNES)} FROM saisons_selections "
            "WHERE environnement = ? AND saison_id IS NULL "
            "AND periode <= ? ORDER BY periode DESC LIMIT 3",
            (env, str(active["date_debut"])),
        ).fetchall()
    finally:
        conn.close()

    for ligne in lignes:
        row = _ligne_selection(ligne)
        if row is None:
            continue
        catalogue, _ = catalogue_avec_source(row["periode"], environnement)
        candidat = _candidat(catalogue, row["candidat_id"])
        noms = {
            str(candidat.get("nom")),
            f"{candidat.get('nom')} ({active['date_debut']})",
            f"{candidat.get('nom')} ({row['periode']})",
        }
        if (
            str(active["nom"]) in noms
            or str(active["date_debut"]) == str(row["periode"])
        ):
            _marquer_activee(int(row["id"]), int(active["id"]), environnement)
            return True
    return False


def activer_saison_suivante(
    *,
    jour: str | None = None,
    environnement: str = "prod",
    creer_sans_selection: bool = False,
) -> dict:
    """Ouvre la saison choisie si aucune saison active ne reste.

    `creer_sans_selection=True` est utilisé par la boucle quotidienne : si
    la fenêtre a été entièrement manquée (bot arrêté), une saison de
    continuité est ouverte plutôt que de laisser le serveur sans saison.
    L'amorçage du premier cycle garde `False` pour conserver sa saison
    statique historique « Cap sur les confins ».
    """
    today = str(jour or niveaux.jour_paris())
    env = _env(environnement)
    active = saisons.saison_active(env)

    if active is not None and str(active["date_fin"]) < today:
        fermeture = saisons.cloturer(
            active["id"], environnement=env,
            date_cloture=str(active["date_fin"]),
        )
        if not fermeture.get("ok"):
            logger.warning(
                "Saisons : clôture de « %s » impossible (%s)",
                active.get("nom"), fermeture.get("erreur"),
            )
            active = saisons.saison_active(env)
        else:
            active = None

    if active is not None:
        _lier_selection_active(active, env)
        return {
            "ok": True,
            "creee": False,
            "saison": active,
            "selection": None,
        }

    row = _selection_a_activer(env, today)
    if row is None:
        if not creer_sans_selection:
            return {"ok": True, "creee": False, "saison": None, "selection": None}
        row = {
            "id": None,
            "periode": today,
            "candidat_id": CANDIDAT_IDS[0],
            "source": SOURCE_ROTATION,
            "choisie_par": None,
        }
        catalogue = catalogue_statique()
    else:
        catalogue, _ = catalogue_avec_source(row["periode"], env)

    candidat = _candidat(catalogue, row["candidat_id"])
    debut = str(row["periode"])
    fin = (
        date.fromisoformat(debut) + timedelta(days=DUREE_SAISON_JOURS)
    ).isoformat()
    if fin < today:
        # Saison entièrement ratée pendant un arrêt prolongé : on repart
        # d'aujourd'hui, avec le même nom et les mêmes réglages.
        debut = today
        fin = (
            date.fromisoformat(today) + timedelta(days=DUREE_SAISON_JOURS)
        ).isoformat()

    resultat = _creer_depuis_candidat(
        candidat, debut, fin, row, env
    )
    if not resultat.get("ok"):
        active = saisons.saison_active(env)
        if active is not None:
            _lier_selection_active(active, env)
            return {
                "ok": True,
                "creee": False,
                "saison": active,
                "selection": None,
            }
        return {
            "ok": False,
            "creee": False,
            "saison": None,
            "erreur": str(resultat.get("erreur") or "création impossible"),
        }

    saison = resultat["saison"]
    if row.get("id") is not None:
        try:
            _marquer_activee(int(row["id"]), int(saison["id"]), env)
        except Exception:
            logger.exception(
                "Saisons : sélection %s non marquée active", row.get("id")
            )
    logger.info(
        "🌌 Saison ouverte depuis la sélection : %s (%s → %s, ×%g)",
        saison["nom"], saison["date_debut"], saison["date_fin"],
        float(saison["multiplicateur"]),
    )
    return {
        "ok": True,
        "creee": True,
        "saison": saison,
        "selection": (
            selection_pour(row["periode"], env)
            if row.get("id") is not None else None
        ),
    }


def derniere_selection_a_finaliser(
    *,
    environnement: str = "prod",
    jour: str | None = None,
) -> dict | None:
    """Dernière sélection verrouillée ou ouverte, pour éditer le message."""
    today = str(jour or niveaux.jour_paris())
    row = _derniere_selection(
        environnement,
        periode_max=today,
        statuts=(STATUT_VERROUILLEE, STATUT_ACTIVEE),
    )
    if row is None:
        return None
    catalogue, source = catalogue_avec_source(row["periode"], environnement)
    detail = _detail_selection(row, catalogue, source)
    saison = None
    if row.get("saison_id") is not None:
        saison = saisons.trouver(int(row["saison_id"]), environnement)
    detail["saison"] = saison
    return detail


def selections_a_annoncer(
    environnement: str = "prod",
) -> list[dict]:
    """Saisons ouvertes par la sélection et pas encore annoncées."""
    env = _env(environnement)
    limite = (
        date.fromisoformat(niveaux.jour_paris())
        - timedelta(days=FENETRE_ANNONCE_JOURS)
    ).isoformat()
    conn = db.get_connection()
    try:
        lignes = conn.execute(
            f"SELECT {', '.join(_COLONNES)} FROM saisons_selections "
            "WHERE environnement = ? AND saison_id IS NOT NULL "
            "AND date_annonce IS NULL ORDER BY periode DESC LIMIT 3",
            (env,),
        ).fetchall()
    finally:
        conn.close()

    resultats = []
    for ligne in lignes:
        row = _ligne_selection(ligne)
        if row is None:
            continue
        saison = saisons.trouver(int(row["saison_id"]), env)
        if saison is None or str(saison.get("date_fin")) < limite:
            continue
        resultats.append({"selection": row, "saison": saison})
    return resultats


def marquer_annonce(
    selection_id: int,
    *,
    environnement: str = "prod",
    maintenant: datetime | None = None,
) -> None:
    conn = db.get_connection()
    try:
        conn.execute(
            """
            UPDATE saisons_selections
            SET date_annonce = ?, date_maj = datetime('now')
            WHERE id = ? AND environnement = ?
            """,
            (
                _utc_iso(_maintenant(maintenant)),
                int(selection_id),
                _env(environnement),
            ),
        )
        conn.commit()
    finally:
        conn.close()
