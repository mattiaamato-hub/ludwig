"""Approved RMS protocol: 50 ms frames, 25 ms hop, channel-energy averaging."""
# Guida alla lettura: parametri -> classe streaming -> lettura audio ->
# calcolo offline -> salvataggio -> avvio da terminale e acquisizione live.
# RMS = Root Mean Square: radice della media dei quadrati dei campioni.
# Misura l'ampiezza digitale, non la loudness percepita o i dB SPL.

import argparse
import csv
import hashlib
import json
import math
import wave
import queue
import sys
from pathlib import Path

import numpy as np

# PARAMETRI: finestre di 50 ms, avanzamento di 25 ms (sovrapposizione 50%).
# Si mantiene il sample rate originale, senza ricampionamento o filtri.
FRAME_SECONDS = 0.050
HOP_SECONDS = 0.025


# ANALISI STREAMING: riceve audio a blocchi e conserva i campioni necessari
# alle finestre successive. Ogni istanza rappresenta un flusso continuo.
# push() produce valori, summary() li riassume, metadata() descrive il metodo.
class RMSStream:
    """Causal RMS with continuous framing and constant-memory running summaries."""
    # sr: campioni al secondo in ingresso; channels: numero di canali.
    # I blocchi hanno forma campioni x canali (anche vettori per audio mono).
    def __init__(self, sr, channels=1):
        if not isinstance(sr, (int, np.integer)) or sr <= 0:
            raise ValueError('Positive integer sample rate required')
        if not isinstance(channels, (int, np.integer)) or channels < 1:
            raise ValueError('Positive integer channel count required')
        self.sr, self.channels = int(sr), int(channels)
        # Converte le durate in campioni interi, arrotondando .5 verso l'alto.
        # La durata effettiva puo quindi differire leggermente da 50/25 ms.
        self.frame = int(math.floor(sr * FRAME_SECONDS + .5))
        self.hop = int(math.floor(sr * HOP_SECONDS + .5))
        if self.frame < 1 or self.hop < 1:
            raise ValueError('Sample rate too low for this protocol')
        # buffer: campioni ancora utili; start: inizio della prossima finestra;
        # total_samples: campioni ricevuti; count: valori RMS emessi.
        # mean e m2 aggiornano media e variabilita senza memorizzare la curva.
        self.buffer = np.empty((0, self.channels))
        self.start = self.total_samples = self.count = 0
        self.mean = self.m2 = 0.0
        self.failed = False

    # Il primo valore richiede una finestra completa (circa 50 ms).
    # state indica la disponibilita di valori; failed gestisce gli errori.
    @property
    def state(self):
        return 'warming_up' if self.count == 0 else 'ready'

    # Aggiunge un blocco e restituisce una lista di righe RMS.
    # Puo restituire una lista vuota se manca ancora una finestra completa.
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
        # CUORE DEL CALCOLO: quadrato -> media temporale per canale -> radice.
        # Nessuna finestra Hann: tutti i campioni hanno lo stesso peso.
        while len(self.buffer) >= self.frame:
            energy = np.mean(np.square(self.buffer[:self.frame]), axis=0)
            # Per il valore complessivo si mediano i quadrati medi dei canali
            # PRIMA della radice. Non e la media degli RMS dei canali, ne
            # l'RMS della somma delle onde: non ci sono cancellazioni di fase.
            rms = float(np.sqrt(energy.mean()))
            # Il timestamp e la fine della finestra, relativo all'inizio
            # del segnale elaborato; non e l'orario di arrivo dal dispositivo.
            row = {'frame_index': self.count, 'start_seconds': self.start / self.sr,
                   'end_seconds': (self.start + self.frame) / self.sr,
                   'time_seconds': (self.start + self.frame) / self.sr, 'rms': rms}
            row.update({f'rms_channel_{i+1}': float(value)
                        for i, value in enumerate(np.sqrt(energy))})
            rows.append(row)
            # Statistiche cumulative di Welford: mean e la media degli RMS;
            # m2 accumula gli scarti quadratici per la deviazione standard.
            self.count += 1
            delta = rms - self.mean
            self.mean += delta / self.count
            self.m2 += delta * (rms - self.mean)
            # Avanza di 25 ms, conservando i campioni della sovrapposizione.
            self.buffer = self.buffer[self.hop:]
            self.start += self.hop
        return rows

    # Media e deviazione standard della popolazione dei valori emessi,
    # inclusi i valori dei frame silenziosi. Non e l'RMS dell'intero segnale.
    # Senza frame completi le statistiche sono None. La coda incompleta
    # non viene elaborata o completata con zeri; se ne registra la durata.
    def summary(self):
        last_end = (self.start - self.hop + self.frame) / self.sr if self.count else None
        duration = self.total_samples / self.sr
        return {'rms_mean': self.mean if self.count else None,
                'rms_std_population': math.sqrt(max(0, self.m2 / self.count)) if self.count else None,
                'n_frames': self.count, 'duration_seconds': duration,
                'last_frame_end_seconds': last_end,
                'uncovered_tail_seconds': duration - last_end if last_end is not None else duration}

    # Raccoglie parametri, convenzioni, riferimenti e limiti della misura
    # per documentare il risultato. Non contiene la curva RMS.
    def metadata(self):
        return {'feature': 'rms', 'protocol': 'approved RMS live, 50 ms / 25 ms',
                'sample_rate': self.sr, 'channels': self.channels,
                'frame_samples': self.frame, 'hop_samples': self.hop,
                'frame_seconds_actual': self.frame / self.sr, 'hop_seconds_actual': self.hop / self.sr,
                'sample_rounding': 'nearest integer, half up',
                'window': 'rectangular, no taper',
                'channel_combination': 'sqrt(mean(channel mean-square))',
                'normalization': 'none; no filtering, resampling or dB conversion',
                'units': 'linear digital amplitude; not calibrated SPL or perceptual loudness',
                'timestamps': 'right edge relative to processed stream start, not device wall clock',
                'tail': 'complete frames only; no padding or final partial-frame flush',
                'summary': 'running mean/population std of frame RMS via Welford; not whole-signal RMS',
                'paper': 'Eerola, Lartillot & Toiviainen (2009), ISMIR, Figure 3',
                'paper_url': 'https://archives.ismir.net/ismir2009/paper/000121.pdf',
                'parameters_source': 'MIRtoolbox 1.6.1 manual, mirrms Frame, p.81',
                'parameters_attribution': 'toolbox defaults; exact 2009 experiment settings not established',
                'PRIN_adaptations': ['causal block buffer', 'channel-energy averaging',
                                    'right-edge timestamps', 'complete frames only'],
                'numpy_version': np.__version__}


# LETTURA AUDIO CONDIVISA: usata anche da onset_strength.py.
# Restituisce campioni x canali, sample rate e informazioni sul decoder.
# Usa soundfile se installato; altrimenti legge WAV PCM intero non compresso.
def read_audio(path):
    """Use soundfile if available; otherwise decode uncompressed integer PCM WAV."""
    try:
        import soundfile as sf
    except ImportError:
        sf = None
    if sf is not None:
        samples, sr = sf.read(str(path), dtype='float64', always_2d=True)
        return samples, sr, {'decoder':'soundfile','decoder_version':sf.__version__}
    try:
        with wave.open(str(path), 'rb') as f:
            if f.getcomptype() != 'NONE':
                raise ValueError('Compressed WAV requires soundfile')
            channels, sr, width = f.getnchannels(), f.getframerate(), f.getsampwidth()
            raw = f.readframes(f.getnframes())
    except (wave.Error, EOFError) as exc:
        raise ValueError('Without soundfile, use integer PCM WAV (8/16/24/32 bit)') from exc
    # Nel decoder WAV di riserva converte i numeri interi in ampiezze
    # relative al fondo scala digitale. Non normalizza il volume del brano.
    # Gli 8 bit sono senza segno; 16/24/32 bit sono interpretati con segno.
    if width == 1:
        data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float64)-128)/128
    elif width in (2,4):
        data = np.frombuffer(raw, dtype='<i2' if width == 2 else '<i4').astype(np.float64)/(2**(8*width-1))
    # Per i 24 bit ricompone i tre byte e interpreta il bit del segno.
    elif width == 3:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1,3).astype(np.int32)
        value = b[:,0] | (b[:,1] << 8) | (b[:,2] << 16)
        value = np.where(value & 0x800000, value-0x1000000, value)
        data = value.astype(np.float64)/(2**23)
    else:
        raise ValueError('Unsupported PCM sample width')
    return data.reshape(-1,channels), sr, {'decoder':'stdlib.wave','pcm_bits':width*8}


# ANALISI OFFLINE: riceve tutto l'audio in memoria. Applica lo stesso
# calcolo della classe streaming, raccogliendo la curva in una lista.
# Restituisce righe, riassunto, lunghezza del frame e passo in campioni.
def compute_rms(samples, sr):
    samples = np.asarray(samples, dtype=np.float64)
    if samples.ndim == 1:
        samples = samples[:,None]
    if samples.ndim != 2 or samples.shape[1] < 1 or not np.all(np.isfinite(samples)):
        raise ValueError('Expected finite samples x channels audio')
    if not isinstance(sr, (int,np.integer)) or sr <= 0:
        raise ValueError('Positive integer sample rate required')
    frame = int(math.floor(sr*FRAME_SECONDS+.5))
    hop = int(math.floor(sr*HOP_SECONDS+.5))
    if frame < 1 or hop < 1 or len(samples) < frame:
        raise ValueError('Audio must contain at least one complete 50 ms frame')
    rows = []
    # Solo finestre complete; nessun padding. A differenza dell'onset
    # strength, la prima finestra produce gia un valore: non serve confrontarla
    # con una precedente. Si salvano RMS complessivo e RMS per canale.
    for index, start in enumerate(range(0,len(samples)-frame+1,hop)):
        channel_energy = np.mean(np.square(samples[start:start+frame]),axis=0)
        per_channel = np.sqrt(channel_energy)
        row = {'frame_index':index,'start_seconds':start/sr,'end_seconds':(start+frame)/sr,
               'time_seconds':(start+frame)/sr,'rms':float(np.sqrt(np.mean(channel_energy)))}
        row.update({f'rms_channel_{c+1}':float(v) for c,v in enumerate(per_channel)})
        rows.append(row)
    # Riassunto della curva: la media degli RMS delle finestre non coincide
    # in generale con l'RMS calcolato una volta su tutto il file.
    values=np.array([r['rms'] for r in rows])
    summary={'rms_mean':float(values.mean()),'rms_std_population':float(values.std(ddof=0)),
             'n_frames':len(rows),'duration_seconds':len(samples)/sr,
             'last_frame_end_seconds':rows[-1]['end_seconds'],
             'uncovered_tail_seconds':len(samples)/sr-rows[-1]['end_seconds']}
    return rows, summary, frame, hop


# ESTRAZIONE E SALVATAGGIO: legge il file, calcola l'RMS e scrive
# rms_frames.csv (curva), rms_summary.json (statistiche), metadata.json
# (parametri e sorgente). Non sovrascrive output gia presenti.
# L'hash SHA-256 permette di identificare il file audio analizzato.
def extract_rms(path, outdir):
    out=Path(outdir)
    if any((out/name).exists() for name in ('rms_frames.csv','rms_summary.json','metadata.json')):
        raise ValueError('RMS output exists; choose a fresh output directory')
    samples,sr,decoder=read_audio(path)
    rows,summary,frame,hop=compute_rms(samples,sr)
    metadata={'feature':'rms','protocol':'approved 50 ms / 25 ms, linear amplitude',
              'source':str(Path(path).resolve()),'source_sha256':hashlib.sha256(Path(path).read_bytes()).hexdigest(),
              'sample_rate':int(sr),'channels':samples.shape[1],
              'frame_samples':frame,'hop_samples':hop,'frame_seconds_actual':frame/sr,
              'hop_seconds_actual':hop/sr,'sample_rounding':'nearest integer, half up',
              'window':'rectangular, no taper','channel_combination':'sqrt(mean(channel mean-square))',
              'timestamps':'right edge; start and end retained','normalization':'none beyond PCM decoding to full-scale amplitude',
              'tail':'complete frames only; no padding','summary':'mean and population std of frame RMS, not whole-file RMS',
              'units':'linear digital amplitude relative to full scale; not perceptual loudness',
              'paper':'Eerola, Lartillot & Toiviainen (2009), ISMIR, Figure 3',
              'paper_url':'https://archives.ismir.net/ismir2009/paper/000121.pdf',
              'parameters_source':'MIRtoolbox 1.6.1 manual, mirrms Frame, p.81',
              'parameters_attribution':'toolbox defaults; exact settings of 2009 experiment not established',
              'PRIN_adaptations':['channel-energy averaging','right-edge timestamps','complete frames only'],
              'numpy_version':np.__version__,**decoder}
    out.mkdir(parents=True,exist_ok=True)
    with (out/'rms_frames.csv').open('w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    (out/'rms_summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
    (out/'metadata.json').write_text(json.dumps(metadata,indent=2),encoding='utf-8')
    return summary


# AVVIO DA TERMINALE: senza --live esegue l'estrazione offline;
# con --live passa alla gestione dei blocchi nella funzione seguente.
def main():
    if '--live' in sys.argv[1:]:
        sys.argv.remove('--live')
        live_main()
        return
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('input'); p.add_argument('--out',required=True)
    a=p.parse_args()
    print(json.dumps(extract_rms(a.input,a.out),indent=2))


# ACQUISIZIONE LIVE O REPLAY DA FILE
# Con --input legge un file e lo passa a blocchi a RMSStream, senza attese
# in tempo reale. Senza --input acquisisce dal dispositivo con sounddevice.
def live_main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--input', help='Optional audio file replay; omit for live device')
    p.add_argument('--device', help='sounddevice input device name or index')
    p.add_argument('--sample-rate', type=int, default=48000)
    p.add_argument('--channels', type=int, default=1)
    p.add_argument('--out', required=True)
    a = p.parse_args()
    out = Path(a.out)
    if any((out / n).exists() for n in ('rms_frames.csv', 'rms_summary.json', 'metadata.json')):
        p.error('Output exists; choose a fresh directory')
    if a.input and a.device:
        p.error('--device applies only to live capture')
    if a.input:
        samples, sr, decoder = read_audio(a.input)
        stream = RMSStream(sr, samples.shape[1])
        source_meta = {'source': str(Path(a.input).resolve()), 'mode': 'file replay; not live capture', **decoder}
    else:
        try:
            import sounddevice as sd
        except ImportError:
            p.error('Live input requires sounddevice; install requirements-live.txt')
        stream = RMSStream(a.sample_rate, a.channels)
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
        with (out / 'rms_frames.csv').open('w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=['frame_index', 'start_seconds', 'end_seconds',
                                                  'time_seconds', 'rms'] + [f'rms_channel_{i+1}' for i in range(stream.channels)])
            writer.writeheader()

            # Salva le righe nel CSV, le stampa come JSON e aggiorna
            # il conteggio dei valori emessi. flush aggiorna il file su disco.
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
                # Una coda limitata separa la ricezione dal calcolo/salvataggio.
                # Se si riempie si interrompe: la continuita dell'audio e persa.
                blocks = queue.Queue(maxsize=128)
                failure = []

                # Il sistema audio chiama questa funzione per ogni blocco.
                # Copia solo i campioni in coda e segnala errori: niente
                # calcolo RMS, scrittura su disco o stampa nella callback.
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
                    # Il ciclo principale consuma la coda e analizza i blocchi
                    # con la stessa istanza, conservando continuita tra blocchi.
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
    # Ctrl+C termina con stato stopped_by_user; gli altri errori vengono
    # registrati e rilanciati. Il finally salva comunque metadati e riassunto.
    # Eventuali blocchi ancora nella coda non vengono elaborati alla chiusura.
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
        (out / 'rms_summary.json').write_text(json.dumps(stream.summary(), indent=2), encoding='utf-8')



# Avvia l'interfaccia solo eseguendo questo file, non quando viene importato.
if __name__=='__main__': main()
