# Test K : France, barrages (04/12/2026 soir)

**Timestral-123M survit, de peu.** Sur 9 débits français, son erreur médiane vaut 0,941 fois celle de la persistance. Le seuil est 0,95.
**Timestral-28M meurt** : 0,974.
Sur le groupe Génissiat, le 123M gagne nettement : 0,842, 3 stations sur 3.
⚠️ Il ne voit pas venir la crue 11 h avant. Il suit mieux la montée dans les 6 dernières heures.
Le détecteur de capteur truqué reste faible : un capteur figé n'est vu que 8 fois sur 100.

Règle écrite en tête de `test_k_france.py` avant le premier calcul. Chiffres : `result_k_123M.json`, `result_k_28M.json`.

## 1. Données
- Hub'Eau temps réel, débits sauvés le 04/12 vers 22:28, grille horaire UTC du 05/11 au 04/12 21:00, 717 heures.
- Données gelées : sha256, nombre de lignes et dates de chaque CSV dans le JSON.
- 9 séries, 3 barrages :
  - Génissiat : Pougny en amont, Surjoux en aval proche, Entrant Chautagne plus loin, qui reçoit aussi le Fier.
  - Vouglans : Pont-de-Poitte en amont, Pont-d'Ain loin en aval, rôle estimé.
  - Villerest : Grangent, Montrond, sortie du barrage, aval.
- Cibles notées du 16/11 au 04/12. Calage du détecteur du 06/11 au 15/11.
- Aucune prévision non finie, aucune cellule perdue.

## 2. Prévision, horizons 1 à 6 h, origines toutes les 3 h
| Ratio médian, N = 9 | 123M | 28M |
|---|---|---|
| Persistance, la vraie barre | **0,941** | 0,974 |
| Même heure la veille | 0,349 | 0,362 |
| Médiane même heure, 7 jours | 0,173 | 0,165 |
| Même heure, 7 jours avant | 0,121 | 0,122 |

- Le 123M bat la persistance sur 6 séries sur 9. Il perd sur 3 séries de Villerest, débit calme et régulé.
- Par groupe, contre la persistance : Génissiat 0,842, Vouglans 0,799 pour 2 séries seulement, Villerest 1,022.
- Marge du verdict : 0,009 sous le seuil. Résultat fragile.

## 3. Crue du 22-23/11, information seulement
- Origines horaires du 21/11 12:00 au 24/11 00:00 UTC, horizons 1 à 12 h, 5 séries.
- Ratio médian contre la persistance : 0,928 pour le 123M, 0,923 pour le 28M.
- Par série, 123M : Pougny 0,70 ; Surjoux 0,98 ; Chautagne 0,99 ; Pont-de-Poitte 0,72 ; Pont-d'Ain 0,93.
- Pointe de Chautagne, 1 560 m³/s le 23/11 à 03:00 UTC :

| Avance | 123M | Persistance |
|---|---|---|
| 6 h | 1 433 | 1 330 |
| 3 h | 1 573 | 1 480 |
| 1 h | 1 578 | 1 550 |

- Cas montré par le run Astra, choisi après coup : dernière valeur 996 m³/s le 22/11 à 15:00.
  - Le 123M prévoit un débit plat puis en baisse, vers 935 m³/s.
  - Erreur moyenne : 363 m³/s pour le 123M, 338 pour la persistance. Le modèle perd.

## 4. Détection, résidu à 6 h, seuil au 99e centile du calage
| 9 séries | 123M | Persistance |
|---|---|---|
| Capteur figé 6 h | 25 / 295, 8 % | 24 / 295, 8 % |
| Lâcher +50 % 3 h | 160 / 296, 54 % | 121 / 296, 41 % |
| Fausses alertes par semaine et série | 2,6 | 2,1 |

## 5. Ce que ça change pour le pitch
- Dire : Timestral suit le débit mieux que « rien ne bouge » à 1-6 h, surtout sur le Rhône.
- Ne pas dire : Timestral annonce la crue 12 h avant. C'est faux sur le cas du 22/11.
- L'alerte précoce doit venir d'ailleurs : propagation de Pougny et Surjoux vers Chautagne, pluie, débit du Fier.
- Le capteur truqué doit être trouvé par la cohérence entre stations amont et aval, pas par Timestral seul.

## Annexe
- Checkpoints : `mistralai/Timestral-123M@5a147287addda85f6acd8da3fb8858fe9af7e8f7`, `mistralai/Timestral-28M@49b26409ac87b5935539a5d8ffe7f397b720db47`, GPU RTX 3070, `HF_HUB_OFFLINE=1`.
- Durée : 36 s pour le 123M, 24 s pour le 28M.
- Venv : `D:/data/hackathon-mistral-amont/tsvenv`, paquet `timestral` 1.0.0, commit git a534bdbd.
- Rejouer : `HF_HOME=D:/tools/cache/huggingface HF_HUB_OFFLINE=1 <venv>/Scripts/python.exe -I -X utf8 test_k_france.py <dossier data> mistralai/Timestral-123M 5a147287addda85f6acd8da3fb8858fe9af7e8f7 result_k_123M.json`
- Écarts au test J : pas de médiane sur 4 semaines, faute d'historique. Verdict sur toutes les séries, car les rôles amont et aval sont incertains sur des fleuves équipés en chaîne.
