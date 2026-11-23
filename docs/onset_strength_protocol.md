# Onset strength: procedura autorizzata

Comando: `python -m prin_features.onset_strength brano.wav --out output/onset_brano`.

Riferimento: Daniel P. W. Ellis (2007), *Beat Tracking by Dynamic Programming*,
Journal of New Music Research 36(1), 51–60, DOI 10.1080/09298210701653344,
[§3.1 del manoscritto dell'autore](https://www.ee.columbia.edu/~dpwe/pubs/Ellis07-beattrack.pdf).
Il riferimento riguarda il metodo di analisi degli attacchi per beat tracking;
non dimostra direttamente una relazione con arousal o valenza.

## Definizione e parametri

Per ciascun canale, ricampionamento anti-alias a 8000 Hz; STFT di magnitudine
con frame di 256 campioni (32 ms), passo 32 campioni (4 ms), 40 bande Mel.
Conversione in dB; differenza rispetto al frame precedente; rettificazione
positiva; somma sulle bande. Questi passaggi e parametri provengono dal §3.1.

`onset_strength_raw(t) = mean_canali(sum_bande(max(0, L(t)-L(t-1))))`.

Scelte implementative PRIN, non attribuite al paper: Hann periodica, FFT senza
normalizzazione, triangoli Mel HTK a picco unitario da 0 a 4000 Hz; dB calcolati
come `20*log10(max(magnitudine_Mel, 1e-10))`, riferimento fisso 1. Resampling
con `scipy.signal.resample_poly`, filtro Kaiser beta 5 e padding costante.
Le curve dei canali sono mediate dopo il calcolo, evitando cancellazioni di fase.

Si omettono high-pass, smoothing e normalizzazione dell'inviluppo per il
beat tracker di Ellis: questa è una variante PRIN, non una replica completa.
Nessuna normalizzazione per brano o peak picking. La misura descrive variazioni
spettrali, non intensità fisica, loudness o velocity. Il logaritmo rende la curva
in gran parte invariante a un guadagno costante sopra il floor; non va interpretata
come scala assoluta comparabile di intensità degli attacchi. Il ricampionamento
esclude contenuto sopra 4 kHz.

## Input, output e disponibilità

Input audio mono/stereo/multicanale finito, almeno due frame completi. NumPy
obbligatorio; SciPy per input diversi da 8 kHz; soundfile opzionale per formati
supportati dalla sua libreria. Senza soundfile: WAV PCM intero 8/16/24/32 bit.
MIDI e MusicXML richiedono rendering audio: velocity e dinamiche simboliche
non sono sostituti equivalenti. Non si stimano onset per singola parte.

CSV con curva media e curve per canale, tempi iniziali/finali e timestamp sul
bordo destro. Il primo frame non ha predecessore e viene omesso, senza inventare
un attacco iniziale. Solo frame completi, senza padding STFT; la coda non coperta
è registrata. Riassunti: media e deviazione standard della popolazione sui frame
validi, inclusi quelli silenziosi. JSON dei metadati: parametri, adattamenti,
versioni, decoder e hash della sorgente. Output esistenti non sovrascritti.

Test: silenzio, attacco noto, tono stazionario, canali in opposizione di fase,
canale silenzioso, timestamp, export WAV e protezione dalla sovrascrittura.
Il resampling da frequenze diverse da 8 kHz richiede SciPy e non è ancora
verificato nel runtime locale; non sono disponibili registrazioni reali annotate.

## Adattamento live autorizzato

Metodo di analisi invariato: 8 kHz, Hann 256 campioni (32 ms), hop 32 (4 ms),
40 bande Mel HTK, differenze positive di magnitudini Mel in dB, media delle curve
dei canali. OnsetStrengthStream(sr,channels).push(samples × channels) conserva
sia i campioni residui sia lo spettro precedente fra blocchi. Il primo spettro
non genera un attacco artificiale. Prima misura a 36 ms di audio analizzato,
oltre al ritardo di ricampionamento, hardware e calcolo. Nessun campione futuro.

Per sample rate diversi da 8 kHz, si usa un unico
[soxr.ResampleStream](https://python-soxr.readthedocs.io/en/latest/soxr.html)
per flusso, HQ/float64, resample_chunk(last=False). Nessun resampling indipendente
dei blocchi. Questo è un adattamento PRIN rispetto al scipy.resample_poly offline,
quindi non si dichiara equivalenza numerica dei frontend a sample rate diversi.
Nessuna conversione se l'ingresso è già 8 kHz. SoXR può produrre blocchi vuoti
mentre accumula dati; viene rispettato il suo stato interno.

Timestamp sul bordo destro nella griglia temporale dell'audio ricampionato,
relativo all'inizio del segnale, non al momento fisico di emissione. Il ritardo
pendente del resampler è interrogabile via resampler_delay_seconds(), registrato
nei metadati iniziali/finali e nei riassunti; non è la latenza totale né una
stima fissa del ritardo di ogni frame. Non si aggiunge quel ritardo al timestamp
del contenuto. Nessun flush terminale SoXR o padding STFT: l'output pendente
alla chiusura resta non emesso e viene dichiarato, insieme alla coda non coperta.

```console
python -m prin_features.onset_strength --live --out output/onset_strength_live
python -m prin_features.onset_strength --live --device 1 --channels 2 --out output/onset_strength_stereo
python -m prin_features.onset_strength --live --input brano.wav --out output/onset_strength_replay
```

Ingresso sounddevice, sample rate nativo dispositivo (default 48000 configurabile).
Callback copia in coda limitata a 128 blocchi, consumatore calcola/scrive;
overflow/errore interrompe il flusso con stato failed. Ctrl+C chiude i file.
Non si salva l'audio. Replay elabora a blocchi senza attendere tempo reale.
Dipendenze live condivise in requirements-live.txt; SoXR necessario solo se
sample rate diverso da 8 kHz. Nessun nuovo file di dipendenze per questa feature.

JSON progressivo e onset_strength_frames.csv con curva media e per canale;
metadata.json con parametri/versioni, dispositivo e stato finale;
onset_strength_summary.json alla chiusura, media/std di popolazione via Welford,
durata dei campioni processati, campioni analizzati e coda non coperta. Nessun
riassunto prima di due frame validi: valori null. Nessuna sovrascrittura.
Stato API warming_up prima della prima misura, ready successivamente.
La durata riassunta non include eventuali blocchi rimasti nella coda di acquisizione.

Per eseguire solo onset strength da un ingresso audio:
`python -m prin_features.onset_strength --live --out output/onset_strength_live`.
Le misure audio/MIDI/MusicXML restano distinte come descritto sopra.

Verifica locale: identità con offline a 8 kHz, blocchi irregolari, memoria limitata,
stato precedente continuo, warmup, silenzio, input invalidi, CLI autonomo replay,
riassunti e no overwrite. Il test reale del ricampionatore è saltato se manca
SoXR, come in questo runtime. Acquisizione hardware e resampling live da altri
sample rate non ancora verificati; richiedono SoXR/sounddevice installati.
