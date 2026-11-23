# Centro tonale, key clarity e persistenza: protocollo live autorizzato

Metodo: correlazione Pearson del cromagramma con 24 profili Krumhansl–Kessler,
12 maggiori e 12 minori. Fonte: Krumhansl (1990), *Cognitive Foundations of
Musical Pitch*, Oxford UP; [MIRtoolbox 1.7, mirkeystrength/mirkey, pp.151–155](https://www.jyu.fi/hytk/fi/laitokset/mutku/en/research/materials/mirtoolbox/manual1-7.pdf).
Il manuale definisce key clarity come forza della tonalità migliore.
[Eerola, Lartillot & Toiviainen (2009), §4.1.2](https://archives.ismir.net/ismir2009/paper/000121.pdf)
include key clarity fra le feature armoniche nel modello di emozioni.
Non è una stima diretta della valenza né una probabilità calibrata.

## Definizioni

| Output | Definizione |
|---|---|
| tonal_center | Tonica del candidato con correlazione più alta, nome C-first |
| key_mode | Modo major/minor del candidato vincente |
| key_clarity | Correlazione Pearson del candidato vincente, senza riscalamento |
| tonal_center_persistence | Frazione delle stime valide in (t−8 s,t] con la stessa tonica della stima corrente |
| n_valid_estimates | Numero di stime con centro non mancante nel contesto di persistenza |
| n_estimates_in_history | Numero totale di stime nel contesto, inclusi missing |
| persistence_history_complete | Sono trascorsi almeno 8 s dalla prima stima |

La tonica è una stima da profili maggiore/minore, non il fondamentale del segnale
né una tonalità certa. Clarity indica aderenza al profilo, non stabilità.
Persistenza è un descrittore PRIN, non una metrica bibliografica validata.
Ignora cambi di modo sulla stessa tonica. Una transizione da C a G può ridurre
la persistenza pur lasciando clarity alta. Una sequenza ambigua può essere
persistente e avere clarity bassa. Non si applica una soglia arbitraria di clarity.

## Frontend e streaming

Si riutilizza il frontend di [majorness_protocol.md](majorness_protocol.md):
ultimi 4 s, update ogni 500 ms, Hann periodica 100 ms / hop 50 ms;
potenza STFT mediata sui canali, DC escluso, interpolazione lineare in coordinate
di semitono e collasso in 12 classi, A4=440 fisso, somma dei frame del contesto.
Le finestre e il frontend sono adattamenti PRIN, non replica di MIRtoolbox.
La piccola modifica al modulo majorness introduce solo un hook di riuso:
definizione, parametri e output di majorness restano identici.

Silenzio e chroma uniforme: centro/mode/clarity missing. Regola numerica uniforme
condivisa con majorness: norma del chroma normalizzato e centrato <=1e-12.
Pareggio fra candidati entro 1e-12: clarity conservata, centro e modo missing,
stato ambiguous_key, senza scegliere una tonica arbitraria.

La persistenza include la stima corrente; esclude missing dal denominatore.
Se il centro attuale è missing, persistenza missing. Si conserva un contesto
parziale all'avvio, dichiarando coverage con conteggi e history_complete: il
primo valore 1 non dimostra stabilità su 8 s. Prime stime a t=4 s;
history_complete da t=12 s. Stime ogni 500 ms: al massimo 16 nel contesto di 8 s.
La storia viene eliminata anche durante sequenze silenziose. Finestre audio
sovrapposte correlano le stime e smussano i cambi.

Calcolo causale, timestamp al bordo destro rispetto all'inizio del flusso;
nessun padding futuro. Acquisizione sounddevice e coda limitata, come majorness:
errori/overflow interrompono il flusso. Nessun audio registrato. La latenza
hardware non è ancora misurata. Assunzione di repertorio tonale occidentale;
accordatura, registro, armonici, mix e banda influenzano il risultato.

## Input, formati e output

Audio mono/stereo/multicanale anche polifonico. MIDI/MusicXML: stessi profili
applicabili a istogrammi pitch-class di note pesate per durata, ma frontend
simbolico non implementato qui; non è equivalente al cromagramma acustico.
Nuovo file key_clarity.py; dipendenze live in requirements-live.txt.

```console
python -m prin_features.key_clarity --out output/key_live
python -m prin_features.key_clarity --device 1 --channels 2 --out output/key_stereo
python -m prin_features.key_clarity --input brano.wav --out output/key_replay
```

JSON progressivo su stdout, key_clarity_frames.csv, metadata.json con parametri,
profili, dispositivo e stato finale. Missing null in JSON/celle vuote nel CSV.
Nessuna sovrascrittura. Replay elabora un file a blocchi, non in tempo reale.
API KeyClarityStream(sr,channels).push(samples × channels).

Verifica: 24 profili noti, chiarezza, silenzio/uniformità, cambio di centro,
missing e confine di 8 s, warmup e identità con blocchi diversi, CLI replay.
Test preesistenti majorness rieseguiti. Acquisizione hardware e accuratezza
su audio musicale annotato restano da validare.
