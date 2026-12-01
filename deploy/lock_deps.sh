#!/bin/sh
# Lås Python-bibliotekerne (SIK-8): backend/requirements.txt (intervallerne, redigeres i hånden) → backend/requirements.lock
# (nøjagtige versioner af alt, også det transitive, med SHA256 for hver fil). Låsen bruges af make-package.sh (hjulene i pakken)
# og install.sh (--no-index --require-hashes).
#
# Køres KUN på Linux med Python 3.13 (målet: Debian 13 / Raspberry Pi OS trixie) — låsen afhænger af platform og Python-version.
# På Windows: brug CI (workflow_dispatch på CI-workflowet → artefaktet requirements-lock).
#
#   sh deploy/lock_deps.sh             skriv låsen; eksisterende versioner beholdes (kun det nødvendige ændres)
#   sh deploy/lock_deps.sh --upgrade   alle biblioteker til nyeste version inden for intervallerne (bevidst skridt — test bagefter)
#   sh deploy/lock_deps.sh --check     ændr intet: fejl, hvis låsen ikke passer til requirements.txt, eller den ikke kan installeres
#
# pip-tools installeres i et midlertidigt venv (kun udvikling/CI — aldrig i pakken). Miljøvariablen PYTHON vælger fortolkeren.
set -eu
cd "$(dirname "$0")/../backend"
MODE=${1:-write}
case "$MODE" in write|--upgrade|--check) ;; *) echo "Brug: lock_deps.sh [--upgrade|--check]" >&2; exit 2 ;; esac
PY=${PYTHON:-python3.13}
command -v "$PY" >/dev/null 2>&1 || { echo "Fejl: $PY findes ikke — låsen skal laves med Python 3.13 på Linux" >&2; exit 1; }
[ "$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')" = 3.13 ] || { echo "Fejl: $PY er ikke Python 3.13" >&2; exit 1; }
[ "$(uname -s)" = Linux ] || { echo "Fejl: låsen skal laves på Linux (målplatformen)" >&2; exit 1; }
PIPTOOLS=${PIP_TOOLS:-pip-tools>=7.4,<8}

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT INT TERM
"$PY" -m venv "$TMP/venv"
"$TMP/venv/bin/python" -m pip install -q --disable-pip-version-check "$PIPTOOLS"
# Samme flag og samme filnavne som i låsefilens hoved (kørt i backend/), så filen kan sammenlignes ord for ord
compile() { # mappe, ekstra flag …
    d=$1; shift
    (cd "$d" && "$TMP/venv/bin/pip-compile" -q --allow-unsafe --generate-hashes --no-emit-index-url --strip-extras "$@" \
        --output-file=requirements.lock requirements.txt)
}

if [ "$MODE" = --check ]; then
    # 1) låsen kan installeres som den er (alle hashes og afhængigheder) og er konsistent
    "$PY" -m venv "$TMP/check"
    "$TMP/check/bin/python" -m pip install -q --disable-pip-version-check --require-hashes --no-deps -r requirements.lock
    "$TMP/check/bin/python" -m pip check
    # 2) pip-compile uden --upgrade beholder låsens versioner: samme pakker og versioner = intet i requirements.txt mangler eller er i
    #    modstrid. Kun linjerne navn==version sammenlignes — hashes er bevist af installationen ovenfor (nye filer på PyPI for en
    #    eksisterende version må ikke få tjekket til at fejle), og kommentarer (# via …) er uden betydning.
    mkdir "$TMP/c"
    cp requirements.txt requirements.lock "$TMP/c/"
    compile "$TMP/c"
    pins() { tr -d '\r' < "$1" | sed -n 's/^\([A-Za-z0-9][A-Za-z0-9._-]*==[^ \\]*\).*/\1/p' | tr 'A-Z' 'a-z' | sort; }
    pins requirements.lock > "$TMP/pins.old"
    pins "$TMP/c/requirements.lock" > "$TMP/pins.new"
    [ -s "$TMP/pins.old" ] || { echo "::error::ingen navn==version-linjer i requirements.lock" >&2; exit 1; }
    if ! diff -u "$TMP/pins.old" "$TMP/pins.new"; then
        echo "::error::backend/requirements.lock passer ikke til requirements.txt — kør CI-workflowet manuelt (workflow_dispatch) og brug artefaktet requirements-lock, eller 'sh deploy/lock_deps.sh' på Linux/Python 3.13" >&2
        exit 1
    fi
    echo "OK: requirements.lock passer til requirements.txt og kan installeres ($(grep -c '^[a-zA-Z0-9].*==' requirements.lock) pakker)"
    exit 0
fi

if [ "$MODE" = --upgrade ]; then compile . --upgrade; else compile .; fi
echo "Skrevet: backend/requirements.lock ($(grep -c '^[a-zA-Z0-9].*==' requirements.lock) pakker)"
