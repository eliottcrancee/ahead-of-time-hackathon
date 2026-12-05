# Paquet portable hors ligne, hackathon du 5 décembre 2026

Ce dossier installe tout l'outillage sans réseau sur un PC Windows 11 : Python 3.13, torch, Timestral et ses poids, les dépendances du kit ClickHouse, le binaire ClickHouse pour WSL et les données publiques Hub'Eau. Il ne contient **aucun code du projet**. Ni clé, ni compte, ni mot de passe.

Vérifié le 4 décembre 2026 sur le PC fixe : installation hors ligne réussie, prévision Timestral-123M sur CPU en 0,1 s.

## Ordre d'usage sur le portable

1. Copier le dossier entier sur un disque local, par exemple `C:\amont\paquet-portable`. Il faut environ 20 Go libres.
2. Diagnostic, en lecture seule. Il écrit un rapport texte dans `scripts\` et dit quel torch et quel ClickHouse prendre :
   `powershell -ExecutionPolicy Bypass -File C:\amont\paquet-portable\scripts\diagnostic_portable.ps1`
3. Installation de l'environnement Python dans `venv\`. Le script choisit seul les roues CUDA si une carte NVIDIA est vue. Ajouter `-Cpu` pour forcer le CPU :
   `powershell -ExecutionPolicy Bypass -File C:\amont\paquet-portable\scripts\installer_paquet.ps1`
   Il finit par une prévision de contrôle sur l'entrée de Chautagne. Il doit afficher une ligne qui commence par `OK mistralai/Timestral-123M`.
4. Test de la clé Mistral, une fois la clé reçue. La clé est tapée à la main, jamais enregistrée :
   `powershell -ExecutionPolicy Bypass -File C:\amont\paquet-portable\scripts\test_cle_mistral.ps1`

Dans chaque nouvelle fenêtre, avant Python : `$env:HF_HOME = 'C:\amont\paquet-portable\models'; $env:HF_HUB_OFFLINE = '1'`

## Contenu

| Dossier | Contenu |
|---|---|
| `python\`, `uv.exe` | Python 3.13.18 autonome et l'outil uv |
| `wheelhouse\` | Timestral 1.0.0 (commit a534bdbd) et 24 bibliothèques pour Python 3.13 Windows |
| `wheelhouse-torch-cpu\`, `wheelhouse-torch-cu126\` | torch 2.15.0, version CPU et version CUDA 12.6 |
| `wheelhouse-kit\`, `kit\` | Kit ClickHouse « clickhouse-timeseries-ai » cloné le 4 décembre, et ses dépendances, dont torch 2.14.1 CPU |
| `clickhouse\` | Binaire Linux ClickHouse 26.9.46.12, à lancer dans WSL |
| `models\hub\` | Poids Timestral 5M, 28M, 123M et 209M |
| `models-tier2\hub\` | Facultatif : Shieldstral 3B et Mistral-Multimodal-Embed-1B, 15 Go |
| `data\` | Séries Hub'Eau temps réel de Génissiat, Vouglans et Villerest, fiches Vigicrues, résultats du test du 4 décembre |
| `scripts\` | Diagnostic, installation, contrôle Timestral, test de clé |

## Kit ClickHouse en mode hôte

Le kit veut torch 2.14.1 alors que `venv\` a torch 2.15.0. Il lui faut donc un environnement à part. Le fichier `kit\requirements-kit-windows.txt` vient du verrou du kit ; la ligne Timestral y pointe vers la roue du paquet au lieu de GitHub. Testé hors ligne le 4 décembre : installation réussie.

```
C:\amont\paquet-portable\uv.exe venv --python C:\amont\paquet-portable\python\cpython-3.13.18-windows-x86_64-none\python.exe C:\amont\paquet-portable\venv-kit
C:\amont\paquet-portable\uv.exe pip install --python C:\amont\paquet-portable\venv-kit\Scripts\python.exe --offline --no-index --find-links C:\amont\paquet-portable\wheelhouse-kit --find-links C:\amont\paquet-portable\wheelhouse -r C:\amont\paquet-portable\kit\requirements-kit-windows.txt
```

Le lancement du serveur du kit n'a pas été testé.

## ClickHouse dans WSL

Dans WSL, extraire l'archive. Le chemin Windows `C:\` se lit `/mnt/c/` dans WSL :
`tar xzf /mnt/c/amont/paquet-portable/clickhouse/clickhouse-common-static-26.9.46.12-amd64.tgz -C ~`
Le binaire extrait se trouve dans `~/clickhouse-common-static-26.9.46.12/usr/bin/clickhouse`. Non testé sur le portable.

## Intégrité

`MANIFEST-sha256.txt` liste l'empreinte SHA-256 de chaque fichier. Contrôle sous Git Bash ou WSL, depuis ce dossier : `sha256sum -c MANIFEST-sha256.txt --quiet`.

Le dossier `_probe-chdb\` est un reste de test sans usage. Il peut être supprimé.

`python\cpython-3.13-windows-x86_64-none` est un raccourci de dossier vers un chemin du PC fixe. Après copie, il peut être cassé : c'est sans effet, les scripts prennent `cpython-3.13.18-windows-x86_64-none`.
