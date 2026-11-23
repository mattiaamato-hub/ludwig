"""Incremental scalar Gaussian D=1 port of JHU-LCAP D-REX v3.

Equations: run_DREX_model.m predict_GAUSSIAN/update_GAUSSIAN,
update_context_posterior; estimate_suffstat.m; post_DREX_beliefdynamics.m.
https://github.com/JHU-LCAP/DREX-model
Only Gaussian D=1, independent scalar streams, finite memory, no maxhyp pruning.
The original prior estimator sets n=D=1, NOT the number of calibration samples.
"""
import math
from collections import deque

import numpy as np
from scipy.optimize import brentq
from scipy.special import gammaln, logsumexp, stdtr


def js_bits(x, y):
    # Matches original post_DREX_beliefdynamics: growth masses are not renormalized.
    middle = .5*(x+y)
    total = 0.0
    for values in (x, y):
        keep = (values > 0) & (middle > 0)
        total += .5*float(np.sum(values[keep]*np.log2(values[keep]/middle[keep])))
    return total


class GaussianDrex:
    def __init__(self, prior_mu=0.0, prior_ss=1.0, prior_n=1.0,
                 hazard=.01, memory=200, noise=.1, predscale=.001):
        if (not all(math.isfinite(v) for v in (prior_mu, prior_ss, prior_n, hazard, noise, predscale))
                or prior_ss <= 0 or prior_n < 1 or not 0 < hazard < 1
                or memory < 2 or int(memory) != memory or noise < 0 or predscale <= 0):
            raise ValueError('Invalid D-REX Gaussian parameters')
        self.prior = (prior_mu, prior_ss, prior_n)
        self.mu, self.ss, self.n = [np.array([v], dtype=float) for v in self.prior]
        self.beliefs = np.ones(1)
        self.hazard, self.memory = hazard, int(memory)
        self.noise, self.predscale = noise, predscale
        self.steps = 0

    def step(self, observation):
        if not math.isfinite(observation):
            raise ValueError('D-REX requires a finite observation; reset at missing data')
        before = self.beliefs.copy()
        before[before < 1e-300] = 0.0
        active = before > 0
        n, mu, ss, weights = self.n[active], self.mu[active], self.ss[active], before[active]
        scale2 = ss*(n+1)/(n*n) + self.noise**2
        log_pdf = (gammaln((n+1)/2)-gammaln(n/2)-.5*np.log(n*np.pi*scale2)
                   -.5*(n+1)*np.log1p((observation-mu)**2/(n*scale2)))
        log_predictions = log_pdf+math.log(self.predscale)
        if np.any(log_predictions > 0):
            raise ValueError('Predictive probability exceeds 1; decrease predscale')
        joint = log_predictions+np.log(weights)
        evidence = float(logsumexp(joint))
        posterior_existing = np.zeros_like(before)
        posterior_existing[active] = np.exp(joint-evidence)

        # Quantiles describe the full Student-t mixture BEFORE this observation.
        # Its mean/variance can be undefined: newest hypotheses have prior n=1.
        rootscale = np.sqrt(scale2)
        def quantile(probability):
            def objective(value):
                return float(np.dot(weights, stdtr(n, (value-mu)/rootscale)))-probability
            left = float(np.min(mu-rootscale))
            right = float(np.max(mu+rootscale))
            width = max(right-left, 1.0)
            while objective(left) > 0:
                left -= width
                width *= 2
            width = max(right-left, 1.0)
            while objective(right) < 0:
                right += width
                width *= 2
            return float(brentq(objective, left, right, xtol=1e-10))
        q25, median, q75 = [quantile(p) for p in (.25, .5, .75)]

        growth = posterior_existing*(1-self.hazard)
        old_aligned = before
        if len(before) == self.memory:
            growth = np.r_[growth[0]+growth[1], growth[2:]]
            old_aligned = np.r_[before[0]+before[1], before[2:]]
        dynamics = js_bits(old_aligned, growth)
        self.beliefs = np.r_[growth, self.hazard]
        self.beliefs /= self.beliefs.sum()

        # Original sufficient-statistic update, including observation noise.
        new_n = n+1
        self.ss[active] = ss + ((observation-mu)**2+self.noise**2)*n/new_n
        self.mu[active] = (n*mu+observation)/new_n
        self.n[active] = new_n
        self.ss[~active] = self.mu[~active] = self.n[~active] = 0
        if len(before) == self.memory:
            self.mu, self.ss, self.n = self.mu[1:], self.ss[1:], self.n[1:]
        self.mu = np.r_[self.mu, self.prior[0]]
        self.ss = np.r_[self.ss, self.prior[1]]
        self.n = np.r_[self.n, self.prior[2]]
        self.steps += 1
        return {'surprisal_bits': -evidence/math.log(2),
                'belief_dynamics_js_bits': dynamics,
                'uncertainty_iqr': q75-q25,
                'prediction_q25': q25, 'prediction_median': median, 'prediction_q75': q75}


RESULT_FIELDS = ['surprisal_bits', 'belief_dynamics_js_bits', 'uncertainty_iqr',
                 'prediction_q25', 'prediction_median', 'prediction_q75']
SCHEMA = ['frame_index', 'start_seconds', 'end_seconds', 'time_seconds',
          'confirmation_time_seconds', 'raw_value', 'model_value', 'state',
          'segment', 'n_observations', 'warmup_count', 'n_bin_frames', 'n_valid_frames',
          'calibration_mean', 'calibration_sd'] + RESULT_FIELDS


class CalibratedDrex:
    def __init__(self, warmup=20, **parameters):
        if warmup < 3 or int(warmup) != warmup:
            raise ValueError('D-REX warmup must be an integer >=3')
        self.warmup = int(warmup)
        self.parameters = parameters
        self.segment = 0
        self.reset()

    def reset(self):
        self.calibration = deque(maxlen=self.warmup)
        self.model = None
        self.mean = self.sd = None
        self.observations = 0

    def push(self, item):
        row = {**item, 'segment': self.segment, 'model_value': None,
               'calibration_mean': self.mean, 'calibration_sd': self.sd,
               'n_observations': self.observations, 'warmup_count': len(self.calibration),
               'state': 'warming_up', **dict.fromkeys(RESULT_FIELDS)}
        raw = item['raw_value']
        if raw is None:
            if self.observations or self.calibration:
                self.segment += 1
            self.reset()
            row.update(state='missing_input', segment=self.segment,
                       n_observations=0, warmup_count=0,
                       calibration_mean=None, calibration_sd=None)
            return row
        if not math.isfinite(raw):
            raise ValueError('Nonfinite model input')
        self.observations += 1
        row['n_observations'] = self.observations
        if self.model is None:
            self.calibration.append(raw)
            row['warmup_count'] = len(self.calibration)
            if len(self.calibration) == self.warmup:
                values = np.asarray(self.calibration)
                sd = float(values.std())
                if sd < 1e-8:
                    row['state'] = 'constant_calibration'
                else:
                    self.mean, self.sd = float(values.mean()), sd
                    standardized = (values-self.mean)/self.sd
                    # estimate_suffstat for Gaussian D=1: variance, mean, n=1.
                    self.model = GaussianDrex(prior_mu=float(standardized.mean()),
                        prior_ss=float(np.mean((standardized-standardized.mean())**2)),
                        prior_n=1, **self.parameters)
                    row.update(calibration_mean=self.mean, calibration_sd=self.sd)
            return row  # calibration is never scored or replayed
        normalized = (raw-self.mean)/self.sd
        result = self.model.step(normalized)
        for field in ('prediction_q25', 'prediction_median', 'prediction_q75'):
            result[field] = self.mean+self.sd*result[field]
        row.update(result, state='valid', model_value=normalized,
                   calibration_mean=self.mean, calibration_sd=self.sd)
        return row


INPUT_FIELDS = {'rms': 'rms', 'centroid': 'spectral_centroid_hz',
                'onset_strength': 'onset_strength_raw'}


class CausalBinner:
    """Per-feature mean of frame values on (start,end], sealed by its own watermark."""
    def __init__(self, feature, interval=.1):
        if feature not in INPUT_FIELDS or not math.isfinite(interval) or interval <= 0:
            raise ValueError('Unsupported input or invalid bin interval')
        self.feature, self.interval = feature, interval
        self.index = 0
        self.values = []
        self.last_time = -1.0

    def _seal(self, confirmed):
        values = [v for v in self.values if v is not None]
        value = float(np.mean(values)) if values else None
        if self.feature == 'rms' and value is not None:
            value = 20*math.log10(max(value, 1e-6))  # floor -120 dBFS
        start, end = self.index*self.interval, (self.index+1)*self.interval
        row = {'frame_index': self.index, 'start_seconds': start,
               'end_seconds': end, 'time_seconds': end,
               'confirmation_time_seconds': max(end, confirmed), 'raw_value': value,
               'n_bin_frames': len(self.values), 'n_valid_frames': len(values)}
        self.index += 1
        self.values = []
        return row

    def push(self, row):
        timestamp = float(row['time_seconds'])
        if timestamp <= self.last_time:
            raise ValueError('D-REX input timestamps must strictly increase')
        self.last_time = timestamp
        result = []
        while timestamp > (self.index+1)*self.interval + 1e-9:
            result.append(self._seal(timestamp))
        value = row.get(INPUT_FIELDS[self.feature])
        if value is not None and not math.isfinite(value):
            raise ValueError('Nonfinite feature input')
        self.values.append(value)
        return result

    def finish(self, watermark):
        rows = []
        while (self.index+1)*self.interval <= watermark+1e-9:
            rows.append(self._seal(watermark))
        return rows
