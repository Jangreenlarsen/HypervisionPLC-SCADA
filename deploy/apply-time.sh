#!/bin/sh
# Anvend tidsopsætningen fra System › Konfiguration › Tid: chrony (opstrøms servere, tilbyd tid til anlægsnettet, nødkilde) og maskinens
# tidszone. Køres som ROOT af systemd (hypervisionplc-scada-time.service, udløst af .path-enheden når time.request findes) — aldrig
# direkte af tjenesten.
#
# Kopieres af install.sh til /usr/local/lib/hypervisionplc-scada/ — UDEN FOR programmappen, som en opdatering erstatter.
#
# SIKKERHED (samme model som apply-config.sh): Tjenesten (brugeren 'scada') ejer <data>/config og kan lægge hvad som helst dér, også
# symlinks. Derfor
#   * læser/skriver root KUN i sin egen mappe $W (root-ejet, 0755) — resultat, log og arbejdskopien af anmodningen;
#   * anmodningen flyttes (mv, ikke kopi) ind i $W før den læses, og et symlink afvises;
#   * ingen værdi fra anmodningen når et shell eller en konfigurationsfil uden at være valideret HER (samme regler som
#     backend/app/services/timesync.py): værtsnavne/IPv4 efter mønster, net som IPv4/præfiks 8-32, højst 8 servere og 8 net,
#     tidszone som et navn, der findes under $ZONEINFO. Der skrives aldrig fri tekst i chrony's opsætning.
#   * chrony's opsætning skrives som ÉN drop-in ($DROPIN, kun denne SCADA ejer den), først i $W og syntakstjekket, derefter
#     atomisk på plads (mv i samme mappe). 'Brug kun disse servere' og en manglende 'confdir'-linje ændrer chrony.conf (kommentarer
#     #hv-disabled# på pool/server/peer/sourcedir; atomisk skrivning, sikkerhedskopi i $W/chrony.conf.bak). Før genstarten kontrolleres med
#     `chronyd -p`, at drop-in'ens linjer står i den SAMLEDE opsætning. Fejler det, eller genstarten, gendannes både drop-in og chrony.conf.
#   * tidszonen sættes uafhængigt af chrony-trinnet (resultatfilens `timezone`); SCADA'ens "anvendte" tidszone bygger på den.
#
# Intet nyt åbnes mod nettet af scriptet selv: chronyd lytter på UDP 123, når der findes en `allow`-linje. En eventuel firewall skal
# åbnes af ejeren (UDP 123 fra PLC'ernes net) — time-info.py melder, om en aktiv firewall er set.
#
# Til test kan kommandoer og mapper overstyres: CHRONYD, CHRONYC, SOURCES_WAIT, SYSTEMCTL, TIMEDATECTL, TIMEOUT_CMD, DATA, STATE, DROPIN, CHRONYCONF, ZONEINFO, PY3, INFO.
set -u
set -f   # ingen glob-udvidelse af uquotede variabler
export PATH="/usr/local/sbin:/usr/sbin:/sbin:/usr/local/bin:/usr/bin:/bin"

CHRONYD=${CHRONYD:-chronyd}
CHRONYC=${CHRONYC:-chronyc}
SOURCES_WAIT=${SOURCES_WAIT:-25}     # sekunder, der ventes på en tidskilde efter 'Brug kun disse servere' (test: 0)
SYSTEMCTL=${SYSTEMCTL:-systemctl}
TIMEDATECTL=${TIMEDATECTL:-timedatectl}
TIMEOUT_CMD=${TIMEOUT_CMD:-timeout}
PY3=${PY3:-python3}
INFO=${INFO:-/usr/local/lib/hypervisionplc-scada/time-info.py}
DATA=${DATA:-/var/lib/hypervisionplc-scada}
W=${STATE:-/var/lib/hypervisionplc-scada-net}
DROPIN=${DROPIN:-/etc/chrony/conf.d/hypervisionplc-scada.conf}
CHRONYCONF=${CHRONYCONF:-/etc/chrony/chrony.conf}
ZONEINFO=${ZONEINFO:-/usr/share/zoneinfo}
REQ=$DATA/config/time.request
WORK=$W/time.request.work
LOG=$W/time.log
RESULT=$W/time-apply.json
NEWDROP=$W/dropin.new
PREVDROP=$W/dropin.prev
MAX_SERVERS=8
MAX_NETS=8

log() { printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$LOG"; }

ID=0
BY=ukendt
# Kun tegn der er sikre i JSON (beskederne er vores egne konstanter; ID og BY er renset)
result() {
    # $1 = ok|failed, $2 = besked, $3 = chrony (ok|unchanged|skipped|missing|failed), $4 = tidszone (changed|unchanged|failed)
    printf '{"id":"%s","state":"%s","message":"%s","chrony":"%s","timezone":"%s","by":"%s","ts":%s}\n' \
        "$ID" "$1" "$2" "${3:-skipped}" "${4:-unchanged}" "$BY" "$(date +%s)" > "$RESULT.tmp"
    chmod 0644 "$RESULT.tmp"
    mv "$RESULT.tmp" "$RESULT"
}
refresh_info() { [ -f "$INFO" ] && STATE=$W $PY3 -I "$INFO" >> "$LOG" 2>&1; return 0; }

mkdir -p "$W" || exit 1
chmod 0755 "$W"

[ -e "$REQ" ] || [ -L "$REQ" ] || exit 0

# Tag anmodningen ind i root-mappen med ÉT atomisk mv (et symlink flyttes som symlink og afvises nedenfor)
rm -f "$WORK"
mv "$REQ" "$WORK" 2>/dev/null || exit 0
: > "$LOG"
# En afvist/mislykket ændring meldes i resultatfilen (og vises i web-siden) og afslutter med 0: enheden står ikke som "failed" i systemd
# (Status ville ellers advare om en fejlet enhed, til nogen nulstiller den), og en fejlslagen anmodning udløser ikke .path-enheden igen.
fail() { log "FEJL: $1"; result failed "$1" "${2:-skipped}" "${3:-unchanged}"; rm -f "$WORK"; refresh_info; exit 0; }
[ -L "$WORK" ] && fail "Anmodningen er ikke en almindelig fil"
[ -f "$WORK" ] || fail "Anmodningen mangler"

field() { sed -n "s/^$1=//p" "$WORK" | head -n 1; }
ID=$(field ID | tr -cd 'A-Za-z0-9' | cut -c1-16); ID=${ID:-0}
BY=$(field BY | tr -cd 'A-Za-z0-9_.@-' | cut -c1-64); BY=${BY:-ukendt}
SERVERS_RAW=$(field SERVERS); ALLOW_RAW=$(field ALLOW); SERVE=$(field SERVE); EMERGENCY=$(field EMERGENCY); TIMEZONE=$(field TIMEZONE)
ONLY=$(field ONLY); ONLY=${ONLY:-0}
rm -f "$WORK"

# ---------------------------------------------------------------- validering (INTET røres, før alt er gyldigt)
is_ipv4() {
    [ -n "$1" ] || return 1
    printf '%s' "$1" | awk -F. 'NF==4 { for (i=1;i<=4;i++) { if ($i !~ /^[0-9]+$/ || length($i) > 3 || $i+0 > 255) exit 1 } exit 0 } { exit 1 }'
}
# Et gyldigt værtsnavn: etiketter på 1-63 tegn (bogstaver, tal, bindestreg; ikke først/sidst), højst 253 tegn i alt
is_hostname() {
    [ -n "$1" ] && [ "${#1}" -le 253 ] || return 1
    printf '%s' "$1" | grep -Eq '^[A-Za-z0-9.-]+$' || return 1
    printf '%s' "$1" | awk -F. '{ for (i = 1; i <= NF; i++) { if (length($i) < 1 || length($i) > 63 || $i ~ /^-/ || $i ~ /-$/) exit 1 } exit 0 }'
}
# Ikke 0.x, 127.x (loopback), 169.254.x (link-local) eller 224 og op (multicast/reserveret) — som validate_servers/validate_nets i backend
bad_first_octet() {
    case "$1" in 0.*|127.*|169.254.*|22[4-9].*|2[3-5][0-9].*) return 0 ;; esac
    return 1
}

case "$SERVE" in 0|1) ;; *) fail "Ugyldig værdi for tilbyd tid" ;; esac
case "$EMERGENCY" in 0|1) ;; *) fail "Ugyldig værdi for nødkilde" ;; esac
case "$ONLY" in 0|1) ;; *) fail "Ugyldig værdi for kun disse servere" ;; esac
[ "$EMERGENCY" = 0 ] || [ "$SERVE" = 1 ] || fail "Nødkilde kræver, at SCADA tilbyder tid"

SERVERS=""; n=0
for s in $(printf '%s' "$SERVERS_RAW" | tr ',' ' '); do
    n=$((n + 1)); [ "$n" -le "$MAX_SERVERS" ] || fail "For mange tidsservere (højst $MAX_SERVERS)"
    is_hostname "$s" || fail "Ugyldig tidsserver"
    if printf '%s' "$s" | grep -Eq '^[0-9.]+$'; then
        is_ipv4 "$s" || fail "Ugyldig IPv4-adresse som tidsserver"
        bad_first_octet "$s" && fail "Adressen kan ikke bruges som tidsserver"
    fi
    case "$s" in localhost|localhost.localdomain) fail "localhost kan ikke bruges som tidsserver" ;; esac
    SERVERS="${SERVERS:+$SERVERS }$s"
done

NETS=""; n=0
for c in $(printf '%s' "$ALLOW_RAW" | tr ',' ' '); do
    n=$((n + 1)); [ "$n" -le "$MAX_NETS" ] || fail "For mange net (højst $MAX_NETS)"
    addr=${c%/*}; pfx=${c#*/}
    [ "$addr" != "$c" ] || fail "Et net skal skrives som adresse/præfiks, fx 192.168.1.0/24"
    is_ipv4 "$addr" || fail "Ugyldig adresse i et net"
    bad_first_octet "$addr" && fail "Nettet kan ikke bruges"
    printf '%s' "$pfx" | grep -Eq '^(8|9|[12][0-9]|3[0-2])$' || fail "Netpræfikset skal være mellem 8 og 32"
    NETS="${NETS:+$NETS }$c"
done
{ [ "$SERVE" = 0 ] || [ -n "$NETS" ]; } || fail "Angiv mindst ét net, der må hente tid"
{ [ "$ONLY" = 0 ] || [ -n "$SERVERS" ]; } || fail "Brug kun disse servere kræver mindst én tidsserver (ellers ville maskinen stå uden tidskilde)"

printf '%s' "$TIMEZONE" | grep -Eq '^[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+){0,2}$' || fail "Ugyldig tidszone"
[ -f "$ZONEINFO/$TIMEZONE" ] || fail "Tidszonen findes ikke på maskinen"

log "Anmodet af $BY: servere=[$SERVERS] kun-disse=$ONLY tilbyd=$SERVE net=[$NETS] nødkilde=$EMERGENCY tidszone=$TIMEZONE"

# ---------------------------------------------------------------- chrony
# Kører som en funktion, så en fejl her ikke stopper tidszonen (de to trin er uafhængige: tidszonen sættes også, selv om chrony fejler).
chrony_state=skipped
CHRONY_MSG=""
MODIFIED_CONF=0
CONFTMP=$(dirname "$CHRONYCONF")/.chrony.conf.hv-new      # i SAMME mappe som chrony.conf, så mv er atomisk
CONFBAK=$W/chrony.conf.bak                                 # chrony.conf som den var, før denne kørsel ændrede den
chrony_fail() { chrony_state=${2:-failed}; CHRONY_MSG=$1; log "FEJL: $1"; return 1; }
restore_conf() {
    if [ "$MODIFIED_CONF" = 1 ] && [ -f "$CONFBAK" ]; then
        if cp -p "$CONFBAK" "$CONFTMP" && mv "$CONFTMP" "$CHRONYCONF"; then MODIFIED_CONF=0; log "chrony.conf gendannet"; else rm -f "$CONFTMP"; log "chrony.conf kunne ikke gendannes — sikkerhedskopi: $CONFBAK"; fi
    fi
}

do_chrony() {
    {
        printf '# Sat af HypervisionPLC SCADA (System > Konfiguration > Tid) — overskrives ved næste ændring, ret den ikke i hånden.\n'
        for s in $SERVERS; do printf 'server %s iburst prefer\n' "$s"; done
        if [ "$SERVE" = 1 ]; then for c in $NETS; do printf 'allow %s\n' "$c"; done; printf 'ratelimit interval 3 burst 8 leak 2\n'; fi
        [ "$EMERGENCY" = 1 ] && printf 'local stratum 10 orphan\n'
        true
    } > "$NEWDROP" || { chrony_fail "Drop-in kunne ikke skrives"; return 1; }
    # chronyd -p læser opsætningen og udskriver den. Kan chronyd ikke -p (gammel version), springes syntakstjek og kontrol nedenfor over.
    HAVE_P=0
    $TIMEOUT_CMD 10 $CHRONYD -p -f /dev/null >/dev/null 2>&1 && HAVE_P=1
    if [ "$HAVE_P" = 1 ]; then
        # Debians AppArmor-profil for chronyd lader den kun læse sine egne mapper (fx /etc/chrony) — også med -p og som root. Kandidaten
        # syntakstjekkes derfor fra /etc/chrony under et navn uden .conf (confdir indlæser kun *.conf, og den kørende chronyd læser kun ved start).
        CHECKDROP=$(dirname "$CHRONYCONF")/.hv-check-dropin
        if ! { cp "$NEWDROP" "$CHECKDROP" && chmod 0644 "$CHECKDROP"; }; then
            rm -f "$CHECKDROP" "$NEWDROP"; chrony_fail "Opsætningen kunne ikke kontrolleres — intet er ændret"; return 1
        fi
        if ! $TIMEOUT_CMD 10 $CHRONYD -p -f "$CHECKDROP" >> "$LOG" 2>&1; then
            rm -f "$CHECKDROP" "$NEWDROP"; chrony_fail "chrony afviste opsætningen — intet er ændret"; return 1
        fi
        rm -f "$CHECKDROP"
    else
        log "chronyd -p understøttes ikke — syntakstjek og kontrol springes over (værdierne er valideret)"
    fi

    # chrony.conf: (1) 'Brug kun disse servere' kommenterer pool/server/peer/sourcedir ud (#hv-disabled#) og gendanner dem, når det slås fra;
    # (2) 'confdir' skal findes, så drop-in'en læses. Ændringen bygges i $W, skrives atomisk (tmp i samme mappe + mv), og den gamle
    # fil gemmes i $CONFBAK (bruges ved gendannelse). Et symlink røres ikke: kontrollen nedenfor melder, om drop-in'en alligevel læses.
    if [ -f "$CHRONYCONF" ] && [ ! -L "$CHRONYCONF" ]; then
        awk -v only="$ONLY" '
            only == 1 && tolower($0) ~ /^[ \t]*(pool|server|peer|sourcedir)[ \t]/ { print "#hv-disabled# " $0; next }
            only == 0 && /^#hv-disabled# / { sub(/^#hv-disabled# /, ""); print; next }
            { print }' "$CHRONYCONF" > "$W/chrony.conf.new" || { chrony_fail "chrony.conf kunne ikke læses"; return 1; }
        if ! grep -Eq '^[[:space:]]*confdir[[:space:]]+(.*[[:space:]])?'"$(dirname "$DROPIN" | sed 's/[.]/\\./g')"'([[:space:]]|$)' "$W/chrony.conf.new"; then
            printf '\n# Sat af HypervisionPLC SCADA\nconfdir %s\n' "$(dirname "$DROPIN")" >> "$W/chrony.conf.new"
        fi
        if ! cmp -s "$W/chrony.conf.new" "$CHRONYCONF"; then
            cp -p "$CHRONYCONF" "$CONFBAK" || { chrony_fail "chrony.conf kunne ikke sikkerhedskopieres — intet er ændret"; return 1; }
            if cp -p "$CHRONYCONF" "$CONFTMP" && cat "$W/chrony.conf.new" > "$CONFTMP" && mv "$CONFTMP" "$CHRONYCONF"; then
                MODIFIED_CONF=1
                log "chrony.conf ændret (kun-disse-servere=$ONLY, confdir sikret; sikkerhedskopi: $CONFBAK)"
            else
                rm -f "$CONFTMP"; chrony_fail "chrony.conf kunne ikke opdateres — intet er ændret"; return 1
            fi
        fi
        rm -f "$W/chrony.conf.new"
    fi
    mkdir -p "$(dirname "$DROPIN")" || { restore_conf; chrony_fail "Mappen til chrony's drop-in kunne ikke oprettes"; return 1; }
    if [ -f "$DROPIN" ] && [ ! -L "$DROPIN" ] && cmp -s "$NEWDROP" "$DROPIN" && [ "$MODIFIED_CONF" = 0 ]; then
        chrony_state=unchanged
        rm -f "$NEWDROP"
        return 0
    fi
    had_prev=0
    if [ -f "$DROPIN" ] && [ ! -L "$DROPIN" ]; then
        cp -p "$DROPIN" "$PREVDROP" || { rm -f "$NEWDROP"; restore_conf; chrony_fail "Den forrige drop-in kunne ikke sikkerhedskopieres — intet er ændret"; return 1; }
        had_prev=1
    fi
    restore_all() {
        if [ "$had_prev" = 1 ]; then cp "$PREVDROP" "$DROPIN.hv-new" && mv "$DROPIN.hv-new" "$DROPIN"; else rm -f "$DROPIN"; fi
        restore_conf
        $TIMEOUT_CMD 60 $SYSTEMCTL restart chrony >> "$LOG" 2>&1
    }
    if ! { cp "$NEWDROP" "$DROPIN.hv-new" && chmod 0644 "$DROPIN.hv-new" && mv "$DROPIN.hv-new" "$DROPIN"; }; then
        rm -f "$DROPIN.hv-new" "$NEWDROP"; restore_conf; chrony_fail "Drop-in kunne ikke skrives"; return 1
    fi
    rm -f "$NEWDROP"
    # Kontrol: læser chrony drop-in'ens linjer i den SAMLEDE opsætning (også ved et symlinket chrony.conf eller en confdir, der peger et andet sted hen)?
    if [ "$HAVE_P" = 1 ]; then
        if ! $TIMEOUT_CMD 10 $CHRONYD -p -f "$CHRONYCONF" > "$W/chrony.parsed" 2>> "$LOG"; then
            restore_all; chrony_fail "chrony kan ikke læse den samlede opsætning (chrony.conf) — den forrige er gendannet"; return 1
        fi
        missing=0
        # hele direktiver (ikke delstrenge): 'server <vært>' / 'allow <net>' som begyndelsen af en linje, uanset rækkefølgen af tilvalg
        for s in $SERVERS; do grep -Eiq "^[[:space:]]*server[[:space:]]+$(printf '%s' "$s" | sed 's/[.]/\\./g')([[:space:]]|\$)" "$W/chrony.parsed" || missing=1; done
        if [ "$SERVE" = 1 ]; then for c in $NETS; do grep -Eiq "^[[:space:]]*allow[[:space:]]+$(printf '%s' "$c" | sed 's/[.]/\\./g')([[:space:]]|\$)" "$W/chrony.parsed" || missing=1; done; fi
        [ "$EMERGENCY" = 0 ] || grep -Eiq '^[[:space:]]*local[[:space:]].*orphan' "$W/chrony.parsed" || missing=1
        rm -f "$W/chrony.parsed"
        if [ "$missing" = 1 ]; then
            restore_all
            chrony_fail "chrony læser ikke SCADA's opsætning (chrony.conf mangler 'confdir ${DROPIN%/*}' eller er et symlink) — den forrige er gendannet"; return 1
        fi
    fi
    if $TIMEOUT_CMD 60 $SYSTEMCTL restart chrony >> "$LOG" 2>&1 && sleep 1 && $SYSTEMCTL is-active --quiet chrony; then
        # 'Brug kun disse servere': Debians pool er slået fra, så nås ingen af de angivne servere, står maskinen uden tidskilde. Vent på
        # mindst én kilde (^* eller ^+ i chronyc sources); ellers gendannes (pool sat tilbage) og ændringen meldes mislykket.
        if [ "$ONLY" = 1 ] && command -v "$CHRONYC" >/dev/null 2>&1; then
            waited=0; reached=0
            while :; do
                if $TIMEOUT_CMD 5 $CHRONYC -n -c sources 2>/dev/null | awk -F, '($1 == "^" || $1 == "=" || $1 == "#") && ($2 == "*" || $2 == "+") { f = 1 } END { exit f ? 0 : 1 }'; then reached=1; break; fi
                [ "$waited" -lt "$SOURCES_WAIT" ] || break
                sleep 5; waited=$((waited + 5))
            done
            if [ "$reached" = 0 ]; then
                restore_all
                chrony_fail "ingen af de angivne servere kunne nås inden for ${SOURCES_WAIT} sekunder — den forrige opsætning er sat tilbage"; return 1
            fi
        fi
        chrony_state=ok
        log "chrony genstartet med den nye opsætning"
        return 0
    fi
    restore_all
    chrony_fail "chrony kunne ikke starte med den nye opsætning — den forrige er gendannet"
    return 1
}

need_chrony=0
{ [ -n "$SERVERS" ] || [ "$SERVE" = 1 ]; } && need_chrony=1
chrony_failed=0
if command -v "$CHRONYD" >/dev/null 2>&1; then
    do_chrony || chrony_failed=1
else
    chrony_state=missing
    log "chrony er ikke installeret"
    if [ "$need_chrony" = 1 ]; then
        CHRONY_MSG="chrony er ikke installeret på maskinen — kør 'sudo apt install chrony' (kræver internet) og gem igen"
        chrony_failed=1
    fi
fi

# ---------------------------------------------------------------- tidszone (maskinen; SCADA'en og PLC'erne følger samme navn)
# Uafhængig af chrony-trinnet: også når chrony fejler, sættes tidszonen. Resultatfilens `timezone` (changed|unchanged|failed) er det, SCADA'en
# bygger sin "anvendte" tidszone på.
tz_state=unchanged
TZ_MSG=""
cur=$($TIMEDATECTL show -p Timezone --value 2>/dev/null | tr -d '\n')
if [ "$cur" != "$TIMEZONE" ]; then
    if $TIMEOUT_CMD 30 $TIMEDATECTL set-timezone "$TIMEZONE" >> "$LOG" 2>&1; then
        tz_state=changed
        log "Tidszonen sat til $TIMEZONE (var: ${cur:-ukendt})"
    else
        tz_state=failed
        TZ_MSG="Tidszonen kunne ikke sættes på maskinen"
        log "FEJL: $TZ_MSG"
    fi
fi

log "Færdig: chrony=$chrony_state tidszone=$tz_state"
if [ "$chrony_failed" = 1 ] || [ "$tz_state" = failed ]; then
    msg="${CHRONY_MSG}${CHRONY_MSG:+${TZ_MSG:+. }}${TZ_MSG}"
    result failed "$msg" "$chrony_state" "$tz_state"
else
    result ok "Tidsopsætningen er anvendt" "$chrony_state" "$tz_state"
fi
refresh_info
exit 0
