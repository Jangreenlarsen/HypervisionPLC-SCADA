#!/bin/sh
# Signér en OTA- eller LLM-pakke med udgiverens private nøgle (SIK-4) → <pakke>.sig ved siden af pakken:
#   SCADA_SIGNING_KEY=/sti/til/signing.key sh deploy/sign-package.sh scada-6.34.0-b0482.tar [ota]
#   SCADA_SIGNING_KEY=/sti/til/signing.key sh deploy/sign-package.sh scada-llm-x86_64-<model>-<llama-build>.tar llm
#
# Signaturen er ed25519 (openssl pkeyutl -rawin) over en lille tekst — ikke over selve pakken, der kan fylde flere GB:
#   HVSCADA-SIG-1 / kind=ota / name=scada-<version>-b<build>.tar / sha256=<hex> / version=<version> / build=<build>
#   HVSCADA-SIG-1 / kind=llm / name=scada-llm-<arch>-<model>-<llama-build>.tar / sha256=<hex> / model=<model> / llama_build=<llama-build>
# (én linje pr. felt, afsluttet med linjeskift — se docs/UDGIVELSESPROCES.md). Felterne læses fra pakken selv (version.json /
# manifest.json), aldrig fra filnavnet. .sig er base64 (én linje).
#
# Den private nøgle læses kun af openssl — aldrig ind i en variabel, i output eller i en fil i repoet. Nøglen skal passe med en af de
# offentlige nøgler i deploy/keys/ (ellers afviser anlæggene pakken); SCADA_SIGN_ANY_KEY=1 springer det tjek over (kun CI-test).
# Virker i Git Bash på Windows (OpenSSL 3.2) og på Linux. LLM-pakker kræver Python (PY, standard python/python3) til manifestet.
set -eu
PKG=${1:?Brug: sh deploy/sign-package.sh <pakke> [ota|llm]}
KIND=${2:-ota}
HERE=$(cd "$(dirname "$0")" && pwd)
die() { echo "Fejl: $*" >&2; exit 1; }
[ -n "${SCADA_SIGNING_KEY:-}" ] || die "SCADA_SIGNING_KEY er ikke sat (stien til den private nøgle)"
[ -f "$SCADA_SIGNING_KEY" ] || die "den private nøgle findes ikke: $SCADA_SIGNING_KEY"
[ -f "$PKG" ] || die "pakken findes ikke: $PKG"
command -v openssl >/dev/null 2>&1 || die "openssl mangler"
case "$KIND" in ota|llm) ;; *) die "ukendt slags '$KIND' (ota eller llm)" ;; esac
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
trap 'rm -rf "$T"; exit 130' INT TERM

SHA=$(sha256sum "$PKG" | cut -c1-64)
printf '%s\n' "$SHA" | grep -Eq '^[0-9a-f]{64}$' || die "SHA256 kunne ikke beregnes"
if [ "$KIND" = ota ]; then
    VJ=$(tar --force-local --occurrence=1 -xOf "$PKG" scada/version.json 2>/dev/null | head -c 4096) || die "pakken har ingen scada/version.json"
    V=$(printf '%s\n' "$VJ" | sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' | head -n 1)
    B=$(printf '%s\n' "$VJ" | sed -n 's/.*"build": *"\([^"]*\)".*/\1/p' | head -n 1)
    printf '%s\n' "$V" | grep -Eq '^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(\.[0-9]{1,4})?$' || die "ugyldig version i version.json: $V"
    printf '%s\n' "$B" | grep -Eq '^[0-9]{4,6}$' || die "ugyldigt build i version.json: $B"
    printf 'HVSCADA-SIG-1\nkind=ota\nname=scada-%s-b%s.tar\nsha256=%s\nversion=%s\nbuild=%s\n' "$V" "$B" "$SHA" "$V" "$B" > "$T/msg"
    WHAT="scada-$V-b$B.tar"
else
    PY=${PY:-python}
    command -v "$PY" >/dev/null 2>&1 || PY=python3
    # (manifestet sendes på stdin: en Windows-Python kan ikke åbne Git Bash' /tmp-stier)
    L=$(tar --force-local --occurrence=1 -xOf "$PKG" scada-llm/manifest.json 2>/dev/null | head -c 65536 | "$PY" -c '
import json, re, sys
m = json.loads(sys.stdin.buffer.read())
a, i, b = str(m["arch"]), str(m["model"]["id"]), str(m["llama_build"])
assert a in ("x86_64", "aarch64")
assert re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,60}", i) and re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,60}", b)
print(a, i, b)
' | tr -d '\r') || die "manifest.json i LLM-pakken kan ikke læses"   # (tr: Python på Windows skriver CRLF — \r må ikke ind i den signerede tekst)
    [ -n "$L" ] || die "manifest.json i LLM-pakken kan ikke læses"
    A=$(echo "$L" | cut -d' ' -f1); M=$(echo "$L" | cut -d' ' -f2); LB=$(echo "$L" | cut -d' ' -f3)
    printf 'HVSCADA-SIG-1\nkind=llm\nname=scada-llm-%s-%s-%s.tar\nsha256=%s\nmodel=%s\nllama_build=%s\n' "$A" "$M" "$LB" "$SHA" "$M" "$LB" > "$T/msg"
    WHAT="scada-llm-$A-$M-$LB.tar"
fi

# Den offentlige del af nøglen — og passer den med en af deploy/keys/*.pem?
openssl pkey -in "$SCADA_SIGNING_KEY" -pubout -out "$T/pub.pem" 2>/dev/null || die "den private nøgle kan ikke læses af openssl"
openssl pkey -pubin -in "$T/pub.pem" -outform DER -out "$T/pub.der" 2>/dev/null || die "den offentlige nøgle kan ikke beregnes"
FP=$(sha256sum "$T/pub.der" | cut -c1-16)
MATCH=""
for k in "$HERE"/keys/*.pem; do
    [ -f "$k" ] || continue
    if openssl pkey -pubin -in "$k" -outform DER -out "$T/k.der" 2>/dev/null && cmp -s "$T/pub.der" "$T/k.der"; then MATCH=${k##*/}; break; fi
done
if [ -z "$MATCH" ]; then
    [ "${SCADA_SIGN_ANY_KEY:-}" = 1 ] || die "nøglen ($FP) passer ikke med nogen af deploy/keys/*.pem — anlæggene ville afvise pakken"
    MATCH="(ingen i deploy/keys — SCADA_SIGN_ANY_KEY=1)"
fi

openssl pkeyutl -sign -inkey "$SCADA_SIGNING_KEY" -rawin -in "$T/msg" -out "$T/sig" 2>/dev/null || die "signeringen fejlede (er nøglen ed25519?)"
# Kontrollér straks med præcis samme kommando som anlæggenes hjælper
openssl pkeyutl -verify -pubin -inkey "$T/pub.pem" -rawin -in "$T/msg" -sigfile "$T/sig" >/dev/null 2>&1 || die "signaturen kunne ikke kontrolleres"
openssl base64 -A -in "$T/sig" > "$T/sig.b64"
printf '\n' >> "$T/sig.b64"
mv -f "$T/sig.b64" "$PKG.sig"
echo "Signeret: $PKG.sig ($KIND, $WHAT, nøgle $FP = $MATCH)"
