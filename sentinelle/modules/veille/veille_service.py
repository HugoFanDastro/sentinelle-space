"""
🫀 SENTINELLE SPATIALE — Module VEILLE (battement de cœur, demande 01/10)

Le superviseur alerte déjà quand un module va MAL — mais rien ne prouvait
que le bot tournait BIEN : #logs restait muet des journées entières quand
tout allait bien. Silence = tout va bien ? ou plus rien ne tourne ?

La veille rend le silence SIGNIFICATIF par un signal POSITIF :
  - 💓 DEUX battements de cœur quotidiens (10h et 22h, heure de Paris)
    dans #logs :
    état de chaque module (dernier passage, à l'heure/en retard), échéances
    d'alertes à venir ≤ 7 j, cohérence BDD↔Discord (palier marqué envoyé
    SANS trace = alerte probablement jamais arrivée au salon), et rappel
    du mode (TEST/public).
  - Si un module est en retard à l'heure du battement : l'embed passe en
    orange avec les retards détaillés — impossible de rater l'anomalie.

Aucune nouvelle donnée : tout est déjà en BDD (source_state « _supervision »,
alert_schedule, posted_messages, events). Le module ne NOTE PAS son propre
passage comme un module d'alerte : exécuté via executer_module comme les
autres, il apparaît donc LUI-MÊME dans le battement du lendemain — un
battement absent ou en retard est immédiatement visible.
"""

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sentinelle.core import database as db
from sentinelle.core import superviseur as sup
from sentinelle.core.config import config
from sentinelle.core.libelles_publics import libelle_salon_public

logger = logging.getLogger(__name__)

TZ_PARIS = ZoneInfo("Europe/Paris")
JOURS_FR = ("lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim.")

MODULE = "veille"

# Clés d'état des ponts surveillés. Elles sont stables et documentées dans
# les modules producteurs ; `/sante` les lit sans importer leur code métier.
ETAT_SWPC_ALERTES = "swpc_alerts"
ETAT_DIFFUSION_TEMP_REEL = "diffusion_temps_reel"
ETAT_DIFFUSION_PUBLIQUE = "diffusion_publique"
#: Le relais SWPC tourne toutes les 5 min ; 15 min = 3 cycles sans fetch.
FRAICHEUR_PONT_SWPC_MIN = 15

#: Le rapatriement local tourne tous les jours à 09h30 (tâche Windows).
#: 30 h = un jour manqué + une marge pour un PC éteint à l'heure prévue.
#: Retour 16/11 : la tâche pointait sur un chemin coupé et échouait depuis
#: le 05/11 (0x80070002) ; les backups VM étaient sains, mais la copie hors
#: VM était vieille de 10 jours. Ce heartbeat est écrit par
#: `scripts/rapatrier_sauvegardes.sh` APRÈS un scp réussi.
CHEMIN_HEARTBEAT_SAUVEGARDE = (
    Path(__file__).resolve().parents[3] / ".backup_pull_heartbeat"
)
FRAICHEUR_SAUVEGARDE_H = 30

# Crons du battement : 10h et 22h Paris (config.yaml, source de vérité).
# Le footer est construit depuis cette fréquence, jamais d'un horaire en dur
# (retour 19/11 : il affichait encore « 20h00 » alors que le cron est 10h/22h).
# Fenêtre de « détection de retard » : chaque module doit avoir tourné dans
# son intervalle cron × cette marge (mêmes bornes que verifier_obligations).
MARGE_RETARD = 2.0

# Échéances listées dans le battement : alertes programmées ≤ 7 j à venir.
HORIZON_ECHEANCES_J = 7

#: Repli si la config ne porte pas la fréquence (tests isolés, config absente).
CRON_BATTEMENT_DEFAUT = "0 10,22 * * *"


def _heures_cron(cron: str) -> list[str]:
    """« 0 10,22 * * * » → ['10h00', '22h00'] (vide si illisible)."""
    try:
        minute, heures = cron.split()[:2]
        return [f"{int(h)}h{int(minute):02d}" for h in heures.split(",")]
    except (IndexError, ValueError):
        return []


def _cron_vers_texte(cron: str) -> str:
    """« 0 10,22 * * * » → « à 10h00 et 22h00 ».

    Le footer affichait le cron brut, illisible (retour 01/10 : « il manque
    un h à 20h »), puis un horaire en dur resté à 20h alors que la veille
    tourne à 10h et 22h (retour 19/11).
    """
    heures = _heures_cron(cron)
    if not heures:
        return cron
    if len(heures) == 1:
        return f"à {heures[0]}"
    return "à " + ", ".join(heures[:-1]) + " et " + heures[-1]


def _libelle_battement() -> str:
    """Libellé du footer, dérivé de la fréquence réelle de `veille`."""
    sched = getattr(config, "SCHEDULER_CONFIG", {}) or {}
    cfg = sched.get("veille") or {}
    cron = str(cfg.get("frequency") or CRON_BATTEMENT_DEFAUT)
    heures = _heures_cron(cron)
    pluriel = "s" if len(heures) != 1 else ""
    return f"Battement{pluriel} quotidien{pluriel} {_cron_vers_texte(cron)}"


def _duree_txt(delta: timedelta) -> str:
    """« 3 min », « 5 h », « 2 j » — compact pour un embed."""
    total_min = int(delta.total_seconds() // 60)
    if total_min < 60:
        return f"{total_min} min"
    heures = total_min // 60
    if heures < 48:
        return f"{heures} h"
    return f"{heures // 24} j"


def _quand_txt(iso: str, now: datetime) -> str:
    """Échéance lisible : « auj. 16h55 », « dem. 05h53 », « sam. 03/10 22h00 »
    — en heure de PARIS (retour utilisateur 01/10 : la date manquait et
    l'UTC obligeait à faire la conversion de tête)."""
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return str(iso)[:16]
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    paris = dt.astimezone(TZ_PARIS)
    jours = (paris.date() - now.astimezone(TZ_PARIS).date()).days
    prefixe = {0: "auj.", 1: "dem."}.get(
        jours, f"{JOURS_FR[paris.weekday()]} {paris.strftime('%d/%m')}"
    )
    return f"{prefixe} {paris.strftime('%Hh%M')} (Paris)"


def _intervalle_cron(module: str, crons: dict) -> float | None:
    cfg = crons.get(module)
    if isinstance(cfg, dict) and cfg.get("frequency"):
        return sup.intervalle_cron_minutes(cfg["frequency"])
    return None


def collecter_etat_sante(now: datetime | None = None) -> dict:
    """Agrège l'état de santé complet depuis la BDD (aucun réseau).

    Retourne :
      modules      : [(nom, dernier_passage | None, en_retard, issue)]
      echecs       : {module: n} échecs consécutifs en cours
      echeances    : [(date_iso, catégorie, titre, palier)] ≤ horizon
      incoherences : [(catégorie, titre, palier)] envoyés sans trace Discord
      sauvegardes  : dernier rapatriement PC + fraîcheur (fichier heartbeat)
    """
    now = now or datetime.now(timezone.utc)
    crons = config.SCHEDULER_CONFIG or {}

    # ── Modules : dernier passage + retard ───────────────────────
    state = db.charger_state(sup.ETAT_MODULE)
    etat = (state.get("donnees_etat") or {}) if state else {}
    executions = etat.get("executions") or {}

    modules: list[tuple[str, datetime | None, bool, str]] = []
    for module, cfg in crons.items():
        if not isinstance(cfg, dict) or not cfg.get("enabled"):
            continue
        intervalle = _intervalle_cron(module, crons)
        if intervalle is None:
            continue
        info = executions.get(module) or {}
        dernier = None
        try:
            if info.get("ts"):
                dernier = datetime.fromisoformat(info["ts"])
        except (ValueError, TypeError):
            dernier = None
        limite = timedelta(minutes=intervalle * MARGE_RETARD)
        if module == MODULE:
            # Auto-référence : CE battement s'exécute en ce moment — la note
            # « ok » de son propre cycle n'est gravée qu'APRÈS la collecte,
            # il ne peut donc jamais se voir « en retard » lui-même
            # (artefact du 01/10 : « veille — jamais vu » + « Modules en
            # retard : veille » sur le premier battement).
            issue = info.get("issue") or "ce battement"
            modules.append((module, dernier, False, issue))
            continue
        en_retard = dernier is None or (now - dernier) > limite
        # Module sans aucune note de supervision : « jamais_vu » (badge
        # lisible « 1ᵉʳ cycle attendu ») au lieu du brutal « [?] » — le
        # badge existait mais aucune valeur d'issue ne l'atteignait jamais.
        issue = info.get("issue") or ("jamais_vu" if dernier is None else "?")
        modules.append((module, dernier, en_retard, issue))

    # ── Échéances ≤ 7 j ──────────────────────────────────────────
    horizon = (now + timedelta(days=HORIZON_ECHEANCES_J)).isoformat()
    conn = db.get_connection()
    echeances: list[tuple[str, str, str, str]] = []
    try:
        rows = conn.execute(
            """
            SELECT a.date_prevue_envoi, e.categorie, e.titre, a.palier
            FROM alert_schedule a JOIN events e ON e.id = a.event_id
            WHERE a.envoye = 0 AND a.date_prevue_envoi >= ? AND a.date_prevue_envoi <= ?
            ORDER BY a.date_prevue_envoi LIMIT 12
            """,
            (now.isoformat(), horizon),
        ).fetchall()
        echeances = [(r["date_prevue_envoi"], r["categorie"], r["titre"], r["palier"])
                     for r in rows]
    except Exception as exc:
        logger.warning("Veille : échéances illisibles : %s", exc)

    # ── Incohérences : palier « envoyé » sans trace Discord ──────
    # Toute alerte DOIT avoir sa trace posted_messages (enregistrée SEULEMENT
    # si Discord a répondu 200). Un « envoyé » sans trace = l'alerte n'est
    # probablement jamais arrivée dans le salon — dysfonctionnement silencieux.
    incoherences: list[tuple[str, str, str]] = []
    try:
        rows = conn.execute(
            """
            SELECT e.categorie, e.titre, a.palier
            FROM alert_schedule a
            JOIN events e ON e.id = a.event_id
            LEFT JOIN posted_messages pm
                   ON pm.event_id = a.event_id AND pm.palier = a.palier
            WHERE a.envoye = 1 AND pm.id IS NULL
            ORDER BY e.categorie LIMIT 10
            """
        ).fetchall()
        incoherences = [(r["categorie"], r["titre"], r["palier"]) for r in rows]
    except Exception as exc:
        logger.warning("Veille : cohérence illisible : %s", exc)
    finally:
        conn.close()

    sante = {
        "modules": modules,
        "echecs": etat.get("echecs_consecutifs") or {},
        "echeances": echeances,
        "incoherences": incoherences,
        "mode_test": config.MODE_TEST,
    }
    try:
        sante["ponts"] = collecter_etat_ponts(now)
    except Exception:
        logger.exception("Veille : diagnostic des ponts indisponible")
        sante["ponts"] = {}
    try:
        sante["sauvegardes"] = collecter_etat_sauvegardes(now)
    except Exception:
        logger.exception("Veille : diagnostic de la sauvegarde locale indisponible")
        sante["sauvegardes"] = {
            "absent": True, "en_retard": True, "age": None, "dernier": None,
        }
    return sante


def _date_iso_souple(valeur) -> datetime | None:
    """ISO BDD → datetime aware (UTC si absent), sans jamais lever."""
    if not valeur:
        return None
    try:
        dt = datetime.fromisoformat(str(valeur).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def collecter_etat_sauvegardes(now: datetime | None = None) -> dict:
    """État du rapatriement local, écrit sur la VM par le script Windows.

    Le fichier heartbeat n'est créé qu'APRÈS un `scp` réussi : s'il manque
    ou s'il est trop vieux, la copie hors VM n'est plus fraîche, même si
    les archives de la VM sont saines. Aucun appel réseau, aucun secret.
    """
    now = now or datetime.now(timezone.utc)
    etat = {
        "chemin": str(CHEMIN_HEARTBEAT_SAUVEGARDE),
        "dernier": None,
        "age": None,
        "absent": True,
        "en_retard": True,
    }
    try:
        texte = CHEMIN_HEARTBEAT_SAUVEGARDE.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return etat
    except OSError as exc:
        logger.warning("Veille : heartbeat sauvegarde illisible : %s", exc)
        return etat

    dernier = _date_iso_souple(texte)
    if dernier is None:
        logger.warning("Veille : heartbeat sauvegarde invalide (%r)", texte[:40])
        return etat

    age = now - dernier
    etat.update({
        "dernier": dernier,
        "age": age,
        "absent": False,
        "en_retard": age > timedelta(hours=FRAICHEUR_SAUVEGARDE_H),
    })
    return etat


def _dernier_message_swpc() -> dict | None:
    """Dernier message du relais `alerts.json` (hors trou coronal)."""
    conn = None
    try:
        conn = db.get_connection()
        row = conn.execute(
            """
            SELECT pm.date_envoi, e.titre
            FROM posted_messages pm
            JOIN events e ON e.id = pm.event_id
            WHERE e.source = 'swpc'
              AND e.external_id LIKE 'swpc-%'
              AND e.external_id NOT LIKE 'swpc-ch-%'
            ORDER BY pm.date_envoi DESC, pm.id DESC
            LIMIT 1
            """
        ).fetchone()
    except Exception as exc:
        logger.warning("Sante : dernier message SWPC illisible : %s", exc)
        return None
    finally:
        if conn is not None:
            conn.close()
    if not row:
        return None
    return {
        "date": _date_iso_souple(row["date_envoi"]),
        "titre": row["titre"] or "",
    }


def _dernier_message_public() -> dict | None:
    """Dernier message réellement poussé sur le serveur communautaire."""
    conn = None
    try:
        conn = db.get_connection()
        row = conn.execute(
            """
            SELECT pm.date_envoi, pm.webhook_utilise, e.titre
            FROM posted_messages pm
            JOIN events e ON e.id = pm.event_id
            WHERE pm.webhook_utilise LIKE 'public:%'
            ORDER BY pm.date_envoi DESC, pm.id DESC
            LIMIT 1
            """
        ).fetchone()
    except Exception as exc:
        logger.warning("Sante : dernier message public illisible : %s", exc)
        return None
    finally:
        if conn is not None:
            conn.close()
    if not row:
        return None
    webhook = str(row["webhook_utilise"] or "")
    return {
        "date": _date_iso_souple(row["date_envoi"]),
        "titre": row["titre"] or "",
        "salon": libelle_salon_public(webhook),
    }


def collecter_etat_ponts(now: datetime | None = None) -> dict:
    """Diagnostic local des ponts SWPC et public (aucun appel réseau).

    Répond à « est-ce que ça marche ? » sans fouiller la BDD : fraîcheur du
    dernier fetch SWPC, nombre d'alertes suivies, dernier message du pont,
    avancement du curseur temps réel et état de la semaine du digest.
    """
    now = now or datetime.now(timezone.utc)

    # ── Pont SWPC (relais alerts.json) ──────────────────────────
    swpc = {
        "dernier_fetch": None,
        "alertes_vues": 0,
        "alertes_dernier_fetch": None,
        "en_retard": True,
        "dernier_message": None,
    }
    try:
        etat = db.charger_state(ETAT_SWPC_ALERTES) or {}
        donnees = etat.get("donnees_etat") or {}
        if not isinstance(donnees, dict):
            donnees = {}
        vus = donnees.get("vus") or []
        swpc["alertes_vues"] = len(vus) if isinstance(vus, list) else 0
        dernier_fetch = _date_iso_souple(donnees.get("dernier_fetch"))
        swpc["dernier_fetch"] = dernier_fetch
        swpc["alertes_dernier_fetch"] = donnees.get("alertes_dernier_fetch")
        swpc["en_retard"] = (
            dernier_fetch is None
            or (now - dernier_fetch).total_seconds() > FRAICHEUR_PONT_SWPC_MIN * 60
        )
    except Exception as exc:
        logger.warning("Sante : etat SWPC illisible : %s", exc)
    try:
        swpc["dernier_message"] = _dernier_message_swpc()
    except Exception as exc:
        logger.warning("Sante : dernier message SWPC indisponible : %s", exc)

    # ── Diffusion publique : curseur temps réel + digest ────────
    public = {
        "configure": bool(any((getattr(config, "WEBHOOKS_PUBLIC", {}) or {}).values())),
        "curseur": -1,
        "dernier_id": 0,
        "a_jour": False,
        "dernier_message": None,
        "digest_configure": bool(config.get_webhook_public("recap")),
        "digest_semaine": "",
        "digest_semaine_marquee": None,
        "digest_traite": False,
    }
    try:
        public["dernier_id"] = db.dernier_message_id()
        etat = db.charger_state(ETAT_DIFFUSION_TEMP_REEL) or {}
        donnees = etat.get("donnees_etat") or {}
        if not isinstance(donnees, dict):
            donnees = {}
        try:
            public["curseur"] = int(donnees.get("dernier_id", -1))
        except (TypeError, ValueError):
            public["curseur"] = -1
        public["a_jour"] = public["curseur"] >= public["dernier_id"]
    except Exception as exc:
        logger.warning("Sante : curseur public illisible : %s", exc)

    try:
        from sentinelle.modules.diffusion_publique import semaine_cle

        semaine = semaine_cle(now)
        public["digest_semaine"] = semaine
        etat = db.charger_state(ETAT_DIFFUSION_PUBLIQUE) or {}
        donnees = etat.get("donnees_etat") or {}
        if not isinstance(donnees, dict):
            donnees = {}
        public["digest_semaine_marquee"] = donnees.get("semaine")
        public["digest_traite"] = donnees.get("semaine") == semaine
    except Exception as exc:
        logger.warning("Sante : etat digest illisible : %s", exc)
    try:
        public["dernier_message"] = _dernier_message_public()
    except Exception as exc:
        logger.warning("Sante : dernier message public indisponible : %s", exc)

    return {"swpc": swpc, "public": public}


def construire_embed_battement(sante: dict, now: datetime) -> dict | None:
    """Embed 💓 du battement de cœur — vert si tout va bien, orange sinon."""
    modules = sante["modules"]
    en_retard = [m for m in modules if m[2]]
    echecs_chauds = {m: n for m, n in sante["echecs"].items() if n > 0}
    incoherences = sante["incoherences"]
    sauvegardes = sante.get("sauvegardes") or {}
    sauvegarde_en_retard = bool(sauvegardes.get("en_retard"))
    probleme_present = bool(
        en_retard or echecs_chauds or incoherences or sauvegarde_en_retard
    )

    if not modules:
        # rien à rapporter (aucun module activé ?) : on ne poste pas un
        # battement vide qui ferait croire que tout est surveillé
        logger.warning("Veille : aucun module activé à rapporter — battement annulé")
        return None

    titre = ("💓 BATTEMENT DE CŒUR — Sentinelle en surveillance"
             if not probleme_present
             else "🟠 BATTEMENT DE CŒUR — anomalies détectées")
    couleur = 0x2ECC71 if not probleme_present else 0xE67E22

    lignes = []
    badge = {
        "ok": "",
        "dry_run": " (dry-run)",
        "jamais_vu": " (1ᵉʳ cycle attendu)",
        "ce battement": " (ce battement)",
    }
    for nom, dernier, retard, issue in sorted(modules, key=lambda m: m[0]):
        if dernier is None:
            etat_txt = "jamais vu"
        else:
            age = _duree_txt(now - dernier)
            etat_txt = f"dernier passage il y a {age}"
            if retard:
                etat_txt += " ⚠️ EN RETARD"
        lignes.append(f"`{nom}` — {etat_txt}{badge.get(issue, f' [{issue}]' if issue else '')}")
    champ_modules = "\n".join(lignes)[:1024] or "—"

    fields = [
        {"name": f"🛰️ Modules ({len(modules)})", "value": champ_modules, "inline": False},
    ]

    if sauvegardes:
        if sauvegardes.get("absent"):
            txt = (
                "⚠️ Aucun heartbeat de rapatriement PC. La tâche "
                "« Sentinelle - rapatriement BDD » n'a jamais abouti ou "
                "n'écrit plus. Relancer `scripts/rapatrier_sauvegardes.sh`."
            )
        else:
            dernier = sauvegardes.get("dernier")
            age = sauvegardes.get("age")
            date_txt = (
                dernier.astimezone(TZ_PARIS).strftime("%d/%m %H:%M")
                + " (heure de Paris)"
                if isinstance(dernier, datetime) else "date inconnue"
            )
            if age is None:
                txt = f"⚠️ Dernier rapatriement PC : {date_txt} — âge illisible."
            elif sauvegarde_en_retard:
                txt = (
                    f"⚠️ Dernier rapatriement PC il y a {_duree_txt(age)} "
                    f"({date_txt}) — seuil {FRAICHEUR_SAUVEGARDE_H} h. "
                    "Vérifier la tâche « Sentinelle - rapatriement BDD » et "
                    "que le PC était allumé."
                )
            else:
                txt = (
                    f"✅ Dernier rapatriement PC il y a {_duree_txt(age)} "
                    f"({date_txt})."
                )
        fields.append({
            "name": "💾 Sauvegarde locale (rapatriement PC)",
            "value": txt[:1024],
            "inline": False,
        })

    if sante["mode_test"]:
        fields.append({
            "name": "🧪 Mode",
            "value": "MODE TEST — tout part dans #test (salons publics vides)",
            "inline": False,
        })

    if sante["echeances"]:
        txt = "\n".join(
            f"`{palier}` {titre_event[:44]} — {_quand_txt(quand, now)}"
            for quand, _cat, titre_event, palier in sante["echeances"][:8]
        )[:1024]
        fields.append({
            "name": f"⏰ Prochaines alertes (≤ {HORIZON_ECHEANCES_J} j, heure de Paris)",
            "value": txt,
            "inline": False,
        })

    if echecs_chauds:
        fields.append({
            "name": "🔁 Échecs en cours",
            "value": ", ".join(f"`{m}` ×{n}" for m, n in echecs_chauds.items())[:1024],
            "inline": False,
        })

    if incoherences:
        txt = "\n".join(f"`{cat}` {titre[:45]} — palier {palier}"
                        for cat, titre, palier in incoherences)[:1024]
        fields.append({
            "name": "🔎 Alertes « envoyées » sans trace Discord (à vérifier)",
            "value": txt,
            "inline": False,
        })

    if en_retard:
        fields.append({
            "name": "⚠️ Modules en retard",
            "value": ", ".join(f"`{m[0]}`" for m in en_retard)[:1024],
            "inline": False,
        })

    return {
        "title": titre,
        "description": (
            "📡 SIGNAL DÉTECTÉ · SUPERVISION SYSTÈME\n\n"
            "Ce battement prouve que la Sentinelle tourne : modules, "
            "échéances et cohérence des envois vérifiés à cet instant."
        ),
        "color": couleur,
        "timestamp": now.isoformat(),
        "fields": fields,
        "footer": {"text": f"SENTINELLE SPATIALE · {_libelle_battement()} (Paris)"},
    }


def run_veille(dry_run: bool = False) -> int:
    """Crons quotidiens 10h00 et 22h00 Paris : le battement part dans #logs.

    Note : le battement va dans #logs MÊME en mode test (comme la
    supervision — les erreurs système restent dans le vrai salon privé),
    cf. config.get_webhook qui ne redirige jamais « logs ».
    """
    now = datetime.now(timezone.utc)
    sante = collecter_etat_sante(now)
    payload = construire_embed_battement(sante, now)
    if payload is None:
        return 0

    if dry_run:
        logger.info("[DRY-RUN] Battement de cœur : %s", payload["title"])
        return 1

    import requests

    try:
        url = config.get_webhook("logs")
        corps = {"embeds": [payload]}
        resp = requests.post(url, json=corps, timeout=10)
        if resp.status_code in (200, 204):
            logger.info("💓 Battement de cœur envoyé dans #logs (%d module(s))",
                        len(sante["modules"]))
            return 1
        logger.error("Battement de cœur refusé par Discord (%s)", resp.status_code)
        return 0
    except Exception as exc:
        logger.error("Battement de cœur non envoyé : %s", exc)
        return 0
