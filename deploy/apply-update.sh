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
#     filen åben efter flytningen: samme inode) — udpakning og installation sker kun fra kopien. Det lukker TOCTOU mellem kontrol og brug;
#   * SIGNATUR (SIK-4): kontrolsummen alene beskytter ikke mod en kompromitteret tjeneste, der selv leverer både pakke og kontrolsum.
#     Derfor skal pakken være signeret af udgiveren: lige efter SHA-kontrollen af den root-ejede kopi — før root læser NOGET i pakken
#     (heller ikke med tar) — bygger hjælperen selv den signerede tekst (navnet afledes af den validerede version/build fra anmodningen,
#     SHA256 af kopien) og kontrollerer signaturen (staged.tar.sig, flyttet ind og læst én gang) med `openssl pkeyutl -verify` mod hver
#     nøgle i $KEYS (root-ejet, ikke skrivbar for andre). Én gyldig nøgle er nok. Efter udpakningen kontrolleres, at pakkens version.json
#     er den signerede version/build. Uden gyldig signatur afvises pakken — medmindre root har tilladt netop DENNE pakke usigneret
#     (`scada-tool update allow-unsigned FIL.tar`: root-ejet markør $W/allow-unsigned, 0600, "<udløb> <sha256>"; den slettes ved
#     enhver anmodning, der når signaturtrinnet, uanset udfaldet, og brugen logges);
#   * NEDGRADERINGSVÆRN: en pakke med lavere build end den kørende afvises (også signeret) — tilbage går man med scada-tool update rollback.
#
# Trin: flyt anmodningen ind → valider felterne → flyt og kopiér pakken → kontrollér kontrolsummen → nedgraderingsværn → signatur → pak ud
# → version.json = den signerede → kopi af databasen
# (scada-tool, som tjenestens bruger) og tilstand til genopretningen → install.sh --update (bygger den nye version i sin egen
# release-mappe og skifter symlinket atomisk) → tjek /api/health (skal melde den nye version) → .ok → ved fejl: symlinket tilbage
# til den forrige version (med dens venv) og databasekopien tilbage, hvis den nye version har hævet schema_version (DRI-1).
# Dør maskinen undervejs, genopretter recover.sh (hypervisionplc-scada-recover.service) ved næste opstart ud fra $W/update.state.
# Status: $W/status.json, log: $W/update.log (tjenesten falder tilbage til <data>/updates/ for ældre versioners hjælper).
#
# Til test kan mapper overstyres: DATA, STATE, APP, RELEASES, ENVFILE, RECOVER, KEYS, og tiderne NEW_TIMEOUT og STABLE_S.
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
SRCSIG=$U/staged.tar.sig             # udgiverens signatur, lagt ved siden af pakken af tjenesten (SIK-4)
SIGSRC=$W/staged.sig.src
SIGBIN=$W/pkg.sig
SIGMSG=$W/pkg.sigmsg
ALLOW=$W/allow-unsigned              # root's tilladelse til ÉN bestemt usigneret pakke (scada-tool update allow-unsigned FIL.tar)
ALLOWINFO=$W/allow-unsigned.info     # samme indhold, læsbar for tjenesten (kun til visning og forhåndskontrol — aldrig til godkendelse)
KEYS=${KEYS:-/etc/hypervisionplc-scada/keys}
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
# Udpakket pakke efter en dræbt hjælper (strømsvigt, kill): kun én hjælper kører ad gangen (oneshot-enhed), og $W er root's egen
find "$W" -mindepth 1 -maxdepth 1 -type d -name 'work.*' -exec rm -rf {} + 2>/dev/null

# Anmodningen tages ind i root-mappen med ÉT atomisk mv (et symlink flyttes som symlink og afvises nedenfor) — og fjernes dermed
# fra <data>/updates, så .path-enheden ikke udløser os igen og igen. Lykkes flytningen ikke, slettes den, af samme grund.
rm -rf "$WORKREQ" "$PKGSRC" "$PKG" "$SIGSRC" "$SIGBIN" "$SIGMSG"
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
    rm -rf "$WORKREQ" "$PKGSRC" "$PKG" "$SIGSRC" "$SIGBIN" "$SIGMSG"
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
# Python til hjælperens egne kald: programmappens venv — er det dødt (typisk efter en OS-opgradering, hvor venv'ens python peger på en
# fortolker, der er væk), systemets python3: værktøjet og sundhedstjekket bruger kun standardbiblioteket. Uden dette kunne en
# opdatering — den naturlige kur mod et dødt venv, fordi install.sh bygger et nyt — aldrig begynde (DRI-9).
py_for() {
    if "$1/venv/bin/python" -E -c 'import sys' >/dev/null 2>&1; then printf '%s' "$1/venv/bin/python"; else command -v python3 || true; fi
}
# scada-tool fra en bestemt programmappe (ikke nødvendigvis den aktuelle) — samme miljø som deploy/scada-tool.sh
tool_at() {
    td=$1; shift
    tpy=$(py_for "$td")
    [ "$tpy" = "$td/venv/bin/python" ] || log "BEMÆRK: Python-miljøet i $td/venv virker ikke — værktøjet køres med systemets python3"
    (
        set -a
        # shellcheck disable=SC1090
        [ -r "$ENVFILE" ] && . "$ENVFILE"
        set +a
        cd "$td/backend" && exec "${tpy:-python3}" -E -m app.tool "$@"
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
    "$(py_for "$APP")" -E - "${PORT:-8000}" "$1" "$2" <<'PY'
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
# Signaturen (SIK-4) følger pakken og tages ind på samme måde: flyttet, kun en almindelig fil, læst ÉN gang (højst ~1 KB) ind i en
# variabel, som valideres (kun base64-tegn) i verify_sig. En manglende signatur afgøres af kontrollen nedenfor.
SIGTXT=""
if [ -e "$SRCSIG" ] || [ -L "$SRCSIG" ]; then
    mv -T "$SRCSIG" "$SIGSRC" 2>/dev/null || fail "Pakkens signatur kunne ikke flyttes"
    { [ -L "$SIGSRC" ] || [ ! -f "$SIGSRC" ]; } && fail "Pakkens signatur (staged.tar.sig) er ikke en almindelig fil"
    [ "$(stat -c %h "$SIGSRC" 2>/dev/null)" = 1 ] || fail "Pakkens signatur (staged.tar.sig) er et hardlink"
    SIGTXT=$(head -c 1100 "$SIGSRC" | tr -d '\r\n')
    rm -f "$SIGSRC"
fi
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

# ---------------------------------------------------------------- nedgraderingsværn og signatur (SIK-4) — før root læser noget i pakken
# Version og build er anmodningens felter, valideret med faste mønstre ovenfor. De binder signaturen (navnet afledes af dem) og
# kontrolleres mod pakkens version.json efter udpakningen — en pakke, der siger noget andet end det signerede, afvises dér.

# Nedgraderingsværn: en ældre (også signeret) version med en kendt fejl må ikke kunne installeres igen. Tilbage går man med
# `scada-tool update rollback` (de lokale release-mapper), ikke med en pakke. Samme build (geninstallation) er tilladt.
num() { n=$(printf '%s' "$1" | sed 's/^0*//'); printf '%s' "${n:-0}"; }      # (uden foranstillede nuller: aldrig oktal)
if valid '^[0-9]{1,6}$' "$FROMB"; then
    [ "$(num "$BUILD")" -ge "$(num "$FROMB")" ] \
        || fail "Pakken (build $BUILD) er ældre end den kørende version (build $FROMB) - nedgradering afvises; gå tilbage med scada-tool update rollback"
else
    log "BEMÆRK: den kørende versions build kan ikke læses ($APP/version.json) - nedgraderingsværnet springes over"
fi

# Signaturen: teksten bygges HER (navn fra version/build, SHA256 af den root-ejede kopi). SIGWHY er altid en af vores egne konstanter.
SIGKEY=""; SIGWHY=""
verify_sig() {
    if [ -z "$SIGTXT" ]; then SIGWHY="ingen signaturfil"; return 1; fi
    if ! valid '^[A-Za-z0-9+/=]{1,1024}$' "$SIGTXT"; then SIGWHY="signaturfilen har et ugyldigt format"; return 1; fi
    if ! command -v openssl >/dev/null 2>&1; then SIGWHY="openssl mangler - apt install openssl"; return 1; fi
    if [ -L "$KEYS" ] || [ ! -d "$KEYS" ] || [ "$(stat -c %u "$KEYS" 2>/dev/null)" != "$(id -u)" ] \
        || [ -n "$(find "$KEYS" -maxdepth 0 -perm /022 2>/dev/null)" ]; then
        SIGWHY="nøglemappen findes ikke eller er ikke root-ejet"; return 1
    fi
    rm -f "$SIGBIN"
    (umask 077; printf '%s' "$SIGTXT" | openssl base64 -d -A > "$SIGBIN") 2>/dev/null
    if [ ! -f "$SIGBIN" ] || [ "$(wc -c < "$SIGBIN" | tr -d ' ')" != 64 ]; then SIGWHY="signaturfilen er ikke en ed25519-signatur"; return 1; fi
    printf 'HVSCADA-SIG-1\nkind=ota\nname=scada-%s-b%s.tar\nsha256=%s\nversion=%s\nbuild=%s\n' "$TO" "$BUILD" "$GOT" "$TO" "$BUILD" > "$SIGMSG"
    nk=0
    for k in $(ls -A "$KEYS" 2>/dev/null); do
        valid '^[A-Za-z0-9._-]+\.pem$' "$k" || continue
        [ -f "$KEYS/$k" ] && [ ! -L "$KEYS/$k" ] || continue
        if [ "$(stat -c %u "$KEYS/$k" 2>/dev/null)" != "$(id -u)" ] || [ -n "$(find "$KEYS/$k" -maxdepth 0 -perm /022 2>/dev/null)" ]; then
            log "Nøglen $k ignoreres: ikke root-ejet eller skrivbar for andre"
            continue
        fi
        nk=$((nk + 1))
        if openssl pkeyutl -verify -pubin -inkey "$KEYS/$k" -rawin -in "$SIGMSG" -sigfile "$SIGBIN" >/dev/null 2>&1; then
            SIGKEY=$k
            return 0
        fi
    done
    if [ "$nk" -eq 0 ]; then SIGWHY="ingen udgivernøgle i nøglemappen"; else SIGWHY="signaturen passer ikke med pakken eller med nøglerne"; fi
    return 1
}
# Root's tilladelse til én usigneret pakke: læses og SLETTES her ved enhver anmodning, der når signaturtrinnet — uanset udfaldet.
# Den gælder kun, hvis markøren er en root-ejet fil med rettighederne 0600 (ingen hardlinks), ikke er udløbet (højst 1 time frem) og
# har netop denne pakkes SHA256.
AU_OK=0; AU_WHY=""
if [ -e "$ALLOW" ] || [ -L "$ALLOW" ]; then
    au=""
    if [ ! -L "$ALLOW" ] && [ -f "$ALLOW" ] && [ "$(stat -c %u "$ALLOW" 2>/dev/null)" = "$(id -u)" ] \
        && [ "$(stat -c %a "$ALLOW" 2>/dev/null)" = 600 ] && [ "$(stat -c %h "$ALLOW" 2>/dev/null)" = 1 ]; then
        au=$(head -c 128 "$ALLOW" | tr -d '\r\n')
    else
        AU_WHY="markøren er ikke en root-ejet fil med rettighederne 0600"
    fi
    rm -f "$ALLOW" "$ALLOWINFO"
    au_now=$(date +%s)
    if [ -n "$AU_WHY" ]; then
        :
    elif ! valid '^[0-9]{1,12} [0-9a-f]{64}$' "$au"; then
        AU_WHY="markøren har et ugyldigt format"
    elif [ "${au%% *}" -le "$au_now" ] || [ "${au%% *}" -gt $((au_now + 3660)) ]; then
        AU_WHY="tilladelsen er udløbet"
    elif [ "${au#* }" != "$GOT" ]; then
        AU_WHY="tilladelsen gælder en anden pakke (SHA256)"
    else
        AU_OK=1
    fi
    [ "$AU_OK" = 1 ] || log "Tilladelsen til en usigneret opdatering bruges ikke ($AU_WHY) - den er slettet"
fi
rm -f "$ALLOWINFO"
status applying "Kontrollerer pakkens signatur"
if verify_sig; then
    log "Signaturen er godkendt (udgivernøgle $SIGKEY)"
    [ "$AU_OK" = 1 ] && log "(root's tilladelse til en usigneret opdatering var ikke nødvendig - den er slettet)"
elif [ "$AU_OK" = 1 ]; then
    log "ADVARSEL: pakken er IKKE godkendt af en udgivernøgle ($SIGWHY) - installeres alligevel, fordi root har tilladt netop denne pakke (scada-tool update allow-unsigned, SHA256 $GOT). Tilladelsen er nu brugt og slettet."
    command -v logger >/dev/null 2>&1 && logger -t hypervisionplc-scada-update "Usigneret opdatering til $TO build $BUILD (SHA256 $GOT) installeres (allow-unsigned, anmodet af $BY) - tilladelsen er brugt"
else
    log "Signaturen kunne ikke godkendes: $SIGWHY"
    fail "Pakken er ikke signeret af udgiveren ($SIGWHY) - afvist, intet er ændret"
fi
rm -f "$SIGBIN" "$SIGMSG"

WORK=$(mktemp -d "$W/work.XXXXXX") || fail "Kan ikke oprette en arbejdsmappe"
tar --force-local -xf "$PKG" -C "$WORK" --no-same-owner --no-same-permissions >> "$LOG" 2>&1 || fail "Pakken kunne ikke pakkes ud"
rm -f "$PKG"
[ -f "$WORK/scada/deploy/install.sh" ] || fail "Pakken mangler deploy/install.sh"
# Pakkens version.json skal være den signerede/godkendte version og build (ellers afvises den, før noget fra den køres)
{ [ -L "$WORK/scada/version.json" ] || [ ! -f "$WORK/scada/version.json" ]; } && fail "Pakken mangler version.json"
NEWV=$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$WORK/scada/version.json" | head -n 1)
NEWB=$(sed -n 's/.*"build": *"\([^"]*\)".*/\1/p' "$WORK/scada/version.json" | head -n 1)
[ "$NEWV" = "$TO" ] && [ "$NEWB" = "$BUILD" ] || fail "Pakkens version svarer ikke til den godkendte ($TO build $BUILD)"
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
# SCADA_KEYS_TRUSTED=1: pakken er godkendt (signatur, eller root's tilladelse) — install.sh må tilføje nye udgivernøgler fra den (aldrig fjerne)
SCADA_OTA_HELPER=2 SCADA_KEYS_TRUSTED=1 sh "$WORK/scada/deploy/install.sh" --update >> "$LOG" 2>&1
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
