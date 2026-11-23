# Majorness live: protocollo autorizzato

## Feature e fonti

Differenza fra la migliore correlazione con un profilo maggiore e la migliore
correlazione con un profilo minore, considerando tutte le 12 toniche:
`majorness = max_major(Pearson(chroma, profile)) - max_minor(Pearson(chroma, profile))`.
Valori positivi indicano prevalenza maggiore, negativi minore; zero è un pareggio,
non assenza di tonalità. Non è valenza né probabilità calibrata di modo.
Si conserva la differenza grezza di correlazioni, senza clipping o riscalamento;
il limite matematico generale è [-2,2].

Selezione e principio: Eerola, Lartillot & Toiviainen (2009), *Prediction of
Multidimensional Emotional Ratings in Music from Audio Using Multivariate
Regression Models*, ISMIR, pp.621–626,
[§4.1.2](https://archives.ismir.net/ismir2009/paper/000121.pdf): confronto del
miglior punteggio maggiore e minore. [MIRtoolbox 1.7, pp.151–157](https://www.jyu.fi/hytk/fi/laitokset/mutku/en/research/materials/mirtoolbox/manual1-7.pdf)
documenta correlazioni con profili tonali e strategia mirmode Best. Non si dichiara
una replica numerica di MIRtoolbox; il frontend audio e il contesto sono PRIN.

Motivazione percettiva: Eerola, Friberg & Bresin (2013), *Emotional expression
in music: contribution, linearity, and additivity of primary musical cues*,
Frontiers in Psychology 4:487,
[DOI 10.3389/fpsyg.2013.00487](https://www.frontiersin.org/journals/psychology/articles/10.3389/fpsyg.2013.00487/full).
Lo studio manipola il modo fra gli indizi di espressione emotiva; non valida
questa specifica estrazione live come predittore autonomo di valenza.

Profili: Krumhansl (1990), *Cognitive Foundations of Musical Pitch*, Oxford
University Press; profili Krumhansl–Kessler. Valori C-first (C,C#,D,D#,E,F,F#,G,G#,A,A#,B):

- Maggiore: 6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88.
- Minore: 6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17.

## Procedura live e adattamenti PRIN

Ultimi 4 secondi di audio, aggiornamento ogni 500 ms. Primo valore a 4 s;
prima lo stato API è warming_up e non si emette una stima. Nessun audio futuro.
Nel contesto si usano frame Hann periodici di 100 ms, hop 50 ms, senza padding.
Durate STFT e aggiornamento arrotondati al campione più vicino, mezzo verso
l'alto. Tutti questi parametri temporali sono PRIN, non parametri del paper;
MIRtoolbox mirmode Frame ha altri default (1 s / 0,5 s).

Frontend NumPy: rFFT di potenza, media delle potenze dei canali per evitare
cancellazione di fase. Ogni bin positivo viene mappato su pitch continuo
`69+12*log2(f/440)`, con interpolazione lineare fra i due semitoni adiacenti,
poi collassato in 12 classi. DC escluso. Si sommano i cromagrammi dei frame
del contesto, senza normalizzazione individuale: i frame più energetici pesano
di più. Nessun octave weighting, filtro, source separation, resampling o tuning
automatico; A4=440 fisso. Questa è un'implementazione PRIN esplicita di cromagramma
STFT, non librosa.chroma_stft né il frontend MIRtoolbox.

Correlazione Pearson fra il vettore aggregato e ciascuna rotazione dei profili.
Silenzio (somma chroma zero): missing/silent. Cromagramma uniforme: missing/
uniform_chroma; criterio numerico L2 del vettore normalizzato e centrato <=1e-12.
Non si impone una soglia arbitraria di confidenza tonale. Piccole differenze possono
essere ambigue anche quando lo stato è valid. Rumore non nullo può dare un valore.

Timestamp sul bordo destro del contesto, relativo all'inizio del flusso processato.
La latenza include acquisizione, accodamento e calcolo; cambi di modo sono smussati
dal contesto di 4 s. Dipendenza da registro, armonici, accordatura, banda e mix;
100 ms risolve male semitoni nei registri molto gravi. Interpretazione maggiore/
minore adatta soprattutto a repertorio tonale occidentale; non generalizzarla
automaticamente a musica atonale o altri sistemi modali.

## Input, disponibilità e uso

Audio in ingresso mono/stereo/multicanale, anche polifonico; sample rate nativo
(default 48000 Hz, configurabile, almeno 1000 Hz). Modulo indipendente, senza
modificare gli estrattori precedenti. In MIDI/MusicXML si possono applicare gli
stessi profili a istogrammi di note pesati per durata, ma quel frontend non è
implementato qui e non è numericamente equivalente al cromagramma audio.

```console
python -m pip install -r requirements-live.txt
python -m prin_features.majorness --out output/majorness_live
python -m prin_features.majorness --device 1 --channels 2 --out output/majorness_stereo
python -m prin_features.majorness --input brano.wav --out output/majorness_replay
```

Ingresso sounddevice, acquisizione fuori dal calcolo: callback copia in coda
limitata a 128 blocchi; consumatore calcola e scrive. Errori acquisizione o overflow
interrompono il flusso, registrando failed. Ctrl+C chiude i file. Nessuna registrazione
audio salvata. Replay da file è elaborazione a blocchi, senza attese artificiali.

Output: JSON progressivo su stdout, majorness_frames.csv e metadata.json con
parametri, profili, dispositivo/versioni, latenza del dispositivo e stato finale.
Missing null in JSON, celle vuote nel CSV; nessuna sovrascrittura. API:
MajornessStream(sr,channels).push(blocco campioni × canali), proprietà state.
Non è inclusa una visualizzazione grafica.

## Verifica

Test: segno sui profili maggiore/minore noti, invarianza a trasposizione e scala,
silenzio/uniformità, warmup, assenza di campioni futuri, identità con blocchi
diversi, stereo in opposizione di fase, memoria limitata e CLI replay WAV.
Questi test verificano implementazione e streaming, non accuratezza del modo
su musica reale. Acquisizione hardware e latenza non ancora misurate nel runtime
locale, che non dispone di sounddevice. Occorre validazione su audio annotato.
