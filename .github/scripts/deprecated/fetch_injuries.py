# DEPRECATED (2026-11-18): injuries are now fetched once by fetch_data.py
# and saved to data/raw/injuries.json. Everything below is commented out;
# running this file does nothing. Kept for reference until the readers of
# data/scratches.json (update_fantasy.py, generate_real_props.py) are
# switched to the raw file.
#
# #!/usr/bin/env python3
# """
# Writes data/scratches.json from the saved ESPN injury feed
# (data/raw/injuries.json, fetched by fetch_data.py). Makes no API call.
#
# Output keeps the same shape readers use today:
#   scratched - names of players who will not play (Injured Reserve, Out;
#               see settings.INJURY_OUT_STATUSES). update_fantasy.py and
#               generate_real_props.py read only this list.
#   details   - every listed player: player, injury, team, plus status,
#               position, return_date, updated, comment, espn_player_id.
#
# Stops (exit 1) and keeps the previous scratches.json when the raw file is
# missing, not from today, or lists zero injuries league-wide. The workflow
# step has continue-on-error, so the rest of the job still runs.
# """
# import json
# import sys
#
# from api_fetch import injuries, raw_store, settings
#
# SCRATCHES_PATH = settings.data_path("scratches")
# MAX_AGE_HOURS = 6
#
#
# def main():
#     today = raw_store.site_today()
#     try:
#         raw = raw_store.load("injuries", for_date=today, max_age_hours=MAX_AGE_HOURS)
#     except raw_store.RawDataError as e:
#         print(f"ABORTING: {e}. Keeping the previous {SCRATCHES_PATH}.")
#         sys.exit(1)
#
#     players = injuries.players_from_raw(raw["data"])
#     if not players:
#         print(f"ABORTING: ESPN listed zero injuries league-wide. "
#               f"Keeping the previous {SCRATCHES_PATH}.")
#         sys.exit(1)
#
#     output = injuries.to_scratches_json(
#         players,
#         source_updated=raw["meta"].get("espn_timestamp"),
#         fetched_at=raw["fetched_at"],
#     )
#     with open(SCRATCHES_PATH, "w", encoding="utf-8") as f:
#         json.dump(output, f, indent=2)
#
#     teams_listed = raw["meta"].get("teams_listed", [])
#     print(f"{len(output['scratched'])} scratched, {len(output['details'])} listed "
#           f"across {len(teams_listed)} teams (ESPN feed built {output['source_updated']}, "
#           f"fetched {raw['fetched_at']})")
#     not_listed = sorted(set(injuries.TEAMS) - set(teams_listed))
#     if not_listed:
#         print(f"No injuries listed for: {', '.join(not_listed)}")
#
#
# if __name__ == "__main__":
#     main()
