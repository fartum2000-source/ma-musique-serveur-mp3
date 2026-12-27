# -*- coding: utf-8 -*-
"""Serveur MP3 pour Ma musique — basé sur le téléchargeur de musique-main 2.

Il tourne sur ton PC et prépare en MP3 un contenu que tu es autorisé à copier. On lui parle de deux façons :
- sur ce PC, le site ouvert dans ton navigateur lui écrit directement, à http://127.0.0.1:8765 ;
- depuis tes autres appareils, le site dépose une demande dans ton compte Ma musique. Le serveur la lit et y range
  le MP3 en morceaux, effacés dès qu'ils sont arrivés ;
- si tu as ouvert la liste des demandes, les personnes que tu as autorisées, une par une, font pareil dans leur compte.
Le serveur n'écoute que ce PC : il n'ouvre rien sur Internet, et n'a pas besoin des droits administrateur.

« py server_mp3.py » : lancé à la main, dans une fenêtre.
« pythonw server_mp3.py --h24 » : lancé par Windows (voir serveur_h24.ps1), sans fenêtre, avec un journal.
« pythonw server_mp3.py --garde » : pareil sur un compte Windows sans droits administrateur.
« python server_mp3.py --h24 » : lancé par serveur_redmi.sh sur un téléphone Android.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse
import base64, json, math, os, platform, re, shutil, signal, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request, webbrowser

DOSSIER = Path(__file__).resolve().parent
WINDOWS = os.name == "nt"
H24 = "--h24" in sys.argv
SANS_FENETRE = subprocess.CREATE_NO_WINDOW if WINDOWS else 0
PYTHON = str(Path(sys.executable).with_name("python.exe") if WINDOWS else sys.executable)  # pythonw n'a pas de sortie à lire

def ouvrir_journal():
    """Sans fenêtre, print n'a nulle part où écrire : tout va dans journal.txt, vidé quand il dépasse 1 Mo."""
    journal = DOSSIER / "journal.txt"
    gros = journal.exists() and journal.stat().st_size > 1_000_000
    sys.stdout = sys.stderr = open(journal, "w" if gros else "a", encoding="utf-8", errors="replace", buffering=1)
    print(f"--- {datetime.now():%Y-%m-%d %H:%M:%S} démarrage")

if "--garde" in sys.argv and __name__ == "__main__":
    # Remplace la tâche planifiée : relance le serveur quand il s'arrête.
    while True:
        subprocess.run([sys.executable, __file__, "--h24"])
        time.sleep(30)

if H24 and __name__ == "__main__":
    ouvrir_journal()

VERSION = 4
PORT = 8765
SITE = "https://ma-musique-enn.pages.dev"
# Seul ton site peut parler au serveur, pas une autre page ouverte dans le navigateur.
SITES = {SITE, "https://apercu.ma-musique-enn.pages.dev", "http://localhost:8788", "http://127.0.0.1:8788"}
VIDEO = re.compile(r"[A-Za-z0-9_-]{11}")
NOM = (os.environ.get("MP3_NOM") or platform.node() or "Mon PC")[:40]

def dire(texte):
    print(f"{datetime.now():%d/%m %H:%M:%S} {texte}")

class Echec(Exception):
    """Une raison à montrer telle quelle dans le site."""

# ---------- Les outils : yt-dlp et ffmpeg ----------

class Outils:
    """Soit on s'en sert, soit on les met à jour, jamais les deux à la fois : Windows refuse de remplacer un programme ouvert."""
    def __init__(self):
        self.feu, self.usagers, self.maj = threading.Condition(), 0, False

    @contextmanager
    def usage(self):
        with self.feu:
            while self.maj:
                self.feu.wait()
            self.usagers += 1
        try:
            yield
        finally:
            with self.feu:
                self.usagers -= 1
                self.feu.notify_all()

    @contextmanager
    def seul(self):
        with self.feu:
            while self.maj or self.usagers:
                self.feu.wait()
            self.maj = True
        try:
            yield
        finally:
            with self.feu:
                self.maj = False
                self.feu.notify_all()

outils = Outils()

def mettre_a_jour(heures):
    """YouTube change souvent : un yt-dlp trop vieux ne marche plus. Vrai si une mise à jour vient d'être faite. Sur Android, serveur_redmi.sh s'en charge."""
    marque = DOSSIER / "derniere_maj.txt"
    vieille = lambda: not marque.exists() or time.time() - marque.stat().st_mtime > heures * 3600
    if not WINDOWS or not vieille():
        return False
    with outils.seul():
        if not vieille():
            return True  # une autre conversion attendait la même
        try:
            subprocess.run([PYTHON, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--retries", "1", "--timeout", "15",
                            "--upgrade", "-r", str(DOSSIER / "requirements-mp3.txt")],
                           check=True, timeout=300, stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr, creationflags=SANS_FENETRE)
            marque.write_text(f"{datetime.now():%Y-%m-%d %H:%M}", encoding="utf-8")
            dire("Mise à jour faite.")
            return True
        except Exception as exc:  # sans Internet, la version déjà installée suffit
            dire(f"Mise à jour impossible, je garde la version installée : {exc}")
            return False

def ffmpeg():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")

# ---------- Les conversions ----------

# Ce que dit yt-dlp, et ce qu'on en montre. Le dernier mot : vrai si réessayer peut servir.
RAISONS = [
    (r"confirm your age|age.restricted|inappropriate", "YouTube réserve ce titre aux adultes connectés : je ne peux pas le prendre.", False),
    (r"not a bot|Sign in to confirm", "YouTube demande une vérification à ton PC. Réessaie dans une heure ou deux.", True),
    (r"Private video", "Cette vidéo est privée.", False),
    (r"your country|geo.?restrict", "Ce titre n'est pas disponible dans ton pays.", False),
    (r"Video unavailable|has been removed|account.*terminated|no longer available", "Cette vidéo n'existe plus sur YouTube.", False),
    (r"HTTP Error 429|Too Many Requests", "YouTube reçoit trop de demandes de ton PC. Réessaie dans une heure.", False),
    (r"No space left|Errno 28|not enough space", "Le disque de ton PC est plein.", False),
    (r"getaddrinfo|resolve|timed out|failure in name|unreachable|Connection", "Ton PC n'arrive pas à joindre YouTube. Vérifie sa connexion Internet.", True),
    (r"No module named", "Le serveur est mal installé. Relance SERVEUR_H24_INSTALLER.bat sur ton PC.", False),
]
PREFIXE = "ma_musique_mp3_"

class Titre:
    """Un titre converti une seule fois, même demandé par plusieurs appareils. Le MP3 est gardé une heure."""
    tous, verrou = {}, threading.Lock()
    places = threading.Semaphore(2)  # au-delà, YouTube se méfie et le PC rame

    def __init__(self, source):
        self.source, self.etat, self.avance, self.erreur, self.fichier = source, "wait", 0, "", None
        self.pour, self.fini, self.vu, self.programme = set(), threading.Event(), time.time(), None
        self.dossier = Path(tempfile.mkdtemp(prefix=PREFIXE))
        threading.Thread(target=self.convertir, daemon=True).start()

    @classmethod
    def trouver(cls, video, titre, artiste, pour=None):
        """Le titre en cours ou déjà prêt. Avec `pour` (qui le demande), il est lancé s'il ne l'est pas, ou relancé après un échec."""
        titre, artiste = titre.strip()[:200], artiste.strip()[:200]
        if video and not VIDEO.fullmatch(video):
            raise Echec("Ce lien YouTube n'est pas valable.")
        if not video and not titre:
            raise Echec("Il manque le nom du titre.")
        # Sans vidéo connue, yt-dlp prend le premier résultat de YouTube.
        source = f"https://www.youtube.com/watch?v={video}" if video else "ytsearch1:" + re.sub(r"\s+", " ", f"{artiste} {titre}").strip()
        with cls.verrou:
            t = cls.tous.get(source)
            if pour and (t is None or t.erreur or (t.fini.is_set() and not t.fichier)):
                if t:
                    shutil.rmtree(t.dossier, ignore_errors=True)
                t = cls.tous[source] = cls(source)
            if t:
                t.vu = time.time()
                if pour:
                    t.pour.add(pour)
            return t

    def lacher(self, pour):
        """Plus personne ne le veut : inutile de le finir."""
        with Titre.verrou:
            self.pour.discard(pour)
            if self.pour or self.fini.is_set():
                return
            Titre.tous.pop(self.source, None)
        self.erreur = "Annulé."
        self.tuer()

    @classmethod
    def menage(cls):
        with cls.verrou:
            for source, t in list(cls.tous.items()):
                if t.fini.is_set() and time.time() - t.vu > 3600:
                    del cls.tous[source]
                    shutil.rmtree(t.dossier, ignore_errors=True)

    def convertir(self):
        try:
            with Titre.places:
                if self.erreur:
                    return
                self.etat = "work"
                for essai in (1, 2):
                    try:
                        with outils.usage():
                            self.fichier = self.lancer()
                        break
                    except Echec as exc:
                        if self.erreur or essai == 2 or not exc.args[1:]:
                            raise
                        # Presque toujours, c'est YouTube qui a changé : on prend le dernier yt-dlp avant de réessayer.
                        if not mettre_a_jour(1):
                            time.sleep(3)
            self.avance, self.etat = 100, "ready"
        except Echec as exc:
            self.erreur = self.erreur or exc.args[0]
        except Exception as exc:
            dire(f"Conversion impossible : {exc!r}")
            self.erreur = "Le serveur a eu un problème. Réessaie."
        finally:
            if self.erreur:
                self.etat = "fail"
                shutil.rmtree(self.dossier, ignore_errors=True)
            self.vu = time.time()
            self.fini.set()

    def lancer(self):
        """yt-dlp tourne à part : s'il se bloque, on l'arrête sans toucher au serveur, et sa mise à jour sert tout de suite."""
        convertisseur = ffmpeg()
        if not convertisseur:
            raise Echec("Il manque FFmpeg sur ton PC. Relance l'installation du serveur.")
        commande = [PYTHON, "-m", "yt_dlp", "--ignore-config", "--no-playlist", "--no-warnings", "--quiet", "--progress", "--newline", "--progress-delta", "1",
                    "--progress-template", "download:AVANCE %(progress._percent_str)s", "--progress-template", "postprocess:CONVERSION",
                    "--retries", "5", "--fragment-retries", "5", "--socket-timeout", "20", "--match-filters", "!is_live",  # un direct ne finirait jamais
                    "--js-runtimes", "deno", "--js-runtimes", "node",  # l'un ou l'autre : deno n'existe pas pour les téléphones 32 bits
                    "--format", "bestaudio/best", "--extract-audio", "--audio-format", "mp3", "--audio-quality", "192K",
                    "--ffmpeg-location", convertisseur, "--output", str(self.dossier / "titre.%(ext)s"), "--", self.source]
        env = {**os.environ, "PYTHONUTF8": "1", "NO_COLOR": "1", "PATH": f"{Path(PYTHON).parent}{os.pathsep}{os.environ.get('PATH', '')}"}
        self.programme = subprocess.Popen(commande, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                                          env=env, creationflags=SANS_FENETRE, start_new_session=not WINDOWS)
        trop_long = threading.Timer(900, self.tuer)
        trop_long.start()
        plainte = ""
        for ligne in self.programme.stdout:
            if avance := re.match(r"AVANCE\s+([\d.]+)%", ligne):
                self.avance = max(self.avance, int(float(avance[1]) * .85))
            elif ligne.startswith("CONVERSION"):
                self.avance = max(self.avance, 88)
            elif ligne.strip():
                plainte = plainte if plainte.startswith("ERROR") else ligne.strip()
        code = self.programme.wait()
        trop_long.cancel()
        mp3 = self.dossier / "titre.mp3"
        if mp3.exists() and mp3.stat().st_size > 1000 and not code:
            return mp3
        if self.erreur:
            raise Echec(self.erreur)
        if not code and not plainte:
            raise Echec("Une vidéo en direct ne peut pas être convertie.")
        dire(f"yt-dlp n'a pas pu : {plainte[:300]}")
        for motif, raison, encore in RAISONS:
            if re.search(motif, plainte, re.I):
                raise Echec(raison, True) if encore else Echec(raison)
        raise Echec("YouTube n'a pas donné ce titre. Réessaie dans un moment.", True)

    def tuer(self):
        """Arrête yt-dlp et ce qu'il a lancé."""
        p = self.programme
        if not p or p.poll() is not None:
            return
        try:
            if WINDOWS:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=SANS_FENETRE)
            else:
                os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass

# ---------- Le compte : les demandes des autres appareils ----------

COMPTE = DOSSIER / "compte.json"
# Les deux adresses de Google. Les variables sont celles de ses émulateurs, pour les essais.
CONNEXION = f"http://{os.environ['FIREBASE_AUTH_EMULATOR_HOST']}/securetoken.googleapis.com" if os.environ.get("FIREBASE_AUTH_EMULATOR_HOST") else "https://securetoken.googleapis.com"
FIRESTORE = f"http://{os.environ['FIRESTORE_EMULATOR_HOST']}" if os.environ.get("FIRESTORE_EMULATOR_HOST") else "https://firestore.googleapis.com"
MORCEAU = 720_000  # un document Firestore est limité à 1 Mo, et ce texte prend un tiers de place en plus
TROP_GROS = 80_000_000
SEMAINE = 7 * 24 * 3600

class Refus(Exception):
    """Les règles Firestore disent non."""

IDENTIFIANT = re.compile(r"[a-z0-9]{6,20}")

class ComptePerdu(Exception):
    """Déconnecté, supprimé : il faudra relier ce PC à nouveau."""

def requete(methode, url, corps=None, jeton="", delai=25):
    entetes = {"Content-Type": "application/json", **({"Authorization": f"Bearer {jeton}"} if jeton else {})}
    demande = urllib.request.Request(url, None if corps is None else json.dumps(corps).encode(), entetes, method=methode)
    try:
        with urllib.request.urlopen(demande, timeout=delai) as rep:
            return rep.status, json.loads(rep.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read() or b"{}")
        except ValueError:
            return exc.code, {}

class Casier:
    """Une boîte aux lettres : `mp3-ask` est écrit par les appareils, `mp3-state` par ce serveur, et `mp3-<demande>-<n>` sont les morceaux d'un MP3."""
    nom, marque, au_plus, trop_gros = NOM, {}, 200, TROP_GROS
    trop_long = "Ce titre est trop long pour passer par ton compte. Télécharge-le depuis ton PC."

    def vider(self):
        self.taches, self.restes = {}, set()
        self.repris, self.sale, self.publie, self.demande, self.recent = False, True, 0, 0, time.time()

    def reserver(self, voulu):
        """Le droit de lancer une conversion. Faux : la demande a été retirée en attendant."""
        return True

    def rendre(self, taille):
        """Fini : `taille` du MP3 livré, ou 0."""

    def doc(self, methode, nom, contenu=None):
        c = self.boite.compte
        url = f"{FIRESTORE}/v1/projects/{c['project']}/databases/(default)/documents/users/{self.uid}/data/{nom}"
        corps = None if contenu is None else {"fields": {"json": {"stringValue": contenu}}}
        code, rep = requete(methode, url, corps, self.boite.acces(), 120 if corps else 25)
        if code == 401:
            code, rep = requete(methode, url, corps, self.boite.acces(neuf=True), 120 if corps else 25)
        if code == 403:
            raise Refus
        if code not in (200, 404):
            raise OSError(f"le compte répond {code}")
        texte = rep.get("fields", {}).get("json", {}).get("stringValue")
        return json.loads(texte) if methode == "GET" and texte else None

    def relever(self):
        """Ce qui est demandé maintenant, et le ménage de ce qui ne sert plus."""
        for nom in list(self.restes):
            self.doc("DELETE", nom)
            self.restes.discard(nom)
        if time.time() - self.demande > 2.4:
            maintenant, demandes = time.time(), {}
            for d in (self.doc("GET", "mp3-ask") or {}).get("asks", [])[:self.au_plus]:
                if IDENTIFIANT.fullmatch(str(d.get("id"))) and maintenant - d.get("at", 0) / 1000 < SEMAINE:
                    demandes[d["id"]] = d
            self.demande = time.time()
            self.comparer(demandes)

    def publier(self):
        """Un seul serveur s'occupe d'un compte : le dernier relié, ou celui qui est allumé. Faux si c'est un autre."""
        vieux = self.doc("GET", "mp3-state") or {}
        autre = vieux.get("name", self.nom) != self.nom and time.time() - vieux.get("seen", 0) / 1000 < 300
        with self.verrou:
            if autre and not self.prioritaire:
                self.taches, self.repris, self.sale = {}, False, True
                return False
            if not self.repris:  # les MP3 déjà rangés dans le compte y restent, le reste est refait
                jobs = {i: t for i, t in vieux.get("jobs", {}).items() if IDENTIFIANT.fullmatch(i) and 0 <= int(t.get("n", 0)) <= TROP_GROS / MORCEAU + 1}
                self.taches = {i: t for i, t in jobs.items() if t.get("s") == "ready"}
                self.restes |= {f"mp3-{i}-{n}" for i, t in jobs.items() if i not in self.taches for n in range(t.get("n", 0))}
                self.repris = True
            self.sale = self.prioritaire = False
            etat = {"v": VERSION, "name": self.nom, **self.marque, "seen": int(time.time() * 1000), "jobs": {i: dict(t) for i, t in self.taches.items()}}
        try:
            self.doc("PATCH", "mp3-state", json.dumps(etat))
        except Exception:
            self.sale = True
            raise
        self.publie = time.time()
        return True

    def comparer(self, demandes):
        if demandes:
            self.recent = time.time()
        with self.verrou:
            neuves = [i for i in demandes if i not in self.taches]
            for i in [i for i in self.taches if i not in demandes]:  # arrivé à destination, ou annulé
                self.restes |= {f"mp3-{i}-{n}" for n in range(self.taches.pop(i).get("n", 0))}
                self.sale = True
            for i in neuves:
                self.taches[i] = {"s": "wait", "p": 0}
                self.sale = True
                threading.Thread(target=self.faire, args=(i, demandes[i], self.taches[i]), daemon=True).start()

    def noter(self, t, **quoi):
        with self.verrou:
            if quoi.get("s", t["s"]) == t["s"] and abs(quoi.get("p", t["p"]) - t["p"]) < 3:
                return
            t.update(quoi)
            self.sale = True
        self.boite.reveil.set()

    def faire(self, i, d, t):
        """Une demande : convertir, puis ranger le MP3 dans le compte. Abandonnée si l'appareil la retire."""
        voulu = lambda: self.taches.get(i) is t
        titre, moi, place, faite = None, object(), False, False
        try:
            place = self.reserver(voulu)
            if not place:
                return
            titre = Titre.trouver(str(d.get("v") or ""), str(d.get("t") or ""), str(d.get("a") or ""), pour=moi)
            while not titre.fini.wait(1):
                if not voulu():
                    return
                self.noter(t, s=titre.etat, p=titre.avance)
            if titre.erreur:
                raise Echec(titre.erreur)
            mp3 = titre.fichier.read_bytes()
            if len(mp3) > self.trop_gros:
                raise Echec(self.trop_long)
            morceaux = [mp3[k:k + MORCEAU] for k in range(0, len(mp3), MORCEAU)]
            self.noter(t, s="send", p=0, n=len(morceaux), size=len(mp3))
            faits = []
            def envoyer(n):
                for essai in range(6):
                    if not voulu():
                        return
                    try:
                        self.doc("PATCH", f"mp3-{i}-{n}", base64.b64encode(morceaux[n]).decode())
                        faits.append(n)
                        return self.noter(t, p=100 * len(faits) // len(morceaux))
                    except (Refus, ComptePerdu):
                        raise
                    except Exception:
                        if essai == 5:
                            raise
                        time.sleep(2 ** essai)
            with ThreadPoolExecutor(3) as equipe:
                list(equipe.map(envoyer, range(len(morceaux))))
            if voulu():
                faite = True
                self.noter(t, s="ready", p=100)
                dire("Un MP3 est prêt pour un autre appareil.")
            elif i not in self.taches:  # annulé pendant l'envoi : ce qui est parti trop tard est repris
                self.restes |= {f"mp3-{i}-{n}" for n in range(len(morceaux))}
        except Echec as exc:
            self.noter(t, s="fail", e=exc.args[0])
        except Exception as exc:
            dire(f"Envoi impossible : {exc!r}")
            self.noter(t, s="fail", e="Ton PC n'a pas pu envoyer le fichier. Réessaie.")
        finally:
            if titre:
                titre.lacher(moi)
            if place:
                self.rendre(titre.fichier.stat().st_size if faite else 0)

class Compteur:
    """Ce que les personnes autorisées ont pris. Google offre 10 Go par mois à tout le site : elles n'en prennent qu'une part, pour que ta musique passe toujours."""
    PAR_MOIS = 3_500_000_000
    par_jour = 20  # réglé dans la page Admin du site

    def __init__(self):
        self.verrou, self.fichier = threading.Lock(), DOSSIER / "partage.json"
        try:
            self.lu = json.loads(self.fichier.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.lu = {}

    def aujourdhui(self):
        jour = f"{datetime.now():%Y-%m-%d}"
        if self.lu.get("jour") != jour:
            self.lu = {"jour": jour, "titres": {}, "octets": self.lu.get("octets", 0) if self.lu.get("jour", "")[:7] == jour[:7] else 0}
        return self.lu["titres"]

    def garder(self):
        try:
            self.fichier.write_text(json.dumps(self.lu), encoding="utf-8")
        except OSError as exc:
            dire(f"Compteur du partage impossible à écrire : {exc}")

    def prendre(self, uid):
        with self.verrou:
            titres = self.aujourdhui()
            if self.lu["octets"] > self.PAR_MOIS:
                raise Echec("Google limite ce que ce PC peut partager. La suite le mois prochain.")
            if titres.get(uid, 0) >= self.par_jour:
                raise Echec(f"Tu as déjà pris {self.par_jour} titres aujourd'hui. La suite demain.")
            titres[uid] = titres.get(uid, 0) + 1
            self.garder()

    def bilan(self):
        """Pour la page Admin : qui a pris combien aujourd'hui, et le total du mois."""
        with self.verrou:
            titres = self.aujourdhui()
            return {"by": {uid: n for uid, n in titres.items() if n}, "bytes": self.lu["octets"], "max": self.PAR_MOIS}

    def rendre(self, uid, taille):
        with self.verrou:
            titres = self.aujourdhui()
            self.lu["octets"] += taille
            if not taille:  # raté ou annulé : ne compte pas
                titres[uid] = max(0, titres.get(uid, 0) - 1)
            self.garder()

class Invite(Casier):
    """La boîte d'une personne que le propriétaire a autorisée. Les règles Firestore le vérifient à chaque accès : dès qu'il la retire, tout est refusé ici."""
    nom, marque, au_plus, trop_gros = "PC partagé", {"shared": True}, 12, 40_000_000
    trop_long = "Ce titre est trop long pour ce PC partagé."
    place = threading.Semaphore(1)  # une conversion à la fois pour tous les invités : le propriétaire passe toujours

    def __init__(self, boite, uid):
        self.boite, self.uid, self.verrou, self.prioritaire, self.appel, self.tot = boite, uid, threading.RLock(), False, "", 0
        self.vider()
        self.sale = False

    def reserver(self, voulu):
        self.boite.compteur.prendre(self.uid)
        while not Invite.place.acquire(timeout=1):
            if not voulu():
                self.boite.compteur.rendre(self.uid, 0)
                return False
        return True

    def rendre(self, taille):
        Invite.place.release()
        self.boite.compteur.rendre(self.uid, taille)
        self.boite.sale = True  # le bilan a changé

    def tour(self):
        if self.sale:
            if not self.publier():  # cette personne a déjà son propre PC allumé
                self.tot = time.time() + 60
                return
        self.relever()

    def partir(self):
        """Plus autorisée : ce qui était en cours s'arrête, et ce qui était rangé chez elle est effacé."""
        with self.verrou:
            noms = self.restes | {f"mp3-{i}-{n}" for i, t in self.taches.items() for n in range(t.get("n", 0))} | {"mp3-state"}
            self.taches, self.restes, self.sale = {}, set(), False
        for nom in noms:
            try:
                self.doc("DELETE", nom)
            except Exception:
                return  # elle a retiré sa demande : c'est son compte, son appareil fait le ménage

class Boite(threading.Thread, Casier):
    """La boîte du compte relié à ce PC, et celles des personnes que son propriétaire a autorisées."""
    def __init__(self):
        threading.Thread.__init__(self, daemon=True)
        self.boite, self.compteur, self.invites, self.ouvert = self, Compteur(), {}, False
        self.reveil, self.verrou, self.cle = threading.Event(), threading.RLock(), threading.Lock()
        try:
            self.nouveau = json.loads(COMPTE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.nouveau = None
        self.etat, self.prioritaire = "attente" if self.nouveau else "", False
        self.adopter()

    @property
    def marque(self):
        return {"use": self.compteur.bilan()} if self.ouvert else {}

    # etat : "" (aucun compte), attente (pas encore vérifié), ok, refus (règles Firestore), panne (réseau), veille (un autre serveur s'en occupe)
    def relier(self, compte):
        """Le site, ouvert sur ce PC, confie son accès au compte. Rien n'est envoyé ailleurs qu'à Google."""
        if compte:
            COMPTE.touch(mode=0o600)
            COMPTE.write_text(json.dumps(compte), encoding="utf-8")
        else:
            COMPTE.unlink(missing_ok=True)
        self.nouveau, self.etat, self.prioritaire = compte, "attente" if compte else "", bool(compte)
        self.reveil.set()

    def adopter(self):
        with self.verrou:
            self.compte, self.uid = self.nouveau, (self.nouveau or {}).get("uid", "")
            self.vider()
            self.jeton, self.expire = "", 0
        for invite in self.invites.values():
            invite.taches = {}  # ce qui tournait pour elles s'arrête
        self.invites, self.ouvert, self.signe, self.cherche, self.depuis = {}, False, 0, 0, time.time() - SEMAINE

    def run(self):
        while True:
            self.reveil.clear()
            if self.nouveau is not self.compte:
                if self.compte and (self.nouveau or {}).get("uid") != self.compte["uid"]:
                    self.partir()
                self.adopter()
            attente, etat = 3600, ""
            if self.compte:
                try:
                    attente, etat = self.tour()
                except ComptePerdu:
                    dire("Le compte a été déconnecté. Ouvre Ma musique sur ce PC pour le relier.")
                    if self.nouveau is self.compte:
                        self.relier(None)
                    continue
                except Refus:
                    attente, etat = 60, "refus"
                except Exception as exc:
                    attente, etat = 15, "panne"
                    if self.etat != "panne":
                        dire(f"Compte injoignable, je réessaie : {exc}")
            if self.nouveau is self.compte:
                if etat != self.etat:
                    dire(f"Compte : {etat or 'aucun'}")
                self.etat = etat
                time.sleep(1)  # un document Firestore supporte une écriture par seconde
                self.reveil.wait(attente)

    def partir(self):
        """Ce PC n'est plus relié : tes autres appareils ne doivent plus compter sur lui."""
        try:
            if (self.doc("GET", "mp3-state") or {}).get("name") == NOM:
                self.doc("DELETE", "mp3-state")
        except Exception:
            pass  # accès déjà retiré, ou pas de réseau : ils le verront éteint

    def acces(self, neuf=False):
        with self.cle:
            c = self.compte
            if neuf or time.time() > self.expire - 300:
                code, rep = requete("POST", f"{CONNEXION}/v1/token?key={c['key']}", {"grant_type": "refresh_token", "refresh_token": c["token"]})
                if code in (400, 401):
                    raise ComptePerdu
                if code != 200:
                    raise OSError(f"la connexion répond {code}")
                self.jeton, self.expire = rep["id_token"], time.time() + int(rep["expires_in"])
            return self.jeton

    def tour(self):
        if (self.sale or time.time() - self.publie > 120) and not self.publier():
            return 60, "veille"
        self.relever()
        try:
            self.partager()
        except ComptePerdu:
            raise
        except Exception as exc:  # le partage ne gêne jamais les demandes du propriétaire
            self.cherche = time.time() + 30
            dire(f"Partage en pause : {exc}")
        # Vite quand on s'en sert ou que le PC vient d'être allumé. Sinon, moins souvent : Firestore offre 50 000 lectures par jour à tout le site.
        calme = time.time() - max([self.recent, *(i.recent for i in self.invites.values())])
        return (0 if self.sale or any(i.sale and i.tot < time.time() for i in self.invites.values()) else 1.5 if calme < 600 else 6 if calme < 6 * 3600 else 12), "ok"

    def partager(self):
        """Les personnes autorisées. La liste est tenue dans Ma musique, et les règles Firestore ne laissent que le propriétaire du site l'ouvrir et y répondre."""
        base, maintenant = f"{FIRESTORE}/v1/projects/{self.compte['project']}/databases/(default)/documents", time.time()
        if maintenant - self.signe > (120 if self.ouvert else 60):
            # Un signe de vie, seulement si la liste existe déjà. Un autre compte que celui du propriétaire est refusé ici, et n'ira pas plus loin.
            self.signe = maintenant
            code, rep = requete("PATCH", f"{base}/site/pc?updateMask.fieldPaths=seen&currentDocument.exists=true",
                              {"fields": {"seen": {"integerValue": str(int(maintenant * 1000))}}}, self.acces())
            if code == 200:
                voulu = str(rep.get("fields", {}).get("perDay", {}).get("integerValue", ""))
                self.compteur.par_jour = min(50, max(1, int(voulu))) if voulu.isdigit() else 20
            if code in (200, 400, 403, 404, 409) and (code == 200) != self.ouvert:
                self.ouvert = code == 200
                dire("La liste des demandes est ouverte." if self.ouvert else "La liste des demandes est fermée.")
        if not self.ouvert:
            for invite in self.invites.values():
                invite.partir()
            self.invites = {}
            return
        vif = any(maintenant - i.recent < 600 for i in self.invites.values())
        if maintenant - self.cherche > (3 if vif else 8):
            self.cherche = maintenant
            depuis = datetime.fromtimestamp(self.depuis - 10, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            code, rep = requete("POST", f"{base}:runQuery", {"structuredQuery": {"from": [{"collectionId": "demandes"}], "limit": 50,
                "orderBy": [{"field": {"fieldPath": "appel"}}],
                "where": {"fieldFilter": {"field": {"fieldPath": "appel"}, "op": "GREATER_THAN", "value": {"timestampValue": depuis}}}}}, self.acces())
            if code != 200:
                raise OSError(f"la liste des demandes répond {code}")
            for d in (x["document"] for x in rep if "document" in x):
                uid, champs = d["name"].rsplit("/", 1)[1], d["fields"]
                appel = champs["appel"]["timestampValue"]
                self.depuis = max(self.depuis, datetime.fromisoformat(appel[:19] + "+00:00").timestamp())
                if champs.get("ok", {}).get("stringValue") != "oui" or not re.fullmatch(r"[\w-]{1,128}", uid) or uid == self.uid:
                    continue
                invite = self.invites.setdefault(uid, Invite(self, uid))
                if invite.appel != appel:
                    invite.appel, invite.sale, invite.demande, invite.tot, invite.recent = appel, True, 0, 0, maintenant
        for uid, invite in list(self.invites.items()):
            if invite.tot > maintenant or not (invite.sale or invite.restes or maintenant - invite.demande > (600 if invite.taches else math.inf)):
                continue
            try:
                invite.tour()
            except ComptePerdu:
                raise
            except Refus:
                invite.partir()
                del self.invites[uid]
                dire("Une personne n'est plus autorisée : ses demandes sont arrêtées.")
            except OSError:
                invite.tot, invite.sale = maintenant + 15, True  # le réseau : on réessaie
            except Exception as exc:  # ce qu'elle a rangé dans son compte est illisible : elle seule est laissée de côté
                invite.tot = maintenant + 600
                dire(f"Demande illisible : {type(exc).__name__}")

boite = None

# ---------- Le site ouvert sur ce PC ----------

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60

    def entetes(self, code, type_, taille, **autres):
        self.send_response(code)
        self.send_header("Vary", "Origin")
        if self.headers.get("Origin") in SITES:
            self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Range")
            self.send_header("Access-Control-Expose-Headers", "Content-Length, Content-Range")
            self.send_header("Access-Control-Allow-Private-Network", "true")
        for nom, valeur in {"Content-Type": type_, "Content-Length": str(taille), "Cache-Control": "no-store", **autres}.items():
            self.send_header(nom.replace("_", "-"), valeur)
        self.end_headers()

    def reply(self, code, message):
        texte = isinstance(message, str)
        corps = (message if texte else json.dumps(message)).encode("utf-8", "replace")
        self.entetes(code, "text/plain; charset=utf-8" if texte else "application/json", len(corps))
        self.wfile.write(corps)

    def refuser(self):
        """Une autre page du navigateur, ou une adresse déguisée. /health reste ouvert : l'installation s'en sert."""
        if self.headers.get("Origin") in SITES and re.fullmatch(r"(127\.0\.0\.1|localhost):\d+", self.headers.get("Host", "")):
            return False
        self.close_connection = True  # le reste de la demande n'est pas lu
        self.reply(403, "Ce serveur ne répond qu'au site Ma musique.")
        return True

    def do_OPTIONS(self):
        self.entetes(204, "text/plain", 0)

    def question(self):
        adresse = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(adresse.query).items()}
        return adresse.path, (q.get("videoId", ""), q.get("title", ""), q.get("artist", ""))

    def do_GET(self):
        route, demande = self.question()
        if route == "/health":
            return self.reply(200, "OK")
        if route == "/":
            return self.reply(200, f"Le serveur MP3 marche. Tu peux fermer cette page et ouvrir {SITE}/#pc")
        if route not in ("/etat", "/tache", "/fichier", "/download"):
            return self.reply(404, "Route inconnue.")
        if self.refuser():
            return
        try:
            if route == "/etat":
                return self.reply(200, {"v": VERSION, "name": NOM, "compte": (boite.nouveau or {}).get("uid", ""), "boite": boite.etat, "partage": boite.ouvert})
            if route == "/download":  # le site d'avant attend le fichier dans la même demande
                t = Titre.trouver(*demande, pour="download")
                t.fini.wait()
            else:
                t = Titre.trouver(*demande)
            if route == "/tache":
                return self.reply(200, {"s": t.etat, "p": t.avance, "e": t.erreur} if t else {"s": "", "p": 0, "e": ""})
            if not t or not t.fichier:
                return self.reply(500, f"Téléchargement impossible : {t.erreur}" if t else "Ce titre n'est plus sur le serveur.")
            self.envoyer(t.fichier, " - ".join(x for x in reversed(demande[1:]) if x) or "Musique")
        except Echec as exc:
            self.reply(400, exc.args[0])

    def do_POST(self):
        if self.refuser():
            return
        route, demande = self.question()
        corps = self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 20_000))
        try:
            if route == "/tache":
                t = Titre.trouver(*demande, pour="pc")
                return self.reply(200, {"s": t.etat, "p": t.avance, "e": t.erreur})
            if route == "/compte":
                recu = json.loads(corps or b"{}")
                compte = {k: str(recu.get(k, "")) for k in ("uid", "key", "project", "token")}
                if recu and not all(re.fullmatch(r"[\w.:=+/-]{4,4000}", v) for v in compte.values()):
                    return self.reply(400, "Demande incomplète.")
                boite.relier(compte if recu else None)
                return self.reply(200, {"boite": boite.etat})
            self.reply(404, "Route inconnue.")
        except Echec as exc:
            self.reply(400, exc.args[0])
        except ValueError:
            self.reply(400, "Demande illisible.")

    def do_DELETE(self):
        if self.refuser():
            return
        route, demande = self.question()
        try:
            t = Titre.trouver(*demande) if route == "/tache" else None
        except Echec:
            t = None
        if t:
            t.lacher("pc")
        self.reply(200, {})

    def envoyer(self, mp3, nom):
        """Le fichier, ou seulement la suite si l'appareil en a déjà reçu un bout."""
        taille = mp3.stat().st_size
        suite = re.fullmatch(r"bytes=(\d+)-", self.headers.get("Range", ""))
        debut = int(suite[1]) if suite and int(suite[1]) < taille else 0
        autres = {"Content_Range": f"bytes {debut}-{taille - 1}/{taille}"} if debut else {}
        nom = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", nom)[:150]
        self.entetes(206 if debut else 200, "audio/mpeg", taille - debut, Accept_Ranges="bytes",
                     Content_Disposition="attachment; filename*=UTF-8''" + quote(nom + ".mp3"), **autres)
        with mp3.open("rb") as f:
            f.seek(debut)
            shutil.copyfileobj(f, self.wfile, length=1024 * 1024)

    def log_message(self, format, *args):
        pass  # une ligne par demande remplirait le journal pour rien

class Serveur(ThreadingHTTPServer):
    allow_reuse_address = not WINDOWS  # sous Windows, cette option laisserait deux serveurs se partager le port
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass  # l'appareil a fermé la page avant la fin

def prochaine_nuit(maintenant):
    nuit = maintenant.replace(hour=4, minute=30, second=0, microsecond=0)
    return nuit if nuit > maintenant else nuit + timedelta(days=1)

def entretien(serveur):
    """Ménage et mises à jour, puis un redémarrage chaque nuit à 4 h 30, quand rien n'est en cours : Windows le relance dans la minute."""
    nuit = prochaine_nuit(datetime.now())
    while not H24 or datetime.now() < nuit or any(not t.fini.is_set() for t in list(Titre.tous.values())):
        mettre_a_jour(12)
        Titre.menage()
        time.sleep(30)
    dire("Redémarrage de la nuit.")
    serveur.shutdown()

def main():
    global boite
    try:
        serveur = Serveur(("127.0.0.1", PORT), Handler)
    except OSError as exc:
        print(f"Le port {PORT} est déjà pris : le serveur MP3 tourne sans doute déjà. ({exc})")
        return 1
    if H24 and WINDOWS:  # empêche la mise en veille tant que le serveur tourne, sans toucher aux réglages de Windows
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)
    for vieux in Path(tempfile.gettempdir()).glob(PREFIXE + "*"):  # restes d'un arrêt brutal
        shutil.rmtree(vieux, ignore_errors=True)
    boite = Boite()
    boite.start()
    threading.Thread(target=entretien, args=(serveur,), daemon=True).start()
    print(f"Serveur MP3 Ma musique : http://127.0.0.1:{PORT}")
    if not H24:
        print("Garde cette fenêtre ouverte pendant les téléchargements.")
        if not boite.compte:
            print("Ma musique s'ouvre : touche « Relier ce PC » pour télécharger aussi depuis ton téléphone.")
            webbrowser.open(SITE + "/#pc")
    serveur.serve_forever()
    return 0

if __name__ == "__main__":
    sys.exit(main())
