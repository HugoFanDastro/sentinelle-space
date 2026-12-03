"""Tests du point d'étape #recaps (18/11/2026).

Le module ne publie que les `feat(public):` non encore annoncés : un
`feat:` interne, un `fix:` ou un `refactor:` restent silencieux. Une seule
annonce par lot, jamais de republication. Aucun réseau : Git et l'envoi
sont mockés.
"""

import asyncio
from unittest.mock import AsyncMock

import pytest

from sentinelle.core import database as db
from sentinelle.modules import recap_changements as rc

URL = "https://discord.com/api/webhooks/1/recap"

#: Six entrées assez distinctes pour vérifier qu'aucune n'est dupliquée.
ENTREES_ANCIENNES = [
    "Annoncer les quêtes terminées",
    "Ajouter les badges de saison",
    "Ouvrir les tickets publics",
    "Créer les salons thématiques",
    "Publier le digest du dimanche",
    "Suivre les niveaux hebdomadaires",
]


def _activer(monkeypatch):
    monkeypatch.setattr(rc.config, "get_webhook_public", lambda nom: URL)
    envoi = AsyncMock(return_value="424242")
    monkeypatch.setattr(rc.discord_sender, "send_embed", envoi)
    return envoi


def _preparer(monkeypatch, sujets, head="head-2"):
    """Simule un premier passage avec ces sujets et capture l'envoi."""
    envoi = _activer(monkeypatch)
    monkeypatch.setattr(rc, "_head", lambda: head)
    monkeypatch.setattr(
        rc, "_commits", lambda depuis: list(sujets) if depuis is None else []
    )
    return envoi


def _dernier_commit() -> str | None:
    etat = db.charger_state(rc.ETAT_MODULE) or {}
    return (etat.get("donnees_etat") or {}).get("dernier_commit")


def _dernier_message_id() -> str | None:
    etat = db.charger_state(rc.ETAT_MODULE) or {}
    return (etat.get("donnees_etat") or {}).get("dernier_message_id")


def _embed_ancien(
    forme: str,
    *,
    visuels: bool = False,
    mention: bool = False,
    reference: bool = False,
) -> dict:
    """Anciens rendus réels : puces, AU MENU intermédiaire, résumé numéroté."""
    description = (
        "**Le radar évolue.**\n"
        "Voici les ajouts majeurs depuis le dernier point."
    )
    if mention:
        description = f"<@&4242>\n\n{description}"
    embed: dict = {"title": "✨ NOUVEAUTÉS — RADAR CELESTE", "description": description}
    if forme == "puces":
        embed["description"] += "\n\n" + "\n".join(
            f"• {entree}" for entree in ENTREES_ANCIENNES
        )
    elif forme == "au_menu":
        embed["fields"] = [{
            "name": "✨ AU MENU",
            "value": "\n".join(f"› {entree}" for entree in ENTREES_ANCIENNES),
            "inline": False,
        }]
    elif forme == "au_menu_resume":
        embed["fields"] = [
            {
                "name": "✨ AU MENU",
                "value": "\n".join(
                    [
                        f"**{index:02d}** · {entree}"
                        for index, entree in enumerate(ENTREES_ANCIENNES, 1)
                    ]
                    + ["**07** · … et 2 autres ajouts"]
                ),
                "inline": False,
            },
            {
                "name": "📊 AJOUTS PUBLICS",
                "value": "**7** ajouts publics",
                "inline": True,
            },
            {"name": "🗓️ DATE", "value": "**19/11/2026**", "inline": True},
        ]
    else:
        raise AssertionError(f"forme inconnue : {forme}")
    if visuels:
        embed["image"] = {"url": "https://exemple.test/image.jpg"}
        embed["thumbnail"] = {"url": "https://exemple.test/thumb.png"}
    embed["footer"] = {
        "text": (
            "RADAR CELESTE · Point d'étape · Réf. CDJ-TEST-POI"
            if reference
            else "RADAR CELESTE · Point d'étape"
        )
    }
    return embed


def _etat_avec_embed(embed: dict, version: int | None = None) -> None:
    donnees = {
        "dernier_commit": "head-2",
        "dernier_message_id": "424242",
        "dernier_embed": embed,
    }
    if version is not None:
        donnees["version_rendu"] = version
    db.sauvegarder_state(
        module=rc.ETAT_MODULE,
        dernier_id_traite="head-2",
        donnees_etat=donnees,
    )


def test_date_reference_ne_fabrique_pas_une_date_historique(monkeypatch):
    """Une référence datée garde sa date ; une référence sans date prend
    la date du jour, sans inventer une date historique."""
    from datetime import datetime as vrai_datetime, timezone

    class _FauxDatetime(vrai_datetime):
        @classmethod
        def now(cls, tz=None):
            return vrai_datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)

    monkeypatch.setattr(rc, "datetime", _FauxDatetime)

    assert rc._date_reference("CDJ-20251120-POI") == "20/11/2025"
    assert rc._date_reference("CDJ-SANS-DATE") == "27/11/2026"


def test_sans_webhook_public_le_module_ne_fait_rien(monkeypatch):
    monkeypatch.setattr(rc.config, "get_webhook_public", lambda nom: None)
    envoi = AsyncMock()
    monkeypatch.setattr(rc.discord_sender, "send_embed", envoi)

    assert rc.run_recap_changements() is True
    envoi.assert_not_awaited()
    assert db.charger_state(rc.ETAT_MODULE) is None


def test_premier_passage_annonce_seulement_les_ajouts_publics(monkeypatch):
    envoi = _preparer(
        monkeypatch,
        [
            "feat(public): Nouveau point",
            "feat: Refonte interne",
            "fix: Correction",
        ],
    )
    monkeypatch.setattr(rc, "mention_role", lambda salon: "<@&4242>")

    assert rc.run_recap_changements() is True

    envoi.assert_awaited_once()
    payload = envoi.await_args.args[1]
    assert "NOUVEAUTÉS" in payload["title"]
    assert "image" not in payload
    assert "thumbnail" not in payload
    assert "**01** · Nouveau point" in payload["fields"][0]["value"]
    assert [champ["name"] for champ in payload["fields"]] == [
        "✨ AU MENU", "📊 AJOUTS PUBLICS", "🗓️ DATE"
    ]
    assert payload["fields"][1]["value"] == "**1** ajout public"
    assert "1 ajout public" not in payload["description"]
    assert payload["footer"]["text"].startswith("RADAR CELESTE · Point d'étape")
    assert "Refonte interne" not in payload["description"]
    assert "Refonte interne" not in payload["fields"][0]["value"]
    assert "Correction" not in payload["description"]
    assert payload["description"].startswith("<@&4242>")
    assert envoi.await_args.kwargs["public"] is True
    assert envoi.await_args.kwargs["webhook_url_override"] == URL
    assert envoi.await_args.kwargs["allowed_mentions"] == {"parse": ["roles"]}
    assert _dernier_commit() == "head-2"
    assert _dernier_message_id() == "424242"


def test_un_lot_de_feat_public_ne_part_qu_une_fois(monkeypatch):
    envoi = _activer(monkeypatch)
    monkeypatch.setattr(rc, "_head", lambda: "head-2")
    appels = []

    def _commits(depuis):
        appels.append(depuis)
        if depuis is None:
            return ["feat(public): Point"]
        return []

    monkeypatch.setattr(rc, "_commits", _commits)

    assert rc.run_recap_changements() is True
    assert rc.run_recap_changements() is True

    assert envoi.await_count == 1
    assert appels == [None, "head-2"]


def test_le_message_existant_est_reédité_sans_visuels(monkeypatch):
    """L'ID persisté permet de corriger le point déjà publié, pas seulement le suivant."""
    edit = AsyncMock(return_value=True)
    monkeypatch.setattr(rc.discord_sender, "edit_embed", edit)
    monkeypatch.setattr(rc.config, "get_webhook_public", lambda nom: URL)
    monkeypatch.setattr(rc, "_head", lambda: "head-2")
    monkeypatch.setattr(rc, "_commits", lambda depuis: [])
    db.sauvegarder_state(
        module=rc.ETAT_MODULE,
        dernier_id_traite="head-2",
        donnees_etat={
            "dernier_commit": "head-2",
            "dernier_message_id": "424242",
            "dernier_embed": {
                "title": "📣 NOUVEAUTÉS — RADAR CELESTE",
                "image": {"url": "https://exemple.test/galaxie.jpg"},
                "thumbnail": {"url": "https://exemple.test/avatar.png"},
            },
        },
    )

    assert rc.run_recap_changements() is True

    edit.assert_awaited_once()
    assert edit.await_args.args[1] == "424242"
    assert "image" not in edit.await_args.args[2]
    assert "thumbnail" not in edit.await_args.args[2]
    assert _dernier_message_id() == "424242"
    assert _dernier_commit() == "head-2"
    assert "image" not in (db.charger_state(rc.ETAT_MODULE)["donnees_etat"]["dernier_embed"])


def test_l_ancien_point_est_reedite_avec_la_nouvelle_carte(monkeypatch):
    """Capture du 19/11 : le point déjà publié doit être corrigé en place,
    sans republier, pour que la nouvelle carte soit visible tout de suite."""
    edit = AsyncMock(return_value=True)
    monkeypatch.setattr(rc.discord_sender, "edit_embed", edit)
    monkeypatch.setattr(rc.config, "get_webhook_public", lambda nom: URL)
    monkeypatch.setattr(rc, "_head", lambda: "head-2")
    monkeypatch.setattr(rc, "_commits", lambda depuis: [])
    db.sauvegarder_state(
        module=rc.ETAT_MODULE,
        dernier_id_traite="head-2",
        donnees_etat={
            "dernier_commit": "head-2",
            "dernier_message_id": "424242",
            "dernier_embed": {
                "title": "📣 NOUVEAUTÉS — RADAR CELESTE",
                "description": (
                    "<@&4242>\n\n**Le radar évolue.**\n"
                    "Voici les ajouts majeurs depuis le dernier point.\n\n"
                    "• annoncer les quêtes terminées dans #niveaux"
                ),
            },
        },
    )

    assert rc.run_recap_changements() is True

    edit.assert_awaited_once()
    payload = edit.await_args.args[2]
    assert payload["fields"][0]["name"] == "✨ AU MENU"
    assert "**01** · Annoncer les quêtes terminées" in payload["fields"][0]["value"]
    assert [champ["name"] for champ in payload["fields"]] == [
        "✨ AU MENU", "📊 AJOUTS PUBLICS", "🗓️ DATE"
    ]
    assert "image" not in payload
    assert "thumbnail" not in payload
    assert payload["description"].startswith("<@&4242>")
    assert payload["footer"]["text"].startswith("RADAR CELESTE · Point d'étape")
    etat = db.charger_state(rc.ETAT_MODULE)["donnees_etat"]
    assert etat["dernier_message_id"] == "424242"
    assert etat["version_rendu"] == rc.RENDU_VERSION
    assert etat["dernier_embed"]["fields"][0]["name"] == "✨ AU MENU"


def test_la_carte_intermediaire_est_redessinee_avec_le_nouveau_rendu(monkeypatch):
    """Le state de ae9a3be avait déjà un champ AU MENU mais pas de version :
    il doit être redessiné, sinon la capture resterait plate en production."""
    edit = AsyncMock(return_value=True)
    monkeypatch.setattr(rc.discord_sender, "edit_embed", edit)
    monkeypatch.setattr(rc.config, "get_webhook_public", lambda nom: URL)
    monkeypatch.setattr(rc, "_head", lambda: "head-2")
    monkeypatch.setattr(rc, "_commits", lambda depuis: [])
    db.sauvegarder_state(
        module=rc.ETAT_MODULE,
        dernier_id_traite="head-2",
        donnees_etat={
            "dernier_commit": "head-2",
            "dernier_message_id": "424242",
            "dernier_embed": {
                "title": "✨ NOUVEAUTÉS — RADAR CELESTE",
                "description": (
                    "<@&4242>\n\n**Le radar évolue.**\n"
                    "Voici les ajouts majeurs depuis le dernier point.\n"
                    "-# 1 ajout public · point d'étape"
                ),
                "fields": [{
                    "name": "✨ AU MENU",
                    "value": "› Annoncer les quêtes terminées dans #niveaux",
                    "inline": False,
                }],
                "footer": {
                    "text": "RADAR CELESTE · Point d'étape · Réf. CDJ-20261119-POI"
                },
            },
        },
    )

    assert rc.run_recap_changements() is True

    edit.assert_awaited_once()
    payload = edit.await_args.args[2]
    assert payload["fields"][0]["value"] == (
        "**01** · Annoncer les quêtes terminées dans #niveaux"
    )
    assert payload["fields"][1]["value"] == "**1** ajout public"
    assert payload["fields"][2]["value"] == "**19/11/2026**"
    assert payload["footer"]["text"] == (
        "RADAR CELESTE · Point d'étape · Réf. CDJ-20261119-POI"
    )
    etat = db.charger_state(rc.ETAT_MODULE)["donnees_etat"]
    assert etat["version_rendu"] == rc.RENDU_VERSION
    assert etat["dernier_embed"] == payload


def test_la_carte_est_composee_et_respecte_les_bornes_discord():
    payload = rc._embed_point(
        ["Une entrée", "Deuxième entrée"],
        "<@&4242>",
        reference="CDJ-20261119-POI",
    )

    assert payload["fields"][0]["value"] == (
        "**01** · Une entrée\n**02** · Deuxième entrée"
    )
    assert payload["fields"][1] == {
        "name": "📊 AJOUTS PUBLICS",
        "value": "**2** ajouts publics",
        "inline": True,
    }
    assert payload["fields"][2] == {
        "name": "🗓️ DATE",
        "value": "**19/11/2026**",
        "inline": True,
    }
    assert payload["footer"]["text"] == (
        "RADAR CELESTE · Point d'étape · Réf. CDJ-20261119-POI"
    )
    assert "image" not in payload and "thumbnail" not in payload
    assert all(
        (champ["name"] or "").strip()
        and (champ["value"] or "").strip()
        and "\n\n" not in champ["value"]
        and champ["value"] == champ["value"].rstrip()
        for champ in payload["fields"]
    )
    assert len(payload["title"]) <= 256
    assert len(payload["description"]) <= 4096
    assert all(len(champ["name"]) <= 256 for champ in payload["fields"])
    assert all(len(champ["value"]) <= 1024 for champ in payload["fields"])
    assert len(payload["footer"]["text"]) <= 2048
    total = (
        len(payload["author"]["name"])
        + len(payload["title"])
        + len(payload["description"])
        + sum(len(champ["name"]) + len(champ["value"]) for champ in payload["fields"])
        + len(payload["footer"]["text"])
    )
    assert total <= 6000


def test_les_entrees_sont_normalisees_et_dedupliquees():
    lignes = rc.lignes_nouveautes([
        "feat(public):   améliorer   le   rendu .",
        "feat(public): Améliorer le rendu.",
        "feat(public): " + "x" * 300,
    ])

    assert lignes[0] == "Améliorer le rendu"
    assert lignes[1].endswith("…")
    assert len(lignes[1]) <= rc.MAX_LONGUEUR_LIGNE
    assert len(lignes) == 2


def test_les_fix_seuls_ne_poste_rien_mais_avancent_le_curseur(monkeypatch):
    envoi = _preparer(monkeypatch, ["fix: silence"], head="head-fix")

    assert rc.run_recap_changements() is True

    envoi.assert_not_awaited()
    assert _dernier_commit() == "head-fix"


def test_un_feat_interne_reste_silencieux(monkeypatch):
    envoi = _preparer(monkeypatch, ["feat: Refonte interne"], head="head-interne")

    assert rc.run_recap_changements() is True

    envoi.assert_not_awaited()
    assert _dernier_commit() == "head-interne"


def test_echec_envoi_signale_au_superviseur_sans_avancer(monkeypatch):
    envoi = _preparer(monkeypatch, ["feat(public): Point"])
    envoi.return_value = None
    notes = []
    monkeypatch.setattr(
        rc.superviseur,
        "noter_execution",
        lambda module, issue: notes.append((module, issue)),
    )

    assert rc.run_recap_changements() is False
    assert notes == [(rc.ETAT_MODULE, "echec")]
    assert db.charger_state(rc.ETAT_MODULE) is None


def test_dry_run_ne_marque_rien(monkeypatch):
    envoi = _preparer(monkeypatch, ["feat(public): Point"])

    assert rc.run_recap_changements(dry_run=True) is True

    envoi.assert_not_awaited()
    assert db.charger_state(rc.ETAT_MODULE) is None


def test_lignes_nouveautes_ne_garde_que_les_ajouts_publics_et_plafonne():
    sujets = [
        "feat(api): Interne",
        "feat: Interne aussi",
        "fix: Pas une nouveauté",
        "feat(public)!: Deuxième",
        "feat(public): Troisième",
        "feat(public): Quatrième",
    ]

    assert rc.lignes_nouveautes(sujets, limite=2) == [
        "Deuxième",
        "Troisième",
        "… et 1 autre ajout",
    ]
    assert rc.lignes_nouveautes(
        [f"feat(public): Ajout {i}" for i in range(4)], limite=2
    )[-1] == "… et 2 autres ajouts"


def test_au_dela_de_six_ajouts_le_resume_n_est_ni_numerote_ni_compte():
    """Retour 19/11 : avec 9 ajouts, la 7e ligne « … et 3 autres » était
    numérotée **07** et le pied annonçait 7 ajouts publics. Le résumé doit
    rester distinct des six vraies entrées, et le pied compter les 9."""
    lignes = rc.lignes_nouveautes(
        [f"feat(public): Ajout {i}" for i in range(1, 10)]
    )
    payload = rc._embed_point(lignes, reference="CDJ-20261119-POI")
    menu = payload["fields"][0]["value"].splitlines()

    assert len(menu) == 7
    assert menu[5] == "**06** · Ajout 6"
    assert menu[6] == "… et 3 autres ajouts"
    assert "**07**" not in payload["fields"][0]["value"]
    assert payload["fields"][1]["value"] == "**9** ajouts publics"


def test_reedition_d_un_point_plafonne_separe_le_resume(monkeypatch):
    """Le state publié par le rendu précédent comptait le résumé comme un
    ajout (**07** · … et 3 autres, pied à 7). La réédition en place doit
    rendre six entrées numérotées, le résumé à part et neuf au pied."""
    edit = AsyncMock(return_value=True)
    monkeypatch.setattr(rc.discord_sender, "edit_embed", edit)
    monkeypatch.setattr(rc.config, "get_webhook_public", lambda nom: URL)
    monkeypatch.setattr(rc, "_head", lambda: "head-2")
    monkeypatch.setattr(rc, "_commits", lambda depuis: [])
    db.sauvegarder_state(
        module=rc.ETAT_MODULE,
        dernier_id_traite="head-2",
        donnees_etat={
            "dernier_commit": "head-2",
            "dernier_message_id": "424242",
            "version_rendu": 4,
            "dernier_embed": {
                "title": "✨ NOUVEAUTÉS — RADAR CELESTE",
                "description": (
                    "<@&4242>\n\n**Le radar évolue.**\n"
                    "Voici les ajouts majeurs depuis le dernier point."
                ),
                "fields": [
                    {
                        "name": "✨ AU MENU",
                        "value": "\n".join(
                            [f"**{i:02d}** · Ajout {i}" for i in range(1, 7)]
                            + ["**07** · … et 3 autres ajouts"]
                        ),
                        "inline": False,
                    },
                    {
                        "name": "📊 AJOUTS PUBLICS",
                        "value": "**7** ajouts publics",
                        "inline": True,
                    },
                    {
                        "name": "🗓️ DATE",
                        "value": "**19/11/2026**",
                        "inline": True,
                    },
                ],
                "footer": {
                    "text": "RADAR CELESTE · Point d'étape · Réf. CDJ-20261119-POI"
                },
            },
        },
    )

    assert rc.run_recap_changements() is True

    edit.assert_awaited_once()
    payload = edit.await_args.args[2]
    menu = payload["fields"][0]["value"].splitlines()
    assert len(menu) == 7
    assert menu[5] == "**06** · Ajout 6"
    assert menu[6] == "… et 3 autres ajouts"
    assert "**07**" not in payload["fields"][0]["value"]
    assert payload["fields"][1]["value"] == "**9** ajouts publics"
    assert payload["description"].startswith("<@&4242>")
    etat = db.charger_state(rc.ETAT_MODULE)["donnees_etat"]
    assert etat["version_rendu"] == rc.RENDU_VERSION


def _champ(payload: dict, prefixe: str) -> dict:
    for champ in payload["fields"]:
        if str(champ.get("name", "")).startswith(prefixe):
            return champ
    raise AssertionError(f"champ {prefixe!r} absent de {payload['fields']!r}")


def _borne_totale(payload: dict) -> int:
    return (
        len(payload["author"]["name"])
        + len(payload["title"])
        + len(payload["description"])
        + sum(len(champ["name"]) + len(champ["value"]) for champ in payload["fields"])
        + len(payload["footer"]["text"])
    )


def test_un_lot_de_20_ajouts_garde_les_titres_resumes(monkeypatch):
    """Le passage réel ne doit pas pré-tronquer le lot : les titres au-delà
    du plafond restent disponibles pour le champ compact de la carte."""
    sujets = [f"feat(public): Ajout {i:02d} distinct" for i in range(1, 21)]
    envoi = _preparer(monkeypatch, sujets)

    assert rc.run_recap_changements() is True

    envoi.assert_awaited_once()
    payload = envoi.await_args.args[1]
    valeurs = "\n".join(champ["value"] for champ in payload["fields"])
    for i in range(1, 21):
        assert valeurs.count(f"Ajout {i:02d} distinct") == 1
    assert payload["fields"][0]["value"].splitlines()[-1] == "… et 14 autres ajouts"
    assert _champ(payload, "📊 AJOUTS PUBLICS")["value"] == "**20** ajouts publics"
    assert _champ(payload, "📋 AUSSI AU MENU")


def test_au_dela_du_plafond_les_ajouts_resumes_restent_consultables():
    entrees = [f"Entrée {i:02d} — détail distinct" for i in range(1, 21)]
    payload = rc._embed_point(entrees, reference="CDJ-20261119-POI")
    menu = payload["fields"][0]["value"].splitlines()

    assert len(menu) == 7
    assert menu[-1] == "… et 14 autres ajouts"
    assert "**07**" not in payload["fields"][0]["value"]
    assert [champ["name"] for champ in payload["fields"]] == [
        "✨ AU MENU",
        "📋 AUSSI AU MENU",
        "📋 AUSSI AU MENU (2)",
        "📊 AJOUTS PUBLICS",
        "🗓️ DATE",
    ]
    details = "\n".join(
        champ["value"]
        for champ in payload["fields"]
        if champ["name"].startswith("📋 AUSSI")
    )
    assert details.count("• ") == 14
    valeurs = "\n".join(champ["value"] for champ in payload["fields"])
    for entree in entrees:
        assert valeurs.count(entree) == 1
    assert _champ(payload, "📊 AJOUTS PUBLICS")["value"] == "**20** ajouts publics"
    assert all(len(champ["value"]) <= 1024 for champ in payload["fields"])
    assert len(payload["fields"]) <= 25
    assert _borne_totale(payload) <= 6000


def test_le_budget_du_plafond_signale_les_ajouts_non_detailles():
    """Au-delà du budget Discord, la carte détaille ce qu'elle peut et dit
    explicitement combien d'ajouts restent non détaillés."""
    entrees = [f"Ajout {i:03d} " + "x" * 100 for i in range(1, 201)]
    payload = rc._embed_point(entrees, reference="CDJ-20261119-POI")
    details = "\n".join(
        champ["value"]
        for champ in payload["fields"]
        if champ["name"].startswith("📋 AUSSI")
    )

    assert _champ(payload, "📊 AJOUTS PUBLICS")["value"] == "**200** ajouts publics"
    assert "non détaillé" in details
    assert details.count("• ") > 0
    assert all(len(champ["value"]) <= 1024 for champ in payload["fields"])
    assert len(payload["fields"]) <= 25
    assert _borne_totale(payload) <= 6000


@pytest.mark.parametrize("n", range(1, 21))
def test_le_pied_et_les_accords_de_1_a_20(n: int):
    entrees = [f"Entrée {i:02d}" for i in range(1, n + 1)]
    payload = rc._embed_point(entrees, reference="CDJ-20261119-POI")
    attendu = f"**{n}** ajout{'s' if n > 1 else ''} public{'s' if n > 1 else ''}"

    assert _champ(payload, "📊 AJOUTS PUBLICS")["value"] == attendu
    menu = payload["fields"][0]["value"].splitlines()
    if n <= rc.MAX_LIGNES:
        assert len(menu) == n
        assert not any(ligne.startswith("… et") for ligne in menu)
        assert not any(
            champ["name"].startswith("📋 AUSSI") for champ in payload["fields"]
        )
    else:
        reste = n - rc.MAX_LIGNES
        pluriel = "s" if reste > 1 else ""
        assert len(menu) == rc.MAX_LIGNES + 1
        assert menu[-1] == f"… et {reste} autre{pluriel} ajout{pluriel}"
        assert "**07**" not in payload["fields"][0]["value"]
        assert _champ(payload, "📋 AUSSI AU MENU")


@pytest.mark.parametrize("version", [None, 4, 5])
@pytest.mark.parametrize("forme", ["puces", "au_menu", "au_menu_resume"])
@pytest.mark.parametrize("visuels", [False, True])
@pytest.mark.parametrize("mention", [False, True])
@pytest.mark.parametrize("reference", [False, True])
def test_matrice_migration_redessine_sans_perte(
    monkeypatch, version, forme, visuels, mention, reference
):
    """Tous les anciens rendus doivent être migrés en place, sans doublon,
    sans visuel, en conservant mention et référence du pied."""
    edit = AsyncMock(return_value=True)
    monkeypatch.setattr(rc.discord_sender, "edit_embed", edit)
    monkeypatch.setattr(rc.config, "get_webhook_public", lambda nom: URL)
    monkeypatch.setattr(rc, "_head", lambda: "head-2")
    monkeypatch.setattr(rc, "_commits", lambda depuis: [])
    _etat_avec_embed(
        _embed_ancien(
            forme, visuels=visuels, mention=mention, reference=reference
        ),
        version=version,
    )

    assert rc.run_recap_changements() is True

    edit.assert_awaited_once()
    payload = edit.await_args.args[2]
    assert "image" not in payload and "thumbnail" not in payload
    valeurs = "\n".join(champ["value"] for champ in payload["fields"])
    for entree in ENTREES_ANCIENNES:
        assert valeurs.count(entree) == 1
    nombre = 8 if forme == "au_menu_resume" else 6
    assert _champ(payload, "📊 AJOUTS PUBLICS")["value"] == (
        f"**{nombre}** ajouts publics"
    )
    assert "**07**" not in payload["fields"][0]["value"]
    assert payload["description"].startswith("<@&4242>") == mention
    pied = payload["footer"]["text"]
    if reference:
        assert "Réf. CDJ-TEST-POI" in pied
    else:
        assert "CDJ-TEST-POI" not in pied
    etat = db.charger_state(rc.ETAT_MODULE)["donnees_etat"]
    assert etat["version_rendu"] == rc.RENDU_VERSION
    assert etat["dernier_message_id"] == "424242"


def test_migration_idempotente_au_deuxieme_passage(monkeypatch):
    edit = AsyncMock(return_value=True)
    envoi = _activer(monkeypatch)
    monkeypatch.setattr(rc.discord_sender, "edit_embed", edit)
    monkeypatch.setattr(rc, "_head", lambda: "head-2")
    monkeypatch.setattr(rc, "_commits", lambda depuis: [])
    _etat_avec_embed(_embed_ancien("au_menu"), version=4)

    assert rc.run_recap_changements() is True
    assert edit.await_count == 1
    assert _dernier_message_id() == "424242"
    assert (db.charger_state(rc.ETAT_MODULE)["donnees_etat"])["version_rendu"] == 6

    edit.reset_mock()
    assert rc.run_recap_changements() is True
    edit.assert_not_awaited()
    envoi.assert_not_awaited()
    assert _dernier_message_id() == "424242"


def test_migration_d_une_carte_deja_detaillee_ne_double_rien(monkeypatch):
    """Une future migration doit relire les champs de détails sans les
    compter deux fois ni les ajouter au résumé principal."""
    entrees = [f"Entrée {i:02d} — détail distinct" for i in range(1, 21)]
    embed = rc._embed_point(entrees, reference="CDJ-20261119-POI")
    edit = AsyncMock(return_value=True)
    monkeypatch.setattr(rc.discord_sender, "edit_embed", edit)
    monkeypatch.setattr(rc.config, "get_webhook_public", lambda nom: URL)
    monkeypatch.setattr(rc, "_head", lambda: "head-2")
    monkeypatch.setattr(rc, "_commits", lambda depuis: [])
    _etat_avec_embed(embed, version=5)

    assert rc.run_recap_changements() is True

    edit.assert_awaited_once()
    payload = edit.await_args.args[2]
    assert _champ(payload, "📊 AJOUTS PUBLICS")["value"] == "**20** ajouts publics"
    valeurs = "\n".join(champ["value"] for champ in payload["fields"])
    for entree in entrees:
        assert valeurs.count(entree) == 1
    menu = payload["fields"][0]["value"].splitlines()
    assert menu[-1] == "… et 14 autres ajouts"
    details = "\n".join(
        champ["value"]
        for champ in payload["fields"]
        if champ["name"].startswith("📋 AUSSI")
    )
    assert details.count("• ") == 14


def test_migration_d_une_carte_partiellement_detaillee_ne_perd_aucun_ajout(monkeypatch):
    """Quand le budget a laissé des « non détaillés », la migration doit
    conserver leur nombre et ne pas les dupliquer dans le pied."""
    entrees = [f"Ajout {i:03d} " + "x" * 100 for i in range(1, 201)]
    embed = rc._embed_point(entrees, reference="CDJ-20261119-POI")
    edit = AsyncMock(return_value=True)
    monkeypatch.setattr(rc.discord_sender, "edit_embed", edit)
    monkeypatch.setattr(rc.config, "get_webhook_public", lambda nom: URL)
    monkeypatch.setattr(rc, "_head", lambda: "head-2")
    monkeypatch.setattr(rc, "_commits", lambda depuis: [])
    _etat_avec_embed(embed, version=5)

    assert rc.run_recap_changements() is True

    edit.assert_awaited_once()
    payload = edit.await_args.args[2]
    assert _champ(payload, "📊 AJOUTS PUBLICS")["value"] == "**200** ajouts publics"
    details = "\n".join(
        champ["value"]
        for champ in payload["fields"]
        if champ["name"].startswith("📋 AUSSI")
    )
    assert "non détaillé" in details
    assert all(len(champ["value"]) <= 1024 for champ in payload["fields"])
    assert _borne_totale(payload) <= 6000


def test_version_courante_sans_changement_n_edite_pas(monkeypatch):
    edit = AsyncMock(return_value=True)
    envoi = _activer(monkeypatch)
    monkeypatch.setattr(rc.discord_sender, "edit_embed", edit)
    monkeypatch.setattr(rc, "_head", lambda: "head-2")
    monkeypatch.setattr(rc, "_commits", lambda depuis: [])
    _etat_avec_embed(_embed_ancien("au_menu"), version=rc.RENDU_VERSION)

    assert rc.run_recap_changements() is True
    edit.assert_not_awaited()
    envoi.assert_not_awaited()


def test_echec_transitoire_n_avance_pas_la_version_et_reessaie(monkeypatch):
    appels: list[int] = []

    async def _edit(*args, statut_http=None, **kwargs):
        appels.append(1)
        statut_http.append(500 if len(appels) == 1 else 200)
        return len(appels) > 1

    envoi = _activer(monkeypatch)
    monkeypatch.setattr(rc.discord_sender, "edit_embed", _edit)
    monkeypatch.setattr(rc, "_head", lambda: "head-2")
    monkeypatch.setattr(rc, "_commits", lambda depuis: [])
    _etat_avec_embed(_embed_ancien("au_menu"), version=4)

    assert rc.run_recap_changements() is False
    assert len(appels) == 1
    assert (db.charger_state(rc.ETAT_MODULE)["donnees_etat"])["version_rendu"] == 4
    assert _dernier_message_id() == "424242"
    envoi.assert_not_awaited()

    assert rc.run_recap_changements() is True
    assert len(appels) == 2
    assert (db.charger_state(rc.ETAT_MODULE)["donnees_etat"])["version_rendu"] == 6
    envoi.assert_not_awaited()


@pytest.mark.parametrize("code", [403, 404])
def test_message_disparu_ou_droits_perdus_reposte_une_seule_fois(monkeypatch, code):
    edits: list[int] = []

    async def _edit(*args, statut_http=None, **kwargs):
        edits.append(code)
        statut_http.append(code)
        return False

    envoi = _activer(monkeypatch)
    envoi.return_value = "999999"
    monkeypatch.setattr(rc.discord_sender, "edit_embed", _edit)
    monkeypatch.setattr(rc, "_head", lambda: "head-2")
    monkeypatch.setattr(rc, "_commits", lambda depuis: [])
    _etat_avec_embed(_embed_ancien("au_menu", mention=True), version=4)

    assert rc.run_recap_changements() is True
    envoi.assert_awaited_once()
    payload = envoi.await_args.args[1]
    assert payload["description"].startswith("<@&4242>")
    assert envoi.await_args.kwargs["allowed_mentions"] == {"parse": ["roles"]}
    assert _dernier_message_id() == "999999"
    assert (db.charger_state(rc.ETAT_MODULE)["donnees_etat"])["version_rendu"] == 6

    assert rc.run_recap_changements() is True
    envoi.assert_awaited_once()
    assert edits == [code]
    assert _dernier_message_id() == "999999"


def test_repost_impossible_oublie_l_id_et_graves_la_version(monkeypatch):
    edits: list[int] = []

    async def _edit(*args, statut_http=None, **kwargs):
        edits.append(404)
        statut_http.append(404)
        return False

    envoi = _activer(monkeypatch)
    envoi.return_value = None
    monkeypatch.setattr(rc.discord_sender, "edit_embed", _edit)
    monkeypatch.setattr(rc, "_head", lambda: "head-2")
    monkeypatch.setattr(rc, "_commits", lambda depuis: [])
    _etat_avec_embed(_embed_ancien("au_menu"), version=4)

    assert rc.run_recap_changements() is True
    envoi.assert_awaited_once()
    etat = db.charger_state(rc.ETAT_MODULE)["donnees_etat"]
    assert etat["version_rendu"] == 6
    assert "dernier_message_id" not in etat

    assert rc.run_recap_changements() is True
    envoi.assert_awaited_once()
    assert edits == [404]
    assert "dernier_message_id" not in (
        db.charger_state(rc.ETAT_MODULE)["donnees_etat"]
    )


@pytest.mark.parametrize("code", [429, 500, 503])
def test_repost_transitoire_conserve_l_id_et_reessaie(monkeypatch, code):
    """Un 429 ou un 5xx au repost ne doit pas perdre définitivement la
    carte : l'ID et la version restent en place pour le cycle suivant."""
    tentatives: list[int] = []

    async def _edit(*args, statut_http=None, **kwargs):
        statut_http.append(404)
        return False

    async def _send(*args, statut_http=None, **kwargs):
        tentatives.append(code)
        if len(tentatives) == 1:
            statut_http.append(code)
            return None
        return "999999"

    _activer(monkeypatch)
    monkeypatch.setattr(rc.discord_sender, "send_embed", _send)
    monkeypatch.setattr(rc.discord_sender, "edit_embed", _edit)
    monkeypatch.setattr(rc, "_head", lambda: "head-2")
    monkeypatch.setattr(rc, "_commits", lambda depuis: [])
    _etat_avec_embed(_embed_ancien("au_menu"), version=4)

    assert rc.run_recap_changements() is False
    etat = db.charger_state(rc.ETAT_MODULE)["donnees_etat"]
    assert etat["version_rendu"] == 4
    assert etat["dernier_message_id"] == "424242"

    assert rc.run_recap_changements() is True
    etat = db.charger_state(rc.ETAT_MODULE)["donnees_etat"]
    assert etat["version_rendu"] == 6
    assert etat["dernier_message_id"] == "999999"
    assert len(tentatives) == 2


def test_repost_transitoire_ne_laisse_pas_publier_un_nouveau_point(monkeypatch):
    """Tant que l'ancienne carte n'est pas repostée, le module ne doit pas
    avancer son curseur : sinon le nouvel ID remplacerait l'état à réparer."""
    envois: list[int] = []

    async def _edit(*args, statut_http=None, **kwargs):
        statut_http.append(404)
        return False

    async def _send(*args, statut_http=None, **kwargs):
        envois.append(503)
        statut_http.append(503)
        return None

    _activer(monkeypatch)
    monkeypatch.setattr(rc.discord_sender, "send_embed", _send)
    monkeypatch.setattr(rc.discord_sender, "edit_embed", _edit)
    monkeypatch.setattr(rc, "_head", lambda: "head-2")
    monkeypatch.setattr(
        rc, "_commits", lambda depuis: ["feat(public): Nouveau point"]
    )
    _etat_avec_embed(_embed_ancien("au_menu"), version=4)

    assert rc.run_recap_changements() is False
    assert envois == [503]
    etat = db.charger_state(rc.ETAT_MODULE)["donnees_etat"]
    assert etat["version_rendu"] == 4
    assert etat["dernier_message_id"] == "424242"


def test_repost_en_exception_oublie_l_id_et_graves_la_version(monkeypatch):
    """Une panne réseau au moment du repost ne doit pas faire planter le
    module ni laisser un ID définitivement introuvable en boucle."""
    async def _edit(*args, statut_http=None, **kwargs):
        statut_http.append(404)
        return False

    async def _send(*args, **kwargs):
        raise RuntimeError("réseau indisponible")

    _activer(monkeypatch)
    monkeypatch.setattr(rc.discord_sender, "send_embed", _send)
    monkeypatch.setattr(rc.discord_sender, "edit_embed", _edit)
    monkeypatch.setattr(rc, "_head", lambda: "head-2")
    monkeypatch.setattr(rc, "_commits", lambda depuis: [])
    _etat_avec_embed(_embed_ancien("au_menu"), version=4)

    assert rc.run_recap_changements() is True
    etat = db.charger_state(rc.ETAT_MODULE)["donnees_etat"]
    assert etat["version_rendu"] == 6
    assert "dernier_message_id" not in etat


def test_edit_embed_expose_le_statut_http_pour_la_reparation(monkeypatch):
    """Le code HTTP est la seule information qui permet de distinguer un
    message disparu (404) d'une panne transitoire (5xx)."""
    from sentinelle.core import discord_sender as ds
    from sentinelle.core.discord_sender import DiscordSender

    class _Reponse404:
        status = 404

        async def text(self):
            return "{}"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _Session404:
        def patch(self, *args, **kwargs):
            return _Reponse404()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(ds.aiohttp, "ClientSession", lambda: _Session404())
    statut: list[int] = []
    sender = DiscordSender()

    assert asyncio.run(
        sender.edit_embed(
            "ciel_du_jour",
            "424242",
            {"title": "test"},
            webhook_url_override=URL,
            statut_http=statut,
        )
    ) is False
    assert statut == [404]


def test_send_embed_expose_le_statut_http_pour_le_repost(monkeypatch):
    """send_embed doit remonter le dernier code HTTP au repost, sinon
    l'appelant ne peut pas distinguer un 404 d'un 503 transitoire."""
    from sentinelle.core import discord_sender as ds
    from sentinelle.core.discord_sender import DiscordSender

    class _Reponse503:
        status = 503

        async def text(self):
            return "indisponible"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _Session503:
        def post(self, *args, **kwargs):
            return _Reponse503()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(ds.aiohttp, "ClientSession", lambda: _Session503())
    monkeypatch.setattr(ds, "send_error_to_discord", lambda *args, **kwargs: None)
    statut: list[int] = []
    sender = DiscordSender()

    assert asyncio.run(
        sender.send_embed(
            "ciel_du_jour",
            {"title": "test"},
            webhook_url_override=URL,
            statut_http=statut,
        )
    ) is None
    assert statut == [503]


def test_le_point_horaire_est_planifie_et_reste_public():
    from sentinelle.core.config import config
    from sentinelle.core import superviseur

    cfg = config.SCHEDULER_CONFIG.get(rc.ETAT_MODULE) or {}
    assert cfg.get("enabled") is True
    assert cfg.get("frequency") == "0 * * * *"
    assert rc.ETAT_MODULE in superviseur.MODULES_PUBLICS
