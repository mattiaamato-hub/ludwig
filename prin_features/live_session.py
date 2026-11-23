"""One audio input for approved PRIN streaming extractors; no feature resampling in time."""
import time

from .rms import RMSStream, read_audio
from .spectral_centroid import SpectralCentroidStream
from .spectral_spread import SpectralSpreadStream
from .onset_strength import OnsetStrengthStream
from .detected_attack_rate import DetectedAttackRateStream
from .majorness import MajornessStream
from .key_clarity import KeyClarityStream

FACTORIES = {'rms': RMSStream, 'centroid': SpectralCentroidStream,
             'spread': SpectralSpreadStream, 'onset_strength': OnsetStrengthStream,
             'attack_rate': DetectedAttackRateStream, 'majorness': MajornessStream,
             'key_clarity': KeyClarityStream}
TIMES = ['frame_index', 'start_seconds', 'end_seconds', 'time_seconds']


class LiveFeatureSession:
    def __init__(self, sr, channels, features=None, *, monophonic=False):
        selected = list(FACTORIES) if features is None else list(features)
        if not selected or len(set(selected)) != len(selected):
            raise ValueError('Select nonempty distinct feature names')
        if any(name not in FACTORIES and name != 'f0' for name in selected):
            raise ValueError('Unknown feature')
        if 'f0' in selected and not monophonic:
            raise ValueError('F0 requires --monophonic and an isolated-part input')
        self.streams = {}
        for name in selected:
            if name == 'f0':
                from .f0_live import F0LiveStream
                self.streams[name] = F0LiveStream(sr, channels, monophonic=True)
            else:
                self.streams[name] = FACTORIES[name](sr, channels)
        self.sr = sr
        self.total_samples = 0
        self.failed = False
        self.timings = {name: {'calls': 0, 'total_compute_seconds': 0.0, 'max_call_seconds': 0.0}
                        for name in selected}

    def push(self, block):
        if self.failed: raise RuntimeError('Session invalidated; start a new session')
        messages = []
        try:
            for name, stream in self.streams.items():
                started = time.perf_counter()
                rows = stream.push(block)
                elapsed = time.perf_counter()-started
                timing = self.timings[name]
                timing['calls'] += 1
                timing['total_compute_seconds'] += elapsed
                timing['max_call_seconds'] = max(timing['max_call_seconds'],elapsed)
                messages.extend({'feature': name, 'row': row} for row in rows)
                if name == 'attack_rate':
                    messages.extend({'feature': 'detected_attacks', 'row': row} for row in stream.last_events)
            self.total_samples += len(block)
        except Exception:
            self.failed = True
            for stream in self.streams.values(): stream.failed = True
            raise
        return messages

    def metadata(self):
        return {name: stream.metadata() for name,stream in self.streams.items()}


def output_schemas(channels):
    return {'rms': TIMES+['rms']+[f'rms_channel_{i+1}' for i in range(channels)],
            'centroid': TIMES+['spectral_centroid_hz'],
            'spread': TIMES+['spectral_spread_hz','state'],
            'onset_strength': TIMES+['onset_strength_raw']+[f'onset_strength_raw_channel_{i+1}' for i in range(channels)],
            'attack_rate': TIMES+['n_detected_attacks','detected_attack_rate_per_second'],
            'detected_attacks': ['attack_time_seconds','confirmation_time_seconds','strength'],
            'majorness': TIMES+['majorness','state'],
            'key_clarity': TIMES+['tonal_center','key_mode','key_clarity','state',
                                 'tonal_center_persistence','n_valid_estimates',
                                 'n_estimates_in_history','persistence_history_complete'],
            'f0': TIMES+['confirmation_time_seconds','f0_hz','midi_semitones','voiced','voiced_probability']}



def main():
    # Anche l'avvio come modulo usa ora il runner condiviso con worker.
    from live_runner import main as run
    return run(capture=True)


if __name__ == "__main__":
    main()
