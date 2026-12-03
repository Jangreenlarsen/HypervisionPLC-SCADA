#!/bin/sh
# Genopretning ved opstart (DRI-1): køres som ROOT af hypervisionplc-scada-recover.service FØR SCADA-tjenesten (og før en ventende
# OTA-opdatering) startes. Kopieres af install.sh til /usr/local/lib/hypervisionplc-scada/.
#
# Er maskinen død midt i en opdatering (strømsvigt, genstart, fuld disk), kan /opt/hypervisionplc-scada pege på en version, der
# aldrig har svaret (ingen .ok), eller symlinket kan være væk/brudt. Så skiftes der til den version, der kørte før opdateringen
# ($W/update.state fra apply-update.sh), ellers til den nyeste godkendte (.ok); databasekopien fra før skiftet gendannes, hvis
# databasens schema_version er højere end kopiens (den nye version har migreret); kan kopien ikke gendannes, gemmes den som
# failed-restore-<tid>.db (slettes aldrig). Står alt i orden, gøres INTET. Uden en afbrudt opdatering skiftes der kun væk fra en
# ufuldstændig version — en hel version uden .ok startes med en advarsel. Kører SCADA-tjenesten, skiftes der aldrig.
# Startes også af OnFailure= i hypervisionplc-scada-update.service; uden for opstarten startes SCADA-tjenesten til sidst.
# Har den nye version beviseligt kørt længe (databasen ændret mindst 1 time efter TS i update.state — nedetid tæller ikke), gendannes
# databasen aldrig automatisk, og koden skiftes kun, hvis
# den aktuelle version er ufuldstændig; en hel version startes med "kontrollér serveren", og kopi + tilstand gemmes som
# interrupted-update-<tid>.* (ryddes efter 30 dage).
# Idempotent: kan køres igen og igen. Alt, der gøres, logges (systemloggen og $W/update.log).
#
# SIKKERHED: tilstanden ligger i root-hjælperens egen mappe $W (root:scada 2750) — aldrig i tjenestens <data>; release-navne
# valideres med et fast mønster, og symlinks følges kun, når de peger på en rigtig mappe i den root-ejede release-mappe.
# Til test kan mapper overstyres: APP, RELEASES, STATE, ENVFILE.
set -u
set -f
export PATH="/usr/local/sbin:/usr/sbin:/sbin:/usr/local/bin:/usr/bin:/bin"

APP=${APP:-/opt/hypervisionplc-scada}
REL=${RELEASES:-/opt/hypervisionplc-scada-releases}
W=${STATE:-/var/lib/hypervisionplc-scada-update}
ENVFILE=${ENVFILE:-/etc/hypervisionplc-scada.env}
UPSTATE=$W/update.state
UPDB=$W/update-db.sqlite
LASTSTATE=$W/last-update.state
LASTDB=$W/last-update-db.sqlite
STATUS=$W/status.json
LOG=$W/update.log
# Datamappen (scada.db) fra miljøfilen — kun til at aflæse ændringstider (STALE nedenfor), aldrig til at skrive
DATADIR=$(sed -n 's/^SCADA_DATA_DIR=//p' "$ENVFILE" 2>/dev/null | head -n 1)
DATADIR=${DATADIR:-/var/lib/hypervisionplc-scada}

say() { printf 'recover: %s\n' "$*"; }
log() {
    say "$*"
    [ -d "$W" ] && [ ! -L "$W" ] && printf '%s recover: %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$LOG" 2>/dev/null
    return 0
}

NAME_RE='^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(\.[0-9]{1,4})?-b[0-9]{1,6}(\.r[0-9]{1,2})?$'
valid_name() { printf '%s\n' "$1" | grep -Eq "$NAME_RE"; }
is_release() { valid_name "$1" && [ -d "$REL/$1" ] && [ ! -L "$REL/$1" ] && [ -d "$REL/$1/backend" ] && [ -x "$REL/$1/venv/bin/python" ]; }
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
# Død venv (OS-opgradering): værktøjet bruger kun standardbiblioteket, så systemets python3 kan køre det (DRI-9)
py_for() {
    if "$1/venv/bin/python" -E -c 'import sys' >/dev/null 2>&1; then printf '%s' "$1/venv/bin/python"; else command -v python3 || true; fi
}
tool_at() {
    td=$1; shift
    tpy=$(py_for "$td")
    (
        set -a
        # shellcheck disable=SC1090
        [ -r "$ENVFILE" ] && . "$ENVFILE"
        set +a
        cd "$td/backend" && exec "${tpy:-python3}" -E -m app.tool "$@"
    )
}
# Felt fra en root-ejet tilstandsfil, valideret med et fast mønster (ellers tomt)
state_field() { # fil, nøgle, mønster
    v=$(sed -n "s/^$2=//p" "$1" 2>/dev/null | head -n 1)
    if printf '%s\n' "$v" | grep -Eq "$3"; then printf '%s' "$v"; fi
    return 0
}
# version og build ud fra et release-navn (6.30.0-b0474.r1 → "6.30.0 build 0474")
label() { n=${1%%.r*}; printf '%s build %s' "${n%-b*}" "${n##*-b}"; }
status() { # state, besked, fra-release, til-release
    printf '{"state":"%s","message":"%s","from":"%s","to":"%s","by":"recover","ts":%s}\n' "$1" "$2" "$(label "$3")" "$(label "$4")" "$(date +%s)" > "$STATUS.tmp" \
        && chmod 0640 "$STATUS.tmp" && mv -f "$STATUS.tmp" "$STATUS"
}

# Rootens egen mappe: findes den som symlink eller tilhører den en anden end os, nægter vi at bruge den
if [ -L "$W" ] || { [ -d "$W" ] && [ "$(stat -c %u "$W" 2>/dev/null)" != "$(id -u)" ]; }; then
    say "FEJL: $W er et symlink eller ejes ikke af root - intet gjort"
    exit 1
fi
[ ! -L "$REL" ] || { say "FEJL: $REL er et symlink - intet gjort"; exit 1; }
# Køres den i hånden, mens en opdatering er i gang, må den ikke blande sig (ved opstart sørger Before= for rækkefølgen). Kaldt af
# opdateringshjælperen selv (en tidligere opdatering blev afbrudt), er det netop meningen: SCADA_RECOVER_FROM_HELPER=1.
if [ "${SCADA_RECOVER_FROM_HELPER:-}" != 1 ]; then
    case "$(systemctl is-active hypervisionplc-scada-update.service 2>/dev/null)" in
        active|activating|reloading|deactivating) say "en opdatering kører lige nu - intet gjort"; exit 0 ;;
    esac
fi

# Til sidst startes SCADA-tjenesten (--no-block: den står efter os i rækkefølgen) — men ikke, hvis den var stoppet bevidst: med en
# afbrudt opdatering kun, hvis den kørte, da opdateringen begyndte (SERVICE_ACTIVE i update.state); uden kun efter et skift eller ved
# opstart (hvor systemd alligevel starter den).
AT_BOOT=0
case "$(systemctl is-system-running 2>/dev/null)" in starting|initializing) AT_BOOT=1 ;; esac
HAVE_STATE=0; S_ACTIVE=""; SWITCHED_HERE=0
finish() {
    start=0
    if [ "$HAVE_STATE" -eq 1 ]; then
        [ "${S_ACTIVE:-1}" = 1 ] && start=1
    elif [ "$SWITCHED_HERE" -eq 1 ] || [ "$AT_BOOT" -eq 1 ]; then
        start=1
    fi
    if [ "$start" -eq 1 ]; then systemctl --no-block start hypervisionplc-scada 2>/dev/null || true; fi
    exit "${1:-0}"
}
# Et skift eller en databasegendannelse må kun ske, mens SCADA-tjenesten står stille. Kører den på en afbrudt opdatering (fx startet
# af OnFailure, efter hjælperen døde efter skiftet), stoppes den; ellers (ingen afbrudt opdatering) blandes recover.sh ikke ind.
require_stopped() {
    systemctl is-active --quiet hypervisionplc-scada 2>/dev/null || return 0
    if [ "$INTERRUPTED" -eq 1 ]; then
        log "SCADA-tjenesten kører på en afbrudt opdatering - stoppes før $1"
        systemctl stop hypervisionplc-scada 2>/dev/null
        if systemctl is-active --quiet hypervisionplc-scada 2>/dev/null; then
            log "FEJL: SCADA-tjenesten kunne ikke stoppes - $1 springes over"
            exit 1
        fi
        return 0
    fi
    log "SCADA-tjenesten kører - $1 springes over (stop den med 'scada-tool stop', og kør $0 igen)"
    exit 0
}
# Databasekopien fra før opdateringen tilbage, hvis den nye version har hævet schema_version. Fejler det, gemmes kopien (slettes aldrig).
restore_db_if_raised() { # release, der skal køre bagefter
    [ "$S_DB" = 1 ] || return 0
    if [ ! -f "$UPDB" ]; then log "ADVARSEL: databasekopien $UPDB mangler - databasen beholdes, som den er"; return 0; fi
    if [ "$STALE" -eq 1 ]; then
        # STALE: den nye version har kørt og skrevet data længe efter opdateringen — ingen automatisk gendannelse
        set_aside
        log "ADVARSEL: databasen er skrevet over 1 time efter den afbrudte opdatering - den gendannes IKKE automatisk; kopien er gemt som $KEPT - kontrollér serveren"
        DBNOTE=" - databasen er ikke gendannet automatisk (den nye version har kørt over 1 time; kopien er gemt som $KEPT) - kontrollér serveren"
        return 0
    fi
    [ -n "$S_SCHEMA" ] || { log "ADVARSEL: kopiens schema_version er ukendt - databasen beholdes"; return 0; }
    NOWS=$(tool_at "$REL/$1" update db-schema 2>/dev/null | sed -n 's/^schema_version=\([0-9]\{1,6\}\)$/\1/p' | head -n 1)
    if [ -z "$NOWS" ]; then
        log "ADVARSEL: databasens skema kunne ikke læses - databasen beholdes"
    elif [ "$NOWS" -gt "$S_SCHEMA" ]; then
        log "Databasens schema_version er hævet ($S_SCHEMA -> $NOWS) - kopien fra før opdateringen gendannes"
        if tool_at "$REL/$1" --yes update db-restore "$UPDB" >> "$LOG" 2>&1; then
            log "Databasen er gendannet"
        else
            KEEP="$(uniq_base failed-restore).db"
            mv -f "$UPDB" "$KEEP" && touch "$KEEP"      # (mv bevarer mtime — 30-dages-oprydningen regner fra nu)
            log "FEJL: databasekopien kunne ikke gendannes - den nuværende database beholdes; kopien er gemt som $KEEP (gendan med: scada-tool backup restore)"
            DBNOTE=" - men databasen kunne ikke gendannes (kopien er gemt som $KEEP)"
        fi
    else
        log "Databasens skema er uændret ($NOWS) - databasen beholdes"
    fi
}
DBNOTE=""; KEPT=""
# Gem en afbrudt opdaterings databasekopi og tilstand til side (slettes aldrig her; ryddes efter 30 dage)
set_aside() {
    base=$(uniq_base interrupted-update)
    # touch: mv bevarer ændringstiden — ellers kunne 30-dages-oprydningen slette en kopi, der lige er sat til side
    if [ -f "$UPDB" ]; then KEPT="$base.db"; mv -f "$UPDB" "$KEPT" && touch "$KEPT"; fi
    if [ -f "$UPSTATE" ]; then mv -f "$UPSTATE" "$base.state" && touch "$base.state"; fi
    return 0
}
# Afbrudt FØR skiftet (eller skiftet tilbage, før tilstanden blev ryddet): den gamle version er urørt; previous som før opdateringen
aborted_before_switch() {
    log "Opdateringen blev afbrudt før skiftet - $CUR kører stadig"
    if [ -n "$S_PREV" ] && [ "$S_PREV" != "$CUR" ] && is_release "$S_PREV"; then
        set_previous "$S_PREV"
    elif [ -z "$S_PREV" ] && [ "$(link_name "$REL/previous")" = "$CUR" ]; then
        rm -f "$REL/previous"
    fi
    rm -f "$UPSTATE" "$UPDB"
    status rolled_back "Opdateringen blev afbrudt (strømsvigt eller genstart) - forrige version kører stadig" "$CUR" "${S_FROM:-$CUR}"
}
# Ændringstid (epoch) for en fil, 0 hvis den ikke findes (følger ikke symlinks)
mtime() { stat -c %Y "$1" 2>/dev/null || echo 0; }
STALE_S=3600
# Databasekopier fra afbrudte opdateringer og fejlede gendannelser ryddes efter 30 dage (vist af `scada-maint status`)
find "$W" -maxdepth 1 -type f \( -name 'interrupted-update-*' -o -name 'failed-restore-*' \) -mtime +30 -exec rm -f {} + 2>/dev/null

# Ældre installation (almindelig programmappe, før v6.30.0): intet at genoprette her
if [ -d "$APP" ] && [ ! -L "$APP" ]; then
    say "almindelig programmappe (før release-mapper) - intet at gøre"
    finish 0
fi

CUR=$(link_name "$APP")
APPLYING=0
grep -q '"state":"applying"' "$STATUS" 2>/dev/null && APPLYING=1
[ -f "$UPSTATE" ] && [ ! -L "$UPSTATE" ] && HAVE_STATE=1
S_FROM=""; S_PREV=""; S_DB=0; S_SCHEMA=""
if [ "$HAVE_STATE" -eq 1 ]; then
    S_FROM=$(state_field "$UPSTATE" FROM_REL "$NAME_RE")
    S_PREV=$(state_field "$UPSTATE" PREV_REL "$NAME_RE")
    S_DB=$(state_field "$UPSTATE" DB_COPY '^[01]$')
    S_SCHEMA=$(state_field "$UPSTATE" DB_SCHEMA '^[0-9]{1,6}$')
    S_ACTIVE=$(state_field "$UPSTATE" SERVICE_ACTIVE '^[01]$')
fi
# STALE = der er bevis for, at den nye version har kørt længe efter opdateringen: databasen (den nyeste af scada.db og scada.db-wal) er
# ændret mindst 1 time efter TS i update.state. Nedetid tæller ikke (en maskine, der har været slukket i timer, er ikke STALE). Mangler
# TS, regnes den som STALE (sikker side). Sikker regel for STALE: ingen automatisk databasegendannelse, og koden skiftes kun, hvis den
# aktuelle version er ufuldstændig.
STALE=0
if [ "$HAVE_STATE" -eq 1 ]; then
    S_TS=$(state_field "$UPSTATE" TS '^[0-9]{1,12}$')
    DBM=$(mtime "$DATADIR/scada.db"); WALM=$(mtime "$DATADIR/scada.db-wal")
    [ "$WALM" -gt "$DBM" ] && DBM=$WALM
    if [ -z "$S_TS" ] || [ $(( DBM - S_TS )) -ge "$STALE_S" ]; then STALE=1; fi
fi
INTERRUPTED=0
{ [ "$HAVE_STATE" -eq 1 ] || [ "$APPLYING" -eq 1 ]; } && INTERRUPTED=1

# ---------------------------------------------------------------- den aktuelle version er hel og godkendt
if [ -n "$CUR" ] && is_release "$CUR" && [ -f "$REL/$CUR/.ok" ]; then
    if [ "$HAVE_STATE" -eq 1 ] && [ "$CUR" != "$S_FROM" ]; then
        # Opdateringen nåede at blive godkendt (.ok), men ikke at rydde op: gør det færdigt. Også med tom FROM_REL (overgangen fra en
        # almindelig mappe, afbrudt før tilstanden blev skrevet om), når den nye version siden er godkendt (apply-update.sh's tjek)
        log "Opdateringen til $CUR var godkendt, men ikke afsluttet - afslutter"
        if [ "$S_DB" = 1 ] && [ -f "$UPDB" ]; then mv -f "$UPDB" "$LASTDB"; else rm -f "$LASTDB"; fi
        mv -f "$UPSTATE" "$LASTSTATE"
        status done "Opdateret til $(label "$CUR")" "$S_FROM" "$CUR"
    elif [ "$HAVE_STATE" -eq 0 ] && [ "$APPLYING" -eq 1 ]; then
        # Status "applying" uden tilstand (fx en hjælper fra før v6.30.0, eller tilstanden er allerede afsluttet): den aktuelle,
        # godkendte version kører — opdateringen meldes afsluttet med den version, der faktisk er installeret
        log "Opdateringen stod som i gang, men $CUR er godkendt og aktuel - meldes afsluttet"
        status done "Opdateringen er afsluttet - $(label "$CUR") kører" "$CUR" "$CUR"
    elif [ "$HAVE_STATE" -eq 1 ]; then
        aborted_before_switch           # (CUR == FROM_REL)
    else
        say "$CUR er godkendt - intet at gøre"
    fi
    finish 0
fi

# ---------------------------------------------------------------- aktuel version mangler, er brudt eller aldrig godkendt
if [ -z "$CUR" ]; then
    WHY="programmappen $APP mangler eller peger ikke på en gyldig version"
elif ! is_release "$CUR"; then
    WHY="$CUR er ufuldstændig"
elif [ "$HAVE_STATE" -eq 1 ] && [ "$CUR" = "$S_FROM" ]; then
    # Hel version fra før opdateringen, blot uden .ok: den nye version er aldrig blevet aktuel (eller hjælperen nåede at skifte
    # tilbage) — afbrudt før skiftet, intet at skifte. (Før STALE-tjekket: STALE handler om, at den NYE version har kørt længe.)
    aborted_before_switch
    finish 0
elif [ "$STALE" -eq 1 ]; then
    # Hel version, der har kørt over 1 time efter en afbrudt opdatering (STALE): ingen automatisk tilbagerulning (hverken kode eller
    # database) — den nye version kan have kørt og skrevet data. Den startes; kopien og tilstanden gemmes til en manuel beslutning.
    set_aside
    log "ADVARSEL: $CUR er ikke godkendt, men har kørt over 1 time efter en afbrudt opdatering - ingen automatisk tilbagerulning; den startes${KEPT:+ (databasekopien er gemt som $KEPT)} - kontrollér serveren"
    status failed "En opdatering blev afbrudt, og $(label "$CUR") har kørt over 1 time efter den - den startes uden automatisk tilbagerulning${KEPT:+; databasekopien er gemt som $KEPT} - kontrollér serveren (scada-tool status)" "$CUR" "$CUR"
    finish 0
elif [ "$INTERRUPTED" -eq 0 ]; then
    # Hel, men aldrig godkendt, uden en afbrudt opdatering (fx installeret i hånden, eller svarede for sent): den startes, som den er.
    # Et skift her kunne sætte en ældre version på en database, den nye har migreret (og gammel kode skriver schema_version ned).
    log "ADVARSEL: $CUR er ikke godkendt (.ok mangler), men er hel og ikke en del af en afbrudt opdatering - den beholdes"
    finish 0
else
    WHY="$CUR er aldrig godkendt (.ok mangler)"
fi
# Mål: versionen fra før opdateringen, ellers den nyeste godkendte (efter tidspunktet for .ok)
TARGET=""
if [ -n "$S_FROM" ] && [ "$S_FROM" != "$CUR" ] && is_release "$S_FROM"; then
    TARGET=$S_FROM
else
    BEST=0
    for d in $(ls -A "$REL" 2>/dev/null); do
        [ "$d" != "$CUR" ] && is_release "$d" && [ -f "$REL/$d/.ok" ] || continue
        t=$(stat -c %Y "$REL/$d/.ok" 2>/dev/null || echo 0)
        if [ "$t" -ge "$BEST" ]; then BEST=$t; TARGET=$d; fi
    done
fi
if [ -z "$TARGET" ] && ! is_release "$CUR"; then
    # Ingen godkendt version, og den aktuelle er brudt/ufuldstændig: hellere den nyeste HELE version (uden .ok) end slet ingen
    BEST=0
    for d in $(ls -A "$REL" 2>/dev/null); do
        [ "$d" != "$CUR" ] && is_release "$d" || continue
        t=$(mtime "$REL/$d/version.json")
        if [ "$t" -ge "$BEST" ]; then BEST=$t; TARGET=$d; fi
    done
    [ -n "$TARGET" ] && log "ADVARSEL: ingen godkendt version - bruger den nyeste hele version $TARGET (ikke godkendt)"
fi
if [ -z "$TARGET" ]; then
    log "$WHY, og der er ingen anden godkendt version at skifte til - intet ændret"
    if [ "$INTERRUPTED" -eq 1 ]; then
        rm -f "$UPSTATE"
        status failed "Opdateringen blev afbrudt, og der er ingen forrige version at gå tilbage til - kontrollér serveren" "${CUR:-$S_FROM}" "${CUR:-$S_FROM}"
    fi
    finish 0
fi
require_stopped "skiftet fra ${CUR:-den brudte version} til $TARGET"
log "$WHY - skifter til $TARGET"

# Databasen: kun når kopien hører til målet (versionen fra før opdateringen)
if [ "$TARGET" = "$S_FROM" ]; then restore_db_if_raised "$TARGET"; fi

switch_app "$TARGET" || { log "FEJL: symlinket kunne ikke skiftes til $TARGET"; exit 1; }
SWITCHED_HERE=1
if [ -n "$S_PREV" ] && [ "$S_PREV" != "$TARGET" ] && is_release "$S_PREV"; then
    set_previous "$S_PREV"
elif [ "$(link_name "$REL/previous")" = "$TARGET" ]; then
    rm -f "$REL/previous"
fi
sync
rm -f "$UPSTATE" "$UPDB"            # (en kopi, der ikke kunne gendannes, er allerede flyttet til failed-restore-*.db)
log "Aktuel version: $TARGET"
if [ "$INTERRUPTED" -eq 1 ]; then
    status rolled_back "Opdateringen blev afbrudt (strømsvigt eller genstart) - forrige version er gendannet$DBNOTE" "$TARGET" "${CUR:-$TARGET}"
else
    status rolled_back "Den installerede version var ufuldstændig ved opstart - $(label "$TARGET") er gendannet" "$TARGET" "${CUR:-$TARGET}"
fi
finish 0
