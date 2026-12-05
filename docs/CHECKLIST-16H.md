# Checklist 16:00 — Amont

État du dépôt relevé au commit `06cffb9` (5 déc., 14:21), sur `origin/main` et `origin/docs-built-before`. Aucune autre branche distante. Ce qui est coché existe dans le dépôt ; le reste n'y est pas.

## 1. À rendre à 16:00 (hard stop, slides 28 et 29)

- [ ] **Dépôt GitHub** : `github.com/eliottcrancee/ahead-of-time-hackathon`. `main` est en retard sur `docs-built-before` (BUILT-BEFORE, STACK-ET-PROJET, prep/) : fusionner avant 15:45 pour que le jury voie tout sur la branche par défaut.
- [ ] **Vidéo de démo** : 3 minutes visées (choix de l'équipe, la durée officielle n'est pas fixée). Script : `docs/DEMO-SCRIPT.md`.
- [ ] **Lien du projet Langfuse** : un seul projet d'équipe, tous les membres invités, lien copié depuis l'interface.
- [ ] Aucun secret dans le dépôt (`.env` est dans `.gitignore`) ; vérifier `git log -p` sur les clés avant de pousser.

## 2. Ce que le jury vérifie à chaque démo (slide 29)

- [ ] Les prévisions viennent de **Timestral** (pas d'un autre modèle).
- [ ] Chaque passage d'agent a une **trace Langfuse**.

## 3. État par critère du barème (100 pts)

| Critère | Pts | Déjà dans le dépôt | Manque |
|---|---:|---|---|
| Qualité prévision et prescription | 25 | [x] `demo_timestral.py` : 28M sur `test1`, `P3_LIT01`, 15 min tenues à l'écart, MAE. [x] Test Hub'Eau 28M/123M vs persistance (`prep/killtest/`) | [ ] Backtest rolling-origin sur données non vues, avec la part de mesures dans la bande q10–q90 (piège 6). [ ] Taille de modèle choisie sur HAI |
| Design multi-agents | 25 | rien | [ ] Orchestrateur Large 4 + Données → Prévision → Critique → Rédacteur. [ ] Arrêt avant action : boutons Oui / Non / Vérifier sur place |
| Observabilité et évaluation | 20 | dépendance `langfuse` dans `pyproject.toml` | [ ] Code `@observe` sur chaque agent. [ ] Au moins 1 score d'évaluation. [ ] Coût par run (`usage_details`) |
| ClickHouse à l'échelle | 15 | [x] `ingest_hai.py` : table `hai_23_05`, 1 180 800 lignes, 86 capteurs | [ ] Table des prévisions (heure de calcul, taille du modèle, médiane, bande). [ ] Beaucoup de séries prévues par lot. [ ] Table Hub'Eau. [ ] Table d'état HITL |
| Décision et impact | 15 | rien | [ ] Recommandation d'opérateur avec q50 et q90 côte à côte |

Écran : `fastapi` et `uvicorn` ne sont pas dans `pyproject.toml` alors que la page FastAPI est décidée.

## 4. Tranche minimale qui touche les cinq critères

Une seule chaîne de bout en bout vaut mieux que cinq morceaux (« evidence beats polish ») :

1. Une attaque étiquetée de `test1` (fenêtres exactes dans `docs/HAI_DATASET.md`).
2. Agent Données : requête SQL dans ClickHouse.
3. Agent Prévision : Timestral, résultat rangé dans ClickHouse avec heure et taille du modèle.
4. Agent Critique : compare mesure et bande, sur des chiffres.
5. Agent Rédacteur : Large 4 écrit la recommandation et attend le clic.
6. Tout tracé dans Langfuse ; le clic devient un score ; le coût du run est affiché.
7. Un backtest chiffré sur `test1`, avec le taux de détection des attaques étiquetées.

## 5. Calendrier (repères officiels et décidés)

- 15:00 : dernier point d'équipe de 5 min.
- 15:45 : **gel du code**. Après, seulement la vidéo, les liens et la fusion sur `main`.
- 15:45–15:55 : enregistrement de la vidéo, avec un enregistrement de secours de la même démo.
- 15:55 : dépôt (marge de 5 min avant le hard stop).

## 6. Avant d'enregistrer

- [ ] Onglets ouverts : requête SQL, forecast avec q10/q50/q90, trace Langfuse du même run, table des prévisions.
- [ ] Aucun mot de passe visible à l'écran (clés, `.env`, mot de passe du Wi-Fi des slides).
- [ ] Port 443 pour ClickHouse Cloud ; Timestral en local sur CPU (pas d'appel depuis le SQL de Cloud).
- [ ] Limites dites telles quelles : montée de crue ratée à 12 h à Chautagne, détection naïve des capteurs gelés à 8 % (`docs/STACK-ET-PROJET.md` §6).
