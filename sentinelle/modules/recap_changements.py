"""Point d'étape public dans #recaps — vérifié chaque heure.

Le salon #recaps est le carnet de bord du serveur communautaire. Ce module
relit les commits `feat(public):` non encore annoncés, publie un seul embed
court, puis avance son curseur. Un `feat:` sans scope est interne, comme
`fix:` et `refactor:` : il ne part jamais tout seul.

Pourquoi Git plutôt qu'un appel API : la vérité des ajouts est le dépôt
lui-même, déjà présent sur la VM. Aucun quota, aucun secret, aucun accès
réseau autre que Discord. Le premier passage (état absent) prend les
`feat(public):` des 7 derniers jours ; les passages suivants sont
incrémentaux.

Le module est public : s'il échoue, la supervision part dans le #logs public
(`MODULES_PUBLICS` dans core/superviseur.py), jamais dans le privé.
"""

import asyncio
import logging
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from sentinelle.core import continuite_discord as continuite
from sentinelle.core import database as db
from sentinelle.core import public_style
from sentinelle.core import superviseur
from sentinelle.core.config import config
from sentinelle.core.discord_sender import discord_sender
from sentinelle.core.ref_generator import generate_ref
from sentinelle.core.roles_publics import mention_role

logger = logging.getLogger(__name__)

ETAT_MODULE = "recap_changements"
ROOT = Path(__file__).resolve().parents[2]

#: Premier passage : on annonce les ajouts récents, pas tout l'historique.
FENETRE_INITIALE_JOURS = 7
MAX_LIGNES = 6
#: Longueur maximale d'une entrée : une ligne de menu reste lisible sur
#: mobile et ne transforme pas le champ en paragraphe.
MAX_LONGUEUR_LIGNE = 120
#: Limites Discord d'un embed : 25 champs, 1024 caractères par valeur,
#: 6000 caractères au total. Les ajouts au-delà du plafond sont listés
#: dans des champs compacts, avec une marge sous le total.
MAX_CHAMPS_DISCORD = 25
MAX_CARACTERES_CHAMP = 1024
MAX_CHAMPS_DETAILS = MAX_CHAMPS_DISCORD - 3
BUDGET_DETAILS_CARACTERES = 4200
MAX_LIGNES_PAR_CHAMP_DETAILS = 8
#: Incrémenter ce numéro force la réédition en place du dernier point,
#: même si son embed contient déjà un champ « AU MENU ».
RENDU_VERSION = 6
_MOTIF_AJOUT_PUBLIC = re.compile(r"^feat\(public\)!?:\s*(.+)$", re.IGNORECASE)
_MOTIF_PREFIXE_ENTREE = re.compile(
    r"^\s*(?:\*\*\d{2}\*\*\s*·\s*|\d{2}\s*·\s*|[•›]\s*)"
)
#: Ligne de synthèse ajoutée au-delà du plafond. Ce n'est PAS une entrée :
#: elle ne doit être ni numérotée ni comptée comme un ajout dans le pied.
_MOTIF_RESUME = re.compile(r"^… et (\d+) autres? ajouts?$")
_MOTIF_RESUME_NON_DETAILLE = re.compile(
    r"^… et (\d+) autres? ajouts? non détaillés?$"
)


def _git(*args: str, timeout: int = 15) -> str | None:
    """Sortie d'une commande Git, ou None si le dépôt est indisponible."""
    try:
        return subprocess.check_output(
            ["git", "-C", str(ROOT), *args],
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Recap changements : Git indisponible (%s)", exc)
        return None


def _head() -> str | None:
    """Hash du commit courant, ou None si Git est indisponible."""
    return (_git("rev-parse", "HEAD", timeout=10) or "").strip() or None


def _commits(depuis: str | None = None) -> list[str] | None:
    """Sujets des commits depuis `depuis`, ou des 7 derniers jours."""
    plage = f"{depuis}..HEAD" if depuis else f"--since={FENETRE_INITIALE_JOURS} days ago"
    sortie = _git("log", "--pretty=format:%s", plage)
    if sortie is None:
        return None
    return [ligne.strip() for ligne in sortie.splitlines() if ligne.strip()]


def _normaliser_ligne(texte: str) -> str:
    """Une entrée de menu homogène : espaces, casse, ponctuation, longueur."""
    propre = re.sub(r"\s+", " ", str(texte)).strip().rstrip(" .;:")
    if len(propre) > MAX_LONGUEUR_LIGNE:
        propre = propre[: MAX_LONGUEUR_LIGNE - 1].rstrip(" ,;:") + "…"
    if propre and propre[0].islower():
        # Les sujets Git sont souvent en minuscule ; on ne touche pas au
        # reste pour préserver les sigles et les noms propres.
        propre = propre[0].upper() + propre[1:]
    return propre


def entrees_publiques(sujets: list[str]) -> list[str]:
    """Toutes les entrées `feat(public):`, normalisées et dédupliquées.

    Le plafond d'affichage appartient à `_embed_point` : la liste complète
    doit rester disponible pour rendre consultables les ajouts résumés.
    """
    lignes: list[str] = []
    for sujet in sujets:
        trouve = _MOTIF_AJOUT_PUBLIC.match(str(sujet).strip())
        if not trouve:
            continue
        texte = _normaliser_ligne(trouve.group(1))
        if texte and texte not in lignes:
            lignes.append(texte)
    return lignes


def lignes_nouveautes(sujets: list[str], limite: int = MAX_LIGNES) -> list[str]:
    """Version plafonnée d'`entrees_publiques` (compatibilité des appels)."""
    lignes = entrees_publiques(sujets)
    if len(lignes) <= limite:
        return lignes
    reste = len(lignes) - limite
    pluriel = "s" if reste > 1 else ""
    return lignes[:limite] + [f"… et {reste} autre{pluriel} ajout{pluriel}"]


def _date_reference(reference: str) -> str:
    """Date lisible d'une référence CDJ-AAAAMMJJ-XXX (ou date du jour)."""
    trouve = re.search(r"(\d{4})(\d{2})(\d{2})", str(reference or ""))
    if trouve:
        annee, mois, jour = trouve.groups()
        return f"{jour}/{mois}/{annee}"
    return datetime.now(timezone.utc).strftime("%d/%m/%Y")


def _embed_point(
    lignes: list[str],
    mention: str | None = None,
    reference: str | None = None,
) -> dict:
    """Carte textuelle du point : trois blocs, aucun visuel de repli.

    Description = intro éditoriale ; AU MENU = six entrées numérotées et,
    au-delà, un résumé non numéroté ; les ajouts résumés sont listés dans
    des champs compacts pour rester consultables. Les deux champs de
    clôture donnent le nombre réel d'ajouts et la date lue dans la
    référence. Le pied garde la signature et la référence. Aucun champ
    vide, aucune image ni vignette.
    """
    # Le plafond ajoute un résumé « … et N autres ajouts » à la liste.
    # Il reste hors de la numérotation, et le pied compte les VRAIS ajouts
    # (les entrées affichées + les N résumés), jamais la ligne de résumé
    # elle-même : avec 9 ajouts, l'ancien rendu affichait **07** sur le
    # résumé et annonçait « 7 ajouts publics ».
    entrees: list[str] = []
    resumes: list[str] = []
    for ligne in lignes:
        if not ligne:
            continue
        if _MOTIF_RESUME.match(ligne):
            resumes.append(ligne)
        else:
            entrees.append(ligne)
    nombre = len(entrees) + sum(
        int(_MOTIF_RESUME.match(ligne).group(1)) for ligne in resumes
    )
    # Les six premières entrées restent dans AU MENU ; les suivantes sont
    # détaillées dans des champs compacts. Une ancienne carte plafonnée
    # n'a que le résumé : on ne peut pas retrouver ses titres, mais on
    # conserve le nombre et on ne duplique aucune entrée.
    affichees = entrees[:MAX_LIGNES]
    cachees = entrees[MAX_LIGNES:]
    cachees_total = len(cachees) + sum(
        int(_MOTIF_RESUME.match(ligne).group(1)) for ligne in resumes
    )
    pluriel = "s" if nombre > 1 else ""
    description = (
        "**Le radar évolue.**\n"
        "Voici les ajouts majeurs depuis le dernier point."
    )
    if mention:
        description = f"{mention}\n\n{description}"
    reference = reference or generate_ref("ciel_du_jour", subcategory="point")
    menu = [
        f"**{index:02d}** · {ligne}"
        for index, ligne in enumerate(affichees, start=1)
    ]
    if cachees_total:
        reste_pluriel = "s" if cachees_total > 1 else ""
        menu.append(
            f"… et {cachees_total} autre{reste_pluriel} ajout{reste_pluriel}"
        )
    champs_details, non_detailes = _champs_details(cachees)
    # Les résumés sans titre (ancienne carte, ou reliquat d'un budget
    # insuffisant) s'ajoutent aux titres connus qui n'ont pas pu tenir
    # dans les champs compacts. On ne crée ce repli que si un début de
    # liste existe : une carte purement « … et N autres » n'a rien de
    # plus à détailler.
    non_detailes_total = non_detailes + sum(
        int(_MOTIF_RESUME.match(ligne).group(1)) for ligne in resumes
    )
    if non_detailes_total and (champs_details or cachees):
        ligne_reste = (
            f"… et {non_detailes_total} "
            f"autre{'s' if non_detailes_total > 1 else ''} "
            f"ajout{'s' if non_detailes_total > 1 else ''} non détaillé"
            f"{'s' if non_detailes_total > 1 else ''}"
        )
        if champs_details and len(champs_details[-1]["value"]) + 1 + len(
            ligne_reste
        ) <= MAX_CARACTERES_CHAMP:
            champs_details[-1]["value"] += "\n" + ligne_reste
        elif len(champs_details) < MAX_CHAMPS_DETAILS:
            champs_details.append({
                "name": f"📋 AUSSI AU MENU ({len(champs_details) + 1})",
                "value": ligne_reste,
                "inline": False,
            })
    fields = [
        {
            "name": "✨ AU MENU",
            "value": "\n".join(menu),
            "inline": False,
        },
        *champs_details,
        {
            "name": "📊 AJOUTS PUBLICS",
            "value": f"**{nombre}** ajout{pluriel} public{pluriel}",
            "inline": True,
        },
        {
            "name": "🗓️ DATE",
            "value": f"**{_date_reference(reference)}**",
            "inline": True,
        },
    ]
    return public_style.public_embed(
        "recap",
        "✨ NOUVEAUTÉS — RADAR CELESTE",
        description=description,
        fields=fields,
        reference=reference,
        tagline="Point d'étape",
        fallback_image=False,
        fallback_thumbnail=False,
    )


def _champs_details(cachees: list[str]) -> tuple[list[dict], int]:
    """Champs compacts des titres au-delà du plafond.

    Retourne les champs construits et le nombre de titres qui n'ont pas pu
    être détaillés dans le budget Discord. Le budget de 4200 caractères
    laisse de la marge sous les 6000 de l'embed complet.
    """
    champs: list[dict] = []
    restants = list(cachees)
    budget = BUDGET_DETAILS_CARACTERES
    while restants and len(champs) < MAX_CHAMPS_DETAILS and budget > 0:
        lignes: list[str] = []
        while restants and len(lignes) < MAX_LIGNES_PAR_CHAMP_DETAILS:
            ligne = f"• {restants[0]}"
            ajout = len(ligne) + (1 if lignes else 0)
            if ajout > MAX_CARACTERES_CHAMP or ajout > budget:
                break
            lignes.append(ligne)
            restants.pop(0)
            budget -= ajout
        if not lignes:
            break
        numero = len(champs) + 1
        nom = "📋 AUSSI AU MENU" if numero == 1 else f"📋 AUSSI AU MENU ({numero})"
        champs.append({
            "name": nom,
            "value": "\n".join(lignes),
            "inline": False,
        })
    return champs, len(restants)


def _sans_visuels(embed: dict) -> dict:
    """Copie d'un embed sans les champs image/thumbnail."""
    return {
        cle: valeur
        for cle, valeur in embed.items()
        if cle not in {"image", "thumbnail"}
    }


def _entrees_et_mention(embed: dict) -> tuple[list[str], str | None]:
    """Relit les entrées d'un point déjà publié, quel que soit son rendu.

    L'ancien message mettait les puces `•` dans la description ; le rendu
    intermédiaire du 19/11 les a déplacées dans un champ. On accepte les
    deux pour pouvoir migrer le message existant sans le republier.
    """
    description = embed.get("description")
    corps = description if isinstance(description, str) else ""
    mention = None
    if corps.startswith("<@&"):
        mention, _, corps = corps.partition("\n\n")

    def _texte(source: str) -> str:
        return _normaliser_ligne(_MOTIF_PREFIXE_ENTREE.sub("", source.strip()))

    entrees: list[str] = []
    details: list[str] = []
    resume_principal = 0
    resume_details = 0
    for champ in embed.get("fields") or []:
        if not isinstance(champ, dict):
            continue
        nom = str(champ.get("name", ""))
        if "AU MENU" not in nom:
            continue
        est_details = "AUSSI" in nom
        for ligne in str(champ.get("value") or "").splitlines():
            texte = _texte(ligne)
            if not texte:
                continue
            reste_non_detaille = _MOTIF_RESUME_NON_DETAILLE.match(texte)
            if reste_non_detaille:
                resume_details += int(reste_non_detaille.group(1))
                continue
            reste = _MOTIF_RESUME.match(texte)
            if reste:
                if est_details:
                    resume_details += int(reste.group(1))
                else:
                    resume_principal += int(reste.group(1))
                continue
            cible = details if est_details else entrees
            if texte not in cible:
                cible.append(texte)
    if not entrees and not details:
        for ligne in corps.splitlines():
            if ligne.strip().startswith("• "):
                texte = _texte(ligne)
                if texte and texte not in entrees:
                    entrees.append(texte)
    # Les champs de détails listent les ajouts résumés. On les réintègre
    # aux entrées pour qu'une future migration ne les perde pas ; seuls
    # ceux qui ne figurent pas déjà dans AU MENU comptent comme résumés.
    representes = [texte for texte in details if texte not in entrees]
    entrees.extend(representes)
    # Le résumé principal donne le nombre total de résumés ; le repli des
    # champs de détails donne ceux qui n'ont pas pu être listés. On garde
    # le plus grand des deux pour ne jamais sous-compter.
    inconnus = max(resume_principal - len(representes), resume_details)
    if inconnus:
        pluriel = "s" if inconnus > 1 else ""
        entrees.append(f"… et {inconnus} autre{pluriel} ajout{pluriel}")
    return entrees, mention


def _reference_embed(embed: dict) -> str | None:
    """Référence du pied existant, pour la conserver lors d'une réédition."""
    footer = embed.get("footer")
    if not isinstance(footer, dict):
        return None
    texte = str(footer.get("text") or "")
    trouve = re.search(r"Réf\.\s*([^\s·]+)", texte)
    return trouve.group(1) if trouve else None


def _marquer(
    head: str,
    message_id: str | None = None,
    embed: dict | None = None,
    *,
    oublier_message: bool = False,
) -> None:
    """Avance le curseur en conservant l'identifiant du dernier point.

    `oublier_message` retire un identifiant devenu définitif (message
    supprimé, droits perdus) : la carte ne doit pas être rééditée en
    boucle. L'embed et la version restent gravés pour ne pas rejouer la
    migration au passage suivant.
    """
    etat = db.charger_state(ETAT_MODULE) or {}
    donnees = dict(etat.get("donnees_etat") or {})
    if head:
        donnees["dernier_commit"] = head
    if message_id:
        donnees["dernier_message_id"] = str(message_id)
    elif oublier_message:
        donnees.pop("dernier_message_id", None)
    if embed is not None:
        donnees["dernier_embed"] = embed
        donnees["version_rendu"] = RENDU_VERSION
    db.sauvegarder_state(
        module=ETAT_MODULE,
        dernier_id_traite=head or etat.get("dernier_id_traite"),
        donnees_etat=donnees,
    )


def _mention_embed(embed: dict) -> str | None:
    """Mention de rôle éventuellement portée par la description."""
    description = embed.get("description")
    if isinstance(description, str) and description.startswith("<@&"):
        return description.partition("\n\n")[0]
    return None


def _reposter_carte(url: str, message_id: str, embed: dict) -> bool:
    """Reposte la carte une seule fois quand l'édition est définitive.

    Un 404 (message supprimé) ou un 401/403 (webhook sans droits) ne
    guérira pas en réessayant à l'infini : on oublie l'identifiant périmé,
    on grave la version et, si possible, on reposte la carte corrigée. Un
    429 ou un 5xx est transitoire : rien n'a été publié, on conserve l'ID
    et la version pour réessayer au prochain cycle. Une exception réseau
    laisse un doute sur l'acceptation : on choisit l'at-most-once (oubli
    de l'ID) plutôt qu'un doublon possible, avec une trace explicite.
    """
    mention = _mention_embed(embed)
    statut_http: list[int] = []
    try:
        nouveau_id = asyncio.run(
            discord_sender.send_embed(
                "ciel_du_jour",
                embed,
                username=public_style.PUBLIC_NAME,
                avatar_url=public_style.PUBLIC_AVATAR,
                webhook_url_override=url,
                allowed_mentions={"parse": ["roles"]} if mention else None,
                public=True,
                statut_http=statut_http,
            )
        )
    except Exception:
        # Une panne réseau au moment du repost ne doit pas transformer une
        # correction de rendu en plantage du module. On ne peut pas savoir
        # si Discord a accepté avant de perdre la réponse : on ne réessaie
        # pas automatiquement (risque de doublon) et on trace le doute.
        logger.exception(
            "Recap changements : repost de la carte %s incertain "
            "(réseau) — ID oublié, version gravée (at-most-once)",
            message_id,
        )
        nouveau_id = None
    if nouveau_id:
        _marquer("", str(nouveau_id), embed)
        logger.warning(
            "Recap changements : message %s introuvable/inaccessible — "
            "carte repostée sous %s",
            message_id,
            nouveau_id,
        )
        return True
    code = statut_http[-1] if statut_http else None
    if code == 429 or (code is not None and 500 <= code <= 599):
        # Refus certain et transitoire : Discord n'a rien créé. On garde
        # l'ID et la version afin que le prochain cycle reprenne le repost.
        logger.warning(
            "Recap changements : repost de la carte %s différé (HTTP %s) — "
            "ID et version conservés pour un nouvel essai",
            message_id,
            code,
        )
        return False
    _marquer("", embed=embed, oublier_message=True)
    logger.error(
        "Recap changements : message %s introuvable/inaccessible et repost "
        "impossible (statut %s) — ID oublié, version gravée",
        message_id,
        code,
    )
    return True


def _corriger_rendu(url: str, head: str, donnees: dict) -> bool:
    """Réédite le dernier point s'il a un visuel ou l'ancien rendu texte.

    L'identifiant est persisté après chaque envoi : une correction de rendu
    peut donc cibler le message réel, sans republier ni perdre sa mention.
    """
    message_id = str(donnees.get("dernier_message_id") or "").strip()
    embed = donnees.get("dernier_embed")
    if not message_id or not isinstance(embed, dict):
        return True
    propre = _sans_visuels(embed)
    migration = donnees.get("version_rendu") != RENDU_VERSION
    # Migration versionnée : un state sans `version_rendu` peut contenir
    # l'ancien texte ou la carte intermédiaire du 19/11. On relit ses
    # entrées et on applique la composition courante, en conservant la
    # référence du pied et donc l'identité du message.
    if migration:
        lignes, mention = _entrees_et_mention(embed)
        if lignes:
            propre = _embed_point(
                lignes,
                mention,
                reference=_reference_embed(embed),
            )
    # Une migration de rendu réédite le message même si le contenu est
    # identique : c'est ce qui grave la version et évite de rejouer la
    # migration à chaque passage horaire.
    if propre == embed and not migration:
        return True
    statut_http: list[int] = []
    try:
        ok = asyncio.run(
            discord_sender.edit_embed(
                "ciel_du_jour",
                message_id,
                propre,
                webhook_url_override=url,
                statut_http=statut_http,
            )
        )
    except Exception:
        logger.exception("Recap changements : correction du rendu impossible")
        return False
    if not ok:
        # 404 = message supprimé ; 403/401 = webhook sans droits. Ces
        # erreurs ne guériront pas en réessayant : une seule tentative de
        # repost, puis oubli de l'ID. Les autres codes (5xx, 429, réseau)
        # sont transitoires : la version ne bouge pas et le prochain
        # passage réessaie.
        code = statut_http[0] if statut_http else None
        if code == 404:
            # Rotation G02-B3 : un 404 peut désigner un message toujours en
            # ligne mais publié par un ancien webhook. Le repost créerait
            # alors un doublon du même point.
            existe = asyncio.run(continuite.message_existe(
                str(message_id), config.get_webhook_public("recap") or "",
            ))
            if existe is True:
                _marquer("", embed=propre, oublier_message=True)
                logger.warning(
                    "Recap changements : message %s d'un ancien webhook — "
                    "non réédité, ID oublié, AUCUN repost (pas de doublon)",
                    message_id,
                )
                return True
        if code in (401, 403, 404):
            logger.warning(
                "Recap changements : édition définitive impossible (%s) "
                "pour le message %s",
                code,
                message_id,
            )
            return _reposter_carte(url, message_id, propre)
        logger.error(
            "Recap changements : message %s non corrigé (statut %s, retry "
            "au prochain cycle)",
            message_id,
            code,
        )
        return False
    # Ne PAS avancer le curseur ici : la correction d'un ancien rendu ne doit
    # jamais sauter un éventuel nouveau `feat(public):` en attente.
    _marquer("", message_id, propre)
    logger.info("Recap changements : point %s mis à jour", message_id)
    return True


def run_recap_changements(dry_run: bool = False) -> bool:
    """Vérifie les ajouts et publie au plus un point par passage.

    Retourne True si rien à faire, si le point est parti, ou si le webhook
    public manque (état normal). False = échec d'envoi, à signaler.
    """
    url = config.get_webhook_public("recap")
    if not url:
        logger.debug("Recap changements désactivé (WEBHOOK_PUBLIC_RECAP absent)")
        return True

    head = _head()
    if not head:
        return True

    etat = db.charger_state(ETAT_MODULE) or {}
    donnees = etat.get("donnees_etat") or {}
    if not dry_run and not _corriger_rendu(url, head, donnees):
        # Une correction de l'ancien point est encore en attente (429/5xx
        # au repost, par exemple). Ne pas publier un nouveau point : cela
        # remplacerait l'ID/le rendu à réparer et perdrait l'ancienne
        # carte. Le prochain cycle reprend la correction avant tout ajout.
        return False
    dernier = donnees.get("dernier_commit")
    sujets = _commits(str(dernier) if dernier else None)
    if sujets is None:
        return True

    lignes = entrees_publiques(sujets)
    if not lignes:
        if not dry_run:
            _marquer(head)
        return True

    if dry_run:
        logger.info(
            "[DRY-RUN] Recap changements — %d ajout(s) : %s",
            len(lignes),
            " | ".join(lignes),
        )
        return True

    mention = mention_role("recap")
    payload = _embed_point(lignes, mention)
    message_id = asyncio.run(
        discord_sender.send_embed(
            "ciel_du_jour",
            payload,
            username=public_style.PUBLIC_NAME,
            avatar_url=public_style.PUBLIC_AVATAR,
            webhook_url_override=url,
            allowed_mentions={"parse": ["roles"]} if mention else None,
            public=True,
        )
    )
    if not message_id:
        logger.error("Recap changements : envoi impossible (retry au prochain cycle)")
        try:
            superviseur.noter_execution(ETAT_MODULE, "echec")
        except Exception:
            logger.exception("Recap changements : signalement superviseur impossible")
        return False

    _marquer(head, message_id, payload)
    logger.info("Recap changements : %d ajout(s) annoncé(s) dans #recaps", len(lignes))
    return True
