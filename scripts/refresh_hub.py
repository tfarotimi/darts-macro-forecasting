"""
Refresh the DDE-Data-Hub caches this pipeline reads — only when they are stale,
so Alphacast tokens are not spent on data that cannot have changed — and never
send email.

What it refreshes (by calling the hub's own fetch functions, NOT report.py):
  1. CPI cache, Alphacast dataset 46004 (src.report.alphacast.fetch_alphacast_lac5)
       cost: 1 Alphacast download
  2. Inflation expectations panel (workflows.expectations)
       BRA BCB Focus and CHL BCCh       free central-bank APIs -> always refreshed
       COL 6355 / MEX 37017 / PER 5977  1 Alphacast download each, only if stale
     then re-curates data/curated/expectations_12m.parquet from the caches.

Staleness rules (no tokens are spent to evaluate them):
  CPI 46004  pull if the cache is at least --min-age-days old (default 3) AND
             (it is at least --max-age-days old (default 7) OR CEPALSTAT, a free
             API, already has a newer month than the cache for some country).
             The hub's own fetch also refuses to re-download within 1 day.
  COL/MEX/PER pull if the cached dataset's latest month is before the previous
             calendar month (the surveys publish monthly, so a newer one should
             exist) AND the cache is at least --max-age-days old. A dataset
             that is still behind right after a pull means Alphacast itself is
             lagging, so it is retried weekly, not on every run.
  --force skips the rules (the hub's 1-day CPI cache still applies).

No email: none of these functions send mail, and as a guard this script
installs stub modules for the hub's email code (src.report.email,
src.email.send) that raise if anything tries to use them.

Usage (run from this repo; the hub must share this Python environment):
    python scripts/refresh_hub.py --dry-run     # show what would be pulled, 0 tokens
    python scripts/refresh_hub.py
"""
import argparse
import datetime
import json
import os
import sys
import types
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from scripts.refresh_cpi_from_sources import NAME_TO_ISO, fetch_cepalstat_index  # noqa: E402

ALPHACAST_EXP = {"COL": 6355, "MEX": 37017, "PER": 5977}


def _install_email_guard():
    def _blocked(*_a, **_k):
        raise RuntimeError("email is disabled when the hub is driven from darts-macro-forecasting")
    for name in ("src.report.email", "src.email.send", "src.email.report_email"):
        mod = types.ModuleType(name)
        for fn in ("send_report_email", "send_digest", "send_annex_digest", "get_service"):
            setattr(mod, fn, _blocked)
        sys.modules[name] = mod


def _age_days(ts) -> float:
    return (datetime.datetime.now() - pd.Timestamp(ts).to_pydatetime()).total_seconds() / 86400


def _mtime(path: Path):
    return datetime.datetime.fromtimestamp(path.stat().st_mtime) if path.exists() else None


def plan_cpi(hub_root: Path, min_age: float, max_age: float, force: bool):
    state_path = hub_root / "data/cache/46004_LAC_5/state/state_obj.json"
    cache_path = hub_root / "data/cache/46004_LAC_5/46004_LAC_5.parquet"
    if not state_path.exists() or not cache_path.exists():
        return True, "no cache yet"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    age = _age_days(state.get("fetched_at"))
    if force:
        return True, f"--force (cache {age:.1f} days old)"
    if age < min_age:
        return False, f"cache only {age:.1f} days old (< {min_age})"
    if age >= max_age:
        return True, f"cache {age:.1f} days old (>= {max_age})"

    # Free freshness probe: does CEPALSTAT already have a newer month than the cache?
    df = pd.read_parquet(cache_path, columns=["Date", "Country", "CPI_yoy"]).dropna(subset=["CPI_yoy"])
    df["iso"] = df["Country"].map(NAME_TO_ISO)
    df["Date"] = pd.to_datetime(df["Date"], utc=True).dt.tz_localize(None).dt.to_period("M").dt.to_timestamp()
    hub_last = df.dropna(subset=["iso"]).groupby("iso")["Date"].max()
    try:
        cep_last = fetch_cepalstat_index().apply(lambda s: s.last_valid_index())
    except Exception as e:
        return False, f"cache {age:.1f} days old; CEPALSTAT probe failed ({e}) — not pulling"
    ahead = sorted(i for i in hub_last.index if i in cep_last and pd.notna(cep_last[i])
                   and cep_last[i] > hub_last[i])
    if ahead:
        return True, f"cache {age:.1f} days old and CEPALSTAT already has newer months for {', '.join(ahead)}"
    return False, f"cache {age:.1f} days old and CEPALSTAT has nothing newer"


def plan_expectations(hub_root: Path, min_age: float, max_age: float, force: bool):
    """Return {iso: (pull?, reason)} for the Alphacast-sourced countries."""
    prev_month = (pd.Timestamp.today().to_period("M") - 1).to_timestamp()
    plan = {}
    for iso, ds in ALPHACAST_EXP.items():
        path = hub_root / f"data/cache/{ds}/{ds}.parquet"
        mt = _mtime(path)
        if mt is None:
            plan[iso] = (True, "no cache yet")
            continue
        age = _age_days(mt)
        try:
            d = pd.to_datetime(pd.read_parquet(path, columns=["Date"])["Date"], utc=True)
            last = d.dt.tz_localize(None).max().to_period("M").to_timestamp()
        except Exception:
            last = None
        behind = last is None or last < prev_month
        if force:
            plan[iso] = (True, "--force")
        elif age < min_age:
            plan[iso] = (False, f"cache only {age:.1f} days old")
        elif not behind:
            plan[iso] = (False, f"latest month {last:%Y-%m} is current")
        elif age < max_age:
            # Behind, but pulled recently: the source itself is lagging, so
            # re-pulling now would spend a token on the same data. Retry weekly.
            plan[iso] = (False, f"latest month {last:%Y-%m} is behind, but cache only "
                                f"{age:.1f} days old — source lagging, retry after {max_age:g} days")
        else:
            plan[iso] = (True, f"latest month {last:%Y-%m} is before {prev_month:%Y-%m}, "
                               f"cache {age:.1f} days old" if last is not None else "cache unreadable")
    return plan


def main():
    p = argparse.ArgumentParser(description="Staleness-aware DDE-Data-Hub refresh (no email)")
    p.add_argument("--hub-root", default=os.environ.get("DDE_HUB_ROOT", "C:/DS_ML/CEPAL/DDE-Data-Hub"))
    p.add_argument("--dry-run", action="store_true", help="Show the plan; call no paid API, write nothing")
    p.add_argument("--min-age-days", type=float, default=3.0)
    p.add_argument("--max-age-days", type=float, default=7.0)
    p.add_argument("--force", action="store_true", help="Ignore the staleness rules")
    a = p.parse_args()

    hub_root = Path(a.hub_root).resolve()
    if not (hub_root / "settings.py").exists():
        sys.exit(f"DDE-Data-Hub not found at {hub_root} (set DDE_HUB_ROOT or --hub-root)")

    print(f"DDE-Data-Hub: {hub_root}")
    cpi_pull, cpi_why = plan_cpi(hub_root, a.min_age_days, a.max_age_days, a.force)
    exp_plan = plan_expectations(hub_root, a.min_age_days, a.max_age_days, a.force)
    tokens = int(cpi_pull) + sum(1 for v in exp_plan.values() if v[0])

    print(f"  CPI 46004         : {'PULL' if cpi_pull else 'skip'} — {cpi_why}")
    for iso, (pull, why) in exp_plan.items():
        print(f"  expectations {iso} : {'PULL' if pull else 'skip'} — {why}")
    print("  expectations BRA/CHL: refresh (free central-bank APIs)")
    print(f"  Alphacast downloads planned: {tokens}")
    if a.dry_run:
        print("\n  DRY RUN — no API called (except the free CEPALSTAT probe), nothing written.")
        return

    # Run the hub's code from its own root so its settings/.env/cache paths resolve.
    # Both repos have a top-level `src` package: drop this repo's (already
    # imported above via refresh_cpi_from_sources) so `src.*` resolves to the hub.
    for name in list(sys.modules):
        if name in ("src", "scripts") or name.startswith(("src.", "scripts.")):
            del sys.modules[name]
    sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() not in (REPO, REPO / "scripts")]
    os.chdir(hub_root)
    sys.path.insert(0, str(hub_root))
    _install_email_guard()

    failures = []
    if cpi_pull:
        try:
            from src.report.alphacast import fetch_alphacast_lac5
            _, src = fetch_alphacast_lac5()
            print(f"  CPI 46004: {'downloaded' if src == 'api' else src}")
        except Exception as e:
            failures.append(f"CPI 46004: {e}")

    try:
        import workflows.expectations as ex
    except Exception as e:
        sys.exit(f"Cannot import hub expectations workflow: {e}")
    for iso, (pull, _) in exp_plan.items():
        if pull:
            try:
                ex._fetch_alphacast(ALPHACAST_EXP[iso])
                print(f"  expectations {iso}: downloaded")
            except Exception as e:
                failures.append(f"expectations {iso}: {e}")
    for name, fn in (("BRA (BCB Focus)", ex._fetch_bcb_focus), ("CHL (BCCh)", ex._fetch_bcch_exp)):
        try:
            fn()
            print(f"  expectations {name}: refreshed")
        except Exception as e:
            failures.append(f"expectations {name}: {e}")
    try:
        ex.build_expectations_12m(refetch=False)   # re-curate from the (now fresh) caches
    except Exception as e:
        failures.append(f"curating expectations panel: {e}")

    if failures:
        print("\n  [warn] some hub refreshes failed — the previous cached values stay in use:")
        for f in failures:
            print(f"    - {f}")
        sys.exit(2)


if __name__ == "__main__":
    main()
