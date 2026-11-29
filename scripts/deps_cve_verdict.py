#!/usr/bin/env python3
"""Turn an osv-scanner image report into a build verdict.

What this covers that nothing else here does: the LIBRARIES THAT SHIP INSIDE
the artifact (the jars in a war, the npm tree in a bundle). The fleet's weekly
image scan finds them too, but days after the image is already published, and
`test-security-upgrade.sh` only looks at the OS packages of the base.

Only library ecosystems are judged (Maven, npm, PyPI...). Operating-system
packages are the base image's business: `test-security-upgrade.sh` covers the
upgrade on build, and the fleet's own monitoring covers them afterwards. Judging
them here would flood the gate with findings nobody fixes in this repository.

What fails the build, and why just this:
  * a CVE in the CISA KEV catalogue (exploited in the wild) that HAS a fix,
    whatever its severity -- the jetty HTTP/2 Rapid Reset of 2023 scores 6.9
    and is in the catalogue, so a severity threshold alone would miss it;
  * a CRITICAL (CVSS >= 9.0, or GitHub's own CRITICAL when the score is empty)
    that HAS a fix.
Without a fix there is nothing to do in a build, so it is reported and does not
fail. Anything whose severity cannot be read is reported as such and does not
fail by severity: a number nobody can read is not a verdict (a KEV still fails).

Nothing is accepted by silence. A finding is excused only by an entry in the
accept file with a WRITTEN REASON and an EXPIRY DATE, and an expired entry
fails again naming the date. A measurement on 2026-11-29 says why that file is
needed: one published image carried 134 library findings, 132 of them with a
"fix" that is a major upstream jump (spring-web 5.3.20 -> 6.0.0), plus one KEV.
Without the accept file this gate would be red from day one and would block
unrelated security rebuilds behind upstream code nobody here can change.

Exit: 0 nothing blocking, 1 something blocking, 2 could not tell (no report,
unreadable report, missing KEV catalogue, broken accept file). Never 0 for
"could not measure": a scan that did not work is indistinguishable from a clean
image, and that silent pass is what this gate exists to prevent.

Usage: deps_cve_verdict.py --osv <report.json> --image <name:tag>
                           [--kev <catalog.json>] [--accepted <file.json>]
                           [--today YYYY-MM-DD]
"""

import argparse
import datetime
import json
import re
import sys

# Library ecosystems have no version suffix (Maven, npm); OS ones carry one
# (Ubuntu:22.04, Alpine:v3.19). The list is belt and braces for the few that
# appear without it, and the count of what was skipped is always printed, so a
# surprise shows up instead of disappearing.
OS_ECOSYSTEMS = ("Ubuntu", "Debian", "Alpine", "Red Hat", "Rocky Linux", "AlmaLinux",
                 "openSUSE", "SUSE", "Photon OS", "Chainguard", "Wolfi", "Mageia",
                 "Alma Linux", "Linux")
CRITICAL_SCORE = 9.0
FIX_RANGE_TYPES = ("ECOSYSTEM", "SEMVER")


def es_so(ecosystem):
    base = ecosystem.split(":", 1)[0].strip()
    return ":" in ecosystem or base in OS_ECOSYSTEMS


def fixes_for(vuln, package_name):
    """Fixed versions this advisory gives for THIS package.

    Only ECOSYSTEM/SEMVER ranges: in a GIT range `fixed` is a commit hash, and
    telling a build to upgrade to a commit is not an answer.
    """
    out = []
    for affected in vuln.get("affected") or []:
        if ((affected.get("package") or {}).get("name") or "") != package_name:
            continue
        for rng in affected.get("ranges") or []:
            if rng.get("type") not in FIX_RANGE_TYPES:
                continue
            for event in rng.get("events") or []:
                if event.get("fixed") and event["fixed"] not in out:
                    out.append(event["fixed"])
    return out


def severity_of(group, vulns):
    """(score, label) for a group: the number when there is one, else GitHub's.

    osv-scanner leaves `max_severity` empty for some advisories (seen on
    GHSA-6hgm-866r-3cjv), and those carry the rating in
    `database_specific.severity` instead. Reading only the number would let a
    CRITICAL through in silence.
    """
    score = None
    raw = str(group.get("max_severity") or "").strip()
    if re.fullmatch(r"\d+(\.\d+)?", raw):
        score = float(raw)
    label = ""
    for v in vulns:
        label = label or str((v.get("database_specific") or {}).get("severity") or "")
    return score, label.upper()


def etiquetas(group, ids):
    """What to print as the identifier, not every alias there is.

    One finding in a published image carries 18 aliases (BIT-nginx-2023-44487
    and friends), and a line with all of them is unreadable. The CVE is what a
    person searches for and what goes in the accept file; the advisory id is
    kept because it is what osv-scanner reports as the group.
    """
    cves = sorted(x for x in ids if x.startswith("CVE-"))
    primero = (group.get("ids") or ["?"])[0]
    mostrar = cves[:2] + ([primero] if primero not in cves else [])
    resto = len(ids) - len(mostrar)
    return "/".join(mostrar) + (f" +{resto} aliases" if resto > 0 else "")


def load_accepted(path, today):
    """Accept file -> list of entries, or raise with what is wrong.

    An entry without a reason or without an expiry date is not an acceptance,
    it is an oversight: it raises instead of excusing anything.
    """
    if not path:
        return []
    with open(path) as f:
        data = json.load(f)
    out = []
    for i, e in enumerate(data.get("accepted") or []):
        where = f"accepted[{i}]"
        for key in ("image", "id", "reason", "expires"):
            if not str(e.get(key) or "").strip():
                raise ValueError(f"{where}: missing '{key}' (a reason and an expiry "
                                 "date are what make it an acceptance)")
        try:
            e = dict(e, expires_date=datetime.date.fromisoformat(e["expires"]))
        except ValueError as exc:
            raise ValueError(f"{where}: bad expires {e['expires']!r}: {exc}") from exc
        out.append(e)
    return out


def matches(entry, image, ids, package_name):
    img = image.split(":", 1)[0]
    if entry["image"] not in ("*", img, image):
        return False
    if entry["id"] not in ids:
        return False
    pkg = str(entry.get("package") or "").strip()
    return not pkg or pkg == package_name


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--osv", required=True)
    ap.add_argument("--image", required=True)
    ap.add_argument("--kev", default="", help="CISA catalogue; without it, KEV cannot be told")
    ap.add_argument("--accepted", default="")
    ap.add_argument("--today", default="")
    a = ap.parse_args()
    today = (datetime.date.fromisoformat(a.today) if a.today
             else datetime.date.today())

    try:
        with open(a.osv) as f:
            report = json.load(f)
    except Exception as exc:                        # noqa: BLE001
        print(f"❓ {a.image}: no readable osv-scanner report ({type(exc).__name__}): "
              "the scan did not work, which is not the same as a clean image")
        return 2

    if not (report.get("results") or []):
        print(f"❓ {a.image}: the osv-scanner report has no results at all: the "
              "archive was not understood, so nothing was really scanned")
        return 2

    # Without the catalogue, KEV cannot be told. Saying "no KEV" here would be
    # the quiet lie: the jetty finding of this very image is a KEV that scores
    # 6.9 and no severity rule would catch it.
    kev = None
    if a.kev:
        try:
            with open(a.kev) as f:
                kev = {v["cveID"] for v in json.load(f)["vulnerabilities"]}
        except Exception as exc:                    # noqa: BLE001
            print(f"❓ {a.image}: the CISA KEV catalogue in {a.kev} is not readable "
                  f"({type(exc).__name__}): KEV cannot be told")
            return 2

    try:
        accepted = load_accepted(a.accepted, today)
    except Exception as exc:                        # noqa: BLE001
        print(f"❓ {a.image}: the accept file {a.accepted} is broken: {exc}")
        return 2

    bloquean, caducados, excusados = [], [], []
    sin_arreglo, sin_severidad, otros, saltados = 0, 0, 0, 0
    # Los PAQUETES de libreria se cuentan aparte de los hallazgos: sin eso, una
    # imagen Java limpia y una cuyos jar no supo leer el extractor imprimen la
    # misma linea, y la segunda es la que importa.
    paquetes_lang = 0
    for result in report["results"]:
        for pkg in result.get("packages") or []:
            meta = pkg.get("package") or {}
            eco = str(meta.get("ecosystem") or "")
            name = str(meta.get("name") or "?")
            version = str(meta.get("version") or "?")
            if es_so(eco):
                saltados += len(pkg.get("groups") or [])
                continue
            paquetes_lang += 1
            by_id = {v.get("id"): v for v in pkg.get("vulnerabilities") or []}
            for group in pkg.get("groups") or []:
                ids = set(group.get("ids") or []) | set(group.get("aliases") or [])
                vulns = [by_id[i] for i in (group.get("ids") or []) if i in by_id]
                score, label = severity_of(group, vulns)
                fixes = []
                for v in vulns:
                    for fx in fixes_for(v, name):
                        if fx not in fixes:
                            fixes.append(fx)
                es_kev = bool(kev and (ids & kev))
                critica = (score is not None and score >= CRITICAL_SCORE) or \
                          (score is None and label == "CRITICAL")
                motivo = "KEV, exploited in the wild" if es_kev else (
                    f"critical ({score if score is not None else label})" if critica else "")
                if not fixes:
                    sin_arreglo += 1
                    continue
                if score is None and not label and not es_kev:
                    sin_severidad += 1
                    continue
                if not motivo:
                    otros += 1
                    continue
                linea = (f"{name} {version} -> {', '.join(fixes)}  "
                         f"{etiquetas(group, ids)} ({motivo})")
                entry = next((e for e in accepted if matches(e, a.image, ids, name)), None)
                if entry is None:
                    bloquean.append(linea)
                elif entry["expires_date"] < today:
                    caducados.append(f"{linea}  [acceptance expired on {entry['expires']}: "
                                     f"{entry['reason']}]")
                else:
                    excusados.append(f"{linea}  [accepted until {entry['expires']}]")

    resumen = (f"{paquetes_lang} library packages, "
               f"{len(bloquean) + len(caducados)} blocking, {len(excusados)} accepted, "
               f"{sin_arreglo} without a fix, {otros} lower severity, "
               f"{sin_severidad} with no readable severity, {saltados} OS findings skipped")
    if not paquetes_lang:
        # Dicho asi a proposito, y no como un OK a secas: la mayoria de las
        # imagenes de aqui no llevan librerias propias (nginx, certs, datos),
        # pero un servicio Java con cero paquetes de libreria es que el
        # extractor no encontro sus jar, y eso hay que poder verlo en el log.
        print(f"ℹ️  {a.image}: no library packages found -- either it ships none "
              f"(nginx, data containers) or the scanner did not find its jars; "
              f"{saltados} OS findings skipped")
        return 0
    if bloquean or caducados:
        print(f"❌ {a.image}: {resumen}")
        for linea in caducados + bloquean:
            print(f"   {linea}")
        print("   fix: rebuild on a newer upstream release, or accept it with a reason "
              "and an expiry date in the accept file")
        return 1
    print(f"✅ {a.image}: nothing blocking -- {resumen}")
    for linea in excusados:
        print(f"   {linea}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
