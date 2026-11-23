# Aggiornamento: motore condiviso live e WAV

D-REX, worker indipendenti, cache tonale, publisher e OSC sono ora comuni a run_live.py e run_wav_live.py tramite live_runner.py. Per l'avvio da microfono/interfaccia vedere LIVE_DREX_GUIDA.md. Le istruzioni WAV e il metodo D-REX descritti sotto restano applicabili.

# D-REX live Python -> OSC -> Unreal / TouchDesigner

D-REX e' ora integrato nel runner `run_wav_live.py` e attivo per default.
Usa un processo Python separato; MATLAB non viene avviato e non e' richiesto.
Il modello viene aggiornato incrementalmente, senza ricalcolare il brano
e senza resettarlo a ogni invio OSC.

## Avvio

Nel terminale PowerShell della cartella `live`:

```powershell
python run_wav_live.py --input "percorso/brano.wav" --publish-ms 50 --drex-ms 100 --osc-port 9000 --out "output\audio01_drex_01"
```

Usare una cartella output nuova a ogni prova. Il runner riproduce il WAV;
non aprire un player separato. Per vedere i pacchetti senza un motore visuale,
in un altro terminale avviare prima `python osc_monitor.py --port 9000`.
Chiudere il monitor prima di assegnare quella porta a Unreal o TouchDesigner.

Il monitor e il terminale del runner mostrano anche `drex_rms`, inizialmente
warming_up / constant_calibration e poi il surprisal quando e' disponibile.

## Destinazione OSC

Il medesimo mittente OSC invia feature rapide e risultati D-REX su
127.0.0.1:9000. Ogni stream D-REX ha un namespace proprio:

```
/prin/drex/rms/...
/prin/drex/centroid/...
/prin/drex/onset_strength/...
```

Per ciascuno vengono inviati:

| Suffisso | Significato |
|---|---|
| surprisal_bits | Surprisal dell'osservazione corrente |
| belief_dynamics_js_bits | Cambiamento delle credenze sui contesti secondo il postprocessing originale |
| uncertainty_iqr | Ampiezza 25%-75% della distribuzione predittiva, in unita' standardizzate |
| prediction_q25, prediction_median, prediction_q75 | Quantili predittivi prima dell'osservazione, in unita' dell'input |
| time_seconds | Bordo destro del bin audio descritto |
| confirmation_time_seconds | Watermark audio che ha permesso di chiudere il bin |
| age_ms | Eta' del bin rispetto all'audio corrente al momento dell'invio |
| raw_value, model_value | Osservazione in unita' originali e standardizzata |
| valid | 1 solo con una stima pronta e valida |
| updated | 1 se e' arrivata una nuova riga rispetto all'invio precedente |
| state | warming_up, constant_calibration, valid, missing_input o failed |
| segment | Numero del segmento, incrementato quando dati mancanti resettano il modello |

I campi numerici sono OSC float32, indici/flag OSC int32, state una stringa.
Ogni campo ha anche il suffisso `_valid`. I numeri non disponibili vengono
inviati come zero con il relativo flag=0; non sono misure uguali a zero.

In Unreal abilitare OSC, creare il server sulla porta 9000 e instradare
i messaggi dei bundle per indirizzo. In TouchDesigner usare OSC In CHOP
per i numeri e OSC In DAT per i testi. Non si leggono file JSON per il live.
La porta resta una; i tempi, gli aggiornamenti e i mapping delle feature
sono separati. La ricezione dentro i due motori non e' stata ancora provata.

## Osservazioni e sincronizzazione

Default: tre D-REX scalari indipendenti su RMS, centroide e onset strength.
Ogni stream chiude i propri bin da 100 ms usando solo frame gia' disponibili,
senza aspettare gli altri stream. Bin (inizio,fine], assegnazione secondo
il bordo destro dei frame; media dei frame validi. RMS viene prima mediato
in ampiezza lineare e poi convertito 20 log10, con floor -120 dBFS; centroide
in Hz e onset strength nelle sue unita' raw. Non e' un modello Poisson degli
onset binari: onset_strength resta un descrittore continuo del flux.

Un bin viene chiuso all'arrivo del successivo frame che supera il suo bordo,
oppure alla fine del flusso per i bin completi. Il frame successivo NON entra
nella media precedente. La conferma e il tempo del contenuto restano distinti.
Il risultato non viene pubblicato prima del tempo di conferma audio.

--drex-ms modifica la cadenza delle osservazioni, --publish-ms quella OSC.
Con 50/100 ms ogni stima puo' essere ripetuta in piu' bundle: updated=0 e
age_ms crescente permettono di riconoscerlo. Le copie non vengono rimesse
nel modello come nuove osservazioni. Cambiare la cadenza del modello cambia
il significato temporale di hazard e memory; registrare la configurazione.

Warmup: prime 20 osservazioni valide per ogni stream (circa 2 s con bin 100 ms).
Media e deviazione standard provengono solo da queste osservazioni; non si
usano dati futuri. Il warmup non viene valutato ne' ripresentato al modello.
Se e' costante si mantiene una finestra mobile di 20 bin finche' contiene
variazione; i risultati restano invalidi fino al termine della calibrazione.
Un bin privo di valori validi resetta solo il modello di quella feature,
conservando la griglia temporale e avviando una nuova calibrazione.

I worker delle feature rapide non aspettano il processo D-REX. Errori del
modello o overflow della sua coda invalidano solo D-REX e sono segnalati.
Gli ultimi valori vengono marcati failed invece di rimanere apparentemente
validi. La chiusura attende al massimo pochi secondi per i risultati residui.
Ctrl+C e' gestito dal processo principale: il processo D-REX ignora il segnale
console diretto e attende il messaggio ordinato di chiusura del padre.

## Modello implementato e limiti scientifici

Porting Python della variante Gaussian D=1 del modello originale JHU-LCAP
D-REX (header v3). Non e' un altro algoritmo chiamato D-REX. Sono riprodotte
densita' predittiva Student-t, aggiornamento delle statistiche, pesi dei
contesti, memoria finita con accorpamento al bordo e belief dynamics.
Non sono incluse in questa versione GMM, Poisson, lognormal, D>1 o maxhyp.

Default: hazard .01 per osservazione, memory 200, obsnz .1, predscale .001.
Il prior Gaussian D=1 segue estimate_suffstat originale: n=1 e scatter pari
alla varianza di calibrazione standardizzata, NON n=20. Questo produce
componenti Student-t con code pesanti: media e varianza della miscela possono
non esistere. Per questo uncertainty_iqr usa quantili della vera distribuzione
predittiva, invece di una deviazione standard impropria o dell'entropia dei
contesti. I quantili sono calcolati numericamente dalla CDF della miscela.
La distribuzione Gaussian del modello ha supporto non limitato: i quantili
predittivi possono oltrepassare i limiti fisici o il floor dell'osservazione.
Nella sessione audio01_drex_01 il q25 di onset strength e' negativo in 30 casi
(minimo -13.47). Le osservazioni onset restano nonnegative: i quantili non
vanno interpretati come osservazioni. Per imporre un supporto diverso serve
una scelta esplicita di distribuzione/trasformazione, non un clipping nascosto.

predscale scala la densita' usata per il surprisal; i bit assoluti non sono
direttamente confrontabili tra feature o configurazioni. Uncertainty IQR
e' una scelta esplicita di misura della dispersione predittiva, non un output
denominato uncertainty del repository originale. Nessun mapping affettivo.

Configurazione, PID del processo, conteggi, tempi massimi di step e stato
finale sono in metadata.json -> drex. I CSV drex_rms.csv, drex_centroid.csv,
drex_onset_strength.csv si aggiornano durante la sessione come gli altri.

Opzioni: --drex-features rms centroid onset_strength, --drex-warmup 20,
--drex-memory 200, --drex-hazard .01, --drex-noise .1,
--drex-predscale .001. --no-drex disabilita il modello.
Dipendenze: NumPy e SciPy, gia' presenti nel Python 3.13 verificato.

## Verifica eseguita senza audio e senza MATLAB

20 test passati: densita' e quantili analitici al primo step; confronto con
un riferimento scalare indipendente delle equazioni originali, anche oltre
il limite di memoria; warmup e gap; causalita' dei bin; processo separato;
conteggi e tempi dei risultati; ricezione/decodifica degli indirizzi OSC;
intero runner con dispositivo audio simulato fino ai CSV D-REX.
Verificato anche SIGINT sollevato dentro un processo figlio isolato: il
modello prosegue e chiude senza un falso KeyboardInterrupt nel risultato.
Inclusi i test precedenti delle feature e dell'indipendenza di RMS.
Non e' stato eseguito un confronto numerico contro MATLAB, ne' una prova
percettiva o una riproduzione audio reale della nuova integrazione.

Fonti primarie lette il 14 novembre 2026:
https://github.com/JHU-LCAP/DREX-model
https://raw.githubusercontent.com/JHU-LCAP/DREX-model/master/run_DREX_model.m
https://raw.githubusercontent.com/JHU-LCAP/DREX-model/master/estimate_suffstat.m
https://raw.githubusercontent.com/JHU-LCAP/DREX-model/master/post_DREX_beliefdynamics.m
https://raw.githubusercontent.com/JHU-LCAP/DREX-model/master/post_DREX_prediction.m

