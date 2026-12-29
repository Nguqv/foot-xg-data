import json
import sys
from datetime import datetime, timezone
from playwright.sync_api import sync_playwright

LEAGUES = ["Ligue_1", "EPL", "La_Liga", "Serie_A", "Bundesliga"]
SEASON = "2026"

def fetch_all_xg():
    output = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "season": SEASON,
        "leagues": {}
    }

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            locale="fr-FR",
        )
        page = context.new_page()

        for league in LEAGUES:
            url = f"https://understat.com/league/{league}/{SEASON}"
            print(f"Récupération de {league} ({url})...")
            try:
                page.goto(url, wait_until="networkidle", timeout=30000)

                # Récupère directement les variables globales chargées par le JS
                raw_teams = page.evaluate("() => typeof teamsData !== 'undefined' ? teamsData : null")
                raw_players = page.evaluate("() => typeof playersData !== 'undefined' ? playersData : null")

                if not raw_teams or not raw_players:
                    print(f"  -> Titre de la page : {page.title()}")
                    raise ValueError("teamsData/playersData absents après chargement JS.")

                teams = {}
                for team_id, info in raw_teams.items():
                    name = info["title"]
                    history = info.get("history", [])
                    matches_played = len(history)
                    if matches_played == 0:
                        continue

                    total_xg = sum(float(m["xG"]) for m in history)
                    total_xga = sum(float(m["xGA"]) for m in history)
                    last_5 = history[-5:]

                    teams[name] = {
                        "id": team_id,
                        "matches": matches_played,
                        "xg_per_match": round(total_xg / matches_played, 3),
                        "xga_per_match": round(total_xga / matches_played, 3),
                        "last_5_xg": [round(float(m["xG"]), 2) for m in last_5],
                        "last_5_xga": [round(float(m["xGA"]), 2) for m in last_5],
                    }

                players = []
                for pl in raw_players:
                    minutes = int(pl.get("time", 0))
                    if minutes < 90:
                        continue

                    xg = float(pl.get("xG", 0.0))
                    xa = float(pl.get("xA", 0.0))
                    xg_per_90 = (xg / minutes) * 90.0

                    players.append({
                        "id": pl["id"],
                        "name": pl["player_name"],
                        "team": pl["team_title"],
                        "minutes": minutes,
                        "games": int(pl.get("games", 0)),
                        "goals": int(pl.get("goals", 0)),
                        "xg": round(xg, 2),
                        "xa": round(xa, 2),
                        "xg_per_90": round(xg_per_90, 3),
                    })

                players.sort(key=lambda x: x["xg_per_90"], reverse=True)

                output["leagues"][league] = {
                    "teams": teams,
                    "players": players
                }
                print(f"  -> OK : {len(teams)} équipes, {len(players)} joueurs")

            except Exception as e:
                print(f"  -> Erreur sur {league} : {e}")

        browser.close()

    if not output["leagues"]:
        print("ERREUR : Aucun championnat récupéré. Le fichier existant n'est pas écrasé.")
        sys.exit(1)

    with open("xg_data.json", "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print("Fichier xg_data.json généré avec succès.")

if __name__ == "__main__":
    fetch_all_xg()
