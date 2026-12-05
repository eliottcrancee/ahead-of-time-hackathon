# Script de la démo — Amont (3 minutes)

Format de la slide 28 : question ou incident → plan de l'orchestrateur → SQL et appel Timestral → décision avec sa fourchette → trace Langfuse du même run. On y ajoute le backtest (règle « Show one backtest ») et l'arrêt avant action (règle « Nothing touches the real world »).

Les crochets `[…]` sont des chiffres à remplir après mesure. Ne rien annoncer qui ne soit pas lu à l'écran.

| Temps | À l'écran | À dire |
|---|---|---|
| 0:00–0:20 | Titre, une carte du Rhône ou le schéma des 4 agents | « Amont : un copilote pour l'opérateur d'un barrage, quand une crue et une cyberattaque sur les automates arrivent en même temps. Timestral prévoit, les agents trient, l'humain décide. » |
| 0:20–0:50 | Déclencheur : une attaque étiquetée de HAI (`test1`) ; plan de l'orchestrateur Large 4 et agent de chaque étape | « Voici une attaque étiquetée. Large 4 choisit les capteurs à regarder et délègue : Données, Prévision, Critique, Rédacteur. » |
| 0:50–1:20 | La requête SQL, puis l'appel Timestral et la table des prévisions dans ClickHouse | « L'agent Données lit l'historique en SQL. Timestral prévoit q10, q50, q90 ; chaque prévision est rangée avec son heure et la taille du modèle. » |
| 1:20–1:50 | Le backtest : prévision contre mesure sur une période jamais vue | « Backtest sur données jamais vues : erreur de `[X]`, `[Y] %` des mesures dans la bande q10–q90, `[Z]` attaques détectées sur `[N]`. » |
| 1:50–2:20 | La recommandation du Rédacteur avec q50 et q90 côte à côte, puis le clic de l'opérateur | « Sain, attaque probable ou à vérifier sur place, avec la fourchette. Rien ne part sans clic : j'appuie sur `[Oui / Non / Vérifier sur place]`. » |
| 2:20–2:50 | Langfuse : la trace de ce run, latence, coût, score d'évaluation (le clic) | « La trace de ce passage : chaque prompt, chaque requête SQL, `[X]` s de latence, `[Y]` € de coût, et le clic enregistré comme score. » |
| 2:50–3:00 | Fin sur le titre | « Ce qui est nouveau est dans BUILT-BEFORE.md. Les limites sont dites : montée de crue ratée à 12 h, capteurs gelés peu détectés par le simple écart. » |

## Variante si le temps le permet (déroulé de `docs/STACK-ET-PROJET.md` §1)

1. Attaque étiquetée de HAI (`test1`), avec le score de détection mesuré.
2. Crue réelle du 22 novembre 2026 (Hub'Eau), sans attaque : « sain », manœuvre proposée avec sa marge.
3. Même heure, capteur de Surjoux gelé par une attaque **simulée** : « attaque probable » ou « à vérifier ». À dire explicitement : l'attaque est simulée, Génissiat n'en a subi aucune.

À 3 minutes, garder le point 1 et le point 3 ; couper le point 2 en premier.

## Chiffres déjà mesurés, citables (source : `docs/STACK-ET-PROJET.md` §6)

- Hub'Eau, 9 débits français, 1 à 6 h : l'erreur du 123M vaut 0,941 fois celle de la persistance (seuil fixé 0,95, passé de peu) ; le 28M fait 0,974 et échoue.
- Chautagne, 22 novembre : montée de crue ratée à 12 h (363 m³/s d'erreur contre 338 pour la persistance).
- Capteurs gelés : l'écart simple n'en repère que 25 sur 295 (8 %).

Aucun chiffre HAI (taille de modèle, détection, bande) n'est encore mesuré : à remplir après le backtest du binôme données.

## Avant d'appuyer sur Enregistrer

- Une seule prise de secours enregistrée avant la prise finale.
- Chaque `[…]` est remplacé par une valeur lue à l'écran.
- Le plan montre le même run que la trace Langfuse affichée à 2:20.
