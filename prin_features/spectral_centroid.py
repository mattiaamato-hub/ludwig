"""Approved spectral centroid: 46 ms Hann frames, 23 ms hop, magnitude weighting."""
# Guida alla lettura: parametri -> analizzatore streaming -> calcolo offline
# -> salvataggio -> avvio e acquisizione live. Il centroide e la media delle
# frequenze pesata dalle magnitudini dello spettro, espressa in Hz.
# Descrive la posizione dello spettro, non la fondamentale della nota.

import argparse
import csv
import hashlib
import json
import math
import queue
import sys
from pathlib import Path

import numpy as np

if __package__:
    from .rms import read_audio
else:
    from rms import read_audio

# PARAMETRI: finestre di 46 ms, passo di 23 ms (sovrapposizione 50%).
# Mantiene il sample rate originale: non ricampiona e non filtra l'audio.
FRAME_SECONDS = .046
HOP_SECONDS = .023


# ANALISI STREAMING: riceve blocchi successivi e conserva i campioni
# necessari alle finestre sovrapposte. Ogni finestra produce un centroide.
# Non confronta finestre successive e non aspetta conferme come il picker.
class SpectralCentroidStream:
    """Continuous causal framing with constant-memory valid-frame summaries."""
    # sr: sample rate in ingresso; channels: numero di canali.
    # Converte le durate in campioni interi, arrotondando .5 verso l'alto.
    def __init__(self, sr, channels=1):
        if not isinstance(sr, (int, np.integer)) or sr <= 0:
            raise ValueError('Positive integer sample rate required')
        if not isinstance(channels, (int, np.integer)) or channels < 1:
            raise ValueError('Positive integer channels required')
        self.sr, self.channels = int(sr), int(channels)
        self.frame = int(math.floor(sr * FRAME_SECONDS + .5))
        self.hop = int(math.floor(sr * HOP_SECONDS + .5))
        if self.frame < 2 or self.hop < 1:
            raise ValueError('Sample rate too low for this protocol')
        # Hann periodica: attenua i bordi prima della FFT. frequencies associa
        # a ogni bin della FFT reale la sua frequenza in Hz.
        self.window = np.hanning(self.frame + 1)[:-1]
        self.frequencies = np.fft.rfftfreq(self.frame, 1 / sr)
        # buffer: campioni ancora utili; start: inizio del prossimo frame;
        # total_samples: campioni ricevuti; count: frame emessi; valid_count:
        # frame con centroide definito. mean/m2 riassumono solo i valori validi.
        self.buffer = np.empty((0, self.channels))
        self.start = self.total_samples = self.count = self.valid_count = 0
        self.mean = self.m2 = 0.0
        self.failed = False

    # Il primo risultato richiede una finestra completa (circa 46 ms).
    # ready indica che e stato emesso un frame, anche se silenzioso.
    @property
    def state(self):
        return 'warming_up' if self.count == 0 else 'ready'

    # Aggiunge audio (campioni x canali; anche vettore per mono) e restituisce
    # una lista di righe. Lista vuota se non ci sono nuove finestre complete.
    def push(self, block):
        if self.failed:
            raise RuntimeError('Stream invalidated; start a new stream')
        block = np.asarray(block, dtype=np.float64)
        if block.ndim == 1 and self.channels == 1:
            block = block[:, None]
        if block.ndim != 2 or block.shape[1] != self.channels or not np.all(np.isfinite(block)):
            raise ValueError('Expected finite samples x configured channels')
        self.total_samples += len(block)
        self.buffer = np.concatenate((self.buffer, block), axis=0)
        rows = []
        # CUORE DEL CALCOLO: Hann -> magnitudine FFT per canale -> media
        # degli spettri dei canali. Non si mediano le onde o i singoli centroidi.
        while len(self.buffer) >= self.frame:
            magnitude = np.abs(np.fft.rfft(self.buffer[:self.frame] * self.window[:, None], axis=0))
            combined = magnitude.mean(axis=1)
            total = combined.sum()
            # Media pesata: somma(frequenza * magnitudine) / somma(magnitudini).
            # Il guadagno uniforme si cancella nel rapporto. Con somma zero
            # restituisce None; non esiste una soglia per il quasi-silenzio.
            centroid = float(np.dot(self.frequencies, combined) / total) if total > 0 else None
            # Timestamp al bordo destro del frame, relativo al segnale
            # elaborato: non e l'orario fisico di ricezione dal dispositivo.
            rows.append({'frame_index': self.count, 'start_seconds': self.start / self.sr,
                         'end_seconds': (self.start + self.frame) / self.sr,
                         'time_seconds': (self.start + self.frame) / self.sr,
                         'spectral_centroid_hz': centroid})
            self.count += 1
            # Welford aggiorna media e variabilita senza conservare la curva.
            # I frame senza centroide non entrano nelle statistiche.
            if centroid is not None:
                self.valid_count += 1
                delta = centroid - self.mean
                self.mean += delta / self.valid_count
                self.m2 += delta * (centroid - self.mean)
            # Avanza di 23 ms e conserva la porzione di audio sovrapposta.
            self.buffer = self.buffer[self.hop:]
            self.start += self.hop
        return rows

    # Riassunto dei centroidi validi: media e deviazione standard della
    # popolazione, frame mancanti e durata non coperta. Non e il centroide
    # calcolato una sola volta su tutto il segnale.
    def summary(self):
        duration = self.total_samples / self.sr
        last_end = (self.start - self.hop + self.frame) / self.sr if self.count else None
        return {'spectral_centroid_mean_hz': self.mean if self.valid_count else None,
                'spectral_centroid_std_population_hz': math.sqrt(max(0, self.m2/self.valid_count)) if self.valid_count else None,
                'n_frames': self.count, 'n_valid_frames': self.valid_count,
                'n_missing_frames': self.count - self.valid_count,
                'duration_seconds': duration, 'last_frame_end_seconds': last_end,
                'uncovered_tail_seconds': duration - last_end if last_end is not None else duration}

    # Documenta metodo e parametri; include DC e Nyquist quando presente.
    # I frame finali incompleti restano esclusi, senza padding o flush.
    def metadata(self):
        return {'feature': 'spectral_centroid_hz', 'sample_rate': self.sr, 'channels': self.channels,
                'frame_samples': self.frame, 'hop_samples': self.hop,
                'frame_seconds_actual': self.frame / self.sr, 'hop_seconds_actual': self.hop / self.sr,
                'window': 'periodic Hann', 'sample_rounding': 'nearest integer, half up',
                'spectrum': 'unnormalized rFFT magnitude; DC and Nyquist when present',
                'definition': 'sum(frequency*magnitude)/sum(magnitude)',
                'channel_combination': 'arithmetic mean of channel magnitude spectra',
                'timestamps': 'right edge relative to processed stream start; not device wall clock',
                'tail': 'complete frames only; no padding or partial-frame flush',
                'silence': 'missing if sum magnitude exactly zero; no near-silence threshold',
                'normalization': 'none; no resampling or filtering', 'units': 'Hz',
                'summary': 'Welford mean/population std of valid frames only',
                'paper': 'Eerola, Lartillot & Toiviainen (2009), ISMIR, section 4.1.1',
                'paper_url': 'https://archives.ismir.net/ismir2009/paper/000121.pdf',
                'parameters_source': 'paper: 46 ms frames, half overlap',
                'PRIN_adaptations': ['causal block buffering', 'periodic Hann magnitude implementation',
                                    'mean channel magnitude spectra', 'rounding, boundaries and missing rule'],
                'numpy_version': np.__version__}


# ANALISI OFFLINE: stesso calcolo sui frame, con tutto l'audio in memoria.
# Restituisce curva, riassunto, dimensione del frame e passo in campioni.
def compute_spectral_centroid(samples, sr):
    samples = np.asarray(samples, dtype=np.float64)
    if samples.ndim == 1:
        samples = samples[:, None]
    if (samples.ndim != 2 or samples.shape[1] < 1
            or not np.all(np.isfinite(samples))):
        raise ValueError('Expected finite samples x channels audio')
    if not isinstance(sr, (int, np.integer)) or sr <= 0:
        raise ValueError('Positive integer sample rate required')
    frame = int(math.floor(sr * FRAME_SECONDS + .5))
    hop = int(math.floor(sr * HOP_SECONDS + .5))
    if frame < 2 or hop < 1 or len(samples) < frame:
        raise ValueError('Audio must contain at least one complete 46 ms frame')
    window = np.hanning(frame + 1)[:-1]  # periodic Hann
    frequencies = np.fft.rfftfreq(frame, 1 / sr)
    rows = []
    # Elabora soltanto finestre complete. Per ciascuna calcola la FFT,
    # media le magnitudini dei canali e ricava il centroide in Hz.
    for index, start in enumerate(range(0, len(samples) - frame + 1, hop)):
        magnitude = np.abs(np.fft.rfft(samples[start:start + frame] * window[:, None], axis=0))
        combined = magnitude.mean(axis=1)
        total = combined.sum()
        centroid = float(np.dot(frequencies, combined) / total) if total > 0 else None
        rows.append({'frame_index': index, 'start_seconds': start / sr,
                     'end_seconds': (start + frame) / sr,
                     'time_seconds': (start + frame) / sr,
                     'spectral_centroid_hz': centroid})
    # Esclude dal riassunto soltanto i frame con somma delle magnitudini zero.
    # Anche un rumore molto debole produce un valore se la somma e positiva.
    valid = np.array([r['spectral_centroid_hz'] for r in rows
                      if r['spectral_centroid_hz'] is not None])
    summary = {'spectral_centroid_mean_hz': float(valid.mean()) if len(valid) else None,
               'spectral_centroid_std_population_hz': float(valid.std()) if len(valid) else None,
               'n_frames': len(rows), 'n_valid_frames': len(valid),
               'n_missing_frames': len(rows) - len(valid),
               'duration_seconds': len(samples) / sr,
               'last_frame_end_seconds': rows[-1]['end_seconds'],
               'uncovered_tail_seconds': len(samples) / sr - rows[-1]['end_seconds']}
    return rows, summary, frame, hop


# LETTURA E SALVATAGGIO: usa il decoder condiviso di rms.py.
# Scrive spectral_centroid_frames.csv, spectral_centroid_summary.json e
# metadata.json; rifiuta output gia presenti. SHA-256 identifica la sorgente.
def extract_spectral_centroid(path, outdir):
    out = Path(outdir)
    names = ('spectral_centroid_frames.csv', 'spectral_centroid_summary.json', 'metadata.json')
    if any((out / name).exists() for name in names):
        raise ValueError('Output exists; choose a fresh output directory')
    samples, sr, decoder = read_audio(path)
    rows, summary, frame, hop = compute_spectral_centroid(samples, sr)
    metadata = {
        'feature': 'spectral_centroid_hz', 'source': str(Path(path).resolve()),
        'source_sha256': hashlib.sha256(Path(path).read_bytes()).hexdigest(),
        'sample_rate': int(sr), 'channels': samples.shape[1],
        'frame_samples': frame, 'hop_samples': hop,
        'frame_seconds_actual': frame / sr, 'hop_seconds_actual': hop / sr,
        'sample_rounding': 'nearest integer, half up', 'window': 'periodic Hann',
        'spectrum': 'unnormalized rFFT magnitude; includes DC and Nyquist when present',
        'definition': 'sum(frequency*magnitude)/sum(magnitude)',
        'channel_combination': 'arithmetic mean of channel magnitude spectra before centroid',
        'timestamps': 'right edge; start and end retained',
        'tail': 'complete frames only; no padding',
        'silence': 'missing if summed magnitude is exactly zero; no near-silence threshold',
        'normalization': 'none; no resampling or filtering', 'units': 'Hz',
        'summary': 'mean and population std over valid frames only',
        'paper': 'Eerola, Lartillot & Toiviainen (2009), ISMIR, section 4.1.1',
        'paper_url': 'https://archives.ismir.net/ismir2009/paper/000121.pdf',
        'parameters_source': 'paper: 46 ms spectrogram frames, half overlap',
        'PRIN_adaptations': ['periodic Hann and magnitude-weighted implementation',
                            'mean channel magnitude spectra', 'sample rounding and right-edge timestamps',
                            'complete frames and exact-zero missing rule'],
        'numpy_version': np.__version__, **decoder}
    out.mkdir(parents=True, exist_ok=True)
    with (out / names[0]).open('w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (out / names[1]).write_text(json.dumps(summary, indent=2), encoding='utf-8')
    (out / names[2]).write_text(json.dumps(metadata, indent=2), encoding='utf-8')
    return summary


# AVVIO: senza --live esegue l'estrazione offline da file; con --live
# usa il percorso a blocchi gestito dalla funzione seguente.
def main():
    if '--live' in sys.argv[1:]:
        sys.argv.remove('--live')
        live_main()
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input')
    parser.add_argument('--out', required=True)
    args = parser.parse_args()
    print(json.dumps(extract_spectral_centroid(args.input, args.out), indent=2))


# LIVE O REPLAY: senza --input acquisisce dal dispositivo audio; con
# --input analizza un file a blocchi alla velocita di calcolo, senza attese.
# Nel live produce circa 43 valori/s, dopo il primo frame completo, oltre
# alle latenze di acquisizione e calcolo. Non serve una conferma futura.
def live_main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--input', help='Optional audio file replay; omit for live device')
    p.add_argument('--device', help='sounddevice input device name or index')
    p.add_argument('--sample-rate', type=int, default=48000)
    p.add_argument('--channels', type=int, default=1)
    p.add_argument('--out', required=True)
    a = p.parse_args()
    out = Path(a.out)
    if any((out / n).exists() for n in ('spectral_centroid_frames.csv', 'spectral_centroid_summary.json', 'metadata.json')):
        p.error('Output exists; choose a fresh directory')
    if a.input and a.device:
        p.error('--device applies only to live capture')
    if a.input:
        samples, sr, decoder = read_audio(a.input)
        stream = SpectralCentroidStream(sr, samples.shape[1])
        source_meta = {'source': str(Path(a.input).resolve()), 'mode': 'file replay; not live capture', **decoder}
    else:
        try:
            import sounddevice as sd
        except ImportError:
            p.error('Live input requires sounddevice; install requirements-live.txt')
        stream = SpectralCentroidStream(a.sample_rate, a.channels)
        device = int(a.device) if a.device and a.device.isdecimal() else a.device
        sd.check_input_settings(device=device, channels=a.channels, samplerate=a.sample_rate, dtype='float32')
        source_meta = {'mode': 'live capture', 'device': sd.query_devices(device, 'input'),
                       'sounddevice_version': sd.__version__}
    out.mkdir(parents=True, exist_ok=True)
    metadata = {**stream.metadata(), **source_meta, 'status': 'running'}
    meta_path = out / 'metadata.json'
    meta_path.write_text(json.dumps(metadata, indent=2), encoding='utf-8')
    count = 0
    try:
        with (out / 'spectral_centroid_frames.csv').open('w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=['frame_index', 'start_seconds', 'end_seconds',
                                                  'time_seconds', 'spectral_centroid_hz'])
            writer.writeheader()

            # Salva ogni frame nel CSV e lo stampa come JSON nel terminale.
            # Un centroide mancante diventa null nel JSON e cella vuota nel CSV.
            def emit(rows):
                nonlocal count
                for row in rows:
                    writer.writerow(row)
                    print(json.dumps(row), flush=True)
                    count += 1
                f.flush()

            if a.input:
                for start in range(0, len(samples), 1024):
                    emit(stream.push(samples[start:start + 1024]))
            else:
                # La coda separa la ricezione dal calcolo e dalla scrittura.
                # Un overflow interrompe l'analisi per perdita di continuita.
                blocks = queue.Queue(maxsize=128)
                failure = []

                # La callback copia soltanto i campioni e segnala problemi;
                # il ciclo principale esegue analisi, stampa e salvataggio.
                def callback(indata, frames, time_info, status):
                    # No DSP, disk I/O or printing in the acquisition callback.
                    if failure:
                        return
                    if status:
                        failure.append(str(status))
                        return
                    try:
                        blocks.put_nowait(indata.copy())
                    except queue.Full:
                        failure.append('Processing queue overflow; audio continuity lost')

                with sd.InputStream(device=device, samplerate=stream.sr, channels=stream.channels,
                                    dtype='float32', blocksize=0, callback=callback) as capture:
                    metadata['device_latency_seconds'] = capture.latency
                    print('Live capture started; Ctrl+C to stop.', file=sys.stderr)
                    # Preleva i blocchi e mantiene la stessa istanza streaming
                    # per conservare i campioni condivisi tra le finestre.
                    while True:
                        if failure:
                            stream.failed = True
                            raise RuntimeError(failure[0])
                        try:
                            block = blocks.get(timeout=.1)
                        except queue.Empty:
                            continue
                        if failure:
                            stream.failed = True
                            raise RuntimeError(failure[0])
                        emit(stream.push(block))
        metadata['status'] = 'complete'
    # Ctrl+C chiude con stato stopped_by_user. Gli altri errori sono
    # registrati e rilanciati; finally salva comunque metadati e riassunto.
    # Non elabora i blocchi ancora in coda ne completa il frame finale con zeri.
    except KeyboardInterrupt:
        metadata['status'] = 'stopped_by_user'
    except Exception as exc:
        metadata['status'] = 'failed'
        metadata['error'] = str(exc)
        raise
    finally:
        metadata['n_emitted_frames'] = count
        metadata['n_processed_samples'] = stream.total_samples
        metadata['unprocessed_buffer_samples'] = len(stream.buffer)
        meta_path.write_text(json.dumps(metadata, indent=2), encoding='utf-8')
        (out / 'spectral_centroid_summary.json').write_text(json.dumps(stream.summary(), indent=2), encoding='utf-8')




# Esegue l'interfaccia solo avviando il file, non quando viene importato.
if __name__ == '__main__':
    main()
