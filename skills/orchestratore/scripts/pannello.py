#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Pannello dell'orchestratore.

Tiene un database SQLite nella cartella del progetto (pannello/pannello.db), serve una pagina
locale che si aggiorna da sola e offre comandi brevi per orchestratore e agenti.
Token, cache, modello, effort, compito intero e output intero li legge da solo dalle
trascrizioni di Claude Code: basta mettere nel brief la riga PANNELLO-<codice>-C<numero>.

Solo libreria standard, Python 3.9 o successivo.
Elenco dei comandi: python pannello/pannello.py --help
"""
import argparse
import difflib
import hashlib
import json
import mimetypes
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

QUI = Path(__file__).resolve().parent
PAGINE = ("pannello.html",)

# Dollari per milione di token: input, output, lettura della cache. Prezzi di listino aggiornati al 03/11/2026:
# i listini cambiano, quindi controllali; per correggerne uno senza toccare il codice vedi «prezzi» in references/pannello.md.
# Scrivere in cache costa 1,25 volte l'input (durata 5 minuti) o 2 volte (durata 1 ora).
PREZZI = {
    "claude-fable-5-2": (8.0, 40.0, 0.20), "claude-mythos-5-2": (8.0, 40.0, 0.20),
    "claude-fable-5-1": (10.0, 50.0, 0.25), "claude-mythos-5-1": (10.0, 50.0, 0.25),
    "claude-fable-5": (10.0, 50.0, 1.0), "claude-mythos-5": (10.0, 50.0, 1.0),
    "claude-opus-5-5": (4.0, 20.0, 0.20), "claude-opus-5": (5.0, 25.0, 0.50),
    "claude-opus-4-8": (5.0, 25.0, 0.50), "claude-opus-4-7": (5.0, 25.0, 0.50), "claude-opus-4-6": (5.0, 25.0, 0.50),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10), "claude-sonnet-5": (2.0, 10.0, 0.20), "claude-sonnet-4-6": (3.0, 15.0, 0.30),
    "claude-haiku-5-5": (0.10, 0.50, 0.01), "claude-haiku-4-5": (1.0, 5.0, 0.10),
}
FAMIGLIE = (("fable", "claude-fable-5-2"), ("mythos", "claude-mythos-5-2"), ("opus", "claude-opus-5-5"),
            ("sonnet", "claude-sonnet-5-5"), ("haiku", "claude-haiku-5-5"))
SCRITTURA_5M, SCRITTURA_1H = 1.25, 2.0

CONFIG_BASE = {
    "tetto_ping": 12,
    "ping_minuti": 54,      # minuti tra un ping della cache e l'altro (di base 54, per una cache di 1 ora)
    "browser": "",          # vuoto = browser predefinito del computer; «edge», oppure il nome o il percorso di un programma
    "skill_orchestratore": "",
    "skill_agenti": "",
    "workflow": "",
}
CHIAVI_NUMERICHE = ("tetto_ping", "ping_minuti")
# chiavi di versioni vecchie: nei database restano salvate, ma non si leggono e non si cambiano più
CHIAVI_TOLTE = ("contesto_pieno", "soglia_degrado", "soglia_sessione")
STATI_APERTI = ("in corso", "consegnato", "in correzione")
# una sessione conta come passata solo se ci si è lavorato: un compito non di servizio o una risposta dell'utente
# (il primo messaggio lo pubblica ogni sessione, quindi da solo non conta; le risposte automatiche del rinvio neanche).
# risposte.sessione_id è la sessione in cui la risposta è stata data, non quella del messaggio.
CON_LAVORO = ("(EXISTS(SELECT 1 FROM {T} c WHERE c.sessione_id=s.id AND COALESCE(c.servizio, 0)=0) "
              "OR EXISTS(SELECT 1 FROM risposte r WHERE r.sessione_id=s.id AND COALESCE(r.origine, '')<>'rinvio'))")
# compiti da riprendere (alias c): quelli non chiusi, mai le righe di servizio, e quelli passati con un tappeto
# che nessun altro compito continua
NON_CHIUSI = "(c.stato IN ('in corso','consegnato','in correzione') AND COALESCE(c.servizio, 0)=0)"
TAPPETO_FERMO = ("(c.stato='passato' AND COALESCE(c.tappeto, '')<>'' "
                 "AND NOT EXISTS(SELECT 1 FROM {T} d WHERE d.segue_id=c.id))")
SCHEMA = 2
# dopo una pausa, «apri» rifatto nella stessa conversazione: gli agenti dei compiti non chiusi ci sono ancora
STESSA_CONVERSAZIONE = ("Se sei nella stessa conversazione in cui quegli agenti sono stati lanciati, sono ancora vivi: "
                        "continua con loro, senza --segue e senza riproporre. Solo chi ha steso il tappeto si continua con --segue.")
# «riprendi» su compiti lanciati in un'altra sessione: le due strade, come in «apri»
DUE_STRADE = ("Compiti lanciati in un'altra sessione. In una conversazione nuova quegli agenti non ci sono più: "
              "agente nuovo con compito ... --segue n. Nella stessa conversazione in cui sono stati lanciati (pausa e ripresa) "
              "continui con gli stessi agenti, senza --segue. Solo chi ha steso il tappeto si continua con --segue.")
# le quattro righe del messaggio finale di ogni agente, che sono anche la sintesi della consegna
RIGHE_FINALI = ("Fatto:", "Non fatto o limiti:", "Da decidere:", "File:")
AGENTI_DI_SERVIZIO = ("agente-rapporto", "agente-esploratore", "agente-revisore", "agente-schermi")      # «schermi»: righe di database vecchi
ATTESA_STDIN = 2.0                   # secondi di silenzio dopo i quali lo standard input si considera vuoto
LUNGHEZZA_NOME = 80                  # caratteri, al massimo, del nome di una sessione
# chi ha dato il nome a una sessione: l'utente (dalla pagina o in chat), l'orchestratore, il titolo della sessione
# di Claude; «prima» sono i nomi dei database nati prima di questa distinzione. Il titolo di Claude prende il posto
# del nome dato dall'orchestratore, mai di uno protetto.
ORIGINI_PROTETTE = ("utente", "prima")
# lavori da fare: cose che l'utente ha rimandato. Stanno nella scheda «Da fare» finché sono sospesi
STATI_DA_FARE = ("sospeso", "in_lavorazione", "fatto")
LUNGHEZZA_TITOLO = 120
RIPETIZIONE_SEC = 30                 # la stessa richiesta della pagina entro questi secondi è un doppio clic
# compiti (alias c) legati a un lavoro da fare in sospeso: non si riprendono finché l'utente non lo chiede
FUORI_DA_FARE = "NOT EXISTS(SELECT 1 FROM da_fare l WHERE l.id=c.da_fare_id AND l.stato='sospeso')"
# regole dell'utente: come vuole che si lavori in questa cartella. Valgono in tutte le sessioni, finché non le toglie.
# «proposta»: l'orchestratore l'ha notata e aspetta il sì; «rifiutata» e «tolta» restano scritte, per non riproporle
STATI_REGOLA = ("attiva", "proposta", "rifiutata", "tolta")
LUNGHEZZA_REGOLA = 500
PROPOSTE_INSIEME = 3                 # proposte di regola che possono aspettare l'utente nello stesso momento
REGOLA_SIMILE = 0.8                  # da qui in su due testi dicono la stessa cosa: la proposta non parte
AGENTI_SENZA_REGOLE = ("agente-rapporto", "agente-schermi")      # copiano dati: le regole di lavoro non li riguardano
# la risposta che chiude in automatico i messaggi aperti di un lavoro che torna sospeso: non è dell'utente
ORIGINE_RINVIO = "rinvio"
# un lavoro da fare rimasto in lavorazione da una sessione chiusa: chi decide e cosa succede ai suoi compiti
RIMASTI_IN_LAVORAZIONE = (
    "In una conversazione nuova non decidi tu, neanche con «vai avanti»: nel primo messaggio chiedi all'utente se "
    "riprenderli o rimandarli, e i loro compiti non ripartono prima della risposta. Se vuole continuare: riprendi --id n, "
    "che dice come ripartono i suoi compiti; se li rimanda: rimanda --id n con cosa è fatto e cosa resta. "
    "Se invece sei nella stessa conversazione in cui ci lavoravi (pausa e ripresa, agenti ancora vivi), il lavoro è ancora "
    "in corso con loro: niente domanda, riprendi --id n e continua con gli stessi agenti.")


def testo_rinvio(lid):
    return f"Lo facciamo dopo (rinvio del lavoro {lid})"


def chiusura_automatica(testo):
    """Come si scrive, nei testi per l'orchestratore e gli agenti, una risposta con origine «rinvio»."""
    return f"Chiuso in automatico per il rinvio, non è una risposta dell'utente: «{testo}»"


# ---------------------------------------------------------------- utilità

def adesso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def da_iso(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except Exception:
        return None


def ora_locale(s, corto=False):
    d = da_iso(s)
    if not d:
        return "—"
    return d.astimezone().strftime("%d/%m %H:%M" if corto else "%d/%m/%Y %H:%M")


def num(n):
    return f"{int(round(n or 0)):,}".replace(",", ".")


def soldi(x):
    return f"{(x or 0):.2f}".replace(".", ",") + " $"


def quanti(n, uno, molti):
    return f"{num(n)} {uno if n == 1 else molti}"


def esci(msg, codice=1):
    print(msg)
    sys.exit(codice)


def _stdin_se_arriva(attesa=1.0):
    """Lo standard input, solo se arriva: un heredoc sì, un canale lasciato aperto e vuoto no.
    Aspetta finché arriva testo; dopo «attesa» secondi di silenzio smette."""
    pezzi = []

    def leggi():
        try:
            fd = sys.stdin.fileno()
            while True:
                b = os.read(fd, 65536)
                if not b:
                    break
                pezzi.append(b)
        except Exception:
            pass

    t = threading.Thread(target=leggi, daemon=True)
    t.start()
    while True:
        prima = len(pezzi)
        t.join(attesa)
        if not t.is_alive() or len(pezzi) == prima:
            break
    return b"".join(pezzi).decode("utf-8-sig", errors="replace").replace("\r\n", "\n").strip()


def leggi_file_testo(percorso):
    """Il testo di un file: UTF-8, oppure UTF-16 o Windows-1252 (come li scrive il vecchio PowerShell).
    Un percorso relativo che non c'è nella cartella corrente si cerca nella cartella del progetto."""
    p = Path(percorso)
    if not p.is_absolute() and not p.exists() and _PROGETTO and (_PROGETTO[0] / p).exists():
        percorso = _PROGETTO[0] / p
    try:
        b = Path(percorso).read_bytes()
    except OSError as e:
        esci(f"Non riesco a leggere il file {percorso}: {e.strerror or e}.")
    if b[:2] in (b"\xff\xfe", b"\xfe\xff"):
        prove = ("utf-16",)
    elif b.count(b"\x00") > len(b) // 4:      # UTF-16 senza segno iniziale
        prove = ("utf-16",)
    else:
        prove = ("utf-8-sig", "cp1252")
    for codifica in prove:
        try:
            return b.decode(codifica).replace("\r\n", "\n").replace("\r", "\n").strip()
        except UnicodeError:
            continue
    esci(f"Non riesco a leggere il testo del file {percorso}: non è in UTF-8, UTF-16 né Windows-1252. Salvalo in UTF-8 e riprova.")


def testo_da(args, campo, facoltativo=False):
    """Testo da --campo, da --campo-file oppure dallo standard input. --campo "" vale testo vuoto.
    Lo standard input non si aspetta mai all'infinito: se resta aperto e vuoto, il testo è vuoto
    e il comando che lo vuole lo rifiuta. Con facoltativo=True l'attesa è più corta."""
    f = getattr(args, campo + "_file", None)
    if f:
        return leggi_file_testo(f)
    v = getattr(args, campo, None)
    if v is not None and v != "-":
        return v.strip()
    if sys.stdin is None:
        return ""
    if sys.stdin.isatty():
        return sys.stdin.read().strip() if v == "-" else ""
    return _stdin_se_arriva(1.0 if facoltativo else ATTESA_STDIN)


_RISALITO = {}      # cartella da cui è partito il comando → progetto trovato più su («apri» lo dice)
_PROGETTO = []      # la cartella del progetto del database aperto: lì si cercano anche i file relativi


def _percorso(p):
    """Un percorso come lo scrive l'utente: virgolette e spazi attorno tolti; maiuscole e barre come sul disco."""
    t = str(p).strip().strip("\"'").strip()
    return Path(os.path.expanduser(t)).resolve()


def pannello_piu_su(da):
    """La cartella più vicina, da «da» in su, che ha già pannello/pannello.db; None se non c'è.
    Non sale fino alla cartella dell'utente né alla radice del disco: un pannello lì prenderebbe tutti i progetti."""
    if (da / "pannello" / "pannello.db").is_file():
        return da
    casa = Path.home().resolve()
    for c in da.parents:
        if c == c.parent or c == casa or c in casa.parents:
            break
        if (c / "pannello" / "pannello.db").is_file():
            return c
    return None


def cartella_progetto(arg, qui=False):
    """La cartella del progetto. Da una sottocartella trova il pannello che sta più su; con qui=True no."""
    if arg:
        base = _percorso(arg)
    elif os.environ.get("PANNELLO_PROGETTO"):
        base = _percorso(os.environ["PANNELLO_PROGETTO"])
    elif QUI.name == "pannello" and (QUI / "pannello.db").exists():
        return QUI.parent
    else:
        base = Path.cwd().resolve()
    if qui:
        return base
    trovata = pannello_piu_su(base)
    if trovata and trovata != base:
        _RISALITO[str(base)] = trovata
    return trovata or base


def nome_tabella(cartella):
    n = re.sub(r"\W+", "_", cartella, flags=re.UNICODE).strip("_") or "compiti"
    if n[0].isdigit() or n.lower().startswith("sqlite_"):      # SQLite riserva i nomi che cominciano per sqlite_
        n = "t_" + n
    if n.lower() in ("meta", "sessioni", "feedback", "messaggi", "opzioni", "risposte", "rapporti_sessione", "file",
                     "da_fare", "da_fare_storia"):
        n += "_compiti"
    return n


def numero_config(v):
    """Un valore numerico della configurazione: solo cifre, tolti punti, spazi e %. Altrimenti None."""
    t = re.sub(r"[.\s%]", "", str(v))
    return int(t) if re.fullmatch(r"\d+", t) else None


def pulisci_nome(nome):
    """Il nome di una sessione: una riga sola, senza spazi doppi né virgolette attorno, al massimo 80 caratteri."""
    n = " ".join(str(nome or "").split())
    if len(n) >= 2 and (n[0], n[-1]) in (("«", "»"), ('"', '"'), ("'", "'"), ("“", "”")):
        n = n[1:-1].strip()
    return n[:LUNGHEZZA_NOME].strip()


def tipo_file(nome):
    m = (mimetypes.guess_type(nome)[0] or "")
    for chiave, tipo in (("image/", "immagine"), ("video/", "video"), ("audio/", "audio")):
        if m.startswith(chiave):
            return tipo
    return "pdf" if m == "application/pdf" else "altro"


# ---------------------------------------------------------------- database

class Db:
    def __init__(self, prog, crea=False, prepara=True):
        self.prog = Path(prog)
        _PROGETTO[:] = [self.prog]
        cart = self.prog / "pannello"
        f = cart / "pannello.db"
        if not f.exists() and not crea:
            esci(f"In {self.prog} non c'è ancora un pannello. Esegui prima il comando: apri")
        cart.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(str(f), timeout=20, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.t = None
        self.chiusi_dal_feedback = []      # messaggi che l'ultimo feedback salvato ha chiuso
        self.chiusi_dal_rinvio = []        # messaggi chiusi con «Lo facciamo dopo» perché il loro lavoro è in sospeso
        self.era_sospeso = False           # l'ultimo «Lo facciamo dopo» su un messaggio ha trovato il lavoro già sospeso
        if prepara:
            self._prepara()
        else:
            self.t = self.meta("tabella_compiti")

    def _prepara(self):
        c = self.con
        c.execute("CREATE TABLE IF NOT EXISTS meta (chiave TEXT PRIMARY KEY, valore TEXT)")
        self.t = self.meta("tabella_compiti")
        if not self.t:
            self.t = nome_tabella(self.prog.name)
            self.set_meta("tabella_compiti", self.t)
            self.set_meta("cartella", self.prog.name)
            self.set_meta("uid", uuid.uuid4().hex[:6])
        consumi = """token_input INTEGER DEFAULT 0, token_output INTEGER DEFAULT 0,
            token_cache_letti INTEGER DEFAULT 0, token_cache_scritti INTEGER DEFAULT 0,
            riletture_cache INTEGER DEFAULT 0, token_equivalenti REAL DEFAULT 0,
            costo_usd REAL DEFAULT 0, contesto_token INTEGER DEFAULT 0,
            trascrizione TEXT, trascr_mtime REAL"""
        c.executescript(f"""
        CREATE TABLE IF NOT EXISTS sessioni (
            id INTEGER PRIMARY KEY AUTOINCREMENT, inizio TEXT NOT NULL, fine TEXT, nome TEXT,
            nome_origine TEXT, titolo_claude TEXT,
            claude_sessione TEXT, modello TEXT, {consumi});
        CREATE TABLE IF NOT EXISTS "{self.t}" (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sessione_id INTEGER NOT NULL REFERENCES sessioni(id),
            agente TEXT, modello TEXT, effort TEXT,
            compito_sintetico TEXT, compito_intero TEXT,
            output_sintetico TEXT, output_intero TEXT, punti_chiave TEXT, tappeto TEXT,
            creato TEXT, inizio TEXT, consegna TEXT, fine TEXT, ultima_attivita TEXT,
            durata_sec INTEGER DEFAULT 0, consegne INTEGER DEFAULT 0,
            stato TEXT DEFAULT 'in corso', segue_id INTEGER, agent_id TEXT, servizio INTEGER DEFAULT 0,
            da_fare_id INTEGER, {consumi});
        CREATE TABLE IF NOT EXISTS feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT, compito_id INTEGER NOT NULL, sessione_id INTEGER,
            esito TEXT, testo TEXT, origine TEXT, creato TEXT, letto INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS messaggi (
            id INTEGER PRIMARY KEY AUTOINCREMENT, sessione_id INTEGER NOT NULL, compito_id INTEGER,
            testo TEXT, creato TEXT, stato TEXT DEFAULT 'aperto', letto INTEGER DEFAULT 0, ripropone_id INTEGER);
        CREATE TABLE IF NOT EXISTS opzioni (
            id INTEGER PRIMARY KEY AUTOINCREMENT, messaggio_id INTEGER NOT NULL, ordine INTEGER,
            titolo TEXT, dettaglio TEXT, consigliata INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS risposte (
            id INTEGER PRIMARY KEY AUTOINCREMENT, messaggio_id INTEGER NOT NULL, sessione_id INTEGER,
            opzione_id INTEGER, testo TEXT, origine TEXT, creato TEXT, letto INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS rapporti_sessione (
            id INTEGER PRIMARY KEY AUTOINCREMENT, sessione_id INTEGER NOT NULL,
            sessioni_lette TEXT, testo TEXT, creato TEXT);
        CREATE TABLE IF NOT EXISTS file (
            id INTEGER PRIMARY KEY AUTOINCREMENT, compito_id INTEGER, sessione_id INTEGER,
            percorso TEXT, nome TEXT, tipo TEXT, dimensione INTEGER, url TEXT, creato TEXT);
        CREATE TABLE IF NOT EXISTS da_fare (
            id INTEGER PRIMARY KEY AUTOINCREMENT, titolo TEXT NOT NULL, resta TEXT, stato TEXT DEFAULT 'sospeso',
            creato TEXT, sessione_id INTEGER, messaggio_id INTEGER, compito_id INTEGER,
            rimandato TEXT, volte_rimandato INTEGER DEFAULT 0, ripresa_chiesta TEXT, ripresa_letta INTEGER DEFAULT 0,
            sessione_lavoro INTEGER, aggiornato TEXT, fine TEXT);
        CREATE TABLE IF NOT EXISTS da_fare_storia (
            id INTEGER PRIMARY KEY AUTOINCREMENT, da_fare_id INTEGER NOT NULL, quando TEXT, sessione_id INTEGER,
            tipo TEXT, testo TEXT, compito_id INTEGER, agente TEXT, origine TEXT, messaggio_id INTEGER,
            letto INTEGER DEFAULT 1, chiusi TEXT);
        CREATE TABLE IF NOT EXISTS regole (
            id INTEGER PRIMARY KEY AUTOINCREMENT, testo TEXT NOT NULL, stato TEXT DEFAULT 'attiva', origine TEXT,
            perche TEXT, sessione_id INTEGER, compito_id INTEGER, messaggio_id INTEGER, opzione_si INTEGER, opzione_no INTEGER,
            creato TEXT, aggiornato TEXT, novita TEXT, letto INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS remoto_importati (
            doc_id TEXT PRIMARY KEY, tipo TEXT, quando TEXT, importato TEXT, esito TEXT, contenuto TEXT);
        CREATE TABLE IF NOT EXISTS note_utente (
            id INTEGER PRIMARY KEY AUTOINCREMENT, sessione_id INTEGER, testo TEXT, origine TEXT, creato TEXT,
            letto INTEGER DEFAULT 0);
        """)
        if "chiusi" not in [r[1] for r in c.execute("PRAGMA table_info(da_fare_storia)")]:
            # i messaggi che una voce ha chiuso con la risposta automatica del rinvio, separati da virgola
            c.execute("ALTER TABLE da_fare_storia ADD COLUMN chiusi TEXT")
        if "da_fare_id" not in [r[1] for r in c.execute(f'PRAGMA table_info("{self.t}")')]:
            c.execute(f'ALTER TABLE "{self.t}" ADD COLUMN da_fare_id INTEGER')      # un database nato prima dei lavori da fare
        if "servizio" not in [r[1] for r in c.execute(f'PRAGMA table_info("{self.t}")')]:
            c.execute(f'ALTER TABLE "{self.t}" ADD COLUMN servizio INTEGER DEFAULT 0')
            # un database nato prima delle righe di servizio: quelle di allora si riconoscono solo dal nome dell'agente
            c.execute(f'UPDATE "{self.t}" SET servizio=1 WHERE LOWER(TRIM(agente)) IN (%s)' % ",".join("?" * len(AGENTI_DI_SERVIZIO)),
                      AGENTI_DI_SERVIZIO)
        if "nome" not in [r[1] for r in c.execute("PRAGMA table_info(sessioni)")]:
            c.execute("ALTER TABLE sessioni ADD COLUMN nome TEXT")      # un database nato prima dei nomi delle sessioni
        colonne = [r[1] for r in c.execute("PRAGMA table_info(sessioni)")]
        if "nome_origine" not in colonne:
            # un database nato prima del titolo di Claude: chi aveva dato i nomi di allora non si sa più,
            # quindi restano com'erano e il titolo della sessione di Claude non li sostituisce
            c.execute("ALTER TABLE sessioni ADD COLUMN nome_origine TEXT")
            c.execute("UPDATE sessioni SET nome_origine='prima' WHERE COALESCE(nome, '')<>''")
        if "titolo_claude" not in colonne:
            c.execute("ALTER TABLE sessioni ADD COLUMN titolo_claude TEXT")
        if "letto" not in [r[1] for r in c.execute("PRAGMA table_info(messaggi)")]:
            # un database nato prima dello stato di lettura: i messaggi già risposti o chiusi e le comunicazioni
            # delle sessioni finite nascono letti; quelli che aspettano risposta restano nuovi
            c.execute("ALTER TABLE messaggi ADD COLUMN letto INTEGER DEFAULT 0")
            c.execute("""UPDATE messaggi SET letto=1 WHERE stato IN ('risposto','chiuso') OR (stato='informativo'
                         AND sessione_id IN (SELECT id FROM sessioni WHERE fine IS NOT NULL))""")
        if "ripropone_id" not in [r[1] for r in c.execute("PRAGMA table_info(messaggi)")]:
            # il messaggio che questo ripropone (messaggio --ripropone n): il vecchio esce dalle domande da riproporre
            c.execute("ALTER TABLE messaggi ADD COLUMN ripropone_id INTEGER")
        if int(self.meta("schema") or 1) < 2:
            # fino allo schema 1 una risposta prendeva la sessione del messaggio: ora quella in cui è stata data,
            # cioè l'ultima sessione cominciata prima della risposta. Non si perde niente: la sessione del
            # messaggio resta in messaggi.sessione_id.
            c.execute("""UPDATE risposte SET sessione_id=COALESCE(
                         (SELECT MAX(s.id) FROM sessioni s WHERE s.inizio<=risposte.creato), sessione_id)""")
            c.execute("INSERT INTO meta(chiave,valore) VALUES('schema',?) ON CONFLICT(chiave) DO UPDATE SET valore=excluded.valore",
                      (str(SCHEMA),))
        c.commit()

    def q(self, sql, *a):
        return self.con.execute(sql.replace("{T}", f'"{self.t}"'), a)

    def uno(self, sql, *a):
        return self.q(sql, *a).fetchone()

    def tutti(self, sql, *a):
        return self.q(sql, *a).fetchall()

    def meta(self, chiave, base=None):
        r = self.con.execute("SELECT valore FROM meta WHERE chiave=?", (chiave,)).fetchone()
        return r[0] if r else base

    def set_meta(self, chiave, valore):
        self.con.execute("INSERT INTO meta(chiave,valore) VALUES(?,?) ON CONFLICT(chiave) DO UPDATE SET valore=excluded.valore",
                         (chiave, str(valore)))
        self.con.commit()

    def config(self):
        c = dict(CONFIG_BASE)
        try:
            c.update({k: v for k, v in json.loads(self.meta("config") or "{}").items() if k not in CHIAVI_TOLTE})
        except Exception:
            pass
        for k in CHIAVI_NUMERICHE:      # un valore salvato male non deve far cadere «stato» né la pagina
            n = numero_config(c[k])
            c[k] = CONFIG_BASE[k] if n is None else n
        return c

    def sessione(self):
        return self.uno("SELECT * FROM sessioni WHERE fine IS NULL ORDER BY id DESC LIMIT 1")

    def sessione_o_esci(self):
        s = self.sessione()
        if not s:
            esci("Nessuna sessione aperta. Esegui prima il comando: apri")
        return s

    def compito(self, cid):
        r = self.uno("SELECT * FROM {T} WHERE id=?", cid)
        if not r:
            esci(f"Il compito {cid} non esiste.")
        return r

    def lavoro(self, lid):
        r = self.uno("SELECT * FROM da_fare WHERE id=?", lid)
        if not r:
            esci(f"Il lavoro da fare {lid} non esiste. L'elenco: da-fare --tutti")
        return r

    def regola(self, rid):
        r = self.uno("SELECT * FROM regole WHERE id=?", rid)
        if not r:
            esci(f"La regola {rid} non esiste. L'elenco: regole --tutte")
        return r

    def marcatore(self, tipo, n):
        return f"PANNELLO-{self.meta('uid')}-{tipo}{n}"

    def detta(self, sid):
        """Il nome di una sessione, da scrivere dopo il suo numero: « «Relazione trimestrale»». Niente se non ha un nome."""
        r = self.uno("SELECT nome FROM sessioni WHERE id=?", sid) if sid else None
        return f" «{r['nome']}»" if r and r["nome"] else ""

    def nome_progetto(self):
        """Il nome del progetto: il nome della cartella sul PC, com'è adesso."""
        return self.prog.name or str(self.prog)


# ---------------------------------------------------------------- prezzi e trascrizioni

def prezzo(modello, extra=None):
    m = (modello or "").lower()
    tab = dict(PREZZI)
    tab.update(extra or {})
    if m in tab:
        return tuple(tab[m])
    for k in sorted(tab, key=len, reverse=True):
        # dopo la chiave solo la data: «claude-fable-5-20260101» è Fable 5, non Fable 5.2
        if re.fullmatch(re.escape(k.lower()) + r"-\d{8}", m):
            return tuple(tab[k])
    for parola, k in FAMIGLIE:
        if parola in m:
            return tuple(tab[k])
    return None


def conto_chiamata(modello, u, extra=None):
    """Una chiamata al modello: token, token calcolati e costo in dollari."""
    inp = u.get("input_tokens") or 0
    out = u.get("output_tokens") or 0
    letti = u.get("cache_read_input_tokens") or 0
    cc = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
    w5, w1 = cc.get("ephemeral_5m_input_tokens"), cc.get("ephemeral_1h_input_tokens")
    if w5 is None and w1 is None:
        w5, w1 = u.get("cache_creation_input_tokens") or 0, 0
    w5, w1 = w5 or 0, w1 or 0
    p = prezzo(modello, extra)
    p_in, p_out, p_let = p if p else (1.0, 5.0, 0.1)
    if "haiku-5-5" in (modello or "") and inp + letti + w5 + w1 > 100000:
        p_in, p_out, p_let = p_in * 5, p_out * 5, p_let * 5
    equivalenti = inp + out + letti * (p_let / p_in) + w5 * SCRITTURA_5M + w1 * SCRITTURA_1H
    costo = 0.0
    if p:
        costo = (inp * p_in + out * p_out + letti * p_let + w5 * p_in * SCRITTURA_5M + w1 * p_in * SCRITTURA_1H) / 1e6
    return {"input": inp, "output": out, "letti": letti, "scritti": w5 + w1,
            "equivalenti": equivalenti, "costo": costo, "contesto": inp + letti + w5 + w1}


def leggi_trascrizione(percorso, da=None, a=None, extra=None):
    """Somma i consumi di una trascrizione .jsonl di Claude Code."""
    chiamate, ordine = {}, []
    primo_utente = ultimo_testo = consegnato = effort = claude_sessione = agent_id = ultimo_stop = titolo = titolo_ai = None
    primo_ts = ultimo_ts = prec = None
    durata = 0.0
    with open(percorso, encoding="utf-8", errors="replace") as f:
        for riga in f:
            if riga.startswith('{"type":"api-request') or len(riga) < 3:
                continue
            try:
                r = json.loads(riga)
            except Exception:
                continue
            if not isinstance(r, dict):
                continue
            tipo = r.get("type")
            if tipo == "custom-title" and isinstance(r.get("customTitle"), str):
                titolo = r["customTitle"]      # il titolo della sessione di Claude: vale l'ultimo
                continue
            if tipo == "ai-title" and isinstance(r.get("aiTitle"), str):
                titolo_ai = r["aiTitle"]       # il titolo che Claude dà da solo: vale se nessuno l'ha dato a mano
                continue
            if tipo not in ("assistant", "user"):
                continue
            ts = r.get("timestamp")
            if da and ts and ts < da:
                continue
            if a and ts and ts > a:
                continue
            d = da_iso(ts)
            if d:
                primo_ts = primo_ts or ts
                if prec:
                    passo = (d - prec).total_seconds()
                    if 0 < passo < 600:      # pause più lunghe di 10 minuti: l'agente aspettava
                        durata += passo
                prec, ultimo_ts = d, ts
            claude_sessione = r.get("sessionId") or claude_sessione
            agent_id = r.get("agentId") or agent_id
            m = r.get("message") if isinstance(r.get("message"), dict) else {}      # una riga rovinata non fa cadere niente
            if tipo == "user":
                ultimo_stop = None           # dopo l'ultima risposta è arrivato altro: l'agente lavora ancora
                if primo_utente is None:
                    c = m.get("content")
                    if isinstance(c, str):
                        primo_utente = c
                    elif isinstance(c, list):
                        pezzi = [b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text"]
                        if pezzi:
                            primo_utente = "\n".join(pezzi)
                continue
            if not m.get("model") or m.get("model") == "<synthetic>":
                continue
            mid = m.get("id") or r.get("uuid")
            if mid not in chiamate:
                ordine.append(mid)
            chiamate[mid] = (m["model"], m.get("usage") if isinstance(m.get("usage"), dict) else {})
            ultimo_stop = m.get("stop_reason")
            effort = r.get("effort") or effort
            for b in m.get("content") or []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text" and (b.get("text") or "").strip():
                    ultimo_testo = b["text"]
                elif b.get("type") == "tool_use" and b.get("name") == "SubagentHandback":
                    consegnato = (b.get("input") or {}).get("message") or consegnato
    tot = {"input": 0, "output": 0, "letti": 0, "scritti": 0, "equivalenti": 0.0, "costo": 0.0}
    riletture, contesto, modello = 0, 0, None
    for mid in ordine:
        modello, u = chiamate[mid]
        c = conto_chiamata(modello, u, extra)
        for k in tot:
            tot[k] += c[k]
        if c["letti"] > 0:
            riletture += 1
        contesto = c["contesto"] + c["output"]
    tot.update({"riletture": riletture, "contesto": contesto, "modello": modello, "effort": effort,
                "inizio": primo_ts, "ultima": ultimo_ts, "durata": int(durata),
                "testo_compito": primo_utente, "testo_output": consegnato or ultimo_testo,
                "claude_sessione": claude_sessione, "agent_id": agent_id, "chiamate": len(ordine), "titolo": titolo or titolo_ai,
                # finito: ha restituito il rapporto con SubagentHandback oppure, dove quello strumento non c'è,
                # la sua ultima riga è una risposta che chiude il turno
                "finito": bool(consegnato) or ultimo_stop == "end_turn"})
    return tot


def primo_messaggio(percorso, righe=40):
    """Il testo del primo messaggio dell'utente: è il brief dato all'agente."""
    try:
        with open(percorso, encoding="utf-8", errors="replace") as f:
            for i, riga in enumerate(f):
                if i >= righe:
                    break
                if riga.startswith('{"type":"api-request'):
                    continue
                try:
                    r = json.loads(riga)
                except Exception:
                    continue
                if isinstance(r, dict) and r.get("type") == "user" and isinstance(r.get("message"), dict):
                    c = r["message"].get("content")
                    if isinstance(c, str):
                        return c
                    if isinstance(c, list):
                        return "\n".join(b.get("text", "") for b in c if isinstance(b, dict))
    except OSError:
        pass
    return ""


def radice_trascrizioni():
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(base) if base else Path.home() / ".claude") / "projects"


def trascrizione_di(claude_id):
    """La trascrizione principale di una sessione di Claude, dal suo identificativo; None se non c'è."""
    if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z_-]{7,80}", claude_id or ""):
        return None
    trovate = []
    try:
        for prog in radice_trascrizioni().iterdir():
            f = prog / f"{claude_id}.jsonl"
            if f.is_file():
                trovate.append(f)
    except OSError:
        pass
    return max(trovate, key=lambda f: f.stat().st_mtime) if trovate else None


def titolo_da_file(percorso):
    """L'ultimo titolo della sessione di Claude scritto nella trascrizione: righe «custom-title» (dato a mano) e, se non
    ce ne sono, righe «ai-title» (dato da Claude). None se non c'è."""
    titolo = titolo_ai = None
    try:
        with open(percorso, encoding="utf-8", errors="replace") as f:
            for riga in f:
                if '"custom-title"' not in riga and '"ai-title"' not in riga:
                    continue
                try:
                    r = json.loads(riga)
                except Exception:
                    continue
                if not isinstance(r, dict):
                    continue
                if r.get("type") == "custom-title" and isinstance(r.get("customTitle"), str):
                    titolo = r["customTitle"]
                elif r.get("type") == "ai-title" and isinstance(r.get("aiTitle"), str):
                    titolo_ai = r["aiTitle"]
    except OSError:
        return None
    return titolo or titolo_ai


def applica_titolo(db, sid, titolo):
    """Il titolo della sessione di Claude diventa il nome della sessione, se nessuno l'ha dato a mano
    (l'utente, o un database di prima). Ritorna True se il nome è cambiato."""
    titolo = pulisci_nome(titolo)
    s = db.uno("SELECT nome, nome_origine, titolo_claude FROM sessioni WHERE id=?", sid) if titolo else None
    if not s:
        return False
    if s["titolo_claude"] != titolo:
        db.q("UPDATE sessioni SET titolo_claude=? WHERE id=?", titolo, sid)
    cambiato = s["nome_origine"] not in ORIGINI_PROTETTE and (s["nome"] != titolo or s["nome_origine"] != "claude")
    if cambiato:
        db.q("UPDATE sessioni SET nome=?, nome_origine='claude' WHERE id=?", titolo, sid)
    db.con.commit()
    return cambiato and s["nome"] != titolo


_SCARTATI = set()      # trascrizioni di agenti già guardate, che non sono di questo pannello
_TENTATIVI = {}        # ricerche della trascrizione principale, per sessione


def _candidati_agenti(db, sessione):
    """Trascrizioni di agenti toccate dopo l'inizio della sessione."""
    inizio = da_iso(sessione["inizio"])
    soglia = (inizio.timestamp() - 120) if inizio else 0
    radice = radice_trascrizioni()
    if sessione["trascrizione"]:
        cartelle = [Path(sessione["trascrizione"]).with_suffix("") / "subagents"]
    else:
        cartelle = []
        try:
            for prog in radice.iterdir():
                if not prog.is_dir():
                    continue
                for sess in prog.iterdir():
                    sub = sess / "subagents"
                    if sess.is_dir() and sub.is_dir() and sub.stat().st_mtime >= soglia:
                        cartelle.append(sub)
        except OSError:
            pass
    for sub in cartelle:
        try:
            for f in sub.glob("agent-*.jsonl"):
                if str(f) not in _SCARTATI and f.stat().st_mtime >= soglia:
                    yield f
        except OSError:
            continue


def _trova_principale(db, sessione):
    """Cerca la trascrizione della chat principale: contiene la riga stampata da «apri»."""
    sid = sessione["id"]
    if _TENTATIVI.get(sid, 0) >= 6:
        return None
    _TENTATIVI[sid] = _TENTATIVI.get(sid, 0) + 1
    diretta = trascrizione_di(sessione["claude_sessione"])      # «apri» ha preso l'identificativo da Claude Code
    if diretta:
        return diretta
    marcatore = db.marcatore("S", sid)
    inizio = da_iso(sessione["inizio"])
    soglia = (inizio.timestamp() - 120) if inizio else 0
    try:
        for prog in radice_trascrizioni().iterdir():
            if not prog.is_dir():
                continue
            for f in prog.glob("*.jsonl"):
                if f.stat().st_mtime < soglia:
                    continue
                with open(f, encoding="utf-8", errors="replace") as fh:
                    for riga in fh:
                        if marcatore in riga:
                            return f
    except OSError:
        pass
    return None


def sincronizza(db):
    """Aggiorna consumi, compito intero e output intero dalle trascrizioni. Ritorna quanti compiti ha toccato."""
    extra = {}
    try:
        extra = json.loads(db.meta("prezzi") or "{}")
    except Exception:
        pass
    sessione = db.sessione()
    toccati = 0
    aperti = db.tutti("SELECT * FROM {T} WHERE stato IN ('in corso','consegnato','in correzione') OR "
                      "(trascrizione IS NOT NULL AND trascr_mtime IS NULL)")
    if sessione:
        ids = {r["id"] for r in aperti}
        aperti += [r for r in db.tutti("SELECT * FROM {T} WHERE sessione_id=?", sessione["id"]) if r["id"] not in ids]
    senza = [r for r in aperti if not r["trascrizione"]]
    if senza and sessione:
        attesi = {db.marcatore("C", r["id"]): r["id"] for r in senza}
        for f in _candidati_agenti(db, sessione):
            testo = primo_messaggio(f)
            trovato = next((cid for m, cid in attesi.items() if re.search(re.escape(m) + r"(?!\d)", testo)), None)
            if trovato is None:
                if testo:
                    _SCARTATI.add(str(f))
                continue
            db.q("UPDATE {T} SET trascrizione=?, trascr_mtime=NULL WHERE id=?", str(f), trovato)
            db.con.commit()
            if not sessione["trascrizione"]:
                principale = f.parent.parent.with_suffix(".jsonl")
                if principale.exists():
                    db.q("UPDATE sessioni SET trascrizione=? WHERE id=?", str(principale), sessione["id"])
                    db.con.commit()
                    sessione = db.sessione()
        aperti = db.tutti("SELECT * FROM {T} WHERE id IN (%s)" % ",".join(str(r["id"]) for r in aperti)) if aperti else []
    for r in aperti:
        f = r["trascrizione"]
        if not f or not os.path.exists(f):
            continue
        mt = os.path.getmtime(f)
        if r["trascr_mtime"] == mt:
            continue
        t = leggi_trascrizione(f, extra=extra)
        db.q("""UPDATE {T} SET token_input=?, token_output=?, token_cache_letti=?, token_cache_scritti=?,
                riletture_cache=?, token_equivalenti=?, costo_usd=?, contesto_token=?, trascr_mtime=?,
                modello=COALESCE(?, modello), effort=COALESCE(?, effort), inizio=COALESCE(?, inizio),
                ultima_attivita=?, durata_sec=?, compito_intero=COALESCE(?, compito_intero),
                output_intero=COALESCE(?, output_intero), agent_id=COALESCE(?, agent_id) WHERE id=?""",
             t["input"], t["output"], t["letti"], t["scritti"], t["riletture"], t["equivalenti"], t["costo"],
             t["contesto"], mt, t["modello"], t["effort"], t["inizio"], t["ultima"], t["durata"],
             t["testo_compito"], t["testo_output"], t["agent_id"], r["id"])
        if r["servizio"] and t["finito"] and r["stato"] in STATI_APERTI:
            # un agente di servizio che ha finito senza registrare la consegna (con consegna la riga si chiude subito;
            # l'agente-rapporto salva con «rapporto»): la riga si chiude quando la trascrizione dice che ha finito.
            # Non conta come consegna: «consegne» resta com'è e «stato» la mostra «chiuso senza consegna»
            db.q("""UPDATE {T} SET stato='chiuso', consegna=COALESCE(consegna, ?), fine=?,
                    output_sintetico=COALESCE(NULLIF(output_sintetico, ''), ?) WHERE id=?""",
                 t["ultima"], t["ultima"], _accorcia(" ".join((t["testo_output"] or "").split()), 400), r["id"])
        toccati += 1
    if sessione:
        f = sessione["trascrizione"]
        if not f:
            trovata = _trova_principale(db, sessione)
            if trovata:
                f = str(trovata)
                db.q("UPDATE sessioni SET trascrizione=? WHERE id=?", f, sessione["id"])
        if f and os.path.exists(f):
            mt = os.path.getmtime(f)
            if sessione["trascr_mtime"] != mt:
                t = leggi_trascrizione(f, da=sessione["inizio"][:19], extra=extra)
                db.q("""UPDATE sessioni SET token_input=?, token_output=?, token_cache_letti=?, token_cache_scritti=?,
                        riletture_cache=?, token_equivalenti=?, costo_usd=?, contesto_token=?, trascr_mtime=?,
                        modello=COALESCE(?, modello), claude_sessione=COALESCE(?, claude_sessione) WHERE id=?""",
                     t["input"], t["output"], t["letti"], t["scritti"], t["riletture"], t["equivalenti"], t["costo"],
                     t["contesto"], mt, t["modello"], t["claude_sessione"], sessione["id"])
                applica_titolo(db, sessione["id"], t["titolo"])
    db.con.commit()
    return toccati


# ---------------------------------------------------------------- dati per la pagina

def _riga(r):
    return {k: r[k] for k in r.keys()}


def riassunto_sessione(db, s):
    a = db.uno("""SELECT COUNT(*) n, COALESCE(SUM(token_input),0) ti, COALESCE(SUM(token_output),0) tu,
                  COALESCE(SUM(token_cache_letti),0) cl, COALESCE(SUM(token_cache_scritti),0) cs,
                  COALESCE(SUM(token_equivalenti),0) eq, COALESCE(SUM(costo_usd),0) co
                  FROM {T} WHERE sessione_id=?""", s["id"])
    # nuovi come nella pagina: mai aperti, oppure ancora in attesa di risposta
    m = db.uno("""SELECT COUNT(*) n, COALESCE(SUM(CASE WHEN stato='aperto' OR COALESCE(letto, 0)=0 THEN 1 ELSE 0 END), 0) nuovi
                  FROM messaggi WHERE sessione_id=?""", s["id"])
    return {
        "id": s["id"], "nome": s["nome"], "nome_origine": s["nome_origine"], "titolo_claude": s["titolo_claude"],
        "in_corso": s["fine"] is None, "messaggi": m["n"], "messaggi_nuovi": m["nuovi"],
        "inizio": s["inizio"], "fine": s["fine"], "agenti": a["n"],
        "token": a["ti"] + a["tu"] + (s["token_input"] or 0) + (s["token_output"] or 0),
        "token_cache": a["cl"] + a["cs"] + (s["token_cache_letti"] or 0) + (s["token_cache_scritti"] or 0),
        "token_equivalenti": round(a["eq"] + (s["token_equivalenti"] or 0)),
        "costo": round(a["co"] + (s["costo_usd"] or 0), 4),
        "orchestratore": {
            "modello": s["modello"], "token_input": s["token_input"], "token_output": s["token_output"],
            "token_cache_letti": s["token_cache_letti"], "token_cache_scritti": s["token_cache_scritti"],
            "riletture_cache": s["riletture_cache"], "token_equivalenti": round(s["token_equivalenti"] or 0),
            "costo_usd": round(s["costo_usd"] or 0, 4),
            "trovata": bool(s["trascrizione"]),
        },
        "rapporti": [_riga(r) for r in db.tutti("SELECT id, sessioni_lette, testo, creato FROM rapporti_sessione WHERE sessione_id=? ORDER BY id", s["id"])],
    }


CAMPI_COMPITO = ("id sessione_id servizio agente modello effort compito_sintetico output_sintetico punti_chiave tappeto creato inizio "
                 "consegna fine ultima_attivita durata_sec consegne stato segue_id token_input token_output "
                 "token_cache_letti token_cache_scritti riletture_cache token_equivalenti costo_usd").split()


def compiti_sessione(db, sid):
    fb, fl = {}, {}
    for r in db.tutti("SELECT * FROM feedback WHERE sessione_id=? OR compito_id IN (SELECT id FROM {T} WHERE sessione_id=?) ORDER BY id", sid, sid):
        fb.setdefault(r["compito_id"], []).append(_riga(r))
    for r in db.tutti("SELECT id, compito_id, nome, tipo, dimensione, url, percorso FROM file WHERE compito_id IN (SELECT id FROM {T} WHERE sessione_id=?) ORDER BY id", sid):
        f = _riga(r)
        try:
            f["v"] = os.stat(r["percorso"]).st_mtime_ns // 1000000      # cambia se il file viene rigenerato: la pagina lo riscarica
        except OSError:
            f["v"] = 0
        fl.setdefault(r["compito_id"], []).append(f)
    continuati = {r[0] for r in db.tutti("SELECT DISTINCT segue_id FROM {T} WHERE segue_id IS NOT NULL")}
    out = []
    for r in db.tutti("SELECT * FROM {T} WHERE sessione_id=? ORDER BY COALESCE(consegna, '9999') , id", sid):
        c = {k: r[k] for k in CAMPI_COMPITO}
        c["token_equivalenti"] = round(c["token_equivalenti"] or 0)
        c["costo_usd"] = round(c["costo_usd"] or 0, 4)
        c["agganciato"] = bool(r["trascrizione"])
        c["continuato"] = r["id"] in continuati
        c["feedback"] = fb.get(r["id"], [])
        c["file"] = fl.get(r["id"], [])
        out.append(c)
    return out


def messaggi_json(db, sid=None):
    filtro, arg = ("WHERE m.sessione_id=?", (sid,)) if sid else ("", ())
    ms = [_riga(r) for r in db.tutti(f"SELECT m.* FROM messaggi m {filtro} ORDER BY m.id", *arg)]
    if not ms:
        return ms
    ids = ",".join(str(m["id"]) for m in ms)
    opz, risp = {}, {}
    for r in db.tutti(f"SELECT * FROM opzioni WHERE messaggio_id IN ({ids}) ORDER BY messaggio_id, ordine"):
        opz.setdefault(r["messaggio_id"], []).append(_riga(r))
    for r in db.tutti(f"SELECT * FROM risposte WHERE messaggio_id IN ({ids}) ORDER BY id"):
        risp.setdefault(r["messaggio_id"], []).append(_riga(r))
    proposte = {r["messaggio_id"]: r["id"] for r in db.tutti("SELECT id, messaggio_id FROM regole WHERE messaggio_id IS NOT NULL")}
    for m in ms:
        m["regola_id"] = proposte.get(m["id"])      # il messaggio propone una regola: il suo numero
        m["opzioni"] = opz.get(m["id"], [])
        m["risposte"] = risp.get(m["id"], [])
    return ms


def da_fare_del_messaggio(db, messaggio_id):
    """Il lavoro da fare in cui il messaggio è stato mandato («Lo facciamo dopo»); None se non c'è."""
    r = db.uno("""SELECT da_fare_id FROM da_fare_storia WHERE messaggio_id=? AND tipo IN ('nato','rimandato')
                  ORDER BY id DESC LIMIT 1""", messaggio_id)
    return r["da_fare_id"] if r else None


def lavoro_del_messaggio(db, messaggio_id):
    """Il lavoro da fare a cui appartiene un messaggio: quello del suo compito. Una riproposta (messaggio --ripropone n)
    prende il posto della domanda vecchia: senza un compito del lavoro, vale il lavoro della vecchia, o quello in cui la
    vecchia è stata mandata con «Lo facciamo dopo». None se non c'è."""
    mid, visti = messaggio_id, set()
    while mid and mid not in visti:
        visti.add(mid)
        m = db.uno("""SELECT m.ripropone_id, c.da_fare_id FROM messaggi m LEFT JOIN {T} c ON c.id=m.compito_id
                      WHERE m.id=?""", mid)
        if not m:
            return None
        if m["da_fare_id"]:
            return m["da_fare_id"]
        if mid != messaggio_id:
            lid = da_fare_del_messaggio(db, mid)
            if lid:
                return lid
        mid = m["ripropone_id"]
    return None


def lavoro_fatto(db, lid):
    """Il numero del lavoro se è già fatto, se no None. Un lavoro fatto non si riapre con «Lo facciamo dopo»."""
    return lid if lid and db.uno("SELECT 1 FROM da_fare WHERE id=? AND stato='fatto'", lid) else None


def da_fare_json(db):
    """Tutti i lavori da fare, ognuno con la sua storia (la pagina la mostra in «Già fatto»)."""
    storia, compiti = {}, {}
    # in ordine di data: una consegna portata dentro dopo, con la sua data, sta al suo posto
    for v in db.tutti("""SELECT id, da_fare_id, quando, sessione_id, tipo, testo, compito_id, agente, origine, messaggio_id, chiusi
                         FROM da_fare_storia ORDER BY quando, id"""):
        d = _riga(v)
        d["messaggi_chiusi"] = numeri_chiusi(d.pop("chiusi"))
        storia.setdefault(d.pop("da_fare_id"), []).append(d)
    for r in db.tutti("SELECT id, da_fare_id FROM {T} WHERE da_fare_id IS NOT NULL ORDER BY id"):
        compiti.setdefault(r["da_fare_id"], []).append(r["id"])
    # ciò che l'utente ha scritto su un lavoro (nascita, rinvio, nota) e l'orchestratore non ha ancora letto con «novita»
    non_lette = {r[0] for r in db.tutti("SELECT DISTINCT da_fare_id FROM da_fare_storia WHERE letto=0")}
    out = []
    for l in db.tutti("SELECT * FROM da_fare ORDER BY id DESC"):
        out.append({"da_leggere": l["id"] in non_lette or bool(l["ripresa_chiesta"] and not l["ripresa_letta"]),
                    "id": l["id"], "titolo": l["titolo"], "resta": l["resta"], "stato": l["stato"], "creato": l["creato"],
                    "sessione_id": l["sessione_id"], "messaggio_id": l["messaggio_id"], "compito_id": l["compito_id"],
                    "rimandato": l["rimandato"], "volte_rimandato": l["volte_rimandato"] or 0,
                    "richiesta_ripresa": bool(l["ripresa_chiesta"]), "richiesta_ripresa_quando": l["ripresa_chiesta"],
                    "sessione_lavoro": l["sessione_lavoro"], "fine": l["fine"],
                    "compiti": compiti.get(l["id"], []), "storia": storia.get(l["id"], [])})
    return out


def stato_json(db, aperte=()):
    cfg = db.config()
    corrente = db.sessione()
    legati = {r["id"]: r["da_fare_id"] for r in db.tutti("SELECT id, da_fare_id FROM {T} WHERE da_fare_id IS NOT NULL")}
    sessioni = []
    for s in db.tutti("SELECT * FROM sessioni ORDER BY id DESC"):
        r = riassunto_sessione(db, s)
        if s["id"] in aperte or (corrente and s["id"] == corrente["id"]):
            r["compiti"] = compiti_sessione(db, s["id"])
            for c in r["compiti"]:
                c["da_fare_id"] = legati.get(c["id"])
        sessioni.append(r)
    messaggi = messaggi_json(db)
    mandati = {r["messaggio_id"]: r["da_fare_id"] for r in db.tutti(
        "SELECT messaggio_id, da_fare_id FROM da_fare_storia WHERE messaggio_id IS NOT NULL AND tipo IN ('nato','rimandato') ORDER BY id")}
    fatti = {r["id"] for r in db.tutti("SELECT id FROM da_fare WHERE stato='fatto'")}
    for m in messaggi:
        m["da_fare_id"] = mandati.get(m["id"])      # già mandato nei «Da fare»: il numero del lavoro
        # il lavoro a cui appartiene il suo compito (o la domanda che ripropone), se c'è e non è fatto: «Rimanda il lavoro n»
        lid = legati.get(m["compito_id"]) or (lavoro_del_messaggio(db, m["id"]) if m.get("ripropone_id") else None)
        m["lavoro_id"] = lid if lid not in fatti else None
    da_fare = da_fare_json(db)
    regole = regole_json(db)
    return {
        "progetto": db.nome_progetto(), "cartella": str(db.prog), "tabella": db.t,
        "messaggi_nuovi": sum(s["messaggi_nuovi"] for s in sessioni),
        "sessione_corrente": corrente["id"] if corrente else None,
        "config": cfg,
        "sessioni": sessioni, "messaggi": messaggi,
        "da_fare": da_fare, "da_fare_sospesi": sum(1 for l in da_fare if l["stato"] == "sospeso"),
        "regole": regole, "regole_attive": sum(1 for r in regole if r["stato"] == "attiva"),
        "regole_proposte": sum(1 for r in regole if r["stato"] == "proposta"),
        # note libere dell'utente all'orchestratore (le ultime 50) e lo stato del lavoro da remoto
        "note": [dict(_riga(r), da_leggere=not r["letto"]) for r in db.tutti("SELECT * FROM note_utente ORDER BY id DESC LIMIT 50")],
        "remoto": {"attivo": remoto_acceso(db)},
    }


# ---------------------------------------------------------------- scritture condivise

def salva_risposta(db, messaggio_id, testo, opzione_id=None, origine="pagina", letto=0, commit=True, quando=None):
    m = db.uno("SELECT * FROM messaggi WHERE id=?", messaggio_id)
    if not m:
        return None
    if opzione_id and not db.uno("SELECT 1 FROM opzioni WHERE id=? AND messaggio_id=?", opzione_id, messaggio_id):
        opzione_id = None
    if not opzione_id and not (testo or "").strip():
        return None      # niente da salvare: l'opzione non è di questo messaggio e il testo è vuoto
    # la risposta conta nella sessione in cui è data: quella aperta, o l'ultima se non ce n'è una aperta
    s = db.sessione() or db.uno("SELECT id FROM sessioni ORDER BY id DESC LIMIT 1")
    cur = db.q("INSERT INTO risposte(messaggio_id, sessione_id, opzione_id, testo, origine, creato, letto) VALUES(?,?,?,?,?,?,?)",
               messaggio_id, s["id"] if s else m["sessione_id"], opzione_id, (testo or "").strip(), origine, quando or adesso(), letto)
    # una risposta si salva su un messaggio di qualunque stato. Solo quello che la aspettava diventa «risposto»:
    # una comunicazione resta una comunicazione, un messaggio già risposto o chiuso resta com'è. Chi risponde lo ha letto
    db.q("UPDATE messaggi SET stato=CASE WHEN stato='aperto' THEN 'risposto' ELSE stato END, letto=1 WHERE id=?", messaggio_id)
    regola_dalla_risposta(db, messaggio_id, opzione_id, letto)
    if commit:
        db.con.commit()
    return cur.lastrowid


def segna_letto(db, messaggio_id):
    """L'utente ha aperto il messaggio nella pagina. Ritorna False se il messaggio non esiste."""
    n = db.q("UPDATE messaggi SET letto=1 WHERE id=?", messaggio_id).rowcount
    db.con.commit()
    return bool(n)


# ---- regole dell'utente

def pulisci_regola(t):
    return " ".join((t or "").replace("**", "").split())


def _impronta_regola(t):
    """Il testo di una regola per i confronti: minuscolo, senza punteggiatura."""
    return " ".join(re.sub(r"[^\w\s]", " ", (t or "").casefold()).split())


def regola_uguale(db, testo, escludi=0):
    """La regola con lo stesso testo, qualunque sia il suo stato; prima quelle attive. None se non c'è."""
    chiave = _impronta_regola(testo)
    righe = [r for r in db.tutti("SELECT * FROM regole WHERE id<>? ORDER BY id DESC", escludi) if _impronta_regola(r["testo"]) == chiave]
    return min(righe, key=lambda r: STATI_REGOLA.index(r["stato"])) if righe else None


def regola_simile(db, testo):
    """La regola che dice quasi la stessa cosa, anche se tolta o rifiutata. None se non c'è."""
    chiave, trovata, quanto = _impronta_regola(testo), None, REGOLA_SIMILE
    for r in db.tutti("SELECT * FROM regole ORDER BY id"):
        x = difflib.SequenceMatcher(None, chiave, _impronta_regola(r["testo"])).ratio()
        if x >= quanto:
            trovata, quanto = r, x
    return trovata


def errore_regola(testo):
    """Perché questo testo non può essere una regola; None se va bene. Una regola lunga non si taglia: si rifiuta."""
    if not testo:
        return "scrivi la regola"
    if len(testo) > LUNGHEZZA_REGOLA:
        return f"la regola è troppo lunga ({len(testo)} caratteri, al massimo {LUNGHEZZA_REGOLA}): accorciala o dividila in due"
    return None


def nuova_regola(db, testo, origine, letto=1, stato="attiva", perche=None, compito_id=None):
    ora = adesso()
    return db.q("""INSERT INTO regole(testo, stato, origine, perche, sessione_id, compito_id, creato, aggiornato, novita, letto)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""", testo, stato, origine, perche, _sessione_ora(db), compito_id, ora, ora,
                "aggiunta", letto).lastrowid


def aggiungi_regola(db, testo, origine, letto=1):
    """L'utente vuole una regola. Se c'è già con le stesse parole non nasce un doppione: se era una proposta, tolta o
    rifiutata, torna attiva. Non chiude la transazione. Ritorna (numero, «nuova» | «gia» | «riattivata»)."""
    _blocca(db)
    r = regola_uguale(db, testo)
    if r and r["stato"] == "attiva":
        return r["id"], "gia"
    if r:
        decidi_regola(db, r, "accetta" if r["stato"] == "proposta" else "rimetti", letto, testo)
        return r["id"], "riattivata"
    return nuova_regola(db, testo, origine, letto), "nuova"


# azione → (stati da cui si può fare, stato nuovo, come la racconta «novita»)
AZIONI_REGOLA = {"accetta": (("proposta",), "attiva", "accettata"), "rifiuta": (("proposta",), "rifiutata", "rifiutata"),
                 "togli": (("attiva",), "tolta", "tolta"), "rimetti": (("tolta", "rifiutata"), "attiva", "rimessa")}


def decidi_regola(db, r, azione, letto=1, testo=None, dal_messaggio=False):
    """Accetta, rifiuta, toglie o rimette una regola; «testo» la riscrive nello stesso momento. Se c'era un messaggio che
    la proponeva, riceve la risposta corrispondente e non resta in attesa. Non chiude la transazione. False se da quello
    stato non si può."""
    da, stato, detta = AZIONI_REGOLA[azione]
    if r["stato"] not in da:
        return False
    db.q("UPDATE regole SET stato=?, testo=COALESCE(?, testo), aggiornato=?, novita=?, letto=? WHERE id=?",
         stato, testo or None, adesso(), detta, letto, r["id"])
    if r["messaggio_id"] and not dal_messaggio and azione in ("accetta", "rifiuta"):
        # la novità la racconta la regola: la risposta nasce già letta
        db.q("INSERT INTO risposte(messaggio_id, sessione_id, opzione_id, testo, origine, creato, letto) VALUES(?,?,?,?,?,?,1)",
             r["messaggio_id"], _sessione_ora(db), r["opzione_si"] if azione == "accetta" else r["opzione_no"],
             "" if letto else "Deciso nella scheda «Regole».", "chat" if letto else "pagina", adesso())
        db.q("UPDATE messaggi SET stato=CASE WHEN stato='aperto' THEN 'risposto' ELSE stato END, letto=1 WHERE id=?", r["messaggio_id"])
    return True


def regola_dalla_risposta(db, messaggio_id, opzione_id, letto):
    """La risposta a un messaggio che propone una regola la decide da sola: con «Sì» diventa attiva, con «No» rifiutata.
    Vale anche se l'utente ci ripensa. Una risposta senza opzione non decide: la legge l'orchestratore."""
    r = db.uno("SELECT * FROM regole WHERE messaggio_id=?", messaggio_id) if opzione_id else None
    if not r:
        return
    if opzione_id == r["opzione_si"]:
        azione = "accetta" if r["stato"] == "proposta" else "rimetti"
    else:
        azione = "rifiuta" if r["stato"] == "proposta" else "togli"
    decidi_regola(db, r, azione, letto, dal_messaggio=True)


def riscrivi_regola(db, rid, testo, letto=1):
    # se l'utente l'ha appena aggiunta o accettata e l'orchestratore non l'ha letta, per lui è ancora quella la novità
    db.q("UPDATE regole SET testo=?, aggiornato=?, novita=CASE WHEN letto=0 THEN novita ELSE 'cambiata' END, letto=? WHERE id=?",
         testo, adesso(), letto, rid)


def regole_json(db):
    """Tutte le regole per la pagina: attive e proposte in ordine, poi le altre dalla più recente."""
    return [{"id": r["id"], "testo": r["testo"], "stato": r["stato"], "origine": r["origine"], "perche": r["perche"],
             "sessione_id": r["sessione_id"], "compito_id": r["compito_id"], "messaggio_id": r["messaggio_id"],
             "creato": r["creato"], "aggiornato": r["aggiornato"], "da_leggere": not r["letto"]}
            for r in db.tutti("""SELECT * FROM regole ORDER BY CASE WHEN stato IN ('attiva','proposta') THEN 0 ELSE 1 END,
                                 CASE WHEN stato IN ('attiva','proposta') THEN id ELSE -id END""")]


def stampa_regole(db, rifiutate=False):
    """Le regole attive, intere: le stampano apri, stato e novita, così l'orchestratore le ha davanti sempre, anche dopo
    una compattazione. Poi le proposte che aspettano e, con «rifiutate», ciò che l'utente non vuole."""
    attive = db.tutti("SELECT id, testo FROM regole WHERE stato='attiva' ORDER BY id")
    if attive:
        print(f"REGOLE DELL'UTENTE, valgono in ogni sessione di questa cartella: {len(attive)}")
        for r in attive:
            print(f"  R{r['id']}. {r['testo']}")
    proposte = db.tutti("SELECT id, testo FROM regole WHERE stato='proposta' ORDER BY id")
    if proposte:
        print("Proposte di regola che aspettano l'utente (non valgono ancora, non riproporle): "
              + "; ".join(f"R{r['id']} «{_accorcia(r['testo'], 80)}»" for r in proposte) + ".")
    no = db.tutti("SELECT id, testo FROM regole WHERE stato IN ('rifiutata','tolta') ORDER BY aggiornato DESC LIMIT 15") if rifiutate else []
    if no:
        print("Regole rifiutate o tolte dall'utente (non valgono, non riproporle): "
              + "; ".join(f"R{r['id']} «{_accorcia(r['testo'], 80)}»" for r in no) + ".")


def riga_regole_brief(db):
    """La riga che l'orchestratore mette nel brief: l'agente legge le regole da solo, sempre nell'ultima versione."""
    fuori = any(t == db.prog for t in _RISALITO.values())
    comando = f'python "{db.prog / "pannello" / "pannello.py"}" regole' if fuori else "python pannello/pannello.py regole"
    return (f"Prima di iniziare esegui `{comando}`: sono le regole dell'utente. Quelle che riguardano il tuo lavoro "
            "valgono anche per te.")


def salva_nome_sessione(db, sid, nome, origine="utente"):
    """Dà o cambia il nome di una sessione; «origine» dice chi lo ha dato. Un nome vuoto lo toglie: torna il titolo
    della sessione di Claude, se c'è. Ritorna il nome che la sessione ha adesso, None se la sessione non esiste."""
    s = db.uno("SELECT titolo_claude FROM sessioni WHERE id=?", sid)
    if not s:
        return None
    nome = pulisci_nome(nome)
    if not nome and s["titolo_claude"]:
        nome, origine = s["titolo_claude"], "claude"
    db.q("UPDATE sessioni SET nome=?, nome_origine=? WHERE id=?", nome or None, origine if nome else None, sid)
    db.con.commit()
    return nome


def salva_feedback(db, compito_id, testo, esito="nota", origine="orchestratore", letto=1, quando=None):
    c = db.uno("SELECT * FROM {T} WHERE id=?", compito_id)
    if not c:
        return None
    esito = esito if esito in ("ok", "cambia", "nota") else "nota"
    cur = db.q("INSERT INTO feedback(compito_id, sessione_id, esito, testo, origine, creato, letto) VALUES(?,?,?,?,?,?,?)",
               compito_id, c["sessione_id"], esito, (testo or "").strip(), origine, quando or adesso(), letto)
    if c["servizio"]:
        pass      # su una riga di servizio il feedback resta scritto ma non ne cambia lo stato: nessuno la richiuderebbe
    elif esito == "ok" and (c["stato"] != "passato" or db.uno("SELECT 1 FROM {T} c WHERE c.id=? AND " + TAPPETO_FERMO, compito_id)):
        # approvato: si chiude. Anche un compito passato con il tappeto che nessuno ha continuato: non è più da riprendere
        db.q("UPDATE {T} SET stato='chiuso', fine=? WHERE id=?", adesso(), compito_id)
    elif esito == "cambia" and c["stato"] != "passato":
        # un ripensamento riapre anche un compito chiuso; uno passato a un altro agente resta com'è
        db.q("UPDATE {T} SET stato='in correzione', fine=NULL WHERE id=?", compito_id)
    db.chiusi_dal_feedback = []
    if esito in ("ok", "cambia"):
        # il giudizio risponde al messaggio di consegna legato al compito («Va bene o cosa cambio?»), che così non resta
        # in attesa. Un messaggio con opzioni chiede una scelta: quello resta aperto.
        db.chiusi_dal_feedback = [m["id"] for m in db.tutti(
            """SELECT id FROM messaggi m WHERE m.stato='aperto' AND m.compito_id=?
               AND NOT EXISTS(SELECT 1 FROM opzioni o WHERE o.messaggio_id=m.id) ORDER BY id""", compito_id)]
        for mid in db.chiusi_dal_feedback:
            db.q("UPDATE messaggi SET stato='risposto', letto=1 WHERE id=?", mid)
    db.con.commit()
    return cur.lastrowid


def stato_detto(c):
    """Lo stato di una riga com'è detto da «stato»: una riga di servizio chiusa senza che l'agente abbia eseguito
    «consegna» (chiusa dalla trascrizione) è «chiuso senza consegna». L'agente-rapporto non usa «consegna»:
    salva con «rapporto», quindi per lui l'etichetta non vale."""
    if c["servizio"] and c["stato"] == "chiuso" and not c["consegne"]:
        if "rapporto" in (c["agente"] or "").lower():
            return c["stato"]
        return "chiuso senza consegna"
    return c["stato"]


def chiudi_servizio(db):
    """Chiude le righe di servizio rimaste aperte: l'agente ha finito senza che la trascrizione lo dicesse,
    oppure la trascrizione non è mai stata agganciata. Ritorna quante ne ha chiuse."""
    ora = adesso()
    n = db.q("""UPDATE {T} SET stato='chiuso',
                fine=COALESCE(ultima_attivita, (SELECT s.fine FROM sessioni s WHERE s.id=sessione_id), ?)
                WHERE COALESCE(servizio, 0)=1 AND stato IN ('in corso','consegnato','in correzione')""", ora).rowcount
    db.con.commit()
    return n


def _stampa_opzioni(db, messaggio_id, rientro="    "):
    """Le opzioni di un messaggio, ognuna con l'id da passare a «risposta --opzione-id»."""
    for o in db.tutti("SELECT id, ordine, titolo FROM opzioni WHERE messaggio_id=? ORDER BY ordine", messaggio_id):
        print(f"{rientro}opzione {o['ordine']} — {o['titolo']} (--opzione-id {o['id']})")


def _stampa_in_attesa(db, limite=15):
    """I messaggi aperti, con il numero e gli id delle opzioni: servono se l'utente risponde in chat."""
    aperti = db.tutti("SELECT id, compito_id, testo FROM messaggi WHERE stato='aperto' ORDER BY id")
    for m in aperti[-limite:]:
        sul = f", sul compito {m['compito_id']}" if m["compito_id"] else ""
        r = db.uno("SELECT id FROM regole WHERE messaggio_id=?", m["id"])
        sul += f", propone la regola R{r['id']}" if r else ""
        print(f"Messaggio {m['id']} in attesa{sul}: «{_accorcia(' '.join((m['testo'] or '').split()), 70)}»")
        _stampa_opzioni(db, m["id"], "  ")
    if len(aperti) > limite:
        print(f"E altri {len(aperti) - limite} più vecchi.")


def registra_file(db, compito_id, percorsi):
    c = db.compito(compito_id)
    n = 0
    for p in percorsi or []:
        f = Path(p)
        if not f.is_absolute() and not f.exists() and (db.prog / f).exists():
            f = db.prog / f      # relativo: prima la cartella da cui parte il comando, poi quella del progetto
        f = f.resolve()
        if db.uno("SELECT 1 FROM file WHERE compito_id=? AND percorso=?", compito_id, str(f)):
            continue
        if not f.is_file():
            print(f"Avviso: il file {f} non esiste: non l'ho registrato.")
            continue
        dim = f.stat().st_size
        db.q("INSERT INTO file(compito_id, sessione_id, percorso, nome, tipo, dimensione, url, creato) VALUES(?,?,?,?,?,?,?,?)",
             compito_id, c["sessione_id"], str(f), f.name, tipo_file(f.name), dim, None, adesso())
        n += 1
    db.con.commit()
    return n


def _blocca(db):
    """Da qui al commit nessun'altra scrittura: due clic insieme non creano due lavori."""
    if not db.con.in_transaction:
        db.con.execute("BEGIN IMMEDIATE")


def _annulla(db):
    """Dopo un errore: la transazione rimasta aperta si annulla, così il database non resta bloccato per gli altri."""
    try:
        if db is not None and db.con.in_transaction:
            db.con.rollback()
    except Exception:
        pass


def _sessione_ora(db):
    s = db.sessione() or db.uno("SELECT id FROM sessioni ORDER BY id DESC LIMIT 1")
    return s["id"] if s else None


def titolo_da_testo(testo):
    """La prima riga piena di un testo, senza grassetto né segni di titolo: il titolo di un lavoro da fare."""
    for riga in (testo or "").splitlines():
        r = " ".join(riga.replace("**", "").split()).lstrip("#>-* ").strip()
        if r:
            return _accorcia(r, LUNGHEZZA_TITOLO)
    return ""


def voce_storia(db, lid, tipo, testo="", origine="orchestratore", compito_id=None, agente=None, messaggio_id=None,
                sessione_id=None, letto=1, quando=None, chiusi=None):
    """Una voce nella storia di un lavoro da fare. La storia non si cancella mai. «chiusi»: i messaggi che questa voce ha
    chiuso con la risposta automatica del rinvio; il testo li ricorda con numero e prima riga."""
    testo = (testo or "").strip()
    if chiusi:
        testo = (testo + "\n" if testo else "") + riga_chiusi(db, chiusi, CHIUSI_LEGATO if tipo == "legato" else CHIUSI_RINVIO)
    db.q("""INSERT INTO da_fare_storia(da_fare_id, quando, sessione_id, tipo, testo, compito_id, agente, origine,
            messaggio_id, letto, chiusi) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
         lid, quando or adesso(), sessione_id if sessione_id is not None else _sessione_ora(db), tipo, testo,
         compito_id, agente, origine, messaggio_id, letto, ",".join(str(i) for i in chiusi) if chiusi else None)


def numeri_chiusi(v):
    """La colonna «chiusi» di una voce della storia come elenco di numeri."""
    return [int(x) for x in (v or "").split(",") if x.strip().isdigit()]


CHIUSI_RINVIO = "Chiusi con il rinvio, rimasti senza risposta al momento del rinvio: "
CHIUSI_LEGATO = "Messaggi aperti del lavoro chiusi: "


def riga_chiusi(db, ids, inizio=CHIUSI_RINVIO):
    """«Chiusi con il rinvio, rimasti senza risposta al momento del rinvio: messaggio 5 «...»; messaggio 6 «...».»"""
    pezzi = []
    for mid in ids:
        m = db.uno("SELECT testo FROM messaggi WHERE id=?", mid)
        pezzi.append(f"messaggio {mid} «{_accorcia(titolo_da_testo(m['testo'] if m else ''), 80)}»")
    return inizio + "; ".join(pezzi) + "."


def messaggi_del_lavoro_dopo(db, lid, origine=None, escludi=None):
    """Il lavoro è in sospeso: i messaggi ancora aperti dei suoi compiti ricevono la risposta automatica
    «Lo facciamo dopo (rinvio del lavoro n)», con origine «rinvio», e non restano in attesa. Non è una risposta
    dell'utente: alla ripresa le domande rimaste così si ripropongono. Non chiude la transazione. Ritorna i numeri."""
    ids = [r["id"] for r in db.tutti("""SELECT m.id FROM messaggi m JOIN {T} c ON c.id=m.compito_id
                                        WHERE m.stato='aperto' AND c.da_fare_id=? AND m.id<>? ORDER BY m.id""",
                                     lid, escludi or 0)]
    # le riproposte (messaggio --ripropone) di una domanda del lavoro, anche senza compito: prendono il posto della vecchia
    ids = sorted(set(ids) | {r["id"] for r in db.tutti("""SELECT id FROM messaggi WHERE stato='aperto' AND id<>?
                                                          AND ripropone_id IS NOT NULL""", escludi or 0)
                             if lavoro_del_messaggio(db, r["id"]) == lid})
    for mid in ids:
        salva_risposta(db, mid, testo_rinvio(lid), None, ORIGINE_RINVIO, 1, commit=False)
    db.chiusi_dal_rinvio += ids
    return ids


def voce_legato(db, lid, compito_id, agente, chiusi, sessione_id=None):
    """Un compito legato a un lavoro in sospeso ha chiuso i messaggi aperti dei compiti del lavoro: la storia lo ricorda,
    con i loro numeri, come fa il rinvio. Senza messaggi chiusi non scrive niente."""
    if chiusi:
        voce_storia(db, lid, "legato", f"Compito {compito_id} legato al lavoro, che è in sospeso.", "orchestratore",
                    compito_id=compito_id, agente=agente, sessione_id=sessione_id, chiusi=chiusi)


def nuovo_da_fare(db, titolo, resta, origine, messaggio_id=None, compito_id=None, letto=1):
    """Nasce un lavoro da fare, sospeso. «rimandato» parte dalla nascita; «volte_rimandato» conta i rinvii dopo."""
    ora, sid = adesso(), _sessione_ora(db)
    lid = db.q("""INSERT INTO da_fare(titolo, resta, stato, creato, sessione_id, messaggio_id, compito_id, rimandato,
                  volte_rimandato, aggiornato) VALUES(?,?,?,?,?,?,?,?,0,?)""",
               titolo, (resta or "").strip(), "sospeso", ora, sid, messaggio_id, compito_id, ora, ora).lastrowid
    chiusi = []
    if compito_id:      # il compito da cui nasce è lavoro di questo lavoro: le sue consegne entrano nella storia
        db.q("UPDATE {T} SET da_fare_id=? WHERE id=? AND da_fare_id IS NULL AND COALESCE(servizio, 0)=0", lid, compito_id)
        chiusi = messaggi_del_lavoro_dopo(db, lid, origine, escludi=messaggio_id)
    voce_storia(db, lid, "nato", resta or titolo, origine, compito_id=compito_id, messaggio_id=messaggio_id,
                sessione_id=sid, letto=letto, quando=ora, chiusi=chiusi)
    return lid


def rimanda_da_fare(db, lid, nota, origine, messaggio_id=None, letto=1, nuovo_resta=True):
    """Il lavoro torna sospeso. Con nuovo_resta la nota diventa «cosa resta da fare». Su un lavoro già sospeso il rinvio
    non conta di nuovo: cambiano solo «cosa resta» e la storia, e la voce comincia con «Aggiornato: ».
    Ritorna (era già sospeso, messaggi chiusi)."""
    ora = adesso()
    l = db.uno("SELECT stato FROM da_fare WHERE id=?", lid)
    gia = bool(l) and l["stato"] == "sospeso"
    db.q("""UPDATE da_fare SET stato='sospeso', resta=CASE WHEN ? THEN ? ELSE resta END,
            rimandato=CASE WHEN ? THEN rimandato ELSE ? END,
            volte_rimandato=COALESCE(volte_rimandato, 0)+(CASE WHEN ? THEN 0 ELSE 1 END),
            ripresa_chiesta=NULL, ripresa_letta=1, aggiornato=?, fine=NULL
            WHERE id=?""", 1 if nuovo_resta else 0, (nota or "").strip(), 1 if gia else 0, ora, 1 if gia else 0, ora, lid)
    chiusi = messaggi_del_lavoro_dopo(db, lid, origine, escludi=messaggio_id)
    testo = (nota or "").strip()
    if gia and nuovo_resta:      # non è un secondo rinvio: è «cosa resta» che cambia
        testo = "Aggiornato: " + testo
    voce_storia(db, lid, "rimandato", testo, origine, messaggio_id=messaggio_id, letto=letto, quando=ora, chiusi=chiusi)
    return gia, chiusi


def domande_rinviate(db, lid):
    """I messaggi dei compiti del lavoro chiusi in automatico da un rinvio, rimasti senza una risposta vera e non ancora
    riproposti: se servono ancora si ripropongono con messaggio --ripropone n. Tutti i rinvii contano,
    anche quelli prima di una ripresa finita subito in un altro rinvio. Un lavoro fatto non ne ha."""
    l = db.uno("SELECT stato FROM da_fare WHERE id=?", lid)
    if not l or l["stato"] == "fatto":
        return []
    # una risposta vera è una risposta dell'utente o, per un messaggio senza opzioni, un giudizio «ok» o «cambia» dato
    # dopo sul suo compito (come quando il feedback chiude il messaggio di consegna). Non lo è la risposta «Lo facciamo
    # dopo» del messaggio premuto, che ha mandato il lavoro in sospeso: la riconosce la voce «nato» o «rimandato» con
    # quel messaggio, della stessa origine e non dopo la risposta.
    # Riproposto: un messaggio nuovo lo ripropone (messaggio --ripropone n), e da lì il vecchio non torna più; per un
    # messaggio con compito basta anche un messaggio nuovo, dopo la chiusura, sullo stesso compito o su un compito che lo
    # continua (--segue)
    premuto = """({a}.testo='Lo facciamo dopo' AND EXISTS(SELECT 1 FROM da_fare_storia v WHERE v.da_fare_id=?
                  AND v.messaggio_id={a}.messaggio_id AND v.tipo IN ('nato','rimandato') AND v.origine={a}.origine
                  AND v.quando<={a}.creato))"""
    return db.tutti(f"""SELECT m.id, m.compito_id, m.testo FROM messaggi m
                       JOIN risposte r ON r.messaggio_id=m.id AND ((r.origine=? AND r.testo=?)
                           OR (m.stato='risposto' AND {premuto.format(a='r')}))
                       WHERE NOT EXISTS(SELECT 1 FROM risposte x WHERE x.messaggio_id=m.id AND COALESCE(x.origine, '')<>?
                           AND NOT {premuto.format(a='x')})
                       AND (EXISTS(SELECT 1 FROM opzioni o WHERE o.messaggio_id=m.id) OR NOT EXISTS(
                           SELECT 1 FROM feedback f WHERE f.compito_id=m.compito_id AND f.esito IN ('ok','cambia') AND f.creato>r.creato))
                       AND NOT EXISTS(SELECT 1 FROM messaggi p WHERE p.ripropone_id=m.id)
                       AND NOT EXISTS(SELECT 1 FROM messaggi n WHERE n.id>m.id AND n.creato>r.creato AND (n.compito_id=m.compito_id
                           OR n.compito_id IN (SELECT d.id FROM {{T}} d WHERE d.segue_id=m.compito_id)))
                       GROUP BY m.id ORDER BY m.id""", ORIGINE_RINVIO, testo_rinvio(lid), lid, ORIGINE_RINVIO, lid)


def _stampa_domande_rinviate(db, lid, rientro="  "):
    dom = domande_rinviate(db, lid)
    if dom:
        print("Domande chiuse dal rinvio (in automatico, o con «Lo facciamo dopo» dell'utente), senza una risposta vera. "
              "Se servono ancora, riproponile con il comando scritto accanto a ciascuna: il messaggio nuovo prende il posto "
              "del vecchio, che esce da questo elenco. Sono:")
        for m in dom:
            sul = f", sul compito {m['compito_id']}" if m["compito_id"] else ", senza compito"
            comando = f"messaggio --ripropone {m['id']}" + (f" --compito {m['compito_id']}" if m["compito_id"] else "")
            print(f"{rientro}messaggio {m['id']}{sul}: «{_accorcia(' '.join((m['testo'] or '').split()), 100)}» → {comando}")
            for o in db.tutti("SELECT ordine, titolo FROM opzioni WHERE messaggio_id=? ORDER BY ordine", m["id"]):
                print(f"{rientro}  opzione {o['ordine']} — {o['titolo']}")
    return dom


def stato_prima_della_voce(db, lid, voce_id):
    """Lo stato del lavoro subito prima di una voce della storia, ricostruito dalle voci precedenti."""
    stato = None
    passaggi = {"nato": "sospeso", "ripreso": "in_lavorazione", "rimandato": "sospeso", "fatto": "fatto"}
    for v in db.tutti("SELECT tipo FROM da_fare_storia WHERE da_fare_id=? AND id<? ORDER BY id", lid, voce_id):
        stato = passaggi.get(v["tipo"], stato)
    return stato


def messaggio_nei_da_fare(db, messaggio_id, origine="pagina", titolo=None, resta=None):
    """«Lo facciamo dopo» su un messaggio. Ritorna (numero del lavoro, esito): esito è «nuovo», «rimandato» (il messaggio
    è di un compito che appartiene già a un lavoro: quello torna sospeso), «gia» (il messaggio c'è già) o «manca»."""
    _blocca(db)
    m = db.uno("SELECT * FROM messaggi WHERE id=?", messaggio_id)
    if not m:
        db.con.commit()
        return None, "manca"
    gia = da_fare_del_messaggio(db, messaggio_id)
    if gia:
        db.con.commit()
        return gia, "gia"
    letto = 0 if origine in ("pagina", "remoto") else 1      # dalla pagina o da remoto: l'orchestratore lo legge con «novita»
    # il lavoro del suo compito o, per una riproposta, quello della domanda che ripropone
    lid = lavoro_del_messaggio(db, messaggio_id)
    lid = lid if lid and db.uno("SELECT 1 FROM da_fare WHERE id=?", lid) else None
    if lavoro_fatto(db, lid):      # un lavoro fatto non si riapre da qui: nasce un lavoro nuovo, il compito resta legato al vecchio
        lid = None
    if lid:
        # il testo passato in chat («fatto X, resta Y»), se c'è, diventa «cosa resta» e testo della voce
        resta = (resta or "").strip()
        db.era_sospeso, _ = rimanda_da_fare(
            db, lid, resta or f"Lo facciamo dopo (messaggio {messaggio_id}: «{titolo_da_testo(m['testo'])}»).",
            origine, messaggio_id=messaggio_id, letto=letto, nuovo_resta=bool(resta))
        esito = "rimandato"
    else:
        lid = nuovo_da_fare(db, titolo or titolo_da_testo(m["testo"]) or f"Messaggio {messaggio_id}", resta or m["testo"],
                            origine, messaggio_id=messaggio_id, compito_id=m["compito_id"], letto=letto)
        esito = "nuovo"
    # la risposta toglie il messaggio da quelli in attesa; salva_risposta chiude la transazione
    salva_risposta(db, messaggio_id, "Lo facciamo dopo", None, origine, letto)
    return lid, esito


def ripetuta(db, lid, tipo, testo, origine="pagina"):
    """La stessa voce, dalla stessa origine, scritta da pochi secondi: un doppio invio."""
    r = db.uno("""SELECT quando FROM da_fare_storia WHERE da_fare_id=? AND tipo=? AND COALESCE(testo, '')=? AND origine=?
                  ORDER BY id DESC LIMIT 1""", lid, tipo, (testo or "").strip(), origine)
    d = da_iso(r["quando"]) if r else None
    return bool(d) and (datetime.now(timezone.utc) - d).total_seconds() < RIPETIZIONE_SEC


def _stampa_da_fare(db, l, rientro="  "):
    extra = []
    if l["volte_rimandato"]:
        extra.append(f"rimandato {quanti(l['volte_rimandato'], 'volta', 'volte')}, l'ultima il {ora_locale(l['rimandato'], True)}")
    if l["ripresa_chiesta"]:
        extra.append("l'utente ha chiesto di riprenderlo")
    print(f"{rientro}lavoro {l['id']}: «{l['titolo']}»" + (f" ({'; '.join(extra)})" if extra else ""))


# ---------------------------------------------------------------- lavoro da remoto (remote control)


def remoto_acceso(db):
    """L'utente sta lavorando da remoto: lo accende «remoto acceso», lo spegne «remoto spento»."""
    return db.meta("remoto_attivo") == "1"


PROMEMORIA_REMOTO = ("Utente in remote control. Ogni messaggio che pubblichi lo scrivi anche in chat, "
                     "testo intero e opzioni numerate; ogni sua risposta in chat la registri nel pannello (risposta --origine chat "
                     "con --opzione-id, feedback, dopo, riprendi, regola). I file li mandi in chat. Tornato al PC: remoto spento")


def promemoria_remoto(db):
    """Una riga, in fondo ai comandi che l'orchestratore usa a ogni turno, finché l'utente è in remote control."""
    if remoto_acceso(db):
        print(PROMEMORIA_REMOTO)


def testo_per_chat(db, messaggio_id):
    """Con l'utente in remote control: il messaggio come va scritto in chat, uguale a quello del pannello."""
    if not remoto_acceso(db):
        return
    m = db.uno("SELECT testo FROM messaggi WHERE id=?", messaggio_id)
    opzioni = db.tutti("SELECT id, ordine, titolo, dettaglio, consigliata FROM opzioni WHERE messaggio_id=? ORDER BY ordine",
                       messaggio_id)
    print(f"Utente in remote control: scrivi adesso in chat questo testo, così com'è (le sue risposte le registri sul "
          f"messaggio {messaggio_id}):")
    print("----- TESTO PER LA CHAT -----")
    print((m["testo"] or "").strip().replace("nel campo qui sotto", "nella risposta"))
    for o in opzioni:
        print()
        print(f"**{o['ordine']}. {o['titolo']}**" + (" (consigliata)" if o["consigliata"] else ""))
        if (o["dettaglio"] or "").strip():
            print(o["dettaglio"].strip())
    if opzioni:
        print()
        print("Rispondi con il numero, con un testo o con tutte e due.")
    print("----- FINE -----")


def c_remoto(a):
    db = Db(cartella_progetto(a.progetto))
    if a.stato:
        db.set_meta("remoto_attivo", "1" if a.stato == "acceso" else "0")
    print(f"Remote control: {'acceso' if remoto_acceso(db) else 'spento'}.")
    if a.stato == "spento":
        print("Da qui messaggi e risposte tornano a passare dalla pagina: in chat di nuovo solo «Ho un messaggio per te.» "
              "(i file li mandi in chat lo stesso).")
    promemoria_remoto(db)


# ---------------------------------------------------------------- server della pagina

CAMPI_NUMERO = ("messaggio_id", "opzione_id", "compito_id", "sessione_id", "da_fare_id", "regola_id")
CAMPI_TESTO = ("testo", "esito", "nome", "titolo")


def _come_numero(v):
    """Un numero da un campo JSON: intero, intero scritto come testo, assente o vuoto (0). None se non lo è, o se non
    entra in un intero di SQLite (da −2^63 a 2^63−1)."""
    if v is None or v == "":
        return 0
    if isinstance(v, bool):
        return None
    n = None
    if isinstance(v, int):
        n = v
    elif isinstance(v, float):
        n = int(v) if v.is_integer() else None
    elif isinstance(v, str) and re.fullmatch(r"\s*-?\d{1,25}\s*", v):
        n = int(v)
    return n if n is not None and -2 ** 63 <= n <= 2 ** 63 - 1 else None


def campo_sbagliato(dati):
    """L'errore per il primo campo del tipo sbagliato in una richiesta della pagina; None se vanno tutti bene."""
    for k in CAMPI_NUMERO:
        if _come_numero(dati.get(k)) is None:
            return f"la richiesta non è valida: «{k}» deve essere un numero intero, per esempio {{\"{k}\": 3}}"
    for k in CAMPI_TESTO:
        if dati.get(k) is not None and not isinstance(dati.get(k), str):
            return f"la richiesta non è valida: «{k}» deve essere un testo tra virgolette"
    return None


def numero_campo(dati, chiave):
    return _come_numero(dati.get(chiave)) or 0


def testo_campo(dati, chiave):
    v = dati.get(chiave)
    return v if isinstance(v, str) else ""

def file_pagina(nome):
    for f in (QUI / nome, QUI.parent / "assets" / nome):
        if f.exists():
            return f
    return None


class Gestore(BaseHTTPRequestHandler):
    server_version = "Pannello/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _db(self):
        return Db(self.server.prog, prepara=False)

    def _manda(self, corpo, tipo="application/json; charset=utf-8", codice=200, extra=None):
        if isinstance(corpo, (dict, list)):
            corpo = json.dumps(corpo, ensure_ascii=False).encode("utf-8")
        elif isinstance(corpo, str):
            corpo = corpo.encode("utf-8")
        self.send_response(codice)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(corpo)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(corpo)

    @staticmethod
    def _numero(q, chiave):
        try:
            return int(q.get(chiave, ["0"])[0])
        except ValueError:
            return 0

    def _locale(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def do_GET(self):
        if not self._locale():
            return self._manda({"errore": "solo da questo computer"}, codice=403)
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            if u.path in ("/", "/index.html"):
                f = file_pagina("pannello.html")
                if not f:
                    return self._manda("Manca pannello.html accanto allo script.", "text/plain; charset=utf-8", 500)
                return self._manda(f.read_bytes(), "text/html; charset=utf-8")
            if u.path == "/api/ping":
                db = self._db()
                return self._manda({"uid": db.meta("uid"), "progetto": db.meta("cartella"),
                                    "impronta": getattr(self.server, "impronta", "")})
            if u.path == "/api/stato":
                aperte = {int(x) for x in (q.get("aperte", [""])[0]).split(",") if x.strip().isdigit()}
                return self._manda(stato_json(self._db(), aperte))
            if u.path == "/api/compito":
                r = self._db().uno("SELECT id, compito_intero, output_intero, tappeto FROM {T} WHERE id=?", self._numero(q, "id"))
                return self._manda(_riga(r) if r else {}, codice=200 if r else 404)
            if u.path == "/file":
                return self._file(self._numero(q, "id"))
            self._manda({"errore": "non trovato"}, codice=404)
        except (BrokenPipeError, ConnectionError):
            pass
        except Exception as e:
            self._manda({"errore": str(e)}, codice=500)

    def _file(self, fid):
        r = self._db().uno("SELECT percorso, nome FROM file WHERE id=?", fid)
        if not r or not os.path.isfile(r["percorso"]):
            return self._manda({"errore": "file non trovato sul disco"}, codice=404)
        st = os.stat(r["percorso"])
        dim = st.st_size
        tipo = mimetypes.guess_type(r["nome"])[0] or "application/octet-stream"
        # cache breve, con l'impronta del file: la pagina non lo riscarica a ogni ridisegno
        cache = {"ETag": f'"{st.st_mtime_ns:x}-{dim:x}"', "Cache-Control": "private, max-age=300"}
        pezzo_chiesto = self.headers.get("Range") or ""
        if self.headers.get("If-Range") not in (None, cache["ETag"]):
            pezzo_chiesto = ""      # il file è cambiato da quando il browser ne ha letto una parte: lo rimando intero
        if not pezzo_chiesto and self.headers.get("If-None-Match") == cache["ETag"]:
            self.send_response(304)
            for k, v in cache.items():
                self.send_header(k, v)
            self.end_headers()
            return
        inizio, fine, codice = 0, dim - 1, 200
        m = re.match(r"bytes=(\d*)-(\d*)", pezzo_chiesto)
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                inizio = int(m.group(1))
                fine = min(int(m.group(2)), dim - 1) if m.group(2) else dim - 1
            else:
                inizio = max(0, dim - int(m.group(2)))
            codice = 206
        lung = max(0, fine - inizio + 1)
        self.send_response(codice)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(lung))
        self.send_header("Accept-Ranges", "bytes")
        for k, v in cache.items():
            self.send_header(k, v)
        if codice == 206:
            self.send_header("Content-Range", f"bytes {inizio}-{fine}/{dim}")
        self.end_headers()
        with open(r["percorso"], "rb") as f:
            f.seek(inizio)
            resto = lung
            while resto > 0:
                pezzo = f.read(min(65536, resto))
                if not pezzo:
                    break
                self.wfile.write(pezzo)
                resto -= len(pezzo)

    def do_POST(self):
        if not self._locale() or self.headers.get("X-Pannello") != "1":
            return self._manda({"errore": "richiesta non ammessa"}, codice=403)
        db = None
        try:
            # un corpo che non è un oggetto JSON è un errore di chi chiama, non del pannello
            try:
                dati = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                dati = None
            if not isinstance(dati, dict):
                return self._manda({"ok": False, "errore": "la richiesta non è valida: il corpo deve essere un oggetto JSON, "
                                                           "per esempio {\"messaggio_id\": 3}"}, codice=400)
            # un campo del tipo sbagliato («"messaggio_id": "abc"», «"testo": 5») è un errore di chi chiama: 400
            sbagliato = campo_sbagliato(dati)
            if sbagliato:
                return self._manda({"ok": False, "errore": sbagliato}, codice=400)
            db = self._db()
            u = urlparse(self.path)
            if u.path == "/api/risposta":
                testo = testo_campo(dati, "testo").strip()
                opzione = numero_campo(dati, "opzione_id") or None
                if not testo and not opzione:
                    return self._manda({"errore": "scrivi una risposta o scegli un'opzione"}, codice=400)
                rid = salva_risposta(db, numero_campo(dati, "messaggio_id"), testo, opzione, "pagina", 0)
                return self._manda({"ok": bool(rid), "id": rid}, codice=200 if rid else 404)
            if u.path == "/api/feedback":
                testo = testo_campo(dati, "testo").strip()
                if not testo:
                    return self._manda({"errore": "scrivi il feedback"}, codice=400)
                fid = salva_feedback(db, numero_campo(dati, "compito_id"), testo, testo_campo(dati, "esito") or "nota", "pagina", 0)
                return self._manda({"ok": bool(fid), "id": fid}, codice=200 if fid else 404)
            if u.path == "/api/letto":
                fatto = segna_letto(db, numero_campo(dati, "messaggio_id"))
                return self._manda({"ok": fatto}, codice=200 if fatto else 404)
            if u.path == "/api/nome-sessione":
                nome = salva_nome_sessione(db, numero_campo(dati, "sessione_id"), testo_campo(dati, "nome"))
                return self._manda({"ok": nome is not None, "nome": nome}, codice=200 if nome is not None else 404)
            if u.path.startswith("/api/da-fare-"):
                return self._da_fare(db, u.path[len("/api/da-fare-"):], dati)
            if u.path.startswith("/api/regola-"):
                return self._regola(db, u.path[len("/api/regola-"):], dati)
            if u.path == "/api/ferma":
                self._manda({"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            self._manda({"errore": "non trovato"}, codice=404)
        except Exception as e:
            _annulla(db)      # prima della risposta: chi riprova subito trova il database libero
            try:
                self._manda({"errore": str(e)}, codice=500)
            except (BrokenPipeError, ConnectionError):
                pass
        finally:
            _annulla(db)
            if db is not None:
                db.con.close()

    def _da_fare(self, db, azione, dati):
        """Le azioni dell'utente sui lavori da fare. Rispondono {ok, id} oppure {errore} con 400, 404 o 409."""
        def numero(chiave):
            try:
                return int(dati.get(chiave) or 0)
            except (TypeError, ValueError):
                return 0

        def no(codice, errore, lid=None):
            return self._manda({"ok": False, "errore": errore, "id": lid}, codice=codice)

        testo = str(dati.get("testo") or "").replace("\r\n", "\n").strip()
        if azione == "messaggio":      # «Lo facciamo dopo» su un messaggio
            mid = numero("messaggio_id")
            lid, esito = messaggio_nei_da_fare(db, mid, "pagina")
            if esito == "manca":
                return no(404, f"il messaggio {mid} non esiste")
            if esito == "gia":
                return no(409, f"il messaggio {mid} è già nei Da fare (lavoro {lid})", lid)
            return self._manda({"ok": True, "id": lid, "esito": esito})
        if azione == "nuovo":          # campo «aggiungi un lavoro da fare»
            titolo = _accorcia(" ".join(str(dati.get("titolo") or "").split()), LUNGHEZZA_TITOLO) or titolo_da_testo(testo)
            if not titolo:
                return no(400, "scrivi il lavoro da fare")
            _blocca(db)
            for r in db.tutti("SELECT id FROM da_fare WHERE titolo=? AND COALESCE(resta, '')=? ORDER BY id DESC LIMIT 1", titolo, testo):
                if ripetuta(db, r["id"], "nato", testo or titolo):
                    db.con.commit()
                    return no(409, f"questo lavoro è appena stato aggiunto (lavoro {r['id']})", r["id"])
            lid = nuovo_da_fare(db, titolo, testo, "pagina", letto=0)
            db.con.commit()
            return self._manda({"ok": True, "id": lid})
        lid = numero("da_fare_id")
        _blocca(db)
        l = db.uno("SELECT * FROM da_fare WHERE id=?", lid)
        if not l:
            db.con.commit()
            return no(404, f"il lavoro da fare {lid} non esiste")
        if azione == "riprendi":       # «Riprendi ora»: una richiesta per l'orchestratore, lo stato non cambia
            if l["stato"] == "in_lavorazione":
                db.con.commit()
                return no(409, f"ci si sta già lavorando (lavoro {lid})", lid)
            if l["ripresa_chiesta"]:
                db.con.commit()
                return no(409, f"la richiesta di riprendere il lavoro {lid} è già partita", lid)
            db.q("UPDATE da_fare SET ripresa_chiesta=?, ripresa_letta=0 WHERE id=?", adesso(), lid)
            db.con.commit()
            return self._manda({"ok": True, "id": lid})
        if azione == "nota":
            if not testo:
                db.con.commit()
                return no(400, "scrivi la nota", lid)
            if ripetuta(db, lid, "nota", testo):
                db.con.commit()
                return no(409, f"questa nota è appena stata salvata sul lavoro {lid}", lid)
            voce_storia(db, lid, "nota", testo, "pagina", letto=0)
            db.con.commit()
            return self._manda({"ok": True, "id": lid})
        db.con.commit()
        return no(404, "non trovato")


    def _regola(self, db, azione, dati):
        """Le azioni dell'utente nella scheda «Regole». Rispondono {ok, id} oppure {errore} con 400, 404 o 409."""
        def no(codice, errore, rid=None):
            _annulla(db)
            return self._manda({"ok": False, "errore": errore, "id": rid}, codice=codice)

        testo = pulisci_regola(testo_campo(dati, "testo"))
        if azione in ("nuova", "cambia") or (azione == "accetta" and testo):
            errore = errore_regola(testo)
            if errore:
                return no(400, errore)
        if azione == "nuova":
            rid, come = aggiungi_regola(db, testo, "pagina", 0)
            if come == "gia":
                return no(409, f"questa regola c'è già (regola {rid})", rid)
            db.con.commit()
            return self._manda({"ok": True, "id": rid, "esito": come})
        if azione != "cambia" and azione not in AZIONI_REGOLA:
            return no(404, "non trovato")
        _blocca(db)
        rid = numero_campo(dati, "regola_id")
        r = db.uno("SELECT * FROM regole WHERE id=?", rid)
        if not r:
            return no(404, f"la regola {rid} non esiste")
        uguale = regola_uguale(db, testo, rid) if testo and azione in ("cambia", "accetta") else None
        if uguale and uguale["stato"] == "attiva":
            return no(409, f"una regola uguale c'è già (regola {uguale['id']})", rid)
        if azione == "cambia":
            if r["stato"] != "attiva":
                return no(409, f"la regola {rid} non è più attiva", rid)
            if testo != r["testo"]:
                riscrivi_regola(db, rid, testo, 0)
        elif not decidi_regola(db, r, azione, 0, testo if azione == "accetta" else None):
            return no(409, f"la regola {rid} è già stata decisa", rid)
        db.con.commit()
        return self._manda({"ok": True, "id": rid})


def _giro_sincronizza(prog, ferma):
    db = Db(prog, prepara=False)
    while not ferma.wait(4):
        try:
            sincronizza(db)
        except Exception as e:       # il server resta in piedi anche se una lettura va storta
            _annulla(db)             # e la connessione, che resta accesa, non tiene il database bloccato
            print(f"[{adesso()}] sincronizzazione: {e}", flush=True)


def impronta():
    """Impronta di questo pannello.py: dice se la pagina accesa gira con il codice che c'è ora sul disco."""
    try:
        return hashlib.sha256(Path(__file__).resolve().read_bytes()).hexdigest()[:16]
    except OSError:
        return ""


def ping(porta, uid=None):
    """Cosa risponde la pagina accesa su questa porta; None se è spenta o è di un altro pannello."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{porta}/api/ping", timeout=1.5) as r:
            d = json.loads(r.read().decode("utf-8"))
            return d if isinstance(d, dict) and (uid is None or d.get("uid") == uid) else None
    except Exception:
        return None


def spegni(porta, uid):
    """Chiede alla pagina di spegnersi e aspetta che lo faccia. Ritorna True se è spenta."""
    req = urllib.request.Request(f"http://127.0.0.1:{porta}/api/ferma", data=b"{}", method="POST",
                                 headers={"X-Pannello": "1", "Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=3).read()
    except Exception:
        pass
    for _ in range(24):
        if not ping(porta, uid):
            return True
        time.sleep(0.25)
    return False


def porta_libera(da=8765):
    for p in range(da, da + 60):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    esci("Non trovo una porta libera tra %d e %d." % (da, da + 59))


# ---------------------------------------------------------------- comandi

def aggiorna_titoli_passati(db, quante=20):
    """Le ultime sessioni chiuse prendono il titolo che la loro sessione di Claude ha adesso (l'utente può averla
    rinominata dopo), se il nome non l'ha dato nessuno a mano."""
    letti = {}
    for s in db.tutti("""SELECT id, trascrizione FROM sessioni WHERE fine IS NOT NULL AND COALESCE(trascrizione, '')<>''
                         AND COALESCE(nome_origine, '') NOT IN (%s) ORDER BY id DESC LIMIT ?""" % ",".join("?" * len(ORIGINI_PROTETTE)),
                      *ORIGINI_PROTETTE, quante):
        if s["trascrizione"] not in letti:
            letti[s["trascrizione"]] = titolo_da_file(s["trascrizione"])
        if letti[s["trascrizione"]]:
            applica_titolo(db, s["id"], letti[s["trascrizione"]])


def c_apri(a):
    prog = cartella_progetto(a.progetto, qui=a.qui)
    nuovo = not (prog / "pannello" / "pannello.db").exists()
    db = Db(prog, crea=True)
    if db.meta("cartella") != prog.name:
        db.set_meta("cartella", prog.name)      # la cartella è stata rinominata: il progetto prende il nome nuovo
    dest = prog / "pannello"
    for nome in ("pannello.py",) + PAGINE:
        sorgente = QUI / nome if nome == "pannello.py" else file_pagina(nome)
        if sorgente and sorgente.resolve() != (dest / nome).resolve():
            if not (dest / nome).exists() or (dest / nome).read_bytes() != sorgente.read_bytes():
                shutil.copyfile(sorgente, dest / nome)
    istruzioni = next((f for f in (QUI / "istruzioni.md", QUI.parent / "references" / "pannello.md") if f.exists()), None)
    if istruzioni and istruzioni.resolve() != (dest / "istruzioni.md").resolve():
        shutil.copyfile(istruzioni, dest / "istruzioni.md")
    (dest / "consegne").mkdir(exist_ok=True)      # qui gli agenti scrivono i file di consegna
    for s in db.tutti("SELECT * FROM sessioni WHERE fine IS NULL"):
        ultimo = db.uno("""SELECT MAX(t) FROM (SELECT MAX(ultima_attivita) t FROM {T} WHERE sessione_id=?
                           UNION ALL SELECT MAX(creato) FROM messaggi WHERE sessione_id=?
                           UNION ALL SELECT MAX(creato) FROM risposte WHERE sessione_id=?)""", s["id"], s["id"], s["id"])[0]
        db.q("UPDATE sessioni SET fine=? WHERE id=?", ultimo or s["inizio"], s["id"])
        print(f"La sessione {s['id']}{db.detta(s['id'])} era ancora aperta: chiusa.")
    chiudi_servizio(db)      # le righe di servizio delle sessioni passate non restano mai aperte
    passate = db.uno("SELECT COUNT(*) FROM sessioni s WHERE " + CON_LAVORO)[0]
    vecchia = (prog / "BACHECA.md").exists() or (prog / "docs" / "estratti").is_dir()
    nome = pulisci_nome(" ".join(a.nome or [])) or None
    sid = db.q("INSERT INTO sessioni(inizio, nome, nome_origine) VALUES(?,?,?)", adesso(), nome,
               "orchestratore" if nome else None).lastrowid
    db.con.commit()
    # Claude Code dice ai comandi quale sessione li lancia: la trascrizione e il titolo si trovano subito
    claude_id = os.environ.get("CLAUDE_CODE_SESSION_ID") or ""
    trascr = trascrizione_di(claude_id)
    if trascr:
        db.q("UPDATE sessioni SET claude_sessione=?, trascrizione=? WHERE id=?", claude_id, str(trascr), sid)
        db.con.commit()
        applica_titolo(db, sid, titolo_da_file(trascr))
    elif claude_id:
        db.q("UPDATE sessioni SET claude_sessione=? WHERE id=?", claude_id, sid)
        db.con.commit()
    aggiorna_titoli_passati(db)
    # lavori da fare rimasti in lavorazione da una sessione chiusa: decide l'utente se riprenderli o rimandarli
    rimasti = db.tutti("SELECT * FROM da_fare WHERE stato='in_lavorazione' AND COALESCE(sessione_lavoro, 0)<>? ORDER BY id", sid)
    # i messaggi aperti dei loro compiti non si ripropongono e non si chiudono: restano finché l'utente non decide
    # (se rimanda li chiude il rinvio, e tornano alla ripresa). Gli altri si ripropongono nel primo messaggio
    domande_lavoro, sospesi = {}, []
    for m in db.tutti("""SELECT m.id, m.sessione_id, m.compito_id, m.testo, m.ripropone_id, c.da_fare_id FROM messaggi m
                         LEFT JOIN {T} c ON c.id=m.compito_id WHERE m.stato='aperto' ORDER BY m.id"""):
        if db.uno("SELECT 1 FROM regole WHERE messaggio_id=? AND stato='proposta'", m["id"]):
            continue      # una proposta di regola resta dov'è finché l'utente non decide: non si ripropone e non si chiude
        lid = m["da_fare_id"] or (lavoro_del_messaggio(db, m["id"]) if m["ripropone_id"] else None)
        if lid in {l["id"] for l in rimasti}:
            domande_lavoro.setdefault(lid, []).append(m)
        else:
            sospesi.append(m)
    in_sospeso = len(sospesi)
    # i compiti di un lavoro da fare in sospeso non si riprendono: aspettano che l'utente chieda il lavoro
    aperti = db.tutti("SELECT c.* FROM {T} c WHERE " + NON_CHIUSI + " AND " + FUORI_DA_FARE + " ORDER BY c.id")
    fermi = db.tutti("SELECT c.* FROM {T} c WHERE " + TAPPETO_FERMO + " AND " + FUORI_DA_FARE + " ORDER BY c.id")
    non_letti = (db.uno("SELECT COUNT(*) FROM risposte WHERE letto=0")[0]
                 + db.uno("SELECT COUNT(*) FROM feedback WHERE letto=0")[0])
    novita_da_fare = (db.uno("SELECT COUNT(*) FROM da_fare_storia WHERE letto=0")[0]
                      + db.uno("SELECT COUNT(*) FROM da_fare WHERE ripresa_chiesta IS NOT NULL AND COALESCE(ripresa_letta, 0)=0")[0])
    partenza = next((p for p, t in _RISALITO.items() if t == prog), None)
    if partenza:
        print(f"Progetto già esistente in {prog}: mi aggancio lì (il comando è partito da {partenza}).")
    print(f"Sessione {sid}{db.detta(sid)} aperta ({db.marcatore('S', sid)}).")
    s = db.uno("SELECT nome_origine FROM sessioni WHERE id=?", sid)
    if s["nome_origine"] == "claude":
        print("Il nome è il titolo di questa sessione di Claude: lo seguo se cambia.")
    elif not db.detta(sid):
        print("La sessione non ha un nome: quando conosci la richiesta dell'utente, nome-sessione \"titolo della sessione "
              "di Claude, o 2-5 parole che dicono il lavoro\"")
    print(f"Progetto «{db.nome_progetto()}», cartella {prog} (pannello {'creato ora' if nuovo else 'già presente'}).")
    print(f"Sessioni passate con lavoro: {passate}. Configurazione: {'registrata' if db.meta('config') else 'assente'}. "
          f"Vecchia bacheca nel progetto: {'sì' if vecchia else 'no'}.")
    stampa_regole(db, rifiutate=True)
    regole_nuove = db.uno("SELECT COUNT(*) FROM regole WHERE letto=0")[0]
    if regole_nuove:
        print(quanti(regole_nuove, "regola decisa o cambiata", "regole decise o cambiate") + " dall'utente e non letta da te: esegui novita")
    if non_letti:
        print(quanti(non_letti, "risposta o feedback dell'utente non letto", "risposte o feedback dell'utente non letti")
              + ": esegui novita")
    if novita_da_fare:
        print(f"{num(novita_da_fare)} novità dell'utente sui lavori da fare, dalla pagina: esegui novita")
    note = db.uno("SELECT COUNT(*) FROM note_utente WHERE letto=0")[0]
    if note:
        print(quanti(note, "nota dell'utente non letta", "note dell'utente non lette") + ": esegui novita")
    if remoto_acceso(db):
        print("Nella sessione passata l'utente lavorava in remote control. Se lo è ancora, continua così: ogni messaggio "
              "anche in chat, testo intero, e ogni sua risposta in chat registrata nel pannello. Se è al PC: remoto spento")
    # tre gruppi: un «consegnato» aspetta solo il giudizio dell'utente, gli altri ripartono con un agente nuovo; quelli
    # di un lavoro da fare rimasto in lavorazione da una sessione chiusa aspettano la risposta dell'utente sul lavoro
    del_lavoro = {}
    for c in sorted(list(aperti) + list(fermi), key=lambda c: c["id"]):
        if c["da_fare_id"] in {l["id"] for l in rimasti}:
            del_lavoro.setdefault(c["da_fare_id"], []).append(c)
    in_attesa_lavoro = {c["id"] for g in del_lavoro.values() for c in g}
    aperti = [c for c in aperti if c["id"] not in in_attesa_lavoro]
    fermi = [c for c in fermi if c["id"] not in in_attesa_lavoro]
    giudizio = [c for c in aperti if c["stato"] == "consegnato"]
    riprendere = sorted([c for c in aperti if c["stato"] != "consegnato"] + fermi, key=lambda c: c["id"])
    n_domande_lavoro = sum(len(g) for g in domande_lavoro.values())
    if in_sospeso or giudizio or riprendere or in_attesa_lavoro or n_domande_lavoro:
        print("Dalle sessioni passate: " + ", ".join((
            quanti(in_sospeso, "messaggio", "messaggi") + " senza risposta",
            quanti(len(giudizio), "compito consegnato che aspetta", "compiti consegnati che aspettano") + " il giudizio",
            quanti(len(riprendere), "compito", "compiti") + " da riprendere")
            + ((quanti(len(in_attesa_lavoro), "compito", "compiti") + " di lavori da fare rimasti in lavorazione, che "
                + ("aspetta" if len(in_attesa_lavoro) == 1 else "aspettano") + " la risposta dell'utente sul lavoro",)
               if in_attesa_lavoro else ())
            + ((quanti(n_domande_lavoro, "domanda aperta", "domande aperte") + " di lavori da fare rimasti in lavorazione",)
               if n_domande_lavoro else ())) + ".")
    for m in sospesi:      # tutti: «chiudi-messaggio --passati» li chiude tutti (non quelli dei lavori rimasti in lavorazione)
        sul = f", sul compito {m['compito_id']}" if m["compito_id"] else ""
        print(f"  messaggio {m['id']} (sessione {m['sessione_id']}{db.detta(m['sessione_id'])}{sul}): "
              f"«{_accorcia(' '.join((m['testo'] or '').split()), 100)}»")
        _stampa_opzioni(db, m["id"])
    if in_sospeso:
        print("Riproponili nel primo messaggio, poi chiudili: chiudi-messaggio --passati")

    def elenca(gruppo):
        for c in gruppo[:15]:
            print(f"  compito {c['id']} ({c['agente'] or 'agente'}, {c['stato']}{', tappeto steso' if c['stato'] == 'passato' else ''}): "
                  f"«{_accorcia(' '.join((c['compito_sintetico'] or '').split()), 80)}»")
        if len(gruppo) > 15:
            print(f"  e altri {len(gruppo) - 15}: li elenca «stato».")

    if giudizio:
        print("Consegnati, aspettano il giudizio dell'utente:")
        elenca(giudizio)
        print("Riproponi la domanda nel primo messaggio, senza lanciare agenti. Se va bene: feedback --id n --esito ok. "
              "Solo se va cambiato: feedback --id n --esito cambia, poi un agente nuovo con compito ... --segue n")
    if riprendere:
        print("Da riprendere con un agente nuovo (compito ... --segue n):")
        elenca(riprendere)
    if aperti:
        print(STESSA_CONVERSAZIONE)
    sospesi_df = db.tutti("SELECT * FROM da_fare WHERE stato='sospeso' ORDER BY id")
    if sospesi_df:
        print(f"Lavori da fare in sospeso: {len(sospesi_df)}. Nel primo messaggio solo quanti sono (stanno nella scheda «Da fare»). "
              "Non li riprendi se l'utente non lo chiede.")
        for l in sospesi_df[:15]:
            _stampa_da_fare(db, l)
        if len(sospesi_df) > 15:
            print(f"  e altri {len(sospesi_df) - 15}: li elenca «da-fare».")
    if rimasti:
        print(f"Lavori da fare rimasti in lavorazione in una sessione chiusa: {len(rimasti)}. " + RIMASTI_IN_LAVORAZIONE)
        for l in rimasti:
            print(f"  lavoro {l['id']}: «{l['titolo']}» (sessione {l['sessione_lavoro']}{db.detta(l['sessione_lavoro'])})")
            if del_lavoro.get(l["id"]):
                print(f"  Aspettano la risposta dell'utente sul lavoro {l['id']}, riprendere o rimandare:")
                for c in del_lavoro[l["id"]]:
                    print(f"    compito {c['id']} ({c['agente'] or 'agente'}, {c['stato']}"
                          f"{', tappeto steso' if c['stato'] == 'passato' else ''}): "
                          f"«{_accorcia(' '.join((c['compito_sintetico'] or '').split()), 80)}»")
            if domande_lavoro.get(l["id"]):
                print(f"  Domande aperte del lavoro {l['id']}: restano finché l'utente non decide. Non chiuderle: se lo rimanda "
                      "le chiude il rinvio, e tornano alla ripresa; se lo riprende restano aperte come sono.")
                for m in domande_lavoro[l["id"]]:
                    sul = f", sul compito {m['compito_id']}" if m["compito_id"] else f", ripropone il messaggio {m['ripropone_id']}"
                    print(f"    messaggio {m['id']} (sessione {m['sessione_id']}{db.detta(m['sessione_id'])}{sul}): "
                          f"«{_accorcia(' '.join((m['testo'] or '').split()), 100)}»")
                    _stampa_opzioni(db, m["id"], "      ")
    if partenza:
        print(f"Comandi da qui in poi, dalla cartella {prog}: python pannello/pannello.py <comando> "
              f"(da qualunque cartella: python \"{prog / 'pannello' / 'pannello.py'}\" <comando>)")
    else:
        print("Comandi da qui in poi: python pannello/pannello.py <comando>")


def trova_edge():
    """Il comando che avvia Microsoft Edge, come elenco; None se su questo computer non c'è."""
    if os.name == "nt":
        import winreg
        candidati = []
        for radice in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                candidati.append(winreg.QueryValue(radice, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"))
            except OSError:
                pass
        candidati += [str(Path(os.environ[v]) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
                      for v in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA") if os.environ.get(v)]
        return next(([c] for c in (c.strip('"') for c in candidati) if c and os.path.isfile(c)), None)
    if sys.platform == "darwin":
        app = "/Applications/Microsoft Edge.app"
        return ["open", "-a", app] if os.path.isdir(app) else None
    return next(([c] for c in (shutil.which("microsoft-edge"), shutil.which("microsoft-edge-stable")) if c), None)


def apri_nel_browser(url, scelto=""):
    """Apre la pagina nel browser scelto con «config browser=...» («edge», oppure il nome o il percorso di un programma).
    Senza scelta, nel browser predefinito del computer. False se non parte."""
    scelto = (scelto or "").strip()
    if not scelto:
        try:
            return bool(webbrowser.open(url))
        except Exception:
            return False
    if scelto.lower() in ("edge", "msedge", "microsoft edge"):
        comando = trova_edge()
    else:
        programma = shutil.which(scelto) or (scelto if os.path.isfile(scelto) else None)
        comando = [programma] if programma else (["open", "-a", scelto] if sys.platform == "darwin" else None)
    if not comando:
        return False
    opz = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "close_fds": True}
    if os.name == "nt":
        opz["creationflags"] = 0x00000008 | 0x00000200   # staccato dal terminale, gruppo proprio
    else:
        opz["start_new_session"] = True
    try:
        subprocess.Popen(comando + [url], **opz)
        return True
    except OSError:
        return False


def c_pagina(a):
    prog = cartella_progetto(a.progetto)
    db = Db(prog)
    uid = db.meta("uid")
    porta = int(db.meta("porta") or 0)
    accesa = ping(porta, uid) if porta else None
    if accesa and accesa.get("impronta") != impronta():
        # la pagina è rimasta accesa da prima di un aggiornamento dello script: gira ancora il codice vecchio
        spegni(porta, uid)
        accesa = None
        print("Lo script è cambiato da quando la pagina è stata accesa: l'ho spenta e la riaccendo.")
    if not accesa:
        porta = porta_libera(porta or 8765)
        db.set_meta("porta", porta)
        registro = open(prog / "pannello" / "server.log", "a", encoding="utf-8")
        opz = {"stdin": subprocess.DEVNULL, "stdout": registro, "stderr": registro, "close_fds": True}
        if os.name == "nt":
            opz["creationflags"] = 0x00000008 | 0x00000200   # staccato dal terminale, gruppo proprio
        else:
            opz["start_new_session"] = True
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--progetto", str(prog), "servi", "--porta", str(porta)], **opz)
        for _ in range(40):
            if ping(porta, uid):
                break
            time.sleep(0.25)
        else:
            esci(f"La pagina non è partita. Guarda pannello/server.log. Porta provata: {porta}.")
    url = f"http://127.0.0.1:{porta}/"
    if not a.senza_browser:
        scelto = (db.config().get("browser") or "").strip()
        if not apri_nel_browser(url, scelto):
            print((f"Il browser scelto («{scelto}») non è partito o non c'è: " if scelto else "Non sono riuscito ad aprire il browser: ")
                  + "dai all'utente l'indirizzo da aprire. Per sceglierne uno: config browser=edge (o il nome o il percorso di un altro programma).")
    print(f"Pagina: {url}")


def c_servi(a):
    prog = cartella_progetto(a.progetto)
    Db(prog)                                   # prepara le tabelle una volta
    srv = ThreadingHTTPServer(("127.0.0.1", a.porta), Gestore)
    srv.daemon_threads = True
    srv.prog = prog
    srv.impronta = impronta()
    ferma = threading.Event()
    threading.Thread(target=_giro_sincronizza, args=(prog, ferma), daemon=True).start()
    print(f"[{adesso()}] pannello in ascolto su http://127.0.0.1:{a.porta}/ per {prog}", flush=True)
    try:
        srv.serve_forever()
    finally:
        ferma.set()


def c_ferma(a):
    db = Db(cartella_progetto(a.progetto))
    porta = int(db.meta("porta") or 0)
    if not porta or not ping(porta, db.meta("uid")):
        return print("La pagina non era accesa.")
    spegni(porta, db.meta("uid"))
    print("Pagina spenta.")


def c_chiudi(a):
    db = Db(cartella_progetto(a.progetto))
    s = db.sessione_o_esci()
    sincronizza(db)
    db.q("UPDATE sessioni SET fine=? WHERE id=?", adesso(), s["id"])
    db.con.commit()
    servizio = chiudi_servizio(db)
    r = riassunto_sessione(db, db.uno("SELECT * FROM sessioni WHERE id=?", s["id"]))
    print(f"Sessione {s['id']}{db.detta(s['id'])} chiusa: {quanti(r['agenti'], 'agente', 'agenti')}, {num(r['token'])} token, "
          f"{num(r['token_equivalenti'])} token calcolati, costo {soldi(r['costo'])}.")
    if servizio:
        print(f"{quanti(servizio, 'riga di servizio era ancora aperta: chiusa', 'righe di servizio erano ancora aperte: chiuse')}.")
    for l in db.tutti("SELECT id, titolo FROM da_fare WHERE stato='in_lavorazione' AND sessione_lavoro=? ORDER BY id", s["id"]):
        print(f"Il lavoro da fare {l['id']} «{l['titolo']}» resta in lavorazione: in una conversazione nuova chiedi all'utente "
              f"se riprenderlo o rimandarlo; se riparti in questa conversazione, con gli stessi agenti, riprendi --id {l['id']} "
              "e continui, senza domanda.")


def c_nome_sessione(a):
    db = Db(cartella_progetto(a.progetto))
    if a.id:
        s = db.uno("SELECT * FROM sessioni WHERE id=?", a.id)
        if not s:
            esci(f"La sessione {a.id} non esiste.")
    else:
        s = db.sessione_o_esci()
    chi = {"utente": ", dato dall'utente", "prima": ", dato prima che la pagina distinguesse chi lo dà",
           "claude": ": è il titolo della sessione di Claude", "orchestratore": ", dato dall'orchestratore"}
    if not a.nome:
        return print(f"Sessione {s['id']}: " + (f"nome «{s['nome']}»{chi.get(s['nome_origine'], '')}." if s["nome"] else "senza nome."))
    # il nome arriva dalla riga di comando, mai dallo standard input; più parole senza virgolette si riuniscono
    nuovo = pulisci_nome(" ".join(a.nome))
    if not a.dall_utente and nuovo != (s["nome"] or "") and (
            s["nome_origine"] in ORIGINI_PROTETTE or (s["nome_origine"] == "claude" and s["nome"])):
        # mai in silenzio sopra un nome dell'utente o il titolo che la sessione ha in Claude
        return print(f"Sessione {s['id']}: tengo il nome «{s['nome']}»{chi.get(s['nome_origine'], '')}. "
                     "Se è l'utente a chiedere il nome nuovo: nome-sessione --dall-utente \"...\"")
    nome = salva_nome_sessione(db, s["id"], nuovo, "utente" if a.dall_utente else "orchestratore")
    print(f"Sessione {s['id']}: " + (f"nome «{nome}»{chi.get('claude', '') if not nuovo and nome else ''}." if nome else "nome tolto."))


def c_config(a):
    db = Db(cartella_progetto(a.progetto))
    cfg = db.config()
    if a.coppie:
        salvata = {}
        try:
            salvata = json.loads(db.meta("config") or "{}")
        except Exception:
            pass
        cambiate = 0
        for coppia in a.coppie:
            if "=" not in coppia:
                esci(f"Scrivi chiave=valore, non «{coppia}».")
            k, v = coppia.split("=", 1)
            k = k.strip()
            if k in CHIAVI_TOLTE:
                print(f"Avviso: «{k}» non c'è più, la skill non controlla più percentuali di consumo o di contesto. "
                      f"Non la salvo. Chiavi: {', '.join(CONFIG_BASE)}.")
                continue
            if k not in CONFIG_BASE:
                print(f"Avviso: «{k}» non è una chiave della configurazione, non la salvo. Chiavi: {', '.join(CONFIG_BASE)}.")
                continue
            if k in CHIAVI_NUMERICHE:
                n = numero_config(v)
                if n is None:
                    esci(f"«{k}» vuole un numero intero: «{v.strip()}» non va bene. Non ho salvato niente.")
                salvata[k] = n
            else:
                salvata[k] = v.strip()
            cambiate += 1
        if cambiate:
            db.set_meta("config", json.dumps(salvata, ensure_ascii=False))
            cfg = db.config()
            print("Configurazione salvata.")
    for k, v in cfg.items():
        print(f"{k} = {v if v != '' else '(vuoto)'}")


def c_compito(a):
    db = Db(cartella_progetto(a.progetto))
    s = db.sessione_o_esci()
    prima = db.compito(a.segue) if a.segue else None
    lavoro = db.lavoro(a.da_fare) if a.da_fare else None
    if not lavoro and prima and prima["da_fare_id"] and not a.servizio:
        lavoro = db.uno("SELECT * FROM da_fare WHERE id=?", prima["da_fare_id"])      # chi continua un compito resta nel suo lavoro
    sintesi = testo_da(a, "sintesi")
    if not sintesi:
        esci("Manca la sintesi del compito: --sintesi \"...\" oppure --sintesi-file percorso. Non ho creato niente.")
    cid = db.q("""INSERT INTO {T}(sessione_id, agente, modello, effort, compito_sintetico, creato, stato, segue_id, servizio, da_fare_id)
                  VALUES(?,?,?,?,?,?,?,?,?,?)""",
               s["id"], a.agente, a.modello, a.effort, sintesi, adesso(), "in corso", a.segue, 1 if a.servizio else 0,
               lavoro["id"] if lavoro else None).lastrowid
    passato = bool(prima) and prima["stato"] in STATI_APERTI
    if passato:
        # il compito ripreso non resta aperto: altrimenti verrebbe riproposto a ogni avvio
        db.q("UPDATE {T} SET stato='passato', fine=? WHERE id=?", adesso(), a.segue)
    chiusi = []
    if lavoro and lavoro["stato"] == "sospeso":
        # lavoro in sospeso: i messaggi aperti dei suoi compiti non restano in attesa, come al rinvio
        chiusi = messaggi_del_lavoro_dopo(db, lavoro["id"])
        voce_legato(db, lavoro["id"], cid, a.agente, chiusi, s["id"])
    db.con.commit()
    print(f"Compito {cid} creato.")
    if passato:
        print(f"Il compito {a.segue} era ancora aperto: ora è «passato».")
    if lavoro:
        print(f"Legato al lavoro da fare {lavoro['id']} «{lavoro['titolo']}»: le sue consegne entrano nella storia del lavoro.")
        if lavoro["stato"] != "in_lavorazione":
            print(f"Il lavoro {lavoro['id']} è {lavoro['stato'].replace('_', ' ')}: se l'utente ha chiesto di riprenderlo, "
                  f"esegui riprendi --id {lavoro['id']}.")
        _stampa_chiusi(db, chiusi)
    print(f"Prima riga del brief, così com'è: {db.marcatore('C', cid)}")
    if a.agente.strip().lower() not in AGENTI_SENZA_REGOLE and db.uno("SELECT 1 FROM regole WHERE stato='attiva'"):
        print("Riga delle regole, nel brief così com'è: " + riga_regole_brief(db))


def c_consegna(a):
    db = Db(cartella_progetto(a.progetto))
    c = db.compito(a.id)
    sintesi, punti = testo_da(a, "sintesi"), (a.punti or (leggi_file_testo(a.punti_file) if a.punti_file else "")).strip()
    if not sintesi:
        esci("Manca la sintesi dell'output: --sintesi \"...\" oppure --sintesi-file percorso.")
    ora = adesso()
    stato = c["stato"] if c["stato"] in ("chiuso", "passato") else "consegnato"
    servizio = bool(c["servizio"]) and c["stato"] != "passato"
    if servizio:
        stato = "chiuso"      # un agente di servizio non aspetta nessun giudizio: la riga si chiude con la consegna
    db.q("""UPDATE {T} SET output_sintetico=?, punti_chiave=COALESCE(NULLIF(?, ''), punti_chiave), consegna=?,
            consegne=consegne+1, stato=?, fine=CASE WHEN ? THEN COALESCE(fine, ?) ELSE fine END WHERE id=?""",
         sintesi, punti, ora, stato, 1 if servizio else 0, ora, a.id)
    db.con.commit()
    n = registra_file(db, a.id, [p for gruppo in (a.file or []) for p in gruppo])
    lavoro = db.uno("SELECT id FROM da_fare WHERE id=?", c["da_fare_id"]) if c["da_fare_id"] else None
    if lavoro:      # ogni consegna di un compito legato entra nella storia del suo lavoro da fare
        voce_storia(db, lavoro["id"], "lavoro", sintesi, "agente", compito_id=a.id, agente=c["agente"],
                    sessione_id=c["sessione_id"])
        db.con.commit()
    sincronizza(db)
    print(f"Consegna del compito {a.id} registrata" + (f", con {n} file." if n else ".")
          + (f" Entra nella storia del lavoro da fare {lavoro['id']}." if lavoro else "")
          + (" È una riga di servizio: chiusa." if servizio else ""))
    # la sintesi ha le quattro righe del messaggio finale: se ne manca una lo dice, ma la consegna resta salvata.
    # Il confronto ignora grassetto, corsivo e spazi («**Fatto**: …» va bene) e i segni di elenco in testa
    compatta = lambda r: re.sub(r"[\s*_]", "", r).lstrip("-•").lower()
    inizi = [compatta(r) for r in sintesi.splitlines()]
    mancano = [q for q in RIGHE_FINALI if not any(r.startswith(compatta(q)) for r in inizi)]
    if mancano:
        print("Avviso: nella sintesi " + ("manca la riga" if len(mancano) == 1 else "mancano le righe") + " «"
              + "», «".join(mancano) + "». La consegna è salvata così. La prossima volta usa le quattro righe, una ciascuna: "
              + ", ".join(f"«{q} …»" for q in RIGHE_FINALI) + ".")


def c_file(a):
    db = Db(cartella_progetto(a.progetto))
    print(f"File registrati sul compito {a.id}: {registra_file(db, a.id, a.percorsi)}.")


def c_feedback(a):
    db = Db(cartella_progetto(a.progetto))
    db.compito(a.id)
    testo = testo_da(a, "testo")
    if not testo:
        esci("Manca il testo del feedback.")
    salva_feedback(db, a.id, testo, a.esito, a.origine, 1)
    c = db.compito(a.id)
    print(f"Feedback salvato sul compito {a.id}. Stato: {c['stato']}."
          + (" È una riga di servizio: il feedback non ne cambia lo stato." if c["servizio"] and a.esito != "nota" else ""))
    if db.chiusi_dal_feedback:
        print(f"{'Messaggio di consegna chiuso' if len(db.chiusi_dal_feedback) == 1 else 'Messaggi di consegna chiusi'} "
              f"con questo giudizio: {', '.join(str(i) for i in db.chiusi_dal_feedback)}.")


def c_chiudi_compito(a):
    db = Db(cartella_progetto(a.progetto))
    db.compito(a.id)
    db.q("UPDATE {T} SET stato='chiuso', fine=? WHERE id=?", adesso(), a.id)
    db.con.commit()
    print(f"Compito {a.id} chiuso.")


def c_tappeto(a):
    db = Db(cartella_progetto(a.progetto))
    db.compito(a.id)
    testo = testo_da(a, "testo")
    if not testo:
        esci("Manca il testo del tappeto: --testo-file percorso oppure dallo standard input.")
    db.q("UPDATE {T} SET tappeto=?, stato='passato', fine=? WHERE id=?", testo, adesso(), a.id)
    db.con.commit()
    print(f"Tappeto salvato. Il compito {a.id} passa al prossimo agente: crealo con --segue {a.id}.")


def _passaggio(db, c):
    dopo = db.uno("SELECT id FROM {T} WHERE segue_id=? ORDER BY id DESC LIMIT 1", c["id"])
    seguito = (f", continuato dal compito {dopo['id']}" if dopo else
               ", tappeto steso e nessuno lo ha ancora continuato" if c["stato"] == "passato" and c["tappeto"] else "")
    righe = [f"Compito {c['id']} — {c['agente'] or 'agente'} ({c['modello'] or '?'}) — stato: {c['stato']}{seguito}",
             f"Compito dato: {c['compito_sintetico'] or '—'}",
             f"Cosa ha consegnato: {c['output_sintetico'] or '—'}"]
    l = db.uno("SELECT id, titolo, stato, sessione_lavoro FROM da_fare WHERE id=?", c["da_fare_id"]) if c["da_fare_id"] else None
    if l:
        aperta = db.sessione()
        rimasto = l["stato"] == "in_lavorazione" and (not aperta or (l["sessione_lavoro"] or 0) != aperta["id"])
        righe.insert(1, f"Lavoro da fare {l['id']} «{l['titolo']}»: {l['stato'].replace('_', ' ')}"
                        + (" (i suoi compiti non si riprendono finché l'utente non lo chiede)" if l["stato"] == "sospeso" else
                           " (rimasto da una sessione chiusa: i suoi compiti aspettano la risposta dell'utente, riprendere o rimandare)"
                           if rimasto else ""))
    if c["punti_chiave"]:
        righe.append("Punti chiave:\n" + c["punti_chiave"])
    fb = db.tutti("SELECT * FROM feedback WHERE compito_id=? ORDER BY id", c["id"])
    if fb:
        righe.append("Feedback dell'utente:")
        righe += [f"  [{f['esito']}] {f['testo']}" for f in fb]
    fl = db.tutti("SELECT percorso FROM file WHERE compito_id=?", c["id"])
    if fl:
        righe.append("File generati: " + "; ".join(f["percorso"] for f in fl))
    if c["tappeto"]:
        righe.append("Tappeto per chi continua:\n" + c["tappeto"])
    return "\n".join(righe)


def c_leggi(a):
    db = Db(cartella_progetto(a.progetto))
    c = db.compito(a.id)
    campi = {"compito": "compito_intero", "output": "output_intero", "tappeto": "tappeto", "sintesi": "output_sintetico",
             "punti": "punti_chiave"}
    if a.campo == "passaggio":
        return print(_passaggio(db, c))
    if a.campo in ("compito", "output") and not c[campi[a.campo]]:
        sincronizza(db)
        c = db.compito(a.id)
    print(c[campi[a.campo]] or "(vuoto)")


def c_stato(a):
    db = Db(cartella_progetto(a.progetto))
    sincronizza(db)
    if a.id:
        c = db.compito(a.id)
        nf = db.uno("SELECT COUNT(*) FROM feedback WHERE compito_id=?", c["id"])[0]
        print(f"Compito {c['id']} — {c['agente'] or 'agente'} ({c['modello'] or '?'}) — stato: {stato_detto(c)} — "
              f"{quanti(c['consegne'] or 0, 'consegna', 'consegne')}, {nf} feedback — "
              f"identificativo dell'agente: {c['agent_id'] or 'non ancora letto'}.")
        print(f"Consumo: {num(c['token_output'])} token in uscita, {num(c['token_cache_letti'])} di cache riletti in "
              f"{quanti(c['riletture_cache'] or 0, 'volta', 'volte')}, {num(c['token_equivalenti'])} token calcolati, costo {soldi(c['costo_usd'])}.")
        if not c["trascrizione"]:
            print("Trascrizione non ancora agganciata: controlla che il brief inizi con la riga PANNELLO.")
        return
    print(f"Progetto «{db.nome_progetto()}», cartella {db.prog}.")
    stampa_regole(db)
    s = db.sessione()
    if not s:
        return print("Nessuna sessione aperta.")
    r = riassunto_sessione(db, s)
    print(f"Sessione {s['id']}{db.detta(s['id'])} aperta dal {ora_locale(s['inizio'])}: {r['agenti']} {'compito' if r['agenti'] == 1 else 'compiti'}, "
          f"{num(r['token_equivalenti'])} token calcolati, costo {soldi(r['costo'])}.")
    # i compiti di questa sessione e, dalle altre, quelli non chiusi (mai le righe di servizio) o passati con un
    # tappeto che nessuno continua. Delle sessioni passate, un «consegnato» aspetta solo il giudizio; gli altri
    # si riprendono con un agente nuovo
    fermi = {r["id"] for r in db.tutti("SELECT c.id FROM {T} c WHERE " + TAPPETO_FERMO)}
    # lavori da fare rimasti in lavorazione da una sessione chiusa: i loro compiti delle sessioni passate stanno a parte
    rimasti = db.tutti("SELECT * FROM da_fare WHERE stato='in_lavorazione' AND COALESCE(sessione_lavoro, 0)<>? ORDER BY id", s["id"])
    id_rimasti = {l["id"] for l in rimasti}
    del_lavoro = {}
    passati = False      # c'è almeno un compito non chiuso di una sessione passata

    def stampa(c, nota):
        nf = db.uno("SELECT COUNT(*) FROM feedback WHERE compito_id=?", c["id"])[0]
        print(f"#{c['id']} {c['agente'] or 'agente'} · {c['modello'] or '?'} · {stato_detto(c)}{nota}"
              f" · {nf} feedback · {(c['compito_sintetico'] or '')[:70]}")

    for c in db.tutti("SELECT c.* FROM {T} c WHERE c.sessione_id=? OR ((" + NON_CHIUSI + " OR " + TAPPETO_FERMO + ") AND "
                      + FUORI_DA_FARE + ") ORDER BY c.id", s["id"]):
        if c["sessione_id"] != s["id"] and c["da_fare_id"] in id_rimasti:
            del_lavoro.setdefault(c["da_fare_id"], []).append(c)
            continue
        if c["id"] in fermi:
            nota = f" (tappeto steso: da continuare con --segue {c['id']})"
        elif c["sessione_id"] == s["id"] or c["stato"] not in STATI_APERTI:
            nota = ""
        elif c["stato"] == "consegnato":
            nota, passati = " (sessione passata: aspetta il giudizio dell'utente)", True
        else:
            nota, passati = f" (sessione passata: da riprendere con --segue {c['id']})", True
        stampa(c, nota)
    if passati:
        print(STESSA_CONVERSAZIONE)
    if rimasti:
        print(f"Lavori da fare rimasti in lavorazione in una sessione chiusa: {len(rimasti)}. " + RIMASTI_IN_LAVORAZIONE)
        for l in rimasti:
            print(f"Lavoro {l['id']} «{_accorcia(l['titolo'], 60)}» (sessione {l['sessione_lavoro']}{db.detta(l['sessione_lavoro'])})"
                  + (f". Aspettano la risposta dell'utente sul lavoro {l['id']}, riprendere o rimandare:" if del_lavoro.get(l["id"]) else "."))
            for c in del_lavoro.get(l["id"], []):
                stampa(c, " (tappeto steso)" if c["id"] in fermi else "")
    aperti = db.uno("SELECT COUNT(*) FROM messaggi WHERE stato='aperto'")[0]
    print(f"Messaggi in attesa di risposta: {aperti}.")
    _stampa_in_attesa(db)
    gruppi = {k: db.tutti("SELECT id, titolo FROM da_fare WHERE stato=? ORDER BY id", k) for k in ("sospeso", "in_lavorazione")}
    riga = f"Lavori da fare in sospeso: {len(gruppi['sospeso'])}"
    if gruppi["sospeso"]:
        riga += " (" + ", ".join(f"#{l['id']} «{_accorcia(l['titolo'], 40)}»" for l in gruppi["sospeso"][:10]) + \
                (", ..." if len(gruppi["sospeso"]) > 10 else "") + ")"
    if gruppi["in_lavorazione"]:
        riga += ". In lavorazione: " + ", ".join(
            f"#{l['id']} «{_accorcia(l['titolo'], 40)}»" + (" (rimasto da una sessione chiusa: aspetta la risposta dell'utente)"
                                                          if l["id"] in id_rimasti else "") for l in gruppi["in_lavorazione"])
    print(riga + ".")
    promemoria_remoto(db)


def _leggi_messaggio(testo):
    """Testo del messaggio più eventuali blocchi «== OPZIONE» (titolo sulla prima riga, dettaglio sotto)."""
    pezzi = re.split(r"(?mi)^==\s*OPZIONE\b(.*)$", testo)
    corpo, opzioni = pezzi[0].strip(), []
    for i in range(1, len(pezzi), 2):
        righe = [r for r in pezzi[i + 1].strip().splitlines()]
        while righe and not righe[0].strip():
            righe.pop(0)
        if not righe:
            continue
        opzioni.append({"titolo": righe[0].strip(), "dettaglio": "\n".join(righe[1:]).strip(),
                        "consigliata": 1 if "consigliata" in pezzi[i].lower() else 0})
    return corpo, opzioni


def c_messaggio(a):
    db = Db(cartella_progetto(a.progetto))
    s = db.sessione_o_esci()
    corpo, opzioni = _leggi_messaggio(testo_da(a, "testo"))
    if not corpo:
        esci("Il messaggio è vuoto: passalo con --testo-file percorso oppure dallo standard input.")
    legato = db.compito(a.compito) if a.compito else None
    vecchio = db.uno("SELECT id, compito_id FROM messaggi WHERE id=?", a.ripropone) if a.ripropone else None
    if a.ripropone and not vecchio:
        esci(f"Il messaggio {a.ripropone} non esiste. Non ho pubblicato niente.")
    stato = "informativo" if a.senza_risposta and not opzioni else "aperto"
    mid = db.q("INSERT INTO messaggi(sessione_id, compito_id, testo, creato, stato, ripropone_id) VALUES(?,?,?,?,?,?)",
               s["id"], a.compito, corpo, adesso(), stato, a.ripropone).lastrowid
    for i, o in enumerate(opzioni, 1):
        db.q("INSERT INTO opzioni(messaggio_id, ordine, titolo, dettaglio, consigliata) VALUES(?,?,?,?,?)",
             mid, i, o["titolo"], o["dettaglio"], o["consigliata"])
    db.con.commit()
    print(f"Messaggio {mid} pubblicato" + (f" con {quanti(len(opzioni), 'opzione', 'opzioni')}." if opzioni else "."))
    _stampa_opzioni(db, mid, "  ")
    if vecchio:
        print(f"Ripropone il messaggio {vecchio['id']}: prende il suo posto, e il {vecchio['id']} non torna più tra le domande "
              "da riproporre.")
    if legato and stato == "informativo" and legato["stato"] == "consegnato":
        print(f"È una comunicazione: il compito {a.compito} non aspetta un giudizio. Chiudilo con: chiudi-compito --id {a.compito}")
    testo_per_chat(db, mid)


def c_novita(a):
    db = Db(cartella_progetto(a.progetto))
    risposte = db.tutti("""SELECT r.*, m.testo AS domanda, m.compito_id AS compito, o.titolo AS scelta, o.ordine AS n FROM risposte r
                           JOIN messaggi m ON m.id=r.messaggio_id LEFT JOIN opzioni o ON o.id=r.opzione_id
                           WHERE r.letto=0 ORDER BY r.id""")
    fb = db.tutti("SELECT f.*, c.agente, c.compito_sintetico FROM feedback f JOIN {T} c ON c.id=f.compito_id WHERE f.letto=0 ORDER BY f.id")
    voci = db.tutti("SELECT v.*, l.titolo FROM da_fare_storia v JOIN da_fare l ON l.id=v.da_fare_id WHERE v.letto=0 ORDER BY v.id")
    richieste = db.tutti("""SELECT * FROM da_fare WHERE ripresa_chiesta IS NOT NULL AND COALESCE(ripresa_letta, 0)=0
                            ORDER BY ripresa_chiesta, id""")
    note = db.tutti("SELECT * FROM note_utente WHERE letto=0 ORDER BY id")
    regole = db.tutti("SELECT * FROM regole WHERE letto=0 ORDER BY aggiornato, id")
    if not risposte and not fb and not voci and not richieste and not note and not regole:
        print("Nessuna risposta nuova.")
        _stampa_in_attesa(db)
        stampa_regole(db)
        return promemoria_remoto(db)
    for r in risposte:
        inizio = " ".join((r["domanda"] or "").split())[:70]
        sul = f", sul compito {r['compito']}" if r["compito"] else ""
        print(f"Risposta al messaggio {r['messaggio_id']}{sul} («{inizio}…»), da {r['origine']}, {ora_locale(r['creato'], True)}:")
        if r["scelta"]:
            print(f"  Scelta: opzione {r['n']} — {r['scelta']}")
        for riga in (r["testo"] or "").splitlines():
            print("  " + riga)
        proposta = db.uno("SELECT * FROM regole WHERE messaggio_id=?", r["messaggio_id"])
        if proposta and (r["testo"] or "").strip():
            if proposta["stato"] == "proposta":
                print(f"  È la risposta alla proposta di regola R{proposta['id']}, senza un'opzione. Se l'utente la vuole scritta in un "
                      f"altro modo: regola --id {proposta['id']} --accetta con il testo nuovo. Se non la vuole: "
                      f"regola --id {proposta['id']} --rifiuta")
            elif proposta["stato"] == "attiva":
                print(f"  La regola R{proposta['id']} è attiva. Se questo testo la corregge, riscrivila: regola --id {proposta['id']} "
                      "con il testo nuovo da heredoc")
    for f in fb:
        print(f"Feedback scritto dall'utente sul compito {f['compito_id']} ({f['agente'] or 'agente'}: "
              f"{(f['compito_sintetico'] or '')[:60]}) [{f['esito']}]:")
        for riga in (f["testo"] or "").splitlines():
            print("  " + riga)
    for v in voci:      # scritte dall'utente nella pagina
        quando, cosa = ora_locale(v["quando"], True), f"lavoro da fare {v['da_fare_id']} «{v['titolo']}»"
        dal = f", dal messaggio {v['messaggio_id']}" if v["messaggio_id"] else ""
        if v["tipo"] == "nato":
            print(f"L'utente ha messo nei Da fare il {cosa}{dal}, {quando}. È in sospeso: non lo riprendi finché non lo chiede.")
            vecchio = lavoro_fatto(db, lavoro_del_messaggio(db, v["messaggio_id"]) if v["messaggio_id"] else
                                   (db.uno("SELECT da_fare_id FROM {T} WHERE id=?", v["compito_id"]) or {"da_fare_id": None})["da_fare_id"]
                                   if v["compito_id"] else None)
            if vecchio and vecchio != v["da_fare_id"]:
                print(f"  È un lavoro nuovo: il lavoro {vecchio} era già fatto e resta com'è, non è stato riaperto.")
            if not v["messaggio_id"]:
                for riga in _accorcia(v["testo"], 600).splitlines():
                    print("  " + riga)
            _stampa_chiusi_voce(db, v)
        elif v["tipo"] == "rimandato":
            print(f"L'utente ha rimandato il {cosa}{dal}, {quando}: è di nuovo in sospeso. Non lanciare altro su questo lavoro.")
            if stato_prima_della_voce(db, v["da_fare_id"], v["id"]) == "in_lavorazione":
                # era in lavorazione: «cosa resta» è ancora quello di prima della ripresa
                print(f"  Era in lavorazione: aggiorna «cosa resta» con rimanda --id {v['da_fare_id']} (cosa è stato fatto, "
                      "cosa resta). Il rinvio è già contato: non conta di nuovo.")
            _stampa_chiusi_voce(db, v)
        else:
            print(f"Nota dell'utente sul {cosa}, {quando}:")
            for riga in (v["testo"] or "").splitlines():
                print("  " + riga)
    for l in richieste:
        print(f"L'utente vuole riprendere il lavoro da fare {l['id']} «{l['titolo']}» (con «Riprendi ora», {ora_locale(l['ripresa_chiesta'], True)}). "
              f"Quando parti: riprendi --id {l['id']}")
    for nota in note:
        print(f"Nota dell'utente per te, da {nota['origine']}, {ora_locale(nota['creato'], True)}:")
        for riga in (nota["testo"] or "").splitlines():
            print("  " + riga)
    for r in regole:
        print({"aggiunta": "L'utente ha aggiunto la regola", "cambiata": "L'utente ha riscritto la regola",
               "accettata": "L'utente ha accettato la regola", "rifiutata": "L'utente ha rifiutato, e non va riproposta, la regola",
               "tolta": "L'utente ha tolto, e non vale più, la regola", "rimessa": "L'utente ha rimesso la regola"}
              .get(r["novita"], "L'utente ha cambiato la regola") + f" R{r['id']}: «{r['testo']}»")
    if regole:
        print("Gli agenti al lavoro hanno letto le regole di prima: se il cambio li riguarda, scriviglielo adesso.")
    if not a.senza_segnare:
        # solo ciò che è stato stampato: quello che arriva intanto resta da leggere
        for tabella, righe in (("risposte", risposte), ("feedback", fb), ("da_fare_storia", voci), ("note_utente", note)):
            if righe:
                db.q(f"UPDATE {tabella} SET letto=1 WHERE id IN ({','.join(str(r['id']) for r in righe)})")
        for r in regole:      # se intanto l'utente l'ha cambiata di nuovo, resta da leggere
            db.q("UPDATE regole SET letto=1 WHERE id=? AND aggiornato=?", r["id"], r["aggiornato"])
        if richieste:
            db.q(f"UPDATE da_fare SET ripresa_letta=1 WHERE id IN ({','.join(str(r['id']) for r in richieste)}) "
                 "AND ripresa_chiesta IS NOT NULL")
        db.con.commit()
    _stampa_in_attesa(db)
    stampa_regole(db)
    promemoria_remoto(db)


def c_risposta(a):
    db = Db(cartella_progetto(a.progetto))
    # con un'opzione scelta il testo è facoltativo: senza testo il comando non aspetta lo standard input
    testo = testo_da(a, "testo", facoltativo=bool(a.opzione_id))
    if not testo and not a.opzione_id:
        esci("Manca la risposta: passa il testo (heredoc, --testo o --testo-file) oppure --opzione-id.")
    if not db.uno("SELECT 1 FROM messaggi WHERE id=?", a.messaggio):
        esci(f"Il messaggio {a.messaggio} non esiste.")
    if a.opzione_id and not db.uno("SELECT 1 FROM opzioni WHERE id=? AND messaggio_id=?", a.opzione_id, a.messaggio):
        validi = db.tutti("SELECT id, ordine, titolo FROM opzioni WHERE messaggio_id=? ORDER BY ordine", a.messaggio)
        if not validi:
            esci(f"Il messaggio {a.messaggio} non ha opzioni: togli --opzione-id e passa il testo. Non ho salvato niente.")
        print(f"L'opzione {a.opzione_id} non è del messaggio {a.messaggio}. Non ho salvato niente. Le sue opzioni:")
        _stampa_opzioni(db, a.messaggio, "  ")
        sys.exit(1)
    rid = salva_risposta(db, a.messaggio, testo, a.opzione_id, a.origine, 1)
    print(f"Risposta {rid} salvata sul messaggio {a.messaggio}.")
    r = db.uno("SELECT * FROM regole WHERE messaggio_id=?", a.messaggio)
    if r:
        print(f"Il messaggio propone la regola R{r['id']}, che ora è {r['stato']}."
              + (f" Se l'utente la vuole: regola --id {r['id']} --accetta (con il testo nuovo, se l'ha cambiato); se no: --rifiuta"
                 if r["stato"] == "proposta" else ""))


def c_chiudi_messaggio(a):
    db = Db(cartella_progetto(a.progetto))
    if a.passati:
        s = db.sessione()
        # le domande dei compiti di un lavoro da fare in lavorazione restano aperte: decide l'utente sul lavoro
        ids, lasciati = [], []
        in_lavorazione = {r["id"] for r in db.tutti("SELECT id FROM da_fare WHERE stato='in_lavorazione'")}
        for r in db.tutti("""SELECT m.id, m.ripropone_id, l.id AS lid FROM messaggi m LEFT JOIN {T} c ON c.id=m.compito_id
                             LEFT JOIN da_fare l ON l.id=c.da_fare_id AND l.stato='in_lavorazione'
                             WHERE m.stato='aperto' AND m.sessione_id<? ORDER BY m.id""", s["id"] if s else 10 ** 9):
            r = dict(r)
            if db.uno("SELECT 1 FROM regole WHERE messaggio_id=? AND stato='proposta'", r["id"]):
                continue      # una proposta di regola aspetta l'utente: non si chiude con i messaggi vecchi
            if not r["lid"] and r["ripropone_id"]:      # una riproposta senza compito: conta il lavoro della domanda vecchia
                lid = lavoro_del_messaggio(db, r["id"])
                r["lid"] = lid if lid in in_lavorazione else None
            (lasciati if r["lid"] else ids).append(r)
        if lasciati:
            print(f"{'Lasciato aperto' if len(lasciati) == 1 else 'Lasciati aperti'}, perché di lavori da fare in lavorazione "
                  f"(decide l'utente): " + ", ".join(f"{r['id']} (lavoro {r['lid']})" for r in lasciati) + ".")
        ids = [r["id"] for r in ids]
        if not ids:
            return print("Nessun altro messaggio senza risposta dalle sessioni passate." if lasciati else
                         "Nessun messaggio senza risposta dalle sessioni passate.")
    elif a.id:
        m = db.uno("SELECT stato FROM messaggi WHERE id=?", a.id)
        if not m:
            esci(f"Il messaggio {a.id} non esiste.")
        if m["stato"] != "aperto":
            return print(f"Il messaggio {a.id} non era in attesa di risposta (stato: {m['stato']}).")
        ids = [a.id]
    else:
        esci("Indica il messaggio: --id n, oppure --passati per quelli delle sessioni passate.")
    for mid in ids:
        db.q("UPDATE messaggi SET stato='chiuso', letto=1 WHERE id=?", mid)      # riproposto altrove: non resta tra i nuovi
    db.con.commit()
    print(f"{'Messaggio chiuso' if len(ids) == 1 else 'Messaggi chiusi'} senza risposta: {', '.join(str(i) for i in ids)}.")


# ---------------------------------------------------------------- lavori da fare

TIPI_VOCE = {"nato": "nato", "ripreso": "ripreso", "lavoro": "lavoro svolto", "rimandato": "rimandato", "nota": "nota dell'utente",
             "fatto": "fatto", "legato": "compito legato"}
ORIGINI_VOCE = {"pagina": "dalla pagina", "remoto": "da remoto", "chat": "in chat", "agente": "consegna", "orchestratore": "orchestratore"}


def _compiti_aperti_del_lavoro(db, lid):
    return db.tutti("SELECT c.* FROM {T} c WHERE c.da_fare_id=? AND (" + NON_CHIUSI + " OR " + TAPPETO_FERMO + ") ORDER BY c.id", lid)


def _elenca_compiti_aperti(db, lid, cosa):
    aperti = _compiti_aperti_del_lavoro(db, lid)
    if aperti:
        print(f"Compiti legati ancora aperti, {cosa}:")
        for c in aperti:
            print(f"  compito {c['id']} ({c['agente'] or 'agente'}, {c['stato']}): «{_accorcia(' '.join((c['compito_sintetico'] or '').split()), 80)}»")
    return aperti


def c_da_fare(a):
    db = Db(cartella_progetto(a.progetto))
    if a.id:
        l = db.lavoro(a.id)
        print(f"Lavoro da fare {l['id']} «{l['titolo']}» — {l['stato'].replace('_', ' ')}"
              + (f" (sessione {l['sessione_lavoro']}{db.detta(l['sessione_lavoro'])})" if l["stato"] == "in_lavorazione" else "")
              + f" — nato il {ora_locale(l['creato'], True)} nella sessione {l['sessione_id']}{db.detta(l['sessione_id'])}"
              + (f", dal messaggio {l['messaggio_id']}" if l["messaggio_id"] else "")
              + (f", dal compito {l['compito_id']}" if l["compito_id"] else "")
              + f" — rimandato {quanti(l['volte_rimandato'] or 0, 'volta', 'volte')} dopo la nascita"
              + (f", l'ultima il {ora_locale(l['rimandato'], True)}" if l["volte_rimandato"] else "") + ".")
        if l["ripresa_chiesta"]:
            print(f"L'utente ha chiesto di riprenderlo il {ora_locale(l['ripresa_chiesta'], True)}: riprendi --id {l['id']}")
        print("Cosa resta da fare:")
        for riga in (l["resta"] or "—").splitlines():
            print("  " + riga)
        compiti = db.tutti("SELECT * FROM {T} WHERE da_fare_id=? ORDER BY id", l["id"])
        if compiti:
            print("Compiti legati: " + ", ".join(f"#{c['id']} {c['agente'] or 'agente'} ({c['stato']})" for c in compiti) + ".")
        _stampa_domande_rinviate(db, l["id"])
        print("Storia:")
        for v in db.tutti("SELECT * FROM da_fare_storia WHERE da_fare_id=? ORDER BY quando, id", l["id"]):
            chi = ", ".join(x for x in (ORIGINI_VOCE.get(v["origine"], v["origine"] or ""),
                                        f"compito {v['compito_id']}" if v["compito_id"] else "",
                                        v["agente"] or "", f"messaggio {v['messaggio_id']}" if v["messaggio_id"] else "") if x)
            print(f"  [{ora_locale(v['quando'], True)}] sessione {v['sessione_id']} — {TIPI_VOCE.get(v['tipo'], v['tipo'])}"
                  + (f" ({chi})" if chi else "") + (":" if v["testo"] else ""))
            for riga in (v["testo"] or "").splitlines():
                print("    " + riga)
        return
    stati = STATI_DA_FARE if a.tutti else ("sospeso",)
    righe = db.tutti("SELECT * FROM da_fare WHERE stato IN (%s) ORDER BY id" % ",".join("?" * len(stati)), *stati)
    if not righe:
        return print("Nessun lavoro da fare in sospeso." if not a.tutti else "Nessun lavoro da fare.")
    for stato in stati:
        gruppo = [l for l in righe if l["stato"] == stato]
        if gruppo:
            print({"sospeso": "In sospeso", "in_lavorazione": "In lavorazione", "fatto": "Fatti"}[stato] + f": {len(gruppo)}")
            for l in gruppo:
                _stampa_da_fare(db, l)
                if stato == "sospeso" and l["resta"]:
                    print(f"    resta: {_accorcia(' '.join(l['resta'].split()), 120)}")
    print("Un lavoro con tutta la storia: da-fare --id n")


def c_dopo(a):
    db = Db(cartella_progetto(a.progetto))
    if a.messaggio:
        if not db.uno("SELECT 1 FROM messaggi WHERE id=?", a.messaggio):
            esci(f"Il messaggio {a.messaggio} non esiste.")
        testo = testo_da(a, "testo", facoltativo=True)
        fatto = lavoro_fatto(db, lavoro_del_messaggio(db, a.messaggio))
        lid, esito = messaggio_nei_da_fare(db, a.messaggio, "chat", pulisci_titolo(a.titolo), testo or None)
        if esito == "gia":
            return print(f"Il messaggio {a.messaggio} è già nei Da fare: lavoro {lid}. Non ho creato niente.")
        l = db.lavoro(lid)
        if esito == "rimandato":
            print(f"Il messaggio {a.messaggio} è di un compito del lavoro da fare {lid} «{l['titolo']}»: niente doppione, "
                  + ("il lavoro era già in sospeso, il rinvio non conta di nuovo" if db.era_sospeso else "il lavoro è di nuovo in sospeso")
                  + f" (rimandato {quanti(l['volte_rimandato'], 'volta', 'volte')})."
                  + (" «Cosa resta da fare» è il testo nuovo." if testo else ""))
        else:
            print(f"Lavoro da fare {lid} «{l['titolo']}» in sospeso, dal messaggio {a.messaggio}."
                  + (f" È un lavoro nuovo: il lavoro {fatto} del messaggio è già fatto e resta com'è." if fatto else ""))
        _stampa_chiusi(db, db.chiusi_dal_rinvio)
        return print(f"Sul messaggio {a.messaggio} ho registrato la risposta «Lo facciamo dopo».")
    fatto = None
    if a.compito:
        c = db.compito(a.compito)
        l = db.uno("SELECT * FROM da_fare WHERE id=?", c["da_fare_id"]) if c["da_fare_id"] else None
        fatto = l["id"] if l and l["stato"] == "fatto" else None
        if l and not fatto:      # un lavoro fatto non si riapre: sotto nasce un lavoro nuovo
            testo = testo_da(a, "testo", facoltativo=True)
            gia, chiusi = rimanda_da_fare(db, l["id"], testo or f"Lo facciamo dopo (compito {a.compito}).", "chat",
                                          nuovo_resta=bool(testo))
            db.con.commit()
            print(f"Il compito {a.compito} è del lavoro da fare {l['id']} «{l['titolo']}»: niente doppione, il lavoro è "
                  + ("già in sospeso, il rinvio non conta di nuovo." if gia else "di nuovo in sospeso.")
                  + (" «Cosa resta da fare» è il testo nuovo." if testo else
                     f" Per una nota su cosa è fatto e cosa resta: rimanda --id {l['id']}"))
            return _stampa_chiusi(db, chiusi)
    testo = testo_da(a, "testo", facoltativo=True)
    titolo = pulisci_titolo(a.titolo) or titolo_da_testo(testo)
    if a.compito and not titolo:
        titolo = titolo_da_testo(db.compito(a.compito)["compito_sintetico"])
    if not titolo:
        esci("Manca il lavoro da fare: --titolo \"...\" e, se serve, il testo (heredoc, --testo o --testo-file). Non ho creato niente.")
    _blocca(db)
    lid = nuovo_da_fare(db, titolo, testo, "chat", compito_id=a.compito)
    db.con.commit()
    print(f"Lavoro da fare {lid} «{titolo}» in sospeso" + (f", dal compito {a.compito}" if a.compito else "")
          + (f". È un lavoro nuovo: il lavoro {fatto} del compito è già fatto e resta com'è" if fatto else "")
          + ". Lo vedi nella scheda «Da fare»; non lo riprendi finché l'utente non lo chiede.")
    _stampa_chiusi(db, db.chiusi_dal_rinvio)


def _stampa_chiusi(db, ids, rientro=""):
    """I messaggi dei compiti del lavoro chiusi in automatico dal rinvio: numero e prima riga."""
    if ids:
        uno = len(ids) == 1
        print(f"{rientro}{'Messaggio chiuso' if uno else 'Messaggi chiusi'} in automatico con il rinvio "
              f"(risposta «Lo facciamo dopo», non dell'utente), non più in attesa. Non {'riproporlo' if uno else 'riproporli'} "
              f"ora: alla ripresa riprendi {'lo elenca' if uno else 'li elenca'}, se {'resta' if uno else 'restano'} senza risposta.")
        for mid in ids:
            m = db.uno("SELECT compito_id, testo FROM messaggi WHERE id=?", mid)
            sul = f", sul compito {m['compito_id']}" if m and m["compito_id"] else ""
            print(f"{rientro}  messaggio {mid}{sul}: «{_accorcia(' '.join(((m['testo'] if m else '') or '').split()), 90)}»")


def _stampa_chiusi_voce(db, v):
    _stampa_chiusi(db, numeri_chiusi(v["chiusi"]), "  ")


def pulisci_titolo(t):
    return _accorcia(" ".join(str(t or "").split()), LUNGHEZZA_TITOLO)


def c_riprendi(a):
    db = Db(cartella_progetto(a.progetto))
    s = db.sessione_o_esci()
    l = db.lavoro(a.id)
    if l["stato"] == "in_lavorazione" and l["sessione_lavoro"] == s["id"]:
        print(f"Il lavoro da fare {l['id']} è già in lavorazione in questa sessione.")
    else:
        testo = testo_da(a, "testo", facoltativo=True)
        chiesta = l["ripresa_chiesta"]
        if not testo and chiesta:
            testo = f"Su richiesta dell'utente dalla pagina («Riprendi ora» del {ora_locale(chiesta, True)})."
        if l["stato"] == "in_lavorazione" and not testo:
            testo = f"Era in lavorazione nella sessione {l['sessione_lavoro']}, chiusa."
        db.q("""UPDATE da_fare SET stato='in_lavorazione', sessione_lavoro=?, ripresa_chiesta=NULL, ripresa_letta=1,
                aggiornato=?, fine=NULL WHERE id=?""", s["id"], adesso(), l["id"])
        voce_storia(db, l["id"], "ripreso", testo, "pagina" if chiesta else "chat", sessione_id=s["id"])
        db.con.commit()
        print(f"Lavoro da fare {l['id']} «{l['titolo']}» in lavorazione nella sessione {s['id']}.")
    print("Cosa resta da fare: " + _accorcia(" ".join((l["resta"] or "—").split()), 400))
    # come in «apri»: un consegnato aspetta solo il giudizio. Gli agenti dei compiti di questa sessione ci sono ancora:
    # si continua con loro; quelli di un'altra sessione, e chi ha steso il tappeto, con un agente nuovo
    aperti = _compiti_aperti_del_lavoro(db, l["id"])
    vivo = lambda c: c["sessione_id"] == s["id"] and c["stato"] != "passato"
    giudizio = [c for c in aperti if c["stato"] == "consegnato"]
    stesso = [c for c in aperti if c["stato"] != "consegnato" and vivo(c)]
    continuare = [c for c in aperti if c["stato"] != "consegnato" and not vivo(c)]
    for gruppo, titolo in ((giudizio, "Compiti legati consegnati, aspettano il giudizio dell'utente (feedback --id n --esito ok, "
                                      "o --esito cambia e poi la correzione: allo stesso agente se il compito è di questa "
                                      "sessione, se no compito ... --segue n)"),
                           (stesso, "Compiti legati di questa sessione, da continuare con lo stesso agente: gli mandi la "
                                    "correzione o il seguito. compito ... --segue n solo se quell'agente non c'è più"),
                           (continuare, "Compiti legati da continuare con compito ... --segue n")):
        if gruppo:
            print(titolo + ":")
            for c in gruppo:
                print(f"  compito {c['id']} ({c['agente'] or 'agente'}, {c['stato']}"
                      f"{', tappeto steso' if c['stato'] == 'passato' else ''}): "
                      f"«{_accorcia(' '.join((c['compito_sintetico'] or '').split()), 80)}»")
    if not aperti:
        print("Nessun compito legato aperto.")
    elif any(c["sessione_id"] != s["id"] for c in continuare):
        print(DUE_STRADE)
    ancora = [m for m in db.tutti("""SELECT m.id, m.compito_id, m.ripropone_id, m.testo, c.da_fare_id FROM messaggi m
                                     LEFT JOIN {T} c ON c.id=m.compito_id WHERE m.stato='aperto' ORDER BY m.id""")
              if m["da_fare_id"] == l["id"] or (m["ripropone_id"] and lavoro_del_messaggio(db, m["id"]) == l["id"])]
    if ancora:
        print("Domande ancora aperte: " + "; ".join(
            f"messaggio {m['id']}" + (f", sul compito {m['compito_id']}" if m["compito_id"] else
                                      f", ripropone il messaggio {m['ripropone_id']}")
            + f": «{_accorcia(titolo_da_testo(m['testo']), 70)}»" for m in ancora) + ".")
    _stampa_domande_rinviate(db, l["id"])
    print(f"Compiti nuovi per questo lavoro: compito ... --da-fare {l['id']}. Storia intera: da-fare --id {l['id']}")


def c_rimanda(a):
    db = Db(cartella_progetto(a.progetto))
    l = db.lavoro(a.id)
    testo = testo_da(a, "testo")
    if not testo:
        esci("Manca la nota: cosa è fatto e cosa resta (heredoc, --testo o --testo-file). Non ho cambiato niente.")
    gia, chiusi = rimanda_da_fare(db, l["id"], testo, "chat")
    db.con.commit()
    l = db.lavoro(a.id)
    if gia:
        print(f"Il lavoro da fare {l['id']} «{l['titolo']}» era già in sospeso: «cosa resta da fare» è la nota nuova, "
              f"la nota è nella storia. Il rinvio non conta di nuovo (rimandato {quanti(l['volte_rimandato'], 'volta', 'volte')}).")
    else:
        print(f"Lavoro da fare {l['id']} «{l['titolo']}» di nuovo in sospeso (rimandato {quanti(l['volte_rimandato'], 'volta', 'volte')}). "
              "«Cosa resta da fare» è la nota nuova.")
    _stampa_chiusi(db, chiusi)
    _elenca_compiti_aperti(db, l["id"], "restano fermi finché l'utente non chiede il lavoro")


def c_fatto(a):
    db = Db(cartella_progetto(a.progetto))
    l = db.lavoro(a.id)
    if l["stato"] == "fatto":
        return print(f"Il lavoro da fare {l['id']} era già fatto ({ora_locale(l['fine'], True)}).")
    testo = testo_da(a, "testo", facoltativo=True)
    ora = adesso()
    db.q("UPDATE da_fare SET stato='fatto', fine=?, aggiornato=?, ripresa_chiesta=NULL, ripresa_letta=1 WHERE id=?", ora, ora, l["id"])
    voce_storia(db, l["id"], "fatto", testo, "orchestratore")
    db.con.commit()
    print(f"Lavoro da fare {l['id']} «{l['titolo']}» fatto.")
    _elenca_compiti_aperti(db, l["id"], "chiudili con feedback --esito ok o chiudi-compito")


def c_lega_compito(a):
    db = Db(cartella_progetto(a.progetto))
    c = db.compito(a.id)
    l = db.lavoro(a.da_fare)
    if c["servizio"]:
        esci(f"Il compito {a.id} è una riga di servizio: non si lega a un lavoro da fare.")
    prima = c["da_fare_id"]
    db.q("UPDATE {T} SET da_fare_id=? WHERE id=?", l["id"], a.id)
    # un compito già consegnato porta nella storia la sua ultima consegna, con la data della consegna
    portata = bool(c["output_sintetico"]) and not db.uno(
        "SELECT 1 FROM da_fare_storia WHERE da_fare_id=? AND tipo='lavoro' AND compito_id=? AND COALESCE(testo, '')=?",
        l["id"], a.id, (c["output_sintetico"] or "").strip())
    if portata:
        voce_storia(db, l["id"], "lavoro", c["output_sintetico"], "agente", compito_id=a.id, agente=c["agente"],
                    sessione_id=c["sessione_id"], quando=c["consegna"])
    # su un lavoro in sospeso i messaggi aperti del compito non restano in attesa, come al rinvio
    chiusi = messaggi_del_lavoro_dopo(db, l["id"]) if l["stato"] == "sospeso" else []
    voce_legato(db, l["id"], a.id, c["agente"], chiusi)
    db.con.commit()
    print(f"Compito {a.id} legato al lavoro da fare {l['id']} «{l['titolo']}»"
          + (f" (prima era del lavoro {prima})" if prima and prima != l["id"] else "") + ": le prossime consegne entrano nella sua storia."
          + (f" L'ultima consegna, del {ora_locale(c['consegna'], True)}, è entrata ora." if portata else ""))
    _stampa_chiusi(db, chiusi)


# ---------------------------------------------------------------- regole dell'utente

def c_regole(a):
    db = Db(cartella_progetto(a.progetto))
    titoli = {"attiva": "REGOLE DELL'UTENTE, valgono in ogni sessione di questa cartella",
              "proposta": "Proposte, aspettano l'utente (non valgono ancora)",
              "rifiutata": "Rifiutate dall'utente (non valgono)", "tolta": "Tolte dall'utente (non valgono)"}
    for stato in STATI_REGOLA if a.tutte else ("attiva",):
        righe = db.tutti("SELECT * FROM regole WHERE stato=? ORDER BY id", stato)
        if righe:
            print(f"{titoli[stato]}: {len(righe)}")
            for r in righe:
                print(f"  R{r['id']}. {r['testo']}" + (f" (perché: {r['perche']})" if a.tutte and r["perche"] else ""))
        elif stato == "attiva":
            print("Nessuna regola dell'utente.")


def c_regola(a):
    """L'utente, in chat, chiede di aggiungere, riscrivere, togliere o rimettere una regola, o decide una proposta."""
    db = Db(cartella_progetto(a.progetto))
    azione = next((k for k in AZIONI_REGOLA if getattr(a, k)), None)
    if azione and not a.id:
        esci(f"Indica la regola: regola --id n --{azione}")
    # con «accetta» il testo è facoltativo (l'utente l'ha voluta scritta in un altro modo); con le altre azioni non c'è
    testo = pulisci_regola(testo_da(a, "testo", facoltativo=azione == "accetta")) if azione in (None, "accetta") else ""
    if testo or not azione:
        errore = errore_regola(testo)
        if errore:
            esci(f"Non ho salvato niente: {errore}. Il testo arriva da heredoc, --testo o --testo-file.")
    if not a.id:
        rid, come = aggiungi_regola(db, testo, "chat", 1)
        db.con.commit()
        return print({"nuova": f"Regola R{rid} aggiunta: vale da adesso, in ogni sessione di questa cartella.",
                      "gia": f"La regola c'è già: R{rid}. Non ho creato niente.",
                      "riattivata": f"La regola c'era, non attiva: R{rid} vale di nuovo."}[come])
    r = db.regola(a.id)
    uguale = regola_uguale(db, testo, a.id) if testo else None
    if uguale and uguale["stato"] == "attiva":
        esci(f"Una regola uguale c'è già: R{uguale['id']}. Non ho cambiato niente.")
    if not azione:
        if r["stato"] != "attiva":
            esci(f"La regola R{a.id} è {r['stato']}, non attiva. Non ho cambiato niente. "
                 + ("Per accettarla con il testo nuovo: --accetta" if r["stato"] == "proposta" else "Per rimetterla: --rimetti"))
        riscrivi_regola(db, a.id, testo)
        db.con.commit()
        return print(f"Regola R{a.id} riscritta.")
    if not decidi_regola(db, r, azione, 1, testo or None):
        esci(f"La regola R{a.id} è {r['stato']}: --{azione} qui non vale. Non ho cambiato niente.")
    db.con.commit()
    print(f"Regola R{a.id}: {AZIONI_REGOLA[azione][2]}.")


def c_proponi_regola(a):
    """L'orchestratore ha notato che l'utente vuole una cosa fatta in un certo modo: gli propone di farne una regola.
    Nascono insieme la proposta (scheda «Regole») e il messaggio con le due opzioni: la risposta decide da sola."""
    db = Db(cartella_progetto(a.progetto))
    s = db.sessione_o_esci()
    testo = pulisci_regola(testo_da(a, "testo"))
    errore = errore_regola(testo)
    if errore:
        esci(f"Non ho proposto niente: {errore}. Il testo arriva da heredoc, --testo o --testo-file.")
    perche = " ".join((a.perche or "").split())
    if not perche:
        esci("Non ho proposto niente: --perche è vuoto. Scrivi da cosa lo hai capito (cosa ha detto o corretto l'utente, e quando).")
    if a.compito:
        db.compito(a.compito)
    uguale = regola_uguale(db, testo) if a.comunque else regola_simile(db, testo)
    if uguale:
        esci(f"Non ho proposto niente: dice quasi la stessa cosa della regola R{uguale['id']} ({uguale['stato']}): «{uguale['testo']}»."
             + (" L'utente non la vuole." if uguale["stato"] in ("rifiutata", "tolta") else "")
             + ("" if a.comunque else " Se è davvero un'altra cosa: --comunque"))
    in_attesa = db.uno("SELECT COUNT(*) FROM regole WHERE stato='proposta'")[0]
    if in_attesa >= PROPOSTE_INSIEME:
        esci(f"Non ho proposto niente: {in_attesa} proposte aspettano già l'utente. Riprova quando ne avrà decisa una.")
    _blocca(db)
    rid = nuova_regola(db, testo, "orchestratore", 1, "proposta", perche, a.compito)
    corpo = (f"Ti propongo una regola per questa cartella.\n\n**{testo}**\n\nPerché te la propongo: {perche}\n\n"
             "La aggiungo? Se la vuoi scritta in un altro modo, scrivila nel campo qui sotto senza scegliere un'opzione.")
    mid = db.q("INSERT INTO messaggi(sessione_id, testo, creato, stato) VALUES(?,?,?,'aperto')", s["id"], corpo, adesso()).lastrowid
    opzioni = [db.q("INSERT INTO opzioni(messaggio_id, ordine, titolo, dettaglio, consigliata) VALUES(?,?,?,?,?)",
                    mid, i, titolo, dettaglio, consigliata).lastrowid
               for i, (titolo, dettaglio, consigliata) in enumerate((
                   ("Sì, aggiungila", "Da adesso vale in tutte le sessioni di questa cartella, anche per gli agenti. "
                                      "La cambi o la togli quando vuoi dalla scheda «Regole».", 1),
                   ("No", "Non la aggiungo e non te la ripropongo.", 0)), 1)]
    db.q("UPDATE regole SET messaggio_id=?, opzione_si=?, opzione_no=? WHERE id=?", mid, opzioni[0], opzioni[1], rid)
    db.con.commit()
    print(f"Regola R{rid} proposta con il messaggio {mid}. Non vale finché l'utente non dice sì, e il lavoro non si ferma per aspettarla.")
    _stampa_opzioni(db, mid, "  ")
    testo_per_chat(db, mid)


def c_lezioni(a):
    db = Db(cartella_progetto(a.progetto))
    righe = db.tutti("""SELECT f.esito, f.testo, f.creato, c.id AS cid, c.agente, c.modello, c.compito_sintetico
                        FROM feedback f JOIN {T} c ON c.id=f.compito_id ORDER BY f.id DESC""")
    parole = [p.lower() for p in (a.cerca or "").split()]
    n = 0
    for r in righe:
        testo = f"{r['agente']} {r['compito_sintetico']} {r['testo']}".lower()
        if a.agente and a.agente.lower() not in (r["agente"] or "").lower():
            continue
        if parole and not any(p in testo for p in parole):
            continue
        print(f"[{ora_locale(r['creato'], True)}] #{r['cid']} {r['agente'] or 'agente'} ({r['modello'] or '?'}) — "
              f"«{(r['compito_sintetico'] or '')[:80]}» → [{r['esito']}] {r['testo']}")
        n += 1
        if n >= a.limite:
            break
    if not n:
        print("Nessun feedback trovato.")


def _taglia(t, n):
    t = t or ""
    return t if len(t) <= n else t[:n].rstrip() + " [tagliato]"


def _testo_sessione(db, s, stampate=(), lungo=4000):
    """Una sessione passata, per il rapporto. «stampate» sono le sessioni che finiscono nello stesso testo:
    una risposta data in un'altra di quelle si scrive solo lì."""
    r = riassunto_sessione(db, s)
    out = [f"=== Sessione {s['id']}{db.detta(s['id'])} — dal {ora_locale(s['inizio'])} al {ora_locale(s['fine']) if s['fine'] else 'ancora aperta'} — "
           f"{quanti(r['agenti'], 'agente', 'agenti')} — {num(r['token_equivalenti'])} token calcolati — costo {soldi(r['costo'])} ==="]
    ms = messaggi_json(db, s["id"])
    if ms:
        out.append("Messaggi dell'orchestratore e risposte dell'utente:")
        for m in ms:
            # le comunicazioni (pause comprese) e l'ultimo messaggio restano interi: da lì riparte la sessione dopo
            intero = m["stato"] == "informativo" or m is ms[-1]
            out.append(f"  [{ora_locale(m['creato'], True)}] Orchestratore (messaggio {m['id']}): "
                       f"{m['testo'] if intero else _taglia(m['testo'], lungo)}")
            for o in m["opzioni"]:
                out.append(f"      opzione {o['ordine']}: {o['titolo']}")
            for x in m["risposte"]:
                altrove = x["sessione_id"] not in (None, s["id"])
                if altrove and x["sessione_id"] in stampate:
                    out.append(f"      (risposta data nella sessione {x['sessione_id']}{db.detta(x['sessione_id'])}: è scritta lì)")
                    continue
                scelta = next((f"opzione {o['ordine']} — {o['titolo']}. " for o in m["opzioni"] if o["id"] == x["opzione_id"]), "")
                dove = f" (nella sessione {x['sessione_id']}{db.detta(x['sessione_id'])})" if altrove else ""
                if x["origine"] == ORIGINE_RINVIO:
                    out.append(f"  [{ora_locale(x['creato'], True)}] {chiusura_automatica(x['testo'])}{dove}")
                    continue
                out.append(f"  [{ora_locale(x['creato'], True)}] Utente{dove}: {scelta}{_taglia(x['testo'], lungo)}")
            if not m["risposte"]:
                out.append({"informativo": "      (comunicazione: non chiede risposta)",
                            "risposto": f"      (giudizio dato come feedback sul compito {m['compito_id'] or '?'})",
                            "chiuso": "      (chiuso senza risposta: riproposto in un messaggio successivo)"}.get(m["stato"], "      (senza risposta)"))
    altre = db.tutti("""SELECT r.*, m.sessione_id AS sm, o.ordine AS n, o.titolo AS scelta FROM risposte r
                        JOIN messaggi m ON m.id=r.messaggio_id LEFT JOIN opzioni o ON o.id=r.opzione_id
                        WHERE r.sessione_id=? AND m.sessione_id<>? ORDER BY r.id""", s["id"], s["id"])
    if altre:
        out.append("Risposte date in questa sessione a messaggi di altre sessioni:")
        for x in altre:
            scelta = f"opzione {x['n']} — {x['scelta']}. " if x["scelta"] else ""
            if x["origine"] == ORIGINE_RINVIO:
                out.append(f"  [{ora_locale(x['creato'], True)}] Al messaggio {x['messaggio_id']} (sessione {x['sm']}{db.detta(x['sm'])}): "
                           f"{chiusura_automatica(x['testo'])}")
                continue
            out.append(f"  [{ora_locale(x['creato'], True)}] Utente, al messaggio {x['messaggio_id']} (sessione {x['sm']}{db.detta(x['sm'])}): "
                       f"{scelta}{_taglia(x['testo'], lungo)}")
    out.append("Compiti:")
    for c in db.tutti("SELECT * FROM {T} WHERE sessione_id=? ORDER BY id", s["id"]):
        out.append("  " + _passaggio(db, c).replace("\n", "\n  "))
        out.append("")
    return "\n".join(out)


def c_passate(a):
    db = Db(cartella_progetto(a.progetto))
    corrente = db.sessione()
    limite = corrente["id"] if corrente else 10 ** 9
    passate = db.tutti("SELECT * FROM sessioni s WHERE s.id<? AND " + CON_LAVORO + " ORDER BY s.id DESC LIMIT ?", limite, a.ultime)
    if not passate:
        return print("Non ci sono sessioni passate.")
    stampate = {s["id"] for s in passate}
    testo = "\n\n".join(_testo_sessione(db, s, stampate) for s in reversed(passate))
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(testo, encoding="utf-8")
        print(f"Sessioni {', '.join(str(s['id']) for s in reversed(passate))} scritte in {a.out} ({len(testo.splitlines())} righe).")
    else:
        print(testo)


_NON_DELL_UTENTE = re.compile(r"<(task-notification|local-command-|scheduled-task|command-message|system-reminder"
                              r"|side-sessions-event|cross-session-message)"
                              r"|ping-cache \d+/\d+\s*$|\[ping[^\]]*\]|The [\w.-]+ plugin sent a message:"
                              r"|\[Request interrupted|\[Contesto ripristinato", re.I)


def testo_utente(r):
    """Il testo scritto davvero dall'utente in una riga della trascrizione principale; None se la riga non è sua
    (risultati di strumenti, promemoria di sistema, notifiche degli agenti, messaggi di plugin, ping)."""
    if (r.get("type") != "user" or r.get("isSidechain") or r.get("isMeta") or r.get("isCompactSummary")
            or r.get("isVisibleInTranscriptOnly") or "toolUseResult" in r or r.get("promptSource") == "system"):
        return None
    origine = r.get("origin")
    if isinstance(origine, dict) and origine.get("kind") != "human":
        return None
    c = (r.get("message") or {}).get("content") if isinstance(r.get("message"), dict) else None
    if isinstance(c, str):
        pezzi = [c]
    elif isinstance(c, list):
        pezzi = []
        for b in c:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_result":
                return None
            if b.get("type") == "text" and isinstance(b.get("text"), str):
                pezzi.append(b["text"])
            elif b.get("type") == "image":
                pezzi.append("[immagine]")
    else:
        return None
    t = re.sub(r"<(system-reminder|artifact-view-context)\b.*?(</\1>|$)", " ", "\n".join(pezzi), flags=re.S)
    comando = re.search(r"<command-name>(.*?)</command-name>", t, re.S)
    if comando:      # un comando con la barra, per esempio la skill passata all'avvio: «/orchestratore vai avanti»
        arg = re.search(r"<command-args>(.*?)</command-args>", t, re.S)
        t = comando.group(1).strip() + " " + (arg.group(1).strip() if arg else "")
    t = " ".join(t.split())
    if not t or _NON_DELL_UTENTE.match(t):
        return None
    if not isinstance(origine, dict) and t.startswith("<") and not t.startswith("<pasted"):
        return None      # trascrizioni senza «origin»: un testo che comincia con un'etichetta lo scrive il sistema
    return t


def testo_risposta(r):
    """Il testo che la chat principale ha scritto all'utente in una riga «assistant» (niente pensieri né strumenti)."""
    m = r.get("message") if isinstance(r.get("message"), dict) else {}
    if (r.get("type") != "assistant" or r.get("isSidechain") or r.get("isApiErrorMessage")
            or m.get("model") == "<synthetic>"):
        return None
    pezzi = [b["text"] for b in (m.get("content") or []) if isinstance(b, dict) and b.get("type") == "text"
             and isinstance(b.get("text"), str) and b["text"].strip()]
    return " ".join(" ".join(pezzi).split()) or None


def scambi_trascrizione(percorso):
    """Gli scambi di una trascrizione principale: [{quando, utente, risposte}]. Una risposta scritta dopo una notifica
    di un agente va con l'ultimo messaggio dell'utente; quelle ai ping e ai plugin no."""
    scambi, turno, visti = [], None, set()
    with open(percorso, encoding="utf-8", errors="replace") as f:
        for riga in f:
            if not riga.startswith("{") or riga.startswith('{"type":"api-request'):
                continue
            try:
                r = json.loads(riga)
            except Exception:
                continue
            if not isinstance(r, dict) or r.get("isSidechain"):
                continue
            tipo = r.get("type")
            if tipo == "user":
                if "toolUseResult" in r:
                    continue      # il risultato di uno strumento: il turno continua
                c = (r.get("message") or {}).get("content") if isinstance(r.get("message"), dict) else None
                if isinstance(c, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
                    continue
                t = testo_utente(r)
                grezzo = (c if isinstance(c, str) else " ".join(str(b.get("text") or "") for b in c if isinstance(b, dict))
                          if isinstance(c, list) else "").lstrip()
                if t:
                    scambi.append({"quando": r.get("timestamp") or "", "utente": t, "risposte": []})
                    turno = "utente"
                elif r.get("isMeta") or grezzo.startswith("<system-reminder>"):
                    continue      # un promemoria aggiunto al turno: chi parla resta lo stesso
                else:
                    origine = r.get("origin") if isinstance(r.get("origin"), dict) else {}
                    notifica = origine.get("kind") == "task-notification" or grezzo.startswith("<task-notification>")
                    turno = "notifica" if notifica else "altro"
            elif tipo == "assistant" and turno in ("utente", "notifica") and scambi:
                t = testo_risposta(r)
                chiave = ((r.get("message") if isinstance(r.get("message"), dict) else {}).get("id"), t)
                if t and chiave not in visti:
                    visti.add(chiave)
                    scambi[-1]["risposte"].append(t)
    return scambi


def c_storico(a):
    db = Db(cartella_progetto(a.progetto))
    corrente = db.sessione()
    limite = corrente["id"] if corrente else 10 ** 9
    sessioni = db.tutti("SELECT * FROM sessioni ORDER BY id")
    passate = [s for s in sessioni if s["id"] < limite]
    if not passate:
        return print("Non ci sono sessioni passate.")
    # le sessioni per trascrizione: una conversazione di Claude può averne aperte più d'una (apri dopo una pausa)
    per_file, senza, mancanti = {}, [], []
    for s in sessioni:
        f = s["trascrizione"] or (str(trascrizione_di(s["claude_sessione"]) or "") if s["claude_sessione"] else "")
        if not f:
            if s["id"] < limite:
                if s["claude_sessione"]:
                    mancanti.append((s, f"sessione di Claude {s['claude_sessione']}"))
                else:
                    senza.append(s["id"])
            continue
        per_file.setdefault(os.path.normcase(f), (f, []))[1].append(s)
    tutti = []
    # dalle conversazioni più recenti: ci si ferma quando gli scambi bastano
    for f, gruppo in sorted(per_file.values(), key=lambda v: -max(s["id"] for s in v[1])):
        if not any(s["id"] < limite for s in gruppo):
            continue
        try:
            scambi = scambi_trascrizione(f)
        except OSError:
            mancanti += [(s, f) for s in gruppo if s["id"] < limite]
            continue
        gruppo.sort(key=lambda s: s["inizio"] or "")
        for x in scambi:
            # lo scambio va alla sessione cominciata per ultima prima di lui; quelli di prima di «apri» (la richiesta
            # con cui la conversazione è partita) alla prima
            s = gruppo[0]
            for g in gruppo:
                if (g["inizio"] or "") <= (x["quando"] or ""):
                    s = g
            if s["id"] < limite:
                x["sessione"] = s["id"]
                tutti.append(x)
        if len(tutti) >= a.ultimi * 3:
            break
    righe = []
    for s, dove in sorted(mancanti, key=lambda v: v[0]["id"]):
        righe.append(f"La trascrizione della sessione {s['id']}{db.detta(s['id'])} non si trova più ({dove}): la salto.")
    if senza:
        righe.append(f"Sessioni senza trascrizione agganciata (non si possono leggere): {', '.join(str(i) for i in senza)}.")
    tutti.sort(key=lambda x: x["quando"] or "")
    scelti = tutti[-max(a.ultimi, 0):] if a.ultimi > 0 else []
    if a.recenti_prima:
        scelti.reverse()
    n = max(a.lunghezza, 40)
    if scelti:
        dove = sorted({x["sessione"] for x in scelti})
        righe.append(f"=== Ultimi {quanti(len(scelti), 'scambio', 'scambi')} in chat (sessioni {', '.join(map(str, dove))}), "
                     f"{'dal più recente' if a.recenti_prima else 'dal più vecchio'} ===")
        for x in scelti:
            righe.append(f"[{ora_locale(x['quando'])}] Sessione {x['sessione']}{db.detta(x['sessione'])}")
            righe.append(f"  Utente: {_taglia(x['utente'], n)}")
            risposta = " ".join(x["risposte"])
            righe.append(f"  Orchestratore: {_taglia(risposta, n) if risposta else '(nessuna risposta scritta in chat)'}")
    else:
        righe.append("Nessuno scambio in chat trovato nelle sessioni passate.")
    testo = "\n".join(righe)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(testo, encoding="utf-8")
        print(f"{quanti(len(scelti), 'scambio scritto', 'scambi scritti')} in {a.out}.")
        for r in righe:
            if r.startswith(("La trascrizione", "Sessioni senza")):
                print(r)
    else:
        print(testo)


def c_rapporto(a):
    db = Db(cartella_progetto(a.progetto))
    s = db.sessione_o_esci()
    testo = testo_da(a, "testo")
    if not testo:
        esci("Il rapporto è vuoto: passalo con --testo-file percorso oppure dallo standard input.")
    lette = a.sessioni or ",".join(str(r["id"]) for r in reversed(db.tutti("SELECT s.id FROM sessioni s WHERE s.id<? AND " + CON_LAVORO + " ORDER BY s.id DESC LIMIT 2", s["id"])))
    db.q("INSERT INTO rapporti_sessione(sessione_id, sessioni_lette, testo, creato) VALUES(?,?,?,?)", s["id"], lette, testo, adesso())
    db.con.commit()
    print(f"Rapporto salvato sulla sessione {s['id']} (sessioni lette: {lette or 'nessuna'}).")


def c_leggi_rapporto(a):
    db = Db(cartella_progetto(a.progetto))
    s = db.sessione_o_esci()
    r = db.uno("SELECT * FROM rapporti_sessione WHERE sessione_id=? ORDER BY id DESC LIMIT 1", s["id"])
    print(r["testo"] if r else "Questa sessione non ha un rapporto.")


def c_sincronizza(a):
    db = Db(cartella_progetto(a.progetto))
    n = sincronizza(db)
    senza = db.uno("SELECT COUNT(*) FROM {T} c WHERE c.trascrizione IS NULL AND " + NON_CHIUSI)[0]
    print(f"Compiti aggiornati: {n}. Compiti senza trascrizione agganciata: {senza}.")


def _accorcia(t, n):
    t = t or ""
    return t if len(t) <= n else t[:n].rstrip() + "…"


# ---------------------------------------------------------------- riga di comando

def costruisci():
    p = argparse.ArgumentParser(prog="pannello.py", description="Pannello dell'orchestratore: database, pagina locale e comandi.")
    p.add_argument("--progetto", help="cartella del progetto (se manca: quella dove sta pannello/, oppure la cartella corrente). "
                                      "Da una sottocartella vale il progetto più su che ha già un pannello")
    s = p.add_subparsers(dest="comando", required=True, metavar="comando")

    def cmd(nome, funzione, aiuto):
        c = s.add_parser(nome, help=aiuto, description=aiuto)
        c.set_defaults(f=funzione)
        return c

    def testo(c, campo="testo", cosa="il testo"):
        c.add_argument(f"--{campo}", help=f"{cosa}; «-» lo legge dallo standard input")
        c.add_argument(f"--{campo}-file", dest=f"{campo}_file", help=f"file che contiene {cosa}")

    c = cmd("apri", c_apri, "Apre una sessione nuova (crea il database se manca).")
    c.add_argument("--nome", nargs="+", help="nome della sessione, 2-5 parole che dicono il lavoro")
    c.add_argument("--qui", action="store_true",
                   help="crea il pannello in questa cartella anche se una cartella più su ne ha già uno")
    c = cmd("nome-sessione", c_nome_sessione, "Dà o cambia il nome della sessione in corso; senza nome lo mostra. "
            "Non cambia un nome dato dall'utente né il titolo della sessione di Claude, se non con --dall-utente.")
    c.add_argument("nome", nargs="*", help="titolo della sessione di Claude o 2-5 parole che dicono il lavoro, tra virgolette; "
                                           "\"\" lo toglie (torna il titolo di Claude, se c'è)")
    c.add_argument("--id", type=int, help="numero di un'altra sessione (se manca: quella in corso)")
    c.add_argument("--dall-utente", dest="dall_utente", action="store_true",
                   help="il nome lo ha chiesto l'utente in chat: vale come quello dato dalla pagina")
    c = cmd("pagina", c_pagina, "Accende la pagina locale e la apre nel browser (quello predefinito, o quello scelto con config browser=...).")
    c.add_argument("--senza-browser", action="store_true")
    c = cmd("servi", c_servi, "Uso interno: tiene accesa la pagina.")
    c.add_argument("--porta", type=int, default=8765)
    cmd("ferma", c_ferma, "Spegne la pagina locale.")
    cmd("chiudi", c_chiudi, "Chiude la sessione corrente.")
    c = cmd("config", c_config, "Mostra la configurazione o la cambia con chiave=valore.")
    c.add_argument("coppie", nargs="*")

    c = cmd("passate", c_passate, "Scrive il contenuto delle ultime sessioni passate, per il rapporto.")
    c.add_argument("--ultime", type=int, default=2)
    c.add_argument("--out")
    c = cmd("storico", c_storico, "Scrive gli ultimi scambi tra l'utente e la chat principale delle sessioni passate, "
            "presi dalle trascrizioni di Claude: per l'agente-rapporto.")
    c.add_argument("--ultimi", type=int, default=20, help="quanti scambi (di base 20)")
    c.add_argument("--recenti-prima", dest="recenti_prima", action="store_true", help="dal più recente al più vecchio")
    c.add_argument("--lunghezza", type=int, default=600, help="caratteri al massimo per ogni voce (di base 600)")
    c.add_argument("--out", help="file dove scriverli (se manca: a schermo)")
    c = cmd("rapporto", c_rapporto, "Salva il rapporto sulle sessioni passate, legato alla sessione corrente.")
    testo(c, cosa="il rapporto")
    c.add_argument("--sessioni", help="numeri delle sessioni lette, separati da virgola")
    cmd("leggi-rapporto", c_leggi_rapporto, "Stampa il rapporto della sessione corrente.")

    c = cmd("compito", c_compito, "Crea la riga di un compito prima di lanciare l'agente.")
    c.add_argument("--agente", required=True)
    c.add_argument("--modello")
    c.add_argument("--effort")
    testo(c, "sintesi", "il compito in una o due righe")
    c.add_argument("--segue", type=int, help="numero del compito che questo continua: se è ancora aperto passa a «passato»")
    c.add_argument("--servizio", action="store_true",
                   help="agente di servizio (rapporto, esploratore, revisore, documentazione): "
                        "con consegna la riga si chiude subito, perché non aspetta un giudizio; senza consegna si chiude "
                        "quando l'agente ha finito")
    c.add_argument("--da-fare", dest="da_fare", type=int,
                   help="numero del lavoro da fare per cui lavora: le sue consegne entrano nella storia del lavoro "
                        "(con --segue lo prende da solo dal compito che continua)")
    c = cmd("consegna", c_consegna, "L'agente registra la consegna: sintesi, punti chiave, file.")
    c.add_argument("--id", type=int, required=True)
    testo(c, "sintesi", "cosa hai consegnato, in poche righe chiare")
    c.add_argument("--punti", help="punti chiave del lavoro, uno per riga")
    c.add_argument("--punti-file", dest="punti_file")
    c.add_argument("--file", action="append", nargs="+", metavar="FILE",
                   help="file generati: uno o più dopo un solo --file, oppure --file ripetuto")
    c = cmd("file", c_file, "Aggiunge file generati a un compito.")
    c.add_argument("--id", type=int, required=True)
    c.add_argument("percorsi", nargs="+")
    c = cmd("feedback", c_feedback, "Salva un feedback dell'utente sul compito di un agente.")
    c.add_argument("--id", type=int, required=True)
    c.add_argument("--esito", choices=("ok", "cambia", "nota"), default="nota")
    testo(c, cosa="il feedback in sintesi")
    c.add_argument("--origine", default="orchestratore", choices=("orchestratore", "remoto"))
    c = cmd("chiudi-compito", c_chiudi_compito, "Segna un compito come finito davvero.")
    c.add_argument("--id", type=int, required=True)
    c = cmd("tappeto", c_tappeto, "L'agente lascia le consegne per chi continua il compito.")
    c.add_argument("--id", type=int, required=True)
    testo(c, cosa="il tappeto")
    c = cmd("leggi", c_leggi, "Stampa un pezzo di un compito (passaggio, compito, output, tappeto, sintesi, punti).")
    c.add_argument("--id", type=int, required=True)
    c.add_argument("--campo", choices=("passaggio", "compito", "output", "tappeto", "sintesi", "punti"), default="passaggio")
    c = cmd("stato", c_stato, "Stato della sessione, o di un compito con --id (consumo, feedback).")
    c.add_argument("--id", type=int)

    c = cmd("messaggio", c_messaggio, "Pubblica un messaggio dell'orchestratore nella pagina.")
    testo(c, cosa="il messaggio")
    c.add_argument("--compito", type=int, help="compito a cui il messaggio si riferisce")
    c.add_argument("--ripropone", type=int, metavar="N",
                   help="numero della domanda vecchia che questo messaggio ripropone (la elencano riprendi e da-fare --id): "
                        "il nuovo prende il suo posto e il vecchio esce dalle domande da riproporre")
    c.add_argument("--senza-risposta", dest="senza_risposta", action="store_true",
                   help="comunicazione: non chiede niente e non resta in attesa di risposta (l'utente può rispondere lo stesso)")
    c = cmd("novita", c_novita, "Stampa risposte e feedback nuovi dell'utente e, dai lavori da fare, quelli nati dalla pagina, "
            "le richieste di ripresa e le note; li segna come letti.")
    c.add_argument("--senza-segnare", action="store_true")
    c = cmd("risposta", c_risposta, "Registra una risposta dell'utente arrivata in chat (anche in remote control).")
    c.add_argument("--messaggio", type=int, required=True)
    c.add_argument("--opzione-id", dest="opzione_id", type=int, help="opzione scelta: con questa il testo è facoltativo")
    testo(c, cosa="la risposta")
    c.add_argument("--origine", default="chat", choices=("chat", "remoto"))
    c = cmd("chiudi-messaggio", c_chiudi_messaggio, "Chiude un messaggio rimasto senza risposta: esce da quelli in attesa.")
    c.add_argument("--id", type=int, help="numero del messaggio")
    c.add_argument("--passati", action="store_true", help="tutti i messaggi senza risposta delle sessioni passate, tranne quelli dei lavori da fare in lavorazione")
    c = cmd("lezioni", c_lezioni, "Feedback passati dell'utente, per scrivere brief migliori.")
    c.add_argument("--cerca", help="parole da cercare (ne basta una)")
    c.add_argument("--agente")
    c.add_argument("--limite", type=int, default=25)

    c = cmd("da-fare", c_da_fare, "Elenca i lavori da fare in sospeso; con --id n un lavoro con cosa resta, compiti legati e storia.")
    c.add_argument("--id", type=int, help="numero del lavoro da fare")
    c.add_argument("--tutti", action="store_true", help="anche quelli in lavorazione e quelli fatti")
    c = cmd("dopo", c_dopo, "L'utente rimanda una cosa: nasce un lavoro da fare in sospeso. Da un messaggio o da un compito "
            "che appartengono già a un lavoro non nasce un doppione: quel lavoro torna in sospeso. "
            "Se quel lavoro è già fatto, nasce un lavoro nuovo.")
    c.add_argument("--titolo", help="titolo breve (se manca: la prima riga del testo, del messaggio o del compito)")
    testo(c, cosa="cosa resta da fare")
    c.add_argument("--messaggio", type=int, help="messaggio da cui nasce: riceve la risposta «Lo facciamo dopo»")
    c.add_argument("--compito", type=int, help="compito da cui nasce: si lega al lavoro")
    c = cmd("riprendi", c_riprendi, "Il lavoro da fare passa in lavorazione in questa sessione. Solo se l'utente lo chiede.")
    c.add_argument("--id", type=int, required=True)
    testo(c, cosa="una nota facoltativa sulla ripresa")
    c = cmd("rimanda", c_rimanda, "Il lavoro da fare torna in sospeso, con la nota su cosa è fatto e cosa resta.")
    c.add_argument("--id", type=int, required=True)
    testo(c, cosa="cosa è fatto e cosa resta: diventa «cosa resta da fare»")
    c = cmd("fatto", c_fatto, "Il lavoro da fare è finito: esce dalla scheda «Da fare», la storia resta.")
    c.add_argument("--id", type=int, required=True)
    testo(c, cosa="una nota facoltativa sulla fine")
    c = cmd("lega-compito", c_lega_compito, "Lega un compito già creato a un lavoro da fare.")
    c.add_argument("--id", type=int, required=True, help="numero del compito")
    c.add_argument("--da-fare", dest="da_fare", type=int, required=True, help="numero del lavoro da fare")

    c = cmd("regole", c_regole, "Stampa le regole dell'utente, che valgono in ogni sessione di questa cartella: "
            "per l'orchestratore e per gli agenti.")
    c.add_argument("--tutte", action="store_true", help="anche quelle proposte, rifiutate e tolte")
    c = cmd("regola", c_regola, "L'utente chiede una regola in chat: senza --id la aggiunge, con --id la riscrive, la toglie, "
            "la rimette o decide una proposta.")
    c.add_argument("--id", type=int, help="numero della regola (senza la R)")
    testo(c, cosa="la regola, una frase")
    g = c.add_mutually_exclusive_group()
    g.add_argument("--accetta", action="store_true", help="una proposta diventa una regola; con un testo, scritta così")
    g.add_argument("--rifiuta", action="store_true", help="una proposta che l'utente non vuole: non si ripropone")
    g.add_argument("--togli", action="store_true", help="una regola attiva smette di valere")
    g.add_argument("--rimetti", action="store_true", help="una regola tolta o rifiutata torna a valere")
    c = cmd("proponi-regola", c_proponi_regola, "Propone all'utente una regola nuova, da una sua abitudine: pubblica il messaggio "
            "con «Sì» e «No». La risposta la attiva o la rifiuta da sola.")
    testo(c, cosa="la regola, una frase")
    c.add_argument("--perche", required=True, help="da cosa lo hai capito: cosa ha detto o corretto l'utente, e quando")
    c.add_argument("--compito", type=int, help="compito da cui l'hai capito")
    c.add_argument("--comunque", action="store_true", help="propone anche se somiglia a un'altra regola")

    cmd("sincronizza", c_sincronizza, "Rilegge subito i consumi dalle trascrizioni.")
    c = cmd("remoto", c_remoto, "Segna se l'utente lavora in remote control (acceso o spento); senza niente lo mostra. "
            "Finché è acceso, messaggio e proponi-regola stampano il testo da scrivere anche in chat, e stato e novita lo ricordano.")
    c.add_argument("stato", nargs="?", choices=("acceso", "spento"))
    return p


def main():
    for flusso in (sys.stdout, sys.stderr, sys.stdin):
        try:
            flusso.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    a = costruisci().parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
