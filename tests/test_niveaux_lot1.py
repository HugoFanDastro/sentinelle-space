"""Lot 1 du système de progression (15/11/2026).

Ces tests verrouillent les trois propriétés qui ne doivent jamais régresser :
  - le plafond quotidien est calculé depuis le JOURNAL, donc il survit à un
    redémarrage (un compteur mémoire offrirait 200 XP de plus à chaque deploy) ;
  - une référence (message, interaction) ne crédite qu'une fois ;
  - les essais dans #tests ne touchent jamais les totaux de production.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sentinelle.core import guide_niveaux
from sentinelle.core import niveaux
from sentinelle.core import niveaux_activite as activite
from sentinelle.core import roles_publics as rp
from sentinelle.core import salons_staff
from sentinelle.core.config import config


def test_plafond_progressif_et_persistant():
    premier = niveaux.ajouter_xp("u1", "Ada", 150, source="message")
    assert premier["gagne"] == 150
    assert premier["xp_jour_plafonne"] == 150

    # 150 → 200 : moitié du gain.
    second = niveaux.ajouter_xp("u1", "Ada", 100, source="message")
    assert second["gagne"] == 50
    assert second["xp"] == 200
    assert second["plafonne"] is True

    # Au-delà de 200 : plus rien, mais la tentative reste journalisée.
    troisieme = niveaux.ajouter_xp("u1", "Ada", 5, source="message")
    assert troisieme["gagne"] == 0
    assert troisieme["plafond_atteint"] is True

    # Nouvelle connexion = redémarrage simulé : le plafond tient toujours.
    stats = niveaux.stats_membre("u1")
    assert stats["xp"] == 200
    assert stats["xp_jour_plafonne"] == 200


def test_reference_idempotente_meme_si_evenement_rejoue():
    premier = niveaux.ajouter_xp(
        "u2", "Ada", 5, source="interaction", reference="interaction:42"
    )
    assert premier["gagne"] == 5

    rejoue = niveaux.ajouter_xp(
        "u2", "Ada", 5, source="interaction", reference="interaction:42"
    )
    assert rejoue["gagne"] == 0
    assert rejoue["doublon"] is True
    assert niveaux.stats_membre("u2")["xp"] == 5


def test_environnement_test_isole_et_reset(monkeypatch):
    monkeypatch.setattr(config, "SALON_TESTS", 777)
    salons_staff.reinitialiser_cache()

    niveaux.ajouter_xp("u3", "Ada", 10, source="message")
    niveaux.ajouter_xp(
        "u3", "Ada", 20, source="test_message", environnement="test"
    )
    assert niveaux.stats_membre("u3")["xp"] == 10
    assert niveaux.stats_membre("u3", environnement="test")["xp"] == 20
    assert niveaux.stats_membre("u3", environnement="test")["eclats"] == 0
    assert [m["user_id"] for m in niveaux.classement()] == ["u3"]

    supprimees = niveaux.reinitialiser_environnement_test()

    assert supprimees == 1
    assert niveaux.stats_membre("u3", environnement="test")["xp"] == 0
    assert niveaux.stats_membre("u3")["xp"] == 10


def test_niveau_30_est_un_plafond_lisible():
    infos = niveaux.progression(niveaux.xp_pour_niveau(30))

    assert infos["niveau"] == 30
    assert infos["niveau_max"] is True
    assert infos["pourcentage"] == 100
    assert infos["titre"] == "Univers observable"


def test_trente_grades_objets_et_huit_roles_categories():
    assert len(niveaux.TITRES_NIVEAUX) == 30
    assert len({titre for _, titre, _ in niveaux.TITRES_NIVEAUX}) == 30
    assert len(rp.ROLES_NIVEAUX) == 8
    assert list(rp.ROLES_NIVEAUX) == list(niveaux.SEUILS_ROLES)
    assert all("Sentinelle" not in nom for nom in rp.ROLES_NIVEAUX.values())
    assert rp.ROLES_NIVEAUX[1] == "🌙 LUNES"
    assert rp.ROLES_NIVEAUX[5] == "☄️ COMÈTES"
    assert rp.ROLES_NIVEAUX[27] == "🌐 STRUCTURES COSMIQUES"
    assert rp.role_pour_niveau(2) == "🌙 LUNES"
    assert rp.role_pour_niveau(12) == "🪐 PLANÈTES"
    assert rp.role_pour_niveau(30) == "🌐 STRUCTURES COSMIQUES"


def test_renommage_conserve_l_id_et_les_attributions():
    ancien = SimpleNamespace(
        id=77,
        name="🏅 Niv. 2 · Observateur",
        edit=AsyncMock(),
    )
    guilde = SimpleNamespace(roles=[ancien])

    renommes = asyncio.run(rp.renommer_roles_niveaux(guilde))

    assert renommes == 1
    ancien.edit.assert_awaited_once()
    # Ancien palier 2 = deuxième rôle historique → COMÈTES.
    assert ancien.edit.await_args.kwargs["name"] == rp.ROLES_NIVEAUX[5]
    assert ancien.edit.await_args.kwargs["colour"] == rp.discord.Colour(
        rp.COULEURS_NIVEAUX[5]
    )


def test_migration_des_huit_anciens_roles_vers_les_categories():
    anciens = [
        SimpleNamespace(id=100 + index, name=nom, edit=AsyncMock())
        for index, nom in enumerate(rp.ANCIENS_ROLES_NIVEAUX)
    ]
    guilde = SimpleNamespace(roles=anciens)

    renommes = asyncio.run(rp.renommer_roles_niveaux(guilde))

    assert renommes == 8
    assert [role.edit.await_args.kwargs["name"] for role in anciens] == list(
        rp.ROLES_NIVEAUX.values()
    )
    assert all(
        role.edit.await_args.kwargs["colour"] is not None for role in anciens
    )


def test_salons_admin_et_tests_prives(monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_GUILD_ID", 999)
    monkeypatch.setattr(config, "SALON_ADMIN", 0)
    monkeypatch.setattr(config, "SALON_TESTS", 0)
    salons_staff.reinitialiser_cache()
    class _FauxRole(SimpleNamespace):
        # Les vrais rôles Discord sont hashables ; SimpleNamespace ne l'est
        # pas, et `overwrites` est un dict indexé par rôle.
        __hash__ = object.__hash__

    everyone = _FauxRole(name="@everyone")
    admin = _FauxRole(name=rp.ROLE_ADMIN)
    bot = _FauxRole(name="Sentinelle", bot=True)
    crees = []

    async def _creer(**kwargs):
        salon = SimpleNamespace(id=100 + len(crees), name=kwargs["name"])
        crees.append((kwargs, salon))
        return salon

    guilde = SimpleNamespace(
        id=999,
        roles=[admin],
        me=bot,
        default_role=everyone,
        text_channels=[],
        create_text_channel=AsyncMock(side_effect=_creer),
        get_channel=lambda i: None,
    )
    client = SimpleNamespace(get_guild=lambda i: guilde)

    resultat = asyncio.run(salons_staff.installer(client))

    assert set(resultat) == {"admin", "tests"}
    assert len(crees) == 2
    for kwargs, _salon in crees:
        overwrites = kwargs["overwrites"]
        assert overwrites[everyone].view_channel is False
        assert overwrites[admin].view_channel is True
        assert overwrites[bot].view_channel is True
    assert salons_staff.est_salon_staff(100) is True
    assert salons_staff.est_salon_staff(101) is True
    assert salons_staff.environnement_pour_salon(101) == "test"
    assert salons_staff.environnement_pour_salon(100) == "prod"


def test_test_reset_ne_se_recompense_pas_lui_meme(monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_GUILD_ID", 999)
    activite.reinitialiser_cooldowns()
    interaction = SimpleNamespace(
        user=SimpleNamespace(id=1, name="Ada", bot=False),
        guild=SimpleNamespace(id=999),
        data={"name": "test_reset"},
        channel_id=777,
    )

    assert asyncio.run(activite.recompenser_interaction(interaction)) is None
    assert niveaux.stats_membre(1, environnement="test")["xp"] == 0


def test_reaction_recompense_une_fois_par_personne(monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_GUILD_ID", 999)
    monkeypatch.setattr(config, "SALON_NIVEAUX", 555)
    monkeypatch.setattr(config, "SALON_TESTS", 0)
    salons_staff.reinitialiser_cache()
    auteur = SimpleNamespace(id=1, name="Ada", bot=False)
    reactionnaire = SimpleNamespace(id=2, name="Bob", bot=False)
    message = SimpleNamespace(author=auteur)
    canal = SimpleNamespace(fetch_message=AsyncMock(return_value=message))
    membres = {1: auteur, 2: reactionnaire}
    guilde = SimpleNamespace(
        id=999,
        roles=[],
        get_member=lambda i: membres.get(i),
        get_channel=lambda i: canal if i == 42 else None,
    )
    client = SimpleNamespace(get_guild=lambda i: guilde)
    payload = SimpleNamespace(
        guild_id=999, channel_id=42, user_id=2, message_id=10,
        member=reactionnaire,
    )

    premier = asyncio.run(activite.recompenser_reaction(client, payload))
    second = asyncio.run(activite.recompenser_reaction(client, payload))

    assert premier is not None and premier["gagne"] == 1
    assert second is None
    assert niveaux.stats_membre(1)["xp"] == 1


def test_vocal_donne_un_xp_par_creneau_de_cinq_minutes(monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_GUILD_ID", 999)
    salons_staff.reinitialiser_cache()
    a = SimpleNamespace(id=11, name="Ada", bot=False)
    b = SimpleNamespace(id=12, name="Bob", bot=False)
    salon = SimpleNamespace(id=70, members=[a, b])
    guilde = SimpleNamespace(roles=[], afk_channel=None, voice_channels=[salon])
    client = SimpleNamespace(get_guild=lambda i: guilde)
    activite._dernier_slot_vocal = -1

    asyncio.run(activite._distribuer_vocal(client))
    asyncio.run(activite._distribuer_vocal(client))  # même créneau : ignoré

    assert niveaux.stats_membre(11)["xp"] == 1
    assert niveaux.stats_membre(12)["xp"] == 1


def test_guide_express_reste_court():
    """Retour 15/11 : les gens ne lisent pas cinq pavés. Un index + un
    message de fil, moins de 2 500 caractères au total."""
    embeds = [guide_niveaux._embed_index(), *guide_niveaux.embeds_guide()]
    total = 0
    for embed in embeds:
        total += len(embed.title or "") + len(embed.description or "")
        total += sum(len(f.name) + len(f.value) for f in embed.fields)
    assert len(guide_niveaux.embeds_guide()) == 1
    assert total < 2500


def test_guide_remplace_les_anciennes_sections():
    """La v1 avait 5 messages : la mise à jour édite le premier et
    supprime les quatre autres, sans créer de doublon."""
    bot = SimpleNamespace(id=99)
    anciens = [
        SimpleNamespace(
            author=bot,
            embeds=[SimpleNamespace()],
            edit=AsyncMock(),
            delete=AsyncMock(),
        )
        for _ in range(5)
    ]
    systeme = SimpleNamespace(
        author=bot, embeds=[], edit=AsyncMock(), delete=AsyncMock()
    )

    async def _historique():
        # Le message système du fil ne doit JAMAIS être édité (403 50021).
        yield systeme
        for message in anciens:
            yield message

    class _Fil:
        id = 123
        name = "📖 Guide complet"
        edit = AsyncMock()
        send = AsyncMock()

        @staticmethod
        def history(**_kwargs):
            return _historique()

    fil = _Fil()
    index = SimpleNamespace(author=bot)

    assert asyncio.run(
        guide_niveaux._mettre_a_jour_fil(fil, index, forcer=True)
    ) is True
    anciens[0].edit.assert_awaited_once()
    assert [m.delete.await_count for m in anciens[1:]] == [1, 1, 1, 1]
    systeme.edit.assert_not_awaited()
    systeme.delete.assert_not_awaited()
    fil.send.assert_not_awaited()


def test_lien_du_guide_dans_regles_est_mis_a_jour_sur_place(monkeypatch):
    """Le lien existant est édité : jamais un second message dans #rules."""
    monkeypatch.setattr(config, "SALON_REGLES", 42)
    ancien = SimpleNamespace(id=456, content="ancien", edit=AsyncMock())
    salon = SimpleNamespace(
        fetch_message=AsyncMock(return_value=ancien),
        send=AsyncMock(),
    )
    client = SimpleNamespace(get_channel=lambda identifiant: salon)
    etat = {"lien_regles_id": "456"}

    asyncio.run(
        guide_niveaux._publier_lien_regles(client, 1, 2, 3, etat)
    )

    ancien.edit.assert_awaited_once()
    salon.send.assert_not_awaited()
    assert etat["lien_regles_id"] == "456"


def test_guide_ne_montre_ni_date_ni_infos_staff():
    embeds = [guide_niveaux._embed_index(), *guide_niveaux.embeds_guide()]
    textes = " ".join(
        [embed.title or "" for embed in embeds]
        + [embed.description or "" for embed in embeds]
        + [embed.footer.text or "" for embed in embeds]
        + [f.value or "" for embed in embeds for f in embed.fields]
    )
    assert "/daily" in textes
    assert "/quiz" in textes
    assert "1er décembre" not in textes
    assert "décembre 2026" not in textes
    # Le public ne voit ni les salons staff, ni la commande de reset, ni
    # les explications internes sur les exemptions ou les lots.
    assert "#admin" not in textes
    assert "#tests" not in textes
    assert "/test_reset" not in textes
    assert "staff" not in textes.lower()
    assert "exempt" not in textes.lower()
    assert "prochain lot" not in textes.lower()
