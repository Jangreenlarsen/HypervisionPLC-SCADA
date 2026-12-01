#!/bin/sh
# Byg en opdateringspakke (til OTA under System › Opdatering, eller scp + install.sh) af det der er COMMITTET:
#   sh deploy/make-package.sh            → scada-<version>-b<build>.tar i projektets rod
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
git archive --format=tar --prefix=scada/ HEAD > "$OUT"
tar --force-local -rf "$OUT" --transform 's,^,scada/,' frontend/dist
tar --force-local -rf "$OUT" -C "$WTMP" --transform 's,^,scada/,' wheels
echo "Pakke: $OUT ($(wc -c < "$OUT") bytes)"
command -v sha256sum >/dev/null && sha256sum "$OUT" || true
