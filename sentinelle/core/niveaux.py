"""
🏅 Niveaux de la communauté — XP, Éclats et classements (15/11/2026)

L'XP vient de l'activité réelle sur le serveur public : messages, interactions
et, à terme, quotidien, quiz, quêtes et événements. Aucun contenu de message
n'est lu : seuls l'auteur, le serveur et l'horodatage sont utilisés.

Deux compteurs distincts :
  - l'XP, progression permanente (30 niveaux, formule inchangée) ;
  - les Éclats ✨, monnaie cosmétique de la future boutique.

Le plafond quotidien est PERSISTANT : il est recalculé depuis `xp_journal`,
donc un redémarrage ne remet jamais 200 XP dans la journée d'un membre.
  - de 0 à 150 XP : 100 % du gain ;
  - de 150 à 200 XP : 50 % du gain ;
  - au-delà de 200 XP : plus rien.
Les récompenses de quête seront exemptées via `appliquer_plafond=False`.

Le mode test utilise `xp_test` / `eclats_test` et `environnement='test'` :
les essais dans #tests ne polluent jamais le classement réel et se vident
avec `reinitialiser_environnement_test()`.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sentinelle.core import database as db
from sentinelle.utils.time_utils import MOIS_FR

#: XP gagné par un message éligible (avec anti-spam côté activité).
XP_MESSAGE = 2
#: XP gagné par une interaction avec le bot (commande ou bouton).
XP_INTERACTION = 5

#: Plafond quotidien : 100 % jusque-là, puis 50 % jusqu'au plafond dur.
PLAFOND_PLEIN = 150
PLAFOND_JOUR = 200

#: Les récompenses de saison, d'événement et de quête ne sont jamais
#: multipliées : elles sont déjà le résultat d'un objectif.
SOURCES_SANS_MULTIPLICATEUR = frozenset({
    "saison", "evenement", "quete",
    "test_saison", "test_evenement", "test_quete",
})

TZ_PARIS = ZoneInfo("Europe/Paris")

#: 30 grades célestes, du plus petit au plus vaste. Chaque grade est un
#: OBJET PARTICULIER ; les huit rôles Discord sont les CATÉGORIES génériques
#: qui regroupent ces objets. Le troisième champ est la catégorie :
#: Lunes → Comètes → Planètes → Étoiles → Objets compacts → Trous noirs →
#: Galaxies → Structures cosmiques. Les objets compacts et les trous noirs
#: sont placés après les étoiles pour raconter la densité et l'échelle, pas
#: comme un simple classement en kilomètres. Aucun titre ne reprend le mot
#: « Sentinelle », qui reste le nom du bot et du serveur.
TITRES_NIVEAUX = (
    (1, "Lune", "Lunes"),
    (2, "Phobos", "Lunes"),
    (3, "Europe", "Lunes"),
    (4, "Titan", "Lunes"),
    (5, "Tchouri", "Comètes"),
    (6, "Halley", "Comètes"),
    (7, "Encke", "Comètes"),
    (8, "Hale-Bopp", "Comètes"),
    (9, "Mars", "Planètes"),
    (10, "Terre", "Planètes"),
    (11, "Saturne", "Planètes"),
    (12, "Jupiter", "Planètes"),
    (13, "Soleil", "Étoiles"),
    (14, "Sirius", "Étoiles"),
    (15, "Arcturus", "Étoiles"),
    (16, "Bételgeuse", "Étoiles"),
    (17, "Sirius B", "Objets compacts"),
    (18, "RX J1856", "Objets compacts"),
    (19, "Pulsar du Crabe", "Objets compacts"),
    (20, "SGR 1806-20", "Objets compacts"),
    (21, "Cygnus X-1", "Trous noirs"),
    (22, "Sagittarius A*", "Trous noirs"),
    (23, "TON 618", "Trous noirs"),
    (24, "Voie lactée", "Galaxies"),
    (25, "Andromède", "Galaxies"),
    (26, "IC 1101", "Galaxies"),
    (27, "Amas de la Vierge", "Structures cosmiques"),
    (28, "Laniakea", "Structures cosmiques"),
    (29, "Grand Mur d'Hercule", "Structures cosmiques"),
    (30, "Univers observable", "Structures cosmiques"),
)

#: Catégories dans l'ordre de progression. Elles sont déduites des grades :
#: une seule source de vérité pour les 8 rôles et pour les 30 objets.
CATEGORIES_NIVEAUX = tuple(
    dict.fromkeys(categorie for _, _, categorie in TITRES_NIVEAUX)
)

#: Niveaux qui reçoivent un rôle Discord : le premier niveau de chaque
#: catégorie. Les autres niveaux conservent le rôle de leur catégorie.
SEUILS_ROLES = tuple(
    next(
        seuil
        for seuil, _, categorie_grade in TITRES_NIVEAUX
        if categorie_grade == categorie
    )
    for categorie in CATEGORIES_NIVEAUX
)


def xp_pour_niveau(niveau: int) -> int:
    """XP cumulé nécessaire pour atteindre `niveau` (niveau 1 = 0 XP)."""
    niveau = max(1, int(niveau or 1))
    return 50 * (niveau - 1) * niveau


def niveau_pour_xp(xp: int) -> int:
    """Niveau correspondant à un capital d'XP (plafonné au niveau 30)."""
    xp = max(0, int(xp or 0))
    niveau = 1
    while niveau < len(TITRES_NIVEAUX) and xp_pour_niveau(niveau + 1) <= xp:
        niveau += 1
    return niveau


def titre_pour_niveau(niveau: int) -> str:
    """Nom de l'objet particulier du niveau (le dernier palier atteint)."""
    niveau = max(1, min(len(TITRES_NIVEAUX), int(niveau or 1)))
    return TITRES_NIVEAUX[niveau - 1][1]


def categorie_pour_niveau(niveau: int) -> str:
    """Catégorie générique du grade (le nom du rôle Discord)."""
    niveau = max(1, min(len(TITRES_NIVEAUX), int(niveau or 1)))
    return TITRES_NIVEAUX[niveau - 1][2]


def progression(xp: int) -> dict:
    """Niveau courant, seuils et pourcentage avant le niveau suivant."""
    xp = max(0, int(xp or 0))
    niveau = niveau_pour_xp(xp)
    seuil_actuel = xp_pour_niveau(niveau)
    if niveau >= len(TITRES_NIVEAUX):
        return {
            "niveau": niveau,
            "titre": titre_pour_niveau(niveau),
            "categorie": categorie_pour_niveau(niveau),
            "seuil_actuel": seuil_actuel,
            "seuil_suivant": seuil_actuel,
            "xp_dans_niveau": 0,
            "xp_requis": 0,
            "pourcentage": 100,
            "niveau_max": True,
        }
    seuil_suivant = xp_pour_niveau(niveau + 1)
    dans_niveau = xp - seuil_actuel
    requis = max(1, seuil_suivant - seuil_actuel)
    return {
        "niveau": niveau,
        "titre": titre_pour_niveau(niveau),
        "categorie": categorie_pour_niveau(niveau),
        "seuil_actuel": seuil_actuel,
        "seuil_suivant": seuil_suivant,
        "xp_dans_niveau": dans_niveau,
        "xp_requis": requis,
        "pourcentage": min(100, int(dans_niveau * 100 / requis)),
        "niveau_max": False,
    }


def barre_progression(pourcentage: int, largeur: int = 10) -> str:
    """Petite barre textuelle pour les embeds Discord."""
    pourcentage = max(0, min(100, int(pourcentage or 0)))
    remplis = (pourcentage * largeur + 50) // 100
    return "█" * remplis + "░" * (largeur - remplis)


#: Semaine 1 du serveur : le premier récap public (2026-W46).
#: Le compteur est CONTINU : il ne repart jamais à 1 au changement de mois,
#: de saison ou d'année. Les clés stockées restent des semaines ISO.
SEMAINE_OUVERTURE_SERVEUR = "2026-W46"


def _moment_paris(moment: datetime | None = None) -> datetime:
    moment = moment or datetime.now(TZ_PARIS)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=TZ_PARIS)
    return moment.astimezone(TZ_PARIS)


def jour_paris(moment: datetime | None = None) -> str:
    """Date calendaire parisienne `AAAA-MM-JJ` (réinitialisation à minuit)."""
    return _moment_paris(moment).date().isoformat()


def semaine_iso(moment: datetime | None = None) -> str:
    """Clé ISO de la semaine parisienne, ex. ``2026-W46``."""
    annee, semaine, _ = _moment_paris(moment).isocalendar()
    return f"{annee}-W{semaine:02d}"


def semaine_precedente(moment: datetime | None = None) -> str:
    """Clé de la semaine précédente (celle du récap du lundi)."""
    return semaine_iso(_moment_paris(moment) - timedelta(days=7))


def _lundi_semaine(semaine: str) -> date | None:
    """Lundi d'une clé ``2026-W46`` ou ``2026-S46``, sinon None."""
    try:
        texte = str(semaine).strip().upper()
        annee, brut = texte.split("-", 1)
        if brut[:1] not in {"W", "S"}:
            return None
        brut = brut[1:]
        if not annee.isdigit() or not brut.isdigit():
            return None
        return date.fromisocalendar(int(annee), int(brut), 1)
    except (AttributeError, TypeError, ValueError):
        return None


def numero_semaine_serveur(semaine: str) -> int | None:
    """Numéro CONTINU depuis la semaine 1 du serveur, sans remise à zéro."""
    lundi = _lundi_semaine(semaine)
    ouverture = _lundi_semaine(SEMAINE_OUVERTURE_SERVEUR)
    if lundi is None or ouverture is None:
        return None
    return (lundi - ouverture).days // 7 + 1


def libelle_semaine(semaine: str) -> str:
    """``2026-W46`` → ``Semaine 1`` pour les affichages publics.

    Le numéro vient de la première semaine du serveur, pas du calendrier
    ISO : ``2026-W47`` devient ``Semaine 2``, même après un changement
    d'année ou de saison.
    """
    numero = numero_semaine_serveur(semaine)
    if numero is None:
        return str(semaine)
    return f"Semaine {numero}"


def libelle_mois(mois: str) -> str:
    """``2026-11`` → ``Novembre 2026`` pour les affichages publics."""
    try:
        annee, numero = str(mois).split("-", 1)
        return f"{MOIS_FR[int(numero) - 1].capitalize()} {annee}"
    except (AttributeError, IndexError, TypeError, ValueError):
        return str(mois)


def mois_iso(moment: datetime | None = None) -> str:
    """Mois calendaire parisien, ex. ``2026-11``."""
    return _moment_paris(moment).strftime("%Y-%m")


def _nom_propre(nom: str | None) -> str:
    return (str(nom or "").strip() or "Membre")[:80]


def _valeur(ligne, cle: str, defaut=0):
    try:
        return ligne[cle] if ligne[cle] is not None else defaut
    except (KeyError, IndexError):
        return defaut


def _stats_depuis(valeurs: dict, rang: int | None = None) -> dict:
    xp = max(0, int(valeurs.get("xp") or 0))
    infos = progression(xp)
    return {
        "user_id": str(valeurs.get("user_id") or ""),
        "nom": _nom_propre(valeurs.get("nom")),
        "xp": xp,
        "eclats": max(0, int(valeurs.get("eclats") or 0)),
        "serie": max(0, int(valeurs.get("serie") or 0)),
        "total_quotidiens": max(0, int(valeurs.get("total_quotidiens") or 0)),
        "badge": valeurs.get("badge") or None,
        "rang": rang,
        **infos,
    }


def _rang(conn, xp: int, total_quotidiens: int) -> int:
    ligne = conn.execute(
        """
        SELECT COUNT(*) + 1
        FROM membres_niveaux
        WHERE xp > ? OR (xp = ? AND total_quotidiens > ?)
        """,
        (xp, xp, total_quotidiens),
    ).fetchone()
    return int(ligne[0] if ligne else 1)


def _xp_semaine(conn, user_id: str, semaine: str) -> int:
    ligne = conn.execute(
        """
        SELECT xp_gagne FROM membres_niveaux_hebdo
        WHERE user_id = ? AND semaine = ?
        """,
        (user_id, semaine),
    ).fetchone()
    return int(ligne[0] or 0) if ligne else 0


def _xp_jour(conn, user_id: str, environnement: str, jour: str) -> int:
    """XP créditée aujourd'hui, tous plafonds confondus."""
    ligne = conn.execute(
        """
        SELECT COALESCE(SUM(xp_credite), 0)
        FROM xp_journal
        WHERE user_id = ? AND environnement = ? AND jour = ?
        """,
        (user_id, environnement, jour),
    ).fetchone()
    return int(ligne[0] or 0) if ligne else 0


def _xp_jour_plafonne(conn, user_id: str, environnement: str, jour: str) -> int:
    """XP soumise au plafond aujourd'hui (les quêtes en seront exemptées)."""
    ligne = conn.execute(
        """
        SELECT COALESCE(SUM(xp_credite), 0)
        FROM xp_journal
        WHERE user_id = ? AND environnement = ? AND jour = ?
          AND soumis_plafond = 1
        """,
        (user_id, environnement, jour),
    ).fetchone()
    return int(ligne[0] or 0) if ligne else 0


def xp_jour_source(
    user_id: str | int, source: str, environnement: str = "prod",
    jour: str | None = None,
) -> int:
    """XP déjà gagnée aujourd'hui pour une source précise.

    Sert aux sous-plafonds : 10 XP de réactions reçues, 30 XP de vocal.
    """
    conn = db.get_connection()
    try:
        ligne = conn.execute(
            """
            SELECT COALESCE(SUM(xp_credite), 0)
            FROM xp_journal
            WHERE user_id = ? AND source = ? AND environnement = ? AND jour = ?
            """,
            (str(user_id), str(source), _environnement_valide(environnement),
             jour or jour_paris()),
        ).fetchone()
        return int(ligne[0] or 0) if ligne else 0
    finally:
        conn.close()


def _infos_plafond(xp_jour_plafonne: int) -> dict:
    deja = max(0, int(xp_jour_plafonne or 0))
    return {
        "xp_jour_plafonne": deja,
        "plafond_plein": PLAFOND_PLEIN,
        "plafond_jour": PLAFOND_JOUR,
        "plafond_pourcentage": min(100, int(deja * 100 / PLAFOND_JOUR)),
        "plafond_atteint": deja >= PLAFOND_JOUR,
        "xp_restant_plein": max(0, PLAFOND_PLEIN - deja),
        "xp_restant_total": max(0, PLAFOND_JOUR - deja),
    }


def credit_plafonne(montant: int, deja: int) -> int:
    """XP réellement créditée pour `montant` demandé, `deja` déjà gagnée.

    Le palier 150 → 200 rapporte la moitié. Les arrondis sont volontairement
    entiers et floor : deux messages de 2 XP peuvent donner 1 XP chacun, mais
    le total ne dépasse JAMAIS 200. Cette fonction est publique pour que
    /profil puisse expliquer le prochain gain sans dupliquer la règle.
    """
    montant = max(0, int(montant or 0))
    deja = max(0, int(deja or 0))
    if montant == 0 or deja >= PLAFOND_JOUR:
        return 0
    if deja < PLAFOND_PLEIN:
        plein = min(montant, PLAFOND_PLEIN - deja)
        reste = montant - plein
        # La moitié s'applique AU GAIN ; la capacité restante, elle, se
        # compte en XP créditée : à 150, il reste 50 XP à prendre (pas 25).
        demi = min(reste // 2, max(0, PLAFOND_JOUR - (deja + plein)))
        return plein + demi
    return min(montant // 2, max(0, PLAFOND_JOUR - deja))


def _environnement_valide(environnement: str | None) -> str:
    return "test" if environnement == "test" else "prod"


def _multiplicateur_saison(conn, environnement: str, jour: str) -> float:
    """Multiplicateur de la saison active, ou 1.0.

    La saison est une donnée de la migration 010 ; si elle n'est pas encore
    présente (très vieille base, test isolé), on ne bloque jamais un gain.
    """
    try:
        ligne = conn.execute(
            """
            SELECT multiplicateur FROM saisons
            WHERE environnement = ? AND statut = 'active'
              AND date_debut <= ? AND date_fin >= ?
            LIMIT 1
            """,
            (environnement, jour, jour),
        ).fetchone()
    except Exception:
        return 1.0
    if ligne is None:
        return 1.0
    try:
        return max(1.0, min(5.0, float(ligne[0] or 1.0)))
    except (TypeError, ValueError):
        return 1.0


def stats_membre(
    user_id: str | int, nom: str | None = None, environnement: str = "prod"
) -> dict:
    """État d'un membre ; un membre sans activité est niveau 1 à 0 XP."""
    identifiant = str(user_id)
    env = _environnement_valide(environnement)
    conn = db.get_connection()
    try:
        ligne = conn.execute(
            """
            SELECT user_id, nom, xp, eclats, xp_test, eclats_test, serie,
                   serie_test, total_quotidiens, badge, badge_test
            FROM membres_niveaux WHERE user_id = ?
            """,
            (identifiant,),
        ).fetchone()
        if ligne is None:
            valeurs = {
                "user_id": identifiant, "nom": nom, "xp": 0, "eclats": 0,
                "serie": 0, "total_quotidiens": 0, "badge": None,
            }
        else:
            valeurs = dict(ligne)
            valeurs["nom"] = valeurs.get("nom") or nom
            if env == "test":
                valeurs["xp"] = valeurs.get("xp_test") or 0
                valeurs["eclats"] = valeurs.get("eclats_test") or 0
                valeurs["serie"] = valeurs.get("serie_test") or 0
                valeurs["badge"] = valeurs.get("badge_test")
        rang = None
        if env == "prod" and ligne is not None:
            rang = _rang(
                conn,
                int(valeurs.get("xp") or 0),
                int(valeurs.get("total_quotidiens") or 0),
            )
        etat = _stats_depuis(valeurs, rang=rang)
        semaine = semaine_iso()
        if env == "test":
            ligne_semaine = conn.execute(
                """
                SELECT COALESCE(SUM(xp_credite), 0) FROM xp_journal
                WHERE user_id = ? AND environnement = 'test' AND semaine = ?
                """,
                (identifiant, semaine),
            ).fetchone()
            etat["xp_semaine"] = int(ligne_semaine[0] or 0) if ligne_semaine else 0
        else:
            etat["xp_semaine"] = _xp_semaine(conn, identifiant, semaine)
        etat["semaine"] = semaine
        etat["environnement"] = env
        etat["xp_jour"] = _xp_jour(conn, identifiant, env, jour_paris())
        etat.update(_infos_plafond(
            _xp_jour_plafonne(conn, identifiant, env, jour_paris())
        ))
        return etat
    finally:
        conn.close()


def ajouter_xp(
    user_id: str | int,
    nom: str | None = None,
    montant: int = 0,
    semaine: str | None = None,
    *,
    source: str = "activite",
    reference: str | None = None,
    eclats: int = 0,
    appliquer_plafond: bool = True,
    appliquer_multiplicateur: bool = True,
    environnement: str = "prod",
    fil_id: str | None = None,
) -> dict:
    """Crédite de l'XP (et éventuellement des Éclats) en une transaction.

    `reference` rend le gain idempotent : un message ou une interaction
    rejoués par la gateway ne créditent pas deux fois. Le plafond est
    recalculé depuis le journal, pas depuis une variable mémoire.

    Retourne l'état complet avec `gagne`, `xp_demande`, `plafonne` et
    `niveau_avant` pour permettre l'annonce d'un palier.
    """
    identifiant = str(user_id)
    env = _environnement_valide(environnement)
    demande = max(0, int(montant or 0))
    eclats = max(0, int(eclats or 0))
    reference = str(reference) if reference else None
    fil_id = str(fil_id) if fil_id else None
    nom_propre = _nom_propre(nom)
    maintenant = datetime.now(timezone.utc).isoformat(timespec="seconds")
    jour = jour_paris()
    cle_semaine = semaine or semaine_iso()

    conn = db.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if reference:
            deja_ref = conn.execute(
                "SELECT id FROM xp_journal WHERE reference = ?", (reference,)
            ).fetchone()
            if deja_ref is not None:
                conn.rollback()
                etat = stats_membre(identifiant, nom, environnement=env)
                etat.update({
                    "gagne": 0,
                    "xp_demande": demande,
                    "plafonne": False,
                    "doublon": True,
                    "niveau_avant": etat["niveau"],
                })
                return etat

        # Le multiplicateur de saison porte sur le gain demandé, pas sur les
        # récompenses déjà méritées (saison, événement, quête).
        if (
            appliquer_multiplicateur
            and demande > 0
            and str(source or "activite") not in SOURCES_SANS_MULTIPLICATEUR
        ):
            multi = _multiplicateur_saison(conn, env, jour)
            if multi > 1.0:
                demande = max(1, int(round(demande * multi)))

        ligne = conn.execute(
            """
            SELECT user_id, nom, xp, eclats, xp_test, eclats_test, serie,
                   serie_test, total_quotidiens, badge, badge_test
            FROM membres_niveaux WHERE user_id = ?
            """,
            (identifiant,),
        ).fetchone()
        if ligne is None:
            ancien_xp = 0
            anciens_eclats = 0
            serie = 0
            total = 0
            badge = None
            nom_garde = nom_propre
        else:
            ancien_xp = int(
                (_valeur(ligne, "xp_test") if env == "test" else _valeur(ligne, "xp")) or 0
            )
            anciens_eclats = int(
                (_valeur(ligne, "eclats_test") if env == "test"
                 else _valeur(ligne, "eclats")) or 0
            )
            serie = int(
                (_valeur(ligne, "serie_test") if env == "test"
                 else _valeur(ligne, "serie")) or 0
            )
            total = int(_valeur(ligne, "total_quotidiens") or 0)
            badge = (
                _valeur(ligne, "badge_test", None) if env == "test"
                else _valeur(ligne, "badge", None)
            )
            nom_garde = _nom_propre(_valeur(ligne, "nom") or nom_propre)

        deja_jour = _xp_jour_plafonne(conn, identifiant, env, jour)
        gain = (
            credit_plafonne(demande, deja_jour)
            if appliquer_plafond else demande
        )
        nouveau_xp = ancien_xp + gain
        nouveaux_eclats = anciens_eclats + eclats

        conn.execute(
            """
            INSERT INTO membres_niveaux
                (user_id, nom, xp, eclats, xp_test, eclats_test, serie,
                 total_quotidiens, derniere_quotidien, date_maj)
            VALUES (?, ?, 0, 0, 0, 0, 0, 0, NULL, ?)
            ON CONFLICT(user_id) DO NOTHING
            """,
            (identifiant, nom_garde, maintenant),
        )
        colonne_xp = "xp_test" if env == "test" else "xp"
        colonne_eclats = "eclats_test" if env == "test" else "eclats"
        conn.execute(
            f"""
            UPDATE membres_niveaux
            SET nom = ?, {colonne_xp} = ?, {colonne_eclats} = ?, date_maj = ?
            WHERE user_id = ?
            """,
            (nom_garde, nouveau_xp, nouveaux_eclats, maintenant, identifiant),
        )
        if env == "prod" and gain > 0:
            conn.execute(
                """
                INSERT INTO membres_niveaux_hebdo
                    (user_id, semaine, nom, xp_gagne, date_maj)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id, semaine) DO UPDATE SET
                    nom = excluded.nom,
                    xp_gagne = membres_niveaux_hebdo.xp_gagne + excluded.xp_gagne,
                    date_maj = excluded.date_maj
                """,
                (identifiant, cle_semaine, nom_garde, gain, maintenant),
            )
        conn.execute(
            """
            INSERT INTO xp_journal
                (user_id, nom, source, xp_demande, xp_credite, eclats,
                 soumis_plafond, environnement, reference, jour, semaine,
                 mois, fil_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                identifiant, nom_garde, str(source or "activite")[:60],
                demande, gain, eclats, 1 if appliquer_plafond else 0,
                env, reference, jour, cle_semaine, mois_iso(), fil_id,
            ),
        )
        rang = None
        if env == "prod":
            rang = _rang(conn, nouveau_xp, total)
        etat = _stats_depuis(
            {
                "user_id": identifiant,
                "nom": nom_garde,
                "xp": nouveau_xp,
                "eclats": nouveaux_eclats,
                "serie": serie,
                "total_quotidiens": total,
                "badge": badge,
            },
            rang=rang,
        )
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()

    etat.update({
        "gagne": gain,
        "xp_demande": demande,
        "plafonne": bool(appliquer_plafond and gain < demande),
        "doublon": False,
        "niveau_avant": niveau_pour_xp(ancien_xp),
        "semaine": cle_semaine,
        "xp_semaine": (
            _xp_semaine_apres(identifiant, cle_semaine) if env == "prod" else 0
        ),
        "environnement": env,
    })
    # Recalcule les compteurs du jour APRÈS l'écriture (source de vérité :
    # le journal, jamais une variable mémoire).
    etat["xp_jour"] = _xp_jour_apres(identifiant, env, jour)
    etat.update(_infos_plafond(_xp_jour_plafonne_apres(identifiant, env, jour)))
    return etat


def _xp_semaine_apres(user_id: str, semaine: str) -> int:
    conn = db.get_connection()
    try:
        return _xp_semaine(conn, user_id, semaine)
    finally:
        conn.close()


def _xp_jour_apres(user_id: str, environnement: str, jour: str) -> int:
    conn = db.get_connection()
    try:
        return _xp_jour(conn, user_id, environnement, jour)
    finally:
        conn.close()


def _xp_jour_plafonne_apres(user_id: str, environnement: str, jour: str) -> int:
    conn = db.get_connection()
    try:
        return _xp_jour_plafonne(conn, user_id, environnement, jour)
    finally:
        conn.close()


def classement(limite: int = 10) -> list[dict]:
    """Les `limite` meilleurs membres, par XP cumulé (production)."""
    limite = max(1, min(int(limite or 10), 25))
    conn = db.get_connection()
    try:
        lignes = conn.execute(
            """
            SELECT user_id, nom, xp, eclats, serie, total_quotidiens
            FROM membres_niveaux
            WHERE xp > 0
            ORDER BY xp DESC, total_quotidiens DESC, date_maj ASC
            LIMIT ?
            """,
            (limite,),
        ).fetchall()
        return [
            _stats_depuis(dict(ligne), rang=index)
            for index, ligne in enumerate(lignes, start=1)
        ]
    finally:
        conn.close()


def classement_hebdo(limite: int = 5, semaine: str | None = None) -> list[dict]:
    """Top des XP gagnés pendant `semaine` (par défaut, semaine courante)."""
    limite = max(1, min(int(limite or 5), 25))
    cle = semaine or semaine_iso()
    conn = db.get_connection()
    try:
        lignes = conn.execute(
            """
            SELECT h.user_id, h.nom, h.xp_gagne, COALESCE(m.xp, 0) AS xp,
                   COALESCE(m.eclats, 0) AS eclats,
                   COALESCE(m.serie, 0) AS serie,
                   COALESCE(m.total_quotidiens, 0) AS total_quotidiens
            FROM membres_niveaux_hebdo h
            LEFT JOIN membres_niveaux m ON m.user_id = h.user_id
            WHERE h.semaine = ? AND h.xp_gagne > 0
            ORDER BY h.xp_gagne DESC, h.date_maj ASC
            LIMIT ?
            """,
            (cle, limite),
        ).fetchall()
        resultat = []
        for index, ligne in enumerate(lignes, start=1):
            valeurs = dict(ligne)
            gagne = int(valeurs.pop("xp_gagne") or 0)
            etat = _stats_depuis(valeurs, rang=index)
            etat["xp_gagne"] = gagne
            etat["semaine"] = cle
            resultat.append(etat)
        return resultat
    finally:
        conn.close()


def reinitialiser_environnement_test() -> int:
    """Efface l'XP et les Éclats de test. Retourne le nombre de lignes.

    Appelée par /test_reset et au démarrage (les tests ne doivent jamais
    survivre à une session). La production n'est JAMAIS touchée.
    """
    conn = db.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "DELETE FROM xp_journal WHERE environnement = 'test'"
        )
        supprimees = int(cur.rowcount or 0)
        conn.execute(
            """
            UPDATE membres_niveaux
            SET xp_test = 0, eclats_test = 0, badge_test = NULL,
                serie_test = 0, derniere_quotidien_test = NULL,
                date_maj = datetime('now')
            WHERE xp_test != 0 OR eclats_test != 0 OR badge_test IS NOT NULL
               OR serie_test != 0 OR derniere_quotidien_test IS NOT NULL
            """
        )
        conn.execute("DELETE FROM quiz_reponses WHERE environnement = 'test'")
        conn.execute("DELETE FROM quiz_etats WHERE environnement = 'test'")
        conn.execute("DELETE FROM quiz_sessions WHERE environnement = 'test'")
        conn.execute("DELETE FROM quetes_recompensees WHERE environnement = 'test'")
        conn.execute("DELETE FROM quetes_selections WHERE environnement = 'test'")
        conn.execute("DELETE FROM boutique_achats WHERE environnement = 'test'")
        # Saisons/événements de test : on retire les enfants avant les pères.
        conn.execute(
            "DELETE FROM saison_paliers WHERE saison_id IN "
            "(SELECT id FROM saisons WHERE environnement = 'test')"
        )
        conn.execute("DELETE FROM saison_recompenses WHERE environnement = 'test'")
        conn.execute("DELETE FROM evenements_roles WHERE environnement = 'test'")
        conn.execute("DELETE FROM evenements_recompenses WHERE environnement = 'test'")
        conn.execute("DELETE FROM badges_membres WHERE environnement = 'test'")
        conn.execute("DELETE FROM evenements WHERE environnement = 'test'")
        conn.execute("DELETE FROM saisons WHERE environnement = 'test'")
        conn.execute("DELETE FROM badges_catalogue WHERE environnement = 'test'")
        conn.commit()
        return supprimees
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
