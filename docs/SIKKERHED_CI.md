# Sårbarhedsscanning, SBOM og licenstjek i CI (SIK-13)

CI-jobbet `security` (`.github/workflows/ci.yml`) kører på hvert push og hver PR, og som en del af hver udgivelse (`release.yml` kalder hele CI). Fejler det, bygges der ikke en udgivelse.

## Hvad der kontrolleres
| Trin | Fejler når | Advarer når |
| --- | --- | --- |
| `pip-audit -r backend/requirements.lock --require-hashes --strict` | en kendt sårbarhed (OSV/PyPI) i et låst bibliotek — undtagen dem i `pip-audit-ignore.txt` | en undtagelse udløber inden for 14 dage |
| `deploy/pip_audit_ignores.py` | en undtagelse er udløbet eller filen er ugyldig | — |
| `npm audit --omit=dev --audit-level=high` (frontend) | høj/kritisk sårbarhed i produktionsafhængighederne | — |
| `npm audit` (inkl. udviklingsværktøjer) | — | enhver sårbarhed (`::warning::`, blokerer ikke) |
| SBOM (CycloneDX JSON): `sbom-python.cdx.json`, `sbom-npm.cdx.json` | værktøjet fejler | — |
| `deploy/check_licenses.py` | en komponent mangler licens eller har en licens uden for allowlisten (uden undtagelse) | en undtagelse er ikke i brug |

SBOM'erne lægges som CI-artefakt `sbom` (30 dage) og som filer i hver GitHub-udgivelse (ved siden af `.tar`, `.sha256` og `.sig`). Python-SBOM'en laves af et venv med præcis de låste biblioteker (så licenserne kommer med; `pip` i venv'et er også med); npm-SBOM'en af produktionsafhængighederne.

## Værktøjer (kun CI)
`pip-audit` 2.10.1 og `cyclonedx-bom` 8.0.1 (pinnet i `.github/security/requirements-tools.txt`) og `@cyclonedx/cyclonedx-npm` 7.0.1 (pinnet i `ci.yml`) er alle Apache-2.0, godkendt af Jan 2026-12-04, og står hverken i `backend/requirements.lock`, `requirements*.txt` eller `frontend/package.json`. Versionerne var mindst 2 uger gamle ved valget; skift dem bevidst (ikke automatisk), og kontrollér licensen først.

## Licenspolitik
Projektet er AGPL-3.0-or-later, så afhængigheder skal være AGPL-kompatible. Allowlisten (`ALLOWED` i `deploy/check_licenses.py`): MIT, MIT-0, BSD-2-Clause, BSD-3-Clause, ISC, 0BSD, Apache-2.0, PSF-2.0/Python-2.0, MPL-2.0, LGPL-2.1 og -3.0 (kun/eller senere), GPL-3.0, AGPL-3.0, Zlib, Unlicense, CC0-1.0, BlueOak-1.0.0.
- SPDX-udtryk: `OR` er tilladt, hvis én gren er det; `AND` kræver begge; `WITH` vurderes på grundlicensen.
- Står både et SPDX-id og et classifier-navn i metadata, afgør id'et. Kun-navne oversættes, når de er entydige (fx *MIT License*); *BSD License* og den uversionerede LGPL-classifier er det ikke og kræver en undtagelse (eller et SPDX-id i pakken).
- Manglende licens, ukendt licens og GPL-2.0-only, SSPL, BUSL, CC-BY-NC og lignende fejler.

## Sådan tilføjes en undtagelse
Kun efter en begrundet vurdering (og Jans OK for nye afhængigheder). Én linje pr. undtagelse, `#` er kommentar:
- **Licens**: `.github/security/license-exceptions.txt`, format `pakke | licens | begrundelse`. `licens` er den tekst, SBOM'en angiver (se jobbets log, som viser den i fejlen); ændres pakkens licens, gælder undtagelsen ikke længere og tjekket fejler igen. I dag: `paramiko` (LGPL-2.1+; Pythons classifier har intet versionsnummer).
- **Sårbarhed**: `.github/security/pip-audit-ignore.txt`, format `ID | begrundelse | udløbsdato (ÅÅÅÅ-MM-DD)`. ID er PYSEC-/GHSA-/CVE-nummeret fra pip-audit. Udløbsdatoen er påkrævet (sæt den kort, højst få måneder); er den passeret, fejler CI, til sårbarheden er vurderet igen — ret biblioteket (`deploy/lock_deps.sh --upgrade`) eller forny undtagelsen med ny begrundelse og dato. I dag: PYSEC-2026-2858 (paramiko; SCADA bruger kun Ed25519-klientnøgler, rettelsen kræver paramiko 5).
- **npm**: der er ingen undtagelsesfil; ret afhængigheden (`npm audit fix`/opgradering), eller dokumentér i BUGS.md, hvorfor en høj sårbarhed i produktion ikke berører systemet, og aftal med Jan, hvordan trinnet midlertidigt lempes.

## Lokalt
```
python -m venv <venv> && <venv>/bin/pip install -r .github/security/requirements-tools.txt
<venv>/bin/pip-audit -r backend/requirements.lock --require-hashes --disable-pip --strict $(python deploy/pip_audit_ignores.py .github/security/pip-audit-ignore.txt)
python deploy/check_licenses.py --exceptions .github/security/license-exceptions.txt sbom-python.cdx.json sbom-npm.cdx.json
```
Tests: `backend/tests/test_security_ci.py`.
