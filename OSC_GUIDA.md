# Feature PRIN via OSC

Il runner acquisisce audio o riproduce un WAV e invia un bundle OSC 1.0 via UDP ogni 100 ms per impostazione predefinita.
L'invio usa un timer separato dall'analisi e dalla scrittura dei file. Non richiede
nuove librerie Python: il trasporto usa solo la libreria standard.

Il runner ora riutilizza i calcoli tonali identici tra finestre sovrapposte
e tra majorness/key clarity. Risultati e timestamp sono stati confrontati
con l'implementazione originale: uguaglianza esatta nei test a 44100 e 1001 Hz.
latest.json e stream.jsonl sono disattivati per default; si possono riattivare
con --write-latest e --write-stream per diagnosi. I CSV vengono scaricati su
disco ogni 250 ms (regolabile con --flush-ms), indipendentemente dall'OSC.
La console leggibile aggiorna ogni circa 200 ms; la cadenza OSC è impostata con --publish-ms.

## Calcolo indipendente e porta OSC

Il calcolo ora usa quattro worker indipendenti: RMS; spettro (centroide,
spread); onset/attack rate; tonalita' (majorness e key clarity).
Ogni gruppo riceve gli stessi blocchi audio e pubblica i risultati appena
disponibili. Il ricevitore non aspetta una riga di tutti i gruppi.
RMS ha un worker dedicato e non aspetta il completamento della tonalita'.
I worker attuali sono thread: CPU, scheduler Windows e I/O possono ancora
causare jitter; l'indipendenza elimina la barriera software fra feature.

Una porta UDP 9000 e' sufficiente: Unreal separa i dati per indirizzo OSC,
ad esempio /prin/rms/rms e /prin/key_clarity/key_clarity. Il bundle contiene
gli ultimi valori disponibili, ciascuno con il proprio tempo e la propria
eta'. Essere nello stesso bundle non significa essere misurati nello stesso
istante. updated=0 segnala una riga gia' inviata.
Unreal puo' applicare smoothing e mapping separatamente a ciascuna feature,
usando time_seconds, age_ms, valid e updated, senza una griglia comune.

metadata.json registra workers, max_analysis_lag_ms_by_group e max_dispatch_ms.
Il ritardo massimo globale non ferma piu' tutti i gruppi alla soglia di 1 s:
si misurano i ritardi di ciascun gruppo; le code restano limitate a 128 blocchi
e un overflow interrompe esplicitamente la sessione per perdita di continuita'.

D-REX ora e' integrato come processo live Python separato: variante Gaussian
D=1, memoria persistente, bin causali da 100 ms e stesso riferimento audio.
Non elabora copie ripetute della stessa osservazione quando OSC ripete lo
stato. Le frequenze del modello e dell'OSC sono indipendenti. Namespace
/prin/drex/rms/..., /prin/drex/centroid/... e /prin/drex/onset_strength/...
sulla medesima porta. Dettagli, comandi e verifica in DREX_GUIDA.md.

## Prova a 50 ms

Dal terminale nella cartella `live`:

```powershell
python run_wav_live.py --input "percorso/brano.wav" --publish-ms 50 --osc-host 127.0.0.1 --osc-port 9000 --out "output\audio01_osc50_01"
```

Per 100 ms cambiare `--publish-ms 100` e scegliere una cartella output nuova.
Il runner riproduce l'audio: non aprire un altro player. `Ctrl+C` interrompe.
`--quiet` spegne solo la stampa; OSC e file continuano.
`--no-osc` disabilita esplicitamente OSC.

## Vedere i messaggi senza Unreal

Aprire prima un altro terminale nella stessa cartella:

```powershell
python osc_monitor.py --port 9000
```

Poi lanciare il runner nell'altro terminale. Il monitor mostra sequenza, tempo
audio, intervallo fra pacchetti ricevuti, RMS, validita' ed eta' del dato.
Fermare il monitor prima di usare la stessa porta in Unreal/TouchDesigner.
Il mittente invia anche se nessuno ascolta: i conteggi di invio non provano
la ricezione. Usare il monitor o il motore visuale per verificarla.

## Ricevitore nel motore visuale

Unreal: abilitare il plugin OSC, creare e conservare un OSC Server in ascolto
su 127.0.0.1:9000. Collegare l'evento di ricezione bundle, estrarre i messaggi
con Get Messages From Bundle e leggere indirizzo e argomento di indice 0.
Usare il getter Float, Integer o String in base al tipo riportato sotto.
I messaggi /prin/event/attack hanno quattro argomenti.

TouchDesigner: OSC In CHOP per i canali numerici, porta 9000; OSC In DAT
per stringhe ed eventi con piu' argomenti. Non occorre leggere latest.json.

Su un altro PC usare --osc-host con l'IPv4 del ricevitore e configurare
ricevitore/firewall per quella rete. La prova eseguita e' su localhost.
I bundle completi sono circa 7 KB: su rete IP possono essere frammentati.

## Indirizzi

Un solo bundle contiene tutti i canali dello stato corrente.
I numeri decimali sono OSC float32, gli interi/flag OSC int32, i testi string.

| Indirizzo | Tipo | Significato |
|---|---|---|
| /prin/seq | int | Sequenza bundle, inizia da 0 a ogni avvio |
| /prin/time | float | Secondi audio al momento dell'invio, clock ADC in acquisizione, DAC in riproduzione |
| /prin/status | string | running, complete, stopped_by_user, failed |
| /prin/interval_ms | float | Cadenza richiesta |
| /prin/rms/rms | float | RMS lineare |
| /prin/centroid/spectral_centroid_hz | float | Centroide in Hz |
| /prin/spread/spectral_spread_hz | float | Spread in Hz |
| /prin/onset_strength/onset_strength_raw | float | Onset strength non normalizzata |
| /prin/attack_rate/detected_attack_rate_per_second | float | Attacchi rilevati al secondo |
| /prin/majorness/majorness | float | Differenza correlazioni maggiore/minore |
| /prin/key_clarity/key_clarity | float | Correlazione migliore |
| /prin/key_clarity/tonal_center | string | C, C#, D, ... |
| /prin/key_clarity/key_mode | string | major o minor |
| /prin/key_clarity/tonal_center_pc | int | C=0 ... B=11, assente=-1 |
| /prin/key_clarity/mode_code | int | major=1, minor=-1, assente=0 |
| /prin/event/attack | int,float,float,float | ID evento, tempo attacco, tempo conferma, strength |

Sono inviati anche tutti gli altri campi delle righe CSV, sotto
`/prin/NOME_FEATURE/NOME_CAMPO`, inclusi canali separati, intervalli temporali,
persistenza tonale, stati, conteggi e tempi di conferma.

Ogni feature aggiunge:

- `/prin/NOME_FEATURE/valid`: 1 quando la stima e' valida, 0 altrimenti;
- `/prin/NOME_FEATURE/updated`: 1 se la riga e' nuova rispetto all'invio precedente;
- `/prin/NOME_FEATURE/age_ms`: eta' del contenuto rispetto all'audio corrente;
  -1 se non esiste ancora una riga;
- `/prin/NOME_FEATURE/NOME_CAMPO_valid`: validita' del singolo campo.

Un numero assente viene inviato come zero con flag di campo valido=0;
un testo assente come stringa vuota con flag=0. Non interpretare quello zero
come misura valida. Il ricevitore deve usare i flag anche dopo il warmup,
per esempio quando entra un silenzio. Nessun NaN viene inviato.

50 ms significa 20 invii al secondo, 100 ms significa 10. Le feature lente
conservano la cadenza scientifica: tonalita' ogni 500 ms dopo 4 s iniziali,
attack rate ogni 1 s dopo circa 2 s. Gli invii intermedi ripetono lo stato
con updated=0 e age_ms crescente. Non sono nuove misure.

Per detected_attacks si invia sia l'ultimo evento come stato, sia ciascun
nuovo attacco su /prin/event/attack. Due attacchi nello stesso intervallo
di invio producono due messaggi evento; gli eventi non vengono ripetuti.

In metadata.json, `osc` contiene conteggio bundle/eventi, intervalli effettivi
di invio, tick saltati ed eventuali errori. UDP non garantisce consegna:
il ricevitore puo' rilevare perdite tramite seq e ID evento. Per scartare
dati vecchi usare il tempo audio e age_ms; per rilevare un arresto usare
un timeout sulla ricezione, anche se l'ultimo pacchetto di stato va perso.

La cadenza e' un obiettivo software, non una garanzia di tempo reale rigido.
Il clock della scheda non misura la latenza acustica di casse o cuffie.

Riferimenti: https://opensoundcontrol.stanford.edu/spec-1_0.html
https://dev.epicgames.com/documentation/en-us/unreal-engine/osc-plugin-overview-for-unreal-engine
https://docs.derivative.ca/OSC
