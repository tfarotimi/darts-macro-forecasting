"""
One command for a full forecasting round: refresh every input from its source,
forecast, compare against the IMF, and snapshot the inputs next to the outputs.

    python run_round.py --config configs/cpi.yaml
    python run_round.py --config configs/gdp.yaml
    python run_round.py --config configs/cpi.yaml --dry-run    # preview every data step, no writes, no forecast

Steps
  1. preflight  workbooks not open in Excel; uncommitted data/ changes (warning only)
  2. data       CPI: refresh_hub (DDE-Data-Hub caches, only if stale, never emails),
                     hub ETL rebuild of its published table (if > 12 h old; no email,
                     no Excel load), hub table age check [essential],
                     refresh_cpi_from_sources [essential], refresh_expectations_from_hub
                GDP: refresh_gdp_from_sources [essential]
                both: fetch_er_yoy, fetch_global_exog, fetch_country_exog
                      — existing columns only, unless --adopt-new-covariates
  3. forecast   pipeline.main (countries, regional bottom-up vs direct selection,
                report.html, forecasts.xlsx)
  4. compare    CPI: weo_scatter_report -> weo_comparison.html
  5. snapshot   inputs/ (config + data workbooks) and manifest.json in the run folder

A failed ESSENTIAL step stops the round before forecasting (no forecast on stale
or half-refreshed targets). A failed non-essential step is reported and the
round continues on the previous values. Exit code: 0 ok, 1 stopped, 2 finished
with warnings.
"""
import argparse
import contextlib
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from src.data import load_config  # noqa: E402


class _Tee:
    def __init__(self, *streams):
        self.streams = streams

    def write(self, s):
        for st in self.streams:
            st.write(s)
        return len(s)

    def flush(self):
        for st in self.streams:
            st.flush()


def _md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _git(*args):
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True,
                              check=True).stdout.strip()
    except Exception:
        return None


def _writable(path):
    """False if the workbook is locked (open in Excel)."""
    path = Path(path)
    if not path.exists():
        return True
    try:
        with open(path, "r+b"):
            return True
    except PermissionError:
        return False


class Round:
    def __init__(self, args):
        self.args = args
        self.config = load_config(args.config)
        self.is_cpi = self.config["target"]["label"] == "cpi_yoy"
        self.steps = []
        self.log = sys.stdout

    # ------------------------------------------------------------ helpers
    def _record(self, name, status, t0, essential, detail=""):
        self.steps.append({"step": name, "status": status, "essential": essential,
                           "seconds": round(time.time() - t0, 1), "detail": detail})
        mark = {"ok": "OK  ", "skipped": "SKIP", "warning": "WARN", "failed": "FAIL"}[status]
        print(f"\n[{mark}] {name}" + (f" — {detail}" if detail else ""))

    def run_script(self, name, script, flags=(), essential=False, cmd=None, cwd=ROOT):
        """Run one of our scripts (or `cmd`, in `cwd`, for another repo's entry point)."""
        print(f"\n{'=' * 72}\n>>> {name}\n{'=' * 72}")
        t0 = time.time()
        cmd = cmd or [sys.executable, str(ROOT / script), *flags]
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
        proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace", env=env)
        for line in proc.stdout:
            print(line, end="")
        rc = proc.wait()
        if rc == 0:
            self._record(name, "ok", t0, essential)
            return True
        if rc == 2:     # the script finished but flagged something to review
            self._record(name, "warning", t0, essential, "finished with warnings (exit code 2)")
            return True
        self._record(name, "failed" if essential else "warning", t0, essential,
                     f"exit code {rc}")
        return False

    # -------------------------------------------------------------- steps
    def preflight(self):
        t0 = time.time()
        paths = [self.config["paths"]["data"], self.config["exog"]["exog_data_path"]]
        locked = [p for p in paths if not _writable(ROOT / p)]
        if locked:
            self._record("preflight", "failed", t0, True,
                         f"open in Excel (close and rerun): {', '.join(locked)}")
            return False

        dirty = _git("status", "--porcelain", "--", "data")
        notes = []
        if dirty:
            notes.append(f"uncommitted data/ changes ({len(dirty.splitlines())} files) — "
                         "the snapshot in the run folder still records exact inputs")

        # CPI hub-cache age is checked after the hub refresh step (data()), or
        # here when --skip-data means no refresh will run.
        if self.is_cpi and self.args.skip_data and not self.hub_age_ok(t0, "preflight"):
            return False

        self._record("preflight", "warning" if dirty else "ok", t0, True, "; ".join(notes))
        return True

    def hub_age_ok(self, t0, step):
        """Stop the round if the DDE-Data-Hub CPI table (the forecast's CPI source) is too old."""
        from scripts.refresh_cpi_from_sources import HUB_MASTER, HUB_REBUILD, hub_age_days
        if not HUB_MASTER.exists():
            self._record(step, "failed", t0, True,
                         f"DDE-Data-Hub table not found at {HUB_MASTER} (set DDE_HUB_ROOT)")
            return False
        age = hub_age_days()
        if age > self.args.max_hub_age_days and not self.args.allow_stale_hub:
            self._record(step, "failed", t0, True,
                         f"hub CPI table is {age:.0f} days old (> {self.args.max_hub_age_days}). Rebuild it "
                         f"in DDE-Data-Hub ({HUB_REBUILD}), or pass --allow-stale-hub")
            return False
        return True

    def rebuild_hub_table(self, dry):
        """Rebuild DDE-Data-Hub's published table, the forecast's CPI source (central bank
        first, Alphacast for the rest), with the hub's own ETL: no email, no Excel load.
        Skipped when the table is younger than --hub-etl-max-age-hours (unless --force-hub).
        Not essential: if it fails, hub_age_ok decides whether the old table is usable."""
        from scripts.refresh_cpi_from_sources import HUB_MASTER, HUB_ROOT, hub_age_days
        name = "rebuild DDE-Data-Hub CPI table (hub ETL; no email, no Excel load)"
        t0 = time.time()
        age_h = hub_age_days() * 24 if HUB_MASTER.exists() else float("inf")
        if age_h < self.args.hub_etl_max_age_hours and not self.args.force_hub:
            self._record(name, "skipped", t0, False, f"table is {age_h:.0f} h old")
            return
        if dry:
            self._record(name, "skipped", t0, False,
                         f"dry run; would rebuild (table is {age_h:.0f} h old)")
            return
        self.run_script(name, None, cwd=HUB_ROOT,
                        cmd=[sys.executable, "-m", "src.etl.run_etl", "--no-email", "--no-load"])

    def data(self):
        dry = ["--dry-run"] if self.args.dry_run else []
        cov = [] if self.args.adopt_new_covariates else ["--existing-only"]
        cfg = ["--config", self.args.config]

        if self.is_cpi:
            if not self.args.no_hub_refresh:
                hub_flags = dry + (["--force"] if self.args.force_hub else [])
                self.run_script("refresh DDE-Data-Hub caches (only if stale; never emails)",
                                "scripts/refresh_hub.py", hub_flags)
                self.rebuild_hub_table(bool(dry))
            if not self.args.dry_run and not self.hub_age_ok(time.time(), "hub cache age"):
                return False
            if not self.run_script("refresh CPI (DDE-Data-Hub recent, official first + CEPALSTAT history)",
                                   "scripts/refresh_cpi_from_sources.py", cfg + dry, essential=True):
                return False
            self.run_script("refresh inflation expectations from DDE-Data-Hub",
                            "scripts/refresh_expectations_from_hub.py", cfg + dry)
        else:
            if not self.run_script("refresh GDP from IMF QNEA + CEPALSTAT",
                                   "scripts/refresh_gdp_from_sources.py", cfg + dry, essential=True):
                return False

        self.run_script("fetch exchange rates (er_yoy, Yahoo Finance)",
                        "scripts/fetch_er_yoy.py", dry + cov)
        self.run_script("fetch global covariates (FRED, NY Fed)",
                        "scripts/fetch_global_exog.py", dry + cov)
        self.run_script("fetch country covariates (FRED, IMF)",
                        "scripts/fetch_country_exog.py", dry + cov)
        return True

    def forecast(self, output_dir):
        print(f"\n{'=' * 72}\n>>> forecast (pipeline)\n{'=' * 72}")
        t0 = time.time()
        import pipeline
        try:
            res = pipeline.main(self.args.config, output_dir=output_dir)
        except Exception as e:
            import traceback; traceback.print_exc()
            self._record("forecast", "failed", t0, True, str(e))
            return None
        problems = []
        if res["failed"]:
            problems.append(f"countries failed (missing from medians): {', '.join(res['failed'])}")
        if res.get("no_data"):
            print(f"  [info] skipped, no data in the target workbook: {', '.join(res['no_data'])}")
        if res.get("stale"):
            print("  [info] skipped, data too old to forecast: "
                  + ", ".join(f"{c} (ends {d:%Y-%m})" for c, d in res["stale"].items()))
        if not res["report_ok"]:
            problems.append("report.html failed")
        if not res["excel_ok"]:
            problems.append("forecasts.xlsx failed")
        self._record("forecast", "warning" if problems else "ok", t0, True, "; ".join(problems))
        return res

    def compare(self, output_dir):
        if not self.is_cpi:
            return
        xlsx = Path(output_dir) / "forecasts.xlsx"
        if xlsx.exists():
            self.run_script("IMF WEO comparison", "scripts/weo_scatter_report.py", [str(xlsx)])

    def snapshot(self, output_dir, started):
        inputs = Path(output_dir) / "inputs"
        inputs.mkdir(parents=True, exist_ok=True)
        files = [self.args.config, self.config["paths"]["data"], self.config["exog"]["exog_data_path"]]
        hashes = {}
        for f in files:
            src = ROOT / f
            if src.exists():
                shutil.copy2(src, inputs / src.name)
                hashes[f] = _md5(src)
        manifest = {
            "started": started, "finished": datetime.datetime.now().isoformat(timespec="seconds"),
            "config": self.args.config,
            "adopt_new_covariates": self.args.adopt_new_covariates,
            "git_commit": _git("rev-parse", "HEAD"),
            "git_dirty_data": bool(_git("status", "--porcelain", "--", "data")),
            "inputs_md5": hashes,
            "steps": self.steps,
        }
        (Path(output_dir) / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        print(f"\nInputs + manifest saved to {output_dir}")

    def summary(self):
        print("\n" + " ROUND SUMMARY ".center(72, "="))
        for s in self.steps:
            print(f"  {s['status'].upper():<8} {s['step']:<52} {s['seconds']:>6.0f}s"
                  + (f"\n           {s['detail']}" if s["detail"] else ""))
        if any(s["status"] == "failed" for s in self.steps):
            return 1
        return 2 if any(s["status"] == "warning" for s in self.steps) else 0


def main():
    p = argparse.ArgumentParser(description="Run a full forecasting round end to end")
    p.add_argument("--config", required=True, help="configs/cpi.yaml or configs/gdp.yaml")
    p.add_argument("--dry-run", action="store_true",
                   help="Preview every data step (no writes) and stop before forecasting")
    p.add_argument("--skip-data", action="store_true",
                   help="Forecast on the data already in data/ (no refresh/fetch)")
    p.add_argument("--adopt-new-covariates", action="store_true",
                   help="Let the fetchers ADD new covariate columns/sheets. Default refreshes "
                        "existing columns only, so the candidate covariate set never changes "
                        "silently between rounds")
    p.add_argument("--no-hub-refresh", action="store_true",
                   help="CPI: don't refresh the DDE-Data-Hub caches or rebuild its table; use them "
                        "as they are")
    p.add_argument("--force-hub", action="store_true",
                   help="CPI: refresh the hub caches and rebuild its table even if they are "
                        "current (spends Alphacast downloads)")
    p.add_argument("--hub-etl-max-age-hours", type=float, default=12,
                   help="CPI: rebuild the hub table (its ETL) only if it is older than this "
                        "(default 12)")
    p.add_argument("--max-hub-age-days", type=int, default=35,
                   help="CPI: stop if the DDE-Data-Hub CPI table is older than this (default 35)")
    p.add_argument("--allow-stale-hub", action="store_true",
                   help="CPI: continue even if the hub table is older than --max-hub-age-days")
    args = p.parse_args()
    os.chdir(ROOT)

    started = datetime.datetime.now().isoformat(timespec="seconds")
    rnd = Round(args)

    if not args.dry_run:
        base = Path(rnd.config["paths"].get("diag_dir", "diagnostics"))
        run_id = datetime.datetime.now().strftime("%Y-%m-%d_%H%M")
        output_dir, n = base / run_id, 2
        while output_dir.exists():
            output_dir, n = base / f"{run_id}_{n}", n + 1
        output_dir.mkdir(parents=True)
        log_f = open(output_dir / "round.log", "w", encoding="utf-8")
        ctx = contextlib.redirect_stdout(_Tee(sys.stdout, log_f))
    else:
        output_dir, log_f, ctx = None, None, contextlib.nullcontext()

    with ctx:
        ok = rnd.preflight()
        if ok and not args.skip_data:
            ok = rnd.data()
        if ok and not args.dry_run:
            res = rnd.forecast(output_dir)
            if res is not None:
                rnd.compare(output_dir)
        if output_dir is not None:
            rnd.snapshot(output_dir, started)
        code = rnd.summary()
        if args.dry_run:
            print("\nDRY RUN — nothing was written and no forecast was run.")
        elif output_dir is not None:
            print(f"\nRun folder: {output_dir}")
    if log_f:
        log_f.close()
    sys.exit(code)


if __name__ == "__main__":
    main()
