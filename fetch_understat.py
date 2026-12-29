import json
from datetime import datetime, timezone
from understatapi import UnderstatClient

# Championnats disponibles sur Understat : EPL, La_Liga, Bundesliga, Serie_A, Ligue_1
LEAGUES = ["Ligue_1", "EPL", "La_Liga", "Serie_A", "Bundesliga"]
SEASON = "2026"  # Saison 2026-2027

def fetch_all_xg():
    output = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "season": SEASON,
        "leagues": {}
    }

    with UnderstatClient() as understat:
        for league in LEAGUES:
            print(f"Récupération de {league} ({SEASON})...")
            try:
                raw_teams = understat.league(league=league).get_team_data(season=SEASON)
                raw_players = understat.league(league=league).get_player_data(season=SEASON)
            except Exception as e:
                print(f"Erreur sur {league} : {e}")
                continue

            # 1. Traitement des équipes (xG, xGA et historique récent)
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

            # 2. Traitement des joueurs (uniquement ceux avec >= 90 min jouées)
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

            # Tri des joueurs par xG/90 décroissant
            players.sort(key=lambda x: x["xg_per_90"], reverse=True)

            output["leagues"][league] = {
                "teams": teams,
                "players": players
            }

    with open("xg_data.json", "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print("Fichier xg_data.json généré avec succès.")

if __name__ == "__main__":
    fetch_all_xg()
