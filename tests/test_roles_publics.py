"""
Tests des rôles du serveur communautaire (05/11/2026).

Un rôle par salon + le rôle Alertes, créés par le bot (permission Gérer les
rôles). Aucun test réseau : `create_role` est mocké.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sentinelle.core import roles_publics as rp


def test_un_role_par_salon_plus_alertes():
    """9 rôles depuis le regroupement du 05/11 : les quatre catégories
    cosmos violent / exoplanètes / aurores / géocroiseurs partagent le
    rôle Détections."""
    assert len(rp.ROLES_SALONS) == 9
    assert "alertes" in rp.ROLES_SALONS
    assert "detections" in rp.ROLES_SALONS
    assert "transits" not in rp.ROLES_SALONS
    for ancienne in ("cosmos_violent", "exoplanetes", "aurores", "geocroiseurs"):
        assert ancienne not in rp.ROLES_SALONS


def test_noms_de_roles_uniques():
    noms = list(rp.TOUS_LES_ROLES)
    assert len(noms) == len(set(noms))


def test_role_admin_present_et_reserve_aux_logs():
    """Demande 05/11 : le propriétaire doit avoir un rôle Admin, celui qui
    donnera accès aux salons de logs. Il n'est pas un bouton d'abonnement."""
    assert rp.ROLE_ADMIN == "👑 Admin"
    assert rp.ROLE_ADMIN in rp.TOUS_LES_ROLES
    assert rp.ROLE_MEMBRE in rp.TOUS_LES_ROLES
    assert rp.ROLE_REGLES in rp.TOUS_LES_ROLES
    assert len(rp.TOUS_LES_ROLES) == (
        len(rp.ROLES_SALONS) + 3 + len(rp.ROLES_NIVEAUX)
    ) == 20
    assert rp.ROLE_ADMIN not in rp.ROLES_SALONS.values()
    assert rp.ROLE_MEMBRE not in rp.ROLES_SALONS.values()


def test_roles_de_niveau_couvrent_toutes_les_categories():
    """Chaque catégorie de `niveaux.TITRES_NIVEAUX` a son rôle automatique."""
    assert list(rp.ROLES_NIVEAUX) == [1, 5, 9, 13, 17, 21, 24, 27]
    assert rp.role_pour_niveau(1) == rp.ROLES_NIVEAUX[1] == "🌙 LUNES"
    assert rp.role_pour_niveau(4) == rp.ROLES_NIVEAUX[1]
    assert rp.role_pour_niveau(5) == rp.ROLES_NIVEAUX[5] == "☄️ COMÈTES"
    assert rp.role_pour_niveau(99) == rp.ROLES_NIVEAUX[27]
    for nom in rp.ROLES_NIVEAUX.values():
        assert nom in rp.TOUS_LES_ROLES
        assert nom not in rp.ROLES_SALONS.values()


def test_cree_les_roles_manquants():
    guilde = SimpleNamespace(roles=[], create_role=AsyncMock())

    attendus = len(rp.TOUS_LES_ROLES)
    assert asyncio.run(rp.creer_roles_publics(guilde)) == attendus
    assert guilde.create_role.await_count == attendus


def test_ne_recree_pas_un_role_existant():
    existant = SimpleNamespace(name=rp.ROLES_SALONS["eclipses"], mentionable=True)
    guilde = SimpleNamespace(roles=[existant], create_role=AsyncMock())

    attendus = len(rp.TOUS_LES_ROLES) - 1
    assert asyncio.run(rp.creer_roles_publics(guilde)) == attendus
    assert guilde.create_role.await_count == attendus


# ── Bouton « ✨ Tout » (demande 05/11) ────────────────────────────────

def _interaction(roles, possedes):
    """Faux Interaction discord.py : guild.roles + user.add/remove_roles."""
    user = SimpleNamespace(
        id=123,
        roles=list(possedes),
        add_roles=AsyncMock(),
        remove_roles=AsyncMock(),
        # Depuis le 07/11, « ✨ Tout » écrit les rôles en UN PATCH.
        edit=AsyncMock(),
        # Par défaut : non membre ; les tests du screening natif passent
        # explicitement à False.
        pending=True,
    )
    return SimpleNamespace(
        guild=SimpleNamespace(roles=list(roles)),
        user=user,
        response=SimpleNamespace(defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


def test_les_roles_sont_mentionnables_sauf_admin():
    """Un rôle NON mentionnable n'est jamais pingé par le webhook, même
    avec `allowed_mentions` (test réel du 05/11 : `mentions: []`)."""
    guilde = SimpleNamespace(roles=[], create_role=AsyncMock())

    asyncio.run(rp.creer_roles_publics(guilde))

    appels = {c.kwargs["name"]: c.kwargs for c in guilde.create_role.await_args_list}
    assert appels[rp.ROLES_SALONS["alertes"]]["mentionable"] is True
    assert appels[rp.ROLES_SALONS["detections"]]["mentionable"] is True
    assert appels[rp.ROLE_ADMIN]["mentionable"] is False
    assert appels[rp.ROLE_MEMBRE]["mentionable"] is False
    assert appels[rp.ROLE_REGLES]["mentionable"] is False
    for nom in rp.ROLES_NIVEAUX.values():
        assert appels[nom]["mentionable"] is False


def test_rend_mentionnable_un_role_existant():
    """Les rôles déjà créés (non mentionnables) sont corrigés au boot."""
    existant = SimpleNamespace(
        name=rp.ROLES_SALONS["alertes"],
        mentionable=False,
        edit=AsyncMock(),
    )
    guilde = SimpleNamespace(roles=[existant], create_role=AsyncMock())

    asyncio.run(rp.creer_roles_publics(guilde))

    existant.edit.assert_awaited_once()
    assert existant.edit.await_args.kwargs["mentionable"] is True
    assert guilde.create_role.await_count == len(rp.TOUS_LES_ROLES) - 1


def test_attribution_remplace_le_palier_sans_toucher_aux_abonnements():
    """Niveau 5 : le rôle LUNES disparaît, les autres rôles restent."""
    roles = [SimpleNamespace(name=n, id=i) for i, n in enumerate(rp.TOUS_LES_ROLES, 1)]
    role_lunes = next(r for r in roles if r.name == rp.ROLES_NIVEAUX[1])
    role_cometes = next(r for r in roles if r.name == rp.ROLES_NIVEAUX[5])
    role_membre = next(r for r in roles if r.name == rp.ROLE_MEMBRE)
    role_alerte = next(r for r in roles if r.name == rp.ROLES_SALONS["alertes"])
    membre = SimpleNamespace(
        id=42,
        roles=[role_membre, role_alerte, role_lunes],
        edit=AsyncMock(),
    )
    guilde = SimpleNamespace(roles=roles, default_role=None)

    nom, ok = asyncio.run(rp.attribuer_role_niveau(membre, guilde, 5))

    assert (nom, ok) == (rp.ROLES_NIVEAUX[5], True)
    cibles = membre.edit.await_args.kwargs["roles"]
    assert {r.name for r in cibles} == {
        rp.ROLE_MEMBRE, rp.ROLES_SALONS["alertes"], rp.ROLES_NIVEAUX[5],
    }
    assert role_cometes in cibles


def test_attribution_idempotente_si_le_role_est_deja_la():
    roles = [SimpleNamespace(name=n, id=i) for i, n in enumerate(rp.TOUS_LES_ROLES, 1)]
    role_lunes = next(r for r in roles if r.name == rp.ROLES_NIVEAUX[1])
    membre = SimpleNamespace(id=43, roles=[role_lunes], edit=AsyncMock())
    guilde = SimpleNamespace(roles=roles, default_role=None)

    nom, ok = asyncio.run(rp.attribuer_role_niveau(membre, guilde, 2))

    assert (nom, ok) == (rp.ROLES_NIVEAUX[1], True)
    membre.edit.assert_not_awaited()


def test_le_panneau_propose_le_bouton_tout():
    """Le panneau de #roles contient « ✨ Tout » et les 9 thèmes.

    L'acceptation des règles a son propre panneau dans #rules depuis le
    07/11 ; elle n'est donc pas un bouton de ce panneau.
    """
    panneau = rp.PanneauAbonnements()
    ids = [item.custom_id for item in panneau.children]

    assert len(ids) == 10
    assert ids[0] == rp.BOUTON_TOUT
    assert rp.BOUTON_REGLES not in ids
    assert set(ids) == {rp.BOUTON_TOUT} | {f"abo:{c}" for c in rp.ROLES_SALONS}


def test_bouton_tout_abonne_aux_neuf_roles_sans_admin():
    """Un clic ajoute TOUS les abonnements — et jamais le rôle Admin,
    qui n'est pas un abonnement (il donne accès aux logs)."""
    roles = [SimpleNamespace(name=n) for n in rp.TOUS_LES_ROLES]
    interaction = _interaction(roles, _membre(roles))

    asyncio.run(rp.BoutonTout().callback(interaction))

    # UN SEUL PATCH (07/11) : neuf requêtes rendaient le délai de
    # confirmation imprévisible (1 s ou 8 s selon le rate limit Discord).
    # Le PATCH porte la liste COMPLÈTE : les rôles déjà possédés (Membre,
    # Règles) sont réécrits tels quels, jamais retirés.
    interaction.user.edit.assert_awaited_once()
    cibles = interaction.user.edit.await_args.kwargs["roles"]
    noms = [r.name for r in cibles]
    assert len([n for n in noms if n in rp.ROLES_SALONS.values()]) == 9
    assert rp.ROLE_MEMBRE in noms      # déjà possédé : réécrit, jamais perdu
    assert rp.ROLE_ADMIN not in noms
    assert interaction.user.add_roles.await_count == 0
    interaction.response.defer.assert_awaited_once()
    interaction.followup.send.assert_awaited_once()


def test_permission_refusee_repond_au_lieu_de_laisser_expirer():
    """Bug réel du 05/11 : clic → « L'application n'a pas répondu à temps ».
    `add_roles` levait Forbidden AVANT l'ACK et l'interaction expirait.
    Désormais l'ACK part en premier, et le refus est expliqué."""
    roles = [SimpleNamespace(name=n) for n in rp.TOUS_LES_ROLES]
    interaction = _interaction(roles, _membre(roles))
    interaction.user.edit = AsyncMock(
        side_effect=rp.discord.Forbidden(
            SimpleNamespace(status=403, reason="Missing Permissions"),
            "nope",
        )
    )

    asyncio.run(rp.BoutonTout().callback(interaction))

    interaction.response.defer.assert_awaited_once()
    interaction.followup.send.assert_awaited_once()
    texte = interaction.followup.send.await_args.args[0]
    # Le membre n'a pas à connaître les permissions internes du bot :
    # il reçoit une réponse joueur, pas un diagnostic de rôle.
    assert "réessaie" in texte.lower()
    assert "permission" not in texte.lower()
    assert "gérer" not in texte.lower()


def test_bouton_tout_retire_tout_si_deja_abonne():
    """Deuxième clic = désabonnement global (comportement toggle des
    autres boutons), jamais une erreur."""
    roles = [SimpleNamespace(name=n) for n in rp.TOUS_LES_ROLES]
    possedes = [r for r in roles if r.name != rp.ROLE_ADMIN]
    interaction = _interaction(roles, possedes)

    asyncio.run(rp.BoutonTout().callback(interaction))

    # Le retrait global est aussi UN PATCH : les abonnements partent,
    # Membre/Règles restent, et les rôles de niveau ne sont JAMAIS touchés
    # par un bouton d'abonnement.
    interaction.user.edit.assert_awaited_once()
    cibles = interaction.user.edit.await_args.kwargs["roles"]
    assert {r.name for r in cibles} == (
        {rp.ROLE_MEMBRE, rp.ROLE_REGLES} | set(rp.ROLES_NIVEAUX.values())
    )
    assert interaction.user.remove_roles.await_count == 0
    assert interaction.user.add_roles.await_count == 0


def test_le_role_membre_est_cree_et_non_mentionnable():
    """Le rôle d'accès n'est pas un thème : il ouvre les salons et ne doit
    jamais pouvoir ping tout le serveur."""
    guilde = SimpleNamespace(roles=[], create_role=AsyncMock())

    asyncio.run(rp.creer_roles_publics(guilde))

    appels = {c.kwargs["name"]: c.kwargs for c in guilde.create_role.await_args_list}
    assert rp.ROLE_MEMBRE in appels
    assert appels[rp.ROLE_MEMBRE]["mentionable"] is False


def test_abonnement_ne_touche_pas_au_role_membre():
    """Arbitrage du 06/11 : `✅ Membre` ne dépend QUE de l'acceptation des
    règles. Un thème ne l'ajoute jamais, même règles acceptées."""
    roles = [SimpleNamespace(name=n) for n in rp.TOUS_LES_ROLES]
    accepte = [r for r in roles if r.name in (rp.ROLE_REGLES, rp.ROLE_MEMBRE)]
    interaction = _interaction(roles, accepte)

    asyncio.run(
        rp.BoutonAbonnement("alertes", rp.ROLES_SALONS["alertes"]).callback(interaction)
    )

    ajoutes = [
        r for call in interaction.user.add_roles.await_args_list for r in call.args
    ]
    assert [r.name for r in ajoutes] == [rp.ROLES_SALONS["alertes"]]


def test_retirer_son_dernier_theme_garde_l_acces():
    """Arbitrage du 06/11 : l'accès est la contrepartie de l'acceptation des
    règles, pas d'un abonnement. Se désabonner ne referme donc plus rien —
    sinon un membre qui coupe les pings se retrouverait dehors."""
    roles = [SimpleNamespace(name=n) for n in rp.TOUS_LES_ROLES]
    possedes = [
        r for r in roles
        if r.name in (rp.ROLES_SALONS["alertes"], rp.ROLE_MEMBRE)
    ]
    interaction = _interaction(roles, possedes)

    asyncio.run(
        rp.BoutonAbonnement("alertes", rp.ROLES_SALONS["alertes"]).callback(interaction)
    )

    retires = [
        r for call in interaction.user.remove_roles.await_args_list for r in call.args
    ]
    assert [r.name for r in retires] == [rp.ROLES_SALONS["alertes"]]


def test_abonnement_seul_n_ouvre_pas_les_salons():
    """05/11/2026 : l'écran natif « Les membres doivent accepter les règles »
    a disparu du client Discord (capture de la page Protection contre les MP
    et les spams). L'acceptation passe par le panneau : choisir un thème ne
    doit donc JAMAIS accorder `✅ Membre`. Depuis le 07/11, un non-membre ne
    peut même plus cliquer un thème (cf. tests du refus)."""
    roles = [SimpleNamespace(name=n) for n in rp.TOUS_LES_ROLES]
    interaction = _interaction(roles, _membre(roles))

    asyncio.run(
        rp.BoutonAbonnement("alertes", rp.ROLES_SALONS["alertes"]).callback(interaction)
    )

    ajoutes = [
        r for call in interaction.user.add_roles.await_args_list for r in call.args
    ]
    assert any(r.name == rp.ROLES_SALONS["alertes"] for r in ajoutes)
    assert not any(r.name == rp.ROLE_MEMBRE for r in ajoutes)


def test_bouton_regles_accepte_et_ouvre_les_salons_si_theme_choisi():
    """L'acceptation donne `✅ Membre` (donc tous les salons), que la
    personne ait déjà un thème ou non."""
    roles = [SimpleNamespace(name=n) for n in rp.TOUS_LES_ROLES]
    theme = [r for r in roles if r.name == rp.ROLES_SALONS["alertes"]]
    interaction = _interaction(roles, theme)

    asyncio.run(rp.BoutonRegles().callback(interaction))

    ajoutes = [
        r for call in interaction.user.add_roles.await_args_list for r in call.args
    ]
    assert any(r.name == rp.ROLE_REGLES for r in ajoutes)
    assert any(r.name == rp.ROLE_MEMBRE for r in ajoutes)
    interaction.response.defer.assert_awaited_once()
    interaction.followup.send.assert_awaited_once()


def test_bouton_regles_donne_membre_meme_sans_theme():
    """Arbitrage du 06/11 : « membre = qui a coché les règles ». Accepter
    seul doit donc ouvrir les salons, sans passer par un thème."""
    roles = [SimpleNamespace(name=n) for n in rp.TOUS_LES_ROLES]
    interaction = _interaction(roles, [])

    asyncio.run(rp.BoutonRegles().callback(interaction))

    ajoutes = [
        r for call in interaction.user.add_roles.await_args_list for r in call.args
    ]
    assert [r.name for r in ajoutes] == [rp.ROLE_REGLES, rp.ROLE_MEMBRE]


def test_panneau_ancien_est_republie_avec_le_bouton(monkeypatch):
    """Bug réel du 05/11 : un panneau déjà posté garde ses anciens boutons
    (Discord ne met pas à jour les composants). `installer` doit supprimer
    le panneau v1 et en reposter un v2 pour que « ✨ Tout » apparaisse."""
    monkeypatch.setattr(rp.config, "PUBLIC_GUILD_ID", 42, raising=False)
    monkeypatch.setattr(rp.config, "SALON_ABONNEMENTS", 7, raising=False)
    # Isole ce test du panneau de #rules : le state factice est le même pour
    # tous les modules, et l'installateur de règles le supprimerait aussi.
    monkeypatch.setattr(rp.config, "SALON_REGLES", 0, raising=False)
    monkeypatch.setattr(rp.db, "charger_state", lambda *a, **k: {
        "donnees_etat": {"message_id": "123", "version": 1},
    })
    sauvegardes = []
    monkeypatch.setattr(rp.db, "sauvegarder_state", lambda **k: sauvegardes.append(k))

    ancien = SimpleNamespace(delete=AsyncMock())
    salon = SimpleNamespace(
        id=7,
        name="rôles",
        send=AsyncMock(return_value=SimpleNamespace(id=999)),
        get_partial_message=lambda i: ancien,
    )
    guilde = SimpleNamespace(
        roles=[],
        create_role=AsyncMock(),
        get_channel=lambda i: salon,
    )
    client = SimpleNamespace(get_guild=lambda i: guilde)

    asyncio.run(rp.installer(client))

    ancien.delete.assert_awaited_once()
    salon.send.assert_awaited_once()
    assert sauvegardes[0]["donnees_etat"]["version"] == rp.VERSION_PANNEAU


def test_mention_role_utilise_l_id_memorise(monkeypatch):
    """Sans `<@&id>`, un message public ne ping PERSONNE : le nom du rôle
    ne suffit pas. L'ID vient du state `roles_publics`, rempli au boot."""
    monkeypatch.setattr(rp.db, "charger_state", lambda *a, **k: {
        "donnees_etat": {rp.ROLES_SALONS["alertes"]: "123456"},
    })

    assert rp.mention_role("alertes") == "<@&123456>"
    assert rp.mention_role("inconnu") is None


def test_changement_de_salon_republie_et_supprime_l_ancien(monkeypatch):
    """Migration #alertes → #rôles (05/11) : le panneau doit être reposté
    dans le nouveau salon ET l'ancien supprimé DANS #alertes. Sans ça deux
    panneaux coexistent, avec des boutons qui divergent."""
    monkeypatch.setattr(rp.config, "PUBLIC_GUILD_ID", 42, raising=False)
    monkeypatch.setattr(rp.config, "SALON_ABONNEMENTS", 8, raising=False)
    monkeypatch.setattr(rp.db, "charger_state", lambda *a, **k: {
        "donnees_etat": {
            "message_id": "123",
            "salon_id": "7",
            "version": rp.VERSION_PANNEAU,
        },
    })
    sauvegardes = []
    monkeypatch.setattr(rp.db, "sauvegarder_state", lambda **k: sauvegardes.append(k))

    ancien_message = SimpleNamespace(delete=AsyncMock())
    ancien_salon = SimpleNamespace(
        id=7,
        name="alertes",
        get_partial_message=lambda i: ancien_message,
    )
    nouveau_message = SimpleNamespace(delete=AsyncMock())
    nouveau_salon = SimpleNamespace(
        id=8,
        name="roles",
        send=AsyncMock(return_value=SimpleNamespace(id=999)),
        get_partial_message=lambda i: nouveau_message,
    )
    guilde = SimpleNamespace(
        roles=[],
        create_role=AsyncMock(),
        get_channel=lambda i: {7: ancien_salon, 8: nouveau_salon}.get(i),
    )
    client = SimpleNamespace(get_guild=lambda i: guilde)

    asyncio.run(rp.installer(client))

    ancien_message.delete.assert_awaited_once()
    nouveau_message.delete.assert_not_awaited()
    nouveau_salon.send.assert_awaited_once()
    assert sauvegardes[0]["donnees_etat"]["salon_id"] == "8"


# ── Acceptation déplacée dans #rules (07/11) ─────────────────────────────

def _membre(roles):
    return [r for r in roles if r.name == rp.ROLE_MEMBRE]


def test_un_arrivant_ne_peut_pas_prendre_un_theme():
    """Demande du 07/11 : un non-membre ne clique pas les boutons de #roles.
    Aucun rôle ajouté, et la réponse éphémère renvoie vers #rules."""
    roles = [SimpleNamespace(name=n) for n in rp.TOUS_LES_ROLES]
    interaction = _interaction(roles, [])

    asyncio.run(
        rp.BoutonAbonnement("alertes", rp.ROLES_SALONS["alertes"]).callback(interaction)
    )

    assert interaction.user.add_roles.await_count == 0
    assert interaction.user.remove_roles.await_count == 0
    interaction.response.defer.assert_awaited_once()
    assert "#rules" in interaction.followup.send.await_args.args[0]


def test_un_arrivant_ne_peut_pas_tout_prendre():
    """Même refus pour « ✨ Tout » : la porte reste l'acceptation des règles."""
    roles = [SimpleNamespace(name=n) for n in rp.TOUS_LES_ROLES]
    interaction = _interaction(roles, [])

    asyncio.run(rp.BoutonTout().callback(interaction))

    assert interaction.user.add_roles.await_count == 0
    assert "#rules" in interaction.followup.send.await_args.args[0]


def test_le_panneau_des_regles_ne_porte_que_l_acceptation():
    """Le panneau de #rules est dédié : un seul bouton, celui d'entrée."""
    assert [item.custom_id for item in rp.PanneauRegles().children] == [rp.BOUTON_REGLES]


def test_le_panneau_des_regles_est_publie_dans_le_salon_des_regles(monkeypatch):
    """Demande du 07/11 : le bouton d'acceptation vit dans #rules."""
    monkeypatch.setattr(rp.config, "PUBLIC_GUILD_ID", 42, raising=False)
    monkeypatch.setattr(rp.config, "SALON_REGLES", 11, raising=False)
    monkeypatch.setattr(rp.db, "charger_state", lambda *a, **k: {})
    sauvegardes = []
    monkeypatch.setattr(rp.db, "sauvegarder_state", lambda **k: sauvegardes.append(k))

    salon = SimpleNamespace(
        id=11, name="rules", send=AsyncMock(return_value=SimpleNamespace(id=555))
    )
    guilde = SimpleNamespace(
        roles=[], create_role=AsyncMock(), get_channel=lambda i: salon
    )
    client = SimpleNamespace(get_guild=lambda i: guilde)

    asyncio.run(rp.installer_panneau_regles(client))

    salon.send.assert_awaited_once()
    assert sauvegardes[0]["module"] == rp.ETAT_PANNEAU_REGLES
    assert sauvegardes[0]["donnees_etat"]["message_id"] == "555"


def test_le_registre_de_la_gateway_garde_les_panneaux_roles_et_regles():
    """15/11/2026 : les panneaux de #roles et #rules ont été restaurés.
    Tous leurs boutons doivent être routés, sinon les messages restaurés
    afficheraient des boutons morts."""
    from sentinelle.core import boutique, quiz, quetes
    from sentinelle.core.commandes import composants_persistants, vues_persistantes

    ids = {custom for _, custom in composants_persistants(vues_persistantes())}
    attendus = {
        "ticket:ouvrir", "ticket:fermer", rp.BOUTON_REGLES, rp.BOUTON_TOUT,
        *(f"abo:{categorie}" for categorie in rp.ROLES_SALONS),
        *(f"quiz:{index}:{choix}" for index in range(1, 4) for choix in range(4)),
        *(f"boutique:{article['id']}" for article in boutique.ARTICLES),
        "saison:moi", "saison:classement",
        "saison_choisir:candidat_1",
        "saison_choisir:candidat_2",
        "saison_choisir:candidat_3",
        "evenement:moi", "evenement:regles",
        *(
            f"quete:{portee}:{quete['id']}"
            for portee, catalogue in (
                ("hebdo", quetes.QUETES_HEBDO),
                ("mensuel", quetes.QUETES_MENSUEL),
            )
            for quete in catalogue
        ),
    }
    assert ids == attendus
    assert len(ids) == 42


def test_est_membre_accepte_le_screening_natif():
    """Depuis l'accueil natif, un membre validé par Discord n'a pas
    forcément `✅ Membre` : `pending=False` est une trace valide. Un membre
    encore en attente de screening reste refusé."""
    role = SimpleNamespace(name=rp.ROLE_MEMBRE)
    interaction = SimpleNamespace(
        guild=SimpleNamespace(roles=[role]),
        user=SimpleNamespace(roles=[], pending=False),
    )
    assert rp._est_membre(interaction) is True

    interaction.user.pending = True
    assert rp._est_membre(interaction) is False


def test_synchroniser_membres_acceptes_donne_le_role_aux_valides():
    """Le screening natif valide sans attribuer `✅ Membre` : la synchro
    doit rattraper les membres validés, sans toucher aux membres en attente
    ni aux bots. Le 17/11/2026, 6 membres validés sur 10 n'avaient pas le
    rôle, donc les nouveaux salons réservés leur seraient restés cachés."""
    role = SimpleNamespace(name=rp.ROLE_MEMBRE)
    guilde = SimpleNamespace(roles=[role], members=[])
    valide = SimpleNamespace(
        id=1, bot=False, pending=False, roles=[], guild=guilde,
        add_roles=AsyncMock(),
    )
    deja = SimpleNamespace(
        id=2, bot=False, pending=False, roles=[role], guild=guilde,
        add_roles=AsyncMock(),
    )
    en_attente = SimpleNamespace(
        id=3, bot=False, pending=True, roles=[], guild=guilde,
        add_roles=AsyncMock(),
    )
    bot = SimpleNamespace(
        id=4, bot=True, pending=False, roles=[], guild=guilde,
        add_roles=AsyncMock(),
    )
    guilde.members = [valide, deja, en_attente, bot]

    ajoutes = asyncio.run(rp.synchroniser_membres_acceptes(guilde))

    assert ajoutes == 1
    valide.add_roles.assert_awaited_once_with(
        role, reason="Sentinelle Spatiale — accès après acceptation des règles"
    )
    deja.add_roles.assert_not_awaited()
    en_attente.add_roles.assert_not_awaited()
    bot.add_roles.assert_not_awaited()


def test_installer_natif_ne_publie_aucun_panneau(monkeypatch):
    """Le runtime ne doit plus reposter les anciens panneaux : Discord gère
    le screening et l'onboarding (bascule du 15/11/2026)."""
    monkeypatch.setattr(rp.config, "PUBLIC_GUILD_ID", 42, raising=False)
    monkeypatch.setattr(rp, "creer_roles_publics", AsyncMock())
    monkeypatch.setattr(rp, "_memoriser_roles", lambda guilde: None)
    salon = SimpleNamespace(send=AsyncMock())
    guilde = SimpleNamespace(get_channel=lambda i: salon)
    client = SimpleNamespace(get_guild=lambda i: guilde)

    asyncio.run(rp.installer_natif(client))

    rp.creer_roles_publics.assert_awaited_once_with(guilde, inclure_provisoires=False)
    salon.send.assert_not_awaited()


def test_les_roles_provisoires_ne_sont_plus_crees_en_mode_natif():
    """Un nouveau serveur ne doit plus recevoir `✅ Membre` ni
    `📜 Règles acceptées` ; les rôles historiques déjà présents restent."""
    guilde = SimpleNamespace(roles=[], create_role=AsyncMock())

    asyncio.run(rp.creer_roles_publics(guilde, inclure_provisoires=False))

    noms = {appel.kwargs["name"] for appel in guilde.create_role.await_args_list}
    assert rp.ROLE_MEMBRE not in noms
    assert rp.ROLE_REGLES not in noms
    assert rp.ROLE_ADMIN in noms
