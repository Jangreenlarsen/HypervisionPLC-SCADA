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
# Trin: flyt anmodningen ind → valider felterne → flyt og kopiér pakken → kontrollér kontrolsummen → pak ud → kopi af databasen
# (scada-tool, som tjenestens bruger) og tilstand til genopretningen → install.sh --update (bygger den nye version i sin egen
# release-mappe og skifter symlinket atomisk) → tjek /api/health (skal melde den nye version) → .ok → ved fejl: symlinket tilbage
# til den forrige version (med dens venv) og databasekopien tilbage, hvis den nye version har hævet schema_version (DRI-1).
# Dør maskinen undervejs, genopretter recover.sh (hypervisionplc-scada-recover.service) ved næste opstart ud fra $W/update.state.
# Status: $W/status.json, log: $W/update.log (tjenesten falder tilbage til <data>/updates/ for ældre versioners hjælper).
#
# Til test kan mapper overstyres: DATA, STATE, APP, RELEASES, ENVFILE, RECOVER, og tiderne NEW_TIMEOUT og STABLE_S.
set -u
set -f
export PATH="/usr/local/sbin:/usr/sbin:/sbin:/usr/local/bin:/usr/bin:/bin"

APP=${APP:-/opt/hypervisionplc-scada}
REL=${RELEASES:-/opt/hypervisionplc-scada-releases}
DATA=${DATA:-/var/lib/hypervisionplc-scada}
W=${STATE:-/var/lib/hypervisionplc-scada-update}
NEW_TIMEOUT=${NEW_TIMEOUT:-240}      # sekunder til den nye version skal svare (en Pi 4 med migrering)
STABLE_S=${STABLE_S:-15}             # to sunde svar med så mange sekunder imellem, før en ny version godkendes (.ok)
UPSTATE=$W/update.state              # tilstand for en opdatering i gang (læses af recover.sh og scada-tool)
UPDB=$W/update-db.sqlite             # kopien af scada.db fra før skiftet
LASTSTATE=$W/last-update.state       # efter en vellykket opdatering: til `scada-tool update rollback`
LASTDB=$W/last-update-db.sqlite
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
# Databasekopier fra afbrudte opdateringer og fejlede gendannelser (vist af `scada-maint status`) ryddes efter 30 dage
find "$W" -maxdepth 1 -type f \( -name 'interrupted-update-*' -o -name 'failed-restore-*' \) -mtime +30 -exec rm -f {} + 2>/dev/null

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

# ---------------------------------------------------------------- release-mapper (samme regler som install.sh og recover.sh)
NAME_RE='^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(\.[0-9]{1,4})?-b[0-9]{1,6}(\.r[0-9]{1,2})?$'
valid_name() { printf '%s\n' "$1" | grep -Eq "$NAME_RE"; }
# Release-navnet et symlink peger på — kun et gyldigt navn på en rigtig mappe i $REL, ellers tomt
link_name() {
    if [ -L "$1" ]; then
        n=$(readlink "$1"); n=${n##*/}
        if valid_name "$n" && [ -d "$REL/$n" ] && [ ! -L "$REL/$n" ]; then printf '%s' "$n"; fi
    fi
    return 0
}
# Ledigt filnavn i $W uden at overskrive en tidligere kopi: <prefix>-<tid>[-N] (uden endelse; .db/.state lægges på)
uniq_base() {
    b="$W/$1-$(date +%Y%m%d-%H%M%S)"; n=""; i=0
    while [ -e "$b$n.db" ] || [ -e "$b$n.state" ]; do i=$((i + 1)); n="-$i"; done
    printf '%s' "$b$n"
}
switch_app() { ln -sfn "$REL/$1" "$APP.lnk" && mv -T "$APP.lnk" "$APP"; }
set_previous() { ln -sfn "$1" "$REL/.previous.lnk" && mv -T "$REL/.previous.lnk" "$REL/previous"; }
# Ryd gamle versioner — aldrig den aktuelle eller den forrige
prune_releases() {
    keep_c=$(link_name "$APP"); keep_p=$(link_name "$REL/previous")
    for d in $(ls -A "$REL" 2>/dev/null); do
        valid_name "$d" || continue
        [ -d "$REL/$d" ] && [ ! -L "$REL/$d" ] || continue
        [ "$d" = "$keep_c" ] || [ "$d" = "$keep_p" ] && continue
        log "Rydder gammel version $d"
        rm -rf "${REL:?}/$d"
    done
}
# scada-tool fra en bestemt programmappe (ikke nødvendigvis den aktuelle) — samme miljø som deploy/scada-tool.sh
tool_at() {
    td=$1; shift
    (
        set -a
        # shellcheck disable=SC1090
        [ -r "$ENVFILE" ] && . "$ENVFILE"
        set +a
        cd "$td/backend" && exec "$td/venv/bin/python" -E -m app.tool "$@"
    )
}
# Skriv opdateringens tilstand atomisk (root-ejet, 0640) — kun validerede værdier
write_state() {
    printf 'FROM_REL=%s\nPREV_REL=%s\nDB_COPY=%s\nDB_SCHEMA=%s\nTO=%s\nBUILD=%s\nSERVICE_ACTIVE=%s\nTS=%s\n' \
        "$FROM_REL" "$PREV_REL" "$DBCOPY" "$SCHEMA" "$TO" "$BUILD" "$SVC_ACTIVE" "$(date +%s)" > "$1.tmp"
    chmod 0640 "$1.tmp"
    mv -f "$1.tmp" "$1"
}

# 0 hvis tjenesten svarer sundt på /api/health?deep=1 (503 = ikke sund; en gammel version ignorerer parameteren) og melder den forventede version og build
health() {
    PORT=$(sed -n 's/^SCADA_PORT=//p' "$ENVFILE" 2>/dev/null | head -n 1)
    "$APP/venv/bin/python" -E - "${PORT:-8000}" "$1" "$2" <<'PY'
import json, sys, urllib.request
try:
    with urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/api/health?deep=1", timeout=3) as r:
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

# Som wait_health, men kræver to sunde svar med $STABLE_S sekunder imellem (en version, der dør lige efter første svar, godkendes ikke)
wait_stable() { # version, build, højst så mange sekunder
    end=$(( $(date +%s) + $3 ))
    while [ "$(date +%s)" -lt "$end" ]; do
        if health "$1" "$2"; then
            sleep "$STABLE_S"
            health "$1" "$2" && return 0
            log "Den nye version svarede, men ikke igen efter $STABLE_S s - venter videre"
        fi
        sleep 2
    done
    return 1
}

# Tilbage til den version, der kørte før opdateringen: symlinket tilbage (koden OG dens venv), forrige-markøren som før, og
# databasekopien tilbage, hvis den nye version har hævet schema_version (er skemaet uændret, beholdes databasen — ingen tab af
# alarmer/audit fra minutterne efter opdateringen). 0 = den gamle version svarer igen. DBNOTE fortæller, hvis databasen ikke kunne gendannes.
DBNOTE=""
is_release() { valid_name "$1" && [ -d "$REL/$1/backend" ] && [ ! -L "$REL/$1" ] && [ -x "$REL/$1/venv/bin/python" ]; }
# Nyeste godkendte version (efter tidspunktet for .ok), bortset fra $1
newest_ok() {
    best=0; found=""
    for d in $(ls -A "$REL" 2>/dev/null); do
        [ "$d" != "$1" ] && is_release "$d" && [ -f "$REL/$d/.ok" ] || continue
        t=$(stat -c %Y "$REL/$d/.ok" 2>/dev/null || echo 0)
        if [ "$t" -ge "$best" ]; then best=$t; found=$d; fi
    done
    printf '%s' "$found"
}
rollback() {
    if ! is_release "$FROM_REL"; then
        # Ukendt udgangspunkt (fx brudt symlink før start): forrige-markøren, ellers den nyeste godkendte version
        FROM_REL=$(link_name "$REL/previous")
        is_release "$FROM_REL" || FROM_REL=$(newest_ok "$(link_name "$APP")")
        is_release "$FROM_REL" || { log "Der er ingen forrige version i $REL at gå tilbage til"; return 1; }
        DBCOPY=0                    # kopien hører kun til den version, der kørte før opdateringen
        FROM=$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$REL/$FROM_REL/version.json" | head -n 1)
        FROMB=$(sed -n 's/.*"build": *"\([^"]*\)".*/\1/p' "$REL/$FROM_REL/version.json" | head -n 1)
        log "Udgangspunktet er ukendt — går tilbage til $FROM_REL"
    fi
    log "Ruller tilbage til $FROM ($FROM_REL)"
    systemctl stop hypervisionplc-scada 2>/dev/null
    if [ "$DBCOPY" = 1 ] && [ ! -f "$UPDB" ]; then
        log "ADVARSEL: databasekopien $UPDB mangler — databasen beholdes, som den er"
    elif [ "$DBCOPY" = 1 ]; then
        NOWS=$(tool_at "$REL/$FROM_REL" update db-schema 2>>"$LOG" | sed -n 's/^schema_version=\([0-9]\{1,6\}\)$/\1/p' | head -n 1)
        if [ -z "$NOWS" ]; then
            log "ADVARSEL: databasens skema kunne ikke læses — databasen beholdes"
        elif [ "$NOWS" -gt "$SCHEMA" ]; then
            log "Databasens schema_version er hævet ($SCHEMA -> $NOWS) — kopien fra før opdateringen gendannes"
            if ! tool_at "$REL/$FROM_REL" --yes update db-restore "$UPDB" >> "$LOG" 2>&1; then
                # Kopien slettes ALDRIG, når gendannelsen fejler — den gemmes til en manuel gendannelse
                KEEP="$(uniq_base failed-restore).db"
                mv -f "$UPDB" "$KEEP" && touch "$KEEP"     # (mv bevarer mtime — 30-dages-oprydningen regner fra nu)
                log "FEJL: databasekopien kunne ikke gendannes — den er gemt som $KEEP (gendan med: scada-tool backup restore)"
                DBNOTE=" - men databasen kunne ikke gendannes (kopien er gemt som $KEEP)"
            fi
        else
            log "Databasens skema er uændret ($NOWS) — databasen beholdes"
        fi
    fi
    switch_app "$FROM_REL" || { log "FEJL: symlinket kunne ikke skiftes tilbage"; return 1; }
    if [ -n "$PREV_REL" ] && [ -d "$REL/$PREV_REL" ] && [ "$PREV_REL" != "$FROM_REL" ]; then
        set_previous "$PREV_REL"
    else
        rm -f "$REL/previous"
    fi
    sync
    rm -f "$UPSTATE" "$UPDB"
    log "Aktuel version: $FROM_REL"
    systemctl restart hypervisionplc-scada
    wait_health "$FROM" "$FROMB" 120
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
# En pakke fra før release-mapperne (v6.30.0) ville lægge den gamle hjælper og en install.sh uden genopretning tilbage — afvises
[ -f "$WORK/scada/deploy/recover.sh" ] && [ -f "$WORK/scada/backend/requirements.lock" ] \
    || fail "Pakken er fra en version før v6.30.0 (mangler deploy/recover.sh eller backend/requirements.lock) - afvist, intet er ændret"

[ ! -L "$REL" ] || fail "$REL er et symlink - afvist"
# Kørte tjenesten, da opdateringen begyndte? (recover.sh starter den kun igen, hvis den gjorde — en bevidst stoppet tjeneste startes ikke)
SVC_ACTIVE=0
systemctl is-active --quiet hypervisionplc-scada 2>/dev/null && SVC_ACTIVE=1

# ---------------------------------------------------------------- en tidligere opdatering blev afbrudt uden genstart?
# (hjælperen dræbt efter skiftet, eller `systemctl stop` på opdateringstjenesten, hvor OnFailure ikke fyrer). Så genoprettes først efter
# reglerne i recover.sh (forrige version, databasekopien hvis skemaet er hævet), og der fortsættes kun, hvis det lykkes.
RECOVER=${RECOVER:-/usr/local/lib/hypervisionplc-scada/recover.sh}
if [ -e "$UPSTATE" ] || [ -L "$UPSTATE" ]; then
    log "En tidligere opdatering blev afbrudt (update.state findes) - genopretter først"
    status applying "Genopretter en tidligere, afbrudt opdatering"
    # Kører den aktuelle version faktisk sundt (hjælperen blev blot stoppet, før den nåede at skrive .ok), godkendes den: så afslutter
    # recover.sh opdateringen ("godkendt, men ikke afsluttet") — ingen tilbagerulning og ingen databasegendannelse.
    CURR=$(link_name "$APP")
    if [ -n "$CURR" ] && is_release "$CURR" && [ ! -f "$REL/$CURR/.ok" ]; then
        CV=$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$REL/$CURR/version.json" | head -n 1)
        CB=$(sed -n 's/.*"build": *"\([^"]*\)".*/\1/p' "$REL/$CURR/version.json" | head -n 1)
        if [ -n "$CV" ] && health "$CV" "$CB" && sleep "$STABLE_S" && health "$CV" "$CB"; then
            : > "$REL/$CURR/.ok"
            sync
            log "Den aktuelle version $CURR svarer sundt - den godkendes (.ok), og den afbrudte opdatering afsluttes"
        fi
    fi
    # Ellers stoppes tjenesten, før recover.sh skifter tilbage
    if [ -z "$CURR" ] || [ ! -f "$REL/$CURR/.ok" ]; then systemctl stop hypervisionplc-scada 2>/dev/null; fi
    : > "$W/.recover-start"
    SCADA_RECOVER_FROM_HELPER=1 APP="$APP" RELEASES="$REL" STATE="$W" ENVFILE="$ENVFILE" sh "$RECOVER" >> "$LOG" 2>&1
    # En databasekopi, recover.sh har sat til side (fx fordi den nye version har kørt over 1 time: ingen automatisk tilbagerulning)
    KEPT=$(find "$W" -maxdepth 1 -type f -name 'interrupted-update-*.db' -newer "$W/.recover-start" 2>/dev/null | head -n 1)
    rm -f "$W/.recover-start"
    CURR=$(link_name "$APP")
    systemctl is-active --quiet hypervisionplc-scada 2>/dev/null || systemctl start hypervisionplc-scada 2>/dev/null
    if [ -e "$UPSTATE" ] || [ -L "$UPSTATE" ] || [ -z "$CURR" ] || [ ! -f "$REL/$CURR/.ok" ]; then
        # (recover.sh's egen status står i loggen; hjælperens besked siger, hvad der blev af opdateringen, og hvor kopien ligger)
        fail "En tidligere opdatering blev afbrudt og kunne ikke genoprettes automatisk${KEPT:+ (databasekopien er gemt som $KEPT)} - den nye opdatering er afvist; kontrollér serveren (scada-tool status)"
    fi
    FROM=$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$REL/$CURR/version.json" | head -n 1)
    FROMB=$(sed -n 's/.*"build": *"\([^"]*\)".*/\1/p' "$REL/$CURR/version.json" | head -n 1)
    wait_health "$FROM" "$FROMB" 120 || fail "Efter genopretningen svarer $FROM build $FROMB ikke - den nye opdatering er afvist; kontrollér serveren"
    SVC_ACTIVE=1
    log "Genoprettet: $CURR kører - fortsætter med opdateringen"
fi

# ---------------------------------------------------------------- før skiftet: hvor står vi, og en kopi af databasen
FROM_REL=$(link_name "$APP")
PREV_REL=$(link_name "$REL/previous")
if [ -n "$FROM_REL" ]; then
    APPDIR="$REL/$FROM_REL"
    # Den kørende version har ikke .ok (fx installeret i hånden, uden svar inden for tidsgrænsen): svarer den nu, godkendes den
    if [ ! -f "$APPDIR/.ok" ] && health "$FROM" "$FROMB"; then : > "$APPDIR/.ok"; log "Den kørende version $FROM_REL er godkendt (.ok)"; fi
elif [ -d "$APP" ] && [ ! -L "$APP" ]; then
    APPDIR=$APP          # almindelig programmappe (før v6.30.0): install.sh laver overgangen til release-mapper
else
    fail "Programmappen $APP er hverken en release (symlink) eller en mappe - kontrollér serveren"
fi

status applying "Kopierer databasen"
DBCOPY=0; SCHEMA=0
# En kopi fra en afbrudt opdatering slettes aldrig (genopretningen ovenfor har ikke brugt den): den gemmes til side
if [ -e "$UPDB" ]; then
    KEEP="$(uniq_base interrupted-update).db"
    mv -f "$UPDB" "$KEEP" && touch "$KEEP" && log "BEMÆRK: en databasekopi fra en tidligere opdatering er gemt som $KEEP"
fi
rm -f "$UPDB.part"
# En version fra før v6.30.0 (også release-mappen efter en afbrudt overgang) har ikke db-snapshot: så fortsættes uden kopi
if grep -q 'db-snapshot' "$APPDIR/backend/app/tool.py" 2>/dev/null; then
    SNAP=$(tool_at "$APPDIR" update db-snapshot "$UPDB" 2>>"$LOG"); RC=$?
else
    SNAP=""; RC=99
fi
case "$RC" in
    0)  SCHEMA=$(printf '%s\n' "$SNAP" | sed -n 's/^schema_version=\([0-9]\{1,6\}\)$/\1/p' | head -n 1)
        [ -n "$SCHEMA" ] && [ -f "$UPDB" ] || fail "Kopien af databasen kunne ikke kontrolleres - opdateringen er afbrudt, intet er ændret"
        chmod 0600 "$UPDB"
        DBCOPY=1
        log "Databasen er kopieret (schema_version $SCHEMA)" ;;
    10) log "Ingen database endnu - ingen kopi" ;;
    99) log "BEMÆRK: den kørende version kan ikke kopiere databasen (før v6.30.0) - fortsætter uden kopi" ;;
    *)  rm -f "$UPDB" "$UPDB.part"
        fail "Kopien af databasen kunne ikke tages (fuld disk?) - opdateringen er afbrudt, intet er ændret" ;;
esac
write_state "$UPSTATE"
sync

status applying "Installerer"
log "Kører install.sh --update"
SCADA_OTA_HELPER=2 sh "$WORK/scada/deploy/install.sh" --update >> "$LOG" 2>&1
RC=$?
NEW_REL=$(link_name "$APP")
# Overgang fra en almindelig mappe: den gamle version er nu release-mappen, som `previous` peger på
if [ -z "$FROM_REL" ] && [ -n "$NEW_REL" ]; then
    FROM_REL=$(link_name "$REL/previous")
    PREV_REL=""
    write_state "$UPSTATE"
fi
if [ "$RC" -ne 0 ]; then
    log "install.sh fejlede (exit $RC)"
    case "$RC" in
        3) WHY="Platformen eller pakken understøttes ikke (kræver Debian 13 / Python 3.13, se loggen)" ;;
        4) WHY="For lidt ledig diskplads (mindst 1 GB på /opt)" ;;
        *) WHY="Installationen fejlede" ;;
    esac
    if { [ -n "$NEW_REL" ] && [ "$NEW_REL" = "$FROM_REL" ]; } || { [ -z "$NEW_REL" ] && [ -d "$APP" ] && [ ! -L "$APP" ]; }; then
        # Symlinket er ikke skiftet: den gamle version er urørt. Kører den ikke (stoppet lige før skiftet), startes den igen.
        # install.sh kan have sat previous lige før det mislykkede skift: som før opdateringen (samme regel som recover.sh)
        if [ -n "$FROM_REL" ]; then
            if [ -n "$PREV_REL" ] && [ "$PREV_REL" != "$FROM_REL" ] && is_release "$PREV_REL"; then
                set_previous "$PREV_REL"
            elif [ -z "$PREV_REL" ] && [ "$(link_name "$REL/previous")" = "$FROM_REL" ]; then
                rm -f "$REL/previous"
            fi
        fi
        rm -f "$UPSTATE" "$UPDB"
        systemctl is-active --quiet hypervisionplc-scada 2>/dev/null || systemctl restart hypervisionplc-scada
        if wait_health "$FROM" "$FROMB" 120; then
            status failed "$WHY - intet er ændret, forrige version kører"
        else
            status failed "$WHY, og forrige version svarer ikke - kontrollér serveren"
        fi
    elif rollback; then
        status rolled_back "$WHY - forrige version er gendannet$DBNOTE"
    else
        status failed "$WHY, og tilbagerulningen lykkedes ikke - kontrollér serveren"
    fi
    exit 1
fi
[ -n "$NEW_REL" ] || fail "Installationen gav ingen gyldig release-mappe - kontrollér serveren"

status applying "Tjekker at den nye version svarer"
if wait_stable "$TO" "$BUILD" "$NEW_TIMEOUT"; then
    log "Ny version svarer: $TO ($NEW_REL)"
    : > "$REL/$NEW_REL/.ok"
    sync
    # Kopien og tilstanden gemmes til en senere `scada-tool update rollback` (skemaet kan være hævet)
    if [ "$DBCOPY" = 1 ]; then mv -f "$UPDB" "$LASTDB"; else rm -f "$LASTDB"; fi
    mv -f "$UPSTATE" "$LASTSTATE"
    prune_releases
    rm -rf "$APP.prev" "$APP.new"           # rester fra hjælperen før v6.30.0
    rm -f "$U/staged.json"
    status done "Opdateret til $TO build $BUILD"
    exit 0
fi

log "Den nye version svarede ikke inden for $NEW_TIMEOUT s"
if rollback; then
    status rolled_back "Den nye version svarede ikke - forrige version er gendannet$DBNOTE"
else
    status failed "Den nye version svarede ikke, og tilbagerulningen lykkedes ikke - kontrollér serveren"
fi
exit 1
