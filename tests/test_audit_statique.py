"""
Sentinelle Spatiale · AUDIT STATIQUE GÉNÉRALISÉ (03/10)

Pourquoi ce fichier existe
──────────────────────────
Trois défauts ont été trouvés sur le module `lancements` (LL2), un par
famille, et AUCUN n'aurait été trouvé par les tests fonctionnels du
module — parce qu'ils ne testent pas ce qu'il y a à NE PAS faire :

  1. une constante DÉCLARÉE mais JAMAIS LUE (INVENTAIRE_TTL_S : le cache
     d'inventaire était écrit, documenté… et inopérant) ;
  2. un CACHE plus court que l'intervalle du cron (transits : TLE 2 h
     pour un cron horaire → le cron ne servait qu'à re-contrôler un cache) ;
  3. une PORTE maison non testée (`_ll2_autorise`), dont le seuil était
     faux de 3 secondes et qui faisait sauter 4 ticks sur 6.

La question « est-ce nécessaire sur les autres requêtes ? » a une réponse
qui ne se discute pas : l'audit des 17 jobs a trouvé **un quatrième cas
de la même famille 2**, sur `cosmos_violent` — le TNS. Ce test est la
réponse permanently vérifiée : il ne cherche pas « des bugs », il
GARDE trois invariants que le code doit continuer à respecter.

Il est volontairement/static : pas de réseau, pas de BDD, il tourne en
quelques millisecondes et peut être lu comme une checklist.
"""

import ast
import io
import os
import re
import tokenize

import pytest

from sentinelle.core import budget_api

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ── Outillage ─────────────────────────────────────────────────────


def _code_sans_bruit(chemin: str) -> str:
    """Le CODE du fichier : commentaires et chaînes retirés.

    Indispensable, et c'est là que se joue la force du test : sans ça, un
    commentaire suffit à faire croire qu'une constante est « lue » —
    c'est exactement le piège dans lequel le contrôle manual était
    tombé. Exemple réel : `INVENTAIRE_PAUSE_S` citée dans un commentaire
    aurait compté comme un usage.

    Les interpolations de f-strings (`f"{X}"`) sont CONSERVÉES : elles
    sont de vraies lectures.

    § PORTABILITÉ (piège trouvé le 03/10 sur la VM) : à partir de
    Python 3.12, `f"{X}"` est tokenisé en FSTRING_START/MIDDLE/END, mais
    AVANT (la VM est en 3.10) c'est un seul jeton STRING. Un filtre qui ne
    gère que les jetons FSTRING Middle donnait donc deux résultats
    différents selon la machine : sur la VM, `SURVEILLANCE_TXT` et
    `REF_MET` étaient cités uniquement DANS un f-string, et le test les
    déclarait morts à tort. On relit donc le contenu des f-strings
    quelle que soit leur tokenisation.
    """
    return _code_sans_bruit_texte(io.open(chemin, encoding="utf-8").read())


def _code_sans_bruit_texte(src: str) -> str:
    """Le CODE d'un texte source : commentaires et chaînes retirés."""
    morceaux = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            nom = tokenize.tok_name.get(tok.type, "")
            if "COMMENT" in nom:
                continue
            if tok.type == tokenize.STRING:
                # Python < 3.12 : un f-string est UN seul jeton STRING.
                # On relit ses {expressions} à la main, sinon la lecture
                # y passe inaperçue.
                if "f" in tok.string[:3].lower():
                    for expr in re.findall(r"\{([^{}]*)\}", tok.string):
                        morceaux.append(expr)
                continue
            if nom in ("FSTRING_START", "FSTRING_MIDDLE", "FSTRING_END"):
                # FSTRING_MIDDLE est le TEXTE LITTÉRAL entre deux
                # interpolations ("prefixe ", " et ", " fin") — pas
                # l'expression. Les interpolations, elles, arrivent en
                # jetons ordinaires (NAME, OP…) qu'on garde.
                continue
            morceaux.append(tok.string)
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return src  # fichier illisible : on ne masque rien
    return " ".join(morceaux)


def _sources(racine: str) -> dict[str, tuple[str, str]]:
    """{chemin relatif: (code ORIGINAL, code sans bruit)} des .py de `racine`.

    Les DEUX versions, pour deux besoins opposés :
      - l'AST se parse sur l'original (retirer les chaînes casse la
        syntaxe : `NOM = "sqlite.db"` deviendrait `NOM = `) ;
      - le décompte des lectures se fait sur le code sans bruit, sinon
        une mention dans un commentaire vaut une lecture.
    """
    out = {}
    for base, dirs, fichiers in os.walk(os.path.join(RACINE, racine)):
        dirs[:] = [d for d in dirs if d not in ("__pycache__", ".venv", ".git")]
        for nom in fichiers:
            if nom.endswith(".py"):
                chemin = os.path.join(base, nom)
                relatif = os.path.relpath(chemin, RACINE).replace("\\", "/")
                out[relatif] = (
                    io.open(chemin, encoding="utf-8").read(),
                    _code_sans_bruit(chemin),
                )
    return out


def _occurrences(nom: str, sources: dict[str, tuple[str, str]]) -> int:
    """Combien de fois `nom` est lu, sur le code seul (tous fichiers)."""
    motif = re.compile(r"(?<![\w.])" + re.escape(nom) + r"(?![\w])")
    return sum(len(motif.findall(sans_bruit)) for _orig, sans_bruit in sources.values())


def _assignations_de_constantes(sources: dict[str, tuple[str, str]]) -> list[tuple[str, str]]:
    """[(NOM, fichier)] pour chaque `NOM = littéral` en MAJUSCULES.

    L'AST, et non une regex : on veut l'affectation, pas la mention.
    """
    trouvees = []
    for chemin, (original, _sans_bruit) in sources.items():
        try:
            arbre = ast.parse(original)
        except SyntaxError:
            continue
        for noeud in ast.walk(arbre):
            cibles = []
            valeur = None
            if isinstance(noeud, ast.Assign):
                cibles, valeur = noeud.targets, noeud.value
            elif isinstance(noeud, ast.AnnAssign) and noeud.value is not None:
                cibles, valeur = [noeud.target], noeud.value
            else:
                continue
            litteral = (
                isinstance(valeur, ast.Constant)
                and isinstance(valeur.value, (int, float, str, bool))
                and not isinstance(valeur.value, type(None))
            )
            if not litteral:
                continue
            for cible in cibles:
                if isinstance(cible, ast.Name) and cible.id.isupper() and "_" in cible.id:
                    trouvees.append((cible.id, chemin))
    return trouvees


#: Exceptions DÉLIBÉRÉMENT assumées : nom → pourquoi. Volontairement vide
#: aujourd'hui ; une entrée ici doit être justifiée dans son commentaire,
#: sinon c'est une constante morte qui s'est fait naturaliser.
CONSTANTES_IGNOREES: dict[str, str] = {}


# ── 1. Constante déclarée, jamais lue ────────────────────────────


def test_aucune_constante_declaree_nest_jamais_lue():
    """Famille 1 : le vice d'origine, sur TOUS les modules.

    `INVENTAIRE_TTL_S` était le cas schools : déclarée, documentée,
    testée même (« la constante existe »)… et jamais câblée. Le test
    détecte le cas général, pas ce symbole-là.
    """
    sources = _sources("sentinelle")
    assignations = _assignations_de_constantes(sources)
    assert assignations, "l'auditeur ne trouve plus aucune constante : il est cassé"

    mortes = []
    for nom, chemin in assignations:
        if nom in CONSTANTES_IGNOREES:
            continue
        lectures = _occurrences(nom, sources)
        definitions = sum(1 for n, _ in assignations if n == nom)
        if lectures <= definitions:
            mortes.append(f"{nom} ({chemin})")

    assert not mortes, (
        "Constantes déclarées mais JAMAIS lues — soit le code a laissé "
        "de la configuration morte derrière lui (le module ne se "
        "configure plus comme il le croit), soit la constante est un "
        "reste à supprimer :\n  - " + "\n  - ".join(sorted(mortes))
    )


def test_une_constante_lue_dans_un_f_string_compte_comme_lue():
    """Portabilité du filtre : Python 3.10 (la VM) tokenise un f-string en
    UN seul jeton STRING, 3.12+ en FSTRING_START/MIDDLE/END. Les deux doivent
    donner le même résultat — sinon le test est vert en local et rouge
    en prod, ce qui est pire qu'un test absent."""
    sans_bruit = _code_sans_bruit_texte(
        'A = 1' + chr(10) + 'X = f"prefixe {A} et {AUTRE_CSTE} fin"'
    )
    assert re.search(r"(?<![\w.])A(?![\w])", sans_bruit), "lecture f-string perdue"
    assert re.search(r"(?<![\w.])AUTRE_CSTE(?![\w])", sans_bruit)
    # le TEXTE du f-string, lui, doit avoir disparu
    assert "prefixe" not in sans_bruit


def test_les_exceptions_de_constantes_mortes_sont_documentees():
    """Une exception non documentée est une constante morte déguisée."""
    for nom, raison in CONSTANTES_IGNOREES.items():
        assert len(raison) >= 20, f"{nom} est ignoré sans raison lisible"
        assert nom.isupper() and "_" in nom, f"{nom} n'est pas une constante"


def test_les_constantes_de_cache_sont_bien_cablees():
    """Famille 1, ciblée sur les caches : une constante de cache DOIT
    être lue par le code qui s'en sert. C'est le test qui aurait
    attrapé `INVENTAIRE_TTL_S` à son apparition."""
    sources = _sources("sentinelle")
    for module, c in budget_api.CACHE_PAR_MODULE.items():
        if c.nature == "aucun":
            continue
        assert c.constante, f"{module} : cache sans constante nommée"
        entree = sources.get(c.fichier)
        assert entree is not None, f"{module} : fichier {c.fichier} introuvable"
        code = entree[1]
        lectures = len(re.findall(
            r"(?<![\w.])" + re.escape(c.constante) + r"(?![\w])", code))
        assert lectures >= 2, (
            f"{module} : {c.constante} est déclarée dans {c.fichier} mais "
            f"lue {lectures - 1} fois → cache annoncé et inexistant"
        )


# ── 2. Le cache couvre-t-il vraiment le cron ? ────────────────────


def test_le_cache_inter_cycle_couvre_l_intervalle_du_cron():
    """Famille 2 : un cache plus court que le cron ne sert à rien.

    C'est le vice des transits (TLE 2 h / cron horaire) — et c'est en réponse à cet audit
    qu'un vice de la MÊME famille est sorti ailleurs : une boucle de
    41 requêtes TNS sans plafond, que rien ne vérifiait.
    """
    verifiees = 0
    for ligne in budget_api.lignes_cache():
        if ligne["nature"] != "inter_cycle":
            continue
        verifiees += 1
        assert ligne["intervalle_min"], (
            f"{ligne['module']} : cron illisible "
            f"({ligne['cron']}) → l'invariant ne peut pas être vérifié"
        )
        assert ligne["duree_min"] is not None, (
            f"{ligne['module']} : durée de cache illisible"
        )
        assert ligne["couvre_le_cron"], (
            f"{ligne['module']} : cache {ligne['duree_min']:g} min < "
            f"intervalle cron {ligne['intervalle_min']:g} min → le cache "
            f"ne sert à rien, le cron le contourne à chaque tick"
        )
    assert verifiees >= 2, "plus aucun cache inter-cycle à surveiller"


def test_chaque_cache_inter_cycle_a_un_cron_reel():
    """Un module à cache inter-cycle SANS cron ne consomme rien…
    donc sa déclaration de cache est au mieux inutile, au pire fausse."""
    crons = budget_api.crons_du_config()
    for module, c in budget_api.CACHE_PAR_MODULE.items():
        if c.nature == "inter_cycle":
            assert module in crons, f"{module} : cache inter-cycle sans cron"


def test_un_cache_court_est_assume_comme_intra_cycle():
    """Le piège de l'audit manual : `WP_CACHE_TTL_S = 600 s` face à un
    cron quotidien ressemble à un bug de transits. Ce n'en est pas un —
    c'est un cache INTRA-cycle (les 3 dates de rattrapage d'un même
    cycle). La distinction doit être DÉCLARÉE, pas déduite."""
    for module, c in budget_api.CACHE_PAR_MODULE.items():
        if c.nature == "intra_cycle":
            assert c.justification, f"{module} : cache intra-cycle non expliqué"


# ── 3. Aucun module à API n'échappe à la déclaration ─────────────


def test_chaque_module_a_api_declare_son_cache():
    """Couverture. C'est le test qui répond à la question « et les
    autres requêtes ? » : on ne cherche pas à les deviner une à une, on
    exige que TOUTE API de la table soit déclarée — donc qu'une API
    ajoutée demain soit automatiquement auditée."""
    modules_api = {b.module for b in budget_api.BUDGETS}
    declares = set(budget_api.CACHE_PAR_MODULE)
    assert not (modules_api - declares), (
        "API sans déclaration de cache : " + ", ".join(sorted(modules_api - declares))
    )
    assert not (declares - modules_api), (
        "cache déclaré pour un module sans API : " + ", ".join(sorted(declares - modules_api))
    )


def test_chaque_absence_de_cache_est_justifiee():
    """« Pas de cache » est une DÉCISION. Sans raison écrite, c'est un
    oubli — et c'est ce qui a valu au TNS un plafond de 41 requêtes
    que personne n'avait jamais regardé."""
    assert budget_api.caches_sans_justification() == []
    for module, c in budget_api.CACHE_PAR_MODULE.items():
        if c.nature == "aucun":
            assert len(c.justification) >= 40, f"{module} : justification trop courte"


def test_les_natures_de_cache_sont_connues():
    for module, c in budget_api.CACHE_PAR_MODULE.items():
        assert c.nature in ("inter_cycle", "intra_cycle", "aucun"), module
        assert c.unite in ("s", "min"), f"{module} : unité de cache inconnue"


# ── 4. Le Solveur de budget ne doit pas rester muet ───────────────


def test_le_chrono_de_toute_api_est_reconnu():
    """`creneaux_par_jour` renvoie 0 sur une forme qu'il ne comprend
    pas : l'audit passe alors « sans rien voir ». Toute API de la
    table doit avoir un cron projetable.

    Exception : un module DÉSACTIVÉ du config (en attente de validation
    du rendu en #test) n'a pas encore de cron réel — son
    budget est déjà déclaré pour l'activation, il entre dans l'audit
    le jour où `enabled: true`."""
    crons = budget_api.crons_du_config()
    desactives = budget_api.modules_desactives()
    for b in budget_api.BUDGETS:
        if b.module in desactives:
            continue
        cron = crons.get(b.module)
        assert cron, f"{b.module}/{b.api} : absent de scheduler"
        assert budget_api.creneaux_par_jour(cron) > 0, (
            f"{b.module} : cron {cron!r} non projetable → budget sous-estimé"
        )


def test_le_plafond_tns_reflete_le_code():
    """Le budget déclarait 18 requêtes par cycle pour TNS ; le code en
    faisait 41 (1 search + `[:40]` magiques) sans aucune cadence. La
    déclaration doit égaler le code, pas le souvenir qu'on en a."""
    from sentinelle.modules.cosmos_violent import cosmos_service

    tns = next(b for b in budget_api.BUDGETS if "TNS" in b.api)
    attendu = 1 + cosmos_service.TNS_FICHES_MAX_PAR_CYCLE
    assert tns.req_par_cycle == attendu, (
        f"budget TNS = {tns.req_par_cycle} req/cycle, code = {attendu} "
        f"(1 search + TNS_FICHES_MAX_PAR_CYCLE)"
    )
    assert tns.req_par_cycle_max == attendu
    assert cosmos_service.TNS_ESPACE_S > 0, (
        "le quota TNS est une fenêtre glissante de 60 s : sans espace "
        "entre deux fiches, la rafale se fait couper"
    )
    # Et le pire cas doit tenir dans la marge, marge comprise.
    pire = tns.req_par_cycle * 2 * (1 + budget_api.retry_du_module("cosmos_violent")[1])
    assert pire <= tns.limite_req_jour * budget_api.MARGE_SECU, (
        f"pire cas TNS {pire} > {tns.limite_req_jour * budget_api.MARGE_SECU:g}"
    )


# ── 5. Pas de plafond invisible sur une boucle réseau ────────


def _corps_de_fonction(fichier: str, nom: str) -> str:
    """Le SOURCE d'une fonction, par l'AST (et non par une recherche)."""
    chemin = os.path.join(RACINE, fichier)
    arbre = ast.parse(io.open(chemin, encoding="utf-8").read())
    for noeud in ast.walk(arbre):
        if isinstance(noeud, ast.FunctionDef) and noeud.name == nom:
            return ast.get_source_segment(
                io.open(chemin, encoding="utf-8").read(), noeud) or ""
    raise AssertionError(f"{nom} introuvable dans {fichier}")


def test_la_borne_du_search_tns_est_nommee():
    """Le vice du 03/10, au meme endroit, verifie sur la FONCTION.

    On ne cherche pas « des slices litterales » dans un module : la
    plupart sont banales (`titre[:60]` pour un log, `discoverydate[:10]`
    pour une date). Ce qui compte est precis : dans `fetch_tns`, chaque
    candidat du search coute UN get/object, donc une borne litterale
    devient directement un budget de requêtes. Elle doit donc porter un
    nom, et ce nom doit être celui du BudgetAPI.
    """
    from sentinelle.modules.cosmos_violent import cosmos_service

    corps = _corps_de_fonction(
        cosmos_service.__file__, "fetch_tns").replace("\\", "/")
    bornes_litterales = re.findall(r"\[\s*:\s*\d+\s*\]", corps)
    assert not bornes_litterales, (
        f"fetch_tns borne ses candidats par {bornes_litterales} : chaque "
        f"candidat coûte un get/object, donc cette borne EST un budget "
        f"de requêtes. Nomme-la (TNS_FICHES_MAX_PAR_CYCLE)."
    )
    assert "[:TNS_FICHES_MAX_PAR_CYCLE]" in corps.replace(" ", ""), (
        "la borne des candidats de fetch_tns doit être la constante "
        "NOMMÉE, pas un nombre : c'est elle qui entre dans le BudgetAPI"
    )


def test_le_search_tns_ne_boucle_pas_sans_espace():
    """Le quota TNS est une fenêtre glissante de 60 s : une boucle de
    get/object sans espace entre les appels se fait amputer en silence,
    sans un seul log d'erreur."""
    from sentinelle.modules.cosmos_violent import cosmos_service

    corps = _corps_de_fonction(
        cosmos_service.__file__, "fetch_tns").replace(" ", "")
    assert "time.sleep(TNS_ESPACE_S)" in corps, (
        "chaque get/object doit etre espace de TNS_ESPACE_S"
    )
    assert cosmos_service.TNS_ESPACE_S > 0
