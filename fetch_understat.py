"""Génère xg_data.json pour PronoFoot.

Résultats et tirs : football-data.co.uk. Calendrier : fixturedownload.com, avec OpenFootball en secours.

Par championnat :
- "teams" : moyennes d'xG par équipe, "elo_start", l'Elo de début de saison, et "attack_start" /
  "defence_start", les forces de la saison passée (absentes pour un promu) ;
- "matches" : matchs joués, avec score, xG estimés, cartons rouges (HR, AR) et cotes Bet365 d'avant-match
  dans l'ordre 1, N, 2, plus de 2,5, moins de 2,5 (absentes si une cote manque) ;
- "fixtures" : matchs à venir, avec date et heure en UTC ("time" absent si l'horaire n'est pas connu) ;
- "fixtures_source" : d'où vient ce calendrier.

Si une source ne répond pas, les dernières données connues sont conservées. Les champs déjà présents ne
changent pas : les versions précédentes de PronoFoot continuent de lire ce fichier.
"""
import csv
import io
import json
import os
import re
import sys
import unicodedata
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

# À changer chaque été : année de début de la saison (2026 pour 2026-2027).
SEASON = 2026
OUTPUT = "xg_data.json"
BASE_URL = "https://www.football-data.co.uk/mmz4281"
LEAGUES = {"Ligue_1": "F1", "EPL": "E0", "La_Liga": "SP1", "Serie_A": "I1", "Bundesliga": "D1"}

# Calendrier principal : flux JSON gratuit, sans clé, mis à jour environ une fois par jour.
FIXTURES_URL = "https://fixturedownload.com/feed/json"
FIXTURES_SLUG = {"Ligue_1": "ligue-1", "EPL": "epl", "La_Liga": "la-liga", "Serie_A": "serie-a", "Bundesliga": "bundesliga"}
# Secours : domaine public, sans clé, mais les dates éloignées y restent provisoires.
BACKUP_URL = "https://raw.githubusercontent.com/openfootball"
BACKUP_FILES = {
    "Ligue_1": ("europe/master/france/{season}_fr1.txt", "Europe/Paris"),
    "EPL": ("england/master/{season}/1-premierleague.txt", "Europe/London"),
    "La_Liga": ("espana/master/{season}/1-liga.txt", "Europe/Madrid"),
    "Serie_A": ("italy/master/{season}/1-seriea.txt", "Europe/Rome"),
    "Bundesliga": ("deutschland/master/{season}/1-bundesliga.txt", "Europe/Berlin"),
}
# Au-delà, les horaires changent encore et la forme actuelle ne dit plus grand-chose.
FIXTURES_DAYS = 30
HEADERS = {"User-Agent": "foot-xg-data (+https://github.com/Nguqv/foot-xg-data)"}

# Mêmes réglages Elo que l'application (ModelConstants.kt et EloEngine.kt) : à garder identiques.
ELO_MEAN = 1500.0
ELO_K = 20.0
ELO_HOME = 65.0
# Part de l'écart à la moyenne conservée d'une saison à l'autre (transferts, entraîneurs).
ELO_CARRY = 0.8
# Mêmes réglages que ModelParams (Models.kt) : à garder identiques.
XG_WEIGHT = 0.8
ELO_EXPONENT = 0.5
# Repères de buts et leur poids en matchs (ModelConstants.kt).
PRIOR_MATCHES, PRIOR_HOME, PRIOR_AWAY = 20, 1.5, 1.22
ODDS_COLUMNS = ("B365H", "B365D", "B365A", "B365>2.5", "B365<2.5")


def csv_url(code: str, season: int) -> str:
    return f"{BASE_URL}/{season % 100:02d}{(season + 1) % 100:02d}/{code}.csv"


def to_float(value):
    """Nombre, ou None si la case est vide ou illisible."""
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def to_date(text: str):
    """« 29/12/2026 » ou « 29/12/26 » devient « 2026-12-29 »."""
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime((text or "").strip(), fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


def estimate_xg(shots, shots_on_target, goals):
    """xG estimé d'après les tirs cadrés, non cadrés et les buts. None si les tirs manquent."""
    if shots is None or shots_on_target is None:
        return None
    off_target = max(0.0, shots - shots_on_target)
    return 0.25 * shots_on_target + 0.04 * off_target + 0.15 * goals


def read_matches(text: str) -> list:
    """Matchs joués, du plus ancien au plus récent. Les lignes sans date ou sans score sont ignorées."""
    matches = []
    for row in csv.DictReader(io.StringIO(text)):
        home, away = (row.get("HomeTeam") or "").strip(), (row.get("AwayTeam") or "").strip()
        date = to_date(row.get("Date"))
        home_goals, away_goals = to_float(row.get("FTHG")), to_float(row.get("FTAG"))
        if not home or not away or date is None or home_goals is None or away_goals is None:
            continue
        home_xg = estimate_xg(to_float(row.get("HS")), to_float(row.get("HST")), home_goals)
        away_xg = estimate_xg(to_float(row.get("AS")), to_float(row.get("AST")), away_goals)
        both = home_xg is not None and away_xg is not None
        match = {
            "date": date,
            "home": home,
            "away": away,
            "home_goals": int(home_goals),
            "away_goals": int(away_goals),
            "home_xg": round(home_xg, 2) if both else None,
            "away_xg": round(away_xg, 2) if both else None,
        }
        home_red, away_red = to_float(row.get("HR")) or 0, to_float(row.get("AR")) or 0
        if home_red or away_red:
            match["home_red"], match["away_red"] = int(home_red), int(away_red)
        odds = [to_float(row.get(c)) for c in ODDS_COLUMNS]
        if all(o is not None and o > 1 for o in odds):
            match["odds"] = odds
        matches.append(match)
    return sorted(matches, key=lambda m: m["date"])


def download(code: str, season: int) -> list:
    response = requests.get(csv_url(code, season), timeout=20)
    response.raise_for_status()
    try:
        text = response.content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = response.content.decode("cp1252", errors="replace")
    matches = read_matches(text)
    if not matches:
        raise ValueError("aucun match exploitable")
    return matches


def replay_elo(matches: list, start: dict) -> dict:
    """Elo de chaque équipe après tous les matchs, avec la même formule que l'application."""
    elo = dict(start)
    for m in matches:
        home, away = elo.get(m["home"], ELO_MEAN), elo.get(m["away"], ELO_MEAN)
        diff = m["home_goals"] - m["away_goals"]
        gap = abs(diff)
        margin = 1.0 if gap <= 1 else 1.5 if gap == 2 else (11 + gap) / 8
        actual = 1.0 if diff > 0 else 0.5 if diff == 0 else 0.0
        expected = 1 / (1 + 10 ** (-(home + ELO_HOME - away) / 400))
        delta = ELO_K * margin * (actual - expected)
        elo[m["home"]], elo[m["away"]] = home + delta, away - delta
    return elo


def starting_elo(teams, previous: list) -> dict:
    """Elo de début de saison. Un promu reprend le niveau moyen des équipes qu'il remplace."""
    if not previous:
        return {}
    final = replay_elo(previous, {})
    carried = {t: ELO_MEAN + ELO_CARRY * (e - ELO_MEAN) for t, e in final.items()}
    relegated = [e for t, e in carried.items() if t not in teams]
    newcomer = sum(relegated) / len(relegated) if relegated else ELO_MEAN
    return {t: round(carried.get(t, newcomer), 1) for t in teams}


def season_strength(matches: list) -> dict:
    """Attaque et défense de chaque équipe sur une saison entière (1 = moyenne), corrigées de
    l'adversaire et du lieu : même calcul que RatingEngine.kt, sans pondération dans le temps."""
    known = [m for m in matches if m["home_xg"] is not None]
    if not known:
        return {}
    goals = sum(m["home_goals"] + m["away_goals"] for m in known)
    xg = sum(m["home_xg"] + m["away_xg"] for m in known)
    if goals <= 0 or xg <= 0:
        return {}
    usual = PRIOR_MATCHES * (PRIOR_HOME + PRIOR_AWAY)
    scale = (goals + usual) / (len(known) + PRIOR_MATCHES) / (xg / len(known))

    def output(m, side):
        scored = m[f"{side}_goals"]
        return scored if m[f"{side}_xg"] is None else XG_WEIGHT * scale * m[f"{side}_xg"] + (1 - XG_WEIGHT) * scored

    n = PRIOR_MATCHES + len(matches)
    home_mean = (PRIOR_MATCHES * PRIOR_HOME + sum(output(m, "home") for m in matches)) / n
    away_mean = (PRIOR_MATCHES * PRIOR_AWAY + sum(output(m, "away") for m in matches)) / n
    elo, ratios = {}, defaultdict(list)
    for m in matches:
        # Niveau de l'adversaire AVANT le match.
        home_level = 10 ** (ELO_EXPONENT * (elo.get(m["home"], ELO_MEAN) - ELO_MEAN) / 400)
        away_level = 10 ** (ELO_EXPONENT * (elo.get(m["away"], ELO_MEAN) - ELO_MEAN) / 400)
        home_out = output(m, "home") / (home_mean / away_level)
        away_out = output(m, "away") / (away_mean / home_level)
        ratios[m["home"]].append((home_out, output(m, "away") / (away_mean * away_level)))
        ratios[m["away"]].append((away_out, output(m, "home") / (home_mean * home_level)))
        elo = replay_elo([m], elo)
    return {t: tuple(round(sum(x) / len(r), 3) for x in zip(*r)) for t, r in ratios.items()}


def summarise(matches: list, elo_start: dict, strength: dict = None) -> dict:
    """Moyennes par équipe : les champs déjà présents dans la première version du fichier."""
    played, history = defaultdict(int), defaultdict(list)
    for m in matches:
        for team, xg, xga in ((m["home"], m["home_xg"], m["away_xg"]), (m["away"], m["away_xg"], m["home_xg"])):
            played[team] += 1
            if xg is not None:
                history[team].append((xg, xga))
    teams = {}
    for name in sorted(played):
        h = history[name]
        teams[name] = {
            "id": name.lower().replace(" ", "_"),
            "matches": played[name],
            "xg_per_match": round(sum(x for x, _ in h) / len(h), 3) if h else None,
            "xga_per_match": round(sum(x for _, x in h) / len(h), 3) if h else None,
            "last_5_xg": [x for x, _ in h[-5:]],
            "last_5_xga": [x for _, x in h[-5:]],
            "elo_start": elo_start.get(name),
        }
        if strength and name in strength:
            teams[name]["attack_start"], teams[name]["defence_start"] = strength[name]
    return teams


# --- Rapprochement des noms : mêmes règles que TeamNameMatcher.kt, à garder identiques.

NOISE = set(
    "fc cf ac as afc sc ssc us ud cd rc rcd sd ca ogc losc sv vfb vfl tsg fsv bc acf calcio club stade de del".split()
)
ALIASES = {
    "paris fc": "paris fc", "paris saint germain": "paris sg", "psg": "paris sg", "olympique lyonnais": "lyon",
    "stade rennais": "rennes", "rennais": "rennes", "brestois": "brest", "havre athletic": "le havre",
    "manchester city": "man city", "manchester united": "man united", "manchester utd": "man united",
    "man utd": "man united", "nottingham forest": "nottm forest", "spurs": "tottenham",
    "wolverhampton wanderers": "wolves", "wolverhampton": "wolves", "athletic club": "ath bilbao",
    "athletic": "ath bilbao", "athletic bilbao": "ath bilbao", "atletico madrid": "ath madrid",
    "espanyol": "espanol", "espanyol barcelona": "espanol", "deportivo": "la coruna", "r racing": "santander",
    "inter milan": "inter", "internazionale": "inter", "internazionale milano": "inter",
    "eintracht frankfurt": "ein frankfurt", "borussia monchengladbach": "mgladbach",
    "monchengladbach": "mgladbach", "bayern": "bayern munich", "bayern munchen": "bayern munich",
    "cologne": "koln", "hamburger": "hamburg",
}


def canonical(name: str) -> str:
    """Minuscules, sans accents, sans ponctuation, sans sigles ni années."""
    plain = "".join(c for c in unicodedata.normalize("NFD", name) if unicodedata.category(c) != "Mn").lower()
    plain = re.sub("['’`]", "", plain.replace("ß", "ss").replace("ø", "o"))
    plain = re.sub("[^a-z0-9]+", " ", plain).strip()
    if plain in ALIASES:
        return ALIASES[plain]
    stripped = " ".join(w for w in plain.split() if w not in NOISE and not w.isdigit())
    return ALIASES.get(stripped, stripped or plain)


def match_names(names, candidates) -> dict:
    """Associe chaque nom à une équipe de "teams". Dans le doute, n'associe pas."""
    def same(a, b):
        return a == b

    def contains(a, b):
        x, y = set(a.split()), set(b.split())
        small = x if len(x) <= len(y) else y
        return any(len(w) >= 4 for w in small) and (x <= y or y <= x)

    found = {}
    for accept in (same, contains):
        proposals = defaultdict(list)
        for name in names:
            if name in found:
                continue
            options = [c for c in candidates if accept(canonical(name), canonical(c))]
            if len(options) == 1 and options[0] not in found.values():
                proposals[options[0]].append(name)
        found.update({claims[0]: team for team, claims in proposals.items() if len(claims) == 1})
    return found


# --- Calendrier


def fixture(moment: datetime, has_time: bool, home: str, away: str) -> dict:
    row = {"date": moment.strftime("%Y-%m-%d")}
    if has_time:
        row["time"] = moment.strftime("%H:%M")
    return {**row, "home": home, "away": away}


def read_feed(rows) -> list:
    """Flux de fixturedownload.com : heures déjà en UTC, score vide tant que le match n'est pas joué."""
    fixtures = []
    for r in rows:
        if r.get("HomeTeamScore") is not None or r.get("AwayTeamScore") is not None:
            continue
        try:
            moment = datetime.strptime(r["DateUtc"], "%Y-%m-%d %H:%M:%SZ")
            fixtures.append(fixture(moment, True, r["HomeTeam"].strip(), r["AwayTeam"].strip()))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return fixtures


DAY = re.compile(r"^\s*(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\w*\s+([A-Z][a-z]{2})\w*\s+(\d{1,2})(?:\s+(\d{4}))?\s*$")
GAME = re.compile(r"^\s+(?:(\d{1,2})[:.](\d{2})\s+)?(\S.*?)\s+v\s+(\S.*?)\s*$")


def read_openfootball(text: str, zone: str) -> list:
    """Texte OpenFootball : une ligne par jour, puis « 20:45  Équipe A  v  Équipe B », en heure locale."""
    fixtures, day, clock, year = [], None, None, SEASON
    for line in text.splitlines():
        if d := DAY.match(line):
            month = datetime.strptime(d[1], "%b").month
            year = int(d[3]) if d[3] else SEASON if month >= 7 else SEASON + 1
            day, clock = datetime(year, month, int(d[2])), None
        elif day and (g := GAME.match(line)):
            if g[1]:
                clock = (int(g[1]), int(g[2]))
            home, away = g[3], re.split(r"\s{2,}|\s+\d+-\d+", g[4])[0]
            if clock:
                local = day.replace(hour=clock[0], minute=clock[1], tzinfo=ZoneInfo(zone))
                fixtures.append(fixture(local.astimezone(timezone.utc), True, home, away))
            else:
                fixtures.append(fixture(day, False, home, away))
    return fixtures


def upcoming(fixtures: list, teams, matches: list, today) -> list:
    """Garde les matchs non joués des prochains jours, avec les noms d'équipes de "teams"."""
    names = match_names({f[side] for f in fixtures for side in ("home", "away")}, list(teams))
    unknown = sorted({f[side] for f in fixtures for side in ("home", "away")} - set(names))
    if unknown:
        print(f"  -> Équipes non reconnues dans le calendrier : {', '.join(unknown)}")
    # En championnat, une affiche ne se joue qu'une fois à domicile : c'est donc un identifiant.
    done = {(m["home"], m["away"]) for m in matches}
    first, last = today.isoformat(), (today + timedelta(days=FIXTURES_DAYS)).isoformat()
    rows = {}
    for f in fixtures:
        pair = names.get(f["home"]), names.get(f["away"])
        if None in pair or pair[0] == pair[1] or pair in done or not first <= f["date"] <= last:
            continue
        rows.setdefault(pair, {**f, "home": pair[0], "away": pair[1]})
    return sorted(rows.values(), key=lambda f: (f["date"], f.get("time", "99"), f["home"]))


def fetch_fixtures(name: str, league: dict, known: dict) -> tuple:
    """Calendrier et sa source. Une panne ici n'empêche jamais la mise à jour des résultats."""
    today = datetime.now(timezone.utc).date()

    def primary():
        r = requests.get(f"{FIXTURES_URL}/{FIXTURES_SLUG[name]}-{SEASON}", headers=HEADERS, timeout=20)
        r.raise_for_status()
        rows = read_feed(r.json())
        if not rows:
            raise ValueError("flux vide")
        return rows

    def previous():
        # Un horaire connu il y a quelques jours vaut mieux qu'une date provisoire.
        if known.get("fixtures_source") != "fixturedownload.com" or not known.get("fixtures"):
            raise ValueError("aucun calendrier conservé")
        return known["fixtures"]

    def backup():
        path, zone = BACKUP_FILES[name]
        season = f"{SEASON}-{(SEASON + 1) % 100:02d}"
        r = requests.get(f"{BACKUP_URL}/{path.format(season=season)}", headers=HEADERS, timeout=20)
        r.raise_for_status()
        return read_openfootball(r.content.decode("utf-8"), zone)

    # Essais dans l'ordre ; un calendrier vide n'est accepté qu'en dernier recours (trêve).
    for source, load in (("fixturedownload.com", primary), ("fixturedownload.com", previous), ("openfootball", backup)):
        try:
            rows = upcoming(load(), league["teams"], league.get("matches", []), today)
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as e:
            print(f"  -> Calendrier {source} ({load.__name__}) indisponible : {e}")
            continue
        if rows:
            print(f"  -> Calendrier : {len(rows)} matchs à venir ({source}, {load.__name__})")
            return rows, source
    print("  -> Aucun match à venir trouvé")
    return [], None


def load_previous() -> dict:
    """Championnats du fichier déjà publié, s'il concerne la même saison."""
    try:
        with open(OUTPUT, encoding="utf-8") as f:
            data = json.load(f)
        return data.get("leagues", {}) if data.get("season") == str(SEASON) else {}
    except (OSError, ValueError):
        return {}


def build_league(name: str, code: str) -> dict:
    matches = download(code, SEASON)
    try:
        previous = download(code, SEASON - 1)
    except (requests.RequestException, ValueError) as e:
        print(f"  -> Saison précédente indisponible ({e}) : Elo de départ à {ELO_MEAN:.0f}")
        previous = []
    names = {m["home"] for m in matches} | {m["away"] for m in matches}
    teams = summarise(matches, starting_elo(names, previous), season_strength(previous))
    print(f"  -> OK : {len(teams)} équipes, {len(matches)} matchs")
    # Les stats joueurs restent gérées par API-Football dans l'application.
    return {"teams": teams, "players": [], "matches": matches}


def to_json(data: dict) -> str:
    """Indenté comme avant, mais avec un match par ligne pour garder un fichier lisible et léger."""
    lines = {}
    leagues = {}
    for name, league in data["leagues"].items():
        leagues[name] = dict(league)
        for field in ("matches", "fixtures"):
            key = f"@@{name}.{field}@@"
            rows = [json.dumps(m, ensure_ascii=False) for m in league.get(field, [])]
            lines[key] = "[\n        " + ",\n        ".join(rows) + "\n      ]" if rows else "[]"
            leagues[name][field] = key
    text = json.dumps({**data, "leagues": leagues}, ensure_ascii=False, indent=2)
    for key, value in lines.items():
        text = text.replace(json.dumps(key), value)
    return text


def main():
    known = load_previous()
    leagues, fresh = {}, 0
    for name, code in LEAGUES.items():
        print(f"Téléchargement de {name}...")
        try:
            leagues[name] = build_league(name, code)
            fresh += 1
        except (requests.RequestException, ValueError) as e:
            print(f"  -> Erreur sur {name} : {e}")
            if name in known:
                print("  -> Dernières données connues conservées")
                leagues[name] = known[name]
        if name in leagues:
            rows, source = fetch_fixtures(name, leagues[name], known.get(name, {}))
            leagues[name] = {**leagues[name], "fixtures": rows, "fixtures_source": source}

    # Sans aucune donnée neuve, on ne touche pas au fichier : sa date resterait trompeuse.
    if fresh == 0:
        print("ERREUR : aucun championnat récupéré, fichier inchangé.")
        sys.exit(1)

    text = to_json({
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "season": str(SEASON),
        "source": "football-data.co.uk",
        "leagues": leagues,
    })
    json.loads(text)  # Contrôle final avant d'écraser le fichier publié.
    with open(OUTPUT + ".tmp", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(OUTPUT + ".tmp", OUTPUT)
    print(f"{OUTPUT} généré ({len(text) // 1024} Ko).")


if __name__ == "__main__":
    main()
away": away}


def read_feed(rows) -> list:
    """Flux de fixturedownload.com : heures déjà en UTC, score vide tant que le match n'est pas joué."""
    fixtures = []
    for r in rows:
        if r.get("HomeTeamScore") is not None or r.get("AwayTeamScore") is not None:
            continue
        try:
            moment = datetime.strptime(r["DateUtc"], "%Y-%m-%d %H:%M:%SZ")
            fixtures.append(fixture(moment, True, r["HomeTeam"].strip(), r["AwayTeam"].strip()))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return fixtures


DAY = re.compile(r"^\s*(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\w*\s+([A-Z][a-z]{2})\w*\s+(\d{1,2})(?:\s+(\d{4}))?\s*$")
GAME = re.compile(r"^\s+(?:(\d{1,2})[:.](\d{2})\s+)?(\S.*?)\s+v\s+(\S.*?)\s*$")


def read_openfootball(text: str, zone: str) -> list:
    """Texte OpenFootball : une ligne par jour, puis « 20:45  Équipe A  v  Équipe B », en heure locale."""
    fixtures, day, clock, year = [], None, None, SEASON
    for line in text.splitlines():
        if d := DAY.match(line):
            month = datetime.strptime(d[1], "%b").month
            year = int(d[3]) if d[3] else SEASON if month >= 7 else SEASON + 1
            day, clock = datetime(year, month, int(d[2])), None
        elif day and (g := GAME.match(line)):
            if g[1]:
                clock = (int(g[1]), int(g[2]))
            home, away = g[3], re.split(r"\s{2,}|\s+\d+-\d+", g[4])[0]
            if clock:
                local = day.replace(hour=clock[0], minute=clock[1], tzinfo=ZoneInfo(zone))
                fixtures.append(fixture(local.astimezone(timezone.utc), True, home, away))
            else:
                fixtures.append(fixture(day, False, home, away))
    return fixtures


def upcoming(fixtures: list, teams, matches: list, today) -> list:
    """Garde les matchs non joués des prochains jours, avec les noms d'équipes de "teams"."""
    names = match_names({f[side] for f in fixtures for side in ("home", "away")}, list(teams))
    unknown = sorted({f[side] for f in fixtures for side in ("home", "away")} - set(names))
    if unknown:
        print(f"  -> Équipes non reconnues dans le calendrier : {', '.join(unknown)}")
    # En championnat, une affiche ne se joue qu'une fois à domicile : c'est donc un identifiant.
    done = {(m["home"], m["away"]) for m in matches}
    first, last = today.isoformat(), (today + timedelta(days=FIXTURES_DAYS)).isoformat()
    rows = {}
    for f in fixtures:
        pair = names.get(f["home"]), names.get(f["away"])
        if None in pair or pair[0] == pair[1] or pair in done or not first <= f["date"] <= last:
            continue
        rows.setdefault(pair, {**f, "home": pair[0], "away": pair[1]})
    return sorted(rows.values(), key=lambda f: (f["date"], f.get("time", "99"), f["home"]))


def fetch_fixtures(name: str, league: dict, known: dict) -> tuple:
    """Calendrier et sa source. Une panne ici n'empêche jamais la mise à jour des résultats."""
    today = datetime.now(timezone.utc).date()

    def primary():
        r = requests.get(f"{FIXTURES_URL}/{FIXTURES_SLUG[name]}-{SEASON}", headers=HEADERS, timeout=20)
        r.raise_for_status()
        rows = read_feed(r.json())
        if not rows:
            raise ValueError("flux vide")
        return rows

    def previous():
        # Un horaire connu il y a quelques jours vaut mieux qu'une date provisoire.
        if known.get("fixtures_source") != "fixturedownload.com" or not known.get("fixtures"):
            raise ValueError("aucun calendrier conservé")
        return known["fixtures"]

    def backup():
        path, zone = BACKUP_FILES[name]
        season = f"{SEASON}-{(SEASON + 1) % 100:02d}"
        r = requests.get(f"{BACKUP_URL}/{path.format(season=season)}", headers=HEADERS, timeout=20)
        r.raise_for_status()
        return read_openfootball(r.content.decode("utf-8"), zone)

    # Essais dans l'ordre ; un calendrier vide n'est accepté qu'en dernier recours (trêve).
    for source, load in (("fixturedownload.com", primary), ("fixturedownload.com", previous), ("openfootball", backup)):
        try:
            rows = upcoming(load(), league["teams"], league.get("matches", []), today)
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as e:
            print(f"  -> Calendrier {source} ({load.__name__}) indisponible : {e}")
            continue
        if rows:
            print(f"  -> Calendrier : {len(rows)} matchs à venir ({source}, {load.__name__})")
            return rows, source
    print("  -> Aucun match à venir trouvé")
    return [], None


def load_previous() -> dict:
    """Championnats du fichier déjà publié, s'il concerne la même saison."""
    try:
        with open(OUTPUT, encoding="utf-8") as f:
            data = json.load(f)
        return data.get("leagues", {}) if data.get("season") == str(SEASON) else {}
    except (OSError, ValueError):
        return {}


def build_league(name: str, code: str) -> dict:
    matches = download(code, SEASON)
    try:
        previous = download(code, SEASON - 1)
    except (requests.RequestException, ValueError) as e:
        print(f"  -> Saison précédente indisponible ({e}) : Elo de départ à {ELO_MEAN:.0f}")
        previous = []
    names = {m["home"] for m in matches} | {m["away"] for m in matches}
    teams = summarise(matches, starting_elo(names, previous))
    print(f"  -> OK : {len(teams)} équipes, {len(matches)} matchs")
    # Les stats joueurs restent gérées par API-Football dans l'application.
    return {"teams": teams, "players": [], "matches": matches}


def to_json(data: dict) -> str:
    """Indenté comme avant, mais avec un match par ligne pour garder un fichier lisible et léger."""
    lines = {}
    leagues = {}
    for name, league in data["leagues"].items():
        leagues[name] = dict(league)
        for field in ("matches", "fixtures"):
            key = f"@@{name}.{field}@@"
            rows = [json.dumps(m, ensure_ascii=False) for m in league.get(field, [])]
            lines[key] = "[\n        " + ",\n        ".join(rows) + "\n      ]" if rows else "[]"
            leagues[name][field] = key
    text = json.dumps({**data, "leagues": leagues}, ensure_ascii=False, indent=2)
    for key, value in lines.items():
        text = text.replace(json.dumps(key), value)
    return text


def main():
    known = load_previous()
    leagues, fresh = {}, 0
    for name, code in LEAGUES.items():
        print(f"Téléchargement de {name}...")
        try:
            leagues[name] = build_league(name, code)
            fresh += 1
        except (requests.RequestException, ValueError) as e:
            print(f"  -> Erreur sur {name} : {e}")
            if name in known:
                print("  -> Dernières données connues conservées")
                leagues[name] = known[name]
        if name in leagues:
            rows, source = fetch_fixtures(name, leagues[name], known.get(name, {}))
            leagues[name] = {**leagues[name], "fixtures": rows, "fixtures_source": source}

    # Sans aucune donnée neuve, on ne touche pas au fichier : sa date resterait trompeuse.
    if fresh == 0:
        print("ERREUR : aucun championnat récupéré, fichier inchangé.")
        sys.exit(1)

    text = to_json({
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "season": str(SEASON),
        "source": "football-data.co.uk",
        "leagues": leagues,
    })
    json.loads(text)  # Contrôle final avant d'écraser le fichier publié.
    with open(OUTPUT + ".tmp", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(OUTPUT + ".tmp", OUTPUT)
    print(f"{OUTPUT} généré ({len(text) // 1024} Ko).")


if __name__ == "__main__":
    main()
