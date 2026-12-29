import json
import sys
from datetime import datetime, timezone
import requests

LEAGUES = ["Ligue_1", "EPL", "La_Liga", "Serie_A", "Bundesliga"]
SEASON = "2026"

BASE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9,fr;q=0.8",
}

def fetch_league_json(session: requests.Session, league: str, season: str):
    # 1. On visite d'abord la page du championnat pour récupérer les cookies de session
    page_url = f"https://understat.com/league/{league}/{season}"
    session.get(page_url, headers=BASE_HEADERS, timeout=20)

    # 2. On appelle l'endpoint JSON direct utilisé par le front-end Understat
    api_url = f"https://understat.com/getLeagueData/{league}/{season}"
    ajax_headers = {
        **BASE_HEADERS,
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Referer": page_url,
    }
    resp = session.get(api_url, headers=ajax_headers, timeout=20)
    print(f"  -> HTTP {resp.status_code} ({len(resp.text)} caractères) | Content-Type: {resp.headers.get('Content-Type')}")

    if resp.status_code != 200:
        raise ValueError(f"HTTP {resp.status_code}")

    if not resp.text.strip().startswith("{"):
        # Affiche le début de la réponse pour voir si c'est un blocage Cloudflare/HTML
        snippet = resp.text[:200].replace("\n", " ")
        raise ValueError(f"Réponse non-JSON reçue : {snippet}")

    return resp.json()

def fetch_all_xg():
    output = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "season": SEASON,
        "leagues": {}
    }

    session = requests.Session()

    for league in LEAGUES:
        print(f"Récupération de {league} ({SEASON})...")
        try:
            data = fetch_league_json(session, league, SEASON)
            raw_teams = data.get("teams", {})
            raw_players = data.get("players", [])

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
            for p in raw_players:
                minutes = int(p.get("time", 0))
                if minutes < 90:
                    continue

                xg = float(p.get("xG", 0.0))
                xa = float(p.get("xA", 0.0))
                xg_per_90 = (xg / minutes) * 90.0

                players.append({
                    "id": p["id"],
                    "name": p["player_name"],
                    "team": p["team_title"],
                    "minutes": minutes,
                    "games": int(p.get("games", 0)),
                    "goals": int(p.get("goals", 0)),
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

    if not output["leagues"]:
        print("ERREUR : Aucun championnat récupéré. Le fichier existant n'est pas écrasé.")
        sys.exit(1)

    with open("xg_data.json", "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print("Fichier xg_data.json généré avec succès.")

if __name__ == "__main__":
    fetch_all_xg()
