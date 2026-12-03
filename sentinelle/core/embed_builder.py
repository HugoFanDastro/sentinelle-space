"""
Sentinelle Spatiale — EmbedBuilder (1.4)
Construit les embeds Discord au format "rapport de mission" Interstellar,
conformes aux maquettes de la section 5 des specs, pour TOUTES les catégories.

Structure (fixe, règle stricte des specs) :
  1. En-tête       → author de l'embed (emoji + nom d'identité, ex "🚀 SpaceX")
  2. Barre         → ━━━━━━━━━━━━━━━━━━━━━━━━━ (en tête de description)
  3. Bandeau       → 📡 SIGNAL DÉTECTÉ · [CATÉGORIE] · [📶]
  4. Titre         → embed.title, majuscules (nom de l'événement)
  5. Narratif      → description (2-4 phrases, ton Interstellar)
  6. Barre         → ━━━━━━━━━━━━━━━━━━━━━━━━━
  7. Champs        → VRAIS fields Discord (emoji + label / valeur), alignés nativement
  8. Barre         → ━━━━━━━━━━━━━━━━━━━━━━━━━ (dernier field, pleine largeur)
  9. Horodatage    → dernier field : "🕐 Horodatage : ..." ou palier d'alerte
  10. Footer       → SENTINELLE SPATIALE · Réf. [RÉFÉRENCE]
  11. Thumbnail    → image représentative si disponible

Barre de séparation : ━━━━━━━━━━━━━━━━━━━━━━━━━
(choisie car elle s'affiche bien aussi sur Discord mobile)
"""

from typing import Optional, List, Tuple
import discord

from sentinelle.design.color_manager import ColorManager
from sentinelle.core.identity import IdentityManager
from sentinelle.core.ref_generator import generer_reference_unique


BAR = "━━━━━━━━━━━━━━━━━━━━━━━━━"
BANDEAU_PREFIXE = "📡 SIGNAL DÉTECTÉ"
BANDEAU_IMMINENT = "🚨 SIGNAL IMMINENT"
# Retour utilisateur 01/10 : une alerte de DERNIER palier (T-15min tir,
# T-1h transit…) doit se distinguer au premier coup d'œil — bandeau
# 🚨 + bandeau de couleur ROUGE urgence (au lieu de la couleur catégorie).
COULEUR_IMMINENTE = 0xE74C3C

# 🟠 crescendo intermédiaire (phase 7.3) : palier « 1j » des chaînes à
# crescendo — l'alerte devient tangible (J-1) sans être encore urgente.
# Rampe complète : 7j couleur catégorie → 1j ORANGE → T-15/1h ROUGE.
COULEUR_1J = 0xF39C12


class EmbedBuilder:
    """
    Construit un embed Discord au format maquette Sentinelle Spatiale.

    Exemple d'usage:
        builder = EmbedBuilder(
            category="lancements",
            subcategory="spacex",
            signal_label="LANCEMENT",
            event_title="🚀 FALCON HEAVY VERS VÉNUS",
            narrative="Dans un déchirement d'acier et de flammes...",
            fields=[
                ("🛰️", "Charge utile", "DAVINCI (sonde vénusienne)"),
                ("🌍", "Pas de tir", "Cape Canaveral, LC-39A"),
                ("🎯", "Orbite visée", "Trajectoire interplanétaire"),
                ("📦", "Opérateur", "SpaceX"),
            ],
            signal_level="📶📶📶",
            timestamp_text="🕐 Horodatage : Jeudi 15 octobre 2026, 14h32 (heure de Paris)",
            thumbnail_url="https://...",
        )
        embed = builder.build()
    """

    def __init__(
        self,
        category: str,
        signal_label: str,
        event_title: str,
        narrative: str,
        fields: List[Tuple[str, str, str]],
        subcategory: Optional[str] = None,
        signal_level: str = "📶📶📶",
        timestamp_text: Optional[str] = None,
        thumbnail_url: Optional[str] = None,
        image_url: Optional[str] = None,
        ref_id: Optional[str] = None,
        imminent: bool = False,
        attention: int = 0,
        couleur: Optional[int] = None,
        config_path: str = "config.yaml",
        decorations: bool = True,
        bandeau: bool = True,
    ):
        self.category = category
        self.subcategory = subcategory
        self.signal_label = signal_label
        self.event_title = event_title
        self.narrative = narrative
        self.fields = list(fields)
        self.signal_level = signal_level
        self.timestamp_text = timestamp_text
        self.thumbnail_url = thumbnail_url
        self.image_url = image_url
        self.ref_id = ref_id or generer_reference_unique(category)
        self.imminent = imminent
        # Crescendo visuel (phase 7.3) : 0 = couleur catégorie ; 1 = orange
        # « J-1 » (palier 1j des chaînes à crescendo) ; imminent force 2
        # (rouge urgence). Priorité : imminent (2) > attention (1) > catégorie.
        self.attention = 2 if imminent else max(0, min(2, attention))
        # Couleur EXPLICITE de la factory (ex : or « Mercure », retour
        # 07/10 « la notif soit spectaculaire ») — prioritaire sur la
        # couleur catégorie, battue par le crescendo imminent/attention.
        self.couleur = couleur
        # P09-C2 : les nouvelles cartes de rentrée n'utilisent ni barres de
        # séparation ni champs décoratifs. Défaut True = aucun changement
        # pour les autres modules.
        self.decorations = decorations
        # P09-C FINAL : les fiches de rentrée n'affichent plus le bandeau
        # décoratif « SIGNAL DÉTECTÉ · … ». Défaut True = aucun changement
        # pour les autres modules.
        self.bandeau = bandeau

        self.color_manager = ColorManager(config_path)
        self.identity_manager = IdentityManager(config_path)

    # ------------------------------------------------------------------
    # Description : barre + bandeau + narratif + barre (points 2 à 6)
    # ------------------------------------------------------------------
    def _build_description(self) -> str:
        if not self.bandeau:
            return self.narrative
        prefixe = BANDEAU_IMMINENT if self.imminent else BANDEAU_PREFIXE
        bandeau = f"{prefixe} · {self.signal_label.upper()} · {self.signal_level}"
        if not self.decorations:
            return f"{bandeau}\n\n{self.narrative}"
        return f"{BAR}\n{bandeau}\n\n{self.narrative}\n{BAR}"

    # ------------------------------------------------------------------
    # Fields Discord réels (point 7), barre finale + horodatage (8-9)
    # ------------------------------------------------------------------
    def _build_field(self, emoji: str, label: str, value: str) -> dict:
        """Un field Discord réel : `emoji Label` en name, valeur en value.

        Les valeurs longues (nouveauté mission, résumé du jour…) passent
        automatiquement en pleine largeur pour rester lisibles.
        """
        name = f"{emoji} {label}".strip()
        # Limites de sécurité côté Discord (les factories ne devraient jamais
        # les dépasser, mais un dépassement ferait rejeter tout le payload).
        if len(name) > 256:
            name = name[:253] + "..."
        if len(value) > 1024:
            value = value[:1021] + "..."
        inline = len(value) <= 60
        return {"name": name, "value": value, "inline": inline}

    def _build_footer_fields(self) -> List[dict]:
        """Barre de clôture (point 8) + horodatage (point 9), pleine largeur."""
        horodatage = self.timestamp_text or _horodatage_paris()
        if not self.decorations:
            return [
                {"name": "Horodatage", "value": horodatage, "inline": False}
            ]
        footer_fields = [{"name": BAR, "value": "\u200b", "inline": False}]
        footer_fields.append(
            {"name": "🕐 Horodatage", "value": horodatage, "inline": False}
        )
        return footer_fields

    def build(self) -> discord.Embed:
        """Construit et retourne l'embed Discord final."""
        color = self.color_manager.get_color(
            self.category, self.subcategory or "default"
        )
        if self.couleur is not None:
            color = self.couleur
        if self.imminent:
            # Dernier palier = urgence : rouge fixe, quelle que soit la
            # catégorie (repérage immédiat dans le salon).
            color = COULEUR_IMMINENTE
        elif self.attention >= 1:
            # Crescendo intermédiaire : orange « J-1 » (phase 7.3) —
            # l'alerte devient tangible sans être encore urgente.
            color = COULEUR_1J

        if self.subcategory:
            identity = self.identity_manager.get_sub_category(
                self.category, self.subcategory
            )
        else:
            identity = self.identity_manager.get_category(self.category)

        embed = discord.Embed(
            title=self.event_title.upper(),
            description=self._build_description(),
            color=color,
        )

        # Point 1 : en-tête d'identité (emoji + nom de sous-catégorie).
        # Discord REJETTE les URLs non http(s) (ex : file:// local) → 400 :
        # on ne met une icône que si l'avatar est une URL web valide.
        avatar = identity.avatar_url if identity else None
        if avatar and not avatar.startswith(("http://", "https://")):
            avatar = None
        if identity and identity.name:
            embed.set_author(name=identity.name, icon_url=avatar)

        # Point 7 : les champs clé/valeur deviennent de VRAIS fields Discord.
        for emoji, label, value in self.fields:
            embed.add_field(**self._build_field(emoji, label, value))

        # Points 8-9 : barre de clôture + ligne d'horodatage (ou palier).
        for field in self._build_footer_fields():
            embed.add_field(**field)

        # Point 10 : footer avec la référence d'événement.
        embed.set_footer(text=f"SENTINELLE SPATIALE · Réf. {self.ref_id}")

        # Point 11 : thumbnail représentative.
        if self.thumbnail_url:
            embed.set_thumbnail(url=self.thumbnail_url)

        # Image principale (grande image sous l'embed, ex : APOD image du jour).
        if self.image_url:
            embed.set_image(url=self.image_url)

        return embed

    def to_dict(self) -> dict:
        """Retourne l'embed sous forme de dict (envoi webhook via aiohttp).

        Retour 13/10 (doublon du 11/10 : bandeau pas noir) : discord.py
        `Embed.to_dict()` ne sérialise `color` QUE si `self.colour` est
        truthy — or `Colour(0)` (le noir SpaceX 0x000000) est FALSY
        (`int(0) == False`). Le payload partait donc `color: None` et
        Discord rendait son gris par défaut pour TOUTES les fiches noires
        (API vérifiée : `color: None` sur les 2 messages du doublon).
        On réinjecte la couleur RÉSOLUE, y compris la valeur 0.
        """
        embed = self.build()
        d = embed.to_dict()
        # discord.Embed ne stocke pas la couleur demandée si elle vaut 0 :
        # on la reprend de notre résolution (couleur > imminent > attention
        # > sous-catégorie), reproduite ici faute de sontockage sur l'objet.
        color_resolu = self.color_manager.get_color(
            self.category, self.subcategory or "default"
        )
        if self.couleur is not None:
            color_resolu = self.couleur
        if self.imminent:
            color_resolu = COULEUR_IMMINENTE
        elif self.attention >= 1:
            color_resolu = COULEUR_1J
        # discord.py (déploiement du 11/10) retirait Colour(0) — falsy —
        # du to_dict ; les versions récentes le gardent. On FORCE la clé
        # avec la valeur RÉSOLUE, y compris 0 : la couleur noire SpaceX
        # ne doit jamais reposer sur le comportement de discord.py.
        if color_resolu is not None:
            d["color"] = color_resolu
        return d


def _horodatage_paris() -> str:
    """Point 9 : horodatage complet en français, heure de Paris."""
    from sentinelle.utils.time_utils import formater_date_fr_long, maintenant_utc

    return f"{formater_date_fr_long(maintenant_utc())} (heure de Paris)"
