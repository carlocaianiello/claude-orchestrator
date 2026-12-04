# Contributing

Anyone who is interested is welcome to help change the code. Changes go in through pull requests and are merged only after the author, Carlo Caianiello, has reviewed them.

## Propose a change

1. Fork the repository on GitHub.
2. Create a branch in your fork, with a short name for the change (for example `fix-port-message`).
3. Make the change and commit it.
4. Open a pull request against `main` and fill in the template.

For a large change, open an issue first and describe the idea, so that nobody works on something that will not be accepted.

## Report a problem or suggest an idea

Open an issue and pick the template: "Problem" or "Idea". For a problem, give the operating system, the Python version, the exact command and the exact output.

## What a change needs to be accepted

- **It stays on the PC.** The script talks only to `127.0.0.1`. No request to external sites, no telemetry, no downloads.
- **No personal data in examples.** No real names, emails, phone numbers, paths with a user name, tokens or transcripts. Use made-up values.
- **Commands tried in an empty folder.** Every command you add or change was run in a new, empty folder, and the pull request says which commands and on which system. Say also what you did not try (for example macOS or Linux).
- **Only what the change needs.** Do not mix a fix with a rewrite or a reformat of other files.
- The text of the skill and of the panel is in Italian. A change to those texts stays in Italian; README and CONTRIBUTING are in English and Italian, and a change to one language is mirrored in the other.

## Try the script locally

Python 3 is required, standard library only. In a new, empty folder:

```
mkdir try && cd try
mkdir pannello
cp <repository>/skills/orchestratore/scripts/pannello.py pannello/
cp <repository>/skills/orchestratore/assets/pannello.html pannello/
python pannello/pannello.py apri --qui
python pannello/pannello.py stato
python pannello/pannello.py --help
```

On Windows use `copy` or `Copy-Item` instead of `cp`, and `py -3` if `python` does not exist (`python3` on macOS and Linux). Do not run it inside a folder that already has a `pannello/` you care about. The `pannello/` folder holds private data and must not be committed.

## Review

Every pull request is reviewed by the author before it is merged. It can take time, and a change can be declined or sent back with questions.

---

# Contribuire (italiano)

Chi è interessato può partecipare alla modifica del codice. Le modifiche entrano con una pull request e solo dopo la revisione dell'autore, Carlo Caianiello.

## Proporre una modifica

1. Fai il fork del repository su GitHub.
2. Crea un ramo nel tuo fork, con un nome breve per la modifica (per esempio `correggi-messaggio-porta`).
3. Fai la modifica e il commit.
4. Apri una pull request verso `main` e compila il modello.

Per una modifica grande apri prima una segnalazione e descrivi l'idea, così nessuno lavora su qualcosa che non verrà accettato.

## Segnalare un problema o proporre un'idea

Apri una segnalazione (issue) e scegli il modello: «Problem» o «Idea». Per un problema indica sistema operativo, versione di Python, il comando esatto e l'uscita esatta.

## Cosa serve perché una modifica sia accettata

- **Resta sul PC.** Lo script parla solo con `127.0.0.1`. Nessuna richiesta a siti esterni, nessuna telemetria, nessun download.
- **Nessun dato personale negli esempi.** Niente nomi veri, email, telefoni, percorsi con un nome utente, token o trascrizioni. Usa valori inventati.
- **Comandi provati in una cartella vuota.** Ogni comando aggiunto o cambiato è stato lanciato in una cartella nuova e vuota, e la pull request dice quali comandi e su quale sistema. Scrivi anche cosa non hai provato (per esempio macOS o Linux).
- **Solo ciò che serve alla modifica.** Non mescolare una correzione con una riscrittura o una riformattazione di altri file.
- Il testo della skill e del pannello è in italiano. Una modifica a quei testi resta in italiano; README e CONTRIBUTING sono in inglese e in italiano, e la modifica a una lingua si ripete nell'altra.

## Provare lo script in locale

Serve Python 3, solo libreria standard. In una cartella nuova e vuota:

```
mkdir prova && cd prova
mkdir pannello
cp <repository>/skills/orchestratore/scripts/pannello.py pannello/
cp <repository>/skills/orchestratore/assets/pannello.html pannello/
python pannello/pannello.py apri --qui
python pannello/pannello.py stato
python pannello/pannello.py --help
```

Su Windows usa `copy` o `Copy-Item` al posto di `cp`, e `py -3` se `python` non esiste (`python3` su macOS e Linux). Non lanciarlo in una cartella che ha già un `pannello/` a cui tieni. La cartella `pannello/` contiene dati privati e non va pubblicata.

## Revisione

Ogni pull request la rivede l'autore prima di unirla. Può volerci tempo, e una modifica può essere rifiutata o rimandata con domande.
