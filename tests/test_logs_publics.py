"""Journal de bord EXCLUSIF du serveur public (15/11/2026).

Le #logs public ne doit plus recevoir une copie du #logs privé : il raconte
uniquement les publications du serveur public et l'état de son pont temps
réel. Ces tests verrouillent ce périmètre et l'idempotence quotidienne.
"""

from datetime import datetime, timezone

from sentinelle.core import logs_publics
from sentinelle.core.config import config
from sentinelle.core.libelles_publics import (
    libelle_palier_public,
    libelle_salon_public,
)

URL = "https://discord.com/api/webhooks/1/public-logs"
NOW = datetime(2026, 11, 15, 20, 0, tzinfo=timezone.utc)


class _Reponse:
    def __init__(self, status_code: int):
        self.status_code = status_code


def _message(event_id: int, salon: str, titre: str, palier: str = "message"):
    return {
        "event_id": event_id,
        "palier": palier,
        "titre": titre,
        "webhook_utilise": f"public:{salon}",
        "date_envoi": f"2026-11-15T{18 + event_id}:00:00+00:00",
    }


def _faux_etat(monkeypatch, messages, curseur=3, dernier_id=3):
    monkeypatch.setattr(
        logs_publics.db, "get_messages_par_periode", lambda debut, fin: messages
    )
    monkeypatch.setattr(
        logs_publics.db,
        "charger_state",
        lambda module: (
            {"donnees_etat": {"dernier_id": curseur}}
            if module == "diffusion_temps_reel"
            else None
        ),
    )
    monkeypatch.setattr(logs_publics.db, "dernier_message_id", lambda: dernier_id)


def test_le_journal_ne_compte_que_les_publications_publiques(monkeypatch):
    messages = [
        _message(1, "detections", "Supernova dans NGC 1433"),
        _message(2, "alertes", "Tempête géomagnétique G3"),
        {**_message(3, "logs", "Erreur privée"), "webhook_utilise": "logs"},
        {**_message(4, "logs", "Copie privée"), "webhook_utilise": "public:logs"},
    ]
    _faux_etat(monkeypatch, messages)

    jour = logs_publics.collecter_jour(NOW)

    assert jour["messages"] == 2
    assert jour["evenements"] == 2
    assert dict(jour["par_salon"]) == {"détections": 1, "alertes": 1}
    assert jour["en_attente"] == 0

    embed = logs_publics.construire_embed(jour)
    assert embed["description"].startswith(config.EMOJIS_PUBLICS["recap"])
    assert "<:radar_" not in embed["title"]
    texte = embed["description"] + "\n" + "\n".join(
        champ["value"] for champ in embed["fields"]
    )
    assert "2 message(s)" in texte
    assert "Erreur privée" not in texte
    assert "exclusif au serveur public" in texte


def test_le_journal_ne_copie_jamais_un_payload_prive(monkeypatch):
    """Un message privé (« logs ») ne doit jamais entrer dans le journal."""
    _faux_etat(monkeypatch, [
        {**_message(1, "logs", "Erreur critique"), "webhook_utilise": "logs"},
    ])
    jour = logs_publics.collecter_jour(NOW)

    assert jour["messages"] == 0
    embed = logs_publics.construire_embed(jour)
    assert "Journée calme" in embed["description"]
    assert "Erreur critique" not in embed["description"]


def test_les_libelles_publics_sont_centralises_et_sans_prefixe():
    assert libelle_palier_public("public:report") == "Horaire du lancement modifié"
    assert libelle_palier_public("public:detection") == "Nouvelle détection"
    assert libelle_palier_public("public:inconnu") == "Publication publique"
    assert libelle_salon_public("public:detections") == "détections"
    assert "public:" not in libelle_palier_public("public:report")
    assert "public:" not in libelle_salon_public("public:detections")


def test_le_dernier_palier_public_est_affiche_en_clair(monkeypatch):
    """Le journal ne doit pas montrer `public:report` au public."""
    _faux_etat(monkeypatch, [
        _message(1, "lancements", "Starship Flight 15", "public:report"),
    ])

    embed = logs_publics.construire_embed(logs_publics.collecter_jour(NOW))
    dernier = next(
        champ["value"] for champ in embed["fields"]
        if champ["name"] == "🕐 Dernière publication"
    )

    assert "Horaire du lancement modifié" in dernier
    assert "public:report" not in dernier


def test_journal_calme_dit_que_le_pont_reste_en_veille(monkeypatch):
    _faux_etat(monkeypatch, [], curseur=3, dernier_id=3)
    embed = logs_publics.construire_embed(logs_publics.collecter_jour(NOW))

    assert "Journée calme" in embed["description"]
    assert "À jour" in next(
        champ["value"] for champ in embed["fields"]
        if champ["name"] == "🩺 Pont temps réel"
    )


def test_journal_sans_webhook_public_est_silencieux(monkeypatch):
    monkeypatch.setattr(config, "get_webhook_public", lambda nom: None)
    monkeypatch.setattr(
        logs_publics.requests,
        "post",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("ne doit pas poster")
        ),
    )

    assert logs_publics.run_journal_public() is True


def test_journal_poste_une_fois_par_jour(monkeypatch):
    appels = []
    # Fige l'horloge : sans cela, le test change de journée à minuit Paris.
    monkeypatch.setattr(logs_publics, "_maintenant", lambda now=None: NOW)
    _faux_etat(monkeypatch, [_message(1, "detections", "Une comète")])

    monkeypatch.setattr(config, "get_webhook_public", lambda nom: URL)
    monkeypatch.setattr(
        logs_publics.requests,
        "post",
        lambda url, json=None, timeout=None: appels.append((url, json)) or _Reponse(204),
    )
    monkeypatch.setattr(logs_publics.db, "sauvegarder_state", lambda **kwargs: None)

    assert logs_publics.run_journal_public() is True
    assert len(appels) == 1
    assert appels[0][0] == URL
    assert appels[0][1]["embeds"][0]["title"].startswith("🧾")

    # Le second passage du même jour doit être bloqué par l'état gravé.
    monkeypatch.setattr(
        logs_publics.db,
        "charger_state",
        lambda module: {"donnees_etat": {"date": "dimanche 15 novembre"}},
    )
    assert logs_publics.run_journal_public() is True
    assert len(appels) == 1


def test_journal_refuse_par_discord_ne_marque_pas_la_journee(monkeypatch):
    _faux_etat(monkeypatch, [])
    monkeypatch.setattr(config, "get_webhook_public", lambda nom: URL)
    monkeypatch.setattr(
        logs_publics.requests,
        "post",
        lambda *args, **kwargs: _Reponse(500),
    )
    marque = []
    monkeypatch.setattr(
        logs_publics.db, "sauvegarder_state", lambda **kwargs: marque.append(kwargs)
    )

    assert logs_publics.run_journal_public() is False
    assert marque == []
