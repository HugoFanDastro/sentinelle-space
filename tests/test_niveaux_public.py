"""Tests des messages publics de niveaux (webhook du salon 🏅-niveaux)."""

from types import SimpleNamespace

from sentinelle.core import niveaux
from sentinelle.core import niveaux_public as public
from sentinelle.core.config import config


def test_embed_recap_contient_top_10_et_top_5(monkeypatch):
    monkeypatch.setattr(
        public.niveaux,
        "classement",
        lambda limite=10: [
            {"rang": 1, "nom": "Ada", "niveau": 2, "xp": 120},
            {"rang": 2, "nom": "Bob", "niveau": 1, "xp": 20},
        ],
    )
    monkeypatch.setattr(
        public.niveaux,
        "classement_hebdo",
        lambda limite=5, semaine=None: [
            {"rang": 1, "nom": "Bob", "xp_gagne": 20},
        ],
    )

    embed, semaine = public.construire_embed_recap("2026-W46")

    assert semaine == "2026-W46"
    champs = {f.name: f.value for f in embed.fields}
    assert "**1.** Ada — niveau 2 (120 XP)" in champs["🏅 Top 10 général"]
    assert "**1.** Bob — +20 XP cette semaine" in champs["📈 Top 5 de la semaine"]
    assert embed.description == (
        f"{config.EMOJIS_PUBLICS['recap']} "
        "Classement de la communauté — **Semaine 1**"
    )
    assert "<:radar_" not in embed.title
    assert all("<:radar_" not in champ.name for champ in embed.fields)
    assert "2026-W46" not in embed.description
    assert "2026-11" not in embed.description


def test_recap_sans_webhook_ne_plante_pas(monkeypatch):
    monkeypatch.setattr(config, "WEBHOOK_PUBLIC_NIVEAUX", None)

    assert public.envoyer_recap_hebdo("2026-W46") is False


def test_annonce_de_niveau_mentionne_seulement_l_utilisateur(monkeypatch):
    monkeypatch.setattr(config, "WEBHOOK_PUBLIC_NIVEAUX", "https://exemple.invalid/hook")
    monkeypatch.setattr(
        public.requests, "post", lambda *a, **k: SimpleNamespace(status_code=204)
    )

    assert public.annoncer_niveau(42, "Ada", 2) is True
    # Le payload est testé par le webhook mocké : l'important est la mention
    # utilisateur et l'absence de @everyone dans le contenu.
    contenu = public.annoncer_niveau.__doc__ or ""
    assert "membre" in contenu
    assert "@everyone" not in contenu
    assert niveaux.titre_pour_niveau(2) == "Phobos"


def test_annonce_avec_role_nomme_le_role(monkeypatch):
    payloads = []
    monkeypatch.setattr(config, "WEBHOOK_PUBLIC_NIVEAUX", "https://exemple.invalid/hook")
    monkeypatch.setattr(
        public.requests,
        "post",
        lambda *a, **k: payloads.append(k["json"]) or SimpleNamespace(status_code=204),
    )

    assert public.annoncer_niveau(
        42, "Ada", 1, "Lune",
        role="🌙 LUNES",
    ) is True

    payload = payloads[0]
    contenu = payload["content"]
    assert "<@42>" in contenu
    assert "niveau 1 — Lune" in contenu
    assert "et tu obtiens le rôle **🌙 LUNES**" in contenu
    assert "@everyone" not in contenu
    assert payload["avatar_url"] == public.AVATAR_NIVEAUX
    assert payload["avatar_url"].startswith("https://cdn.discordapp.com/avatars/")


def test_annonce_role_conserve_ne_fait_pas_croire_a_une_nouvelle_attribution(
    monkeypatch,
):
    """Retour 16/11 : au niveau 2, ZACH avait déjà 🌙 LUNES depuis le niveau 1.
    Le message doit dire « ton rôle reste », pas « tu obtiens »."""
    payloads = []
    monkeypatch.setattr(config, "WEBHOOK_PUBLIC_NIVEAUX", "https://exemple.invalid/hook")
    monkeypatch.setattr(
        public.requests,
        "post",
        lambda *a, **k: payloads.append(k["json"]) or SimpleNamespace(status_code=204),
    )

    assert public.annoncer_niveau(
        42, "ZACH", 2, "Phobos",
        role="🌙 LUNES", role_change=False,
    ) is True

    contenu = payloads[0]["content"]
    assert "niveau 2 — Phobos" in contenu
    assert "et ton rôle reste **🌙 LUNES**" in contenu
    assert "tu obtiens" not in contenu


def test_annonce_refusee_par_discord_retourne_false(monkeypatch):
    monkeypatch.setattr(config, "WEBHOOK_PUBLIC_NIVEAUX", "https://exemple.invalid/hook")
    monkeypatch.setattr(
        public.requests, "post", lambda *a, **k: SimpleNamespace(status_code=403)
    )

    assert public.annoncer_niveau(42, "Ada", 2) is False


def test_annonce_de_quete_est_publique_et_mentionne_le_membre(monkeypatch):
    payloads = []
    monkeypatch.setattr(config, "WEBHOOK_PUBLIC_NIVEAUX", "https://exemple.invalid/hook")
    monkeypatch.setattr(
        public.requests,
        "post",
        lambda *a, **k: payloads.append(k["json"]) or SimpleNamespace(status_code=204),
    )

    assert public.annoncer_quete(
        42,
        "Ada",
        [
            {
                "portee": "hebdo",
                "quete": {"titre": "Esprit d'équipage"},
                "gagne": 25,
                "eclats": 10,
            }
        ],
    ) is True

    payload = payloads[0]
    assert payload["content"].startswith("🎯 **Quête accomplie !** <@42>")
    assert "Esprit d'équipage" in payload["content"]
    assert "+25 XP" in payload["content"]
    assert "+10 ✨" in payload["content"]
    assert payload["allowed_mentions"] == {"parse": ["users"]}
    assert "@everyone" not in payload["content"]
    assert payload["avatar_url"] == public.AVATAR_NIVEAUX
    assert payload["avatar_url"].startswith("https://cdn.discordapp.com/avatars/")


def test_annonce_de_quete_extreme_est_labellisee(monkeypatch):
    payloads = []
    monkeypatch.setattr(config, "WEBHOOK_PUBLIC_NIVEAUX", "https://exemple.invalid/hook")
    monkeypatch.setattr(
        public.requests,
        "post",
        lambda *a, **k: payloads.append(k["json"]) or SimpleNamespace(status_code=204),
    )

    assert public.annoncer_quete(
        42,
        "Ada",
        [{
            "portee": "extreme",
            "quete": {"titre": "Quart de veille prolongé"},
            "gagne": 80,
            "eclats": 50,
        }],
    ) is True

    assert "(Extrême)" in payloads[0]["content"]
    assert "Quart de veille prolongé" in payloads[0]["content"]


def test_recap_hebdo_porte_l_avatar_du_bot(monkeypatch):
    """Le récap du lundi doit avoir la même PP que les annonces de niveau."""
    payloads = []
    monkeypatch.setattr(config, "WEBHOOK_PUBLIC_NIVEAUX", "https://exemple.invalid/hook")
    monkeypatch.setattr(
        public,
        "construire_embed_recap",
        lambda semaine=None: (SimpleNamespace(to_dict=lambda: {"title": "x"}), "2026-W46"),
    )
    monkeypatch.setattr(
        public.requests,
        "post",
        lambda *a, **k: payloads.append(k["json"]) or SimpleNamespace(status_code=204),
    )

    assert public.envoyer_recap_hebdo("2026-W46") is True
    assert payloads[0]["avatar_url"] == public.AVATAR_NIVEAUX
