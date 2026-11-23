"""Causal spectral spread: 46 ms frames, 23 ms hop; live audio or file replay."""
# Guida alla lettura: analizzatore streaming -> avvio da terminale ->
# ingresso audio e salvataggio. Lo spread misura la dispersione delle
# frequenze attorno al centroide DENTRO ogni finestra, pesata dalle magnitudini.
# Non e la deviazione standard dei centroidi tra finestre diverse nel tempo.

import argparse
import csv
import json
import math
import queue
import sys
from pathlib import Path

import numpy as np


# ANALISI A BLOCCHI: ogni istanza conserva i campioni necessari alle
# finestre sovrapposte. push() restituisce righe; metadata() descrive il metodo.
# Non calcola statistiche riassuntive della curva nel tempo.
class SpectralSpreadStream:
    """Accept samples x channels blocks; emit complete frames without future padding."""
    # sr: campioni al secondo; channels: numero di canali in ingresso.
    def __init__(self, sr, channels=1):
        if not isinstance(sr, (int, np.integer)) or sr <= 0:
            raise ValueError('Positive integer sample rate required')
        if not isinstance(channels, (int, np.integer)) or channels < 1:
            raise ValueError('Positive integer channel count required')
        self.sr, self.channels = int(sr), int(channels)
        # Frame di 46 ms, passo di 23 ms; conversione in campioni interi
        # con arrotondamento .5 verso l'alto. Nessun ricampionamento.
        self.frame = int(math.floor(sr * .046 + .5))
        self.hop = int(math.floor(sr * .023 + .5))
        if self.frame < 2 or self.hop < 1:
            raise ValueError('Sample rate too low for this protocol')
        # Hann periodica prima della FFT; frequencies associa a ciascun bin
        # la frequenza in Hz. Si considera anche la componente a 0 Hz (DC).
        self.window = np.hanning(self.frame + 1)[:-1]
        self.frequencies = np.fft.rfftfreq(self.frame, 1 / sr)
        # buffer conserva campioni ancora utili; start e l'inizio del prossimo
        # frame; total_samples conta i campioni ricevuti; failed invalida il flusso.
        self.buffer = np.empty((0, self.channels))
        self.start = 0
        self.total_samples = 0
        self.failed = False

    # Riceve campioni x canali (anche vettore per mono). Restituisce una lista
    # vuota se non e ancora disponibile una nuova finestra completa.
    def push(self, block):
        if self.failed:
            raise RuntimeError('Stream invalidated; start a new stream')
        block = np.asarray(block, dtype=np.float64)
        if block.ndim == 1 and self.channels == 1:
            block = block[:, None]
        if block.ndim != 2 or block.shape[1] != self.channels or not np.all(np.isfinite(block)):
            raise ValueError('Expected finite samples x configured channels block')
        self.total_samples += len(block)
        self.buffer = np.concatenate((self.buffer, block), axis=0)
        rows = []
        # CALCOLO: Hann -> magnitudine FFT per canale -> media degli spettri.
        # Non media le onde audio: canali in opposizione non si cancellano.
        while len(self.buffer) >= self.frame:
            magnitude = np.abs(np.fft.rfft(
                self.buffer[:self.frame] * self.window[:, None], axis=0)).mean(axis=1)
            total = magnitude.sum()
            spread = None
            # Prima calcola il centroide, poi la distanza quadratica media
            # delle frequenze da quel centro, pesata dalle magnitudini.
            # La radice da lo spread in Hz (deviazione standard spettrale).
            # Un guadagno uniforme si cancella nei rapporti, salvo effetti numerici.
            if total > 0:
                centroid = np.dot(self.frequencies, magnitude) / total
                spread = float(np.sqrt(np.dot((self.frequencies - centroid) ** 2, magnitude) / total))
            # Ogni frame produce spread e stato. Con spettro esattamente nullo
            # spread resta None e lo stato e silent; non c'e una soglia per
            # il quasi-silenzio, quindi anche rumore debole puo dare un valore.
            # Il timestamp indica il bordo destro nella griglia del segnale,
            # non l'orario fisico di ricezione dal dispositivo.
            rows.append({'frame_index': self.start // self.hop,
                         'start_seconds': self.start / self.sr,
                         'end_seconds': (self.start + self.frame) / self.sr,
                         'time_seconds': (self.start + self.frame) / self.sr,
                         'spectral_spread_hz': spread,
                         'state': 'valid' if spread is not None else 'silent'})
            # Avanza di 23 ms conservando i campioni sovrapposti.
            # Alla fine non completa con zeri le finestre rimaste incomplete.
            self.buffer = self.buffer[self.hop:]
            self.start += self.hop
        return rows

    # Parametri, definizione e limiti per documentare il risultato.
    # Il centroide e calcolato internamente, ma qui si restituisce solo lo spread.
    def metadata(self):
        return {'feature': 'spectral_spread_hz', 'sample_rate': self.sr,
                'channels': self.channels, 'frame_samples': self.frame, 'hop_samples': self.hop,
                'frame_seconds_actual': self.frame / self.sr, 'hop_seconds_actual': self.hop / self.sr,
                'window': 'periodic Hann', 'spectrum': 'rFFT magnitude; DC included',
                'definition': 'sqrt(sum(M*(f-centroid)^2)/sum(M))',
                'channel_combination': 'arithmetic mean of channel magnitude spectra',
                'timestamps': 'right edge, relative to stream start; not device wall-clock time',
                'boundaries': 'complete frames only; no padding; remainder not flushed',
                'silence': 'missing if magnitude sum exactly zero; no near-silence threshold',
                'sample_rounding': 'nearest integer, half up', 'normalization': 'none; no resampling',
                'paper': 'Eerola, Lartillot & Toiviainen (2009), ISMIR, section 4.1.1',
                'paper_url': 'https://archives.ismir.net/ismir2009/paper/000121.pdf',
                'parameters_source': 'paper: 46 ms frames and half overlap',
                'PRIN_adaptations': ['causal streaming', 'periodic Hann and magnitude-weighted second moment',
                                    'channel magnitude mean', 'missing silence and right-edge timestamps'],
                'numpy_version': np.__version__}


# AVVIO: senza --input acquisisce dal dispositivo; con --input esegue
# il replay di un file a blocchi, senza aspettare il tempo reale.
# Usa sempre il percorso streaming: non serve --live. Per il replay avviare
# come modulo (python -m prin_features.spectral_spread), per l'import relativo.
# Salva spectral_spread_frames.csv e metadata.json; nessun JSON di riassunto.
# Rifiuta output gia presenti.
def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--input', help='Optional audio file replay; omit for live device')
    p.add_argument('--device', help='sounddevice input device name or index')
    p.add_argument('--sample-rate', type=int, default=48000)
    p.add_argument('--channels', type=int, default=1)
    p.add_argument('--out', required=True)
    a = p.parse_args()
    out = Path(a.out)
    if any((out / n).exists() for n in ('spectral_spread_frames.csv', 'metadata.json')):
        p.error('Output exists; choose a fresh directory')
    if a.input and a.device:
        p.error('--device applies only to live capture')
    if a.input:
        from .rms import read_audio
        samples, sr, decoder = read_audio(a.input)
        stream = SpectralSpreadStream(sr, samples.shape[1])
        source_meta = {'source': str(Path(a.input).resolve()), 'mode': 'file replay; not live capture', **decoder}
    else:
        try:
            import sounddevice as sd
        except ImportError:
            p.error('Live input requires sounddevice; install requirements-live.txt')
        stream = SpectralSpreadStream(a.sample_rate, a.channels)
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
        with (out / 'spectral_spread_frames.csv').open('w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=['frame_index', 'start_seconds', 'end_seconds',
                                                  'time_seconds', 'spectral_spread_hz', 'state'])
            writer.writeheader()

            # Scrive ogni riga nel CSV e la stampa come JSON: circa 43 valori/s
            # di audio, a partire dal primo frame completo di circa 46 ms.
            # Nessuna attesa di conferma futura; restano le latenze audio/calcolo.
            # None diventa null nel JSON e cella vuota nel CSV.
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
                # La coda separa ricezione e analisi. Se si riempie, il flusso
                # viene interrotto perche la continuita dell'audio e persa.
                blocks = queue.Queue(maxsize=128)
                failure = []

                # La callback copia solo i campioni e segnala problemi.
                # Calcolo, stampa e disco sono gestiti dal ciclo principale.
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
                    # Consuma la coda usando sempre lo stesso analizzatore,
                    # mantenendo le finestre continue tra i blocchi.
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
    # Ctrl+C chiude con stato stopped_by_user; gli altri errori vengono
    # registrati e rilanciati. finally aggiorna comunque i metadati.
    # Non svuota la coda audio ne forza un frame finale parziale.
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


# Avvia l'interfaccia soltanto eseguendo il file, non quando viene importato.
if __name__ == '__main__':
    main()
