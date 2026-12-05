#!/usr/bin/env bash
# Construit le paquet portable hors ligne (Helios 300, Windows 11, 16 Go).
# Aucun code du projet Amont : Python, roues, poids, ClickHouse, kit, données.
set -u
P="D:/data/hackathon-mistral-amont/paquet-portable"
A="D:/Kerval/lab/ops/2026-12-04-hackathon-amont"
HUB="D:/tools/cache/huggingface/hub"
mkdir -p "$P"/{python,wheelhouse,wheelhouse-torch-cpu,wheelhouse-torch-cu126,clickhouse,models/hub,models-tier2/hub,data,scripts}
step(){ echo "== $1 $(date -u +%H:%M:%S)"; }

step "python 3.13 relocatable"
uv python install 3.13 --install-dir "$P/python" ; echo "rc=$?"
cp "/c/Program Files/AI-Tools/bin/uv.exe" "$P/" ; echo "rc uv=$?"

step "timestral wheel a534bdbd"
uvx --python 3.13 pip wheel --no-deps -w "$P/wheelhouse" "git+https://github.com/mistralai/timestral.git@a534bdbd244d64f3d9d743f46c7bf6fc330ed4ff" ; echo "rc=$?"

step "roues communes cp313 win_amd64"
uvx --python 3.13 pip download --only-binary=:all: --platform win_amd64 --python-version 3.13 -d "$P/wheelhouse" \
  "huggingface_hub>=0.23" "numpy>=1.24" "safetensors>=0.4" pandas pyarrow polars \
  streamlit fastapi uvicorn httpx python-dotenv jinja2 plotly altair \
  langfuse mistralai clickhouse-connect pymodbus pyserial \
  transformers tokenizers sentencepiece accelerate ; echo "rc=$?"

step "torch cpu"
uvx --python 3.13 pip download --only-binary=:all: --platform win_amd64 --python-version 3.13 -d "$P/wheelhouse-torch-cpu" \
  --index-url https://download.pytorch.org/whl/cpu torch ; echo "rc=$?"
step "torch cu126"
uvx --python 3.13 pip download --only-binary=:all: --platform win_amd64 --python-version 3.13 -d "$P/wheelhouse-torch-cu126" \
  --index-url https://download.pytorch.org/whl/cu126 torch ; echo "rc=$?"

step "chdb windows ?"
mkdir -p "$P/_probe-chdb"
uvx --python 3.13 pip download --no-deps --only-binary=:all: --platform win_amd64 --python-version 3.13 -d "$P/_probe-chdb" chdb ; echo "rc chdb_win=$?"

step "kit clickhouse-timeseries-ai"
git clone --depth 1 https://github.com/ClickHouse/clickhouse-timeseries-ai "$P/kit" ; echo "rc=$?"
git -C "$P/kit" log -1 --format='%H %cI' 2>/dev/null

step "clickhouse linux binaire (WSL)"
TAG=$(gh api repos/ClickHouse/ClickHouse/releases/latest --jq .tag_name 2>/dev/null)
echo "tag=$TAG"
VER=${TAG#v}; VER=${VER%-*}
if [ -n "$TAG" ]; then
  curl -fL --retry 3 -o "$P/clickhouse/clickhouse-common-static-$VER-amd64.tgz" \
    "https://github.com/ClickHouse/ClickHouse/releases/download/$TAG/clickhouse-common-static-$VER-amd64.tgz" ; echo "rc=$?"
fi

step "modeles tier 1 (Timestral)"
for m in Timestral-123M Timestral-209M Timestral-28M Timestral-5M; do cp -r "$HUB/models--mistralai--$m" "$P/models/hub/" ; echo "rc $m=$?"; done
step "modeles tier 2 (Embed-1B, Shieldstral)"
for m in Mistral-Multimodal-Embed-1B Shieldstral-1.0-3B; do cp -r "$HUB/models--mistralai--$m" "$P/models-tier2/hub/" ; echo "rc $m=$?"; done

step "donnees"
cp -r "$A/data/genissiat-tr" "$A/data/vouglans-tr" "$A/data/villerest-tr" "$A/data/vigicrues" "$P/data/" ; echo "rc=$?"
cp "$A/killtest/result_k_123M.json" "$A/killtest/RESULTATS-K-FRANCE.md" "$P/data/" ; echo "rc=$?"

step "tailles"
du -sh "$P"/* 2>/dev/null
ls "$P/wheelhouse" | wc -l
echo "FIN $(date -u +%H:%M:%S)"
