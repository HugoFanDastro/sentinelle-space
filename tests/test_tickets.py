"""
Tests des tickets de suggestions (07/11/2026).

Aucun réseau : le serveur, les salons et l'interaction sont des faux objets
dont les appels sont inspectés. Ce qui est vérifié ici, c'est la RÈGLE
d'accès — un ticket n'est visible que de son auteur, de `👑 Admin` et du
bot — pas le rendu Discord.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sentinelle.core import tickets as tk


class _Cle(SimpleNamespace):
    """Objet hachable : `PermissionOverwrite` est indexé par membre/rôle.

    Les vrais objets discord sont hachables, `SimpleNamespace` ne l'est pas
    (il définit `__eq__`, donc `__hash__` passe à None). On rétablit le
    hachage par identité — les tests indexent avec le MÊME objet.
    """

    __hash__ = object.__hash__


def _salon(nom="suggestions", topic="", cid=5, category=None, category_id=None):
    return SimpleNamespace(
        id=cid,
        name=nom,
        topic=topic,
        mention=f"<#{cid}>",
        category=category,
        category_id=category_id,
        edit=AsyncMock(),
        set_permissions=AsyncMock(),
        send=AsyncMock(),
        delete=AsyncMock(),
    )


def _guilde(salon_src, salon_cree=None):
    guilde = SimpleNamespace(
        default_role=_Cle(id=1, name="@everyone"),
        me=_Cle(id=2, name="SentinelleSpatiale"),
        roles=[
            _Cle(id=3, name=tk.ROLE_ADMIN, mention="<@&3>"),
            _Cle(id=4, name=tk.ROLE_MEMBRE, mention="<@&4>"),
        ],
        text_channels=[],
        categories=[],
        create_text_channel=AsyncMock(return_value=salon_cree or _salon("ticket-hugo")),
        create_category=AsyncMock(return_value=_Cle(id=9, name="🎫 Tickets")),
    )
    guilde.get_channel = lambda identifiant: salon_src
    guilde.get_member = lambda identifiant: SimpleNamespace(
        id=identifiant, mention=f"<@{identifiant}>"
    )
    return guilde


def _utilisateur(admin=False):
    return _Cle(
        id=42,
        name="hugo",
        display_name="Hugo",
        mention="<@42>",
        roles=[_Cle(id=3, name=tk.ROLE_ADMIN)] if admin else [],
        guild_permissions=SimpleNamespace(manage_channels=admin),
    )


def _interaction(guilde, user=None, channel=None):
    return SimpleNamespace(
        guild=guilde,
        user=user or _utilisateur(),
        channel=channel,
        response=SimpleNamespace(defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


def test_nom_de_salon_sur_et_borne():
    """Un pseudo Discord peut contenir espaces, emojis et 32 caractères."""
    assert tk.nom_salon("Mon Pseudo !") == "ticket-mon-pseudo"
    assert tk.nom_salon("") == "ticket-membre"
    long = tk.nom_salon("a" * 200)
    assert long.startswith(tk.PREFIXE)
    assert len(long) <= 90


def test_ouverture_cree_un_salon_prive_pour_auteur_admin_et_bot(monkeypatch):
    """Le cœur de la demande : chaque requête = un ticket privé."""
    monkeypatch.setattr(tk.config, "SALON_SUGGESTIONS", 5, raising=False)
    source = _salon()
    guilde = _guilde(source)
    interaction = _interaction(guilde)

    asyncio.run(tk.ouvrir_ticket(interaction))

    guilde.create_text_channel.assert_awaited_once()
    options = guilde.create_text_channel.await_args.kwargs
    assert options["name"] == "ticket-hugo"
    assert options["topic"] == "ticket:42"
    # Catégorie DÉDIÉE, pas celle de #suggestions : celle-ci accorde « Voir »
    # à ✅ Membre, donc tous les membres auraient lu le ticket.
    assert options["category"] is guilde.create_category.return_value

    surcharges = options["overwrites"]
    assert surcharges[guilde.default_role].view_channel is False
    membre = next(r for r in guilde.roles if r.name == tk.ROLE_MEMBRE)
    assert surcharges[membre].view_channel is False
    auteur = surcharges[interaction.user]
    assert auteur.view_channel is True
    assert auteur.send_messages is True
    admin = surcharges[guilde.roles[0]]
    assert admin.view_channel is True
    assert admin.send_messages is True

    # Le salon est visible des admins, mais sans mention ils ne reçoivent
    # aucune notification Discord : le message d'ouverture doit les pinger.
    texte_bienvenue = guilde.create_text_channel.return_value.send.await_args.kwargs["content"]
    assert guilde.roles[0].mention in texte_bienvenue

    texte = interaction.followup.send.await_args.args[0]
    assert "<#5>" in texte


def test_la_categorie_des_tickets_n_est_creee_qu_une_fois(monkeypatch):
    """Une catégorie par ticket encombrerait la liste des salons."""
    monkeypatch.setattr(tk.config, "SALON_SUGGESTIONS", 5, raising=False)
    source = _salon()
    guilde = _guilde(source)
    deja = _Cle(id=9, name=tk.NOM_CATEGORIE)
    guilde.categories = [deja]

    asyncio.run(tk.ouvrir_ticket(_interaction(guilde)))

    guilde.create_category.assert_not_awaited()
    assert guilde.create_text_channel.await_args.kwargs["category"] is deja


def test_un_seul_ticket_ouvert_par_personne(monkeypatch):
    """Trois clics ne doivent pas créer trois salons : la limite Discord
    est de 500 salons, et l'auteur ne saurait plus où écrire."""
    monkeypatch.setattr(tk.config, "SALON_SUGGESTIONS", 5, raising=False)
    source = _salon()
    guilde = _guilde(source)
    guilde.text_channels = [_salon("ticket-hugo", topic="ticket:42", cid=77)]
    interaction = _interaction(guilde)

    asyncio.run(tk.ouvrir_ticket(interaction))

    guilde.create_text_channel.assert_not_awaited()
    assert "<#77>" in interaction.followup.send.await_args.args[0]


def test_un_ticket_ferme_permet_d_en_ouvrir_un_neuf(monkeypatch):
    """Sinon un membre dont le ticket a été clos ne pourrait plus jamais
    en rouvrir un : le salon `ferme-…` ne compte pas comme actif."""
    monkeypatch.setattr(tk.config, "SALON_SUGGESTIONS", 5, raising=False)
    source = _salon()
    guilde = _guilde(source)
    guilde.text_channels = [_salon("ferme-ticket-hugo", topic="ticket:42", cid=77)]
    interaction = _interaction(guilde)

    asyncio.run(tk.ouvrir_ticket(interaction))

    guilde.create_text_channel.assert_awaited_once()


def test_fermeture_refusee_pour_un_membre_ordinaire():
    """« Les admins peuvent traiter » : un membre ne doit pas pouvoir
    clôturer le ticket de quelqu'un d'autre en cliquant le bouton."""
    salon = _salon("ticket-hugo", topic="ticket:42")
    interaction = _interaction(_guilde(_salon()), channel=salon)

    asyncio.run(tk.fermer_ticket(interaction))

    salon.edit.assert_not_awaited()
    texte = interaction.followup.send.await_args.args[0].lower()
    assert "équipe" in texte
    assert "admin" not in texte


def test_fermeture_par_admin_supprime_le_salon_et_la_categorie():
    """Décision du 07/11 : la clôture nettoie, elle n'archive plus.

    Le salon disparaît, et `🎫 Tickets` avec lui dès qu'il ne reste
    aucun autre ticket — sinon la catégorie vide traînerait à vie.
    """
    categorie = _Cle(id=9, name=tk.NOM_CATEGORIE, delete=AsyncMock())
    salon = _salon("ticket-hugo", topic="ticket:42", category=categorie, category_id=9)
    guilde = _guilde(_salon())
    guilde.text_channels = [salon]
    interaction = _interaction(guilde, user=_utilisateur(admin=True), channel=salon)

    asyncio.run(tk.fermer_ticket(interaction))

    salon.delete.assert_awaited_once()
    # La réponse éphémère part AVANT la suppression : après, il n'y a
    # plus de contexte de salon pour répondre.
    interaction.followup.send.assert_awaited()
    categorie.delete.assert_awaited_once()


def test_la_categorie_survit_s_il_reste_un_ticket_ouvert():
    """Supprimer la catégorie emporterait les autres tickets en cours."""
    categorie = _Cle(id=9, name=tk.NOM_CATEGORIE, delete=AsyncMock())
    salon = _salon("ticket-hugo", topic="ticket:42", category=categorie, category_id=9)
    autre = _salon("ticket-lea", topic="ticket:43", cid=10, category_id=9)
    guilde = _guilde(_salon())
    guilde.text_channels = [salon, autre]
    interaction = _interaction(guilde, user=_utilisateur(admin=True), channel=salon)

    asyncio.run(tk.fermer_ticket(interaction))

    salon.delete.assert_awaited_once()
    categorie.delete.assert_not_awaited()


def test_une_categorie_etrangere_n_est_jamais_supprimee():
    """Supprimer `suggestions/retours` emporterait ses salons et leur
    visibilité : on ne touche qu'à la catégorie que le bot a créée."""
    categorie = _Cle(id=7, name="suggestions/retours", delete=AsyncMock())
    salon = _salon("ticket-hugo", topic="ticket:42", category=categorie, category_id=7)
    guilde = _guilde(_salon())
    guilde.text_channels = [salon]
    interaction = _interaction(guilde, user=_utilisateur(admin=True), channel=salon)

    asyncio.run(tk.fermer_ticket(interaction))

    salon.delete.assert_awaited_once()
    categorie.delete.assert_not_awaited()


def test_le_panneau_porte_un_seul_bouton_persistant():
    """Sans `add_view` côté gateway, le bouton cesse de répondre après un
    redémarrage — donc à chaque déploiement."""
    panneau = tk.PanneauTickets()
    assert panneau.timeout is None
    assert [item.custom_id for item in panneau.children] == [tk.BOUTON_OUVRIR]

    ticket = tk.VueTicket()
    assert ticket.timeout is None
    assert [item.custom_id for item in ticket.children] == [tk.BOUTON_FERMER]
