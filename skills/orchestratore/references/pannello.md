# Pannello: istruzioni per gli agenti

Per l'agente-rapporto e ogni agente operativo. Nel progetto questo file è copiato in `pannello/istruzioni.md`. L'orchestratore non lo apre: ne passa il percorso nel brief dell'agente-rapporto. Agli operativi le righe di consegna arrivano già nel brief, che indica questo file per il dettaglio. La sezione «Scheda video» la legge solo l'operativo il cui brief la indica.

Tutti i comandi si lanciano dalla cartella del progetto con `python pannello/pannello.py <comando>` (se `python` non esiste: `py -3` su Windows, `python3` su macOS e Linux). L'elenco completo, con le opzioni di ogni comando, lo dà `python pannello/pannello.py --help` e `python pannello/pannello.py <comando> --help`.

## Com'è fatto

- `pannello/pannello.db`: il database SQLite. Resta nella cartella per tutte le sessioni. È l'unica fonte.
- `pannello/pannello.py`: lo script (database, pagina, comandi). Solo libreria standard di Python.
- `pannello/pannello.html`: la pagina locale. La serve lo script su `http://127.0.0.1:<porta>/` e si aggiorna da sola ogni 2 secondi.
- `pannello/server.log`: registro della pagina locale, da guardare se non parte.

Tabelle:

| Tabella | Cosa contiene |
|---|---|
| quella con il nome della cartella del progetto (spazi e simboli diventano `_`) | Una riga per compito dato a un agente: agente, modello, effort, compito sintetico e intero, output sintetico e intero, punti chiave, tappeto, inizio, consegna, fine, tempo di lavoro, token in entrata e in uscita, token cache letti e scritti, riletture della cache, token calcolati, costo, stato, compito che continua (`segue_id`), lavoro da fare per cui lavora (`da_fare_id`). |
| `da_fare` | Una riga per lavoro da fare (una cosa che l'utente ha rimandato): titolo, cosa resta da fare (`resta`), stato, nascita (`creato`, `sessione_id`, `messaggio_id`, `compito_id`), ultimo rinvio (`rimandato`, la nascita compresa) e rinvii dopo la nascita (`volte_rimandato`), richiesta di ripresa dalla pagina (`ripresa_chiesta`, `ripresa_letta`), sessione in cui è in lavorazione (`sessione_lavoro`), `fine`. |
| `da_fare_storia` | La storia di ogni lavoro, che non si cancella: una voce per `nato`, `ripreso`, `lavoro` (una consegna di un compito legato), `rimandato`, `nota` (dell'utente), `fatto`, `legato` (un compito legato a un lavoro in sospeso ha chiuso i messaggi aperti del lavoro), con data, sessione, testo, compito, agente, messaggio, `origine` (`pagina`, `remoto`, `chat`, `agente`, `orchestratore`), `letto` (0 per ciò che l'utente ha scritto nella pagina, finché `novita` non lo stampa) e `chiusi` (i numeri dei messaggi che la voce ha chiuso con la risposta automatica del rinvio, separati da virgola; il testo della voce li ricorda con la prima riga). La storia si legge in ordine di data. |
| `regole` | Una riga per regola dell'utente: `testo` (una frase, al massimo 500 caratteri), `stato`, `origine` (`pagina`, `remoto`, `chat`, `orchestratore`), `perche` (da cosa l'orchestratore l'ha capita), sessione, compito, e per una proposta il messaggio che la propone con le sue opzioni «Sì» e «No» (`messaggio_id`, `opzione_si`, `opzione_no`). `novita` dice cosa ha fatto l'utente per ultimo e `letto` è 0 finché il comando `novita` non lo stampa. |
| `sessioni` | Una riga per sessione: nome, chi l'ha dato (`nome_origine`: `claude` è il titolo della sessione di Claude, che lo script legge dalla trascrizione e segue finché nessuno cambia il nome a mano; `orchestratore` con `nome-sessione`; `utente` dalla pagina o con `nome-sessione --dall-utente`, e non si sovrascrive; `prima` per i nomi dei database di prima, che restano), `titolo_claude`, identificativo e trascrizione della sessione di Claude, inizio, fine, consumi della chat principale (l'orchestratore). Senza nome è «Sessione n». |
| `rapporti_sessione` | Il rapporto sulle sessioni passate, legato alla sessione in cui è stato scritto. |
| `messaggi`, `opzioni`, `risposte` | I messaggi dell'orchestratore, le scelte che propone, le risposte dell'utente. `messaggi.ripropone_id` è la domanda vecchia che il messaggio ripropone (`messaggio --ripropone n`). Una risposta conta nella sessione in cui è stata data, anche se il messaggio è di una sessione prima. `risposte.origine` dice da dove arriva: `pagina`, `remoto`, `chat`; `rinvio` non è dell'utente, è la chiusura automatica «Lo facciamo dopo (rinvio del lavoro n)» di un messaggio di un lavoro che torna in sospeso. |
| `feedback` | I giudizi dell'utente, legati al compito dell'agente che ha fatto il lavoro. |
| `file` | I file generati, legati al compito. |
| `note_utente` | Le note libere dell'utente all'orchestratore: testo, `origine`, data, `letto` (0 finché `novita` non la stampa). Tabella dei database di prima: nessun comando ne scrive di nuove. |
| `remoto_importati` | Tabella dei database di prima, non più usata. Resta perché un database vecchio si apra senza errori. |
| `meta` | Configurazione (`config`), porta della pagina, lavoro da remoto (`remoto_attivo`). |

Stati di un compito: `in corso`, `consegnato`, `in correzione`, `chiuso` (l'utente ha detto che va bene, oppure l'orchestratore lo ha chiuso con `chiudi-compito` dopo una consegna comunicata senza domanda; una riga di servizio si chiude con la sua consegna), `passato` (l'agente ha steso il tappeto per un altro, oppure un compito nuovo creato con `--segue` lo continua). Un feedback «ok» chiude il compito e un feedback «cambia» lo mette in correzione, anche se era chiuso, da qualunque parte arrivi (orchestratore, pagina). Un compito passato che un altro continua non cambia più stato. Uno passato con il tappeto che nessuno continua, `apri` e `stato` lo elencano tra quelli da riprendere finché un compito nuovo non lo continua con `--segue`; si chiude se l'utente lo approva (feedback «ok») o se l'orchestratore lo abbandona con `chiudi-compito`. Dei compiti delle sessioni passate `apri` e `stato` tengono separati i `consegnato`, che aspettano solo il giudizio dell'utente, da quelli da riprendere con un agente nuovo (`in corso`, `in correzione`, passati con il tappeto). I compiti di un lavoro da fare rimasto `in_lavorazione` da una sessione chiusa stanno in un terzo gruppo: aspettano la risposta dell'utente sul lavoro, riprendere o rimandare. Un feedback «ok» o «cambia» chiude anche i messaggi aperti senza opzioni legati a quel compito: diventano `risposto`.

Stati di un messaggio: `aperto` (aspetta la risposta), `risposto` (con una risposta, o con il giudizio dato come feedback sul suo compito), `informativo` (una comunicazione, pubblicata con `--senza-risposta`: pause, avvisi, esiti su cui non c'è niente da decidere; nelle pagine ha l'etichetta «Comunicazione»), `chiuso` (rimasto senza risposta e chiuso dall'orchestratore con `chiudi-messaggio`, dopo averlo riproposto in un messaggio nuovo). L'utente può scrivere una risposta sotto un messaggio di qualunque stato: solo un `aperto` diventa `risposto`, gli altri restano come sono.

Stati di un lavoro da fare: `sospeso` (nella scheda «Da fare»), `in_lavorazione`, `fatto` (esce dalla scheda, la storia resta). Nasce con `dopo` o dalla pagina («Lo facciamo dopo» su un messaggio, o campo libero). Da un messaggio o da un compito che appartengono già a un lavoro non nasce un doppione: quel lavoro torna `sospeso` con una voce `rimandato`. Se quel lavoro è `fatto`, non si riapre: nasce un lavoro nuovo, il compito resta legato al lavoro fatto e `novita` dice che è nato un lavoro nuovo. Solo `riprendi --id n` riapre un lavoro fatto. «Riprendi ora» nella pagina non cambia lo stato: è una richiesta che `novita` stampa; lo mette `in_lavorazione` solo `riprendi --id n`. `rimanda --id n` lo rimette `sospeso` e la nota diventa «cosa resta da fare»; su un lavoro già `sospeso` cambia solo «cosa resta» e aggiunge la nota alla storia. `volte_rimandato` cresce solo quando il lavoro passa a `sospeso` da un altro stato; su un lavoro già sospeso la voce `rimandato` che cambia «cosa resta» comincia con «Aggiornato: ». Quando un lavoro torna `sospeso`, o un compito si lega a un lavoro `sospeso`, i messaggi aperti dei suoi compiti ricevono la risposta automatica «Lo facciamo dopo (rinvio del lavoro n)», con origine `rinvio`, e non restano in attesa; la voce della storia li ricorda. Alla ripresa non si riaprono: `riprendi` e `da-fare --id n` elencano quelli rimasti senza una risposta dell'utente, di tutti i rinvii. Nell'elenco c'è anche la domanda su cui l'utente ha premuto «Lo facciamo dopo» (o `dopo --messaggio n`): quella risposta non conta come risposta vera. Se servono ancora, si ripropongono con `messaggio --ripropone n` (con `--compito c` se la domanda era su un compito): l'elenco scrive il comando accanto a ciascuna. Il messaggio nuovo prende il posto del vecchio, che non torna più; se è il nuovo a restare senza risposta vera dopo un altro rinvio, torna il nuovo. Vale anche per una domanda senza compito: il rinvio chiude anche le riproposte aperte delle domande del lavoro. Per una domanda con compito basta anche un messaggio nuovo sullo stesso compito, o su un compito che lo continua. `riprendi` dice anche le domande ancora aperte del lavoro. I messaggi aperti dei compiti di un lavoro rimasto `in_lavorazione` da una sessione chiusa `apri` li mette nel gruppo del lavoro e `chiudi-messaggio --passati` li lascia aperti: li chiude il rinvio, se l'utente rimanda il lavoro. `fatto --id n` lo chiude. Un compito creato con `compito --da-fare n` (o con `--segue` da un compito legato, o legato dopo con `lega-compito --id c --da-fare n`) porta ogni sua consegna nella storia. Legato dopo una consegna, porta anche l'ultima consegna già fatta, con la sua data. I compiti di un lavoro `sospeso` non compaiono tra quelli da riprendere di `apri` e `stato`. `da-fare` elenca i sospesi (`--tutti` anche gli altri); `da-fare --id n` dà un lavoro con compiti legati e storia.

Stati di una regola: `attiva` (vale in ogni sessione di questa cartella), `proposta` (l'ha proposta l'orchestratore con `proponi-regola`, non vale finché l'utente non dice sì), `rifiutata`, `tolta`. Le ultime due restano scritte: la pagina le mostra in «Tolte e rifiutate», con «Rimetti», e `proponi-regola` non le ripropone. La risposta «Sì» o «No» al messaggio di una proposta ne cambia lo stato da sola, da qualunque parte arrivi; decidere dalla scheda «Regole» risponde al messaggio. Le regole attive le stampano intere `apri`, `stato`, `novita` e `regole`.

Gli agenti di servizio (rapporto, esploratore, revisore, documentazione) hanno una riga creata con `compito --servizio`. Il loro dettaglio lo scrivono nel pannello, sulla loro riga: due file dentro `pannello/consegne/`, la sintesi (le stesse quattro righe del messaggio finale) e i punti chiave (il dettaglio), poi `python pannello/pannello.py consegna --id <numero> --sintesi-file <file> --punti-file <file>`. Su una riga di servizio `consegna` salva sintesi, punti e file e chiude subito la riga: non aspetta nessun giudizio. Poi all'orchestratore restituiscono le quattro righe finali, come gli operativi (sezione «Per ogni agente operativo», punto 3). Fa eccezione l'agente-rapporto: salva con `rapporto` e manda «Fatto: rapporto salvato»; la sua riga si chiude quando la trascrizione dice che ha finito. Se un altro agente di servizio manda il messaggio finale senza aver eseguito `consegna`, la riga si chiude lo stesso dalla trascrizione, ma `stato` la mostra «chiuso senza consegna» e `leggi --id n --campo punti` stampa «(vuoto)»: gli si riscrive di eseguire `consegna --id n`. Una riga di servizio rimasta aperta non conta tra i compiti non chiusi, e la chiudono `chiudi` e l'`apri` della sessione dopo. Un feedback su una riga di servizio si salva ma non ne cambia lo stato.

**Cosa non si scrive a mano.** Token, cache, riletture, modello, effort, inizio, tempo di lavoro, compito intero e output intero li legge lo script dalla trascrizione dell'agente (`~/.claude/projects/.../subagents/agent-*.jsonl`). La trova perché il brief comincia con la riga `PANNELLO-<codice>-C<numero>`. Senza quella riga i consumi restano a zero.

## Per ogni agente operativo

1. La prima riga del tuo brief è `PANNELLO-<codice>-C<numero>`: il numero è il tuo compito. Se il brief ha la riga delle regole, esegui `regole` prima di iniziare: quelle che riguardano il tuo lavoro valgono come i vincoli del brief. Se una non la puoi rispettare, o il brief dice il contrario, vale il brief: scrivilo nella riga «Non fatto o limiti», con il numero della regola. Le regole non le aggiungi e non le cambi.
2. **Alla consegna** scrivi due file di testo brevi dentro `pannello/consegne/` (per esempio `c12-sintesi.txt` e `c12-punti.txt`) e registra la consegna:
   - sintesi: le stesse quattro righe del messaggio finale (punto 3). La legge l'utente e la leggeranno altri agenti in altre sessioni: deve capirla chi non ha seguito il lavoro;
   - punti chiave (massimo 8 righe, uno per riga): scelte fatte, cose scoperte, trappole;
   - `python pannello/pannello.py consegna --id <numero> --sintesi-file <file> --punti-file <file> --file <file generato> <altro file>`
   - dopo `--file` metti ogni immagine, video, audio, PDF o altro file che l'utente deve poter aprire (vale anche `--file` ripetuto).
3. Poi restituisci all'orchestratore quattro righe, una ciascuna, e nient'altro:
   - `Fatto: …`
   - `Non fatto o limiti: …` (oppure «niente»)
   - `Da decidere: …` (oppure «niente»)
   - `File: …` (percorsi, oppure «nessuno»)
4. **Dopo le quattro righe l'orchestratore può riscriverti per una correzione.** La fai e riesegui `consegna` con la sintesi aggiornata.
5. **Se ti chiedono di stendere il tappeto**, non correggere. Scrivi un file di massimo 40 righe per chi continua: cosa è buono e non va toccato, cosa va rifatto e perché (con le parole dell'utente), dove sono i file, le trappole trovate, da dove ripartire. Poi: `python pannello/pannello.py tappeto --id <numero> --testo-file <file>`.
6. **Percorsi:** se il brief dà i comandi con il percorso completo, usali così. I file passati con un percorso relativo lo script li cerca prima nella cartella da cui lanci il comando, poi nella cartella del progetto.
7. **Se il tuo brief dice «Parti da qui: leggi --id n»**, esegui `python pannello/pannello.py leggi --id n`: ti dà compito, consegna, punti chiave, feedback dell'utente e tappeto dell'agente prima di te. Per il brief o l'output interi di quell'agente: `leggi --id n --campo compito` e `--campo output`.

Come si scrive tutto ciò che l'utente leggerà (sintesi, punti chiave, tappeto): parole normali come tra colleghi, righe corte, nomi di file e numeri precisi. Niente sigle interne.

## Scheda video (lavori pesanti)

La legge l'operativo il cui brief lo indica: codifica o ricodifica video, rendering video o 3D, modelli di intelligenza artificiale in locale. Regola predefinita, modificabile dall'utente.

1. **Prima di iniziare controlla la scheda video:** quale c'è e quanta memoria ha. Su Windows: `nvidia-smi`, oppure `Get-CimInstance Win32_VideoController`. Su macOS: `system_profiler SPDisplaysDataType`. Su Linux: `nvidia-smi` (schede NVIDIA), oppure `lspci | grep -i -E "vga|3d"`.
2. **Alla scheda va solo il lavoro che sa fare:**
   - codifica video con l'encoder hardware (NVENC per NVIDIA, AMF per AMD, QuickSync per Intel);
   - rendering 3D su GPU;
   - modelli di intelligenza artificiale in locale.
3. **Mai usarla come sostituto della RAM.**
4. **Se la scheda manca o il lavoro fallisce, ripieghi sul processore.** Il ripiego lo scrivi sempre, mai in silenzio: nel log del lavoro, nei punti chiave e nella riga «Non fatto o limiti».
5. **Prima di farne un'abitudine misuri** tempo, CPU e qualità, prima e dopo, su un caso vero. I numeri vanno nei punti chiave.
6. **Eccezioni tipiche, dove resta il processore:**
   - copie e concatenazioni senza ricodifica (lì non serve nessuna delle due);
   - qualità massima, quasi senza perdita: spesso il processore fa meglio;
   - lavoro che deve restare identico bit per bit a uno precedente;
   - PC senza scheda video.
7. **Se il collo di bottiglia è altrove** (per esempio la produzione dei fotogrammi), la scheda non accorcia i tempi: alleggerisce solo la CPU. Scrivilo nei punti chiave, senza promettere tempi più corti.

Misura da fare sul proprio PC, su un video di prova, con il processore e con la scheda:
- tempo di codifica;
- tempo di CPU;
- qualità a parità di peso (per esempio con SSIM).

Nelle quattro righe dici se hai usato la scheda o il processore, e perché.

## Agente-rapporto

Obiettivo: dare all'orchestratore, in massimo 40 righe, quello che serve per ripartire e per scrivere brief migliori.

1. `python pannello/pannello.py passate --ultime 2 --out pannello/passate.txt` e leggi il file. Contiene, per ogni sessione: messaggi dell'orchestratore e risposte dell'utente, e per ogni compito agente, modello, stato, compito, consegna, punti chiave, feedback, file, tappeto.
2. Se il comando dice che non ci sono sessioni passate ma nel progetto esistono una vecchia `BACHECA.md` o la cartella `docs/estratti/`, leggi l'ultimo «PUNTO DI RIPRESA» della bacheca e l'estratto più recente, e scrivi il rapporto da lì.
3. `python pannello/pannello.py da-fare`: i lavori da fare in sospeso (rimandati dall'utente).
4. `python pannello/pannello.py storico --out pannello/storico.txt` e leggi il file: gli ultimi 20 scambi tra l'utente e la chat principale delle sessioni passate (data, sessione, cosa ha scritto l'utente, cosa ha risposto l'orchestratore), presi dalle trascrizioni di Claude. `--ultimi n` per averne di più o di meno. Se dice che una trascrizione non si trova più, va avanti con le altre: scrivilo nel rapporto in una riga.
   Esegui anche `python pannello/pannello.py regole --tutte`: le regole che ci sono già, e quelle che l'utente ha rifiutato o tolto.
5. Scrivi il rapporto in un file, con queste parti e solo se hanno contenuto:
   - **Fatto:** cosa è stato portato a termine, con i numeri.
   - **Decisioni e correzioni dell'utente:** cosa ha scelto, cosa ha bocciato, con le sue parole per le cose importanti.
   - **Cosa funziona e cosa no nei brief:** dai feedback, per tipo di lavoro. È la parte che serve di più all'orchestratore: «per le relazioni l'utente ha chiesto due volte frasi più corte».
   - **Possibili regole:** le cose che l'utente ha chiesto o corretto allo stesso modo almeno 2 volte, o per cui ha detto «sempre», «mai», «d'ora in poi», e che non sono già tra le regole, attive, proposte, rifiutate o tolte. Al massimo 3, una riga ciascuna: la regola in una frase, poi i fatti con la data. Le propone l'orchestratore, non tu.
   - **Aperto,** in tre gruppi: messaggi senza risposta (numero e domanda in una riga: l'orchestratore li ripropone nel primo messaggio); compiti `consegnato`, che aspettano solo il giudizio dell'utente (numero e cosa è stato consegnato in una riga: l'orchestratore ripropone la domanda, non rilancia l'agente); compiti da riprendere con un agente nuovo, cioè `in corso`, `in correzione` e passati con il tappeto che nessuno ha continuato (con il loro numero, per continuarli con `--segue`). I compiti di un lavoro da fare in sospeso non vanno qui: li riassume il lavoro. Neanche quelli di un lavoro da fare rimasto in lavorazione da una sessione chiusa: aspettano la risposta dell'utente sul lavoro (riprendere o rimandare), quindi scrivi il lavoro e i suoi compiti in una riga a parte e non metterli tra i prossimi passi.
   - **Lavori da fare in sospeso:** una riga ciascuno, numero e titolo, con «l'utente ha chiesto di riprenderlo» se `da-fare` lo dice. Non sono prossimi passi: si riprendono solo se l'utente lo chiede.
   - **Prossimi passi,** in ordine.
   - **File chiave** da indicare nei brief.
   - **Ultimi scambi in chat,** per ultima, al massimo 6 righe, da `storico`: cosa stava chiedendo l'utente, cosa è rimasto a metà, il tono delle sue ultime richieste. Con parole tue, non copiare gli scambi. Resta per ultima con questo titolo: viene dalle chat dell'utente e resta sul PC, quindi chi porta il rapporto altrove può toglierla dal titolo in giù. Nelle parti prima nessuna riga deve cominciare con «Ultimi scambi».
6. Salvalo: `python pannello/pannello.py rapporto --testo-file <file>`.
7. All'orchestratore restituisci le quattro righe finali (sezione «Per ogni agente operativo», punto 3), con «Fatto: rapporto salvato». Non ripeti il testo: lo legge con `leggi-rapporto`.

Niente codice, niente log. Se un dato non c'è nel database, non inventarlo: scrivi che manca. I numeri che si possono contare con un comando (file, pagine, righe) controllali sui file del progetto; se non coincidono con il database, scrivi tutti e due.

## Come si calcolano token e costo

Per ogni chiamata al modello la trascrizione riporta: token in entrata non in cache, token in uscita, token letti dalla cache, token scritti in cache (con durata 5 minuti o 1 ora).

- **Token spesi** = entrata + uscita.
- **Token cache** = letti + scritti.
- **Riletture della cache** = numero di chiamate che hanno letto dalla cache.
- **Token calcolati** = entrata + uscita + letti × (prezzo lettura cache ÷ prezzo entrata) + scritti a 5 minuti × 1,25 + scritti a 1 ora × 2.
- **Costo** = ogni voce per il suo prezzo di listino dell'API.

Prezzi in dollari per milione di token (entrata / uscita / lettura cache), di listino al 03/11/2026 (i listini cambiano: la data dice a quando si riferiscono):

| Modello | Entrata | Uscita | Lettura cache | Un token riletto vale |
|---|---|---|---|---|
| Fable 5.2 | 8 | 40 | 0,20 | 1/40 |
| Opus 5.5 | 4 | 20 | 0,20 | 1/20 |
| Sonnet 5.5 | 2 | 10 | 0,10 | 1/20 |
| Haiku 5.5 | 0,10 | 0,50 | 0,01 | 1/10 |
| Opus 5, 4.8, 4.7, 4.6 | 5 | 25 | 0,50 | 1/10 |
| Sonnet 5 | 2 | 10 | 0,20 | 1/10 |

Haiku 5.5: una chiamata con più di 100.000 token in entrata (cache compresa) costa 5 volte tanto, in tutte le voci.

Un modello si riconosce dal nome esatto, o dal nome seguito da una data di 8 cifre (`claude-fable-5-20260101` è Fable 5, non Fable 5.2). Un nome non in tabella prende il prezzo dell'ultimo modello della stessa famiglia.

La tabella completa è in cima a `pannello.py` (`PREZZI`). Per correggere un prezzo senza toccare lo script si scrive in `meta` la chiave `prezzi` con un JSON `{"<id modello>": [entrata, uscita, lettura cache]}`. Con un abbonamento a tariffa fissa il costo è solo un ordine di grandezza, non una spesa reale.
