import csv
import io
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
import requests

# Codes officiels de Football-Data.co.uk (saison 2026-2027 = "2627")
SEASON_CODE = "2627"
LEAGUES = {
    "Ligue_1": f"https://www.football-data.co.uk/mmz4281/{SEASON_CODE}/F1.csv",
    "EPL": f"https://www.football-data.co.uk/mmz4281/{SEASON_CODE}/E0.csv",
    "La_Liga": f"https://www.football-data.co.uk/mmz4281/{SEASON_CODE}/SP1.csv",
    "Serie_A": f"https://www.football-data.co.uk/mmz4281/{SEASON_CODE}/I1.csv",
    "Bundesliga": f"https://www.football-data.co.uk/mmz4281/{SEASON_CODE}/D1.csv",
}

def estimate_xg(shots: float, shots_on_target: float, goals: float) -> float:
    """
    Estimation simple et cohérente d'un xG d'équipe à partir des tirs cadrés,
    tirs non cadrés et buts (quand les vrais xG opta/understat ne sont pas dispo).
    """
    off_target = max(0.0, shots - shots_on_target)
    return 0.25 * shots_on_target + 0.04 * off_target + 0.15 * goals

def to_float(val, default=0.0):
    try:
        return float(val)
    except (ValueError, TypeError):
        return default

def fetch_all():
    output = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "season": "2026",
        "source": "football-data.co.uk",
        "leagues": {}
    }

    for league_name, url in LEAGUES.items():
        print(f"Téléchargement de {league_name} ({url})...")
        try:
            resp = requests.get(url, timeout=20)
            if resp.status_code != 200:
                print(f"  -> Erreur HTTP {resp.status_code} sur {league_name}")
                continue

            reader = csv.DictReader(io.StringIO(resp.text))
            team_matches = defaultdict(list)

            for row in reader:
                home = (row.get("HomeTeam") or "").strip()
                away = (row.get("AwayTeam") or "").strip()
                if not home or not away:
                    continue

                fthg = to_float(row.get("FTHG"))
                ftag = to_float(row.get("FTAG"))
                hs = to_float(row.get("HS"))
                as_ = to_float(row.get("AS"))
                hst = to_float(row.get("HST"))
                ast = to_float(row.get("AST"))

                xg_home = estimate_xg(hs, hst, fthg)
                xg_away = estimate_xg(as_, ast, ftag)

                team_matches[home].append({"xg": xg_home, "xga": xg_away})
                team_matches[away].append({"xg": xg_away, "xga": xg_home})

            teams = {}
            for team_name, history in sorted(team_matches.items()):
                n = len(history)
                if n == 0:
                    continue
                total_xg = sum(m["xg"] for m in history)
                total_xga = sum(m["xga"] for m in history)
                last_5 = history[-5:]

                teams[team_name] = {
                    "id": team_name.lower().replace(" ", "_"),
                    "matches": n,
                    "xg_per_match": round(total_xg / n, 3),
                    "xga_per_match": round(total_xga / n, 3),
                    "last_5_xg": [round(m["xg"], 2) for m in last_5],
                    "last_5_xga": [round(m["xga"], 2) for m in last_5],
                }

            output["leagues"][league_name] = {
                "teams": teams,
                "players": []  # Les stats joueurs restent gérées par API-Football dans l'app
            }
            print(f"  -> OK : {len(teams)} équipes traitées")

        except Exception as e:
            print(f"  -> Erreur sur {league_name} : {e}")

    if not output["leagues"]:
        print("ERREUR : Aucun championnat récupéré.")
        sys.exit(1)

    with open("xg_data.json", "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print("Fichier xg_data.json généré avec succès.")

if __name__ == "__main__":
    fetch_all()
