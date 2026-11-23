# D-REX nel motore live/WAV condiviso

`run_live.py` e `run_wav_live.py` usano entrambi `live_runner.py`.
RMS, spettro, onset e tonalita lavorano in gruppi di worker indipendenti,
con cache dei frame tonali. D-REX usa un processo Python separato e un
relay asincrono per ricevere una copia delle feature.

## Ordine delle operazioni

1. La callback riceve o riproduce l'audio e accoda i blocchi.
2. Il motore distribuisce i blocchi agli stessi worker in entrambe le modalita.
3. Le righe pronte entrano nel publisher, senza attendere gli altri gruppi.
4. Una copia degli input selezionati va nella coda del relay, senza attese.
5. Il relay aggrega i bin e alimenta D-REX. Il motore raccoglie separatamente
   i risultati disponibili e li invia allo stesso publisher.

Il modello non introduce un'attesa delle feature. Copia, accodamento,
pubblicazione e condivisione delle risorse hanno comunque un costo operativo.
L'impatto sulle latenze reali richiede misure con l'interfaccia audio.

Un overflow del relay o un errore del modello disabilita soltanto D-REX,
con segnalazione e metadati. Un problema di continuita audio o dei worker
fa invece fallire il run. La chiusura arresta prima il dispositivo, poi
attende per un tempo limitato worker e modello. I frame finali incompleti
non vengono completati con zeri.

## Avvio

```powershell
python run_live.py --device 1 --channels 2 --publish-ms 100 --out output/live_01
python run_wav_live.py --input "percorso/brano.wav" --publish-ms 100 --out output/wav_01
```

Sostituire dispositivo e percorso. Usare una nuova cartella output a ogni run.
Il default include D-REX su RMS, centroide e onset strength selezionate.
Bin da 100 ms, calibrazione iniziale di 20 bin validi, prolungata se costanti.
`--drex-features` limita gli input tra quelli selezionati con `--features`.
Se nessun input selezionato e adatto al modello, registra `no_selected_inputs`.

Opzioni: `--no-drex`, `--drex-ms`, `--drex-warmup`, `--drex-memory`,
`--drex-hazard`, `--drex-noise`, `--drex-predscale`.
L'avvio del processo avviene prima dell'apertura dell'audio; se fallisce,
le feature continuano con D-REX disabilitato e il problema segnalato.

## Output comuni

- Tutte le righe rilasciate nei CSV delle feature e nei CSV `drex_*`.
- `metadata.json`: configurazione, stato, worker, code, conteggi e tempi.
- OSC UDP su `127.0.0.1:9000`, ogni 100 ms per default.
- `--json`: snapshot sul terminale. `--quiet`: nessuna stampa dei valori.
- `--write-latest` e `--write-stream`: JSON opzionali, spenti di default.
- `--publish-ms` regola il timer OSC; `--flush-ms` regola il flush dei CSV.

Indirizzi D-REX: `/prin/drex/<feature>/<campo>`.
Le feature usano `/prin/<feature>/<campo>`.
Gli eventi confermati usano anche `/prin/event/attack`.
I flag `_valid`, `updated` e `age_ms` distinguono mancanti e valori ripetuti.

Il clock live segue `inputBufferAdcTime`, quello WAV `outputBufferDacTime`.
Entrambi mantengono distinti tempo del contenuto, conferma e pubblicazione.
Il live senza durata prestabilita indica `duration_seconds: null` negli snapshot.

## Verifiche

Stesso segnale in ingresso simulato e riproduzione WAV: righe numeriche,
conteggi e schemi CSV uguali, esclusi i tempi di consegna che dipendono
dall'esecuzione. Processo D-REX reale in entrambe le modalita.
RMS continua durante un blocco artificiale del worker tonale o di D-REX.
Verificati anche stop con Ctrl+C, errore di clock ADC, publisher, cache e
worker. Non e stata aperta un'interfaccia audio fisica durante queste prove.
