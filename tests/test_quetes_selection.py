"""Sélection des quêtes par le staff : message interactif, verrouillage, repli.

Retour du 22/11 : le bot annonçait « sélection verrouillée » à 00:00 alors
que la semaine ne basculait que le lendemain à 00:00. La fenêtre de choix
doit couvrir toute la dernière journée (dimanche pour l'hebdo, dernier jour
du mois pour la mensuelle), le verrouillage n'ayant lieu qu'au basculement.
Sans choix, la rotation historique reste le repli explicite.

Le rappel texte a été remplacé par UN message interactif dans #admin :
mention 👑 Admin, trois boutons pour la portée concernée, édition en place
à chaque passage et suppression des anciens messages de quêtes.
"""

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import discord

from sentinelle.core import commandes as cmd
from sentinelle.core import database as db
from sentinelle.core import quetes
from sentinelle.core import quetes_public
from sentinelle.core import salons_staff
from sentinelle.core.config import config
from sentinelle.core.roles_publics import ROLE_ADMIN

PARIS = ZoneInfo("Europe/Paris")
SAMEDI = datetime(2026, 11, 21, 12, 0, tzinfo=PARIS)       # avant l'ouverture
DIMANCHE_MIDI = datetime(2026, 11, 22, 12, 0, tzinfo=PARIS)  # dernier jour
DIMANCHE_SOIR = datetime(2026, 11, 22, 23, 59, tzinfo=PARIS)
BASCULE = datetime(2026, 11, 23, 0, 5, tzinfo=PARIS)       # lundi, verrouillé
MOIS_MIDI = datetime(2026, 11, 30, 12, 0, tzinfo=PARIS)    # dernier jour
MOIS_SOIR = datetime(2026, 11, 30, 23, 59, tzinfo=PARIS)
MOIS_BASCULE = datetime(2026, 12, 1, 0, 5, tzinfo=PARIS)


def _hebdo(etat: dict) -> dict:
    return next(element for element in etat["quetes"] if element["portee"] == "hebdo")


def _mensuel(etat: dict) -> dict:
    return next(element for element in etat["quetes"] if element["portee"] == "mensuel")


def _interaction(*, admin: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        user=SimpleNamespace(
            id=123456789,
            display_name="Ada",
            name="Ada",
            roles=[SimpleNamespace(name=ROLE_ADMIN)] if admin else [],
            guild_permissions=SimpleNamespace(administrator=False),
        ),
        channel_id=0,
        guild=None,
        client="client-test",
        response=SimpleNamespace(send_message=AsyncMock()),
    )


class _Role:
    def __init__(self, name: str = ROLE_ADMIN, mention: str = "<@&777>"):
        self.name = name
        self.mention = mention


class _Message:
    def __init__(self, identifiant: int, *, content: str = "", embeds=None, author=None):
        self.id = identifiant
        self.content = content
        self.embeds = list(embeds or [])
        self.author = author
        self.view = None
        self.deleted = False
        self.salon = None
        self.edit = AsyncMock(side_effect=self._editer)
        self.delete = AsyncMock(side_effect=self._supprimer)

    async def _editer(self, **kwargs):
        if "content" in kwargs:
            self.content = kwargs["content"]
        if "embed" in kwargs:
            self.embeds = [kwargs["embed"]]
        if "view" in kwargs:
            self.view = kwargs["view"]
        return self

    async def _supprimer(self):
        self.deleted = True
        if self.salon is not None and self in self.salon.messages:
            self.salon.messages.remove(self)
        return None


class _Salon:
    def __init__(self, messages=None, *, identifiant: int = 42, auteur=None):
        self.id = identifiant
        self.name = "admin"
        self.messages = list(messages or [])
        self.auteur = auteur or SimpleNamespace(id=555)
        for message in self.messages:
            message.salon = self
        self.send = AsyncMock(side_effect=self._envoyer)
        self.fetch_message = AsyncMock(side_effect=self._charger)

    async def _envoyer(self, **kwargs):
        message = _Message(
            9000 + len(self.messages),
            content=kwargs.get("content", ""),
            embeds=[kwargs["embed"]] if "embed" in kwargs else None,
            author=self.auteur,
        )
        message.view = kwargs.get("view")
        message.salon = self
        self.messages.append(message)
        return message

    async def _charger(self, identifiant):
        for message in self.messages:
            if message.id == int(identifiant):
                return message
        raise discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"), "Unknown Message"
        )

    async def history(self, limit=50):
        for message in list(self.messages)[:limit]:
            yield message


class _Client:
    def __init__(self, salon, *, role=None):
        self.user = SimpleNamespace(id=555)
        self.salon = salon
        self.role = role or _Role()
        self.guilde = SimpleNamespace(
            roles=[self.role],
            get_channel=lambda identifiant: (
                salon if int(identifiant) == salon.id else None
            ),
        )

    def get_guild(self, identifiant):
        return self.guilde if int(identifiant) == 999 else None


def _interaction_bouton(message, client, *, admin: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        user=SimpleNamespace(
            id=123456789,
            display_name="Ada",
            name="Ada",
            roles=[_Role()] if admin else [],
            guild_permissions=SimpleNamespace(administrator=False),
        ),
        message=message,
        client=client,
        response=SimpleNamespace(defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


def _publier_menu(monkeypatch):
    """Publie le menu interactif avec deux anciens messages à nettoyer."""
    monkeypatch.setattr(config, "PUBLIC_GUILD_ID", 999)
    monkeypatch.setattr(salons_staff, "identifiant_salon", lambda nom: 42)
    rappels = quetes.preparer_rappels(maintenant=DIMANCHE_MIDI)
    assert len(rappels) == 1

    bot = SimpleNamespace(id=555)
    vieux_verrou = _Message(
        100,
        embeds=[discord.Embed(title="🔒 Quêtes — sélection verrouillée")],
        author=bot,
    )
    vieux_rappel = _Message(
        101,
        embeds=[discord.Embed(title="🎯 Quêtes — dernier jour pour choisir")],
        author=bot,
    )
    message_membre = _Message(
        102,
        embeds=[discord.Embed(title="🎯 Quêtes — dernier jour pour choisir")],
        author=SimpleNamespace(id=999),
    )
    salon = _Salon([vieux_verrou, vieux_rappel, message_membre], auteur=bot)
    client = _Client(salon)

    resultat = asyncio.run(
        quetes_public.annoncer_rappels(client, rappels, maintenant=DIMANCHE_MIDI)
    )
    assert resultat["ok"] is True
    assert resultat["annonces"] == 1
    menu = salon.messages[-1]
    return salon, client, menu, rappels, (vieux_verrou, vieux_rappel, message_membre)


def test_selection_hebdo_reste_ouverte_le_dernier_jour_puis_se_verrouille():
    """Retour 22/11 : la semaine 3 (W48) doit rester choisissable le 22.

    Le verrou était posé le 22/11 à 00:00, soit 24 h avant le basculement
    du 23/11 à 00:00 : le staff n'avait plus que la veille pour choisir.
    La fenêtre doit au contraire couvrir toute la journée du 22.
    """
    cible = quetes.periode_suivante("hebdo", DIMANCHE_MIDI)
    assert cible["periode"] == "2026-W48"
    assert cible["ouverture"] == datetime(2026, 11, 22, 0, 0, tzinfo=PARIS)
    assert cible["echeance"] == datetime(2026, 11, 23, 0, 0, tzinfo=PARIS)

    resultat = quetes.choisir(
        "hebdo", "hebdo_xp_120", choisie_par="Ada", maintenant=DIMANCHE_MIDI
    )
    assert resultat["ok"] is True
    assert resultat["periode"] == "2026-W48"

    # Nouvelle lecture = nouveau passage BDD, comme après un redémarrage.
    etat = quetes.etat_quetes("0", jour="2026-11-23")
    hebdo = _hebdo(etat)
    assert hebdo["quete"]["id"] == "hebdo_xp_120"
    assert hebdo["selection_source"] == quetes.SOURCE_ADMIN
    assert hebdo["choisie_par"] == "Ada"

    embed = quetes.embed_panneau_public(etat)
    champs = {champ.name: champ.value for champ in embed.fields}
    assert any("Cap vers l'orbite" in nom for nom in champs)
    assert "Sélection validée par l'équipe" in embed.footer.text

    # 23:59 : le choix de la semaine suivante est encore possible.
    resultat = quetes.choisir(
        "hebdo", "hebdo_vocal_20", choisie_par="Ada", maintenant=DIMANCHE_SOIR
    )
    assert resultat["ok"] is True
    assert resultat["periode"] == "2026-W48"

    # À 00:00, le basculement verrouille la sélection.
    echeances = quetes.verrouiller_echeances(maintenant=BASCULE)
    assert len(echeances) == 1
    assert echeances[0]["periode"] == "2026-W48"
    assert echeances[0]["source"] == quetes.SOURCE_ADMIN
    assert echeances[0]["quete"]["id"] == "hebdo_vocal_20"
    assert quetes.selection_pour("hebdo", "2026-W48")["statut"] == "verrouillee"


def test_selection_mensuelle_reste_ouverte_le_dernier_jour_puis_se_verrouille():
    cible = quetes.periode_suivante("mensuel", MOIS_MIDI)
    assert cible["periode"] == "2026-12"
    assert cible["ouverture"] == datetime(2026, 11, 30, 0, 0, tzinfo=PARIS)
    assert cible["echeance"] == datetime(2026, 12, 1, 0, 0, tzinfo=PARIS)

    resultat = quetes.choisir(
        "mensuel", "mois_xp_500", choisie_par="Ada", maintenant=MOIS_MIDI
    )
    assert resultat["ok"] is True
    assert resultat["periode"] == "2026-12"

    # Tout le 30/11 est encore modifiable.
    resultat = quetes.choisir(
        "mensuel", "mois_daily_10", choisie_par="Ada", maintenant=MOIS_SOIR
    )
    assert resultat["ok"] is True
    assert resultat["periode"] == "2026-12"

    etat = quetes.etat_quetes("0", jour="2026-12-01")
    mensuel = _mensuel(etat)
    assert mensuel["quete"]["id"] == "mois_daily_10"
    assert mensuel["selection_source"] == quetes.SOURCE_ADMIN

    echeances = quetes.verrouiller_echeances(maintenant=MOIS_BASCULE)
    assert any(
        echeance["portee"] == "mensuel" and echeance["periode"] == "2026-12"
        for echeance in echeances
    )
    assert quetes.selection_pour("mensuel", "2026-12")["statut"] == "verrouillee"


def test_sans_choix_le_repli_rotation_est_explicite_et_fonctionne():
    etat = quetes.etat_quetes("0", jour="2026-11-23")
    hebdo = _hebdo(etat)
    assert hebdo["quete"]["id"] == "hebdo_xp_120"  # W48 % 3
    assert hebdo["selection_source"] == quetes.SOURCE_ROTATION
    embed = quetes.embed_panneau_public(etat)
    assert "Rotation automatique" in embed.footer.text

    # Le rappel crée une ligne de repli encore modifiable.
    rappels = quetes.preparer_rappels(maintenant=DIMANCHE_MIDI)
    assert len(rappels) == 1
    assert rappels[0]["periode"] == "2026-W48"
    assert rappels[0]["source"] == quetes.SOURCE_ROTATION
    assert rappels[0]["quete"]["id"] == "hebdo_xp_120"
    assert quetes.selection_pour("hebdo", "2026-W48")["statut"] == "en_attente"

    echeances = quetes.verrouiller_echeances(maintenant=BASCULE)
    assert len(echeances) == 1
    assert echeances[0]["periode"] == "2026-W48"
    assert echeances[0]["source"] == quetes.SOURCE_ROTATION
    assert echeances[0]["quete"]["id"] == "hebdo_xp_120"
    assert quetes.selection_pour("hebdo", "2026-W48")["statut"] == "verrouillee"


def test_choisir_refuse_une_quete_inconnue_ou_une_mauvaise_portee():
    inconnue = quetes.choisir("hebdo", "hebdo_inexistante", maintenant=DIMANCHE_MIDI)
    assert inconnue["ok"] is False
    mauvaise = quetes.choisir("hebdo", "mois_xp_500", maintenant=DIMANCHE_MIDI)
    assert mauvaise["ok"] is False


def test_message_interactif_publie_trois_boutons_et_supprime_les_anciens(monkeypatch):
    salon, _client, menu, _rappels, anciens = _publier_menu(monkeypatch)
    vieux_verrou, vieux_rappel, message_membre = anciens

    assert vieux_verrou.deleted is True
    assert vieux_rappel.deleted is True
    assert message_membre.deleted is False
    assert salon.send.await_count == 1

    kwargs = salon.send.await_args.kwargs
    assert kwargs["content"].startswith("<@&777>")
    assert "Quête hebdomadaire · Semaine 3" in kwargs["content"]
    assert "Cap vers l'orbite" in kwargs["content"]
    assert (
        "Sans choix avant l'échéance, la rotation automatique s'appliquera : "
        "**Cap vers l'orbite**."
    ) in kwargs["content"]
    assert kwargs["allowed_mentions"].roles[0].name == ROLE_ADMIN
    boutons = list(kwargs["view"].children)
    assert len(boutons) == 3
    assert [b.label for b in boutons] == [q["titre"] for q in quetes.QUETES_HEBDO]
    assert all(b.custom_id.startswith("quete:hebdo:") for b in boutons)
    assert menu.content.startswith("<@&777>")
    assert len(menu.view.children) == 3

    etat = db.charger_state(quetes_public.ETAT_SELECTION)["donnees_etat"]
    assert etat["hebdo"]["message_id"] == str(menu.id)
    assert etat["hebdo"]["periode"] == "2026-W48"
    ligne = db.get_connection().execute(
        "SELECT date_rappel FROM quetes_selections WHERE periode = '2026-W48'"
    ).fetchone()
    assert ligne[0] is not None


def test_nettoyage_ne_supprime_pas_le_message_de_l_autre_portee(monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_GUILD_ID", 999)
    monkeypatch.setattr(salons_staff, "identifiant_salon", lambda nom: 42)
    bot = SimpleNamespace(id=555)
    mensuel = _Message(
        200,
        content="**Quête mensuelle · Décembre 2026**\nChoisissez la quête.",
        author=bot,
    )
    vieux = _Message(
        201,
        embeds=[discord.Embed(title="🔒 Quêtes — sélection verrouillée")],
        author=bot,
    )
    salon = _Salon([mensuel, vieux], auteur=bot)
    client = _Client(salon)
    rappels = quetes.preparer_rappels(maintenant=DIMANCHE_MIDI)

    asyncio.run(
        quetes_public.annoncer_rappels(client, rappels, maintenant=DIMANCHE_MIDI)
    )

    assert mensuel.deleted is False
    assert vieux.deleted is True
    assert any("**Quête hebdomadaire ·" in m.content for m in salon.messages)


def test_message_interactif_edite_en_place_au_boot_suivant(monkeypatch):
    salon, client, menu, _rappels, _anciens = _publier_menu(monkeypatch)
    menu.edit.reset_mock()

    rappels = quetes.preparer_rappels(maintenant=DIMANCHE_MIDI)
    assert len(rappels) == 1  # le rappel reste vivant pendant toute la fenêtre
    second = asyncio.run(
        quetes_public.annoncer_rappels(client, rappels, maintenant=DIMANCHE_MIDI)
    )

    assert second["ok"] is True
    assert salon.send.await_count == 1
    menu.edit.assert_awaited_once()
    assert not menu.edit.await_args.kwargs["allowed_mentions"].roles
    assert len(menu.view.children) == 3
    etat = db.charger_state(quetes_public.ETAT_SELECTION)["donnees_etat"]
    assert etat["hebdo"]["message_id"] == str(menu.id)


def test_message_interactif_reflete_le_choix_admin(monkeypatch):
    quetes.choisir(
        "hebdo", "hebdo_xp_120", choisie_par="Ada", maintenant=DIMANCHE_MIDI
    )
    _salon, _client, menu, _rappels, _anciens = _publier_menu(monkeypatch)

    assert "✅ **Cap vers l'orbite** choisie par **Ada**." in menu.content
    assert (
        "Sans choix avant l'échéance, la rotation automatique s'appliquera : "
        "**Cap vers l'orbite**."
    ) in menu.content
    boutons = list(menu.view.children)
    choisi = next(b for b in boutons if b.custom_id.endswith("hebdo_xp_120"))
    assert choisi.style == discord.ButtonStyle.success
    assert all(
        b.style == discord.ButtonStyle.secondary
        for b in boutons
        if b is not choisi
    )


def test_verrouillage_edite_le_message_interactif_sans_reposter(monkeypatch):
    quetes.choisir(
        "hebdo", "hebdo_xp_120", choisie_par="Ada", maintenant=DIMANCHE_MIDI
    )
    salon, client, menu, _rappels, _anciens = _publier_menu(monkeypatch)
    menu.edit.reset_mock()

    echeances = quetes.verrouiller_echeances(maintenant=BASCULE)
    assert len(echeances) == 1
    resultat = asyncio.run(
        quetes_public.annoncer_echeances(client, echeances, maintenant=BASCULE)
    )

    assert resultat["ok"] is True
    assert resultat["annoncees"] == 1
    assert salon.send.await_count == 1  # seul le message interactif initial
    menu.edit.assert_awaited_once()
    kwargs = menu.edit.await_args.kwargs
    assert kwargs["view"] is None
    assert "Sélection verrouillée" in menu.content
    assert "Cap vers l'orbite" in menu.content
    assert "Ada" in menu.content
    assert not kwargs["allowed_mentions"].roles
    ligne = db.get_connection().execute(
        "SELECT date_annonce FROM quetes_selections WHERE periode = '2026-W48'"
    ).fetchone()
    assert ligne[0] is not None

    # Le second cycle ne doit ni renvoyer ni réannoncer.
    assert quetes.verrouiller_echeances(maintenant=BASCULE) == []
    second = asyncio.run(
        quetes_public.annoncer_echeances(client, [], maintenant=BASCULE)
    )
    assert second["annoncees"] == 0
    assert menu.edit.await_count == 1


def test_bouton_admin_choisit_la_quete_et_met_a_jour_le_message(monkeypatch):
    _salon, client, menu, _rappels, _anciens = _publier_menu(monkeypatch)
    monkeypatch.setattr(quetes_public, "_maintenant", lambda: DIMANCHE_MIDI)
    bouton = next(
        b for b in menu.view.children if b.quete_id == "hebdo_vocal_20"
    )
    interaction = _interaction_bouton(menu, client)
    menu.edit.reset_mock()

    asyncio.run(bouton.callback(interaction))

    choix = quetes.selection_pour("hebdo", "2026-W48")
    assert choix["quete"]["id"] == "hebdo_vocal_20"
    assert choix["choisie_par"] == "Ada"
    assert menu.edit.await_count == 1
    assert "choisie par **Ada**" in menu.content
    assert "Veille de nuit" in menu.content
    assert len(menu.view.children) == 3
    selectionne = next(
        b for b in menu.view.children if b.quete_id == "hebdo_vocal_20"
    )
    assert selectionne.style == discord.ButtonStyle.success
    interaction.followup.send.assert_awaited_once()
    assert "programmée" in interaction.followup.send.await_args.args[0]


def test_bouton_refuse_un_membre_sans_role_admin(monkeypatch):
    _salon, client, menu, _rappels, _anciens = _publier_menu(monkeypatch)
    monkeypatch.setattr(quetes_public, "_maintenant", lambda: DIMANCHE_MIDI)
    bouton = next(
        b for b in menu.view.children if b.quete_id == "hebdo_vocal_20"
    )
    interaction = _interaction_bouton(menu, client, admin=False)
    menu.edit.reset_mock()

    asyncio.run(bouton.callback(interaction))

    assert menu.edit.await_count == 0
    assert (
        quetes.selection_pour("hebdo", "2026-W48")["source"]
        == quetes.SOURCE_ROTATION
    )
    interaction.followup.send.assert_awaited_once()
    assert "réservée" in interaction.followup.send.await_args.args[0]


def test_bouton_d_un_ancien_message_est_ignore(monkeypatch):
    _salon, client, menu, _rappels, _anciens = _publier_menu(monkeypatch)
    monkeypatch.setattr(quetes_public, "_maintenant", lambda: DIMANCHE_MIDI)
    bouton = next(
        b for b in menu.view.children if b.quete_id == "hebdo_vocal_20"
    )
    ancien = _Message(123456, author=SimpleNamespace(id=555))
    interaction = _interaction_bouton(ancien, client)
    menu.edit.reset_mock()

    asyncio.run(bouton.callback(interaction))

    assert menu.edit.await_count == 0
    assert (
        quetes.selection_pour("hebdo", "2026-W48")["source"]
        == quetes.SOURCE_ROTATION
    )
    assert "plus active" in interaction.followup.send.await_args.args[0]


def test_vue_persistante_expose_les_six_boutons_au_routeur():
    vue = quetes_public.VueSelectionQuetes()
    items = list(vue.children)
    assert len(items) == 6
    attendus = {
        f"quete:{portee}:{quete['id']}"
        for portee, catalogue in (
            ("hebdo", quetes.QUETES_HEBDO),
            ("mensuel", quetes.QUETES_MENSUEL),
        )
        for quete in catalogue
    }
    assert {item.custom_id for item in items} == attendus

    vues = cmd.vues_persistantes()
    assert any(isinstance(v, quetes_public.VueSelectionQuetes) for v in vues)
    routage = cmd.composants_persistants(vues)
    assert all(item.custom_id in {cle[1] for cle in routage} for item in items)


def test_un_verrou_trop_precoce_est_repare_au_rappel():
    """La ligne verrouillée le 22/11 à 00:00 doit redevenir modifiable.

    C'est exactement l'état de production au moment du retour : le repli
    rotation de la semaine 3 avait été verrouillé et annoncé 24 h trop tôt.
    """
    conn = db.get_connection()
    conn.execute(
        """
        INSERT INTO quetes_selections
            (portee, periode, quete_id, source, statut, date_choix,
             date_echeance, date_verrouillage, date_annonce, environnement)
        VALUES ('hebdo', '2026-W48', 'hebdo_xp_120', 'rotation', 'verrouillee',
                '2026-11-22T00:00:00+01:00', '2026-11-22T00:00:00+01:00',
                '2026-11-22T00:00:05+01:00', '2026-11-22T00:00:06+01:00', 'prod')
        """
    )
    conn.commit()
    conn.close()

    rappels = quetes.preparer_rappels(maintenant=DIMANCHE_MIDI)
    assert len(rappels) == 1
    assert rappels[0]["periode"] == "2026-W48"

    ligne = db.get_connection().execute(
        """
        SELECT statut, date_verrouillage, date_annonce, date_echeance
        FROM quetes_selections WHERE periode = '2026-W48'
        """
    ).fetchone()
    assert ligne[0] == "en_attente"
    assert ligne[1] is None
    assert ligne[2] is None
    assert ligne[3] == "2026-11-22T23:00:00+00:00"


def test_commandes_staff_affichent_echeance_et_programment(monkeypatch):
    cmd.reinitialiser_throttle()
    etat_fixe = quetes.etat_staff(maintenant=BASCULE)
    monkeypatch.setattr(cmd.quetes, "etat_staff", lambda **kwargs: etat_fixe)
    interaction = _interaction()
    asyncio.run(cmd.cmd_quetes_staff_etat(interaction))
    embed = interaction.response.send_message.await_args.kwargs["embed"]
    texte = str(embed.to_dict())
    assert "sélection du staff" in embed.title
    assert "Échéance" in texte
    assert "Semaine" in texte
    assert "Novembre" in texte

    interaction2 = _interaction()
    monkeypatch.setattr(
        quetes,
        "choisir",
        lambda *args, **kwargs: {
            "ok": True,
            "periode": "2026-W49",
            "echeance": quetes.periode_suivante("hebdo", BASCULE)["echeance"],
            "quete": {"titre": "Cap vers l'orbite"},
        },
    )
    cmd.reinitialiser_throttle()
    asyncio.run(cmd.cmd_quetes_staff_choisir(interaction2, "hebdo", "hebdo_xp_120"))
    message = interaction2.response.send_message.await_args.args[0]
    assert "programmée" in message
    assert "30/11/2026" in message


def test_arbre_expose_les_sous_commandes_de_selection():
    client = discord.Client(intents=discord.Intents.none())
    arbre = cmd.construire_arbre(client)
    groupe = next(
        commande for commande in arbre.get_commands()
        if commande.name == "quetes_staff"
    )
    assert {"etat", "choisir_hebdo", "choisir_mensuel", "rafraichir"} <= {
        commande.name for commande in groupe.commands
    }


def test_commande_quetes_affiche_la_selection_admin(monkeypatch):
    etat = {
        "jour": "2026-11-16",
        "semaine": "2026-W47",
        "mois": "2026-11",
        "quetes": [
            {
                "portee": "hebdo",
                "periode": "2026-W47",
                "progression": 0,
                "objectif": 120,
                "complete": False,
                "recompensee": False,
                "selection_source": quetes.SOURCE_ADMIN,
                "choisie_par": "Ada",
                "quete": {
                    "id": "hebdo_xp_120",
                    "titre": "Cap vers l'orbite",
                    "description": "Gagne 120 XP cette semaine (hors quêtes).",
                    "objectif": 120,
                    "xp": 20,
                    "eclats": 10,
                    "metric": "xp",
                },
            },
            {
                "portee": "mensuel",
                "periode": "2026-11",
                "progression": 0,
                "objectif": 10,
                "complete": False,
                "recompensee": False,
                "selection_source": quetes.SOURCE_ROTATION,
                "choisie_par": None,
                "quete": {
                    "id": "mois_daily_10",
                    "titre": "Série cosmique",
                    "description": "Réclame ton daily 10 jours ce mois-ci.",
                    "objectif": 10,
                    "xp": 60,
                    "eclats": 30,
                    "metric": "daily",
                },
            },
        ],
    }
    interaction = _interaction()
    interaction.channel_id = 0
    monkeypatch.setattr(cmd, "_environnement_interaction", lambda interaction: "test")
    monkeypatch.setattr(cmd.quetes, "verifier_et_recompenser", lambda *a, **k: [])
    monkeypatch.setattr(cmd.quetes, "etat_quetes", lambda *a, **k: etat)
    monkeypatch.setattr(cmd, "_verifier_evenement_membre", AsyncMock(return_value=[]))
    cmd.reinitialiser_throttle()

    asyncio.run(cmd.cmd_quetes(interaction))

    embed = interaction.response.send_message.await_args.kwargs["embed"]
    champ = next(c for c in embed.fields if "Cap vers l'orbite" in c.name)
    assert "Sélection de l'équipe" in champ.value
