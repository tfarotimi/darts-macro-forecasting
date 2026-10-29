"""Forecast accuracy metrics: Theil U2, Diebold-Mariano, skill score, bootstrap CIs."""
import numpy as np
import pandas as pd
from scipy.stats import t as student_t


def bootstrap_ci(point_fc, errors_by_h, n_boot=1000, alpha=0.05, seed=42):
    """
    Empirical confidence interval via residual bootstrap with a HORIZON-SPECIFIC
    scale — so the band fans out (narrow near-term, wider long-term) instead of
    applying one pooled, long-horizon-inflated error to every step.

    `errors_by_h` is a 2-D array (n_origins x H) of rolling-origin forecast
    errors: column h is the error at forecast step h+1 across origins. We take
    the SCALE at each horizon from that horizon's own RMSE (sigma_h), and the
    SHAPE (fat tails) from pooling the per-horizon-standardized residuals. No
    Gaussianity assumption; no sqrt(h) double-count (the fan is measured from
    the backtest, not assumed).

    Earlier this pooled every horizon into one flat residual array AND multiplied
    by sqrt(h) — so even the 1-step band was drawn from a distribution dominated
    by 18-step errors, then widened again. That is the bug this replaces.

    Returns (lower, upper) arrays of length len(point_fc), or (None, None) if
    there aren't enough origins to estimate a horizon-varying scale.
    """
    if point_fc is None or errors_by_h is None:
        return None, None
    E = np.asarray(errors_by_h, dtype=float)
    if E.ndim != 2 or E.shape[0] < 2 or E.shape[1] < 1:
        return None, None

    H_fc = len(point_fc)

    # Scale: RMSE at each horizon across origins.
    with np.errstate(invalid="ignore"):
        sigma_h = np.sqrt(np.nanmean(E ** 2, axis=0))          # (H,)
    if not np.isfinite(sigma_h).any() or np.nansum(sigma_h) == 0:
        return None, None
    # Only ~5 origins per horizon, so smooth lightly to avoid a jagged band.
    sigma_s = (pd.Series(sigma_h).rolling(3, center=True, min_periods=1)
                 .mean().to_numpy())

    # Shape: standardize each error by its own horizon's scale -> unit, horizon-free.
    with np.errstate(invalid="ignore", divide="ignore"):
        Z = E / np.where(sigma_h > 0, sigma_h, np.nan)[None, :]
    z = Z[np.isfinite(Z)]
    if len(z) < 3:
        return None, None
    z = z - z.mean()                                            # remove any bias

    # Align the scale curve to the forecast length (extend flat if backtest shorter).
    if len(sigma_s) < H_fc:
        sigma_s = np.concatenate([sigma_s, np.repeat(sigma_s[-1], H_fc - len(sigma_s))])
    sigma_s = sigma_s[:H_fc]

    rng = np.random.default_rng(seed)
    sampled = rng.choice(z, size=(n_boot, H_fc), replace=True) * sigma_s[None, :]
    paths = np.asarray(point_fc.values, dtype=float)[None, :] + sampled

    lo = np.percentile(paths, 100 * alpha / 2,       axis=0)
    hi = np.percentile(paths, 100 * (1 - alpha / 2), axis=0)
    return lo, hi


def theil_u2(model_err, naive_err):
    """RMSE ratio model / naive. <1 means model beats naive."""
    rmse_m = np.sqrt(np.mean(model_err ** 2))
    rmse_n = np.sqrt(np.mean(naive_err ** 2))
    if rmse_n == 0:
        return np.nan
    return rmse_m / rmse_n


def skill_score(model_err, naive_err):
    """1 - (RMSE_model / RMSE_naive). >0 means model beats naive."""
    u = theil_u2(model_err, naive_err)
    return np.nan if np.isnan(u) else 1 - u


def diebold_mariano(model_err, naive_err, h=1, power=2):
    """
    Diebold-Mariano test with Harvey-Leybourne-Newbold small-sample correction.

    Returns (dm_stat, p_value). Negative dm_stat = model has smaller loss than
    naive; p < 0.05 means the difference is statistically significant.

    `h` is the forecast horizon: errors from an h-step forecast path are
    autocorrelated up to lag h-1, so the long-run variance sums autocovariances
    to h-1 (Bartlett weights, which keep it positive). Until 2026-10-27 every
    caller passed the default h=1 on pooled multi-step paths, which treated
    those errors as independent and made p-values too small.
    """
    d = np.abs(model_err) ** power - np.abs(naive_err) ** power
    n = len(d)
    if n < 3:
        return np.nan, np.nan
    h = int(max(1, min(h, n // 2)))

    mean_d = d.mean()
    gamma_0 = np.var(d, ddof=0)
    gammas = [
        (1 - k / h) * np.sum((d[k:] - mean_d) * (d[:-k] - mean_d)) / n
        for k in range(1, h)
    ]
    var_d = (gamma_0 + 2 * sum(gammas)) / n
    if var_d <= 0:
        return np.nan, np.nan

    dm_stat = mean_d / np.sqrt(var_d)
    hln_correction = np.sqrt((n + 1 - 2 * h + h * (h - 1) / n) / n)
    dm_stat *= hln_correction

    p_value = 2 * (1 - student_t.cdf(np.abs(dm_stat), df=n - 1))
    return float(dm_stat), float(p_value)
