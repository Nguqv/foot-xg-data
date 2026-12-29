"""Génère xg_data.json pour PronoFoot à partir des CSV de football-data.co.uk.

Nouveautés par rapport à la première version :
- "matches" par championnat : date, équipes, score et xG estimés de chaque match ;
- "elo_start" par équipe : Elo de début de saison, calculé sur la saison précédente ;
- si un championnat ne se télécharge pas, ses dernières données connues sont conservées.

Les champs existants ne changent pas : PronoFoot 1.1 continue de lire ce fichier.
"""
import csv
import io
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone

import requests

# À changer chaque été : année de début de la saison (2026 pour 2026-2027).
SEASON = 2026
OUTPUT = "xg_data.json"
BASE_URL = "https://www.football-data.co.uk/mmz4281"
LEAGUES = {"Ligue_1": "F1", "EPL": "E0", "La_Liga": "SP1", "Serie_A": "I1", "Bundesliga": "D1"}

# Mêmes réglages Elo que l'application (ModelConstants.kt et EloEngine.kt) : à garder identiques.
ELO_MEAN = 1500.0
ELO_K = 20.0
ELO_HOME = 65.0
# Part de l'écart à la moyenne conservée d'une saison à l'autre (transferts, entraîneurs).
ELO_CARRY = 0.8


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
        matches.append({
            "date": date,
            "home": home,
            "away": away,
            "home_goals": int(home_goals),
            "away_goals": int(away_goals),
            "home_xg": round(home_xg, 2) if both else None,
            "away_xg": round(away_xg, 2) if both else None,
        })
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


def summarise(matches: list, elo_start: dict) -> dict:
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
    return teams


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
        key = f"@@{name}@@"
        rows = [json.dumps(m, ensure_ascii=False) for m in league.get("matches", [])]
        lines[key] = "[\n        " + ",\n        ".join(rows) + "\n      ]" if rows else "[]"
        leagues[name] = {**league, "matches": key}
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
