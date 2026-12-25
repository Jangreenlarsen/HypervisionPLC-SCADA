#!/bin/sh
# Anvend en netværksændring fra System › Konfiguration. Køres som ROOT af systemd
# (hypervisionplc-scada-config.service, udløst af .path-enheden når network.request findes) — aldrig direkte af tjenesten.
#
# Kopieres af install.sh til /usr/local/lib/hypervisionplc-scada/ — UDEN FOR programmappen, som en opdatering erstatter.
#
# SIKKERHED: Tjenesten (brugeren 'scada') ejer <data>/config og kan lægge hvad som helst dér, også symlinks. Derfor
#   * læser/skriver root KUN i sin egen mappe $W (root-ejet, 0755) — status, log og arbejdskopien af anmodningen;
#   * anmodningen flyttes (mv, ikke kopi) ind i $W før den læses, og et symlink afvises;
#   * confirm/revert i <data>/config bruges kun som "findes?"-signaler (aldrig læst) og fjernes med rm;
#   * ingen værdi fra anmodningen når et shell: alt valideres her igen (samme regler som backend/app/services/netconfig.py).
#
# LOCKOUT-BESKYTTELSE: ændringen anvendes med --temporary (kun i hukommelsen) og gøres først varig, når brugeren har
# BEKRÆFTET fra den nye adresse. Uden bekræftelse (eller ved Fortryd) genindlæses den gemte profil. Dør scriptet, eller
# genstarter maskinen, mens der ventes, er den varige profil urørt → den gamle opsætning vender tilbage af sig selv;
# ExecStopPost kører desuden `--recover`.
#
# KONTROL FØR BEKRÆFTELSE (DRI-10): efter at ændringen er anvendt, og før der ventes på bekræftelsen, tjekkes det NYE netværk — ligger
# gatewayen i subnettet, svarer den på ARP, og kan PLC'erne nås (kun en TCP-forbindelse, ingen data)? Resultatet skrives til
# <state>/netcheck.json og vises i web-siden; ved en fejl kræver bekræftelsen et aktivt valg. Selve tilbagerulningen (fristen) er uændret.
#
# Til test kan kommandoer og mapper overstyres: NMCLI, HOSTNAMECTL, DATA, STATE, TIMEOUT_CMD, RUNNM, IPCMD, PY3.
# Efter en bekræftet ændring skrives <state>/watchdog.conf til DHCP-vagten (deploy/net-watchdog.sh).
set -u
set -f   # ingen glob-udvidelse af uquotede variabler
export PATH="/usr/local/sbin:/usr/sbin:/sbin:/usr/local/bin:/usr/bin:/bin"

NMCLI=${NMCLI:-nmcli}
HOSTNAMECTL=${HOSTNAMECTL:-hostnamectl}
TIMEOUT_CMD=${TIMEOUT_CMD:-timeout}
HOSTNAME_CMD=${HOSTNAME_CMD:-hostname}
DATA=${DATA:-/var/lib/hypervisionplc-scada}
W=${STATE:-/var/lib/hypervisionplc-scada-net}
C=$DATA/config
REQ=$C/network.request
CONFIRM=$C/network.confirm
REVERT=$C/network.revert
STATUS=$W/status.json
LOG=$W/network.log
WORKREQ=$W/request.work
NM_T=40   # sekunder pr. nmcli-kald (hænger NetworkManager, skal vi stadig nå at gendanne)
IFUP=${IFUP:-ifup}
IFDOWN=${IFDOWN:-ifdown}
IFFILE=${IFFILE:-/etc/network/interfaces}
RESOLV=${RESOLV:-/etc/resolv.conf}
HOSTS=${HOSTS:-/etc/hosts}
CAPS=$W/capabilities     # skrives af install.sh: backend=nm|ifupdown og dhcp=0|1
# NetworkManager på netplan-baserede systemer (Raspberry Pi OS Trixie, Ubuntu): profiler fra netplan ligger i /run (volatile) og
# kendes på "#Netplan"-linjer. En VARIG `nmcli connection modify` på sådan en profil får NetworkManager til at skrive en netplan-fil
# og begrave profilen (`.nmmeta -> /dev/null`) — netkortet står bagefter UDEN forbindelse (målt på en Pi 2026-11-01: wlan0 mistede
# forbindelsen ved Bekræft). Derfor arbejdes der på en KOPI (nmcli connection clone → almindelig keyfile-profil), og først ved
# bekræftelse fjernes netplan-originalen. Originalen er urørt, til brugeren har bekræftet → fortryd/timeout = slet kopien.
RUNNM=${RUNNM:-/run/NetworkManager/system-connections}
CLONEFILE=$W/nm-clone.state
ORIG_UUID=
CLONE_UUID=
# ifup/ifdown starter DHCP-klienten som en baggrundsproces. Kørt direkte herfra ville den ligge i denne tjenestes cgroup/sandkasse og
# blive dræbt, når tjenesten slutter (adressen forsvinder så, når leasen udløber). Derfor køres de i en transient enhed med
# KillMode=process. Tom IFRUN (test) eller uden systemd-run = direkte kørsel.
if [ "${IFRUN+set}" != set ]; then
    if command -v systemd-run >/dev/null 2>&1; then IFRUN="systemd-run --quiet --wait --collect --pipe -p KillMode=process"; else IFRUN=""; fi
fi
NEWFILE=$W/interfaces.new
IPCMD=${IPCMD:-ip}
PY3=${PY3:-python3}
NETCHECK=$W/netcheck.json
NETCHECK_WAIT=${NETCHECK_WAIT:-1}     # sekunder efter ARP-forsøget, før naboskabstabellen læses (test: 0)
ROUTE_WAIT=${ROUTE_WAIT:-5}           # sekunder, der ventes på en DHCP-gateway (test: 0)

log() { printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$LOG"; }
nm() { $TIMEOUT_CMD "$NM_T" $NMCLI "$@"; }

BY=ukendt
# Kun tegn der er sikre i JSON (beskederne er vores egne konstanter)
status() {
    # $1 = tilstand, $2 = besked, $3 = frist (epoch, valgfri)
    printf '{"state":"%s","message":"%s","deadline":%s,"by":"%s","ts":%s}\n' "$1" "$2" "${3:-0}" "$BY" "$(date +%s)" > "$STATUS.tmp"
    chmod 0644 "$STATUS.tmp"
    mv "$STATUS.tmp" "$STATUS"
}

# Tilbage til den GEMTE profil (kasserer den midlertidige ændring)
reload_saved() {
    if [ -n "$CLONE_UUID" ]; then      # netplan-profil: kopien kasseres, originalen (urørt) tages i brug igen
        if nm connection delete uuid "$CLONE_UUID" >> "$LOG" 2>&1; then rm -f "$CLONEFILE"; else log "Kopien kunne ikke slettes — ryddes ved næste ændring"; fi
        UUID=$ORIG_UUID; CLONE_UUID=
    fi
    nm connection reload >> "$LOG" 2>&1
    [ -n "${UUID:-}" ] && nm connection up uuid "$UUID" >> "$LOG" 2>&1
}

mkdir -p "$W" || exit 1
chmod 0755 "$W"

BACKEND=$(sed -n 's/^backend=//p' "$CAPS" 2>/dev/null | head -n 1)
case "$BACKEND" in nm|ifupdown) ;; *) BACKEND=nm ;; esac     # ældre installationer har kun NetworkManager
DHCP_OK=$(sed -n 's/^dhcp=//p' "$CAPS" 2>/dev/null | head -n 1)

# Værtsnavn (begge backends): sættes først EFTER bekræftelse. /etc/hosts' 127.0.1.1-linje følger med.
apply_hostname() {
    [ -n "$HOSTNAME_NEW" ] || return 0
    old=$($HOSTNAME_CMD 2>/dev/null || true)
    $TIMEOUT_CMD "$NM_T" $HOSTNAMECTL set-hostname "$HOSTNAME_NEW" >> "$LOG" 2>&1 || { log "Værtsnavn kunne ikke sættes"; return 0; }
    # Det gamle navn kan stamme fra systemet (ikke fra os): kun sikre tegn, og ingen sed-regex (ingen injektion). Temp-filen i $W,
    # ikke i /etc (ProtectSystem=strict).
    if printf '%s' "$old" | grep -Eq '^[A-Za-z0-9.-]+$' && [ "$old" != "$HOSTNAME_NEW" ] && [ -f "$HOSTS" ] && [ ! -L "$HOSTS" ]; then
        awk -v o="$old" -v n="$HOSTNAME_NEW" '$1 == "127.0.1.1" { for (i = 2; i <= NF; i++) if ($i == o) $i = n } { print }' "$HOSTS" > "$W/hosts.tmp" \
            && cat "$W/hosts.tmp" > "$HOSTS" || log "/etc/hosts kunne ikke opdateres"
        rm -f "$W/hosts.tmp"
    fi
}

# Præcis ét uuid (grep tester linje for linje, så flere linjer skal afvises særskilt)
is_uuid() { [ "$(printf '%s\n' "$1" | wc -l)" -eq 1 ] && printf '%s' "$1" | grep -Eq '^[0-9A-Fa-f-]{8,40}$'; }

# Er profilen $1 (uuid) skabt af netplan? Netplan lægger sine profiler som netplan-<navn>.nmconnection i $RUNNM (volatile); filen
# har "#Netplan"-linjer, når der er særlige indstillinger (fx WiFi) — men ikke altid (en simpel profil har dem ikke), så
# filnavnet tæller også. Målt på en Pi: kun "#Netplan"-linjen opdagede ikke en almindelig netplan-profil.
is_netplan() {
    set +f
    for f in "$RUNNM"/*.nmconnection; do
        [ -f "$f" ] || continue
        grep -q "^uuid=$1\$" "$f" 2>/dev/null || continue
        case "${f##*/}" in netplan-*) set -f; return 0 ;; esac
        if grep -q '^#Netplan' "$f" 2>/dev/null; then set -f; return 0; fi
    done
    set -f
    return 1
}

# Rester fra en tidligere afbrudt ændring på et netplan-system: kopien slettes — men KUN hvis netplan-originalen findes endnu.
# Er originalen væk (strømsvigt lige efter bekræftelsen, før tilstandsfilen blev fjernet), ER kopien den bekræftede, aktive
# profil og må ikke røres; så fjernes kun tilstandsfilen. Returnerer 0 hvis originalen skal tages i brug (stdout: dens uuid).
drop_stale_clone() {
    [ -f "$CLONEFILE" ] && [ ! -L "$CLONEFILE" ] || return 1
    o=$(sed -n 's/^orig=//p' "$CLONEFILE" | head -n 1)
    c=$(sed -n 's/^clone=//p' "$CLONEFILE" | head -n 1)
    if is_uuid "$o" && is_uuid "$c" && nm connection show uuid "$o" > /dev/null 2>&1; then
        if nm connection delete uuid "$c" >> "$LOG" 2>&1; then rm -f "$CLONEFILE"; fi
        STALE_ORIG=$o
        return 0
    fi
    log "Tilstandsfil fra en tidligere ændring ryddet (originalen findes ikke mere — kopien er den gældende profil)"
    rm -f "$CLONEFILE"
    return 1
}

# ifupdown: stanzaen for netkortet efter tilstand
stanza() {
    printf 'auto %s\n' "$IFACE"
    case "$MODE" in
        static)
            printf 'iface %s inet static\n    address %s/%s\n' "$IFACE" "$IP" "$PREFIX"
            if [ -n "$GATEWAY" ]; then printf '    gateway %s\n' "$GATEWAY"; fi
            if [ -n "$DNS" ]; then printf '    dns-nameservers %s\n' "$(printf '%s' "$DNS" | tr ',' ' ')"; fi
            ;;
        dhcp_static)
            printf 'iface %s inet dhcp\n    post-up ip addr add %s/%s dev %s || true\n    pre-down ip addr del %s/%s dev %s || true\n' \
                "$IFACE" "$IP" "$PREFIX" "$IFACE" "$IP" "$PREFIX" "$IFACE"
            ;;
        *)  # dhcp og dhcp_fallback (reserve-IP'en lægges på af net-watchdog.sh)
            printf 'iface %s inet dhcp\n' "$IFACE" ;;
    esac
    return 0
}

# ifupdown: kan filen omskrives sikkert? Afvises: CRLF, indrykkede nøgleord (iface/auto/source …) og ukendte linjer uden indrykning.
check_if_file() {
    if [ "$(tr -d '\r' < "$IFFILE" | wc -c)" != "$(wc -c < "$IFFILE")" ]; then return 1; fi      # CR i filen (CRLF)
    awk '
        /^[ \t]*$/ { next }
        /^[ \t]*#/ { next }
        /^[ \t]+(iface|auto|allow-[a-z-]+|mapping|source|source-directory|rename|no-auto-down|no-scripts)[ \t]/ { bad = 1 }
        /^[^ \t]/ { if ($1 !~ /^(auto|allow-[a-z-]+|iface|mapping|source|source-directory|rename|no-auto-down|no-scripts)$/) bad = 1 }
        END { exit bad ? 1 : 0 }
    ' "$IFFILE"
}
iface_exists() {
    awk -v n="$IFACE" '/^[^ \t]/ && $1 == "iface" && $2 == n && $3 == "inet" { f = 1 } END { exit f ? 0 : 1 }' "$IFFILE"
}

# ifupdown: filen uden netkortets gamle stanzaer (andre netkort, kommentarer og source-linjer bevares) + den nye stanza
build_new_file() {
    DIR=$(dirname "$IFFILE") awk -v IFN="$IFACE" '
        /^[ \t]*$/ { print; next }
        /^[ \t]*#/ { print; next }
        /^[^ \t]/ {
            skip = 0
            n = split($0, w, /[ \t]+/)
            kw = w[1]
            if (kw == "auto" || kw ~ /^allow-/) {
                out = kw; cnt = 0
                for (i = 2; i <= n; i++) if (w[i] != IFN) { out = out " " w[i]; cnt++ }
                if (cnt > 0) print out
                next
            }
            if (kw == "iface" && w[2] == IFN && w[3] == "inet") { skip = 1; next }
            if ((kw == "source" || kw == "source-directory") && n >= 2 && w[2] !~ /^\//) { print kw " " ENVIRON["DIR"] "/" w[2]; next }   # filen læses fra en anden mappe
            print; next
        }
        { if (!skip) print }
    ' "$IFFILE" > "$NEWFILE.tmp" || return 1
    { printf '\n# Sat af HypervisionPLC SCADA (System > Konfiguration)\n'; stanza; } >> "$NEWFILE.tmp"
    mv "$NEWFILE.tmp" "$NEWFILE"
}

# resolv.conf gemmes før en ændring: DHCP-klienten kan overskrive eller tømme den, og ifup med fast IP skriver den ikke igen
save_resolv() {
    rm -f "$W/resolv.before"
    if [ -f "$RESOLV" ] && [ ! -L "$RESOLV" ]; then
        cat "$RESOLV" > "$W/resolv.before.tmp" && mv "$W/resolv.before.tmp" "$W/resolv.before" || log "resolv.conf kunne ikke gemmes"
    fi
}
restore_resolv() {
    [ -f "$W/resolv.before" ] || return 0
    if [ -L "$RESOLV" ]; then log "DNS er ikke gendannet: $RESOLV er nu et symlink"; return 0; fi
    if cat "$W/resolv.before" > "$RESOLV"; then rm -f "$W/resolv.before"; else log "DNS kunne ikke gendannes"; fi
}

# Er det kun DNS eller værtsnavn, der ændres? (fast IP i filen, og netkortet har allerede præcis adressen og gatewayen)
# Så skal netkortet ikke ned, og der er intet at bekræfte: forbindelsen til maskinen berøres ikke.
only_dns_change() {
    [ "$MODE" = static ] && [ -n "$DNS" ] || return 1
    { [ -f "$RESOLV" ] && [ ! -L "$RESOLV" ]; } || return 1      # styrer systemet selv DNS, skal ændringen gennem ifup
    if grep -q '\\$' "$IFFILE"; then return 1; fi                  # fortsatte linjer: den almindelige vej
    awk -v n="$IFACE" '/^[^ \t]/ && $1 == "iface" && $2 == n && $3 == "inet" { c++; if ($4 == "static") s++ } END { exit (c == 1 && s == 1) ? 0 : 1 }' "$IFFILE" || return 1
    $IPCMD -4 addr show dev "$IFACE" 2>/dev/null | awk -v a="$IP/$PREFIX" '
        { for (i = 1; i < NF; i++) if ($i == "inet") { n++; if ($(i + 1) == a && $0 !~ / dynamic( |$)/) f = 1 } }
        END { exit (n == 1 && f) ? 0 : 1 }' || return 1
    cur=$($IPCMD -4 route show default dev "$IFACE" 2>/dev/null | awk '/^default/ { for (i = 1; i < NF; i++) if ($i == "via") { print $(i + 1); exit } }')
    [ "$cur" = "$GATEWAY" ]
}

# Kun dns-nameservers skiftes i netkortets egen blok; alt andet (mtu, ruter, dns-search, post-up …) bevares linje for linje
build_dns_file() {
    awk -v IFN="$IFACE" -v DNS="$(printf '%s' "$DNS" | tr ',' ' ')" '
        /^[^ \t#]/ { mine = ($1 == "iface" && $2 == IFN && $3 == "inet"); print; if (mine) print "    dns-nameservers " DNS; next }
        mine && ($1 == "dns-nameservers" || $1 == "dns-nameserver") { next }
        { print }
    ' "$IFFILE" > "$NEWFILE.tmp" && mv "$NEWFILE.tmp" "$NEWFILE"
}

# DHCP-vagtens opsætning følger den gældende tilstand (ellers kan en gammel DHCP-tilstand blive ved med at lægge reserve-IP på)
write_watchdog_if() {
    { printf 'BACKEND=ifupdown\nMODE=%s\nIFACE=%s\nUUID=\nIP=%s\nPREFIX=%s\nGATEWAY=%s\nFALLBACK_AFTER=%s\n' \
        "$MODE" "$IFACE" "$IP" "$PREFIX" "$GATEWAY" "$FALLBACK_AFTER"; } > "$W/watchdog.conf.tmp" && mv "$W/watchdog.conf.tmp" "$W/watchdog.conf"
    rm -f "$W/watchdog.state"
}

restore_if() {
    log "Gendanner den gamle opsætning (ifupdown)"
    $IFRUN $TIMEOUT_CMD 60 $IFDOWN --force -i "$NEWFILE" "$IFACE" >> "$LOG" 2>&1
    $IFRUN $TIMEOUT_CMD 90 $IFUP -i "$IFFILE" "$IFACE" >> "$LOG" 2>&1
    restore_resolv
}

# ifupdown: gør ændringen varig — sikkerhedskopi (de 3 nyeste beholdes), atomisk udskiftning, DNS i en almindelig resolv.conf
finalize_if() {
    DNS_SAVED=1
    bak="$IFFILE.hypervision-bak-$(date +%Y%m%d%H%M%S)"
    cp -p "$IFFILE" "$bak" || return 1
    cp -p "$IFFILE" "$IFFILE.hv-new" && cat "$NEWFILE" > "$IFFILE.hv-new" && mv "$IFFILE.hv-new" "$IFFILE" || return 1
    rm -f "$W/ifupdown.state" "$W/resolv.before"     # ændringen er varig: --recover må ikke længere rulle den tilbage
    find "$(dirname "$IFFILE")" -maxdepth 1 -name "$(basename "$IFFILE").hypervision-bak-*" 2>/dev/null | sort -r | tail -n +4 | while read -r f; do rm -f "$f"; done
    if [ -n "$DNS" ] && [ -f "$RESOLV" ] && [ ! -L "$RESOLV" ]; then
        { grep -v '^nameserver' "$RESOLV" 2>/dev/null; for d in $(printf '%s' "$DNS" | tr ',' ' '); do printf 'nameserver %s\n' "$d"; done; } > "$W/resolv.tmp" \
            && cat "$W/resolv.tmp" > "$RESOLV" || { DNS_SAVED=0; log "DNS kunne ikke skrives"; }
        rm -f "$W/resolv.tmp"
    elif [ -n "$DNS" ]; then
        log "DNS er ikke ændret: $RESOLV styres af systemet (symlink)"
    fi
    return 0
}

# Er IPv4-adressen $1 i samme subnet som $2/$3? (awk regner i 64 bit, så 2^32 er eksakt)
in_subnet() {
    awk -v a="$1" -v b="$2" -v p="$3" '
        function toint(s,   o) { split(s, o, "."); return ((o[1] * 256 + o[2]) * 256 + o[3]) * 256 + o[4] }
        BEGIN { m = 2 ^ (32 - p); exit (int(toint(a) / m) == int(toint(b) / m)) ? 0 : 1 }'
}

# Svarer gatewayen $1 på ARP? Et UDP-"pip" får kernen til at slå adressen op med ARP, og svaret ses i naboskabstabellen (en post med
# lladdr = der kom et ARP-svar). Ping bruges ikke: ICMP kan være spærret, selv om gatewayen svarer på ARP. arping bruges ikke:
# de to programmer med det navn (iputils, Habets) har uforenelige flag.
arp_probe() {
    $IPCMD -4 neigh del "$1" dev "$IFACE" >/dev/null 2>&1
    $TIMEOUT_CMD 4 $PY3 -c 'import socket, sys
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.settimeout(1)
s.connect((sys.argv[1], 9))
s.send(b"x")' "$1" >/dev/null 2>&1
    [ "$NETCHECK_WAIT" -gt 0 ] && sleep "$NETCHECK_WAIT"
    $IPCMD -4 neigh show "$1" dev "$IFACE" 2>/dev/null | grep -Eq 'lladdr [0-9A-Fa-f:]{17}'
}

# Kan en TCP-forbindelse til vært:port oprettes (3 s)? Kun forbindelsen, ingen data sendes.
tcp_probe() {
    $TIMEOUT_CMD 5 $PY3 -c 'import socket, sys
socket.create_connection((sys.argv[1], int(sys.argv[2])), 3).close()' "${1%:*}" "${1##*:}" >/dev/null 2>&1
}

# Kontrollen før bekræftelse → $NETCHECK (JSON; kun værdier der er valideret eller er faste ord)
preflight() {
    rm -f "$NETCHECK"
    status applying "Kontrollerer gateway og PLC'er på det nye netværk"
    gw=$GATEWAY; gwsrc=request
    if [ "$MODE" = static ] && [ -z "$gw" ]; then gwsrc=none; fi
    if [ -z "$gw" ] && [ "$gwsrc" != none ]; then
        gwsrc=dhcp; waited=0
        while :; do
            gw=$($IPCMD -4 route show default dev "$IFACE" 2>/dev/null | awk '/^default/ { for (i = 1; i < NF; i++) if ($i == "via") { print $(i + 1); exit } }')
            if [ -n "$gw" ] || [ "$waited" -ge "$ROUTE_WAIT" ]; then break; fi
            sleep 1; waited=$((waited + 1))
        done
        is_ipv4 "$gw" || { gw=; gwsrc=none; }
    fi
    insub=skipped
    if [ "$gwsrc" = request ] && [ -n "$IP" ]; then
        if in_subnet "$gw" "$IP" "$PREFIX"; then insub=ok; else insub=fail; fi
    fi
    arp=skipped
    if [ -n "$gw" ]; then
        if arp_probe "$gw"; then arp=ok; else arp=fail; fi
    fi
    # PLC'erne tjekkes samtidig (hver højst 5 s), så en række døde PLC'er ikke trækker kontrollen i langdrag
    plcjson=""; plcok=1
    pfdir=$W/preflight.$$
    rm -rf "$pfdir"; mkdir -p "$pfdir"
    i=0
    for ep in $PLC_LIST; do
        i=$((i + 1))
        ( tcp_probe "$ep" && : > "$pfdir/$i.ok" ) &
    done
    wait
    i=0
    for ep in $PLC_LIST; do
        i=$((i + 1))
        if [ -e "$pfdir/$i.ok" ]; then r=true; else r=false; plcok=0; fi
        plcjson="${plcjson:+$plcjson,}{\"endpoint\":\"$ep\",\"ok\":$r}"
    done
    rm -rf "$pfdir"
    allok=true
    if [ "$arp" = fail ] || [ "$insub" = fail ] || [ "$plcok" = 0 ]; then allok=false; fi
    printf '{"ts":%s,"iface":"%s","gateway":"%s","gateway_source":"%s","in_subnet":"%s","arp":"%s","plcs":[%s],"ok":%s}\n' \
        "$(date +%s)" "$IFACE" "$gw" "$gwsrc" "$insub" "$arp" "$plcjson" "$allok" > "$NETCHECK.tmp" \
        && chmod 0644 "$NETCHECK.tmp" && mv "$NETCHECK.tmp" "$NETCHECK"
    log "Kontrol før bekræftelse: gateway=${gw:-ingen} ($gwsrc) subnet=$insub arp=$arp plcs=$([ "$plcok" = 1 ] && echo ok || echo FEJL) → ok=$allok"
}

# ---------------------------------------------------------------- --recover (ExecStopPost): scriptet døde midt i en ændring
if [ "${1:-}" = "--recover" ]; then
    state=$(sed -n 's/.*"state": *"\([a-z_]*\)".*/\1/p' "$STATUS" 2>/dev/null | head -n 1)
    case "$state" in
        applying|waiting_confirm)
            log "Gendanner efter afbrudt ændring (tilstand $state)"
            if [ "$BACKEND" = ifupdown ]; then
                IFACE=$(sed -n 's/^iface_changed=//p' "$W/ifupdown.state" 2>/dev/null | head -n 1)
                if printf '%s' "$IFACE" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9_.-]{0,14}$' && [ -f "$NEWFILE" ]; then restore_if; fi
            else
                if [ -f "$CLONEFILE" ] && [ ! -L "$CLONEFILE" ]; then   # netplan-profil: slet kopien, tag originalen i brug
                    STALE_ORIG=
                    if drop_stale_clone; then
                        nm connection reload >> "$LOG" 2>&1
                        nm connection up uuid "$STALE_ORIG" >> "$LOG" 2>&1
                    fi
                else
                    nm connection reload >> "$LOG" 2>&1
                    for u in $(nm -g UUID connection show --active 2>/dev/null); do nm connection up uuid "$u" >> "$LOG" 2>&1; done
                fi
            fi
            status reverted "Afbrudt — den gamle opsætning er gendannet" ;;
    esac
    exit 0
fi

[ -e "$REQ" ] || [ -L "$REQ" ] || exit 0

# Tag anmodningen ind i root-mappen med ÉT atomisk mv (et symlink flyttes som symlink og afvises nedenfor)
rm -f "$WORKREQ"
mv "$REQ" "$WORKREQ" 2>/dev/null || exit 0
: > "$LOG"
status applying "Læser anmodningen"   # straks, så en gammel status ikke bliver stående mens der valideres
fail() { log "FEJL: $1"; status failed "$1"; rm -f "$WORKREQ"; exit 1; }
[ -L "$WORKREQ" ] && fail "Anmodningen er ikke en almindelig fil"
[ -f "$WORKREQ" ] || fail "Anmodningen mangler"

field() { sed -n "s/^$1=//p" "$WORKREQ" | head -n 1; }
BY=$(field BY | tr -cd 'A-Za-z0-9_.@-' | cut -c1-64); BY=${BY:-ukendt}
CONFIRM_S=$(field CONFIRM_S)
FALLBACK_AFTER=$(field FALLBACK_AFTER); IFACE=$(field IFACE); MODE=$(field MODE); IP=$(field IP); PREFIX=$(field PREFIX)
GATEWAY=$(field GATEWAY); DNS=$(field DNS); HOSTNAME_NEW=$(field HOSTNAME); PLCS_RAW=$(field PLCS)
rm -f "$WORKREQ" "$CONFIRM" "$REVERT" "$NETCHECK"
# PLC'erne, der skal kunne nås (vært:port, højst 10): ugyldige poster springes over — intet fra anmodningen når et shell
PLC_LIST=""; n=0
for ep in $(printf '%s' "$PLCS_RAW" | tr ',' ' '); do
    printf '%s' "$ep" | grep -Eq '^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?:[0-9]{1,5}$' || continue
    port=${ep##*:}
    { [ "$port" -ge 1 ] && [ "$port" -le 65535 ]; } || continue
    n=$((n + 1)); [ "$n" -le 10 ] || break
    PLC_LIST="${PLC_LIST:+$PLC_LIST }$ep"
done

# ---------------------------------------------------------------- validering
is_ipv4() {
    [ -n "$1" ] || return 1
    printf '%s' "$1" | awk -F. 'NF==4 { for (i=1;i<=4;i++) { if ($i !~ /^[0-9]+$/ || length($i) > 3 || $i+0 > 255) exit 1 } exit 0 } { exit 1 }'
}
printf '%s' "$IFACE" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9_.-]{0,14}$' || fail "Ugyldigt netkort"
case "$MODE" in dhcp|static|dhcp_static|dhcp_fallback) ;; *) fail "Ugyldig tilstand" ;; esac
printf '%s' "$FALLBACK_AFTER" | grep -Eq '^[1-9][0-9]?$' || FALLBACK_AFTER=5
[ "$FALLBACK_AFTER" -le 20 ] || FALLBACK_AFTER=5
# 1–999 uden foranstillet 0 (ellers læser shellen det som oktal), derefter 20–180 s
printf '%s' "$CONFIRM_S" | grep -Eq '^[1-9][0-9]{0,2}$' || CONFIRM_S=90
[ "$CONFIRM_S" -ge 20 ] || CONFIRM_S=20
[ "$CONFIRM_S" -le 180 ] || CONFIRM_S=180
if [ "$MODE" != dhcp ]; then
    is_ipv4 "$IP" || fail "Ugyldig IP-adresse"
    printf '%s' "$PREFIX" | grep -Eq '^[1-9][0-9]?$' || fail "Ugyldigt subnet"
    [ "$PREFIX" -ge 8 ] && [ "$PREFIX" -le 30 ] || fail "Subnet-præfikset skal være mellem 8 og 30"
    if [ -n "$GATEWAY" ]; then
        is_ipv4 "$GATEWAY" || fail "Ugyldig gateway"
        in_subnet "$GATEWAY" "$IP" "$PREFIX" || fail "Gatewayen $GATEWAY ligger ikke i subnettet $IP/$PREFIX — maskinen kunne ikke nå den"
    fi
fi
if [ -n "$DNS" ]; then
    for d in $(printf '%s' "$DNS" | tr ',' ' '); do is_ipv4 "$d" || fail "Ugyldig DNS-adresse"; done
fi
if [ -n "$HOSTNAME_NEW" ]; then
    printf '%s' "$HOSTNAME_NEW" | grep -Eq '^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$' || fail "Ugyldigt værtsnavn"
fi

# ================================================================ ifupdown (Debian/Ubuntu-servere, ESXi-VM'er)
# Samme sikkerhedsmodel som NetworkManager-delen: ændringen anvendes UDEN at røre /etc/network/interfaces (ifup -i <ny fil>),
# og filen skrives først varigt, når brugeren har bekræftet. Genstart/død undervejs = den gamle fil gælder igen.
if [ "$BACKEND" = ifupdown ]; then
    if [ "$MODE" != static ] && [ "$DHCP_OK" != 1 ]; then
        fail "Ingen understøttet DHCP-klient (ifupdown kræver dhcpcd: apt install dhcpcd-base) — vælg Fast IP, eller installér klienten"
    fi
    { [ -f "$IFFILE" ] && [ ! -L "$IFFILE" ]; } || fail "Netværksfilen findes ikke eller er et symlink"
    check_if_file || fail "Netværksfilen har et format, der ikke kan omskrives sikkert (CRLF, indrykkede nøgleord eller ukendte linjer) — ret den selv"
    iface_exists || fail "Netkortets opsætning står ikke i netværksfilen (fx i interfaces.d) — ændringen er afvist"
    if [ "$MODE" != static ] && [ -n "$DNS" ]; then
        fail "Med DHCP kommer DNS fra DHCP-serveren på denne maskine — vælg Fast IP for selv at angive DNS"
    fi
    # Rester efter et strømsvigt midt i en ændring: den gamle netværksfil gælder igen, men DNS kan være overskrevet — gendan den først
    rm -f "$W/ifupdown.state"
    restore_resolv
    if only_dns_change; then
        build_dns_file || fail "Den nye netværksfil kunne ikke bygges"
        log "Anmodet af $BY: kun DNS/værtsnavn dns=$DNS host=$HOSTNAME_NEW iface=$IFACE (netkortet røres ikke)"
        finalize_if || fail "Ændringen kunne ikke gemmes varigt — netkortet er ikke rørt"
        [ "$DNS_SAVED" = 1 ] || fail "DNS kunne ikke skrives i $RESOLV — netkortet er ikke rørt, men netværksfilen har den nye DNS"
        status confirmed "DNS og værtsnavn er gemt — netkortet blev ikke afbrudt"
        write_watchdog_if
        apply_hostname
        exit 0
    fi
    build_new_file || fail "Den nye netværksfil kunne ikke bygges"
    printf 'iface_changed=%s\n' "$IFACE" > "$W/ifupdown.state"
    log "Anmodet af $BY: $MODE ip=$IP/$PREFIX gw=$GATEWAY dns=$DNS host=$HOSTNAME_NEW iface=$IFACE (ifupdown)"

    status applying "Anvender netværksopsætningen"
    save_resolv
    $IFRUN $TIMEOUT_CMD 60 $IFDOWN --force -i "$IFFILE" "$IFACE" >> "$LOG" 2>&1 || log "ifdown meldte fejl (fortsætter)"
    if ! $IFRUN $TIMEOUT_CMD 90 $IFUP -i "$NEWFILE" "$IFACE" >> "$LOG" 2>&1; then
        restore_if; status failed "Netkortet kunne ikke komme op med den nye opsætning — den gamle er gendannet"; exit 1
    fi

    preflight
    DEADLINE=$(( $(date +%s) + CONFIRM_S ))
    status waiting_confirm "Åbn siden på den nye adresse og tryk Bekræft — ellers gendannes den gamle opsætning" "$DEADLINE"
    log "Venter på bekræftelse til $DEADLINE"
    while [ "$(date +%s)" -lt "$DEADLINE" ]; do
        if [ -e "$CONFIRM" ]; then
            rm -f "$CONFIRM" "$REVERT"
            if ! finalize_if; then
                log "Kunne ikke gemme varigt"; restore_if; status failed "Ændringen kunne ikke gemmes varigt — den gamle opsætning er gendannet"; exit 1
            fi
            apply_hostname
            write_watchdog_if
            rm -f "$W/ifupdown.state"
            log "Bekræftet og gemt"
            status confirmed "Netværksopsætningen er bekræftet og gemt"
            exit 0
        fi
        if [ -e "$REVERT" ]; then
            rm -f "$REVERT" "$W/ifupdown.state"
            log "Fortrudt"
            restore_if; status reverted "Fortrudt — den gamle opsætning er gendannet"
            exit 0
        fi
        sleep 1
    done
    log "Ingen bekræftelse inden fristen"
    rm -f "$W/ifupdown.state"
    restore_if
    status reverted "Ingen bekræftelse inden for ${CONFIRM_S} sekunder — den gamle opsætning er gendannet"
    exit 0
fi

# ================================================================ NetworkManager
# ---------------------------------------------------------------- profilen på netkortet
CON=$(nm -g GENERAL.CONNECTION device show "$IFACE" 2>>"$LOG") || fail "Netkortet findes ikke, eller NetworkManager svarer ikke"
{ [ -n "$CON" ] && [ "$CON" != "--" ]; } || fail "Netkortet har ingen aktiv NetworkManager-profil"
UUID=$(nm -g connection.uuid connection show "$CON" 2>>"$LOG") || fail "Profilen kunne ikke læses"
printf '%s' "$UUID" | grep -Eq '^[0-9A-Fa-f-]{8,40}$' || fail "Profilens id er ugyldigt"
STALE_ORIG=
drop_stale_clone || true
if is_netplan "$UUID"; then
    ORIG_UUID=$UUID
    # unikt navn (aldrig en sletning på navn: det kunne ramme en tidligere bekræftet profil)
    CLONE_ID="hv-$IFACE-$(date +%s)"
    log "Profilen styres af netplan — arbejder på en kopi ($CLONE_ID), originalen røres først ved bekræftelse"
    nm connection clone uuid "$ORIG_UUID" "$CLONE_ID" >> "$LOG" 2>&1 || fail "Profilen kunne ikke kopieres — intet er ændret"
    CLONE_UUID=$(nm -g connection.uuid connection show "$CLONE_ID" 2>>"$LOG") || CLONE_UUID=
    if ! is_uuid "$CLONE_UUID"; then
        nm connection delete id "$CLONE_ID" >> "$LOG" 2>&1
        CLONE_UUID=; fail "Kopiens id kunne ikke læses — intet er ændret"
    fi
    printf 'orig=%s\nclone=%s\n' "$ORIG_UUID" "$CLONE_UUID" > "$CLONEFILE"
    # Kopien er varig (almindelig keyfile), men må IKKE starte af sig selv, mens der ventes: går strømmen, skal originalen
    # (urørt) gælde ved opstart — ikke en halvfærdig kopi. Slås til igen ved bekræftelsen.
    if ! nm connection modify uuid "$CLONE_UUID" connection.autoconnect no >> "$LOG" 2>&1; then
        nm connection delete uuid "$CLONE_UUID" >> "$LOG" 2>&1 && rm -f "$CLONEFILE"
        CLONE_UUID=; fail "Kopien kunne ikke forberedes — intet er ændret"
    fi
    UUID=$CLONE_UUID
fi
log "Anmodet af $BY: $MODE ip=$IP/$PREFIX gw=$GATEWAY dns=$DNS host=$HOSTNAME_NEW iface=$IFACE profil=$CON"

# ---------------------------------------------------------------- argumenter til nmcli
case "$MODE" in
    dhcp|dhcp_fallback)
        # dhcp_fallback: profilen er ren DHCP; reserve-IP'en lægges på af net-watchdog.sh efter N kontroller uden svar
        set -- ipv4.method auto ipv4.addresses "" ipv4.gateway "" ipv4.may-fail yes ipv4.dhcp-timeout 2147483647 ;;
    static)
        set -- ipv4.method manual ipv4.addresses "$IP/$PREFIX" ipv4.gateway "$GATEWAY" ipv4.may-fail no ipv4.dhcp-timeout 0 ;;
    dhcp_static)
        # DHCP forsøges uden ende; den faste adresse ligger ved siden af (gateway leveres af DHCP)
        set -- ipv4.method auto ipv4.addresses "$IP/$PREFIX" ipv4.gateway "" ipv4.may-fail yes ipv4.dhcp-timeout 2147483647 ;;
esac
if [ -n "$DNS" ]; then
    set -- "$@" ipv4.dns "$DNS" ipv4.ignore-auto-dns yes
else
    set -- "$@" ipv4.dns "" ipv4.ignore-auto-dns no
fi

# ---------------------------------------------------------------- anvend MIDLERTIDIGT
status applying "Anvender netværksopsætningen"
if ! nm connection modify --temporary uuid "$UUID" "$@" >> "$LOG" 2>&1; then
    reload_saved; status failed "NetworkManager afviste opsætningen — den gamle opsætning er gendannet"; exit 1
fi
if ! nm --wait 30 connection up uuid "$UUID" >> "$LOG" 2>&1; then
    reload_saved; status failed "Netkortet kunne ikke komme op med den nye opsætning — den gamle er gendannet"; exit 1
fi

# ---------------------------------------------------------------- vent på bekræftelse
preflight
DEADLINE=$(( $(date +%s) + CONFIRM_S ))
status waiting_confirm "Åbn siden på den nye adresse og tryk Bekræft — ellers gendannes den gamle opsætning" "$DEADLINE"
log "Venter på bekræftelse til $DEADLINE"
while [ "$(date +%s)" -lt "$DEADLINE" ]; do
    if [ -e "$CONFIRM" ]; then
        rm -f "$CONFIRM" "$REVERT"
        # Først nu gøres ændringen varig (samme argumenter, uden --temporary) og værtsnavnet sættes
        if [ -n "$CLONE_UUID" ]; then set -- "$@" connection.autoconnect yes connection.autoconnect-priority 10; fi
        if ! nm connection modify uuid "$UUID" "$@" >> "$LOG" 2>&1; then
            log "Kunne ikke gemme varigt"
            reload_saved; status failed "Ændringen kunne ikke gemmes varigt — den gamle opsætning er gendannet"; exit 1
        fi
        if [ -n "$CLONE_UUID" ]; then
            # kopien er nu den varige profil; netplan-originalen fjernes, så den ikke vinder ved næste opstart. Sletningen rører
            # ikke den aktive forbindelse (målt: kopien bliver oppe, netplan-filen forsvinder)
            # Tilstandsfilen fjernes FØR originalen slettes: går strømmen derimellem, må --recover/næste kørsel ikke tro, at kopien
            # er en halvfærdig ændring og slette den aktive profil.
            rm -f "$CLONEFILE"
            if ! nm connection delete uuid "$ORIG_UUID" >> "$LOG" 2>&1; then
                log "Netplan-profilen kunne ikke fjernes — kopien er stadig i brug og har højere prioritet"
                CONFIRM_NOTE=" — ADVARSEL: den gamle netplan-profil kunne ikke fjernes (se loggen); den kan vinde ved næste opstart"
            fi
        fi
        apply_hostname
        # DHCP-vagten (net-watchdog.sh) læser tilstanden her; skrevet atomisk i root-mappen
        {
            printf 'BACKEND=nm\nMODE=%s\nIFACE=%s\nUUID=%s\nIP=%s\nPREFIX=%s\nGATEWAY=%s\nFALLBACK_AFTER=%s\n' "$MODE" "$IFACE" "$UUID" "$IP" "$PREFIX" "$GATEWAY" "$FALLBACK_AFTER"
        } > "$W/watchdog.conf.tmp" && mv "$W/watchdog.conf.tmp" "$W/watchdog.conf"
        rm -f "$W/watchdog.state"
        log "Bekræftet og gemt"
        status confirmed "Netværksopsætningen er bekræftet og gemt${CONFIRM_NOTE:-}"
        exit 0
    fi
    if [ -e "$REVERT" ]; then
        rm -f "$REVERT"
        log "Fortrudt"
        reload_saved; status reverted "Fortrudt — den gamle opsætning er gendannet"
        exit 0
    fi
    sleep 1
done
log "Ingen bekræftelse inden fristen"
reload_saved
status reverted "Ingen bekræftelse inden for ${CONFIRM_S} sekunder — den gamle opsætning er gendannet"
exit 0
