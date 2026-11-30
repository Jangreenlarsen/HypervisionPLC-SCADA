#!/bin/sh
# Installér en opdateringspakke som SCADA-tjenesten har klargjort (OTA). Køres som ROOT af systemd
# (hypervisionplc-scada-update.service, udløst af .path-enheden når apply.request findes) — aldrig direkte af tjenesten.
#
# Kopieres af install.sh til /usr/local/lib/hypervisionplc-scada/ — UDEN FOR programmappen, som installationen erstatter.
#
# SIKKERHED: Tjenesten (brugeren 'scada') ejer <data>/updates og kan lægge hvad som helst dér, også symlinks, hardlinks og FIFO'er,
# og kan bytte en fil ud, mens root arbejder med den. Derfor (samme mønster som apply-config.sh og apply-llm.sh):
#   * root skriver status og log KUN i sin egen mappe $W (root:scada, 2750 og filer 0640: tjenesten kan læse, ikke skrive) — aldrig i
#     <data>/updates; er <data>/updates selv et symlink, rører vi intet (hverken flytter eller sletter);
#   * anmodningen OG pakken FLYTTES (mv, ikke kopi) ind i $W, før de bruges; symlinks, hardlinks og andet end almindelige filer afvises;
#   * anmodningen læses ÉN gang ind i en variabel, og hvert felt valideres med et fast mønster, før det bruges eller logges —
#     ingen rå værdi fra anmodningen når loggen, statusfilen eller et shell;
#   * pakken KOPIERES til en root-ejet fil, og SHA256 beregnes af præcis de bytes, der skrives i kopien (tjenesten kan stadig have
#     filen åben efter flytningen: samme inode) — udpakning og installation sker kun fra kopien. Det lukker TOCTOU mellem kontrol og brug.
# Afgrænsning: kontrolsummen binder mod udskiftning mellem kontrol og brug, ikke mod en kompromitteret tjeneste, der selv leverer både
# pakke og kontrolsum (det kræver signerede pakker).
#
# Trin: flyt anmodningen ind → valider felterne → flyt og kopiér pakken → kontrollér kontrolsummen → pak ud → gem forrige kode →
# kør install.sh --update → tjek /api/health (skal melde den nye version) → ved fejl: rul tilbage.
# Status: $W/status.json, log: $W/update.log (tjenesten falder tilbage til <data>/updates/ for ældre versioners hjælper).
#
# Til test kan mapper overstyres: DATA, STATE, APP, ENVFILE.
set -u
set -f
export PATH="/usr/local/sbin:/usr/sbin:/sbin:/usr/local/bin:/usr/bin:/bin"

APP=${APP:-/opt/hypervisionplc-scada}
DATA=${DATA:-/var/lib/hypervisionplc-scada}
W=${STATE:-/var/lib/hypervisionplc-scada-update}
U=$DATA/updates
REQ=$U/apply.request
SRCPKG=$U/staged.tar
STATUS=$W/status.json
LOG=$W/update.log
WORKREQ=$W/request.work
PKGSRC=$W/staged.src
PKG=$W/pkg.tar
ENVFILE=${ENVFILE:-/etc/hypervisionplc-scada.env}

[ -e "$REQ" ] || [ -L "$REQ" ] || exit 0

# Rootens egen mappe: findes den som symlink eller tilhører den en anden end os, nægter vi at bruge den
[ -L "$W" ] && exit 1
mkdir -p "$W" || exit 1
[ "$(stat -c %u "$W" 2>/dev/null)" = "$(id -u)" ] || exit 1
chgrp scada "$W" 2>/dev/null     # gruppen scada (tjenesten) må læse status og log; findes den ikke (test), er mappen kun root's
chmod 2750 "$W"

log() { printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$LOG"; }

# Anmodningen tages ind i root-mappen med ÉT atomisk mv (et symlink flyttes som symlink og afvises nedenfor) — og fjernes dermed
# fra <data>/updates, så .path-enheden ikke udløser os igen og igen. Lykkes flytningen ikke, slettes den, af samme grund.
rm -rf "$WORKREQ" "$PKGSRC" "$PKG"
# <data>/updates ejes af tjenesten: er den byttet ud med et symlink, flyttes/slettes der intet (mv/rm ville ramme et andet sted)
if [ -L "$U" ]; then
    : > "$LOG"; chmod 0640 "$LOG"
    log "FEJL: $U er et symlink — afvist, intet er rørt"
    printf '{"state":"failed","message":"Opdateringsmappen er et symlink - afvist","from":"ukendt","to":"? build ?","by":"ukendt","ts":%s}
' "$(date +%s)" > "$STATUS.tmp"
    chmod 0640 "$STATUS.tmp"; mv -f "$STATUS.tmp" "$STATUS"
    exit 1
fi
mv -T "$REQ" "$WORKREQ" 2>/dev/null || { rm -rf "$REQ"; exit 0; }

FROM=$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$APP/version.json" 2>/dev/null | head -n 1)
FROM=${FROM:-ukendt}
FROMB=$(sed -n 's/.*"build": *"\([^"]*\)".*/\1/p' "$APP/version.json" 2>/dev/null | head -n 1)
FROMB=${FROMB:-?}
: > "$LOG"
chmod 0640 "$LOG"

# TO, BUILD og BY er tomme, indtil anmodningens felter er valideret — først derefter kommer de i status og log
TO=""; BUILD=""; BY=""
# Kun tegn der er sikre i JSON (beskederne er vores egne konstanter; FROM/FROMB stammer fra root-ejede version.json)
status() {
    printf '{"state":"%s","message":"%s","from":"%s build %s","to":"%s build %s","by":"%s","ts":%s}\n' "$1" "$2" "$FROM" "$FROMB" "${TO:-?}" "${BUILD:-?}" "${BY:-ukendt}" "$(date +%s)" > "$STATUS.tmp"
    chmod 0640 "$STATUS.tmp"
    mv -f "$STATUS.tmp" "$STATUS"
}

WORK=""
cleanup() {
    [ -n "$WORK" ] && rm -rf "$WORK"
    rm -rf "$WORKREQ" "$PKGSRC" "$PKG"
}
trap cleanup EXIT

fail() {
    log "FEJL: $1"
    status failed "$1"
    exit 1
}

status applying "Læser anmodningen"      # straks, så en gammel status ikke bliver stående, mens der valideres

# ---------------------------------------------------------------- anmodningen: ægte, almindelig fil, læst én gang, felter valideret
{ [ -L "$WORKREQ" ] || [ ! -f "$WORKREQ" ]; } && fail "Anmodningen er ikke en almindelig fil"
[ "$(stat -c %h "$WORKREQ" 2>/dev/null)" = 1 ] || fail "Anmodningen er et hardlink"
REQTXT=$(head -c 2048 "$WORKREQ" | tr -d '\r')
rm -f "$WORKREQ"
field() { printf '%s\n' "$REQTXT" | sed -n "s/^$1=//p" | head -n 1; }
valid() { printf '%s\n' "$2" | grep -Eq "$1"; }     # $1 = mønster (forankret), $2 = værdi (altid én linje)

R_SHA=$(field SHA256); R_BY=$(field BY); R_TO=$(field VERSION); R_BUILD=$(field BUILD)
if valid '^[0-9a-f]{64}$' "$R_SHA" \
    && valid '^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(\.[0-9]{1,4})?$' "$R_TO" \
    && valid '^[0-9]{1,6}$' "$R_BUILD" \
    && valid '^[A-Za-z0-9_.@-]{1,64}$' "$R_BY"; then
    SHA=$R_SHA; TO=$R_TO; BUILD=$R_BUILD; BY=$R_BY
else
    fail "Anmodningen er ugyldig (kontrolsum, version, build eller bruger har et ugyldigt format) — afvist"
fi

# 0 hvis tjenesten svarer på /api/health og melder den forventede version og build
health() {
    PORT=$(sed -n 's/^SCADA_PORT=//p' "$ENVFILE" 2>/dev/null | head -n 1)
    "$APP/venv/bin/python" - "${PORT:-8000}" "$1" "$2" <<'PY'
import json, sys, urllib.request
try:
    with urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/api/health", timeout=3) as r:
        data = json.load(r)
except Exception:
    sys.exit(1)
sys.exit(0 if data.get("status") == "ok" and data.get("version") == sys.argv[2] and data.get("build") == sys.argv[3] else 1)
PY
}

wait_health() { # forventet version, forventet build, højst så mange sekunder
    i=0
    while [ "$i" -lt "$3" ]; do
        health "$1" "$2" && return 0
        sleep 2
        i=$((i + 2))
    done
    return 1
}

rollback() {
    log "Ruller tilbage til $FROM"
    [ -d "$APP.prev/backend" ] || return 1
    systemctl stop hypervisionplc-scada 2>/dev/null
    rm -rf "$APP/backend" "$APP/frontend"
    cp -a "$APP.prev/backend" "$APP/backend"
    [ -d "$APP.prev/frontend" ] && cp -a "$APP.prev/frontend" "$APP/frontend"
    cp -a "$APP.prev/version.json" "$APP/version.json"
    systemctl restart hypervisionplc-scada
    wait_health "$FROM" "$FROMB" 60
}

log "Opdatering $FROM -> $TO build $BUILD anmodet af $BY"
status applying "Forbereder opdateringen"

# ---------------------------------------------------------------- pakken: flyt ind, kopiér, kontrollér kontrolsummen på kopien
[ -e "$SRCPKG" ] || [ -L "$SRCPKG" ] || fail "Den klargjorte pakke findes ikke"
mv -T "$SRCPKG" "$PKGSRC" 2>/dev/null || fail "Den klargjorte pakke kunne ikke flyttes"
# Pakken er forbrugt fra nu af (flyttet): markøren fjernes straks, så UI'et aldrig viser en pakke, der ikke findes mere — heller ikke
# efter en fejl eller en tilbagerulning. Fejl FØR flytningen lader både pakke og markør stå, så den kan forsøges igen.
rm -f "$U/staged.json"
{ [ -L "$PKGSRC" ] || [ ! -f "$PKGSRC" ]; } && fail "Den klargjorte pakke er ikke en almindelig fil"
[ "$(stat -c %h "$PKGSRC" 2>/dev/null)" = 1 ] || fail "Den klargjorte pakke er et hardlink"
GOT=$( (umask 077; cat "$PKGSRC" | tee "$PKG" | sha256sum) | cut -c1-64 )
rm -f "$PKGSRC"
{ [ -L "$PKG" ] || [ ! -f "$PKG" ]; } && fail "Pakken kunne ikke kopieres"
[ "$GOT" = "$SHA" ] || fail "Pakkens kontrolsum svarer ikke til den godkendte"
# Ingen pipefail i sh: fejler tee (fuld disk), får sha256sum bare en kortere strøm. Derfor kontrolleres selve kopien også (root-ejet,
# kan ikke ændres af tjenesten), og det er DEN, der udpakkes.
GOT=$(sha256sum "$PKG" 2>/dev/null | cut -c1-64)
[ "$GOT" = "$SHA" ] || fail "Pakkens kopi har ikke den godkendte kontrolsum (fuld disk?)"

WORK=$(mktemp -d "$W/work.XXXXXX") || fail "Kan ikke oprette en arbejdsmappe"
tar --force-local -xf "$PKG" -C "$WORK" --no-same-owner --no-same-permissions >> "$LOG" 2>&1 || fail "Pakken kunne ikke pakkes ud"
rm -f "$PKG"
[ -f "$WORK/scada/deploy/install.sh" ] || fail "Pakken mangler deploy/install.sh"
NEWV=$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$WORK/scada/version.json" | head -n 1)
[ "$NEWV" = "$TO" ] || fail "Pakkens version svarer ikke til den godkendte ($TO)"

status applying "Gemmer forrige version"
rm -rf "$APP.prev"
mkdir -p "$APP.prev"
cp -a "$APP/backend" "$APP.prev/backend" || fail "Kan ikke gemme forrige version"
[ -d "$APP/frontend" ] && cp -a "$APP/frontend" "$APP.prev/frontend"
cp -a "$APP/version.json" "$APP.prev/version.json"

status applying "Installerer"
log "Kører install.sh --update"
if ! sh "$WORK/scada/deploy/install.sh" --update >> "$LOG" 2>&1; then
    log "install.sh fejlede"
    if rollback; then
        status rolled_back "Installationen fejlede - forrige version er gendannet"
    else
        status failed "Installationen fejlede, og tilbagerulningen lykkedes ikke - kontrollér serveren"
    fi
    exit 1
fi

status applying "Tjekker at den nye version svarer"
if wait_health "$TO" "$BUILD" 90; then
    log "Ny version svarer: $TO"
    rm -f "$U/staged.json"
    status done "Opdateret til $TO build $BUILD"
    exit 0
fi

log "Den nye version svarede ikke inden for tidsgrænsen"
if rollback; then
    status rolled_back "Den nye version svarede ikke - forrige version er gendannet"
else
    status failed "Den nye version svarede ikke, og tilbagerulningen lykkedes ikke - kontrollér serveren"
fi
exit 1
