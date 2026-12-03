"""
📡 SENTINELLE SPATIALE — Surveillance des flux RSS officiels (18/11/2026)

Pourquoi ce module
──────────────────
Le 18/11/2026, les deux flux ESA du journal actus (Space_Science et
Space_News) étaient morts depuis un moment : 404 découverts seulement au
boot de 19h23, au milieu du rattrapage cron. Le journal avait continué
avec les autres sources, donc aucun test de cycle ne pouvait le voir.

Ici, la santé des flux est vérifiée POUR ELLE-MÊME :
  - 404 explicite ;
  - flux vide (200 mais zéro `<item>`/`<entry>`) ;
  - erreur réseau / HTTP inattendue.

La liste n'est pas recopiée : elle est construite depuis les `RSS_SOURCES`
des modules actus et missions. Un flux ajouté à un module est donc
surveillé automatiquement, et le test d'audit vérifie cette couverture.

Au boot, `lancer_verification_boot()` lance le contrôle dans un thread
daemon : jamais de retard sur la ligne finale de surveillance. Le job
récurrent `surveillance_flux` (toutes les 6 h) refait le contrôle ensuite.
Une alerte #logs part au plus une fois par jour et par signature de panne.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import re
import threading

import requests

from sentinelle.core import database as db
from sentinelle.core.discord_log_handler import send_error_to_discord

logger = logging.getLogger(__name__)

MODULE = "surveillance_flux"
ETAT_MODULE = "surveillance_flux"
TIMEOUT_DEFAUT_S = 10
#: Un flux RSS/Atom valide expose au moins un item ou une entrée.
RE_ITEM = re.compile(r"<(?:item|entry)(?:\s|>)", re.I)
HEADERS = {
    "User-Agent": "SentinelleSpatiale/1.0 (surveillance flux RSS; contact: Hugo)"
}


@dataclass(frozen=True)
class FluxRSS:
    """Un flux officiel et les modules qui le consomment."""

    nom: str
    url: str
    modules: tuple[str, ...]


@dataclass(frozen=True)
class ResultatFlux:
    flux: FluxRSS
    items: int = 0
    probleme: str | None = None


def sources_a_surveiller() -> tuple[FluxRSS, ...]:
    """Toutes les sources RSS du projet, dédupliquées par URL.

    Les imports sont volontairement locaux : ce module est chargé au boot
    et ne doit pas alourdir l'import de `sentinelle.main` ni créer de cycle.
    """
    from sentinelle.modules.actus import actus_service as actus
    from sentinelle.modules.missions import missions_service as missions

    par_url: dict[str, dict] = {}
    for module, sources in (
        ("actus", actus.RSS_SOURCES),
        ("missions", missions.RSS_SOURCES),
    ):
        for nom, url in sources:
            entree = par_url.setdefault(
                url, {"nom": nom, "modules": [], "vus": set()}
            )
            if module not in entree["vus"]:
                entree["vus"].add(module)
                entree["modules"].append(module)

    return tuple(
        FluxRSS(
            nom=entree["nom"],
            url=url,
            modules=tuple(entree["modules"]),
        )
        for url, entree in par_url.items()
    )


def compter_items(texte: str) -> int:
    """Nombre d'items/entrées dans un flux (0 = flux vide ou mauvaise page)."""
    return len(RE_ITEM.findall(texte or ""))


def verifier_flux(
    flux: FluxRSS,
    timeout: float = TIMEOUT_DEFAUT_S,
    session=None,
) -> ResultatFlux:
    """Vérifie UN flux ; ne lève jamais pour une panne réseau.

    Un 404 est distingué d'un autre code HTTP et d'un flux vide, pour que
    l'alerte #logs dise exactement ce qui est cassé.
    """
    client = session or requests
    try:
        reponse = client.get(flux.url, headers=HEADERS, timeout=timeout)
        if reponse.status_code == 404:
            return ResultatFlux(flux, probleme="HTTP 404")
        if reponse.status_code >= 400:
            return ResultatFlux(
                flux, probleme=f"HTTP {reponse.status_code}"
            )
        items = compter_items(getattr(reponse, "text", "") or "")
        if items <= 0:
            return ResultatFlux(flux, probleme="flux vide (0 item)")
        return ResultatFlux(flux, items=items)
    except requests.RequestException as exc:
        return ResultatFlux(
            flux,
            probleme=f"erreur réseau ({type(exc).__name__})",
        )
    except Exception as exc:  # jamais laisser la surveillance casser le boot
        logger.exception("Surveillance flux : erreur inattendue sur %s", flux.url)
        return ResultatFlux(
            flux,
            probleme=f"erreur inattendue ({type(exc).__name__})",
        )


def verifier_tous_les_flux(
    timeout: float = TIMEOUT_DEFAUT_S,
) -> list[ResultatFlux]:
    """Vérifie chaque source unique ; un résultat par source."""
    sources = sources_a_surveiller()
    if not sources:
        # Un registre vide serait un faux « tout va bien » : on le signale.
        return [ResultatFlux(
            FluxRSS("registre RSS", "", ()),
            probleme="aucune source RSS déclarée",
        )]
    return [verifier_flux(flux, timeout=timeout) for flux in sources]


def _aujourdhui() -> str:
    """Date UTC, isolée pour être facilement figée dans les tests."""
    return datetime.now(timezone.utc).date().isoformat()


def _signature(problemes: list[ResultatFlux]) -> str:
    return "|".join(sorted(
        f"{r.flux.nom}:{r.flux.url}:{r.probleme}" for r in problemes
    ))


def _message_alerte(problemes: list[ResultatFlux]) -> str:
    lignes = [
        f"• **{r.flux.nom}** — {r.probleme}\n  {r.flux.url}"
        for r in problemes
    ]
    return (
        "Surveillance des flux RSS officiels : anomalie détectée.\n"
        + "\n".join(lignes)
        + "\n\nLe journal actus/missions peut être amputé ; "
        "corriger l'URL ou la source."
    )


def surveiller_flux(
    dry_run: bool = False,
    timeout: float = TIMEOUT_DEFAUT_S,
) -> int:
    """Contrôle tous les flux et alerte #logs au plus une fois par jour.

    Retourne 1 quand le contrôle a pu être exécuté (même avec des flux
    morts : l'alerte est le résultat attendu), 0 sur erreur interne.
    """
    try:
        resultats = verifier_tous_les_flux(timeout=timeout)
    except Exception:
        logger.exception("Surveillance flux : contrôle impossible")
        return 0

    problemes = [r for r in resultats if r.probleme]
    for r in resultats:
        if r.probleme:
            logger.error(
                "Flux RSS en anomalie : %s (%s) — %s",
                r.flux.nom, r.flux.url, r.probleme,
            )
        else:
            logger.info(
                "Flux RSS OK : %s (%s) — %d item(s)",
                r.flux.nom, r.flux.url, r.items,
            )

    if dry_run:
        logger.info(
            "[DRY-RUN] Surveillance flux : %d OK, %d anomalie(s)",
            len(resultats) - len(problemes), len(problemes),
        )
        return 1

    aujourdhui = _aujourdhui()
    try:
        etat = db.charger_state(ETAT_MODULE) or {}
        donnees = etat.get("donnees_etat") or {}
    except Exception:
        logger.exception("Surveillance flux : état illisible")
        donnees = {}

    signature = _signature(problemes)
    deja_alerte = (
        bool(problemes)
        and donnees.get("signature") == signature
        and donnees.get("derniere_alerte") == aujourdhui
    )

    if problemes and not deja_alerte:
        try:
            send_error_to_discord(MODULE, _message_alerte(problemes))
            logger.warning(
                "Surveillance flux : alerte #logs (%d anomalie(s))",
                len(problemes),
            )
        except Exception:
            # L'état est tout de même enregistré : au pire l'alerte sera
            # retentée au prochain créneau, pas toutes les 6 h.
            logger.exception("Surveillance flux : alerte #logs impossible")

    try:
        db.sauvegarder_state(
            module=ETAT_MODULE,
            dernier_id_traite=datetime.now(timezone.utc).isoformat(),
            donnees_etat={
                "date": aujourdhui,
                "signature": signature,
                "problemes": [
                    {
                        "flux": r.flux.nom,
                        "url": r.flux.url,
                        "probleme": r.probleme,
                    }
                    for r in problemes
                ],
                "derniere_alerte": (
                    aujourdhui if problemes else donnees.get("derniere_alerte")
                ),
                "derniere_verification": datetime.now(timezone.utc).isoformat(),
            },
        )
    except Exception:
        logger.exception("Surveillance flux : état non sauvegardé")

    if not problemes and donnees.get("problemes"):
        logger.info("Surveillance flux : tous les flux sont rétablis")
    return 1


def lancer_verification_boot() -> None:
    """Contrôle de boot non bloquant (thread daemon).

    On note aussi le passage dans le superviseur : sans cela, le battement
    de 22 h verrait le nouveau module « jamais vu » avant son premier cron.
    """
    def _run() -> None:
        from sentinelle.core import superviseur

        superviseur.debut_cycle_module(MODULE)
        try:
            resultat = surveiller_flux(timeout=8)
        except Exception:
            logger.exception("Surveillance flux au boot : plantage")
            superviseur.noter_execution(MODULE, "plantage")
        else:
            superviseur.noter_execution(
                MODULE, "ok" if resultat else "echec"
            )
        finally:
            superviseur.fin_cycle_module(MODULE)

    threading.Thread(
        target=_run,
        name="surveillance-flux-boot",
        daemon=True,
    ).start()
