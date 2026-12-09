# claude-orchestrator

A Claude Code plugin with one skill, `orchestratore`: the main chat hands the work to sub-agents, and a local panel on your PC shows each agent's task, tokens and estimated cost, asks you questions with options, and keeps your rules. For people who run Claude Code on projects that last several sessions.

[Versione italiana più in basso](#claude-orchestrator-italiano)

![The panel's Sessions tab: five agents with their tasks, state and estimated cost](docs/images/pannello-sessioni.png)

*The "Sessioni" (Sessions) tab. Example data for an invented bookshop website, not a real project. The interface is in Italian.*

## How it works

1. **You start the skill.** In Claude Code, ask for the `orchestratore` skill. It creates a `pannello/` folder in your project (a SQLite database and a web page) and starts the page on `127.0.0.1`.
2. **The main chat delegates.** It plans and checks; sub-agents do the work. For each task it picks the model and the effort.
3. **You answer in the page.** Results, questions and choices are published as messages. In chat it only writes "Ho un messaggio per te." ("I have a message for you."). You judge each delivery with "Va bene" ("Looks good") or "Da cambiare" ("Needs changes").
4. **The panel remembers.** Tokens and estimated cost per agent are read from Claude's transcripts. Your rules, your feedback and the work you postponed stay in the database for the next session.

The skill instructions and the panel text are written in Italian (see "Language, currency, platform" below). The Italian version of this README follows the English one.

### Screenshots

All screenshots show invented data for an imaginary bookshop website. The interface is in Italian.

![A message with two options and a free-text reply field](docs/images/pannello-messaggi.png)

*"Messaggi" (Messages): the orchestrator asks which home page layout to build. Each option says what it costs and what the risk is. Example data, interface in Italian.*

![Details of one agent: task, delivery, key points, model, effort and tokens](docs/images/pannello-agente.png)

*One agent opened in the "Sessioni" tab: what it was asked, what it delivered, your verdict buttons, and model, effort and token counts. Example data, interface in Italian.*

![The Rules tab with three rules](docs/images/pannello-regole.png)

*"Regole" (Rules): rules for the folder, applied to the orchestrator and to every agent in all sessions. Example data, interface in Italian.*

![Short tour: messages, sessions, one agent opened, rules](docs/images/pannello-giro.gif)

*A short tour: messages, sessions, one agent opened, rules (four screens, three seconds each). Example data, interface in Italian.*

## What it does

- **Delegates.** The main chat plans and checks; sub-agents do the work. For each task the orchestrator picks the model and the effort.
- **Keeps a panel.** A local page (`http://127.0.0.1:<port>/`, refreshed every 2 seconds) with four tabs: messages and choices, sessions and agents, deferred work ("Da fare"), rules ("Regole").
- **Talks through the page.** In chat the orchestrator only writes "Ho un messaggio per te." ("I have a message for you."). It is on purpose: the fixed sentence keeps the chat short, and questions, options and results are published in the panel, where you answer. While you work in Remote Control the orchestrator writes the full text in chat as well.
- **Records what each agent used.** Token counts and an estimated cost per task, read from Claude's own transcripts. With a flat-rate subscription the cost is an order of magnitude, not a real bill. The price table is in `skills/orchestratore/scripts/pannello.py` (`PREZZI`) and can be out of date.
- **Remembers between sessions.** Your feedback stays attached to the agent that did the work and guides the next briefs. What you postpone stays in "Da fare". Your rules for the folder are read at the start of every session; the orchestrator can propose new ones when it notices a habit.

## Who it is for

People who use Claude Code on projects that run over several sessions and want delegation, a written trace of decisions, and a place to answer from. Python 3 is required (standard library only).

### Language, currency, platform

- **Language.** The skill instructions (`SKILL.md`), the panel page and the script messages are in Italian, and so are the command names (`apri`, `messaggio`, `consegna`...). Dates in the page follow the Italian format and costs are shown in US dollars. There is no translation.
- **Platform.** It was written and run on Windows 11. The instructions also give the macOS and Linux forms (`python3`, the shell for the message heredoc, how to look up the graphics card). Those forms were not run on macOS or Linux.
- **Browser.** By default the page opens in the default browser of the computer. To use another one, set it once: `python pannello/pannello.py config browser=edge` (or the name or path of another program). If the browser does not start, the script prints the address.
- **Cache reminder.** While it waits for you, the orchestrator pings Claude's cache so that it does not expire. The delay is `ping_minuti` in the configuration (default 54, for a one-hour cache) and the limit is `tetto_ping` (default 12): `config ping_minuti=...`.
- **Prices.** The token price table in `skills/orchestratore/scripts/pannello.py` (`PREZZI`) is the list price at 03/11/2026. Price lists change: check the date and correct a price without touching the script by writing the key `prezzi` in the `meta` table (see `skills/orchestratore/references/pannello.md`).

## Privacy: read this before using it

**The script reads Claude's chat transcripts.** It opens the files in `~/.claude/projects` (or in `$CLAUDE_CONFIG_DIR/projects` if that variable is set), looks through the project folders on the PC for the line `PANNELLO-...` that marks its own agents, and from there reads token counts, model names, session titles and the agents' briefs and outputs. The `storico` command also copies recent exchanges between you and the main chat, including what you typed, into the panel database and into a report file.

**Everything stays on your PC.** The panel database, the report files and the logs are written inside your project folder, under `pannello/`. The script itself talks only to `127.0.0.1`. One caveat: the report agent that the skill launches at the start of a session reads those files, so their content enters Claude's context the same way as any file you let Claude read.

**Do not commit `pannello/` to a public repository.** It holds the full briefs and outputs of every agent, your messages and replies, and `server.log` with the full path of your folder. Add `pannello/` to your `.gitignore`.

## Install

Inside Claude Code:

```
/plugin marketplace add carlocaianiello/claude-orchestrator
/plugin install orchestratore@claude-orchestrator
```

Replace `carlocaianiello` with the account that hosts this repository.

## How to use

1. Open Claude Code in your project folder.
2. Start the session by asking for the skill: "use the orchestratore skill", or ask to orchestrate the work, delegate to sub-agents, or "vai avanti" to resume an interrupted job.
3. The skill creates `pannello/` in the project (database, script, page, `consegne/` for deliveries, `server.log`), starts the page and gives you the address. The first free port from 8765 up is used.
4. Answer in the page, then write in chat that you did ("ti ho risposto" or any similar sentence). The orchestrator reads your answers and goes on.
5. List of commands: `python pannello/pannello.py --help`, from the project folder. Use `py -3` (Windows) or `python3` (macOS, Linux) if `python` does not exist.

## Status

- The script commands (`apri`, `compito`, `consegna`, `messaggio`, `novita`, `stato`, `regola`, `chiudi`, `pagina`, `ferma`, `config`, `storico`, `passate`, `remoto`, `dopo`, `riprendi`, `fatto` and others) were run on Windows 11 in an empty folder, the page was loaded and made no request outside `127.0.0.1`, and a database created by the previous version opens with this one. The manifests pass `claude plugin validate`.
- Not tested: installation from GitHub, macOS, Linux, other agents (Codex, Cursor and similar).
- The database keeps a few tables from earlier internal versions, so databases created by those versions open without errors (tested with a database made by the version before this one). The Remote Control mode (`remoto acceso`, `remoto spento`) is part of the skill.

## Icons

The icons in the panel page are simple SVG shapes drawn by hand for this project, written directly in `pannello.html`. They are not copied from any icon set and are covered by the same MIT license as the rest of the repository.

## Contributing

Contributions are welcome. Changes go in through pull requests and are merged after the author's review. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT. See [LICENSE](LICENSE).

Made by Carlo Caianiello · [Senza Giri on YouTube](https://www.youtube.com/@senzagiri)

---

# claude-orchestrator (italiano)

Un plugin di Claude Code con una sola skill, `orchestratore`: la chat principale affida il lavoro ai sub-agenti, e un pannello in locale sul tuo PC mostra compito, token e costo stimato di ogni agente, ti fa domande con opzioni e tiene le tue regole. Per chi usa Claude Code su progetti che durano più sessioni.

[English version above](#claude-orchestrator)

![La scheda Sessioni del pannello: cinque agenti con compito, stato e costo stimato](docs/images/pannello-sessioni.png)

*La scheda «Sessioni». Dati di esempio per il sito di una libreria inventata, non un progetto vero. L'interfaccia è in italiano.*

## Come funziona

1. **Avvii la skill.** In Claude Code chiedi la skill `orchestratore`. Crea nel progetto la cartella `pannello/` (un database SQLite e una pagina web) e accende la pagina su `127.0.0.1`.
2. **La chat principale delega.** Pianifica e controlla; il lavoro lo fanno i sub-agenti. Per ogni compito sceglie modello ed effort.
3. **Rispondi nella pagina.** Esiti, domande e scelte sono messaggi nella pagina. In chat scrive solo «Ho un messaggio per te.». Ogni consegna la giudichi con «Va bene» o «Da cambiare».
4. **Il pannello ricorda.** Token e costo stimato di ogni agente sono letti dalle trascrizioni di Claude. Le tue regole, i tuoi giudizi e i lavori rimandati restano nel database per la sessione dopo.

### Immagini

Tutte le immagini mostrano dati inventati per il sito di una libreria immaginaria. L'interfaccia è in italiano.

![Un messaggio con due opzioni e il campo per rispondere](docs/images/pannello-messaggi.png)

*«Messaggi»: l'orchestratore chiede quale impaginazione fare per la home. Ogni opzione dice cosa costa e quale rischio ha. Dati di esempio, interfaccia in italiano.*

![Dettaglio di un agente: compito, consegna, punti chiave, modello, effort e token](docs/images/pannello-agente.png)

*Un agente aperto nella scheda «Sessioni»: cosa gli è stato chiesto, cosa ha consegnato, i pulsanti per il tuo giudizio, modello, effort e token. Dati di esempio, interfaccia in italiano.*

![La scheda Regole con tre regole](docs/images/pannello-regole.png)

*«Regole»: regole della cartella, valide per l'orchestratore e per ogni agente in tutte le sessioni. Dati di esempio, interfaccia in italiano.*

![Breve giro: messaggi, sessioni, un agente aperto, regole](docs/images/pannello-giro.gif)

*Un breve giro: messaggi, sessioni, un agente aperto, regole (quattro schermate, tre secondi ciascuna). Dati di esempio, interfaccia in italiano.*

## Cosa fa

- **Delega.** La chat principale pianifica e controlla; il lavoro lo fanno i sub-agenti. Per ogni compito l'orchestratore sceglie modello ed effort.
- **Tiene un pannello.** Una pagina locale (`http://127.0.0.1:<porta>/`, si aggiorna ogni 2 secondi) con quattro schede: messaggi e scelte, sessioni e agenti, lavori da fare («Da fare»), regole («Regole»).
- **Parla attraverso la pagina.** In chat l'orchestratore scrive solo «Ho un messaggio per te.». È voluto: la frase fissa tiene corta la chat, e domande, opzioni ed esiti li pubblica nel pannello, dove rispondi tu. Quando lavori in Remote Control l'orchestratore scrive anche in chat il testo intero.
- **Registra cosa ha consumato ogni agente.** Token e costo stimato per ogni compito, letti dalle trascrizioni di Claude. Con un abbonamento a tariffa fissa il costo è un ordine di grandezza, non una spesa reale. La tabella dei prezzi è in `skills/orchestratore/scripts/pannello.py` (`PREZZI`) e può essere vecchia.
- **Ricorda tra una sessione e l'altra.** I tuoi giudizi restano legati all'agente che ha lavorato e guidano i brief successivi. Quello che rimandi resta in «Da fare». Le regole della cartella le legge a ogni avvio; ne propone di nuove quando nota un'abitudine.

## Per chi

Per chi usa Claude Code su progetti che durano più sessioni e vuole delegare, avere una traccia scritta delle decisioni e un posto dove rispondere. Serve Python 3 (solo libreria standard).

### Lingua, valuta, piattaforma

- **Lingua.** Le istruzioni della skill (`SKILL.md`), la pagina del pannello e i messaggi dello script sono in italiano, e in italiano sono anche i nomi dei comandi (`apri`, `messaggio`, `consegna`...). Le date nella pagina seguono il formato italiano e i costi sono in dollari. Non c'è nessuna traduzione.
- **Piattaforma.** È scritta e provata su Windows 11. Le istruzioni danno anche le forme per macOS e Linux (`python3`, la shell per il testo dei messaggi, come guardare la scheda video). Quelle forme non sono state provate su macOS né su Linux.
- **Browser.** Di base la pagina si apre nel browser predefinito del computer. Per usarne un altro lo imposti una volta sola: `python pannello/pannello.py config browser=edge` (oppure il nome o il percorso di un altro programma). Se il browser non parte, lo script stampa l'indirizzo.
- **Promemoria della cache.** Mentre aspetta una tua risposta, l'orchestratore manda un ping alla cache di Claude perché non scada. L'intervallo è `ping_minuti` nella configurazione (di base 54, per una cache di un'ora) e il tetto è `tetto_ping` (di base 12): `config ping_minuti=...`.
- **Prezzi.** La tabella dei prezzi dei token in `skills/orchestratore/scripts/pannello.py` (`PREZZI`) è di listino al 03/11/2026. I listini cambiano: controlla la data e correggi un prezzo senza toccare lo script scrivendo la chiave `prezzi` nella tabella `meta` (vedi `skills/orchestratore/references/pannello.md`).

## Privacy: leggi prima di usarla

**Lo script legge le trascrizioni delle tue chat con Claude.** Apre i file in `~/.claude/projects` (o in `$CLAUDE_CONFIG_DIR/projects` se la variabile è impostata), cerca nelle cartelle di progetto del PC la riga `PANNELLO-...` che segna i suoi agenti e da lì legge token, nomi dei modelli, titoli delle sessioni, brief e consegne degli agenti. Il comando `storico` copia inoltre gli ultimi scambi tra te e la chat principale, compreso ciò che hai scritto tu, nel database del pannello e in un file di rapporto.

**Tutto resta sul tuo PC.** Database, file di rapporto e registri sono scritti nella cartella del tuo progetto, dentro `pannello/`. Lo script parla solo con `127.0.0.1`. Un'avvertenza: l'agente-rapporto che la skill lancia all'inizio di una sessione legge quei file, quindi il loro contenuto entra nel contesto di Claude come qualunque file che gli fai leggere.

**Non pubblicare `pannello/` in un repository pubblico.** Contiene i brief e le consegne intere di ogni agente, i tuoi messaggi e le tue risposte, e `server.log` con il percorso completo della tua cartella. Metti `pannello/` nel `.gitignore`.

## Installazione

Dentro Claude Code:

```
/plugin marketplace add carlocaianiello/claude-orchestrator
/plugin install orchestratore@claude-orchestrator
```

Al posto di `carlocaianiello` va l'account che ospita questo repository.

## Come si usa

1. Apri Claude Code nella cartella del progetto.
2. Avvia la sessione chiedendo la skill: «usa la skill orchestratore», oppure chiedi di orchestrare il lavoro, delegare ai sub-agenti, o scrivi «vai avanti» per riprendere un lavoro interrotto.
3. La skill crea `pannello/` nel progetto (database, script, pagina, `consegne/` per le consegne, `server.log`), accende la pagina e ti dà l'indirizzo. Usa la prima porta libera da 8765 in su.
4. Rispondi nella pagina, poi scrivi in chat che l'hai fatto («ti ho risposto» o una frase simile). L'orchestratore legge le risposte e va avanti.
5. Elenco dei comandi: `python pannello/pannello.py --help`, dalla cartella del progetto. Se `python` non esiste: `py -3` (Windows) o `python3` (macOS, Linux).

## Stato

- I comandi dello script (`apri`, `compito`, `consegna`, `messaggio`, `novita`, `stato`, `regola`, `chiudi`, `pagina`, `ferma`, `config`, `storico`, `passate`, `remoto`, `dopo`, `riprendi`, `fatto` e altri) sono stati provati su Windows 11 in una cartella vuota, la pagina è stata caricata e non ha fatto richieste fuori da `127.0.0.1`, e un database creato dalla versione precedente si apre con questa. I manifesti passano `claude plugin validate`.
- Non provati: installazione da GitHub, macOS, Linux, altri agenti (Codex, Cursor e simili).
- Il database tiene alcune tabelle delle versioni interne precedenti, così i database creati da quelle versioni si aprono senza errori (provato con un database fatto dalla versione prima di questa). La modalità Remote Control (`remoto acceso`, `remoto spento`) fa parte della skill.

## Icone

Le icone della pagina del pannello sono semplici forme SVG disegnate a mano per questo progetto e scritte direttamente in `pannello.html`. Non sono copiate da nessuna raccolta e sono coperte dalla stessa licenza MIT del resto del repository.

## Contribuire

I contributi sono benvenuti. Le modifiche entrano con una pull request e dopo la revisione dell'autore. Vedi [CONTRIBUTING.md](CONTRIBUTING.md).

## Licenza

MIT. Vedi [LICENSE](LICENSE).

Fatta da Carlo Caianiello · [canale YouTube Senza Giri](https://www.youtube.com/@senzagiri)
