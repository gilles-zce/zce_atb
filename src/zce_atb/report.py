"""Rapport de passe : résultats JSON, fiche d'exécution xlsx, rapport HTML.

À chaque session pytest, le banc capture le résultat de chaque test (phase,
durée, message, sortie imprimée) et les métadonnées de la passe (produit,
sérial, version CLI, commit du banc, `west list` du workspace firmware,
profil, Wi-Fi, testeur), puis écrit dans ``log/`` :

- ``<stamp>-<serial>-results.json`` — brut, réutilisable ;
- ``<stamp>-<serial>-fiche.xlsx`` — la fiche d'exécution du plan de smoke test
  (``docs/functional_smoke_test_plan.xlsx`` du firmware) remplie : en-tête
  de passe, colonne Statut / Résultat obtenu / Testeur de « Plan de test »,
  lignes « Anomalies » pour les cas NOK ; formules de synthèse conservées ;
- ``<stamp>-<serial>-report.html`` — rapport autonome, sans dépendance.

Rattachement test → cas du plan par le marqueur ``@pytest.mark.plan("CNX-10")``
(plusieurs cas possibles). Statut d'un cas : OK si tous ses tests passent,
NOK si un seul échoue (setup compris), N/A si tous sont sautés, et « Non
testé » (valeur du modèle) s'il n'a pas été exécuté. Les tests sans marqueur
(auto-tests d'instruments) n'apparaissent que dans le JSON et le HTML.
"""

from __future__ import annotations

import datetime as _dt
import getpass
import html
import json
import re
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

PRODUCT_LABELS = {
    "zce": "Prise ZCE (STPM32)",
    "wattel_em": "Wattel EM (Tuya)",
    "ocpp": "WATTEL'GO / WATTEL'WALL (OCPP)",
}
PRODUCT_CODES = {"zce": "GE", "wattel_em": "EM", "ocpp": "GO"}
STATUS_OK, STATUS_NOK, STATUS_NA = "OK", "NOK", "N/A"
_CASE_ID = re.compile(r"^[A-Z]{3}-\d{2}$")
_NOTE_MAX = 1800     # une cellule reste lisible ; le JSON garde tout


@dataclass
class TestResult:
    nodeid: str
    name: str
    cases: list[str]
    outcome: str = "passed"        # passed | failed | error | skipped
    duration_s: float = 0.0
    message: str = ""              # échec : première partie du longrepr ; skip : raison
    stdout: str = ""               # sorties imprimées par le test (tableaux, observations)
    markers: list[str] = field(default_factory=list)


@dataclass
class PassMetadata:
    started: str
    product: str = ""
    serial: str = ""
    fw_version: str = ""
    bench_commit: str = ""
    firmware_head: str = ""
    west_list: str = ""
    build_profile: str = ""
    wifi_ssid: str = ""
    tester: str = ""
    bench_name: str = ""
    zones: str = ""
    markers_expr: str = ""
    duration_s: float = 0.0
    finished: str = ""


class ReportCollector:
    """Accumule les résultats pendant la session ; écrit tout à la fin."""

    def __init__(self, log_dir: Path) -> None:
        self.log_dir = log_dir
        self.meta = PassMetadata(started=_dt.datetime.now().isoformat(timespec="seconds"))
        self.results: dict[str, TestResult] = {}
        self._t0 = time.monotonic()
        self.template_xlsx: Path | None = None
        self.copy_to: Path | None = None

    # -- collecte --------------------------------------------------------------

    def start_test(self, nodeid: str, name: str, cases: list[str], markers: list[str]) -> None:
        self.results.setdefault(nodeid, TestResult(nodeid, name, cases, markers=markers))

    def record(self, nodeid: str, phase: str, outcome: str, duration_s: float,
               message: str, stdout: str) -> None:
        r = self.results[nodeid]
        r.duration_s += duration_s
        if stdout:
            r.stdout = (r.stdout + stdout).strip()
        if outcome == "failed":
            r.outcome = "error" if phase != "call" else "failed"
            r.message = message
        elif outcome == "skipped" and r.outcome == "passed":
            r.outcome = "skipped"
            r.message = message

    # -- métadonnées -----------------------------------------------------------

    def set_metadata(self, station, fw_version: str, zones: str, markers_expr: str,
                     bench_root: Path) -> None:
        rep = station.report
        self.meta.product = station.product
        self.meta.serial = station.dut.serial
        self.meta.fw_version = fw_version
        self.meta.bench_commit = _git_head(bench_root)
        self.meta.build_profile = rep.build_profile
        self.meta.wifi_ssid = rep.wifi_ssid or ""
        self.meta.tester = rep.tester or getpass.getuser()
        self.meta.bench_name = rep.bench_name
        self.meta.zones = zones
        self.meta.markers_expr = markers_expr
        if rep.firmware_workspace:
            ws = Path(rep.firmware_workspace)
            self.meta.firmware_head = _git_head(ws)
            self.meta.west_list = _run(["west", "list"], cwd=ws)
            if self.template_xlsx is None:
                candidate = ws / "docs" / "functional_smoke_test_plan.xlsx"
                if candidate.is_file():
                    self.template_xlsx = candidate
            if rep.copy_to_docs:
                self.copy_to = ws / "docs"
        if rep.template_xlsx:
            self.template_xlsx = Path(rep.template_xlsx)

    # -- sorties ---------------------------------------------------------------

    def finish(self) -> dict[str, Path]:
        self.meta.duration_s = round(time.monotonic() - self._t0, 1)
        self.meta.finished = _dt.datetime.now().isoformat(timespec="seconds")
        self.log_dir.mkdir(parents=True, exist_ok=True)
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        base = self.log_dir / f"{stamp}-{self.meta.serial or 'sans-serial'}"
        out = {"json": base.with_name(base.name + "-results.json")}
        out["json"].write_text(json.dumps(
            {"meta": asdict(self.meta), "tests": [asdict(r) for r in self.results.values()],
             "cases": case_statuses(self.results)}, ensure_ascii=False, indent=2), encoding="utf-8")
        out["html"] = base.with_name(base.name + "-report.html")
        out["html"].write_text(render_html(self.meta, list(self.results.values())), encoding="utf-8")
        if self.template_xlsx and self.template_xlsx.is_file():
            out["xlsx"] = base.with_name(base.name + "-fiche.xlsx")
            fill_sheet(self.template_xlsx, out["xlsx"], self.meta, list(self.results.values()))
            if self.copy_to and self.copy_to.is_dir():
                code = PRODUCT_CODES.get(self.meta.product, self.meta.product.upper())
                day = _dt.datetime.now().strftime("%Y%m%d")
                out["docs"] = self.copy_to / f"functional_smoke_test_plan_{code}_{day}.xlsx"
                shutil.copyfile(out["xlsx"], out["docs"])
        return out


# -- statut des cas --------------------------------------------------------------

def case_statuses(results: dict[str, TestResult] | list[TestResult]) -> dict[str, dict]:
    """Par cas du plan : statut agrégé et liste des tests rattachés."""
    items = results.values() if isinstance(results, dict) else results
    by_case: dict[str, list[TestResult]] = {}
    for r in items:
        for c in r.cases:
            by_case.setdefault(c, []).append(r)
    out = {}
    for case, tests in sorted(by_case.items()):
        outcomes = {t.outcome for t in tests}
        if outcomes & {"failed", "error"}:
            status = STATUS_NOK
        elif outcomes == {"skipped"}:
            status = STATUS_NA
        else:
            status = STATUS_OK
        out[case] = {"status": status, "tests": [t.nodeid for t in tests]}
    return out


def _case_notes(tests: list[TestResult]) -> str:
    lines = []
    for t in tests:
        mark = {"passed": "OK", "failed": "NOK", "error": "NOK (setup)", "skipped": "sauté"}[t.outcome]
        line = f"{mark} — {t.name} ({t.duration_s:.0f} s)"
        if t.message:
            line += " : " + t.message.strip().splitlines()[-1][:300]
        lines.append(line)
        if t.stdout:
            lines.append("   " + t.stdout.replace("\n", "\n   ")[:600])
    note = "\n".join(lines)
    return note if len(note) <= _NOTE_MAX else note[:_NOTE_MAX - 1] + "…"


# -- fiche xlsx ------------------------------------------------------------------

def fill_sheet(template: Path, dest: Path, meta: PassMetadata, results: list[TestResult]) -> None:
    import openpyxl

    wb = openpyxl.load_workbook(template)
    fiche = wb["Fiche de validation"]
    plan = wb["Plan de test"]
    anomalies = wb["Anomalies"]

    version = f"{meta.fw_version} (CLI version)" if meta.fw_version else ""
    if meta.firmware_head:
        version += f" — workspace firmware HEAD {meta.firmware_head} (si flashé depuis ce checkout)"
    if meta.bench_commit:
        version += f" — banc zce_atb {meta.bench_commit}"
    fiche["C13"] = PRODUCT_LABELS.get(meta.product, meta.product)
    fiche["C14"] = meta.serial
    fiche["C15"] = version
    fiche["C16"] = meta.build_profile
    if meta.west_list:
        fiche["C18"] = meta.west_list
    if meta.wifi_ssid:
        fiche["C20"] = meta.wifi_ssid
    fiche["C23"] = meta.tester
    fiche["C24"] = meta.started[:10]
    fiche["C25"] = f"{meta.bench_name} — zce_atb (passe automatisée)"
    fiche["C26"] = meta.zones
    off_plan = [r for r in results if not r.cases]
    fiche["C27"] = (f"Passe automatisée : {len(results)} tests, {meta.duration_s:.0f} s, "
                    f"sélection « {meta.markers_expr or 'tous'} ». "
                    f"Hors fiche (instruments) : {len(off_plan)} test(s), "
                    f"{sum(1 for r in off_plan if r.outcome == 'passed')} OK. "
                    f"Détail : rapport HTML et results.json du même horodatage.")

    statuses = case_statuses(results)
    by_case = {}
    for r in results:
        for c in r.cases:
            by_case.setdefault(c, []).append(r)
    plan_rows = {}
    for row in plan.iter_rows(min_row=4):
        cid = row[0].value
        if isinstance(cid, str) and _CASE_ID.match(cid):
            plan_rows[cid] = row[0].row
    for case, info in statuses.items():
        if case not in plan_rows:
            continue
        r = plan_rows[case]
        plan[f"G{r}"] = info["status"]
        plan[f"H{r}"] = _case_notes(by_case[case])
        plan[f"K{r}"] = meta.tester

    # Anomalies : une ligne par cas NOK, à la première ligne libre.
    next_row = 4
    while anomalies[f"A{next_row}"].value not in (None, ""):
        next_row += 1
    for case, info in statuses.items():
        if info["status"] != STATUS_NOK or case not in plan_rows:
            continue
        failed = [t for t in by_case[case] if t.outcome in ("failed", "error")]
        anomalies[f"A{next_row}"] = case
        anomalies[f"B{next_row}"] = plan[f"B{plan_rows[case]}"].value
        anomalies[f"C{next_row}"] = "; ".join(
            f"{t.name} : {t.message.strip().splitlines()[-1][:400]}" for t in failed)
        anomalies[f"D{next_row}"] = "À qualifier"
        anomalies[f"E{next_row}"] = meta.started[:10]
        anomalies[f"F{next_row}"] = "Ouverte"
        anomalies[f"H{next_row}"] = "Relevée par le banc zce_atb ; voir le rapport HTML de la passe."
        next_row += 1

    wb.save(dest)


# -- rapport HTML ----------------------------------------------------------------

_HTML_STYLE = """
body{font:14px/1.45 system-ui,sans-serif;margin:2rem;color:#1a1a1a;background:#fff}
h1{font-size:1.4rem}h2{font-size:1.1rem;margin-top:2rem}
table{border-collapse:collapse;width:100%}th,td{border:1px solid #ccc;padding:.35rem .5rem;
vertical-align:top;text-align:left}th{background:#eee}
.passed{background:#e6f4ea}.failed,.error{background:#fde7e9}.skipped{background:#fff4e0}
pre{white-space:pre-wrap;margin:0;font-size:12px}
.meta td:first-child{width:16rem;font-weight:600;background:#f6f6f6}
.counts span{display:inline-block;margin-right:1.2rem;font-weight:600}
"""


def render_html(meta: PassMetadata, results: list[TestResult]) -> str:
    e = html.escape
    counts = {k: sum(1 for r in results if r.outcome == k) for k in ("passed", "failed", "error", "skipped")}
    statuses = case_statuses(results)
    rows = []
    for r in results:
        rows.append(
            f"<tr class='{r.outcome}'><td>{e(', '.join(r.cases) or '—')}</td><td>{e(r.name)}</td>"
            f"<td>{e(r.outcome)}</td><td>{r.duration_s:.0f} s</td>"
            f"<td><pre>{e(r.message[:1500])}</pre>"
            + (f"<pre>{e(r.stdout[:1500])}</pre>" if r.stdout else "") + "</td></tr>")
    case_rows = "".join(
        f"<tr class='{ {'OK': 'passed', 'NOK': 'failed', 'N/A': 'skipped'}[v['status']] }'>"
        f"<td>{e(c)}</td><td>{e(v['status'])}</td><td>{e(', '.join(v['tests']))}</td></tr>"
        for c, v in statuses.items())
    meta_rows = "".join(
        f"<tr><td>{e(label)}</td><td><pre>{e(str(value))}</pre></td></tr>"
        for label, value in [
            ("Produit", PRODUCT_LABELS.get(meta.product, meta.product)), ("Sérial", meta.serial),
            ("Version firmware (CLI)", meta.fw_version), ("Banc zce_atb (commit)", meta.bench_commit),
            ("Workspace firmware (HEAD)", meta.firmware_head), ("Profil de build", meta.build_profile),
            ("Wi-Fi", meta.wifi_ssid), ("Testeur", meta.tester), ("Banc", meta.bench_name),
            ("Zones du diff", meta.zones), ("Sélection pytest", meta.markers_expr),
            ("Début / fin", f"{meta.started} → {meta.finished} ({meta.duration_s:.0f} s)"),
            ("west list", meta.west_list)] if value)
    return (f"<!doctype html><html lang='fr'><head><meta charset='utf-8'>"
            f"<title>Passe zce_atb {e(meta.serial)} {e(meta.started)}</title><style>{_HTML_STYLE}</style></head>"
            f"<body><h1>Passe zce_atb — {e(PRODUCT_LABELS.get(meta.product, meta.product))} {e(meta.serial)}</h1>"
            f"<p class='counts'><span>{counts['passed']} OK</span><span>{counts['failed'] + counts['error']} NOK</span>"
            f"<span>{counts['skipped']} sautés</span><span>{len(results)} tests</span></p>"
            f"<h2>Passe</h2><table class='meta'>{meta_rows}</table>"
            f"<h2>Cas du plan</h2><table><tr><th>Cas</th><th>Statut</th><th>Tests</th></tr>{case_rows}</table>"
            f"<h2>Tests</h2><table><tr><th>Cas</th><th>Test</th><th>Résultat</th><th>Durée</th><th>Message / sortie</th></tr>"
            f"{''.join(rows)}</table></body></html>")


# -- utilitaires -----------------------------------------------------------------

def _run(args: list[str], cwd: Path) -> str:
    try:
        proc = subprocess.run(args, cwd=str(cwd), capture_output=True, text=True, timeout=60)
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _git_head(repo: Path) -> str:
    head = _run(["git", "rev-parse", "--short", "HEAD"], cwd=repo)
    if head and _run(["git", "status", "--porcelain"], cwd=repo):
        head += " (modifié)"
    return head
