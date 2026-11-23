"""Approved PRIN positive log-Mel flux, adapted from Ellis (2007), section 3.1."""
# Guida alla lettura: parametri e filtri Mel -> calcolo streaming -> calcolo
# La feature somma gli aumenti tra spettri consecutivi; non rileva singole note.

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

# PARAMETRI DI ANALISI
# A 8 kHz, 256 campioni corrispondono a 32 ms; il passo di 32 campioni
# corrisponde a 4 ms. Le finestre si sovrappongono e coprono 0-4000 Hz.
# LOG_FLOOR è un minimo numerico per evitare log10(0), non una soglia di onset.
TARGET_SR = 8000
FRAME = 256
HOP = 32
N_MELS = 40
LOG_FLOOR = 1e-10


# FILTRI MEL: raggruppano i 129 bin della FFT reale in 40 bande.
# HTK indica la formula della scala Mel. I triangoli hanno picco teorico 1, mentre
# sui bin FFT il massimo puo essere inferiore a 1; non si normalizza l'area.
def mel_filters():
    """PRIN choice: HTK Mel triangles, peak-normalized, spanning 0–4000 Hz."""
    # N_MELS + 2 punti definiscono bordi e centri dei triangoli.
    # I punti sono equidistanti in Mel, poi vengono convertiti in Hz.
    mel_max = 2595 * np.log10(1 + 4000 / 700)
    edges = 700 * (10 ** (np.linspace(0, mel_max, N_MELS + 2) / 2595) - 1)
    frequencies = np.fft.rfftfreq(FRAME, 1 / TARGET_SR)
    filters = np.zeros((N_MELS, len(frequencies)))
    for i in range(N_MELS):
        left, center, right = edges[i:i + 3]
        filters[i] = np.maximum(0, np.minimum(
            (frequencies - left) / (center - left),
            (right - frequencies) / (right - center)))
    return filters


# ANALISI STREAMING: riceve blocchi successivi, anche di lunghezza diversa.
# Lo stato conserva campioni residui, spettro precedente e ricampionatore,
# cosi i confini tra blocchi non interrompono il calcolo della feature.
class OnsetStrengthStream:
    """Stateful SoXR resampling and continuous log-Mel positive differences."""
    # Prepara un analizzatore per un solo flusso: sr e il sample rate in ingresso,
    # channels il numero di canali. I blocchi devono avere forma campioni x canali.
    def __init__(self, sr, channels=1):
        if not isinstance(sr, (int, np.integer)) or sr <= 0:
            raise ValueError('Positive integer sample rate required')
        if not isinstance(channels, (int, np.integer)) or channels < 1:
            raise ValueError('Positive integer channels required')
        self.sr, self.channels = int(sr), int(channels)
        self.resampler = None
        self.soxr_version = None
        if sr != TARGET_SR:
            try:
                import soxr
            except ImportError as exc:
                raise ImportError('Streaming at non-8000 Hz requires soxr') from exc
            self.resampler = soxr.ResampleStream(sr, TARGET_SR, self.channels,
                                                dtype='float64', quality='HQ')
            self.soxr_version = soxr.__version__
        # Hann periodica per attenuare i bordi della finestra prima della FFT.
        # buffer conserva anche i campioni condivisi dalle finestre sovrapposte;
        # previous conserva le bande Mel in dB del frame precedente.
        self.window = np.hanning(FRAME + 1)[:-1]
        self.filters = mel_filters()
        self.buffer = np.empty((0, self.channels))
        self.previous = None
        # start: posizione del prossimo frame nella griglia a 8 kHz.
        # total_samples: campioni ricevuti; analysis_samples: campioni ricampionati.
        # count: valori emessi; mean e m2: statistiche cumulative di Welford.
        self.start = self.total_samples = self.analysis_samples = self.count = 0
        self.mean = self.m2 = 0.0
        self.failed = False

    # Prima di due frame completi non esiste ancora una differenza da emettere.
    # Questo stato segnala la disponibilita di valori, non gli errori del flusso.
    @property
    def state(self):
        return 'warming_up' if not self.count else 'ready'

    # Quantita di output ancora pendente nel ricampionatore, espressa in secondi.
    # Non comprende la latenza del dispositivo e del resto del programma.
    def resampler_delay_seconds(self):
        return float(self.resampler.delay()) / TARGET_SR if self.resampler else 0.0

    # Aggiunge audio e restituisce una lista di righe, una per valore disponibile.
    # Una lista vuota è normale se non ci sono ancora abbastanza campioni.
    def push(self, block):
        if self.failed:
            raise RuntimeError('Stream invalidated; start a new stream')
        block = np.asarray(block, dtype=np.float64)
        if block.ndim == 1 and self.channels == 1:
            block = block[:, None]
        if block.ndim != 2 or block.shape[1] != self.channels or not np.all(np.isfinite(block)):
            raise ValueError('Expected finite samples x configured channels')
        if not len(block):
            return []
        # Ricampionamento continuo: si riusa sempre lo stesso oggetto SoXR.
        # last=False mantiene aperto il flusso e non forza l'uscita della coda.
        self.total_samples += len(block)
        if self.resampler:
            block = self.resampler.resample_chunk(block, last=False)
        self.analysis_samples += len(block)
        self.buffer = np.concatenate((self.buffer, block), axis=0)
        rows = []
        # CALCOLO VERO E PROPRIO: Hann -> magnitudine FFT -> bande Mel -> dB.
        # Ogni colonna rappresenta un canale, analizzato separatamente.
        while len(self.buffer) >= FRAME:
            magnitude = np.abs(np.fft.rfft(self.buffer[:FRAME] * self.window[:, None], axis=0))
            db = 20 * np.log10(np.maximum(self.filters @ magnitude, LOG_FLOOR))
            if self.previous is not None:
                # Somma solo gli aumenti in dB delle 40 bande, poi media i canali.
                # Il primo frame è solo un riferimento: nessun attacco inventato.
                strength = np.maximum(db - self.previous, 0).sum(axis=0)
                value = float(strength.mean())
                # Timestamp al bordo destro della finestra nel segnale a 8 kHz,
                # non al momento di arrivo del blocco. Primo valore a 36 ms.
                row = {'frame_index': self.start // HOP, 'start_seconds': self.start / TARGET_SR,
                       'end_seconds': (self.start + FRAME) / TARGET_SR,
                       'time_seconds': (self.start + FRAME) / TARGET_SR,
                       'onset_strength_raw': value}
                row.update({f'onset_strength_raw_channel_{i+1}': float(v) for i, v in enumerate(strength)})
                rows.append(row)
                # Aggiorna media e somma degli scarti quadratici (m2) senza
                # conservare in memoria tutti i valori gia emessi.
                self.count += 1
                delta = value - self.mean
                self.mean += delta / self.count
                self.m2 += delta * (value - self.mean)
            self.previous = db
            # Avanza di soli 4 ms: il resto serve alla finestra successiva.
            self.buffer = self.buffer[HOP:]
            self.start += HOP
        return rows

    # Riassume i valori emessi, inclusi quelli nulli dei frame silenziosi.
    # Deviazione standard della popolazione: senza valori è None.
    # Dichiara anche la coda non coperta: non aggiunge padding o flush finale.
    def summary(self):
        last_end = (self.start - HOP + FRAME) / TARGET_SR if self.count else None
        duration = self.total_samples / self.sr
        return {'onset_strength_raw_mean': self.mean if self.count else None,
                'onset_strength_raw_std_population': math.sqrt(max(0, self.m2/self.count)) if self.count else None,
                'n_frames': self.count, 'duration_seconds': duration,
                'analysis_samples_produced': self.analysis_samples,
                'last_frame_end_seconds': last_end,
                'uncovered_tail_seconds': max(0, duration - last_end) if last_end is not None else duration,
                'resampler_pending_output_seconds': self.resampler_delay_seconds()}

    # Descrive parametri, convenzioni e limiti per interpretare e riprodurre l'analisi.
    def metadata(self):
        return {'feature': 'onset_strength_raw', 'input_sample_rate': self.sr,
                'analysis_sample_rate': TARGET_SR, 'channels': self.channels,
                'frame_samples': FRAME, 'hop_samples': HOP, 'frame_seconds': .032, 'hop_seconds': .004,
                'mel_bands': N_MELS, 'mel_definition': 'HTK; triangular; peak-normalized; 0–4000 Hz',
                'window': 'periodic Hann', 'spectrum': 'unnormalized rFFT magnitude',
                'log_conversion': '20*log10(max(Mel magnitude,1e-10)); reference 1',
                'definition': 'sum positive first differences per band; average channel curves',
                'resampler': 'soxr.ResampleStream HQ float64, last=False' if self.resampler else 'none',
                'soxr_version': self.soxr_version, 'resampler_pending_output_seconds': self.resampler_delay_seconds(),
                'timestamps': 'right edge on resampled signal time grid; not output arrival/device clock',
                'tail': 'complete frames only; no STFT padding or terminal resampler flush',
                'warmup': 'first frame skipped; first value at 36 ms of analysis audio plus resampler/device delay',
                'normalization': 'none; no high-pass, smoothing or filewise normalization',
                'units': 'sum of positive band dB increments; not loudness',
                'summary': 'Welford mean/population std of emitted frames',
                'paper': 'Ellis (2007), Beat Tracking by Dynamic Programming, section 3.1',
                'paper_url': 'https://www.ee.columbia.edu/~dpwe/pubs/Ellis07-beattrack.pdf',
                'PRIN_adaptations': ['continuous causal framing and previous spectrum',
                                    'stateful SoXR HQ replacing offline scipy resample_poly',
                                    'omit beat-tracker high-pass/smoothing/normalization',
                                    'Hann, HTK filters, log floor, channel-curve mean'],
                'numpy_version': np.__version__}


# ANALISI OFFLINE: riceve tutto l'audio e restituisce righe, riassunto e
# descrizione del ricampionamento. Applica lo stesso calcolo spettrale del live.
# A sample rate diversi da 8 kHz usa SciPy invece di SoXR: i due percorsi
# non garantiscono risultati numericamente identici.
def compute_onset_strength(samples, sr):
    samples = np.asarray(samples, dtype=np.float64)
    if samples.ndim == 1:
        samples = samples[:, None]
    if (samples.ndim != 2 or samples.shape[1] < 1 or len(samples) == 0
            or not np.all(np.isfinite(samples))):
        raise ValueError('Expected nonempty finite samples x channels audio')
    if not isinstance(sr, (int, np.integer)) or sr <= 0:
        raise ValueError('Positive integer sample rate required')
    # La durata resta quella dell'ingresso; il calcolo successivo avviene a 8 kHz.
    duration = len(samples) / sr
    if sr != TARGET_SR:
        try:
            from scipy.signal import resample_poly
        except ImportError as exc:
            raise ImportError('Install scipy for anti-aliased resampling to 8000 Hz') from exc
        divisor = math.gcd(int(sr), TARGET_SR)
        samples = resample_poly(samples, TARGET_SR // divisor, int(sr) // divisor,
                                axis=0, window=('kaiser', 5.0), padtype='constant')
        resampler = 'scipy.signal.resample_poly; Kaiser beta=5; constant padding'
    else:
        resampler = 'none; input already 8000 Hz'
    if len(samples) < FRAME + HOP:
        raise ValueError('At least two complete analysis frames required (36 ms at 8 kHz)')
    # Periodic Hann; no centered padding, FFT normalization or volume normalization.
    window = np.hanning(FRAME + 1)[:-1]
    filters = mel_filters()
    previous = None
    rows = []
    # Solo finestre complete, senza zeri aggiunti ai bordi.
    # Il primo frame inizializza previous; dal secondo si emettono le differenze.
    for index, start in enumerate(range(0, len(samples) - FRAME + 1, HOP)):
        magnitude = np.abs(np.fft.rfft(samples[start:start + FRAME] * window[:, None], axis=0))
        db = 20 * np.log10(np.maximum(filters @ magnitude, LOG_FLOOR))
        if previous is not None:
            # Aumenti positivi per banda -> somma per canale -> media dei canali.
            # Si sommano incrementi in dB, non energia o loudness.
            strength = np.maximum(db - previous, 0).sum(axis=0)
            row = {'frame_index': index, 'start_seconds': start / TARGET_SR,
                   'end_seconds': (start + FRAME) / TARGET_SR,
                   'time_seconds': (start + FRAME) / TARGET_SR,
                   'onset_strength_raw': float(strength.mean())}
            row.update({f'onset_strength_raw_channel_{c + 1}': float(v)
                        for c, v in enumerate(strength)})
            rows.append(row)
        previous = db
    # Statistiche su tutti i valori della curva, non sui soli picchi/attacchi.
    values = np.array([r['onset_strength_raw'] for r in rows])
    summary = {'onset_strength_raw_mean': float(values.mean()),
               'onset_strength_raw_std_population': float(values.std()),
               'n_frames': len(rows), 'duration_seconds': duration,
               'last_frame_end_seconds': rows[-1]['end_seconds'],
               'uncovered_tail_seconds': max(0.0, duration - rows[-1]['end_seconds'])}
    return rows, summary, resampler


# ESTRAZIONE DA FILE E SALVATAGGIO
# read_audio (importata da rms.py) decodifica l'audio; questa funzione collega
# lettura, calcolo offline e scrittura di CSV, riassunto JSON e metadati.
# Rifiuta output gia presenti. L'hash SHA-256 identifica il file sorgente.
def extract_onset_strength(path, outdir):
    out = Path(outdir)
    names = ('onset_strength_frames.csv', 'onset_strength_summary.json', 'metadata.json')
    if any((out / name).exists() for name in names):
        raise ValueError('Output exists; choose a fresh output directory')
    samples, sr, decoder = read_audio(path)
    rows, summary, resampler = compute_onset_strength(samples, sr)
    metadata = {
        'feature': 'onset_strength_raw', 'protocol': 'PRIN approved positive log-Mel flux',
        'source': str(Path(path).resolve()),
        'source_sha256': hashlib.sha256(Path(path).read_bytes()).hexdigest(),
        'input_sample_rate': int(sr), 'analysis_sample_rate': TARGET_SR,
        'channels': samples.shape[1], 'frame_samples': FRAME, 'hop_samples': HOP,
        'frame_seconds': .032, 'hop_seconds': .004, 'mel_bands': N_MELS,
        'window': 'periodic Hann', 'spectrum': 'unnormalized rFFT magnitude',
        'mel_definition': 'HTK; triangular; peak-normalized; 0–4000 Hz',
        'log_conversion': '20*log10(max(Mel magnitude, 1e-10)); fixed reference 1',
        'log_floor': LOG_FLOOR, 'resampler': resampler,
        'channel_combination': 'arithmetic mean of independently computed channel curves',
        'timestamps': 'right edge of current frame; first frame omitted (no predecessor)',
        'tail': 'complete frames only, no STFT padding',
        'units': 'sum of positive band dB increments; not loudness or MIDI velocity',
        'normalization': 'none; no high-pass filter or smoothing',
        'paper': 'Ellis (2007), Beat Tracking by Dynamic Programming, section 3.1',
        'paper_url': 'https://www.ee.columbia.edu/~dpwe/pubs/Ellis07-beattrack.pdf',
        'PRIN_adaptations': ['omit beat-tracker high-pass, smoothing and normalization',
                            'periodic Hann, HTK Mel implementation, fixed log floor',
                            'channel-curve averaging, complete-frame boundaries and timestamps'],
        'numpy_version': np.__version__, **decoder}
    if sr != TARGET_SR:
        import scipy
        metadata['scipy_version'] = scipy.__version__
    out.mkdir(parents=True, exist_ok=True)
    with (out / names[0]).open('w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (out / names[1]).write_text(json.dumps(summary, indent=2), encoding='utf-8')
    (out / names[2]).write_text(json.dumps(metadata, indent=2), encoding='utf-8')
    return summary


# AVVIO DA TERMINALE: senza --live elabora un file intero; 
# con --live passa alla gestione a blocchi descritta nella funzione successiva.
def main():
    if '--live' in sys.argv[1:]:
        sys.argv.remove('--live')
        live_main()
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input')
    parser.add_argument('--out', required=True)
    args = parser.parse_args()
    print(json.dumps(extract_onset_strength(args.input, args.out), indent=2))


# ACQUISIZIONE LIVE O REPLAY DI UN FILE A BLOCCHI
# --input seleziona il replay; senza --input si usa il dispositivo audio.
# Il replay elabora alla velocita di calcolo, senza attendere il tempo reale.
def live_main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--input', help='Optional audio file replay; omit for live device')
    p.add_argument('--device', help='sounddevice input device name or index')
    p.add_argument('--sample-rate', type=int, default=48000)
    p.add_argument('--channels', type=int, default=1)
    p.add_argument('--out', required=True)
    a = p.parse_args()
    out = Path(a.out)
    if any((out / n).exists() for n in ('onset_strength_frames.csv', 'onset_strength_summary.json', 'metadata.json')):
        p.error('Output exists; choose a fresh directory')
    if a.input and a.device:
        p.error('--device applies only to live capture')
    if a.input:
        samples, sr, decoder = read_audio(a.input)
        stream = OnsetStrengthStream(sr, samples.shape[1])
        source_meta = {'source': str(Path(a.input).resolve()), 'mode': 'file replay; not live capture', **decoder}
    else:
        try:
            import sounddevice as sd
        except ImportError:
            p.error('Live input requires sounddevice; install requirements-live.txt')
        stream = OnsetStrengthStream(a.sample_rate, a.channels)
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
        with (out / 'onset_strength_frames.csv').open('w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=['frame_index', 'start_seconds', 'end_seconds',
                                                  'time_seconds', 'onset_strength_raw'] + [f'onset_strength_raw_channel_{i+1}' for i in range(stream.channels)])
            writer.writeheader()

            # Scrive ogni valore nel CSV e lo stampa come JSON; aggiorna
            # il conteggio delle righe emesse e svuota il buffer del file.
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
                # La coda separa l'acquisizione dal calcolo e dalla scrittura.
                # Se si riempie, la continuita dell'audio non e piu garantita.
                blocks = queue.Queue(maxsize=128)
                failure = []

                # Chiamata dal sistema audio: copia soltanto i campioni in coda
                # e segnala problemi. Il lavoro piu lento avviene nel ciclo sotto.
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
                    # Consumatore: preleva i blocchi e li passa allo stesso
                    # analizzatore. Errori audio/overflow invalidano il flusso.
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
    # Ctrl+C è l'interruzione volontaria; gli altri errori vengono
    # registrati e rilanciati. finally salva il riassunto anche alla chiusura.
    # Gli eventuali blocchi rimasti in coda non vengono elaborati qui.
    except KeyboardInterrupt:
        metadata['status'] = 'stopped_by_user'
    except Exception as exc:
        metadata['status'] = 'failed'
        metadata['error'] = str(exc)
        raise
    finally:
        metadata['resampler_pending_output_seconds'] = stream.resampler_delay_seconds()
        metadata['n_emitted_frames'] = count
        metadata['n_processed_samples'] = stream.total_samples
        metadata['unprocessed_buffer_samples'] = len(stream.buffer)
        meta_path.write_text(json.dumps(metadata, indent=2), encoding='utf-8')
        (out / 'onset_strength_summary.json').write_text(json.dumps(stream.summary(), indent=2), encoding='utf-8')




# Esegue l'interfaccia da terminale solo quando il file viene avviato,
# non quando viene importato da un altro script.
if __name__ == '__main__':
    main()
