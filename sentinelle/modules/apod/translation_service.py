# sentinelle/modules/apod/translation_service.py

import hashlib
import json
import logging
import os
import time
from typing import Optional
import google.genai as genai
from sentinelle.cache.cache_manager import CacheManager

logger = logging.getLogger(__name__)


class APODTranslationService:
    """Service de traduction/résumé pour APOD en français"""

    # Modèle primaire + replis si saturation/erreur serveur (503 "high demand")
    # (liste vérifiée via client.models.list() avec la clé du projet ;
    # les modèles pro, plus lents, servent de dernier recours aux heures
    # de pointe où tous les flash sont saturés)
    # Retour 21/10 (APOD non livré à 07h30) : la liste contenait deux
    # modèles MORTS — `gemini-3.5-pro` (ABSENT de l'API, vérifié via
    # client.models.list() à l'instant) et `gemini-2.5-pro` (404 réel :
    # « no longer available to new users », l'API recommande
    # gemini-3.1-pro-preview). Épuisés tous les deux en fin de course,
    # ils étaient devenus la DERNIÈRE erreur levée (last_err) : un 404
    # au lieu du 503 du pic de saturation → le garde-fou de main.py
    # (« 503 » in str(e)) n'a jamais vu le signal, ni avis de retard ni
    # chaîne de retry. Liste purgée + 3.1-pro-preview en dernier recours
    # (EXISTE, recommandé officiellement).
    MODELS = [
        "gemini-3.8-flash",
        "gemini-3.7-flash",
        "gemini-3.6-flash",
        "gemini-3.5-flash",
        "gemini-flash-latest",
        "gemini-3.1-pro-preview",
    ]

    def __init__(self, timeout_ms: int | None = None):
        self.cache_manager = CacheManager()
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise ValueError("GEMINI_API_KEY non définie")
        # google.genai reçoit la clé directement dans le Client().
        # `timeout_ms` est optionnel : l'APOD et les missions gardent le
        # comportement historique. Le module actus le passe pour borner
        # son scoring au boot (18/11 : un 503 a bloqué la ligne finale
        # de surveillance). `attempts=1` empêche le SDK de relancer
        # silencieusement chaque modèle pendant plusieurs minutes ; le
        # repli multi-modèles et l'heuristique de `scorer_actus` restent
        # inchangés.
        options = {}
        if timeout_ms:
            options["http_options"] = genai.types.HttpOptions(
                timeout=timeout_ms,
                retry_options=genai.types.HttpRetryOptions(attempts=1),
            )
        self.client = genai.Client(api_key=api_key, **options)

    def _generate_cache_key(self, title: str, description: str) -> str:
        """Génère une clé de cache déterministe"""
        content = f"{title}|{description}"
        return hashlib.md5(content.encode()).hexdigest()

    def _generer_avec_repli(self, prompt: str) -> str:
        """Appelle Gemini en essayant les modèles de repli, sans cache.

        Mutualisé pour les résumés groupés du module missions (retour
        17/11) : un seul appel Gemini par mission au lieu d'un par bloc.
        """
        response = None
        last_err = None
        for tentative in range(3):
            for model in self.MODELS:
                try:
                    response = self.client.models.generate_content(
                        model=model,
                        contents=prompt,
                    )
                    if model != self.MODELS[0]:
                        logger.info(
                            "Traduction effectuée via le modèle de repli %s",
                            model,
                        )
                    break
                except Exception as api_err:
                    last_err = api_err
                    logger.warning(
                        "Gemini %s indisponible (%s), essai suivant",
                        model,
                        str(api_err)[:100],
                    )
            if response is not None:
                break
            time.sleep(2 ** (tentative + 1))
        if response is None:
            raise last_err
        return response.text.strip()

    def translate_and_summarize_batch(
        self,
        items: list[dict],
        max_summary_words: int = 25,
    ) -> list[str | None]:
        """Résume PLUSIEURS actualités en UN appel Gemini (missions).

        `items` : [{"titre": str, "description": str}, …]. Retourne une
        liste alignée sur l'entrée ; une entrée sans résumé exploitable
        vaut None. Lève une exception si Gemini est indisponible : le
        module missions reporte alors la carte au cycle suivant (18/11 :
        jamais de publication en anglais).
        """
        if not items:
            return []
        charge = [
            {
                "titre": str(item.get("titre") or ""),
                "description": str(item.get("description") or ""),
            }
            for item in items
        ]
        cache_key = hashlib.md5(
            json.dumps(
                {"items": charge, "max": max_summary_words},
                ensure_ascii=False,
                sort_keys=True,
            ).encode()
        ).hexdigest()
        cached = self.cache_manager.get(cache_key)
        if cached:
            result = json.loads(cached)
            return [
                (str(v).strip() or None) if v else None
                for v in result.get("summaries", [])
            ][: len(charge)]

        blocs = []
        for index, item in enumerate(charge, start=1):
            blocs.append(
                f"{index}. TITRE : {item['titre']}\n"
                f"DESCRIPTION : {item['description'][:2500]}"
            )
        prompt = f"""Tu reçois plusieurs actualités spatiales numérotées.
Pour CHAQUE actualité, écris un résumé en français de {max_summary_words} mots
maximum, ton de rapport de mission. Conserve les dates et le futur si
l'événement est annoncé pour plus tard.

{chr(10).join(blocs)}

Réponds EXACTEMENT avec ce JSON valide, sans texte autour :
{{"summaries": [{{"index": 1, "summary_fr": "..."}}, ...]}}
Il doit y avoir une entrée pour CHAQUE numéro."""
        try:
            texte = self._generer_avec_repli(prompt)
            debut, fin = texte.find("{"), texte.rfind("}")
            if debut >= 0 and fin > debut:
                texte = texte[debut:fin + 1]
            data = json.loads(texte)
            par_index = {
                int(entree["index"]): str(entree.get("summary_fr") or "").strip()
                for entree in data.get("summaries", [])
                if isinstance(entree, dict) and entree.get("index") is not None
            }
            resultat = [par_index.get(i) or None for i in range(1, len(charge) + 1)]
            self.cache_manager.set(cache_key, json.dumps({"summaries": resultat}))
            return resultat
        except Exception as exc:
            brut = str(exc).upper()
            if "RESOURCE_EXHAUSTED" in brut or "429" in brut:
                logger.warning(
                    "Gemini quota épuisé (429) — résumés groupés indisponibles, "
                    "carte missions reportée au prochain cycle."
                )
                return [None] * len(charge)
            raise


    def translate_and_summarize(
            self,
            title: str,
            description: str,
            max_summary_words: int = 100
    ) -> dict:
        """
        Traduit et résume le contenu APOD en français

        Args:
            title: Titre anglais de l'image
            description: Description anglaise de l'image
            max_summary_words: Nombre max de mots pour le résumé

        Returns:
            {
                "title_fr": "Titre traduit",
                "description_fr": "Description complète traduite",
                "summary_fr": "Résumé court",
                "cached": bool
            }
        """
        cache_key = self._generate_cache_key(title, description)

        # Vérifier le cache
        cached_value = self.cache_manager.get(cache_key)
        if cached_value:
            result = json.loads(cached_value)
            result["cached"] = True
            return result

        # Prompt pour Gemini
        prompt = f"""Fais exactement ceci:

1. Traduis ce titre en français:
"{title}"

2. Traduis cette description complète en français:
"{description}"

3. Crée un résumé en français de maximum {max_summary_words} mots

Format ta réponse EXACTEMENT ainsi (JSON valide):
{{
    "title_fr": "...",
    "description_fr": "...",
    "summary_fr": "..."
}}

Réponds UNIQUEMENT avec le JSON, rien d'autre."""

        try:
            # Retry sur les erreurs serveur Gemini : 3 cycles de backoff
            # 2/4/8 s, et à chaque cycle on essaie les modèles de repli (1.7.3).
            response = None
            last_err = None
            for tentative in range(3):
                for model in self.MODELS:
                    try:
                        response = self.client.models.generate_content(
                            model=model,
                            contents=prompt
                        )
                        if model != self.MODELS[0]:
                            logger.info("Traduction effectuée via le modèle de repli %s", model)
                        break
                    except Exception as api_err:
                        last_err = api_err
                        logger.warning(
                            "Gemini %s indisponible (%s), essai suivant",
                            model,
                            str(api_err)[:100],
                        )
                if response is not None:
                    break
                time.sleep(2 ** (tentative + 1))

            if response is None:
                raise last_err

            response_text = response.text.strip()

            # Parser le JSON
            result = json.loads(response_text)

            # Valider les clés requises
            required_keys = {"title_fr", "description_fr", "summary_fr"}
            if not all(key in result for key in required_keys):
                raise ValueError(f"Réponse incomplète de Gemini: {result}")

            result["cached"] = False

            # Sauvegarder en cache
            self.cache_manager.set(cache_key, json.dumps(result))

            return result

        except json.JSONDecodeError as e:
            raise ValueError(f"Erreur parsing JSON de Gemini: {response_text}") from e
        except ValueError:  # Re-raise ValueError as-is (clés manquantes ou JSON invalide)
            raise
        except Exception as e:
            # Retour 25/10 (mesuré en réel sur la VM, 14h34 UTC) : le quota
            # FRATUIT Gemini est épuisé — 429 RESOURCE_EXHAUSTED, « Please
            # retry in 16h25m », limit: 0 (gemini-3.1-pro n'est carrément
            # PAS offert au Free Tier).
            # Retour 25/11/2026 : le 429 reste un DICT dégradé (signal
            # stable, zéro crash), mais son consommateur ne publie plus
            # l'image sans texte : « c'est français ou rien ». process_apod
            # renvoie None et main.py arme la chaîne de retry 45 min × 27
            # (≈ 20 h) avec la date épinglée. Le résultat dégradé n'est
            # PAS mis en cache (une dégradation est provisoire).
            # Retour 26/11/2026 : un 503 « high demand » suivait l'ANCIENNE
            # chaîne générique (10 min, sans plafond) et repostait un avis
            # #logs à chaque essai. C'est la MÊME indisponibilité Gemini :
            # 429 et 503 partagent désormais la chaîne bornée 45 min × 27,
            # une seule alerte et la date épinglée. Le dict porte `cause`
            # pour que l'alerte dise lequel des deux a répondu.
            brut = str(e).upper()
            if (
                "503" in brut
                or "UNAVAILABLE" in brut
                or "RESOURCE_EXHAUSTED" in brut
                or "429" in brut
            ):
                cause = (
                    "503" if ("503" in brut or "UNAVAILABLE" in brut)
                    else "429"
                )
                logger.warning(
                    "Gemini indisponible (%s) — aucun texte français : "
                    "la carte ne partira pas (français ou rien), la chaîne "
                    "de retry reprendra.",
                    "surcharge 503" if cause == "503" else "quota 429",
                )
                return {
                    "degraded": True,
                    "cause": cause,
                    "title_fr": "",
                    "description_fr": "",
                    "summary_fr": "",
                }
            raise RuntimeError(f"Erreur traduction APOD: {str(e)}") from e
