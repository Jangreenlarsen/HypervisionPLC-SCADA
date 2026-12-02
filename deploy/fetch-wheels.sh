#!/bin/sh
# Hent de låste Python-biblioteker som hjul (SIK-8) til OTA-pakken — for begge arkitekturer, så install.sh kan installere
# offline med --no-index --require-hashes (deploy/install.sh). Bruges af make-package.sh; kan også køres alene:
#   sh deploy/fetch-wheels.sh backend/requirements.lock <udmappe>
#
# Virker fra Git Bash på Windows (backend/.venv/Scripts/python.exe) og på Linux: pip henter hjul til en ANDEN platform
# (--platform/--python-version), så maskinen, der bygger pakken, behøver ikke være en Pi. Mangler et hjul (fx et bibliotek der
# kun findes som kildekode til aarch64), fejler scriptet her — på udviklingsmaskinen, ikke på anlægget.
# Målet er Python 3.13 (Debian 13 / Raspberry Pi OS trixie, glibc 2.41): manylinux-hjul op til glibc 2.41 kan bruges.
set -eu
LOCK=${1:?Brug: fetch-wheels.sh <requirements.lock> <udmappe>}
OUT=${2:?Brug: fetch-wheels.sh <requirements.lock> <udmappe>}
ROOT=$(cd "$(dirname "$0")/.." && pwd)
PY=${PY:-}
if [ -z "$PY" ]; then
    for p in "$ROOT/backend/.venv/Scripts/python.exe" "$ROOT/backend/.venv/bin/python"; do
        if [ -x "$p" ]; then PY=$p; break; fi
    done
fi
PY=${PY:-python3}
[ -f "$LOCK" ] || { echo "Fejl: låsefilen $LOCK findes ikke" >&2; exit 1; }

# Pakkenavne i låsefilen (normaliseret som i hjulenes filnavne: små bogstaver, - og . som _)
norm() { tr 'A-Z.-' 'a-z__'; }
NAMES=$(sed -n 's/^\([A-Za-z0-9][A-Za-z0-9._-]*\)==.*/\1/p' "$LOCK" | norm | sort -u)
COUNT=$(printf '%s\n' "$NAMES" | grep -c .)
[ "$COUNT" -gt 0 ] || { echo "Fejl: ingen pakker i $LOCK" >&2; exit 1; }

mkdir -p "$OUT"
for ARCH in x86_64 aarch64; do
    D="$OUT/.$ARCH"
    rm -rf "$D"
    mkdir -p "$D"
    set --
    # nyeste glibc først: pip vælger det første passende hjul i denne rækkefølge
    for T in manylinux_2_41 manylinux_2_40 manylinux_2_39 manylinux_2_38 manylinux_2_36 manylinux_2_35 manylinux_2_34 \
             manylinux_2_31 manylinux_2_28 manylinux_2_27 manylinux_2_26 manylinux_2_24 manylinux_2_17 manylinux2014; do
        set -- "$@" --platform "${T}_$ARCH"
    done
    echo "== Hjul til $ARCH (Python 3.13)"
    "$PY" -m pip download -q --disable-pip-version-check --require-hashes --only-binary=:all: --no-deps \
        --python-version 3.13 --implementation cp --abi cp313 --abi abi3 --abi none "$@" \
        -r "$LOCK" -d "$D" || { echo "Fejl: hjulene til $ARCH kunne ikke hentes (se ovenfor)" >&2; exit 1; }
    # Hver låst pakke skal have præcis ét hjul til arkitekturen (ren Python: none-any)
    for N in $NAMES; do
        n=0
        for f in "$D"/*.whl; do
            [ -f "$f" ] || continue
            b=$(basename "$f" | sed 's/-.*//' | norm)
            [ "$b" = "$N" ] && n=$((n + 1))
        done
        [ "$n" -eq 1 ] || { echo "Fejl: $N har $n hjul til $ARCH (forventet 1)" >&2; exit 1; }
    done
    for f in "$D"/*.whl; do
        case "$(basename "$f")" in
            *-none-any.whl|*"_$ARCH.whl") ;;
            *) echo "Fejl: $(basename "$f") passer ikke til $ARCH" >&2; exit 1 ;;
        esac
    done
    mv -f "$D"/*.whl "$OUT/"
    rmdir "$D"
done
echo "Hjul: $(ls "$OUT"/*.whl | wc -l | tr -d ' ') filer til $COUNT pakker (x86_64 + aarch64)"
