"""Forecast accuracy metrics: Theil U2, Diebold-Mariano, skill score, bootstrap CIs."""
import numpy as np
from scipy.stats import t as student_t


def bootstrap_ci(point_fc, residuals, n_boot=1000, alpha=0.05, seed=42):
    """
    Empirical confidence interval via residual bootstrap.

    For each of n_boot iterations, samples a residual per horizon step (with
    replacement) and scales by sqrt(h) to account for horizon-compounding
    uncertainty.  Takes 2.5/97.5 percentiles across iterations.

    No Gaussianity assumption — works for fat-tailed (JB-failing) residuals.

    Returns (lower, upper) arrays of length len(point_fc), or (None, None) if
    insufficient residuals.
    """
    if point_fc is None or residuals is None or len(residuals) < 3:
        return None, None

    rng = np.random.default_rng(seed)
    r = np.asarray(residuals, dtype=float)
    r = r - r.mean()  # remove any systematic bias

    H = len(point_fc)
    sigma_h = np.sqrt(np.arange(1, H + 1))

    # n_boot paths of length H, each scaled by horizon
    sampled = rng.choice(r, size=(n_boot, H), replace=True) * sigma_h[None, :]
    paths = np.asarray(point_fc.values, dtype=float)[None, :] + sampled

    lo = np.percentile(paths, 100 * alpha / 2,        axis=0)
    hi = np.percentile(paths, 100 * (1 - alpha / 2),  axis=0)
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
    """
    d = np.abs(model_err) ** power - np.abs(naive_err) ** power
    n = len(d)
    if n < 3:
        return np.nan, np.nan

    mean_d = d.mean()
    gamma_0 = np.var(d, ddof=0)
    gammas = [
        np.sum((d[k:] - mean_d) * (d[:-k] - mean_d)) / n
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
