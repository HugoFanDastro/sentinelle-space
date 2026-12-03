"""
🌠 SENTINELLE SPATIALE — Module ATMOSPHÈRE / main (cycles + envois)

run_atmosphere = les DEUX pollers en un cycle :
  - _cycle_scout   → 🛰️ CANDIDAT SOUS SURVEILLANCE (orange, préliminaire)
  - _cycle_fireball → 💥 BOLIDE DÉTECTÉ (orange)

Anti-doublons :
  - Scout → par designation d'objet (source_state `atmosphere:scout_vus`)
    MAIS REPUBLIÉ si la fraction de solutions impactrices DOUBLE
    (recalcul Scout — demande : « message mis à jour automatiquement »)
  - Fireball → par date UTC à la seconde (source_state `atmosphere:fireball_vus`)

Une seule catégorie Discord : #geocroiseurs (la défense planétaire a
sa place à côté des survols ; sous-catégories distinctes dans le gabarit).
"""

import logging
from datetime import datetime, timedelta, timezone

import requests

from sentinelle.core import database as db
from sentinelle.core.discord_sender import discord_sender
from sentinelle.core.ref_generator import ref_evenement
from sentinelle.utils.time_utils import formater_date_fr_long

from sentinelle.modules.atmosphere import atmosphere_service as svc

# NB : accès VIA svc.* (pas d'import direct) pour que `patch.object(svc, ...)`
# intercepte aussi les cycles ici — convention test du projet.

logger = logging.getLogger(__name__)

ETAT_MODULE = "atmosphere"

SCOUT_FRACTION_MISE_A_JOUR = 2.0  # republication si fraction × 2 au moins
SCOUT_PROBA_MISE_A_JOUR = SCOUT_FRACTION_MISE_A_JOUR  # ancien nom conservé
# Nombre maximal de candidats Scout détaillés par cycle : chaque candidat
# détaillé = 1 appel `fetch_orbits`. Avec la liste résumé, le cycle fait
# donc au plus 1 + 3 = 4 requêtes Scout (cf. budget_api). Mettre cette
# constante à 0 neutralise TOUTES les publications Scout sans toucher à
# Fireball : c'est le garde-fou de secours documenté par P09-A.
MAX_SCOUT_PAR_CYCLE = 3       # candidats détaillés/appels d'orbites max
MAX_FIREBALLS_DIGEST = 8      # lignes détaillées max dans le digest de rattrapage


def _signature_panne(source: str, exc: requests.RequestException) -> str:
    """Signature stable d'une panne réseau, pour l'anti-spam #logs.

    502, timeout et coupure réseau ne sont pas la même panne : on veut
    pouvoir signaler un NOUVEAU symptôme sans répéter l'ancien à chaque
    tick de 5 minutes. Le label reste court et lisible dans Discord.
    """
    if isinstance(exc, requests.HTTPError):
        code = getattr(getattr(exc, "response", None), "status_code", None)
        return f"{source} HTTP {code}" if code else f"{source} HTTP"
    if isinstance(exc, requests.Timeout):
        return f"{source} timeout"
    if isinstance(exc, requests.ConnectionError):
        return f"{source} réseau"
    return f"{source} {type(exc).__name__}"


def _signaler_panne(source: str, exc: requests.RequestException) -> None:
    """Trace une panne réseau sans stack, et note l'échec au superviseur.

    Une panne JPL (500/502/503, timeout) est un incident externe attendu :
    elle ne doit ni lever d'exception hors du module, ni produire un
    traceback de 40 lignes dans journalctl. Le superviseur conserve la
    trace de l'échec et applique son anti-spam par signature.
    """
    signature = _signature_panne(source, exc)
    logger.warning("%s indisponible (non bloquant) — %s : %s", source, signature, exc)
    from sentinelle.core import superviseur

    superviseur.noter_execution("atmosphere", "echec", signature=signature)


def _executer_poller(nom: str, fonction) -> None:
    """Exécute un poller sans laisser une panne emporter le second.

    Les erreurs réseau connues sont des incidents attendus : warning sans
    stack, note `echec` signée, puis le cycle continue. Une exception
    inattendue garde le traceback complet pour le diagnostic.
    """
    try:
        fonction()
    except requests.RequestException as exc:
        _signaler_panne(nom, exc)
    except Exception:
        logger.exception("Cycle %s impossible (non bloquant)", nom)
        from sentinelle.core import superviseur

        superviseur.noter_execution("atmosphere", "echec")


def _etat() -> dict:
    etat = db.charger_state(ETAT_MODULE) or {}
    return etat.get("donnees_etat") or {}


def _graver_etat(donnees: dict) -> None:
    db.sauvegarder_state(
        module=ETAT_MODULE,
        dernier_id_traite=datetime.now(timezone.utc).isoformat(),
        donnees_etat=donnees,
    )


# ════════════════════════════════════════════════════════════════
# Scout — candidat sous surveillance (données préliminaires)
# ════════════════════════════════════════════════════════════════

def _cycle_scout(dry_run: bool, actions: list[int], etat: dict) -> None:
    """Poller Scout : détecte les candidats préliminaires et les signale.

    `scout_vus` : {tdes: fraction_precedente} — une republication n'a lieu
    que si la fraction de solutions impactrices double (information RÉELLE
    de recalcul, pas de spam). Aucune formulation d'impact certain n'est
    produite, même à 100 %. `impact_imminent` reste la clé technique
    historique du palier et de la sous-catégorie.

    `MAX_SCOUT_PAR_CYCLE` borne les CANDIDATS DÉTAILLÉS, donc les appels
    d'orbites, et pas seulement les alertes réussies. À 0, le poller
    retourne avant même `fetch_scout` : neutralisation d'urgence sans
    toucher à Fireball ni aux consommateurs qui sanitisent l'historique.
    """
    if MAX_SCOUT_PAR_CYCLE <= 0:
        logger.warning(
            "Scout : publications neutralisées (MAX_SCOUT_PAR_CYCLE=%d)",
            MAX_SCOUT_PAR_CYCLE,
        )
        return

    objets = svc.fetch_scout()
    # 28/10 (retour utilisateur : journal système spammé) : la ligne de
    # routine « rien à signaler » partait en INFO à CHAQUE tick */5
    # (~700 lignes/jour à 2 pollers). Abaissée en DEBUG — les cycles
    # restent notés dans le superviseur (§6 : rien ne tourne en
    # silence) et les DÉTECTIONS RÉELLES restent en INFO plus bas.
    logger.debug("Scout : %d objet(s) suivi(s)", len(objets))

    # Filtrage rapide (caDist p) SANS détail d'orbites : 1 seul appel
    # d'orbites PAR-OBJET, seulement pour les rares candidats.
    candidats = []
    for obj in objets:
        try:
            ca = obj.get("caDist")
            if ca is None or float(ca) > svc.SCOUT_CADIST_MAX_LD:
                continue
        except (TypeError, ValueError):
            continue
        candidats.append(obj)
    if not candidats:
        return

    vus: dict = etat.get("scout_vus", {})
    alertes = 0
    traites = 0
    for obj in candidats:
        if traites >= MAX_SCOUT_PAR_CYCLE:
            logger.warning(
                "Cap Scout atteint (%d candidat(s) détaillé(s)) — suite au prochain cycle",
                MAX_SCOUT_PAR_CYCLE,
            )
            break
        tdes = (obj.get("objectName") or "").strip()
        if not tdes:
            continue
        # Compter AVANT l'appel : un candidat qui échoue au normalizer
        # consomme quand même une requête d'orbites et doit entrer dans
        # la borne. Sinon MAX_SCOUT_PAR_CYCLE ne borne que les alertes.
        traites += 1
        orbits = svc.fetch_orbits(tdes)
        fiche = svc.normaliser_scout(obj, orbits)
        if not fiche:
            continue

        try:
            fraction_avant = float(vus.get(tdes, 0.0))
        except (TypeError, ValueError):
            # État historique corrompu : on ne bloque pas l'alerte, on
            # repart d'une base prudente.
            fraction_avant = 0.0
        if fiche["fraction_solutions"] < fraction_avant * SCOUT_FRACTION_MISE_A_JOUR:
            # déjà signalé et pas d'aggravation ×2 : silencieux
            continue

        if dry_run:
            logger.info(
                "[DRY-RUN] CANDIDAT Scout %s : fraction %.1f %% (%d/%d), eta %s",
                tdes, fiche["fraction_solutions"] * 100,
                fiche["nb_impacteurs"], fiche["total_orbites"],
                svc.eta_txt(fiche["eta_h"]),
            )
            # Le dry-run met l'état à JOUR EN MÉMOIRE (comportement
            # identique au réel) mais PAS en BDD — la gravure est faite
            # par run_atmosphere seulement si actions et non dry_run.
            vus[tdes] = fiche["fraction_solutions"]
            etat["scout_vus"] = vus
            actions.append(1)
            alertes += 1
            continue

        now = datetime.now(timezone.utc)
        ref = ref_evenement("geocroiseurs", now, tdes)
        payload = _payload_scout(fiche, ref)
        fraction_pct = f"{fiche['fraction_solutions'] * 100:.1f} %".replace(".", ",")
        event_id = db.creer_event(
            categorie="geocroiseurs",
            titre=f"Candidat sous surveillance — {tdes}",
            sous_categorie="impact_imminent",
            description=(
                f"Fraction de solutions impactrices : {fraction_pct} "
                f"({fiche['nb_impacteurs']}/{fiche['total_orbites']}) — "
                "aucune confirmation"
            ),
            date_evenement=fiche["fenetre_debut"],
            statut="a_venir",
            donnees_brutes=fiche,
            source="scout",
            external_id=f"scout|{tdes}",
        )
        message_id = _envoyer(payload, event_id, "impact_imminent")
        if message_id:
            vus[tdes] = fiche["fraction_solutions"]
            actions.append(1)
            alertes += 1
            logger.info(
                "🛰️ CANDIDAT Scout signalé : %s (fraction %.1f %% = %d/%d, ETA %s)",
                tdes, fiche["fraction_solutions"] * 100,
                fiche["nb_impacteurs"], fiche["total_orbites"],
                svc.eta_txt(fiche["eta_h"]),
            )
        else:
            logger.error("Envoi Discord Scout échoué — retry au prochain cycle")

    etat["scout_vus"] = vus


def _date_fr(iso: str | None) -> str | None:
    """Formate une date ISO en français, sans jamais faire échouer l'alerte."""
    try:
        return formater_date_fr_long(datetime.fromisoformat(str(iso)))
    except (TypeError, ValueError):
        return None


def _payload_scout(fiche: dict, ref: str) -> dict:
    from sentinelle.core.embed_templates import candidat_scout_embed

    fraction_pct = f"{fiche['fraction_solutions'] * 100:.1f} %".replace(".", ",")
    debut = _date_fr(fiche.get("fenetre_debut"))
    fin = _date_fr(fiche.get("fenetre_fin"))
    fenetre = (
        f"{debut} → {fin} (heure de Paris)"
        if debut and fin else None
    )
    v_inf = (
        f"{float(fiche['v_inf']):.1f} km/s".replace(".", ",")
        if fiche.get("v_inf") is not None else None
    )
    observations = (
        f"{fiche['n_obs']} observation(s)" if fiche.get("n_obs") is not None
        else None
    )
    return candidat_scout_embed(
        tdes=fiche["tdes"],
        fraction_pct=fraction_pct,
        nb_impacteurs=fiche["nb_impacteurs"],
        total_orbites=fiche["total_orbites"],
        fenetre=fenetre,
        taille=fiche["taille"],
        v_inf=v_inf,
        rating=fiche.get("rating"),
        derniere_actualisation=fiche.get("last_run"),
        observations=observations,
        lien="https://cneos.jpl.nasa.gov/scout/",
        ref_id=ref,
    ).to_dict()


# ════════════════════════════════════════════════════════════════
# Fireball — bolide MESURÉ
# ════════════════════════════════════════════════════════════════

def _marquer_fireball_vus(vus: set[str], etat: dict, fiches: list[dict]) -> None:
    """Grave les dates vues ; borne mémoire à 200 entrées."""
    vus.update(f["date_utc"] for f in fiches)
    etat["fireball_vus"] = sorted(vus)[-200:]


def _annoncer_bolide(
    fiche: dict, dry_run: bool, actions: list[int], etat: dict, vus: set[str]
) -> None:
    """Annonce individuelle d'un bolide récent (≤ 48 h)."""
    if dry_run:
        logger.info(
            "[DRY-RUN] BOLIDE %s : %.2f kt (%.2f Hiroshima) à %s",
            fiche["date_utc"], fiche["energie_kt"],
            fiche["hiroshimas"], svc._formater_coordonnees(fiche["lat"], fiche["lon"]),
        )
        # Même sémantique que Scout : état mis à jour EN MÉMOIRE, pas en BDD
        _marquer_fireball_vus(vus, etat, [fiche])
        actions.append(1)
        return

    ref = ref_evenement("geocroiseurs", datetime.now(timezone.utc), "")  # suffixe aléatoire (2 bolides à la même seconde : improbable)
    payload = bolide_embed_payload(fiche, ref)
    event_id = db.creer_event(
        categorie="geocroiseurs",
        titre=f"Bolide atmosphérique — {fiche['energie_kt']:.2f} kt",
        sous_categorie="bolide",
        description=(
            f"Énergie {fiche['energie_kt']:.2f} kt "
            f"({fiche['hiroshimas']:.2f} × Hiroshima)"
        ),
        date_evenement=fiche["date_utc"],
        statut="passe",
        donnees_brutes=fiche,
        source="fireball",
        external_id=f"fireball|{fiche['date_utc']}",
    )
    message_id = _envoyer(payload, event_id, "bolide")
    if message_id:
        _marquer_fireball_vus(vus, etat, [fiche])
        actions.append(1)
        logger.info(
            "💥 ALERTE BOLIDE envoyée : %.2f kt @ %s",
            fiche["energie_kt"],
            svc._formater_coordonnees(fiche["lat"], fiche["lon"]),
        )
    else:
        logger.error("Envoi Discord Fireball échoué — retry au prochain cycle")


def _payload_rattrapage(fiches: list[dict]) -> dict:
    """Un seul embed pour les bolides anciens : pas un message par entrée."""
    total = len(fiches)
    affiches = fiches[:MAX_FIREBALLS_DIGEST]
    fields = []
    for fiche in affiches:
        date = fiche["date_utc"].replace("T", " ")[:16] + " UTC"
        lieu = svc._formater_coordonnees(fiche["lat"], fiche["lon"])
        altitude = (
            f"{fiche['altitude_km']:.1f} km"
            if fiche.get("altitude_km") else "altitude N/A"
        )
        fields.append({
            "name": f"{date} · {fiche['energie_kt']:.2f} kt",
            "value": f"{lieu} · {altitude}",
            "inline": False,
        })

    reste = total - len(affiches)
    description = (
        "CNEOS publie parfois ses mesures avec du retard. La Sentinelle a "
        f"retrouvé ces bolides dans la fenêtre de **{svc.FENETRE_FIREBALL_H // 24} "
        "jours** ; ils sont regroupés ici pour ne pas inonder le salon."
    )
    if reste:
        description += f"\n\n… et **{reste}** autre(s) non détaillé(s)."

    return {
        "title": f"💥 {total} bolide(s) recensé(s) — rattrapage CNEOS",
        "description": description,
        "color": 0xE67E22,
        "fields": fields,
        "footer": {
            "text": (
                f"Source : NASA/JPL Fireball · seuil "
                f"{svc.FIREBALL_ENERGY_MIN_KT:.1f} kt · "
                f"fenêtre {svc.FENETRE_FIREBALL_H // 24} j"
            )
        },
    }


def _annoncer_rattrapage(
    fiches: list[dict], dry_run: bool, actions: list[int], etat: dict, vus: set[str]
) -> None:
    """Rattrape les bolides de plus de 48 h en UN digest (anti-flood)."""
    total = len(fiches)
    if dry_run:
        logger.info(
            "[DRY-RUN] RATTRAPAGE Fireball : %d bolide(s) ancien(s) en un "
            "digest (plus récent %s)",
            total, fiches[0]["date_utc"],
        )
        _marquer_fireball_vus(vus, etat, fiches)
        actions.append(1)
        return

    payload = _payload_rattrapage(fiches)
    event_id = db.creer_event(
        categorie="geocroiseurs",
        titre=f"Rattrapage bolides — {total} événement(s)",
        sous_categorie="bolide",
        description=(
            f"{total} bolide(s) de plus de {svc.FENETRE_FIREBALL_LIVE_H} h, "
            f"fenêtre {svc.FENETRE_FIREBALL_H // 24} j"
        ),
        date_evenement=fiches[0]["date_utc"],
        statut="passe",
        donnees_brutes={"evenements": fiches},
        source="fireball",
        external_id=f"fireball|rattrapage|{fiches[0]['date_utc']}",
    )
    message_id = _envoyer(payload, event_id, "rattrapage")
    if message_id:
        _marquer_fireball_vus(vus, etat, fiches)
        actions.append(1)
        logger.info(
            "💥 RATTRAPAGE Fireball envoyé : %d bolide(s) en un digest",
            total,
        )
    else:
        logger.error(
            "Envoi Discord rattrapage Fireball échoué — retry au prochain cycle"
        )


def _cycle_fireball(dry_run: bool, actions: list[int], etat: dict) -> None:
    """Poller Fireball : bolides ≥ 0,1 kt, récents ou rattrapés en digest.

    CNEOS n'est pas temps réel : on scrute 90 jours. Un bolide des
    dernières 48 h part individuellement ; les plus anciens non vus sont
    regroupés en UN message (pas un par bolide).
    """
    tuiles = svc.fetch_fireballs(hours=svc.FENETRE_FIREBALL_H)
    logger.debug("Fireball : %d bolide(s) en fenêtre", len(tuiles))

    vus: set[str] = set(etat.get("fireball_vus", []))
    limite_live = datetime.now(timezone.utc) - timedelta(
        hours=svc.FENETRE_FIREBALL_LIVE_H
    )
    recentes: list[dict] = []
    anciennes: list[dict] = []
    for brut in tuiles:
        fiche = svc.normaliser_fireball(brut)
        if not fiche:
            continue
        if fiche["date_utc"] in vus:
            continue
        date = datetime.fromisoformat(fiche["date_utc"])
        (recentes if date >= limite_live else anciennes).append(fiche)

    # L'API `sort=date` renvoie du plus ancien au plus récent : on trie
    # explicitement pour que le digest liste bien le plus récent en tête.
    recentes.sort(key=lambda f: f["date_utc"], reverse=True)
    anciennes.sort(key=lambda f: f["date_utc"], reverse=True)

    if recentes:
        _annoncer_bolide(recentes[0], dry_run, actions, etat, vus)
        return
    if anciennes:
        _annoncer_rattrapage(anciennes, dry_run, actions, etat, vus)


def bolide_embed_payload(fiche: dict, ref: str) -> dict:
    from sentinelle.core.embed_templates import bolide_detecte_embed

    e = fiche["energie_kt"]
    if e >= 440:
        comp = "≈ Tchelyabinsk (2013) — 1 500 blessés, vitrines pulvérisées"
    elif e >= 15:
        comp = "⩾ une bombe d'Hiroshima — devenue poussière EN L'AIR"
    else:
        comp = "petit bolide : une fracas entendu à des dizaines de km"
    # `formater_date_fr_long` attend un datetime aware : `date_utc` est
    # une chaîne ISO. Sans ce parsing, TOUT bolide réel plantait au
    # moment de construire l'embed (jamais vu en prod : zéro alerte).
    date_fr = formater_date_fr_long(datetime.fromisoformat(fiche["date_utc"]))
    lieu = svc._formater_coordonnees(fiche["lat"], fiche["lon"])
    return bolide_detecte_embed(
        date_fr=date_fr,
        energie=f"{e:.2f} kilotonnes de TNT",
        hiroshimas=f"{fiche['hiroshimas']:.2f} × Hiroshima (≈ 15 kt)",
        lieu=lieu,
        altitude=(
            f"{fiche['altitude_km']:.1f} km" if fiche.get("altitude_km") else "N/A"
        ),
        vitesse=(
            f"{fiche['vitesse_kms']:.1f} km/s" if fiche.get("vitesse_kms") else "N/A"
        ),
        comparaison=comp,
        ref_id=ref,
    ).to_dict()


# ════════════════════════════════════════════════════════════════
# Envoi Discord + cycle
# ════════════════════════════════════════════════════════════════

def _envoyer(payload: dict, event_id: int, palier: str) -> str | None:
    """Envoie l'embed et trace le message dans `posted_messages`.

    La trace n'est écrite qu'APRÈS un envoi réussi : c'est elle qui
    distingue une alerte publiée d'un mouvement discret pour
    `journal_cycle`. Sans elle, une alerte Fireball serait journalisée
    comme « discrète » alors qu'elle est bien dans le salon.
    """
    import asyncio

    if payload.get("_dry"):
        return None
    message_id = asyncio.run(
        discord_sender.send_embed(
            "geocroiseurs",
            payload,
            # La catégorie est partagée avec les géocroiseurs, mais l'ID
            # d'événement et le palier distinguent chaque publication.
            identite_rejeu=f"geocroiseurs:{event_id}:{palier}",
        )
    )
    if message_id:
        db.enregistrer_message_discord(
            event_id, palier, message_id, "geocroiseurs"
        )
    return message_id


def run_atmosphere(dry_run: bool = False) -> int:
    """Cycle complet : Scout + Fireball. Retourne le nb d'actions."""
    actions: list[int] = []
    etat = _etat()
    _executer_poller("Scout", lambda: _cycle_scout(dry_run, actions, etat))
    _executer_poller("Fireball", lambda: _cycle_fireball(dry_run, actions, etat))
    if actions:
        _graver_etat(etat)
    return len(actions)
