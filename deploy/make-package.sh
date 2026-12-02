#!/bin/sh
# Byg en opdateringspakke (til OTA under System › Opdatering, eller scp + install.sh) af det der er COMMITTET:
#   sh deploy/make-package.sh            → scada-<version>-b<build>.tar i projektets rod
#   SCADA_SIGNING_KEY=<privat nøgle> sh deploy/make-package.sh   → også scada-<version>-b<build>.tar.sig (SIK-4, deploy/sign-package.sh)
# git archive giver LF-linjeskift uanset arbejdsmappen; frontend bygges først og lægges med som frontend/dist.
# De låste Python-biblioteker (backend/requirements.lock, SIK-8) lægges med som hjul i wheels/ — til x86_64 og aarch64, Python 3.13
# (deploy/fetch-wheels.sh). Mangler et hjul, fejler bygningen her og ikke på anlægget. PY= vælger Python med pip (standard: backend/.venv).
set -eu
cd "$(dirname "$0")/.."
# Ucommittede ændringer = fejl: pakken ville få HEAD's backend og version.json, men arbejdsmappens frontend (BUGS.md v2.5.2)
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "Fejl: der er ucommittede ændringer — commit først (pakken bygges af det der er committet)." >&2
    git status --short --untracked-files=no >&2
    exit 1
fi
# Hjælperens LLM-manual kompileres af serveren ud fra manualen; tillæggene (frontend/src/manual/llm) skal passe til den
PY_DEFAULT=backend/.venv/Scripts/python.exe; [ -x "$PY_DEFAULT" ] || PY_DEFAULT=backend/.venv/bin/python
if [ -x "$PY_DEFAULT" ]; then (cd backend && "../$PY_DEFAULT" -m app.services.manual_compiler --check); fi
(cd frontend && npm run build)
VERSION=$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' version.json)
BUILD=$(sed -n 's/.*"build": *"\([^"]*\)".*/\1/p' version.json)
OUT="scada-$VERSION-b$BUILD.tar"
WTMP=$(mktemp -d)
trap 'rm -rf "$WTMP"' EXIT INT TERM
if [ -z "${PY:-}" ]; then
    if [ -x "$PY_DEFAULT" ]; then PY=$PY_DEFAULT; else PY=python3; fi
fi
# låsen fra HEAD (ikke arbejdsmappen): pakken skal passe til det committede
git show HEAD:backend/requirements.lock > "$WTMP/requirements.lock"
PY=$PY sh deploy/fetch-wheels.sh "$WTMP/requirements.lock" "$WTMP/wheels"
# Ét samlet pax-arkiv: hjulenes navne er over 100 tegn, som ustar-formatet fra git archive ikke kan rumme — og tar -r beholder
# arkivets format. Derfor pakkes alt ud i en mappe og pakkes samlet (git archive bevarer LF og commit-tid, også på version.json).
mkdir "$WTMP/stage"
git archive --format=tar --prefix=scada/ HEAD | tar --force-local -xf - -C "$WTMP/stage"
mkdir -p "$WTMP/stage/scada/frontend"
cp -rp frontend/dist "$WTMP/stage/scada/frontend/"
cp -rp "$WTMP/wheels" "$WTMP/stage/scada/"
tar --force-local --format=pax --owner=0 --group=0 --numeric-owner -cf "$OUT" -C "$WTMP/stage" scada
echo "Pakke: $OUT ($(wc -c < "$OUT") bytes)"
command -v sha256sum >/dev/null && sha256sum "$OUT" || true
# Udgiverens signatur (SIK-4): SCADA_SIGNING_KEY = stien til den private nøgle (aldrig i repoet). En gammel .sig må aldrig blive
# liggende ved siden af en ny pakke med samme navn.
rm -f "$OUT.sig"
if [ -n "${SCADA_SIGNING_KEY:-}" ]; then
    sh deploy/sign-package.sh "$OUT" ota
else
    echo "ADVARSEL: SCADA_SIGNING_KEY er ikke sat — usigneret pakke — kan kun installeres på en ny maskine eller med allow-unsigned" >&2
fi
