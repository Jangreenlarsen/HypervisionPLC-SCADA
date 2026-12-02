#!/bin/sh
# Signér en LLM-udgivelse, der allerede ligger på GitHub (SIK-4) — fra v6.34.0 henter SCADA'en kun signerede LLM-pakker:
#   SCADA_SIGNING_KEY=/sti/til/signing.key sh deploy/sign-llm-release.sh x86_64 qwen3.5-4b-q4_k_m
#   SCADA_SIGNING_KEY=/sti/til/signing.key sh deploy/sign-llm-release.sh --all      (alle udgivne varianter i deploy/llm-models.json)
#
# Pakken samles af delene i udgivelsen `llm-<model>-<llama-build>` (eller tages fra projektets rod, hvis den ligger dér med den
# rigtige SHA256), kontrolleres mod udgivelsens .sha256 OG mod den fastlåste SHA256 i deploy/llm-models.json, signeres med
# deploy/sign-package.sh (llm), og `scada-llm-….tar.sig` lægges i udgivelsen (--clobber). Selve pakken ændres ikke.
# Kræver gh (logget ind), openssl og Python. Delene fylder flere GB i .llm-cache/ undervejs (slettes bagefter).
set -eu
cd "$(dirname "$0")/.."
die() { echo "Fejl: $*" >&2; exit 1; }
[ -n "${SCADA_SIGNING_KEY:-}" ] || die "SCADA_SIGNING_KEY er ikke sat (stien til den private nøgle)"
command -v gh >/dev/null 2>&1 || die "GitHub CLI (gh) mangler"
PY=${PY:-python}
command -v "$PY" >/dev/null 2>&1 || PY=python3

# "<arch> <model> <llama-build> <fastlåst sha256 eller ->" pr. linje
targets() {
    "$PY" - "$@" <<'EOF'
import json, sys
c = json.load(open("deploy/llm-models.json", encoding="utf-8"))
build = c["llama"]["build"]
args = sys.argv[1:]
for mid, m in c["models"].items():
    pub = m.get("published") or []
    pub = pub if isinstance(pub, dict) else {a: None for a in pub}
    for arch, sha in pub.items():
        if args == ["--all"] or args == [arch, mid]:
            print(arch, mid, build, sha or "-")
EOF
}

sign_one() { # arch model build pinned
    ARCH=$1; MODEL=$2; BUILD=$3; PIN=$4
    PKG="scada-llm-$ARCH-$MODEL-$BUILD.tar"
    TAG="llm-$MODEL-$BUILD"
    echo "== $TAG ($ARCH)"
    OUT=".llm-cache/sign-$ARCH-$MODEL"
    rm -rf "$OUT"
    mkdir -p "$OUT"
    gh release download "$TAG" --pattern "$PKG.sha256" --dir "$OUT" --clobber || die "$TAG: $PKG.sha256 kunne ikke hentes"
    WANT=$(cut -c1-64 < "$OUT/$PKG.sha256")
    [ "$PIN" = "-" ] || [ "$PIN" = "$WANT" ] || die "$TAG: udgivelsens SHA256 passer ikke med deploy/llm-models.json — signeres IKKE"
    if [ -f "$PKG" ] && [ "$(sha256sum < "$PKG" | cut -c1-64)" = "$WANT" ]; then
        SRC=$PKG
        echo "(bruger $PKG fra projektets rod)"
    else
        gh release download "$TAG" --pattern "$PKG.part*" --dir "$OUT" --clobber || die "$TAG: delene kunne ikke hentes"
        cat "$OUT/$PKG".part* > "$OUT/$PKG"
        rm -f "$OUT/$PKG".part*
        SRC=$OUT/$PKG
    fi
    [ "$(sha256sum < "$SRC" | cut -c1-64)" = "$WANT" ] || die "$TAG: den samlede pakke passer ikke med $PKG.sha256"
    sh deploy/sign-package.sh "$SRC" llm
    cp "$SRC.sig" "$OUT/$PKG.sig.upload"
    mv -f "$OUT/$PKG.sig.upload" "$OUT/$PKG.sig"
    gh release upload "$TAG" "$OUT/$PKG.sig" --clobber
    echo "Signeret og lagt i $TAG: $PKG.sig"
    [ "$SRC" = "$PKG" ] || rm -f "$SRC.sig"
    rm -rf "$OUT"
}

[ $# -ge 1 ] || die "Brug: sh deploy/sign-llm-release.sh <arkitektur> <model-id>  |  --all"
# tr -d CR: Python på Windows skriver CRLF — ellers passer den fastlåste SHA256 aldrig
LIST=$(targets "$@" | tr -d '\r')
[ -n "$LIST" ] || die "ingen udgivne varianter passer med '$*' i deploy/llm-models.json"
echo "$LIST" | while read -r a m b p; do sign_one "$a" "$m" "$b" "$p"; done
