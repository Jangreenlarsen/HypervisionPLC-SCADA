#!/bin/sh
# Automatisk fornyelse af det SELVSIGNEREDE certifikat (DRI-9, D-22). Køres som ROOT af hypervisionplc-scada-certrenew.timer (dagligt)
# og af install.sh; kopieres til /usr/local/lib/hypervisionplc-scada/.
#
# Det selvsignerede certifikat (deploy/tls-selfsigned.sh) gælder 825 dage og blev før aldrig fornyet: efter godt 2 år afviser browsere
# siden. Her fornyes det, når der er under RENEW_DAYS (30) dage tilbage — og KUN hvis det er vores eget:
#   * selvsigneret (emne = udsteder) og O-feltet er PRÆCIST "HypervisionPLC SCADA" (ikke blot indeholder det) — et Let's Encrypt-
#     certifikat, et certifikat fra en proxy eller et, en administrator selv har lagt ind, røres ALDRIG;
#   * navn og SAN (DNS/IP) tages fra det gamle certifikat, kun efter streng tegnkontrol.
# Selve installationen gør cert-deploy.sh (samme som ved Let's Encrypt): nøgle/certifikat kontrolleres, det forrige gemmes som *.prev,
# `nginx -t` afviser en dårlig konfiguration (så gendannes det forrige — ingen lockout), og først derefter genindlæses nginx.
#
# Reserven (*.selfsigned: det selvsignerede par, "gendan det selvsignerede" falder tilbage til) fornyes for sig: efter en fornyelse
# af det aktive certifikat bliver det nye par også reserven, og er reserven selv ved at udløbe (fx fordi et Let's Encrypt-
# certifikat har været aktivt længe), får den et nyt par uden at røre det aktive certifikat eller nginx.
#
# Til test kan stier og kommandoer overstyres: TLSDIR, STATE, WORK, OPENSSL, CERT_DEPLOY, RENEW_DAYS.
set -u
umask 077
export PATH="/usr/local/sbin:/usr/sbin:/sbin:/usr/local/bin:/usr/bin:/bin"

TLSDIR=${TLSDIR:-/etc/hypervisionplc-scada/tls}
STATE=${STATE:-/var/lib/hypervisionplc-scada-net}
WORK=${WORK:-/var/lib/hypervisionplc-scada-tls}      # root-ejet (0700): her ligger den nye nøgle, mens den bygges
OPENSSL=${OPENSSL:-openssl}
CERT_DEPLOY=${CERT_DEPLOY:-/usr/local/lib/hypervisionplc-scada/cert-deploy.sh}
RENEW_DAYS=${RENEW_DAYS:-30}
CERT=$TLSDIR/fullchain.pem
KEY=$TLSDIR/privkey.pem
OWNER="HypervisionPLC SCADA"
LOG=$STATE/tls-renew.log
RC=0

say() { printf '%s\n' "$*"; }
log() {
    say "$*"
    [ -d "$STATE" ] && [ ! -L "$STATE" ] && printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$LOG" 2>/dev/null
    return 0
}

case "$RENEW_DAYS" in ''|*[!0-9]*) RENEW_DAYS=30 ;; esac

regular() { [ -f "$1" ] && [ ! -L "$1" ]; }
subject_of() { $OPENSSL x509 -in "$1" -noout -subject -nameopt RFC2253 2>/dev/null | sed 's/^subject= *//'; }
issuer_of() { $OPENSSL x509 -in "$1" -noout -issuer -nameopt RFC2253 2>/dev/null | sed 's/^issuer= *//'; }
# Er certifikatet $1 vores eget? Selvsigneret, og O-feltet er præcis $OWNER
is_ours() {
    s=$(subject_of "$1"); i=$(issuer_of "$1")
    [ -n "$s" ] && [ "$s" = "$i" ] || return 1
    o=$(printf '%s' "$s" | tr ',' '\n' | sed -n 's/^O=//p' | head -n 1)
    [ "$o" = "$OWNER" ]
}
# Udløber certifikatet $1 inden for RENEW_DAYS? (-checkend: 0 = gyldigt endnu efter så mange sekunder)
expiring() { ! $OPENSSL x509 -in "$1" -noout -checkend $((RENEW_DAYS * 86400)) >/dev/null 2>&1; }
safe() { printf '%s' "$1" | grep -Eq '^[A-Za-z0-9.:_*,-]{1,400}$'; }

# Navn og SAN fra certifikatet $1 → $cn og $san — kun sikre tegn (værdierne ender i en kommandolinje til openssl)
read_names() {
    cn=$($OPENSSL x509 -in "$1" -noout -subject -nameopt RFC2253 2>/dev/null | sed -n 's/.*CN=\([^,]*\).*/\1/p' | head -n 1)
    san=$($OPENSSL x509 -in "$1" -noout -ext subjectAltName 2>/dev/null | sed -n '2p' | sed 's/IP Address:/IP:/g; s/^[[:space:]]*//; s/, */,/g')
    safe "$cn" || { log "FEJL: certifikatets navn ($1) kunne ikke læses sikkert — intet fornyet"; return 1; }
    if [ -n "$san" ] && ! safe "$san"; then log "FEJL: certifikatets SAN ($1) kunne ikke læses sikkert — intet fornyet"; return 1; fi
    [ -n "$san" ] || san="DNS:$cn"
    return 0
}

# Nyt selvsigneret par i mappen $1 (privkey.pem + fullchain.pem) med $cn og $san
make_pair() {
    $OPENSSL req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
        -keyout "$1/privkey.pem" -out "$1/fullchain.pem" -days 825 \
        -subj "/CN=$cn/O=$OWNER" -addext "subjectAltName=$san" \
        -addext "basicConstraints=critical,CA:FALSE" -addext "keyUsage=critical,digitalSignature" \
        -addext "extendedKeyUsage=serverAuth" >/dev/null 2>&1 && chmod 0600 "$1/privkey.pem"
}
# Passer nøglen $1 til certifikatet $2?
pair_ok() {
    a=$($OPENSSL x509 -in "$2" -noout -pubkey 2>/dev/null | $OPENSSL sha256 2>/dev/null)
    b=$($OPENSSL pkey -in "$1" -pubout 2>/dev/null | $OPENSSL sha256 2>/dev/null)
    [ -n "$a" ] && [ "$a" = "$b" ]
}

work_dir() {
    mkdir -p "$WORK" && chmod 0700 "$WORK" || { log "FEJL: $WORK kunne ikke oprettes — intet fornyet"; return 1; }
    tmp=$(mktemp -d "$WORK/renew.XXXXXX") || { log "FEJL: arbejdsmappe kunne ikke oprettes — intet fornyet"; return 1; }
    mkdir "$tmp/selfsigned"
}

# ------------------------------------------------------------------ det aktive certifikat
renew_active() {
    regular "$CERT" && regular "$KEY" || return 0                      # ingen nginx/TLS her: intet at forny
    is_ours "$CERT" || return 0                                        # ikke vores: ikke vores at forny
    expiring "$CERT" || return 0
    [ -d "$STATE" ] || mkdir -p "$STATE" 2>/dev/null                   # (loggen)
    read_names "$CERT" || { RC=1; return 0; }
    work_dir || { RC=1; return 0; }
    if ! make_pair "$tmp/selfsigned"; then
        log "FEJL: det nye selvsignerede certifikat kunne ikke oprettes — intet fornyet"; RC=1; rm -rf "$tmp"; return 0
    fi
    if ! LINEAGE_ROOT="$tmp" RENEWED_LINEAGE="$tmp/selfsigned" TLSDIR="$TLSDIR" STATE="$STATE" OPENSSL="$OPENSSL" sh "$CERT_DEPLOY" >/dev/null 2>&1; then
        log "FEJL: det fornyede certifikat kunne ikke installeres (cert-deploy.sh) — det forrige certifikat er bevaret"
        RC=1; rm -rf "$tmp"; return 0
    fi
    rm -rf "$tmp"
    # Reserven er nu det nye par — ellers ville "gendan det selvsignerede" give et certifikat, der er ved at udløbe
    { cp -p "$CERT" "$CERT.selfsigned" && cp -p "$KEY" "$KEY.selfsigned" && chmod 0600 "$KEY.selfsigned"; } 2>/dev/null \
        || log "ADVARSEL: reserven ($CERT.selfsigned) kunne ikke opdateres"
    log "Det selvsignerede certifikat er fornyet for $cn ($san): $($OPENSSL x509 -in "$CERT" -noout -enddate 2>/dev/null)"
}

# ------------------------------------------------------------------ reserven (*.selfsigned)
renew_reserve() {
    rc=$CERT.selfsigned; rk=$KEY.selfsigned
    regular "$rc" && regular "$rk" || return 0
    is_ours "$rc" || return 0
    expiring "$rc" || return 0
    [ -d "$STATE" ] || mkdir -p "$STATE" 2>/dev/null
    read_names "$rc" || { RC=1; return 0; }
    work_dir || { RC=1; return 0; }
    # det gamle par gemmes først; nøgle og certifikat skiftes efter hinanden, og parret kontrolleres bagefter — passer det ikke
    # sammen (fx afbrudt mellem de to mv), sættes det gamle tilbage, så reserven aldrig er et blandet par
    if cp -p "$rk" "$rk.old" && cp -p "$rc" "$rc.old" \
            && make_pair "$tmp/selfsigned" && pair_ok "$tmp/selfsigned/privkey.pem" "$tmp/selfsigned/fullchain.pem" \
            && cp -p "$tmp/selfsigned/privkey.pem" "$rk.new" && cp -p "$tmp/selfsigned/fullchain.pem" "$rc.new" \
            && chmod 0600 "$rk.new" && mv "$rk.new" "$rk" && mv "$rc.new" "$rc" && pair_ok "$rk" "$rc"; then
        log "Reserven (det selvsignerede par, $rc) er fornyet for $cn — det aktive certifikat er urørt"
    else
        rm -f "$rk.new" "$rc.new"
        if [ -f "$rk.old" ] && [ -f "$rc.old" ]; then mv "$rk.old" "$rk"; mv "$rc.old" "$rc"; fi
        log "FEJL: reserven ($rc) kunne ikke fornyes — det gamle par er bevaret"; RC=1
    fi
    rm -f "$rk.old" "$rc.old"
    rm -rf "$tmp"
}

renew_active
renew_reserve
exit $RC
